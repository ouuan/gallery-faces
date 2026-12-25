"""Drop indexes used only by pre-PostgreSQL background migrations."""

from alembic import op


revision = '0025'
down_revision = '0024'


def upgrade():
    op.drop_index('image_jpeg_thumbnail')
    op.drop_index('image_pending_backfill')
    op.drop_index('legacy_display')
    op.drop_index('duplicate_uncompacted')


def downgrade():
    op.execute("CREATE INDEX image_jpeg_thumbnail ON images(id) WHERE thumbnail_format='jpeg'")
    op.execute("""CREATE INDEX image_pending_backfill ON images(id) WHERE trashed_at IS NULL AND
        ((display_mode <> 'original' AND display_sha256 IS NULL) OR thumbnail_sha256 IS NULL
         OR original_extension IS NULL)""")
    op.execute("CREATE INDEX legacy_display ON images(id) WHERE display_mode='legacy' AND trashed_at IS NULL")
    op.execute("CREATE INDEX duplicate_uncompacted ON duplicate_features(image_id) WHERE compressed=false")
