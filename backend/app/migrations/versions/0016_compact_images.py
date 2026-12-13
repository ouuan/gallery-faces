"""Derive media names, display digests and trash state from compact image data."""

from alembic import op

revision = '0016'
down_revision = '0015'


def drop_dependencies():
    for trigger in ('duplicate_visibility', 'dirty_images_update'):
        op.execute(f'DROP TRIGGER {trigger} ON images')
    for index in ('image_pending_backfill', 'image_public_group', 'image_review_group', 'image_trash', 'legacy_display'):
        op.drop_index(index)


def visibility(compact):
    # Virtual generated columns are unavailable on OLD and NEW in triggers.
    column = 'trashed_at' if compact else 'hidden'
    active = 'trashed_at IS NULL' if compact else 'hidden=false'
    changed = f'(OLD.{active}) IS DISTINCT FROM (NEW.{active})'
    op.execute(f"""
        CREATE OR REPLACE FUNCTION duplicate_visibility() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP='INSERT' THEN
                IF NEW.{active} AND EXISTS(SELECT 1 FROM duplicate_backfill) THEN
                    INSERT INTO duplicate_backfill(image_id) VALUES(NEW.id) ON CONFLICT DO NOTHING;
                END IF;
            ELSIF {changed} THEN
                DELETE FROM duplicate_backfill WHERE image_id=NEW.id;
                IF NEW.{active} THEN INSERT INTO duplicate_backfill(image_id) VALUES(NEW.id); END IF;
            END IF;
            RETURN NULL;
        END $$""")
    op.execute(f"""CREATE TRIGGER duplicate_visibility AFTER INSERT OR UPDATE OF {column}
                   ON images FOR EACH ROW EXECUTE FUNCTION duplicate_visibility()""")
    op.execute(f"""
        CREATE OR REPLACE FUNCTION dirty_images_update() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF {changed} OR (OLD.group_id, OLD.file_size, OLD.detection)
                IS DISTINCT FROM (NEW.group_id, NEW.file_size, NEW.detection) THEN
                INSERT INTO dirty_groups VALUES(OLD.group_id), (NEW.group_id) ON CONFLICT DO NOTHING;
            END IF;
            RETURN NULL;
        END $$""")
    op.execute(f"""CREATE TRIGGER dirty_images_update AFTER UPDATE OF group_id,file_size,{column},detection
                   ON images FOR EACH ROW EXECUTE FUNCTION dirty_images_update()""")
    op.execute(f"CREATE INDEX image_public_group ON images(group_id,file_size DESC,id) WHERE {active} AND detection='done'")
    op.execute(f"CREATE INDEX image_review_group ON images(group_id,file_size DESC,id) WHERE {active}")
    op.execute(f"CREATE INDEX legacy_display ON images(id) WHERE display_mode='legacy' AND {active}")


def upgrade():
    drop_dependencies()
    op.drop_index('image_filename')
    op.drop_index('image_image_sha256')
    op.execute("""DO $$
        DECLARE invalid_id bigint;
        BEGIN
            SELECT id INTO invalid_id FROM images WHERE filename <> sha256 || '.jpg'
                OR left(original_filename,length(sha256)) <> sha256 LIMIT 1;
            IF FOUND THEN RAISE EXCEPTION 'Unexpected filename for image %', invalid_id; END IF;
        END $$""")
    # All USING expressions see the old row. Convert the hashes in one table rewrite.
    op.execute("""
        ALTER TABLE images
        DROP filename,
        ALTER original_filename TYPE text USING substr(original_filename,length(sha256)+1),
        ALTER trashed_at TYPE timestamptz USING
            CASE WHEN hidden THEN coalesce(trashed_at,statement_timestamp()) END,
        DROP COLUMN hidden,
        ALTER sha256 TYPE bytea USING decode(sha256,'hex'),
        ALTER image_sha256 TYPE bytea USING CASE WHEN display_mode <> 'original' THEN decode(image_sha256,'hex') END,
        ALTER thumbnail_sha256 TYPE bytea USING decode(thumbnail_sha256,'hex')""")
    op.alter_column('images', 'original_filename', new_column_name='original_extension')
    op.alter_column('images', 'image_sha256', new_column_name='display_sha256')
    op.execute("""
        ALTER TABLE images
        ADD filename text GENERATED ALWAYS AS (encode(sha256,'hex') || '.jpg') VIRTUAL NOT NULL,
        ADD original_filename text GENERATED ALWAYS AS (encode(sha256,'hex') || original_extension) VIRTUAL,
        ADD image_sha256 bytea GENERATED ALWAYS AS
            (CASE WHEN display_mode='original' THEN sha256 ELSE display_sha256 END) VIRTUAL,
        ADD hidden boolean GENERATED ALWAYS AS (trashed_at IS NOT NULL) VIRTUAL NOT NULL""")
    op.execute('CREATE INDEX image_display_sha256 ON images(display_sha256) WHERE display_sha256 IS NOT NULL')
    op.execute('CREATE INDEX image_trash ON images(trashed_at,id) WHERE trashed_at IS NOT NULL')
    op.execute("""CREATE INDEX image_pending_backfill ON images(id) WHERE trashed_at IS NULL AND
        ((display_mode <> 'original' AND display_sha256 IS NULL) OR thumbnail_sha256 IS NULL
         OR original_extension IS NULL)""")
    visibility(True)
    op.execute("ALTER TABLE pending_file_deletions DROP filename, ALTER sha256 TYPE bytea USING decode(sha256,'hex')")


def downgrade():
    op.execute("ALTER TABLE pending_file_deletions ADD filename text, ALTER sha256 TYPE text USING encode(sha256,'hex')")
    op.execute("UPDATE pending_file_deletions SET filename=sha256 || '.jpg'")
    op.execute('ALTER TABLE pending_file_deletions ALTER filename SET NOT NULL')
    drop_dependencies()
    op.drop_index('image_display_sha256')
    op.execute("ALTER TABLE images DROP filename, DROP original_filename, DROP image_sha256, DROP hidden")
    op.execute("""
        ALTER TABLE images
        ADD filename text,
        ALTER original_extension TYPE text USING encode(sha256,'hex') || original_extension,
        ALTER display_sha256 TYPE text USING encode(CASE WHEN display_mode='original' THEN sha256 ELSE display_sha256 END,'hex'),
        ALTER sha256 TYPE text USING encode(sha256,'hex'),
        ALTER thumbnail_sha256 TYPE text USING encode(thumbnail_sha256,'hex'),
        ADD hidden boolean NOT NULL DEFAULT false""")
    op.execute("UPDATE images SET hidden=trashed_at IS NOT NULL, filename=sha256 || '.jpg'")
    op.execute('ALTER TABLE images ALTER filename SET NOT NULL')
    op.alter_column('images', 'original_extension', new_column_name='original_filename')
    op.alter_column('images', 'display_sha256', new_column_name='image_sha256')
    op.execute('CREATE INDEX image_filename ON images(filename)')
    op.execute('CREATE INDEX image_image_sha256 ON images(image_sha256)')
    op.execute('CREATE INDEX image_trash ON images(hidden,trashed_at,id)')
    op.execute("""CREATE INDEX image_pending_backfill ON images(id) WHERE hidden=false AND
        (image_sha256 IS NULL OR thumbnail_sha256 IS NULL OR original_filename IS NULL)""")
    visibility(False)
