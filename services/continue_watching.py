"""Read Home's continuation cards without selecting or changing a playback source."""

import json
import logging
import math
import re
from threading import Lock

from flask import jsonify, request


MEDIA_TABS = {'movie': 'movies', 'tv': 'shows', 'channel': 'channels'}
SOURCE_LABELS = {'local_movie': 'Movie Library', 'local_tv': 'TV Library', 'web': 'Web streams', 'iptv': 'IPTV'}
logger = logging.getLogger(__name__)


def local_movies(rows):
    return [{**row, 'media_type': 'movie', 'action': 'resume', 'available': True,
             'source': {'type': 'local_movie', 'path_key': row['path_key']},
             'menu_actions': ['restart', 'remove', 'view_card']} for row in rows]


def local_shows(rows):
    fields = ('id', 'tmdb_id', 'title', 'path_key', 'poster_url', 'backdrop_url', 'primary_action', 'last_played_at')
    return [{**{field: row.get(field) for field in fields},
             'media_type': 'tv', 'action': 'resume', 'available': True,
             'source': {'type': 'local_tv', 'series_id': row['id']},
             'position_ms': row['primary_action'].get('position_ms'),
             'duration_ms': row['primary_action'].get('duration_ms'),
             'menu_actions': ['restart', 'remove']} for row in rows]


def _source_key(source):
    fields = {'local_movie': ('path_key',), 'local_tv': ('series_id',),
              'iptv': ('provider_id', 'account_key', 'kind', 'parent_id', 'item_id'),
              'web': ('entry_id',)}
    kind = source['type']
    return json.dumps([kind, *(source.get(field) for field in fields[kind])], separators=(',', ':'))


def _card(row):
    source = row['source']
    source_key = _source_key(source)
    media = row['media_type']
    tmdb_id = row.get('trusted_tmdb_id', row.get('tmdb_id'))
    matched = media != 'channel' and str(tmdb_id).isdecimal() and int(tmdb_id) > 0
    display_key = source_key
    if matched:
        display_key = f'{media}:tmdb:{int(tmdb_id)}'
    elif source['type'] == 'iptv' and source.get('kind') == 'episode' and source.get('parent_id'):
        display_key = json.dumps(['iptv-series', source['provider_id'], source['account_key'], source['parent_id']])
    position, duration = row.get('position_ms'), row.get('duration_ms')
    measured = (row['action'] == 'resume' and isinstance(position, (int, float))
                and isinstance(duration, (int, float)) and math.isfinite(position)
                and math.isfinite(duration) and 0 <= position <= duration and duration > 0)
    return {**row, 'source_key': source_key, 'display_key': display_key,
            'can_choose_source': bool(media == 'movie' and matched and row['source']['type'] in ('web', 'iptv')),
            'position_ms': position, 'duration_ms': duration, 'progress': position / duration if measured else None}


class ContinueWatchingFeed:
    def __init__(self):
        self._lock = Lock()
        self._scope = None
        self._last_good = {}

    def read(self, scope, readers, iptv_readers, tab, limit, *, web_tv_enabled=True):
        with self._lock:
            if scope != self._scope:
                self._last_good.clear()
                self._scope = scope
            sources = {}
            readers = dict(readers)
            try:
                readers.update({f'iptv:{key}': reader for key, reader in iptv_readers().items()})
            except Exception:
                # The registry itself is unavailable. Its previously visible providers may still exist.
                logger.warning('Continue Watching could not read the IPTV registry', exc_info=True)
                sources['iptv'] = {'status': 'error', 'label': 'IPTV'}
                readers.update({key: None for key in self._last_good if key.startswith('iptv:')})
            cards = []
            for name, reader in readers.items():
                label = SOURCE_LABELS[name.split(':')[0]]
                success = False
                if reader is not None:
                    try:
                        rows = [_card(row) for row in reader()]
                        self._last_good[name] = rows
                        success = True
                    except Exception:
                        logger.warning('Continue Watching could not read %s', name, exc_info=True)
                rows = self._last_good.get(name, [])
                if name == 'web' and not web_tv_enabled:
                    rows = [row for row in rows if row['media_type'] != 'tv']
                    self._last_good[name] = rows
                if name.startswith('iptv:') and rows:
                    label = rows[0].get('provider_name') or label
                sources[name] = {'status': 'ok' if success else 'error', 'label': label}
                cards.extend(rows if success else ({**row, 'available': False,
                             'unavailable_reason': f'{label} history could not be refreshed.'} for row in rows))
            self._last_good = {name: rows for name, rows in self._last_good.items() if name in readers}

        imdb_matches = {}
        for card in cards:
            imdb = card.get('trusted_imdb_id', card.get('imdb_id'))
            if card['media_type'] == 'movie' and imdb and card['display_key'].startswith('movie:tmdb:'):
                imdb_matches.setdefault(imdb, set()).add(card['display_key'])
        for index, card in enumerate(cards):
            imdb = card.get('trusted_imdb_id', card.get('imdb_id'))
            if (card['media_type'] == 'movie' and card['display_key'] == card['source_key']
                    and re.fullmatch(r'tt[0-9]{7,12}', str(imdb))):
                matches = imdb_matches.get(imdb, set())
                if len(matches) <= 1:
                    cards[index] = {**card, 'display_key': next(iter(matches), f'movie:imdb:{imdb}')}
        cards.sort(key=lambda row: (-row['last_played_at'], row['display_key'], row['source_key']))
        eligible = {}
        for card in cards:
            eligible.setdefault(card['display_key'], card)
        available_tabs = dict.fromkeys(MEDIA_TABS.values(), False)
        items = []
        for card in eligible.values():
            category = MEDIA_TABS[card['media_type']]
            available_tabs[category] = True
            if len(items) < limit and tab in ('all', category):
                items.append(card)
        return {'items': items, 'available_tabs': {**available_tabs, 'all': bool(eligible)}, 'sources': sources}


def register_continue_watching(app, read):
    @app.get('/api/home/continue-watching')
    def home_continue_watching():
        tab = request.args.get('tab', 'all')
        if tab != 'all' and tab not in MEDIA_TABS.values():
            return jsonify(error='Unknown Continue Watching tab'), 400
        limit = request.args.get('limit', type=int) if 'limit' in request.args else 50
        if limit is None or not 1 <= limit <= 100:
            return jsonify(error='limit must be an integer between 1 and 100'), 400
        return jsonify(read(tab, limit))
