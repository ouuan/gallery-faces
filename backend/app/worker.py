import argparse
import logging
import os
import signal
import threading
import math
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import subprocess
import sys
import tempfile
import sqlalchemy as sa
from sqlalchemy.orm import aliased
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import schema as model
from .security import download_url
from . import download_accounts, restore_batches
import time
from pathlib import Path
from .db import DATA, connect, init, settings, unknown_face, below_threshold_face, cleanup_deleted_files, active_reference, publisher_people
from .vision import (
    Vision,
    MODEL_VERSION,
    automatic_match,
    candidates,
    install_models,
    validate_embedding,
    DetectionCancelled,
    release_idle_memory,
)
from .importer import EXTENSIONS, import_file, safe_directory
from .download_round import KINDS as DOWNLOAD_KINDS, ROUND_SECONDS, EMPTY_RESULT, STALL_LIMIT, RoundProgress, YieldRound, cleanup_ready, item_error_summary
from .task_queue import finish_compute_round, priority


def rematch(task):
    started = time.monotonic()
    payload = task['payload']
    while True:
        eligible = sa.and_(unknown_face, model.Face.embedding.is_not(None))
        if payload.get('refresh_all'):
            eligible = sa.and_(~model.Face.ignored, sa.func.length(model.Face.embedding) > 0)
        elif 'below_threshold' in payload:
            eligible = sa.or_(eligible, below_threshold_face(payload['below_threshold'], payload.get('publisher_threshold', payload['below_threshold'])))
        with connect(True) as db:
            config = settings(db)
            version = int(config["reference_version"])
            publishers = {row[0] for row in db.execute(publisher_people(task['image_id']))}
            refs = db.execute(
                sa.select(
                    model.ReferenceImage.person_id, model.ReferenceImage.embedding, model.ReferenceImage.model_version
                ).where(model.ReferenceImage.model_version == MODEL_VERSION, active_reference),
            ).fetchall()
            faces = db.execute(
                sa.select(model.Face).where(model.Face.image_id == task["image_id"], eligible),
            ).fetchall()
            db.execute(
                sa.update(model.Task).values(target_version=version, stage='匹配人物', total=len(faces), done=0, speed=0).where(model.Task.id == task['id']),
            )
        for index, face in enumerate(faces, start=1):
            if cancelled(task["id"]):
                raise DetectionCancelled()
            validate_embedding(face["embedding"], face["model_version"])
            result = candidates(face["embedding"], refs)
            person = automatic_match(result, config, publishers)
            with connect(True) as db:
                if db.execute(
                    sa.select(model.Task.cancel_requested).where(model.Task.id == task['id'])
                ).fetchone()[0]:
                    db.execute(
                        sa.update(model.Task).values(status='cancelled', finished_at=sa.func.statement_timestamp(), stage='已取消').where(model.Task.id == task['id']),
                    )
                    return
                db.execute(
                    sa.update(model.Task).values(done=index, speed=index / max(time.monotonic() - started, 0.01)).where(model.Task.id == task['id']),
                )
                # References (including deleted people) may change while scoring.
                # Discard that result and let the next pass use current references.
                if int(settings(db)["reference_version"]) != version:
                    continue
                # A completed match need not change the face. Compare values,
                # including the identity that will actually be saved for locked faces.
                saved_person = face["person_id"] if face["locked"] else person
                person_changed = saved_person != face["person_id"]
                if not person_changed and face["candidates"] == result:
                    continue
                db.execute(
                    sa.update(model.Face).where(model.Face.id == face["id"], model.Face.revision == face["revision"], eligible)
                      .values(candidates=result, person_id=saved_person, revision=model.Face.revision + int(person_changed)),
                )
        with connect(True) as db:
            current = db.execute(sa.select(model.Task.cancel_requested, model.Task.payload)
                                 .where(model.Task.id == task['id']).with_for_update()).fetchone()
            if current['cancel_requested']:
                raise DetectionCancelled()
            latest = int(settings(db)["reference_version"])
            remaining = db.execute(
                sa.select(model.Face.id).where(model.Face.image_id == task["image_id"], eligible).limit(1),
            ).fetchone()
            db.execute(
                sa.update(model.Task).values(processed_version=version, done=model.Task.total).where(model.Task.id == task['id']),
            )
            if current['payload'] != payload:
                payload = current['payload']
                continue
            if latest <= version or not remaining:
                db.execute(
                    sa.update(model.Task).values(status='done', finished_at=sa.func.statement_timestamp(), stage='已完成').where(model.Task.id == task['id']),
                )
                return
            # Reuse this same running task when references changed during work.


def box_match(first, second):
    left, top, width, height = first
    other_left, other_top, other_width, other_height = second
    intersection = max(0, min(left + width, other_left + other_width) - max(left, other_left)) * max(
        0, min(top + height, other_top + other_height) - max(top, other_top))
    area, other_area = width * height, other_width * other_height
    if intersection <= 0.5 * max(1, min(area, other_area)):
        return 0
    return intersection / (area + other_area - intersection)


