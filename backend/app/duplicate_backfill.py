import logging

from . import db as storage, duplicate_index, importer
from .media_cache import Unavailable


def step():
    with storage.connect() as db:
        job = None
        for phase in (0, 1):
            job = db.execute('''SELECT work.phase,images.* FROM duplicate_backfill work JOIN images ON images.id=work.image_id
                WHERE phase=? AND (retry_at IS NULL OR retry_at<=statement_timestamp()) ORDER BY retry_at NULLS FIRST,image_id LIMIT 1''', (phase,)).fetchone()
            if job:
                break
    if not job:
        return False
    identifier, phase = job['id'], job['phase']
    try:
        complete = True
        if phase == 0:
            duplicate_index.features(job, local=True)
        else:
            complete = importer.deduplicate(identifier, local=True)
    except (OSError, Unavailable):
        complete = False
    except Exception:
        logging.getLogger(__name__).exception('Duplicate backfill deferred image %s', identifier)
        complete = False
    with storage.connect(True) as db:
        if not complete:
            db.execute("UPDATE duplicate_backfill SET retry_at=statement_timestamp()+interval '1 hour' WHERE image_id=? AND phase=?", (identifier, phase))
        elif phase == 0:
            db.execute('UPDATE duplicate_backfill SET phase=1,retry_at=NULL WHERE image_id=? AND phase=0', (identifier,))
        else:
            db.execute('DELETE FROM duplicate_backfill WHERE image_id=? AND phase=1', (identifier,))
            db.execute('DELETE FROM pending_deduplications WHERE image_id=?', (identifier,))
    return True


def run(stop):
    while not stop.is_set():
        try:
            worked = duplicate_index.compress_batch()
            worked = step() or worked
        except Exception:
            logging.getLogger(__name__).exception('Could not advance duplicate backfill')
            worked = False
        stop.wait(.05 if worked else 30)
