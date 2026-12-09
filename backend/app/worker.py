import argparse
import logging
import os
import signal
import threading
import math
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import sys
import tempfile
from .security import download_url
from . import download_accounts, restore_batches
import time
from pathlib import Path
from .db import DATA, connect, init, settings, unknown_sql, cleanup_deleted_files, ACTIVE_REFERENCE
from .vision import (
    Vision,
    MODEL_VERSION,
    candidates,
    install_models,
    validate_embedding,
    DetectionCancelled,
    release_idle_memory,
)
from .importer import EXTENSIONS, import_file, safe_directory
from .download_round import KINDS as DOWNLOAD_KINDS, ROUND_SECONDS, EMPTY_RESULT, STALL_LIMIT, DownloadRound, RoundProgress, YieldRound, cleanup_ready, item_error_summary
from .task_queue import COMPUTE, priority
from .database import jsonb


def rematch(task):
    started = time.monotonic()
    refresh_all = task["payload"].get("refresh_all", False)
    scope = "faces.ignored=false" if refresh_all else unknown_sql()
    eligible = f"{scope} AND embedding IS NOT NULL"
    if refresh_all:
        eligible += " AND length(embedding)>0"
    while True:
        with connect(True) as db:
            config = settings(db)
            version = int(config["reference_version"])
            refs = db.execute(
                f"SELECT person_id,embedding,model_version FROM reference_images WHERE model_version=? AND {ACTIVE_REFERENCE}",
                (MODEL_VERSION,),
            ).fetchall()
            faces = db.execute(
                f"SELECT * FROM faces WHERE image_id=? AND {eligible}",
                (task["image_id"],),
            ).fetchall()
            db.execute(
                "UPDATE tasks SET target_version=?,stage='匹配人物',total=?,done=0,speed=0 WHERE id=?",
                (version, len(faces), task["id"]),
            )
        for index, face in enumerate(faces, start=1):
            if cancelled(task["id"]):
                raise DetectionCancelled()
            validate_embedding(face["embedding"], face["model_version"])
            result = candidates(face["embedding"], refs)
            person = (
                result[0]["person_id"]
                if result
                and result[0]["score"] >= float(config["threshold"])
                and result[0]["score"] - (result[1]["score"] if len(result) > 1 else -1)
                >= float(config["margin"])
                else None
            )
            with connect(True) as db:
                if db.execute(
                    "SELECT cancel_requested FROM tasks WHERE id=?", (task["id"],)
                ).fetchone()[0]:
                    db.execute(
                        "UPDATE tasks SET status='cancelled',finished_at=statement_timestamp(),stage='已取消' WHERE id=?",
                        (task["id"],),
                    )
                    return
                db.execute(
                    "UPDATE tasks SET done=?,speed=? WHERE id=?",
                    (index, index / max(time.monotonic() - started, 0.01), task["id"]),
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
                    f"UPDATE faces SET candidates=?,person_id=?,revision=revision+? WHERE id=? AND revision=? AND {eligible}",
                    (jsonb(result), saved_person, int(person_changed), face["id"], face["revision"]),
                )
        with connect(True) as db:
            if db.execute(
                "SELECT cancel_requested FROM tasks WHERE id=?", (task["id"],)
            ).fetchone()[0]:
                raise DetectionCancelled()
            latest = int(settings(db)["reference_version"])
            remaining = db.execute(
                f"SELECT 1 FROM faces WHERE image_id=? AND {eligible}",
                (task["image_id"],),
            ).fetchone()
            db.execute(
                "UPDATE tasks SET processed_version=?,done=total WHERE id=?",
                (version, task["id"]),
            )
            if latest <= version or not remaining:
                db.execute(
                    "UPDATE tasks SET status='done',finished_at=statement_timestamp(),stage='已完成' WHERE id=?",
                    (task["id"],),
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
    db.execute('''DELETE FROM faces WHERE image_id=? AND locked=false AND person_id IS NULL AND ignored=false
        AND length(embedding)>0''', (image_id,))
    manual, protected = {}, []
    for face in db.execute('SELECT id,box,ignored,length(embedding) AS features FROM faces WHERE image_id=?', (image_id,)):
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
        db.execute('''UPDATE faces SET box=?,embedding=?,model_version=?,candidates='[]'::jsonb,revision=revision+1
            WHERE id=?''', (box, embedding, MODEL_VERSION, face_id))
        adopted.append(box)
    db.executemany('INSERT INTO faces(image_id,box,embedding,model_version) VALUES(?,?,?,?)',
                   ((image_id, box, embedding, MODEL_VERSION) for box, embedding in pending.values()
                    if not any(box_match(box, old) for old in adopted)))


def detect(task):
    started = time.monotonic()
    mode = task["payload"].get("mode", "auto")
    with connect() as db:
        row = db.execute(
            "SELECT * FROM images WHERE id=?", (task["image_id"],)
        ).fetchone()
        detection_threshold = float(settings(db)["detection_threshold"])
    from .media_cache import asset
    with asset(row, 'image') as path:
        faces = Vision().detect(path, mode=mode, cancel=lambda: cancelled(task["id"]), threshold=detection_threshold)
    with connect(True) as db:
        if db.execute(
            "SELECT cancel_requested FROM tasks WHERE id=?", (task["id"],)
        ).fetchone()[0]:
            raise DetectionCancelled()
        store_detections(db, row['id'], faces, replace_manual=mode == 'highres')
        db.execute(
            "UPDATE images SET detection='done',error=NULL WHERE id=?", (row["id"],)
        )
        version = int(settings(db)["reference_version"])
        scope = (
            "ignored=false AND embedding IS NOT NULL AND length(embedding)>0"
            if mode == "highres"
            else f"{unknown_sql()} AND embedding IS NOT NULL AND length(embedding)>0"
        )
        db.execute(
            f"""
            INSERT INTO tasks(kind,image_id,target_version,tier)
            SELECT 'rematch', image_id, ?, tier FROM tasks WHERE id=?
            AND EXISTS(SELECT 1 FROM faces WHERE image_id=? AND {scope})
            ON CONFLICT(image_id) WHERE kind='rematch' AND status IN ('queued','running')
            DO UPDATE SET target_version=excluded.target_version,
                tier=CASE WHEN {priority('excluded.tier')} < {priority('tasks.tier')} THEN excluded.tier ELSE tasks.tier END
            """,
            (version, task['id'], row["id"]),
        )
        if mode == "highres":
            # Detection and matching are serialized per image. Upgrade any queued
            # rematch in place so deduplication cannot lose the full refresh request.
            db.execute(
                "UPDATE tasks SET payload=jsonb_set(payload,'{refresh_all}','true'::jsonb),target_version=? WHERE kind='rematch' AND image_id=? AND status='queued'",
                (version, row["id"]),
            )
        db.execute(
            "UPDATE tasks SET done=1,total=1,speed=? WHERE id=?",
            (1 / max(time.monotonic() - started, 0.01), task["id"]),
        )


def cancelled(task_id):
    with connect() as db:
        return bool(
            db.execute(
                "SELECT cancel_requested FROM tasks WHERE id=?", (task_id,)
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
            "UPDATE tasks SET stage='导入图片',total=?,done=0,result=? || result WHERE id=?",
            (len(paths), jsonb(EMPTY_RESULT), task["id"]),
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
                "UPDATE tasks SET done=?,speed=?,error=? WHERE id=?",
                (
                    index + 1,
                    (index + 1) / max(time.monotonic() - started, 0.01),
                    "\n".join(errors) or None,
                    task["id"],
                ),
            )
    if errors:
        raise ValueError(
            f"{len(errors)} 张图片导入失败；成功项目已保留。" + "\n".join(errors)
        )


def restore_task(task):
    from . import importer
    from .trash import restore_file
    from .db import queue_image_cleanup
    import shutil

    with connect() as db:
        row = db.execute("SELECT * FROM images WHERE id=?", (task["image_id"],)).fetchone()
        locations = [r[0] for r in db.execute("SELECT path FROM import_locations WHERE image_id=? ORDER BY path", (task["image_id"],))]
        urls = [r[0] for r in db.execute("SELECT p.url FROM sources s JOIN posts p ON p.id=s.post_id WHERE s.image_id=? AND p.url IS NOT NULL GROUP BY p.url ORDER BY min(p.id)", (task["image_id"],))]
    if not row:
        raise ValueError("图片记录不存在")
    if not row["hidden"]:
        with connect(True) as db:
            db.execute("UPDATE tasks SET status='done',stage='已恢复',finished_at=statement_timestamp() WHERE id=?", (task["id"],))
        return
    with connect(True) as db:
        db.execute("UPDATE tasks SET stage='查找原文件',total=1 WHERE id=?", (task["id"],))
        db.execute('INSERT INTO pending_restore_checks VALUES(?) ON CONFLICT DO NOTHING', (row['id'],))
    try:
        for path in (DATA / "originals").glob(row["sha256"] + ".*"):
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
                    db.execute("UPDATE tasks SET stage='重新获取原图' WHERE id=?", (task["id"],))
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
            current = db.execute("SELECT * FROM images WHERE id=?", (task["image_id"],)).fetchone()
            if current and current["hidden"]:
                queue_image_cleanup(db, current)
            db.execute('DELETE FROM pending_restore_checks WHERE image_id=?', (row['id'],))


def uses_download_round(task):
    return task['kind'] in DOWNLOAD_KINDS or task.get('subtype') == 'cache_restore'


def claim(kinds=("detect", "rematch", "import", "download", "restore", "monitor", "avatar", "credential_test")):
    with connect(True) as db:
        placeholders = ",".join("?" for _ in kinds)
        compute = {'detect', 'rematch'}
        if set(kinds) <= compute:
            scope, tie_break = COMPUTE, "(t.kind='rematch') DESC,t.id"
        elif compute.isdisjoint(kinds):
            scope, tie_break = f'NOT ({COMPUTE})', 't.queue_rank_at,t.id'
        else:
            scope, tie_break = 'TRUE', "(t.kind='rematch') DESC,CASE WHEN t.kind NOT IN ('detect','rematch') THEN t.queue_rank_at END,t.id"
        eligible = f"""(t.download_platform IS NOT NULL OR t.download_after IS NULL OR t.download_after<=statement_timestamp()) AND {download_accounts.ACCOUNT_READY}
            AND (t.kind NOT IN ('detect','rematch') OR EXISTS(SELECT 1 FROM images i WHERE i.id=t.image_id AND i.hidden=false))
            AND NOT EXISTS (SELECT 1 FROM tasks prior WHERE prior.image_id=t.image_id
                AND prior.status IN ('queued','running') AND prior.id<t.id)
            AND NOT EXISTS (SELECT 1 FROM tasks running WHERE running.image_id=t.image_id AND running.status='running')"""
        task = db.execute(f"""SELECT t.* FROM tasks t WHERE t.status='queued' AND {scope}
            AND t.kind IN ({placeholders}) AND {eligible}
            ORDER BY {priority('t.tier')},{tie_break} LIMIT 1 FOR UPDATE OF t SKIP LOCKED""", kinds).fetchone()
        if task and 'rematch' in kinds and task['tier'] != 'avatar':
            prerequisite = db.execute(f"""SELECT t.* FROM tasks d JOIN tasks t ON t.image_id=d.image_id
                WHERE d.kind='detect' AND d.tier='single' AND d.subtype='highres' AND d.status='queued'
                AND t.kind='rematch' AND t.tier='maintenance' AND t.status='queued' AND t.id<d.id
                AND {eligible} ORDER BY t.id LIMIT 1""").fetchone()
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
            db.execute("""UPDATE tasks SET status='running',rounds=?,round_started_at=statement_timestamp(),
                runtime_seconds=CASE WHEN rounds=0 OR stage='等待重试' THEN 0 ELSE runtime_seconds END,
                started_at=CASE WHEN rounds=0 OR stage='等待重试' THEN statement_timestamp() ELSE started_at END,
                finished_at=NULL,stage=CASE WHEN subtype='cache_restore' THEN '恢复缓存原图' ELSE '下载并导入' END,speed=0,
                done=CASE WHEN rounds=0 THEN 0 ELSE done END,total=0,
                result=CASE WHEN rounds=0 OR result='{}'::jsonb THEN ? ELSE result END WHERE id=?""",
                       (task['rounds'], jsonb(EMPTY_RESULT), task['id']))
            task['_progress'] = RoundProgress.read(db, task['id'])
            return task
        db.execute(
            "UPDATE tasks SET status='running',runtime_seconds=CASE WHEN started_at IS NULL THEN 0 ELSE runtime_seconds END,started_at=coalesce(started_at,statement_timestamp()),finished_at=NULL,stage=?,done=0,speed=0,total=CASE WHEN kind='detect' THEN 1 ELSE 0 END WHERE id=?",
            ("检测人脸" if task["kind"] == "detect" else "开始处理", task["id"]),
        )
        return task


def step():
    task = claim()
    if task is None:
        return False
    execute(task)
    return True


def requeue_round(db, task_id, after=None):
    db.execute("""UPDATE tasks SET status='queued',finished_at=NULL,stage=?,download_after=?,speed=0
        WHERE id=? AND status='running' AND cancel_requested=false""",
        ('等待下载账号恢复' if after is not None else '等待下一轮', after, task_id))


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
        row = db.execute("SELECT cancel_requested FROM tasks WHERE id=? AND rounds=? AND status='running'",
                         (task['id'], task['rounds'])).fetchone()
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
            db.execute('UPDATE tasks SET stalled_rounds=? WHERE id=?', (stalled, task['id']))
            if stalled < STALL_LIMIT:
                requeue_round(db, task['id'], round_pause)
                return
            status, error = 'failed', f'连续 {stalled} 轮没有可恢复的下载进度，请检查网络或来源后重试'
        elif status == 'done' and (error := item_error_summary(db, task['id'])):
            status = 'failed'
        stage = {'done': '已完成', 'cancelled': '已取消', 'failed': '处理失败'}[status]
        db.execute("""UPDATE tasks SET status=?,stage=?,error=?,total=CASE WHEN ?='done' THEN done ELSE total END,
            finished_at=statement_timestamp() WHERE id=?""", (status, stage, error, status, task['id']))
        if task['kind'] == 'monitor':
            from .monitors import finish
            finish(db, task)


def execute(task):
    if uses_download_round(task):
        execute_download(task)
        return True
    try:
        if cancelled(task["id"]):
            raise DetectionCancelled()
        if task["kind"] == "rematch":
            rematch(task)
            return True
        if task["kind"] == "detect":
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
                "UPDATE tasks SET status=CASE WHEN cancel_requested=true THEN 'cancelled' ELSE 'done' END,finished_at=statement_timestamp(),stage=CASE WHEN cancel_requested=true THEN '已取消' ELSE '已完成' END WHERE id=?",
                (task["id"],),
            )
    except download_accounts.AccountPaused as paused:
        with connect(True) as db:
            requeue_round(db, task['id'], paused.until)
            db.execute("UPDATE tasks SET status='cancelled',stage='已取消',finished_at=statement_timestamp() WHERE id=? AND cancel_requested=true", (task['id'],))
    except DetectionCancelled:
        with connect(True) as db:
            db.execute(
                "UPDATE tasks SET status='cancelled',finished_at=statement_timestamp(),stage='已取消' WHERE id=?",
                (task["id"],),
            )
    except Exception as error:
        with connect(True) as db:
            message = (
                str(error) if isinstance(error, ValueError) else type(error).__name__
            )
            db.execute(
                "UPDATE tasks SET status='failed',finished_at=statement_timestamp(),stage='处理失败',error=? WHERE id=?",
                (message, task["id"]),
            )
            if task["kind"] == "detect":
                db.execute(
                    "UPDATE images SET detection='failed',error=? WHERE id=?",
                    (message, task["image_id"]),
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
                db.execute("UPDATE tasks SET result=jsonb_set(result,'{low_water}','true'::jsonb) WHERE id=?", (task['id'],))
                restore_batches.finish_empty(db, batch, low_water=True)
            return
        with connect() as db:
            pending = db.execute('SELECT image_id FROM restore_pending WHERE batch_id=? AND source=? ORDER BY image_id LIMIT 1',
                                 (batch, source)).fetchone()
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
        from .importer import recover_deduplications
        recover_deduplications(stop)
        from .thumbnails import migrate
        from . import display_migration, duplicate_backfill
        backfill = threading.Thread(target=duplicate_backfill.run, args=(stop,), name='duplicate-backfill')
        migration = threading.Thread(target=migrate, args=(stop,), name='thumbnail-migration')
        migration.start()
        displays = threading.Thread(target=display_migration.run, args=(stop,), name='display-migration')
        displays.start()
        backfill.start()
        try:
            run_worker(stop, limits, min_idle)
        finally:
            stop.set()
            backfill.join()
            migration.join()
            displays.join()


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
        db.execute("UPDATE tasks SET runtime_seconds=NULL WHERE status='running'")
        for row in db.execute("SELECT id FROM tasks WHERE (kind IN ('download','monitor') OR subtype='cache_restore') AND status='running' AND cancel_requested=false").fetchall():
            requeue_round(db, row['id'])
        db.execute(
            "UPDATE tasks SET status=CASE WHEN cancel_requested=true THEN 'cancelled' ELSE 'queued' END,stage=CASE WHEN cancel_requested=true THEN '已取消' ELSE '等待处理' END,finished_at=CASE WHEN cancel_requested=true THEN statement_timestamp() ELSE NULL END WHERE status='running'"
        )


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
            for executor, limit, kinds in (
                (compute, concurrency, ("detect", "rematch")),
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