def store_detections(db, image_id, detections, *, replace_manual):
    db.execute(
        sa.delete(model.Face).where(
            model.Face.image_id == image_id,
            model.Face.locked.is_(False),
            model.Face.person_id.is_(None),
            model.Face.ignored.is_(False),
            sa.func.length(model.Face.embedding) > 0,
        )
    )
    manual, protected = {}, []
    for face in db.execute(
        sa.select(
            model.Face.id, model.Face.box, model.Face.ignored, sa.func.length(model.Face.embedding).label('features')
        ).where(model.Face.image_id == image_id)
    ):
        box = face['box']
        if replace_manual and not face['ignored'] and not face['features']:
            manual[face['id']] = box
        else:
            protected.append(box)
    pending = {index: (box, embedding) for index, (box, embedding) in enumerate(detections)
               if not any(box_match(box, old) for old in protected)}
    matches = sorted((-score, face_id, index) for face_id, old in manual.items()
                     for index, (box, _) in pending.items() if (score := box_match(box, old)))
    adopted = []
    for _, face_id, index in matches:
        if face_id not in manual or index not in pending:
            continue
        box, embedding = pending.pop(index)
        del manual[face_id]
        db.execute(
            sa.update(model.Face)
            .where(model.Face.id == face_id)
            .values(
                box=box, embedding=embedding, model_version=MODEL_VERSION, candidates=[], revision=model.Face.revision + 1
            )
        )
        adopted.append(box)
    db.executemany(sa.insert(model.Face),
                   (dict(image_id=image_id, box=box, embedding=embedding, model_version=MODEL_VERSION) for box, embedding in pending.values()
                    if not any(box_match(box, old) for old in adopted)))


def detect(task):
    started = time.monotonic()
    mode = task["payload"].get("mode", "auto")
    with connect() as db:
        row = db.execute(
            sa.select(model.Image).where(model.Image.id == task['image_id'])
        ).fetchone()
        detection_threshold = float(settings(db)["detection_threshold"])
    from .media_cache import asset
    with asset(row, 'image') as path:
        faces = Vision().detect(path, mode=mode, cancel=lambda: cancelled(task["id"]), threshold=detection_threshold)
    with connect(True) as db:
        if db.execute(
            sa.select(model.Task.cancel_requested).where(model.Task.id == task['id'])
        ).fetchone()[0]:
            raise DetectionCancelled()
        store_detections(db, row['id'], faces, replace_manual=mode == 'highres')
        db.execute(
            sa.update(model.Image).values(detection='done', error=None).where(model.Image.id == row['id'])
        )
        version = int(settings(db)["reference_version"])
        scope = ~model.Face.ignored if mode == 'highres' else unknown_face
        eligible = sa.select(model.Face.id).where(model.Face.image_id == row['id'], scope, sa.func.length(model.Face.embedding) > 0)
        selected = (sa.select(sa.literal('rematch'), model.Task.image_id, sa.literal(version), model.Task.tier)
                    .where(model.Task.id == task['id'], eligible.exists()))
        rematch_task = pg_insert(model.Task).from_select(['kind', 'image_id', 'target_version', 'tier'], selected)
        incoming = rematch_task.excluded
        db.execute(rematch_task.on_conflict_do_update(index_elements=[model.Task.image_id],
                   index_where=sa.and_(model.Task.kind == 'rematch', model.Task.status.in_(['queued', 'running'])),
                   set_=dict(target_version=incoming.target_version,
                             tier=sa.case((priority(incoming.tier) < priority(model.Task.tier), incoming.tier), else_=model.Task.tier))))
        if mode == "highres":
            # Detection and matching are serialized per image. Upgrade any queued
            # rematch in place so deduplication cannot lose the full refresh request.
            db.execute(
                sa.update(model.Task).where(model.Task.kind == 'rematch', model.Task.image_id == row['id'], model.Task.status == 'queued')
                  .values(payload=model.Task.payload.concat({'refresh_all': True}), target_version=version),
            )
        db.execute(
            sa.update(model.Task).values(done=1, total=1, speed=1 / max(time.monotonic() - started, 0.01)).where(model.Task.id == task['id']),
        )


def cancelled(task_id):
    with connect() as db:
        return bool(
            db.execute(
                sa.select(model.Task.cancel_requested).where(model.Task.id == task_id)
            ).fetchone()[0]
        )


def import_task(task):
    if task.get('subtype') == 'cache_restore':
        return restore_originals_round(task)
    if task["kind"] in ("download", "monitor"):
        root = DATA / "downloads"
        root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=root, prefix="attempt-") as attempt:
            return _import_task(task, Path(attempt))
    return _import_task(task)


