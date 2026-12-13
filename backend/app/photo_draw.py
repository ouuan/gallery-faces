import json
import random
import subprocess
from datetime import date

from fastapi import HTTPException

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import schema as model
from . import face_draw
from .db import connect
from .list_queries import canonical_people_match, gallery_matches


def local_day():
    return date.today()


def linked_image(path, gallery_url, rendered=None):
    with path.open('rb') as source:
        # The pinned source supplies the relations even when the target is a crop on stdin.
        source_path = f'/dev/fd/{source.fileno()}'
        return subprocess.run([
            'exiftool', '-q', '-q', '-api', 'NoDups', f'-XMP-dc:Relation={gallery_url}',
            '-tagsFromFile', source_path, '-+XMP-dc:Relation', '-o', '-', source_path if rendered is None else '-',
        ], input=rendered, pass_fds=(source.fileno(),), stdout=subprocess.PIPE, check=True).stdout


def crop_faces(image_id):
    with connect() as db:
        query = sa.select(model.Face.box, model.Face.person_id).where(model.Face.image_id == image_id, ~model.Face.ignored)
        return [tuple(row) for row in db.execute(query)]


def saved_pick(db, key):
    row = db.execute(sa.select(model.DailyPick.day, model.DailyPick.group_id).where(model.DailyPick.filter_key == key)).fetchone()
    return tuple(row) if row else None


def candidates(db, filters, *, group_id=None, last=None, first=False, first_source=False):
    matches = gallery_matches(*filters, group_id=group_id, first_source=first_source).subquery()
    query = sa.select(model.PublicGroup.group_id, model.PublicGroup.representative).join(matches, matches.c.group_id == model.PublicGroup.group_id)
    if group_id is None:
        query = query.order_by(model.PublicGroup.group_id.is_not_distinct_from(last), sa.func.random())
    if first:
        query = query.limit(1)
    return [tuple(row) for row in db.execute(query)]


def draw(filters, last, *, first_source=False):
    with connect() as db:
        first = candidates(db, filters, last=last, first=True, first_source=first_source)
    if first:
        yield first[0]
        with connect() as db:
            others = candidates(db, filters, last=last, first_source=first_source)
        yield from (candidate for candidate in others if candidate != first[0])


def game_choices(db, face, selected):
    people = dict(db.execute(sa.select(model.Person.id, model.Person.name)))
    answer = face['person_id']
    scope = (set(selected or people) & people.keys()) - {answer}
    ranked = [item['person_id'] for item in sorted(face['candidates'],
              key=lambda item: item['score'], reverse=True) if item['person_id'] in scope]
    count = min(4, len(scope) + 1)
    choices = [answer] if len(scope) < 4 or random.random() >= 0.1 else []
    ranked_slots = max(0, count - 1 - len(choices))
    choices.extend(list(dict.fromkeys(ranked))[:ranked_slots])
    remaining = sorted(scope.difference(choices))
    choices.extend(random.sample(remaining, count - len(choices)))
    return [dict(id=person, name=people[person]) for person in sorted(choices)]


def game_question(filters, last_group, last_face, pin):
    selected = filters[0]
    missing = set()
    for person, group, representative in face_draw.candidates(filters, last_group, last_face):
        if representative in missing:
            continue
        try:
            asset = pin(representative)
        except HTTPException as error:
            if error.status_code == 404:
                missing.add(representative)
                continue
            raise
        with connect(snapshot=True) as db:
            groups = face_draw.group_query(filters, group)
            face = db.execute(sa.select(model.Face, model.Person.name.label('answer_name')).join(model.Person, model.Person.id == model.Face.person_id)
                              .join(model.PublicGroup, model.PublicGroup.representative == model.Face.image_id)
                              .where(model.PublicGroup.group_id.in_(groups), model.Face.image_id == representative,
                                     face_draw.eligible_face, model.Face.person_id == person)
                              .order_by(model.Face.id.is_not_distinct_from(last_face), sa.func.random()).limit(1)).fetchone()
            if face:
                return group, asset, dict(id=face['id'], box=face['box'], revision=face['revision'],
                                          locked=bool(face['locked']), person_id=face['person_id'],
                                          answer_name=face['answer_name']), game_choices(db, face, selected)
    raise HTTPException(404, '当前筛选下没有可出题的人脸')


