"""On-demand media leases and filesystem-local eviction for active library photos."""
import fcntl
import hashlib
import heapq
import logging
import math
import os
import re
import shutil
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

import sqlalchemy as sa

from . import schema as model
from .database import lock_unavailable
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone
from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import chain
from pathlib import Path

from PIL import Image, ImageOps

from . import db as storage, thumbnails
from .cache_status import Cleanup, Evictions, count_activity, record
from .security import download_url
from .download_accounts import AccountPaused, recovery_accounts
from .restore_batches import record_item

FOLDERS = {'image': 'images', 'original': 'originals'}
PRIVATE_FIELDS = {'image_used', 'original_used', 'image_evicted', 'original_evicted', 'cache_retry_at', 'original_failures', 'original_lost', 'thumbnail_format', 'display_mode'}
LOST_AFTER = 12
DAY = 86400
COPY_COST = 1
ENCODE_COST = 2
DOWNLOAD_COST = 40
logger = logging.getLogger(__name__)
RECOVERY_WORKERS = 2
pool = ThreadPoolExecutor(max_workers=RECOVERY_WORKERS, thread_name_prefix='media-cache')
pending = {}
pending_lock = threading.Lock()


class Unavailable(Exception):
    def __init__(self, message, *, retry_at=0):
        super().__init__(message)
        self.retry_after = max(1, math.ceil((retry_at - datetime.now(timezone.utc)).total_seconds())) if retry_at else 10


class SourceUnavailable(Exception):
    pass


class ReserveReached(Exception):
    pass


def require_space(folder, reserve, size):
    if reserve is not None:
        remaining = free_bytes(folder)
        if remaining <= reserve or remaining - size < reserve:
            raise ReserveReached


class StaleRecovery(Exception):
    pass


def file_signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def stamp(path):
    try:
        return file_signature(path.stat())
    except FileNotFoundError:
        return None


def matches_original(path, digest, *, excluding=None):
    try:
        return path.is_file() and (excluding is None or not path.samefile(excluding)) and storage.file_hash(path) == digest
    except OSError as error:
        logger.warning('Cannot verify recovery source %s: %s', path, error)
        return False


def watermarks():
    values = [os.getenv('MEDIA_CACHE_' + suffix + '_FREE_GIB', '') for suffix in ('LOW', 'TARGET')]
    if not any(values):
        return None
    try:
        low, target = [int(float(value) * 2**30) for value in values]
        if 0 < low < target:
            return low, target
    except (ValueError, OverflowError):
        pass
    raise ValueError('MEDIA_CACHE_LOW_FREE_GIB and MEDIA_CACHE_TARGET_FREE_GIB must satisfy 0 < low < target')


def min_idle_seconds():
    value = os.getenv('MEDIA_CACHE_MIN_IDLE_HOURS') or '24'
    try:
        seconds = float(value) * 3600
        if math.isfinite(seconds) and seconds >= 0:
            return seconds
    except ValueError:
        pass
    raise ValueError('MEDIA_CACHE_MIN_IDLE_HOURS must be a finite non-negative number')


def physical_variant(row, variant):
    return 'original' if variant == 'image' and row['display_mode'] == 'original' else variant


def asset_path(row, variant):
    variant = physical_variant(row, variant)
    name = row['filename' if variant == 'image' else 'original_filename']
    if not name or '/' in name or name in ('.', '..'):
        return None
    return storage.DATA / FOLDERS[variant] / name


def locations(db, row):
    from .importer import IMPORT
    for relative, in db.execute(sa.select(model.ImportLocation.path).where(model.ImportLocation.image_id == row['id']).order_by(model.ImportLocation.path)):
        try:
            path = (IMPORT / relative).resolve()
            if path.is_relative_to(IMPORT) and path.is_file():
                yield relative, path
        except (OSError, RuntimeError) as error:
            logger.warning('Cannot inspect import location %s: %s', relative, error)


def post_urls(db, row):
    for (url,) in db.execute(
        sa.select(model.Post.url)
        .select_from(model.Source)
        .join(model.Post, model.Post.id == model.Source.post_id)
        .where(model.Source.image_id == row['id'], model.Post.url.is_not(None))
        .distinct()
        .order_by(model.Post.url)
    ):
        try:
            platform, canonical = download_url(url)
        except ValueError:
            continue
        if (platform == 'x' and '/status/' in canonical) or (platform == 'instagram' and re.search(r'instagram\.com/(p|reel|tv)/', canonical)):
            yield canonical