def download_media(task, payload, attempt, restore_id=None, *, reserve=None):
    sliced = task is not None and uses_download_round(task)
    payload = dict(payload)
    platform, payload["url"] = download_url(payload["url"])
    directory = attempt / "media"
    directory.mkdir(parents=True, exist_ok=True)
    command = [
        sys.executable,
        "-m",
        "app.downloader",
        "--ignore-config",
        "--verbose",
        "-D",
        str(directory),
        "-o",
        "skip=false",
        "--filter",
        (f"extension.lower() in {tuple(sorted(ext[1:] for ext in EXTENSIONS))!r}" if sliced else "extension not in ('mp4', 'webm', 'gif')"),
    ]
    if not sliced:
        command.insert(3, '--write-metadata')
    from .downloader import date_options
    command += date_options(payload.get("start"), payload.get("end"))
    credentials = task.get('_credentials') if task else None
    if credentials is None:
        credentials = download_accounts.select_credentials(platform, task['id'] if task else None)
    download_accounts.snapshot(attempt, platform, credentials)
    if sliced and credentials.account_id is not None:
        task.setdefault('_round_accounts', set()).add(credentials.account_id)
    rate_report = attempt / 'rate-limited'
    if credentials.cookies:
        command += ["--cookies", str(attempt / 'cookies.txt')]
    command += [payload["url"]]
    policy_report = attempt / "policy-error.txt"
    with tempfile.TemporaryFile(dir=attempt) as diagnostics, subprocess.Popen(
        command, stdout=subprocess.DEVNULL, stderr=diagnostics, start_new_session=sliced,
        env={
            **os.environ,
            "DATA_DIR": str(DATA),
            'GALLERY_FACES_PARENT': str(os.getpid()),
            'GALLERY_FACES_ROUND': f"{task['id']}:{task['rounds']}" if sliced and restore_id is None else '',
            'GALLERY_FACES_MEDIA_DIR': str(directory),
            "GALLERY_FACES_POLICY_REPORT": str(policy_report),
            'GALLERY_FACES_RATE_LIMIT_REPORT': str(rate_report) if credentials.rate_limit_minutes else '',
            'GALLERY_FACES_PROXY_FILE': str(attempt / 'proxy.txt') if credentials.proxy else '',
            "GALLERY_FACES_SKIPPED_REPORT": str(attempt / "skipped.jsonl"),
            "GALLERY_FACES_HASHTAGS": json.dumps(payload.get("hashtags", [])),
            "GALLERY_FACES_RESTORE_IMAGE": str(restore_id) if restore_id is not None else "",
            "GALLERY_FACES_CACHE_POST": payload['url'] if restore_id is not None and (task is None or sliced) else '',
        },
    ) as process:
        deadline = task['_deadline'] if sliced else time.monotonic() + 120 if task is None else None
        while process.poll() is None:
            if reserve is not None:
                from .media_cache import ReserveReached, require_space
                try:
                    require_space(attempt, reserve, 0)
                except (ReserveReached, OSError):
                    process.kill()
                    raise
            if (deadline is not None and time.monotonic() >= deadline) or (task is not None and cancelled(task["id"])):
                if sliced:
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    process.wait()
                    cleanup_asset_temporaries()
                    if cancelled(task['id']):
                        raise DetectionCancelled()
                    if policy_report.is_file():
                        raise ValueError(policy_report.read_text().strip() or '下载被安全策略拒绝')
                    raise YieldRound()
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                if task is None:
                    raise ValueError('缓存原图下载超时')
                raise DetectionCancelled()
            time.sleep(0.5 if deadline is None else max(0, min(0.5, deadline - time.monotonic())))
        if rate_report.exists():
            download_accounts.rate_limited(credentials)
        if sliced and process.returncode == 75 and not policy_report.exists():
            raise YieldRound()
        if process.returncode:
            length = diagnostics.seek(0, os.SEEK_END)
            diagnostics.seek(max(0, length - 16 * 1024))
            logging.getLogger(__name__).error(
                'Downloader failed (platform=%s task=%s image=%s exit=%s): %s',
                platform, task['id'] if task else None, restore_id, process.returncode,
                diagnostics.read(16 * 1024).decode('utf-8', errors='replace').strip() or '(no stderr)',
            )
            try:
                policy_reason = policy_report.read_text(encoding="utf-8").strip()
            except (OSError, UnicodeError):
                policy_reason = ""
            messages = {
                20: "账号非公开或无法确认公开状态",
                21: "下载被安全策略拒绝",
            }
            reason = policy_reason or messages.get(process.returncode)
            if not reason or reason == messages[20]:
                from .credential_tests import disable_if_invalid
                reason = disable_if_invalid(platform, attempt, credentials) or reason
            raise ValueError(reason or "下载失败，请检查平台 cookies、链接和网络后重试")
    return directory


def _import_task(task, attempt=None):
    payload = task["payload"]
    if task['kind'] in DOWNLOAD_KINDS:
        download_media(task, payload, attempt)
        return
    directory = safe_directory(payload['directory'])
    paths = sorted(
        p
        for p in directory.rglob("*")
        if p.suffix.lower() in EXTENSIONS
        and p.resolve().is_relative_to(directory.resolve())
    )
    started = time.monotonic()
    errors = []
    with connect(True) as db:
        db.execute(
            sa.update(model.Task)
            .where(model.Task.id == task['id'])
            .values(
                stage='导入图片',
                total=len(paths),
                done=0,
                result=sa.literal(EMPTY_RESULT, type_=model.Task.result.type).concat(model.Task.result),
            ),
        )
    for index, path in enumerate(paths):
        if cancelled(task["id"]):
            return
        try:
            sidecar = next(
                (
                    p
                    for p in (Path(str(path) + ".json"), path.with_suffix(".json"))
                    if p.exists()
                ),
                None,
            )
            if not sidecar:
                raise ValueError("缺少 JSON sidecar")
            if not sidecar.resolve().is_relative_to(directory.resolve()):
                raise ValueError("Sidecar 不在导入目录中")
            raw = json.loads(sidecar.read_text())
            import_file(path, raw, payload.get("start"), payload.get("end"), task_id=task['id'])
        except Exception as error:
            errors.append(f"{path.name}: {type(error).__name__}")
        with connect(True) as db:
            db.execute(
                sa.update(model.Task)
                .values(
                    done=index + 1,
                    speed=(index + 1) / max(time.monotonic() - started, 0.01),
                    error='\n'.join(errors) or None,
                )
                .where(model.Task.id == task['id']),
            )
    if errors:
        raise ValueError(
            f"{len(errors)} 张图片导入失败；成功项目已保留。" + "\n".join(errors)
        )


