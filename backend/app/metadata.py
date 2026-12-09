"""Lightweight metadata shared by extraction and import."""
from datetime import datetime, timezone
import re
from urllib.parse import urlparse

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert

from . import schema as model


def validate_url(value):
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError:
        return False
    if parsed.scheme != "https" or parsed.username or parsed.password or port:
        return False
    host = (parsed.hostname or "").lower()
    return host in (
        "instagram.com",
        "www.instagram.com",
        "x.com",
        "www.x.com",
        "twitter.com",
        "www.twitter.com",
    ) and bool(parsed.path.strip("/"))


def post_identity(platform, url):
    if platform not in ('x', 'instagram') or not validate_url(url or ''):
        return None
    parsed = urlparse(url)
    host = parsed.hostname.removeprefix('www.')
    pattern = r'/(?:[^/]+/status|i/web/status)/(\d+)(?:/.*)?' if platform == 'x' else r'/(?:p|reel|tv)/([A-Za-z0-9_-]+)(?:/.*)?'
    if host not in ({'x.com', 'twitter.com'} if platform == 'x' else {'instagram.com'}):
        return None
    match = re.fullmatch(pattern, parsed.path)
    return match[1] if match else None


def metadata(raw, filename):
    platform = raw.get("category", raw.get("platform", ""))
    platform = "x" if platform in ("twitter", "x") else platform
    if platform not in ("instagram", "x"):
        raise ValueError("无法识别 metadata 平台")
    explicit_author = raw.get("author") or raw.get("owner")
    collector = raw.get("user") or {}
    user = explicit_author or collector
    if isinstance(user, dict):
        author = (
            (user.get("username") or user.get("name"))
            if platform == "instagram"
            else user.get("screen_name") or user.get("name")
        )
    else:
        author = user
    if not explicit_author:
        if platform == "instagram":
            # gallery-dl's username/fullname are the post owner. `user` is
            # the monitored account and may be an Instagram coauthor.
            author = raw.get("username") or author
        else:
            author = raw.get("username") or author
    author_name = raw.get("author_name")
    if isinstance(user, dict) and explicit_author:
        author_name = author_name or (
            user.get("full_name") or user.get("fullname")
            if platform == "instagram"
            else user.get("nick") or (user.get("name") if user.get("screen_name") else None)
        )
    if platform == "instagram":
        author_name = author_name or raw.get("fullname") or raw.get("full_name")
    author_name = author_name.strip() if isinstance(author_name, str) else None
    coauthors = None
    if platform == "instagram" and "coauthors" in raw:
        coauthors = []
        seen = set()
        for coauthor in raw.get("coauthors") or []:
            if not isinstance(coauthor, dict):
                continue
            username = str(coauthor.get("username") or "").strip()
            key_username = username.casefold()
            if not username or key_username in seen:
                continue
            seen.add(key_username)
            full_name = coauthor.get("full_name") or coauthor.get("fullname")
            coauthors.append({
                "username": username,
                "full_name": full_name.strip() if isinstance(full_name, str) and full_name.strip() else None,
            })
    key = str(
        raw.get("tweet_id")
        or raw.get("post_id")
        or raw.get("post_shortcode")
        or raw.get("shortcode")
        or raw.get("id")
        or ""
    )
    date = raw.get("date") or raw.get("published_at") or raw.get("timestamp")
    if isinstance(date, (float, int)):
        date = datetime.fromtimestamp(date, timezone.utc)
    elif date:
        date = datetime.fromisoformat(str(date).replace("Z", "+00:00"))
    if date:
        date = (
            date.replace(tzinfo=date.tzinfo or timezone.utc)
            .astimezone(timezone.utc)
            .strftime("%Y-%m-%dT%H:%M:%SZ")
        )
    url = raw.get("post_url") or raw.get("url")
    if not url or not validate_url(url):
        url = (
            f"https://x.com/{author}/status/{key}"
            if platform == "x" and author and key
            else f"https://www.instagram.com/p/{raw.get('post_shortcode') or raw.get('shortcode')}/"
            if raw.get("post_shortcode") or raw.get("shortcode")
            else None
        )
    text_fields = [raw.get("post_text"), raw.get("content") if platform == "x" else raw.get("description")]
    if platform == "x":
        details = raw.get("details") or {}
        text_fields.extend([
            details.get("full_text") if isinstance(details, dict) else None,
            raw.get("full_text"), raw.get("text"),
        ])
    text = next((value for value in text_fields if isinstance(value, str) and value.strip()), None)
    discovery = []
    if platform == 'x':
        if raw.get('subcategory') == 'reposts' or raw.get('via_retweet') or raw.get('retweet_id') not in (None, 0, '', '0'):
            discovery.append('retweets')
        if raw.get('quote_id') not in (None, 0, '', '0') or raw.get('via_quote'):
            discovery.append('quoted')
    elif raw.get('subcategory') in ('tagged', 'reposts'):
        discovery.append(raw['subcategory'])
    return dict(
        discovery=discovery,
        platform=platform,
        key=key or "incomplete:" + filename,
        author=author,
        author_name=author_name or None,
        date=date,
        url=url,
        text=text if isinstance(text, str) else None,
        media=str(raw.get("num") or raw.get("media_id") or filename),
        collected=raw.get("collected_account")
        or (
            (raw.get("user") or {}).get("name")
            if isinstance(raw.get("user"), dict)
            else None
        ),
        coauthors=coauthors,
    )


