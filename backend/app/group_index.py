"""Transactional group indexes shared by the API and worker."""

REVIEW_FLAGS = ('review', 'unknown', 'no_faces', 'failed', 'pending', 'incomplete', 'feedback', 'repeated_person')
REPEATED_PERSON_SQL = '''EXISTS(SELECT 1 FROM faces WHERE image_id=representative AND ignored=false
    AND person_id IS NOT NULL GROUP BY person_id HAVING count(*) > 1 AND bool_or(NOT locked))'''
SCOPES = ('public', 'review')
GAME_FACE_SCORE = '''CASE WHEN length(f.embedding)>0 THEN (SELECT (candidate.value->>'score')::double precision
    FROM jsonb_array_elements(f.candidates) candidate WHERE (candidate.value->>'person_id')::bigint=f.person_id) END'''
GAME_THRESHOLD = "(SELECT CAST(value AS DOUBLE PRECISION) FROM settings WHERE key='face_game_threshold')"
REVIEW_GAME_SCORE = f'coalesce({GAME_FACE_SCORE}, -1)'
MIN_GAME_SCORE = f'''(SELECT min({REVIEW_GAME_SCORE}) FROM faces f WHERE f.image_id=representative
    AND f.ignored=false AND f.person_id IS NOT NULL)'''


def refresh(db):
    if not db.execute('SELECT group_id FROM dirty_groups ORDER BY group_id FOR UPDATE').fetchall():
        return
    from .representatives import complete_source_sql, representative_sql

    for scope in SCOPES:
        for table in (f'{scope}_groups', f'{scope}_group_posts', f'{scope}_group_people'):
            db.execute(f'DELETE FROM {table} WHERE group_id IN (SELECT group_id FROM dirty_groups)')
        public = scope == 'public'
        eligible = "AND i.detection='done' AND p.author IS NOT NULL AND p.published_at IS NOT NULL AND p.url IS NOT NULL" if public else ''
        post_join = 'JOIN posts p ON p.id=s.post_id' if public else ''
        db.execute(f'''INSERT INTO {scope}_group_posts SELECT DISTINCT d.group_id,s.post_id
            FROM dirty_groups d JOIN images i ON i.group_id=d.group_id JOIN sources s ON s.image_id=i.id
            {post_join} WHERE i.hidden=false {eligible}''')
        reps = f'''WITH reps AS MATERIALIZED (SELECT group_id,{representative_sql('d.group_id', public=public)} representative
            FROM dirty_groups d)'''
        if public:
            db.execute(reps + ''' , firsts AS MATERIALIZED (SELECT reps.*,(SELECT p.id FROM public_group_posts link
                JOIN posts p ON p.id=link.post_id WHERE link.group_id=reps.group_id
                ORDER BY p.published_at,p.id LIMIT 1) first_post FROM reps WHERE representative IS NOT NULL)
                INSERT INTO public_groups SELECT firsts.group_id,representative,
                EXISTS(SELECT 1 FROM faces WHERE image_id=representative AND ignored=false)::int,p.id,p.published_at
                FROM firsts JOIN posts p ON p.id=first_post''')
        else:
            db.execute(reps + f''', flags AS MATERIALIZED (SELECT reps.*,i.detection,
                NOT EXISTS(SELECT 1 FROM faces WHERE image_id=representative) AS empty,
                EXISTS(SELECT 1 FROM faces WHERE image_id=representative AND ignored=false AND locked=false) AS unlocked,
                EXISTS(SELECT 1 FROM faces WHERE image_id=representative AND ignored=false AND locked=false AND person_id IS NULL) AS unknown,
                {REPEATED_PERSON_SQL} AS repeated_person,
                {MIN_GAME_SCORE} AS min_game_score,
                NOT EXISTS(SELECT 1 FROM faces WHERE image_id=representative AND ignored=false) AS no_active,
                EXISTS(SELECT 1 FROM images m WHERE m.group_id=reps.group_id AND m.hidden=false AND NOT {complete_source_sql('m')}) AS incomplete,
                EXISTS(SELECT 1 FROM images m JOIN feedback f ON f.image_id=m.id WHERE m.group_id=reps.group_id AND m.hidden=false AND f.status='pending') AS feedback
                FROM reps JOIN images i ON i.id=representative)
                INSERT INTO review_groups(group_id,representative,{','.join(REVIEW_FLAGS)},min_game_score) SELECT group_id,representative,
                (detection IN ('pending','failed') OR empty OR unlocked OR incomplete OR feedback)::int,unknown::int,
                (detection='done' AND no_active)::int,(detection='failed')::int,(detection='pending')::int,incomplete::int,feedback::int,
                repeated_person::int,min_game_score FROM flags''')
        score = f',max({GAME_FACE_SCORE})' if public else ''
        db.execute(f'''INSERT INTO {scope}_group_people SELECT d.group_id,f.person_id{score} FROM dirty_groups d
            JOIN {scope}_groups g ON g.group_id=d.group_id JOIN faces f ON f.image_id=g.representative
            WHERE f.ignored=false AND f.person_id IS NOT NULL GROUP BY d.group_id,f.person_id''')
    db.execute('DELETE FROM dirty_groups')