def restore_task(task):
    from . import importer
    from .trash import restore_file
    from .db import existing_originals, queue_image_cleanup
    import shutil

    with connect() as db:
        row = db.execute(sa.select(model.Image).where(model.Image.id == task['image_id'])).fetchone()
        locations = [
            r[0]
            for r in db.execute(
                sa.select(model.ImportLocation.path)
                .where(model.ImportLocation.image_id == task['image_id'])
                .order_by(model.ImportLocation.path)
            )
        ]
        urls = [
            r[0]
            for r in db.execute(
                sa.select(model.Post.url)
                .select_from(model.Source)
                .join(model.Post, model.Post.id == model.Source.post_id)
                .where(model.Source.image_id == task['image_id'], model.Post.url.is_not(None))
                .group_by(model.Post.url)
                .order_by(sa.func.min(model.Post.id))
            )
        ]
    if not row:
        raise ValueError("图片记录不存在")
    if not row["hidden"]:
        with connect(True) as db:
            db.execute(sa.update(model.Task).values(status='done', stage='已恢复', finished_at=sa.func.statement_timestamp()).where(model.Task.id == task['id']))
        return
    with connect(True) as db:
        db.execute(sa.update(model.Task).values(stage='查找原文件', total=1).where(model.Task.id == task['id']))
        db.execute(pg_insert(model.PendingRestoreCheck).values(image_id=row['id']).on_conflict_do_nothing())
    try:
        for path in existing_originals(row):
            if restore_file(task, path):
                return
        payload = task["payload"]
        directory = safe_directory(payload["directory"]) if payload.get("directory") is not None else None
        candidates = ((importer.IMPORT / path).resolve() for path in locations)
        if directory is not None:
            from itertools import chain
            candidates = chain(candidates, directory.rglob("*"))
        with tempfile.TemporaryDirectory(dir=DATA / "downloads", prefix="restore-local-") as attempt:
            for path in candidates:
                if cancelled(task["id"]):
                    raise DetectionCancelled()
                if not path.resolve().is_relative_to(importer.IMPORT) or not path.is_file() or path.suffix.lower() not in EXTENSIONS:
                    continue
                snapshot = Path(attempt) / ("source" + path.suffix.lower())
                try:
                    shutil.copyfile(path, snapshot)
                except OSError:
                    continue
                if restore_file(task, snapshot):
                    with connect(True) as db:
                        importer.record_location(db, row["id"], path)
                    return
                snapshot.unlink(missing_ok=True)
        errors = []
        for url in urls:
            if cancelled(task["id"]):
                raise DetectionCancelled()
            with tempfile.TemporaryDirectory(dir=DATA / "downloads", prefix="restore-remote-") as attempt:
                with connect(True) as db:
                    db.execute(sa.update(model.Task).values(stage='重新获取原图').where(model.Task.id == task['id']))
                try:
                    directory = download_media(task, {"url": url}, Path(attempt), restore_id=row["id"])
                except ValueError as error:
                    errors.append(str(error))
                    continue
                for path in directory.rglob("*"):
                    if path.suffix.lower() in EXTENSIONS and path.is_file() and path.resolve().is_relative_to(directory.resolve()):
                        if restore_file(task, path):
                            return
                errors.append("来源未返回与原 SHA-256 一致的图片，文件可能已变化或失效")
        raise ValueError("无法恢复原文件；可选择挂载目录查找原文件后重试。" + ("；".join(dict.fromkeys(errors)) if errors else "没有可用的来源文件。"))
    finally:
        # Even an interrupted/failed asset write remains eligible for cleanup.
        with connect(True) as db:
            current = db.execute(sa.select(model.Image).where(model.Image.id == task['image_id'])).fetchone()
            if current and current["hidden"]:
                queue_image_cleanup(db, current)
            db.execute(sa.delete(model.PendingRestoreCheck).where(model.PendingRestoreCheck.image_id == row['id']))


def uses_download_round(task):
    return task['kind'] in DOWNLOAD_KINDS or task.get('subtype') == 'cache_restore'


def importer_deduplicate(task):
    from .importer import deduplicate
    complete = deduplicate(task['image_id'], local=task['tier'] == 'maintenance', cancel=lambda: cancelled(task['id']))
    with connect(True) as db:
        finish_compute_round(db, task['id'], status='done' if complete else 'queued',
                             stage='已完成' if complete else '等待查重补查', done=int(complete), total=1,
                             download_after=None if complete else sa.func.statement_timestamp() + timedelta(hours=1))