def active(db, identifier):
    row = db.execute(sa.select(model.Image).where(model.Image.id == identifier, model.Image.hidden.is_(False))).fetchone()
    if row is None:
        raise FileNotFoundError(identifier)
    return row


def check_snapshot(db, row):
    latest = active(db, row['id'])
    if any(latest[key] != row[key] for key in ('filename', 'original_filename', 'sha256', 'image_sha256', 'display_mode',
                                               'image_evicted', 'original_evicted', 'original_lost', 'original_failures')):
        raise StaleRecovery


@contextmanager
def staged_asset(row, variant):
    target = asset_path(row, variant)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=f'.cache-stage-{row["id"] % 256}-', delete=False) as stream:
        temporary = Path(stream.name)
    try:
        yield temporary
    finally:
        temporary.unlink(missing_ok=True)


def publish(row, variant, before, *, temporary=None, digest=None, original_stamp=None, round_task=None):
    target = asset_path(row, variant)
    def validate(db, expected):
        check_snapshot(db, row)
        if stamp(target) != expected or (original_stamp and stamp(asset_path(row, 'original')) != original_stamp):
            raise StaleRecovery
    if temporary:
        with temporary.open('rb') as stream:
            os.fsync(stream.fileno())
        with storage.connect(True) as db:
            validate(db, before)
            temporary.replace(target)
            before = stamp(target)
        directory = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    with storage.connect(True) as db:
        validate(db, before)
        if variant == 'original':
            db.execute(
                sa.update(model.Image)
                .values(
                    original_evicted=False,
                    original_used=time.time(),
                    original_failures=0,
                    original_lost=False,
                    cache_retry_at=None,
                )
                .where(model.Image.id == row['id'])
            )
        else:
            db.execute(sa.update(model.Image).values(image_evicted=False, image_used=time.time(), display_sha256=digest).where(model.Image.id == row['id']))
        if temporary is not None:
            count_activity(db, time.time(), variant, recoveries=1)
        if round_task and '_restore_batch' in round_task:
            record_item(db, round_task, row['id'], 'restored')


def install_original(row, source, before, reserve=None, round_task=None):
    with staged_asset(row, 'original') as temporary:
        digest = hashlib.sha256()
        try:
            stream = source.open('rb')
        except OSError as error:
            raise SourceUnavailable from error
        with stream, temporary.open('wb') as destination:
            if reserve is not None:
                require_space(temporary.parent, reserve, os.fstat(stream.fileno()).st_size)
            while True:
                try:
                    chunk = stream.read(1024 * 1024)
                except OSError as error:
                    raise SourceUnavailable from error
                if not chunk:
                    break
                require_space(temporary.parent, reserve, len(chunk))
                destination.write(chunk)
                digest.update(chunk)
        if digest.hexdigest() != row['sha256']:
            raise SourceUnavailable('Original SHA-256 mismatch')
        publish(row, 'original', before, temporary=temporary, round_task=round_task)


@recovery_accounts()
def recover_original(row, before, reserve=None, round_task=None):
    from .worker import download_media
    source_filter = round_task.get('_restore_source') if round_task else None
    with storage.connect() as db:
        sources = list(locations(db, row)) if source_filter in (None, 'local') else []
        urls = [url for url in post_urls(db, row) if source_filter is None or download_url(url)[0] == source_filter]
    for _, source in sources:
        try:
            install_original(row, source, before, reserve, round_task)
            return
        except SourceUnavailable:
            continue
    last_error = 'No matching source file'
    for url in urls:
        with tempfile.TemporaryDirectory(dir=storage.DATA / 'downloads', prefix=f'cache-fetch-{row["id"] % 256}-') as temporary:
            attempt = Path(temporary)
            if reserve is not None:
                copies = 2 if device(attempt) == device(storage.DATA / 'originals') else 1
                require_space(attempt, reserve, copies * row['file_size'])
            try:
                kwargs = {'reserve': reserve} if reserve is not None else {}
                directory = download_media(round_task, {'url': url}, attempt, restore_id=row['id'], **kwargs)
            except ValueError as error:
                last_error = str(error)
                continue
            for source in directory.rglob('*'):
                if source.resolve().is_relative_to(directory.resolve()) and matches_original(source, row['sha256']):
                    try:
                        install_original(row, source, before, reserve, round_task)
                        return
                    except SourceUnavailable:
                        continue
    raise SourceUnavailable(last_error)


