"""Refresh saved Library vote pairs off the card request path."""

from collections import OrderedDict
from datetime import date
import math
import threading
import time
from urllib.error import HTTPError


_DAY = 86400
_DOCUMENT = 'app_metadata/tmdb_metadata.json'


class LibraryTmdbRatings:
    def __init__(self, *, config, fetch, publish, clock=time.time):
        self._config = config
        self._fetch = fetch
        self._publish = publish
        self._clock = clock
        self._lock = threading.Lock()
        self._thread = None
        self._pending = OrderedDict()
        self._next_check = OrderedDict()
        self._active = set()
        self._backoff = (None, 0)

    def offer(self, repository, tmdb_ids):
        config = self._config()
        api_key, root = config
        if not api_key or not tmdb_ids or root != repository.user_data_dir:
            return
        now = self._clock()
        with self._lock:
            if self._backoff[0] == config and now < self._backoff[1]:
                return
            for tmdb_id in tmdb_ids:
                if not (isinstance(tmdb_id, str) and tmdb_id.isascii() and tmdb_id.isdecimal()
                        and tmdb_id[0] != '0' and len(tmdb_id) <= 12):
                    continue
                key = (config, tmdb_id)
                if key not in self._active and self._next_check.get(key, 0) <= now:
                    self._pending[key] = repository
                    self._pending.move_to_end(key)
            while len(self._pending) > 80:
                self._pending.popitem(last=False)
            if self._pending and self._thread is None:
                self._thread = threading.Thread(target=self._run, name='cp-library-tmdb-ratings', daemon=True)
                self._thread.start()

    def _run(self):
        while True:
            with self._lock:
                config = self._config()
                self._pending = OrderedDict((key, repo) for key, repo in self._pending.items() if key[0] == config)
                if not self._pending or (self._backoff[0] == config and self._clock() < self._backoff[1]):
                    self._pending.clear()
                    self._thread = None
                    return
                repository = next(iter(self._pending.values()))
                keys = list(self._pending)[:40]
                for key in keys:
                    self._pending.pop(key)
                self._active.update(keys)
            try:
                self._refresh(repository, config, [key[1] for key in keys])
            except Exception:
                # The saved card is usable during provider or catalog failures.
                with self._lock:
                    self._backoff = (config, self._clock() + 300)
            finally:
                with self._lock:
                    self._active.difference_update(keys)

    def _refresh(self, repository, config, tmdb_ids):
        records = repository.get_records(_DOCUMENT, tmdb_ids)
        observations = {}
        next_checks = {}
        for tmdb_id, record in records.items():
            now = self._clock()
            if self._config() != config:
                return
            due = max(self._next_check.get((config, tmdb_id), 0), _saved_due(record, now))
            if due > now:
                next_checks[tmdb_id] = due
                continue
            try:
                payload = self._fetch(tmdb_id, config[0])
                observation = tmdb_vote_observation(payload, tmdb_id, now)
            except HTTPError as error:
                if error.code in {401, 403, 429}:
                    with self._lock:
                        self._backoff = (config, now + 300)
                    break
                next_checks[tmdb_id] = now + (_DAY if error.code == 404 else 300)
            except (OSError, ValueError, TypeError):
                next_checks[tmdb_id] = now + 300
            else:
                observations[tmdb_id] = (record, observation)

        if self._config() != config:
            return
        changed = repository.save_tmdb_rating_updates(observations) if observations else []
        if changed and self._config() == config:
            self._publish(repository, changed)
        with self._lock:
            for tmdb_id, due in next_checks.items():
                key = (config, tmdb_id)
                self._next_check[key] = due
                self._next_check.move_to_end(key)
            while len(self._next_check) > 5000:
                self._next_check.popitem(last=False)


def _interval(record, votes, now):
    try:
        recent = abs((date.fromisoformat(record.get('release_date') or '') - date.fromtimestamp(now)).days) <= 120
    except (TypeError, ValueError):
        recent = False
    return _DAY if not votes or recent else 7 * _DAY


def _saved_due(record, now):
    checked = rating_checked_at(record)
    if not checked:
        return 0
    votes = record.get('tmdb_vote_count') or record.get('vote_count') or 0
    return checked + _interval(record, votes, now)


def rating_checked_at(record):
    try:
        checked = float(record.get('tmdb_rating_checked_at') or 0)
    except (TypeError, ValueError, OverflowError):
        return 0
    return checked if math.isfinite(checked) and checked > 0 else 0


def tmdb_vote_observation(payload, tmdb_id, checked_at):
    if not isinstance(payload, dict) or str(payload.get('id')) != tmdb_id:
        raise ValueError('TMDB response identity mismatch')
    score, votes = payload.get('vote_average'), payload.get('vote_count')
    if (isinstance(score, bool) or not isinstance(score, (int, float)) or not 0 <= score <= 10
            or type(votes) is not int or votes < 0):
        raise ValueError('Invalid TMDB vote data')
    return {'tmdb_rating': f'{score:.1f}' if votes and score else '', 'tmdb_vote_count': votes,
            'tmdb_rating_checked_at': checked_at}