def claim(kinds=("recognition", "deduplicate", "detect", "rematch", "duplicate_recheck", "import", "download", "restore", "monitor", "avatar", "credential_test")):
    with connect(True) as db:
        if 'duplicate_recheck' in kinds:
            from .duplicate_backfill import ensure_recheck_task
            ensure_recheck_task(db)
        task_table = model.Task
        compute = ('deduplicate', 'detect', 'rematch', 'duplicate_recheck')
        order = [priority(task_table.tier)]
        if set(kinds).intersection(compute):
            order.append((task_table.kind == 'rematch').desc())
        if not set(kinds).difference({'recognition'}).issubset(compute):
            order.append(sa.case((task_table.kind.not_in(compute), task_table.queue_rank_at))
                         if set(kinds).intersection(compute) else task_table.queue_rank_at)
        other = aliased(task_table)
        competing = sa.select(other.id).where(other.image_id == task_table.image_id).correlate(task_table)
        deferred_check = sa.and_(other.kind == 'deduplicate', other.download_after.is_not(None),
                                 other.download_after > sa.func.statement_timestamp())
        visible = sa.select(model.Image.id).where(model.Image.id == task_table.image_id, ~model.Image.hidden).exists()
        eligible = sa.and_(sa.or_(task_table.download_platform.is_not(None), task_table.download_after.is_(None),
                                  task_table.download_after <= sa.func.statement_timestamp()),
                           download_accounts.account_ready(task_table), sa.or_(task_table.kind.not_in(('detect', 'rematch')), visible),
                           ~competing.where(other.status == 'queued', other.id < task_table.id, ~deferred_check).exists(),
                           ~competing.where(other.status == 'running').exists())
        queued = sa.select(task_table).where(task_table.status == 'queued', eligible).limit(1).with_for_update(of=task_table, skip_locked=True)
        task = None
        if 'recognition' in kinds:
            live = sa.select(model.RecognitionClaim.task_id).where(model.RecognitionClaim.task_id == task_table.id,
                model.RecognitionClaim.lease > sa.func.statement_timestamp()).exists()
            task = db.execute(queued.where(task_table.kind == 'recognition', live).order_by(task_table.id)).fetchone()
        if task is None:
            task = db.execute(queued.where(task_table.kind.in_([kind for kind in kinds if kind != 'recognition'])).order_by(*order, task_table.id)).fetchone()
        if task and 'rematch' in kinds and task['tier'] not in ('avatar', 'interactive'):
            highres = aliased(task_table)
            prerequisite = db.execute(queued.join(highres, highres.image_id == task_table.image_id).where(
                highres.kind == 'detect', highres.tier == 'single', highres.subtype == 'highres', highres.status == 'queued',
                task_table.kind == 'rematch', task_table.tier == 'maintenance', task_table.id < highres.id,
            ).order_by(task_table.id)).fetchone()
            if prerequisite and (task['tier'] != 'single' or task['kind'] != 'rematch' or prerequisite['id'] < task['id']):
                task = prerequisite
        if not task:
            return None
        task = dict(task)
        if uses_download_round(task):
            if platform := task['download_platform']:
                account = download_accounts.assign_account(db, platform, task['id'], required=True)
                try:
                    task['_credentials'] = download_accounts.credentials_for(db, account)
                except ValueError as error:
                    task['_account_error'] = str(error)
            task['rounds'] += 1
            task['_deadline'] = time.monotonic() + ROUND_SECONDS
            first = task_table.rounds == 0
            restarting = sa.or_(first, task_table.stage == '等待重试')
            now = sa.func.statement_timestamp()
            db.execute(sa.update(task_table).where(task_table.id == task['id']).values(
                status='running', rounds=task['rounds'], round_started_at=now, finished_at=None,
                runtime_seconds=sa.case((restarting, 0), else_=task_table.runtime_seconds),
                started_at=sa.case((restarting, now), else_=task_table.started_at),
                stage=sa.case((task_table.subtype == 'cache_restore', '恢复缓存原图'), else_='下载并导入'),
                speed=0, done=sa.case((first, 0), else_=task_table.done), total=0,
                result=sa.case((sa.or_(first, task_table.result == {}), sa.literal(EMPTY_RESULT, type_=task_table.result.type)),
                               else_=task_table.result)))
            task['_progress'] = RoundProgress.read(db, task['id'])
            return task
        db.execute(
            sa.update(model.Task)
            .values(
                status='running',
                runtime_seconds=sa.case((model.Task.started_at.is_(None), 0), else_=model.Task.runtime_seconds),
                started_at=sa.func.coalesce(model.Task.started_at, sa.func.statement_timestamp()),
                round_started_at=sa.func.statement_timestamp() if task['kind'] in ('deduplicate', 'duplicate_recheck') else None,
                finished_at=None,
                stage='检测人脸' if task['kind'] == 'detect' else '开始处理',
                done=task['done'] if task['kind'] == 'duplicate_recheck' else 0,
                speed=0,
                total=task['total'] if task['kind'] == 'duplicate_recheck' else int(task['kind'] in ('detect', 'deduplicate')),
            )
            .where(model.Task.id == task['id']),
        )
        return task


