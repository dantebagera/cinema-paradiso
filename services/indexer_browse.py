"""Local, disposable snapshots and release facts for Movie Browse Indexers."""
import datetime
import json
import sqlite3
import time
from contextlib import closing
from email.utils import parsedate_to_datetime
from pathlib import Path


def posting_time(value):
    if not value:
        return ''
    try:
        try:
            date = datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        except ValueError:
            date = parsedate_to_datetime(str(value))
        if date.tzinfo is None:
            return ''
        return date.astimezone(datetime.timezone.utc).isoformat(timespec='seconds')
    except (ValueError, TypeError, OverflowError):
        return ''


def record_release(facts, movie_key, variant):
    facts_for_movie = facts.setdefault(movie_key, {'keys': set(), 'posted_at': ''})
    identity = variant.get('info_hash') or variant.get('download_url') or (
        variant.get('indexer', ''), variant.get('title', '')
    )
    facts_for_movie['keys'].add(identity)
    date = posting_time(variant.get('published_at') or variant.get('rss_published_at'))
    facts_for_movie['posted_at'] = max(facts_for_movie['posted_at'], date)


MAX_AGE_MS = 7 * 24 * 60 * 60 * 1000


def read_snapshot(directory, scope, source):
    path = Path(directory) / 'indexer-browse.sqlite'
    if not path.is_file():
        return None
    with closing(sqlite3.connect(path)) as db:
        row = db.execute(
            'SELECT payload FROM snapshots WHERE scope=? AND source=? AND checked_at>=?',
            (scope, source, int(time.time() * 1000) - MAX_AGE_MS),
        ).fetchone()
    return json.loads(row[0]) if row else None


def save_snapshot(directory, scope, source, started, snapshot):
    Path(directory).mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(Path(directory) / 'indexer-browse.sqlite')) as db, db:
        db.execute('''CREATE TABLE IF NOT EXISTS snapshots (
            scope TEXT, source TEXT, started INTEGER, checked_at INTEGER, payload TEXT,
            PRIMARY KEY(scope, source))''')
        db.execute('''INSERT INTO snapshots VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(scope, source) DO UPDATE SET started=excluded.started,
            checked_at=excluded.checked_at, payload=excluded.payload WHERE excluded.started >= snapshots.started''',
            (scope, source, started, snapshot['checked_at'], json.dumps(snapshot, separators=(',', ':'))))
        db.execute('DELETE FROM snapshots WHERE checked_at < ?', (snapshot['checked_at'] - MAX_AGE_MS,))
        db.execute('DELETE FROM snapshots WHERE rowid IN (SELECT rowid FROM snapshots ORDER BY checked_at DESC LIMIT -1 OFFSET 32)')