def source_image(db, meta):
    return db.execute(
        sa.select(model.Image)
        .select_from(model.Source)
        .join(model.Post, model.Post.id == model.Source.post_id)
        .join(model.Image, model.Image.id == model.Source.image_id)
        .where(
            model.Post.platform == meta['platform'],
            model.Post.post_key == meta['key'],
            model.Source.media_key == meta['media'],
        ),
    ).fetchone()


def publisher_blocked(db, meta):
    author = meta.get('author')
    if not author:
        post = db.execute(sa.select(model.Post.author).where(model.Post.platform == meta['platform'], model.Post.post_key == meta['key'])).fetchone()
        if not post or not post['author']:
            return False
        author = post['author']
    row = db.execute(sa.select(model.PublisherRule.blocked).where(model.PublisherRule.platform == meta['platform'], model.PublisherRule.username == author.lower())).fetchone()
    if not row:
        return False
    blocked = row[0]
    return 'all' in blocked or not set(blocked).isdisjoint(meta.get('discovery', ()))


def save_source(db, image_id, meta):
    post = pg_insert(model.Post).values(platform=meta['platform'], post_key=meta['key'], author=meta['author'],
        author_name=meta['author_name'], published_at=meta['date'], url=meta['url'], post_text=meta['text'],
        collected_account=meta['collected'], coauthors=meta.get('coauthors'))
    incoming = post.excluded
    updates = {key: sa.func.coalesce(incoming[key], getattr(model.Post, key)) for key in ('author', 'published_at', 'url', 'coauthors')}
    updates['author_name'] = sa.case((sa.func.lower(incoming.author) != sa.func.lower(model.Post.author), incoming.author_name),
                                     else_=sa.func.coalesce(incoming.author_name, model.Post.author_name))
    updates['post_text'] = sa.func.coalesce(sa.func.nullif(incoming.post_text, ''), model.Post.post_text)
    post_id = db.connection.scalar(post.on_conflict_do_update(index_elements=[model.Post.platform, model.Post.post_key],
                                                              set_=updates).returning(model.Post.id))
    db.execute(pg_insert(model.Source).values(image_id=image_id, post_id=post_id, media_key=meta['media']).on_conflict_do_nothing())


def in_date_range(meta, start=None, end=None):
    return not ((start or end) and not meta["date"]) and not (
        meta["date"] and ((start and meta["date"] < start) or (end and meta["date"] >= end))
    )