def step():
    task = claim()
    if task is None:
        return False
    execute(task)
    return True


def requeue_round(db, task_id, after=None):
    db.execute(
        sa.update(model.Task)
        .values(
            status='queued',
            finished_at=None,
            stage='等待下载账号恢复' if after is not None else '等待下一轮',
            download_after=after,
            speed=0,
        )
        .where(model.Task.id == task_id, model.Task.status == 'running', model.Task.cancel_requested.is_(False))
    )


def execute_download(task):
    status, error = 'done', None
    wait_until = None
    try:
        if cancelled(task['id']):
            raise DetectionCancelled()
        if '_account_error' in task:
            raise ValueError(task['_account_error'])
        import_task(task)
    except YieldRound:
        status = 'queued'
    except download_accounts.AccountPaused as paused:
        status, wait_until = 'queued', paused.until
    except DetectionCancelled:
        status = 'cancelled'
    except Exception as exc:
        status, error = 'failed', str(exc) if isinstance(exc, ValueError) else type(exc).__name__
    with connect(True) as db:
        # Use the same monitor -> task lock order as replacement and pause.
        if task['kind'] == 'monitor':
            db.execute(sa.select(model.Monitor.id).where(
                model.Monitor.id == task['payload']['monitor_id']).with_for_update())
        row = db.execute(
            sa.select(model.Task.cancel_requested).where(
                model.Task.id == task['id'], model.Task.rounds == task['rounds'], model.Task.status == 'running'
            ).with_for_update()
        ).fetchone()
        if not row:
            return
        round_pause = None
        for identifier in task.get('_round_accounts', ()):
            until = download_accounts.pause_account(db, identifier)
            if until is not None:
                round_pause = max(round_pause, until) if round_pause is not None else until
        if row['cancel_requested']:
            status, error = 'cancelled', None
        if status == 'queued':
            if wait_until is not None:
                requeue_round(db, task['id'], max(wait_until, round_pause) if round_pause is not None else wait_until)
                return
            progress = RoundProgress.read(db, task['id'])
            stalled = 0 if progress.advanced_from(task['_progress']) else task['stalled_rounds'] + 1
            db.execute(sa.update(model.Task).values(stalled_rounds=stalled).where(model.Task.id == task['id']))
            if stalled < STALL_LIMIT:
                requeue_round(db, task['id'], round_pause)
                return
            status, error = 'failed', f'连续 {stalled} 轮没有可恢复的下载进度，请检查网络或来源后重试'
        elif status == 'done' and (error := item_error_summary(db, task['id'])):
            status = 'failed'
        stage = {'done': '已完成', 'cancelled': '已取消', 'failed': '处理失败'}[status]
        db.execute(
            sa.update(model.Task)
            .values(
                status=status,
                stage=stage,
                error=error,
                total=sa.case((status == 'done', model.Task.done), else_=model.Task.total),
                finished_at=sa.func.statement_timestamp(),
            )
            .where(model.Task.id == task['id'])
        )
        if task['kind'] == 'monitor' and status != 'cancelled':
            from .monitors import finish
            finish(db, task)


def execute(task):
    if uses_download_round(task):
        execute_download(task)
        return True
    finish = sa.update(model.Task).where(model.Task.id == task['id']).values(finished_at=sa.func.statement_timestamp())
    try:
        if cancelled(task["id"]):
            raise DetectionCancelled()
        if task["kind"] == "rematch":
            rematch(task)
            return True
        if task["kind"] == "deduplicate":
            importer_deduplicate(task)
            return True
        if task["kind"] == "duplicate_recheck":
            from .duplicate_backfill import execute_recheck_task
            execute_recheck_task(task, cancel=lambda: cancelled(task['id']))
            return True
        if task['kind'] == 'recognition':
            from .duplicate_stats import DuplicateStats
            from .recognition import StepTimings, run
            timings = StepTimings()
            stats = DuplicateStats()
            try:
                with stats.collect():
                    run(task['id'], task['payload'].get('person_ids'), timings.step)
            finally:
                result = {'timings_ms': timings.finish()}
                if stats.elapsed or stats.counts:
                    result['duplicate_stats'] = stats.result()
                finish = finish.values(result=model.Task.result.concat(result))
        elif task["kind"] == "detect":
            detect(task)
        elif task["kind"] == "restore":
            restore_task(task)
            return True
        elif task['kind'] == 'avatar':
            from .publisher_avatars import refresh
            refresh(task['payload'], task['id'])
        elif task['kind'] == 'credential_test':
            from .credential_tests import execute_test
            execute_test(task)
        else:
            import_task(task)
        with connect(True) as db:
            db.execute(
                finish.values(
                    status=sa.case((model.Task.cancel_requested.is_(True), 'cancelled'), else_='done'),
                    stage=sa.case((model.Task.cancel_requested.is_(True), '已取消'), else_='已完成'),
                ),
            )
    except download_accounts.AccountPaused as paused:
        with connect(True) as db:
            requeue_round(db, task['id'], paused.until)
            db.execute(
                sa.update(model.Task)
                .values(status='cancelled', stage='已取消', finished_at=sa.func.statement_timestamp())
                .where(model.Task.id == task['id'], model.Task.cancel_requested.is_(True))
            )
    except DetectionCancelled:
        with connect(True) as db:
            db.execute(finish.values(status='cancelled', stage='已取消'))
    except Exception as error:
        with connect(True) as db:
            message = (
                str(error) if isinstance(error, ValueError) else type(error).__name__
            )
            if task['kind'] in ('deduplicate', 'duplicate_recheck'):
                finish_compute_round(db, task['id'], status='failed', stage='处理失败', error=message)
            else:
                db.execute(finish.values(status='failed', stage='处理失败', error=message))
            if task["kind"] == "detect":
                db.execute(
                    sa.update(model.Image).values(detection='failed', error=message).where(model.Image.id == task['image_id']),
                )
    return True


