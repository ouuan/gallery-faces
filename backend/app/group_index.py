"""Transactional group indexes shared by the API and worker."""

import sqlalchemy as sa

from . import schema as model

REVIEW_FLAGS = ('review', 'unknown', 'no_faces', 'failed', 'pending', 'incomplete', 'feedback', 'repeated_person')
REPEATED_PERSON_SQL = '''EXISTS(SELECT 1 FROM faces WHERE image_id=representative AND ignored=false
    AND person_id IS NOT NULL GROUP BY person_id HAVING count(*) > 1 AND bool_or(NOT locked))'''
SCOPES = ('public', 'review')
GAME_FACE_SCORE = '''CASE WHEN length(f.embedding)>0 THEN (SELECT (candidate.value->>'score')::double precision
    FROM jsonb_array_elements(f.candidates) candidate WHERE (candidate.value->>'person_id')::bigint=f.person_id) END'''
REVIEW_GAME_SCORE = f'coalesce({GAME_FACE_SCORE}, -1)'
MIN_GAME_SCORE = f'''(SELECT min({REVIEW_GAME_SCORE}) FROM faces f WHERE f.image_id=representative
    AND f.ignored=false AND f.person_id IS NOT NULL)'''


def complete_source_sql(image):
    return (
        "EXISTS(SELECT 1 FROM sources s JOIN posts p ON p.id=s.post_id "
        f"WHERE s.image_id={image}.id AND p.author IS NOT NULL "
        "AND p.published_at IS NOT NULL AND p.url IS NOT NULL)"
    )


def representative_sql(group, *, public=False):
    """Arguments are internal SQL expressions, never request values."""
    eligible = " AND r.detection='done' AND " + complete_source_sql("r") if public else ""
    return (
        f"(SELECT r.id FROM images r WHERE r.group_id={group} AND r.hidden=false{eligible} "
        "ORDER BY r.file_size DESC,r.id ASC LIMIT 1)"
    )


def refresh(db):
    locked = db.connection.scalars(sa.select(model.DirtyGroup.group_id).order_by(model.DirtyGroup.group_id).with_for_update()).all()
    if not locked:
        return
    groups = sa.bindparam('groups', locked, type_=sa.ARRAY(sa.BigInteger))

    for scope in SCOPES:
        public = scope == 'public'
        tables = ((model.PublicGroup, model.PublicGroupPost, model.PublicGroupPerson) if public else
                  (model.ReviewGroup, model.ReviewGroupPost, model.ReviewGroupPerson))
        for table in tables:
            db.execute(sa.delete(table).where(table.group_id == sa.any_(groups)))
        image, source, post = model.Image, model.Source, model.Post
        links = sa.select(image.group_id, source.post_id).join(source, source.image_id == image.id).where(
            ~image.hidden, image.group_id == sa.any_(groups))
        if public:
            links = links.join(post, post.id == source.post_id).where(image.detection == 'done', post.author.is_not(None),
                                                                    post.published_at.is_not(None), post.url.is_not(None))
        db.execute(sa.insert(tables[1]).from_select(['group_id', 'post_id'], links.distinct()))
        reps = f'''WITH reps AS MATERIALIZED (SELECT group_id,{representative_sql('d.group_id', public=public)} representative
            FROM unnest(:groups) d(group_id))'''
        if public:
            db.execute(sa.text(reps + ''' , firsts AS MATERIALIZED (SELECT reps.*,(SELECT p.id FROM public_group_posts link
                JOIN posts p ON p.id=link.post_id WHERE link.group_id=reps.group_id
                ORDER BY p.published_at,p.id LIMIT 1) first_post FROM reps WHERE representative IS NOT NULL)
                INSERT INTO public_groups SELECT firsts.group_id,representative,
                EXISTS(SELECT 1 FROM faces WHERE image_id=representative AND ignored=false),p.id,p.published_at
                FROM firsts JOIN posts p ON p.id=first_post''').bindparams(groups))
        else:
            db.execute(sa.text(reps + f''', flags AS MATERIALIZED (SELECT reps.*,i.detection,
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
                (detection IN ('pending','failed') OR empty OR unlocked OR incomplete OR feedback),unknown,
                (detection='done' AND no_active),(detection='failed'),(detection='pending'),incomplete,feedback,
                repeated_person,min_game_score FROM flags''').bindparams(groups))
        score = f',max({GAME_FACE_SCORE})' if public else ''
        db.execute(sa.text(f'''INSERT INTO {scope}_group_people SELECT d.group_id,f.person_id{score} FROM unnest(:groups) d(group_id)
            JOIN {scope}_groups g ON g.group_id=d.group_id JOIN faces f ON f.image_id=g.representative
            WHERE f.ignored=false AND f.person_id IS NOT NULL GROUP BY d.group_id,f.person_id''').bindparams(groups))
    db.execute(sa.delete(model.DirtyGroup).where(model.DirtyGroup.group_id == sa.any_(groups)))