def stripe_lock(stripe):
    locks = storage.DATA / 'cache-locks'
    locks.mkdir(exist_ok=True)
    return (locks / str(stripe)).open('a')


def cleanup_fetches():
    for folder, prefix in [('downloads', 'cache-fetch-'), *[(folder, '.cache-stage-') for folder in FOLDERS.values()]]:
        for path in (storage.DATA / folder).glob(prefix + '*'):
            match = re.fullmatch(re.escape(prefix) + r'(\d{1,3})-.+', path.name)
            if not match or path.is_symlink():
                continue
            with stripe_lock(int(match[1])) as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue
                if folder == 'downloads' and path.is_dir():
                    shutil.rmtree(path)
                elif folder != 'downloads':
                    path.unlink(missing_ok=True)


def restore_asset(row, variant, reserve=None, round_task=None):
    from .importer import encode_display
    target = asset_path(row, variant)
    before = stamp(target)
    known_hash = row['image_sha256' if variant == 'image' else 'sha256']
    if before and storage.file_hash(target) == known_hash:
        publish(row, variant, before, digest=known_hash, round_task=round_task)
        return
    if reserve is None and (row['original_lost'] or row['cache_retry_at'] and row['cache_retry_at'] > datetime.now(timezone.utc)):
        raise Unavailable('Original lost or in backoff', retry_at=row['cache_retry_at'])
    original = asset_path(row, 'original')
    if original is None:
        raise SourceUnavailable('Missing original filename')
    original_stamp = before if variant == 'original' else stamp(original)
    if variant == 'image' and original_stamp and storage.file_hash(original) == row['sha256']:
        publish(row, 'original', original_stamp)
    else:
        recover_original(row, original_stamp, reserve, round_task)
        if variant == 'original':
            return
        original_stamp = stamp(original)
    with storage.connect() as db:
        latest = active(db, row['id'])
    if not latest['image_evicted'] or any(latest[key] != row[key] for key in ('sha256', 'filename', 'original_filename', 'image_sha256')):
        raise StaleRecovery
    with staged_asset(latest, 'image') as temporary:
        with Image.open(original) as image:
            encode_display(ImageOps.exif_transpose(image), temporary)
        publish(latest, 'image', before, temporary=temporary, digest=storage.file_hash(temporary), original_stamp=original_stamp)


def recover(identifier, variant, *, reserve=None, round_task=None):
    with stripe_lock(identifier % 256) as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with storage.connect() as db:
            row = active(db, identifier)
        variant = physical_variant(row, variant)
        target = asset_path(row, variant)
        if reserve is not None:
            if variant != 'original' or target is None:
                raise FileNotFoundError(identifier)
            if not row['original_evicted'] and not row['original_lost'] and target.is_file():
                return False
            require_space(target.parent, reserve, row['file_size'])
        elif target is None or not row[variant + '_evicted']:
            if target and target.is_file():
                return
            raise FileNotFoundError(identifier)
        try:
            try:
                restore_asset(row, variant, reserve, round_task)
                return True
            except SourceUnavailable as error:
                failures = row['original_failures'] + 1
                lost = failures >= LOST_AFTER
                retry = None if lost else datetime.now(timezone.utc) + timedelta(seconds=60 * 2 ** (failures - 1))
                with storage.connect(True) as db:
                    check_snapshot(db, row)
                    exhausted = not round_task or '_restore_batch' not in round_task or record_item(db, round_task, identifier, 'failed')
                    if exhausted:
                        db.execute(sa.update(model.Image).values(original_failures=failures, original_lost=lost, cache_retry_at=retry).where(model.Image.id == identifier))
                if not exhausted:
                    raise Unavailable('尝试其他原图来源') from error
                logger.warning('Original %s recovery failed (%d attempts, lost=%s): %s', identifier, failures, lost, error)
                raise Unavailable('Original unavailable', retry_at=retry) from error
            except AccountPaused as paused:
                if round_task:
                    raise
                raise Unavailable(str(paused), retry_at=paused.until) from paused
            except (ValueError, OSError) as error:
                retry = datetime.now(timezone.utc) + timedelta(minutes=1)
                with storage.connect(True) as db:
                    check_snapshot(db, row)
                    db.execute(sa.update(model.Image).values(cache_retry_at=retry).where(model.Image.id == identifier))
                raise Unavailable('Media storage unavailable', retry_at=retry) from error
        except StaleRecovery:
            return


