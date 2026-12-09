import re
from datetime import timezone
from email.utils import format_datetime
from html import escape
from urllib.parse import quote, urlencode
from xml.etree import ElementTree as XML

import sqlalchemy as sa

from . import list_queries, thumbnails
from .schema import Image, Post, PublicGroup, PublicGroupPerson, PublicGroupPost, Source
from .metadata import validate_url


RSS_PATH = '/api/v1/gallery/rss.xml'
FILTERS = ('people', 'match', 'publishers', 'start', 'end', 'include_no_faces')


def query(params, **extra):
    values = {key: params[key] for key in FILTERS if params.get(key)}
    if values.get('match') == 'any':
        values.pop('match')
    if values.get('include_no_faces') == 'false':
        values.pop('include_no_faces')
    encoded = urlencode(values | extra)
    return '?' + encoded if encoded else ''


def post_key(row):
    return f"{row['platform']}:{row['embed_id'] or 'record:' + str(row['id'])}"


def find_post(db, key):
    platform, _, identity = key.partition(':')
    if platform not in ('x', 'instagram'):
        return None
    if identity.startswith('record:'):
        try:
            identifier = int(identity[7:])
        except ValueError:
            return None
        if not 0 < identifier < 2**63:
            return None
        condition = sa.and_(Post.embed_id.is_(None), Post.id == identifier)
    else:
        condition = Post.embed_id == identity
    links = sa.select(PublicGroupPost.post_id).where(PublicGroupPost.post_id == Post.id)
    return db.execute(sa.select(Post.id).where(Post.platform == platform, condition, links.exists()).order_by(Post.id).limit(1)).fetchone()


def picture_rows(db, post_ids, conditions=(), *, include_trashed=False):
    seeds = sa.select(Post.id, Post.platform, Post.embed_id).where(Post.id.in_(post_ids)).cte('seeds')
    aliases = sa.union_all(sa.select(seeds.c.id.label('root'), seeds.c.id).where(seeds.c.embed_id.is_(None)),
                           sa.select(seeds.c.id, Post.id).join(Post, sa.and_(Post.platform == seeds.c.platform, Post.embed_id == seeds.c.embed_id))).cte('aliases')
    selected = sa.case((Image.hidden, Image.id), else_=PublicGroup.representative).label('selected_id')
    eligible = sa.or_(Image.hidden, PublicGroup.representative.is_not(None)) if include_trashed else ~Image.hidden
    pictures = (sa.select(aliases.c.root, selected, sa.func.min(Source.id).label('position')).select_from(aliases)
                .join(Post, Post.id == aliases.c.id).join(Source, Source.post_id == Post.id).join(Image, Image.id == Source.image_id)
                .join(PublicGroup, PublicGroup.group_id == Image.group_id, isouter=include_trashed)
                .where(eligible, Image.detection == 'done', Post.author.is_not(None), Post.published_at.is_not(None), Post.url.is_not(None), *conditions)
                .group_by(aliases.c.root, selected).subquery())
    rows = db.execute(sa.select(pictures.c.root, Image).join(Image, Image.id == pictures.c.selected_id).order_by(pictures.c.root, pictures.c.position))
    chosen = {}
    for row in rows:
        key = row['root'], row['group_id']
        if not row['hidden'] or (key not in chosen and thumbnails.available(row)):
            chosen[key] = row
    return chosen.values()


def hydrate(db, post_ids, media_urls, gallery_labels, people=(), match='any', source=None, include_no_faces=True, *, include_trashed=False):
    if not post_ids:
        return []
    posts = {}
    for row in db.execute(sa.select(Post).where(Post.id.in_(post_ids))):
        posts[row['id']] = {name: row[name] for name in ('id', 'platform', 'url', 'author', 'author_name', 'published_at', 'post_text')}
        posts[row['id']].update(key=post_key(row), coauthors=row['coauthors'] or [], images=[])
    conditions = list(source.conditions()) if source else []
    if people:
        conditions.append(PublicGroup.group_id.in_(list_queries.matching_groups(PublicGroupPerson, people, match)))
    elif not include_no_faces:
        conditions.append(PublicGroup.has_face)
    rows = picture_rows(db, post_ids, conditions, include_trashed=include_trashed)
    labels = gallery_labels(db, list({row['id'] for row in rows if not row['hidden']})) if rows else {}
    for row in rows:
        post = posts[row['root']]
        if row['hidden']:
            urls = dict(image_url=None, thumbnail_url=f"/api/v1/posts/{quote(post['key'], safe=':')}/thumbnails/{row['group_id']}")
        else:
            urls = media_urls(row)
        post['images'].append(dict(id=row['group_id'], width=row['width'], height=row['height'],
            image_url=urls['image_url'], thumbnail_url=urls['thumbnail_url'], people=labels.get(row['id'], [])))
    return [posts[identifier] for identifier in post_ids]


def render_feed(title, origin, params, posts):
    suffix = query(params)
    root = XML.Element('rss', version='2.0', attrib={'xmlns:atom': 'http://www.w3.org/2005/Atom'})
    channel = XML.SubElement(root, 'channel')
    def text(parent, name, value, **attrs):
        XML.SubElement(parent, name, attrs).text = value
    text(channel, 'title', title)
    text(channel, 'link', origin + '/' + suffix)
    text(channel, 'description', '图库最新帖子')
    XML.SubElement(channel, 'atom:link', href=origin + RSS_PATH + suffix, rel='self', type='application/rss+xml')
    for post in posts:
        item = XML.SubElement(channel, 'item')
        url = origin + '/posts/' + quote(post['key'], safe=':')
        text(item, 'guid', url, isPermaLink='false')
        text(item, 'link', url + suffix)
        author = '@' + post['author'].lstrip('@')
        label = f"{post['author_name']} ({author})" if post['author_name'] else author
        text(item, 'title', label + ' 的帖子')
        stamp = post['published_at'].astimezone(timezone.utc)
        text(item, 'pubDate', format_datetime(stamp, usegmt=True))
        publisher = origin + '/?' + urlencode({'publishers': post['platform'] + ':' + post['author']})
        content = [f'<p><a href="{escape(publisher)}">{escape(label)}</a></p>']
        if post['post_text']:
            content.append('<p>' + '<br>'.join(map(escape, post['post_text'].splitlines())) + '</p>')
        for image in post['images']:
            names = '、'.join(person['name'] for person in image['people']) or '照片'
            photo = origin + '/' + query(params, photo=image['id'])
            content.append(f'<p><a href="{escape(photo)}"><img src="{escape(origin + image["image_url"])}" alt="{escape(names)}"></a><br>{escape(names)}</p>')
        if validate_url(post['url']):
            content.append(f'<p><a href="{escape(post["url"])}">打开原帖</a></p>')
        text(item, 'description', ''.join(content))
    xml = XML.tostring(root, encoding='unicode', xml_declaration=True)
    return re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]', '', xml)
