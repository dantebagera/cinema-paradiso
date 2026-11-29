from services import indexer_browse
from services.tmdb_people import normalize_tmdb_person_details
import atexit
import copy
import datetime
import os
import re
import stat
import shutil
import time
import uuid
import hashlib
import threading
import subprocess
import socket
import sqlite3
import sys
import tempfile
import traceback
import concurrent.futures
import urllib.request
import urllib.parse
import json as _json
import gzip
import xml.etree.ElementTree as _ET
from pathlib import Path
from contextlib import contextmanager
from weakref import WeakKeyDictionary

from services.movie_identity import (
    group_identity_records,
    normalize_movie_title as _norm_movie_title,
    ownership_keys as _ownership_keys,
    same_public_identity as _same_public_identity,
)
from services.catalog_repository import CatalogRepository, catalog_database_path
from services.movie_relationships import MovieRelationships
from services.movie_awards_store import MovieAwardsStore
from services.movie_awards_routes import register_movie_awards_routes
from services.movie_ratings import MovieRatingsService, movie_identity
from services.movie_ratings_store import MovieRatingsStore
from services.movie_ratings_routes import register_movie_ratings_routes
from services.library_tmdb_ratings import LibraryTmdbRatings, tmdb_vote_observation
from services.plex_transport import plex_json
from services.movie_awards_refresh import MovieAwardsRefresh, BoundedSourceTransport, RuntimeAwardsSources, bundled_seed_loader
from services.catalog_writer_lease import CatalogWriterLease, CatalogWriterLeaseError
from services.canonical_catalog import (
    CANONICAL_CONTRACT_VERSION,
    WRITER_JOBS,
    canonical_card_projection,
    canonical_details_projection,
)
from services.curation_store import UserCurationStore, normalize_curated_movie as _normalize_curated_movie
from services.curation_routes import register_curation_routes
from services.frontend_routes import register_frontend_routes
from services.streaming_templates import (
    DEFAULT_STREAMING_MOVIE_TEMPLATE, PLAYBACK_MODES, analyze_streamer,
    effective_tv_template, identify_streaming_provider, legacy_streamer,
    movie_streaming_sources, streaming_provider_options, validate_tv_template,
)
from services.web_stream_history import WebStreamHistory
from services.web_stream_routes import register_web_stream_routes
from services.iptv_provider_manager import IPTVProviderManager
from services.iptv_routes import register_iptv_routes
from services.player_config import PlayerConfig
from services.player_catalog import resolve_library_media
from services.player_manager import PlayerManager
from services.player_routes import register_player_routes
from services.player_runtime import PlayerRuntime
from services.playback_history import PlaybackHistoryService, PlaybackHistoryStore
from services.subtitle_service import SubtitleService
from services.metadata_migration import MetadataMigrationCoordinator
from services.identity_audit import IdentityAuditCoordinator
from services.identity_decision import (
    DECISION_ORIGIN_IDENTITY_AUDIT,
    DECISION_ORIGIN_LIBRARY_RECONCILE,
    DECISION_ORIGIN_SMART_MATCH,
    DECISION_ORIGIN_USER_MANUAL,
    IDENTITY_AUDIT_RULE_VERSION,
    evaluate_identity,
    infer_decision_origin,
    resolve_collection_membership,
)
from services.authoritative_identity import (
    accepted_identity_patch,
    resolve_authoritative_identity,
)
from services.identity_repair import build_identity_repair
from services.maintenance_audit import build_maintenance_audit, maintenance_upgrade_paths
from services.identity_verification import build_identity_verification_audit, verify_catalog_identity
from services import ai_control
from services.plex_match import PlexMatchAdapter, PlexMatchError
from services.smart_match import (
    SmartMatchCoordinator,
    build_rename_filename,
    parse_ai_match_response,
    parse_release_filename,
    rank_candidates,
    validate_rename_filename,
)
from services.qbittorrent import (
    DEFAULT_WEBUI_PORT,
    HOP_BY_HOP_HEADERS,
    QBittorrentError,
    QBittorrentManager,
    TorrentIdentityMismatch,
    build_downloads_html,
    is_allowed_prowlarr_url,
    is_path_within,
    magnet_hash,
    normalize_torrent_info_hash,
)
from flask import Flask, Response, jsonify, request, make_response, send_file, send_from_directory
from services.catalog_events import CatalogEventBroker
from services.library_mutations import LibraryMutationError, LibraryMutationService
from services.library_ingestion import (
    StaleReconciliationResult,
    LibraryIngestionCoordinator,
    LibraryIngestionDependencies,
    file_copy_is_stable as _ingestion_file_copy_is_stable,
)
from services.library_observer import LibraryObserverAdapter
from services.library_startup_catchup import LibraryStartupCatchup
from services.source_search import ProwlarrClient
from services.download_monitor import DownloadImportMonitor
from services.power_actions import PowerActionCoordinator, PowerActionError
from services.media_assets import MediaAssetError, MediaAssetService
from services.media_file_backfill import run_file_facts_backfill
from services.media_file_facts import (
    FILE_FACTS_VERSION,
    classify_dimensions as classify_media_dimensions,
    filename_quality_claim,
    probe_media_file,
    quality_display,
)
from services.youtube_playlist import YouTubePlaylistError, YouTubeService
from services.advanced_search import (
    AdvancedSearchValidationError,
    MAX_PAGE_SIZE as ADVANCED_SEARCH_MAX_PAGE_SIZE,
    normalize_query as normalize_advanced_search_query,
    query_signature as advanced_search_signature,
)
from services.tmdb_advanced_search import (
    build_discover_plan,
    movie_matches_summary,
)

app = Flask(__name__)
_process_started_at = time.perf_counter()
_startup_metrics = {
    'process_started_at': time.time(),
    'database_open_ms': 0.0,
    'migration_check_ms': 0.0,
    'generation_check_ms': 0.0,
    'reconcile_decision_ms': 0.0,
    'reconcile_decision': 'not_checked',
    'reconcile_reason': '',
    'background_queue_started': False,
    'api_ready_ms': 0.0,
    'first_library_query_ms': 0.0,
}
_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
HOME_TRAILERS_PLAYLIST_ID = "PLScC8g4bqD47c-qHlsfhGH3j6Bg7jzFy-"
HOME_TRAILER_SOURCES = (
    {
        'id': 'rotten-tomatoes',
        'name': 'Rotten Tomatoes Trailers',
        'playlist_id': HOME_TRAILERS_PLAYLIST_ID,
        'source_url': f'https://www.youtube.com/playlist?list={HOME_TRAILERS_PLAYLIST_ID}',
    },
    {
        'id': 'movie-trailers-source',
        'name': 'Movie Trailers Source',
        'playlist_id': 'UUpJN7kiUkDrH11p0GQhLyFw',
        'source_url': 'https://www.youtube.com/@MovieTrailersSourceHD/videos',
    },
)
_SLOW_ROUTE_MS = int(os.environ.get('CP_SLOW_ROUTE_MS', '250') or '250')
_TEST_MODE = str(os.environ.get('CP_TEST_MODE', '') or '').strip() == '1'
_TEST_RUNNER_PATH = Path(sys.argv[0] if sys.argv else '').as_posix().lower()
_TEST_RUNNER_NAME = Path(sys.argv[0] if sys.argv else '').name.lower()
_UNITTEST_LOADER_ACTIVE = any(
    '/unittest/' in Path(frame.filename).as_posix().lower()
    and Path(frame.filename).name.lower() in {'loader.py', 'main.py', '__main__.py'}
    for frame in traceback.extract_stack()
)
_UNIT_TEST_PROCESS = (
    _UNITTEST_LOADER_ACTIVE
    or '/unittest/' in _TEST_RUNNER_PATH
    or _TEST_RUNNER_NAME in {'pytest', 'pytest.exe', 'py.test', 'py.test.exe'}
    or _TEST_RUNNER_NAME.startswith('test_')
)
if _UNIT_TEST_PROCESS and not _TEST_MODE:
    raise RuntimeError('Python tests require CP_TEST_MODE=1 and an isolated CP_TEST_ROOT')
_TEST_ROOT = None
if _TEST_MODE:
    configured_test_root = str(os.environ.get('CP_TEST_ROOT', '') or '').strip()
    if not configured_test_root:
        raise RuntimeError('CP_TEST_MODE requires CP_TEST_ROOT')
    _TEST_ROOT = Path(configured_test_root).resolve()
    system_temp_root = Path(tempfile.gettempdir()).resolve()
    if _TEST_ROOT != system_temp_root and system_temp_root not in _TEST_ROOT.parents:
        raise RuntimeError('CP_TEST_ROOT must be inside the operating-system temporary directory')
    _TEST_ROOT.mkdir(parents=True, exist_ok=True)

    def _blocked_test_urlopen(*_args, **_kwargs):
        raise RuntimeError('External provider network access is blocked in CP test mode')

    urllib.request.urlopen = _blocked_test_urlopen
register_frontend_routes(app, _BASE_DIR)

# Config file stored next to app.py
_CONFIG_FILE = str(_TEST_ROOT / 'config.json') if _TEST_MODE else os.path.join(_BASE_DIR, 'config.json')


@app.before_request
def _start_route_timer():
    request._cp_started_at = time.perf_counter()


@app.after_request
def _finish_route_timer(response):
    started_at = getattr(request, '_cp_started_at', None)
    if started_at is None:
        return response
    if (
        response.status_code == 200
        and response.mimetype == 'application/json'
        and 'gzip' in request.headers.get('Accept-Encoding', '').lower()
        and not response.headers.get('Content-Encoding')
        and not response.direct_passthrough
    ):
        payload = response.get_data()
        if len(payload) >= 256 * 1024:
            compressed = gzip.compress(payload, compresslevel=5)
            if len(compressed) < len(payload):
                response.set_data(compressed)
                response.headers['Content-Encoding'] = 'gzip'
                response.headers['Vary'] = 'Accept-Encoding'
    duration_ms = (time.perf_counter() - started_at) * 1000
    if request.endpoint == 'library' and request.args.get('view') == 'cards' and not _startup_metrics['first_library_query_ms']:
        _startup_metrics['first_library_query_ms'] = round(duration_ms, 3)
    response.headers['Server-Timing'] = f'app;dur={duration_ms:.1f}'
    response.headers['X-CP-Route-MS'] = f'{duration_ms:.1f}'
    if request.path.startswith('/api/') and duration_ms >= _SLOW_ROUTE_MS:
        print(f"[perf] {request.method} {request.path} {duration_ms:.1f}ms", flush=True)
    return response


def _load_config():
    if os.path.exists(_CONFIG_FILE):
        try:
            with open(_CONFIG_FILE, 'r', encoding='utf-8') as f:
                return _json.load(f)
        except Exception:
            pass
    return {}

_config_write_lock = threading.RLock()


def _save_config(data, *, streaming_update=False):
    with _config_write_lock:
        if not streaming_update:
            # Other settings owners can construct their snapshot before acquiring the lock.
            data = {**data, **_streaming_config_values()}
        temporary = None
        try:
            import tempfile
            with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=Path(_CONFIG_FILE).parent, prefix='cp-config-', suffix='.tmp', delete=False) as f:
                temporary = f.name
                _json.dump(data, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary, _CONFIG_FILE)
            return True
        except Exception:
            return False
        finally:
            if temporary and os.path.exists(temporary): os.unlink(temporary)

_cfg = _load_config()
_player_config = PlayerConfig(_cfg.get('player'))
_player_runtime = PlayerRuntime(Path(_BASE_DIR, 'runtime', 'player'))
_playback_history_store = PlaybackHistoryStore(
    lambda: _catalog_repository().store,
)
_playback_history = PlaybackHistoryService(
    _playback_history_store,
    _player_config,
    lambda: _curation_store(),
)
_subtitle_service = SubtitleService(
    _player_config,
    lambda: Path(_user_data_dir) / 'subtitle_cache',
)
_player_manager = PlayerManager(
    _player_config,
    _player_runtime,
    lambda path_key: resolve_library_media(
        _catalog_repository(),
        path_key,
        get_movies_dirs(),
        local_poster_resolver=_resolve_player_local_poster,
    ),
    playback_history=_playback_history,
    subtitle_service=_subtitle_service,
    persist_config=lambda: _save_config(_all_config()),
)
OLLAMA_CANDIDATE_LIMIT_DEFAULT = 15
OLLAMA_CANDIDATE_LIMIT_MIN = 1
OLLAMA_CANDIDATE_LIMIT_MAX = 50
OLLAMA_CLOUD_CATALOG_URL = 'https://ollama.com'
OLLAMA_ACCESS_SCAN_WORKERS = 4
SOURCE_SEARCH_ALIAS_LIMIT = 6
SOURCE_SEARCH_QUERY_LIMIT = 10
SOURCE_SEARCH_RESULTS_PER_INDEXER = 100
SOURCE_SEARCH_QUERY_TIMEOUT_SECONDS = 10
SOURCE_SEARCH_DEADLINE_SECONDS = 35
SOURCE_SEARCH_INDEXER_TIMEOUT_SECONDS = 12
SOURCE_SEARCH_JOB_DEADLINE_SECONDS = 60
SOURCE_SEARCH_JOB_WORKERS = 5
SOURCE_SEARCH_JOB_TTL_SECONDS = 900
FOLLOWED_RELEASE_QUERY_TIMEOUT_SECONDS = 20
FOLLOWED_RELEASE_DEADLINE_SECONDS = 25
FOLLOWED_RELEASE_WORKERS = 3
FOLLOWED_RELEASE_RSS_TIMEOUT_SECONDS = 3
_source_search_jobs = {}
_source_search_jobs_lock = threading.Lock()
_followed_release_scan_lock = threading.Lock()
_ollama_access_scan_cache = {}
_ollama_access_scan_cache_lock = threading.Lock()
_ai_control_plan_store = ai_control.PlanStore(ttl_seconds=900)


def _coerce_ollama_candidate_limit(value, default=OLLAMA_CANDIDATE_LIMIT_DEFAULT):
    try:
        candidate_limit = int(value)
    except (TypeError, ValueError):
        return default
    if candidate_limit < OLLAMA_CANDIDATE_LIMIT_MIN or candidate_limit > OLLAMA_CANDIDATE_LIMIT_MAX:
        return default
    return candidate_limit


def _coerce_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {'1', 'true', 'yes', 'on'}:
        return True
    if text in {'0', 'false', 'no', 'off'}:
        return False
    return default

def _coerce_movie_dirs(config):
    raw_dirs = config.get('movies_dirs')
    if isinstance(raw_dirs, list):
        dirs = [str(path or '').strip() for path in raw_dirs if str(path or '').strip()]
    else:
        dirs = []
    legacy_dir = str(config.get('movies_dir', r"E:\Movies") or '').strip()
    if legacy_dir and legacy_dir not in dirs:
        dirs.insert(0, legacy_dir)
    seen = set()
    result = []
    for path in dirs:
        norm = os.path.normcase(os.path.normpath(path))
        if norm not in seen:
            seen.add(norm)
            result.append(path)
    return result or [r"E:\Movies"]

if _TEST_MODE:
    test_movies_root = _TEST_ROOT / 'movies'
    test_movies_root.mkdir(parents=True, exist_ok=True)
    _movies_dirs = [str(test_movies_root)]
else:
    _movies_dirs = _coerce_movie_dirs(_cfg)
_movies_dir     = _movies_dirs[0]
_prowlarr_url   = _cfg.get('prowlarr_url', '')
_prowlarr_key   = _cfg.get('prowlarr_key', '')
_trusted_release_indexers = [str(value).strip() for value in _cfg.get('trusted_release_indexers', []) if str(value).strip()]
_trusted_release_indexers_configured = 'trusted_release_indexers' in _cfg
_download_default_quality = str(_cfg.get('download_default_quality', '1080p') or '1080p').strip() or '1080p'
_download_indexer_mode = str(_cfg.get('download_indexer_mode', 'release') or 'release').strip() or 'release'
_download_trusted_indexers = [str(value).strip() for value in _cfg.get('download_trusted_indexers', []) if str(value).strip()]
_download_trusted_indexers_configured = bool(_cfg.get('download_trusted_indexers_configured', False))
_download_legacy_policy_configured = bool(_cfg.get('download_legacy_policy_configured', 'download_indexer_mode' in _cfg or 'download_trusted_indexers' in _cfg))
_tv_download_trusted_indexers = list(dict.fromkeys(str(value).strip() for value in _cfg.get('tv_download_trusted_indexers', []) if str(value).strip()))
_tv_download_trusted_indexers_configured = bool(_cfg.get('tv_download_trusted_indexers_configured', 'tv_download_trusted_indexers' in _cfg))
_yts_rss_feeds = [
    str(value).strip()
    for value in _cfg.get('yts_rss_feeds', ['https://yts.gg/rss', 'https://yts.bz/rss', 'https://yts.lt/rss'])
    if str(value).strip()
]
YTS_SOURCE_IDENTITY_CACHE_TTL_SECONDS = 24 * 60 * 60
YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS = 10
YTS_SOURCE_IDENTITY_MAX_BYTES = 2 * 1024 * 1024
_yts_source_identity_cache = {}
_yts_source_url_evidence = {}
_yts_source_identity_cache_lock = threading.RLock()
_tmdb_key       = _cfg.get('tmdb_key', '')
_youtube_api_key = str(_cfg.get('youtube_api_key', '') or '').strip()
_youtube_trailer_region = str(_cfg.get('youtube_trailer_region', 'EG') or 'EG').strip().upper()
if not re.fullmatch(r'[A-Z]{2}', _youtube_trailer_region):
    _youtube_trailer_region = 'EG'
_youtube_service = YouTubeService(
    HOME_TRAILER_SOURCES,
    api_key=_youtube_api_key,
    trailer_region=_youtube_trailer_region,
)
_tmdb_include_adult = _coerce_bool(_cfg.get('tmdb_include_adult'), False)
_library_show_adult = _coerce_bool(_cfg.get('library_show_adult'), True)
_plex_url       = _cfg.get('plex_url', 'http://localhost:32400')
_plex_token     = _cfg.get('plex_token', '')
_ollama_url     = '' if _TEST_MODE else _cfg.get('ollama_url', 'http://localhost:11434')
_ollama_model   = _cfg.get('ollama_model', 'gemma4:31b-cloud')
_ollama_candidate_limit = _coerce_ollama_candidate_limit(_cfg.get('ollama_candidate_limit'))
_ai_provider_config = {key: copy.deepcopy(_cfg[key]) for key in ('ai_provider', 'chatgpt', 'ai_config_generation') if key in _cfg}
_ai_control_config = ai_control.coerce_config({
    'enabled': _cfg.get('ai_control_enabled', True),
    'trusted_indexers': _cfg.get('ai_control_trusted_indexers', []),
    'ollama_curated_lists': _cfg.get('ai_control_ollama_curated_lists', False),
})
_ai_control_trusted_indexers_configured = 'ai_control_trusted_indexers' in _cfg
_tv_enabled = _coerce_bool(_cfg.get('tv_enabled'), False) or (_TEST_MODE and os.environ.get('CP_TEST_TV_ENABLED') == '1')
_tv_roots = [str(_TEST_ROOT / 'tv')] if _TEST_MODE else list(_cfg.get('tv_roots') or [])
_streaming_tv_url_template = str(_cfg.get('streaming_tv_url_template') or '')
_streaming_enabled = _coerce_bool(_cfg.get('streaming_enabled'), True)
_streaming_label = str(_cfg.get('streaming_label', 'Stream') or 'Stream').strip() or 'Stream'
_streaming_url_template = str(
    _cfg.get('streaming_url_template', DEFAULT_STREAMING_MOVIE_TEMPLATE) or ''
).strip()
_saved_streamers = _cfg.get('saved_streamers', {})
if not isinstance(_saved_streamers, dict):
    _saved_streamers = {}
_streaming_tv_streamer_id = str(_cfg.get('streaming_tv_streamer_id') or '')
_user_data_dir  = str(_TEST_ROOT / 'user-data') if _TEST_MODE else _cfg.get('user_data_dir', os.path.join(_BASE_DIR, 'data'))
_tmdb_cache_dir = str(_TEST_ROOT / 'tmdb-cache') if _TEST_MODE else _cfg.get('tmdb_cache_dir', os.path.join(_BASE_DIR, 'cache'))
_qbt_mode = (
    str(os.environ.get('CP_TEST_QBT_MODE', 'embedded') or 'embedded').strip().lower()
    if _TEST_MODE
    else _cfg.get('qbt_mode', 'embedded')
)
_qbt_download_dir = _cfg.get('qbt_download_dir', '')
_qbt_incomplete_dir = _cfg.get('qbt_incomplete_dir', '')
_qbt_webui_port = int(_cfg.get('qbt_webui_port', DEFAULT_WEBUI_PORT) or DEFAULT_WEBUI_PORT)
_iptv_provider_manager = None
_iptv_provider_manager_lock = threading.RLock()


def _new_iptv_provider_manager(user_dir, *, migrate_legacy=True):
    from services.iptv_maintenance_handoff import IPTVMaintenanceHandoffs
    handoffs = IPTVMaintenanceHandoffs(_ai_provider_service, _get_ai_job_service, _ai_check_permission, job_store=_get_ai_job_store)
    return IPTVProviderManager(user_dir, migrate_legacy=migrate_legacy, handoffs=handoffs)


def _get_iptv_provider_manager():
    global _iptv_provider_manager
    with _iptv_provider_manager_lock:
        if _iptv_provider_manager is None:
            _iptv_provider_manager = _new_iptv_provider_manager(_user_data_dir)
        return _iptv_provider_manager


register_iptv_routes(app, _get_iptv_provider_manager, ai_provider=lambda: _ai_provider_config.get('ai_provider', 'ollama'),
                     data_root_provider=lambda: _user_data_dir,
                     review_account=lambda: _ai_provider_service.connection_selection().account_id,
                     review_jobs=lambda: _get_ai_job_store())
register_player_routes(
    app,
    _player_config,
    _player_runtime,
    _player_manager,
    _playback_history,
    _subtitle_service,
    lambda: _save_config(_all_config()),
)
_plex_cache     = {}   # _norm(file_path) -> {plex_title, plex_year, plex_genres}
_plex_unmatched = {}   # _norm(path) -> {rating_key, plex_title}  (Plex has file but no metadata)
_plex_matched_by_fname   = {}  # filename.lower() -> matched entry   (path-mismatch fallback)
_plex_unmatched_by_fname = {}  # filename.lower() -> unmatched entry (path-mismatch fallback)

_catalog_repository_lock = threading.RLock()
_catalog_repository_cache = {}
_catalog_writer_lease_cache = {}
_media_asset_service_cache = {}


def _catalog_repository_for(base_dir):
    # Publish one initialized repository per path before another request can enter.
    with _catalog_repository_lock:
        base_dir = Path(base_dir).resolve()
        cache_key = str(base_dir)
        repository = _catalog_repository_cache.get(cache_key)
        if repository is None:
            repository_started = time.perf_counter()
            configured = Path(_user_data_dir).resolve()
            temporary_root = Path(tempfile.gettempdir()).resolve()
            is_temporary = base_dir == temporary_root or temporary_root in base_dir.parents
            database_path = (
                base_dir / '.catalog-test.sqlite'
                if is_temporary or base_dir != configured
                else catalog_database_path(base_dir)
            )
            lease = CatalogWriterLease(
                database_path,
                lease_root=(_TEST_ROOT / 'catalog-leases') if _TEST_MODE else None,
            ).acquire()
            try:
                repository = CatalogRepository(
                    base_dir,
                    database_path=database_path,
                    export_delay=0 if is_temporary else 0.5,
                )
                _startup_metrics['database_open_ms'] = round(
                    (time.perf_counter() - repository_started) * 1000,
                    3,
                )
                migration_started = time.perf_counter()
                repository.activate_from_json()
                _startup_metrics['migration_check_ms'] = round(
                    (time.perf_counter() - migration_started) * 1000,
                    3,
                )
            except Exception:
                lease.close()
                raise
            _catalog_writer_lease_cache[cache_key] = lease
            _catalog_repository_cache[cache_key] = repository
        return repository


def _catalog_repository():
    return _catalog_repository_for(_user_data_dir)


def _media_asset_service():
    repository = _catalog_repository()
    cache_key = str(repository.database_path)
    service = _media_asset_service_cache.get(cache_key)
    if service is None:
        metadata_root = (
            _TEST_ROOT / 'localappdata' / 'Cinema Paradiso' / 'Metadata'
            if _TEST_MODE
            else Path(os.environ.get('LOCALAPPDATA') or Path(_user_data_dir).resolve()) / 'Cinema Paradiso' / 'Metadata'
        )
        service = MediaAssetService(repository, metadata_root)
        _media_asset_service_cache[cache_key] = service
    return service


def _prepare_final_card_assets(paths):
    """Finish only poster assets required by the named candidate paths."""
    candidates = _catalog_repository().library_candidates_for_paths(paths)
    service = _media_asset_service()
    for candidate in candidates:
        canonical = dict(candidate.get('relational_canonical') or {})
        local_url = str(canonical.get('local_poster_url') or '')
        if local_url.startswith('/api/assets/'):
            continue
        poster_url = str(
            canonical.get('remote_poster_url') or canonical.get('poster_url') or ''
        )
        if not poster_url.startswith(('http://', 'https://')):
            continue
        movie_key = str(canonical.get('movie_key') or '')
        provider = str(canonical.get('selected_provider') or 'provider')
        if not movie_key:
            raise MediaAssetError('Canonical movie key is required before poster preparation')
        asset_key = service.queue_movie(
            movie_key,
            'poster',
            provider,
            poster_url,
            retention_class='owned',
            selected=True,
        )
        asset = service.download(asset_key)
        checksum = str((asset or {}).get('checksum') or '')
        local_path = Path((asset or {}).get('local_path') or '')
        if (
            (asset or {}).get('status') != 'ready'
            or len(checksum) != 64
            or not local_path.is_file()
        ):
            raise MediaAssetError('Poster asset did not reach checksum-verified ready state')


def _resolve_player_local_poster(reference):
    reference = str(reference or "").strip()
    asset_match = re.fullmatch(r"/api/assets/([a-f0-9]{64})", reference)
    if asset_match:
        service = _media_asset_service()
        asset = service.lookup(checksum=asset_match.group(1))
        if not asset:
            return None
        path = Path(asset.get("local_path") or "").resolve()
        try:
            path.relative_to(service.assets_root.resolve())
        except ValueError:
            return None
        return path if path.is_file() else None

    prefix = "/api/library/posters/image/"
    if reference.startswith(prefix):
        filename = urllib.parse.unquote(reference[len(prefix):])
        if not filename or Path(filename).name != filename:
            return None
        posters_root = Path(_metadata_store().posters_dir).resolve()
        path = (posters_root / filename).resolve()
        try:
            path.relative_to(posters_root)
        except ValueError:
            return None
        return path if path.is_file() else None
    return None


def _norm(path):
    """Normalise a file path for use as a cache key.
    Uses normcase so Windows drive-letter case differences don't cause misses.
    e.g. Plex returns 'e:\\...' while os.walk gives 'E:\\...'
    """
    return os.path.normcase(os.path.normpath(path))
_plex_section_ids = [] # movie section keys — used for triggering rescans
_metadata_cache  = {}  # "{title}_{year}" -> {poster_url, genres, plot, tmdb_rating} — memory-only
_tmdb_genres     = {}  # genre_id -> genre_name, lazy-loaded once from TMDB
_tmdb_filter_options_cache = None
_tmdb_filter_options_lock = threading.Lock()
_TMDB_CACHE_DIR = _tmdb_cache_dir
_TMDB_LIBRARY_CACHE_FILE = os.path.join(_TMDB_CACHE_DIR, 'tmdb_library_cache.json')
_TMDB_COLLECTION_CACHE_FILE = os.path.join(_TMDB_CACHE_DIR, 'tmdb_collection_cache.json')


def _tmdb_image_url(path, size='w185'):
    return f"https://image.tmdb.org/t/p/{size}{path}" if path else ''


def _load_tmdb_library_cache():
    try:
        with open(_TMDB_LIBRARY_CACHE_FILE, 'r', encoding='utf-8') as f:
            data = _json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_tmdb_library_cache(data):
    try:
        os.makedirs(_TMDB_CACHE_DIR, exist_ok=True)
        with open(_TMDB_LIBRARY_CACHE_FILE, 'w', encoding='utf-8') as f:
            _json.dump(data, f, indent=2)
    except Exception:
        pass


def _load_tmdb_collection_cache():
    try:
        with open(_TMDB_COLLECTION_CACHE_FILE, 'r', encoding='utf-8') as f:
            data = _json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_tmdb_collection_cache(data):
    try:
        os.makedirs(_TMDB_CACHE_DIR, exist_ok=True)
        with open(_TMDB_COLLECTION_CACHE_FILE, 'w', encoding='utf-8') as f:
            _json.dump(data, f, indent=2)
    except Exception:
        pass


_tmdb_library_cache = _load_tmdb_library_cache()
_tmdb_collection_cache = _load_tmdb_collection_cache()


_curation_store_cache = {'base_dir': '', 'store': None}


def _curation_store():
    base_dir = str(Path(_user_data_dir).resolve())
    if _curation_store_cache.get('base_dir') != base_dir or _curation_store_cache.get('store') is None:
        _curation_store_cache['base_dir'] = base_dir
        _curation_store_cache['store'] = UserCurationStore(
            Path(_user_data_dir),
            catalog=_catalog_repository_for(_user_data_dir),
        )
    return _curation_store_cache['store']


def _prowlarr_client():
    return ProwlarrClient(_prowlarr_url, _prowlarr_key, opener=urllib.request.urlopen)


def _fetch_enabled_prowlarr_indexers():
    return _prowlarr_client().enabled_indexers(timeout=8)


def _is_default_trusted_release_indexer(name):
    text = str(name or '').lower()
    return 'yts' in text or 'yify' in text


def _default_trusted_release_indexer_ids(indexers):
    return [ix['id'] for ix in indexers if _is_default_trusted_release_indexer(ix.get('name'))]


def _effective_trusted_release_indexer_ids(indexers):
    if _trusted_release_indexers_configured:
        return list(_trusted_release_indexers)
    return _default_trusted_release_indexer_ids(indexers)


def _is_yts_indexer_name(name):
    text = str(name or '').lower()
    return 'yts' in text or 'yify' in text


def _register_yts_source_urls(urls):
    """Retain exact page links supplied by trusted server-side providers."""
    now = time.monotonic()
    eligible = []
    for value in urls:
        source_url = str(value or '').strip()
        parsed = urllib.parse.urlparse(source_url)
        if parsed.scheme in {'http', 'https'} and parsed.hostname:
            eligible.append(source_url)
    with _yts_source_identity_cache_lock:
        expired = [url for url, expires_at in _yts_source_url_evidence.items() if expires_at <= now]
        for url in expired:
            del _yts_source_url_evidence[url]
        _yts_source_url_evidence.update({url: now + YTS_SOURCE_IDENTITY_CACHE_TTL_SECONDS for url in eligible})


def _is_yts_movie_source_url(value):
    source_url = str(value or '').strip()
    parsed = urllib.parse.urlparse(source_url)
    host = str(parsed.hostname or '').lower().removeprefix('www.')
    if parsed.scheme not in {'http', 'https'} or not host:
        return False
    if host in {'yts.mx', 'yts.gg', 'yts.bz', 'yts.lt'} and str(parsed.path or '').startswith('/movies/'):
        return True
    # RSS and trusted indexer responses establish exact-link evidence across
    # domain changes. Other pages on the same host need their own evidence.
    with _yts_source_identity_cache_lock:
        return _yts_source_url_evidence.get(source_url, 0) > time.monotonic()


def _yts_source_imdb_id(value, *, timeout=YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS):
    """Read the IMDb identity exposed by a YTS movie page, with a bounded cache."""
    source_url = str(value or '').strip()
    if not _is_yts_movie_source_url(source_url):
        return ''
    timeout = min(timeout, YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS)
    now = time.monotonic()
    with _yts_source_identity_cache_lock:
        cached = _yts_source_identity_cache.get(source_url)
        if cached and cached.get('expires_at', 0) > now:
            # A short RSS-budget failure must not suppress a later source
            # search that has enough time to verify the same page.
            if cached.get('imdb_id') or timeout <= cached.get('attempt_timeout', YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS):
                return cached.get('imdb_id', '')
    if timeout <= 0:
        return ''
    imdb_id = ''
    try:
        request = urllib.request.Request(source_url, headers={
            'Accept': 'text/html,application/xhtml+xml',
            'User-Agent': 'CinemaParadiso/2.6 (+https://local.app)',
        })
        with urllib.request.urlopen(request, timeout=min(timeout, YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS)) as response:
            payload = response.read(YTS_SOURCE_IDENTITY_MAX_BYTES + 1)
        if len(payload) > YTS_SOURCE_IDENTITY_MAX_BYTES:
            raise ValueError('YTS source page exceeded the identity-read limit')
        document = payload.decode('utf-8', errors='replace')
        match = re.search(r'imdb\.com/title/(tt\d{5,12})', document, flags=re.I)
        if match:
            imdb_id = match.group(1).lower()
    except Exception:
        pass
    with _yts_source_identity_cache_lock:
        _yts_source_identity_cache[source_url] = {
            'imdb_id': imdb_id,
            'attempt_timeout': min(timeout, YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS),
            'expires_at': now + YTS_SOURCE_IDENTITY_CACHE_TTL_SECONDS,
        }
    return imdb_id


def _clear_failed_yts_source_identity_checks():
    """Retry failed identity reads on a fresh Follow scan, not every variant."""
    with _yts_source_identity_cache_lock:
        failed_urls = [url for url, entry in _yts_source_identity_cache.items()
                       if not entry.get('imdb_id')]
        for url in failed_urls:
            del _yts_source_identity_cache[url]


def _yts_result_matches_movie_identity(result, movie, *, require_verification=False,
                                     timeout=YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS):
    """Reject only YTS results whose own source page proves a different IMDb movie."""
    if not _is_yts_indexer_name((result or {}).get('indexer')):
        return True
    expected_imdb_id = _movie_imdb_id(movie).lower()
    if not expected_imdb_id:
        return True
    source_url = (result or {}).get('infoUrl') or (result or {}).get('info_url') or ''
    source_imdb_id = _yts_source_imdb_id(source_url, timeout=timeout)
    result['source_imdb_id'] = source_imdb_id
    result['source_identity_verified'] = bool(source_imdb_id and source_imdb_id == expected_imdb_id)
    if source_imdb_id:
        return source_imdb_id == expected_imdb_id
    return not require_verification


def _enabled_prowlarr_indexer_ids():
    return [indexer['id'] for indexer in _fetch_enabled_prowlarr_indexers()]


def _prowlarr_search(indexer_ids=None, query='', limit=100, categories='2000', timeout=30):
    results = _prowlarr_client().search(
        query=query,
        indexer_ids=indexer_ids,
        limit=limit,
        categories=categories,
        timeout=timeout,
    )
    # Only this server-to-provider boundary can supply search provenance.
    # A display name or fields copied into a movie payload grant no URL trust.
    requested_ids = {str(value) for value in indexer_ids or []}
    trusted_ids = set(_effective_trusted_release_indexer_ids([
        {'id': str(row.get('indexerId') or ''), 'name': row.get('indexer', '')}
        for row in results
    ]))
    _register_yts_source_urls(
        row.get('infoUrl') for row in results
        if str(row.get('indexerId') or '') in trusted_ids
        and str(row.get('indexerId') or '').strip()
        and (not requested_ids or str(row['indexerId']) in requested_ids)
        and _is_yts_indexer_name(row.get('indexer'))
    )
    return results


def _movie_imdb_id(movie):
    imdb_id = str((movie or {}).get('imdb_id', '') or '').strip()
    if imdb_id:
        return imdb_id
    tmdb_id = str((movie or {}).get('tmdb_id', '') or '').strip()
    if not tmdb_id:
        return ''
    try:
        return str((_fetch_tmdb_metadata_by_id(tmdb_id) or {}).get('imdb_id', '') or '').strip()
    except Exception:
        return ''


def _release_year(value):
    match = re.search(r'(?<!\d)(?:18|19|20|21)\d{2}(?!\d)', str(value or ''))
    return match.group(0) if match else ''


def _release_year_values(values):
    years = []
    for value in values or []:
        year = _release_year(value)
        if year and year not in years:
            years.append(year)
    return years


def _tmdb_release_regions(movie):
    release_dates = movie.get('release_dates')
    regions = release_dates.get('results') if isinstance(release_dates, dict) else None
    return [region for region in regions if isinstance(region, dict)] if isinstance(regions, list) else None


def _tmdb_region_releases(region):
    releases = region.get('release_dates')
    return [release for release in releases if isinstance(release, dict)] if isinstance(releases, list) else []


def _tmdb_release_year_values(movie):
    movie = movie or {}
    values = [movie.get('release_date'), movie.get('year')]
    for region in _tmdb_release_regions(movie) or []:
        values.extend(release.get('release_date') for release in _tmdb_region_releases(region))
    values.extend(movie.get('release_years') or [])
    return _release_year_values(values)


def _movie_tmdb_metadata_for_source_search(movie):
    tmdb_id = str((movie or {}).get('tmdb_id', '') or '').strip()
    if not tmdb_id:
        return {}
    try:
        store = _metadata_store()
        cached = store.get_tmdb_metadata(tmdb_id) or {}
        refresh = bool(
            _tmdb_key
            and cached
            and not cached.get('release_years_checked_at')
        )
        return _fetch_tmdb_metadata_by_id(tmdb_id, store=store, refresh=refresh) or cached
    except Exception:
        return {}


def _append_source_title_alias(aliases, seen, title):
    title = str(title or '').strip()
    if not title:
        return
    key = _norm_movie_title(title)
    if not key or key in seen:
        return
    seen.add(key)
    aliases.append(title)


def _iter_alternative_title_values(value):
    for item in value or []:
        if isinstance(item, dict):
            yield item.get('title', '')
        else:
            yield item


def _movie_source_title_aliases(movie, metadata=None, *, allow_alias_fetch=True):
    metadata = metadata or {}
    aliases = []
    seen = set()
    for title in (
        (movie or {}).get('title', ''),
        (movie or {}).get('original_title', ''),
        metadata.get('original_title', ''),
    ):
        _append_source_title_alias(aliases, seen, title)
        if len(aliases) >= SOURCE_SEARCH_ALIAS_LIMIT:
            return aliases

    for title in _iter_alternative_title_values((movie or {}).get('alternative_titles')):
        _append_source_title_alias(aliases, seen, title)
        if len(aliases) >= SOURCE_SEARCH_ALIAS_LIMIT:
            return aliases

    for title in _iter_alternative_title_values((movie or {}).get('title_aliases')):
        _append_source_title_alias(aliases, seen, title)
        if len(aliases) >= SOURCE_SEARCH_ALIAS_LIMIT:
            return aliases

    tmdb_id = str((movie or {}).get('tmdb_id', '') or '').strip()
    if tmdb_id and (allow_alias_fetch or tmdb_id in _smart_match_tmdb_alias_cache):
        try:
            for title in _smart_match_tmdb_alternative_titles(tmdb_id):
                _append_source_title_alias(aliases, seen, title)
                if len(aliases) >= SOURCE_SEARCH_ALIAS_LIMIT:
                    return aliases
        except Exception:
            pass
    return aliases


def _movie_with_source_title_aliases(movie, *, allow_alias_fetch=True):
    enriched = dict(movie or {})
    metadata = _movie_tmdb_metadata_for_source_search(enriched)
    if metadata and not enriched.get('imdb_id'):
        enriched['imdb_id'] = metadata.get('imdb_id', '')
    enriched['title_aliases'] = _movie_source_title_aliases(
        enriched,
        metadata,
        allow_alias_fetch=allow_alias_fetch,
    )
    evidence = _movie_source_release_year_evidence(enriched, metadata)
    enriched['release_year_evidence'] = evidence
    enriched['release_years'] = [item['year'] for item in evidence]
    return enriched


def _movie_with_followed_imdb_identity(movie):
    """Persist the TMDB-backed identity that automatic Follow acquisition must use."""
    enriched = dict(movie or {})
    if enriched.get('imdb_id'):
        return enriched
    metadata = _movie_tmdb_metadata_for_source_search(enriched)
    imdb_id = str((metadata or {}).get('imdb_id', '') or '').strip()
    if imdb_id:
        enriched['imdb_id'] = imdb_id
    return enriched


def _movie_source_release_year_evidence(movie, metadata=None):
    movie = movie or {}
    metadata = metadata or {}
    evidence = {}

    def add(value, source):
        year = _release_year(value)
        if not year:
            return
        evidence.setdefault(year, [])
        if source not in evidence[year]:
            evidence[year].append(source)

    add(movie.get('year'), 'requested_year')
    for year in movie.get('release_years') or []:
        add(year, 'provided_release_year')

    primary_year = _release_year(metadata.get('release_date') or metadata.get('year'))
    add(primary_year, 'tmdb_primary_release')
    tmdb_years = _tmdb_release_year_values(metadata)
    if tmdb_years:
        earliest_year = min(tmdb_years, key=int)
        if earliest_year != primary_year:
            add(earliest_year, 'tmdb_earliest_release')

    return [
        {'year': year, 'sources': sources}
        for year, sources in evidence.items()
    ]


def _movie_release_query_plan(movie):
    title = str((movie or {}).get('title', '') or '').strip()
    years = _release_year_values(
        (movie or {}).get('release_years')
        or [(movie or {}).get('year', '')]
    )
    aliases = list((movie or {}).get('title_aliases') or [title])
    plan = []

    def add(query, kind):
        query = str(query or '').strip()
        if not query or any(item['query'] == query for item in plan):
            return
        if len(plan) < SOURCE_SEARCH_QUERY_LIMIT:
            plan.append({'query': query, 'kind': kind})

    imdb_id = _movie_imdb_id(movie)
    if imdb_id:
        add(imdb_id, 'identity')
    if aliases:
        primary_alias, remaining_aliases = aliases[0], aliases[1:]
        for year in years or ['']:
            add(f"{primary_alias} {year}", 'primary_title')
        primary_year = years[0] if years else ''
        for alias in remaining_aliases:
            add(f"{alias} {primary_year}", 'alias')
        for year in years[1:]:
            for alias in remaining_aliases:
                add(f"{alias} {year}", 'alias')
    return plan


def _movie_release_queries(movie):
    return [item['query'] for item in _movie_release_query_plan(movie)]


def _prowlarr_result_matches_movie(result, movie, *, identity_timeout=YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS):
    # A confirmed YTS IMDb identity is stronger than descriptive release
    # titles/years (translations, aliases and festival/distribution years).
    # Unknown identity keeps the existing manual title/year fallback; Follow
    # separately requires verification before declaring availability.
    expected_imdb_id = _movie_imdb_id(movie).lower()
    if expected_imdb_id and _is_yts_indexer_name((result or {}).get('indexer')):
        source_url = (result or {}).get('infoUrl') or (result or {}).get('info_url') or ''
        source_imdb_id = _yts_source_imdb_id(source_url, timeout=identity_timeout)
        if source_imdb_id:
            return source_imdb_id == expected_imdb_id
    wanted_titles = {
        _norm_movie_title(title)
        for title in [(movie or {}).get('title', ''), *((movie or {}).get('title_aliases') or [])]
        if _norm_movie_title(title)
    }
    wanted_years = set(_release_year_values(
        (movie or {}).get('release_years')
        or [(movie or {}).get('year', '')]
    ))
    if not wanted_titles:
        return True
    torrent_title = str((result or {}).get('title', '') or '')
    parsed_title, parsed_year = parse_movie_title(torrent_title)
    result_title = _norm_movie_title(parsed_title or torrent_title)
    if result_title not in wanted_titles:
        return False
    if not wanted_years:
        return True
    if str(parsed_year or '') in wanted_years:
        return True
    return any(
        re.search(rf'(?<!\d){re.escape(year)}(?!\d)', torrent_title)
        for year in wanted_years
    )


def _is_timeout_error(error):
    if isinstance(error, (TimeoutError, socket.timeout)):
        return True
    reason = getattr(error, 'reason', None)
    return isinstance(reason, (TimeoutError, socket.timeout))


def _remaining_timeout(deadline_at, timeout):
    if deadline_at is None:
        return timeout
    remaining = int(deadline_at - time.monotonic())
    if remaining <= 0:
        return 0
    return max(1, min(timeout, remaining))




def _prowlarr_result_links(result):
    raw_magnet = str((result or {}).get('magnetUrl') or '').strip()
    raw_download = str((result or {}).get('downloadUrl') or '').strip()
    magnet_url = ''
    download_url = raw_download
    if raw_magnet.lower().startswith('magnet:'):
        magnet_url = raw_magnet
    elif raw_download.lower().startswith('magnet:'):
        magnet_url = raw_download
        download_url = ''
    elif not download_url and re.match(r'^https?://', raw_magnet, flags=re.I):
        download_url = raw_magnet
    info_hash = normalize_torrent_info_hash((result or {}).get('infoHash')) or magnet_hash(magnet_url)
    return {'magnet_url': magnet_url, 'download_url': download_url, 'info_hash': info_hash}


def _magnet_from_http_redirect(error):
    if getattr(error, 'code', None) not in (301, 302, 303, 307, 308):
        return ''
    location = ''
    headers = getattr(error, 'headers', None)
    if headers:
        location = headers.get('Location', '')
    location = str(location or '').strip()
    return location if location.lower().startswith('magnet:') else ''


def _torrent_resolution_from_title(title):
    text = str(title or '').lower()
    if '2160p' in text or '4k' in text or 'uhd' in text:
        return '4K'
    if '1080p' in text or re.search(r'[\.\-_ \[\(]1080[\.\-_ \]\)\[]', text):
        return '1080p'
    if '720p' in text or re.search(r'[\.\-_ \[\(]720[\.\-_ \]\)\[]', text):
        return '720p'
    if '480p' in text or re.search(r'[\.\-_ \[\(]480[\.\-_ \]\)\[]', text):
        return '480p'
    return 'Unknown'


def _yts_rss_variant_from_item(item):
    title = item.findtext('title') or ''
    link = (item.findtext('link') or '').strip()
    description = item.findtext('description') or ''
    enclosure = item.find('enclosure')
    enclosure_url = enclosure.get('url', '') if enclosure is not None else ''
    hash_match = re.search(r'([A-Fa-f0-9]{40})$', enclosure_url)
    if not title or not link or not hash_match:
        return None
    info_hash = hash_match.group(1).upper()
    parsed_title, parsed_year = parse_movie_title(title)
    parsed_title = parsed_title.title() if parsed_title else re.sub(r'\s*\[[^\]]+\]', '', title).strip()
    title_match = re.match(r'^(.*?)\s*\((\d{4})\)', title)
    if title_match:
        parsed_title = title_match.group(1).strip()
        parsed_year = title_match.group(2)
    return {
        'parsed_title': parsed_title,
        'parsed_year': parsed_year or '',
        'variant': {
            'resolution': _torrent_resolution_from_title(title),
            'seeders': 0,
            'magnet_url': f"magnet:?xt=urn:btih:{info_hash}&dn={urllib.parse.quote(title)}",
            'download_url': '',
            'info_hash': info_hash.lower(),
            'info_url': link,
            'indexer': 'YTS RSS',
            'size_human': '?',
            'title': title,
            # RSS has richer source facts; retain them for identity diagnostics.
            'rss_description': description,
            'rss_published_at': item.findtext('pubDate') or '',
        },
    }


def _fetch_yts_rss_latest(limit=100, timeout=20):
    for feed_url in _yts_rss_feeds:
        try:
            req = urllib.request.Request(feed_url, headers={
                'Accept': 'application/rss+xml, application/xml, text/xml',
                'User-Agent': 'CinemaParadiso/2.6 (+https://local.app)',
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                root = _ET.fromstring(resp.read())
            movies = {}
            for item in root.findall('./channel/item'):
                parsed = _yts_rss_variant_from_item(item)
                if not parsed:
                    continue
                key = f"{parsed['parsed_title'].lower()}_{parsed['parsed_year']}"
                if key not in movies:
                    movies[key] = {
                        'parsed_title': parsed['parsed_title'],
                        'parsed_year': parsed['parsed_year'],
                        'variants': [],
                    }
                movies[key]['variants'].append(parsed['variant'])
            rows = []
            for movie in movies.values():
                variants = sorted(
                    movie['variants'],
                    key=lambda item: (get_resolution_rank_str(item.get('resolution')), NumberSafe(item.get('seeders'))),
                    reverse=True,
                )
                best = variants[0] if variants else {}
                rows.append({
                    'parsed_title': movie['parsed_title'],
                    'parsed_year': movie['parsed_year'],
                    'best_seeders': best.get('seeders', 0),
                    'best_resolution': best.get('resolution', 'Unknown'),
                    'indexer': best.get('indexer', 'YTS RSS'),
                    'variants': variants,
                })
            if rows:
                rows = rows[:limit]
                _register_yts_source_urls(variant['info_url'] for row in rows for variant in row['variants'])
                return rows
        except Exception:
            continue
    return []


class MetadataStoreError(RuntimeError):
    pass


def _accepted_identity_record_patch(
    current_record,
    identity,
    *,
    provider,
    source,
    facts=None,
    manual_lock=False,
    manual_locked=None,
    metadata_status='accepted',
    metadata_source=None,
    metadata_accepted=True,
    migration_status=None,
    identity_decision_version=None,
    extra=None,
):
    patch = {
        **(facts or {}),
        **accepted_identity_patch(
            current_record,
            identity,
            source=source,
            manual_lock=manual_lock,
        ),
        'display_provider': provider,
        'metadata_status': metadata_status,
        'metadata_source': metadata_source or source,
        'metadata_accepted': bool(metadata_accepted),
    }
    if manual_locked is not None:
        patch['manual_locked'] = bool(manual_locked)
    elif manual_lock:
        patch['manual_locked'] = True
    if migration_status is not None:
        patch['migration_status'] = migration_status
    if identity_decision_version is not None:
        patch['identity_decision_version'] = identity_decision_version
    if extra:
        patch.update(extra)
    return patch


class PathContext(dict):
    """Independent bounded facts captured before external reconciliation work."""
    generation = 0
    inventory_exists = False
    bootstrap_cutoff = 0
    evidence_revisions = None


class AppMetadataStore:
    _lock_guard = threading.Lock()
    _path_locks = {}
    _identity_operation_lock = threading.RLock()

    def __init__(self, base_dir):
        self.user_data_dir = Path(base_dir).resolve()
        self.base_dir = self.user_data_dir / 'app_metadata'
        self.files_file = self.base_dir / 'files.json'
        self.tmdb_metadata_file = self.base_dir / 'tmdb_metadata.json'
        self.plex_metadata_file = self.base_dir / 'plex_metadata.json'
        self.manual_matches_file = self.base_dir / 'manual_matches.json'
        self.conflicts_file = self.base_dir / 'conflicts.json'
        self.authority_file = self.base_dir / 'metadata_authority.json'
        self.migration_file = self.base_dir / 'metadata_migration.json'
        self.smart_match_file = self.base_dir / 'smart_match.json'
        self.identity_audit_file = self.base_dir / 'identity_audit.json'
        self.identity_audit_fingerprints_file = self.base_dir / 'identity_audit_fingerprints.json'
        self.smart_rename_file = self.base_dir / 'smart_rename_preview.json'
        self.library_inventory_file = self.base_dir / 'library_inventory.json'
        self.poster_overrides_file = self.base_dir / 'poster_overrides.json'
        self.metadata_overrides_file = self.base_dir / 'metadata_overrides.json'
        self.posters_dir = self.base_dir / 'posters'
        self.catalog = _catalog_repository_for(self.user_data_dir)
        self._reconciliation_local = threading.local()

    @staticmethod
    def _reconciliation_identity(record):
        return {key: record.get(key) for key in ('tmdb_id', 'imdb_id', 'plex_guid', 'identity_title', 'identity_year', 'identity_status', 'manual_lock', 'manual_locked', 'identity_source', 'decision_origin')}

    @contextmanager
    def reconciliation_guard(self, path, previous):
        local = self._reconciliation_local
        old = getattr(local, 'expected', None)
        record = self.catalog.get_record('app_metadata/files.json', self._key(path), {})
        # The bounded candidate may already have been superseded before dispatch.
        if self._reconciliation_identity(record) != self._reconciliation_identity(previous):
            raise StaleReconciliationResult('identity changed before reconciliation')
        observed = _metadata_file_facts(path, probe=False)
        local.expected = (self._key(path), self._reconciliation_identity(record), observed.get('size'), observed.get('modified_time'))
        try:
            yield
        finally:
            local.expected = old

    def _check_reconciliation_guard(self, path, current):
        expected = getattr(self._reconciliation_local, 'expected', None)
        if expected and expected[0] == self._key(path):
            observed = _metadata_file_facts(path, probe=False)
            if self._reconciliation_identity(current) != expected[1] or (observed.get('size'), observed.get('modified_time')) != expected[2:]:
                raise StaleReconciliationResult('physical or manual inputs changed during external work')

    def _document_name(self, path):
        return Path(path).resolve().relative_to(self.user_data_dir).as_posix()

    @classmethod
    def _path_lock(cls, path):
        key = os.path.normcase(os.path.abspath(str(path)))
        with cls._lock_guard:
            return cls._path_locks.setdefault(key, threading.RLock())

    @staticmethod
    def _validated_json(raw, fallback, path):
        try:
            data = _json.loads(raw)
        except Exception as error:
            raise MetadataStoreError(f'Invalid metadata JSON: {path}') from error
        if not isinstance(data, type(fallback)):
            raise MetadataStoreError(f'Unexpected metadata JSON type: {path}')
        return data

    def _read_json(self, path, fallback):
        path = Path(path)
        lock = self._path_lock(path)
        with lock:
            try:
                return self.catalog.read_document(self._document_name(path), fallback)
            except Exception as error:
                raise MetadataStoreError(f'Catalog read failed: {path}') from error

    @staticmethod
    def _atomic_write_text(path, text):
        path = Path(path)
        temporary = path.with_name(f'.{path.name}.{uuid.uuid4().hex}.tmp')
        try:
            with open(temporary, 'w', encoding='utf-8', newline='\n') as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass

    def _write_json(self, path, data):
        path = Path(path)
        serialized = _json.dumps(data, indent=2)
        self._validated_json(serialized, data, path)
        lock = self._path_lock(path)
        with lock:
            self.catalog.replace_document(self._document_name(path), data)
            self.catalog.flush_exports()

    def _mutate_json(self, path, fallback, mutate):
        lock = self._path_lock(path)
        with lock:
            data = self._read_json(path, fallback)
            result = mutate(data)
            self._write_json(path, data)
            return result

    def _key(self, path):
        return _norm(str(path or ''))

    def record_file(self, path, facts):
        with self._identity_operation_lock:
            key = self._key(path)
            record = {**(facts or {}), 'path': str(path or ''), 'updated_at': time.time()}
            return self.catalog.upsert_record('app_metadata/files.json', key, record)

    def update_file_record(self, path, patch):
        with self._identity_operation_lock:
            key = self._key(path)
            current = self.catalog.get_record('app_metadata/files.json', key, {})
            self._check_reconciliation_guard(path, current)
            record = {
                **current,
                **(patch or {}),
                'path': str(path or current.get('path', '')),
                'updated_at': time.time(),
            }
            saved = self.catalog.upsert_record('app_metadata/files.json', key, record)
            expected = getattr(self._reconciliation_local, 'expected', None)
            if expected and expected[0] == key:
                self._reconciliation_local.expected = (key, self._reconciliation_identity(saved), *expected[2:])
            return saved

    def update_file_records_bulk(self, records_by_path):
        updates = dict(records_by_path or {})
        if not updates:
            return 0
        with self._identity_operation_lock:
            files = self.catalog.read_document('app_metadata/files.json', {'files': {}}).get('files', {})
            changed = {}
            for path, patch in updates.items():
                key = self._key(path)
                current = files.get(key, {})
                changed[key] = {
                    **current,
                    **(patch or {}),
                    'path': str(path or current.get('path', '')),
                    'updated_at': time.time(),
                }
            self.catalog.upsert_records('app_metadata/files.json', changed)
            return len(changed)

    def save_tmdb_metadata(self, metadata):
        tmdb_id = str((metadata or {}).get('tmdb_id', '') or '').strip()
        if not tmdb_id:
            return {}
        current = self.catalog.get_record('app_metadata/tmdb_metadata.json', tmdb_id, {})
        saved = {**current, **metadata, 'tmdb_id': tmdb_id, 'updated_at': time.time()}
        release_years = _release_year_values([
            *(current.get('release_years') or []),
            *((metadata or {}).get('release_years') or []),
        ])
        if release_years:
            saved['release_years'] = release_years
        saved['release_years_checked_at'] = max(
            float(current.get('release_years_checked_at', 0) or 0),
            float((metadata or {}).get('release_years_checked_at', 0) or 0),
        )
        return self.catalog.upsert_record('app_metadata/tmdb_metadata.json', tmdb_id, saved)

    def get_tmdb_metadata(self, tmdb_id):
        return self.catalog.get_record('app_metadata/tmdb_metadata.json', str(tmdb_id or ''), {})

    def snapshot(self):
        poster_overrides = self._read_json(self.poster_overrides_file, {'overrides': []}).get('overrides', [])
        metadata_overrides = self._read_json(self.metadata_overrides_file, {'overrides': []}).get('overrides', [])
        return {
            'files': self._read_json(self.files_file, {'files': {}}).get('files', {}),
            'tmdb_movies': self._read_json(self.tmdb_metadata_file, {'movies': {}}).get('movies', {}),
            'plex_files': self._read_json(self.plex_metadata_file, {'files': {}}).get('files', {}),
            'manual_matches': self._read_json(self.manual_matches_file, {'matches': {}}).get('matches', {}),
            'conflicts': self._read_json(self.conflicts_file, {'conflicts': {}}).get('conflicts', {}),
            'poster_overrides': poster_overrides,
            'metadata_overrides': metadata_overrides,
            '_poster_override_index': self._index_overrides(poster_overrides),
            '_metadata_override_index': self._index_overrides(metadata_overrides),
        }

    def snapshot_for_paths(self, paths, *, identity_hints=None):
        keys = list(dict.fromkeys(self._key(path) for path in paths))
        context = PathContext()
        with self.catalog.library_read_context() as read:
            connection = read['connection']
            for field, name in (('files', 'files'), ('plex_files', 'plex_metadata'), ('manual_matches', 'manual_matches')):
                context[field] = self.catalog.get_records('app_metadata/' + name + '.json', keys, connection=connection)
            hints = list((identity_hints or {}).values())
            dependencies = [*context['files'].values(), *context['plex_files'].values(), *context['manual_matches'].values(), *hints]
            for key in keys:
                row = context['files'].get(key, {})
                fallback = _coordinator_plex_data(key, row.get('filename') or os.path.basename(key), context)
                if fallback:
                    context['plex_files'].setdefault(key, fallback)
                    dependencies.append(fallback)
            ids = {str(row.get('tmdb_id') or '') for row in dependencies} - {''}
            for offset in range(0, len(keys), 200):
                selected = connection.execute('SELECT DISTINCT cm.tmdb_id FROM canonical_movies cm JOIN canonical_movie_files f ON f.movie_key=cm.movie_key WHERE f.path_key IN (SELECT value FROM json_each(?))', (_json.dumps(keys[offset:offset + 200]),))
                ids.update(str(row[0]) for row in selected if row[0])
            context['tmdb_movies'] = self.catalog.get_records('app_metadata/tmdb_metadata.json', ids, connection=connection)
            identities = {key for row in [*dependencies, *context['tmdb_movies'].values()] for key in _ownership_keys(row)}
            overrides = connection.execute('SELECT DISTINCT o.override_type,o.raw_json FROM movie_overrides o JOIN movie_override_identity_keys k ON k.override_id=o.override_id WHERE k.identity_key IN (SELECT value FROM json_each(?))', (_json.dumps(list(identities)),)).fetchall()
            for kind in ('poster', 'metadata'):
                rows = [_json.loads(row[1]) for row in overrides if row[0] == kind]
                context[kind + '_overrides'] = rows
                context['_' + kind + '_override_index'] = self._index_overrides(rows)
            context['inventory'] = self.catalog.inventory_entries(keys, connection=connection)
            context['conflicts'] = {}
            context.generation = read['generation']
            context.evidence_revisions = {key: hashlib.sha256(_json.dumps([self._reconciliation_identity(row), row.get('size'), row.get('modified_time')], sort_keys=True).encode()).hexdigest() for key, row in context['files'].items()}
            context.inventory_exists = bool(connection.execute("SELECT 1 FROM source_documents WHERE name='app_metadata/library_inventory.json'").fetchone()) or self.library_inventory_file.exists()
            context.bootstrap_cutoff = _library_inventory_bootstrap_cutoff(self) if not context.inventory_exists else 0
        return context

    @staticmethod
    def _index_overrides(overrides):
        index = {}
        for override in overrides or []:
            for key in override.get('identity_keys') or _ownership_keys(override.get('identity', {})):
                index.setdefault(key, []).append(override)
        return index

    @staticmethod
    def _indexed_override(candidate, snapshot, index_name):
        index = (snapshot or {}).get(index_name, {})
        seen = set()
        for key in _ownership_keys(candidate):
            for override in index.get(key, []):
                marker = id(override)
                if marker in seen:
                    continue
                seen.add(marker)
                if len(group_identity_records([candidate, override.get('identity', {})])) == 1:
                    return dict(override)
        return {}

    def repair_authoritative_identities(self, dry_run=True):
        backup_dir = None
        if not dry_run:
            timestamp = time.strftime('%Y%m%d-%H%M%S')
            backup_dir = self.base_dir / 'backups' / timestamp
            backup_dir.mkdir(parents=True, exist_ok=False)
            for source in self.base_dir.glob('*.json'):
                shutil.copy2(source, backup_dir / source.name)
        snapshot = self.snapshot()
        repair = build_identity_repair(
            snapshot.get('files', {}),
            snapshot.get('manual_matches', {}),
            snapshot.get('tmdb_movies', {}),
            snapshot.get('plex_files', {}),
        )
        inventory = self.get_library_inventory()
        recordless = [
            record.get('path') or key
            for key, record in inventory.items()
            if key not in repair['files']
        ]
        report = {
            **repair['report'],
            'recordless_inventory': len(recordless),
            'recordless_paths': recordless,
            'rejected_jobs': 0,
            'dry_run': bool(dry_run),
            'created_at': time.time(),
        }
        storage_errors = []
        try:
            smart_state = self.get_smart_match_state()
        except MetadataStoreError as error:
            smart_state = {}
            storage_errors.append(str(error))
        smart_paths = list(smart_state.get('paths') or [])
        accepted_keys = {
            key for key, record in repair['files'].items()
            if record.get('identity_status') == 'accepted'
        }
        invalid_smart_job = bool(
            smart_paths
            and all(self._key(path) in accepted_keys for path in smart_paths)
        )
        if invalid_smart_job:
            report['rejected_jobs'] = 1
        if storage_errors:
            report['storage_errors'] = storage_errors
            report['rejected_jobs'] += 1
        if dry_run:
            return report

        self._write_json(self.files_file, {
            'files': repair['files'],
            'identity_schema_version': 1,
            'updated_at': time.time(),
        })
        if invalid_smart_job or storage_errors:
            self.save_smart_match_state({
                **smart_state,
                'status': 'invalidated',
                'invalidated_reason': (
                    'Smart Match preview storage was corrupt and has been preserved in the repair backup'
                    if storage_errors
                    else 'All preview paths already have accepted authoritative identities'
                ),
                'updated_at': time.time(),
            })
        audit_state = self.get_identity_audit_state()
        self.save_identity_audit_state({
            **audit_state,
            'status': 'paused' if audit_state.get('status') == 'running' else audit_state.get('status', 'idle'),
            'requires_refresh': True,
            'updated_at': time.time(),
        })
        report['backup_dir'] = str(backup_dir)
        report['dry_run'] = False
        self._write_json(self.base_dir / 'identity_repair_report.json', report)
        return report

    def get_tmdb_metadata_from_snapshot(self, tmdb_id, snapshot):
        return (snapshot or {}).get('tmdb_movies', {}).get(str(tmdb_id or ''), {})

    def get_manual_match_from_snapshot(self, path, snapshot):
        return (snapshot or {}).get('manual_matches', {}).get(self._key(path), {})

    def save_plex_metadata(self, path, metadata):
        key = self._key(path)
        record = {**(metadata or {}), 'path': str(path or ''), 'updated_at': time.time()}
        return self.catalog.upsert_record('app_metadata/plex_metadata.json', key, record)

    def get_plex_metadata(self, path):
        return self.catalog.get_record('app_metadata/plex_metadata.json', self._key(path), {})

    def get_plex_metadata_by_poster_url(self, poster_url):
        thumb = _plex_thumb_from_poster_url(poster_url)
        if not thumb:
            return {}
        return self.catalog.find_plex_metadata_by_thumbs([thumb]).get(thumb, {})

    def accept_tmdb_identity(
        self,
        path,
        tmdb_metadata,
        *,
        source,
        decision_origin,
        manual_lock=False,
        persist_manual=False,
        facts=None,
    ):
        with self._identity_operation_lock:
            self._check_reconciliation_guard(path, self.catalog.get_record('app_metadata/files.json', self._key(path), {}))
            metadata = self.save_tmdb_metadata(_normalize_tmdb_metadata(tmdb_metadata))
            tmdb_id = str(metadata.get('tmdb_id', '') or '').strip()
            if not tmdb_id:
                raise ValueError('tmdb_id is required')
            key = self._key(path)
            match = {
                'path': str(path or ''),
                'provider': 'tmdb',
                'source': source,
                'decision_origin': decision_origin,
                'decision_actor': 'user' if decision_origin == 'user_manual' else 'system',
                'tmdb_id': tmdb_id,
                'title': metadata.get('title', ''),
                'year': str(metadata.get('year', '') or ''),
                'imdb_id': str(metadata.get('imdb_id', '') or ''),
                'poster_url': metadata.get('poster_url', ''),
                'accepted': True,
                'updated_at': time.time(),
            }
            if persist_manual:
                self.catalog.upsert_record('app_metadata/manual_matches.json', key, match)
            else:
                self.catalog.delete_records('app_metadata/manual_matches.json', [key])
            current = self.catalog.get_record('app_metadata/files.json', key, {})
            self.update_file_record(path, _accepted_identity_record_patch(
                current,
                metadata,
                provider='tmdb',
                source=source,
                facts=facts,
                manual_lock=manual_lock,
                manual_locked=manual_lock,
                migration_status='matched',
                extra={
                    'decision_origin': decision_origin,
                    'decision_actor': match['decision_actor'],
                    'manual_lock': bool(manual_lock),
                    'manual_locked': bool(manual_lock),
                },
            ))
            return match

    def apply_tmdb_match(self, path, tmdb_metadata, *, facts=None):
        return self.accept_tmdb_identity(
            path,
            tmdb_metadata,
            source='manual_tmdb',
            decision_origin='user_manual',
            manual_lock=True,
            persist_manual=True,
            facts=facts,
        )

    def accept_plex_identity(
        self,
        path,
        plex_metadata,
        *,
        source,
        decision_origin,
        manual_lock=False,
        persist_manual=False,
        facts=None,
    ):
        with self._identity_operation_lock:
            self._check_reconciliation_guard(path, self.catalog.get_record('app_metadata/files.json', self._key(path), {}))
            saved = self.save_plex_metadata(path, plex_metadata)
            key = self._key(path)
            match = {
                'path': str(path or ''),
                'provider': 'plex',
                'source': source,
                'decision_origin': decision_origin,
                'decision_actor': 'user' if decision_origin == 'user_manual' else 'system',
                'rating_key': str((plex_metadata or {}).get('rating_key', '') or ''),
                'accepted': True,
                'updated_at': time.time(),
            }
            if persist_manual:
                self.catalog.upsert_record('app_metadata/manual_matches.json', key, match)
            else:
                self.catalog.delete_records('app_metadata/manual_matches.json', [key])
            current = self.catalog.get_record('app_metadata/files.json', key, {})
            self.update_file_record(path, _accepted_identity_record_patch(
                current,
                {
                    'title': saved.get('plex_title', ''),
                    'year': saved.get('plex_year', ''),
                    'tmdb_id': saved.get('tmdb_id', ''),
                    'imdb_id': saved.get('imdb_id', ''),
                    'plex_guid': saved.get('plex_guid', ''),
                    'rating_key': saved.get('rating_key', ''),
                },
                provider='plex',
                source=source,
                facts=facts,
                manual_lock=manual_lock,
                manual_locked=manual_lock,
                migration_status='matched',
                extra={
                    'decision_origin': decision_origin,
                    'decision_actor': match['decision_actor'],
                    'manual_lock': bool(manual_lock),
                    'manual_locked': bool(manual_lock),
                },
            ))
            return {**match, **saved}

    def apply_plex_match(self, path, plex_metadata, *, facts=None):
        return self.accept_plex_identity(
            path,
            plex_metadata,
            source='manual_plex',
            decision_origin='user_manual',
            manual_lock=True,
            persist_manual=True,
            facts=facts,
        )

    def get_manual_match(self, path):
        return self.catalog.get_record('app_metadata/manual_matches.json', self._key(path), {})

    def record_conflict(self, path, conflict):
        data = self._read_json(self.conflicts_file, {'conflicts': {}})
        data.setdefault('conflicts', {})
        key = self._key(path)
        data['conflicts'][key] = {**(conflict or {}), 'path': str(path or ''), 'updated_at': time.time()}
        self._write_json(self.conflicts_file, data)
        return data['conflicts'][key]

    def get_authority_state(self):
        return self._read_json(self.authority_file, {})

    def save_authority_state(self, state):
        payload = {**(state or {}), 'updated_at': time.time()}
        self._write_json(self.authority_file, payload)
        return payload

    def get_migration_state(self):
        return self._read_json(self.migration_file, {})

    def save_migration_state(self, state):
        self._write_json(self.migration_file, state or {})
        return state or {}

    def get_smart_match_state(self):
        return self._read_json(self.smart_match_file, {})

    def save_smart_match_state(self, state):
        self._write_json(self.smart_match_file, state or {})
        return state or {}

    def get_identity_audit_state(self):
        return self._read_json(self.identity_audit_file, {})

    def save_identity_audit_state(self, state):
        self._write_json(self.identity_audit_file, state or {})
        return state or {}

    def get_identity_audit_fingerprints(self):
        return self._read_json(
            self.identity_audit_fingerprints_file,
            {'files': {}},
        ).get('files', {})

    def get_identity_audit_fingerprint(self, path):
        return self.catalog.get_record(
            'app_metadata/identity_audit_fingerprints.json',
            self._key(path),
            {},
        )

    def save_identity_audit_fingerprint(self, path, fingerprint):
        payload = {
            **(fingerprint or {}),
            'path': str(path or ''),
            'verified_at': time.time(),
        }
        return self.catalog.upsert_record(
            'app_metadata/identity_audit_fingerprints.json',
            self._key(path),
            payload,
        )

    def get_smart_rename_preview(self):
        return self._read_json(self.smart_rename_file, {})

    def save_smart_rename_preview(self, preview):
        self._write_json(self.smart_rename_file, preview or {})
        return preview or {}

    def get_library_inventory(self):
        return self._read_json(self.library_inventory_file, {'files': {}}).get('files', {})

    def has_library_inventory(self):
        return self.library_inventory_file.exists() or self.catalog.has_document(
            self._document_name(self.library_inventory_file)
        )

    def save_library_inventory(self, inventory):
        files = inventory or {}
        lock = self._path_lock(self.library_inventory_file)
        with lock:
            document_name = self._document_name(self.library_inventory_file)
            if self.has_library_inventory() and self.get_library_inventory() == files:
                return files
            payload = {'files': files, 'updated_at': time.time()}
            self.catalog.replace_operational_document(
                document_name,
                payload,
            )
            self.catalog.flush_exports()
        return files

    def migrate_path_records(self, old_path, new_path):
        old_key = self._key(old_path)
        new_key = self._key(new_path)
        filename = os.path.basename(new_path)
        facts = _metadata_file_facts(new_path, probe=True)
        self.catalog.migrate_path_records(old_key, new_key, new_path, file_patch={
            **facts,
            'identity_evidence_changed': True,
            'updated_at': time.time(),
        })
        migration = self.get_migration_state()
        changed = False
        for field in ('paths', 'review_paths', 'failed_paths'):
            values = migration.get(field, [])
            replaced = [str(new_path) if self._key(value) == old_key else value for value in values]
            if replaced != values:
                migration[field] = replaced
                changed = True
        if changed:
            self.save_migration_state(migration)
        audit = self.get_identity_audit_state()
        audit_paths = audit.get('paths', [])
        replaced = [str(new_path) if self._key(value) == old_key else value for value in audit_paths]
        if replaced != audit_paths:
            audit['paths'] = replaced
            self.save_identity_audit_state(audit)

    def remove_path_records(self, path):
        self._remove_path_keys({self._key(path)})

    def prune_missing_path_records(self, current_path_keys, roots=None):
        current = {self._key(path) for path in current_path_keys}
        records = self.catalog.path_keys_under_roots(roots) if roots else self._read_json(self.files_file, {'files': {}}).get('files', {})
        roots = [self._key(root) for root in (roots or []) if root]

        def inside_roots(path_key):
            if not roots:
                return True
            for root in roots:
                try:
                    if os.path.commonpath((path_key, root)) == root:
                        return True
                except ValueError:
                    continue
            return False

        stale = {
            path_key
            for path_key in records
            if inside_roots(path_key) and path_key not in current
        }
        if stale:
            self._remove_path_keys(stale)
        return len(stale)

    def _remove_path_keys(self, path_keys):
        path_keys = {self._key(path) for path in path_keys}
        self.catalog.remove_path_records(path_keys)
        migration = self.get_migration_state()
        changed = False
        for field in ('paths', 'review_paths', 'failed_paths'):
            values = migration.get(field, [])
            kept = [value for value in values if self._key(value) not in path_keys]
            if kept != values:
                migration[field] = kept
                changed = True
        if changed:
            self.save_migration_state(migration)
        audit = self.get_identity_audit_state()
        audit_paths = audit.get('paths', [])
        kept = [value for value in audit_paths if self._key(value) not in path_keys]
        if kept != audit_paths:
            audit['paths'] = kept
            self.save_identity_audit_state(audit)

    def get_poster_override(self, identity, snapshot=None):
        candidate = _poster_identity(identity)
        if not _ownership_keys(candidate):
            return {}
        if snapshot is not None:
            return self._indexed_override(candidate, snapshot, '_poster_override_index')
        overrides = (
            self._read_json(self.poster_overrides_file, {'overrides': []}).get('overrides', [])
        )
        for override in overrides:
            if len(group_identity_records([candidate, override.get('identity', {})])) == 1:
                return dict(override)
        return {}

    def save_poster_override(self, identity, source, image_bytes, extension):
        identity = _poster_identity(identity)
        if not _ownership_keys(identity):
            raise ValueError('Stable movie identity is required')
        extension = str(extension or '').lower()
        if extension not in {'.jpg', '.png', '.webp'}:
            raise ValueError('Unsupported poster image format')
        self.posters_dir.mkdir(parents=True, exist_ok=True)
        filename = f"{uuid.uuid4().hex}{extension}"
        destination = self.posters_dir / filename
        with open(destination, 'wb') as file:
            file.write(image_bytes)
        data = self._read_json(self.poster_overrides_file, {'overrides': []})
        overrides = data.setdefault('overrides', [])
        replaced = []
        kept = []
        for override in overrides:
            if len(group_identity_records([identity, override.get('identity', {})])) == 1:
                replaced.append(override)
            else:
                kept.append(override)
        record = {
            'id': uuid.uuid4().hex,
            'identity': identity,
            'identity_keys': _ownership_keys(identity),
            'source': source,
            'filename': filename,
            'poster_url': f"/api/library/posters/image/{filename}",
            'locked': True,
            'updated_at': time.time(),
        }
        data['overrides'] = [*kept, record]
        self._write_json(self.poster_overrides_file, data)
        referenced = {item.get('filename') for item in data['overrides']}
        for override in replaced:
            old_filename = override.get('filename')
            if old_filename and old_filename not in referenced:
                try:
                    (self.posters_dir / old_filename).unlink()
                except OSError:
                    pass
        return record

    def reset_poster_override(self, identity):
        identity = _poster_identity(identity)
        data = self._read_json(self.poster_overrides_file, {'overrides': []})
        removed = []
        kept = []
        for override in data.setdefault('overrides', []):
            if len(group_identity_records([identity, override.get('identity', {})])) == 1:
                removed.append(override)
            else:
                kept.append(override)
        data['overrides'] = kept
        self._write_json(self.poster_overrides_file, data)
        referenced = {item.get('filename') for item in kept}
        for override in removed:
            filename = override.get('filename')
            if filename and filename not in referenced:
                try:
                    (self.posters_dir / filename).unlink()
                except OSError:
                    pass
        return bool(removed)

    def get_metadata_override(self, identity, snapshot=None):
        candidate = _poster_identity(identity)
        if not _ownership_keys(candidate):
            return {}
        if snapshot is not None:
            return self._indexed_override(candidate, snapshot, '_metadata_override_index')
        overrides = (
            self._read_json(self.metadata_overrides_file, {'overrides': []}).get('overrides', [])
        )
        for override in overrides:
            if len(group_identity_records([candidate, override.get('identity', {})])) == 1:
                return dict(override)
        return {}

    def save_metadata_override(self, identity, title, year):
        identity = _poster_identity(identity)
        if not _ownership_keys(identity):
            raise ValueError('Stable movie identity is required')
        title = re.sub(r'\s+', ' ', str(title or '').strip())
        year = str(year or '').strip()
        if not title:
            raise ValueError('Title is required')
        if year and (len(year) != 4 or not year.isdigit()):
            raise ValueError('Year must be four digits')
        data = self._read_json(self.metadata_overrides_file, {'overrides': []})
        kept = [
            override for override in data.setdefault('overrides', [])
            if len(group_identity_records([identity, override.get('identity', {})])) != 1
        ]
        record = {
            'id': uuid.uuid4().hex,
            'identity': identity,
            'identity_keys': _ownership_keys(identity),
            'title': title,
            'year': year,
            'locked': True,
            'updated_at': time.time(),
        }
        data['overrides'] = [*kept, record]
        self._write_json(self.metadata_overrides_file, data)
        return record

    def reset_metadata_override(self, identity):
        identity = _poster_identity(identity)
        data = self._read_json(self.metadata_overrides_file, {'overrides': []})
        overrides = data.setdefault('overrides', [])
        kept = [
            override for override in overrides
            if len(group_identity_records([identity, override.get('identity', {})])) != 1
        ]
        changed = len(kept) != len(overrides)
        data['overrides'] = kept
        self._write_json(self.metadata_overrides_file, data)
        return changed


def _metadata_store():
    return AppMetadataStore(Path(_user_data_dir))


def _migrate_library_path(old_path, new_path):
    _metadata_store().migrate_path_records(old_path, new_path)
    old_norm = _norm(old_path)
    new_norm = _norm(new_path)
    for cache in (_plex_cache, _plex_unmatched):
        if old_norm in cache:
            record = dict(cache.pop(old_norm) or {})
            record['path'] = str(new_path)
            cache[new_norm] = record
    old_filename = os.path.basename(old_path).lower()
    new_filename = os.path.basename(new_path).lower()
    for cache in (_plex_matched_by_fname, _plex_unmatched_by_fname):
        if old_filename in cache:
            record = dict(cache.pop(old_filename) or {})
            record['path'] = str(new_path)
            cache[new_filename] = record
    _library_cache.clear()


def _evict_removed_library_path_from_caches(path):
    path_norm = _norm(path)
    for cache in (_plex_cache, _plex_unmatched):
        cache.pop(path_norm, None)
    filename = os.path.basename(path).lower()
    for cache in (_plex_matched_by_fname, _plex_unmatched_by_fname):
        cached = cache.get(filename) or {}
        if not cached or _norm(cached.get('path', '')) == path_norm:
            cache.pop(filename, None)
    _library_cache.clear()


def _library_mutation_service():
    return LibraryMutationService(
        get_movies_dirs(),
        _metadata_store(),
        VIDEO_EXTENSIONS,
    )


def _delete_library_file(path, *, use_trash=True):
    service = _library_mutation_service()
    result = service.delete(path, use_trash=use_trash)
    _evict_removed_library_path_from_caches(result['deleted'])
    generation = _catalog_repository().generation('media')
    _catalog_event_broker.publish(
        generation,
        reason='library-delete',
        changed_count=1,
        correlation_id=f"delete:{time.time_ns()}",
    )
    return {**result, 'catalog_generation': generation}


def _plan_library_file_deletions(paths):
    return _library_mutation_service().plan_deletions(paths, whole_movie_folders=True)


def _duplicate_audio_language_losses(paths):
    selected = {_norm(os.path.abspath(str(path))) for path in paths}
    losses = []
    for group in _maintenance_audit_from_catalog().get('storage', {}).get('groups', []):
        for item in group.get('files', []):
            languages = [str(language) for language in item.get('audio_language_losses', []) if str(language)]
            if (
                _norm(os.path.abspath(str(item.get('path') or ''))) in selected
                and languages
            ):
                losses.append({
                    'path': os.path.abspath(str(item.get('path') or '')),
                    'filename': str(item.get('filename') or os.path.basename(str(item.get('path') or ''))),
                    'languages': languages,
                    'keeper': str(item.get('comparison_peer') or ''),
                })
    return losses


def _require_audio_language_loss_confirmation(paths, confirmations):
    losses = _duplicate_audio_language_losses(paths)
    confirmed = {}
    for confirmation in confirmations or []:
        if not isinstance(confirmation, dict) or not str(confirmation.get('path') or '').strip():
            continue
        confirmed[_norm(os.path.abspath(str(confirmation['path'])))] = sorted(
            str(language) for language in confirmation.get('languages', []) if str(language)
        )
    missing = [
        loss for loss in losses
        if confirmed.get(_norm(loss['path'])) != sorted(loss['languages'])
    ]
    if missing:
        return {
            'error': 'Explicit confirmation is required because deletion loses an audio language track.',
            'confirmation_required': 'audio_language_loss',
            'audio_language_losses': missing,
        }
    return None


def _delete_library_files(paths, *, use_trash=True, allowed_folder_targets=None):
    result = _library_mutation_service().delete_many(
        paths,
        use_trash=use_trash,
        whole_movie_folders=True,
        allowed_folder_targets=allowed_folder_targets,
    )
    for path in result['deleted_paths']:
        _evict_removed_library_path_from_caches(path)
    generation = _catalog_repository().generation('media')
    if result['deleted_paths']:
        _catalog_event_broker.publish(
            generation,
            reason='library-delete',
            changed_count=len(result['deleted_paths']),
            correlation_id=f"delete:{time.time_ns()}",
        )
    return {**result, 'catalog_generation': generation}


def _year_from_movie(movie, fallback=''):
    release = str((movie or {}).get('release_date', '') or '')
    year = str((movie or {}).get('year', '') or '')
    return release[:4] if release else year or str(fallback or '')


def _normalize_tmdb_genres(raw):
    if not raw:
        return []
    genres = []
    for item in raw:
        if isinstance(item, dict):
            name = item.get('name')
            if name:
                genres.append(name)
        elif isinstance(item, int) and item in _tmdb_genres:
            genres.append(_tmdb_genres[item])
        elif isinstance(item, str):
            genres.append(item)
    return genres[:5]


def _normalize_tmdb_metadata(movie):
    movie = movie or {}
    tmdb_id = str(movie.get('tmdb_id', '') or movie.get('id', '') or '').strip()
    poster = movie.get('poster_url') or _tmdb_image_url(movie.get('poster_path'), 'w342')
    backdrop = movie.get('backdrop_url') or _tmdb_image_url(movie.get('backdrop_path'), 'w780')
    vote = movie.get('tmdb_rating', '')
    if not vote:
        raw_vote = movie.get('vote_average', 0)
        vote = f"{raw_vote:.1f}" if isinstance(raw_vote, (int, float)) and raw_vote else ''
    vote_count = movie.get('tmdb_vote_count', movie.get('vote_count', 0) or 0)
    try:
        vote_count = int(vote_count or 0)
    except Exception:
        vote_count = 0
    lang = movie.get('original_language', '')
    country = movie.get('country', '')
    countries = movie.get('origin_country') or movie.get('production_countries') or []
    if not country and countries:
        first = countries[0]
        country = first.get('iso_3166_1', '') if isinstance(first, dict) else str(first or '')
    if not country and lang:
        country = _LANG_COUNTRY.get(lang, '')
    return {
        'tmdb_id': tmdb_id,
        'imdb_id': str(movie.get('imdb_id', '') or ''),
        'title': movie.get('title') or movie.get('name') or '',
        'original_title': movie.get('original_title') or movie.get('original_name') or '',
        'original_language': lang,
        'year': _year_from_movie(movie),
        'poster_url': poster,
        'backdrop_url': backdrop,
        'genres': _normalize_tmdb_genres(movie.get('genres') or movie.get('genre_ids') or []),
        'tmdb_rating': str(vote or ''),
        'tmdb_vote_count': vote_count,
        'popularity': float(movie.get('popularity', 0) or 0),
        'plot': movie.get('plot') or movie.get('overview', ''),
        'language': movie.get('language') or _LANG_NAMES.get(lang, lang.upper() if lang else ''),
        'country': country,
        'country_flag': movie.get('country_flag') or _country_flag(country),
        'release_date': movie.get('release_date', '') or '',
        **({'release_schedule': movie['release_schedule']} if isinstance(movie.get('release_schedule'), dict) else {}),
        'release_years': _tmdb_release_year_values(movie),
        'release_years_checked_at': float(movie.get('release_years_checked_at', 0) or 0),
        'runtime': movie.get('runtime'),
        'tagline': movie.get('tagline', ''),
        'directors': movie.get('directors', []),
        'director': movie.get('director', {}),
        'writers': movie.get('writers', []) if isinstance(movie.get('writers', []), list) else [],
        'cast': movie.get('cast', []),
        'collection': movie.get('collection', {}),
        'certification': str(movie.get('certification', '') or ''),
        'keywords': movie.get('keywords', []) if isinstance(movie.get('keywords', []), list) else [],
        'trailer_url': movie.get('trailer_url', ''),
        'match_source': movie.get('match_source', ''),
        'adult': bool(movie.get('adult', False)),
    }


def _tmdb_is_auto_accepted(file_facts, tmdb_data):
    if not tmdb_data:
        return False
    if tmdb_data.get('match_source') == 'plex_tmdb_id':
        return True
    return _same_public_identity(
        file_facts.get('parsed_title', ''),
        file_facts.get('parsed_year', ''),
        tmdb_data.get('title', ''),
        tmdb_data.get('year', ''),
    )


def _metadata_is_pending(file_facts):
    return str((file_facts or {}).get('ingest_status') or '') == 'pending'


def _metadata_missing_status(file_facts):
    if _metadata_is_pending(file_facts):
        return 'pending'
    if str((file_facts or {}).get('stored_metadata_status') or '') == 'needs_review':
        return 'needs_review'
    return 'unmatched'


def _plex_to_canonical(plex_data, source='plex'):
    return {
        'accepted': True,
        'status': 'accepted',
        'source': source,
        'title': plex_data.get('plex_title', ''),
        'year': str(plex_data.get('plex_year', '') or ''),
        'tmdb_id': str(plex_data.get('tmdb_id', '') or ''),
        'imdb_id': str(plex_data.get('imdb_id', '') or ''),
        'plex_guid': str(plex_data.get('plex_guid', '') or ''),
        'poster_url': plex_data.get('plex_poster', ''),
        'genres': plex_data.get('plex_genres', []),
        'plot': plex_data.get('plex_summary', ''),
        'summary': plex_data.get('plex_summary', ''),
        'rating': plex_data.get('plex_rating', ''),
        'plex_rating': plex_data.get('plex_rating', ''),
        'tmdb_rating': '',
        'tmdb_vote_count': 0,
        'language': plex_data.get('plex_language', ''),
        'country': plex_data.get('plex_country', ''),
        'country_flag': plex_data.get('plex_country_flag', ''),
        'directors': plex_data.get('plex_directors', []),
        'director': (plex_data.get('plex_directors') or [{}])[0] if plex_data.get('plex_directors') else {},
        'cast': plex_data.get('plex_cast', []),
    }


def _tmdb_to_canonical(tmdb_data, source='tmdb'):
    metadata = _normalize_tmdb_metadata(tmdb_data)
    return {
        **metadata,
        'accepted': True,
        'status': 'accepted',
        'source': source,
        'summary': metadata.get('plot', ''),
        'rating': metadata.get('tmdb_rating', ''),
    }


def _canonical_provider_metadata(display_provider='', tmdb_data=None, plex_data=None):
    """Select and normalize the single provider payload used for display metadata."""
    tmdb_data = tmdb_data or {}
    plex_data = plex_data or {}
    has_tmdb = bool(tmdb_data.get('tmdb_id') and tmdb_data.get('title'))
    has_plex = bool(plex_data.get('plex_title'))
    if display_provider == 'plex' and has_plex:
        return _plex_to_canonical(plex_data, 'plex_snapshot')
    if display_provider == 'tmdb' and has_tmdb:
        return _tmdb_to_canonical(tmdb_data, 'tmdb_snapshot')
    if has_tmdb:
        return _tmdb_to_canonical(tmdb_data, 'tmdb_snapshot')
    if has_plex:
        return _plex_to_canonical(plex_data, 'plex_snapshot')
    return {}


def _build_canonical_metadata(
    file_facts,
    plex_data=None,
    tmdb_data=None,
    manual_match=None,
    display_provider='',
    file_record=None,
):
    authoritative_record_supplied = file_record is not None
    file_facts = file_facts or {}
    plex_data = plex_data or {}
    tmdb_data = tmdb_data or {}
    manual_match = manual_match or {}
    file_record = file_record or {}
    has_plex = bool(plex_data.get('plex_title'))
    has_tmdb = bool(tmdb_data.get('tmdb_id') and tmdb_data.get('title'))
    provider_metadata = _canonical_provider_metadata(display_provider, tmdb_data, plex_data)

    resolved = resolve_authoritative_identity(
        file_record,
        provider_metadata=provider_metadata,
        fallback={
            'title': file_facts.get('parsed_title', ''),
            'year': file_facts.get('parsed_year', ''),
        },
    )
    if resolved.get('accepted'):
        canonical = provider_metadata or {
            'poster_url': '',
            'genres': [],
            'plot': '',
            'summary': '',
            'rating': '',
            'tmdb_rating': '',
            'tmdb_vote_count': 0,
        }
        return {
            **canonical,
            'accepted': True,
            'status': 'accepted',
            'identity_status': 'accepted',
            'enrichment_status': resolved.get('enrichment_state', 'incomplete'),
            'source': resolved.get('identity_source') or canonical.get('source', ''),
            'detail_provider': canonical.get('source', ''),
            'title': resolved.get('title') or canonical.get('title', ''),
            'year': resolved.get('year') or canonical.get('year', ''),
            'tmdb_id': resolved.get('tmdb_id') or canonical.get('tmdb_id', ''),
            'imdb_id': resolved.get('imdb_id') or canonical.get('imdb_id', ''),
            'plex_guid': resolved.get('plex_guid') or canonical.get('plex_guid', ''),
            'identity_revision': resolved.get('identity_revision', 0),
        }

    if authoritative_record_supplied:
        identity_status = resolved.get('identity_state', 'unmatched')
        if file_record.get('ingest_status') == 'pending' or file_record.get('metadata_status') == 'pending':
            identity_status = 'pending'
        candidate = tmdb_data if has_tmdb else {}
        return {
            **(_tmdb_to_canonical(candidate, 'tmdb_candidate') if candidate else {}),
            'accepted': False,
            'status': 'needs_review' if identity_status == 'review' else identity_status,
            'identity_status': identity_status,
            'enrichment_status': resolved.get('enrichment_state', 'incomplete'),
            'source': '',
            'detail_provider': _tmdb_to_canonical(candidate, 'tmdb_candidate').get('source', '') if candidate else '',
            'title': candidate.get('title', '') if candidate else '',
            'year': str(candidate.get('year', '') or '') if candidate else '',
            'tmdb_id': str(candidate.get('tmdb_id', '') or '') if candidate else '',
            'imdb_id': str(candidate.get('imdb_id', '') or '') if candidate else '',
            'poster_url': candidate.get('poster_url', '') if candidate else '',
            'genres': candidate.get('genres', []) if candidate else [],
            'plot': candidate.get('plot', '') if candidate else '',
            'summary': candidate.get('summary', '') if candidate else '',
            'rating': candidate.get('tmdb_rating', '') if candidate else '',
            'tmdb_rating': candidate.get('tmdb_rating', '') if candidate else '',
            'tmdb_vote_count': candidate.get('tmdb_vote_count', 0) if candidate else 0,
            'identity_revision': resolved.get('identity_revision', 0),
        }

    if manual_match.get('provider') == 'tmdb' and has_tmdb:
        return _tmdb_to_canonical(tmdb_data, 'manual_tmdb')

    if display_provider == 'tmdb':
        if has_tmdb:
            return _tmdb_to_canonical(tmdb_data, 'tmdb_snapshot')
        status = _metadata_missing_status(file_facts)
        return {
            'accepted': False,
            'status': status,
            'source': 'filename',
            'title': '',
            'year': '',
            'tmdb_id': '',
            'imdb_id': '',
            'poster_url': '',
            'genres': [],
            'plot': '',
            'summary': '',
            'rating': '',
            'tmdb_rating': '',
            'tmdb_vote_count': 0,
        }

    if display_provider == 'plex':
        if has_plex:
            return _plex_to_canonical(plex_data, 'plex_snapshot')
        status = _metadata_missing_status(file_facts)
        return {
            'accepted': False,
            'status': status,
            'source': 'filename',
            'title': '',
            'year': '',
            'tmdb_id': '',
            'imdb_id': '',
            'poster_url': '',
            'genres': [],
            'plot': '',
            'summary': '',
            'rating': '',
            'tmdb_rating': '',
            'tmdb_vote_count': 0,
        }

    if display_provider == 'filename':
        status = _metadata_missing_status(file_facts)
        return {
            'accepted': False,
            'status': status,
            'source': 'filename',
            'title': '',
            'year': '',
            'tmdb_id': '',
            'imdb_id': '',
            'poster_url': '',
            'genres': [],
            'plot': '',
            'summary': '',
            'rating': '',
            'tmdb_rating': '',
            'tmdb_vote_count': 0,
        }

    if manual_match.get('provider') == 'plex' and has_plex and not has_tmdb:
        return _plex_to_canonical(plex_data, 'manual_plex')

    if has_plex and has_tmdb and tmdb_data.get('match_source') != 'plex_tmdb_id':
        if not _same_public_identity(
            plex_data.get('plex_title', ''),
            plex_data.get('plex_year', ''),
            tmdb_data.get('title', ''),
            tmdb_data.get('year', ''),
        ):
            return {
                'accepted': False,
                'status': 'conflict',
                'source': '',
                'title': '',
                'year': '',
                'tmdb_id': str(tmdb_data.get('tmdb_id', '') or ''),
                'plex_title': plex_data.get('plex_title', ''),
                'plex_year': str(plex_data.get('plex_year', '') or ''),
                'tmdb_title': tmdb_data.get('title', ''),
                'tmdb_year': str(tmdb_data.get('year', '') or ''),
            }

    if has_tmdb and _tmdb_is_auto_accepted(file_facts, tmdb_data):
        return _tmdb_to_canonical(tmdb_data, 'tmdb')

    if has_tmdb:
        return {
            **_tmdb_to_canonical(tmdb_data, 'tmdb_candidate'),
            'accepted': False,
            'status': 'needs_review',
            'source': '',
        }

    if has_plex:
        return _plex_to_canonical(plex_data, 'plex')

    status = _metadata_missing_status(file_facts)
    return {
        'accepted': False,
        'status': status,
        'source': '',
        'title': '',
        'year': '',
        'tmdb_id': '',
        'imdb_id': '',
        'poster_url': '',
        'genres': [],
        'plot': '',
        'summary': '',
        'rating': '',
        'tmdb_rating': '',
        'tmdb_vote_count': 0,
    }


def _poster_identity(identity):
    identity = identity or {}
    return {
        'tmdb_id': str(identity.get('tmdb_id', '') or '').strip(),
        'imdb_id': str(identity.get('imdb_id', '') or '').strip(),
        'plex_guid': str(identity.get('plex_guid', '') or '').strip(),
        'title': str(identity.get('title', '') or '').strip(),
        'year': str(identity.get('year', '') or '').strip(),
    }


def _poster_identity_for_movie(file_facts, canonical, plex_data=None):
    plex_data = plex_data or {}
    return _poster_identity({
        'tmdb_id': canonical.get('tmdb_id') or plex_data.get('tmdb_id'),
        'imdb_id': canonical.get('imdb_id') or plex_data.get('imdb_id'),
        'plex_guid': canonical.get('plex_guid') or plex_data.get('plex_guid'),
        'title': canonical.get('title') or plex_data.get('plex_title') or file_facts.get('parsed_title'),
        'year': canonical.get('year') or plex_data.get('plex_year') or file_facts.get('parsed_year'),
    })


def _apply_poster_override(canonical, identity, store=None, snapshot=None):
    canonical = dict(canonical or {})
    if not canonical.get('accepted'):
        return canonical
    store = store or _metadata_store()
    override = store.get_poster_override(identity, snapshot=snapshot)
    if not override:
        return canonical
    return {
        **canonical,
        'poster_url': override.get('poster_url', canonical.get('poster_url', '')),
        'poster_override': True,
        'poster_override_source': override.get('source', ''),
        'poster_override_locked': bool(override.get('locked')),
    }


def _apply_metadata_override(canonical, identity, store=None, snapshot=None):
    canonical = dict(canonical or {})
    if not canonical.get('accepted'):
        return canonical
    store = store or _metadata_store()
    override = store.get_metadata_override(identity, snapshot=snapshot)
    if not override:
        return canonical
    return {
        **canonical,
        'provider_title': canonical.get('title', ''),
        'provider_year': str(canonical.get('year', '') or ''),
        'title': override.get('title', canonical.get('title', '')),
        'year': str(override.get('year', canonical.get('year', '')) or ''),
        'metadata_override': True,
        'metadata_override_locked': bool(override.get('locked')),
    }
_TV_RE = re.compile(
    r'(?:s\d{1,2}e\d{1,2}|\d{1,2}x\d{2}|season[\s._-]*\d|episode[\s._-]*\d'
    r'|\bep[\s._-]*\d{1,3}\b|complete[\s._-]+series|\bcomplete[\s._-]+season)',
    re.IGNORECASE
)
_MOVIE_FOLDER_RE = re.compile(r'\b(19|20)\d{2}\b')  # folder name looks like a movie title
_LANG_NAMES = {
    'en':'English','fr':'French','es':'Spanish','de':'German','it':'Italian',
    'pt':'Portuguese','ru':'Russian','ja':'Japanese','ko':'Korean','zh':'Chinese',
    'ar':'Arabic','hi':'Hindi','tr':'Turkish','nl':'Dutch','sv':'Swedish',
    'pl':'Polish','da':'Danish','fi':'Finnish','no':'Norwegian','th':'Thai',
    'vi':'Vietnamese','id':'Indonesian','cs':'Czech','hu':'Hungarian','ro':'Romanian',
}
_LANG_COUNTRY = {
    'en':'US','fr':'FR','es':'ES','de':'DE','it':'IT','pt':'PT','ru':'RU',
    'ja':'JP','ko':'KR','zh':'CN','ar':'SA','hi':'IN','tr':'TR','nl':'NL',
    'sv':'SE','pl':'PL','da':'DK','fi':'FI','no':'NO','th':'TH','vi':'VN',
    'id':'ID','cs':'CZ','hu':'HU','ro':'RO',
}
def _country_flag(code):
    if not code or len(code) != 2: return ''
    return chr(ord(code[0].upper())+127397) + chr(ord(code[1].upper())+127397)

_library_status  = ''  # live status string polled by the browser during a scan
_plex_cache_time = 0.0
_PLEX_TTL        = 300  # seconds before auto-refresh
_library_cache   = {}   # keys: items, plex_enabled, plex_cached, time
_LIBRARY_TTL     = 300  # seconds — same as Plex TTL
_LIBRARY_FAST_CACHE_TTL = 2  # seconds: avoid repeat directory walks during one UI workflow
_stats_cache = {}
_maintenance_audit_cache = WeakKeyDictionary()
_maintenance_cache_lock = threading.Lock()
_identity_verification_audit_cache = {'revision': None, 'audit': None}
_STATS_CACHE_TTL = 10
_FILE_STABILITY_SECONDS = 15
IDENTITY_DECISION_VERSION = 5
_metadata_migration_coordinator = None
_metadata_migration_store_dir = ''
_smart_match_coordinator = None
_smart_match_store_dir = ''
_identity_audit_coordinator = None
_identity_audit_store_dir = ''
_smart_match_tmdb_alias_cache = {}
_library_reconcile_lock = threading.RLock()
_library_reconcile_thread = None
_library_ingestion_coordinator_instance = None
_library_observer_instance = None
_catalog_event_broker = CatalogEventBroker()
_library_reconcile_state = {
    'status': 'idle',
    'checked': 0,
    'matched': 0,
    'review': 0,
    'pending': 0,
    'failed': 0,
    'detail_backfill': {
        'contract_version': CANONICAL_CONTRACT_VERSION,
        'status': 'idle',
        'total': 0,
        'completed': 0,
        'failed': 0,
        'remaining': 0,
    },
    'file_facts_backfill': {
        'facts_version': FILE_FACTS_VERSION,
        'status': 'idle',
        'batches': 0,
        'selected': 0,
        'changed': 0,
        'failures': 0,
        'remaining': 0,
    },
    'updated_at': 0,
}
_qbittorrent_manager = None
_qbittorrent_manager_key = None
_power_action_coordinator_instance = None
_power_action_coordinator_key = None

def _streaming_config_values():
    return {
        'streaming_tv_url_template': _streaming_tv_url_template,
        'streaming_enabled': _streaming_enabled,
        'streaming_label': _streaming_label,
        'streaming_url_template': _streaming_url_template,
        'saved_streamers': _saved_streamers,
        'streaming_tv_streamer_id': _streaming_tv_streamer_id,
    }


def _all_config():
    config = {
        'movies_dir': _movies_dir,
        'movies_dirs': _movies_dirs,
        'prowlarr_url': _prowlarr_url,
        'prowlarr_key': _prowlarr_key,
        'plex_url': _plex_url,
        'plex_token': _plex_token,
        'tmdb_key': _tmdb_key,
        'youtube_api_key': _youtube_api_key,
        'youtube_trailer_region': _youtube_trailer_region,
        'tmdb_include_adult': _tmdb_include_adult,
        'library_show_adult': _library_show_adult,
        'ollama_url': _ollama_url,
        'ollama_model': _ollama_model,
        'ollama_candidate_limit': _ollama_candidate_limit,
        'ai_control_enabled': _ai_control_config['enabled'],
        'ai_control_ollama_curated_lists': _ai_control_config['ollama_curated_lists'],
        'tv_enabled': _tv_enabled,
        'tv_roots': _tv_roots,
        **_streaming_config_values(),
        'user_data_dir': _user_data_dir,
        'tmdb_cache_dir': _tmdb_cache_dir,
        'qbt_mode': _qbt_mode,
        'qbt_download_dir': _qbt_download_dir,
        'qbt_incomplete_dir': _qbt_incomplete_dir,
        'qbt_webui_port': _qbt_webui_port,
        'download_default_quality': _download_default_quality,
        'download_indexer_mode': _download_indexer_mode,
        'download_trusted_indexers': _download_trusted_indexers,
        'download_trusted_indexers_configured': _download_trusted_indexers_configured,
        'download_legacy_policy_configured': _download_legacy_policy_configured,
        'tv_download_trusted_indexers': _tv_download_trusted_indexers,
        'tv_download_trusted_indexers_configured': _tv_download_trusted_indexers_configured,
        'player': _player_config.storage_payload(),
    }
    if _ai_control_trusted_indexers_configured:
        config['ai_control_trusted_indexers'] = _ai_control_config['trusted_indexers']
    if _trusted_release_indexers_configured:
        config['trusted_release_indexers'] = _trusted_release_indexers
    config.update(copy.deepcopy(_ai_provider_config))
    return config

VIDEO_EXTENSIONS = {'.mkv', '.mp4', '.avi', '.m4v', '.mov', '.wmv', '.flv', '.ts', '.m2ts', '.iso'}
CP_RESTART_EXIT_CODE = 75

def get_movies_dir():
    return _movies_dir


def get_movies_dirs():
    return list(_movies_dirs)


def _get_qbittorrent_manager():
    global _qbittorrent_manager, _qbittorrent_manager_key
    settings = {
        'mode': _qbt_mode,
        'download_dir': _qbt_download_dir,
        'incomplete_dir': _qbt_incomplete_dir,
        'webui_port': _qbt_webui_port,
    }
    key = (
        os.path.abspath(_user_data_dir),
        tuple(get_movies_dirs()),
        tuple(sorted(settings.items())),
    )
    if _qbittorrent_manager is None or _qbittorrent_manager_key != key:
        _qbittorrent_manager = QBittorrentManager(_user_data_dir, settings, get_movies_dirs())
        _qbittorrent_manager_key = key
    if _tv_enabled:
        _qbittorrent_manager.domain_handlers['tv'] = _tv_acquisition()
    return _qbittorrent_manager


def _close_cp_owned_playback():
    """Close only playback processes and relays that Cinema Paradiso owns."""
    _player_manager.close_active()
    if _iptv_provider_manager is not None:
        _iptv_provider_manager.close()


def _stop_cp_background_runtime(*, close_qbittorrent=False):
    _close_ai_jobs()
    if close_qbittorrent:
        if _qbt_mode != 'embedded':
            raise RuntimeError('Cinema Paradiso cannot close a system-managed qBittorrent client')
        if _qbittorrent_manager is not None:
            _qbittorrent_manager.shutdown()
    _tv_monitor_stop.set()
    _qbittorrent_import_monitor.shutdown()
    _shutdown_library_background_services()


def _execute_power_action(action, plan_id, claim_dispatch, *, close_qbittorrent=False):
    if _TEST_MODE:
        raise RuntimeError('Power execution is disabled in CP_TEST_MODE')
    if action == 'device' and os.name != 'nt':
        raise RuntimeError('Turning off the device is supported only on Windows')
    if action == 'device' and not shutil.which('shutdown.exe'):
        raise RuntimeError('Windows shutdown.exe is unavailable')
    if close_qbittorrent and action != 'cp':
        raise RuntimeError('qBittorrent can be closed only when turning off CP')
    if close_qbittorrent and _qbt_mode != 'embedded':
        raise RuntimeError('Cinema Paradiso cannot close a system-managed qBittorrent client')
    coordinator = _library_ingestion_coordinator()
    if not coordinator.checkpoint_for_shutdown(timeout_seconds=60):
        coordinator.resume_after_shutdown_failure()
        raise RuntimeError('CP could not finish its active matching operation within 60 seconds')
    claim_dispatch(plan_id)
    try:
        _close_cp_owned_playback()
        if action in {'cp', 'restart'}:
            _stop_cp_background_runtime(close_qbittorrent=bool(close_qbittorrent))
    except Exception:
        coordinator.resume_after_shutdown_failure()
        raise
    if action == 'device':
        startupinfo = None
        creationflags = 0
        if os.name == 'nt':
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE
            creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        try:
            subprocess.run(
                [
                    'shutdown.exe', '/s', '/t', '0', '/d', 'p:0:0',
                    '/c', 'Cinema Paradiso completed its recoverable shutdown checkpoint',
                ],
                check=True,
                capture_output=True,
                startupinfo=startupinfo,
                creationflags=creationflags,
            )
        except Exception:
            coordinator.resume_after_shutdown_failure()
            raise
        _power_action_coordinator_instance.complete_dispatch(plan_id)
        return
    _power_action_coordinator_instance.complete_dispatch(plan_id)
    time.sleep(0.25)
    os._exit(CP_RESTART_EXIT_CODE if action == 'restart' else 0)


def _power_action_coordinator():
    global _power_action_coordinator_instance, _power_action_coordinator_key
    key = os.path.abspath(_user_data_dir)
    if _power_action_coordinator_instance is None or _power_action_coordinator_key != key:
        _power_action_coordinator_instance = PowerActionCoordinator(
            Path(_user_data_dir, 'power', 'action.json'),
            lambda: _get_qbittorrent_manager().jobs.all(),
            _execute_power_action,
        )
        _power_action_coordinator_key = key
    return _power_action_coordinator_instance


def _completed_download_video_paths(imported_paths):
    videos = []
    seen = set()
    for imported_path in imported_paths or []:
        candidate = os.path.abspath(str(imported_path or ''))
        if not candidate:
            continue
        if os.path.isfile(candidate):
            paths = [candidate]
        elif os.path.isdir(candidate):
            paths = [
                os.path.join(root, filename)
                for root, _, filenames in os.walk(candidate)
                for filename in filenames
            ]
        else:
            paths = []
        for path in paths:
            if os.path.splitext(path)[1].lower() not in VIDEO_EXTENSIONS:
                continue
            key = _norm(path)
            if key in seen:
                continue
            seen.add(key)
            videos.append(path)
    return sorted(videos, key=lambda path: (-int(_metadata_file_facts(path, probe=False).get('size') or 0), _norm(path)))


def _apply_completed_download_identity(job, store=None):
    job = dict(job or {})
    tmdb_id = str(job.get('tmdb_id') or '').strip()
    imdb_id = str(job.get('imdb_id') or '').strip()
    if not tmdb_id and not imdb_id:
        return {
            'state': 'deferred',
            'reason': 'The download job has no stable identity',
            'paths': [],
        }
    paths = list(job.get('paths') or _completed_download_video_paths(job.get('imported_paths') or []))
    if not paths:
        return {
            'state': 'deferred',
            'reason': 'No imported video file is available for identity handoff',
            'paths': [],
        }
    path = paths[0]
    store = store or _metadata_store()
    if tmdb_id:
        metadata = _fetch_tmdb_metadata_by_id(
            tmdb_id,
            store=store,
            refresh=not bool(store.get_tmdb_metadata(tmdb_id)),
            match_source='download_submission',
            raise_errors=True,
        )
    else:
        metadata = _fetch_tmdb_metadata_by_imdb(imdb_id, store=store, match_source='download_submission', raise_errors=True)
        tmdb_id = str(metadata.get('tmdb_id') or '').strip()
    if not metadata and tmdb_id:
        raise ValueError('The download identity returned no Movie metadata')
    if not tmdb_id:
        return {
            'state': 'deferred',
            'reason': 'The download identity could not be resolved to TMDB',
            'paths': [],
            'imdb_id': imdb_id,
        }
    metadata = {
        **metadata,
        'tmdb_id': tmdb_id,
        'imdb_id': str(metadata.get('imdb_id') or imdb_id).strip(),
        'title': str(metadata.get('title') or job.get('title') or '').strip(),
        'year': str(metadata.get('year') or job.get('year') or '').strip(),
    }
    return {
        'state': 'ready',
        'paths': [path],
        'tmdb_id': tmdb_id,
        'metadata': metadata,
    }


def _handle_completed_qbittorrent_imports(manager, results):
    global _library_cache
    completed = [
        item for item in (results or [])
        if item.get('media_type', 'movie') == 'movie' and item.get('state') in {'imported', 'cleanup_failed'}
        and (
            item.get('library_scan_pending', item.get('state') == 'imported')
            or not str((item.get('identity_handoff') or {}).get('state') or '')
        )
    ]
    pending = [
        item for item in completed
        if any(
            is_path_within(path, root)
            for path in item.get('imported_paths', [])
            for root in get_movies_dirs()
        )
    ]
    outside_library = [
        item for item in completed
        if item.get('state') == 'imported' and item not in pending
    ]
    if not pending and not outside_library:
        return False
    if pending:
        _library_cache = {}
        store = _metadata_store()
        repository = store.catalog
        for item in pending:
            if not item.get('hash'):
                continue
            discovered = _completed_download_video_paths(item.get('imported_paths') or [])
            if not discovered:
                reason = 'The download job has no stable identity' if not (item.get('tmdb_id') or item.get('imdb_id')) else 'No imported video file is available for identity handoff'
                journal = {'state': 'deferred', 'reason': reason, 'paths': []}
                if item.get('identity_handoff') != journal:
                    manager.jobs.upsert(item['hash'], {'library_scan_pending': True, 'identity_handoff': journal})
                continue
            primary = discovered[0]
            record = repository.get_record('app_metadata/files.json', store._key(primary), {})
            episode = record.get('_ingestion_retry') or {}
            source = {key: str(item.get(key) or '') for key in ('tmdb_id', 'imdb_id', 'title', 'year')}
            source['paths'] = discovered
            handoff = dict(episode.get('handoff') or {})
            same_source = episode.get('source_identity') == source
            if not same_source:
                handoff = {}
            targets = [] if handoff.get('state') == 'failed' else list(handoff.get('paths') or (discovered if handoff.get('state') == 'deferred' else []))
            statuses = repository.publication_status(targets)
            complete = bool(targets) and all(statuses.get(store._key(path), {}).get('publication_committed') for path in targets)
            if complete:
                _catalog_event_broker.publish(repository.generation('media'), reason='qbittorrent',
                    movie_keys=[statuses[store._key(path)]['movie_key'] for path in targets],
                    changed_count=len(targets), correlation_id=f"qbt:{item['hash']}")
            elif not same_source or episode.get('state') not in {'blocked', 'complete'} or handoff.get('state') == 'deferred' or any((status.get('eligible_to_publish') and not status.get('publication_committed')) or status.get('recoverable_prepared') for status in statuses.values()):
                coordinator = _library_ingestion_coordinator()
                coordinator.reconcile_paths([primary], reason='qbittorrent', correlation_id=f"qbt:{item['hash']}",
                    require_publication=True, source_identity=source)
            if complete:
                journal = {**handoff, 'state': 'applied', 'paths': targets}
            elif episode.get('state') == 'blocked' and same_source:
                journal = {**handoff, 'state': 'failed', 'reason': episode.get('last_error') or 'Publication requires review', 'paths': targets}
            elif handoff.get('state') == 'deferred' and not source['tmdb_id'] and not source['imdb_id']:
                journal = handoff
            else:
                journal = {**handoff, 'state': 'queued', 'paths': targets}
            patch = {'library_scan_pending': not complete, 'identity_handoff': journal}
            if any(item.get(key) != value for key, value in patch.items()):
                manager.jobs.upsert(item['hash'], patch)
    for item in outside_library:
        if item.get('hash'):
            manager.jobs.upsert(item['hash'], {
                'library_scan_pending': False,
                'identity_handoff': {
                    'state': 'deferred',
                    'reason': 'Imported payload is outside the configured movie libraries',
                    'paths': list(item.get('imported_paths') or []),
                },
            })
    return True


def _handle_completed_download_cycle(manager, results):
    if _power_action_coordinator_instance is not None and _power_action_coordinator_instance.submissions_blocked():
        return False
    handled = _handle_completed_qbittorrent_imports(manager, results)
    if _power_action_coordinator_instance is not None:
        _power_action_coordinator_instance.evaluate()
    return handled


_qbittorrent_import_monitor = DownloadImportMonitor(
    _get_qbittorrent_manager,
    _handle_completed_download_cycle,
)


def _metadata_cache_revision(store=None):
    repository = (store or _metadata_store()).catalog
    return ('catalog', str(repository.database_path), repository.generation('media'))


def _library_roots_revision():
    return tuple(_norm(path) for path in get_movies_dirs())


def _library_roots_stat_revision():
    revision = []
    for movies_dir in get_movies_dirs():
        root = os.path.abspath(movies_dir)
        try:
            stat_result = os.stat(root)
            revision.append((_norm(root), stat_result.st_mtime_ns, stat_result.st_size))
        except OSError:
            revision.append((_norm(root), 0, 0))
    return tuple(revision)


def _current_catalog_store(store=None):
    return (store or _metadata_store()).catalog.store


def _library_cache_key(directory_revision=None, metadata_revision=None, store=None):
    return (
        _library_roots_revision(),
        directory_revision if directory_revision is not None else _library_directory_revision(),
        metadata_revision if metadata_revision is not None else _metadata_cache_revision(store),
    )


def _fresh_library_cache_items():
    if _library_cache.get('items') is None:
        return None
    cache_time = float(_library_cache.get('time', 0) or 0)
    age = time.time() - cache_time
    if age >= _LIBRARY_TTL:
        return None
    metadata_revision = _metadata_cache_revision()
    cached_metadata_revision = _library_cache.get('metadata_revision')
    if cached_metadata_revision is not None and cached_metadata_revision != metadata_revision:
        return None
    if (
        age <= _LIBRARY_FAST_CACHE_TTL
        and _library_cache.get('roots') == _library_roots_revision()
        and _library_cache.get('roots_stat') == _library_roots_stat_revision()
    ):
        return _library_cache.get('items') or []
    cache_key = _library_cache_key(metadata_revision=metadata_revision)
    if _library_cache.get('dir') == cache_key:
        return _library_cache.get('items') or []
    return None


def _fresh_catalog_library_items(store=None):
    if _library_cache.get('source') != 'catalog' or _library_cache.get('items') is None:
        return None
    if _library_cache.get('roots') != _library_roots_revision():
        return None
    if _library_cache.get('metadata_revision') != _metadata_cache_revision(store):
        return None
    return _library_cache.get('items') or []


def _store_library_cache(items, plex_enabled, plex_cached, cache_key=None):
    cache_key = cache_key or _library_cache_key()
    _library_cache['items'] = items
    _library_cache['plex_enabled'] = bool(plex_enabled)
    _library_cache['plex_cached'] = bool(plex_cached)
    _library_cache['time'] = time.time()
    _library_cache['dir'] = cache_key
    _library_cache['roots'] = cache_key[0]
    _library_cache['metadata_revision'] = cache_key[2]
    _library_cache['roots_stat'] = _library_roots_stat_revision()


def _stats_cache_key():
    return (
        _library_roots_revision(),
        _library_roots_stat_revision(),
        _metadata_cache_revision(),
        _plex_cache_time,
    )


def _fresh_stats_cache(cache_key=None):
    if not _stats_cache.get('payload'):
        return None
    cache_key = cache_key or _stats_cache_key()
    if _stats_cache.get('key') != cache_key:
        return None
    if time.time() - float(_stats_cache.get('time', 0) or 0) >= _STATS_CACHE_TTL:
        return None
    return dict(_stats_cache.get('payload') or {})


def _store_stats_cache(payload, cache_key=None):
    _stats_cache['payload'] = dict(payload or {})
    _stats_cache['key'] = cache_key or _stats_cache_key()
    _stats_cache['time'] = time.time()


def _trim_people_for_card(people, limit=8):
    result = []
    for person in (people or [])[:limit]:
        if not isinstance(person, dict):
            continue
        result.append({
            'id': str(person.get('id', '') or ''),
            'name': person.get('name', '') or '',
            'character': person.get('character', '') or '',
            'profile_url': person.get('profile_url', '') or '',
        })
    return result


def _movie_list_library_item(item, include_people=False, upgrade_paths=None):
    source_canonical = item.get('canonical_metadata') or {}
    canonical = (
        canonical_details_projection(source_canonical)
        if include_people
        else canonical_card_projection(source_canonical)
    )
    accepted = bool(source_canonical.get('accepted'))
    if include_people:
        canonical['cast'] = _trim_people_for_card(source_canonical.get('cast'))
        canonical['directors'] = _trim_people_for_card(
            source_canonical.get('directors'),
            limit=4,
        )
    projected = {
        'title': item.get('title', ''),
        'filename': item.get('filename', ''),
        'path': item.get('path', ''),
        'library_root': item.get('library_root', ''),
        'resolution': item.get('resolution', 'Unknown'),
        'rip_source': item.get('rip_source', 'Unknown'),
        'size': item.get('size', 0),
        'size_human': item.get('size_human', ''),
        'added_time': item.get('added_time', 0),
        'modified_time': item.get('modified_time', 0),
        'plex_title': item.get('plex_title', ''),
        'plex_year': item.get('plex_year', ''),
        'plex_genres': item.get('plex_genres', []),
        'plex_summary': '' if accepted else item.get('plex_summary', ''),
        'plex_rating': item.get('plex_rating', ''),
        'plex_language': item.get('plex_language', ''),
        'plex_country_flag': item.get('plex_country_flag', ''),
        'plex_country': item.get('plex_country', ''),
        'plex_directors': [],
        'plex_cast': [],
        'tmdb_id': item.get('tmdb_id', ''),
        'imdb_id': item.get('imdb_id', ''),
        'plex_guid': item.get('plex_guid', ''),
        'plex_poster': item.get('plex_poster', ''),
        'plex_matched': bool(item.get('plex_matched')),
        'canonical_metadata': canonical,
        'metadata_status': item.get('metadata_status', ''),
        'metadata_source': item.get('metadata_source', ''),
        'metadata_accepted': bool(item.get('metadata_accepted')),
        'video_width': int(item.get('video_width') or 0),
        'video_height': int(item.get('video_height') or 0),
        'video_codec': item.get('video_codec', ''),
        'video_profile': item.get('video_profile', ''),
        'video_bit_depth': int(item.get('video_bit_depth') or 0),
        'video_bitrate': int(item.get('video_bitrate') or 0),
        'video_frame_rate': float(item.get('video_frame_rate') or 0),
        'duration_ms': int(item.get('duration_ms') or 0),
        'display_aspect_ratio': float(item.get('display_aspect_ratio') or 0),
        'rotation_degrees': float(item.get('rotation_degrees') or 0),
        'audio_codec': item.get('audio_codec', ''),
        'audio_channels': float(item.get('audio_channels') or 0),
        'audio_bitrate': int(item.get('audio_bitrate') or 0),
        'filename_quality_claim': item.get('filename_quality_claim', ''),
        'quality_class': item.get('quality_class') or item.get('resolution') or 'Unknown',
        'quality_source': item.get('quality_source', ''),
        'quality_conflict': bool(item.get('quality_conflict')),
        'quality_nonstandard': bool(item.get('quality_nonstandard')),
        'file_facts_version': int(item.get('file_facts_version') or 0),
        'classifier_version': int(item.get('classifier_version') or 0),
        'probe_status': item.get('probe_status', 'unprobed'),
        'probed_at': float(item.get('probed_at') or 0),
        'probe_error': item.get('probe_error', ''),
        'probe_size': int(item.get('probe_size') or 0),
        'probe_modified_time': float(item.get('probe_modified_time') or 0),
        'quality_display': item.get('quality_display') or quality_display(item),
    }
    if upgrade_paths is not None:
        projected['maintenance_upgrade_candidate'] = _norm(item.get('path', '')) in upgrade_paths
    return projected


def _library_card_item(item, upgrade_paths=None):
    full = _movie_list_library_item(item, upgrade_paths=upgrade_paths)
    compact = {
        key: full.get(key)
        for key in (
            'title', 'filename', 'path', 'library_root', 'resolution', 'rip_source',
            'size', 'size_human', 'added_time', 'modified_time', 'canonical_metadata',
            'metadata_status', 'metadata_source', 'metadata_accepted',
            'maintenance_upgrade_candidate',
            'video_width', 'video_height', 'video_codec', 'video_profile',
            'video_bit_depth', 'video_bitrate', 'video_frame_rate', 'duration_ms',
            'audio_codec', 'audio_channels', 'audio_bitrate',
            'filename_quality_claim', 'quality_class', 'quality_source',
            'quality_conflict', 'quality_nonstandard', 'file_facts_version',
            'classifier_version', 'probe_status', 'probe_error', 'quality_display',
        )
    }
    canonical = compact.get('canonical_metadata') or {}
    if not canonical.get('accepted'):
        compact.update({
            key: full.get(key)
            for key in (
                'plex_title', 'plex_year', 'plex_genres', 'plex_rating', 'plex_language',
                'plex_country_flag', 'plex_country', 'tmdb_id', 'imdb_id', 'plex_guid',
                'plex_poster', 'plex_matched',
            )
        })
    return compact


def _library_directory_revision():
    digest = hashlib.blake2b(digest_size=16)
    for movies_dir in get_movies_dirs():
        root = os.path.abspath(movies_dir)
        digest.update(_norm(root).encode('utf-8', errors='surrogatepass'))
        if not os.path.isdir(root):
            digest.update(b'\0missing')
            continue
        for current, dirs, files in os.walk(root):
            dirs.sort(key=str.lower)
            digest.update(_norm(current).encode('utf-8', errors='surrogatepass'))
            for file in sorted(files, key=str.lower):
                if os.path.splitext(file)[1].lower() in VIDEO_EXTENSIONS:
                    digest.update(b'\0')
                    digest.update(file.encode('utf-8', errors='surrogatepass'))
    return digest.hexdigest()


def _iter_movie_roots():
    for root in get_movies_dirs():
        if root and os.path.isdir(root):
            yield root


def _iter_video_files():
    for movies_dir in _iter_movie_roots():
        for root, _, files in os.walk(movies_dir):
            for file in files:
                ext = os.path.splitext(file)[1].lower()
                if ext in VIDEO_EXTENSIONS:
                    yield movies_dir, root, file, os.path.join(root, file)


def _video_file_facts(movies_dir, filename, full_path, *, include_timestamps=False, probe_resolution=True):
    try:
        size = os.path.getsize(full_path)
        size_known = True
    except OSError:
        size = 0
        size_known = False

    parsed_title, parsed_year = parse_movie_title(filename)
    measured = (
        probe_media_file(full_path).as_record()
        if probe_resolution
        else {
            'resolution': get_resolution(filename),
            'filename_quality_claim': filename_quality_claim(filename),
            'quality_class': get_resolution(filename),
            'quality_source': 'filename_fallback',
            'probe_status': 'unprobed',
        }
    )
    facts = {
        'path': full_path,
        'filename': filename,
        'library_root': movies_dir,
        'parsed_title': parsed_title,
        'parsed_year': parsed_year,
        'rip_source': get_rip_source(filename),
        'size': size,
        'size_known': size_known,
        'size_human': format_size(size),
        **measured,
    }
    if include_timestamps:
        try:
            facts['added_time'] = os.path.getctime(full_path)
        except OSError:
            facts['added_time'] = 0
        try:
            facts['modified_time'] = os.path.getmtime(full_path)
        except OSError:
            facts['modified_time'] = 0
    return facts


def _walk_movie_dirs():
    for movies_dir in _iter_movie_roots():
        for root, dirs, files in os.walk(movies_dir):
            yield movies_dir, root, dirs, files


def _path_library_root(path):
    abs_path = os.path.abspath(path)
    for root in _iter_movie_roots():
        abs_root = os.path.abspath(root)
        if abs_path == abs_root or abs_path.startswith(abs_root + os.sep):
            return abs_root
    return ''


def _classify_dimensions(width, height):
    """Compatibility wrapper around the one authoritative classifier."""
    return classify_media_dimensions(width, height).quality_class


def get_resolution_from_file(filepath):
    """Probe through the authoritative owner; no JSON cache is consulted."""
    return probe_media_file(filepath).quality_class


def get_resolution_rank_str(resolution):
    """Return numeric rank for an already-resolved resolution string."""
    order = {'4K': 4, '1080p': 3, '720p': 2, '480p': 1, 'Unknown': 0}
    return order.get(resolution, 0)


def parse_movie_title(filename):
    """Return a (title, year) key so remakes with the same name are not grouped together."""
    name = os.path.splitext(filename)[0]

    # Extract year — handles: .2003. / (2003) / [2003] / {2003} / _2003_ / -2003- / space
    year_match = re.search(
        r'[\.\s_\-\(\[\{]((19|20)\d{2})(?=(?:[\.\s_\-\)\]\}]|$|'
        r'bluray|blu-ray|bdrip|webrip|web-dl|dvdrip|hdtv|x264|x265|h264|h265))',
        name,
        flags=re.IGNORECASE,
    )
    year = year_match.group(1) if year_match else ''

    if year_match:
        name = name[:year_match.start()]
    else:
        name = re.sub(
            r'[\.\s_\-]*(1080p|720p|480p|2160p|4k|uhd|bluray|blu-ray|bdrip|bdremux|'
            r'hdrip|webrip|web-dl|dvdrip|hdtv|x264|x265|hevc|avc|aac|dts|ac3|h264|h265|'
            r'10bit|remux|extended|theatrical|remastered|directors\.cut).*',
            '', name, flags=re.IGNORECASE
        )

    name = re.sub(r'\balternate[\s._-]*ending\b', ' ', name, flags=re.IGNORECASE)
    name = re.sub(r'[\._\-]', ' ', name)
    name = re.sub(r'\s+', ' ', name).strip().lower()
    return (name, year)


def get_resolution(filename):
    return filename_quality_claim(filename)


from services.quality_catalog import SOURCE_RANK, legacy_source_label as get_rip_source


def get_rip_rank(rip_source):
    return SOURCE_RANK.get(rip_source, -3)


def format_size(size):
    for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
        if size < 1024.0:
            return f"{size:.1f} {unit}"
        size /= 1024.0
    return f"{size:.1f} PB"






def _source_variant_key(variant):
    return (
        str((variant or {}).get('title', '')).casefold(),
        str((variant or {}).get('indexer', '')).casefold(),
        str((variant or {}).get('magnet_url', '') or (variant or {}).get('download_url', '')).casefold(),
    )


def _prowlarr_result_key(result):
    result = result or {}
    identity = (
        result.get('infoHash')
        or result.get('magnetUrl')
        or result.get('downloadUrl')
        or result.get('infoUrl')
        or result.get('title')
        or ''
    )
    return (
        str(result.get('indexer', '') or '').casefold(),
        str(result.get('title', '') or '').casefold(),
        str(identity).casefold(),
    )


def _source_indexer_sort_key(indexer):
    name = str((indexer or {}).get('name', '') or '').lower()
    preferred = (
        ('yts', 0),
        ('yify', 0),
        ('limetorrents', 1),
        ('1337x', 2),
        ('zamunda', 3),
        ('bigfan', 4),
        ('torrent9', 5),
        ('world-torrent', 6),
        ('rutor', 7),
        ('pirate bay', 8),
    )
    for needle, rank in preferred:
        if needle in name:
            return (rank, name)
    return (50, name)


def _source_search_job_snapshot(job):
    return {
        'search_id': job.get('search_id', ''),
        'status': job.get('status', 'running'),
        'title': job.get('title', ''),
        'year': job.get('year', ''),
        'imdb_id': job.get('imdb_id', ''),
        'tmdb_id': job.get('tmdb_id', ''),
        'variants': list(job.get('variants', [])),
        'pending_indexers': list(job.get('pending_indexers', [])),
        'searching_indexers': list(job.get('searching_indexers', [])),
        'completed_indexers': list(job.get('completed_indexers', [])),
        'timed_out_indexers': list(job.get('timed_out_indexers', [])),
        'failed_indexers': list(job.get('failed_indexers', [])),
        'total_indexers': int(job.get('total_indexers', 0) or 0),
        'finished_indexers': int(job.get('finished_indexers', 0) or 0),
        'error': job.get('error', ''),
        'queries': list(job.get('queries', [])),
        'release_years': list(job.get('release_years', [])),
        'release_year_evidence': list(job.get('release_year_evidence', [])),
    }


def _source_search_job_response(search_id):
    with _source_search_jobs_lock:
        job = _source_search_jobs.get(search_id)
        if not job:
            return None
        return _source_search_job_snapshot(job)


def _update_source_search_job(search_id, updater):
    with _source_search_jobs_lock:
        job = _source_search_jobs.get(search_id)
        if not job:
            return None
        updater(job)
        job['updated_at'] = time.time()
        return _source_search_job_snapshot(job)


def _prune_source_search_jobs():
    cutoff = time.time() - SOURCE_SEARCH_JOB_TTL_SECONDS
    with _source_search_jobs_lock:
        stale = [
            search_id for search_id, job in _source_search_jobs.items()
            if float(job.get('updated_at', job.get('started_at', 0)) or 0) < cutoff
        ]
        for search_id in stale:
            _source_search_jobs.pop(search_id, None)


def _search_movie_on_single_indexer(
    indexer,
    movie,
    queries,
    timeout=SOURCE_SEARCH_INDEXER_TIMEOUT_SECONDS,
    deadline_seconds=SOURCE_SEARCH_DEADLINE_SECONDS,
):
    indexer_id = str((indexer or {}).get('id', '') or '')
    if not indexer_id:
        return {'indexer': indexer, 'results': [], 'timed_out': False, 'error': ''}
    deadline_at = time.monotonic() + max(1, int(deadline_seconds)) if deadline_seconds else None
    merged = []
    seen = set()
    timed_out = False
    errors = []
    alias_queries = {
        item['query']
        for item in _movie_release_query_plan(movie)
        if item['kind'] == 'alias'
    }
    for query in queries:
        if merged and query in alias_queries:
            break
        query_timeout = _remaining_timeout(deadline_at, timeout)
        if query_timeout <= 0:
            timed_out = True
            break
        try:
            rows = _prowlarr_search(
                indexer_ids=[indexer_id],
                query=query,
                limit=100,
                categories='2000',
                timeout=query_timeout,
            )
        except Exception as error:
            if _is_timeout_error(error):
                timed_out = True
                continue
            errors.append(str(error))
            continue
        result_deadline = deadline_at or (time.monotonic() + query_timeout)
        for result in rows:
            identity_timeout = _remaining_timeout(result_deadline, query_timeout)
            if identity_timeout <= 0:
                timed_out = True
                break
            if not _prowlarr_result_matches_movie(result, movie, identity_timeout=identity_timeout):
                continue
            key = _prowlarr_result_key(result)
            if key in seen:
                continue
            seen.add(key)
            merged.append(result)
            if len(merged) >= SOURCE_SEARCH_RESULTS_PER_INDEXER:
                break
        if len(merged) >= SOURCE_SEARCH_RESULTS_PER_INDEXER:
            break
    return {
        'indexer': indexer,
        'results': merged,
        'timed_out': bool(timed_out and not merged),
        'error': '' if merged or not errors else errors[-1],
    }


def _run_source_search_job(search_id):
    snapshot = _source_search_job_response(search_id)
    if not snapshot:
        return
    movie = {
        'title': snapshot.get('title', ''),
        'year': snapshot.get('year', ''),
        'imdb_id': snapshot.get('imdb_id', ''),
        'tmdb_id': snapshot.get('tmdb_id', ''),
    }
    try:
        enriched = _movie_with_source_title_aliases(movie)
        queries = _movie_release_queries(enriched)
        indexers = sorted(_fetch_enabled_prowlarr_indexers(), key=_source_indexer_sort_key)
        indexer_names = [indexer.get('name') or f"Indexer {indexer.get('id')}" for indexer in indexers]

        def initialize(job):
            job['queries'] = queries
            job['release_years'] = list(enriched.get('release_years', []))
            job['release_year_evidence'] = list(enriched.get('release_year_evidence', []))
            job['pending_indexers'] = indexer_names
            job['total_indexers'] = len(indexers)

        _update_source_search_job(search_id, initialize)
        if not indexers:
            _update_source_search_job(search_id, lambda job: job.update({'status': 'complete'}))
            return

        max_workers = max(1, min(SOURCE_SEARCH_JOB_WORKERS, len(indexers)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(
                    _search_movie_on_single_indexer,
                    indexer,
                    enriched,
                    queries,
                    SOURCE_SEARCH_INDEXER_TIMEOUT_SECONDS,
                ): indexer
                for indexer in indexers
            }
            for future in concurrent.futures.as_completed(futures):
                indexer = futures[future]
                indexer_name = indexer.get('name') or f"Indexer {indexer.get('id')}"

                def mark_searching(job, name=indexer_name):
                    if name in job.get('pending_indexers', []):
                        job['pending_indexers'].remove(name)
                    if name not in job.get('searching_indexers', []):
                        job['searching_indexers'].append(name)

                _update_source_search_job(search_id, mark_searching)
                try:
                    outcome = future.result()
                except Exception as error:
                    outcome = {'indexer': indexer, 'results': [], 'timed_out': False, 'error': str(error)}
                variants = _torrent_variants_from_prowlarr_results(outcome.get('results', []))

                def merge_results(job, name=indexer_name, new_variants=variants, result=outcome):
                    if name in job.get('searching_indexers', []):
                        job['searching_indexers'].remove(name)
                    if name in job.get('pending_indexers', []):
                        job['pending_indexers'].remove(name)
                    if result.get('timed_out'):
                        if name not in job.get('timed_out_indexers', []):
                            job['timed_out_indexers'].append(name)
                    elif result.get('error'):
                        job['failed_indexers'].append({'indexer': name, 'error': result.get('error', '')})
                    else:
                        if name not in job.get('completed_indexers', []):
                            job['completed_indexers'].append(name)
                    existing = {_source_variant_key(variant) for variant in job.get('variants', [])}
                    for variant in new_variants:
                        key = _source_variant_key(variant)
                        if key in existing:
                            continue
                        existing.add(key)
                        job['variants'].append(variant)
                    job['variants'] = _sort_source_variants(job.get('variants', []))
                    job['finished_indexers'] = (
                        len(job.get('completed_indexers', []))
                        + len(job.get('timed_out_indexers', []))
                        + len(job.get('failed_indexers', []))
                    )

                _update_source_search_job(search_id, merge_results)

        _update_source_search_job(search_id, lambda job: job.update({'status': 'complete', 'searching_indexers': [], 'pending_indexers': []}))
    except Exception as error:
        _update_source_search_job(search_id, lambda job: job.update({'status': 'error', 'error': str(error)}))


def _create_source_search_job(movie):
    _prune_source_search_jobs()
    search_id = str(uuid.uuid4())
    job = {
        'search_id': search_id,
        'status': 'running',
        'title': str((movie or {}).get('title', '') or ''),
        'year': str((movie or {}).get('year', '') or ''),
        'imdb_id': str((movie or {}).get('imdb_id', '') or ''),
        'tmdb_id': str((movie or {}).get('tmdb_id', '') or ''),
        'variants': [],
        'pending_indexers': [],
        'searching_indexers': [],
        'completed_indexers': [],
        'timed_out_indexers': [],
        'failed_indexers': [],
        'total_indexers': 0,
        'finished_indexers': 0,
        'queries': [],
        'release_years': [],
        'release_year_evidence': [],
        'error': '',
        'started_at': time.time(),
        'updated_at': time.time(),
    }
    with _source_search_jobs_lock:
        _source_search_jobs[search_id] = job
    worker = threading.Thread(target=_run_source_search_job, args=(search_id,), daemon=True)
    worker.start()
    return _source_search_job_response(search_id)


from services.quality_catalog import SOURCES, FOLLOW_COMPATIBILITY_SOURCES
_GOOD_RELEASE_SOURCES = {SOURCES[key]['label'] for key in FOLLOW_COMPATIBILITY_SOURCES}
_BAD_RELEASE_RE = re.compile(
    r'(^|[.\-_\s\[\(])(cam|camrip|hdcam|ts|hdts|tele[.\-_\s]*sync|tc|telecine|scr|screener|dvdscr)',
    re.IGNORECASE
)




def _catalog_owned_entries(candidates, store, metadata_snapshot):
    entries = []
    for candidate in candidates or []:
        path = candidate.get('path', '')
        if not path or not os.path.isfile(path):
            continue
        item = _catalog_library_item(candidate, store, metadata_snapshot)
        canonical = item.get('canonical_metadata') or {}
        if not canonical.get('accepted'):
            continue
        tmdb_id = str(canonical.get('tmdb_id') or item.get('tmdb_id') or candidate.get('tmdb_id') or '')
        imdb_id = str(canonical.get('imdb_id') or item.get('imdb_id') or candidate.get('imdb_id') or '')
        plex_guid = str(canonical.get('plex_guid') or item.get('plex_guid') or candidate.get('plex_guid') or '')
        movie_key = str(
            canonical.get('movie_key')
            or (f'tmdb:{tmdb_id}' if tmdb_id else '')
            or (f'plex:{plex_guid.lower()}' if plex_guid else '')
            or (f'imdb:{imdb_id.lower()}' if imdb_id else '')
        )
        identity_keys = set(candidate.get('identity_keys') or [])
        if movie_key:
            identity_keys.add(movie_key)
        entries.append({
            'item': item,
            'keys': identity_keys,
            'movie_key': movie_key,
            'title': canonical.get('title') or item.get('plex_title') or '',
            'year': str(canonical.get('year') or item.get('plex_year') or ''),
            'tmdb_id': tmdb_id,
            'imdb_id': imdb_id,
            'plex_guid': plex_guid,
        })
    return entries


def _catalog_owned_movie(movie, *, store=None, metadata_snapshot=None, entries=None):
    """Resolve one owned movie through the catalog's stable identity keys."""
    movie = movie or {}
    if entries is None:
        if not any(True for _ in _iter_movie_roots()):
            return None
        store = store or _metadata_store()
        metadata_snapshot = metadata_snapshot or store.snapshot()
        catalog = _current_catalog_store(store)
        path = str(movie.get('path', '') or '').strip()
        candidates = [
            *catalog.ownership_candidates(_ownership_keys(movie)),
            *catalog.owned_path_candidates([_norm(path)] if path else []),
        ]
        candidates = list({
            candidate.get('path_key') or _norm(candidate.get('path', '')): candidate
            for candidate in candidates
        }.values())
        entries = _catalog_owned_entries(candidates, store, metadata_snapshot)
    if not entries:
        return None

    def best_match(matches):
        return max(matches, key=lambda row: get_resolution_rank_str(row['item'].get('resolution'))) if matches else None

    path = str(movie.get('path', '') or '').strip()
    path_key = _norm(path) if path else ''
    exact_path = best_match([
        entry for entry in entries
        if path_key and _norm(entry['item'].get('path', '')) == path_key
    ])
    if exact_path:
        for field in ('tmdb_id', 'imdb_id', 'plex_guid'):
            query_id = str(movie.get(field, '') or '').lower()
            match_id = str(exact_path.get(field, '') or '').lower()
            if query_id and match_id and query_id != match_id:
                return None
        return exact_path

    for key in _ownership_keys(movie):
        if key.startswith(('tmdb:', 'imdb:', 'plex:')):
            match = best_match([entry for entry in entries if key in entry['keys']])
            if match:
                return match
    year = str(movie.get('year', '') or '').strip()
    title = _norm_movie_title(movie.get('title', ''))
    title_key = f"title:{title}|{year}" if title and year else ''
    exact = best_match([entry for entry in entries if title_key and title_key in entry['keys']])
    if not exact:
        return None
    for field in ('tmdb_id', 'imdb_id', 'plex_guid'):
        query_id = str(movie.get(field, '') or '').lower()
        match_id = str(exact.get(field, '') or '').lower()
        if query_id and match_id and query_id != match_id:
            return None
    return exact


def _owned_movie_match_payload(match):
    if not match:
        return None
    item = match['item']
    canonical = item.get('canonical_metadata') or {}
    return {
        'found': True,
        'movie_key': str(match.get('movie_key') or canonical.get('movie_key') or ''),
        'tmdb_id': str(canonical.get('tmdb_id') or match.get('tmdb_id') or ''),
        'imdb_id': str(canonical.get('imdb_id') or match.get('imdb_id') or ''),
        'plex_guid': str(canonical.get('plex_guid') or match.get('plex_guid') or ''),
        'title': str(canonical.get('title') or match.get('title') or ''),
        'year': str(canonical.get('year') or match.get('year') or ''),
        'path': item['path'],
        'filename': item.get('filename', os.path.basename(item['path'])),
        'resolution': item.get('resolution', 'Unknown'),
        'size_human': item.get('size_human', ''),
        'poster_url': str(canonical.get('poster_url') or ''),
    }


def _find_owned_movie(movie):
    return _owned_movie_match_payload(_catalog_owned_movie(movie))


def _find_owned_movies(movies):
    movies = list(movies or [])
    if not movies or not any(True for _ in _iter_movie_roots()):
        return [None for _ in movies]
    store = _metadata_store()
    metadata_snapshot = store.snapshot()
    identity_keys = []
    path_keys = []
    for movie in movies:
        identity_keys.extend(_ownership_keys(movie))
        path = str((movie or {}).get('path') or '').strip()
        if path:
            path_keys.append(_norm(path))
    catalog = _current_catalog_store(store)
    candidates = [
        *catalog.ownership_candidates(identity_keys),
        *catalog.owned_path_candidates(path_keys),
    ]
    candidates = list({candidate.get('path_key') or _norm(candidate.get('path', '')): candidate for candidate in candidates}.values())
    entries = _catalog_owned_entries(candidates, store, metadata_snapshot)
    return [
        _owned_movie_match_payload(_catalog_owned_movie(
            movie,
            store=store,
            metadata_snapshot=metadata_snapshot,
            entries=entries,
        ))
        for movie in movies
    ]


def _catalog_owned_identity_entries(candidates):
    """Adapt the catalog's relational identity projection to the shared matcher."""
    entries = []
    for candidate in candidates or []:
        tmdb_id = str(candidate.get('tmdb_id') or '')
        imdb_id = str(candidate.get('imdb_id') or '')
        plex_guid = str(candidate.get('plex_guid') or '')
        movie_key = str(
            candidate.get('movie_key')
            or (f'tmdb:{tmdb_id}' if tmdb_id else '')
            or (f'plex:{plex_guid.lower()}' if plex_guid else '')
            or (f'imdb:{imdb_id.lower()}' if imdb_id else '')
        )
        identity_keys = set(candidate.get('identity_keys') or [])
        if movie_key:
            identity_keys.add(movie_key)
        item = {
            'path': candidate.get('path', ''),
            'filename': candidate.get('filename', ''),
            'resolution': candidate.get('quality_class') or candidate.get('resolution') or 'Unknown',
            'size': int(candidate.get('size') or 0),
            'size_human': format_size(candidate.get('size') or 0),
            'canonical_metadata': {
                'accepted': True,
                'movie_key': movie_key,
                'title': str(candidate.get('title') or ''),
                'year': str(candidate.get('year') or ''),
                'tmdb_id': tmdb_id,
                'imdb_id': imdb_id,
                'plex_guid': plex_guid,
            },
        }
        entries.append({
            'item': item,
            'keys': identity_keys,
            'movie_key': movie_key,
            'title': str(candidate.get('title') or ''),
            'year': str(candidate.get('year') or ''),
            'tmdb_id': tmdb_id,
            'imdb_id': imdb_id,
            'plex_guid': plex_guid,
        })
    return entries


def _find_owned_curation_movies(movies):
    """Resolve list identities from CP's canonical catalog without filesystem I/O."""
    movies = list(movies or [])
    if not movies:
        return []
    identity_keys = []
    path_keys = []
    for movie in movies:
        identity_keys.extend(_ownership_keys(movie))
        path = str((movie or {}).get('path') or '').strip()
        if path:
            path_keys.append(_norm(path))
    candidates = _current_catalog_store().owned_identity_candidates(identity_keys, path_keys)
    entries = _catalog_owned_identity_entries(candidates)
    return [
        _owned_movie_match_payload(_catalog_owned_movie(movie, entries=entries))
        for movie in movies
    ]


def _find_owned_curation_movie(movie):
    matches = _find_owned_curation_movies([movie])
    return matches[0] if matches else None


def NumberSafe(value):
    try:
        return int(value or 0)
    except Exception:
        return 0


def _followed_release_search_context():
    if not _prowlarr_url or not _prowlarr_key:
        return {'ready': False, 'indexers': [], 'indexer_ids': [], 'indexer_names': set()}
    try:
        enabled_indexers = _fetch_enabled_prowlarr_indexers()
    except Exception:
        return {'ready': False, 'indexers': [], 'indexer_ids': [], 'indexer_names': set()}
    trusted_ids = set(_effective_trusted_release_indexer_ids(enabled_indexers))
    selected = [indexer for indexer in enabled_indexers if indexer['id'] in trusted_ids]
    return {
        'ready': bool(selected),
        'indexers': selected,
        'indexer_ids': [indexer['id'] for indexer in selected],
        'indexer_names': {indexer.get('name', '') for indexer in selected if indexer.get('name')},
    }


def _followed_release_candidate(result, trusted_indexer_names=None, *, indexer_override=''):
    result = result or {}
    torrent_title = str(result.get('title', '') or '')
    result_indexer = str(indexer_override or result.get('indexer', '') or '')
    trusted_indexer_names = set(trusted_indexer_names or [])
    if result_indexer and trusted_indexer_names and result_indexer not in trusted_indexer_names:
        return None
    if _TV_RE.search(torrent_title):
        return None
    quality = _proper_release_from_title(torrent_title)
    if not quality:
        return None
    size = NumberSafe(result.get('size') or result.get('size_bytes'))
    links = _prowlarr_result_links(result)
    return {
        'title': torrent_title,
        'resolution': quality['resolution'],
        'source': quality['source'],
        'seeders': NumberSafe(result.get('seeders')),
        'size_bytes': size,
        'size_human': result.get('size_human') or (format_size(size) if size else '?'),
        'indexer': result_indexer,
        'magnet_url': links['magnet_url'],
        'download_url': links['download_url'],
        'info_hash': links['info_hash'],
        'info_url': result.get('infoUrl') or result.get('info_url', ''),
    }


def _probe_followed_release(movie, context=None):
    context = context or _followed_release_search_context()
    if not context.get('ready'):
        return {'searched': False, 'release': None}
    enriched = dict(movie or {})
    if not enriched.get('title_aliases'):
        enriched = _movie_with_source_title_aliases(enriched)
    # Follow is automatic: without a durable target identity it may only create
    # a plausible-looking wrong release, so wait for TMDB identity resolution.
    if not _movie_imdb_id(enriched):
        return {'searched': False, 'release': None}
    trusted_names = context.get('indexer_names') or set()
    trusted_ids = {str(value) for value in context.get('indexer_ids') or []}

    def accepts(result):
        # Page eligibility never substitutes for this individual result's
        # provenance. Reject source/quality before spending identity budget.
        if str(result.get('indexerId') or '') not in trusted_ids:
            return False
        return _followed_release_candidate(result, trusted_names) is not None

    try:
        results = _prowlarr_search_movie(
            context.get('indexer_ids') or [],
            enriched,
            timeout=FOLLOWED_RELEASE_QUERY_TIMEOUT_SECONDS,
            deadline_seconds=FOLLOWED_RELEASE_DEADLINE_SECONDS,
            enriched=True,
            accept_result=accepts,
            stop_after_first=True,
            require_complete=True,
        )
    except Exception:
        return {'searched': False, 'release': None}
    release = _followed_release_candidate(results[0], trusted_names) if results else None
    return {'searched': True, 'release': release}


def _find_best_followed_release(movie, context=None):
    """Compatibility entry point; the watcher only needs the first valid release."""
    return _probe_followed_release(movie, context).get('release')


def _followed_rss_release(movie, rows, *, identity_deadline_at=None):
    if not _movie_imdb_id(movie):
        return None
    incomplete = False
    for row in rows or []:
        for variant in row.get('variants', []) or []:
            result = {
                **variant,
                'title': variant.get('title', ''),
                'indexer': 'YTS RSS',
                'infoUrl': variant.get('info_url', ''),
                'magnetUrl': variant.get('magnet_url', ''),
                'downloadUrl': variant.get('download_url', ''),
                'infoHash': variant.get('info_hash', ''),
            }
            candidate = _followed_release_candidate(result, {'YTS RSS'}, indexer_override='YTS RSS')
            if not candidate:
                continue
            identity_timeout = (YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS if identity_deadline_at is None
                                else max(0, identity_deadline_at - time.monotonic()))
            if not _prowlarr_result_matches_movie(result, movie, identity_timeout=identity_timeout):
                continue
            # The Follow engine is automatic: do not mark an RSS item available
            # unless its own YTS page confirms the followed movie's IMDb identity.
            identity_timeout = (YTS_SOURCE_IDENTITY_TIMEOUT_SECONDS if identity_deadline_at is None
                                else max(0, identity_deadline_at - time.monotonic()))
            if not _yts_result_matches_movie_identity(result, movie, require_verification=True,
                                                    timeout=identity_timeout):
                if not result.get('source_imdb_id'):
                    incomplete = True
                continue
            return candidate
    if incomplete:
        raise TimeoutError('RSS release identity could not be verified')
    return None


def _sort_followed_releases(items):
    status_rank = {'available': 0, 'watching': 1, 'owned': 2}
    return sorted(items, key=lambda item: (
        status_rank.get(item.get('status'), 3),
        -float(item.get('updated_at') or item.get('followed_at') or 0),
    ))


def _backfill_followed_release_dates(store, movies):
    enriched = []
    updates = []
    for item in movies or []:
        updated = dict(item or {})
        if not updated.get('release_date') and updated.get('tmdb_id'):
            metadata = _fetch_tmdb_metadata_by_id(updated.get('tmdb_id'))
            release_date = str(metadata.get('release_date', '') or '')
            if release_date:
                updated['release_date'] = release_date
                updates.append({
                    'movie': item,
                    'expected_followed_at': item.get('followed_at', 0),
                    'patch': {'release_date': release_date},
                })
        enriched.append(updated)
    if updates:
        store.apply_followed_scan(updates=updates)
    return enriched


def _followed_release_date(movie):
    value = str((movie or {}).get('release_date', '') or '').strip()[:10]
    try:
        return datetime.date.fromisoformat(value)
    except ValueError:
        return None


def _followed_release_miss_patch(movie, now):
    miss_count = max(0, int((movie or {}).get('miss_count') or 0)) + 1
    return {
        'status': 'watching',
        'best_release': {},
        'last_checked': now,
        'last_attempted': now,
        # Clear historical schedules; Movie Follow is startup/Scan driven.
        'next_check_at': 0,
        'miss_count': miss_count,
    }


def _followed_release_failure_patch(now):
    return {
        'last_attempted': now,
        'next_check_at': 0,
    }


def _followed_release_available_patch(release, now):
    return {
        'status': 'available',
        'best_release': release,
        'last_checked': now,
        'last_attempted': now,
        'next_check_at': 0,
        'miss_count': 0,
        'updated_at': now,
    }


def _followed_scan_update(movie, patch):
    return {
        'movie': movie,
        'expected_followed_at': movie.get('followed_at', 0),
        'patch': patch,
    }


def _followed_release_has_mismatched_yts_identity(movie):
    """Return true only when an already-available YTS release proves it is another film."""
    expected_imdb_id = _movie_imdb_id(movie).lower()
    release = (movie or {}).get('best_release') or {}
    if not expected_imdb_id or not _is_yts_indexer_name(release.get('indexer')):
        return False
    source_imdb_id = _yts_source_imdb_id(release.get('info_url') or release.get('infoUrl') or '')
    return bool(source_imdb_id and source_imdb_id != expected_imdb_id)


def _followed_release_priority(movie):
    last_checked = float((movie or {}).get('last_checked') or 0)
    last_attempted = float((movie or {}).get('last_attempted') or 0)
    if not last_checked and not last_attempted:
        rank = 0
    elif last_attempted > last_checked:
        rank = 1
    else:
        rank = 2
    return (
        rank,
        -float((movie or {}).get('followed_at') or 0),
    )




def _reconcile_followed_release_ownership():
    """Remove followed releases that the committed catalog now owns.

    This deliberately avoids Prowlarr. Catalog publication events can call it
    cheaply after ingestion without turning every imported movie into a full
    release-availability scan.
    """
    store = _curation_store()
    current = store.followed_all()
    owned_matches = _find_owned_movies(current)
    remaining = []
    removed_owned = []
    now = time.time()
    for item, owned in zip(current, owned_matches):
        if owned:
            removed_owned.append({**item, 'status': 'owned', 'owned': owned, 'updated_at': now})
        else:
            remaining.append(item)
    if removed_owned:
        remaining = store.apply_followed_scan(removals=removed_owned)
    remaining = _sort_followed_releases(remaining)
    return {
        'movies': remaining,
        'removed_owned': removed_owned,
        'newly_available': [],
        'checked_at': now,
    }


def _followed_release_scan_in_progress():
    store = _curation_store()
    return {
        'movies': _sort_followed_releases(store.followed_all()),
        'removed_owned': [],
        'newly_available': [],
        'scan_in_progress': True,
        'checked_at': time.time(),
    }


def _auto_sync_plex(force=False):
    """Refresh _plex_cache if Plex is configured and cache is stale (>5 min). Silent on errors.
    Pass force=True to bypass the TTL and always fetch fresh data."""
    global _plex_cache, _plex_unmatched, _plex_matched_by_fname, _plex_unmatched_by_fname, \
           _plex_section_ids, _plex_cache_time, _library_cache
    if not _plex_url or not _plex_token:
        return
    if not force and time.time() - _plex_cache_time < _PLEX_TTL:
        return  # cache is still fresh
    try:
        _plex_cache, _plex_unmatched, _plex_matched_by_fname, _plex_unmatched_by_fname, \
            _plex_section_ids = _fetch_plex_library()
        _plex_cache_time = time.time()
        store = _metadata_store()
        snapshot = store.snapshot()
        changed = {}
        for path_key, plex_record in _plex_cache.items():
            file_record = (snapshot.get('files') or {}).get(path_key) or {}
            path = str(file_record.get('path') or '')
            if not path:
                continue
            current = (snapshot.get('plex_files') or {}).get(path_key) or {}
            candidate = {**plex_record, 'path': path}
            comparable_current = {
                key: value for key, value in current.items()
                if key != 'updated_at'
            }
            if comparable_current != candidate:
                changed[path_key] = {**candidate, 'updated_at': time.time()}
        if changed:
            store.catalog.upsert_records('app_metadata/plex_metadata.json', changed)
        _library_cache = {}  # Plex data refreshed — bust library cache so titles update
    except Exception:
        pass  # don't break scan if Plex is unreachable


def _plex_person_list(item, field_name):
    people = []
    for person in item.get(field_name, []) or []:
        name = person.get('tag') or person.get('title') or person.get('name') or ''
        if not name:
            continue
        people.append({
            'id': str(person.get('id', '') or ''),
            'name': name,
            'character': person.get('role', '') if field_name == 'Role' else '',
            'profile_url': (
                f"{_plex_url}{person.get('thumb')}?X-Plex-Token={_plex_token}"
                if _plex_url and _plex_token and person.get('thumb') else ''
            ),
        })
    return people


def _extract_tmdb_id_from_plex_item(item):
    ids = [item.get('guid', '')]
    ids.extend(g.get('id', '') for g in item.get('Guid', []) or [])
    for value in ids:
        match = re.search(r'tmdb://(\d+)', str(value))
        if match:
            return match.group(1)
    return ''


def _extract_imdb_id_from_plex_item(item):
    ids = [item.get('guid', '')]
    ids.extend(g.get('id', '') for g in item.get('Guid', []) or [])
    for value in ids:
        match = re.search(r'imdb://(tt\d+)', str(value), re.IGNORECASE)
        if match:
            return match.group(1).lower()
    return ''


def _fetch_plex_library():
    """Fetch all movie file paths + metadata from Plex.
    Returns (matched_cache, unmatched_cache, matched_by_fname, unmatched_by_fname, section_ids).
    matched_cache:    normpath -> {plex_title, plex_year, plex_genres}
    unmatched_cache:  normpath -> {rating_key, plex_title}  (Plex has file but no match)
    matched_by_fname:   filename.lower() -> matched entry   (fallback for path-mismatch cases)
    unmatched_by_fname: filename.lower() -> unmatched entry (fallback for path-mismatch cases)
    section_ids: list of movie library section keys
    """
    if not _plex_url or not _plex_token:
        return {}, {}, {}, {}, []

    ratings_owner = None
    ratings_config = (_plex_url, _plex_token, str(_user_data_dir))
    try:
        ratings_owner = _get_movie_ratings_service()
        ratings_epoch = ratings_owner.store.epoch
    except Exception:
        pass

    def plex_get(path, **options):
        return plex_json(_plex_url, _plex_token, path, timeout=15, max_bytes=None,
                         open_url=urllib.request.urlopen, **options)

    data = plex_get('/library/sections')
    sections = data.get('MediaContainer', {}).get('Directory', [])
    movie_sections = [s['key'] for s in sections if s.get('type') == 'movie']

    matched = {}
    unmatched = {}
    matched_by_fname = {}
    unmatched_by_fname = {}
    rating_facts = []
    for section_key in movie_sections:
        data = plex_get(f'/library/sections/{section_key}/all', params={'includeGuids': 1})
        for item in data.get('MediaContainer', {}).get('Metadata', []):
            rating_facts.append({'_rt_observed_at': time.time(), **{key: item[key] for key in (
                'type', 'guid', 'Guid', 'Rating', 'rating', 'ratingImage',
                'audienceRating', 'audienceRatingImage') if key in item}})
            guid        = item.get('guid', '')
            rating_key  = item.get('ratingKey', '')
            title       = item.get('title', '')
            year        = str(item.get('year', '')) if item.get('year') else ''
            genres      = [g['tag'] for g in item.get('Genre', [])]
            summary     = item.get('summary', '')
            rating      = str(item.get('rating', '') or item.get('audienceRating', '') or '')
            thumb       = item.get('thumb', '')
            tmdb_id     = _extract_tmdb_id_from_plex_item(item)
            imdb_id     = _extract_imdb_id_from_plex_item(item)
            directors   = _plex_person_list(item, 'Director')
            cast        = _plex_person_list(item, 'Role')[:7]
            is_local    = (not guid) or guid.startswith('local://')
            for media in item.get('Media', []):
                for part in media.get('Part', []):
                    fp = part.get('file', '')
                    if fp:
                        norm  = _norm(fp)
                        fname = os.path.basename(fp).lower()
                        if is_local:
                            entry = {'rating_key': rating_key, 'plex_title': title}
                            unmatched[norm] = entry
                            # filename fallback — only store first hit to avoid collisions
                            unmatched_by_fname.setdefault(fname, entry)
                        else:
                            lang = item.get('originalLanguage', '')
                            countries_raw = [c['tag'] for c in item.get('Country', [])]
                            lang_name    = _LANG_NAMES.get(lang, lang.upper() if lang else '')
                            cc           = _LANG_COUNTRY.get(lang, '')
                            flag         = _country_flag(cc) if cc else ''
                            entry = {'rating_key': rating_key,
                                     'plex_title': title, 'plex_year': year, 'plex_genres': genres,
                                     'plex_summary': summary, 'plex_rating': rating, 'plex_thumb': thumb,
                                     'plex_language': lang_name,
                                     'plex_country_flag': flag,
                                     'plex_country': countries_raw[0] if countries_raw else '',
                                     'plex_directors': directors,
                                     'plex_cast': cast,
                                     'tmdb_id': tmdb_id,
                                     'imdb_id': imdb_id,
                                     'plex_guid': guid}
                            matched[norm] = entry
                            matched_by_fname.setdefault(fname, entry)
    try:
        if ratings_owner is not None and ratings_config == (_plex_url, _plex_token, str(_user_data_dir)):
            ratings_owner.offer_local_snapshot(rating_facts, movie_sections, expected_epoch=ratings_epoch)
    except Exception:
        pass  # Optional observations must not fail the existing library sync.
    return matched, unmatched, matched_by_fname, unmatched_by_fname, movie_sections


def _qbittorrent_proxy_response(path='', prepare_embedded_html=False):
    if request.query_string:
        query = urllib.parse.quote_from_bytes(request.query_string, safe="/?:@!$&'()*+,;=%")
        path = f'{path}?{query}'
    try:
        status, headers, payload = _get_qbittorrent_manager().proxy(
            path,
            method=request.method,
            headers=dict(request.headers.items()),
            body=request.get_data() or None,
        )
    except QBittorrentError as error:
        response = make_response(str(error), 503)
        response.mimetype = 'text/plain'
        return response
    if prepare_embedded_html and 'text/html' in headers.get('Content-Type', '').lower():
        payload = build_downloads_html(payload.decode('utf-8', errors='replace')).encode('utf-8')
    response = make_response(payload, status)
    for key, value in headers.items():
        if key.lower() in HOP_BY_HOP_HEADERS or key.lower() == 'content-length':
            continue
        response.headers[key] = value
    response.headers['Content-Length'] = str(len(payload))
    return response


@app.route('/qbittorrent/')
def qbittorrent_webui():
    manager = _get_qbittorrent_manager()
    if _qbt_mode != 'embedded':
        return make_response(
            '<!doctype html><title>Downloads</title><p>Embedded qBittorrent is disabled. '
            '<a href="/settings">Open Cinema Paradiso Settings</a>.</p>',
            409,
        )
    try:
        if not manager.ensure_running():
            return make_response(
                '<!doctype html><title>Downloads</title><p>Embedded qBittorrent is not installed. '
                '<a href="/settings">Open Cinema Paradiso Settings</a> to install it.</p>',
                503,
            )
    except QBittorrentError as error:
        return make_response(f'<!doctype html><title>Downloads</title><p>{error}</p>', 503)
    return _qbittorrent_proxy_response('', prepare_embedded_html=True)


@app.route('/qbittorrent/<path:filename>', methods=['GET', 'POST'])
def qbittorrent_webui_asset(filename):
    return _qbittorrent_proxy_response(filename)


@app.route('/api/v2/<path:filename>', methods=['GET', 'POST'])
@app.route('/scripts/<path:filename>')
@app.route('/css/<path:filename>')
@app.route('/images/<path:filename>')
@app.route('/icons/<path:filename>')
@app.route('/lang/<path:filename>')
@app.route('/views/<path:filename>')
def qbittorrent_proxy_asset(filename):
    prefix = request.path.split('/', 2)[1]
    if request.path.startswith('/api/v2/'):
        return _qbittorrent_proxy_response(f'api/v2/{filename}')
    return _qbittorrent_proxy_response(f'{prefix}/{filename}')


@app.route('/api/plex/config', methods=['GET'])
def get_plex_config():
    return jsonify({'url': _plex_url, 'token': _plex_token})


@app.route('/api/plex/config', methods=['POST'])
def set_plex_config():
    global _plex_url, _plex_token
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'error': 'No data provided'}), 400
    _plex_url   = data.get('url', 'http://localhost:32400').rstrip('/')
    _plex_token = data.get('token', '')
    _save_config(_all_config())
    if _movie_ratings_instance is not None:
        _movie_ratings_instance.invalidate_config()
    return jsonify({'success': True})


@app.route('/api/plex/test')
def plex_test():
    if not _plex_url or not _plex_token:
        return jsonify({'error': 'URL or token missing — configure Plex first.'}), 400
    try:
        sep = '&' if '?' in '/library/sections' else '?'
        url = f"{_plex_url}/library/sections{sep}X-Plex-Token={_plex_token}"
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = _json.loads(resp.read().decode())
        sections = data.get('MediaContainer', {}).get('Directory', [])
        movie_libs = [s for s in sections if s.get('type') == 'movie']
        return jsonify({'success': True, 'movie_libraries': len(movie_libs), 'total_libraries': len(sections)})
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid token — Plex → Settings → General → Advanced → X-Plex-Token.'}), 401
        return jsonify({'error': f'Plex returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': f'Cannot reach Plex: {e}'}), 502


@app.route('/api/plex/image')
def plex_image():
    url = request.args.get('url', '').strip()
    plex_path = request.args.get('path', '').strip()
    if plex_path:
        if not plex_path.startswith('/') or '://' in plex_path:
            return '', 403
        url = f"{_plex_url}{plex_path}"
    if not url:
        return '', 400
    # Security: only proxy to the configured Plex server — reject any other origin
    if not _plex_url or not url.startswith(_plex_url):
        return '', 403
    try:
        req = urllib.request.Request(url, headers={'X-Plex-Token': _plex_token})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = resp.read()
            ct   = resp.headers.get('Content-Type', 'image/jpeg')
        response = make_response(data)
        response.headers['Content-Type']  = ct
        response.headers['Cache-Control'] = 'public, max-age=86400'
        return response
    except Exception:
        return '', 502


@app.route('/api/plex/sync')
def plex_sync():
    global _plex_cache, _plex_unmatched, _plex_matched_by_fname, _plex_unmatched_by_fname, \
           _plex_section_ids, _plex_cache_time, _library_cache
    if not _plex_url or not _plex_token:
        return jsonify({'error': 'Plex not configured.'}), 400
    try:
        _plex_cache, _plex_unmatched, _plex_matched_by_fname, _plex_unmatched_by_fname, \
            _plex_section_ids = _fetch_plex_library()
        _plex_cache_time = time.time()
        _library_cache = {}  # bust library cache so new language/country fields appear
        return jsonify({'success': True, 'cached': len(_plex_cache)})
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid Plex token.'}), 401
        return jsonify({'error': f'Plex returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/config', methods=['GET'])
def get_config():
    return jsonify({
        'directory': get_movies_dir(),
        'directories': get_movies_dirs(),
        'show_adult_movies': _library_show_adult,
    })


@app.route('/api/config', methods=['POST'])
def set_config():
    global _movies_dir, _movies_dirs, _library_cache, _library_show_adult
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'error': 'No directory provided'}), 400
    if isinstance(data.get('directories'), list):
        requested_dirs = [str(path or '').strip() for path in data.get('directories', []) if str(path or '').strip()]
    elif 'directory' in data:
        requested_dirs = [str(data.get('directory') or '').strip()]
    else:
        requested_dirs = []
    if not requested_dirs:
        return jsonify({'error': 'At least one movie directory is required'}), 400
    normalized_dirs = []
    seen = set()
    for path in requested_dirs:
        if not os.path.isdir(path):
            return jsonify({'error': f'Directory not found: {path}'}), 400
        norm = _norm(path)
        if norm in seen:
            continue
        abs_path = os.path.abspath(path)
        for existing in normalized_dirs:
            abs_existing = os.path.abspath(existing)
            try:
                common = os.path.commonpath([abs_path, abs_existing])
            except ValueError:
                common = ''
            if common == abs_existing or common == abs_path:
                return jsonify({'error': f'Library folders cannot be nested: {path}'}), 400
        seen.add(norm)
        normalized_dirs.append(path)
    _movies_dirs = normalized_dirs
    _movies_dir = _movies_dirs[0]
    if 'show_adult_movies' in data:
        _library_show_adult = _coerce_bool(data.get('show_adult_movies'), True)
    _library_cache = {}  # directory changed — bust library cache
    _save_config(_all_config())
    return jsonify({
        'success': True,
        'directory': _movies_dir,
        'directories': get_movies_dirs(),
        'show_adult_movies': _library_show_adult,
    })


@app.route('/api/system/folders')
def system_folders():
    try:
        return jsonify(_browse_system_folder(request.args.get('path', '')))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/app-data/config', methods=['GET', 'POST'])
def app_data_config():
    global _user_data_dir, _tmdb_cache_dir, _TMDB_CACHE_DIR, _TMDB_LIBRARY_CACHE_FILE, \
           _TMDB_COLLECTION_CACHE_FILE, _tmdb_library_cache, _tmdb_collection_cache, _iptv_provider_manager
    if request.method == 'GET':
        return jsonify({'user_data_dir': _user_data_dir, 'tmdb_cache_dir': _tmdb_cache_dir})
    data = request.get_json(force=True, silent=True) or {}
    user_dir = str(data.get('user_data_dir', _user_data_dir) or '').strip()
    cache_dir = str(data.get('tmdb_cache_dir', _tmdb_cache_dir) or '').strip()
    if not user_dir or not cache_dir:
        return jsonify({'error': 'User data and TMDB cache folders are required'}), 400
    try:
        os.makedirs(user_dir, exist_ok=True)
        os.makedirs(cache_dir, exist_ok=True)
        next_iptv_provider_manager = _new_iptv_provider_manager(user_dir)
    except Exception as e:
        return jsonify({'error': f'Cannot create folder: {e}'}), 400
    previous_iptv_provider_manager = _iptv_provider_manager
    ai_root_changed = Path(user_dir).resolve() != Path(_user_data_dir).resolve()
    if ai_root_changed:
        if previous_iptv_provider_manager and previous_iptv_provider_manager.handoffs:
            previous_iptv_provider_manager.handoffs.close()
        _stop_ai_for_data_root_change()
    _stop_movie_awards_refresh()
    _stop_movie_ratings()
    _user_data_dir = user_dir
    _tmdb_cache_dir = cache_dir
    _TMDB_CACHE_DIR = _tmdb_cache_dir
    _TMDB_LIBRARY_CACHE_FILE = os.path.join(_TMDB_CACHE_DIR, 'tmdb_library_cache.json')
    _TMDB_COLLECTION_CACHE_FILE = os.path.join(_TMDB_CACHE_DIR, 'tmdb_collection_cache.json')
    _tmdb_library_cache = _load_tmdb_library_cache()
    _tmdb_collection_cache = _load_tmdb_collection_cache()
    _iptv_provider_manager = next_iptv_provider_manager
    if previous_iptv_provider_manager is not None:
        previous_iptv_provider_manager.close()
    _save_config(_all_config())
    _start_movie_awards_refresh()
    return jsonify({'success': True, 'user_data_dir': _user_data_dir, 'tmdb_cache_dir': _tmdb_cache_dir,
                    'chatgpt_reauthentication_required': ai_root_changed})


@app.route('/api/prowlarr/config', methods=['GET'])
def get_prowlarr_config():
    indexers = []
    indexers_error = ''
    if _prowlarr_url and _prowlarr_key:
        try:
            indexers = sorted(_fetch_enabled_prowlarr_indexers(), key=lambda ix: ix['name'].lower())
        except Exception as error:
            indexers = []
            indexers_error = f'Enabled indexers could not be loaded: {error}'
    return jsonify({
        'url': _prowlarr_url,
        'key': _prowlarr_key,
        'indexers': indexers,
        'indexers_error': indexers_error,
        'trusted_release_indexers': _effective_trusted_release_indexer_ids(indexers),
        'trusted_release_indexers_configured': _trusted_release_indexers_configured,
        'download_default_quality': _download_default_quality,
        'download_indexer_mode': _download_indexer_mode,
        'download_trusted_indexers': _download_trusted_indexers,
        'download_trusted_indexers_configured': _download_trusted_indexers_configured,
        'tv_download_trusted_indexers': _tv_download_trusted_indexers,
        'tv_download_trusted_indexers_configured': _tv_download_trusted_indexers_configured,
        'effective_download_trusted_indexers': _effective_download_trusted_indexer_ids(indexers),
        'effective_tv_download_trusted_indexers': _effective_tv_download_trusted_indexer_ids(indexers),
        'unavailable_download_trusted_indexers': [value for value in _download_trusted_indexers if value not in {str(ix['id']) for ix in indexers}],
        'unavailable_tv_download_trusted_indexers': [value for value in _tv_download_trusted_indexers if value not in {str(ix['id']) for ix in indexers}],
    })


@app.route('/api/prowlarr/config', methods=['POST'])
def set_prowlarr_config():
    global _prowlarr_url, _prowlarr_key, _trusted_release_indexers, _trusted_release_indexers_configured
    global _download_default_quality, _download_indexer_mode, _download_trusted_indexers
    global _download_trusted_indexers_configured, _tv_download_trusted_indexers, _tv_download_trusted_indexers_configured
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'error': 'No data provided'}), 400
    previous = (_prowlarr_url, _prowlarr_key, _trusted_release_indexers, _trusted_release_indexers_configured,
                _download_default_quality, _download_indexer_mode, _download_trusted_indexers, _download_trusted_indexers_configured,
                _tv_download_trusted_indexers, _tv_download_trusted_indexers_configured)
    selections = {}
    try:
        fields = ('download_trusted_indexers', 'tv_download_trusted_indexers')
        if any(field in data for field in fields):
            enabled = {str(ix['id']) for ix in _fetch_enabled_prowlarr_indexers()}
            for field in fields:
                if field not in data: continue
                if not isinstance(data[field], list): raise ValueError(f'{field} must be a list')
                selections[field] = list(dict.fromkeys(str(value).strip() for value in data[field] if str(value).strip()))
                if not set(selections[field]) <= enabled: raise ValueError('Select known enabled indexers; unavailable selections need review')
    except (ValueError, OSError, RuntimeError) as error:
        return jsonify({'error': str(error)}), 400
    _prowlarr_url = data.get('url', _prowlarr_url).rstrip('/')
    _prowlarr_key = data.get('key', _prowlarr_key)
    if 'trusted_release_indexers' in data:
        _trusted_release_indexers = list(dict.fromkeys(str(value).strip() for value in data['trusted_release_indexers'] if str(value).strip()))
        _trusted_release_indexers_configured = True
    quality = str(data.get('download_default_quality', _download_default_quality) or '1080p').strip()
    _download_default_quality = '4K' if quality.lower() in {'4k', '2160p'} else '1080p'
    mode = str(data.get('download_indexer_mode', _download_indexer_mode) or 'release').strip().lower()
    _download_indexer_mode = mode if mode in {'release', 'all', 'custom'} else 'release'
    if 'download_trusted_indexers' in selections:
        _download_trusted_indexers = selections['download_trusted_indexers']
        _download_trusted_indexers_configured = True
    if 'tv_download_trusted_indexers' in selections:
        _tv_download_trusted_indexers = selections['tv_download_trusted_indexers']
        _tv_download_trusted_indexers_configured = True
    try:
        if _save_config(_all_config()) is False: raise OSError('Prowlarr settings could not be saved')
    except OSError as error:
        (_prowlarr_url, _prowlarr_key, _trusted_release_indexers, _trusted_release_indexers_configured,
         _download_default_quality, _download_indexer_mode, _download_trusted_indexers, _download_trusted_indexers_configured,
         _tv_download_trusted_indexers, _tv_download_trusted_indexers_configured) = previous
        return jsonify({'error': str(error)}), 500
    return jsonify({'success': True})


def _ai_control_available_indexers():
    if not _prowlarr_url or not _prowlarr_key:
        return []
    try:
        return sorted(_fetch_enabled_prowlarr_indexers(), key=lambda ix: ix['name'].lower())
    except Exception:
        return []


def _is_ai_control_default_indexer(indexer):
    return bool(re.search(r'yts|yify', str(indexer.get('name') or ''), flags=re.I))


def _effective_ai_control_config(indexers=None):
    config = dict(_ai_control_config)
    available_indexers = _ai_control_available_indexers() if indexers is None else indexers
    if not _ai_control_trusted_indexers_configured:
        config['trusted_indexers'] = [
            str(indexer.get('id'))
            for indexer in available_indexers
            if indexer.get('id') is not None and _is_ai_control_default_indexer(indexer)
        ]
    return ai_control.coerce_config(config)


def _ai_control_config_payload():
    indexers = _ai_control_available_indexers()
    effective_config = _effective_ai_control_config(indexers)
    return {
        **effective_config,
        'download_quality': '1080p',
        'delete_mode': 'recycle_bin',
        'trusted_indexers_configured': _ai_control_trusted_indexers_configured,
        'indexers': indexers,
        'capabilities': ai_control.load_capabilities(),
    }


@app.route('/api/ai-control/config', methods=['GET', 'POST'])
def ai_control_config():
    global _ai_control_config, _ai_control_trusted_indexers_configured
    if request.method == 'GET':
        return jsonify(_ai_control_config_payload())
    data = request.get_json(silent=True) or {}
    if 'trusted_indexers' in data:
        _ai_control_trusted_indexers_configured = True
    _ai_control_config = ai_control.coerce_config({
        **_ai_control_config,
        'enabled': data.get('enabled', _ai_control_config['enabled']),
        'trusted_indexers': data.get('trusted_indexers', _ai_control_config['trusted_indexers']),
        'ollama_curated_lists': data.get('ollama_curated_lists', _ai_control_config['ollama_curated_lists']),
    })
    _save_config(_all_config())
    return jsonify(_ai_control_config_payload())


def _ai_control_library_items():
    cached_items = _fresh_library_cache_items()
    if cached_items is not None:
        return list(cached_items)
    store = _metadata_store()
    items = []
    for candidate in _current_catalog_store(store).library_projection(
        include_details=True,
    ):
        item = _catalog_library_item(candidate, store, None)
        canonical = item.get('canonical_metadata') or {}
        directors = [
            {key: value for key, value in person.items() if value not in ('', None)}
            for person in (
                item.get('plex_directors') or canonical.get('directors') or []
            )
        ]
        cast = [
            {key: value for key, value in person.items() if value not in ('', None)}
            for person in (
                item.get('plex_cast') or canonical.get('cast') or []
            )
        ]
        items.append({
            **item,
            'title': canonical.get('title') or item.get('plex_title') or item.get('title', ''),
            'year': str(canonical.get('year') or item.get('plex_year') or ''),
            'poster_url': canonical.get('poster_url') or item.get('plex_poster') or '',
            'genres': canonical.get('genres') or item.get('plex_genres') or [],
            'plot': canonical.get('plot') or canonical.get('summary') or item.get('plex_summary') or '',
            'summary': canonical.get('summary') or canonical.get('plot') or item.get('plex_summary') or '',
            'tmdb_rating': canonical.get('rating') or item.get('plex_rating') or '',
            'language': canonical.get('language') or item.get('plex_language') or '',
            'country': canonical.get('country') or item.get('plex_country') or '',
            'country_flag': canonical.get('country_flag') or item.get('plex_country_flag') or '',
            'directors': directors,
            'director': directors[0] if directors else {},
            'cast': cast,
            'source': 'Library',
        })
    return items


def _ai_control_tmdb_movie_payload(raw):
    release = raw.get('release_date', '') or ''
    year = release[:4] if release else str(raw.get('year', '') or '')
    poster_path = raw.get('poster_path', '')
    genre_ids = raw.get('genre_ids', []) or []
    genres = [_tmdb_genres[gid] for gid in genre_ids if gid in _tmdb_genres][:3]
    vote = raw.get('vote_average', 0)
    lang = raw.get('original_language', '')
    countries = raw.get('origin_country', []) or []
    country_code = countries[0] if countries else _LANG_COUNTRY.get(lang, '')
    return {
        'tmdb_id': str(raw.get('id') or raw.get('tmdb_id') or ''),
        'title': raw.get('title') or raw.get('name') or '',
        'original_title': raw.get('original_title', ''),
        'original_language': raw.get('original_language', ''),
        'year': year,
        'poster_url': raw.get('poster_url') or (f"https://image.tmdb.org/t/p/w342{poster_path}" if poster_path else ''),
        'genres': raw.get('genres') or genres,
        'tmdb_rating': raw.get('tmdb_rating') or (f"{vote:.1f}" if isinstance(vote, (int, float)) and vote else ''),
        'tmdb_vote_count': int(raw.get('vote_count', raw.get('tmdb_vote_count', 0)) or 0),
        'plot': raw.get('overview') or raw.get('plot') or '',
        'language': _LANG_NAMES.get(lang, lang.upper() if lang else ''),
        'country': country_code,
        'country_flag': _country_flag(country_code),
        'release_date': release,
        'source': 'TMDB',
    }


_AI_CONTROL_SKIP_CREDIT_TITLE_RE = re.compile(
    r'\b('
    r'behind the scenes|making of|tribute|hall of fame|anniversary special|'
    r'many faces|interview|close up|lifetime of|induction ceremony'
    r')\b',
    re.I,
)


def _ai_control_credit_genre_names(row):
    names = []
    for genre_id in row.get('genre_ids', []) or []:
        name = _tmdb_genres.get(genre_id) or _tmdb_genres.get(str(genre_id))
        if name:
            names.append(str(name))
    for genre in row.get('genres', []) or []:
        if isinstance(genre, dict):
            names.append(str(genre.get('name') or ''))
        else:
            names.append(str(genre))
    return [name for name in names if name]


def _ai_control_filter_person_credit_rows(rows, role='actor'):
    today = time.strftime('%Y-%m-%d')
    filtered = []
    seen = set()
    for row in rows or []:
        tmdb_id = str(row.get('id') or row.get('tmdb_id') or '').strip()
        title = str(row.get('title') or row.get('name') or '').strip()
        if not tmdb_id or not title or tmdb_id in seen:
            continue
        release_date = str(row.get('release_date') or '').strip()
        if re.fullmatch(r'\d{4}-\d{2}-\d{2}', release_date) and release_date > today:
            continue
        genre_names = {name.lower() for name in _ai_control_credit_genre_names(row)}
        if 'documentary' in genre_names:
            continue
        if _AI_CONTROL_SKIP_CREDIT_TITLE_RE.search(title):
            continue
        credit = str(row.get('character') if role != 'director' else row.get('job') or '').strip().lower()
        if role != 'director' and (credit == 'self' or credit.startswith('self ') or 'archive footage' in credit):
            continue
        filtered.append(row)
        seen.add(tmdb_id)
    filtered.sort(key=lambda row: (
        float(row.get('popularity') or 0),
        float(row.get('vote_average') or 0),
        int(row.get('vote_count') or 0),
        str(row.get('release_date') or ''),
    ), reverse=True)
    return filtered


AI_CONTROL_TMDB_PAGE_WORKERS = 8


def _ai_control_tmdb_page_url(parsed, base_query, page):
    return urllib.parse.urlunsplit((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        urllib.parse.urlencode({**base_query, 'page': str(page)}),
        parsed.fragment,
    ))


def _ai_control_tmdb_all_movie_pages(first_url):
    parsed = urllib.parse.urlsplit(first_url)
    base_query = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    first_data = _tmdb_fetch_provider_page(
        _ai_control_tmdb_page_url(parsed, base_query, 1)
    )
    total_pages = min(
        max(1, int(first_data.get('total_pages', 1) or 1)),
        TMDB_PROVIDER_PAGE_LIMIT,
    )
    page_payloads = [first_data]
    if total_pages > 1:
        page_urls = [
            _ai_control_tmdb_page_url(parsed, base_query, page)
            for page in range(2, total_pages + 1)
        ]
        worker_count = min(AI_CONTROL_TMDB_PAGE_WORKERS, len(page_urls))
        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as executor:
            page_payloads.extend(executor.map(_tmdb_fetch_provider_page, page_urls))

    movies = []
    seen = set()
    for data in page_payloads:
        for row in data.get('results', []) or []:
            tmdb_id = str(row.get('id') or row.get('tmdb_id') or '').strip()
            if not tmdb_id or tmdb_id in seen:
                continue
            seen.add(tmdb_id)
            movies.append(_ai_control_tmdb_movie_payload(row))
    return movies


def _ai_control_tmdb_discover(intent, config):
    if not _tmdb_key:
        return []
    _ensure_tmdb_genres()
    filters = intent.get('filters') or []
    year_filter = next((item for item in filters if item.get('field') == 'year'), {})
    genre_filter = next((item for item in filters if item.get('field') == 'genre'), {})
    genre_name = _ai_control_normalized_genre_name(genre_filter.get('value'))
    genre_id = next((str(key) for key, value in _tmdb_genres.items() if _ai_control_normalized_genre_name(value) == genre_name), '')
    list_name = str(intent.get('list') or intent.get('source') or 'popular')
    if list_name not in {'trending_week', 'trending_today', 'now_playing', 'popular', 'upcoming', 'top_rated', 'best_all_time'}:
        list_name = 'popular'
    sort_text = str(intent.get('sort') or intent.get('rating') or intent.get('name') or '').lower()
    sort_by = 'vote_average.desc' if any(token in sort_text for token in ('top_rated', 'top rated', 'high rated', 'high')) else 'popularity.desc'
    params = {
        'api_key': _tmdb_key,
        'language': 'en-US',
        'page': '1',
    }
    if genre_id or year_filter:
        params['sort_by'] = sort_by
        url = f"https://api.themoviedb.org/3/discover/movie?{urllib.parse.urlencode(params)}"
        if genre_id:
            url += '&with_genres=' + urllib.parse.quote(genre_id)
        year_start, year_end = _ai_control_year_filter_range(year_filter)
        if year_start and year_end:
            url += '&primary_release_date.gte=' + urllib.parse.quote(f'{year_start}-01-01')
            url += '&primary_release_date.lte=' + urllib.parse.quote(f'{year_end}-12-31')
        if sort_by == 'vote_average.desc':
            url += '&vote_count.gte=500'
    elif list_name == 'trending_today':
        url = f"https://api.themoviedb.org/3/trending/movie/day?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US&page=1"
    elif list_name == 'trending_week':
        url = f"https://api.themoviedb.org/3/trending/movie/week?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US&page=1"
    else:
        endpoint_map = {
            'popular': 'popular',
            'top_rated': 'top_rated',
            'now_playing': 'now_playing',
            'upcoming': 'upcoming',
            'best_all_time': 'top_rated',
        }
        endpoint = endpoint_map.get(list_name, 'popular')
        url = f"https://api.themoviedb.org/3/movie/{endpoint}?{urllib.parse.urlencode(params)}"
    return _ai_control_tmdb_all_movie_pages(url)


def _ai_control_normalized_genre_name(value):
    clean = re.sub(r'[^a-z0-9]+', ' ', str(value or '').lower()).strip()
    if clean in {'sci fi', 'scifi', 'science fiction'}:
        return 'science fiction'
    return clean


def _ai_control_year_filter_range(year_filter):
    if not year_filter:
        return '', ''
    value = year_filter.get('value')
    if str(year_filter.get('op') or '') == 'between' and isinstance(value, (list, tuple)) and len(value) >= 2:
        start = re.search(r'(?:19|20)\d{2}', str(value[0] or ''))
        end = re.search(r'(?:19|20)\d{2}', str(value[1] or ''))
        if start and end:
            start_year, end_year = start.group(0), end.group(0)
            return (start_year, end_year) if start_year <= end_year else (end_year, start_year)
    year_value = str(value or '')
    if re.fullmatch(r'(?:19|20)\d{2}', year_value):
        return year_value, year_value
    year_range = re.findall(r'(?:19|20)\d{2}', year_value)
    if len(year_range) >= 2:
        start_year, end_year = year_range[0], year_range[1]
        return (start_year, end_year) if start_year <= end_year else (end_year, start_year)
    return '', ''


def _ai_control_tmdb_search(query, config):
    if not _tmdb_key:
        return []
    _ensure_tmdb_genres()
    params = urllib.parse.urlencode({
        'query': query,
        'api_key': _tmdb_key,
        'language': 'en-US',
        'page': '1',
        'include_adult': _tmdb_include_adult_value(False),
    })
    return _ai_control_tmdb_all_movie_pages(f"https://api.themoviedb.org/3/search/movie?{params}")


def _ai_control_person_movies(name, role, config):
    if not _tmdb_key:
        return []
    _ensure_tmdb_genres()
    params = urllib.parse.urlencode({
        'query': name,
        'api_key': _tmdb_key,
        'language': 'en-US',
        'page': '1',
        'include_adult': _tmdb_include_adult_value(False),
    })
    req = urllib.request.Request(f"https://api.themoviedb.org/3/search/person?{params}", headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=10) as response:
        data = _json.loads(response.read().decode())
    person = next((row for row in data.get('results', []) if str(row.get('known_for_department', '')).lower() in {'acting', 'directing'}), None)
    person = person or next(iter(data.get('results', [])), None)
    if not person:
        return []
    person_id = str(person.get('id') or '')
    safe_id = urllib.parse.quote(person_id)
    url = f"https://api.themoviedb.org/3/person/{safe_id}/movie_credits?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US"
    req = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=10) as response:
        credits = _json.loads(response.read().decode())
    rows = credits.get('crew', []) if role == 'director' else credits.get('cast', [])
    if role == 'director':
        rows = [row for row in rows if row.get('job') == 'Director']
    rows = _ai_control_filter_person_credit_rows(rows, role)
    movies = [_ai_control_tmdb_movie_payload(row) for row in rows if row.get('title')]
    return movies


def _ai_control_source_search(movie, config):
    if not _prowlarr_url or not _prowlarr_key:
        return []
    enabled_indexers = _fetch_enabled_prowlarr_indexers()
    trusted_ids = {str(value) for value in config.get('trusted_indexers') or []}
    selected = [ix for ix in enabled_indexers if ix['id'] in trusted_ids]
    if not selected:
        return []
    indexer_ids = [ix['id'] for ix in selected]
    indexer_name_to_id = {ix['name']: ix['id'] for ix in selected}
    results = _prowlarr_search_movie(
        indexer_ids,
        movie,
        limit=50,
        timeout=SOURCE_SEARCH_QUERY_TIMEOUT_SECONDS,
        deadline_seconds=SOURCE_SEARCH_DEADLINE_SECONDS,
    )
    variants = _torrent_variants_from_prowlarr_results(results)
    rows = []
    for variant in variants:
        indexer_name = variant.get('indexer', '')
        if indexer_name_to_id and indexer_name not in indexer_name_to_id:
            continue
        rows.append({**variant, 'indexer_id': indexer_name_to_id.get(indexer_name, indexer_name)})
    return rows


def _ai_control_create_list(list_name, movies):
    store = _curation_store()
    created = store.create_list(list_name, movies=movies)
    return {**created, 'count': len(created.get('movies') or [])}


def _ai_control_delete_file(path):
    return _delete_library_file(path, use_trash=True)


def _ai_control_submit_download(item):
    variant = item.get('variant') or {}
    selected_quality = _normalize_download_quality(item.get('quality') or variant.get('resolution'))
    actual_quality = _download_variant_quality(variant.get('resolution'))
    if actual_quality != selected_quality:
        actual_label = str(variant.get('resolution') or 'Unknown')
        raise ValueError(
            f'Selected {selected_quality} source is actually {actual_label}. '
            'Refresh source review before submitting.'
        )
    metadata = _qbittorrent_submission_metadata({
        'title': item.get('title', ''),
        'year': item.get('year', ''),
        'tmdb_id': item.get('tmdb_id', ''),
        'imdb_id': item.get('imdb_id', ''),
        'upgrade': bool(item.get('upgrade')) or _curated_movie_is_owned(item),
        'release_title': variant.get('title', ''),
        'indexer': variant.get('indexer', ''),
        'expected_size': variant.get('size_bytes') or variant.get('size') or 0,
        'expected_info_hash': variant.get('info_hash') or variant.get('infoHash') or '',
    })
    return _submit_qbittorrent_candidate(_get_qbittorrent_manager(), variant, metadata)


@app.route('/api/ai-control/preview', methods=['POST'])
def ai_control_preview():
    if _ai_provider_config.get('ai_provider', 'ollama') == 'chatgpt':
        return jsonify({'error': 'Use the selected provider job endpoint', 'code': 'ai_job_endpoint_required',
                        'endpoint': '/api/ai/control/turns'}), 409
    data = request.get_json(silent=True) or {}
    prompt = str(data.get('prompt', '') or '').strip()
    if not prompt:
        return jsonify({'error': 'Prompt cannot be empty'}), 400
    try:
        result = ai_control.preview_command(
            prompt,
            config=_effective_ai_control_config(),
            library_items=_ai_control_library_items(),
            library_roots=get_movies_dirs(),
            plan_store=_ai_control_plan_store,
            ollama_chat=_ollama_chat_content if _ollama_url and _ollama_model else None,
            tmdb_discover=_ai_control_tmdb_discover,
            tmdb_search=_ai_control_tmdb_search,
            person_movies=_ai_control_person_movies,
            owned_movies_lookup=_find_owned_movies,
        )
        return jsonify(result)
    except Exception as error:
        return jsonify({'error': str(error)}), 500


@app.route('/api/ai-control/execute', methods=['POST'])
def ai_control_execute():
    data = request.get_json(silent=True) or {}
    plan_id = str(data.get('plan_id', '') or '').strip()
    if not plan_id:
        return jsonify({'error': 'plan_id is required'}), 400
    try:
        stored_plan = _ai_control_plan_store.get(plan_id)
        if (stored_plan or {}).get('ai_provenance', {}).get('provider') == 'chatgpt':
            return jsonify({'error': 'Confirm the GPT action through its recorded review', 'code': 'ai_job_endpoint_required'}), 409
        prepare_download = _ai_control_download_preparer() if (stored_plan or {}).get('action') == 'download' else None
        result = ai_control.execute_plan(
            plan_id,
            plan_store=_ai_control_plan_store,
            confirmation_phrase=str(data.get('confirmation_phrase', '') or ''),
            selected_keys=data.get('selected_keys'),
            reviewed_downloads=data.get('reviewed_downloads'),
            library_roots=get_movies_dirs(),
            delete_file=_ai_control_delete_file,
            create_list=_ai_control_create_list,
            prepare_download=prepare_download,
            submit_download=_ai_control_submit_download,
        )
        status = 409 if result.get('state') in {'unsafe', 'unsupported'} else 200
        return jsonify(result), status
    except Exception as error:
        return jsonify({'error': str(error)}), 500


def _streamer_rows():
    rows = dict(_saved_streamers)
    existing = legacy_streamer(_streaming_url_template, _streaming_tv_url_template, _streaming_label)
    if existing:
        rows[existing['id']] = existing
    return rows


def _streaming_config_response():
    try:
        _, registry = IPTVProviderManager._read_provider_registry(_user_data_dir)
        iptv_configured = bool(registry['providers'])
        iptv_providers = [{'provider_id': item['provider_id'], 'name': item['name']} for item in registry['providers']]
    except (OSError, RuntimeError, ValueError):
        iptv_configured = True
        iptv_providers = []
    return {
        'iptv_configured': iptv_configured,
        'iptv_providers': iptv_providers,
        **_web_stream_config(),
    }


def _web_stream_config():
    rows = _streamer_rows()
    tv = rows.get(_streaming_tv_streamer_id, {}).get('tv')
    default_tv = effective_tv_template(_streaming_url_template, _streaming_tv_url_template)
    return {
        'enabled': _streaming_enabled,
        'label': _streaming_label,
        'url_template': _streaming_url_template,
        'provider': identify_streaming_provider(_streaming_url_template, _streaming_tv_url_template),
        'providers': streaming_provider_options(),
        'streamers': list(rows.values()),
        'tv_streamer_id': _streaming_tv_streamer_id if tv else '',
        'movie_sources': movie_streaming_sources(_streaming_enabled, _streaming_url_template, _streaming_label, rows),
        **({
            'default_tv_url_template': default_tv,
            'tv_url_template': tv['template'] if tv else default_tv,
            'tv_stream_mode': tv['mode'] if tv else 'embed',
            'tv_stream_sandboxed': bool(tv and tv['mode'] == 'embed' and not rows[_streaming_tv_streamer_id].get('legacy')),
        } if _tv_enabled or _streaming_tv_url_template or tv else {}),
    }


def _resolve_saved_web_result(target, page):
    from functools import partial
    from services.movie_stream_search import public_movie_profile
    from services.movie_stream_sources import verify_candidates
    from services.public_stream_page import fetch_public_page

    identity = target['tmdb_id']
    details = _ai_tmdb_provider_get('/movie/' + identity, {'append_to_response': 'credits,alternative_titles'})
    profile = public_movie_profile(details, identity)
    return verify_candidates(profile, [{'url': page}],
                             partial(fetch_public_page, deadline=time.monotonic() + 20), lambda: False)


def _get_web_stream_history():
    return WebStreamHistory(_user_data_dir, lambda: {**_web_stream_config(), 'tv_enabled': _tv_enabled},
                            youtube=lambda key: _youtube_movie_search.snapshot(key),
                            research=lambda key: _get_ai_job_store().snapshot(key),
                            resolve_research=_resolve_saved_web_result)


register_web_stream_routes(app, _get_web_stream_history)


@app.route('/api/streaming/config', methods=['GET', 'POST'])
def streaming_config():
    with _config_write_lock:
        return _streaming_config_request()


def _streaming_config_request():
    global _streaming_enabled, _streaming_label, _streaming_url_template, _streaming_tv_url_template
    global _saved_streamers, _streaming_tv_streamer_id
    if request.method == 'GET':
        return jsonify(_streaming_config_response())
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'Streaming settings must be a JSON object'}), 400
    preset = None
    if 'provider' in data:
        preset = next((option for option in streaming_provider_options() if option['id'] == data['provider']), None)
        if preset is None and data['provider'] != 'custom':
            return jsonify({'error': 'Unknown streaming provider'}), 400
    label = str(data.get('label', _streaming_label) or '').strip() or 'Stream'
    streamers = _streamer_rows()
    saved_custom = streamers.get('custom', {}) if data.get('provider') == 'custom' else {}
    default_movie = saved_custom.get('movie', {}).get('template', '') if saved_custom else _streaming_url_template
    default_tv = saved_custom.get('tv', {}).get('template', '') if saved_custom else _streaming_tv_url_template
    url_template = preset['url_template'] if preset else str(data.get('url_template', default_movie) or '').strip()
    if url_template and not re.match(r'^https?://', url_template, flags=re.IGNORECASE):
        return jsonify({'error': 'Streaming URL template must start with http:// or https://'}), 400
    try:
        if url_template and not urllib.parse.urlsplit(url_template).hostname:
            raise ValueError('Streaming URL template must include an http or https host')
        tv_template = preset['tv_url_template'] if preset else validate_tv_template(data.get('tv_url_template', default_tv))
        # Resolve the effective pair before changing runtime or persisted state.
        effective_tv_template(url_template, tv_template)
        updated_custom = legacy_streamer(url_template, tv_template, label)
        if updated_custom:
            streamers[updated_custom['id']] = updated_custom
        elif data.get('provider') == 'custom':
            streamers.pop('custom', None)
        tv_streamer_id = str(data.get('tv_streamer_id', _streaming_tv_streamer_id) or '')
        if tv_streamer_id and not streamers.get(tv_streamer_id, {}).get('tv'):
            if 'tv_streamer_id' in data and tv_streamer_id != _streaming_tv_streamer_id:
                raise ValueError('Choose a saved streamer with a verified TV episode link')
            tv_streamer_id = ''
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    enabled = _coerce_bool(data.get('enabled'), _streaming_enabled)
    # While the original custom slot is selected, its existing fields own the entry.
    # Archive the entry only when those fields switch to a preset.
    if updated_custom:
        streamers.pop('custom')
    config = {**_all_config(), 'streaming_url_template': url_template, 'streaming_tv_url_template': tv_template,
              'streaming_enabled': enabled, 'streaming_label': label, 'saved_streamers': streamers,
              'streaming_tv_streamer_id': tv_streamer_id}
    if not _save_config(config, streaming_update=True):
        return jsonify({'error': 'Could not save streaming settings'}), 500
    _streaming_tv_url_template = tv_template
    _streaming_enabled = enabled
    _streaming_label = label
    _streaming_url_template = url_template
    _saved_streamers = streamers
    _streaming_tv_streamer_id = tv_streamer_id
    return jsonify(success=True, **_streaming_config_response())


@app.post('/api/streaming/analyze')
def streaming_analyze():
    try:
        return jsonify(analyze_streamer(request.get_json(silent=True)))
    except ValueError as error:
        return jsonify({'error': str(error)}), 400


@app.post('/api/streaming/streamers')
def streaming_save_streamer():
    global _saved_streamers, _streaming_tv_streamer_id
    data = request.get_json(silent=True)
    try:
        candidate = analyze_streamer(data)
        mode = data.get('playback') or ''
        if mode and (not isinstance(mode, str) or mode not in PLAYBACK_MODES or not candidate['preview_url']):
            raise ValueError('Check a second title and confirm playback before enabling the streamer')
    except ValueError as error:
        return jsonify({'error': str(error)}), 400

    with _config_write_lock:
        streamer_id, media = candidate['id'], candidate['media']
        streamers = dict(_saved_streamers)
        row = {**streamers.get(streamer_id, {}),
               **{key: candidate[key] for key in ('id', 'url', 'label')}, 'last_media': media}
        if mode:
            row[media] = {'template': candidate['template'], 'mode': mode}
        else:
            row.pop(media, None)
        streamers[streamer_id] = row
        tv_streamer_id = _streaming_tv_streamer_id
        if tv_streamer_id == streamer_id and not row.get('tv'):
            tv_streamer_id = ''
        config = {**_all_config(), 'saved_streamers': streamers, 'streaming_tv_streamer_id': tv_streamer_id}
        if not _save_config(config, streaming_update=True):
            return jsonify({'error': 'Could not save the streamer'}), 500
        _saved_streamers = streamers
        _streaming_tv_streamer_id = tv_streamer_id
        return jsonify(success=True, **_streaming_config_response())


@app.route('/api/prowlarr/test')
def prowlarr_test():
    if not _prowlarr_url or not _prowlarr_key:
        return jsonify({'error': 'URL or API key is missing — please fill in both fields and save.'}), 400
    try:
        indexers = _fetch_enabled_prowlarr_indexers()
        return jsonify({'success': True, 'indexers': len(indexers)})
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid API key — check Prowlarr → Settings → General.'}), 401
        return jsonify({'error': f'Prowlarr returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': f'Cannot reach Prowlarr: {e}'}), 502


@app.route('/api/qbittorrent/config', methods=['GET', 'POST'])
def qbittorrent_config():
    global _qbt_mode, _qbt_download_dir, _qbt_incomplete_dir, _qbt_webui_port
    if request.method == 'GET':
        return jsonify(_get_qbittorrent_manager().status())
    data = request.get_json(silent=True) or {}
    mode = str(data.get('mode', _qbt_mode) or '').strip().lower()
    if mode not in {'embedded', 'system'}:
        return jsonify({'error': 'Torrent handling mode must be embedded or system'}), 400
    download_dir = str(data.get('download_dir', _qbt_download_dir) or '').strip()
    incomplete_dir = str(data.get('incomplete_dir', _qbt_incomplete_dir) or '').strip()
    try:
        port = int(data.get('webui_port', _qbt_webui_port) or DEFAULT_WEBUI_PORT)
    except (TypeError, ValueError):
        return jsonify({'error': 'qBittorrent WebUI port is invalid'}), 400
    if port < 1024 or port > 65535:
        return jsonify({'error': 'qBittorrent WebUI port must be between 1024 and 65535'}), 400
    effective_incomplete = incomplete_dir or os.path.join(_user_data_dir, 'qbittorrent', 'incomplete')
    if any(is_path_within(effective_incomplete, root) for root in get_movies_dirs()):
        return jsonify({'error': 'Incomplete downloads folder must be outside every movie library'}), 400
    try:
        if download_dir:
            os.makedirs(download_dir, exist_ok=True)
        os.makedirs(effective_incomplete, exist_ok=True)
    except OSError as error:
        return jsonify({'error': f'Cannot create qBittorrent folder: {error}'}), 400
    _qbt_mode = mode
    _qbt_download_dir = download_dir
    _qbt_incomplete_dir = incomplete_dir
    _qbt_webui_port = port
    _save_config(_all_config())
    return jsonify(_get_qbittorrent_manager().configuration())


@app.route('/api/qbittorrent/status')
def qbittorrent_status():
    try:
        return jsonify({
            **_get_qbittorrent_manager().status(),
            'import_monitor': _qbittorrent_import_monitor.snapshot(),
        })
    except QBittorrentError as error:
        return jsonify({'error': str(error)}), 502


@app.route('/api/qbittorrent/update', methods=['POST'])
def qbittorrent_update():
    if _qbt_mode != 'embedded':
        return jsonify({'error': 'Switch torrent handling to embedded qBittorrent before updating it'}), 409
    try:
        return jsonify(_get_qbittorrent_manager().update_latest())
    except QBittorrentError as error:
        return jsonify({'error': str(error)}), 502


def _qbittorrent_submission_metadata(data):
    return {
        'title': str(data.get('title', '') or '').strip(),
        'year': str(data.get('year', '') or '').strip(),
        'tmdb_id': str(data.get('tmdb_id', '') or '').strip(),
        'imdb_id': str(data.get('imdb_id', '') or '').strip(),
        'upgrade': bool(data.get('upgrade')),
        'identity_handoff': {'state': 'pending'},
        'release_title': str(data.get('release_title', data.get('title', '')) or '').strip(),
        'indexer': str(data.get('indexer', '') or '').strip(),
        'expected_size': max(0, NumberSafe(data.get('expected_size'))),
        'expected_info_hash': normalize_torrent_info_hash(
            data.get('expected_info_hash') or data.get('info_hash') or data.get('infoHash')
        ),
    }


class _ProwlarrNoRedirect(urllib.request.HTTPRedirectHandler):
    """Expose Prowlarr's magnet redirects instead of losing them to urllib."""

    def redirect_request(self, request, fp, code, msg, headers, newurl):
        return None


def _resolve_prowlarr_download(download_url, default_filename='prowlarr-result.torrent'):
    """Resolve a configured Prowlarr download into one verified transport.

    The Prowlarr endpoint is the only HTTP URL CP may fetch. A magnet redirect
    is data, not another HTTP hop: preserve its tracker list and let the caller
    verify its infohash before qBittorrent receives it.
    """
    candidate = urllib.parse.urljoin(f"{_prowlarr_url}/", str(download_url or '').strip())
    if not is_allowed_prowlarr_url(candidate, _prowlarr_url):
        raise ValueError('Torrent URL is not from the configured Prowlarr server')
    req = urllib.request.Request(candidate, headers={
        'X-Api-Key': _prowlarr_key,
        'Accept': 'application/x-bittorrent, application/octet-stream',
    })
    try:
        with urllib.request.build_opener(_ProwlarrNoRedirect()).open(req, timeout=30) as response:
            torrent_bytes = response.read(10 * 1024 * 1024 + 1)
            if len(torrent_bytes) > 10 * 1024 * 1024:
                raise ValueError('Torrent file is larger than 10 MB')
            content_disposition = response.headers.get('Content-Disposition', '')
    except urllib.error.HTTPError as error:
        redirect_magnet = _magnet_from_http_redirect(error)
        if redirect_magnet:
            return {'kind': 'magnet', 'magnet': redirect_magnet}
        raise
    filename_match = re.search(r'filename="?([^";]+)', content_disposition, flags=re.I)
    filename = filename_match.group(1) if filename_match else default_filename
    if not filename.lower().endswith('.torrent'):
        filename += '.torrent'
    return {'kind': 'torrent', 'content': torrent_bytes, 'filename': os.path.basename(filename)}


def _resolve_tv_candidate(candidate):
    from services.qbittorrent import torrent_content_hash, TorrentValidationError
    transport = _resolve_prowlarr_download(candidate['download_url'])
    identity = magnet_hash(transport['magnet']) if transport['kind'] == 'magnet' else torrent_content_hash(transport['content'])
    if not identity:
        raise TorrentValidationError('Resolved torrent has no usable identity')
    return {'info_hash': identity, 'transport_verified': True}


def _submit_qbittorrent_candidate(manager, candidate, metadata):
    candidate = candidate or {}
    magnet = str(candidate.get('magnet_url', '') or '').strip()
    download_url = str(candidate.get('download_url', '') or '').strip()
    expected_info_hash = (
        normalize_torrent_info_hash(candidate.get('info_hash') or candidate.get('infoHash'))
        or normalize_torrent_info_hash((metadata or {}).get('expected_info_hash'))
        or magnet_hash(magnet)
    )
    metadata = {**(metadata or {}), 'expected_info_hash': expected_info_hash}

    def submit_magnet(transport_magnet):
        transport_hash = magnet_hash(transport_magnet)
        if expected_info_hash and transport_hash != expected_info_hash:
            raise TorrentIdentityMismatch(
                'Blocked magnet because its infohash does not match the selected release'
            )
        return manager.submit_magnet(transport_magnet, metadata)

    if download_url:
        try:
            transport = _resolve_prowlarr_download(download_url)
            if transport['kind'] == 'magnet':
                return submit_magnet(transport['magnet'])
            return manager.submit_torrent(transport['content'], transport['filename'], metadata)
        except TorrentIdentityMismatch:
            if magnet:
                return submit_magnet(magnet)
            raise
        except (urllib.error.HTTPError, urllib.error.URLError):
            if magnet:
                return submit_magnet(magnet)
            raise

    if magnet:
        return submit_magnet(magnet)
    raise ValueError('No usable magnet or torrent URL was provided')


def _download_job_has_stable_identity(data):
    return bool(str((data or {}).get('tmdb_id') or '').strip() or str((data or {}).get('imdb_id') or '').strip())


def _existing_qbittorrent_job_for_magnet(manager, magnet):
    torrent_hash = magnet_hash(magnet)
    if not torrent_hash:
        return None
    jobs = getattr(manager, 'jobs', None)
    if not jobs:
        return None
    get_job = getattr(jobs, 'get', None)
    if callable(get_job):
        return get_job(torrent_hash)
    all_jobs = getattr(jobs, 'all', None)
    return all_jobs().get(torrent_hash) if callable(all_jobs) else None


@app.route('/api/qbittorrent/submit', methods=['POST'])
def qbittorrent_submit():
    if _power_action_coordinator_instance is not None and _power_action_coordinator_instance.submissions_blocked():
        return jsonify({'error': 'CP is draining for a power action and cannot accept another download'}), 409
    if _qbt_mode != 'embedded':
        return jsonify({'error': 'Cinema Paradiso is configured to use the system torrent client'}), 409
    data = request.get_json(silent=True) or {}
    if not _download_job_has_stable_identity(data):
        return jsonify({'error': 'A TMDB or IMDb identity is required before CP can submit a download'}), 400
    if _curated_movie_is_owned(data) and not bool(data.get('upgrade')):
        return jsonify({'error': 'Movie is already in the library. Submit it as an upgrade to continue.'}), 409
    manager = _get_qbittorrent_manager()
    metadata = _qbittorrent_submission_metadata(data)
    magnet = str(data.get('magnet_url', '') or '').strip()
    try:
        job = _submit_qbittorrent_candidate(manager, data, metadata)
        return jsonify(job)
    except urllib.error.HTTPError as error:
        if magnet and getattr(error, 'code', None) == 409:
            existing_job = _existing_qbittorrent_job_for_magnet(manager, magnet)
            if existing_job:
                return jsonify({**existing_job, 'already_exists': True})
        return jsonify({'error': f'Prowlarr torrent download returned HTTP {error.code}'}), 502
    except (QBittorrentError, OSError, ValueError) as error:
        return jsonify({'error': str(error)}), 400


@app.route('/api/qbittorrent/jobs')
def qbittorrent_jobs():
    return jsonify({'jobs': list(_get_qbittorrent_manager().jobs.all().values())})


@app.route('/api/qbittorrent/finalize', methods=['POST'])
def qbittorrent_finalize():
    try:
        manager = _get_qbittorrent_manager()
        results = manager.process_completed()
        _handle_completed_download_cycle(manager, results)
        return jsonify({'results': results})
    except QBittorrentError as error:
        return jsonify({'error': str(error)}), 502


@app.route('/api/power/status')
def power_status():
    return jsonify(_power_status_payload())


def _power_status_payload(status=None):
    payload = dict(status or _power_action_coordinator().snapshot())
    payload['torrent_client'] = {
        'mode': _qbt_mode,
        'can_close': _qbt_mode == 'embedded',
    }
    return payload


@app.route('/api/power/actions', methods=['POST'])
def power_action():
    data = request.get_json(silent=True) or {}
    try:
        action = str(data.get('action') or '').strip().lower()
        close_qbittorrent = bool(data.get('close_qbittorrent'))
        if close_qbittorrent and (action != 'cp' or _qbt_mode != 'embedded'):
            raise PowerActionError('Only CP embedded qBittorrent can be closed when turning off CP')
        status = _power_action_coordinator().request(
            action,
            after_download=bool(data.get('after_download')),
            close_qbittorrent=close_qbittorrent,
        )
        return jsonify(_power_status_payload(status))
    except PowerActionError as error:
        return jsonify({'error': str(error)}), 409


@app.route('/api/power/cancel', methods=['POST'])
def power_cancel():
    try:
        return jsonify(_power_status_payload(_power_action_coordinator().cancel()))
    except PowerActionError as error:
        return jsonify({'error': str(error)}), 409


@app.route('/api/power/resume', methods=['POST'])
def power_resume():
    try:
        return jsonify(_power_status_payload(_power_action_coordinator().resume()))
    except PowerActionError as error:
        return jsonify({'error': str(error)}), 409


@app.route('/api/prowlarr/search')
def prowlarr_search():
    if not _prowlarr_url or not _prowlarr_key:
        return jsonify({'error': 'Prowlarr not configured — click ⚙ Prowlarr in the header to enter your URL and API key.'}), 400
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify({'error': 'No query provided'}), 400
    try:
        # Fetch all enabled indexer IDs so every indexer is queried, not just the default subset
        indexer_ids = []
        try:
            indexer_ids = _enabled_prowlarr_indexer_ids()
        except Exception:
            pass  # fall back to Prowlarr default if indexer fetch fails

        results = _prowlarr_search(
            indexer_ids=indexer_ids,
            query=query,
            limit=1000,
            categories='',
            timeout=30,
        )
        # Detect resolution from torrent title and format results (all resolutions)
        filtered = []
        for r in results:
            title = r.get('title', '')
            tl = title.lower()
            res = 'Unknown'
            res_rank = 0
            if '2160p' in tl or '4k' in tl or 'uhd' in tl:
                res, res_rank = '4K', 4
            elif '1080p' in tl or re.search(r'[\.\-_ \[\(]1080[\.\-_ \]\)\[]', tl):
                res, res_rank = '1080p', 3
            elif '720p' in tl or re.search(r'[\.\-_ \[\(]720[\.\-_ \]\)\[]', tl):
                res, res_rank = '720p', 2
            elif '480p' in tl or re.search(r'[\.\-_ \[\(]480[\.\-_ \]\)\[]', tl):
                res, res_rank = '480p', 1
            size = r.get('size', 0)
            links = _prowlarr_result_links(r)
            filtered.append({
                'title': title,
                'indexer': r.get('indexer', ''),
                'size_human': format_size(size) if size else '?',
                'size': size,
                'seeders': r.get('seeders', 0),
                'resolution': res,
                'download_url': links['download_url'],
                'magnet_url': links['magnet_url'],
                'info_hash': links['info_hash'],
                'info_url': r.get('infoUrl', ''),
            })
        # Sort: resolution desc, then seeders desc
        filtered.sort(key=lambda x: (x['size'], x['seeders']), reverse=True)
        return jsonify({'results': filtered})
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'Prowlarr returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/delete', methods=['POST'])
def delete_file():
    data = request.get_json(silent=True)
    if not data or ('path' not in data and 'paths' not in data):
        return jsonify({'error': 'No path provided'}), 400

    use_trash = data.get('trash', True)  # default: Recycle Bin
    try:
        if 'paths' in data:
            paths = data.get('paths')
            if not isinstance(paths, list) or not paths or len(paths) > 200:
                return jsonify({'error': 'Paths must be a list containing 1-200 files'}), 400
            abs_paths = [os.path.abspath(str(path)) for path in paths if str(path).strip()]
            if len(abs_paths) != len(paths):
                return jsonify({'error': 'Every deletion path must be non-empty'}), 400
            if data.get('preview'):
                plan = _plan_library_file_deletions(abs_paths)
                plan['audio_language_losses'] = _duplicate_audio_language_losses(abs_paths)
                return jsonify(plan)
            confirmation_error = _require_audio_language_loss_confirmation(
                abs_paths,
                data.get('confirmed_audio_language_losses', []),
            )
            if confirmation_error:
                return jsonify(confirmation_error), 409
            folder_targets = data.get('folder_targets', [])
            if not isinstance(folder_targets, list) or len(folder_targets) > 200:
                return jsonify({'error': 'Folder targets must be a list containing at most 200 folders'}), 400
            abs_folder_targets = [os.path.abspath(str(path)) for path in folder_targets if str(path).strip()]
            if len(abs_folder_targets) != len(folder_targets):
                return jsonify({'error': 'Every folder target must be non-empty'}), 400
            return jsonify(_delete_library_files(
                abs_paths,
                use_trash=use_trash,
                allowed_folder_targets=abs_folder_targets,
            ))

        path = data['path']
        abs_path = os.path.abspath(path)
        confirmation_error = _require_audio_language_loss_confirmation(
            [abs_path],
            data.get('confirmed_audio_language_losses', []),
        )
        if confirmation_error:
            return jsonify(confirmation_error), 409
        return jsonify(_delete_library_file(abs_path, use_trash=use_trash))
    except LibraryMutationError as error:
        return jsonify({'error': str(error)}), 403
    except FileNotFoundError:
        return jsonify({'error': 'File not found'}), 404
    except PermissionError:
        return jsonify({
            'error': 'Access denied. The file may be open in Plex or another program. '
                     'Try pausing Plex Media Server and then delete again.'
        }), 500
    except OSError as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/library/status')
def library_status():
    return jsonify({
        'status': _library_status,
        'catalog_generation': _catalog_repository().generation('media'),
    })


@app.route('/api/library/reconcile', methods=['GET', 'POST'])
def library_reconcile():
    if request.method == 'GET':
        return jsonify(_library_reconcile_status())
    return jsonify(_start_library_reconcile(force=True))


@app.route('/api/library/ingestion/status')
def library_ingestion_status():
    coordinator = _library_ingestion_coordinator()
    cache_key = str(Path(_user_data_dir).resolve())
    repository = _catalog_repository_cache.get(cache_key)
    lease = _catalog_writer_lease_cache.get(cache_key)
    return jsonify({
        'writer': {
            'pid': os.getpid(),
            'lease_acquired': bool(lease and lease.acquired),
        },
        'coordinator': coordinator.status(),
        'observer': (
            _library_observer_instance.status()
            if _library_observer_instance is not None
            else {'implementation': 'watchdog-native', 'version': '6.0.0', 'started': False, 'alive': False, 'roots': []}
        ),
        'catalog_generation': repository.generation('media') if repository else 0,
        'events': _catalog_event_broker.status(),
    })


@app.route('/api/catalog/events')
def catalog_events():
    last_event_id = request.headers.get('Last-Event-ID', '')
    current_generation = _catalog_repository().generation('media')
    response = Response(
        _catalog_event_broker.stream(last_event_id, current_generation),
        content_type='text/event-stream; charset=utf-8',
    )
    response.headers['Cache-Control'] = 'no-cache, no-transform'
    response.headers['Connection'] = 'keep-alive'
    response.headers['X-Accel-Buffering'] = 'no'
    return response


def _catalog_file_record(candidate):
    """Expose the normalized SQL-backed file contract."""
    raw_record = candidate.get('raw_json')
    file_record = dict(raw_record) if isinstance(raw_record, dict) else {}
    for field in (
        'path', 'filename', 'library_root', 'size', 'added_time', 'modified_time',
        'resolution', 'rip_source', 'parsed_title', 'parsed_year', 'identity_status',
        'identity_title', 'identity_year', 'identity_source', 'identity_revision',
        'identity_decision_version', 'identity_evidence_fingerprint', 'tmdb_id',
        'imdb_id', 'plex_guid', 'plex_rating_key', 'display_provider',
        'metadata_status', 'metadata_source', 'metadata_accepted', 'enrichment_status',
        'ingest_status', 'manual_lock', 'manual_locked',
        'video_width', 'video_height', 'video_codec', 'video_profile',
        'video_bit_depth', 'video_bitrate', 'video_frame_rate', 'duration_ms',
        'display_aspect_ratio', 'rotation_degrees', 'audio_codec',
        'audio_channels', 'audio_bitrate', 'filename_quality_claim',
        'quality_class', 'quality_source', 'quality_conflict',
        'quality_nonstandard', 'file_facts_version', 'classifier_version',
        'probe_status', 'probed_at', 'probe_error', 'probe_size',
        'probe_modified_time',
    ):
        if field in candidate:
            file_record[field] = candidate[field]
    return file_record


def _relational_canonical_for_path(path, store=None, include_overrides=True):
    store = store or _metadata_store()
    connection = store.catalog.store.connect()
    try:
        return store.catalog.store.canonical.project_path(
            connection,
            store._key(path),
            include_overrides=include_overrides,
        )
    finally:
        connection.close()


def _catalog_library_item(candidate, store, metadata_snapshot):
    file_record = _catalog_file_record(candidate)
    path = candidate.get('path', '')
    plex_data = candidate.get('plex_json') or {}
    tmdb_data = candidate.get('tmdb_json') or {}
    canonical = dict(candidate.get('relational_canonical') or {})
    if not canonical:
        canonical = _build_canonical_metadata(
            file_record,
            plex_data=plex_data,
            tmdb_data=tmdb_data,
            manual_match=candidate.get('manual_json') or {},
            display_provider=file_record.get('display_provider', ''),
            file_record=file_record,
        )
        identity = _poster_identity_for_movie(file_record, canonical, plex_data)
        canonical = _apply_metadata_override(canonical, identity, store=store, snapshot=metadata_snapshot)
        canonical = _apply_poster_override(canonical, identity, store=store, snapshot=metadata_snapshot)
    parsed_title = file_record.get('parsed_title', '')
    parsed_year = str(file_record.get('parsed_year', '') or '')
    fallback_title = str(parsed_title or Path(path).stem).title()
    display_title = fallback_title + (f' ({parsed_year})' if parsed_year else '')
    return {
        'title': display_title,
        'filename': file_record.get('filename') or os.path.basename(path),
        'path': path,
        'library_root': file_record.get('library_root', ''),
        'resolution': candidate.get('quality_class') or candidate.get('resolution') or 'Unknown',
        'resolution_rank': get_resolution_rank_str(candidate.get('resolution')),
        'rip_source': candidate.get('rip_source') or 'Unknown',
        'rip_rank': get_rip_rank(candidate.get('rip_source')),
        'size': int(candidate.get('size') or 0),
        'size_human': format_size(candidate.get('size') or 0),
        'added_time': candidate.get('added_time') or 0,
        'modified_time': candidate.get('modified_time') or 0,
        'plex_title': plex_data.get('plex_title', '') or canonical.get('plex_title', ''),
        'plex_year': str(plex_data.get('plex_year', '') or canonical.get('plex_year', '') or ''),
        'plex_genres': plex_data.get('plex_genres', []) or canonical.get('plex_genres', []),
        'plex_summary': plex_data.get('plex_summary', '') or canonical.get('plex_summary', ''),
        'plex_rating': plex_data.get('plex_rating', '') or canonical.get('plex_rating', ''),
        'plex_language': plex_data.get('plex_language', '') or canonical.get('plex_language', ''),
        'plex_country_flag': plex_data.get('plex_country_flag', '') or canonical.get('plex_country_flag', ''),
        'plex_country': plex_data.get('plex_country', '') or canonical.get('plex_country', ''),
        'plex_directors': plex_data.get('plex_directors', []) or canonical.get('plex_directors', []),
        'plex_cast': plex_data.get('plex_cast', []) or canonical.get('plex_cast', []),
        'tmdb_id': canonical.get('tmdb_id') or plex_data.get('tmdb_id', ''),
        'imdb_id': canonical.get('imdb_id') or plex_data.get('imdb_id', ''),
        'plex_guid': canonical.get('plex_guid') or plex_data.get('plex_guid', ''),
        'plex_poster': plex_data.get('plex_poster', '') or canonical.get('plex_poster', ''),
        'plex_matched': bool(plex_data) or bool(canonical.get('plex_title')) or canonical.get('detail_provider') == 'plex_snapshot',
        'canonical_metadata': canonical,
        'metadata_status': canonical.get('status', 'unmatched'),
        'metadata_source': canonical.get('source', ''),
        'metadata_accepted': bool(canonical.get('accepted')),
        'video_width': int(candidate.get('video_width') or 0),
        'video_height': int(candidate.get('video_height') or 0),
        'video_codec': candidate.get('video_codec', ''),
        'video_profile': candidate.get('video_profile', ''),
        'video_bit_depth': int(candidate.get('video_bit_depth') or 0),
        'video_bitrate': int(candidate.get('video_bitrate') or 0),
        'video_frame_rate': float(candidate.get('video_frame_rate') or 0),
        'duration_ms': int(candidate.get('duration_ms') or 0),
        'display_aspect_ratio': float(candidate.get('display_aspect_ratio') or 0),
        'rotation_degrees': float(candidate.get('rotation_degrees') or 0),
        'audio_codec': candidate.get('audio_codec', ''),
        'audio_channels': float(candidate.get('audio_channels') or 0),
        'audio_bitrate': int(candidate.get('audio_bitrate') or 0),
        'filename_quality_claim': candidate.get('filename_quality_claim', ''),
        'quality_class': candidate.get('quality_class') or candidate.get('resolution') or 'Unknown',
        'quality_source': candidate.get('quality_source', ''),
        'quality_conflict': bool(candidate.get('quality_conflict')),
        'quality_nonstandard': bool(candidate.get('quality_nonstandard')),
        'file_facts_version': int(candidate.get('file_facts_version') or 0),
        'classifier_version': int(candidate.get('classifier_version') or 0),
        'probe_status': candidate.get('probe_status', 'unprobed'),
        'probed_at': float(candidate.get('probed_at') or 0),
        'probe_error': candidate.get('probe_error', ''),
        'probe_size': int(candidate.get('probe_size') or 0),
        'probe_modified_time': float(candidate.get('probe_modified_time') or 0),
        'quality_display': quality_display(candidate),
    }


@app.route('/api/library/details')
def library_details():
    path = str(request.args.get('path') or '').strip()
    if not path:
        return jsonify({'error': 'Library path is required'}), 400
    store = _metadata_store()
    candidate = store.catalog.owned_movie(path=path)
    if not candidate:
        return jsonify({'error': 'Library item was not found'}), 404
    return jsonify({
        'item': _catalog_library_item(candidate, store, None),
        'catalog_generation': store.catalog.generation('media'),
    })


def _catalog_maintenance_projection(repository, read_context, field):
    generation = read_context['generation']
    with _maintenance_cache_lock:
        entry = _maintenance_audit_cache.get(repository, {})
        if entry.get('generation') == generation and field in entry:
            return entry[field]

    connection = read_context['connection']
    candidates = repository.store.maintenance_candidates(connection=connection)

    def load_fingerprints(rows):
        _attach_maintenance_fingerprints(repository, rows, connection)

    result = {'generation': generation}
    if field == 'audit':
        load_fingerprints(candidates)
        audit = build_maintenance_audit(candidates, generation=generation)
        result['audit'] = audit
        paths = (item['path'] for item in audit['upgrades']['items'])
    else:
        paths = maintenance_upgrade_paths(candidates, load_fingerprints)
    result['paths'] = frozenset(_norm(path) for path in paths)

    # A slow reader still gets its own snapshot. Only publish into that
    # repository's cache while the generation it read is current.
    with _maintenance_cache_lock:
        if repository.generation('media') == generation:
            entry = _maintenance_audit_cache.get(repository, {})
            if entry.get('generation') == generation:
                result = {**entry, **result}
            _maintenance_audit_cache[repository] = result
    return result[field]


def _maintenance_audit_from_catalog():
    repository = _catalog_repository()
    with repository.library_read_context() as context:
        return _catalog_maintenance_projection(repository, context, 'audit')


def _catalog_identity_candidates(repository=None):
    repository = repository or _catalog_repository()
    fingerprints = _metadata_store().get_identity_audit_fingerprints()
    candidates = repository.store.audit_library_candidates()
    for candidate in candidates:
        path = str(candidate.get('path') or (candidate.get('raw_json') or {}).get('path') or '')
        candidate['audit_fingerprint_json'] = dict(fingerprints.get(_norm(path), {}) or {})
    return candidates


def _attach_maintenance_fingerprints(repository, candidates, connection):
    fingerprints = repository.get_records('app_metadata/identity_audit_fingerprints.json', [_norm(item.get('path') or '') for item in candidates], connection=connection)
    for candidate in candidates:
        path = str(candidate.get('path') or '')
        candidate['audit_fingerprint_json'] = dict(
            fingerprints.get(_norm(path), {}) or {}
        )


def _identity_verification_audit_from_catalog():
    """Verify persisted identities from SQLite without writes or provider calls."""
    repository = _catalog_repository()
    generation = repository.generation('media')
    revision = (str(repository.database_path), generation)
    if (
        _identity_verification_audit_cache.get('revision') == revision
        and _identity_verification_audit_cache.get('audit') is not None
    ):
        return _identity_verification_audit_cache['audit']
    audit = build_identity_verification_audit(
        _catalog_identity_candidates(repository),
        generation=generation,
    )
    _identity_verification_audit_cache['revision'] = revision
    _identity_verification_audit_cache['audit'] = audit
    return audit


def _enrich_unverified_identity_aliases(limit=25):
    if not _tmdb_key:
        raise ValueError('TMDB is not configured')
    repository = _catalog_repository()
    candidates = _catalog_identity_candidates(repository)
    report = build_identity_verification_audit(
        candidates,
        generation=repository.generation('media'),
        sample_limit=len(candidates),
    )
    tmdb_ids = list(dict.fromkeys(
        str(item.get('tmdb_id', '') or '')
        for item in report.get('samples', {}).get('unverified', {}).get('items', [])
        if item.get('enrichment_needed') and item.get('tmdb_id')
    ))[:max(1, min(int(limit or 25), 50))]
    if not tmdb_ids:
        return {
            'requested': 0,
            'updated': 0,
            'failed': 0,
            'errors': [],
        }

    fetched = {}
    errors = []

    def fetch(tmdb_id):
        return tmdb_id, _fetch_tmdb_alternative_titles(tmdb_id)

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(tmdb_ids))) as executor:
        futures = {executor.submit(fetch, tmdb_id): tmdb_id for tmdb_id in tmdb_ids}
        for future in concurrent.futures.as_completed(futures):
            tmdb_id = futures[future]
            try:
                _, aliases = future.result()
                fetched[tmdb_id] = aliases
            except Exception as error:
                errors.append({'tmdb_id': tmdb_id, 'error': str(error)})

    checked_at = time.time()
    store = _metadata_store()
    for tmdb_id, aliases in fetched.items():
        current = store.get_tmdb_metadata(tmdb_id) or {'tmdb_id': tmdb_id}
        store.save_tmdb_metadata({
            **current,
            'tmdb_id': tmdb_id,
            'alternative_titles': aliases,
            'alternative_titles_checked_at': checked_at,
        })
        _smart_match_tmdb_alias_cache[tmdb_id] = list(aliases)
    return {
        'requested': len(tmdb_ids),
        'updated': len(fetched),
        'failed': len(errors),
        'errors': errors,
    }


def _library_people_item(item):
    canonical = item.get('canonical_metadata') or {}
    return {
        'path': item.get('path', ''),
        'canonical_metadata': {
            'accepted': bool(canonical.get('accepted')),
            'title': canonical.get('title', ''),
            'year': str(canonical.get('year', '') or ''),
            'cast': _trim_people_for_card(canonical.get('cast')),
            'directors': _trim_people_for_card(canonical.get('directors'), limit=4),
            'writers': _trim_people_for_card(canonical.get('writers'), limit=None),
        },
        'plex_cast': _trim_people_for_card(item.get('plex_cast')),
        'plex_directors': _trim_people_for_card(item.get('plex_directors'), limit=4),
    }


def _maintenance_upgrade_path_keys(*, repository=None, read_context=None):
    repository = repository or _catalog_repository()
    if read_context is not None:
        return _catalog_maintenance_projection(repository, read_context, 'paths')
    with repository.library_read_context() as context:
        return _catalog_maintenance_projection(repository, context, 'paths')


def _library_query_filters(values=None):
    values = values or request.args

    def value(name, default=''):
        candidate = values.get(name, default)
        return str(candidate if candidate is not None else default).strip()

    collection_paths = values.get('collection_paths', [])
    if isinstance(collection_paths, str):
        try:
            collection_paths = _json.loads(collection_paths) if collection_paths else []
        except ValueError:
            collection_paths = []
    if not isinstance(collection_paths, list):
        collection_paths = []
    return {
        'query': value('q', value('query')),
        'resolution': value('resolution', 'all'),
        'source': value('source', 'all'),
        'genre': value('genre', 'all'),
        'language': value('language', 'all'),
        'country': value('country', 'all'),
        'year_from': value('year_from'),
        'year_to': value('year_to'),
        'min_rating': value('min_rating', 'all'),
        'sort': value('sort', 'added'),
        'role': value('role'),
        'person_id': value('person_id'),
        'person_name': value('person_name'),
        'keyword_id': value('keyword_id'),
        'keyword_name': value('keyword_name'),
        'keyword_query': value('keyword_query'),
        'collection_id': value('collection_id'),
        'collection_path_keys': collection_paths,
        'list_id': value('list_id'),
        'viewing_state': value('viewing_state', 'all'),
    }


def _library_cards_payload(store, result, *, reconcile_result=None, force_scan=False, force_plex=False, query_signature='', upgrade_paths=None):
    upgrade_paths = _maintenance_upgrade_path_keys() if upgrade_paths is None else upgrade_paths
    items = [
        _library_card_item(
            _catalog_library_item(candidate, store, None),
            upgrade_paths=upgrade_paths,
        )
        for candidate in result.pop('candidates')
    ]
    tmdb_ids = []
    for item in items:
        metadata = item.get('canonical_metadata') or {}
        if metadata.get('accepted') and metadata.get('detail_provider') == 'tmdb_snapshot':
            tmdb_ids.append(metadata.get('tmdb_id'))
    _library_tmdb_ratings.offer(store.catalog, tmdb_ids)
    reconcile_result = reconcile_result or {}
    return jsonify({
        **result,
        'items': items,
        'count': result['total'],
        'page_count': len(items),
        'plex_enabled': bool(_plex_token),
        'plex_cached': any(bool(item.get('plex_matched')) for item in items),
        'cached': not (force_scan or force_plex),
        'source': 'catalog',
        'new_files': int(reconcile_result.get('checked', 0) or 0) if force_scan else 0,
        'metadata_matched': int(reconcile_result.get('matched', 0) or 0),
        'metadata_pending': int(reconcile_result.get('pending', 0) or 0),
        'metadata_review': int(reconcile_result.get('review', 0) or 0),
        'catalog_generation': result['catalog_generation'],
        **({'query_signature': query_signature} if query_signature else {}),
    })


def _paged_library_cards(store, *, reconcile_result=None, force_scan=False, force_plex=False):
    filters = _library_query_filters()
    with store.catalog.library_read_context() as context:
        upgrade_paths = _maintenance_upgrade_path_keys(repository=store.catalog, read_context=context)
        filters['upgrade_path_keys'] = list(upgrade_paths)
        page = request.args.get('page', 1, type=int)
        page_size = request.args.get('page_size', 40, type=int)
        result = store.catalog.library_page(filters, page=page, page_size=page_size, read_context=context)
        return _library_cards_payload(
            store,
            result,
            reconcile_result=reconcile_result,
            force_scan=force_scan,
            force_plex=force_plex,
            upgrade_paths=upgrade_paths,
        )


@app.route('/api/library/search/advanced', methods=['POST'])
def advanced_library_search():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({'error': 'Advanced Library request must be a JSON object'}), 400
    unknown = set(body) - {'query', 'page', 'page_size'}
    if unknown:
        return jsonify({'error': f"Unknown request fields: {', '.join(sorted(unknown))}"}), 400
    try:
        normalized = normalize_advanced_search_query(body.get('query'), 'library')
        page = _validated_page_value(body.get('page', 1), 'Page')
        page_size = _validated_page_value(
            body.get('page_size', 40),
            'Page size',
            maximum=ADVANCED_SEARCH_MAX_PAGE_SIZE,
        )
        store = _metadata_store()
        with store.catalog.library_read_context() as context:
            upgrade_paths = _maintenance_upgrade_path_keys(repository=store.catalog, read_context=context)
            result = store.catalog.library_page(
                query=normalized,
                page=page,
                page_size=page_size,
                upgrade_path_keys=upgrade_paths,
                read_context=context,
            )
            return _library_cards_payload(
                store,
                result,
                query_signature=advanced_search_signature(normalized, 'library'),
                upgrade_paths=upgrade_paths,
            )
    except (AdvancedSearchValidationError, TypeError, ValueError) as error:
        return jsonify({'error': str(error)}), 400


@app.route('/api/library/search/identities')
def library_search_identities():
    identity_type = request.args.get('type', '').strip().lower()
    if identity_type != 'person':
        return jsonify({'error': 'Identity type must be person'}), 400
    query = request.args.get('q', '').strip()
    try:
        limit = int(request.args.get('limit', 20))
    except (TypeError, ValueError):
        return jsonify({'error': 'Identity limit must be an integer'}), 400
    if limit < 1 or limit > 20:
        return jsonify({'error': 'Identity limit must be between 1 and 20'}), 400
    return jsonify(_metadata_store().catalog.library_people_identities(query, limit=limit))


@app.route('/api/library')
def library():
    global _library_cache, _library_status
    force_plex = request.args.get('force_plex') == '1'
    force_scan = request.args.get('force_scan') == '1'
    refresh_metadata = request.args.get('refresh_metadata') == '1'
    view = request.args.get('view', '').strip()
    try:
        if view == 'keywords':
            store = _metadata_store()
            result = store.catalog.library_keywords(
                request.args.get('q', ''),
                page=request.args.get('page', 1, type=int),
                page_size=request.args.get('page_size', 50, type=int),
            )
            return jsonify({
                **result,
                'count': len(result['items']),
                'source': 'catalog',
            })
        previous_paths = {
            _norm(item.get('path', ''))
            for item in (_library_cache.get('items') or [])
            if item.get('path')
        }
        reconcile_result = _reconcile_library_files(force_unresolved=True, retry_blocked=True) if force_scan else {}
        if force_plex or refresh_metadata:
            _auto_sync_plex(force=force_plex)
        if not refresh_metadata:
            store = _metadata_store()
            if view == 'cards':
                return _paged_library_cards(
                    store,
                    reconcile_result=reconcile_result,
                    force_scan=force_scan,
                    force_plex=force_plex,
                )
            needs_details = view in {'people', ''}
            items = None if (force_scan or force_plex or needs_details) else _fresh_catalog_library_items(store)
            if items is None:
                catalog = _current_catalog_store(store)
                items = [
                    _catalog_library_item(candidate, store, None)
                    for candidate in catalog.library_projection(include_details=needs_details)
                    if candidate.get('path') and os.path.isfile(candidate['path'])
                ]
                _store_library_cache(
                    items,
                    bool(_plex_token),
                    any(item.get('plex_matched') for item in items),
                    cache_key=(_library_roots_revision(), ('catalog',), _metadata_cache_revision(store)),
                )
                _library_cache['source'] = 'catalog'
            new_files = sum(1 for item in items if _norm(item['path']) not in previous_paths)
            if view in {'movie-list', 'cards'}:
                upgrade_paths = _maintenance_upgrade_path_keys()
                response_items = [_library_card_item(item, upgrade_paths=upgrade_paths) for item in items]
            elif view == 'files':
                response_items = [_movie_list_library_item(item) for item in items]
            elif view == 'people':
                response_items = [_library_people_item(item) for item in items]
            else:
                response_items = items
            return jsonify({
                'items': response_items,
                'count': len(response_items),
                'plex_enabled': bool(_plex_token),
                'plex_cached': any(item.get('plex_matched') for item in items),
                'cached': not (force_scan or force_plex),
                'source': 'catalog',
                'new_files': new_files if (force_scan or force_plex) else 0,
                'metadata_matched': int(reconcile_result.get('matched', 0) or 0),
                'metadata_pending': int(reconcile_result.get('pending', 0) or 0),
                'metadata_review': int(reconcile_result.get('review', 0) or 0),
                'catalog_generation': store.catalog.generation('media'),
            })
        _library_status = 'Scanning directory\u2026'
        total = sum(1 for _ in _iter_video_files())
        _library_status = f'Reading metadata for {total} files\u2026'
        n = 0
        store = _metadata_store()
        metadata_snapshot = store.snapshot()
        for movies_dir, root, file, full_path in _iter_video_files():
            n += 1
            if n % 50 == 0:
                _library_status = f'Reading metadata\u2026 {n}\u00a0/\u00a0{total}'
            file_facts = _video_file_facts(
                movies_dir,
                file,
                full_path,
                include_timestamps=True,
                probe_resolution=False,
            )
            norm_path = _norm(full_path)
            plex_data = dict(_plex_cache.get(norm_path, {}) or _plex_matched_by_fname.get(file.lower(), {}) or {})
            file_record = metadata_snapshot.get('files', {}).get(store._key(full_path), {})
            display_provider = file_record.get('display_provider', '')
            if display_provider == 'plex':
                plex_data = {
                    **plex_data,
                    **dict(metadata_snapshot.get('plex_files', {}).get(store._key(full_path), {}) or {}),
                }
            _tmdb_metadata_for_file(
                file_facts,
                plex_data=plex_data,
                store=store,
                refresh=True,
                snapshot=metadata_snapshot,
            )
        _library_status = ''
        items = [
            _catalog_library_item(candidate, store, None)
            for candidate in _current_catalog_store(store).library_projection(include_details=view == 'people')
            if candidate.get('path') and os.path.isfile(candidate['path'])
        ]
        items.sort(key=lambda item: (-float(item.get('added_time') or 0), item['title']))
        _store_library_cache(items, bool(_plex_token), len(_plex_cache) > 0)
        _library_cache['source'] = 'catalog'
        new_files = sum(1 for item in items if _norm(item['path']) not in previous_paths)
        if view == 'cards':
            return _paged_library_cards(
                store,
                reconcile_result=reconcile_result,
                force_scan=force_scan,
                force_plex=force_plex,
            )
        if view in {'movie-list', 'cards'}:
            upgrade_paths = _maintenance_upgrade_path_keys()
            response_items = [_library_card_item(item, upgrade_paths=upgrade_paths) for item in items]
        elif view == 'files':
            response_items = [_movie_list_library_item(item) for item in items]
        elif view == 'people':
            response_items = [_library_people_item(item) for item in items]
        else:
            response_items = items
        return jsonify({'items': response_items, 'count': len(response_items),
                        'plex_enabled': bool(_plex_token), 'plex_cached': len(_plex_cache) > 0,
                        'cached': False, 'new_files': new_files,
                        'metadata_matched': int(reconcile_result.get('matched', 0) or 0),
                        'metadata_pending': int(reconcile_result.get('pending', 0) or 0),
                        'metadata_review': int(reconcile_result.get('review', 0) or 0),
                        'catalog_generation': store.catalog.generation('media')})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _library_check_v26():
    body = request.get_json(force=True, silent=True) or {}
    queries = body.get('movies', [])
    include_items = bool(body.get('include_items'))
    if not queries:
        return jsonify({'results': [], 'catalog_generation': _catalog_repository().generation('media')})
    store = _metadata_store()
    metadata_snapshot = store.snapshot()
    if any(True for _ in _iter_movie_roots()):
        requested_keys = [key for query in queries for key in _ownership_keys(query)]
        requested_paths = [
            _norm(query.get('path', ''))
            for query in queries if str(query.get('path', '') or '').strip()
        ]
        catalog = _current_catalog_store(store)
        candidates = [
            *catalog.ownership_candidates(requested_keys),
            *catalog.owned_path_candidates(requested_paths),
        ]
        candidates = list({
            candidate.get('path_key') or _norm(candidate.get('path', '')): candidate
            for candidate in candidates
        }.values())
        entries = _catalog_owned_entries(candidates, store, metadata_snapshot)
    else:
        entries = []
    results = []
    upgrade_paths = _maintenance_upgrade_path_keys() if entries else set()
    for q in queries:
        match = _catalog_owned_movie(q, entries=entries)
        if match:
            item = match['item']
            canonical_card = _movie_list_library_item(item, upgrade_paths=upgrade_paths)
            canonical = canonical_card.get('canonical_metadata') or {}
            results.append({
                'title': q.get('title', ''),
                'year': q.get('year', ''),
                'tmdb_id': str(q.get('tmdb_id', '') or match.get('tmdb_id', '') or ''),
                'imdb_id': str(q.get('imdb_id', '') or match.get('imdb_id', '') or ''),
                'plex_guid': str(canonical.get('plex_guid') or match.get('plex_guid', '') or ''),
                'movie_key': str(match.get('movie_key', '') or canonical.get('movie_key') or ''),
                'found': True,
                'path': item['path'],
                'playable': bool(_path_library_root(item['path']) and os.path.isfile(item['path'])),
                'resolution': item.get('resolution', 'Unknown'),
                'size_human': item.get('size_human', ''),
                'maintenance_upgrade_candidate': canonical_card.get('maintenance_upgrade_candidate', False),
                'poster_url': item.get('canonical_metadata', {}).get('poster_url', ''),
                'canonical_card': canonical_card,
                **({'library_item': _movie_list_library_item(item, include_people=True, upgrade_paths=upgrade_paths)} if include_items else {}),
            })
        else:
            results.append({
                'title': q.get('title', ''),
                'year': q.get('year', ''),
                'tmdb_id': str(q.get('tmdb_id', '') or ''),
                'imdb_id': str(q.get('imdb_id', '') or ''),
                'found': False,
                'path': '',
                'playable': False,
                'resolution': '',
                'size_human': '',
            })
    return jsonify({
        'results': results,
        'catalog_generation': store.catalog.generation('media'),
    })


@app.route('/api/library/check', methods=['POST'])
def library_check():
    return _library_check_v26()


@app.route('/api/library/selection', methods=['POST'])
def library_selection():
    body = request.get_json(silent=True) or {}
    repository = _catalog_repository()
    try:
        normalized = normalize_advanced_search_query(body.get('query'), 'library') if 'query' in body else None
        with repository.library_read_context() as context:
            upgrade_paths = _maintenance_upgrade_path_keys(repository=repository, read_context=context)
            if normalized is not None:
                paths = repository.library_selection_paths(query=normalized, upgrade_path_keys=upgrade_paths, read_context=context)
            else:
                filters = _library_query_filters(body.get('filters') or body)
                filters['upgrade_path_keys'] = list(upgrade_paths)
                paths = repository.library_selection_paths(filters, read_context=context)
            return jsonify({
                'paths': paths,
                'count': len(paths),
                **({'query_signature': advanced_search_signature(normalized, 'library')} if normalized is not None else {}),
                'catalog_generation': context['generation'],
            })
    except AdvancedSearchValidationError as error:
        return jsonify({'error': str(error)}), 400


@app.route('/api/library/selection/items', methods=['POST'])
def library_selection_items():
    body = request.get_json(silent=True) or {}
    paths = [str(path or '').strip() for path in body.get('paths', []) if str(path or '').strip()]
    if len(paths) > 10000:
        return jsonify({'error': 'Library selection is too large'}), 400
    store = _metadata_store()
    upgrade_paths = _maintenance_upgrade_path_keys()
    items = [
        _library_card_item(
            _catalog_library_item(candidate, store, None),
            upgrade_paths=upgrade_paths,
        )
        for candidate in store.catalog.library_candidates_for_paths(paths)
    ]
    return jsonify({
        'items': items,
        'count': len(items),
        'catalog_generation': store.catalog.generation('media'),
    })


def _maintenance_page(items, page=1, page_size=50):
    page_size = min(max(int(page_size or 50), 1), 200)
    total = len(items)
    total_pages = max(1, (total + page_size - 1) // page_size)
    page = min(max(int(page or 1), 1), total_pages)
    start = (page - 1) * page_size
    return items[start:start + page_size], {
        'page': page,
        'page_size': page_size,
        'total': total,
        'total_pages': total_pages,
        'page_start': start,
        'page_end': min(start + page_size, total),
    }


def _maintenance_search_text(*values):
    return ' '.join(str(value or '') for value in values).lower()


def _maintenance_workspace_payload(section=None, page=1, page_size=50, query=''):
    audit = _maintenance_audit_from_catalog()
    identity_review = _public_identity_audit_state(_get_identity_audit_coordinator().status())
    actionable = len(identity_review.get('proposals') or [])
    summary = {
        key: value
        for key, value in (audit.get('summary') or {}).items()
        if key not in {
            'verification_gaps',
            'automated_identity_checks',
            'hard_conflicts',
            'metadata_drift',
        }
    }
    summary['actionable_identities'] = actionable
    summary['identity_issues'] = int(summary.get('unmatched_files', 0) or 0) + actionable
    base = {
        **audit,
        'summary': summary,
        'identity': {'items': list((audit.get('identity') or {}).get('items') or [])},
        'identity_review': identity_review,
        'file_facts_backfill': dict(
            _library_reconcile_status().get('file_facts_backfill') or {}
        ),
    }
    if not section:
        return base

    section = str(section).strip().lower()
    if section not in {'storage', 'upgrades', 'identity'}:
        raise ValueError('section must be storage, upgrades, or identity')
    needle = str(query or '').strip().lower()
    output = {
        'source': audit.get('source', 'catalog'),
        'generation': audit.get('generation', 0),
        'generated_at': audit.get('generated_at'),
        'summary': summary,
        'file_facts_backfill': base['file_facts_backfill'],
    }

    if section == 'storage':
        groups = list((audit.get('storage') or {}).get('groups') or [])
        if needle:
            groups = [
                group for group in groups
                if needle in _maintenance_search_text(
                    group.get('title'),
                    *[
                        value
                        for file in (group.get('files') or [])
                        for value in (file.get('filename'), file.get('path'), file.get('accepted_title'))
                    ],
                )
            ]
        visible, pagination = _maintenance_page(groups, page, page_size)
        output['storage'] = {'groups': visible, 'pagination': pagination}
        return output

    if section == 'upgrades':
        items = list((audit.get('upgrades') or {}).get('items') or [])
        resolutions = sorted({str(item.get('resolution') or '') for item in items if item.get('resolution')})
        sources = sorted({str(item.get('rip_source') or '') for item in items if item.get('rip_source')})
        resolution = str(request.args.get('resolution') or 'all')
        source = str(request.args.get('source') or 'all')
        items = [
            item for item in items
            if (not needle or needle in _maintenance_search_text(
                item.get('title'), item.get('year'), item.get('filename'), item.get('path')
            ))
            and (resolution == 'all' or item.get('resolution') == resolution)
            and (source == 'all' or item.get('rip_source') == source)
        ]
        visible, pagination = _maintenance_page(items, page, page_size)
        output['upgrades'] = {
            'items': visible,
            'pagination': pagination,
            'options': {'resolutions': resolutions, 'sources': sources},
        }
        return output

    items = list((audit.get('identity') or {}).get('items') or [])
    if needle:
        items = [
            item for item in items
            if needle in _maintenance_search_text(
                item.get('filename'), item.get('path'), item.get('accepted_title'),
                item.get('suggested_title'), item.get('suggested_year'), item.get('metadata_hint'),
            )
        ]
    visible, pagination = _maintenance_page(items, page, page_size)
    output['identity'] = {'items': visible, 'pagination': pagination}
    output['identity_review'] = identity_review
    return output


@app.route('/api/maintenance/audit')
def maintenance_audit():
    try:
        return jsonify(_maintenance_workspace_payload(
            section=request.args.get('section'),
            page=request.args.get('page', 1, type=int),
            page_size=request.args.get('page_size', 50, type=int),
            query=request.args.get('q', ''),
        ))
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    except Exception as error:
        return jsonify({'error': str(error)}), 500


@app.route('/api/metadata/identity-verification')
def identity_verification_audit():
    try:
        return jsonify(_identity_verification_audit_from_catalog())
    except Exception as error:
        return jsonify({'error': str(error)}), 500


@app.route('/api/metadata/identity-verification/enrich', methods=['POST'])
def identity_verification_enrich():
    try:
        body = request.get_json(silent=True) or {}
        enrichment = _enrich_unverified_identity_aliases(body.get('limit', 25))
        return jsonify({
            'enrichment': enrichment,
            'verification': _identity_verification_audit_from_catalog(),
            'audit': _maintenance_workspace_payload(),
        })
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    except Exception as error:
        return jsonify({'error': str(error)}), 500


@app.route('/api/home/trailers')
def home_trailers():
    try:
        cursor = str(request.args.get('cursor') or '').strip()
        source_filter = str(request.args.get('source') or 'all').strip()
        if len(cursor) > 2000:
            return jsonify({'error': 'YouTube page cursor is too long', 'items': []}), 400
        return jsonify(_youtube_service.get_home_trailers(cursor=cursor, source_filter=source_filter))
    except YouTubePlaylistError as error:
        return jsonify({
            'error': str(error),
            'sources': [{
                'id': source['id'],
                'name': source['name'],
                'source_url': source['source_url'],
            } for source in HOME_TRAILER_SOURCES],
            'items': [],
        }), 502


@app.route('/api/youtube/config', methods=['GET'])
def get_youtube_config():
    return jsonify({
        'configured': bool(_youtube_api_key),
        'key_hint': f'ends in {_youtube_api_key[-4:]}' if len(_youtube_api_key) >= 4 else '',
        'trailer_region': _youtube_trailer_region,
    })


@app.route('/api/youtube/config', methods=['POST'])
def set_youtube_config():
    global _youtube_api_key, _youtube_trailer_region
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({'error': 'No data provided'}), 400
    if data.get('clear') is True:
        _youtube_api_key = ''
    else:
        candidate = str(data.get('key') or '').strip()
        if candidate:
            _youtube_api_key = candidate
    if 'trailer_region' in data:
        candidate_region = str(data.get('trailer_region') or '').strip().upper()
        _youtube_trailer_region = candidate_region if re.fullmatch(r'[A-Z]{2}', candidate_region) else 'EG'
    _youtube_service.set_api_key(_youtube_api_key)
    _youtube_service.set_trailer_region(_youtube_trailer_region)
    _save_config(_all_config())
    return jsonify({
        'success': True,
        'configured': bool(_youtube_api_key),
        'key_hint': f'ends in {_youtube_api_key[-4:]}' if len(_youtube_api_key) >= 4 else '',
        'trailer_region': _youtube_trailer_region,
    })


@app.route('/api/youtube/test', methods=['POST'])
def youtube_test():
    data = request.get_json(silent=True) or {}
    try:
        result = _youtube_service.test_api_key(str(data.get('key') or '').strip())
        return jsonify(result)
    except YouTubePlaylistError as error:
        return jsonify({'error': str(error)}), 502


@app.route('/api/youtube/trailer-search', methods=['POST'])
def youtube_trailer_search():
    data = request.get_json(silent=True) or {}
    try:
        return jsonify(_youtube_service.search_trailers(data.get('title'), data.get('year')))
    except YouTubePlaylistError as error:
        message = str(error)
        status = 400 if 'required' in message.casefold() or 'configure' in message.casefold() else 502
        return jsonify({'error': message, 'candidates': []}), status


@app.route('/api/stats')
def library_stats():
    try:
        force_plex = request.args.get('force_plex') == '1'
        if force_plex:
            _auto_sync_plex(force=True)
        stats_cache_key = _stats_cache_key()
        if not force_plex:
            cached_stats = _fresh_stats_cache(stats_cache_key)
            if cached_stats is not None:
                cached_stats.setdefault('catalog_generation', _catalog_repository().generation('media'))
                cached_stats['cached'] = True
                return jsonify(cached_stats)

        all_files = []
        title_set = set()
        by_resolution = {}
        by_source = {}
        by_decade = {}
        RES_RANK = {'4K': 4, '1080p': 3, '720p': 2, '480p': 1, 'Unknown': 0}

        file_rows = []
        for candidate in _current_catalog_store(_metadata_store()).file_inventory():
            full_path = candidate.get('path', '')
            if not full_path or not os.path.isfile(full_path):
                continue
            file = candidate.get('filename') or os.path.basename(full_path)
            parsed_title = candidate.get('parsed_title', '')
            parsed_year = str(candidate.get('parsed_year', '') or '')
            size = int(candidate.get('size') or 0)
            file_rows.append({
                'title': parsed_title.title() + (f' ({parsed_year})' if parsed_year else ''),
                'filename': file,
                'path': full_path,
                'library_root': candidate.get('library_root', ''),
                'size': size,
                'size_human': format_size(size),
                'resolution': candidate.get('resolution') or 'Unknown',
                'rip_source': candidate.get('rip_source') or 'Unknown',
                'year': parsed_year,
                'tmdb_id': candidate.get('tmdb_id', ''),
                'imdb_id': candidate.get('imdb_id', ''),
                'title_identity': candidate.get('identity_title', ''),
                'year_identity': candidate.get('identity_year', ''),
                'plex_title': candidate.get('plex_title', ''),
                'plex_year': candidate.get('plex_year', ''),
                'metadata_status': candidate.get('metadata_status', ''),
                'metadata_accepted': bool(candidate.get('metadata_accepted')),
            })

        for file_info in file_rows:
            size = file_info['size']
            res = file_info['resolution']
            rip = file_info['rip_source']
            parsed_title, parsed_year = parse_movie_title(file_info['filename'])
            if parsed_title:
                title_set.add((parsed_title, parsed_year))
            all_files.append(file_info)
            br = by_resolution.setdefault(res, {'count': 0, 'size': 0})
            br['count'] += 1
            br['size'] += size
            bs = by_source.setdefault(rip, {'count': 0, 'size': 0})
            bs['count'] += 1
            bs['size'] += size
            if parsed_year:
                try:
                    decade = f"{(int(parsed_year) // 10) * 10}s"
                except ValueError:
                    decade = 'Unknown'
            else:
                decade = 'Unknown'
            by_decade[decade] = by_decade.get(decade, 0) + 1

        maintenance_summary = dict(
            (_maintenance_audit_from_catalog().get('summary') or {})
        )

        total_size = sum(f['size'] for f in all_files)
        avg_size = total_size // len(all_files) if all_files else 0

        # Format sizes
        for k in by_resolution:
            by_resolution[k]['size_human'] = format_size(by_resolution[k]['size'])
        for k in by_source:
            by_source[k]['size_human'] = format_size(by_source[k]['size'])

        top_largest = sorted(all_files, key=lambda x: x['size'], reverse=True)[:10]

        plex_matched = None
        plex_unmatched = None
        if _plex_cache or _plex_matched_by_fname:
            plex_matched = sum(
                1
                for f in all_files
                if _norm(f['path']) in _plex_cache
                or os.path.basename(f['path']).lower() in _plex_matched_by_fname
            )
            plex_unmatched = len(all_files) - plex_matched

        unmatched_count = sum(
            1 for item in file_rows
            if item.get('metadata_status') != 'pending' and not item.get('metadata_accepted')
        )
        audit_state = _get_identity_audit_coordinator().status()
        audit_proposals = list(audit_state.get('proposals') or [])
        identity_review_recommended = sum(
            1 for proposal in audit_proposals
            if proposal.get('classification') == 'recommended'
        )

        payload = {
            'catalog_generation': _catalog_repository().generation('media'),
            'total_files': len(all_files),
            'unique_titles': len(title_set),
            'total_size': total_size,
            'total_size_human': format_size(total_size),
            'avg_size': avg_size,
            'avg_size_human': format_size(avg_size),
            'duplicate_groups': maintenance_summary['duplicate_groups'],
            'extra_copies': maintenance_summary['extra_copies'],
            'wasted_bytes': maintenance_summary['reclaimable_bytes'],
            'wasted_human': format_size(maintenance_summary['reclaimable_bytes']),
            'low_quality_count': maintenance_summary['upgrade_candidates'],
            'by_resolution': by_resolution,
            'by_source': by_source,
            'by_decade': by_decade,
            'top_largest': top_largest,
            'plex_matched': plex_matched,
            'plex_unmatched': plex_unmatched,
            'plex_enabled': bool(_plex_token),
            'unmatched_count': unmatched_count,
            'identity_review_count': len(audit_proposals),
            'identity_review_recommended': identity_review_recommended,
            'identity_review_last_checked_at': audit_state.get('last_checked_at', 0),
            'identity_review_status': audit_state.get('status', 'idle'),
            'identity_automatically_verified': int(audit_state.get('automatically_verified', 0) or 0),
            'cached': False,
        }
        _store_stats_cache(payload, stats_cache_key)
        return jsonify(payload)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── Fix Unmatched ──────────────────────────────────────────────────────────────

def _plex_rescan():
    """Trigger a Plex library refresh for all movie sections. Silent on errors."""
    if not _plex_url or not _plex_token or not _plex_section_ids:
        return
    for sid in _plex_section_ids:
        try:
            url = f"{_plex_url}/library/sections/{sid}/refresh?X-Plex-Token={_plex_token}"
            req = urllib.request.Request(url)
            with urllib.request.urlopen(req, timeout=5):
                pass
        except Exception:
            pass


@app.route('/api/rename-file', methods=['POST'])
def rename_file():
    data = request.get_json(silent=True)
    if not data or 'path' not in data:
        return jsonify({'error': 'No path provided'}), 400
    old_path  = data['path']
    new_title = data.get('title', '').strip()
    new_year  = data.get('year', '').strip()
    if not new_title:
        return jsonify({'error': 'Title is required'}), 400

    abs_old = os.path.abspath(old_path)
    abs_dir = _path_library_root(abs_old)
    if not abs_dir:
        return jsonify({'error': 'Path is outside the allowed movies directory'}), 403
    if not os.path.isfile(abs_old):
        return jsonify({'error': 'File not found'}), 404

    ext = os.path.splitext(abs_old)[1]
    orig_basename = os.path.basename(abs_old)
    store = _metadata_store()
    current_record = (
        store.snapshot().get('files', {}).get(store._key(abs_old), {})
    )
    orig_res = (
        current_record.get('quality_class')
        or current_record.get('resolution')
        or filename_quality_claim(orig_basename)
    )
    orig_rip = get_rip_source(orig_basename)
    quality_tag = ' '.join(t for t in [orig_res, orig_rip] if t and t != 'Unknown')
    new_filename = new_title + (f' ({new_year})' if new_year else '')
    if quality_tag:
        new_filename += f' [{quality_tag}]'
    new_filename += ext
    # Strip characters not allowed in Windows filenames
    new_filename = re.sub(r'[<>:"/\\|?*]', '', new_filename).strip()
    new_path = os.path.join(os.path.dirname(abs_old), new_filename)

    if os.path.exists(new_path) and os.path.normpath(new_path) != os.path.normpath(abs_old):
        return jsonify({'error': f'A file named "{new_filename}" already exists in that folder'}), 409

    try:
        os.rename(abs_old, new_path)
        _migrate_library_path(abs_old, new_path)
        # Ask Plex to rescan so it picks up the renamed file
        _plex_rescan()
        return jsonify({'success': True, 'new_path': new_path, 'new_filename': new_filename})
    except OSError as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/plex/force-scan', methods=['POST'])
def plex_force_scan():
    global _plex_cache_time
    if not _plex_url or not _plex_token:
        return jsonify({'error': 'Plex not configured'}), 400
    try:
        _plex_rescan()
        _plex_cache_time = 0.0
        return jsonify({'success': True})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/fix-path', methods=['POST'])
def fix_path():
    """Move a file (or its containing folder) one directory level up so Plex can find it.
    When the parent folder contains only this one video file, the whole folder is moved
    so Plex retains the folder-name metadata hint (e.g. 'Batman (2010)') after the move.
    Only allowed on files that are NOT already in Plex's matched cache."""
    data = request.get_json(silent=True)
    if not data or 'path' not in data:
        return jsonify({'error': 'No path provided'}), 400

    abs_path = os.path.abspath(data['path'])
    abs_dir  = _path_library_root(abs_path)
    if not abs_dir:
        return jsonify({'error': 'Path is outside the allowed movies directory'}), 403
    if not os.path.isfile(abs_path):
        return jsonify({'error': 'File not found'}), 404

    # Safety: refuse to move files Plex already matched (full-path check + filename fallback)
    norm = _norm(abs_path)
    fname_lower = os.path.basename(abs_path).lower()
    if norm in _plex_cache or fname_lower in _plex_matched_by_fname:
        return jsonify({'error': 'This file is already matched in Plex — not moving it'}), 409

    parent      = os.path.dirname(abs_path)
    grandparent = os.path.dirname(parent)

    try:
        relative_parts = Path(os.path.relpath(abs_path, abs_dir)).parts
    except ValueError:
        return jsonify({'error': 'Cannot move file - path is outside library'}), 400
    if len(relative_parts) <= 2:
        return jsonify({'error': 'File is already at the correct depth - no move needed'}), 409

    # Grandparent must still be inside (or equal to) the movies root
    if not (os.path.normpath(grandparent) == os.path.normpath(abs_dir) or
            os.path.normpath(grandparent).startswith(os.path.normpath(abs_dir) + os.sep)):
        return jsonify({'error': 'Cannot move file — destination would be outside library'}), 400

    # Decide: move entire folder or just the file?
    # Count video files in parent to decide.
    _JUNK = {'desktop.ini', 'thumbs.db', '.ds_store', 'folder.jpg', 'folder.png'}
    try:
        sibling_videos = [
            f for f in os.listdir(parent)
            if os.path.splitext(f)[1].lower() in VIDEO_EXTENSIONS
        ]
    except OSError:
        sibling_videos = [os.path.basename(abs_path)]

    try:
        parent_name = os.path.basename(parent)
        # Use whole-folder move only when:
        #   1. There is exactly one video in the folder (folder acts as a Plex hint), AND
        #   2. The folder name contains a year — i.e. it looks like a movie title.
        # Generic names like "Downloads", "1080p", "Featurettes" would be useless as a hint.
        use_folder_move = (len(sibling_videos) == 1 and
                           bool(_MOVIE_FOLDER_RE.search(parent_name)))

        if use_folder_move:
            # ── Whole-folder move ────────────────────────────────────────────
            # Move the folder one level up so Plex can discover it using the
            # folder name (e.g. "Batman (2010)") as a metadata hint.
            great_grandparent = os.path.dirname(grandparent)
            dest_folder = os.path.join(great_grandparent, parent_name)
            if not is_path_within(dest_folder, abs_dir):
                return jsonify({'error': 'Cannot move file - destination would be outside library'}), 400
            if os.path.normpath(dest_folder) == os.path.normpath(parent):
                return jsonify({'error': 'File is already at the correct depth — no move needed'}), 409
            if os.path.exists(dest_folder):
                return jsonify({'error': f'A folder named "{parent_name}" already exists in the destination'}), 409
            os.rename(parent, dest_folder)
            new_path = os.path.join(dest_folder, os.path.basename(abs_path))
            _plex_cache.pop(norm, None)
            _plex_unmatched.pop(norm, None)
        else:
            # ── File-only move (multiple videos, or generic folder name) ──────
            new_path = os.path.join(grandparent, os.path.basename(abs_path))
            if not is_path_within(new_path, abs_dir):
                return jsonify({'error': 'Cannot move file - destination would be outside library'}), 400
            if os.path.normpath(new_path) == os.path.normpath(abs_path):
                return jsonify({'error': 'File is already at the correct depth — no move needed'}), 409
            if os.path.exists(new_path):
                return jsonify({'error': f'A file named "{os.path.basename(abs_path)}" already exists in the destination folder'}), 409
            os.rename(abs_path, new_path)
            # Try to clean up junk files and remove folder if now empty
            try:
                for f in os.listdir(parent):
                    if f.lower() in _JUNK:
                        try:
                            os.remove(os.path.join(parent, f))
                        except OSError:
                            pass
            except OSError:
                pass
            try:
                os.rmdir(parent)
            except OSError:
                pass
            _plex_cache.pop(norm, None)
            _plex_unmatched.pop(norm, None)

        _migrate_library_path(abs_path, new_path)
        # Ask Plex to rescan so it picks up the new location
        _plex_rescan()
        return jsonify({'success': True, 'new_path': new_path})
    except OSError as e:
        return jsonify({'error': str(e)}), 500


def _plex_metadata_for_path(path):
    abs_path = os.path.abspath(str(path or ''))
    filename = os.path.basename(abs_path).lower()
    store = _metadata_store()
    snapshot = store.snapshot()
    exact_candidates = (
        _plex_cache.get(_norm(abs_path), {}),
        _plex_unmatched.get(_norm(abs_path), {}),
        snapshot.get('plex_files', {}).get(store._key(abs_path), {}),
        snapshot.get('manual_matches', {}).get(store._key(abs_path), {}),
        snapshot.get('files', {}).get(store._key(abs_path), {}),
    )
    filename_candidates = (
        _plex_matched_by_fname.get(filename, {}),
        _plex_unmatched_by_fname.get(filename, {}),
    )

    def merge(candidates):
        merged = {}
        for candidate in reversed(candidates):
            for key, value in (candidate or {}).items():
                if value not in (None, '', [], {}):
                    merged[key] = value
        return merged

    exact = merge(exact_candidates)
    if any(exact.get(key) for key in ('rating_key', 'plex_guid', 'plex_title')):
        return exact
    return merge(filename_candidates)


def _plex_rating_key_for_path(path):
    return str(_plex_metadata_for_path(path).get('rating_key', '') or '').strip()


def _plex_match_identity_hints(path, plex_data=None):
    plex_data = dict(plex_data or {})
    if not path:
        return {
            'imdb_id': str(plex_data.get('imdb_id', '') or ''),
            'tmdb_id': str(plex_data.get('tmdb_id', '') or ''),
        }
    store = _metadata_store()
    snapshot = store.snapshot()
    key = store._key(path)
    record = snapshot.get('files', {}).get(key, {})
    manual = snapshot.get('manual_matches', {}).get(key, {})
    tmdb_id = str(
        record.get('tmdb_id')
        or manual.get('tmdb_id')
        or plex_data.get('tmdb_id')
        or ''
    )
    tmdb_data = snapshot.get('tmdb_movies', {}).get(tmdb_id, {}) if tmdb_id else {}
    return {
        'imdb_id': str(
            record.get('imdb_id')
            or manual.get('imdb_id')
            or plex_data.get('imdb_id')
            or tmdb_data.get('imdb_id')
            or ''
        ),
        'tmdb_id': tmdb_id,
    }


@app.route('/api/plex/match-search')
def plex_match_search():
    if not _plex_url or not _plex_token:
        return jsonify({'error': 'Plex not configured'}), 400
    path = request.args.get('path', '').strip()
    rating_key = request.args.get('rating_key', '').strip()
    title      = request.args.get('title', '').strip()
    year       = request.args.get('year', '').strip()
    plex_data = {}
    abs_path = ''
    if path:
        abs_path = os.path.abspath(path)
        if not _path_library_root(abs_path):
            return jsonify({'error': 'Path is outside the allowed movies directory'}), 403
        if not os.path.isfile(abs_path):
            return jsonify({'error': 'File not found'}), 404
        plex_data = _plex_metadata_for_path(abs_path)
        rating_key = str(plex_data.get('rating_key', '') or '').strip() or rating_key
        if not rating_key:
            _auto_sync_plex(force=True)
            plex_data = _plex_metadata_for_path(abs_path)
            rating_key = str(plex_data.get('rating_key', '') or '').strip()
    if not rating_key:
        return jsonify({
            'error': 'Plex has not indexed this file yet.',
            'code': 'plex_item_not_indexed',
        }), 409
    try:
        hints = _plex_match_identity_hints(abs_path, plex_data)
        results = _smart_match_plex_candidates(
            rating_key,
            title,
            year,
            imdb_id=hints.get('imdb_id', ''),
            tmdb_id=hints.get('tmdb_id', ''),
        )
        return jsonify({'results': results, 'rating_key': rating_key})
    except PlexMatchError as e:
        return jsonify({
            'error': str(e),
            'provider_status': e.status,
        }), 502
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'Plex returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/metadata/health')
def metadata_health():
    try:
        store = _metadata_store()
        snapshot = store.snapshot()
        counts = {
            'accepted': 0,
            'unmatched': 0,
            'review': 0,
            'conflict': 0,
            'pending': 0,
            'incomplete_enrichment': 0,
            'invariant_violations': 0,
        }
        for _, _, file, path in _iter_video_files():
            key = store._key(path)
            record = snapshot.get('files', {}).get(key, {})
            if record.get('ingest_status') == 'pending' or record.get('metadata_status') == 'pending':
                counts['pending'] += 1
                continue
            resolved = resolve_authoritative_identity(
                record,
                provider_metadata=_canonical_provider_metadata(
                    record.get('display_provider', ''),
                    snapshot.get('tmdb_movies', {}).get(str(record.get('tmdb_id') or ''), {}),
                    snapshot.get('plex_files', {}).get(key, {}),
                ),
                fallback={
                    'title': record.get('parsed_title') or parse_movie_title(file)[0],
                    'year': record.get('parsed_year') or parse_movie_title(file)[1],
                },
            )
            state = resolved.get('identity_state', 'unmatched')
            if state not in {'accepted', 'unmatched', 'review', 'conflict'}:
                state = 'unmatched'
                counts['invariant_violations'] += 1
            counts[state] += 1
            if state == 'accepted':
                if resolved.get('enrichment_state') != 'complete':
                    counts['incomplete_enrichment'] += 1
                if not (
                    resolved.get('tmdb_id')
                    or resolved.get('imdb_id')
                    or resolved.get('plex_guid')
                    or (resolved.get('title') and resolved.get('year'))
                ):
                    counts['invariant_violations'] += 1
        jobs = {
            'migration': _get_metadata_migration_coordinator().status().get('status', 'idle'),
            'smart_match': _get_smart_match_coordinator().status().get('status', 'idle'),
            'identity_audit': _get_identity_audit_coordinator().status().get('status', 'idle'),
        }
        return jsonify({**counts, 'active_identity_jobs': jobs})
    except Exception as error:
        return jsonify({'error': str(error)}), 500


@app.route('/api/plex/match-apply', methods=['POST'])
def plex_match_apply():
    global _library_cache
    if not _plex_url or not _plex_token:
        return jsonify({'error': 'Plex not configured'}), 400
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'error': 'No data provided'}), 400
    rating_key = data.get('rating_key', '').strip()
    guid       = data.get('guid', '').strip()
    name       = data.get('name', '').strip()
    path       = data.get('path', '').strip()
    if not rating_key or not guid:
        return jsonify({'error': 'rating_key and guid are required'}), 400
    abs_path = os.path.abspath(path)
    if not path or not _path_library_root(abs_path):
        return jsonify({'error': 'Path is outside the allowed movies directory'}), 403
    if not os.path.isfile(abs_path):
        return jsonify({'error': 'File not found'}), 404
    try:
        store = _metadata_store()
        facts = _metadata_file_facts(abs_path, probe=False)
        poster_value = str(data.get('poster_url', '') or '')
        plex_thumb = poster_value if poster_value.startswith('/') and not poster_value.startswith('/api/plex/image') else ''
        if poster_value.startswith('/api/plex/image'):
            poster_query = urllib.parse.parse_qs(urllib.parse.urlparse(poster_value).query)
            plex_thumb = str((poster_query.get('path') or [''])[0] or '')
        match = store.apply_plex_match(abs_path, {
            'rating_key': rating_key,
            'plex_title': name,
            'plex_year': str(data.get('year', '') or ''),
            'plex_guid': guid,
            'plex_thumb': plex_thumb,
            'plex_summary': str(data.get('summary', '') or ''),
        }, facts=facts)
        _resolve_identity_audit_path(abs_path)
        _library_cache = {}
        return jsonify({'success': True, 'match': match})
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── TMDB / Trending ──────────────────────────────────────────────────────────

@app.route('/api/tmdb/config', methods=['GET'])
def get_tmdb_config():
    return jsonify({'key': _tmdb_key, 'include_adult': _tmdb_include_adult})


@app.route('/api/tmdb/config', methods=['POST'])
def set_tmdb_config():
    global _tmdb_key, _tmdb_include_adult, _tmdb_genres
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'error': 'No data provided'}), 400
    _tmdb_key = data.get('key', '').strip()
    if 'include_adult' in data:
        _tmdb_include_adult = _coerce_bool(data.get('include_adult'), False)
    _tmdb_genres = {}  # reset genre cache when key changes
    _save_config(_all_config())
    return jsonify({'success': True})


@app.route('/api/tmdb/test')
def tmdb_test():
    key = request.args.get('key', _tmdb_key).strip()
    if not key:
        return jsonify({'error': 'No API key — enter your TMDB key in Settings.'}), 400
    try:
        url = f"https://api.themoviedb.org/3/configuration?api_key={urllib.parse.quote(key)}"
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            _json.loads(resp.read().decode())
        return jsonify({'success': True})
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid API key — check your TMDB account settings.'}), 401
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': f'Cannot reach TMDB: {e}'}), 502


def _ensure_tmdb_genres():
    """Lazy-load TMDB genre list into _tmdb_genres. Silent on error."""
    global _tmdb_genres
    if _tmdb_genres or not _tmdb_key:
        return
    try:
        url = f"https://api.themoviedb.org/3/genre/movie/list?api_key={urllib.parse.quote(_tmdb_key)}&language=en"
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = _json.loads(resp.read().decode())
        _tmdb_genres = {g['id']: g['name'] for g in data.get('genres', [])}
    except Exception:
        pass


def _load_tmdb_filter_options():
    global _tmdb_filter_options_cache
    if _tmdb_filter_options_cache is not None:
        return _tmdb_filter_options_cache
    if not _tmdb_key:
        return {'languages': [], 'countries': []}
    with _tmdb_filter_options_lock:
        if _tmdb_filter_options_cache is not None:
            return _tmdb_filter_options_cache

        def fetch_configuration(resource):
            language_parameter = '&language=en-US' if resource == 'countries' else ''
            url = (
                f"https://api.themoviedb.org/3/configuration/{resource}"
                f"?api_key={urllib.parse.quote(_tmdb_key)}{language_parameter}"
            )
            request = urllib.request.Request(url, headers={'Accept': 'application/json'})
            with urllib.request.urlopen(request, timeout=8) as response:
                payload = _json.loads(response.read().decode())
            return payload if isinstance(payload, list) else []

        languages = [
            {
                'value': str(item.get('iso_639_1', '') or '').strip().lower(),
                'label': str(item.get('english_name') or item.get('name') or item.get('iso_639_1') or '').strip(),
            }
            for item in fetch_configuration('languages')
            if str(item.get('iso_639_1', '') or '').strip()
        ]
        countries = [
            {
                'value': str(item.get('iso_3166_1', '') or '').strip().upper(),
                'label': str(item.get('english_name') or item.get('native_name') or item.get('iso_3166_1') or '').strip(),
            }
            for item in fetch_configuration('countries')
            if str(item.get('iso_3166_1', '') or '').strip()
        ]
        _tmdb_filter_options_cache = {
            'languages': sorted(languages, key=lambda item: (item['label'].casefold(), item['value'])),
            'countries': sorted(countries, key=lambda item: (item['label'].casefold(), item['value'])),
        }
        return _tmdb_filter_options_cache


def _tmdb_include_adult_value(value=None):
    return 'true' if _coerce_bool(value, _tmdb_include_adult) else 'false'


TMDB_PROVIDER_PAGE_LIMIT = 500
TMDB_PROVIDER_PAGE_SIZE = 20
TMDB_LOGICAL_PAGE_SIZE_LIMIT = 100
TMDB_PAGE_WINDOW_CACHE_TTL_SECONDS = 60
TMDB_PAGE_WINDOW_CACHE_LIMIT = 256
TMDB_DENSE_SCAN_PAGE_BUDGET = 10
TMDB_DISCOVER_WINDOW_CACHE_TTL_SECONDS = 120
TMDB_DISCOVER_WINDOW_CACHE_LIMIT = 64
_tmdb_page_window_cache = {}
_tmdb_page_window_cache_lock = threading.Lock()
_tmdb_discover_window_cache = {}
_tmdb_discover_window_cache_lock = threading.Condition()


def _validated_page_value(value, label, maximum=None):
    if isinstance(value, bool):
        raise ValueError(f'{label} must be an integer')
    if isinstance(value, int):
        parsed = value
    elif isinstance(value, str) and re.fullmatch(r'\d+', value.strip()):
        parsed = int(value.strip())
    else:
        raise ValueError(f'{label} must be an integer')
    if parsed < 1:
        raise ValueError(f'{label} must be at least 1')
    if maximum is not None and parsed > maximum:
        raise ValueError(f'{label} must be between 1 and {maximum}')
    return parsed


def _advanced_tmdb_page_contract(page_value, page_size_value=20):
    page = _validated_page_value(page_value, 'Page')
    page_size = _validated_page_value(
        page_size_value,
        'Page size',
        maximum=TMDB_LOGICAL_PAGE_SIZE_LIMIT,
    )
    return _tmdb_page_contract(page, page_size)


def _tmdb_requested_page(value):
    try:
        return max(1, int(value or 1))
    except (TypeError, ValueError):
        return 1


def _tmdb_requested_page_size(value, default=20):
    try:
        requested = int(value or default)
    except (TypeError, ValueError):
        requested = default
    return min(TMDB_LOGICAL_PAGE_SIZE_LIMIT, max(1, requested))


def _tmdb_page_contract(page_value, page_size_value=20):
    page = _tmdb_requested_page(page_value)
    page_size = _tmdb_requested_page_size(page_size_value)
    logical_start = (page - 1) * page_size
    provider_offset = logical_start % TMDB_PROVIDER_PAGE_SIZE
    first_provider_page = logical_start // TMDB_PROVIDER_PAGE_SIZE + 1
    if first_provider_page > TMDB_PROVIDER_PAGE_LIMIT:
        raise ValueError(f'page exceeds the TMDB provider limit for page_size {page_size}')
    logical_end = logical_start + page_size
    last_provider_page = min(
        TMDB_PROVIDER_PAGE_LIMIT,
        max(first_provider_page, (logical_end - 1) // TMDB_PROVIDER_PAGE_SIZE + 1),
    )
    provider_pages = list(range(first_provider_page, last_provider_page + 1))
    return page, page_size, provider_pages, provider_offset


def _tmdb_page_metadata(provider_total_pages, page_size, provider_total_results=None):
    provider_total_pages = max(1, int(provider_total_pages or 1))
    reachable_provider_pages = min(provider_total_pages, TMDB_PROVIDER_PAGE_LIMIT)
    provider_capacity = reachable_provider_pages * TMDB_PROVIDER_PAGE_SIZE
    try:
        reported_total_results = max(0, int(provider_total_results))
    except (TypeError, ValueError):
        reported_total_results = provider_capacity
    minimum_results_for_reported_pages = (reachable_provider_pages - 1) * TMDB_PROVIDER_PAGE_SIZE + 1
    if provider_total_pages > 1 and reported_total_results < minimum_results_for_reported_pages:
        reported_total_results = provider_capacity
    reachable_results = min(provider_capacity, reported_total_results)
    total_pages = max(1, (reachable_results + page_size - 1) // page_size)
    return {
        'page_size': page_size,
        'provider_total_pages': provider_total_pages,
        'provider_page_limit': TMDB_PROVIDER_PAGE_LIMIT,
        'total_pages': max(1, total_pages),
    }


def _tmdb_fetch_provider_page(page_url, *, use_cache=True):
    if use_cache and not _TEST_MODE:
        now = time.monotonic()
        with _tmdb_page_window_cache_lock:
            cached = _tmdb_page_window_cache.get(page_url)
            if cached and now - cached['fetched_at'] < TMDB_PAGE_WINDOW_CACHE_TTL_SECONDS:
                return cached['data']

    req = urllib.request.Request(page_url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=10) as resp:
        page_data = _json.loads(resp.read().decode())

    if use_cache and not _TEST_MODE:
        with _tmdb_page_window_cache_lock:
            if len(_tmdb_page_window_cache) >= TMDB_PAGE_WINDOW_CACHE_LIMIT:
                oldest_url = min(
                    _tmdb_page_window_cache,
                    key=lambda key: _tmdb_page_window_cache[key]['fetched_at'],
                )
                _tmdb_page_window_cache.pop(oldest_url, None)
            _tmdb_page_window_cache[page_url] = {
                'fetched_at': time.monotonic(),
                'data': page_data,
            }
    return page_data


def _tmdb_fetch_page_window(first_url, provider_pages):
    data = {'results': [], 'total_pages': 1, 'total_results': 0}
    for index, provider_page in enumerate(provider_pages):
        if index and provider_page > min(
            max(1, int(data.get('total_pages', 1) or 1)),
            TMDB_PROVIDER_PAGE_LIMIT,
        ):
            break
        page_url = first_url
        if index:
            page_url = re.sub(r'page=\d+', f'page={provider_page}', first_url)
        page_data = _tmdb_fetch_provider_page(page_url)
        if index == 0:
            data['total_pages'] = page_data.get('total_pages', 1)
            data['total_results'] = page_data.get('total_results', 0)
        data['results'].extend(page_data.get('results', []))
    return data


def _tmdb_discover_snapshot_key(first_url):
    """Identify one short-lived logical Discover feed without retaining its API key."""
    parsed = urllib.parse.urlsplit(first_url)
    query = [
        (key, value)
        for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if key not in {'api_key', 'page'}
    ]
    source = urllib.parse.urlunsplit((
        parsed.scheme,
        parsed.netloc,
        parsed.path,
        urllib.parse.urlencode(sorted(query)),
        '',
    ))
    return hashlib.sha256(source.encode('utf-8')).hexdigest()


def _tmdb_person_credit_ids(person_id, role):
    """Return one role-specific TMDB movie-id set without movie detail calls."""
    safe_id = urllib.parse.quote(str(person_id))
    url = (f"https://api.themoviedb.org/3/person/{safe_id}/movie_credits"
           f"?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US")
    raw = _tmdb_fetch_provider_page(url)
    if role == 'director':
        credits = [item for item in (raw.get('crew', []) or []) if item.get('job') == 'Director']
    elif role == 'writer':
        credits = [item for item in (raw.get('crew', []) or []) if item.get('job') in WRITER_JOBS]
    else:
        credits = raw.get('cast', []) or []
    return {
        str(item.get('id')) for item in credits
        if str(item.get('id', '') or '').strip()
    }, credits


def _tmdb_people_match_ids(people, join):
    sets = []
    for person in people:
        movie_ids, _credits = _tmdb_person_credit_ids(person['id'], person['role'])
        sets.append(movie_ids)
    if not sets:
        return None
    if join == 'and':
        return set.intersection(*sets)
    return set.union(*sets)


def _tmdb_movie_id(movie):
    return str((movie or {}).get('id') or (movie or {}).get('tmdb_id') or '').strip()


def _tmdb_filter_upcoming_movies(movies, today):
    """Upcoming requires a known calendar release date today or later."""
    kept = []
    for movie in movies:
        release = str(movie.get('release_date') or '').strip()
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', release):
            continue
        try:
            release_date = datetime.date.fromisoformat(release)
        except ValueError:
            continue
        if release_date >= today:
            kept.append(movie)
    return kept


def _tmdb_upcoming_provider_url(url, today):
    """Intersect additional Discover criteria with Upcoming's date floor."""
    parsed = urllib.parse.urlsplit(url)
    if parsed.path != '/3/discover/movie':
        return url
    params = dict(urllib.parse.parse_qsl(parsed.query, keep_blank_values=True))
    params['primary_release_date.gte'] = max(
        params.get('primary_release_date.gte', ''), today.isoformat(),
    )
    return urllib.parse.urlunsplit(parsed._replace(query=urllib.parse.urlencode(params)))


from services.tmdb_advanced_search import sort_movie_summaries as _tmdb_sort_summaries


def _tmdb_filter_local_movies(movies, local_groups):
    """Apply local ownership/list facts before logical paging, in one bounded batch."""
    movies = list(movies or [])
    local_groups = list(local_groups or [])
    if not movies or not local_groups:
        return movies
    normalized = [_normalize_tmdb_movie_summary(movie) for movie in movies]
    owned = _find_owned_curation_movies(normalized)
    needs_lists = any(group['type'] in {'viewing_status', 'movie_list'} for group in local_groups)
    curation = _curation_store() if needs_lists else None
    kept = []
    for index, movie in enumerate(movies):
        is_owned = bool(owned[index]) if index < len(owned) else False
        memberships = curation.lists_for_movie(normalized[index]) if curation else []
        membership_ids = {str(item.get('id') or '') for item in memberships}
        system_types = {str(item.get('system_type') or '') for item in memberships}
        matched = True
        for group in local_groups:
            criterion = group['type']
            if criterion == 'availability':
                matched = is_owned if group['values'][0]['id'] == 'owned' else not is_owned
            elif criterion == 'viewing_status':
                state = group['values'][0]['id']
                matched = ('watched' not in system_types) if state == 'unwatched' else state in system_types
            elif criterion == 'movie_list':
                wanted = {str(value['id']) for value in group['values']}
                found = wanted & membership_ids
                matched = found == wanted if group.get('join') == 'and' else bool(found)
            if not matched:
                break
        if matched:
            kept.append(movie)
    return kept


def _tmdb_person_seed_movies(plan):
    today = datetime.date.today()
    people_group = next((group for group in plan.query['groups'] if group['type'] == 'person'), None)
    if not people_group:
        return None
    credit_sets = []
    ordered_credits = []
    for person in plan.people:
        movie_ids, credits = _tmdb_person_credit_ids(person['id'], person['role'])
        credit_sets.append(movie_ids)
        ordered_credits.extend(credits)
    matching_ids = (
        set.intersection(*credit_sets)
        if people_group.get('join') == 'and'
        else set.union(*credit_sets)
    ) if credit_sets else set()
    title = plan.title.casefold()
    if plan.query['feed'] == 'upcoming':
        ordered_credits = _tmdb_filter_upcoming_movies(ordered_credits, today)
    seen = set()
    movies = []
    for movie in ordered_credits:
        movie_id = _tmdb_movie_id(movie)
        if not movie_id or movie_id in seen or movie_id not in matching_ids:
            continue
        if title and title not in str(movie.get('title') or movie.get('original_title') or '').casefold():
            continue
        if plan.summary_groups and not movie_matches_summary(movie, plan.summary_groups, _LANG_COUNTRY):
            continue
        seen.add(movie_id)
        movies.append(movie)
    movies = _tmdb_filter_local_movies(movies, plan.local_groups)
    return _tmdb_sort_summaries(movies, plan.query['sort']['key'])


@contextmanager
def _tmdb_discover_cache_entry(cache_key):
    """Pin active/queued query snapshots so expiry cannot split one stream."""
    with _tmdb_discover_window_cache_lock:
        while True:
            now = time.monotonic()
            entry = _tmdb_discover_window_cache.get(cache_key)
            if (entry and not entry['users']
                    and now - entry['touched_at'] >= TMDB_DISCOVER_WINDOW_CACHE_TTL_SECONDS):
                _tmdb_discover_window_cache.pop(cache_key)
                entry = None
            if entry is None:
                if len(_tmdb_discover_window_cache) >= TMDB_DISCOVER_WINDOW_CACHE_LIMIT:
                    idle = [key for key, value in _tmdb_discover_window_cache.items() if not value['users']]
                    if not idle:
                        _tmdb_discover_window_cache_lock.wait()
                        continue
                    oldest = min(idle, key=lambda key: _tmdb_discover_window_cache[key]['touched_at'])
                    _tmdb_discover_window_cache.pop(oldest)
                entry = {
                    'matches': [], 'seen': set(), 'next_provider_page': 1,
                    'provider_total_pages': None, 'provider_total_results': None,
                    'provider_exhausted': False, 'touched_at': now,
                    'lock': threading.Lock(), 'users': 0,
                }
                _tmdb_discover_window_cache[cache_key] = entry
            entry['users'] += 1
            entry['touched_at'] = now
            break
    try:
        yield entry
    finally:
        with _tmdb_discover_window_cache_lock:
            entry['users'] -= 1
            entry['touched_at'] = time.monotonic()
            _tmdb_discover_window_cache_lock.notify_all()


def _tmdb_discover_window(plan, page, page_size, people_ids=None, *, first_url=None, upcoming=False):
    """Accumulate unique matching results before slicing a Discover page.

    Query snapshots are independent of page size and request order. Only a
    proven final page may be short; unfinished filtered scans stay retryable.
    """
    upcoming = upcoming or bool(plan and plan.query['feed'] == 'upcoming')
    today = datetime.date.today() if upcoming else None
    locally_filtered = bool(plan and (plan.strategy == 'title' or plan.local_groups or people_ids is not None))
    filtered = locally_filtered or upcoming
    first_url = first_url or _tmdb_advanced_url(plan, 1)
    if upcoming:
        first_url = _tmdb_upcoming_provider_url(first_url, today)
    cache_key = (
        f"filtered:{advanced_search_signature(plan.query, 'discover')}|adult={_tmdb_include_adult_value()}"
        if locally_filtered else f'native:{_tmdb_discover_snapshot_key(first_url)}'
    )
    if upcoming:
        cache_key += f'|upcoming={today.isoformat()}'
    # A locally requested sort needs all matches before its first page is stable.
    complete_order_required = locally_filtered and plan.query['sort']['key'] != 'auto'
    start, end = (page - 1) * page_size, page * page_size
    with _tmdb_discover_cache_entry(cache_key) as entry, entry['lock']:
        fetched_this_request = 0
        while (complete_order_required or len(entry['matches']) <= end) and not entry['provider_exhausted']:
            if locally_filtered and fetched_this_request >= TMDB_DENSE_SCAN_PAGE_BUDGET:
                break
            provider_page = entry['next_provider_page']
            page_url = re.sub(r'([?&])page=\d+', rf'\g<1>page={provider_page}', first_url)
            data = _tmdb_fetch_provider_page(page_url)
            batch = list(data.get('results', []) or [])
            if upcoming:
                batch = _tmdb_filter_upcoming_movies(batch, today)
            if plan and plan.strategy == 'title' and plan.summary_groups:
                batch = [movie for movie in batch if movie_matches_summary(movie, plan.summary_groups, _LANG_COUNTRY)]
            if people_ids is not None:
                batch = [movie for movie in batch if _tmdb_movie_id(movie) in people_ids]
            if plan and plan.local_groups:
                batch = _tmdb_filter_local_movies(batch, plan.local_groups)
            # Commit a batch only after fetching and filtering succeeded.
            entry['provider_total_pages'] = max(1, int(data.get('total_pages', 1) or 1))
            entry['provider_total_results'] = max(0, int(data.get('total_results', 0) or 0))
            for movie in batch:
                movie_id = _tmdb_movie_id(movie)
                if not movie_id or movie_id in entry['seen']:
                    continue
                entry['seen'].add(movie_id)
                entry['matches'].append(copy.deepcopy(movie))
            fetched_this_request += 1
            entry['next_provider_page'] = provider_page + 1
            if (not data.get('results') or provider_page >= min(
                    entry['provider_total_pages'], TMDB_PROVIDER_PAGE_LIMIT)):
                entry['provider_exhausted'] = True
        entry['touched_at'] = time.monotonic()
        ordered = (_tmdb_sort_summaries(entry['matches'], plan.query['sort']['key'])
                   if locally_filtered else entry['matches'])
        exhausted = entry['provider_exhausted']
        metadata = _tmdb_page_metadata(entry['provider_total_pages'], page_size, entry['provider_total_results'])
        total_results = len(ordered) if exhausted else (None if filtered else entry['provider_total_results'])
        total_pages = (max(1, (len(ordered) + page_size - 1) // page_size) if exhausted
                       else (None if filtered else metadata['total_pages']))
        budget_exhausted = not exhausted and (len(ordered) < end or complete_order_required)
        return {
            **metadata,
            'results': [] if budget_exhausted else copy.deepcopy(ordered[start:end]),
            'page': page,
            'total_scope': 'exact' if exhausted else ('bounded' if filtered else 'provider'),
            'total_results': total_results,
            'total_pages': total_pages,
            'has_previous': page > 1,
            'has_next': len(ordered) > end or not exhausted,
            'provider_exhausted': exhausted,
            'provider_total_results': entry['provider_total_results'],
            'provider_pages_fetched': fetched_this_request,
            'budget_exhausted': budget_exhausted,
            'retryable': budget_exhausted,
            'total_label': (f'{len(ordered)} TMDB matches' if exhausted else (
                f'{len(ordered)} matches collected from TMDB' if filtered else 'TMDB results')),
        }


def _tmdb_advanced_url(plan, provider_page):
    params = {
        'api_key': _tmdb_key,
        'language': 'en-US',
        'page': provider_page,
    }
    if plan.strategy == 'title':
        params.update({
            'query': plan.title,
            'include_adult': _tmdb_include_adult_value(),
        })
    elif plan.endpoint == '/discover/movie':
        params.update(plan.provider_params)
    return f"https://api.themoviedb.org/3{plan.endpoint}?{urllib.parse.urlencode(params)}"


@app.route('/api/tmdb/discover/advanced', methods=['POST'])
def advanced_tmdb_discover():
    if not _tmdb_key:
        return jsonify({'error': 'TMDB key not configured — add it in ⚙ Settings.'}), 400
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        return jsonify({'error': 'Advanced Discover request must be a JSON object'}), 400
    unknown = set(body) - {'query', 'page', 'page_size'}
    if unknown:
        return jsonify({'error': f"Unknown request fields: {', '.join(sorted(unknown))}"}), 400
    try:
        plan = build_discover_plan(body.get('query'))
        page, page_size, provider_pages, provider_offset = _advanced_tmdb_page_contract(
            body.get('page', 1),
            body.get('page_size', 20),
        )
        _ensure_tmdb_genres()
        people_group = next(
            (group for group in plan.query['groups'] if group['type'] == 'person'),
            None,
        )
        person_requires_provider_stream = bool(
            people_group
            and any(group['type'] in {'keyword', 'runtime'} for group in plan.query['groups'])
        )
        if people_group and not person_requires_provider_stream:
            person_movies = _tmdb_person_seed_movies(plan)
            total_results = len(person_movies)
            total_pages = max(1, (total_results + page_size - 1) // page_size)
            page = min(page, total_pages)
            start = (page - 1) * page_size
            movies = [_normalize_tmdb_movie_summary(movie) for movie in person_movies[start:start + page_size]]
            return jsonify({
                'results': movies,
                'page': page,
                'page_size': page_size,
                'total_pages': total_pages,
                'total_results': total_results,
                'has_previous': page > 1,
                'has_next': page < total_pages,
                'provider_exhausted': True,
                'total_scope': 'exact',
                'total_label': f'{total_results} role-specific TMDB credits',
                'local_criteria': list(plan.local_groups),
                'query_signature': advanced_search_signature(plan.query, 'discover'),
                'strategy': 'person_credits',
            })

        if plan.strategy == 'title' or plan.local_groups or person_requires_provider_stream:
            people_ids = (
                _tmdb_people_match_ids(plan.people, people_group.get('join', 'or'))
                if person_requires_provider_stream else None
            )
            dense = _tmdb_discover_window(plan, page, page_size, people_ids=people_ids)
            return jsonify({
                **dense,
                'results': [_normalize_tmdb_movie_summary(movie) for movie in dense['results']],
                'local_criteria': list(plan.local_groups),
                'query_signature': advanced_search_signature(plan.query, 'discover'),
                'strategy': 'dense_window',
            })

        window = _tmdb_discover_window(plan, page, page_size)
        movies = [_normalize_tmdb_movie_summary(movie) for movie in window['results']]
        return jsonify({
            **window,
            'results': movies,
            'page_match_count': len(movies),
            'local_criteria': list(plan.local_groups),
            'query_signature': advanced_search_signature(plan.query, 'discover'),
            'strategy': plan.strategy,
        })
    except AdvancedSearchValidationError as error:
        return jsonify({'error': str(error)}), 400
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    except urllib.error.HTTPError as error:
        if error.code == 401:
            return jsonify({'error': 'Invalid TMDB API key — check Settings.'}), 401
        return jsonify({'error': f'TMDB returned HTTP {error.code}'}), 502
    except Exception:
        return jsonify({'error': 'TMDB request failed'}), 502


@app.route('/api/metadata')
def get_metadata():
    title = request.args.get('title', '').strip()
    year  = request.args.get('year', '').strip()
    if not title:
        return jsonify({'error': 'title is required'}), 400
    cache_key = f"{title.lower()}_{year}"
    if cache_key in _metadata_cache:
        return jsonify(_metadata_cache[cache_key])
    if not _tmdb_key:
        return jsonify({'poster_url': '', 'genres': [], 'plot': '', 'tmdb_rating': '', 'tmdb_vote_count': 0})
    _ensure_tmdb_genres()
    try:
        params = urllib.parse.urlencode({
            'query': title,
            'api_key': _tmdb_key,
            'language': 'en-US',
            'page': 1,
            'include_adult': _tmdb_include_adult_value(),
        })
        if year:
            params += '&year=' + urllib.parse.quote(year)
        url = f"https://api.themoviedb.org/3/search/movie?{params}"
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = _json.loads(resp.read().decode())
        results = data.get('results', [])
        result = results[0] if results else {}
        poster_path = result.get('poster_path', '')
        poster_url  = f"https://image.tmdb.org/t/p/w342{poster_path}" if poster_path else ''
        genre_ids   = result.get('genre_ids', [])
        genres      = [_tmdb_genres[gid] for gid in genre_ids if gid in _tmdb_genres][:3]
        plot        = result.get('overview', '')
        vote        = result.get('vote_average', 0)
        tmdb_rating = f"{vote:.1f}" if isinstance(vote, (int, float)) and vote else ''
        meta = {'poster_url': poster_url, 'genres': genres, 'plot': plot, 'tmdb_rating': tmdb_rating,
                'tmdb_vote_count': int(result.get('vote_count', 0) or 0), 'tmdb_id': result.get('id', None)}
        _metadata_cache[cache_key] = meta
        return jsonify(meta)
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _browse_snapshot_namespace():
    # Keep cached source links with the Prowlarr installation that supplied them.
    return hashlib.sha256(_json.dumps([_prowlarr_url, _prowlarr_key]).encode()).hexdigest()


@app.get('/api/explore/indexer-snapshot')
def explore_indexer_snapshot():
    source = request.args.get('indexer_id', '').strip() or 'all'
    try:
        snapshot = indexer_browse.read_snapshot(_user_data_dir, _browse_snapshot_namespace(), source)
    except (OSError, ValueError, sqlite3.Error):
        app.logger.warning('Browse snapshot could not be read')
        snapshot = None
    return jsonify({'snapshot': snapshot})


@app.route('/api/explore/browse')
def explore_browse():
    browse_query = request.args.get('q', '').strip()
    latest = request.args.get('latest') == '1'
    selected_indexer_id = request.args.get('indexer_id', '').strip()
    if not browse_query and not latest:
        return jsonify({'results': [], 'tmdb_enabled': bool(_tmdb_key), 'all_indexers': [], 'requires_query': True})
    if not _prowlarr_url or not _prowlarr_key:
        return jsonify({'error': 'Prowlarr not configured — click ⚙ Settings to enter your Prowlarr URL and API key.'}), 400
    try:
        # Fetch all enabled indexer IDs
        started = time.time_ns()
        namespace, directory = _browse_snapshot_namespace(), _user_data_dir
        indexers = _fetch_enabled_prowlarr_indexers()
        indexer_ids = [ix['id'] for ix in indexers]
        if selected_indexer_id:
            if selected_indexer_id not in indexer_ids:
                return jsonify({'error': 'Selected indexer is not available in Prowlarr.'}), 400
            indexer_ids = [selected_indexer_id]
        indexer_names = [ix['name'] for ix in indexers]
        selected_indexers = [ix for ix in indexers if ix['id'] in indexer_ids]

        def _fetch(query=''):
            return _prowlarr_search(
                indexer_ids=indexer_ids,
                query=query,
                limit=100,
                categories='2000',
                timeout=30,
            )

        results = _fetch(browse_query) if indexer_ids else []
        release_facts = {}

        # Build deduplicated movie list
        movies = {}  # key -> {parsed_title, parsed_year, variants[]}
        for r in results:
            if selected_indexer_id:
                returned_id = r.get('indexerId')
                if returned_id is not None and str(returned_id) != selected_indexer_id:
                    continue
                if returned_id is None and r.get('indexer') and r['indexer'] != selected_indexers[0]['name']:
                    continue
            title = r.get('title', '')
            # Skip TV episodes
            if _TV_RE.search(title):
                continue
            tl = title.lower()
            res = 'Unknown'
            if '2160p' in tl or '4k' in tl or 'uhd' in tl:
                res = '4K'
            elif '1080p' in tl or re.search(r'[\.\-_ \[\(]1080[\.\-_ \]\)\[]', tl):
                res = '1080p'
            elif '720p' in tl or re.search(r'[\.\-_ \[\(]720[\.\-_ \]\)\[]', tl):
                res = '720p'
            elif '480p' in tl or re.search(r'[\.\-_ \[\(]480[\.\-_ \]\)\[]', tl):
                res = '480p'
            parsed = parse_movie_title(title)
            parsed_title = parsed[0].title() if parsed[0] else title
            parsed_year  = parsed[1] or ''
            size = r.get('size', 0)
            links = _prowlarr_result_links(r)
            variant = {
                'published_at': r.get('publishDate', ''),
                'resolution': res,
                'seeders': r.get('seeders', 0),
                'magnet_url': links['magnet_url'],
                'download_url': links['download_url'],
                'info_hash': links['info_hash'],
                'info_url': r.get('infoUrl', ''),
                'indexer': r.get('indexer', ''),
                'size_human': format_size(size) if size else '?',
                'size_bytes': size,
                'title': title,
            }
            key = f"{parsed_title.lower()}_{parsed_year}"
            indexer_browse.record_release(release_facts, key, variant)
            if key not in movies:
                movies[key] = {'parsed_title': parsed_title, 'parsed_year': parsed_year, 'variants': [variant]}
            else:
                movies[key]['variants'].append(variant)

        # Sort variants within each movie by seeders desc; deduplicate by resolution (keep best per res)
        processed = []
        for m in movies.values():
            by_res = {}
            for v in m['variants']:
                r = v['resolution']
                if r not in by_res or v['seeders'] > by_res[r]['seeders']:
                    by_res[r] = v
            RES_ORDER = ['4K', '1080p', '720p', '480p', 'Unknown']
            variants  = [by_res[r] for r in RES_ORDER if r in by_res]
            best = variants[0]
            processed.append({
                'parsed_title': m['parsed_title'],
                'parsed_year':  m['parsed_year'],
                'best_seeders': best['seeders'],
                'best_resolution': best['resolution'],
                'indexer': best['indexer'],
                'variants': variants,
            })

        rss_prioritized = False
        if latest and not browse_query and any(_is_yts_indexer_name(ix.get('name')) for ix in selected_indexers):
            by_key = {f"{row.get('parsed_title', '').lower()}_{row.get('parsed_year', '')}": row for row in processed}
            merged = []
            for row in _fetch_yts_rss_latest(limit=100):
                key = f"{row.get('parsed_title', '').lower()}_{row.get('parsed_year', '')}"
                for variant in row['variants']:
                    indexer_browse.record_release(release_facts, key, variant)
                existing = by_key.pop(key, None)
                if existing:
                    seen = {
                        (variant.get('magnet_url'), variant.get('download_url'), variant.get('info_url'))
                        for variant in row.get('variants', [])
                    }
                    extra_variants = [
                        variant for variant in existing.get('variants', [])
                        if (variant.get('magnet_url'), variant.get('download_url'), variant.get('info_url')) not in seen
                    ]
                    row['variants'] = row.get('variants', []) + extra_variants
                merged.append(row)
            if merged:
                processed = merged + list(by_key.values())
                rss_prioritized = True

        if not rss_prioritized:
            processed.sort(key=lambda x: x['best_seeders'], reverse=True)
        enabled_indexers = sorted(indexers, key=lambda ix: ix['name'].lower())
        rows = processed[:100]
        for row in rows:
            facts = release_facts[f"{row['parsed_title'].lower()}_{row['parsed_year']}"]
            row['release_count'] = len(facts['keys'])
            row['posted_at'] = facts['posted_at']
        checked_at = int(time.time() * 1000)
        if latest and not browse_query:
            try:
                indexer_browse.save_snapshot(directory, namespace, selected_indexer_id or 'all', started,
                                             {'results': rows, 'checked_at': checked_at, 'indexers': enabled_indexers})
            except (OSError, sqlite3.Error):
                app.logger.warning('Browse snapshot could not be saved')
        return jsonify({
            'results': rows,
            'checked_at': checked_at,
            'tmdb_enabled': bool(_tmdb_key),
            'all_indexers': sorted(indexer_names),
            'indexers': enabled_indexers,
            'selected_indexer_id': selected_indexer_id,
        })
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'Prowlarr returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/explore/indexers')
def explore_indexers():
    if not _prowlarr_url or not _prowlarr_key:
        return jsonify({'error': 'Prowlarr not configured â€” click âš™ Settings to enter your Prowlarr URL and API key.'}), 400
    try:
        return jsonify({'indexers': sorted(_fetch_enabled_prowlarr_indexers(), key=lambda ix: ix['name'].lower())})
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'Prowlarr returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/tmdb/discover')
def tmdb_discover():
    if not _tmdb_key:
        return jsonify({'error': 'TMDB key not configured — add it in ⚙ Settings.'}), 400
    list_name = request.args.get('list', 'trending_week')
    genre_id  = request.args.get('genre', '').strip()
    original_language = request.args.get('language', '').strip().lower()
    origin_country = request.args.get('country', '').strip().upper()
    min_votes = request.args.get('min_votes', '').strip()
    year_from = request.args.get('year_from', '').strip()
    year_to = request.args.get('year_to', '').strip()
    min_rating = request.args.get('min_rating', '').strip()
    sort_override = request.args.get('sort', '').strip()
    keyword_id = request.args.get('keyword_id', '').strip()
    keyword_name = request.args.get('keyword_name', '').strip()
    try:
        page, page_size, tmdb_pages, provider_offset = _tmdb_page_contract(
            request.args.get('page', '1'),
            request.args.get('page_size', '20'),
        )
    except ValueError as error:
        return jsonify({'error': str(error)}), 400

    # Sort strategy per list when using genre filter via /discover/movie
    _list_sort = {
        'trending_week': 'popularity.desc',
        'trending_today': 'popularity.desc',
        'now_playing':   'popularity.desc',
        'popular':       'popularity.desc',
        'upcoming':      'primary_release_date.desc',
        'top_rated':     'vote_average.desc',
        'best_all_time': 'vote_count.desc',
    }

    _ensure_tmdb_genres()
    try:
        advanced_discover = bool(
            list_name == 'catalog'
            or genre_id
            or original_language
            or origin_country
            or year_from
            or year_to
            or min_rating
            or min_votes
            or sort_override
            or keyword_id
        )
        if advanced_discover:
            sort_by = 'original_title.asc' if sort_override == 'title.asc' else (sort_override or _list_sort.get(list_name, 'popularity.desc'))
            params = urllib.parse.urlencode({
                'api_key':        _tmdb_key,
                'language':       'en-US',
                'sort_by':        sort_by,
                'page':           tmdb_pages[0],
            })
            if genre_id:
                params += '&with_genres=' + urllib.parse.quote(genre_id)
            if original_language:
                params += '&with_original_language=' + urllib.parse.quote(original_language)
            if origin_country:
                params += '&with_origin_country=' + urllib.parse.quote(origin_country)
            if keyword_id:
                params += '&with_keywords=' + urllib.parse.quote(keyword_id)
            if min_votes:
                params += '&vote_count.gte=' + urllib.parse.quote(min_votes)
            elif genre_id:
                params += '&vote_count.gte=50'
            if year_from:
                params += '&primary_release_date.gte=' + urllib.parse.quote(f'{year_from}-01-01')
            if year_to:
                params += '&primary_release_date.lte=' + urllib.parse.quote(f'{year_to}-12-31')
            if min_rating:
                params += '&vote_average.gte=' + urllib.parse.quote(min_rating)
            if list_name == 'top_rated':
                params += '&vote_average.gte=6.0'
            elif list_name == 'best_all_time':
                params += f"&vote_average.gte=7.5&vote_count.gte={urllib.parse.quote(min_votes or '5000')}"
            url = f"https://api.themoviedb.org/3/discover/movie?{params}"
        elif list_name == 'best_all_time':
            params = urllib.parse.urlencode({
                'api_key':            _tmdb_key,
                'language':           'en-US',
                'sort_by':            'vote_count.desc',
                'vote_average.gte':   '7.5',
                'vote_count.gte':     min_votes or '5000',
                'page':               tmdb_pages[0],
            })
            url = f"https://api.themoviedb.org/3/discover/movie?{params}"
        elif list_name == 'trending_today':
            url = (f"https://api.themoviedb.org/3/trending/movie/day"
                   f"?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US&page={tmdb_pages[0]}")
        else:
            endpoint_map = {
                'trending_week': 'https://api.themoviedb.org/3/trending/movie/week',
                'now_playing':   'https://api.themoviedb.org/3/movie/now_playing',
                'popular':       'https://api.themoviedb.org/3/movie/popular',
                'upcoming':      'https://api.themoviedb.org/3/movie/upcoming',
                'top_rated':     'https://api.themoviedb.org/3/movie/top_rated',
            }
            base_url = endpoint_map.get(list_name, endpoint_map['trending_week'])
            url = f"{base_url}?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US&page={tmdb_pages[0]}"

        window = _tmdb_discover_window(None, page, page_size, first_url=url, upcoming=list_name == 'upcoming')
        movies = []
        for m in window['results']:
            poster_path = m.get('poster_path', '')
            release = m.get('release_date', '') or ''
            year    = release[:4] if release else ''
            genre_ids = m.get('genre_ids', [])
            genres  = [_tmdb_genres[gid] for gid in genre_ids if gid in _tmdb_genres][:3]
            vote    = m.get('vote_average', 0)
            lang    = m.get('original_language', '')
            countries = m.get('origin_country', [])
            country_code = countries[0] if countries else _LANG_COUNTRY.get(lang, '')
            movies.append({
                'tmdb_id':    m.get('id'),
                'title':      m.get('title', ''),
                'original_title': m.get('original_title', ''),
                'original_language': m.get('original_language', ''),
                'year':       year,
                'poster_url': f"https://image.tmdb.org/t/p/w342{poster_path}" if poster_path else '',
                'genres':     genres,
                'tmdb_rating': f"{vote:.1f}" if isinstance(vote, (int, float)) and vote else '',
                'tmdb_vote_count': int(m.get('vote_count', 0) or 0),
                'plot':       m.get('overview', ''),
                'language':   _LANG_NAMES.get(lang, lang.upper() if lang else ''),
                'country':    country_code,
                'country_flag': _country_flag(country_code),
                'release_date': release,
                'adult': bool(m.get('adult', False)),
            })
        payload = {**window, 'results': movies}
        if keyword_id:
            payload['keyword'] = {
                'tmdb_id': keyword_id,
                'name': keyword_name,
            }
        return jsonify(payload)
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid TMDB API key — check Settings.'}), 401
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/tmdb/filter-options')
def tmdb_filter_options():
    if not _tmdb_key:
        return jsonify({'error': 'TMDB key not configured — add it in ⚙ Settings.'}), 400
    try:
        return jsonify(_load_tmdb_filter_options())
    except urllib.error.HTTPError as error:
        if error.code == 401:
            return jsonify({'error': 'Invalid TMDB API key — check Settings.'}), 401
        return jsonify({'error': f'TMDB returned HTTP {error.code}'}), 502
    except Exception as error:
        return jsonify({'error': str(error)}), 500


@app.route('/api/explore/search')
def explore_search():
    title = request.args.get('title', '').strip()
    year  = request.args.get('year', '').strip()
    if not title:
        return jsonify({'error': 'title required'}), 400
    if not _prowlarr_url or not _prowlarr_key:
        return jsonify({'error': 'Prowlarr not configured — add it in ⚙ Settings.'}), 400
    try:
        indexer_ids = []
        try:
            indexer_ids = _enabled_prowlarr_indexer_ids()
        except Exception:
            pass
        results = _prowlarr_search_movie(
            indexer_ids,
            {
                'title': title,
                'year': year,
                'imdb_id': request.args.get('imdb_id', '').strip(),
                'tmdb_id': request.args.get('tmdb_id', '').strip(),
            },
            timeout=SOURCE_SEARCH_QUERY_TIMEOUT_SECONDS,
            deadline_seconds=SOURCE_SEARCH_DEADLINE_SECONDS,
        )
        variants = _torrent_variants_from_prowlarr_results(results)
        return jsonify({'variants': variants})
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'Prowlarr returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/explore/search/jobs', methods=['POST'])
def explore_search_job_start():
    data = request.get_json(silent=True) or {}
    title = str(data.get('title', '') or '').strip()
    year = str(data.get('year', '') or '').strip()
    if not title:
        return jsonify({'error': 'title required'}), 400
    if not _prowlarr_url or not _prowlarr_key:
        return jsonify({'error': 'Prowlarr not configured — add it in ⚙ Settings.'}), 400
    snapshot = _create_source_search_job({
        'title': title,
        'year': year,
        'imdb_id': str(data.get('imdb_id', '') or '').strip(),
        'tmdb_id': str(data.get('tmdb_id', '') or '').strip(),
    })
    return jsonify(snapshot)


@app.route('/api/explore/search/jobs/<search_id>')
def explore_search_job_status(search_id):
    snapshot = _source_search_job_response(search_id)
    if not snapshot:
        return jsonify({'error': 'Source search job not found'}), 404
    return jsonify(snapshot)


@app.route('/api/tmdb/search')
def tmdb_search():
    if not _tmdb_key:
        return jsonify({'error': 'TMDB key not configured — add it in ⚙ Settings.'}), 400
    q = request.args.get('q', '').strip()
    if not q:
        return jsonify({'error': 'q (query) parameter required'}), 400
    year = request.args.get('year', '').strip()
    genre_id = request.args.get('genre', '').strip()
    original_language = request.args.get('language', '').strip().lower()
    origin_country = request.args.get('country', '').strip().upper()
    min_votes_raw = request.args.get('min_votes', '').strip()
    year_from = request.args.get('year_from', '').strip()
    year_to = request.args.get('year_to', '').strip()
    min_rating_raw = request.args.get('min_rating', '').strip()
    sort_override = request.args.get('sort', '').strip()
    try:
        min_votes = int(min_votes_raw or 0)
    except ValueError:
        min_votes = 0
    try:
        min_rating = float(min_rating_raw or 0)
    except ValueError:
        min_rating = 0
    try:
        page, page_size, tmdb_pages, provider_offset = _tmdb_page_contract(
            request.args.get('page', '1'),
            request.args.get('page_size', '20'),
        )
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    _ensure_tmdb_genres()
    try:
        params = urllib.parse.urlencode({
            'query': q, 'api_key': _tmdb_key,
            'language': 'en-US',
            'page': tmdb_pages[0],
            'include_adult': _tmdb_include_adult_value(request.args.get('include_adult')),
        })
        if year:
            params += '&year=' + urllib.parse.quote(year)
        url = f"https://api.themoviedb.org/3/search/movie?{params}"
        data = _tmdb_fetch_page_window(url, tmdb_pages)
        movies = []
        provider_results = data.get('results', [])
        for m in provider_results[provider_offset:provider_offset + page_size]:
            vote_count = int(m.get('vote_count', 0) or 0)
            if min_votes and vote_count < min_votes:
                continue
            genre_ids = m.get('genre_ids', [])
            if genre_id and genre_id not in {str(value) for value in genre_ids}:
                continue
            language_code = str(m.get('original_language', '') or '').strip().lower()
            if original_language and language_code != original_language:
                continue
            country_codes = [str(value).strip().upper() for value in (m.get('origin_country') or []) if str(value).strip()]
            if not country_codes and language_code:
                country_codes = [_LANG_COUNTRY.get(language_code, '')]
            if origin_country and origin_country not in country_codes:
                continue
            release = m.get('release_date', '') or ''
            release_year = release[:4]
            if year_from and (not release_year or release_year < year_from):
                continue
            if year_to and (not release_year or release_year > year_to):
                continue
            vote = m.get('vote_average', 0)
            if min_rating and float(vote or 0) < min_rating:
                continue
            poster_path = m.get('poster_path', '')
            movie_year = release[:4] if release else ''
            genres  = [_tmdb_genres[gid] for gid in genre_ids if gid in _tmdb_genres][:3]
            lang    = language_code
            country_code = country_codes[0] if country_codes else ''
            movies.append({
                'tmdb_id':    m.get('id'),
                'title':      m.get('title', ''),
                'original_title': m.get('original_title', ''),
                'original_language': m.get('original_language', ''),
                'year':       movie_year,
                'poster_url': f"https://image.tmdb.org/t/p/w342{poster_path}" if poster_path else '',
                'genres':     genres,
                'tmdb_rating': f"{vote:.1f}" if isinstance(vote, (int, float)) and vote else '',
                'tmdb_vote_count': vote_count,
                'popularity': float(m.get('popularity', 0) or 0),
                'plot':       m.get('overview', ''),
                'language':   _LANG_NAMES.get(lang, lang.upper() if lang else ''),
                'country':    country_code,
                'country_flag': _country_flag(country_code),
                'release_date': release,
            })
        if sort_override == 'popularity.desc':
            movies.sort(key=lambda movie: float(movie.get('popularity') or 0), reverse=True)
        elif sort_override == 'vote_average.desc':
            movies.sort(key=lambda movie: float(movie.get('tmdb_rating') or 0), reverse=True)
        elif sort_override == 'vote_count.desc':
            movies.sort(key=lambda movie: int(movie.get('tmdb_vote_count') or 0), reverse=True)
        elif sort_override == 'primary_release_date.desc':
            movies.sort(key=lambda movie: movie.get('release_date') or '', reverse=True)
        elif sort_override == 'title.asc':
            movies.sort(key=lambda movie: str(movie.get('title') or '').casefold())
        return jsonify({
            'results': movies,
            'page': page,
            'total_results': data.get('total_results', 0),
            'criteria_applied': bool(genre_id or original_language or origin_country or min_votes or year_from or year_to or min_rating or sort_override),
            **_tmdb_page_metadata(
                data.get('total_pages', 1),
                page_size,
                data.get('total_results'),
            ),
        })
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid TMDB API key — check Settings.'}), 401
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/tmdb/people/search')
def tmdb_people_search():
    if not _tmdb_key:
        return jsonify({'error': 'TMDB key not configured — add it in ⚙ Settings.'}), 400
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify({'error': 'q (query) parameter required'}), 400
    try:
        page, page_size, tmdb_pages, provider_offset = _tmdb_page_contract(
            request.args.get('page', '1'),
            request.args.get('page_size', '20'),
        )
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    try:
        def people_search_url(search_query, provider_page):
            params = urllib.parse.urlencode({
                'api_key': _tmdb_key,
                'query': search_query,
                'language': 'en-US',
                'include_adult': _tmdb_include_adult_value(request.args.get('include_adult')),
                'page': provider_page,
            })
            return f"https://api.themoviedb.org/3/search/person?{params}"

        data = _tmdb_fetch_page_window(
            people_search_url(query, tmdb_pages[0]),
            tmdb_pages,
        )
        people = (data.get('results', []) or [])[provider_offset:provider_offset + page_size]
        used_split_fallback = False
        normalized_query = re.sub(r'[^a-z0-9]', '', query.casefold())
        if not people and page == 1 and normalized_query == query.casefold() and len(normalized_query) >= 5:
            candidates = {}
            for index in range(2, len(query) - 1):
                split_data = _tmdb_fetch_provider_page(
                    people_search_url(f"{query[:index]} {query[index:]}", 1)
                )
                for person in split_data.get('results', []) or []:
                    normalized_name = re.sub(r'[^a-z0-9]', '', str(person.get('name', '') or '').casefold())
                    if normalized_name == normalized_query:
                        candidates[str(person.get('id', '') or '')] = person
                if candidates:
                    break
            if candidates:
                people = list(candidates.values())
                used_split_fallback = True
        results = []
        for person in people:
            person_id = str(person.get('id', '') or '').strip()
            if not person_id:
                continue
            known_for = []
            for credit in (person.get('known_for') or [])[:3]:
                title = str(credit.get('title') or credit.get('name') or '').strip()
                if title:
                    known_for.append(title)
            results.append({
                'tmdb_id': person_id,
                'name': person.get('name', ''),
                'profile_url': _tmdb_image_url(person.get('profile_path'), 'w185'),
                'known_for_department': person.get('known_for_department', ''),
                'known_for': known_for,
                'popularity': float(person.get('popularity', 0) or 0),
            })
        return jsonify({
            'results': results,
            'page': page,
            **_tmdb_page_metadata(
                1 if used_split_fallback else data.get('total_pages', 1),
                page_size,
                len(results) if used_split_fallback else data.get('total_results'),
            ),
            'total_results': len(results) if used_split_fallback else data.get('total_results', len(results)),
        })
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid TMDB API key — check Settings.'}), 401
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/tmdb/keywords/search')
def tmdb_keywords_search():
    if not _tmdb_key:
        return jsonify({'error': 'TMDB key not configured - add it in Settings.'}), 400
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify({'error': 'q (query) parameter required'}), 400
    try:
        page, page_size, tmdb_pages, provider_offset = _tmdb_page_contract(
            request.args.get('page', '1'),
            request.args.get('page_size', '20'),
        )
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    try:
        params = urllib.parse.urlencode({
            'api_key': _tmdb_key,
            'query': query,
            'page': tmdb_pages[0],
        })
        url = f"https://api.themoviedb.org/3/search/keyword?{params}"
        data = _tmdb_fetch_page_window(url, tmdb_pages)

        results = []
        seen = set()
        provider_results = data.get('results', []) or []
        for keyword in provider_results[provider_offset:provider_offset + page_size]:
            keyword_id = str(keyword.get('id', '') or '').strip()
            name = str(keyword.get('name', '') or '').strip()
            if not keyword_id or not name or keyword_id in seen:
                continue
            seen.add(keyword_id)
            results.append({
                'tmdb_id': keyword_id,
                'name': name,
            })
        return jsonify({
            'results': results,
            'page': page,
            **_tmdb_page_metadata(
                data.get('total_pages', 1),
                page_size,
                data.get('total_results'),
            ),
            'total_results': int(data.get('total_results', len(results)) or 0),
        })
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid TMDB API key - check Settings.'}), 401
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/tmdb/match-apply', methods=['POST'])
def tmdb_match_apply():
    global _library_cache
    body = request.get_json(force=True, silent=True) or {}
    path = str(body.get('path', '') or '').strip()
    tmdb_id = str(body.get('tmdb_id', '') or '').strip()
    if not path:
        return jsonify({'error': 'path is required'}), 400
    if not tmdb_id:
        return jsonify({'error': 'tmdb_id is required'}), 400
    abs_path = os.path.abspath(path)
    if not _path_library_root(abs_path):
        return jsonify({'error': 'Path is outside the allowed movies directory'}), 403
    if not os.path.isfile(abs_path):
        return jsonify({'error': 'File not found'}), 404
    try:
        store = _metadata_store()
        metadata = _fetch_tmdb_metadata_by_id(tmdb_id, store=store, refresh=True, match_source='manual_tmdb')
        if not metadata:
            movie = body.get('movie') or body
            metadata = _normalize_tmdb_metadata({**movie, 'tmdb_id': tmdb_id, 'match_source': 'manual_tmdb'})
        facts = _metadata_file_facts(abs_path, probe=False)
        match = store.apply_tmdb_match(abs_path, metadata, facts=facts)
        canonical = _relational_canonical_for_path(abs_path, store=store)
        _resolve_identity_audit_path(abs_path)
        _library_cache.pop('items', None)
        return jsonify({
            'success': True,
            'match': match,
            'canonical_metadata': canonical,
            'catalog_generation': store.catalog.generation('media'),
        })
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/metadata/refresh', methods=['POST'])
def refresh_file_metadata():
    global _library_cache
    body = request.get_json(force=True, silent=True) or {}
    path = str(body.get('path', '') or '').strip()
    if not path:
        return jsonify({'error': 'path is required'}), 400
    abs_path = os.path.abspath(path)
    if not _path_library_root(abs_path):
        return jsonify({'error': 'Path is outside the allowed movies directory'}), 403
    if not os.path.isfile(abs_path):
        return jsonify({'error': 'File not found'}), 404
    try:
        store = _metadata_store()
        _auto_sync_plex(force=bool(body.get('force_plex')))
        parsed_title, parsed_year = parse_movie_title(os.path.basename(abs_path))
        plex_data = dict(_plex_cache.get(_norm(abs_path), {}) or _plex_matched_by_fname.get(os.path.basename(abs_path).lower(), {}) or {})
        file_facts = {'path': abs_path, 'filename': os.path.basename(abs_path), 'parsed_title': parsed_title, 'parsed_year': parsed_year}
        tmdb_data = _tmdb_metadata_for_file(file_facts, plex_data=plex_data, store=store, refresh=True)
        file_record = store._read_json(store.files_file, {'files': {}}).get('files', {}).get(store._key(abs_path), {})
        canonical = _relational_canonical_for_path(abs_path, store=store)
        if not canonical:
            canonical = _build_canonical_metadata(
                file_facts,
                plex_data=plex_data,
                tmdb_data=tmdb_data,
                manual_match=store.get_manual_match(abs_path),
                display_provider=file_record.get('display_provider', ''),
                file_record=file_record,
            )
        store.update_file_record(abs_path, {
            **file_facts,
            'metadata_status': canonical.get('status', 'unmatched'),
            'metadata_source': canonical.get('source', ''),
            'metadata_accepted': bool(canonical.get('accepted')),
            'display_provider': file_record.get('display_provider', ''),
            'tmdb_id': canonical.get('tmdb_id', ''),
            'imdb_id': canonical.get('imdb_id', ''),
        })
        canonical = _relational_canonical_for_path(abs_path, store=store)
        _resolve_identity_audit_path(abs_path)
        _library_cache.pop('items', None)
        return jsonify({
            'success': True,
            'canonical_metadata': canonical,
            'tmdb_candidate': tmdb_data,
            'catalog_generation': store.catalog.generation('media'),
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _metadata_override_context_for_path(path):
    abs_path = os.path.abspath(str(path or '').strip())
    if not path:
        raise ValueError('path is required')
    if not _path_library_root(abs_path):
        raise PermissionError('Path is outside the allowed movies directory')
    if not os.path.isfile(abs_path):
        raise FileNotFoundError('File not found')
    store = _metadata_store()
    snapshot = store.snapshot()
    facts = _metadata_file_facts(abs_path, probe=False)
    key = store._key(abs_path)
    plex_data = dict(
        snapshot.get('plex_files', {}).get(key, {})
        or _plex_cache.get(_norm(abs_path), {})
        or _plex_matched_by_fname.get(facts['filename'].lower(), {})
        or {}
    )
    provider = _relational_canonical_for_path(abs_path, store=store, include_overrides=False)
    if not provider.get('accepted'):
        raise RuntimeError('Metadata correction requires an accepted Library movie')
    identity = _poster_identity_for_movie(facts, provider, plex_data)
    override = store.get_metadata_override(identity, snapshot=snapshot)
    effective = _relational_canonical_for_path(abs_path, store=store, include_overrides=True)
    return {
        'path': abs_path,
        'store': store,
        'provider': provider,
        'effective': effective,
        'identity': identity,
        'override': override,
        'display_provider': str(snapshot.get('files', {}).get(key, {}).get('display_provider', '') or ''),
    }


def _metadata_override_api_error(error):
    if isinstance(error, PermissionError):
        return jsonify({'error': str(error)}), 403
    if isinstance(error, FileNotFoundError):
        return jsonify({'error': str(error)}), 404
    if isinstance(error, RuntimeError):
        return jsonify({'error': str(error)}), 409
    return jsonify({'error': str(error)}), 400


@app.route('/api/metadata/override', methods=['GET', 'POST', 'DELETE'])
def metadata_override():
    global _library_cache
    body = request.get_json(silent=True) or {}
    path = request.args.get('path', '') if request.method == 'GET' else body.get('path', '')
    try:
        context = _metadata_override_context_for_path(path)
        if request.method == 'POST':
            title = str(body.get('title') or context['provider'].get('title') or '').strip()
            year = str(body.get('year') or '').strip()
            override = context['store'].save_metadata_override(
                context['identity'],
                title=title,
                year=year,
            )
            _resolve_identity_audit_path(context['path'])
            _library_cache = {}
            effective = _apply_metadata_override(
                context['provider'],
                context['identity'],
                store=context['store'],
            )
            return jsonify({
                'success': True,
                'identity': context['identity'],
                'provider': context['provider'],
                'effective': effective,
                'override': override,
            })
        if request.method == 'DELETE':
            context['store'].reset_metadata_override(context['identity'])
            _library_cache = {}
            return jsonify({
                'success': True,
                'identity': context['identity'],
                'provider': context['provider'],
                'effective': context['provider'],
                'override': {},
            })
        return jsonify({
            'identity': context['identity'],
            'provider': context['provider'],
            'effective': context['effective'],
            'override': context['override'],
            'display_provider': context['display_provider'],
            'providers': _metadata_provider_status(),
        })
    except Exception as error:
        return _metadata_override_api_error(error)


_MAX_POSTER_BYTES = 10 * 1024 * 1024


def _poster_image_extension(data):
    if data.startswith(b'\xff\xd8\xff'):
        return '.jpg'
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return '.png'
    if len(data) >= 12 and data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return '.webp'
    return ''


def _download_poster_image(url):
    parsed = urllib.parse.urlparse(str(url or ''))
    if parsed.scheme not in {'http', 'https'} or not parsed.netloc:
        raise ValueError('Poster URL must use HTTP or HTTPS')
    req = urllib.request.Request(url, headers={'Accept': 'image/*', 'User-Agent': 'CinemaParadiso/2.6'})
    with urllib.request.urlopen(req, timeout=20) as response:
        data = response.read(_MAX_POSTER_BYTES + 1)
    if len(data) > _MAX_POSTER_BYTES:
        raise ValueError('Poster image exceeds 10 MB')
    extension = _poster_image_extension(data)
    if not extension:
        raise ValueError('Poster must be a JPEG, PNG, or WebP image')
    return data, extension


def _poster_context_for_path(path):
    abs_path = os.path.abspath(str(path or '').strip())
    if not path:
        raise ValueError('path is required')
    if not _path_library_root(abs_path):
        raise PermissionError('Path is outside the allowed movies directory')
    if not os.path.isfile(abs_path):
        raise FileNotFoundError('File not found')
    store = _metadata_store()
    snapshot = store.snapshot()
    facts = _metadata_file_facts(abs_path, probe=False)
    filename = facts['filename']
    plex_data = dict(_plex_cache.get(_norm(abs_path), {}) or _plex_matched_by_fname.get(filename.lower(), {}) or {})
    file_record = snapshot.get('files', {}).get(store._key(abs_path), {})
    display_provider = file_record.get('display_provider', '')
    if display_provider == 'plex':
        plex_data = {
            **plex_data,
            **dict(snapshot.get('plex_files', {}).get(store._key(abs_path), {}) or {}),
        }
    plex_thumb = plex_data.get('plex_thumb', '')
    if plex_thumb and _plex_url and _plex_token and not plex_data.get('plex_poster'):
        plex_data['plex_poster'] = f"{_plex_url}{plex_thumb}?X-Plex-Token={_plex_token}"
    tmdb_data = store.get_tmdb_metadata_from_snapshot(file_record.get('tmdb_id'), snapshot)
    base_canonical = _relational_canonical_for_path(abs_path, store=store, include_overrides=False)
    if not base_canonical.get('accepted'):
        raise RuntimeError('Poster editing requires an accepted Library movie')
    identity = _poster_identity_for_movie(facts, base_canonical, plex_data)
    canonical = _relational_canonical_for_path(abs_path, store=store, include_overrides=True)
    return {
        'path': abs_path,
        'store': store,
        'snapshot': snapshot,
        'facts': facts,
        'plex_data': plex_data,
        'tmdb_data': tmdb_data,
        'base_canonical': base_canonical,
        'canonical': canonical,
        'identity': identity,
    }


def _tmdb_poster_options(tmdb_id):
    tmdb_id = str(tmdb_id or '').strip()
    if not tmdb_id or not _tmdb_key:
        return []
    params = urllib.parse.urlencode({'api_key': _tmdb_key, 'include_image_language': 'en,null'})
    req = urllib.request.Request(
        f"https://api.themoviedb.org/3/movie/{urllib.parse.quote(tmdb_id)}/images?{params}",
        headers={'Accept': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=10) as response:
        data = _json.loads(response.read().decode())
    return [
        {
            'source': 'tmdb',
            'url': _tmdb_image_url(poster.get('file_path'), 'w500'),
            'label': 'TMDB poster',
            'width': poster.get('width', 0),
            'height': poster.get('height', 0),
        }
        for poster in (data.get('posters') or [])[:24]
        if poster.get('file_path')
    ]


def _poster_options_result_for_path(path):
    context = _poster_context_for_path(path)
    canonical = context['canonical']
    plex_data = context['plex_data']
    options = []
    providers = {
        'tmdb': {'available': False, 'message': ''},
        'plex': {'available': False, 'message': ''},
    }
    tmdb_id = canonical.get('tmdb_id') or context['tmdb_data'].get('tmdb_id')
    if not tmdb_id and _tmdb_key:
        title = canonical.get('title', '')
        year = canonical.get('year', '')
        if title:
            try:
                candidates = _smart_match_tmdb_search(title, year)
                exact = next((
                    candidate for candidate in candidates
                    if _same_public_identity(
                        title,
                        year,
                        candidate.get('title') or candidate.get('name', ''),
                        _year_from_movie(candidate),
                    )
                ), None)
                if exact:
                    tmdb_id = str(exact.get('id', '') or '').strip()
                else:
                    providers['tmdb']['message'] = 'No exact TMDB identity matched this movie title and year.'
            except Exception as error:
                providers['tmdb']['message'] = f'TMDB poster lookup failed: {error}'
        else:
            providers['tmdb']['message'] = 'Accepted movie metadata has no title for TMDB lookup.'
    elif not tmdb_id and not _tmdb_key:
        providers['tmdb']['message'] = 'TMDB is not configured.'
    if tmdb_id:
        try:
            tmdb_options = _tmdb_poster_options(tmdb_id)
            options.extend(tmdb_options)
            providers['tmdb']['available'] = bool(tmdb_options)
            if not tmdb_options:
                providers['tmdb']['message'] = 'TMDB has no poster images for this movie.'
        except Exception as error:
            current_tmdb = context['tmdb_data'].get('poster_url', '')
            if current_tmdb:
                options.append({'source': 'tmdb', 'url': current_tmdb, 'label': 'Current TMDB poster'})
                providers['tmdb']['available'] = True
                providers['tmdb']['message'] = f'TMDB image list failed; showing the saved TMDB poster: {error}'
            else:
                providers['tmdb']['message'] = f'TMDB poster lookup failed: {error}'
    plex_poster = plex_data.get('plex_poster', '')
    if plex_poster:
        options.append({'source': 'plex', 'url': plex_poster, 'label': 'Plex poster'})
        providers['plex']['available'] = True
    else:
        providers['plex']['message'] = 'No Plex poster is available for this movie.'
    unique = []
    seen = set()
    for option in options:
        url = option.get('url', '')
        if url and url not in seen:
            unique.append(option)
            seen.add(url)
    return {
        'options': unique,
        'identity': context['identity'],
        'providers': providers,
        'default_poster_url': context['base_canonical'].get('poster_url', ''),
    }


def _poster_options_for_path(path):
    result = _poster_options_result_for_path(path)
    return result['options'], result['identity']


def _poster_api_error(error):
    if isinstance(error, PermissionError):
        return jsonify({'error': str(error)}), 403
    if isinstance(error, FileNotFoundError):
        return jsonify({'error': str(error)}), 404
    if isinstance(error, RuntimeError):
        return jsonify({'error': str(error)}), 409
    return jsonify({'error': str(error)}), 400


def _ingest_saved_custom_poster(path, override):
    try:
        candidate = _catalog_repository().owned_movie(path=path)
        movie_key = (candidate.get('relational_canonical') or {}).get('movie_key', '') if candidate else ''
        filename = Path(urllib.parse.unquote(urllib.parse.urlsplit(override.get('poster_url', '')).path)).name
        source_path = (_metadata_store().posters_dir / filename).resolve()
        if movie_key and source_path.is_file():
            _media_asset_service().ingest_custom_file(
                movie_key, source_path, source_name=override.get('id') or filename
            )
    except (OSError, ValueError, MediaAssetError):
        # The legacy custom route remains a safe fallback until the resumable migration retries it.
        return None
    return True


@app.route('/api/library/posters')
def library_poster_options():
    try:
        result = _poster_options_result_for_path(request.args.get('path', ''))
        store = _metadata_store()
        return jsonify({
            **result,
            'override': store.get_poster_override(result['identity']),
        })
    except Exception as error:
        return _poster_api_error(error)


@app.route('/api/library/posters/select', methods=['POST'])
def library_poster_select():
    global _library_cache
    body = request.get_json(silent=True) or {}
    try:
        options, identity = _poster_options_for_path(body.get('path', ''))
        source = str(body.get('source', '') or '')
        url = str(body.get('url', '') or '')
        selected = next((option for option in options if option.get('source') == source and option.get('url') == url), None)
        if not selected:
            raise ValueError('Poster option is not available for this Library movie')
        image_bytes, extension = _download_poster_image(url)
        override = _metadata_store().save_poster_override(identity, source, image_bytes, extension)
        _ingest_saved_custom_poster(body.get('path', ''), override)
        _library_cache = {}
        return jsonify({'success': True, 'override': override})
    except Exception as error:
        return _poster_api_error(error)


@app.route('/api/library/posters/upload', methods=['POST'])
def library_poster_upload():
    global _library_cache
    try:
        context = _poster_context_for_path(request.form.get('path', ''))
        upload = request.files.get('poster')
        if upload is None:
            raise ValueError('poster file is required')
        image_bytes = upload.stream.read(_MAX_POSTER_BYTES + 1)
        if len(image_bytes) > _MAX_POSTER_BYTES:
            raise ValueError('Poster image exceeds 10 MB')
        extension = _poster_image_extension(image_bytes)
        if not extension:
            raise ValueError('Poster must be a JPEG, PNG, or WebP image')
        override = context['store'].save_poster_override(context['identity'], 'local', image_bytes, extension)
        _ingest_saved_custom_poster(request.form.get('path', ''), override)
        _library_cache = {}
        return jsonify({'success': True, 'override': override})
    except Exception as error:
        return _poster_api_error(error)


@app.route('/api/library/posters/reset', methods=['POST'])
def library_poster_reset():
    global _library_cache
    body = request.get_json(silent=True) or {}
    try:
        context = _poster_context_for_path(body.get('path', ''))
        movie_key = (context.get('base_canonical') or {}).get('movie_key', '')
        context['store'].reset_poster_override(context['identity'])
        if movie_key:
            _media_asset_service().reset_custom_poster(movie_key)
        _library_cache = {}
        return jsonify({
            'success': True,
            'override': {},
            'poster_url': context['base_canonical'].get('poster_url', ''),
        })
    except Exception as error:
        return _poster_api_error(error)


@app.route('/api/library/posters/image/<path:filename>')
def library_poster_image(filename):
    if Path(filename).name != filename:
        return jsonify({'error': 'Invalid poster filename'}), 400
    return send_from_directory(_metadata_store().posters_dir, filename)


@app.route('/api/assets/<checksum>')
def local_media_asset(checksum):
    checksum = str(checksum or '').lower()
    if not re.fullmatch(r'[a-f0-9]{64}', checksum):
        return jsonify({'error': 'Invalid asset checksum'}), 400
    service = _media_asset_service()
    asset = service.lookup(checksum=checksum)
    if not asset:
        return jsonify({'error': 'Artwork asset was not found'}), 404
    path = Path(asset['local_path']).resolve()
    try:
        path.relative_to(service.assets_root)
    except ValueError:
        return jsonify({'error': 'Artwork path is outside managed storage'}), 409
    if not path.is_file():
        return jsonify({'error': 'Artwork file is unavailable'}), 404
    response = send_file(path, mimetype=asset['mime_type'], conditional=True, max_age=31536000)
    response.set_etag(checksum)
    response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    return response


@app.route('/api/artwork/backfill', methods=['GET', 'POST'])
def artwork_backfill():
    service = _media_asset_service()
    if request.method == 'GET':
        return jsonify(service.status())
    body = request.get_json(silent=True) or {}
    if body.get('queue', True):
        service.migrate_custom_posters(_metadata_store().posters_dir)
        service.queue_owned_artwork()
    if body.get('background', True):
        threading.Thread(
            target=service.run_backfill,
            kwargs={
                'limit': min(max(int(body.get('limit', 200) or 200), 1), 2000),
                'workers': min(max(int(body.get('workers', 4) or 4), 1), 8),
            },
            name='cinema-artwork-backfill', daemon=True,
        ).start()
        return jsonify({**service.status(), 'started': True}), 202
    return jsonify(service.run_backfill(
        limit=min(max(int(body.get('limit', 200) or 200), 1), 2000),
        workers=min(max(int(body.get('workers', 4) or 4), 1), 8),
    ))


@app.route('/api/artwork/cleanup', methods=['POST'])
def artwork_cleanup():
    body = request.get_json(silent=True) or {}
    return jsonify(_media_asset_service().cleanup_temporary(
        grace_seconds=max(int(body.get('grace_seconds', 7 * 86400) or 0), 0)
    ))


def _normalize_tmdb_person(person, include_character=False):
    name = person.get('name', '')
    if not name:
        return None
    result = {
        'id': str(person.get('id', '') or ''),
        'name': name,
        'profile_url': _tmdb_image_url(person.get('profile_path')),
    }
    if include_character:
        result['character'] = person.get('character', '')
    return result



def _tmdb_release_schedule(data):
    regions = _tmdb_release_regions(data)
    if regions is None:
        return {}

    cinema_dates = set()
    digital_dates = set()
    for region in regions:
        for release in _tmdb_region_releases(region):
            release_type = release.get('type')
            if release_type not in (2, 3, 4):
                continue
            value = str(release.get('release_date') or '')
            if not re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:T.+)?', value):
                continue
            try:
                day = datetime.date.fromisoformat(value[:10]).isoformat()
            except ValueError:
                continue
            (digital_dates if release_type == 4 else cinema_dates).add(day)

    return {'release_schedule': {
        'primary_release_date': str(data.get('release_date') or ''),
        'cinema_dates': sorted(cinema_dates),
        'first_digital_date': min(digital_dates, default=''),
    }}


def _normalize_tmdb_details_payload(data):
    directors = []
    for person in data.get('credits', {}).get('crew', []) or []:
        if person.get('job') != 'Director':
            continue
        normalized = _normalize_tmdb_person(person)
        if normalized:
            directors.append(normalized)

    writer_jobs = {'Writer': 0, 'Screenplay': 1, 'Story': 2, 'Novel': 3}
    writers = []
    seen_writers = set()
    writer_credits = sorted(
        (
            person for person in data.get('credits', {}).get('crew', []) or []
            if person.get('job') in writer_jobs
        ),
        key=lambda person: writer_jobs.get(person.get('job'), 99),
    )
    for person in writer_credits:
        normalized = _normalize_tmdb_person(person)
        if not normalized:
            continue
        writer_key = normalized.get('id') or normalized.get('name', '').casefold()
        if writer_key in seen_writers:
            continue
        seen_writers.add(writer_key)
        normalized['job'] = person.get('job', '')
        writers.append(normalized)

    cast = []
    for person in (data.get('credits', {}).get('cast', []) or [])[:9]:
        normalized = _normalize_tmdb_person(person, include_character=True)
        if normalized:
            cast.append(normalized)

    collection = {}
    raw_collection = data.get('belongs_to_collection') or {}
    if raw_collection.get('id') and raw_collection.get('name'):
        collection = {
            'id': str(raw_collection.get('id')),
            'name': raw_collection.get('name', ''),
            'poster_url': _tmdb_image_url(raw_collection.get('poster_path')),
            'backdrop_url': _tmdb_image_url(raw_collection.get('backdrop_path'), 'w780'),
        }

    trailer_url = ''
    videos = data.get('videos', {}).get('results', []) or []
    official_trailers = [
        v for v in videos
        if v.get('site') == 'YouTube'
        and v.get('type') == 'Trailer'
        and v.get('key')
        and v.get('official', False)
    ]
    trailer = official_trailers[0] if official_trailers else next(
        (v for v in videos if v.get('site') == 'YouTube' and v.get('type') == 'Trailer' and v.get('key')),
        None
    )
    if trailer:
        trailer_url = f"https://www.youtube.com/watch?v={trailer.get('key')}"

    certification = str(data.get('certification', '') or '').strip()
    if not certification:
        us_release_dates = next((
            _tmdb_region_releases(region)
            for region in _tmdb_release_regions(data) or []
            if region.get('iso_3166_1') == 'US'
        ), [])
        certification_candidates = [
            release for release in us_release_dates
            if str(release.get('certification', '') or '').strip()
        ]
        certification_candidates.sort(key=lambda release: (
            {3: 0, 2: 1, 4: 2, 1: 3, 5: 4, 6: 5}.get(release.get('type'), 99),
            str(release.get('release_date', '') or ''),
        ))
        if certification_candidates:
            certification = str(certification_candidates[0].get('certification') or '').strip()

    raw_keywords = data.get('keywords', [])
    if isinstance(raw_keywords, dict):
        raw_keywords = raw_keywords.get('keywords', []) or raw_keywords.get('results', []) or []
    keywords = []
    seen_keywords = set()
    for keyword in raw_keywords or []:
        name = str(keyword.get('name', '') if isinstance(keyword, dict) else keyword or '').strip()
        key = name.casefold()
        if not name or key in seen_keywords:
            continue
        seen_keywords.add(key)
        keywords.append(name)

    return {
        'director': directors[0] if directors else {},
        'directors': directors,
        'writers': writers,
        'cast': cast,
        'collection': collection,
        'certification': certification,
        'keywords': keywords[:12],
        'trailer_url': trailer_url,
        'runtime': data.get('runtime'),
        'tagline': data.get('tagline', ''),
        'release_date': data.get('release_date', '') or '',
        **_tmdb_release_schedule(data),
        'release_years': _tmdb_release_year_values(data),
        'release_years_checked_at': time.time() if 'release_dates' in data else 0,
        'credits_projection_version': 2,
    }


def _normalize_tmdb_movie_summary(movie, fallback_title='', fallback_year=''):
    normalized = _normalize_tmdb_metadata({
        **(movie or {}),
        'title': movie.get('title') or movie.get('name') or fallback_title,
        'year': _year_from_movie(movie, fallback_year),
    })
    normalized['genres'] = normalized.get('genres', [])[:3]
    return normalized


def _library_metadata_from_tmdb_response(raw, tmdb_id, checked_at):
    metadata = _normalize_tmdb_metadata(raw)
    try:
        metadata.update(tmdb_vote_observation(raw, tmdb_id, checked_at))
    except ValueError:
        # Incomplete provider details may still supply a title, artwork or credits.
        metadata.pop('tmdb_rating', None)
        metadata.pop('tmdb_vote_count', None)
    return metadata


def _fetch_tmdb_metadata_by_id(tmdb_id, store=None, refresh=False, match_source='', *, raise_errors=False):
    tmdb_id = str(tmdb_id or '').strip()
    if not tmdb_id:
        return {}
    store = store or _metadata_store()
    cached = store.get_tmdb_metadata(tmdb_id)
    if cached and not refresh and (_tmdb_metadata_contract_complete(cached) or not _tmdb_key):
        return {**cached, **({'match_source': match_source} if match_source else {})}
    if not _tmdb_key:
        return cached or {}
    try:
        safe_id = urllib.parse.quote(tmdb_id)
        url = (f"https://api.themoviedb.org/3/movie/{safe_id}"
               f"?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US"
               f"&append_to_response=credits,videos,release_dates,keywords")
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        checked_at = time.time()
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = _json.loads(resp.read().decode())
        if str(raw.get('id')) != tmdb_id:
            raise ValueError('TMDB response identity mismatch')
        metadata = _library_metadata_from_tmdb_response(raw, tmdb_id, checked_at)
        metadata.update(_normalize_tmdb_details_payload(raw))
        metadata['tmdb_id'] = tmdb_id
        if match_source:
            metadata['match_source'] = match_source
        return store.save_tmdb_metadata(metadata)
    except Exception:
        if raise_errors:
            raise
        return cached or {}


def _fetch_tmdb_metadata_by_imdb(imdb_id, store=None, match_source='', *, raise_errors=False):
    imdb_id = str(imdb_id or '').strip()
    if not imdb_id or not _tmdb_key:
        return {}
    store = store or _metadata_store()
    try:
        safe_id = urllib.parse.quote(imdb_id)
        url = (f"https://api.themoviedb.org/3/find/{safe_id}"
               f"?api_key={urllib.parse.quote(_tmdb_key)}&external_source=imdb_id&language=en-US")
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        checked_at = time.time()
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = _json.loads(resp.read().decode())
        movie = next(iter(raw.get('movie_results') or []), {})
        tmdb_id = str(movie.get('id') or '')
        if not tmdb_id:
            return {}
        metadata = _library_metadata_from_tmdb_response(movie, tmdb_id, checked_at)
        metadata.update(_normalize_tmdb_details_payload(movie))
        metadata.update({
            'tmdb_id': tmdb_id,
            'imdb_id': imdb_id,
        })
        if match_source:
            metadata['match_source'] = match_source
        return store.save_tmdb_metadata(metadata)
    except Exception:
        if raise_errors:
            raise
        return {}


def _tmdb_card_projection_is_complete(metadata):
    metadata = metadata or {}
    return bool(
        metadata.get('tmdb_id')
        and metadata.get('title')
        and (
            metadata.get('genres')
            or metadata.get('tmdb_rating')
            or metadata.get('plot')
            or metadata.get('backdrop_url')
        )
    )


def _tmdb_metadata_contract_complete(metadata):
    metadata = metadata or {}
    return bool(
        _tmdb_card_projection_is_complete(metadata)
        and 'cast' in metadata
        and 'directors' in metadata
        and 'writers' in metadata
        and 'certification' in metadata
        and 'keywords' in metadata
    )


def _tmdb_card_projection_by_id(tmdb_id, store=None):
    tmdb_id = str(tmdb_id or '').strip()
    if not tmdb_id:
        return {}
    store = store or _metadata_store()
    cached = store.get_tmdb_metadata(tmdb_id) or {}
    return cached if _tmdb_card_projection_is_complete(cached) else {}


def _plex_thumb_from_poster_url(poster_url):
    path = urllib.parse.urlparse(str(poster_url or '')).path
    if not re.fullmatch(r'/library/metadata/[^/]+/thumb/[^/]+', path):
        return ''
    return path


def _plex_card_projection_by_poster_url(poster_url, store=None):
    store = store or _metadata_store()
    plex_metadata = store.get_plex_metadata_by_poster_url(poster_url) or {}
    if not plex_metadata:
        return {}
    tmdb_id = str(plex_metadata.get('tmdb_id', '') or '').strip()
    if tmdb_id:
        return _tmdb_card_projection_by_id(tmdb_id, store=store)
    directors = list(plex_metadata.get('plex_directors') or [])
    return {
        'tmdb_id': '',
        'imdb_id': str(plex_metadata.get('imdb_id', '') or ''),
        'title': plex_metadata.get('plex_title', ''),
        'year': str(plex_metadata.get('plex_year', '') or ''),
        'poster_url': plex_metadata.get('plex_poster', '') or str(poster_url or ''),
        'genres': list(plex_metadata.get('plex_genres') or []),
        'tmdb_rating': str(plex_metadata.get('plex_rating', '') or ''),
        'tmdb_vote_count': 0,
        'plot': plex_metadata.get('plex_summary', ''),
        'language': plex_metadata.get('plex_language', ''),
        'country': plex_metadata.get('plex_country', ''),
        'country_flag': plex_metadata.get('plex_country_flag', ''),
        'directors': directors,
        'director': directors[0] if directors else {},
        'cast': list(plex_metadata.get('plex_cast') or []),
        'collection': {},
        'trailer_url': '',
        'match_source': 'plex_cache',
    }


def _movie_card_projection(movie, store=None):
    movie = movie or {}
    tmdb_id = str(movie.get('tmdb_id', '') or '').strip()
    if tmdb_id:
        return _tmdb_card_projection_by_id(tmdb_id, store=store)
    return _plex_card_projection_by_poster_url(movie.get('poster_url', ''), store=store)


def _search_tmdb_library_candidate(title, year='', store=None, queries=None):
    title = str(title or '').strip()
    year = str(year or '').strip()
    if not title or not _tmdb_key:
        return {}
    try:
        identity_queries = queries or [{'title': title, 'year': year, 'source': 'filename'}]
        decision = evaluate_identity(identity_queries, _identity_tmdb_candidates(identity_queries))
        selected = decision.get('candidate', {})
        if not selected:
            return {}
        match_source = 'auto_tmdb' if decision.get('outcome') == 'accepted' else 'candidate_tmdb'
        selected = {**selected, 'match_source': match_source}
        if match_source == 'auto_tmdb':
            return _fetch_tmdb_metadata_by_id(
                selected.get('tmdb_id'),
                store=store,
                match_source=match_source,
            ) or selected
        return selected
    except Exception:
        return {}


def _tmdb_metadata_for_file(file_facts, plex_data=None, store=None, refresh=False, snapshot=None):
    store = store or _metadata_store()
    path = file_facts.get('path', '')
    manual_match = store.get_manual_match_from_snapshot(path, snapshot) if snapshot is not None else store.get_manual_match(path)
    if manual_match.get('provider') == 'tmdb':
        tmdb_id = str(manual_match.get('tmdb_id', '') or '').strip()
        if snapshot is not None:
            cached = store.get_tmdb_metadata_from_snapshot(tmdb_id, snapshot) or {}
        else:
            cached = store.get_tmdb_metadata(tmdb_id) or {}
        if cached:
            return cached
        if refresh:
            fetched = _fetch_tmdb_metadata_by_id(tmdb_id, store=store, refresh=True, match_source='manual_tmdb')
            if fetched:
                return fetched
        fallback_title = str(manual_match.get('title') or file_facts.get('parsed_title') or '').strip()
        fallback_year = str(manual_match.get('year') or file_facts.get('parsed_year') or '').strip()
        if tmdb_id and fallback_title:
            return {
                'tmdb_id': tmdb_id,
                'imdb_id': str(manual_match.get('imdb_id', '') or ''),
                'title': fallback_title.title(),
                'year': fallback_year,
                'poster_url': manual_match.get('poster_url', ''),
                'genres': [],
                'plot': '',
                'summary': '',
                'tmdb_rating': '',
                'tmdb_vote_count': 0,
                'match_source': 'manual_tmdb',
            }
        return {}
    plex_tmdb_id = str((plex_data or {}).get('tmdb_id', '') or '').strip()
    if plex_tmdb_id:
        cached = (
            store.get_tmdb_metadata_from_snapshot(plex_tmdb_id, snapshot)
            if snapshot is not None else store.get_tmdb_metadata(plex_tmdb_id)
        ) or {}
        if cached:
            return {**cached, 'match_source': 'plex_tmdb_id'}
        if refresh:
            return _fetch_tmdb_metadata_by_id(plex_tmdb_id, store=store, refresh=True, match_source='plex_tmdb_id')
        return {}
    file_record = ((snapshot or {}).get('files', {}) if snapshot is not None
                   else {store._key(path): store.catalog.get_record('app_metadata/files.json', store._key(path), {})}).get(store._key(path), {})
    accepted_tmdb_id = str(file_record.get('tmdb_id', '') or '').strip()
    if accepted_tmdb_id:
        cached = (
            store.get_tmdb_metadata_from_snapshot(accepted_tmdb_id, snapshot)
            if snapshot is not None else store.get_tmdb_metadata(accepted_tmdb_id)
        ) or {}
        if cached:
            return cached
        if refresh:
            return _fetch_tmdb_metadata_by_id(
                accepted_tmdb_id,
                store=store,
                refresh=True,
                match_source='saved_tmdb_id',
            )
        return {}
    if refresh:
        queries = _identity_queries(path, file_facts, plex_data or {})
        return _search_tmdb_library_candidate(
            file_facts.get('parsed_title', ''),
            file_facts.get('parsed_year', ''),
            store=store,
            queries=queries,
        )
    return {}


def _metadata_provider_status():
    return {
        'tmdb': {
            'available': bool(_tmdb_key),
            'label': 'TMDB',
        },
        'plex': {
            'available': bool(_plex_url and _plex_token),
            'label': 'Plex snapshot',
        },
        'filename': {
            'available': True,
            'label': 'Filename only',
        },
    }


def _active_metadata_provider(store=None):
    store = store or _metadata_store()
    saved = store.get_authority_state()
    active = saved.get('active_provider', '')
    if active in {'tmdb', 'plex', 'filename'}:
        return active
    if _plex_url and _plex_token:
        return 'plex'
    if _tmdb_key:
        return 'tmdb'
    return 'filename'


def _metadata_migration_paths():
    return [full_path for _, _, _, full_path in _iter_video_files()]


def _metadata_file_facts(path, *, probe=True):
    filename = os.path.basename(path)
    parsed_title, parsed_year = parse_movie_title(filename)
    try:
        stat_result = os.stat(path)
        size = stat_result.st_size
        added_time = stat_result.st_ctime
        modified_time = stat_result.st_mtime
    except OSError:
        size = 0
        added_time = 0
        modified_time = 0
    record = {
        'path': path,
        'filename': filename,
        'library_root': _path_library_root(path) or '',
        'parsed_title': parsed_title,
        'parsed_year': parsed_year,
        'rip_source': get_rip_source(filename),
        'size': size,
        'added_time': added_time,
        'modified_time': modified_time,
        'filename_quality_claim': filename_quality_claim(filename),
    }
    if probe:
        record.update(probe_media_file(path).as_record())
    return record


_file_copy_is_stable = _ingestion_file_copy_is_stable


def _read_library_reconcile_state():
    with _library_reconcile_lock:
        return dict(_library_reconcile_state)


def _write_library_reconcile_state(state):
    global _library_reconcile_state
    with _library_reconcile_lock:
        _library_reconcile_state = dict(state or {})


def _clear_library_reconcile_cache():
    global _library_cache
    _library_cache = {}


def _coordinator_plex_data(path_key, filename, snapshot):
    return dict(
        (snapshot or {}).get('plex_files', {}).get(path_key, {})
        or _plex_cache.get(_norm(path_key), {})
        or _plex_matched_by_fname.get(str(filename).lower(), {})
        or {}
    )


def _library_ingestion_coordinator():
    global _library_ingestion_coordinator_instance
    if _library_ingestion_coordinator_instance is None:
        dependencies = LibraryIngestionDependencies(
            store=lambda: _metadata_store(),
            roots=lambda: get_movies_dirs(),
            iter_video_files=lambda: _iter_video_files(),
            metadata_file_facts=lambda path, probe=True: _metadata_file_facts(
                path,
                probe=probe,
            ),
            stability_check=lambda facts, previous=None, now=None: _file_copy_is_stable(
                facts,
                previous,
                now,
                stability_seconds=_FILE_STABILITY_SECONDS,
            ),
            reconcile_path=lambda path, provider, store=None, previous=None: _reconcile_library_path(
                path,
                provider,
                store=store,
                previous=previous,
            ),
            active_metadata_provider=lambda store=None: _active_metadata_provider(store),
            migrate_metadata_path=lambda path, provider, **kwargs: _migrate_metadata_path(
                path,
                provider,
                **kwargs,
            ),
            resolve_authoritative_identity=lambda record: resolve_authoritative_identity(record),
            record_has_unresolved_identity=lambda record: _record_has_unresolved_identity(record),
            record_needs_metadata_enrichment=lambda record, path_key, snapshot: _record_needs_metadata_enrichment(
                record,
                path_key,
                snapshot,
            ),
            accepted_identity_evidence_changed=lambda path, record, facts, plex_data: _accepted_identity_evidence_changed(
                path,
                record,
                facts,
                plex_data,
            ),
            identity_evidence_fingerprint=lambda path, facts, plex_data: _identity_evidence_fingerprint(
                path,
                facts,
                plex_data,
            ),
            record_needs_identity_decision_refresh=lambda record, fingerprint='': _record_needs_identity_decision_refresh(
                record,
                fingerprint,
            ),
            plex_data=lambda path_key, filename, snapshot: _coordinator_plex_data(
                path_key,
                filename,
                snapshot,
            ),
            plex_rescan=lambda: _plex_rescan(),
            auto_sync_plex=lambda **kwargs: _auto_sync_plex(**kwargs),
            inventory_bootstrap_cutoff=lambda store: _library_inventory_bootstrap_cutoff(store),
            clear_library_cache=lambda: _clear_library_reconcile_cache(),
            run_detail_backfill=lambda: _run_tmdb_detail_contract_backfill(),
            run_file_facts_backfill=lambda: _run_media_file_facts_backfill(),
            read_state=lambda: _read_library_reconcile_state(),
            write_state=lambda state: _write_library_reconcile_state(state),
            mark_complete=lambda: _mark_library_reconcile_complete(),
            identity_decision_version=IDENTITY_DECISION_VERSION,
            video_extensions=frozenset(VIDEO_EXTENSIONS),
            stability_seconds=_FILE_STABILITY_SECONDS,
            final_card_publication=lambda paths: _catalog_repository().final_card_publication(paths),
            publish_catalog_event=lambda **event: _catalog_event_broker.publish(
                _catalog_repository().generation('media'),
                **event,
            ),
            apply_identity_hint=lambda path, identity, facts, store=None: _apply_ingestion_identity_hint(path, identity, facts, store=store),
            prepare_final_card_assets=lambda paths: _prepare_final_card_assets(paths),
            retry_repository=lambda: _catalog_repository(),
            resolve_source_identity=lambda source: _apply_completed_download_identity(source),
        )
        _library_ingestion_coordinator_instance = LibraryIngestionCoordinator(dependencies)
    return _library_ingestion_coordinator_instance


def _apply_ingestion_identity_hint(path, identity, facts, store=None):
    store = store or _metadata_store()
    with store._identity_operation_lock:
        current = store.catalog.get_record('app_metadata/files.json', store._key(path), {})
        # A transport hint cannot replace an accepted or explicit user identity.
        # The existing migration/identity owner handles those records instead.
        if resolve_authoritative_identity(current).get('accepted') or _identity_is_manually_protected(current):
            return False
        store.accept_tmdb_identity(path, identity, source='download_submission',
            decision_origin=DECISION_ORIGIN_LIBRARY_RECONCILE, facts=facts)
        return True


def _library_observer():
    global _library_observer_instance
    if _library_observer_instance is None:
        _library_observer_instance = LibraryObserverAdapter(
            get_movies_dirs(),
            _library_ingestion_coordinator(),
        )
    return _library_observer_instance


def _shutdown_library_background_services():
    _stop_movie_awards_refresh()
    _stop_movie_ratings()
    _catalog_event_broker.shutdown()
    if _library_observer_instance is not None:
        _library_observer_instance.shutdown()
    if _library_ingestion_coordinator_instance is not None:
        _library_ingestion_coordinator_instance.shutdown()


atexit.register(_shutdown_library_background_services)


def _reconcile_library_path(path, provider, store=None, previous=None):
    """Delegate legacy private call sites to the coordinator-owned path operation.

    Existing reconciliation tests patch this symbol, and the current startup/manual
    callers still use the private synchronous contract. Remove this seam only after
    those callers and their parity tests move to the public queued coordinator API.
    """
    return _library_ingestion_coordinator().reconcile_path_now(
        path,
        provider,
        store=store,
        previous=previous,
    )


def _library_inventory_bootstrap_cutoff(store):
    try:
        return store.files_file.stat().st_mtime
    except OSError:
        return 0


def _record_has_unresolved_identity(record):
    record = record or {}
    if record.get('metadata_accepted') or record.get('metadata_status') == 'accepted':
        return False
    return bool(
        record.get('identity_status') in {'unmatched', 'review', 'conflict'}
        or record.get('metadata_status') in {'unmatched', 'needs_review', 'conflict'}
    )


def _record_needs_metadata_enrichment(record, path_key, snapshot):
    record = record or {}
    if not (record.get('metadata_accepted') or record.get('metadata_status') == 'accepted'):
        return False
    selected_provider = str(record.get('display_provider') or '').strip()
    tmdb_metadata = (snapshot or {}).get('tmdb_movies', {}).get(str(record.get('tmdb_id') or ''), {})
    plex_metadata = (snapshot or {}).get('plex_files', {}).get(path_key, {})
    if selected_provider == 'tmdb':
        return not _tmdb_metadata_contract_complete(tmdb_metadata)
    if selected_provider == 'plex':
        return not bool(plex_metadata.get('plex_title'))
    provider_metadata = _canonical_provider_metadata(selected_provider, tmdb_metadata, plex_metadata)
    resolved = resolve_authoritative_identity(record, provider_metadata=provider_metadata)
    return resolved.get('enrichment_state') != 'complete'


def _identity_evidence_fingerprint(path, file_facts=None, plex_data=None):
    file_facts = file_facts or _metadata_file_facts(path, probe=False)
    plex_data = plex_data or {}
    payload = {
        'queries': [
            {
                'source': query.get('source', ''),
                'title': _norm_movie_title(query.get('title', '')),
                'year': str(query.get('year', '') or ''),
            }
            for query in _identity_queries(path, file_facts, plex_data)
        ],
        'plex': {
            'tmdb_id': str(plex_data.get('tmdb_id', '') or ''),
            'imdb_id': str(plex_data.get('imdb_id', '') or '').lower(),
            'plex_guid': str(plex_data.get('plex_guid') or plex_data.get('guid') or '').lower(),
            'rating_key': str(plex_data.get('rating_key', '') or ''),
        },
    }
    encoded = _json.dumps(payload, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def _identity_is_manually_protected(record):
    record = dict(record or {})
    source = str(record.get('identity_source') or record.get('metadata_source') or '').lower()
    return bool(
        record.get('manual_lock')
        or record.get('manual_locked')
        or infer_decision_origin(record) == DECISION_ORIGIN_USER_MANUAL
        or source.startswith('manual_')
    )


def _stable_identity_evidence_conflicts(record, plex_data):
    record = dict(record or {})
    plex_data = dict(plex_data or {})
    for key in ('tmdb_id', 'imdb_id', 'plex_guid'):
        accepted_id = str(record.get(key) or '').strip().lower()
        provider_value = (
            plex_data.get('plex_guid') or plex_data.get('guid')
            if key == 'plex_guid'
            else plex_data.get(key)
        )
        provider_id = str(provider_value or '').strip().lower()
        if accepted_id and provider_id and accepted_id != provider_id:
            return True
    return False


def _accepted_identity_evidence_changed(path, record, file_facts, plex_data):
    record = dict(record or {})
    file_facts = dict(file_facts or {})
    if _identity_is_manually_protected(record):
        return False
    if record.get('identity_evidence_changed'):
        return True
    if _stable_identity_evidence_conflicts(record, plex_data):
        return True
    parsed_changed = any(
        str(record.get(key) or '') != str(file_facts.get(key) or '')
        for key in ('filename', 'parsed_title', 'parsed_year')
        if record.get(key)
    )
    if parsed_changed:
        return True
    previous_fingerprint = str(record.get('identity_evidence_fingerprint') or '')
    if not previous_fingerprint:
        return False
    return previous_fingerprint != _identity_evidence_fingerprint(path, file_facts, plex_data)


def _record_needs_identity_decision_refresh(record, current_fingerprint=''):
    record = record or {}
    if not _record_has_unresolved_identity(record):
        return False
    if int(record.get('identity_decision_version') or 0) >= IDENTITY_DECISION_VERSION:
        previous_fingerprint = str(record.get('identity_evidence_fingerprint') or '')
        if current_fingerprint and previous_fingerprint and previous_fingerprint != current_fingerprint:
            return True
        return False
    return True


def _reconcile_library_files(force_unresolved=False, *, retry_blocked=False):
    """Delegate the legacy full-scan contract to the one coordinator owner.

    The foreground force-scan route and existing parity tests still depend on this
    synchronous return shape. It can be removed when those callers are converted
    to the public queued operation in their separately approved gate.
    """
    return _library_ingestion_coordinator().reconcile_all_now(
        force_unresolved=force_unresolved, retry_blocked=retry_blocked
    )

def _tmdb_detail_contract_backfill_ids(store=None, limit=None):
    store = store or _metadata_store()
    connection = store.catalog.store.connect()
    try:
        return store.catalog.store.canonical.tmdb_detail_contract_backfill_ids(
            connection,
            limit=limit,
        )
    finally:
        connection.close()


def _run_tmdb_detail_contract_backfill():
    global _library_reconcile_state
    tmdb_ids = _tmdb_detail_contract_backfill_ids()
    result = {
        'contract_version': CANONICAL_CONTRACT_VERSION,
        'status': 'running' if tmdb_ids and _tmdb_key else ('waiting_for_tmdb' if tmdb_ids else 'completed'),
        'total': len(tmdb_ids),
        'completed': 0,
        'failed': 0,
        'remaining': len(tmdb_ids),
    }
    with _library_reconcile_lock:
        _library_reconcile_state = {**_library_reconcile_state, 'detail_backfill': dict(result)}
    if not tmdb_ids or not _tmdb_key:
        return result

    store = _metadata_store()
    for index, tmdb_id in enumerate(tmdb_ids, start=1):
        metadata = _fetch_tmdb_metadata_by_id(tmdb_id, store=store, refresh=False)
        if _tmdb_metadata_contract_complete(metadata):
            result['completed'] += 1
        else:
            result['failed'] += 1
        result['remaining'] = len(tmdb_ids) - index
        result['current_tmdb_id'] = tmdb_id
        with _library_reconcile_lock:
            _library_reconcile_state = {**_library_reconcile_state, 'detail_backfill': dict(result)}

    remaining = len(_tmdb_detail_contract_backfill_ids())
    result['remaining'] = remaining
    result.pop('current_tmdb_id', None)
    result['status'] = 'completed' if remaining == 0 else 'incomplete'
    with _library_reconcile_lock:
        _library_reconcile_state = {**_library_reconcile_state, 'detail_backfill': dict(result)}
    return result


def _library_reconcile_status():
    with _library_reconcile_lock:
        return {
            **_library_reconcile_state,
            'catalog_generation': _catalog_repository().generation('media'),
        }


def _run_media_file_facts_backfill():
    global _library_reconcile_state

    def publish(report):
        global _library_reconcile_state
        with _library_reconcile_lock:
            _library_reconcile_state = {
                **_library_reconcile_state,
                'file_facts_backfill': dict(report),
                'updated_at': time.time(),
            }

    repository = _catalog_repository()
    initial = {
        'facts_version': FILE_FACTS_VERSION,
        'status': 'running',
        'batches': 0,
        'selected': 0,
        'changed': 0,
        'failures': 0,
        'remaining': repository.file_facts_backfill_remaining(),
    }
    publish(initial)
    report = run_file_facts_backfill(
        repository,
        get_movies_dirs(),
        batch_size=8,
        concurrency=2,
        progress=publish,
    )
    publish(report)
    return report


def _run_library_reconcile_loop(
    run_inventory=True,
    run_detail_backfill=False,
    run_file_facts=False,
):
    """Retain the startup thread target while the coordinator owns its loop body.

    Startup thread/state tests depend on this target. Remove it when startup is
    changed to submit public coordinator work in the separately approved Gate 7.
    """
    return _library_ingestion_coordinator().run_reconcile_loop(
        run_inventory=run_inventory,
        run_detail_backfill=run_detail_backfill,
        run_file_facts=run_file_facts,
    )


def _library_root_signature():
    roots = []
    for configured in get_movies_dirs():
        path = os.path.abspath(str(configured or ''))
        try:
            stat_result = os.stat(path)
            roots.append({
                'path': os.path.normcase(os.path.normpath(path)),
                'exists': True,
                'modified_ns': int(stat_result.st_mtime_ns),
            })
        except OSError:
            roots.append({
                'path': os.path.normcase(os.path.normpath(path)),
                'exists': False,
                'modified_ns': 0,
            })
    payload = _json.dumps(roots, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _startup_reconcile_decision():
    started = time.perf_counter()
    repository = _catalog_repository()
    generation_started = time.perf_counter()
    media_generation = repository.generation('media')
    _startup_metrics['generation_check_ms'] = round((time.perf_counter() - generation_started) * 1000, 3)
    store = _metadata_store()
    current_signature = _library_root_signature()
    previous_signature = repository.catalog_meta('last_library_root_signature')
    previous_generation = repository.catalog_meta('last_library_reconcile_generation')
    inventory_exists = store.library_inventory_file.exists() or repository.has_document(
        store._document_name(store.library_inventory_file)
    )
    if not inventory_exists:
        inventory_run, reason = True, 'missing_inventory'
    elif previous_signature and previous_signature != current_signature:
        inventory_run, reason = True, 'library_root_changed'
    elif previous_generation and int(previous_generation or 0) > media_generation:
        inventory_run, reason = True, 'invalid_reconcile_generation'
    else:
        inventory_run = False
        reason = 'current_inventory' if previous_signature else 'bootstrapped_existing_inventory'
        if not previous_signature:
            repository.set_operational_meta('last_library_root_signature', current_signature)
            repository.set_operational_meta('last_library_reconcile_generation', media_generation)
    detail_backfill_count = len(_tmdb_detail_contract_backfill_ids(store=store))
    run_detail_backfill = bool(detail_backfill_count and _tmdb_key)
    file_facts_backfill_count = repository.file_facts_backfill_remaining()
    run_file_facts = bool(file_facts_backfill_count)
    if not inventory_run and run_detail_backfill:
        reason = 'metadata_contract_upgrade'
    elif not inventory_run and detail_backfill_count and not _tmdb_key:
        reason = 'metadata_contract_waiting_for_tmdb'
    elif not inventory_run and run_file_facts:
        reason = 'file_facts_backfill'
    decision = 'run' if inventory_run or run_detail_backfill or run_file_facts else 'skip'
    _startup_metrics['reconcile_decision_ms'] = round((time.perf_counter() - started) * 1000, 3)
    _startup_metrics['reconcile_decision'] = decision
    _startup_metrics['reconcile_reason'] = reason
    return {
        'run': decision == 'run',
        'reason': reason,
        'run_inventory': inventory_run,
        'run_detail_backfill': run_detail_backfill,
        'detail_backfill_remaining': detail_backfill_count,
        'run_file_facts': run_file_facts,
        'file_facts_remaining': file_facts_backfill_count,
    }


def _mark_library_reconcile_complete():
    repository = _catalog_repository()
    repository.set_operational_meta('last_library_root_signature', _library_root_signature())
    repository.set_operational_meta('last_library_reconcile_generation', repository.generation('media'))
    if not _tmdb_detail_contract_backfill_ids():
        repository.set_operational_meta('last_tmdb_detail_contract_version', CANONICAL_CONTRACT_VERSION)


def _start_library_reconcile(force=False):
    global _library_reconcile_thread, _library_reconcile_state
    with _library_reconcile_lock:
        if _library_reconcile_thread and _library_reconcile_thread.is_alive():
            return dict(_library_reconcile_state)
        decision = {
            'run': True,
            'reason': 'explicit',
            'run_inventory': True,
            'run_detail_backfill': True,
            'run_file_facts': True,
            'detail_backfill_remaining': int(
                (_library_reconcile_state.get('detail_backfill') or {}).get('remaining', 0) or 0
            ),
            'file_facts_remaining': _catalog_repository().file_facts_backfill_remaining(),
        } if force else _startup_reconcile_decision()
        if not decision['run']:
            _library_reconcile_state = {
                **_library_reconcile_state,
                'status': 'completed',
                'skipped': True,
                'reason': decision['reason'],
                'detail_backfill': {
                    **dict(_library_reconcile_state.get('detail_backfill') or {}),
                    'contract_version': CANONICAL_CONTRACT_VERSION,
                    'remaining': decision.get('detail_backfill_remaining', 0),
                    'status': (
                        'waiting_for_tmdb'
                        if decision.get('detail_backfill_remaining') and not _tmdb_key
                        else 'completed'
                    ),
                },
                'file_facts_backfill': {
                    **dict(_library_reconcile_state.get('file_facts_backfill') or {}),
                    'facts_version': FILE_FACTS_VERSION,
                    'remaining': decision.get('file_facts_remaining', 0),
                    'status': 'completed',
                },
                'updated_at': time.time(),
            }
            return dict(_library_reconcile_state)
        _library_reconcile_state = {
            **_library_reconcile_state,
            'status': 'running',
            'skipped': False,
            'reason': decision['reason'],
            'updated_at': time.time(),
        }
        _library_reconcile_thread = threading.Thread(
            target=_run_library_reconcile_loop,
            args=(
                decision.get('run_inventory', True),
                decision.get('run_detail_backfill', False),
                decision.get('run_file_facts', False),
            ),
            name='cinema-library-reconcile',
            daemon=True,
        )
        _library_reconcile_thread.start()
        return dict(_library_reconcile_state)


@app.route('/api/startup/status')
def startup_status():
    return jsonify({
        **_startup_metrics,
        'api_ready_ms': _startup_metrics['api_ready_ms'] or round((time.perf_counter() - _process_started_at) * 1000, 3),
        'reconcile': _library_reconcile_status(),
    })


def _identity_resolution(outcome, metadata=None, decision=None, *, manual_locked=False, source=''):
    return {
        'outcome': str(outcome or 'unmatched'),
        'metadata': dict(metadata or {}),
        'decision': dict(decision or {}),
        'manual_locked': bool(manual_locked),
        'source': str(source or ''),
    }


def _resolve_tmdb_identity(path, file_facts, plex_data, store):
    manual_match = store.get_manual_match(path)
    if manual_match.get('provider') == 'tmdb':
        tmdb_id = str(manual_match.get('tmdb_id', '') or '')
        metadata = _fetch_tmdb_metadata_by_id(
            tmdb_id,
            store=store,
            refresh=not bool(store.get_tmdb_metadata(tmdb_id)),
            match_source='manual_tmdb',
        )
        if metadata:
            return _identity_resolution(
                'accepted',
                metadata,
                {'status': 'accepted', 'outcome': 'accepted', 'automatic': False},
                manual_locked=True,
                source='manual_tmdb',
            )

    file_record = store.catalog.get_record('app_metadata/files.json', store._key(path), {})
    accepted = resolve_authoritative_identity(file_record).get('accepted')
    plex_tmdb_id = str(plex_data.get('tmdb_id') or '')
    saved_tmdb_id = str(file_record.get('tmdb_id') or '') if accepted else ''
    if saved_tmdb_id:
        metadata = _fetch_tmdb_metadata_by_id(
            saved_tmdb_id,
            store=store,
            refresh=not bool(store.get_tmdb_metadata(saved_tmdb_id)),
            match_source='saved_tmdb_id',
        )
        if metadata:
            return _identity_resolution(
                'accepted',
                metadata,
                {
                    'status': 'accepted',
                    'outcome': 'accepted',
                    'automatic': False,
                    'candidate': metadata,
                    'reasons': ['accepted TMDB identity retained'],
                },
                source='saved_tmdb_id',
            )
        fallback = {
            'tmdb_id': saved_tmdb_id,
            'imdb_id': str(file_record.get('imdb_id') or ''),
            'title': str(
                file_record.get('identity_title')
                or file_record.get('accepted_title')
                or file_facts.get('parsed_title')
                or ''
            ),
            'year': str(
                file_record.get('identity_year')
                or file_record.get('accepted_year')
                or file_facts.get('parsed_year')
                or ''
            ),
            'match_source': 'saved_tmdb_id',
            'enrichment_status': 'incomplete',
        }
        return _identity_resolution(
            'accepted',
            fallback,
            {
                'status': 'accepted',
                'outcome': 'accepted',
                'automatic': False,
                'candidate': fallback,
                'reasons': ['stable TMDB identity retained while enrichment is unavailable'],
            },
            source='saved_tmdb_id',
        )

    queries = [
        query for query in _identity_queries(path, file_facts, plex_data)
        if query.get('source') in {'filename', 'folder'}
    ]
    candidates = _identity_tmdb_candidates(queries)
    if plex_tmdb_id:
        plex_candidate = _fetch_tmdb_metadata_by_id(
            plex_tmdb_id,
            store=store,
            refresh=not bool(store.get_tmdb_metadata(plex_tmdb_id)),
            match_source='plex_tmdb_id',
        ) or {
            'tmdb_id': plex_tmdb_id,
            'imdb_id': str(plex_data.get('imdb_id') or ''),
            'title': plex_data.get('plex_title') or '',
            'year': str(plex_data.get('plex_year') or ''),
            'provider_rank': 1,
        }
        plex_candidate_id = str(plex_candidate.get('tmdb_id') or plex_tmdb_id)
        existing_index = next(
            (
                index for index, candidate in enumerate(candidates)
                if str(candidate.get('tmdb_id') or candidate.get('id') or '') == plex_candidate_id
            ),
            None,
        )
        if existing_index is None:
            candidates.append(plex_candidate)
        else:
            candidates[existing_index] = {**candidates[existing_index], **plex_candidate}

    independent_claims = [plex_data] if plex_data else []
    has_independent_content = bool(
        plex_data
        and any(plex_data.get(key) for key in (
            'plot', 'summary', 'plex_summary', 'genres', 'directors', 'director', 'cast'
        ))
    )
    if has_independent_content:
        enriched_candidates = _enriched_identity_tmdb_candidates(queries, candidates, store=store)
        if enriched_candidates != candidates:
            candidates = enriched_candidates
    decision = evaluate_identity(
        queries,
        candidates,
        independent_claims=independent_claims,
    )
    if decision.get('outcome') in {'ambiguous', 'unmatched'} and not has_independent_content:
        enriched_candidates = _enriched_identity_tmdb_candidates(queries, candidates, store=store)
        if enriched_candidates != candidates:
            decision = evaluate_identity(
                queries,
                enriched_candidates,
                independent_claims=independent_claims,
            )
    candidate = decision.get('candidate', {})
    outcome = decision.get('outcome', 'unmatched')
    if outcome == 'accepted' and candidate.get('tmdb_id'):
        metadata = _fetch_tmdb_metadata_by_id(
            candidate.get('tmdb_id'),
            store=store,
            refresh=True,
            match_source='auto_tmdb',
        ) or candidate
        match_source = (
            'plex_tmdb_id'
            if plex_tmdb_id and str(candidate.get('tmdb_id') or '') == plex_tmdb_id
            else 'auto_tmdb'
        )
        metadata['match_source'] = match_source
        return _identity_resolution(
            'accepted',
            metadata,
            decision,
            source=match_source,
        )
    metadata = {**candidate, 'match_source': 'candidate_tmdb'} if candidate else {}
    return _identity_resolution(outcome, metadata, decision, source='candidate_tmdb')


def _query_from_parsed(parsed, source):
    if isinstance(parsed, tuple):
        title, year = parsed
        parsed = {'title': title, 'year': year}
    query = dict(parsed or {})
    if not query.get('title'):
        return {}
    return {
        **query,
        'title': str(query.get('title') or ''),
        'year': str(query.get('year') or ''),
        'source': source,
    }


def _append_parsed_query(queries, parsed, source):
    query = _query_from_parsed(parsed, source)
    if query:
        queries.append(query)


def _append_folder_query(queries, path, parser):
    library_root = _path_library_root(path)
    parent = os.path.dirname(path)
    if library_root and _norm(parent) != _norm(library_root):
        _append_parsed_query(queries, parser(os.path.basename(parent)), 'folder')


def _dedupe_title_year_queries(queries):
    unique = []
    seen = set()
    for query in queries:
        key = (
            _norm_movie_title(query.get('title', '')),
            str(query.get('year', '') or ''),
        )
        if not key[0] or key in seen:
            continue
        seen.add(key)
        unique.append(query)
    return unique


def _identity_queries(path, file_facts=None, plex_data=None):
    file_facts = file_facts or _metadata_file_facts(path, probe=False)
    plex_data = plex_data or {}
    queries = []
    _append_parsed_query(queries, {
        'title': file_facts.get('parsed_title'),
        'year': file_facts.get('parsed_year'),
    }, 'filename')
    _append_parsed_query(queries, {
        'title': plex_data.get('plex_title'),
        'year': plex_data.get('plex_year'),
    }, 'plex_hint')
    _append_folder_query(queries, path, parse_movie_title)
    return _dedupe_title_year_queries(queries)


def _identity_tmdb_candidates(queries, *, exact_first=False, details=None):
    merged = {}
    for query in queries or []:
        for candidate in _smart_match_tmdb_candidates(query.get('title', ''), query.get('year', ''),
                                                     **({'exact_first': True} if exact_first else {}),
                                                     **({'details': details} if details else {})):
            identity = str(candidate.get('tmdb_id') or candidate.get('id') or '')
            if not identity:
                continue
            current = merged.get(identity)
            sources = list(dict.fromkeys([
                query.get('source', ''),
                *((candidate.get('query_sources') or [])),
            ]))
            if current is None:
                merged[identity] = {**candidate, 'query_sources': [source for source in sources if source]}
            else:
                current['provider_rank'] = min(
                    int(current.get('provider_rank', 999) or 999),
                    int(candidate.get('provider_rank', 999) or 999),
                )
                current['query_sources'] = list(dict.fromkeys([
                    *(current.get('query_sources') or []),
                    *[source for source in sources if source],
                ]))
    return list(merged.values())


def _enriched_identity_tmdb_candidates(queries, candidates, store=None):
    enriched = []
    for candidate in (candidates or [])[:5]:
        tmdb_id = str(candidate.get('tmdb_id') or candidate.get('id') or '')
        if not tmdb_id:
            enriched.append(candidate)
            continue
        details = _fetch_tmdb_metadata_by_id(tmdb_id, store=store, refresh=False) or {}
        if details:
            enriched.append({
                **candidate,
                **details,
                'provider_rank': candidate.get('provider_rank', details.get('provider_rank', 999)),
                'query_sources': candidate.get('query_sources', []),
                'alternative_titles': candidate.get('alternative_titles') or details.get('alternative_titles', []),
                'original_title': candidate.get('original_title', details.get('original_title', '')),
            })
        else:
            enriched.append(candidate)
    enriched.extend(list(candidates or [])[5:])
    return enriched


def _migrate_locked_manual_match(path, facts, plex_data, store, reconciliation_context=None):
    manual_match = store.get_manual_match(path)
    provider = manual_match.get('provider')
    if provider == 'tmdb':
        tmdb_id = str(manual_match.get('tmdb_id', '') or '')
        metadata = store.get_tmdb_metadata(tmdb_id)
        if not metadata and tmdb_id and _tmdb_key:
            metadata = _fetch_tmdb_metadata_by_id(
                tmdb_id,
                store=store,
                refresh=True,
                match_source='manual_tmdb',
            )
        metadata = store.save_tmdb_metadata(metadata or manual_match)
        current = store.catalog.get_record('app_metadata/files.json', store._key(path), {})
        store.update_file_record(path, _accepted_identity_record_patch(
            current,
            metadata,
            provider='tmdb',
            source='manual_tmdb',
            facts=facts,
            manual_lock=True,
            migration_status='matched',
            identity_decision_version=IDENTITY_DECISION_VERSION,
            extra={
                'tmdb_id': tmdb_id,
                'imdb_id': str(metadata.get('imdb_id', '') or manual_match.get('imdb_id', '') or ''),
            },
        ))
        return 'matched'
    if provider == 'plex':
        metadata = store.get_plex_metadata(path) or plex_data
        current = store.catalog.get_record('app_metadata/files.json', store._key(path), {})
        store.update_file_record(path, _accepted_identity_record_patch(
            current,
            {
                'title': metadata.get('plex_title', ''),
                'year': metadata.get('plex_year', ''),
                'tmdb_id': metadata.get('tmdb_id', ''),
                'imdb_id': metadata.get('imdb_id', ''),
                'plex_guid': metadata.get('plex_guid', ''),
                'rating_key': metadata.get('rating_key', ''),
            },
            provider='plex',
            source='manual_plex',
            facts=facts,
            manual_lock=True,
            migration_status='matched',
            identity_decision_version=IDENTITY_DECISION_VERSION,
            extra={
                'tmdb_id': str(metadata.get('tmdb_id', '') or ''),
                'imdb_id': str(metadata.get('imdb_id', '') or ''),
                'rating_key': str(metadata.get('rating_key', '') or manual_match.get('rating_key', '') or ''),
            },
        ))
        return 'matched'
    return ''


def _revalidate_accepted_identity(path, provider, store, current_record, facts, plex_data):
    decision = _process_identity_audit_path(path, provider=provider, force_deep=True)
    outcome = str(decision.get('outcome') or 'ambiguous')
    reasons = list(decision.get('reasons') or [])
    evidence_fingerprint = _identity_evidence_fingerprint(path, facts, plex_data)
    if outcome in {'verified', 'tolerated', 'manual'}:
        store.update_file_record(path, {
            **facts,
            'ingest_status': 'stable',
            'migration_status': 'matched',
            'identity_decision_outcome': 'accepted',
            'identity_decision_reasons': reasons,
            'identity_decision_version': IDENTITY_DECISION_VERSION,
            'identity_evidence_fingerprint': evidence_fingerprint,
            'identity_evidence_changed': False,
        })
        return 'matched'

    candidate = dict(decision.get('candidate') or {})
    contradicted = outcome == 'actionable'
    previous_identity = resolve_authoritative_identity(current_record)
    patch = {
        **facts,
        'ingest_status': 'stable',
        'identity_status': 'conflict' if contradicted else 'unmatched',
        'metadata_status': 'conflict' if contradicted else 'unmatched',
        'metadata_accepted': False,
        'migration_status': 'needs_review' if contradicted else 'unmatched',
        'identity_decision_outcome': (
            'contradicted' if contradicted
            else 'ambiguous' if outcome == 'ambiguous'
            else 'unmatched'
        ),
        'identity_decision_reasons': reasons,
        'identity_decision_version': IDENTITY_DECISION_VERSION,
        'identity_evidence_fingerprint': evidence_fingerprint,
        'identity_evidence_changed': False,
        'candidate_tmdb_id': str(candidate.get('tmdb_id') or ''),
        'candidate_plex_guid': str(candidate.get('plex_guid') or candidate.get('guid') or ''),
        'candidate_title': candidate.get('title') or candidate.get('name') or '',
        'candidate_year': str(candidate.get('year') or ''),
        'previous_accepted_identity': {
            'title': previous_identity.get('title', ''),
            'year': previous_identity.get('year', ''),
            'tmdb_id': previous_identity.get('tmdb_id', ''),
            'imdb_id': previous_identity.get('imdb_id', ''),
            'plex_guid': previous_identity.get('plex_guid', ''),
        },
        'identity_conflict': {
            'reason': 'changed file evidence contradicts the accepted identity',
            'candidate_tmdb_id': str(candidate.get('tmdb_id') or ''),
            'candidate_plex_guid': str(candidate.get('plex_guid') or candidate.get('guid') or ''),
            'reasons': reasons,
        } if contradicted else {},
    }
    store.update_file_record(path, patch)
    return 'review'


def _migrate_metadata_path(path, target, store=None, revalidate_accepted=False, facts=None, reconciliation_context=None):
    if not os.path.isfile(path) or not _path_library_root(path):
        return 'failed'
    store = store or _metadata_store()
    snapshot = reconciliation_context if reconciliation_context is not None else store.snapshot_for_paths([path])
    path_key = store._key(path)
    current_record = snapshot.get('files', {}).get(path_key, {})
    facts = dict(facts or _metadata_file_facts(path, probe=False))
    filename = facts['filename']
    plex_data = dict(
        snapshot.get('plex_files', {}).get(path_key, {})
        or _plex_cache.get(_norm(path), {})
        or _plex_matched_by_fname.get(filename.lower(), {})
        or {}
    )
    locked_outcome = _migrate_locked_manual_match(path, facts, plex_data, store, reconciliation_context=snapshot)
    if locked_outcome:
        return locked_outcome
    if (
        revalidate_accepted
        and target in {'tmdb', 'plex'}
        and resolve_authoritative_identity(current_record).get('accepted')
    ):
        return _revalidate_accepted_identity(
            path,
            target,
            store,
            current_record,
            facts,
            plex_data,
        )

    if target == 'filename':
        if resolve_authoritative_identity(current_record).get('accepted'):
            store.update_file_record(path, {
                **facts,
                'display_provider': 'filename',
                'enrichment_status': 'incomplete',
                'migration_status': 'matched',
            })
            return 'matched'
        store.update_file_record(path, {
            **facts,
            'display_provider': 'filename',
            'metadata_status': 'unmatched',
            'metadata_source': 'filename',
            'metadata_accepted': False,
            'identity_evidence_fingerprint': _identity_evidence_fingerprint(path, facts, {}),
            'identity_decision_version': IDENTITY_DECISION_VERSION,
        })
        return 'matched'

    if target == 'plex':
        if not plex_data.get('plex_title'):
            if resolve_authoritative_identity(current_record).get('accepted'):
                store.update_file_record(path, {
                    **facts,
                    'display_provider': 'plex',
                    'enrichment_status': 'incomplete',
                    'migration_status': 'matched',
                    'identity_decision_version': IDENTITY_DECISION_VERSION,
                })
                return 'matched'
            if _tmdb_key:
                return _migrate_metadata_path(path, 'tmdb', store=store, facts=facts)
            store.update_file_record(path, {
                **facts,
                'migration_status': 'needs_review',
                'identity_evidence_fingerprint': _identity_evidence_fingerprint(path, facts, plex_data),
                'identity_decision_version': IDENTITY_DECISION_VERSION,
            })
            return 'review'
        current_identity = resolve_authoritative_identity(current_record)
        for key, plex_key in (
            ('tmdb_id', 'tmdb_id'),
            ('imdb_id', 'imdb_id'),
            ('plex_guid', 'plex_guid'),
        ):
            current_id = str(current_identity.get(key, '') or '').lower()
            plex_id = str(plex_data.get(plex_key, '') or '').lower()
            if current_id and plex_id and current_id != plex_id:
                store.update_file_record(path, {
                    **facts,
                    'identity_status': 'conflict',
                    'metadata_status': 'conflict',
                    'metadata_accepted': False,
                    'migration_status': 'needs_review',
                    'identity_decision_outcome': 'contradicted',
                    'identity_decision_reasons': [f'Plex {key} contradicts the accepted identity'],
                    'identity_conflict': {
                        'field': key,
                        'accepted': current_id,
                        'plex': plex_id,
                    },
                    'identity_evidence_fingerprint': _identity_evidence_fingerprint(path, facts, plex_data),
                    'identity_decision_version': IDENTITY_DECISION_VERSION,
                })
                return 'review'
        queries = [
            query for query in _identity_queries(path, facts, plex_data)
            if query.get('source') in {'filename', 'folder'}
        ]
        plex_candidate = {
            'plex_guid': plex_data.get('plex_guid', ''),
            'tmdb_id': plex_data.get('tmdb_id', ''),
            'imdb_id': plex_data.get('imdb_id', ''),
            'title': plex_data.get('plex_title', ''),
            'year': plex_data.get('plex_year', ''),
            'provider_rank': 1,
        }
        plex_decision = evaluate_identity(queries, [plex_candidate])
        plex_outcome = plex_decision.get('outcome', 'unmatched')
        evidence_fingerprint = _identity_evidence_fingerprint(path, facts, plex_data)
        if plex_outcome != 'accepted':
            contradicted = plex_outcome == 'contradicted'
            unresolved_patch = {
                **facts,
                'migration_status': 'needs_review' if contradicted else 'unmatched',
                'candidate_plex_guid': str(plex_data.get('plex_guid', '') or ''),
                'candidate_title': plex_data.get('plex_title', ''),
                'candidate_year': str(plex_data.get('plex_year', '') or ''),
                'identity_decision_outcome': plex_outcome,
                'identity_decision_reasons': list(plex_decision.get('reasons') or []),
                'identity_evidence_fingerprint': evidence_fingerprint,
                'identity_evidence_changed': False,
                'identity_decision_version': IDENTITY_DECISION_VERSION,
            }
            if not current_identity.get('accepted'):
                unresolved_patch.update({
                    'identity_status': 'conflict' if contradicted else 'unmatched',
                    'metadata_status': 'conflict' if contradicted else 'unmatched',
                    'metadata_accepted': False,
                })
            store.update_file_record(path, unresolved_patch)
            return 'review'
        store.save_plex_metadata(path, plex_data)
        decision_origin = str(current_record.get('decision_origin') or DECISION_ORIGIN_LIBRARY_RECONCILE)
        store.update_file_record(path, _accepted_identity_record_patch(
            current_record,
            {
                'title': plex_data.get('plex_title', ''),
                'year': plex_data.get('plex_year', ''),
                'tmdb_id': plex_data.get('tmdb_id', ''),
                'imdb_id': plex_data.get('imdb_id', ''),
                'plex_guid': plex_data.get('plex_guid', ''),
                'rating_key': plex_data.get('rating_key', ''),
            },
            provider='plex',
            source='plex_snapshot',
            facts=facts,
            migration_status='matched',
            identity_decision_version=IDENTITY_DECISION_VERSION,
            extra={
                'tmdb_id': str(plex_data.get('tmdb_id', '') or ''),
                'imdb_id': str(plex_data.get('imdb_id', '') or ''),
                'decision_origin': decision_origin,
                'decision_actor': 'system',
                'identity_decision_outcome': 'accepted',
                'identity_decision_reasons': list(plex_decision.get('reasons') or []),
                'identity_evidence_fingerprint': evidence_fingerprint,
                'identity_evidence_changed': False,
                'identity_conflict': {},
                'candidate_plex_guid': '',
                'candidate_title': '',
                'candidate_year': '',
            },
        ))
        return 'matched'

    if target != 'tmdb' or not _tmdb_key:
        return 'failed'

    resolution = _resolve_tmdb_identity(path, facts, plex_data, store)
    metadata = resolution.get('metadata', {})
    decision = resolution.get('decision', {})
    outcome = resolution.get('outcome', 'unmatched')
    manual_locked = bool(resolution.get('manual_locked'))
    evidence_fingerprint = _identity_evidence_fingerprint(path, facts, plex_data)
    if outcome != 'accepted':
        contradicted = outcome == 'contradicted'
        unresolved_patch = {
            **facts,
            'migration_status': 'needs_review' if contradicted else 'unmatched',
            'candidate_tmdb_id': str(metadata.get('tmdb_id', '') or ''),
            'candidate_title': metadata.get('title', ''),
            'candidate_year': str(metadata.get('year', '') or ''),
            'identity_decision_outcome': outcome,
            'identity_decision_reasons': list(decision.get('reasons') or []),
            'identity_evidence_fingerprint': evidence_fingerprint,
            'identity_evidence_changed': False,
            'identity_decision_version': IDENTITY_DECISION_VERSION,
        }
        if not resolve_authoritative_identity(current_record).get('accepted'):
            unresolved_patch.update({
                'identity_status': 'conflict' if contradicted else 'unmatched',
                'metadata_status': 'conflict' if contradicted else 'unmatched',
                'metadata_accepted': False,
            })
            if contradicted:
                unresolved_patch['identity_conflict'] = {
                    'reason': 'automatic identity evidence conflicts with the provider candidate',
                    'candidate_tmdb_id': str(metadata.get('tmdb_id', '') or ''),
                    'reasons': list(decision.get('reasons') or []),
                }
        store.update_file_record(path, unresolved_patch)
        return 'review'
    tmdb_id = str(metadata.get('tmdb_id', '') or '')
    if not tmdb_id:
        store.update_file_record(path, {
            **facts,
            'identity_status': 'unmatched',
            'metadata_status': 'unmatched',
            'metadata_accepted': False,
            'identity_decision_outcome': 'unmatched',
            'identity_evidence_fingerprint': evidence_fingerprint,
            'identity_evidence_changed': False,
            'identity_decision_version': IDENTITY_DECISION_VERSION,
        })
        return 'review'
    saved = store.save_tmdb_metadata(metadata)
    decision_origin = (
        DECISION_ORIGIN_USER_MANUAL
        if manual_locked
        else str(current_record.get('decision_origin') or DECISION_ORIGIN_LIBRARY_RECONCILE)
    )
    identity_source = (
        'manual_tmdb'
        if manual_locked
        else str(current_record.get('identity_source') or resolution.get('source') or 'auto_tmdb')
    )
    store.update_file_record(path, _accepted_identity_record_patch(
        current_record,
        saved,
        provider='tmdb',
        source=identity_source,
        facts=facts,
        manual_lock=manual_locked,
        manual_locked=manual_locked,
        metadata_source='manual_tmdb' if manual_locked else 'tmdb_snapshot',
        migration_status='matched',
        identity_decision_version=IDENTITY_DECISION_VERSION,
        extra={
            'tmdb_id': tmdb_id,
            'imdb_id': str(saved.get('imdb_id', '') or ''),
            'decision_origin': decision_origin,
            'decision_actor': 'user' if decision_origin == DECISION_ORIGIN_USER_MANUAL else 'system',
            'identity_decision_outcome': 'accepted',
            'identity_decision_reasons': list(decision.get('reasons') or []),
            'identity_evidence_fingerprint': evidence_fingerprint,
            'identity_evidence_changed': False,
            'identity_conflict': {},
            'candidate_tmdb_id': '',
            'candidate_title': '',
            'candidate_year': '',
        },
    ))
    return 'matched'


def _complete_metadata_migration(state):
    global _library_cache
    store = _metadata_store()
    target = state.get('target', '')
    provider = _metadata_provider_status().get(target, {})
    if not provider.get('available'):
        failed_state = {
            **state,
            'status': 'failed',
            'failure_reason': f"{provider.get('label', target or 'Target provider')} is no longer configured",
            'updated_at': time.time(),
        }
        store.save_migration_state(failed_state)
        _library_cache = {}
        return
    for path in state.get('review_paths', []):
        record = store.snapshot().get('files', {}).get(store._key(path), {})
        if resolve_authoritative_identity(record).get('accepted'):
            store.update_file_record(path, {
                'display_provider': target,
                'enrichment_status': 'incomplete',
                'migration_status': 'needs_review',
            })
        else:
            store.update_file_record(path, {
                'display_provider': 'filename',
                'identity_status': 'review',
                'metadata_status': 'needs_review',
                'metadata_source': 'filename',
                'metadata_accepted': False,
                'migration_status': 'needs_review',
            })
    store.save_authority_state({
        'active_provider': state.get('target', ''),
        'previous_provider': state.get('source', ''),
        'last_migration': {
            'matched': state.get('matched', 0),
            'review': state.get('review', 0),
            'failed': state.get('failed', 0),
            'completed_at': state.get('completed_at', time.time()),
        },
    })
    _library_cache = {}
    if target in {'tmdb', 'plex'} and state.get('status') == 'completed' and int(state.get('total', 0) or 0) > 0:
        audit_state = store.get_identity_audit_state()
        store.save_identity_audit_state({
            **audit_state,
            'requires_refresh': True,
            'updated_at': time.time(),
        })


def _get_metadata_migration_coordinator():
    global _metadata_migration_coordinator, _metadata_migration_store_dir
    store_dir = str(Path(_user_data_dir).resolve())
    if _metadata_migration_coordinator is None or _metadata_migration_store_dir != store_dir:
        store = _metadata_store()
        _metadata_migration_coordinator = MetadataMigrationCoordinator(
            load_state=store.get_migration_state,
            save_state=store.save_migration_state,
            list_paths=_metadata_migration_paths,
            process_path=_migrate_metadata_path,
            on_complete=_complete_metadata_migration,
            batch_size=8,
            batch_delay=0.15,
        )
        _metadata_migration_store_dir = store_dir
    return _metadata_migration_coordinator


def _public_migration_state(state):
    state = dict(state or {})
    state.pop('paths', None)
    state.pop('review_paths', None)
    state.pop('failed_paths', None)
    total = int(state.get('total', 0) or 0)
    processed = int(state.get('processed', 0) or 0)
    state['progress_percent'] = round((processed / total) * 100, 1) if total else 0
    return state


@app.route('/api/metadata/authority')
def metadata_authority():
    store = _metadata_store()
    return jsonify({
        'active_provider': _active_metadata_provider(store),
        'providers': _metadata_provider_status(),
        'migration': _public_migration_state(_get_metadata_migration_coordinator().status()),
        'authority': store.get_authority_state(),
    })


@app.route('/api/metadata/authority/preview', methods=['POST'])
def metadata_authority_preview():
    body = request.get_json(silent=True) or {}
    target = str(body.get('target', '') or '')
    providers = _metadata_provider_status()
    if target not in providers:
        return jsonify({'error': 'Unknown metadata provider'}), 400
    if not providers[target]['available']:
        return jsonify({'error': f"{providers[target]['label']} is not configured"}), 400
    preview = _get_metadata_migration_coordinator().preview(target)
    preview.pop('paths', None)
    preview['source'] = _active_metadata_provider()
    return jsonify(preview)


@app.route('/api/metadata/authority/migrate', methods=['POST'])
def metadata_authority_migrate():
    body = request.get_json(silent=True) or {}
    target = str(body.get('target', '') or '')
    providers = _metadata_provider_status()
    if target not in providers:
        return jsonify({'error': 'Unknown metadata provider'}), 400
    if not providers[target]['available']:
        return jsonify({'error': f"{providers[target]['label']} is not configured"}), 400
    if _get_identity_audit_coordinator().status().get('status') == 'running':
        return jsonify({'error': 'Library identity audit is already active'}), 409
    try:
        state = _get_metadata_migration_coordinator().start(
            target,
            source=_active_metadata_provider(),
            background=True,
        )
    except RuntimeError as error:
        return jsonify({'error': str(error)}), 409
    return jsonify(_public_migration_state(state))


@app.route('/api/metadata/migration')
def metadata_migration_status():
    return jsonify(_public_migration_state(_get_metadata_migration_coordinator().status()))


@app.route('/api/metadata/migration/<action>', methods=['POST'])
def metadata_migration_action(action):
    coordinator = _get_metadata_migration_coordinator()
    actions = {
        'pause': coordinator.pause,
        'resume': coordinator.resume,
        'cancel': coordinator.cancel,
        'retry': coordinator.retry_failed,
    }
    handler = actions.get(action)
    if not handler:
        return jsonify({'error': 'Unknown migration action'}), 404
    return jsonify(_public_migration_state(handler()))


def _identity_audit_paths():
    _auto_sync_plex(force=False)
    return [full_path for _, _, _, full_path in _iter_video_files()]


def _identity_audit_fingerprint(
    path,
    provider,
    store=None,
    snapshot=None,
    plex_data=None,
    record=None,
    tmdb_data=None,
):
    store = store or _metadata_store()
    key = store._key(path)
    if record is None:
        record = (
            snapshot.get('files', {}).get(key, {})
            if snapshot is not None
            else store.catalog.get_record('app_metadata/files.json', key, {})
        )
    filename = os.path.basename(path)
    plex_data = dict(
        plex_data
        or (
            snapshot.get('plex_files', {}).get(key, {})
            if snapshot is not None
            else store.get_plex_metadata(path)
        )
        or _plex_cache.get(_norm(path), {})
        or _plex_matched_by_fname.get(filename.lower(), {})
        or {}
    )
    try:
        stat_result = os.stat(path)
    except OSError:
        return {}
    provider_id = (
        str(plex_data.get('plex_guid') or plex_data.get('guid') or '')
        if provider == 'plex'
        else str(record.get('tmdb_id') or '')
    )
    if tmdb_data is None and provider == 'tmdb' and provider_id:
        tmdb_data = (
            snapshot.get('tmdb_movies', {}).get(provider_id, {})
            if snapshot is not None
            else store.get_tmdb_metadata(provider_id)
        )
    tmdb_data = dict(tmdb_data or {})
    title = (
        plex_data.get('plex_title')
        if provider == 'plex'
        else tmdb_data.get('title')
    ) or plex_data.get('plex_title') or record.get('metadata_title') or ''
    year = (
        plex_data.get('plex_year')
        if provider == 'plex'
        else tmdb_data.get('year')
    ) or plex_data.get('plex_year') or record.get('metadata_year') or ''
    return {
        'rule_version': IDENTITY_AUDIT_RULE_VERSION,
        'provider': provider,
        'size': int(stat_result.st_size),
        'modified_time_ns': int(stat_result.st_mtime_ns),
        'provider_id': provider_id,
        'title': _norm_movie_title(title),
        'year': str(year or ''),
    }


def _identity_plex_candidates(path, queries, plex_data):
    rating_key = str((plex_data or {}).get('rating_key', '') or _plex_rating_key_for_path(path))
    if not rating_key:
        return []
    merged = {}
    for query in queries or []:
        for candidate in _smart_match_plex_candidates(
            rating_key,
            query.get('title', ''),
            query.get('year', ''),
        ):
            identity = str(candidate.get('guid') or '')
            if not identity:
                continue
            candidate = {
                **candidate,
                'plex_guid': identity,
                'title': candidate.get('title') or candidate.get('name') or '',
                'query_sources': [query.get('source', '')],
            }
            current = merged.get(identity)
            if current is None:
                merged[identity] = candidate
            else:
                current['provider_rank'] = min(
                    int(current.get('provider_rank', 999) or 999),
                    int(candidate.get('provider_rank', 999) or 999),
                )
                current['query_sources'] = list(dict.fromkeys([
                    *(current.get('query_sources') or []),
                    *[source for source in candidate.get('query_sources', []) if source],
                ]))
    return list(merged.values())


def _process_identity_audit_path(path, provider='tmdb', force_deep=False):
    if not os.path.isfile(path) or not _path_library_root(path):
        return {
            'outcome': 'unmatched',
            'reason': 'File is no longer available in the Library',
        }
    store = _metadata_store()
    key = store._key(path)
    record = store.catalog.get_record('app_metadata/files.json', key, {})
    manual_match = store.get_manual_match(path)
    fingerprint = store.get_identity_audit_fingerprint(path)
    facts = _metadata_file_facts(path, probe=False)
    filename = facts['filename']
    plex_data = dict(
        store.get_plex_metadata(path)
        or _plex_cache.get(_norm(path), {})
        or _plex_matched_by_fname.get(filename.lower(), {})
        or {}
    )
    current_id = str(record.get('tmdb_id', '') or '')
    current_tmdb = store.get_tmdb_metadata(current_id) if current_id else {}
    verification = verify_catalog_identity({
        **record,
        'path': path,
        'raw_json': {**facts, **record, 'path': path},
        'manual_json': manual_match,
        'tmdb_json': current_tmdb,
        'plex_json': plex_data,
        'audit_fingerprint_json': fingerprint,
    })
    if verification.get('decision_origin') == DECISION_ORIGIN_USER_MANUAL:
        return {
            'outcome': 'manual',
            'filename': filename,
            'reasons': ['explicit user identity is protected'],
        }
    if not verification.get('accepted'):
        return {
            'outcome': 'unmatched',
            'filename': filename,
            'reasons': verification.get('reasons', []),
        }
    if verification.get('classification') == 'verified' and not force_deep:
        return {
            'outcome': 'verified',
            'filename': filename,
            'reasons': verification.get('reasons', []),
            'drift_reasons': verification.get('drift_reasons', []),
        }

    if provider == 'plex':
        current = {
            **plex_data,
            'plex_guid': str(plex_data.get('plex_guid') or plex_data.get('guid') or ''),
            'tmdb_id': str(plex_data.get('tmdb_id') or ''),
            'imdb_id': str(plex_data.get('imdb_id') or ''),
            'title': plex_data.get('plex_title') or facts.get('parsed_title', ''),
            'year': str(plex_data.get('plex_year') or facts.get('parsed_year', '')),
        }
    else:
        current = {
            **current_tmdb,
            'tmdb_id': current_id,
            'imdb_id': str(
                current_tmdb.get('imdb_id')
                or record.get('imdb_id')
                or plex_data.get('imdb_id')
                or ''
            ),
            'title': current_tmdb.get('title') or plex_data.get('plex_title') or facts.get('parsed_title', ''),
            'year': str(current_tmdb.get('year') or plex_data.get('plex_year') or facts.get('parsed_year', '')),
        }
    queries = _identity_queries(path, facts, plex_data)
    candidates = (
        _identity_plex_candidates(path, queries, plex_data)
        if provider == 'plex'
        else _identity_tmdb_candidates(queries)
    )
    if provider == 'tmdb':
        candidates = _enriched_identity_tmdb_candidates(queries, candidates, store=store)
        merged_candidates = []
        found_current = False
        for candidate in candidates:
            candidate_id = str(candidate.get('tmdb_id') or candidate.get('id') or '')
            if current_id and candidate_id == current_id:
                found_current = True
                merged_candidates.append({
                    **candidate,
                    **current_tmdb,
                    'tmdb_id': current_id,
                    'provider_rank': candidate.get('provider_rank', 999),
                    'query_sources': candidate.get('query_sources', []),
                })
            else:
                merged_candidates.append(candidate)
        if current_id and not found_current:
            merged_candidates.append({
                **current_tmdb,
                'tmdb_id': current_id,
                'title': current_tmdb.get('title') or current.get('title', ''),
                'year': str(current_tmdb.get('year') or current.get('year', '')),
                'provider_rank': 999,
                'query_sources': ['accepted_provider'],
            })
        candidates = merged_candidates

    independent_claims = [
        plex_data if provider == 'tmdb' else current_tmdb
    ] if (plex_data if provider == 'tmdb' else current_tmdb) else []
    decision = evaluate_identity(
        queries,
        candidates,
        current=current,
        provider=provider,
        mode='audit',
        independent_claims=independent_claims,
    )
    candidate = decision.get('candidate', {})
    candidate_id = str(
        candidate.get('plex_guid') or candidate.get('guid') or ''
        if provider == 'plex'
        else candidate.get('tmdb_id', '') or ''
    )
    if not candidate_id:
        return {
            'filename': filename,
            'reason': f'No {provider.upper()} identity candidate',
            'current': current,
            **decision,
            'outcome': 'ambiguous',
        }
    if decision.get('outcome') == 'verified':
        verified_fingerprint = _identity_audit_fingerprint(
            path,
            provider,
            store=store,
            plex_data=plex_data,
            record=record,
            tmdb_data=current_tmdb,
        )
        if verified_fingerprint:
            decision_origin = verification.get('decision_origin') or infer_decision_origin(
                record,
                manual_match,
                fingerprint,
            )
            store.save_identity_audit_fingerprint(path, {
                **verified_fingerprint,
                **({'decision_origin': decision_origin} if decision_origin else {}),
            })
        return {
            'outcome': 'verified',
            'filename': filename,
            'reasons': decision.get('reasons', []),
        }
    outcome = {
        'accepted': 'tolerated',
        'contradicted': 'actionable',
        'ambiguous': 'ambiguous',
        'unmatched': 'unmatched',
    }.get(decision.get('outcome'), 'ambiguous')
    return {
        'outcome': outcome,
        'path': path,
        'filename': filename,
        'current': current,
        'candidate': candidate,
        'alternatives': decision.get('alternatives', []),
        'status': decision.get('status', 'review'),
        'classification': 'actionable' if outcome == 'actionable' else decision.get('classification', 'review'),
        'automatic': False,
        'evidence_score': decision.get('evidence_score', 0),
        'runner_up_gap': decision.get('runner_up_gap', 0),
        'reasons': list(dict.fromkeys(decision.get('reasons') or [])),
        'query_sources': decision.get('query_sources', []),
        'preselected': False,
        'provider': provider,
        'identity_revision': int(record.get('identity_revision', 0) or 0),
    }


def _get_identity_audit_coordinator():
    global _identity_audit_coordinator, _identity_audit_store_dir
    store_dir = str(Path(_user_data_dir).resolve())
    if _identity_audit_coordinator is None or _identity_audit_store_dir != store_dir:
        store = _metadata_store()
        _identity_audit_coordinator = IdentityAuditCoordinator(
            load_state=store.get_identity_audit_state,
            save_state=store.save_identity_audit_state,
            list_paths=_identity_audit_paths,
            process_path=_process_identity_audit_path,
            batch_size=24,
            batch_delay=0.05,
            max_workers=3,
        )
        _identity_audit_store_dir = store_dir
    return _identity_audit_coordinator


def _public_identity_audit_state(state):
    state = dict(state or {})
    state.pop('paths', None)
    state['shadow_mode'] = state.get('shadow_mode') is not False
    state['mutates_metadata'] = False
    state['outcome_counts'] = {
        'verified': 0,
        'manual': 0,
        'tolerated': 0,
        'ambiguous': 0,
        'actionable': 0,
        'unmatched': 0,
        **dict(state.get('outcome_counts') or {}),
    }
    state['automatic_fixes'] = list(state.get('automatic_fixes') or [])
    proposals = []
    for proposal in state.get('proposals', []) or []:
        classification = proposal.get('classification') or (
            'recommended' if proposal.get('preselected') else 'review'
        )
        proposals.append({**proposal, 'classification': classification})
    state['proposals'] = proposals
    state['recommended_count'] = sum(
        1 for proposal in proposals
        if proposal.get('classification') == 'recommended'
    )
    state['review_count'] = len(proposals) - state['recommended_count']
    state['automatically_verified'] = int(state.get('automatically_verified', 0) or 0)
    state['last_checked_at'] = state.get('last_checked_at') or state.get('completed_at', 0)
    total = int(state.get('total', 0) or 0)
    processed = int(state.get('processed', 0) or 0)
    state['progress_percent'] = round((processed / total) * 100, 1) if total else 0
    return state


def _resolve_identity_audit_path(path):
    store = _metadata_store()
    state = store.get_identity_audit_state()
    proposals = list(state.get('proposals') or [])
    automatic_fixes = list(state.get('automatic_fixes') or [])
    normalized = _norm(path)
    remaining = [
        proposal for proposal in proposals
        if _norm(proposal.get('path', '')) != normalized
    ]
    remaining_automatic = [
        item for item in automatic_fixes
        if _norm(item.get('path', '')) != normalized
    ]
    if len(remaining) == len(proposals) and len(remaining_automatic) == len(automatic_fixes):
        return state
    state['proposals'] = remaining
    state['automatic_fixes'] = remaining_automatic
    state['recommended_count'] = sum(
        1 for proposal in remaining
        if proposal.get('classification') == 'recommended'
    )
    state['review_count'] = len(remaining) - state['recommended_count']
    state['updated_at'] = time.time()
    store.save_identity_audit_state(state)
    return state


@app.route('/api/metadata/identity-audit', methods=['GET', 'POST'])
def identity_audit():
    coordinator = _get_identity_audit_coordinator()
    if request.method == 'GET':
        return jsonify(_public_identity_audit_state(coordinator.status()))
    if _get_metadata_migration_coordinator().status().get('status') in {'running', 'paused'}:
        return jsonify({'error': 'Metadata migration is already active'}), 409
    body = request.get_json(silent=True) or {}
    provider = str(body.get('provider') or _active_metadata_provider() or 'tmdb')
    if provider not in {'tmdb', 'plex'}:
        provider = 'tmdb'
    if provider == 'tmdb' and not _tmdb_key:
        return jsonify({'error': 'TMDB is not configured'}), 400
    if provider == 'plex' and not (_plex_url and _plex_token):
        return jsonify({'error': 'Plex is not configured'}), 400
    try:
        state = coordinator.start(provider=provider, background=body.get('background') is not False)
    except RuntimeError as error:
        return jsonify({'error': str(error)}), 409
    return jsonify(_public_identity_audit_state(state))


@app.route('/api/metadata/identity-audit/<job_id>')
def identity_audit_status(job_id):
    state = _get_identity_audit_coordinator().status()
    if state.get('id') != job_id:
        return jsonify({'error': 'Identity audit job not found'}), 404
    return jsonify(_public_identity_audit_state(state))


@app.route('/api/metadata/identity-audit/<job_id>/cancel', methods=['POST'])
def identity_audit_cancel(job_id):
    coordinator = _get_identity_audit_coordinator()
    if coordinator.status().get('id') != job_id:
        return jsonify({'error': 'Identity audit job not found'}), 404
    return jsonify(_public_identity_audit_state(coordinator.cancel()))


@app.route('/api/metadata/identity-audit/<job_id>/pause', methods=['POST'])
def identity_audit_pause(job_id):
    coordinator = _get_identity_audit_coordinator()
    if coordinator.status().get('id') != job_id:
        return jsonify({'error': 'Identity audit job not found'}), 404
    return jsonify(_public_identity_audit_state(coordinator.pause()))


@app.route('/api/metadata/identity-audit/<job_id>/resume', methods=['POST'])
def identity_audit_resume(job_id):
    coordinator = _get_identity_audit_coordinator()
    if coordinator.status().get('id') != job_id:
        return jsonify({'error': 'Identity audit job not found'}), 404
    try:
        return jsonify(_public_identity_audit_state(coordinator.resume(background=True)))
    except RuntimeError as error:
        return jsonify({'error': str(error)}), 409


@app.route('/api/metadata/identity-audit/<job_id>/apply', methods=['POST'])
def identity_audit_apply(job_id):
    global _library_cache
    state = _get_identity_audit_coordinator().status()
    if state.get('id') != job_id:
        return jsonify({'error': 'Identity audit job not found'}), 404
    if state.get('shadow_mode') is not False:
        return jsonify({
            'error': 'Shadow identity audits are read-only; review the report before enabling corrections',
        }), 409
    selected = set((request.get_json(silent=True) or {}).get('proposal_ids', []))
    results = []
    for proposal in state.get('proposals', []):
        if proposal.get('id') not in selected:
            continue
        try:
            path = os.path.abspath(proposal.get('path', ''))
            if not os.path.isfile(path) or not _path_library_root(path):
                raise ValueError('File is outside the authorized Library or no longer exists')
            store = _metadata_store()
            record = store.snapshot().get('files', {}).get(store._key(path), {})
            if (
                'identity_revision' in proposal
                and int(proposal.get('identity_revision', 0) or 0)
                != int(record.get('identity_revision', 0) or 0)
            ):
                raise ValueError('File identity changed after audit; start a new Identity Review scan')
            candidate = proposal.get('candidate', {})
            provider = proposal.get('provider') or state.get('provider') or 'tmdb'
            facts = _metadata_file_facts(path, probe=False)
            if proposal.get('proposal_type') == 'metadata_discrepancy':
                context = _metadata_override_context_for_path(path)
                _metadata_store().save_metadata_override(
                    context['identity'],
                    title=candidate.get('title') or context['provider'].get('title', ''),
                    year=str(candidate.get('year', '') or ''),
                )
            elif provider == 'plex':
                _metadata_store().accept_plex_identity(path, {
                    'rating_key': candidate.get('rating_key') or _plex_rating_key_for_path(path),
                    'plex_guid': candidate.get('plex_guid') or candidate.get('guid'),
                    'plex_title': candidate.get('title') or candidate.get('name'),
                    'plex_year': str(candidate.get('year', '') or ''),
                },
                    source='identity_audit_plex',
                    decision_origin=DECISION_ORIGIN_IDENTITY_AUDIT,
                    facts=facts,
                )
            else:
                metadata = _fetch_tmdb_metadata_by_id(
                    candidate.get('tmdb_id'),
                    store=_metadata_store(),
                    refresh=True,
                    match_source='identity_audit_tmdb',
                ) or candidate
                _metadata_store().accept_tmdb_identity(
                    path,
                    metadata,
                    source='identity_audit_tmdb',
                    decision_origin=DECISION_ORIGIN_IDENTITY_AUDIT,
                    facts=facts,
                )
            fingerprint = _identity_audit_fingerprint(path, provider, store=_metadata_store())
            if fingerprint:
                _metadata_store().save_identity_audit_fingerprint(path, fingerprint)
            results.append({'id': proposal.get('id'), 'path': path, 'success': True})
        except Exception as error:
            results.append({'id': proposal.get('id'), 'path': proposal.get('path'), 'success': False, 'error': str(error)})
    successful_ids = {result.get('id') for result in results if result.get('success')}
    if successful_ids:
        state['proposals'] = [
            proposal for proposal in state.get('proposals', [])
            if proposal.get('id') not in successful_ids
        ]
        state['recommended_count'] = sum(
            1 for proposal in state['proposals']
            if proposal.get('classification') == 'recommended'
        )
        state['review_count'] = len(state['proposals']) - state['recommended_count']
        state['applied'] = int(state.get('applied', 0) or 0) + len(successful_ids)
        state['updated_at'] = time.time()
        _metadata_store().save_identity_audit_state(state)
    _library_cache = {}
    return jsonify({
        'applied': sum(1 for result in results if result.get('success')),
        'failed': sum(1 for result in results if not result.get('success')),
        'results': results,
    })


def _smart_match_tmdb_search(title, year=''):
    if not _tmdb_key:
        raise RuntimeError('TMDB is not configured')
    params = urllib.parse.urlencode({
        'query': title,
        'api_key': _tmdb_key,
        'language': 'en-US',
        'page': 1,
        'include_adult': _tmdb_include_adult_value(),
    })
    if year:
        params += '&year=' + urllib.parse.quote(str(year))
    req = urllib.request.Request(
        f"https://api.themoviedb.org/3/search/movie?{params}",
        headers={'Accept': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=10) as response:
        data = _json.loads(response.read().decode())
    return (data.get('results') or [])[:10]


def _fetch_tmdb_alternative_titles(tmdb_id):
    tmdb_id = str(tmdb_id or '').strip()
    if not tmdb_id or not _tmdb_key:
        return []
    params = urllib.parse.urlencode({'api_key': _tmdb_key})
    req = urllib.request.Request(
        f"https://api.themoviedb.org/3/movie/{urllib.parse.quote(tmdb_id)}/alternative_titles?{params}",
        headers={'Accept': 'application/json'},
    )
    with urllib.request.urlopen(req, timeout=10) as response:
        data = _json.loads(response.read().decode())
    return list(dict.fromkeys(
        str(item.get('title', '') or '').strip()
        for item in (data.get('titles') or [])
        if str(item.get('title', '') or '').strip()
    ))


def _smart_match_tmdb_alternative_titles(tmdb_id):
    tmdb_id = str(tmdb_id or '').strip()
    if not tmdb_id or not _tmdb_key:
        return []
    if tmdb_id in _smart_match_tmdb_alias_cache:
        return list(_smart_match_tmdb_alias_cache[tmdb_id])
    try:
        titles = _fetch_tmdb_alternative_titles(tmdb_id)
    except Exception:
        titles = []
    _smart_match_tmdb_alias_cache[tmdb_id] = titles
    return list(titles)


def _smart_match_tmdb_candidates(title, year='', *, exact_first=False, details=None):
    merged = {}
    for query_year, source in ((year, 'title_with_year'), ('', 'title_without_year')):
        if not query_year and source == 'title_with_year':
            continue
        for rank, movie in enumerate(_smart_match_tmdb_search(title, query_year), 1):
            # Query hints are not provider facts. In particular an undated
            # namesake must never inherit the requested year and beat a film
            # with a real festival/theatrical date discrepancy.
            normalized = _normalize_tmdb_movie_summary(movie)
            normalized['original_title'] = str(movie.get('original_title', '') or '')
            identity = str(normalized.get('tmdb_id', '') or '')
            if not identity:
                continue
            current = merged.get(identity)
            if current is None:
                normalized['provider_rank'] = rank
                normalized['query_sources'] = [source]
                merged[identity] = normalized
            else:
                current['provider_rank'] = min(int(current.get('provider_rank', rank)), rank)
                current['query_sources'] = list(dict.fromkeys([*current.get('query_sources', []), source]))
        if exact_first and source == 'title_with_year':
            # The same identity owner must accept the complete year-filtered
            # candidate set. Uncertain, alias-only and wrong-year results retain
            # the existing deeper searches instead of selecting the first hit.
            decision = evaluate_identity([{'title': title, 'year': year}], list(merged.values()))
            selected = decision.get('candidate') or {}
            release_year = str(selected.get('release_date') or '')[:4]
            exact_title = _norm_movie_title(title) in {_norm_movie_title(selected.get('title') or ''),
                                                      _norm_movie_title(selected.get('original_title') or '')}
            if decision.get('outcome') == 'accepted' and release_year and exact_title:
                proven = release_year == str(year)
                if (not proven and details and release_year.isdigit() and str(year).isdigit()
                        and abs(int(release_year) - int(year)) == 1):
                    raw = details(selected['tmdb_id'])
                    if raw and str(raw.get('id')) == str(selected['tmdb_id']):
                        merged[str(selected['tmdb_id'])]['_resolved_details'] = raw
                        proven = (str(raw.get('release_date') or '')[:4] == release_year
                                  and str(year) in _tmdb_release_year_values(raw))
                if proven:
                    return sorted(merged.values(), key=lambda item: int(item.get('provider_rank', 999)))
    candidates = sorted(merged.values(), key=lambda item: int(item.get('provider_rank', 999)))
    for candidate in candidates[:3]:
        candidate['alternative_titles'] = _smart_match_tmdb_alternative_titles(candidate.get('tmdb_id'))
    for candidate in candidates[3:]:
        candidate.setdefault('alternative_titles', [])
    return candidates


def _smart_match_plex_candidates(rating_key, title, year='', imdb_id='', tmdb_id=''):
    if not _plex_url or not _plex_token:
        raise RuntimeError('Plex is not configured')
    if not rating_key:
        return []
    results = PlexMatchAdapter(
        _plex_url,
        _plex_token,
        open_url=urllib.request.urlopen,
    ).search(
        rating_key,
        title=title,
        year=year,
        imdb_id=imdb_id,
        tmdb_id=tmdb_id,
    )
    for candidate in results:
        poster_url = str(candidate.get('poster_url') or '')
        if poster_url.startswith('/'):
            candidate['poster_url'] = f"/api/plex/image?path={urllib.parse.quote(poster_url, safe='')}"
    return results


def _ollama_api_json(base_url, endpoint, *, payload=None, timeout=60):
    url = str(base_url or '').strip().rstrip('/')
    if not url:
        raise RuntimeError('Ollama is not configured')
    body = _json.dumps(payload).encode() if payload is not None else None
    headers = {'Accept': 'application/json'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    req = urllib.request.Request(
        f"{url}{endpoint}",
        data=body,
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=timeout) as response:
        return _json.loads(response.read().decode())


def _ollama_chat_content(messages):
    if not _ollama_url or not _ollama_model:
        raise RuntimeError('Ollama is not configured')
    raw = _ollama_api_json(_ollama_url, '/api/chat', payload={
        'model': _ollama_model,
        'messages': messages,
        'stream': False,
        'format': 'json',
        'options': {'temperature': 0},
    })
    return str(raw.get('message', {}).get('content', '') or '')


def _ollama_json_content(content):
    text = str(content or '').strip()
    try:
        return _json.loads(text)
    except _json.JSONDecodeError:
        fenced = re.fullmatch(r'```(?:json)?\s*(.*?)\s*```', text, flags=re.IGNORECASE | re.DOTALL)
        if not fenced:
            raise
        return _json.loads(fenced.group(1))


def _smart_match_ai_batch(items):
    safe_items = [{
        'id': str(item.get('id', '') or ''),
        'filename': os.path.basename(str(item.get('filename', '') or '')),
        'folder_name': os.path.basename(str(item.get('folder_name', '') or '')),
        'title_hint': str(item.get('title_hint', '') or ''),
        'year_hint': str(item.get('year_hint', '') or ''),
    } for item in (items or [])[:8]]
    expected_ids = [item['id'] for item in safe_items if item['id']]
    system_message = (
        'For every supplied movie file, infer the canonical theatrical movie title and original '
        'release year. Preserve each id. Hints may be malformed and are not authoritative. '
        'Return one JSON object shaped as '
        '{"matches":[{"id":"item-1","title":"Movie","year":"YYYY",'
        '"alternatives":[{"title":"Alias","year":"YYYY"}]}]}. '
        'Include up to three alternatives only when useful. Do not omit an id or include markdown.'
    )
    initial_content = ''
    first_error = ''
    try:
        initial_content = _ollama_chat_content([
            {'role': 'system', 'content': system_message},
            {'role': 'user', 'content': _json.dumps({'files': safe_items})},
        ])
        parsed = parse_ai_match_response(initial_content, expected_ids)
    except Exception as error:
        parsed = {'matches': {}, 'missing_ids': expected_ids, 'duplicate_ids': []}
        first_error = str(error)
    retry_ids = list(dict.fromkeys([*parsed.get('missing_ids', []), *parsed.get('duplicate_ids', [])]))
    if retry_ids:
        retry_items = [item for item in safe_items if item['id'] in retry_ids]
        try:
            repaired_content = _ollama_chat_content([
                {
                    'role': 'system',
                    'content': (
                        'Repair the prior response. Return only valid JSON in the requested matches '
                        'shape, exactly once for every supplied id, with no markdown.'
                    ),
                },
                {
                    'role': 'user',
                    'content': _json.dumps({
                        'files': retry_items,
                        'invalid_response': initial_content,
                    }),
                },
            ])
            repaired = parse_ai_match_response(repaired_content, retry_ids)
            parsed['matches'].update(repaired.get('matches', {}))
            retry_ids = list(dict.fromkeys([
                *repaired.get('missing_ids', []),
                *repaired.get('duplicate_ids', []),
            ]))
        except Exception as error:
            first_error = first_error or str(error)
    errors = {
        item_id: f"AI response invalid after repair{': ' + first_error if first_error else ''}"
        for item_id in retry_ids
    }
    return {'matches': parsed.get('matches', {}), 'errors': errors}


def _smart_match_context(path):
    abs_path = os.path.abspath(str(path or ''))
    if not _path_library_root(abs_path):
        raise PermissionError('Path is outside the allowed movies directory')
    if not os.path.isfile(abs_path):
        raise FileNotFoundError('File not found')
    filename = os.path.basename(abs_path)
    store = _metadata_store()
    snapshot = store.snapshot()
    record = snapshot.get('files', {}).get(store._key(abs_path), {})
    plex_data = dict(
        snapshot.get('plex_files', {}).get(store._key(abs_path), {})
        or _plex_cache.get(_norm(abs_path), {})
        or _plex_matched_by_fname.get(filename.lower(), {})
        or _plex_unmatched.get(_norm(abs_path), {})
        or _plex_unmatched_by_fname.get(filename.lower(), {})
        or {}
    )
    if not plex_data.get('rating_key'):
        plex_data['rating_key'] = _plex_rating_key_for_path(abs_path)
    return abs_path, filename, store, record, plex_data


def _smart_match_queries(abs_path, filename, record, plex_data, ai_match=None):
    parsed = parse_release_filename(filename)
    queries = []
    _append_parsed_query(queries, parsed, 'filename')
    _append_folder_query(queries, abs_path, parse_release_filename)
    for title, year, source in (
        (record.get('candidate_title'), record.get('candidate_year'), 'saved_hint'),
        (plex_data.get('plex_title'), plex_data.get('plex_year'), 'plex_hint'),
    ):
        _append_parsed_query(queries, {'title': title, 'year': year}, source)
    if ai_match and ai_match.get('title'):
        _append_parsed_query(queries, {
            'title': ai_match['title'],
            'year': ai_match.get('year') or parsed.get('year', ''),
        }, 'ai_primary')
        for alternative in (ai_match.get('alternatives') or [])[:3]:
            _append_parsed_query(queries, {
                'title': alternative.get('title'),
                'year': alternative.get('year') or parsed.get('year', ''),
            }, 'ai_alternative')
    return parsed, _dedupe_title_year_queries(queries)


def _smart_match_candidates_for_queries(queries, provider, rating_key=''):
    candidates = []
    for query in queries:
        if provider == 'tmdb':
            found = _smart_match_tmdb_candidates(query.get('title', ''), query.get('year', ''))
        else:
            found = _smart_match_plex_candidates(
                rating_key,
                query.get('title', ''),
                query.get('year', ''),
            )
        for candidate in found:
            candidates.append({
                **candidate,
                'query_sources': list(dict.fromkeys([
                    query.get('source', 'filename'),
                    *(candidate.get('query_sources', []) or []),
                ])),
            })
    return candidates


def _process_smart_match_context(context, provider, ai_match=None, ai_warning=''):
    abs_path, filename, _, record, plex_data = context
    parsed, queries = _smart_match_queries(abs_path, filename, record, plex_data, ai_match)
    known_identity = {
        'tmdb_id': record.get('tmdb_id') or plex_data.get('tmdb_id'),
        'imdb_id': record.get('imdb_id') or plex_data.get('imdb_id'),
        'plex_guid': record.get('plex_guid') or plex_data.get('plex_guid') or plex_data.get('guid'),
    }
    rating_key = str(plex_data.get('rating_key') or record.get('rating_key') or '')
    if provider == 'plex' and not rating_key:
        return {
            'path': abs_path,
            'filename': filename,
            'parsed': parsed,
            'query': queries[0] if queries else parsed,
            'query_sources': [query.get('source') for query in queries],
            'ai_status': 'classic_fallback' if ai_warning else 'not_used',
            'ai_warning': ai_warning,
            'reason': 'Plex does not expose a usable rating key for this file',
        }
    candidates = _smart_match_candidates_for_queries(queries, provider, rating_key)
    ranked = rank_candidates(queries, candidates, known_identity=known_identity)
    primary_query = next(
        (query for query in queries if query.get('source') == 'ai_primary'),
        queries[0] if queries else parsed,
    )
    if not ranked:
        return {
            'path': abs_path,
            'filename': filename,
            'parsed': parsed,
            'query': primary_query,
            'query_sources': [query.get('source') for query in queries],
            'ai_status': 'classic_fallback' if ai_warning else ('used' if ai_match else 'not_used'),
            'ai_warning': ai_warning,
            'reason': 'No provider candidates found',
        }
    candidate = ranked[0]
    return {
        'path': abs_path,
        'filename': filename,
        'provider': provider,
        'method': 'ai' if ai_match or ai_warning else 'classic',
        'parsed': parsed,
        'query': primary_query,
        'queries': queries,
        'query_sources': list(dict.fromkeys(
            source
            for query in queries
            for source in [query.get('source')]
            if source
        )),
        'candidate': candidate,
        'confidence': candidate.get('evidence_score', candidate.get('confidence', 0)),
        'evidence_score': candidate.get('evidence_score', candidate.get('confidence', 0)),
        'runner_up_gap': candidate.get('runner_up_gap', 0),
        'recommendation': candidate.get('recommendation', 'weak'),
        'reasons': candidate.get('reasons', []),
        'preselected': bool(candidate.get('preselected')),
        'rating_key': rating_key,
        'ai_status': 'classic_fallback' if ai_warning else ('used' if ai_match else 'not_used'),
        'ai_warning': ai_warning,
        'identity_revision': int(record.get('identity_revision', 0) or 0),
    }


def _process_smart_match_batch(paths, provider, method, *, ai_runner=None):
    contexts = [_smart_match_context(path) for path in paths]
    ai_result = {'matches': {}, 'errors': {}}
    item_ids = [f'item-{index}' for index in range(len(contexts))]
    if method == 'ai':
        ai_items = []
        for item_id, context in zip(item_ids, contexts):
            abs_path, filename, _, record, plex_data = context
            parsed = parse_release_filename(filename)
            ai_items.append({
                'id': item_id,
                'filename': filename,
                'folder_name': os.path.basename(os.path.dirname(abs_path)),
                'title_hint': record.get('candidate_title') or plex_data.get('plex_title') or parsed.get('title'),
                'year_hint': record.get('candidate_year') or plex_data.get('plex_year') or parsed.get('year'),
            })
        ai_result = (ai_runner or _smart_match_ai_batch)(ai_items)
    results = []
    for item_id, context in zip(item_ids, contexts):
        ai_match = ai_result.get('matches', {}).get(item_id) if method == 'ai' else None
        ai_warning = ai_result.get('errors', {}).get(item_id, '') if method == 'ai' else ''
        results.append(_process_smart_match_context(
            context,
            provider,
            ai_match=ai_match,
            ai_warning=ai_warning,
        ))
    return results


def _process_smart_match_path(path, provider, method):
    return _process_smart_match_batch([path], provider, method)[0]


def _process_selected_smart_match_batch(paths, provider, binding):
    from services.ai_provider import AISelection
    from services.ai_jobs import AIJobError
    from services.chatgpt_matching import MovieIdentity
    from services.chatgpt_recommendations import JobCancellation
    job_id = binding['ai_job_id']
    job = _get_ai_job_store().snapshot(job_id)
    if job['selection'] != binding['selection']:
        raise AIJobError('native_match_binding_changed')
    selection = AISelection(**binding['selection'])
    inference = MovieIdentity(_get_chatgpt_transport(job_id), check_permission=_ai_check_permission)
    return _process_smart_match_batch(paths, provider, 'ai', ai_runner=lambda items:
        inference.identify(selection, items, cancel=JobCancellation(_get_ai_job_store(), job_id)))


def _get_smart_match_coordinator():
    global _smart_match_coordinator, _smart_match_store_dir
    store_dir = str(Path(_user_data_dir).resolve())
    if _smart_match_coordinator is None or _smart_match_store_dir != store_dir:
        store = _metadata_store()
        _smart_match_coordinator = SmartMatchCoordinator(
            load_state=store.get_smart_match_state,
            save_state=store.save_smart_match_state,
            process_path=_process_smart_match_path,
            process_batch=_process_smart_match_batch,
            batch_size=8,
            batch_delay=0.15,
            process_selected_batch=_process_selected_smart_match_batch,
        )
        _smart_match_store_dir = store_dir
    return _smart_match_coordinator


def _public_smart_match_state(state):
    state = dict(state or {})
    state.pop('paths', None)
    total = int(state.get('total', 0) or 0)
    processed = int(state.get('processed', 0) or 0)
    state['progress_percent'] = round((processed / total) * 100, 1) if total else 0
    state['ollama_available'] = bool(_ollama_url and _ollama_model)
    selected = _ai_provider_config.get('ai_provider', 'ollama')
    state['ai_provider'] = selected
    state['ai_available'] = _ai_provider_service.readiness('F3')['ready'] if selected == 'chatgpt' else state['ollama_available']
    state['providers'] = {
        'tmdb': bool(_tmdb_key),
        'plex': bool(_plex_url and _plex_token),
    }
    return state


@app.route('/api/metadata/smart-match', methods=['GET', 'POST'])
def smart_match_start():
    if request.method == 'GET':
        return jsonify(_public_smart_match_state(_get_smart_match_coordinator().status()))
    body = request.get_json(silent=True) or {}
    paths = list(dict.fromkeys(str(path or '') for path in body.get('paths', []) if path))
    provider = str(body.get('provider', 'tmdb') or 'tmdb').lower()
    method = str(body.get('method', 'classic') or 'classic').lower()
    if not paths:
        return jsonify({'error': 'Select at least one file'}), 400
    if provider not in {'tmdb', 'plex'} or method not in {'classic', 'ai'}:
        return jsonify({'error': 'Unknown Smart Match provider or method'}), 400
    if provider == 'tmdb' and not _tmdb_key:
        return jsonify({'error': 'TMDB is not configured'}), 400
    if provider == 'plex' and not (_plex_url and _plex_token):
        return jsonify({'error': 'Plex is not configured'}), 400
    internal_binding = request.environ.get('cp.ai_binding')
    selected_gpt = method == 'ai' and (internal_binding is not None or _ai_provider_config.get('ai_provider', 'ollama') == 'chatgpt')
    if method == 'ai' and not selected_gpt and not (_ollama_url and _ollama_model):
        return jsonify({'error': 'Ollama is not configured'}), 400
    store = _metadata_store()
    snapshot = store.snapshot()
    ineligible = []
    for path in paths:
        abs_path = os.path.abspath(path)
        if not _path_library_root(abs_path):
            return jsonify({'error': 'Path is outside the allowed movies directory'}), 403
        if not os.path.isfile(abs_path):
            return jsonify({'error': f'File not found: {path}'}), 404
        record = snapshot.get('files', {}).get(store._key(abs_path), {})
        resolved = resolve_authoritative_identity(record)
        if resolved.get('accepted'):
            ineligible.append({'path': abs_path, 'code': 'accepted'})
            continue
        if record.get('ingest_status') == 'pending' or record.get('metadata_status') == 'pending':
            ineligible.append({'path': abs_path, 'code': 'pending'})
            continue
        try:
            stat_result = os.stat(abs_path)
            if (
                record
                and record.get('size') is not None
                and int(record.get('size') or 0) != int(stat_result.st_size)
            ):
                ineligible.append({'path': abs_path, 'code': 'stale'})
        except OSError:
            ineligible.append({'path': abs_path, 'code': 'missing'})
    if ineligible:
        return jsonify({
            'error': 'One or more files are not eligible for Smart Match',
            'code': 'smart_match_ineligible',
            'items': ineligible,
        }), 409
    try:
        if selected_gpt:
            from services.ai_provider import AIProviderError, AISelection
            try:
                selection = AISelection(**internal_binding['selection']) if internal_binding else _ai_provider_service.snapshot('F3')
                if selection.feature != 'F3' or selection.provider != 'chatgpt' or selection.skill_hash != _load_chatgpt_skill('F3')['hash']:
                    raise AIProviderError('invalid_match_binding', 409)
                _ai_check_permission(selection)
            except AIProviderError as error:
                return jsonify({'error': error.code, 'code': error.code}), error.status
            service = _get_ai_job_service()
            child_context = {key: internal_binding[key] for key in ('parent_job_id', 'session_id')} if internal_binding else {}
            operation = service.store.create('F3', selection, {'paths': paths, 'database': provider, **child_context},
                body.get('request_key') or uuid.uuid4().hex)
            coordinator = _get_smart_match_coordinator()
            current = coordinator.status()
            if current.get('ai_binding', {}).get('ai_job_id') == operation['id']:
                return jsonify({**_public_smart_match_state(current), 'ai_job_id': operation['id']}), 202
            state = coordinator.start(paths, provider, method, background=False,
                ai_binding={'ai_job_id': operation['id'], 'selection': selection.public()})
            if body.get('background') is not False:
                service.start(operation['id'])
            return jsonify({**_public_smart_match_state(state), 'ai_job_id': operation['id']}), 202
        state = _get_smart_match_coordinator().start(
            paths,
            provider,
            method,
            background=body.get('background') is not False,
        )
    except RuntimeError as error:
        return jsonify({'error': str(error)}), 409
    return jsonify(_public_smart_match_state(state))


@app.route('/api/metadata/smart-match/<job_id>')
def smart_match_status(job_id):
    state = _get_smart_match_coordinator().status()
    if state.get('id') != job_id:
        return jsonify({'error': 'Smart Match job not found'}), 404
    return jsonify(_public_smart_match_state(state))


@app.route('/api/metadata/smart-match/<job_id>/cancel', methods=['POST'])
def smart_match_cancel(job_id):
    coordinator = _get_smart_match_coordinator()
    if coordinator.status().get('id') != job_id:
        return jsonify({'error': 'Smart Match job not found'}), 404
    ai_job_id = coordinator.status().get('ai_binding', {}).get('ai_job_id')
    if ai_job_id:
        operation = _get_ai_job_store().snapshot(ai_job_id)
        _get_ai_job_store().cancel(ai_job_id, operation['revision'], run_number=operation['cursor'].get('run_number', 0))
    return jsonify(_public_smart_match_state(coordinator.cancel()))


def _apply_plex_smart_match(proposal):
    candidate = proposal.get('candidate', {})
    rating_key = str(proposal.get('rating_key', '') or '')
    guid = str(candidate.get('guid', '') or '')
    if not rating_key or not guid:
        raise ValueError('Plex proposal is missing rating key or GUID')
    return _metadata_store().accept_plex_identity(proposal['path'], {
        'rating_key': rating_key,
        'plex_title': candidate.get('title') or candidate.get('name', ''),
        'plex_year': str(candidate.get('year', '') or ''),
        'plex_guid': guid,
    },
        source='smart_match_plex',
        decision_origin=DECISION_ORIGIN_SMART_MATCH,
        facts=_metadata_file_facts(proposal['path'], probe=False),
    )


@app.route('/api/metadata/smart-match/<job_id>/apply', methods=['POST'])
def smart_match_apply(job_id):
    global _library_cache
    state = _get_smart_match_coordinator().status()
    if state.get('id') != job_id:
        return jsonify({'error': 'Smart Match job not found'}), 404
    selected = set((request.get_json(silent=True) or {}).get('proposal_ids', []))
    proposals = [proposal for proposal in state.get('proposals', []) if proposal.get('id') in selected]
    results = []
    for proposal in proposals:
        try:
            _, _, store, record, _ = _smart_match_context(proposal.get('path'))
            preview_revision = int(proposal.get('identity_revision', 0) or 0)
            current_revision = int(record.get('identity_revision', 0) or 0)
            if current_revision != preview_revision:
                raise ValueError('File identity changed after preview; run Smart Match again')
            candidate = proposal.get('candidate', {})
            if proposal.get('provider') == 'tmdb':
                metadata = _fetch_tmdb_metadata_by_id(
                    candidate.get('tmdb_id'),
                    store=store,
                    refresh=True,
                    match_source='manual_tmdb',
                ) or candidate
                store.accept_tmdb_identity(
                    proposal['path'],
                    metadata,
                    source='smart_match_tmdb',
                    decision_origin=DECISION_ORIGIN_SMART_MATCH,
                    facts=_metadata_file_facts(proposal['path'], probe=False),
                )
            else:
                _apply_plex_smart_match(proposal)
            results.append({'id': proposal.get('id'), 'path': proposal.get('path'), 'success': True})
        except Exception as error:
            results.append({'id': proposal.get('id'), 'path': proposal.get('path'), 'success': False, 'error': str(error)})
    _library_cache = {}
    persisted = {
        **state,
        'status': 'applied',
        'applied_ids': [result['id'] for result in results if result['success']],
        'updated_at': time.time(),
    }
    _metadata_store().save_smart_match_state(persisted)
    return jsonify({
        'applied': sum(1 for result in results if result['success']),
        'failed': sum(1 for result in results if not result['success']),
        'results': results,
    })


@app.route('/api/metadata/smart-rename/preview', methods=['POST'])
def smart_rename_preview():
    body = request.get_json(silent=True) or {}
    items = body.get('items', [])
    if not items:
        return jsonify({'error': 'No rename items provided'}), 400
    token = uuid.uuid4().hex
    preview_items = []
    destinations = {}
    for item in items:
        old_path = os.path.abspath(str(item.get('path', '') or ''))
        blocked = ''
        if not _path_library_root(old_path):
            blocked = 'Path is outside the allowed movies directory'
        elif not os.path.isfile(old_path):
            blocked = 'File not found'
        extension = os.path.splitext(old_path)[1]
        release = item.get('release') or parse_release_filename(os.path.basename(old_path))
        new_filename = build_rename_filename(item.get('title'), item.get('year'), release, extension)
        new_path = os.path.join(os.path.dirname(old_path), new_filename)
        destination_key = _norm(new_path)
        if not blocked and not validate_rename_filename(new_filename):
            blocked = 'Generated filename is invalid'
        if not blocked and os.path.exists(new_path) and _norm(old_path) != destination_key:
            blocked = 'Destination file already exists'
        if not blocked and destination_key in destinations and destinations[destination_key] != _norm(old_path):
            blocked = 'Another selected file has the same destination'
        destinations[destination_key] = _norm(old_path)
        preview_items.append({
            'path': old_path,
            'old_filename': os.path.basename(old_path),
            'new_path': new_path,
            'new_filename': new_filename,
            'blocked': blocked,
        })
    preview = {'token': token, 'created_at': time.time(), 'items': preview_items}
    _metadata_store().save_smart_rename_preview(preview)
    return jsonify(preview)


@app.route('/api/metadata/smart-rename/apply', methods=['POST'])
def smart_rename_apply():
    global _library_cache
    body = request.get_json(silent=True) or {}
    preview = _metadata_store().get_smart_rename_preview()
    if not preview or body.get('token') != preview.get('token'):
        return jsonify({'error': 'Rename preview is missing or stale'}), 409
    selected = {_norm(path) for path in body.get('paths', [])}
    results = []
    renamed = 0
    for item in preview.get('items', []):
        if _norm(item.get('path')) not in selected:
            continue
        if item.get('blocked'):
            results.append({'path': item.get('path'), 'success': False, 'error': item['blocked']})
            continue
        old_path = item['path']
        new_path = item['new_path']
        try:
            if (
                not _path_library_root(old_path)
                or not _path_library_root(new_path)
                or not os.path.isfile(old_path)
            ):
                raise ValueError('File is no longer available inside the library')
            if os.path.exists(new_path) and _norm(old_path) != _norm(new_path):
                raise FileExistsError('Destination file already exists')
            os.rename(old_path, new_path)
            _migrate_library_path(old_path, new_path)
            results.append({'path': old_path, 'new_path': new_path, 'success': True})
            renamed += 1
        except Exception as error:
            results.append({'path': old_path, 'success': False, 'error': str(error)})
    if renamed:
        _library_cache = {}
        _plex_rescan()
    return jsonify({'renamed': renamed, 'failed': len(results) - renamed, 'results': results})


def _normalize_tmdb_collection_payload(data):
    parts = []
    for movie in data.get('parts', []) or []:
        parts.append(_normalize_tmdb_movie_summary(movie))
    parts.sort(key=lambda item: item.get('release_date') or item.get('year') or '')
    return {
        'id': str(data.get('id', '') or ''),
        'name': data.get('name', ''),
        'poster_url': _tmdb_image_url(data.get('poster_path')),
        'backdrop_url': _tmdb_image_url(data.get('backdrop_path'), 'w780'),
        'parts': parts,
    }


@app.route('/api/tmdb/person_movies')
def tmdb_person_movies():
    person_id = request.args.get('person_id', '').strip()
    role = request.args.get('role', 'actor').strip().lower()
    if role not in ('actor', 'director', 'writer'):
        role = 'actor'
    if not person_id or not _tmdb_key:
        return jsonify({'error': 'person_id and TMDB key required'}), 400
    genre_id = request.args.get('genre', '').strip()
    original_language = request.args.get('language', '').strip().lower()
    origin_country = request.args.get('country', '').strip().upper()
    min_votes_raw = request.args.get('min_votes', '').strip()
    year_from = request.args.get('year_from', '').strip()
    year_to = request.args.get('year_to', '').strip()
    min_rating_raw = request.args.get('min_rating', '').strip()
    sort_override = request.args.get('sort', '').strip()
    try:
        min_votes = int(min_votes_raw or 0)
    except ValueError:
        min_votes = 0
    try:
        min_rating = float(min_rating_raw or 0)
    except ValueError:
        min_rating = 0
    page = _tmdb_requested_page(request.args.get('page', '1'))
    page_size = _tmdb_requested_page_size(request.args.get('page_size', '20'))
    _ensure_tmdb_genres()
    try:
        _movie_ids, credits = _tmdb_person_credit_ids(person_id, role)

        movies = []
        seen = set()
        for item in credits:
            tmdb_id = str(item.get('id', '') or '')
            if not tmdb_id or tmdb_id in seen:
                continue
            seen.add(tmdb_id)
            movies.append(_normalize_tmdb_movie_summary(item))

        genre_name = ''
        if genre_id:
            try:
                genre_name = _tmdb_genres.get(int(genre_id), '')
            except ValueError:
                genre_name = ''

        def matches_criteria(movie):
            release_year = str(movie.get('release_date') or movie.get('year') or '')[:4]
            if genre_id and (not genre_name or genre_name not in (movie.get('genres') or [])):
                return False
            movie_language = str(movie.get('original_language') or movie.get('language') or '').strip().lower()
            language_name = str(_LANG_NAMES.get(original_language, '') or '').strip().lower()
            if original_language and movie_language not in (original_language, language_name):
                return False
            movie_countries = movie.get('origin_country') or [movie.get('country'), movie.get('country_code')]
            if origin_country and not any(str(country or '').strip().upper() == origin_country for country in movie_countries):
                return False
            if min_votes and int(movie.get('tmdb_vote_count') or 0) < min_votes:
                return False
            if year_from and (not release_year or release_year < year_from):
                return False
            if year_to and (not release_year or release_year > year_to):
                return False
            if min_rating and float(movie.get('tmdb_rating') or 0) < min_rating:
                return False
            return True

        movies = [movie for movie in movies if matches_criteria(movie)]
        if sort_override == 'vote_average.desc':
            movies.sort(key=lambda movie: float(movie.get('tmdb_rating') or 0), reverse=True)
        elif sort_override == 'vote_count.desc':
            movies.sort(key=lambda movie: int(movie.get('tmdb_vote_count') or 0), reverse=True)
        elif sort_override == 'primary_release_date.desc':
            movies.sort(key=lambda movie: movie.get('release_date') or '', reverse=True)
        elif sort_override == 'title.asc':
            movies.sort(key=lambda movie: str(movie.get('title') or '').casefold())
        else:
            movies.sort(key=lambda movie: (
                float(movie.get('popularity') or 0),
                movie.get('release_date') or ''
            ), reverse=True)

        total_results = len(movies)
        total_pages = max(1, (total_results + page_size - 1) // page_size)
        page = min(page, total_pages)
        start = (page - 1) * page_size
        end = start + page_size
        return jsonify({
            'results': movies[start:end],
            'total_pages': total_pages,
            'page': page,
            'page_size': page_size,
            'total_results': total_results,
            'role': role,
            'person_id': person_id,
        })
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid TMDB API key — check Settings.'}), 401
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/tmdb/person')
def tmdb_person():
    person_id = request.args.get('person_id', '').strip()
    if not person_id or not _tmdb_key:
        return jsonify({'error': 'person_id and TMDB key required'}), 400
    try:
        safe_id = urllib.parse.quote(str(person_id))
        url = (f"https://api.themoviedb.org/3/person/{safe_id}"
               f"?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US")
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = _json.loads(resp.read().decode())
        return jsonify(normalize_tmdb_person_details(raw))
    except urllib.error.HTTPError as e:
        if e.code == 401:
            return jsonify({'error': 'Invalid TMDB API key - check Settings.'}), 401
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/tmdb/card-projections', methods=['POST'])
def tmdb_card_projections():
    body = request.get_json(silent=True) or {}
    raw_movies = body.get('movies')
    if not isinstance(raw_movies, list):
        return jsonify({'error': 'movies must be an array'}), 400

    movies = []
    seen = set()
    for raw_movie in raw_movies:
        if not isinstance(raw_movie, dict):
            continue
        key = str(raw_movie.get('key', '') or '').strip()
        tmdb_id = str(raw_movie.get('tmdb_id', '') or '').strip()
        poster_url = str(raw_movie.get('poster_url', '') or '').strip()
        if not key or key in seen or (tmdb_id and not tmdb_id.isdigit()):
            continue
        if not tmdb_id and not _plex_thumb_from_poster_url(poster_url):
            continue
        seen.add(key)
        movies.append({'key': key, 'tmdb_id': tmdb_id, 'poster_url': poster_url})
        if len(movies) == 50:
            break

    if not movies:
        return jsonify({'items': {}, 'requested': 0, 'resolved': 0})

    store = _metadata_store()
    items = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(6, len(movies))) as executor:
        futures = {
            executor.submit(_movie_card_projection, movie, store): movie['key']
            for movie in movies
        }
        for future in concurrent.futures.as_completed(futures):
            key = futures[future]
            try:
                projection = future.result()
            except Exception:
                projection = {}
            if projection:
                items[key] = projection

    return jsonify({
        'items': items,
        'requested': len(movies),
        'resolved': len(items),
        'catalog_generation': store.catalog.generation('media'),
    })


_movie_relationships = MovieRelationships()


def _fetch_movie_relationship_page(movie_id, source, page):
    query = urllib.parse.urlencode({'api_key': _tmdb_key, 'language': 'en-US', 'page': page})
    url = f'https://api.themoviedb.org/3/movie/{int(movie_id)}/{source}?{query}'
    req = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=10) as response:
        return _json.loads(response.read().decode())


@app.route('/api/tmdb/related')
def tmdb_related():
    if not _tmdb_key:
        return jsonify({'error': 'TMDB key required'}), 400
    try:
        source = request.args.get('source', 'recommendations')
        page = int(request.args.get('page', '1'))
        page_size = int(request.args.get('page_size', '20'))
        if request.args.get('summary') == '1':
            return jsonify(_movie_relationships.summary(
                request.args.get('tmdb_id', '').strip(), source,
                _fetch_movie_relationship_page, _normalize_tmdb_movie_summary,
                page_size=page_size,
            ))
        return jsonify(_movie_relationships.listing(
            request.args.get('tmdb_id', '').strip(),
            source, page,
            _fetch_movie_relationship_page, _normalize_tmdb_movie_summary,
            page_size=page_size,
        ))
    except ValueError as error:
        return jsonify({'error': str(error)}), 400
    except Exception:
        return jsonify({'error': 'TMDB relationships are temporarily unavailable. Please retry.'}), 502


def _tmdb_release_schedule_refresh_due(details, fetched_at):
    if time.time() - float(fetched_at or 0) < 86400:
        return False
    release_date = str(details.get('release_date') or '')
    schedule = details.get('release_schedule') or {}
    cinema_dates = schedule.get('cinema_dates') or []
    if cinema_dates:
        release_date = min(release_date, cinema_dates[0])
    try:
        original_release = datetime.date.fromisoformat(release_date)
    except ValueError:
        return False
    today = datetime.date.today()
    recent_window_end = original_release + datetime.timedelta(days=90)
    if today <= recent_window_end:
        return True
    try:
        digital_date = datetime.date.fromisoformat(schedule.get('first_digital_date') or '')
    except ValueError:
        return False
    return today - datetime.timedelta(days=31) <= digital_date <= recent_window_end


@app.route('/api/tmdb/details')
def tmdb_details():
    global _tmdb_library_cache
    tmdb_id = request.args.get('tmdb_id', '').strip()
    language = request.args.get('language', 'en-US').strip() or 'en-US'
    refresh = request.args.get('refresh') == '1'
    if not tmdb_id or not _tmdb_key:
        return jsonify({'error': 'tmdb_id and TMDB key required'}), 400
    if language not in {'en-US', 'ar-SA'}:
        return jsonify({'error': 'Unsupported TMDB display language'}), 400
    transient = language != 'en-US'
    cached_result = None
    try:
        cached = None if transient else _tmdb_library_cache.get(str(tmdb_id))
        cached_data = dict(cached.get('data', {})) if cached else {}
        if (
            cached
            and not refresh
            and cached_data.get('release_date')
            and _tmdb_metadata_contract_complete(cached_data)
            and cached_data.get('credits_projection_version') == 2
        ):
            cached_result = {**cached_data, 'cached': True, 'fetched_at': cached.get('fetched_at', 0)}
            if not _tmdb_release_schedule_refresh_due(cached_data, cached_result['fetched_at']):
                return jsonify(cached_result)

        safe_id = urllib.parse.quote(str(tmdb_id))
        query = urllib.parse.urlencode({
            'api_key': _tmdb_key,
            'language': language,
            'append_to_response': 'credits,videos,release_dates,keywords',
        })
        url = f"https://api.themoviedb.org/3/movie/{safe_id}?{query}"
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            raw = _json.loads(resp.read().decode())

        details = _normalize_tmdb_metadata(raw)
        details.update(_normalize_tmdb_details_payload(raw))
        if 'release_schedule' not in details and 'release_schedule' in cached_data:
            details['release_schedule'] = cached_data['release_schedule']
        details['tmdb_id'] = str(tmdb_id)
        fetched_at = time.time()
        if not transient:
            _tmdb_library_cache[str(tmdb_id)] = {'fetched_at': fetched_at, 'data': details}
            _save_tmdb_library_cache(_tmdb_library_cache)
        result = dict(details)
        result['cached'] = False
        result['fetched_at'] = fetched_at
        if transient:
            result['display_language'] = language
            result['transient'] = True
        return jsonify(result)
    except urllib.error.HTTPError as e:
        if cached_result is not None:
            return jsonify(cached_result)
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        if cached_result is not None:
            return jsonify(cached_result)
        return jsonify({'error': str(e)}), 500


def _effective_tmdb_collection(collection_id, refresh=False):
    global _tmdb_collection_cache
    if not collection_id or not _tmdb_key:
        raise ValueError('collection_id and TMDB key required')
    cached = _tmdb_collection_cache.get(str(collection_id))
    if cached and not refresh:
        data = _curation_store().effective_collection(dict(cached.get('data', {})))
        data['cached'] = True
        data['fetched_at'] = cached.get('fetched_at', 0)
        return data
    safe_id = urllib.parse.quote(str(collection_id))
    url = (f"https://api.themoviedb.org/3/collection/{safe_id}"
           f"?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US")
    req = urllib.request.Request(url, headers={'Accept': 'application/json'})
    with urllib.request.urlopen(req, timeout=10) as resp:
        raw = _json.loads(resp.read().decode())
    tmdb_details = _normalize_tmdb_collection_payload(raw)
    fetched_at = time.time()
    _tmdb_collection_cache[str(collection_id)] = {'fetched_at': fetched_at, 'data': tmdb_details}
    _save_tmdb_collection_cache(_tmdb_collection_cache)
    result = _curation_store().effective_collection(tmdb_details)
    result['cached'] = False
    result['fetched_at'] = fetched_at
    return result


def _curation_payload(payload, store=None):
    store = store or _curation_store()
    return {
        **dict(payload or {}),
        'curation_generation': store.catalog.generation('curation'),
    }


def _followed_releases_payload(payload, store=None):
    store = store or _curation_store()
    result = store.followed_snapshot(payload)
    result['movies'] = _sort_followed_releases(result['movies'])
    return result


@app.route('/api/tmdb/collection')
def tmdb_collection():
    collection_id = request.args.get('collection_id', '').strip()
    refresh = request.args.get('refresh') == '1'
    try:
        return jsonify(_curation_payload(_effective_tmdb_collection(collection_id, refresh=refresh)))
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _library_collection_from_catalog(collection_id, records):
    collection_id = str(collection_id or '').strip()
    if not collection_id:
        return None
    parts = []
    collection_metadata = {}
    seen = set()
    for record in records:
        canonical = dict((record or {}).get('canonical_metadata') or {})
        collection = dict(canonical.get('collection') or {})
        if str(collection.get('id') or '') != collection_id:
            continue
        collection_metadata = collection_metadata or collection
        identity_key = str(canonical.get('tmdb_id') or record.get('path') or '').strip()
        if not identity_key or identity_key in seen:
            continue
        seen.add(identity_key)
        parts.append({
            'path': record.get('path', ''),
            'tmdb_id': str(canonical.get('tmdb_id') or ''),
            'imdb_id': str(canonical.get('imdb_id') or ''),
            'title': canonical.get('title', ''),
            'year': str(canonical.get('year') or ''),
            'release_date': canonical.get('release_date', ''),
            'poster_url': canonical.get('poster_url', ''),
        })
    if not parts:
        return None
    parts.sort(key=lambda part: (part.get('release_date') or f"{part.get('year', '')}-00-00", part.get('title', '')))
    effective = _curation_store().effective_collection({
        'id': collection_id,
        'name': collection_metadata.get('name', '') or f'Collection {collection_id}',
        'poster_url': collection_metadata.get('poster_url', ''),
        'backdrop_url': collection_metadata.get('backdrop_url', ''),
        'parts': parts,
    })
    if not effective.get('is_edited'):
        effective['source'] = 'library_sql'
    effective['detail_source'] = 'library_sql'
    return effective


@app.route('/api/library/collection/<collection_id>')
def library_collection(collection_id):
    try:
        store = _metadata_store()
        member_candidates, identities, other_candidates = store.catalog.store.collection_lookup(collection_id)
        local_members = [
            _catalog_library_item(candidate, store, None)
            for candidate in [*member_candidates, *other_candidates]
            if candidate.get('path') and os.path.isfile(candidate['path'])
        ]
        collection = _library_collection_from_catalog(collection_id, records=local_members)
        if collection is None:
            collection = _effective_tmdb_collection(collection_id, refresh=request.args.get('refresh') == '1')
        resolution = resolve_collection_membership(
            collection, [*identities, *local_members], path_exists=os.path.isfile,
        )
        return jsonify({
            **collection,
            **resolution,
            'owned_count': len(resolution['owned_paths']),
            'unresolved_count': len(resolution['unresolved_parts']),
            'catalog_generation': _catalog_repository().generation('media'),
            'curation_generation': _catalog_repository().generation('curation'),
        })
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/user/collection', methods=['POST'])
def save_user_collection():
    body = request.get_json(force=True, silent=True) or {}
    collection_id = str(body.get('collection_id', '') or '').strip()
    original = body.get('original') or {}
    parts = body.get('parts') or []
    if not collection_id or not original.get('name'):
        return jsonify({'error': 'collection_id and original collection are required'}), 400
    try:
        store = _curation_store()
        return jsonify(_curation_payload(store.save_collection_override(collection_id, original, parts), store))
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/user/collection/<collection_id>/reset', methods=['POST'])
def reset_user_collection(collection_id):
    try:
        store = _curation_store()
        reset = store.reset_collection(collection_id)
        return jsonify(_curation_payload({'success': True, 'reset': reset}, store))
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/user/followed-releases', methods=['GET', 'POST', 'DELETE'])
def user_followed_releases():
    store = _curation_store()
    if request.method == 'GET':
        if request.args.get('check') == '1':
            return check_user_followed_releases()
        _backfill_followed_release_dates(store, store.followed_all())
        return jsonify(_followed_releases_payload({}, store))
    body = request.get_json(force=True, silent=True) or {}
    movie = body.get('movie') or body
    try:
        if request.method == 'POST':
            profile_id = str(movie.get('profile_id') or _acquisition_repository().profile()['id'])
            _acquisition_repository().profile(profile_id)
            followed = store.follow_movie({**_movie_with_followed_imdb_identity(movie), 'profile_id': profile_id})
            return jsonify(_followed_releases_payload({'movie': followed}, store))
        removed = store.unfollow_movie(movie)
        return jsonify(_followed_releases_payload({'success': True, 'removed': removed}, store))
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/user/followed-releases/check', methods=['POST'])
def check_user_followed_releases():
    if not _followed_release_scan_lock.acquire(blocking=False):
        return jsonify(_followed_releases_payload(_followed_release_scan_in_progress()))
    try:
        return jsonify(_followed_releases_payload(_check_followed_releases()))
    except Exception as e:
        return jsonify({'error': str(e)}), 500
    finally:
        _followed_release_scan_lock.release()


@app.route('/api/user/followed-releases/reconcile-owned', methods=['POST'])
def reconcile_owned_user_followed_releases():
    try:
        return jsonify(_followed_releases_payload(_reconcile_followed_release_ownership()))
    except Exception as e:
        return jsonify({'error': str(e)}), 500


def _normalize_download_quality(value):
    text = str(value or '').strip().lower()
    return '4K' if text in {'4k', '2160p', 'uhd'} else '1080p'


def _download_variant_quality(value):
    text = str(value or '').strip().lower()
    if text in {'4k', '2160p', 'uhd'}:
        return '4K'
    if text in {'1080p', '1080'}:
        return '1080p'
    return ''


def _effective_download_trusted_indexer_ids(indexers=None):
    available = indexers
    if available is None:
        try:
            available = _fetch_enabled_prowlarr_indexers()
        except Exception:
            available = []
    enabled = {str(ix.get('id')) for ix in available}
    if _download_trusted_indexers_configured or _download_indexer_mode == 'custom':
        return [value for value in _download_trusted_indexers if value in enabled]
    if _download_indexer_mode == 'all':
        return [str(indexer.get('id')) for indexer in available if indexer.get('id') is not None]
    # Compatibility decoder only for saved legacy Movie policies. TV never reads this mode.
    if not _download_legacy_policy_configured:
        return [str(ix['id']) for ix in available if _is_ai_control_default_indexer(ix)]
    return _effective_trusted_release_indexer_ids(available)


def _effective_tv_download_trusted_indexer_ids(indexers=None):
    available = _ai_control_available_indexers() if indexers is None else indexers
    enabled = {str(ix.get('id')) for ix in available}
    return [value for value in _tv_download_trusted_indexers if value in enabled]








def _ai_control_download_preparer():
    config = _effective_ai_control_config()
    quality = _normalize_download_quality(config.get('download_quality') or '1080p')
    trusted_ids = list(config.get('trusted_indexers') or [])

    def prepare(movie):
        return _source_review_movie_row(movie, quality, trusted_ids)

    return prepare


@app.route('/api/sources/review/preview', methods=['POST'])
def source_review_preview():
    body = request.get_json(force=True, silent=True) or {}
    movies = body.get('movies') or []
    if not isinstance(movies, list) or not movies:
        return jsonify({'error': 'At least one movie is required'}), 400
    policy = str(body.get('policy') or 'shared').strip().lower()
    if policy == 'ai_control':
        ai_config = _effective_ai_control_config()
        quality = _normalize_download_quality(body.get('quality') or ai_config.get('download_quality') or '1080p')
        trusted_ids = list(ai_config.get('trusted_indexers') or [])
    else:
        quality = _normalize_download_quality(body.get('quality') or _download_default_quality)
        try:
            enabled_indexers = _fetch_enabled_prowlarr_indexers() if _prowlarr_url and _prowlarr_key else []
        except Exception:
            enabled_indexers = []
        trusted_ids = _effective_download_trusted_indexer_ids(enabled_indexers)
    rows = [None] * len(movies)
    worker_count = max(1, min(ai_control.DOWNLOAD_PREPARE_WORKERS, len(movies)))
    with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as executor:
        futures = {
            executor.submit(_source_review_movie_row, movie, quality, trusted_ids): index
            for index, movie in enumerate(movies)
        }
        for future in concurrent.futures.as_completed(futures):
            index = futures[future]
            try:
                rows[index] = future.result()
            except Exception as error:
                payload = _normalize_curated_movie(movies[index])
                selection_key = str((movies[index] or {}).get('selection_key') or '').strip()
                if selection_key:
                    payload['selection_key'] = selection_key
                rows[index] = {
                    **payload,
                    'quality': quality,
                    'upgrade': False,
                    'selected': False,
                    'status': 'blocked',
                    'variant': None,
                    'variants_by_quality': {'1080p': None, '4K': None},
                    'reason': str(error),
                }
    blocked = [row for row in rows if row.get('status') != 'ready']
    return jsonify({
        'rows': rows,
        'blocked': blocked,
        'defaults': {
            'quality': quality,
            'download_indexer_mode': _download_indexer_mode,
            'trusted_indexers': trusted_ids,
            'policy': policy,
        },
    })


@app.route('/api/sources/review/submit', methods=['POST'])
def source_review_submit():
    body = request.get_json(force=True, silent=True) or {}
    rows = body.get('rows') or []
    if not isinstance(rows, list):
        return jsonify({'error': 'Rows must be a list'}), 400
    selected = [
        row for row in rows
        if row.get('selected', True) is not False and row.get('status') == 'ready' and row.get('variant')
    ]
    if not selected:
        return jsonify({'error': 'No selected ready downloads were submitted'}), 400
    results = []
    for row in selected:
        if _curated_movie_is_owned(row) and not bool(row.get('upgrade')):
            results.append({
                'movie': row.get('title', ''),
                'skipped': True,
                'reason': 'Movie became owned after review; refresh to submit it as an upgrade',
            })
            continue
        try:
            results.append({'movie': row.get('title', ''), 'result': _ai_control_submit_download(row)})
        except Exception as error:
            results.append({'movie': row.get('title', ''), 'error': str(error)})
    return jsonify({
        'submitted_count': len([result for result in results if not result.get('error') and not result.get('skipped')]),
        'skipped_count': len([result for result in results if result.get('skipped')]),
        'results': results,
    })


def _curated_movie_is_owned(movie):
    if _find_owned_curation_movie(movie or {}):
        return True
    path = str((movie or {}).get('path') or '')
    return bool(path and _path_library_root(path) and os.path.isfile(path))


register_curation_routes(
    app,
    _curation_store,
    _curated_movie_is_owned,
    owned_resolver=_find_owned_curation_movie,
    owned_bulk_resolver=_find_owned_curation_movies,
)


_copy_export_jobs = {}
_copy_export_lock = threading.RLock()
_COPY_EXPORT_CHUNK_SIZE = 1024 * 1024


def _folder_browser_entry(path):
    return {
        'name': os.path.basename(os.path.normpath(path)) or path,
        'path': path,
        'type': 'folder',
    }


def _folder_browser_roots():
    candidates = []
    for path in _coerce_movie_dirs(_cfg):
        if os.path.isdir(path):
            candidates.append(path)
    home = Path.home()
    candidates.extend([
        str(home),
        str(home / 'Desktop'),
        str(home / 'Downloads'),
    ])
    if os.name == 'nt':
        for code in range(ord('A'), ord('Z') + 1):
            drive = f'{chr(code)}:\\'
            if os.path.isdir(drive):
                candidates.append(drive)
    seen = set()
    roots = []
    for path in candidates:
        try:
            resolved = str(Path(os.path.abspath(os.path.expanduser(path))).resolve())
        except OSError:
            continue
        key = os.path.normcase(os.path.normpath(resolved))
        if key in seen or not os.path.isdir(resolved):
            continue
        seen.add(key)
        roots.append(_folder_browser_entry(resolved))
    return sorted(roots, key=lambda entry: entry['name'].lower())


def _browse_system_folder(path):
    clean = str(path or '').strip()
    if not clean:
        return {
            'current_path': '',
            'parent': '',
            'roots': _folder_browser_roots(),
            'entries': [],
        }
    target = os.path.abspath(os.path.expanduser(clean))
    if not os.path.isdir(target):
        raise ValueError('Folder does not exist')
    current = str(Path(target).resolve())
    parent_path = os.path.dirname(current)
    parent = parent_path if parent_path and os.path.normcase(parent_path) != os.path.normcase(current) else ''
    entries = []
    try:
        with os.scandir(current) as scan:
            for entry in scan:
                try:
                    if entry.is_dir(follow_symlinks=False):
                        entries.append(_folder_browser_entry(str(Path(entry.path).resolve())))
                except OSError:
                    continue
    except OSError as error:
        raise ValueError(f'Could not open folder: {error}')
    return {
        'current_path': current,
        'parent': parent,
        'roots': _folder_browser_roots(),
        'entries': sorted(entries, key=lambda entry: entry['name'].lower()),
    }


def _copy_export_job_snapshot(job_id):
    with _copy_export_lock:
        job = _copy_export_jobs.get(str(job_id))
        if not job:
            raise KeyError('Export job not found')
        public = {key: value for key, value in job.items() if key != 'cancel_event'}
        public['items'] = [dict(item) for item in job.get('items', [])]
        return public


def _set_copy_export_job(job_id, **updates):
    with _copy_export_lock:
        job = _copy_export_jobs[str(job_id)]
        job.update(updates)
        job['updated_at'] = time.time()


def _prepare_copy_export_destination(destination):
    clean = str(destination or '').strip()
    if not clean:
        raise ValueError('Destination folder is required')
    abs_destination = os.path.abspath(os.path.expanduser(clean))
    if os.path.isfile(abs_destination):
        raise ValueError('Destination must be a folder')
    os.makedirs(abs_destination, exist_ok=True)
    return abs_destination


def _copy_export_entry(movie, destination):
    normalized = _normalize_curated_movie(movie or {})
    title = normalized.get('title') or 'Untitled movie'
    source = normalized.get('path', '')
    entry = {
        'title': title,
        'year': normalized.get('year', ''),
        'source': source,
        'destination': '',
        'status': 'pending',
        'reason': '',
        'bytes_total': 0,
        'bytes_done': 0,
    }
    if not source:
        entry.update({'status': 'skipped', 'reason': 'No local file path'})
        return entry
    abs_source = os.path.abspath(source)
    entry['source'] = abs_source
    if not os.path.isfile(abs_source):
        entry.update({'status': 'skipped', 'reason': 'Local file is missing'})
        return entry
    if os.path.splitext(abs_source)[1].lower() not in VIDEO_EXTENSIONS:
        entry.update({'status': 'skipped', 'reason': 'Not a supported video file'})
        return entry
    destination_path = os.path.join(destination, os.path.basename(abs_source))
    entry['destination'] = destination_path
    if _norm(abs_source) == _norm(destination_path):
        entry.update({'status': 'skipped', 'reason': 'Source and destination are the same file'})
        return entry
    try:
        source_size = os.path.getsize(abs_source)
    except OSError:
        entry.update({'status': 'skipped', 'reason': 'Could not read local file'})
        return entry
    entry['bytes_total'] = source_size
    if os.path.exists(destination_path):
        try:
            existing_size = os.path.getsize(destination_path)
        except OSError:
            existing_size = -1
        reason = 'File already exists' if existing_size == source_size else 'Filename conflict exists'
        entry.update({'status': 'skipped', 'reason': reason})
    return entry


def _create_copy_export_job(movies, destination, start=True):
    abs_destination = _prepare_copy_export_destination(destination)
    items = [_copy_export_entry(movie, abs_destination) for movie in (movies or [])]
    if not items:
        raise ValueError('At least one movie is required')
    job_id = uuid.uuid4().hex
    pending_items = [item for item in items if item.get('status') == 'pending']
    skipped_items = [item for item in items if item.get('status') == 'skipped']
    job = {
        'id': job_id,
        'status': 'queued' if pending_items else 'completed',
        'destination': abs_destination,
        'total_count': len(items),
        'copyable_count': len(pending_items),
        'copied_count': 0,
        'skipped_count': len(skipped_items),
        'failed_count': 0,
        'bytes_total': sum(int(item.get('bytes_total') or 0) for item in pending_items),
        'bytes_done': 0,
        'current': '',
        'error': '',
        'items': items,
        'created_at': time.time(),
        'updated_at': time.time(),
        'cancel_event': threading.Event(),
    }
    with _copy_export_lock:
        _copy_export_jobs[job_id] = job
    if start and pending_items:
        threading.Thread(target=_run_copy_export_job, args=(job_id,), daemon=True).start()
    return _copy_export_job_snapshot(job_id)


def _mark_copy_export_item(job_id, index, **updates):
    with _copy_export_lock:
        job = _copy_export_jobs[str(job_id)]
        job['items'][index].update(updates)
        job['updated_at'] = time.time()


def _copy_file_with_progress(job_id, index, item):
    source = item['source']
    destination = item['destination']
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    with open(source, 'rb') as src, open(destination, 'wb') as dst:
        while True:
            with _copy_export_lock:
                cancel_event = _copy_export_jobs[str(job_id)]['cancel_event']
            if cancel_event.is_set():
                raise InterruptedError('Copy cancelled')
            chunk = src.read(_COPY_EXPORT_CHUNK_SIZE)
            if not chunk:
                break
            dst.write(chunk)
            with _copy_export_lock:
                job = _copy_export_jobs[str(job_id)]
                item_state = job['items'][index]
                item_state['bytes_done'] = int(item_state.get('bytes_done') or 0) + len(chunk)
                job['bytes_done'] = int(job.get('bytes_done') or 0) + len(chunk)
                job['updated_at'] = time.time()
    shutil.copystat(source, destination)


def _run_copy_export_job(job_id):
    job_id = str(job_id)
    try:
        _set_copy_export_job(job_id, status='running')
        with _copy_export_lock:
            item_count = len(_copy_export_jobs[job_id].get('items', []))
        for index in range(item_count):
            with _copy_export_lock:
                job = _copy_export_jobs[job_id]
                item = dict(job['items'][index])
                if job['cancel_event'].is_set():
                    job['status'] = 'cancelled'
                    job['updated_at'] = time.time()
                    return _copy_export_job_snapshot(job_id)
            if item.get('status') != 'pending':
                continue
            if os.path.exists(item.get('destination', '')):
                _mark_copy_export_item(job_id, index, status='skipped', reason='File already exists')
                with _copy_export_lock:
                    _copy_export_jobs[job_id]['skipped_count'] += 1
                continue
            _mark_copy_export_item(job_id, index, status='copying')
            _set_copy_export_job(job_id, current=os.path.basename(item.get('source', '')))
            try:
                _copy_file_with_progress(job_id, index, item)
                _mark_copy_export_item(job_id, index, status='copied')
                with _copy_export_lock:
                    _copy_export_jobs[job_id]['copied_count'] += 1
            except InterruptedError:
                try:
                    if os.path.exists(item.get('destination', '')):
                        os.remove(item.get('destination', ''))
                except OSError:
                    pass
                _mark_copy_export_item(job_id, index, status='cancelled', reason='Copy cancelled')
                _set_copy_export_job(job_id, status='cancelled', current='')
                return _copy_export_job_snapshot(job_id)
            except Exception as error:
                _mark_copy_export_item(job_id, index, status='failed', reason=str(error))
                with _copy_export_lock:
                    _copy_export_jobs[job_id]['failed_count'] += 1
        final_status = 'completed'
        with _copy_export_lock:
            if _copy_export_jobs[job_id]['failed_count']:
                final_status = 'completed_with_errors'
        _set_copy_export_job(job_id, status=final_status, current='')
    except Exception as error:
        _set_copy_export_job(job_id, status='failed', error=str(error), current='')
    return _copy_export_job_snapshot(job_id)


@app.route('/api/library/export-jobs', methods=['POST'])
def library_export_jobs():
    body = request.get_json(force=True, silent=True) or {}
    try:
        return jsonify(_create_copy_export_job(body.get('movies') or [], body.get('destination', '')))
    except ValueError as e:
        return jsonify({'error': str(e)}), 400
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/library/export-jobs/<job_id>')
def library_export_job_detail(job_id):
    try:
        return jsonify(_copy_export_job_snapshot(job_id))
    except KeyError:
        return jsonify({'error': 'Export job not found'}), 404


@app.route('/api/library/export-jobs/<job_id>/cancel', methods=['POST'])
def library_export_job_cancel(job_id):
    with _copy_export_lock:
        job = _copy_export_jobs.get(str(job_id))
        if not job:
            return jsonify({'error': 'Export job not found'}), 404
        job['cancel_event'].set()
        if job.get('status') == 'queued':
            job['status'] = 'cancelled'
        job['updated_at'] = time.time()
    return jsonify(_copy_export_job_snapshot(job_id))


@app.route('/api/tmdb/imdb_id')
def tmdb_imdb_id():
    tmdb_id = request.args.get('tmdb_id', '').strip()
    if not tmdb_id or not _tmdb_key:
        return jsonify({'error': 'tmdb_id and TMDB key required'}), 400
    try:
        url = (f"https://api.themoviedb.org/3/movie/{urllib.parse.quote(str(tmdb_id))}"
               f"?api_key={urllib.parse.quote(_tmdb_key)}&language=en-US")
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = _json.loads(resp.read().decode())
        imdb_id = data.get('imdb_id', '')
        if not imdb_id:
            return jsonify({'error': 'No IMDB ID found for this title'}), 404
        return jsonify({'imdb_id': imdb_id})
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'TMDB returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# ── Ollama / Pick My Movie ───────────────────────────────────────────────────

def _ollama_validate_model(url, model):
    started_at = time.monotonic()
    raw = _ollama_api_json(url, '/api/chat', payload={
        'model': model,
        'messages': [
            {'role': 'system', 'content': 'Return only valid JSON with the exact shape {"ok":true}.'},
            {'role': 'user', 'content': 'Confirm that this model can answer Cinema Paradiso.'},
        ],
        'stream': False,
        'format': 'json',
        'options': {'temperature': 0},
    })
    content = str(raw.get('message', {}).get('content', '') or '')
    parsed = _ollama_json_content(content)
    if not isinstance(parsed, dict) or parsed.get('ok') is not True:
        raise ValueError('model did not return the required JSON')
    return {
        'success': True,
        'model': model,
        'elapsed_ms': round((time.monotonic() - started_at) * 1000),
    }


def _ollama_validation_error(error, model):
    if isinstance(error, (socket.timeout, TimeoutError)):
        return f'Ollama model {model} timed out while generating a test response.', 504
    if isinstance(error, urllib.error.HTTPError):
        return f'Ollama model {model} returned HTTP {error.code}', 502
    if isinstance(error, urllib.error.URLError):
        if isinstance(error.reason, (socket.timeout, TimeoutError)):
            return f'Ollama model {model} timed out while generating a test response.', 504
        return f'Cannot reach Ollama: {error.reason}', 502
    if isinstance(error, (_json.JSONDecodeError, ValueError, KeyError)):
        return f'Ollama model {model} did not return the required JSON response.', 502
    return f'Cannot reach Ollama: {error}', 502


@app.route('/api/ollama/config', methods=['GET'])
def get_ollama_config():
    return jsonify({
        'url': _ollama_url,
        'model': _ollama_model,
        'candidate_limit': _ollama_candidate_limit,
    })


@app.route('/api/ollama/config', methods=['POST'])
def set_ollama_config():
    global _ollama_url, _ollama_model, _ollama_candidate_limit
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'error': 'No data provided'}), 400
    candidate_limit = _ollama_candidate_limit
    if 'candidate_limit' in data:
        try:
            candidate_limit = int(data.get('candidate_limit'))
        except (TypeError, ValueError):
            return jsonify({'error': 'candidate_limit must be an integer from 1 to 50'}), 400
        if candidate_limit < OLLAMA_CANDIDATE_LIMIT_MIN or candidate_limit > OLLAMA_CANDIDATE_LIMIT_MAX:
            return jsonify({'error': 'candidate_limit must be an integer from 1 to 50'}), 400
    next_url = data.get('url', 'http://localhost:11434').strip().rstrip('/')
    next_model = data.get('model', '').strip()
    validation = None
    if next_model:
        if not next_url:
            return jsonify({'error': 'No Ollama URL configured — add it in Settings.'}), 400
        try:
            validation = _ollama_validate_model(next_url, next_model)
        except Exception as error:
            message, status = _ollama_validation_error(error, next_model)
            return jsonify({'error': message}), status
    _ollama_candidate_limit = candidate_limit
    _ollama_url = next_url
    _ollama_model = next_model
    _save_config(_all_config())
    return jsonify({'success': True, 'model_test': validation})


def _ollama_model_name(item):
    if not isinstance(item, dict):
        return ''
    return str(item.get('model') or item.get('name') or '').strip()


def _ollama_is_cloud_model(model):
    key = str(model or '').strip().casefold()
    return key.endswith(':cloud') or key.endswith('-cloud')


def _ollama_cloud_alias(model):
    model = str(model or '').strip()
    if not model or _ollama_is_cloud_model(model):
        return model
    if ':' in model:
        return f'{model}-cloud'
    return f'{model}:cloud'


def _ollama_merge_cloud_model(models, model, **metadata):
    model = str(model or '').strip()
    if not model:
        return
    key = model.casefold()
    entry = models.setdefault(key, {'model': model, 'description': '', 'required_plan': ''})
    for field in ('description', 'required_plan'):
        value = str(metadata.get(field) or '').strip()
        if value:
            entry[field] = value
    if metadata.get('registered'):
        entry['registered'] = True


def _ollama_cached_access_scan(url, cloud_models):
    key = str(url or '').strip().rstrip('/').casefold()
    model_keys = tuple(sorted(item['model'].casefold() for item in cloud_models))
    with _ollama_access_scan_cache_lock:
        cached = _ollama_access_scan_cache.get(key)
        if not cached or cached.get('model_keys') != model_keys:
            return None
        return cached.get('scan')


def _ollama_apply_access_scan(catalog, scan):
    if not scan:
        catalog['access_scan'] = None
        return catalog
    statuses = {
        str(item.get('model') or '').casefold(): str(item.get('status') or 'unknown')
        for item in scan.get('results', [])
    }
    for item in catalog.get('cloud_models', []):
        item['access_status'] = statuses.get(item['model'].casefold(), 'unknown')
    catalog['access_scan'] = {key: value for key, value in scan.items() if key != 'results'}
    return catalog


def _ollama_model_choices(url):
    cloud_models = {}
    local_models = []
    warnings = []
    local_reachable = False
    cloud_catalog_reachable = False

    try:
        tags = _ollama_api_json(url, '/api/tags', timeout=8)
        local_reachable = True
        seen_local = set()
        for item in tags.get('models', []):
            model = _ollama_model_name(item)
            key = model.casefold()
            if not model:
                continue
            if _ollama_is_cloud_model(model):
                _ollama_merge_cloud_model(cloud_models, model, registered=True)
                continue
            if key in seen_local:
                continue
            seen_local.add(key)
            details = item.get('details') if isinstance(item.get('details'), dict) else {}
            local_models.append({
                'model': model,
                'description': str(details.get('parameter_size') or '').strip(),
            })
    except Exception as error:
        warnings.append(f'Local model list unavailable: {error}')

    try:
        tags = _ollama_api_json(OLLAMA_CLOUD_CATALOG_URL, '/api/tags', timeout=8)
        cloud_catalog_reachable = True
        for item in tags.get('models', []):
            _ollama_merge_cloud_model(cloud_models, _ollama_cloud_alias(_ollama_model_name(item)))
    except Exception as error:
        warnings.append(f'Cloud model catalog unavailable: {error}')

    try:
        recommendations = _ollama_api_json(url, '/api/experimental/model-recommendations', timeout=8)
        for item in recommendations.get('recommendations', []):
            model = _ollama_model_name(item)
            if not _ollama_is_cloud_model(model):
                continue
            _ollama_merge_cloud_model(
                cloud_models,
                model,
                description=item.get('description'),
                required_plan=item.get('required_plan'),
            )
    except Exception as error:
        warnings.append(f'Cloud plan metadata unavailable: {error}')

    cloud_models = sorted(cloud_models.values(), key=lambda item: item['model'].casefold())
    local_models.sort(key=lambda item: item['model'].casefold())
    catalog = {
        'configured_model': _ollama_model,
        'cloud_models': cloud_models,
        'local_models': local_models,
        'warnings': warnings,
        'reachable': local_reachable or cloud_catalog_reachable,
    }
    return _ollama_apply_access_scan(catalog, _ollama_cached_access_scan(url, cloud_models))


def _ollama_http_error_detail(error):
    try:
        payload = _json.loads(error.read().decode())
        return str(payload.get('error') or '').strip()
    except Exception:
        return ''


def _ollama_probe_model_access(url, model):
    started_at = time.monotonic()
    try:
        _ollama_api_json(url, '/api/chat', payload={
            'model': model,
            'messages': [{'role': 'user', 'content': 'Reply OK.'}],
            'stream': False,
            'think': False,
            'options': {'temperature': 0, 'num_predict': 1},
        }, timeout=30)
        return {
            'model': model,
            'status': 'accessible',
            'http_status': 200,
            'elapsed_ms': round((time.monotonic() - started_at) * 1000),
        }
    except urllib.error.HTTPError as error:
        blocked = error.code == 403
        return {
            'model': model,
            'status': 'blocked' if blocked else 'unknown',
            'http_status': error.code,
            'elapsed_ms': round((time.monotonic() - started_at) * 1000),
            'error': _ollama_http_error_detail(error) or f'HTTP {error.code}',
        }
    except Exception as error:
        return {
            'model': model,
            'status': 'unknown',
            'http_status': None,
            'elapsed_ms': round((time.monotonic() - started_at) * 1000),
            'error': str(error),
        }


@app.route('/api/ollama/models')
def get_ollama_models():
    url = request.args.get('url', _ollama_url).strip().rstrip('/')
    if not url:
        return jsonify({'error': 'No Ollama URL configured — add it in Settings.'}), 400
    return jsonify(_ollama_model_choices(url))


@app.route('/api/ollama/models/scan', methods=['POST'])
def scan_ollama_models():
    data = request.get_json(silent=True) or {}
    url = str(data.get('url') or _ollama_url).strip().rstrip('/')
    if not url:
        return jsonify({'error': 'No Ollama URL configured — add it in Settings.'}), 400
    catalog = _ollama_model_choices(url)
    models = [item['model'] for item in catalog.get('cloud_models', [])]
    if not models:
        return jsonify({'error': 'Ollama cloud catalog returned no models to scan.'}), 502
    results_by_model = {}
    workers = min(OLLAMA_ACCESS_SCAN_WORKERS, len(models))
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as executor:
        future_models = {
            executor.submit(_ollama_probe_model_access, url, model): model
            for model in models
        }
        for future in concurrent.futures.as_completed(future_models):
            model = future_models[future]
            try:
                result = future.result()
            except Exception as error:
                result = {'model': model, 'status': 'unknown', 'http_status': None, 'error': str(error)}
            results_by_model[model.casefold()] = result
    results = [results_by_model[model.casefold()] for model in models]
    scan = {
        'scanned_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
        'catalog_count': len(results),
        'accessible_count': sum(item['status'] == 'accessible' for item in results),
        'blocked_count': sum(item['status'] == 'blocked' for item in results),
        'unknown_count': sum(item['status'] == 'unknown' for item in results),
        'results': results,
    }
    cache_key = url.casefold()
    with _ollama_access_scan_cache_lock:
        _ollama_access_scan_cache[cache_key] = {
            'model_keys': tuple(sorted(model.casefold() for model in models)),
            'scan': scan,
        }
    return jsonify(_ollama_apply_access_scan(catalog, scan))


@app.route('/api/ollama/test')
def ollama_test():
    url = request.args.get('url', _ollama_url).strip().rstrip('/')
    model = request.args.get('model', _ollama_model).strip()
    if not url:
        return jsonify({'error': 'No Ollama URL configured — add it in Settings.'}), 400
    if not model:
        return jsonify({'error': 'No Ollama model selected — choose one in Settings.'}), 400
    try:
        return jsonify(_ollama_validate_model(url, model))
    except Exception as error:
        message, status = _ollama_validation_error(error, model)
        return jsonify({'error': message}), status


def _ollama_enrich_with_tmdb(title, year):
    """Search TMDB for a single title and return enriched movie dict. Returns None on failure."""
    if not _tmdb_key:
        return None
    _ensure_tmdb_genres()
    try:
        params = urllib.parse.urlencode({
            'query': title, 'api_key': _tmdb_key,
            'language': 'en-US', 'page': 1, 'include_adult': 'false',
            **(({'year': year}) if year else {})
        })
        url = f"https://api.themoviedb.org/3/search/movie?{params}"
        req = urllib.request.Request(url, headers={'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = _json.loads(resp.read().decode())
        results = data.get('results', [])
        if not results:
            return None
        m = results[0]
        poster_path = m.get('poster_path', '')
        release = m.get('release_date', '') or ''
        yr = release[:4] if release else year
        genre_ids = m.get('genre_ids', [])
        genres = [_tmdb_genres[gid] for gid in genre_ids if gid in _tmdb_genres][:3]
        vote = m.get('vote_average', 0)
        lang = m.get('original_language', '')
        country_code = _LANG_COUNTRY.get(lang, '')
        return {
            'tmdb_id':      m.get('id'),
            'title':        m.get('title', title),
            'original_title': m.get('original_title', ''),
            'original_language': m.get('original_language', ''),
            'year':         yr,
            'poster_url':   f"https://image.tmdb.org/t/p/w342{poster_path}" if poster_path else '',
            'genres':       genres,
            'tmdb_rating':  f"{vote:.1f}" if isinstance(vote, (int, float)) and vote else '',
            'tmdb_vote_count': int(m.get('vote_count', 0) or 0),
            'plot':         m.get('overview', ''),
            'language':     _LANG_NAMES.get(lang, lang.upper() if lang else ''),
            'country':      country_code,
            'country_flag': _country_flag(country_code),
            'release_date': release,
        }
    except Exception:
        return None


def _ollama_candidate_key(title, year):
    clean_title = _norm_movie_title(str(title or '').strip())
    clean_year = str(year or '').strip()
    year_match = re.search(r'\b(19|20)\d{2}\b', clean_year)
    return clean_title, year_match.group(0) if year_match else clean_year


@app.route('/api/ollama/recommend', methods=['POST'])
def ollama_recommend():
    if not _ollama_url or not _ollama_model:
        return jsonify({'error': 'Ollama not configured — add URL and model in Settings.'}), 400
    data = request.get_json(silent=True)
    if not data:
        return jsonify({'error': 'No data provided'}), 400
    prompt = data.get('prompt', '').strip()
    if not prompt:
        return jsonify({'error': 'Prompt cannot be empty.'}), 400

    candidate_limit = _coerce_ollama_candidate_limit(_ollama_candidate_limit)
    system_msg = (
        'You are a movie recommendation expert. '
        'The user will describe a movie or what they want to watch by mood, memory, feeling, actors, or any detail. '
        'Return ONLY valid JSON with this exact shape: '
        '{"recommendations":[{"title":"...","year":"...","reason":"one sentence why this matches"}]}. '
        f'Return at most {candidate_limit} feature-length movie candidates. '
        'Exclude TV series, miniseries, episodes, books, games, and unreleased films. '
        'Use the official movie title and release year. '
        'No markdown, no explanation, no extra text — only the JSON object.'
    )

    payload = {
        'model': _ollama_model,
        'messages': [
            {'role': 'system', 'content': system_msg},
            {'role': 'user',   'content': prompt}
        ],
        'stream': False,
        'format': 'json'
    }

    try:
        raw = _ollama_api_json(
            _ollama_url,
            '/api/chat',
            payload=payload,
            timeout=60,
        )
        parsed = _ollama_json_content(raw['message']['content'])
        recs = parsed.get('recommendations', [])
    except _json.JSONDecodeError:
        return jsonify({'error': 'Ollama returned invalid JSON. Try a different prompt.'}), 502
    except urllib.error.HTTPError as e:
        return jsonify({'error': f'Ollama returned HTTP {e.code}'}), 502
    except Exception as e:
        return jsonify({'error': f'Cannot reach Ollama: {e}'}), 502

    results = []
    seen_candidates = set()
    for rec in recs:
        title  = rec.get('title', '').strip()
        year   = rec.get('year', '').strip()
        reason = rec.get('reason', '')
        if not title:
            continue
        candidate_key = _ollama_candidate_key(title, year)
        if candidate_key in seen_candidates:
            continue
        seen_candidates.add(candidate_key)
        enriched = _ollama_enrich_with_tmdb(title, year)
        if enriched:
            enriched['reason'] = reason
            results.append(enriched)
        elif _tmdb_key:
            continue
        else:
            results.append({'title': title, 'year': year, 'reason': reason,
                            'poster_url': '', 'genres': [], 'tmdb_rating': '',
                            'tmdb_vote_count': 0, 'plot': '', 'tmdb_id': None})
        if len(results) >= candidate_limit:
            break

    return jsonify({'results': results, 'model': _ollama_model})




from types import SimpleNamespace
from services.movie_acquisition import MovieAcquisition
_movie_acquisition = MovieAcquisition(SimpleNamespace(
    acquisition_profile=lambda profile_id=None: _acquisition_repository().profile(profile_id),
    FOLLOWED_RELEASE_RSS_TIMEOUT_SECONDS=FOLLOWED_RELEASE_RSS_TIMEOUT_SECONDS,
    FOLLOWED_RELEASE_WORKERS=FOLLOWED_RELEASE_WORKERS,
    _BAD_RELEASE_RE=_BAD_RELEASE_RE,
    _GOOD_RELEASE_SOURCES=_GOOD_RELEASE_SOURCES,
    _TV_RE=_TV_RE,
    _ai_control_source_search=lambda *args, **kwargs: _ai_control_source_search(*args, **kwargs),
    _backfill_followed_release_dates=lambda *args, **kwargs: _backfill_followed_release_dates(*args, **kwargs),
    _clear_failed_yts_source_identity_checks=lambda: _clear_failed_yts_source_identity_checks(),
    _best_download_variant=lambda *args, **kwargs: _best_download_variant(*args, **kwargs),
    _curated_movie_is_owned=lambda *args, **kwargs: _curated_movie_is_owned(*args, **kwargs),
    _curation_store=lambda *args, **kwargs: _curation_store(*args, **kwargs),
    _download_job_has_stable_identity=lambda *args, **kwargs: _download_job_has_stable_identity(*args, **kwargs),
    _download_variant_quality=lambda *args, **kwargs: _download_variant_quality(*args, **kwargs),
    _fetch_yts_rss_latest=lambda *args, **kwargs: _fetch_yts_rss_latest(*args, **kwargs),
    _find_owned_movies=lambda *args, **kwargs: _find_owned_movies(*args, **kwargs),
    _followed_release_available_patch=lambda *args, **kwargs: _followed_release_available_patch(*args, **kwargs),
    _followed_release_failure_patch=lambda *args, **kwargs: _followed_release_failure_patch(*args, **kwargs),
    _followed_release_has_mismatched_yts_identity=lambda *args, **kwargs: _followed_release_has_mismatched_yts_identity(*args, **kwargs),
    _followed_release_miss_patch=lambda *args, **kwargs: _followed_release_miss_patch(*args, **kwargs),
    _followed_release_priority=lambda *args, **kwargs: _followed_release_priority(*args, **kwargs),
    _followed_release_search_context=lambda *args, **kwargs: _followed_release_search_context(*args, **kwargs),
    _followed_rss_release=lambda *args, **kwargs: _followed_rss_release(*args, **kwargs),
    _followed_scan_update=lambda *args, **kwargs: _followed_scan_update(*args, **kwargs),
    _is_timeout_error=lambda *args, **kwargs: _is_timeout_error(*args, **kwargs),
    _is_yts_indexer_name=lambda *args, **kwargs: _is_yts_indexer_name(*args, **kwargs),
    _movie_imdb_id=lambda *args, **kwargs: _movie_imdb_id(*args, **kwargs),
    _movie_release_query_plan=lambda *args, **kwargs: _movie_release_query_plan(*args, **kwargs),
    _movie_with_source_title_aliases=lambda *args, **kwargs: _movie_with_source_title_aliases(*args, **kwargs),
    _normalize_curated_movie=_normalize_curated_movie,
    _normalize_download_quality=lambda *args, **kwargs: _normalize_download_quality(*args, **kwargs),
    _probe_followed_release=lambda *args, **kwargs: _probe_followed_release(*args, **kwargs),
    _prowlarr_result_key=lambda *args, **kwargs: _prowlarr_result_key(*args, **kwargs),
    _prowlarr_result_links=lambda *args, **kwargs: _prowlarr_result_links(*args, **kwargs),
    _prowlarr_result_matches_movie=lambda *args, **kwargs: _prowlarr_result_matches_movie(*args, **kwargs),
    _prowlarr_search=lambda *args, **kwargs: _prowlarr_search(*args, **kwargs),
    _remaining_timeout=lambda *args, **kwargs: _remaining_timeout(*args, **kwargs),
    _sort_followed_releases=lambda *args, **kwargs: _sort_followed_releases(*args, **kwargs),
    _sort_source_variants=lambda *args, **kwargs: _sort_source_variants(*args, **kwargs),
    _source_review_variants_by_quality=lambda *args, **kwargs: _source_review_variants_by_quality(*args, **kwargs),
    _yts_result_matches_movie_identity=lambda *args, **kwargs: _yts_result_matches_movie_identity(*args, **kwargs),
    format_size=lambda *args, **kwargs: format_size(*args, **kwargs),
    get_resolution=lambda *args, **kwargs: get_resolution(*args, **kwargs),
    get_resolution_rank_str=lambda *args, **kwargs: get_resolution_rank_str(*args, **kwargs),
    get_rip_source=lambda *args, **kwargs: get_rip_source(*args, **kwargs),
))
_prowlarr_search_movie = _movie_acquisition.search_movie
_torrent_variants_from_prowlarr_results = _movie_acquisition.variants
_check_followed_releases = _movie_acquisition.check_followed
_source_review_movie_row = _movie_acquisition.review
_source_review_variants_by_quality = _movie_acquisition.variants_by_quality
_best_download_variant = _movie_acquisition.best_variant
_sort_source_variants = _movie_acquisition.sort_variants
_proper_release_from_title = _movie_acquisition.proper_release

from services.acquisition_store import AcquisitionRepository
from services.acquisition_routes import register_acquisition_routes
_acquisition_cache = {}
_acquisition_lock = threading.RLock()


def _acquisition_repository():
    path = Path(_user_data_dir).resolve() / 'acquisition.sqlite'
    with _acquisition_lock:
        if path not in _acquisition_cache:
            _acquisition_cache[path] = AcquisitionRepository(path)
        return _acquisition_cache[path]


register_acquisition_routes(app, _acquisition_repository)

# Native TV stays lazy and off by default; movie/IPTV stores remain independent.
from services.tv_services import TVServices
from services.tv_routes import register_tv_routes
from services.tv_playback import TypedPlaybackHistory
_tv_services = TVServices(lambda: _user_data_dir, lambda: _tv_roots, lambda: _tmdb_key, _player_config,
                          lambda: _plex_url, lambda: _plex_token)
_movie_media_resolver = _player_manager.media_resolver


def _resolve_typed_player_media(path_key):
    if str(path_key).startswith('tv:'):
        if not _tv_enabled:
            from services.player_catalog import PlayerMediaError
            raise PlayerMediaError('Native TV is not enabled')
        return _tv_services()['playback'].resolve(path_key)
    return _movie_media_resolver(path_key)


_player_manager.media_resolver = _resolve_typed_player_media
_player_manager.playback_history = TypedPlaybackHistory(_playback_history, lambda: _tv_services()['history'])


def _player_queue_projection(media):
    if media.get('media_type') == 'tv':
        return _tv_services()['playback'].queue(media)
    collection_id = media.get('collection_id')
    if not collection_id:
        return {}
    from services.player_queue import collection_queue
    store = _metadata_store()
    members, identities, others = store.catalog.store.collection_lookup(collection_id)
    records = [_catalog_library_item(candidate, store, None)
               for candidate in [*members, *others] if candidate.get('path')]
    local = _library_collection_from_catalog(collection_id, records) or {}
    cached = _tmdb_collection_cache.get(str(collection_id), {}).get('data') or {}
    # Reuse the collection owner for complete membership; provider failure must not block playback.
    incomplete = False
    try:
        collection = (_curation_store().effective_collection(dict(cached)) if cached.get('parts')
                      else _effective_tmdb_collection(collection_id))
    except (ValueError, OSError, RuntimeError):
        collection, incomplete = local, True
    owned = [{**row, 'path_key': _norm(row['path'])}
             for row in [*identities, *records] if row.get('path') and os.path.isfile(row['path'])]
    result = collection_queue(collection, owned, current=media)
    if incomplete:
        result['autoplay_blocked_reason'] = 'Full collection membership is unavailable. Choose a local movie manually.'
        result['error'] = result['autoplay_blocked_reason']
    return result


from services.player_queue import PlayerQueue
_player_manager.queue_provider = PlayerQueue(_player_queue_projection)
from services.tv_acquisition import TVAcquisition
from services.tv_monitoring import TVMonitoring
_tv_monitor_stop = threading.Event()


def _tv_acquisition():
    services = _tv_services()
    with _acquisition_lock:
        if 'acquisition' not in services:
            services['acquisition'] = TVAcquisition(services['repository'], _acquisition_repository(), _prowlarr_client,
                _get_qbittorrent_manager, lambda: _tv_roots, trusted_indexers=_effective_tv_download_trusted_indexer_ids,
                search_indexers=lambda: None,
                submit_candidate=_submit_qbittorrent_candidate, metadata=services['metadata'], resolve_candidate=_resolve_tv_candidate)
        return services['acquisition']


def _tv_monitoring():
    services = _tv_services()
    with _acquisition_lock:
        if 'monitoring' not in services:
            services['monitoring'] = TVMonitoring(services['repository'], _acquisition_repository(), _tv_acquisition(),
                                                  active_media_path=_player_manager.active_media_path)
        return services['monitoring']


def _run_tv_monitor():
    while not _tv_monitor_stop.is_set():
        if _tv_enabled and _qbt_mode == 'embedded':
            try:
                _tv_monitoring().run_once(limit=5, submit=True)
            except Exception as error:
                print(f'[tv-monitor] {error}', flush=True)
        _tv_monitor_stop.wait(60)


def _run_tv_library_scan():
    last_discovery = 0
    while not _tv_monitor_stop.is_set():
        if _tv_enabled:
            try:
                owners = _tv_services()
                if time.monotonic() - last_discovery >= 3600:
                    owners['discovery'].run()
                    last_discovery = time.monotonic()
                if owners['repository'].path_assignments():
                    owners['ingestion'].scan_approved()
                owners['metadata'].hydrate_catalog(limit=1)
            except Exception as error:
                print(f'[tv-library-scan] {error}', flush=True)
        _tv_monitor_stop.wait(120)


def _tv_config(data=None):
    global _tv_enabled, _tv_roots
    if data is None:
        return {'enabled': _tv_enabled, 'roots': list(_tv_roots)}
    roots = data.get('roots', _tv_roots)
    if not isinstance(roots, list) or len(roots) > 16:
        raise ValueError('TV roots must be a list of at most 16 folders')
    normalized = []
    for value in roots:
        path = Path(str(value or '')).expanduser().resolve()
        if not path.is_dir():
            raise ValueError(f'TV root does not exist: {path}')
        if str(path) not in normalized:
            normalized.append(str(path))
    enabled = data.get('enabled', _tv_enabled)
    if not isinstance(enabled, bool):
        raise ValueError('TV enabled must be true or false')
    if enabled and not normalized:
        raise ValueError('At least one existing TV root is required before enabling TV')
    _tv_roots, _tv_enabled = normalized, enabled
    _save_config(_all_config())
    return {'enabled': _tv_enabled, 'roots': list(_tv_roots)}


register_tv_routes(app, _tv_services, lambda: _tv_enabled, _player_manager, _tv_acquisition, _tv_monitoring, _tv_config)

from services.continue_watching import ContinueWatchingFeed, local_movies, local_shows, register_continue_watching

_continue_watching_feed = ContinueWatchingFeed()


def _read_home_history(tab, limit):
    root = _user_data_dir
    readers = {
        'local_movie': lambda: local_movies(_playback_history.continue_watching(limit=None, reconcile_identity=False)),
    }
    if _tv_enabled:
        readers['local_tv'] = lambda: local_shows(_tv_services()['read'].continue_watching(limit=None))
    if _streaming_enabled:
        readers['web'] = lambda: _get_web_stream_history().home_items()
    return _continue_watching_feed.read(root, readers, lambda: IPTVProviderManager.home_history_sources(root),
                                       tab, limit, web_tv_enabled=_tv_enabled)


register_continue_watching(app, _read_home_history)


def _get_movie_awards_store(*, create=False):
    path = Path(_user_data_dir) / 'awards' / 'awards.sqlite'
    return MovieAwardsStore(path) if create or path.is_file() else None


_movie_ratings_instance = None
_movie_ratings_lock = threading.RLock()


def _fetch_library_tmdb_votes(tmdb_id, api_key):
    query = urllib.parse.urlencode({'api_key': api_key, 'language': 'en-US'})
    return _tmdb_fetch_provider_page(f'https://api.themoviedb.org/3/movie/{tmdb_id}?{query}', use_cache=False)


def _publish_library_tmdb_votes(repository, tmdb_ids):
    generation = repository.generation('media')
    _catalog_event_broker.publish(generation, reason='tmdb-ratings', changed_count=len(tmdb_ids))


_library_tmdb_ratings = LibraryTmdbRatings(
    config=lambda: ('' if _TEST_MODE else _tmdb_key, Path(_user_data_dir).resolve()),
    fetch=_fetch_library_tmdb_votes,
    publish=_publish_library_tmdb_votes,
)


def _ratings_owned_movies(identities):
    # Reuse only an initialized canonical owner. An optional read cannot migrate it.
    with _catalog_repository_lock:
        repository = _catalog_repository_cache.get(str(Path(_user_data_dir).resolve()))
    if repository is None:
        return {}
    keys = []
    for identity in identities:
        keys.extend(_ownership_keys(identity))
    candidates = repository.store.owned_identity_candidates(keys)
    result = {}
    for identity in identities:
        for candidate in candidates:
            if not all(str(candidate.get(field) or '') == identity[field]
                       for field in ('tmdb_id', 'imdb_id', 'plex_guid') if identity.get(field)):
                continue
            path = candidate['path_key']
            plex = _plex_cache.get(path) or repository.get_record('app_metadata/plex_metadata.json', path, {})
            result[identity['key']] = {'rating_key': plex.get('rating_key', ''),
                'path': candidate.get('path', ''),
                'identity': movie_identity({field: candidate.get(field) for field in ('tmdb_id', 'imdb_id', 'plex_guid')})}
            break
    return result


def _get_movie_ratings_service():
    global _movie_ratings_instance
    with _movie_ratings_lock:
        if _movie_ratings_instance is None:
            _movie_ratings_instance = MovieRatingsService(
                MovieRatingsStore(Path(_user_data_dir) / 'ratings' / 'movie-ratings.sqlite'),
                config=lambda: {'url': _plex_url, 'token': _plex_token}, ownership=_ratings_owned_movies)
        return _movie_ratings_instance


def _stop_movie_ratings():
    global _movie_ratings_instance
    with _movie_ratings_lock:
        owner, _movie_ratings_instance = _movie_ratings_instance, None
    if owner is not None:
        owner.stop()


register_movie_ratings_routes(app, _get_movie_ratings_service)


def _project_awards_movie(facts):
    # Awards GETs may reuse an already initialized cache, but do not initialize
    # or migrate the catalog merely to show an uncached winning film.
    with _catalog_repository_lock:
        cached_owner = _catalog_repository_cache.get(str(Path(_user_data_dir).resolve()))
    cached = (_movie_card_projection({'tmdb_id': str(facts['id'])}, store=_metadata_store())
              if cached_owner is not None else {})
    return cached or _normalize_tmdb_movie_summary(facts)


register_movie_awards_routes(app, _get_movie_awards_store, _project_awards_movie,
    lambda: _movie_awards_refresh_instance.diagnostic if _movie_awards_refresh_instance else '')

_movie_awards_refresh_instance = None
_movie_awards_refresh_lock = threading.RLock()


def _stop_movie_awards_refresh():
    global _movie_awards_refresh_instance
    with _movie_awards_refresh_lock:
        owner = _movie_awards_refresh_instance
        _movie_awards_refresh_instance = None
    if owner is not None:
        owner.stop()


def _start_movie_awards_refresh():
    global _movie_awards_refresh_instance
    if _TEST_MODE:
        return
    with _movie_awards_refresh_lock:
        if _movie_awards_refresh_instance is not None:
            return
        store = _get_movie_awards_store(create=True)
        transport = BoundedSourceTransport()
        stop_event = threading.Event()
        # This closure is evaluated only by the separately owned worker.
        sources = RuntimeAwardsSources(transport, get_key=lambda: _tmdb_key,
            cancelled=stop_event.is_set)
        owner = MovieAwardsRefresh(store, sources.fetch, sources.resolve,
            seed_loader=bundled_seed_loader(Path(_BASE_DIR) / 'static' / 'movie-awards'))
        owner.stop_event = stop_event
        transport.cancelled = owner.stop_event.is_set
        _movie_awards_refresh_instance = owner
        owner.start()


def _start_background_services():
    """Start normal runtime owners; global artwork backfill stays explicit-only."""
    _library_ingestion_coordinator().recover_pending()
    _start_library_reconcile()
    _start_movie_awards_refresh()
    if (Path(_user_data_dir) / 'iptv' / 'providers.json').is_file():
        threading.Thread(target=_reconcile_iptv_handoffs, name='cp-iptv-matching-recovery', daemon=True).start()
    _library_observer().start()
    threading.Thread(
        target=LibraryStartupCatchup(
            get_movies_dirs,
            _library_ingestion_coordinator(),
            _catalog_repository(),
        ).run_once,
        name='cinema-library-offline-catchup',
        daemon=True,
    ).start()
    threading.Thread(
        target=_qbittorrent_import_monitor.run_forever,
        args=(lambda: _qbt_mode == 'embedded',),
        daemon=True,
    ).start()
    threading.Thread(target=_run_tv_library_scan, name='cp-tv-library-scan', daemon=True).start()
    if _tv_enabled:
        threading.Thread(target=_run_tv_monitor, name='cp-tv-monitor', daemon=True).start()
    _startup_metrics['background_queue_started'] = True


def _save_ai_provider_config(payload):
    global _ai_provider_config
    updates = {key: copy.deepcopy(payload[key]) for key in ('ai_provider', 'chatgpt', 'ai_config_generation') if key in payload}
    # Preserve unknown/unrelated disk keys and every current legacy setting.
    _save_config({**_load_config(), **_all_config(), **updates})
    _ai_provider_config = updates


def _reconcile_iptv_handoffs(*, account_id=None):
    if (Path(_user_data_dir) / 'iptv' / 'providers.json').is_file():
        manager = _get_iptv_provider_manager()
        if manager.handoffs:
            manager.handoffs.recover(manager, account_id=account_id)


def _stop_iptv_handoffs_for_account(account_id):
    if (Path(_user_data_dir) / 'iptv' / 'providers.json').is_file():
        manager = _get_iptv_provider_manager()
        if manager.handoffs:
            manager.handoffs.signed_out(manager, account_id)


_chatgpt_auth_owner = None
_chatgpt_auth_root = None


def _stop_ai_for_data_root_change():
    """Stop old-root work before globals move. Never copy host identity or tokens."""
    global _chatgpt_auth_owner, _chatgpt_auth_root, _ai_job_service_owner, _ai_job_service_root
    global _ai_job_store_owner, _ai_job_store_root
    if _ai_job_service_owner is not None:
        _ai_job_service_owner.close()
    if _chatgpt_auth_owner is not None:
        _chatgpt_auth_owner.close()
    _chatgpt_auth_owner = _chatgpt_auth_root = None
    _ai_job_service_owner = _ai_job_service_root = None
    _ai_job_store_owner = _ai_job_store_root = None
    if 'chatgpt' in _ai_provider_config:
        _ai_provider_config['chatgpt'] = {**_ai_provider_config['chatgpt'], 'active_account_id': None, 'model': ''}
        _ai_provider_config['ai_config_generation'] = _ai_provider_config.get('ai_config_generation', 0) + 1


def _get_chatgpt_auth():
    global _chatgpt_auth_owner, _chatgpt_auth_root
    root = Path(_user_data_dir).resolve() / 'ai' / 'chatgpt'
    if _chatgpt_auth_owner is None or root != _chatgpt_auth_root:
        # Keep crypto/JWT imports and all credential I/O out of Ollama-only startup.
        from services.chatgpt_auth import ChatGPTAuth
        from services.chatgpt_credentials import CredentialStore
        _chatgpt_auth_owner = ChatGPTAuth(CredentialStore(root), on_disconnect=_on_chatgpt_disconnect,
                                          on_reconnect=_on_chatgpt_reconnect)
        _chatgpt_auth_root = root
    return _chatgpt_auth_owner


def _load_chatgpt_skill(feature):
    from services.chatgpt_skills import load
    return load(feature)


def _ai_feature_dependency(feature, domain_id):
    if feature == 'F7':
        if not _streaming_enabled:
            return 'movie_streaming_disabled'
        if not _tmdb_key:
            return 'tmdb_required'
    if feature == 'F6' and not (_tmdb_key and _youtube_service.api_key):
        return 'youtube_and_tmdb_required'
    if feature == 'F1' and not _tmdb_key:
        return 'integration_missing'
    if feature == 'F2' and not _ai_control_config.get('enabled', True):
        return 'feature_disabled'
    if feature == 'F3' and not (_tmdb_key or (_plex_url and _plex_token)):
        return 'integration_missing'
    if feature in ('F4', 'F5'):
        if not domain_id:
            return 'provider_required'
        if feature == 'F5':
            from services.iptv_metadata_settings import IPTVMetadataSettings
            if not IPTVMetadataSettings(_user_data_dir).public().get('tmdb_configured'):
                return 'integration_missing'
    return None


def _ai_legacy_readiness(feature, domain_id):
    if feature in ('F6', 'F7'):
        return {'ready': False, 'reason': 'select_chatgpt_in_settings'}
    ready = bool(_ollama_url and _ollama_model)
    if feature == 'F2':
        ready = bool(_ai_control_config.get('enabled', True))  # Existing heuristic interpreter remains usable.
    elif feature == 'F3':
        ready = ready and bool(_tmdb_key or (_plex_url and _plex_token))
    elif feature in ('F4', 'F5'):
        from services.iptv_metadata_settings import IPTVMetadataSettings
        settings = IPTVMetadataSettings(_user_data_dir).public()
        ready = bool(settings.get('ollama_enabled') and settings.get('ollama_model'))
        if feature == 'F5':
            ready = ready and bool(settings.get('tmdb_configured'))
    return {'ready': ready, 'reason': None if ready else 'integration_missing'}


from services.ai_provider import AIProviderService
from services.ai_routes import register_ai_routes
_ai_job_store_owner = None
_ai_job_store_root = None
_ai_job_service_owner = None
_ai_job_service_root = None
_ai_job_owner_lock = threading.RLock()


def _get_ai_job_store():
    global _ai_job_store_owner, _ai_job_store_root
    with _ai_job_owner_lock:
        root = Path(_user_data_dir).resolve()
        if _ai_job_store_owner is None or root != _ai_job_store_root:
            from services.ai_jobs import AIJobStore
            _ai_job_store_owner, _ai_job_store_root = AIJobStore(root), root
        return _ai_job_store_owner


def _on_chatgpt_disconnect(account_id, reason):
    try:
        if reason == 'signed_out':
            _stop_iptv_handoffs_for_account(account_id)
    finally:
        _get_ai_job_store().disconnect(account_id, reason)


def _on_chatgpt_reconnect(account_id):
    _reconcile_iptv_handoffs(account_id=account_id)


def _get_chatgpt_transport(job_id=None):
    from services.chatgpt_transport import ChatGPTTransport
    store = _get_ai_job_store()
    def reserve():
        _ai_provider_service.check_evidence_scopes(store.inference_evidence_scopes(job_id))
        store.reserve_inference(job_id)
    return ChatGPTTransport(_get_chatgpt_auth().access_token,
        before_request=reserve if job_id else (lambda: None),
        on_phase=store.progress_reporter(job_id),
        inference_slot=lambda cancel: store.inference_slot(job_id or 'connection', cancel))


def _ai_tmdb_provider_get(endpoint, params):
    from services.ai_catalog import AICatalogError
    if not _tmdb_key:
        raise AICatalogError('integration_missing')
    if endpoint not in ('/search/company', '/search/person', '/search/movie', '/discover/movie',
                        '/trending/movie/week', '/trending/movie/day', '/movie/now_playing',
                        '/movie/popular', '/movie/upcoming', '/movie/top_rated') and not re.fullmatch(r'/movie/[1-9][0-9]*', endpoint):
        raise AICatalogError('unsupported_catalogue_endpoint')
    query = urllib.parse.urlencode({**params, 'api_key': _tmdb_key, 'language': 'en-US',
                                   'include_adult': _tmdb_include_adult_value()})
    return _tmdb_fetch_provider_page('https://api.themoviedb.org/3' + endpoint + '?' + query)


def _ai_movie_details(identity, *, release_history=False):
    append = 'keywords,release_dates' if release_history else 'keywords'
    return _ai_tmdb_provider_get('/movie/' + str(identity), {'append_to_response': append})


def _get_ai_catalogue():
    from services.ai_catalog import AICatalog
    return AICatalog(_ai_tmdb_provider_get, details=_ai_movie_details, person_seed=_tmdb_person_seed_movies,
        filter_local=_tmdb_filter_local_movies, local_ready=lambda: any(True for _ in _iter_movie_roots()),
        project=_normalize_tmdb_movie_summary, resolve_title=_ai_resolve_movie_title)


def _ai_resolve_recommendation(candidate):
    result = _ai_resolve_movie_title(candidate)
    return {key: result[key] for key in ('raw', 'card')} if result['status'] == 'matched' else None


def _ai_resolve_movie_title(candidate):
    """Shared identity adapter for supplied titles and recommendation candidates."""
    from services.ai_catalog import AICatalogError
    queries = [{'title': candidate['title'], 'year': candidate.get('year', ''), 'source': 'ai_recommendation'}]
    try:
        decision = evaluate_identity(queries, _identity_tmdb_candidates(queries, exact_first=True,
            details=lambda identity: _ai_movie_details(identity, release_history=True)))
        selected = decision.get('candidate') or {}
        if decision.get('outcome') != 'accepted' or not selected.get('tmdb_id'):
            return {'status': 'not_found' if decision.get('outcome') == 'unmatched' else 'ambiguous'}
        raw = selected.get('_resolved_details') or _ai_movie_details(selected['tmdb_id'])
        if not raw or str(raw.get('id')) != str(selected['tmdb_id']):
            raise AICatalogError('metadata_unavailable')
        return {'status': 'matched', 'raw': raw, 'card': _normalize_tmdb_movie_summary(raw)}
    except AICatalogError:
        raise
    except Exception:
        raise AICatalogError('metadata_unavailable') from None


def _ai_scope_context():
    _ensure_tmdb_genres()
    if not _tmdb_genres:
        from services.ai_catalog import AICatalogError
        raise AICatalogError('metadata_unavailable')
    options = _load_tmdb_filter_options()
    return {'genre': [{'id': str(identity), 'label': label} for identity, label in _tmdb_genres.items()],
            'language': [{'id': item['value'], 'label': item['label']} for item in options.get('languages', [])],
            'country': [{'id': item['value'], 'label': item['label']} for item in options.get('countries', [])]}


def _ai_validate_query_identities(query, context):
    from services.ai_catalog import AICatalogError
    for group in query['groups']:
        kind = group['type']
        if kind not in ('genre', 'language', 'country', 'person', 'company'):
            continue
        known = context.get(kind, [])
        for value in group['values']:
            matches = [row for row in known if str(row.get('id')) == value['id']
                and str(row.get('label') or '').casefold() == value['label'].casefold()
                and (kind != 'person' or row.get('role') == value['role'])
                and (kind != 'company' or row.get('country', '') == value.get('country', ''))]
            if not matches:
                raise AICatalogError('controlled_identity_required')


def _ai_check_permission(selection):
    from services.ai_provider import AIProviderError
    accounts = _get_chatgpt_auth().credentials.profiles()
    profile = next((row for row in accounts if row['account_id'] == selection.account_id), None)
    if not profile or not profile.get('connected'):
        raise AIProviderError('account_disconnected', 409)
    if not profile.get('plan_enabled'):
        raise AIProviderError('consent_required', 409)
    if selection.feature == 'F7':
        reason = _ai_feature_dependency(selection.feature, selection.domain_id)
        if reason:
            raise AIProviderError(reason, 409)
    configured = _ai_provider_config.get('chatgpt') or {}
    if ((selection.feature == 'F3' and not configured.get('allow_movie_identity_hints'))
            or (selection.feature in ('F4', 'F5') and not configured.get('allow_iptv_titles'))):
        raise AIProviderError('consent_required', 409)


def _ai_check_iptv_bulk_binding(selection):
    from services.ai_provider import AIProviderError

    _ai_check_permission(selection)
    if _ai_provider_service.snapshot('F5', domain_id=selection.domain_id) != selection:
        raise AIProviderError('bulk_configuration_changed', 409)


def _ai_domain_dispatch(endpoint, *, method='GET', values=None, query=None, body=None, binding=None):
    """Call a statically selected existing CP endpoint without localhost networking."""
    from services.chatgpt_tools import ToolError
    if endpoint not in app.view_functions:
        raise ToolError('domain_owner_unavailable')
    url = app.url_map.bind('localhost').build(endpoint, values or {}, method=method)
    with app.test_request_context(url, base_url='http://127.0.0.1:' + str(os.environ.get('CP_PORT') or '5000'),
                                  method=method, query_string=query or {}, json=body,
                                  environ_base={'REMOTE_ADDR': '127.0.0.1', 'cp.ai_binding': binding}):
        response = app.make_response(app.full_dispatch_request())
        payload = response.get_json(silent=True)
        if response.status_code >= 400 or not isinstance(payload, (dict, list)):
            raise ToolError('domain_owner_rejected_request')
        return payload


def _ai_execute_movie(plan_id, **options):
    stored = _ai_control_plan_store.get(plan_id)
    return ai_control.execute_plan(plan_id, plan_store=_ai_control_plan_store,
        library_roots=get_movies_dirs(), delete_file=_ai_control_delete_file, create_list=_ai_control_create_list,
        prepare_download=_ai_control_download_preparer() if (stored or {}).get('action') == 'download' else None,
        submit_download=_ai_control_submit_download, **options)


def _get_ai_domain_tools():
    service = _get_ai_job_service()
    return service.domain_tools


def _ai_tool_availability(definition, context):
    if definition.get('namespace') == 'cp_metadata' and not (_ai_provider_config.get('chatgpt') or {}).get('allow_movie_identity_hints'):
        return 'consent_required'
    if definition['domain'] == 'tv' and not _tv_enabled:
        return 'feature_disabled'
    if definition['domain'] == 'iptv' and not (_ai_provider_config.get('chatgpt') or {}).get('allow_iptv_titles'):
        return 'consent_required'
    if definition['name'] in ('search_movies', 'lookup_movie_titles', 'suggest_movies', 'resolve_people', 'resolve_companies', 'movie_details') and not _tmdb_key:
        return 'integration_missing'
    return None


def _ai_resolve_media_reference(reference, action, restart=False):
    from services.chatgpt_tools import ToolError
    domain = reference['domain']
    if domain == 'movie':
        candidate = _catalog_repository().owned_movie(movie_key=reference['key'])
        if not candidate:
            raise ToolError('owned_movie_reference_required')
        media = _movie_media_resolver(candidate['path_key'])
        return {'item': dict(media, domain='movie'), 'owner': {
            'endpoint': 'play_library_file' if action == 'play' else 'clear_player_progress',
            'body': {'path_key': media['path_key'], **({'restart': restart} if action == 'play' else {})}}}
    if domain == 'tv':
        if not _tv_enabled:
            raise ToolError('tv_disabled')
        owners = _tv_services()
        series = owners['repository'].series(reference['series_id'])
        episode_id = reference['episode_id']
        if episode_id is None:
            if action == 'play':
                raise ToolError('choose_an_episode_from_tv_coverage')
            return {'item': dict(series, series_id=reference['series_id'], domain='tv'),
                'owner': {'endpoint': 'tv_hide_series_progress', 'values': {'series_id': reference['series_id']}, 'body': {}}}
        episode = owners['repository'].episode(episode_id)
        if episode['series_id'] != reference['series_id']:
            raise ToolError('episode_series_mismatch')
        if action == 'play':
            from services.tv_playback import parse_tv_key
            key = owners['playback'].target(episode_id)
            media = owners['playback'].resolve(key)
            _, file_id = parse_tv_key(key)
            return {'item': dict(media, series_id=reference['series_id'], domain='tv'),
                'owner': {'endpoint': 'tv_play', 'values': {'episode_id': episode_id},
                          'body': {'file_id': file_id, 'restart': restart}}}
        return {'item': dict(episode, series_id=reference['series_id'], domain='tv'), 'owner': {
            'endpoint': 'tv_hide_progress', 'values': {'episode_id': episode_id}, 'body': {}}}
    if domain == 'iptv':
        if action != 'play' or reference['kind'] == 'series':
            raise ToolError('choose_this_action_in_iptv_review')
        manager = _get_iptv_provider_manager()
        raw = manager.service(reference['provider_id'])
        identity, kind = reference['item_id'], reference['kind']
        if kind == 'movie':
            movie_owner = manager.movie_service(reference['provider_id'])
            movie = movie_owner.movie(identity)
            sources = [row for row in movie_owner.sources(identity) if row.get('available')]
            if len(sources) != 1:
                raise ToolError('choose_one_available_iptv_source_in_review')
            identity = str(sources[0]['item_id'])
        item = raw.store.get_item(kind, identity, provider_key=raw.provider_key())
        if not item:
            raise ToolError('iptv_item_not_found')
        return {'item': {**item, 'iptv_ref': reference, 'domain': 'iptv'}, 'owner': {
            'endpoint': 'iptv_playback_start', 'values': {'provider_id': reference['provider_id']},
            'body': {'kind': kind, 'item_id': identity, 'title': item.get('name') or item.get('title') or '',
                     'extension': item.get('container_extension') or ''}}}
    raise ToolError('unsupported_media_domain')


def _ai_read_tools():
    from services.chatgpt_tools import ToolResult, ToolError
    def view(kind, payload):
        return ToolResult(payload, {'kind': kind, 'data': payload})
    def maintenance(arguments, context):
        section = {'duplicates': 'storage', 'storage': 'storage', 'identity': 'identity', 'upgrade': 'upgrades'}[arguments['kind']]
        payload = _ai_domain_dispatch('maintenance_audit', query={'section': section, 'page': arguments['page'],
                                                               'page_size': 20, 'q': arguments['query']})
        def reference_files(value):
            if isinstance(value, dict):
                if value.get('path'):
                    identity = hashlib.sha256(_norm(value['path']).encode()).hexdigest()
                    value['file_id'] = identity
                    context.private.setdefault('file_refs', {})[identity] = value['path']
                for child in list(value.values()):
                    reference_files(child)
            elif isinstance(value, list):
                for child in value:
                    reference_files(child)
        reference_files(payload)
        return view('maintenance', payload)
    def downloads(arguments, context):
        payload = _ai_domain_dispatch('qbittorrent_jobs')
        rows = payload['jobs']
        selected = set(arguments['ids'])
        if selected:
            rows = [row for row in rows if str(row.get('id') or row.get('hash') or '') in selected]
        return {'items': [{key: row.get(key) for key in ('id', 'hash', 'title', 'name', 'state', 'status', 'progress')}
                          for row in rows[:100 if selected else 20]], 'total': len(rows)}
    def metadata(arguments, context):
        state = _metadata_store().get_smart_match_state() or {}
        if state.get('id') == arguments['id']:
            return view('movie-match', _public_smart_match_state(state))
        return view('metadata-review', _ai_domain_dispatch('identity_audit_status', values={'job_id': arguments['id']}))
    def integration(arguments, context):
        kind = arguments['kind']
        configured = {'tmdb': bool(_tmdb_key), 'plex': bool(_plex_url and _plex_token),
            'prowlarr': bool(_prowlarr_url and _prowlarr_key), 'ollama': bool(_ollama_url and _ollama_model),
            'tv': bool(_tv_enabled), 'player': True, 'subtitles': True}
        if kind == 'iptv':
            configured[kind] = bool(_get_iptv_provider_manager().list_providers().get('providers'))
        return {'kind': kind, 'configured': configured[kind], 'network_reachability': 'not_tested'}
    def providers(arguments, context):
        listing = _get_iptv_provider_manager().list_providers()
        return {'providers': [{'provider_id': row['provider_id'], 'name': row['name']} for row in listing['providers']],
                'selected_provider_id': listing['last_selected_provider_id']}
    def action_status(arguments, context):
        action = _get_ai_job_store().action(arguments['id'], context.selection.account_id)
        if action['session_id'] != context.session_id:
            raise ToolError('action_session_mismatch')
        return {'action_id': action['action_id'], 'kind': action['kind'], 'state': action['state'],
                'outcome': action['outcome'], 'depends_on': action['depends_on']}
    return {'maintenance_status': maintenance, 'download_status': downloads, 'metadata_job_status': metadata,
        'redacted_integration_status': integration,
        'list_iptv_providers': providers, 'action_status': action_status,
        'copy_job_status': lambda args, context: view('copy-job', _ai_domain_dispatch('library_export_job_detail', values={'job_id': args['id']})),
        'movie_relationships': lambda args, context: view('movie-relationships', _ai_domain_dispatch('tmdb_related',
            query={'tmdb_id': args['id'], 'summary': '1', 'page_size': 20}))}


def _ai_metadata_snapshot(job_id=None):
    from services.chatgpt_tools import ToolError
    state = _metadata_store().get_smart_match_state() or {}
    if not state.get('id') or job_id is not None and state['id'] != job_id:
        raise ToolError('metadata_job_not_found')
    return _public_smart_match_state(state)


def _ai_prepare_metadata_preview(arguments, context, request_key):
    from services.chatgpt_tools import ToolError
    known = context.private.get('file_refs', {})
    if not arguments['file_ids'] or any(identity not in known for identity in arguments['file_ids']):
        raise ToolError('choose_files_from_the_current_maintenance_results')
    paths = [known[identity] for identity in arguments['file_ids']]
    binding = None
    if arguments['method'] == 'ai':
        selection = _ai_provider_service.for_feature(context.selection, 'F3')
        binding = {'selection': selection.public(), 'parent_job_id': context.job_id, 'session_id': context.session_id}
    state = _ai_domain_dispatch('smart_match_start', method='POST', binding=binding,
        body={'paths': paths, 'provider': arguments['database'], 'method': arguments['method'],
              'background': False, 'request_key': request_key})
    if arguments['method'] == 'classic':
        coordinator = _get_smart_match_coordinator()
        while state['status'] == 'running':
            if context.private['cancel'].is_set():
                coordinator.cancel()
                raise ToolError('cancelled')
            state = coordinator.run_batch()
    return state


def _ai_cancel_native_operation(operation):
    if operation['feature'] == 'F3':
        coordinator = _get_smart_match_coordinator()
        if coordinator.status().get('ai_binding', {}).get('ai_job_id') == operation['id']:
            coordinator.cancel()
    elif operation['feature'] == 'F5' and operation['cursor'].get('iptv_native_job_id'):
        _get_iptv_provider_manager().movie_service(operation['selection']['domain_id']).cancel_match_job(operation['cursor']['iptv_native_job_id'])
    elif operation['feature'] == 'F2':
        store = _get_ai_job_store()
        identities = {row['job_id'] for row in operation['cursor'].get('nested', {}).values()}
        identities.update(row['id'] for row in store.origin_jobs(operation['id']))
        for identity in identities:
            child = store.snapshot(identity)
            if child['state'] in ('queued', 'running', 'paused_budget', 'partial', 'interrupted'):
                child = store.cancel(child['id'], child['revision'], run_number=child['cursor'].get('run_number', 0))
                _ai_cancel_native_operation(child)


def _get_ai_job_service():
    with _ai_job_owner_lock:
        return _ai_job_service_for_root(Path(_user_data_dir).resolve())


def _ai_job_service_for_root(root):
    global _ai_job_service_owner, _ai_job_service_root
    if _ai_job_service_owner is None or root != _ai_job_service_root:
        from services.ai_jobs import AIJobService
        from services.chatgpt_recommendations import Recommender
        from services.chatgpt_agent import ChatGPTAgent
        from services.chatgpt_domain_tools import DomainTools
        from services.chatgpt_matching import NativeMatchJob
        from services.chatgpt_iptv import IPTVJob
        from services.chatgpt_youtube import YouTubeSearchJob
        from services.movie_stream_search import MovieStreamSearchJob
        from services.movie_stream_sources import verify_candidates
        from services.public_stream_page import fetch_public_page
        store = _get_ai_job_store()
        recommender = Recommender(store, lambda selection, job_id: _get_chatgpt_transport(job_id),
            _ai_resolve_recommendation, catalogue=_get_ai_catalogue(), scope_context=_ai_scope_context,
            validate_identities=_ai_validate_query_identities, check_permission=_ai_check_permission)
        domain_tools = DomainTools(store, _get_ai_catalogue(), _ai_control_plan_store, _ai_domain_dispatch,
            validate_identities=_ai_validate_query_identities, owned_movies=_find_owned_movies,
            library_roots=get_movies_dirs, download_ready=lambda: bool(_effective_ai_control_config().get('trusted_indexers')),
            execute_movie=_ai_execute_movie, availability=_ai_tool_availability, recommender=recommender,
            media_resolver=_ai_resolve_media_reference, feature_selection=_ai_provider_service.for_feature,
            read_extra=_ai_read_tools(),
            run_feature=lambda feature, identity: _get_ai_job_service().handlers[feature](identity),
            schedule_feature=lambda identity: _get_ai_job_service().start(identity),
            iptv_factory=lambda identity: _get_iptv_provider_manager().movie_service(identity),
            metadata_preview=_ai_prepare_metadata_preview, metadata_snapshot=_ai_metadata_snapshot,
            catalogue_generation=lambda: {name: _catalog_repository().generation(name) for name in ('media', 'curation')},
            default_count=lambda: _ai_provider_service.public_config()['chatgpt']['recommendation_count'])
        agent = ChatGPTAgent(store, lambda selection, job_id: _get_chatgpt_transport(job_id), domain_tools.registry,
                             check_permission=_ai_check_permission, scope_context=lambda: _ai_scope_context() if _tmdb_key else {})
        matcher = NativeMatchJob(store, _get_smart_match_coordinator, check_permission=_ai_check_permission)
        iptv = IPTVJob(store, lambda identity: _get_iptv_provider_manager().movie_service(identity),
            lambda selection, job_id: _get_chatgpt_transport(job_id), check_permission=_ai_check_permission,
            prepare_review=domain_tools.prepare_iptv_job_review, check_bulk_binding=_ai_check_iptv_bulk_binding,
            dispatch_apply=lambda *args: _ai_job_service_owner.start_bulk_apply(*args))
        youtube = YouTubeSearchJob(store, lambda selection, job_id: _get_chatgpt_transport(job_id),
                                   _youtube_movie_search, check_permission=_ai_check_permission)
        stream_search = MovieStreamSearchJob(store, lambda selection, job_id: _get_chatgpt_transport(job_id),
            lambda identity: _ai_tmdb_provider_get('/movie/' + identity, {'append_to_response': 'credits,alternative_titles'}),
            check_permission=_ai_check_permission, verify=verify_candidates, fetch=fetch_public_page)
        _ai_job_service_owner = AIJobService(store, {'F1': recommender.run, 'F2': agent.run, 'F3': matcher.run,
                                                 'F4': iptv.run, 'F5': iptv.run, 'F6': youtube.run,
                                                 'F7': stream_search.run},
            cancel_handlers={feature: _ai_cancel_native_operation for feature in ('F2', 'F3', 'F5')},
            reconcile_bulk_cancel=iptv.reconcile_cancelled_bulk)
        _ai_job_service_owner.domain_tools = domain_tools
        _ai_job_service_root = root
    return _ai_job_service_owner


def _close_ai_jobs():
    if _ai_job_service_owner is not None:
        _ai_job_service_owner.close()


from services.youtube_movies import YouTubeMovieSearch
from services.youtube_movie_routes import register_youtube_movie_routes, register_youtube_review_routes

_youtube_movie_search = YouTubeMovieSearch(_youtube_service, lambda identity: _ai_tmdb_provider_get(
    '/movie/' + identity, {'append_to_response': 'alternative_titles,translations'}))

_ai_provider_service = AIProviderService(
    lambda: {**_cfg, **_ai_provider_config}, _save_ai_provider_config,
    accounts=lambda: _get_chatgpt_auth().credentials.profiles(),
    skill_loader=_load_chatgpt_skill, dependencies=_ai_feature_dependency, legacy_readiness=_ai_legacy_readiness,
)
register_ai_routes(app, _ai_provider_service, auth_factory=_get_chatgpt_auth,
                   transport_factory=_get_chatgpt_transport, jobs_factory=_get_ai_job_service,
                   control_factory=_get_ai_domain_tools, check_permission=_ai_check_permission,
                   iptv_factory=lambda identity: _get_iptv_provider_manager().movie_service(identity))
register_youtube_review_routes(app, _youtube_service)
register_youtube_movie_routes(app, lambda: _youtube_movie_search, _ai_provider_service,
                              _get_ai_job_service, _ai_check_permission)


if __name__ == '__main__':
    if not _TEST_MODE:
        _start_background_services()
    _startup_metrics['api_ready_ms'] = round((time.perf_counter() - _process_started_at) * 1000, 3)
    try:
        app.run(
            debug=False,
            port=int(os.environ.get('CP_PORT', '5000') or '5000'),
            use_reloader=False,
        )
    finally:
        if _iptv_provider_manager is not None and _iptv_provider_manager.handoffs:
            _iptv_provider_manager.handoffs.close()
        _close_ai_jobs()