def start_recovery(identifier, variant):
    key = (storage.DATA, identifier, variant)
    with pending_lock:
        future = pending.get(key)
        if future is None:
            if len(pending) >= 64:
                return None
            future = pending[key] = pool.submit(recover, identifier, variant)
            owner = True
        else:
            owner = False
    if owner:
        def finished(done):
            with pending_lock:
                if pending.get(key) is done:
                    pending.pop(key)
        future.add_done_callback(finished)
    return future


def prefetch(row, variant):
    variant = physical_variant(row, variant)
    if not row[variant + '_evicted'] or row['original_lost']:
        return None
    path = asset_path(row, variant)
    if path is None or (row['cache_retry_at'] and row['cache_retry_at'] > datetime.now(timezone.utc) and not path.is_file()):
        return None
    future = start_recovery(row['id'], variant)
    if future is not None:
        record_access(row, variant, hit=False)
    return future


def wait_for_recovery(future, identifier, timeout):
    if future is None:
        raise Unavailable('Media recovery queue is full')
    try:
        future.result(timeout=timeout)
    except TimeoutError:
        raise Unavailable('Media recovery is still running') from None
    except FileNotFoundError:
        raise
    except (OSError, SQLAlchemyError) as error:
        logger.warning('Storage unavailable during media recovery for %s: %s', identifier, error)
        raise Unavailable('Media recovery storage unavailable') from error


def record_access(row, variant, *, hit, touch=False):
    now = time.time()
    try:
        with storage.connect(wait=False) as db:
            db.execute(sa.text("SET LOCAL lock_timeout = '25ms'"))
            count_activity(db, now, variant, hits=int(hit), misses=int(not hit))
            if touch and now - (row[variant + '_used'] or 0) >= 1:
                db.execute(
                    sa.update(model.Image)
                    .where(model.Image.id == row['id'], ~model.Image.hidden)
                    .values(
                        {
                            variant
                            + '_used': sa.func.greatest(sa.func.coalesce(getattr(model.Image, variant + '_used'), 0), now)
                        }
                    )
                )
    except DBAPIError as error:
        if not lock_unavailable(error):
            logger.warning('Cannot record media access for %s: %s', row['id'], error)


@contextmanager
def asset(row, variant, *, timeout=None, descriptor=False, recover_missing=True, recovery=None):
    identifier = row['id']
    requested = variant
    if variant == 'thumbnail':
        with storage.connect() as db:
            current = active(db, identifier)
        handle, _ = thumbnails.open_file(current)
        with handle:
            yield Path('/dev/fd') / str(handle.fileno())
        return
    until = None if timeout is None else time.monotonic() + timeout
    missed = recovery is not None
    if missed:
        wait_for_recovery(recovery, identifier, timeout)
    while True:
        with storage.connect() as db:
            row = active(db, identifier)
        variant = physical_variant(row, requested)
        path = asset_path(row, variant)
        if not missed and (path is None or row[variant + '_evicted']):
            record_access(row, variant, hit=False)
            missed = True
        if path is None:
            raise FileNotFoundError(identifier)
        local_display = variant == 'image' and row['image_evicted'] and (not recover_missing or row['original_lost'])
        if row[variant + '_evicted'] and not local_display:
            if not recover_missing:
                raise FileNotFoundError(identifier)
            if row['original_lost'] or (row['cache_retry_at'] and row['cache_retry_at'] > datetime.now(timezone.utc) and not path.is_file()):
                raise Unavailable('Original lost or in backoff', retry_at=row['cache_retry_at'])
            wait_for_recovery(start_recovery(identifier, variant), identifier,
                              None if until is None else max(0, until - time.monotonic()))
            continue
        try:
            handle = path.open('rb')
        except FileNotFoundError:
            if not missed:
                record_access(row, variant, hit=False)
                missed = True
            if local_display:
                raise
            with storage.connect() as db:
                if active(db, identifier)[variant + '_evicted']:
                    continue
            raise
        with handle:
            fcntl.flock(handle, fcntl.LOCK_SH)
            try:
                unchanged = os.path.samestat(os.fstat(handle.fileno()), path.stat())
            except FileNotFoundError:
                unchanged = False
            if not unchanged:
                continue
            if local_display:
                before = file_signature(os.fstat(handle.fileno()))
                if hashlib.file_digest(handle, 'sha256').hexdigest() != row['image_sha256']:
                    raise FileNotFoundError(identifier)
                handle.seek(0)
                try:
                    publish(row, 'image', before, digest=row['image_sha256'])
                except StaleRecovery:
                    continue
            if not missed:
                record_access(row, variant, hit=True, touch=True)
            yield Path('/dev/fd') / str(handle.fileno()) if descriptor else path
            return