def history_question(filters, last, pin, cropped):
    if cropped:
        filters = (*filters[:-1], False)
    matches = gallery_matches(*filters, first_source=True).subquery()
    for group, representative in draw(filters, last, first_source=True):
        try:
            asset = pin(representative)
        except HTTPException as error:
            if error.status_code == 404:
                continue
            raise
        with connect(snapshot=True) as db:
            if candidates(db, filters, group_id=group, first_source=True) != [(group, representative)]:
                continue
            box = None
            if cropped:
                query = sa.select(model.Face.box).where(model.Face.image_id == representative, ~model.Face.ignored)
                if filters[0]:
                    query = query.where(model.Face.person_id.in_(filters[0]))
                face = db.execute(query.order_by(sa.func.random()).limit(1)).fetchone()
                if not face:
                    continue
                box = face['box']
            stamp = db.execute(sa.select(model.PublicGroup.stamp).where(model.PublicGroup.group_id == group)).fetchone()[0]
            bounds = db.execute(sa.select(sa.func.min(matches.c.stamp), sa.func.max(matches.c.stamp))).fetchone()
            dates = (value.astimezone().date() for value in (*bounds, stamp))
            earliest, latest, answer = dates
            return group, asset, earliest, latest, answer, box
    raise HTTPException(404, '当前筛选下没有可用于史官测验的照片')


def resolve(key, filters, pin, *, previous=None):
    for _ in range(5):
        with connect(snapshot=True) as db:
            day = local_day()
            saved = saved_pick(db, key) if key is not None else None
            last = saved[1] if saved else previous
            current = candidates(db, filters, group_id=last) if saved and saved[0] == day else []
        if current:
            group, representative = current[0]
            try:
                asset = pin(representative)
            except HTTPException as error:
                if error.status_code != 404:
                    raise
            else:
                with connect(snapshot=True) as db:
                    if (day == local_day() and saved_pick(db, key) == saved and
                            candidates(db, filters, group_id=group) == current):
                        return day, group, asset
                continue

        for group, representative in draw(filters, last):
            if current and (group, representative) == current[0]:
                continue
            try:
                asset = pin(representative)
            except HTTPException as error:
                if error.status_code == 404:
                    continue
                raise

            with connect(key is not None) as db:
                if key is not None and (local_day() != day or saved_pick(db, key) != saved):
                    break
                if candidates(db, filters, group_id=group) != [(group, representative)]:
                    continue
                if key is not None:
                    pick = model.DailyPick
                    if saved is None:
                        claim = pg_insert(pick).values(filter_key=key, day=day, group_id=group).on_conflict_do_nothing()
                    else:
                        claim = (sa.update(pick).where(pick.filter_key == key, pick.day == saved[0], pick.group_id == saved[1])
                                 .values(day=day, group_id=group))
                    if db.connection.scalar(claim.returning(pick.group_id)) is None:
                        break
                return day, group, asset
        else:
            raise HTTPException(404, '当前筛选下没有可展示的照片')
    raise HTTPException(503, '图库正在更新，请稍后重试', headers={'Retry-After': '1'})


def filter_key(people, match, accounts, bounds, include_no_faces):
    match = canonical_people_match(len(people), match)
    publishers = sorted({(platform, str(int(author)) if platform == 'person' else
                          author.translate(_ASCII_LOWER)) for platform, author in accounts})
    bounds = [value.isoformat().replace('+00:00', 'Z') if value else None for value in bounds]
    return json.dumps([people, match, publishers, bounds, include_no_faces and not people], separators=(',', ':'))


_ASCII_LOWER = str.maketrans('ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz')
