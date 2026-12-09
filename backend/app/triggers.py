from .task_queue import NEXT_RANK


def install(connection):
    def trigger(name, table, event, body):
        connection.exec_driver_sql(f"""CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN {body} END
            $$""")
        connection.exec_driver_sql(f'CREATE TRIGGER {name} {event} ON {table} FOR EACH ROW EXECUTE FUNCTION {name}()')

    trigger('task_rank', 'tasks', 'BEFORE INSERT', f"""
        IF NEW.queue_rank_at IS NULL AND NEW.status='queued' THEN NEW.queue_rank_at := {NEXT_RANK}; END IF;
        RETURN NEW;""")
    trigger('task_tier', 'tasks', 'AFTER INSERT', """
        IF NEW.tier IS NULL THEN
            UPDATE tasks SET tier=CASE NEW.subtype WHEN 'avatar' THEN 'avatar' WHEN 'post' THEN 'single'
                WHEN 'trash_restore' THEN 'single' WHEN 'cache_restore' THEN 'maintenance'
                WHEN 'highres' THEN 'single' WHEN 'all_faces' THEN 'single' WHEN 'unknown' THEN 'maintenance'
                WHEN 'monitor_scheduled' THEN 'scheduled' WHEN 'monitor_now' THEN 'scheduled' ELSE 'bulk' END
            WHERE id=NEW.id;
        END IF;
        RETURN NULL;""")
    trigger('task_runtime', 'tasks', 'BEFORE UPDATE OF status', """
        IF OLD.status='running' AND NEW.status!='running' AND OLD.runtime_seconds IS NOT NULL THEN
            NEW.runtime_seconds := OLD.runtime_seconds + greatest(0, trunc(extract(epoch FROM statement_timestamp()
                - coalesce(OLD.round_started_at,OLD.started_at)::timestamptz)));
        END IF;
        RETURN NEW;""")
    trigger('task_cleanup', 'tasks', 'AFTER UPDATE OF status', """
        IF (NEW.kind IN ('download','monitor') OR NEW.subtype='cache_restore') AND NEW.status IN ('done','cancelled','failed') THEN
            DELETE FROM download_ready WHERE task_id=NEW.id;
            DELETE FROM download_parts WHERE task_id=NEW.id;
            DELETE FROM download_cursors WHERE task_id=NEW.id;
            DELETE FROM download_item_errors WHERE task_id=NEW.id;
            DELETE FROM download_items WHERE task_id=NEW.id AND (NEW.status='done' OR NEW.kind='monitor');
        END IF;
        IF NEW.kind='import' AND NEW.status='done' THEN DELETE FROM directory_items WHERE task_id=NEW.id; END IF;
        RETURN NULL;""")
    trigger('duplicate_visibility', 'images', 'AFTER INSERT OR UPDATE OF hidden', """
        IF TG_OP='INSERT' THEN
            IF NEW.hidden=false AND EXISTS(SELECT 1 FROM duplicate_backfill) THEN
                INSERT INTO duplicate_backfill(image_id) VALUES(NEW.id) ON CONFLICT DO NOTHING;
            END IF;
        ELSIF NEW.hidden!=OLD.hidden THEN
            DELETE FROM duplicate_backfill WHERE image_id=NEW.id;
            IF NEW.hidden=false THEN INSERT INTO duplicate_backfill(image_id) VALUES(NEW.id); END IF;
        END IF;
        RETURN NULL;""")
    trigger('hidden_restore_check', 'images', 'AFTER UPDATE OF hidden', """
        IF OLD.hidden=false AND NEW.hidden=true THEN
            INSERT INTO pending_restore_checks(image_id) VALUES(NEW.id) ON CONFLICT DO NOTHING;
        END IF;
        RETURN NULL;""")
    trigger('expire_media_cache_activity', 'media_cache_activity', 'AFTER INSERT', """
        DELETE FROM media_cache_activity WHERE minute<=NEW.minute-1440;
        RETURN NULL;""")
    trigger('post_embed', 'posts', 'BEFORE INSERT OR UPDATE OF platform,url', """
        NEW.embed_id := CASE NEW.platform
            WHEN 'x' THEN substring(NEW.url FROM '(?i)^https://(?:www\\.)?(?:x|twitter)\\.com(?::0)?/(?:[^/?#]+/status|i/web/status)/([0-9]+)(?:[/?#].*|$)')
            WHEN 'instagram' THEN substring(NEW.url FROM '(?i)^https://(?:www\\.)?instagram\\.com(?::0)?/(?:p|reel|tv)/([A-Za-z0-9_-]+)(?:[/?#].*|$)')
        END;
        RETURN NEW;""")

    for table, columns, groups in (
        ('images', ('group_id', 'file_size', 'hidden', 'detection'), 'SELECT {row}.group_id'),
        ('sources', ('image_id', 'post_id'), 'SELECT group_id FROM images WHERE id={row}.image_id'),
        ('faces', ('image_id', 'person_id', 'ignored', 'locked', 'embedding', 'candidates'),
         'SELECT group_id FROM images WHERE id={row}.image_id'),
        ('feedback', ('image_id', 'status'), 'SELECT group_id FROM images WHERE id={row}.image_id'),
        ('posts', ('author', 'published_at', 'url'),
         'SELECT i.group_id FROM sources s JOIN images i ON i.id=s.image_id WHERE s.post_id={row}.id'),
    ):
        def mark(row):
            return f'INSERT INTO dirty_groups {groups.format(row=row)} ON CONFLICT DO NOTHING;'

        trigger(f'dirty_{table}_insert', table, 'AFTER INSERT', mark('NEW') + ' RETURN NULL;')
        trigger(f'dirty_{table}_delete', table, 'BEFORE DELETE', mark('OLD') + ' RETURN OLD;')
        changes = ' OR '.join(f'OLD.{column} IS DISTINCT FROM NEW.{column}' for column in columns)
        trigger(f'dirty_{table}_update', table, f'AFTER UPDATE OF {",".join(columns)}',
                f'IF {changes} THEN {mark("OLD")} {mark("NEW")} END IF; RETURN NULL;')