def device(path):
    return path.stat().st_dev


def free_bytes(path):
    return shutil.disk_usage(path).free


published = (sa.select(sa.func.max(sa.cast(sa.extract('epoch', model.Post.published_at), sa.BigInteger)))
             .select_from(model.Source).join(model.Post, model.Post.id == model.Source.post_id)
             .where(model.Source.image_id == model.Image.id).scalar_subquery())
EVICTION_ROWS = sa.select(model.Image, published.label('published'), sa.select(model.ImportLocation.image_id).where(
    model.ImportLocation.image_id == model.Image.id).exists().label('has_import')).where(~model.Image.hidden)


@dataclass(frozen=True, order=True)
class Candidate:
    negative_score: float
    cost: int
    identifier: int
    variant: str

    @classmethod
    def ranked(cls, row, variant, used, cost, now):
        published = row['published']
        factor = 1 if published is None else 0.5 + 0.5 * min(1, max(0, (now - published) / (30 * DAY)))
        return cls(-((now - used) / DAY) * factor / cost, cost, row['id'], variant)


def candidates(variants, now, cutoff):
    with storage.connect() as db:
        rows = db.execute(EVICTION_ROWS).fetchall()
    result = []
    for row in rows:
        for variant in variants:
            if variant != physical_variant(row, variant):
                continue
            path = asset_path(row, variant)
            if not path or not re.fullmatch('[a-f0-9]{64}', row['sha256']) or path.stem != row['sha256']:
                continue
            try:
                used = row[variant + '_used'] or path.stat().st_mtime
            except FileNotFoundError:
                continue
            except PermissionError as error:
                logger.warning('Skipping inaccessible cache file %s: %s', path, error)
                continue
            if used <= cutoff and path.is_file():
                # An optimistic cost keeps hashing off the full-library scan. Verify when popped.
                cost = ENCODE_COST if variant == 'image' else COPY_COST if row['has_import'] else DOWNLOAD_COST
                result.append(Candidate.ranked(row, variant, used, cost, now))
    heapq.heapify(result)
    return result


@dataclass(frozen=True)
class EvictionSource:
    cost: int
    url: str | None = None
    path: Path | None = None
    signature: tuple | None = None
    relative: str | None = None

    def unchanged(self):
        from .importer import IMPORT
        if self.relative is not None and (IMPORT / self.relative).resolve() != self.path:
            return False
        return self.path is None or stamp(self.path) == self.signature

    def registered(self, db, row):
        if self.url:
            return self.url in post_urls(db, row)
        return (
            self.relative is None
            or db.execute(
                sa.select(sa.literal(1))
                .select_from(model.ImportLocation)
                .where(model.ImportLocation.image_id == row['id'], model.ImportLocation.path == self.relative)
            ).fetchone()
            is not None
        )


def eviction_proof(db, row, variant, path):
    encoding = ENCODE_COST if variant == 'image' else 0
    failed = row['original_failures'] or row['original_lost']
    if encoding and failed:
        return None
    sources = locations(db, row)
    if encoding:
        sources = chain([(None, asset_path(row, 'original'))], sources)
    for relative, source in sources:
        try:
            before = stamp(source)
        except OSError as error:
            logger.warning('Cannot inspect recovery source %s: %s', source, error)
            continue
        if before and matches_original(source, row['sha256'], excluding=path):
            cost = encoding + (COPY_COST if relative is not None else 0)
            return EvictionSource(cost, path=source, signature=before, relative=relative)
    if not failed and (url := next(post_urls(db, row), None)):
        return EvictionSource(DOWNLOAD_COST + encoding, url=url)