def restore_originals_round(task):
    from . import media_cache as cache
    limits = cache.watermarks()
    if not limits:
        raise ValueError('未配置缓存低水位，不能批量恢复原图')
    low = limits[0]
    payload = task['payload']
    batch = payload['batch_id']
    source = payload['source']
    task['_restore_batch'] = batch
    task['_restore_source'] = source
    while True:
        if cancelled(task['id']):
            raise DetectionCancelled()
        if time.monotonic() >= task['_deadline']:
            raise YieldRound()
        if cache.free_bytes(DATA / 'originals') <= low:
            with connect(True) as db:
                db.execute(sa.update(model.Task).where(model.Task.id == task['id']).values(result=model.Task.result.concat({'low_water': True})))
                restore_batches.finish_empty(db, batch, low_water=True)
            return
        with connect() as db:
            pending = db.execute(
                sa.select(model.RestorePending.image_id)
                .where(model.RestorePending.batch_id == batch, model.RestorePending.source == source)
                .order_by(model.RestorePending.image_id)
                .limit(1)
            ).fetchone()
        if not pending:
            return
        image_id = pending['image_id']
        try:
            restored = cache.recover(image_id, 'original', reserve=low, round_task=task)
            if restored is None:
                raise YieldRound()
            key = 'restored' if restored else None
        except cache.ReserveReached:
            key = 'space_skipped'
        except FileNotFoundError:
            key = None
        except cache.Unavailable:
            key = 'failed'
        with connect(True) as db:
            restore_batches.record_item(db, task, image_id, key)


def main():
    logging.basicConfig()
    parser = argparse.ArgumentParser()
    parser.add_argument("--install-models", action="store_true")
    args = parser.parse_args()
    init()
    install_models()
    if args.install_models:
        return
    # Exactly one worker owns recovery and dispatch. OS lock also protects accidental duplicate workers.
    import fcntl

    with (DATA / "worker.lock").open("w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        from .media_cache import min_idle_seconds, watermarks
        from .cache_status import report_config
        limits, min_idle = watermarks(), min_idle_seconds()
        report_config(limits, min_idle)
        stop = threading.Event()
        for signum in (signal.SIGTERM, signal.SIGINT):
            signal.signal(signum, lambda *_: stop.set())
        recover_tasks()
        cleanup_interrupted_files()
        from . import duplicate_backfill
        with connect(True) as db:
            duplicate_backfill.ensure_recheck_task(db)
        maintenance = threading.Thread(target=duplicate_backfill.run, args=(stop,), name='duplicate-maintenance')
        maintenance.start()
        try:
            run_worker(stop, limits, min_idle)
        finally:
            stop.set()
            maintenance.join()


def cleanup_interrupted_files():
    """Only run with the exclusive worker lock, before dispatching any work."""
    import shutil
    from .media_cache import cleanup_fetches

    cleanup_fetches()
    cleanup_ready()

    for path in (DATA / "downloads").iterdir():
        if path.name.startswith(("attempt-", "restore-local-", "restore-remote-")):
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path)
            else:
                path.unlink(missing_ok=True)
    cleanup_asset_temporaries()


def cleanup_asset_temporaries():
    import fcntl
    folders = [DATA / name for name in ('images', 'thumbs', 'originals')]
    old = [path for folder in folders for path in folder.glob('.asset-*')]
    if old:
        with connect(True):
            for path in old:
                path.unlink(missing_ok=True)
    with (DATA / 'prepared-media.lock').open('a') as guard:
        try:
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        for folder in folders:
            for path in folder.glob('.prepared-*'):
                path.unlink(missing_ok=True)


def recover_tasks():
    with connect(True) as db:
        db.execute(sa.update(model.Task).where(model.Task.kind == 'recognition', model.Task.status == 'running').values(
            status='failed', stage='识别中断', finished_at=sa.func.statement_timestamp()))
        db.execute(sa.update(model.Task).values(runtime_seconds=None).where(model.Task.status == 'running'))
        for row in db.execute(
            sa.select(model.Task.id).where(
                sa.or_(model.Task.kind.in_(['download', 'monitor']), model.Task.subtype == 'cache_restore'),
                model.Task.status == 'running',
                model.Task.cancel_requested.is_(False),
            )
        ).fetchall():
            requeue_round(db, row['id'])
        db.execute(
            sa.update(model.Task)
            .values(
                status=sa.case((model.Task.cancel_requested.is_(True), 'cancelled'), else_='queued'),
                stage=sa.case((model.Task.cancel_requested.is_(True), '已取消'), else_='等待处理'),
                finished_at=sa.case((model.Task.cancel_requested.is_(True), sa.func.statement_timestamp()), else_=None),
            )
            .where(model.Task.status == 'running')
        )


