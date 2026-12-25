"""Count documents per visual word before looking up postings."""

from alembic import op
import sqlalchemy as sa


revision = '0024'
down_revision = '0023'


def seed_frequencies(connection):
    connection.exec_driver_sql("""
        INSERT INTO duplicate_word_frequencies(word, frequency)
        SELECT word, count(*) FROM duplicate_word_lists
        CROSS JOIN LATERAL (SELECT DISTINCT unnest(words) AS word) w
        GROUP BY word ORDER BY word""")
    connection.exec_driver_sql('ANALYZE duplicate_word_frequencies')


def upgrade():
    op.create_table('duplicate_word_frequencies',
                    sa.Column('word', sa.Integer(), primary_key=True, autoincrement=False),
                    sa.Column('frequency', sa.Integer(), nullable=False))
    # Transition tables include cascaded deletes. Apply net changes in word
    # order so concurrent imports acquire shared word locks in the same order.
    for event in ('insert', 'update', 'delete', 'truncate'):
        name = f'word_frequency_{event}'
        references, changes = [], []
        if event in ('update', 'delete'):
            references.append('OLD TABLE AS removed')
            changes.append('SELECT DISTINCT image_id, unnest(words) AS word, -1 AS delta FROM removed')
        if event in ('insert', 'update'):
            references.append('NEW TABLE AS added')
            changes.append('SELECT DISTINCT image_id, unnest(words) AS word, 1 AS delta FROM added')
        body = 'DELETE FROM duplicate_word_frequencies;'
        if changes:
            body = f"""
                WITH changed AS (
                    INSERT INTO duplicate_word_frequencies AS f(word, frequency)
                    SELECT word, sum(delta) FROM ({' UNION ALL '.join(changes)}) d
                    GROUP BY word HAVING sum(delta) <> 0 ORDER BY word
                    ON CONFLICT (word) DO UPDATE SET frequency=f.frequency + excluded.frequency
                    RETURNING word, frequency
                )
                SELECT array_agg(word) INTO unused FROM changed WHERE frequency=0;
                IF unused IS NOT NULL THEN
                    DELETE FROM duplicate_word_frequencies WHERE word=ANY(unused);
                END IF;"""
        op.execute(f"""CREATE FUNCTION {name}() RETURNS trigger LANGUAGE plpgsql AS $$
            DECLARE unused integer[];
            BEGIN
                {body}
                RETURN NULL;
            END $$""")
        referencing = 'REFERENCING ' + ' '.join(references) if references else ''
        op.execute(f"""CREATE TRIGGER {name} AFTER {event} ON duplicate_word_lists
                       {referencing} FOR EACH STATEMENT EXECUTE FUNCTION {name}()""")
    seed_frequencies(op.get_bind())


def downgrade():
    for event in ('insert', 'update', 'delete', 'truncate'):
        name = f'word_frequency_{event}'
        op.execute(f'DROP TRIGGER {name} ON duplicate_word_lists')
        op.execute(f'DROP FUNCTION {name}()')
    op.drop_table('duplicate_word_frequencies')
