"""Persist explicit web launches separately from library and IPTV progress."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import re
import sqlite3
import time
from pathlib import Path
from urllib.parse import urlsplit

from services.youtube_playlist import VIDEO_ID_PATTERN


class WebSourceError(ValueError):
    def __init__(self, message, code='invalid_source', status=400):
        super().__init__(message)
        self.code, self.status = code, status


def unavailable(message):
    return WebSourceError(message, 'source_unavailable', 409)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def plain(value, size=240):
    return value.strip()[:size] if isinstance(value, str) else ''


def safe_poster(value):
    url = plain(value, 512)
    if re.fullmatch(r'https://image\.tmdb\.org/t/p/[\w-]+/[\w.-]+|/api/library/posters/image/[\w.-]+', url):
        return url
    return ''


def target_fields(raw):
    media = raw.get('media_type')
    tmdb = str(raw.get('tmdb_id') or '')
    imdb = str(raw.get('imdb_id') or '')
    tmdb = tmdb if re.fullmatch(r'[1-9]\d{0,10}', tmdb) else ''
    imdb = imdb if re.fullmatch(r'tt\d{7,12}', imdb) else ''
    if media not in ('movie', 'tv') or not (tmdb or imdb) or not plain(raw.get('title')):
        raise WebSourceError('A title and valid movie or show identity are required.')
    target = dict(media_type=media, tmdb_id=tmdb, imdb_id=imdb, title=plain(raw['title']),
                  poster_url=safe_poster(raw.get('poster_url')))
    if media == 'tv':
        for key, minimum in [('season_number', 0), ('episode_number', 1)]:
            value = str(raw.get(key, ''))
            if not tmdb or not re.fullmatch(r'0|[1-9]\d{0,5}', value) or int(value) < minimum:
                raise WebSourceError('An exact episode is required.')
            target[key] = int(value)
        target['episode_title'] = plain(raw.get('episode_title'))
    return target


def template_source(config, media, provider_id):
    if media == 'movie':
        return next((s for s in config.get('movie_sources', []) if s['id'] == provider_id), None)
    for s in config.get('providers', []):
        if s['id'] == provider_id:
            return dict(id=s['id'], label=s['label'], url_template=s['tv_url_template'])
    for s in config.get('streamers', []):
        tv = s.get('tv')
        if tv and s['id'] == provider_id:
            return dict(id=s['id'], label=s['label'], url_template=tv['template'], mode=tv['mode'],
                        sandboxed=tv['mode'] == 'embed' and not s.get('legacy'))
    return None


def template_destination(config, target, provider_id):
    source = template_source(config, target['media_type'], provider_id)
    if not source:
        raise unavailable('This saved provider is no longer configured.')
    template = source['url_template']
    mode = source.get('mode', 'embed')
    sandboxed = bool(source.get('sandboxed'))
    if not isinstance(template, str) or mode not in ('embed', 'browser'):
        raise unavailable('The saved provider configuration is invalid.')
    # Substitute only validated public identifiers. The template itself never enters history.
    url = template
    for key in ('imdb_id', 'tmdb_id', 'season_number', 'episode_number'):
        if '{' + key + '}' in url and target.get(key) in (None, ''):
            raise unavailable('This provider requires a missing title identifier.')
        url = url.replace('{' + key + '}', str(target.get(key, '')))
    parts = urlsplit(url)
    if (parts.scheme not in ('http', 'https') or not parts.hostname or parts.username is not None
            or any(c.isspace() or ord(c) < 32 for c in url) or any(c in url for c in '{}\\')):
        raise unavailable('The saved provider URL is invalid.')
    return source, dict(url=url, mode=mode, sandboxed=sandboxed), digest([template, mode, sandboxed])


class WebStreamHistory:
    def __init__(self, root, config, *, youtube=None):
        self.path = Path(root) / 'web-stream-history.sqlite'
        self.config, self.youtube = config, youtube

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("""CREATE TABLE IF NOT EXISTS launches (
                id TEXT PRIMARY KEY, details TEXT NOT NULL, activity REAL NOT NULL, revision INTEGER NOT NULL,
                sequence INTEGER NOT NULL DEFAULT 0, hidden INTEGER NOT NULL DEFAULT 0,
                position INTEGER, duration INTEGER, intent INTEGER NOT NULL)""")
            db.execute('BEGIN IMMEDIATE')
            yield db

    @staticmethod
    def enabled(config, target):
        return config.get('enabled') and (target['media_type'] != 'tv' or config.get('tv_enabled'))

    def details(self, raw):
        target = target_fields(raw)
        config = self.config()
        if not self.enabled(config, target):
            raise unavailable('Web streaming for this title is disabled in Settings.')
        kind = raw.get('kind')
        if kind == 'template':
            provider = plain(raw.get('provider_id'), 100)
            source, dest, stamp = template_destination(config, target, provider)
            if raw.get('template') != source['url_template'] or raw.get('mode', 'embed') != dest['mode']:
                raise unavailable('This provider changed. Open its current entry in Stream.')
            return dict(**target, kind=kind, provider_id=provider, provider_name=source['label'],
                        mode=dest['mode'], stamp=stamp)
        mode = raw.get('mode')
        if target['media_type'] != 'movie':
            raise WebSourceError('An exact movie is required for this source.')
        if kind == 'youtube':
            snap = self.youtube(plain(raw.get('search_id'), 120))
            video = next((v for v in snap.get('candidates', []) if v['video_id'] == raw.get('video_id')), None)
            if (str(snap['movie']['tmdb_id']) != target['tmdb_id'] or not video
                    or not VIDEO_ID_PATTERN.fullmatch(video['video_id']) or mode not in ('browser', 'embed')
                    or (mode == 'embed' and video.get('embeddable') is False)):
                raise WebSourceError('That video is not an eligible result for this movie.')
            return dict(**target, kind=kind, provider_name='YouTube', video_id=video['video_id'],
                        video_title=plain(video['title']), mode=mode)
        raise WebSourceError('Unknown web stream source.')

    @staticmethod
    def identifier(d):
        return digest([d['media_type'], d['tmdb_id'] or d['imdb_id'], d.get('season_number'), d.get('episode_number'),
                       d['kind'], d.get('provider_id'), d.get('stamp'), d.get('video_id'), None, None, d['mode']])

    @staticmethod
    def source(row):
        return dict(type='web', entry_id=row['id'], revision=row['revision'])

    def launch(self, raw):
        d = self.details(raw)
        key = self.identifier(d)
        now = time.time()
        intent = raw.get('intent') or int(now * 1_000_000)
        if type(intent) is not int or not 0 < intent <= (now + 60) * 1_000_000:
            raise WebSourceError('Invalid launch order.')
        with self.transaction() as db:
            old = db.execute('SELECT * FROM launches WHERE id=?', (key,)).fetchone()
            if old and intent <= old['intent']:
                return dict(ignored=True)
            revision = max(int(now * 1_000_000), old['revision'] + 1 if old else 1)
            db.execute("""INSERT INTO launches(id,details,activity,revision,intent) VALUES(?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET details=excluded.details, activity=excluded.activity,
                revision=excluded.revision, intent=excluded.intent, sequence=0, hidden=0,
                position=CASE WHEN hidden OR ? THEN NULL ELSE position END,
                duration=CASE WHEN hidden OR ? THEN NULL ELSE duration END""",
                       (key, json.dumps(d), intent / 1_000_000, revision, intent,
                        raw.get('seekable') is False, raw.get('seekable') is False))
            return dict(source=dict(type='web', entry_id=key, revision=revision), mode=d['mode'])

    def find(self, db, ref, *, visible=True):
        row = db.execute('SELECT * FROM launches WHERE id=?', (plain(ref.get('entry_id'), 64),)).fetchone()
        if not row or (visible and (row['hidden'] or row['revision'] != ref.get('revision'))):
            raise unavailable('This saved stream has changed or was removed. Refresh Continue Watching.')
        return row

    def destination(self, d, config):
        if not self.enabled(config, d):
            raise unavailable('Web streaming for this title is disabled in Settings.')
        if d['kind'] == 'template':
            _, dest, stamp = template_destination(config, d, d['provider_id'])
            if stamp != d['stamp']:
                raise unavailable('This provider has changed since the title was opened.')
            return dest
        if d['kind'] == 'youtube':
            path = 'watch?v=' if d['mode'] == 'browser' else 'embed/'
            return dict(url='https://www.youtube.com/' + path + d['video_id'], mode=d['mode'])
        raise unavailable('This saved web source is no longer supported.')

    def resolve(self, ref):
        with self.transaction() as db:
            row = self.find(db, ref)
            d = json.loads(row['details'])
        dest = self.destination(d, self.config())
        return dict(**dest, title=d['title'], episode_label=self.episode_label(d),
                    position_ms=row['position'], duration_ms=row['duration'])

    def open_saved(self, ref):
        with self.transaction() as db:
            row = self.find(db, ref)
            d = json.loads(row['details'])
            config = self.config()
            self.destination(d, config)
            now = time.time()
            revision = max(int(now * 1_000_000), row['revision'] + 1)
            db.execute('UPDATE launches SET revision=?,intent=?,activity=?,sequence=0 WHERE id=?',
                       (revision, revision, now, row['id']))
            return dict(source=dict(type='web', entry_id=row['id'], revision=revision), mode=d['mode'])

    def hide(self, ref):
        with self.transaction() as db:
            row = self.find(db, ref, visible=False)
            if row['revision'] != ref.get('revision') or row['hidden']:
                return dict(ignored=True)
            db.execute('UPDATE launches SET hidden=1,intent=MAX(intent,?) WHERE id=?', (int(time.time()*1_000_000), row['id']))
            return dict(hidden=True)

    @staticmethod
    def episode_label(d):
        if d['media_type'] != 'tv':
            return ''
        return f"S{d['season_number']:02}E{d['episode_number']:02} {d.get('episode_title', '')}".strip()

    def home_items(self):
        if not self.path.exists():
            return []
        config = self.config()
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            rows = db.execute('SELECT * FROM launches WHERE hidden=0').fetchall()
        items = []
        for row in rows:
            d = json.loads(row['details'])
            if d['kind'] not in ('template', 'youtube') or not self.enabled(config, d):
                continue
            reason = ''
            if d['kind'] == 'template':
                try:
                    self.destination(d, config)
                except (ValueError, KeyError) as error:
                    reason = str(error)
            items.append(dict(media_type=d['media_type'], tmdb_id=d['tmdb_id'], imdb_id=d['imdb_id'], title=d['title'], poster_url=d['poster_url'],
                              provider_name=d['provider_name'], episode_label=self.episode_label(d) or d.get('video_title', ''),
                              source=self.source(row), last_played_at=row['activity'], action='reopen',
                              position_ms=row['position'], duration_ms=row['duration'], available=not reason, unavailable_reason=reason,
                              menu_actions=['remove'], open_mode=d['mode']))
        return items