def cleanup_completed_tasks(batch_size=1000):
    task = model.Task
    expired = (
        sa.select(task.id)
        .where(task.kind.in_(['detect', 'rematch', 'deduplicate']), task.status == 'done',
               task.finished_at < sa.func.statement_timestamp() - timedelta(days=7))
        .order_by(task.id)
        .limit(batch_size)
        .with_for_update(skip_locked=True)
    )
    with connect() as db:
        deleted = db.execute(sa.delete(task).where(task.id.in_(expired))).rowcount
    return deleted == batch_size


def worker_concurrency():
    value = os.environ.get("WORKER_CONCURRENCY", "auto")
    if value != "auto":
        if not value.isdecimal() or int(value) < 1:
            raise ValueError("WORKER_CONCURRENCY must be auto or a positive integer")
        return int(value)
    cpus = (
        len(os.sched_getaffinity(0))
        if hasattr(os, "sched_getaffinity")
        else (os.cpu_count() or 1)
    )
    # Inspect all visible cgroup ancestors, including parent container quotas.
    for root in (Path("/sys/fs/cgroup"), Path("/sys/fs/cgroup/cpu")):
        paths = [root]
        try:
            for line in Path("/proc/self/cgroup").read_text().splitlines():
                _, controllers, relative = line.split(":", 2)
                if not controllers or "cpu" in controllers.split(","):
                    child = root / relative.lstrip("/")
                    if child.is_relative_to(root) and ".." not in child.parts:
                        paths.extend(
                            [
                                child,
                                *[p for p in child.parents if p.is_relative_to(root)],
                            ]
                        )
        except OSError:
            pass
        for path in paths:
            try:
                quota, period = (path / "cpu.max").read_text().split()
                if quota != "max":
                    cpus = min(cpus, max(1, math.floor(int(quota) / int(period))))
            except (OSError, ValueError):
                try:
                    quota = int((path / "cpu.cfs_quota_us").read_text())
                    period = int((path / "cpu.cfs_period_us").read_text())
                    if quota > 0:
                        cpus = min(cpus, max(1, math.floor(quota / period)))
                except (OSError, ValueError):
                    pass
    return max(1, min(4, cpus))


def worker_idle_timeout():
    value = os.environ.get("WORKER_IDLE_TIMEOUT_SECONDS", "300")
    if not value.isascii() or not value.isdecimal():
        raise ValueError("WORKER_IDLE_TIMEOUT_SECONDS must be a non-negative integer")
    return int(value)


def run_worker(stop, limits, min_idle):
    from .media_cache import clean
    next_clean = 0
    cleaning = None
    concurrency = worker_concurrency()
    idle_timeout = worker_idle_timeout()
    idle_since = None
    idle_released = False
    with (
        ThreadPoolExecutor(max_workers=concurrency) as compute,
        ThreadPoolExecutor(max_workers=1) as io,
        (ThreadPoolExecutor(max_workers=1) if limits else nullcontext()) as maintenance,
    ):
        running = {compute: set(), io: set()}
        next_schedule = 0.0
        next_task_cleanup = 0.0
        while not stop.is_set():
            if limits and time.monotonic() >= next_clean and (cleaning is None or cleaning.done()):
                if cleaning is not None:
                    cleaning.result()
                cleaning = maintenance.submit(clean, *limits, min_idle)
                next_clean = time.monotonic() + 60
            if time.monotonic() >= next_schedule:
                from .monitors import schedule_due
                schedule_due()
                cleanup_ready()
                next_schedule = time.monotonic() + 30
            if time.monotonic() >= next_task_cleanup:
                full_batch = cleanup_completed_tasks()
                next_task_cleanup = time.monotonic() + (1 if full_batch else 3600)
            for executor, limit, kinds in (
                (compute, concurrency, ("recognition", "deduplicate", "detect", "rematch", "duplicate_recheck")),
                (io, 1, ("download", "import", "restore", "monitor", "avatar", "credential_test")),
            ):
                finished = {future for future in running[executor] if future.done()}
                for future in finished:
                    future.result()
                running[executor] -= finished
                while len(running[executor]) < limit and not stop.is_set():
                    task = claim(kinds)
                    if task is None:
                        break
                    running[executor].add(executor.submit(execute, task))
            cleanup_deleted_files()
            if any(running.values()):
                idle_since = None
                idle_released = False
            elif idle_timeout and not idle_released and not stop.is_set():
                now = time.monotonic()
                if idle_since is None:
                    idle_since = now
                elif now - idle_since >= idle_timeout:
                    release_idle_memory()
                    idle_released = True
            stop.wait(0.1)


if __name__ == "__main__":
    main()