def evict(identifier, variant, volume, now, cutoff, *, queued=None):
    with stripe_lock(identifier % 256) as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        with storage.connect() as db:
            row = db.execute(EVICTION_ROWS.where(model.Image.id == identifier)).fetchone()
            if row is None or variant != physical_variant(row, variant):
                return
            path = asset_path(row, variant)
            if not path or not asset_path(row, 'original'):
                return
            if path.is_symlink() or device(path.parent) != volume or device(path) != volume:
                return
            before = stamp(path)
            proof = eviction_proof(db, row, variant, path)
        if not proof or not proof.unchanged():
            return
        with path.open('rb') as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            info = os.fstat(handle.fileno())
            used = row[variant + '_used'] or info.st_mtime
            if used > cutoff:
                return
            rank = Candidate.ranked(row, variant, used, proof.cost, now)
            if queued is not None and rank != queued:
                return rank
            def eligible(db):
                latest = db.execute(EVICTION_ROWS.where(model.Image.id == identifier)).fetchone()
                return (latest is not None and asset_path(latest, variant) == path and latest['original_filename'] == row['original_filename']
                        and latest['sha256'] == row['sha256'] and latest['image_sha256'] == row['image_sha256']
                        and not ((variant == 'image' or proof.url) and (latest['original_failures'] or latest['original_lost']))
                        and latest['published'] == row['published'] and (latest[variant + '_used'] or info.st_mtime) == used
                        and not path.is_symlink() and stamp(path) == before and os.path.samestat(path.stat(), info)
                        and device(path.parent) == volume and proof.registered(db, latest) and proof.unchanged())
            with storage.connect(True) as db:
                if not eligible(db):
                    return
                db.execute(sa.update(model.Image).where(model.Image.id == identifier).values({variant + '_evicted': True}))
            with storage.connect(True) as db:
                if not active(db, identifier)[variant + '_evicted'] or not eligible(db):
                    return
                path.unlink()
                return (now - used) / DAY, -rank.negative_score


def clean(low, target, min_idle):
    volumes = {}
    for variant, folder in [*FOLDERS.items(), (None, '.')]:
        path = storage.DATA / folder
        try:
            volume = device(path)
        except OSError as error:
            logger.warning('Cannot inspect cache filesystem %s: %s', path, error)
            continue
        root, variants = volumes.setdefault(volume, (path, []))
        if variant:
            variants.append(variant)
    for volume, (root, variants) in volumes.items():
        report = None
        try:
            before = free_bytes(root)
            if before >= low:
                continue
            now = time.time()
            cutoff = now - min_idle
            report = Cleanup(finished_at=now, before_bytes=before, after_bytes=None, target_bytes=target, outcome='error',
                             removals={FOLDERS[key]: Evictions(count=0, min_idle_days=None, min_score=None) for key in variants})
            queue = candidates(variants, now, cutoff) if variants else []
            while queue:
                if device(root) != volume:
                    raise OSError('Cache mount changed')
                if free_bytes(root) >= target:
                    break
                candidate = heapq.heappop(queue)
                identifier, variant = candidate.identifier, candidate.variant
                try:
                    result = evict(identifier, variant, volume, now, cutoff, queued=candidate)
                except FileNotFoundError:
                    continue
                except PermissionError as error:
                    logger.warning('Skipping inaccessible %s for image %s: %s', variant, identifier, error)
                    continue
                if isinstance(result, Candidate):
                    heapq.heappush(queue, result)
                elif result is not None:
                    days, score = result
                    item = report['removals'][FOLDERS[variant]]
                    item['count'] += 1
                    for key, value in [('min_idle_days', days), ('min_score', score)]:
                        item[key] = value if item[key] is None else min(item[key], value)
            if device(root) != volume:
                raise OSError('Cache mount changed')
            remaining = free_bytes(root)
            report.update(after_bytes=remaining, outcome='target' if remaining >= target else 'exhausted')
            if remaining < target:
                logger.warning('Cache filesystem %s has %d bytes free (target %d); no more eligible files', root, remaining, target)
        except (OSError, SQLAlchemyError) as error:
            logger.warning('Stopped cache cleanup on %s: %s', root, error)
        if report is not None:
            report['finished_at'] = time.time()
            try:
                record(f'volume:{volume}', report)
            except (OSError, SQLAlchemyError) as error:
                logger.warning('Could not save cache cleanup report: %s', error)
