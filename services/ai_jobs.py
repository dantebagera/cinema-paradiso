"""Lazy GPT operation state. Catalogue, acquisition and mutation truth stay elsewhere."""
from contextlib import contextmanager, closing, ExitStack, nullcontext
from dataclasses import asdict
import hashlib
from itertools import groupby
import base64
import binascii
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
from urllib.parse import quote
import uuid

from services.ai_provider import AISelection, canonical_count
from services.chatgpt_skills import IPTV_BULK_PROTOCOL_HASH, IPTV_INTERPRETATION_PROTOCOL_HASH, IPTV_RETRY_PROTOCOL_HASH
from services.iptv_tmdb import BULK_SEARCH_LIMIT_REASON
from services.iptv_movie_store import IPTVSelectionError
from services.process_liveness import pid_alive as _pid_alive


class IPTVReviewEvidence:
    """Read the same provider, account and saved results throughout one review request."""

    def __init__(self, provider_id, account_provider, jobs_provider, *, expected_account=None):
        self.provider_id = provider_id
        self.account_provider = account_provider
        self.jobs_provider = jobs_provider
        self.expected_account = expected_account

    def _account(self):
        try:
            account = self.account_provider()
        except (ValueError, RuntimeError, OSError):
            account = None
        if self.expected_account and account != self.expected_account:
            raise IPTVSelectionError('iptv_review_changed', 'The account changed. Refresh the review list.')
        return account

    @contextmanager
    def snapshot(self):
        account = self._account()
        with ExitStack() as stack:
            try:
                jobs = self.jobs_provider() if account else None
                connection = stack.enter_context(jobs._connection()) if jobs and jobs.path.is_file() else None
                if connection is not None:
                    connection.execute('BEGIN')
                    connection.execute("SELECT j.id,r.payload FROM jobs j JOIN result_items r ON r.job_id=j.id LIMIT 0")
            except (ValueError, RuntimeError, OSError, sqlite3.Error):
                connection = None
            if connection is None:
                yield lambda keys: {}
            else:
                def read(keys):
                    saved = jobs.latest_bulk_review_evidence(account, self.provider_id, keys, connection=connection)
                    return {key: {**proposal, '_review_account': account} for key, proposal in saved.items()}
                yield read
            if account != self._account():
                raise IPTVSelectionError('iptv_review_changed', 'The account changed. Refresh the review list.')

    def __call__(self, keys):
        with self.snapshot() as read:
            return read(keys)


STATES = frozenset(('queued', 'running', 'awaiting_clarification', 'awaiting_confirmation', 'paused_budget',
                    'paused', 'completed', 'partial', 'failed', 'cancelled', 'interrupted'))
COVERAGE = frozenset(('complete', 'partial', 'unknown'))
BULK_MAX_CALLS = 10_000
BULK_OUTCOMES = ('verified', 'unmatched', 'categorized', 'review', 'failed')
BULK_APPLY_ACTIVE = frozenset(('running', 'stopping', 'interrupted'))
_STALE_CATALOG_MESSAGES = ('iptv_selection_changed', 'The provider catalog changed. Start a new review.')
_APPLY_STATE = "coalesce(json_extract(payload,'$.apply_state'),'')"
_CATEGORY_APPLY_STATE = "coalesce(json_extract(payload,'$.classification_apply_state'),'')"
_OUTCOME = "json_extract(payload,'$.outcome')"
_RAW_OUTCOMES = {f'outcome_{name}': f"{_OUTCOME}='{name}'" for name in BULK_OUTCOMES}
_SCAN_TIME = "coalesce(json_extract(cursor_json,'$.completed_at'),json_extract(cursor_json,'$.checkpoint_at'),updated)"
_ACTIVE_BULK = """(state IN ('queued','running','paused_budget','interrupted')
    OR (state='paused' AND coalesce(json_extract(cursor_json,'$.bulk_wait_reason'),'')<>'chatgpt_reconnect')
    OR json_extract(cursor_json,'$.bulk_apply.state') IN ('running','stopping','interrupted'))"""
_ENRICHMENT_JOB = """(feature='F5' AND json_extract(request_json,'$.bulk_call_budget') IS NOT NULL
    AND coalesce(json_extract(request_json,'$.enrichment_run_id'),'')<>'')"""
_ACTIVE_WEB_RESEARCH = "coalesce(json_extract(cursor_json,'$.bulk_web_research.active'),0)=1"
_SEARCH_RECHECK = f"""{_OUTCOME}='review' AND json_extract(payload,'$.category')='film'
    AND {_APPLY_STATE} IN ('','stale') AND json_type(payload,'$.evidence.interpretation')='object'
    AND json_type(payload,'$.evidence.web_research') IS NULL
    AND json_type(payload,'$.evidence.identity')='object'
    AND coalesce(json_extract(payload,'$.evidence.search_recheck'),0)=0
    AND (json_extract(payload,'$.evidence.review_code')='recovery_search_limited'
         OR json_extract(payload,'$.review_reason') IN (?, ?, ?))"""
_SEARCH_LIMIT_MESSAGES = (BULK_SEARCH_LIMIT_REASON,
    'Candidate search limit reached before competing identities could be ruled out.',
    'The candidate search limit was reached before rivals could be ruled out.')
_VERIFIED_FILM = f"""({_OUTCOME}='verified' AND json_extract(payload,'$.category')='film'
    AND json_type(payload,'$.candidate_tmdb_id')='integer' AND json_extract(payload,'$.candidate_tmdb_id')>0
    AND coalesce(json_extract(payload,'$.match_manual_lock'),0)=0)"""
_APPLY_ISSUES = "('locked','skipped','failed','stale')"
_ATTENTION_REASONS = {
    'unmatched': f"{_OUTCOME}='unmatched' AND {_APPLY_STATE}<>'applied'",
    'review': f"{_OUTCOME}='review' AND {_APPLY_STATE}<>'applied'",
    'issue': f"({_OUTCOME}='failed' AND {_APPLY_STATE}<>'applied') OR "
             f"{_APPLY_STATE} IN {_APPLY_ISSUES} OR {_CATEGORY_APPLY_STATE} IN {_APPLY_ISSUES}",
}
_CLASSIFICATION_PENDING = (
    f"{_OUTCOME} IN ('categorized','unmatched','review') AND {_APPLY_STATE}='' AND {_CATEGORY_APPLY_STATE}='' "
    "AND json_extract(payload,'$.category') NOT IN ('unclassified',json_extract(payload,'$.previous_category')) "
    "AND json_extract(payload,'$.classification_confidence')>=0.9 "
    "AND coalesce(json_extract(payload,'$.locked'),0)=0 AND coalesce(json_extract(payload,'$.match_manual_lock'),0)=0"
)
_RETRYABLE_WRITE = f"{_VERIFIED_FILM} AND {_APPLY_STATE}='failed' AND json_extract(payload,'$.apply_retryable')=1"
BULK_RETRY_SCOPES = frozenset(('retry_failed', 'retry_web_failed'))
_BULK_REVIEW = {
    'pending_matches': f"{_VERIFIED_FILM} AND {_APPLY_STATE}=''",
    'applied': f"{_APPLY_STATE}='applied'",
    'needs_attention': ' OR '.join(f'({condition})' for condition in _ATTENTION_REASONS.values()),
    'classifications': f"({_CLASSIFICATION_PENDING}) OR {_CATEGORY_APPLY_STATE}<>''",
    'retry_failed': f"{_RETRYABLE_WRITE} AND json_type(payload,'$.evidence.web_research') IS NULL",
    'retry_web_failed': f"{_RETRYABLE_WRITE} AND json_type(payload,'$.evidence.web_research')='object'",
}
_APPLY_VIEWS = {'verified_pending': 'pending_matches', **{scope: scope for scope in BULK_RETRY_SCOPES}}
AUTOMATIC_CATEGORY_SCOPE = 'automatic_categories'
_AUTOMATIC_CATEGORY_PENDING = (
    f"({_CLASSIFICATION_PENDING}) AND json_extract(payload,'$.classification_automatic')=1"
)


def _bulk_apply_predicate(scope):
    if scope == AUTOMATIC_CATEGORY_SCOPE:
        return _AUTOMATIC_CATEGORY_PENDING
    return _BULK_REVIEW[_APPLY_VIEWS[scope]]


class AIJobError(RuntimeError):
    def __init__(self, code, status=409):
        self.code, self.status = code, status
        super().__init__(code)


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _inference_budget(request, cursor):
    return cursor.get('bulk_budget', request.get('bulk_call_budget', 24))


def _pause_disconnected_handoff(cursor):
    cursor.pop('bulk_handoff_blocker', None)
    if cursor.pop('bulk_pause_requested', False):
        return 'Paused by request.'
    if cursor.get('bulk_web_research', {}).get('active'):
        return 'Reconnect the original ChatGPT account, then resume web research.'
    cursor['bulk_wait_reason'] = 'chatgpt_reconnect'
    return 'Waiting for ChatGPT reconnect.'


def bulk_catalog_generation(job):
    return job['cursor'].get('bulk_catalog_generation', job['request']['selection_snapshot']['catalog_generation'])


def supports_bulk_catalog_resume(request):
    return (bool(request.get('bulk_auto_apply')) and not request.get('bulk_recovery_protocol_hash')
            and request.get('bulk_protocol_hash') in (IPTV_BULK_PROTOCOL_HASH, IPTV_RETRY_PROTOCOL_HASH,
                                                     IPTV_INTERPRETATION_PROTOCOL_HASH))


def _stale_catalog_failure(state, message):
    return state == 'failed' and message in _STALE_CATALOG_MESSAGES


def _unfinished_search_recheck(cursor):
    recheck = cursor.get('bulk_search_recheck')
    return bool(recheck and recheck['processed'] < len(recheck['keys']))


def bulk_failed_after_sync(job):
    return (supports_bulk_catalog_resume(job['request']) and _stale_catalog_failure(job['state'], job.get('message'))
            and (job['accepted_count'] < len(job['request']['selection_snapshot']['source_keys'])
                 or _unfinished_search_recheck(job['cursor'])
                 or bool(job['cursor'].get('bulk_automatic_pending'))
                 or bool(job['cursor'].get('bulk_classification_pending'))))


def bulk_extra_calls(request, cursor):
    size = request.get('titles_per_request', 100)
    work = cursor.get('bulk_work', {})
    remaining = work.get('source_count', len(request['selection_snapshot']['source_keys'])) - work.get('offset', 0)
    pending_calls = 0
    for attempts, rows in groupby(work.get('pending', []), key=lambda item: item[1]):
        capacity = min(size, 50) if attempts else size
        pending_calls += (sum(1 for _ in rows) + capacity - 1) // capacity
    initial = (remaining + size - 1) // size
    if request.get('bulk_recovery_protocol_hash'):
        recovery = len(work.get('recovery', {}).get('pending', []))
        pending_calls = 3 * (pending_calls + initial + 2 * ((remaining + min(size, 50) - 1) // min(size, 50)))
        return min(BULK_MAX_CALLS - _inference_budget(request, cursor), pending_calls + remaining + recovery)
    return min(BULK_MAX_CALLS - _inference_budget(request, cursor), pending_calls + initial)


SCHEMA = '''
BEGIN IMMEDIATE;
CREATE TABLE IF NOT EXISTS sessions (
 id TEXT PRIMARY KEY, account_id TEXT NOT NULL, turns TEXT NOT NULL, constraints_json TEXT NOT NULL,
 created REAL NOT NULL, updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS jobs (
 id TEXT PRIMARY KEY, session_id TEXT NOT NULL REFERENCES sessions(id), account_id TEXT NOT NULL,
 session_key TEXT NOT NULL, feature TEXT NOT NULL, selection_json TEXT NOT NULL, request_json TEXT NOT NULL,
 request_key TEXT NOT NULL, digest TEXT NOT NULL, target TEXT, state TEXT NOT NULL, coverage TEXT NOT NULL,
 revision INTEGER NOT NULL DEFAULT 0, run_calls INTEGER NOT NULL DEFAULT 0, cursor_json TEXT NOT NULL DEFAULT '{}',
 message TEXT NOT NULL DEFAULT '', output_json TEXT, owner_pid INTEGER, last_continue_key TEXT,
 created REAL NOT NULL, updated REAL NOT NULL,
 UNIQUE(account_id,session_key,feature,request_key));
CREATE TABLE IF NOT EXISTS result_items (
 job_id TEXT NOT NULL REFERENCES jobs(id), domain TEXT NOT NULL, identity TEXT NOT NULL,
 position INTEGER NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(job_id,domain,identity));
CREATE INDEX IF NOT EXISTS result_page ON result_items(job_id,position);
CREATE TABLE IF NOT EXISTS events (
 sequence INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL REFERENCES jobs(id),
 kind TEXT NOT NULL, payload TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS action_receipts (
 scope_id TEXT NOT NULL, request_key TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
 owner_reference TEXT NOT NULL, updated REAL NOT NULL, PRIMARY KEY(scope_id,request_key));
CREATE TABLE IF NOT EXISTS inference_leases (
 id TEXT PRIMARY KEY, job_id TEXT NOT NULL, owner_pid INTEGER NOT NULL, owner_id TEXT NOT NULL, expires REAL NOT NULL);
PRAGMA user_version=1;
COMMIT;
'''


class AIJobStore:
    def __init__(self, user_data_dir, *, clock=time.time, process_alive=_pid_alive):
        self.path = Path(user_data_dir).resolve() / 'ai' / 'ai.sqlite'
        self.clock, self.process_alive = clock, process_alive
        self.owner_id = uuid.uuid4().hex
        self._schema_lock = threading.Lock()
        self._initialized = False
        # Live display hints only. Durable state/revisions remain authoritative.
        self._progress_lock = threading.Lock()
        self._progress = {}
        self._worker_run = threading.local()

    def run_enrichment_handler(self, handler, job_id, run_number):
        # Reconnect may queue a new run while a previous worker is unwinding.
        # Its late checkpoints, exceptions and claims still belong to the old run.
        self._worker_run.binding = (job_id, run_number)
        try:
            return handler(job_id)
        finally:
            del self._worker_run.binding

    def progress_reporter(self, job_id):
        with self._progress_lock:
            entry = self._progress.get(job_id)

        def report(phase):
            if phase not in ('preparing', 'connecting', 'retrieving', 'matching', 'waiting_slot', 'backoff',
                             'web_research', 'web_verifying'):
                return
            with self._progress_lock:
                if entry is not None and self._progress.get(job_id) is entry:
                    entry['phase'] = phase
        return report

    def _clear_progress(self, job_id):
        with self._progress_lock:
            self._progress.pop(job_id, None)

    def _initialize(self):
        with self._schema_lock:
            if self._initialized:
                return
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.path, timeout=30)) as connection:
                version = connection.execute('PRAGMA user_version').fetchone()[0]
                if version not in (0, 1):
                    raise AIJobError('ai_store_migration_required')
                if version == 0:
                    if (connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchone()
                            and connection.execute('PRAGMA user_version').fetchone()[0] != 1):
                        raise AIJobError('unrecognized_ai_store')
                    connection.execute('PRAGMA journal_mode=WAL')
                    connection.executescript(SCHEMA)
                # The result row is also the durable language receipt. Index only
                # new-protocol IPTV rows so large past scans need no extra copies.
                connection.execute("""CREATE INDEX IF NOT EXISTS iptv_interpretation_group
                    ON result_items(json_extract(payload,'$.evidence.interpretation_group'))
                    WHERE domain='iptv' AND json_extract(payload,'$.evidence.interpretation_group') IS NOT NULL""")
            self._initialized = True

    @contextmanager
    def _connection(self, *, write=False):
        if write:
            self._initialize()
            connection = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        else:
            if not self.path.is_file():
                raise AIJobError('job_not_found', 404)
            connection = sqlite3.connect('file:' + quote(self.path.as_posix(), safe='/:') + '?mode=ro',
                                         uri=True, timeout=30, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        try:
            if write:
                connection.execute('BEGIN IMMEDIATE')
            yield connection
            if write:
                connection.commit()
        except BaseException:
            if write:
                connection.rollback()
            raise
        finally:
            connection.close()

    def _job(self, connection, job_id):
        row = connection.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            raise AIJobError('job_not_found', 404)
        binding = getattr(self._worker_run, 'binding', None)
        if binding and binding[0] == job_id and binding[1] != json.loads(row['cursor_json']).get('run_number', 0):
            raise AIJobError('job_not_running')
        return row

    def _session(self, connection, session_id, account_id):
        row = connection.execute('SELECT * FROM sessions WHERE id=?', (session_id,)).fetchone()
        if not row or row['account_id'] != account_id:
            raise AIJobError('session_account_mismatch')
        if self.clock() - row['updated'] >= 7 * 86400:
            raise AIJobError('new_session_required', 410)
        return row

    def create(self, feature, selection, request, request_key):
        if selection.provider != 'chatgpt' or selection.feature != feature or not selection.account_id:
            raise AIJobError('invalid_selection', 400)
        if not isinstance(request_key, str) or not 1 <= len(request_key) <= 160:
            raise AIJobError('invalid_request_key', 400)
        request = dict(request)
        bulk = 'bulk_call_budget' in request
        if bulk and (feature != 'F5' or not selection.domain_id or request.get('parent_job_id')
                     or type(request['bulk_call_budget']) is not int
                     or not 1 <= request['bulk_call_budget'] <= BULK_MAX_CALLS
                     or not request.get('selection_snapshot', {}).get('source_keys')):
            raise AIJobError('invalid_bulk_request', 400)
        if feature == 'F1':
            if 'count' not in request:
                raise AIJobError('count_required', 400)
            request['count'] = canonical_count(request['count'])
        selection_json, request_json = _json(selection.public()), _json(request)
        digest = hashlib.sha256((selection_json + request_json).encode()).hexdigest()
        client_session = request.get('session_id') or 'new'
        with self._connection(write=True) as connection:
            existing = connection.execute('SELECT id,digest FROM jobs WHERE account_id=? AND session_key=? AND feature=? AND request_key=?',
                (selection.account_id, client_session, feature, request_key)).fetchone()
            if existing:
                if existing['digest'] != digest:
                    raise AIJobError('request_key_conflict')
                job_id = existing['id']
            else:
                if bulk:
                    self._guard_bulk_slot(connection, selection.account_id, selection.domain_id)
                session_id = request.get('session_id')
                now = self.clock()
                if session_id:
                    self._session(connection, session_id, selection.account_id)
                    if not request.get('parent_job_id') and connection.execute(
                            "SELECT 1 FROM jobs WHERE session_id=? AND state IN ('queued','running') LIMIT 1", (session_id,)).fetchone():
                        raise AIJobError('session_busy; wait for the current turn or use another session')
                else:
                    session_id = uuid.uuid4().hex
                    connection.execute('INSERT INTO sessions VALUES (?,?,?,?,?,?)',
                        (session_id, selection.account_id, '[]', '{}', now, now))
                if request.get('parent_job_id'):
                    parent = self._job(connection, request['parent_job_id'])
                    parent_selection = json.loads(parent['selection_json'])
                    if (parent['session_id'] != session_id or parent['account_id'] != selection.account_id
                            or parent['feature'] != 'F2' or parent['state'] != 'running'
                            or parent_selection['model'] != selection.model):
                        raise AIJobError('invalid_parent_job')
                if feature in ('F4', 'F5'):
                    self._mark_evidence(connection, session_id, selection.account_id, 'iptv_titles')
                job_id = uuid.uuid4().hex
                connection.execute('''INSERT INTO jobs
                    (id,session_id,account_id,session_key,feature,selection_json,request_json,request_key,digest,target,
                     state,coverage,created,updated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (job_id, session_id, selection.account_id, client_session, feature, selection_json, request_json,
                     request_key, digest, request.get('count'), 'queued', 'unknown', now, now))
                if bulk:
                    connection.execute('UPDATE jobs SET owner_pid=? WHERE id=?', (os.getpid(), job_id))
        return self.snapshot(job_id)

    @staticmethod
    def _guard_bulk_slot(connection, account_id, provider_id, *, except_id=''):
        if connection.execute(f"""SELECT 1 FROM jobs WHERE account_id=? AND feature='F5' AND id<>?
                AND {_ACTIVE_BULK}
                AND json_extract(request_json,'$.bulk_call_budget') IS NOT NULL
                AND json_extract(selection_json,'$.domain_id')=? LIMIT 1""",
                (account_id, except_id, provider_id)).fetchone():
            raise AIJobError('bulk_job_already_active')

    def snapshot(self, job_id, *, page=1, page_size=20, cursor=None, review_view=None, review_reason=''):
        if isinstance(page, bool) or not isinstance(page, int) or page < 1 or not isinstance(page_size, int) or not 1 <= page_size <= 100:
            raise AIJobError('invalid_page', 400)
        if review_reason and (review_view != 'needs_attention' or review_reason not in _ATTENTION_REASONS):
            raise AIJobError('invalid_bulk_review_reason', 400)
        if cursor is not None:
            try:
                token = json.loads(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)))
                offset = token['offset']
                if (token['job_id'] != job_id or token['page_size'] != page_size or type(offset) is not int
                        or offset < 0 or offset > 2**63 - 1 or offset % page_size or page not in (1, offset // page_size + 1)):
                    raise ValueError('Cursor binding mismatch')
                page = offset // page_size + 1
            except (ValueError, TypeError, KeyError, binascii.Error, UnicodeError):
                raise AIJobError('invalid_page_cursor', 400) from None
        with self._connection() as connection:
            connection.execute('BEGIN')  # Job metadata, counters and result page share one checkpoint.
            row = self._job(connection, job_id)
            request = json.loads(row['request_json'])
            checkpoint = json.loads(row['cursor_json'])
            filters = {}
            if review_view is not None:
                views = _BULK_REVIEW | _RAW_OUTCOMES
                if review_view not in views or review_view in BULK_RETRY_SCOPES or 'bulk_call_budget' not in request or cursor:
                    raise AIJobError('invalid_bulk_review_view', 400)
                counts_sql = ', '.join(f"count(CASE WHEN domain='iptv' AND ({condition}) THEN 1 END) AS {name}"
                                       for name, condition in views.items())
                category = _RAW_OUTCOMES['outcome_categorized']
                saved_category = f"({_CATEGORY_APPLY_STATE}='applied' OR {_APPLY_STATE}='applied')"
                counts_sql += f""", count(CASE WHEN domain='iptv' AND {category} AND {saved_category} THEN 1 END) AS saved,
                    count(CASE WHEN domain='iptv' AND {category} AND NOT {saved_category} AND
                    ({_CATEGORY_APPLY_STATE}='stale' OR {_APPLY_STATE}='stale' OR json_extract(payload,'$.catalog_stale')=1)
                    THEN 1 END) AS stale"""
                predicate = f" AND domain='iptv' AND ({views[review_view]})"
                if review_reason:
                    predicate += f' AND ({_ATTENTION_REASONS[review_reason]})'
                    counts_sql += f', count(CASE WHEN 1 {predicate} THEN 1 END) AS filtered_total'
                counts = connection.execute(f'SELECT count(*) AS total, {counts_sql} FROM result_items WHERE job_id=?',
                                            (job_id,)).fetchone()
                count = counts['total']
                view_count = counts['filtered_total'] if review_reason else counts[review_view]
                page = min(page, max(1, (view_count + page_size - 1) // page_size))
                filters = {'review_counts': {name: counts[name] for name in _BULK_REVIEW}, 'review_view': review_view}
                if not checkpoint.get('bulk_web_research'):
                    filters['review_counts'].pop('retry_web_failed')
                filters.update(review_total=view_count,
                    outcome_counts={name: counts[f'outcome_{name}'] for name in BULK_OUTCOMES},
                    category_outcomes={'saved': counts['saved'], 'stale': counts['stale'],
                        'suggested': counts['outcome_categorized'] - counts['saved'] - counts['stale']})
                if review_view == 'needs_attention':
                    filters['review_reason'] = review_reason
            else:
                view_count = count = connection.execute('SELECT count(*) FROM result_items WHERE job_id=?', (job_id,)).fetchone()[0]
                predicate = ''
            items = connection.execute('SELECT domain,identity,payload FROM result_items WHERE job_id=?'
                f'{predicate} ORDER BY position LIMIT ? OFFSET ?',
                (job_id, page_size, (page - 1) * page_size)).fetchall()
            state = self._observed_state(row, bulk='bulk_call_budget' in request)
            with self._progress_lock:
                phase = (self._progress.get(job_id, {}).get('phase')
                         if state == 'running' and row['owner_pid'] == os.getpid() else None)
            apply = self._observed_bulk_apply(checkpoint)
            recheck_count = 0
            if state == 'completed' and supports_bulk_catalog_resume(request):
                recheck_count = connection.execute(f"SELECT count(*) FROM result_items WHERE job_id=? AND domain='iptv' AND {_SEARCH_RECHECK}",
                    (job_id, *_SEARCH_LIMIT_MESSAGES)).fetchone()[0]
            return {'id': row['id'], 'session_id': row['session_id'], 'feature': row['feature'],
                'selection': json.loads(row['selection_json']), 'request': request,
                'requested_count': row['target'], 'accepted_count': count, 'state': state, 'progress_phase': phase,
                'coverage': row['coverage'], 'revision': row['revision'], 'run_calls': row['run_calls'],
                'inference_budget': _inference_budget(request, checkpoint), 'cursor': checkpoint, 'message': row['message'],
                'output': json.loads(row['output_json']) if row['output_json'] else None,
                **({'search_recheck_candidates': recheck_count,
                    'scan_at': (checkpoint.get('completed_at') if state == 'completed' or checkpoint.get('bulk_web_research') else None)
                        or checkpoint.get('checkpoint_at') or row['updated']} if 'bulk_call_budget' in request else {}),
                'page': page, 'page_size': page_size, 'has_more': page * page_size < view_count,
                'next_cursor': base64.urlsafe_b64encode(_json({'job_id': job_id, 'page_size': page_size,
                    'offset': page * page_size}).encode()).decode().rstrip('=') if not filters and page * page_size < count else None,
                **filters, **({'bulk_apply': apply} if apply else {}),
                'results': [dict(json.loads(item['payload']), result_domain=item['domain'], result_identity=item['identity']) for item in items]}

    def _observed_state(self, row, *, bulk):
        state = row['state']
        if (state == 'running' or (state == 'queued' and bulk)) and (
                row['owner_pid'] and not self.process_alive(row['owner_pid'])):
            return 'interrupted'
        return state

    def initial_request_job_id(self, account_id, feature, request_key):
        """Recover a lost start receipt from the same unique key used by create()."""
        if not self.path.is_file():
            return None
        with self._connection() as connection:
            row = connection.execute(
                "SELECT id FROM jobs WHERE account_id=? AND session_key='new' AND feature=? AND request_key=?",
                (account_id, feature, request_key),
            ).fetchone()
        return row['id'] if row else None

    def latest_bulk_job(self, account_id, provider_id, **page):
        job_id = self.latest_bulk_job_id(account_id, provider_id)
        return self.snapshot(job_id, **page) if job_id else None

    def enrichment_job_id(self, account_id, run_id):
        if not self.path.is_file():
            return None
        with self._connection() as connection:
            row = connection.execute(f"""SELECT id FROM jobs WHERE account_id=? AND session_key='new'
                AND feature='F5' AND request_key=? AND {_ENRICHMENT_JOB}
                AND json_extract(request_json,'$.enrichment_run_id')=?""",
                (account_id, 'iptv-enrichment:' + run_id, run_id)).fetchone()
        return row[0] if row else None

    def automatic_jobs_waiting_for_reconnect(self, account_id, *, provider_id=None):
        if not self.path.is_file():
            return []
        with self._connection() as connection:
            return [row[0] for row in connection.execute(f"""SELECT id FROM jobs WHERE account_id=?
                AND {_ENRICHMENT_JOB} AND state='paused'
                AND coalesce(json_extract(cursor_json,'$.bulk_web_research.active'),0)=0
                AND json_extract(cursor_json,'$.bulk_wait_reason')='chatgpt_reconnect'
                AND (? IS NULL OR json_extract(selection_json,'$.domain_id')=?)
                ORDER BY created,rowid""", (account_id, provider_id, provider_id))]

    def record_handoff_blocker(self, job_id, account_id, revision, code):
        retryable = {'account_disconnected': 'Waiting for ChatGPT reconnect.',
                     'bulk_job_already_active': 'Waiting for another matching scan to finish.',
                     'bulk_apply_active': 'Waiting for saved matches to finish applying.',
                     'iptv_projection_in_progress': 'Waiting for the provider catalog to finish preparing.'}
        manual = {'bulk_configuration_changed': 'The AI settings changed. Cancel this scan to start a new one in Maintenance.',
                  'bulk_protocol_changed': 'The matching rules changed. Cancel this scan to start a new one in Maintenance.',
                  'consent_required': 'Check ChatGPT access and IPTV title sharing in AI Settings before choosing Resume.'}
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            if (row['account_id'] != account_id or row['revision'] != revision or row['state'] != 'paused'
                    or cursor.get('bulk_wait_reason') != 'chatgpt_reconnect'):
                return False
            blocker = code if code != 'account_disconnected' else None
            if cursor.get('bulk_handoff_blocker') == blocker:
                return False
            if blocker:
                cursor['bulk_handoff_blocker'] = blocker
            else:
                cursor.pop('bulk_handoff_blocker', None)
            if code not in retryable:
                cursor.pop('bulk_wait_reason')
            message = retryable.get(code) or manual.get(code) or (
                f"Matching paused ({code.replace('_', ' ')}). Check Maintenance before choosing Resume.")
            connection.execute("""UPDATE jobs SET cursor_json=?,message=?,revision=revision+1,updated=?
                WHERE id=?""", (_json(cursor), message, self.clock(), job_id))
            return True

    def enrichment_job_progress(self, job_id, account_id, provider_id):
        if not self.path.is_file():
            return None
        with self._connection() as connection:
            row = connection.execute(f"""SELECT state, owner_pid, run_calls, message,
                json_type(cursor_json,'$.bulk_web_research') IS NOT NULL AS researched,
                json_extract(cursor_json,'$.bulk_counts') AS counts,
                coalesce(json_extract(cursor_json,'$.bulk_work.offset'),0) +
                    coalesce(json_extract(cursor_json,'$.bulk_work.previously_checked'),0) AS local_checked,
                coalesce(json_extract(cursor_json,'$.bulk_handoff_blocker'),
                    json_extract(cursor_json,'$.bulk_wait_reason'),'') AS wait_reason,
                json_extract(request_json,'$.estimated_first_pass_requests') AS estimated,
                json_array_length(request_json,'$.selection_snapshot.source_keys') AS total
                FROM jobs WHERE id=? AND account_id=? AND json_extract(selection_json,'$.domain_id')=?
                AND {_ENRICHMENT_JOB}""", (job_id, account_id, provider_id)).fetchone()
        if not row:
            return None
        state = 'completed' if row['researched'] else self._observed_state(row, bulk=True)
        return {'state': state, 'processed': sum(json.loads(row['counts'] or '{}').values()),
                'local_checked': row['local_checked'], 'requests_used': row['run_calls'],
                'estimated_requests': row['estimated'], 'total': row['total'], 'message': '' if row['researched'] else row['message'],
                'wait_reason': row['wait_reason'] if state == 'paused' else ''}

    def orphaned_initial_enrichment_jobs(self, account_id):
        if not self.path.is_file():
            return []
        with self._connection() as connection:
            candidates = connection.execute(f"""SELECT id,owner_pid FROM jobs WHERE account_id=?
                AND state='queued' AND {_ENRICHMENT_JOB} AND run_calls=0
                AND coalesce(json_extract(cursor_json,'$.run_number'),0)=0
                AND owner_pid IS NOT NULL AND owner_pid<>? ORDER BY created,rowid""", (account_id, os.getpid()))
            return [row['id'] for row in candidates if row['owner_pid'] and not self.process_alive(row['owner_pid'])]

    def recover_queued_enrichment_job(self, job_id, *, require_claim=False, refresh_catalog=None, authorize=None):
        """Reclaim an initial handoff that exited between creating its job and starting work."""
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor, request = json.loads(row['cursor_json']), json.loads(row['request_json'])
            if (row['state'] == 'queued' and not row['run_calls'] and not cursor.get('run_number')
                    and request.get('enrichment_run_id') and row['owner_pid'] and row['owner_pid'] != os.getpid()
                    and not self.process_alive(row['owner_pid'])):
                if authorize:
                    authorize()
                selection = json.loads(row['selection_json'])
                self._guard_bulk_slot(connection, row['account_id'], selection['domain_id'], except_id=job_id)
                if refresh_catalog:
                    self._refresh_bulk_catalog(connection, job_id, request, cursor, None, False, refresh_catalog)
                connection.execute('UPDATE jobs SET owner_pid=?,cursor_json=?,revision=revision+1,updated=? WHERE id=?',
                    (os.getpid(), _json(cursor), self.clock(), job_id))
            elif require_claim:
                return None
        return self.snapshot(job_id)

    def latest_bulk_job_id(self, account_id, provider_id, *, completed=False):
        if not self.path.is_file():
            return None
        with self._connection() as connection:
            order = (f"AND (state='completed' OR json_type(cursor_json,'$.bulk_web_research')='object') "
                     f"ORDER BY {_SCAN_TIME} DESC,id DESC" if completed else
                     f"ORDER BY CASE WHEN {_ACTIVE_BULK} THEN 1 ELSE 0 END DESC,created DESC,rowid DESC")
            row = connection.execute(f"""SELECT id FROM jobs WHERE account_id=? AND feature='F5'
                AND json_extract(request_json,'$.bulk_call_budget') IS NOT NULL
                AND json_extract(selection_json,'$.domain_id')=? {order} LIMIT 1""",
                (account_id, provider_id)).fetchone()
        return row['id'] if row else None

    def _observed_bulk_apply(self, cursor):
        apply = cursor.get('bulk_apply')
        if apply and apply['state'] in ('running', 'stopping') and not self.process_alive(apply['owner_pid']):
            return {**apply, 'state': 'interrupted', 'reason': 'CP stopped before Apply finished.'}
        return apply

    def _guard_bulk_apply(self, cursor):
        apply = self._observed_bulk_apply(cursor)
        if ((apply and apply['state'] in BULK_APPLY_ACTIVE) or
                ((owner := cursor.get('bulk_explicit_owner')) and self.process_alive(owner))):
            raise AIJobError('bulk_apply_active')

    def _guard_bulk_review(self, row, cursor):
        if row['state'] in ('queued', 'running') and (not row['owner_pid'] or self.process_alive(row['owner_pid'])):
            raise AIJobError('bulk_review_unavailable')
        self._guard_bulk_apply(cursor)

    def _save_bulk_cursor(self, connection, job_id, cursor):
        connection.execute('UPDATE jobs SET cursor_json=?,revision=revision+1,updated=? WHERE id=?',
                           (_json(cursor), self.clock(), job_id))

    def _new_bulk_apply(self, connection, job_id, cursor, confirmation, cutoff, *, automatic=False, start=-1):
        previous = cursor.get('bulk_apply')
        if previous:
            connection.execute('INSERT INTO events(job_id,kind,payload,created) VALUES (?,?,?,?)',
                               (job_id, 'bulk_apply', _json(previous), self.clock()))
        apply = {**confirmation, 'id': uuid.uuid4().hex, 'owner_pid': os.getpid(), 'state': 'running',
                 'position': start, 'cutoff': cutoff, 'counts': dict.fromkeys(('applied', 'locked', 'skipped', 'failed'), 0)}
        if automatic:
            apply['automatic'] = True
        cursor['bulk_apply'] = apply
        self._save_bulk_cursor(connection, job_id, cursor)
        return apply

    def claim_automatic_bulk_apply(self, job_id, *, reconcile_cancelled=False):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            if not (reconcile_cancelled and row['state'] == 'cancelled') and (
                    row['state'] != 'running' or row['owner_pid'] != os.getpid()):
                raise AIJobError('job_not_running')
            if cursor.get('bulk_pause_requested') and not reconcile_cancelled:
                raise AIJobError('bulk_pause_requested')
            if not json.loads(row['request_json']).get('bulk_auto_apply'):
                raise AIJobError('bulk_review_unavailable')
            previous = self._observed_bulk_apply(cursor)
            if previous and previous.get('automatic') and previous['state'] == 'interrupted':
                previous.update(state='running', reason='', owner_pid=os.getpid())
                cursor['bulk_apply'] = previous
                self._save_bulk_cursor(connection, job_id, cursor)
                return previous
            if reconcile_cancelled:
                return None
            self._guard_bulk_apply(cursor)
            for scope, prefix in (('verified_pending', 'bulk_automatic'),
                                  (AUTOMATIC_CATEGORY_SCOPE, 'bulk_classification')):
                count = cursor.get(f'{prefix}_pending', 0)
                if count:
                    first, last = cursor[f'{prefix}_range']
                    return self._new_bulk_apply(connection, job_id, cursor,
                        {'request_key': uuid.uuid4().hex, 'scope': scope, 'revision': row['revision'],
                         'total': count}, last, automatic=True, start=first - 1)
            return None

    def claim_bulk_apply(self, job_id, scope, revision, count, request_key, *, validate=lambda: None):
        if (not isinstance(scope, str) or scope not in _APPLY_VIEWS or
                type(revision) is not int or type(count) is not int or count < 1
                or not isinstance(request_key, str) or not 1 <= len(request_key) <= 160):
            raise AIJobError('invalid_bulk_apply', 400)
        confirmation = {'request_key': request_key, 'scope': scope, 'revision': revision, 'total': count}
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            previous = self._observed_bulk_apply(cursor)
            if not previous or previous['request_key'] != request_key:
                archived = connection.execute("""SELECT payload FROM events WHERE job_id=? AND kind='bulk_apply'
                    AND json_extract(payload,'$.request_key')=? LIMIT 1""", (job_id, request_key)).fetchone()
                existing = json.loads(archived[0]) if archived else None
            else:
                existing = previous
            if existing:
                if any(existing[key] != value for key, value in confirmation.items()):
                    raise AIJobError('request_key_conflict')
                return existing, False
            self._guard_bulk_review(row, cursor)
            if scope == 'verified_pending' and json.loads(row['request_json']).get('bulk_auto_apply'):
                raise AIJobError('bulk_apply_is_automatic')
            validate()
            predicate = _BULK_REVIEW[_APPLY_VIEWS[scope]]
            actual, cutoff = connection.execute(f"""SELECT count(*),max(position) FROM result_items
                WHERE job_id=? AND domain='iptv' AND ({predicate})""", (job_id,)).fetchone()
            if revision != row['revision'] or count != actual:
                error = AIJobError('stale_bulk_apply')
                error.details = {'actual_count': actual, 'revision': row['revision'],
                                 'message': f'This job changed. Review the current count of {actual:,} and confirm again.'}
                raise error
            return self._new_bulk_apply(connection, job_id, cursor, confirmation, cutoff), True

    def archived_bulk_apply_scope(self, job_id, apply_id):
        with self._connection() as connection:
            row = connection.execute("""SELECT json_extract(payload,'$.scope') FROM events
                WHERE job_id=? AND kind='bulk_apply' AND json_extract(payload,'$.id')=? LIMIT 1""",
                (job_id, apply_id)).fetchone()
        if not row:
            raise AIJobError('stale_bulk_apply')
        return row[0]

    def control_bulk_apply(self, job_id, apply_id, action, revision, request_key):
        if type(revision) is not int or not isinstance(request_key, str) or not 1 <= len(request_key) <= 160:
            raise AIJobError('invalid_bulk_apply', 400)
        confirmation = {'id': apply_id, 'action': action, 'revision': revision, 'request_key': request_key}
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            existing = connection.execute("""SELECT payload FROM events WHERE job_id=? AND kind='bulk_apply_control'
                AND json_extract(payload,'$.request_key')=? LIMIT 1""", (job_id, request_key)).fetchone()
            if existing:
                saved = json.loads(existing[0])
                if any(saved[key] != value for key, value in confirmation.items()):
                    raise AIJobError('request_key_conflict')
                return saved['apply'], False
            apply = self._observed_bulk_apply(cursor)
            if not apply or apply['id'] != apply_id or row['revision'] != revision:
                raise AIJobError('stale_bulk_apply')
            if apply.get('automatic'):
                raise AIJobError('bulk_apply_is_automatic')
            state = apply['state']
            if action == 'resume' and state == 'interrupted':
                apply.update(state='stopping' if apply.get('stop_requested') else 'running', reason='')
            elif action == 'stop' and state in ('running', 'interrupted'):
                apply.update(state='stopping', stop_requested=True, reason='')
            else:
                raise AIJobError('invalid_bulk_apply_transition')
            apply['owner_pid'] = os.getpid()
            cursor['bulk_apply'] = apply
            self._save_bulk_cursor(connection, job_id, cursor)
            connection.execute('INSERT INTO events(job_id,kind,payload,created) VALUES (?,?,?,?)',
                               (job_id, 'bulk_apply_control', _json({**confirmation, 'apply': apply}), self.clock()))
            return apply, state == 'interrupted'

    @contextmanager
    def bulk_apply_stop_reader(self, job_id, apply_id):
        # Each autocommit SELECT observes a concurrent Stop without reopening SQLite per source.
        with self._connection() as connection:
            def stopping():
                row = connection.execute("""SELECT json_extract(cursor_json,'$.bulk_apply.state') FROM jobs
                    WHERE id=? AND json_extract(cursor_json,'$.bulk_apply.id')=?""", (job_id, apply_id)).fetchone()
                return not row or row[0] != 'running'
            yield stopping

    def bulk_apply_chunk(self, job_id, apply):
        predicate = _bulk_apply_predicate(apply['scope'])
        with self._connection() as connection:
            return [dict(json.loads(row['payload']), result_position=row['position']) for row in connection.execute(
                f"""SELECT position,payload FROM result_items WHERE job_id=? AND domain='iptv' AND position>? AND position<=?
                    AND ({predicate}) AND coalesce(json_extract(payload,'$.apply_id'),'')<>?
                    ORDER BY position LIMIT 100""", (job_id, apply['position'], apply['cutoff'], apply['id']))]

    def checkpoint_bulk_apply(self, job_id, apply_id, rows=(), *, state=None, reason='', advance=True):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            apply = cursor['bulk_apply']
            if apply['id'] != apply_id or apply['state'] not in ('running', 'stopping'):
                raise AIJobError('stale_bulk_apply')
            self._record_bulk_apply_outcomes(connection, job_id, cursor, apply, rows, advance=advance)
            if state:
                if state == 'completed' and apply.get('stop_requested'):
                    state = 'stopped'
                apply.update(state=state, reason=reason)
            self._save_bulk_cursor(connection, job_id, cursor)
            return apply

    @staticmethod
    def _record_bulk_apply_outcomes(connection, job_id, cursor, apply, rows, *, advance):
        classification = apply['scope'] == AUTOMATIC_CATEGORY_SCOPE
        field = 'classification_apply' if classification else 'apply'
        prefix = 'bulk_classification' if classification else 'bulk_automatic'
        for proposal, outcome, message, retryable in rows:
            connection.execute(f"""UPDATE result_items SET payload=json_set(payload,'$.{field}_state',?,
                '$.{field}_reason',?,'$.{field}_retryable',json(?),'$.apply_id',?)
                WHERE job_id=? AND domain='iptv' AND identity=?""",
                (outcome, message, _json(retryable), apply['id'], job_id, proposal['source_key']))
            apply['counts'][outcome] += 1
            if apply.get('automatic'):
                cursor[f'{prefix}_pending'] = max(0, cursor.get(f'{prefix}_pending', 0) - 1)
                if not cursor[f'{prefix}_pending']:
                    cursor.pop(f'{prefix}_range', None)
                counts = cursor.setdefault(f'{prefix}_counts', dict.fromkeys(apply['counts'], 0))
                counts[outcome] += 1
            elif apply['scope'] in BULK_RETRY_SCOPES and proposal.get('bulk_automatic') and outcome != 'failed':
                counts = cursor['bulk_automatic_counts']
                counts['failed'] -= 1
                counts[outcome] += 1
            if advance:
                apply['position'] = proposal['result_position']

    @contextmanager
    def explicit_bulk_apply(self, job_id):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            self._guard_bulk_review(row, cursor)
            cursor['bulk_explicit_owner'] = os.getpid()
            self._save_bulk_cursor(connection, job_id, cursor)
        try:
            yield
        finally:
            with self._connection(write=True) as connection:
                cursor = json.loads(self._job(connection, job_id)['cursor_json'])
                cursor.pop('bulk_explicit_owner', None)
                self._save_bulk_cursor(connection, job_id, cursor)

    def bulk_group_interpretations(self, job, groups):
        """Read language receipts within this job, or the same binding for an enrichment handoff."""
        groups = list(dict.fromkeys(groups))
        if not groups:
            return {}
        scope = "r.job_id=?"
        binding = [job['id']]
        if job['request'].get('enrichment_run_id'):
            scope = """j.account_id=? AND json_extract(j.selection_json,'$.domain_id')=?
                AND json_extract(j.selection_json,'$.model')=? AND json_extract(j.selection_json,'$.skill_hash')=?
                AND json_extract(j.request_json,'$.bulk_protocol_hash')=?"""
            selection = job['selection']
            binding = [selection['account_id'], selection['domain_id'], selection['model'], selection['skill_hash'],
                       job['request']['bulk_protocol_hash']]
        with self._connection() as connection:
            rows = connection.execute(f"""SELECT g.value AS group_key,
                json_extract(saved.payload,'$.evidence.interpretation') AS interpretation,
                json_extract(saved.payload,'$.evidence.interpretation_source_key') AS representative
                FROM json_each(?) g JOIN result_items saved ON saved.rowid=(
                    SELECT r.rowid FROM result_items r JOIN jobs j ON j.id=r.job_id
                    WHERE r.domain='iptv' AND json_extract(r.payload,'$.evidence.interpretation_group')=g.value
                    AND {scope} ORDER BY r.rowid DESC LIMIT 1)""", (_json(groups), *binding)).fetchall()
        return {row['group_key']: (json.loads(row['interpretation']) if row['interpretation'] else None,
                                   row['representative']) for row in rows}

    def latest_bulk_review_evidence(self, account_id, provider_id, source_keys, *, for_retry=False, connection=None):
        """Find the newest saved result for each visible listing using the result primary key."""
        keys = list(dict.fromkeys(source_keys))
        if not account_id or not keys or not self.path.is_file():
            return {}
        if len(keys) > 100:
            raise AIJobError('invalid_bulk_proposals', 400)
        with (nullcontext(connection) if connection is not None else self._connection()) as connection:
            retry_column = f", ({_SEARCH_RECHECK}) AS can_recheck" if for_retry else ""
            rows = connection.execute(f"""
                WITH RECURSIVE scoped_jobs AS MATERIALIZED (
                    SELECT id,row_number() OVER (ORDER BY created DESC,id DESC) AS ordinal
                    FROM jobs WHERE account_id=? AND feature='F5'
                      AND json_extract(selection_json,'$.domain_id')=?
                      AND json_extract(request_json,'$.bulk_call_budget') IS NOT NULL
                ), probe(source_key,ordinal,hit) AS (
                    SELECT value,0,NULL FROM json_each(?)
                    UNION ALL
                    SELECT p.source_key,j.ordinal,r.rowid FROM probe p
                    CROSS JOIN scoped_jobs j ON j.ordinal=p.ordinal+1
                    LEFT JOIN result_items r ON r.job_id=j.id AND r.domain='iptv' AND r.identity=p.source_key
                    WHERE p.hit IS NULL
                )
                SELECT p.source_key,r.payload{retry_column} FROM probe p JOIN result_items r ON r.rowid=p.hit
            """, (account_id, provider_id, _json(keys), *(_SEARCH_LIMIT_MESSAGES if for_retry else ()))).fetchall()
        evidence = {}
        for row in rows:
            if row['payload']:
                try:
                    proposal = json.loads(row['payload'])
                except ValueError:
                    continue
                if isinstance(proposal, dict) and proposal.get('source_key') == row['source_key']:
                    if for_retry:
                        proposal['_can_recheck'] = bool(row['can_recheck'])
                    evidence[row['source_key']] = proposal
        return evidence

    def bulk_proposals(self, job_id, source_keys):
        if (not isinstance(source_keys, list) or not 1 <= len(source_keys) <= 100 or
                any(not isinstance(key, str) or len(key) > 160 for key in source_keys)):
            raise AIJobError('invalid_bulk_proposals', 400)
        keys = list(dict.fromkeys(source_keys))
        with self._connection() as connection:
            rows = connection.execute(f"""SELECT payload FROM result_items WHERE job_id=?
                AND domain='iptv' AND identity IN ({','.join('?' for _ in keys)})""", (job_id, *keys)).fetchall()
        if len(rows) != len(keys):
            raise AIJobError('invalid_bulk_proposals', 400)
        return [json.loads(row['payload']) for row in rows]

    def bulk_work_sources(self, job):
        keys = job['request']['selection_snapshot']['source_keys']
        cutoff = job['cursor'].get('bulk_work', {}).get('source_cutoff')
        if cutoff is None:
            return keys
        with self._connection() as connection:
            settled = {row[0] for row in connection.execute("""SELECT identity FROM result_items
                WHERE job_id=? AND domain='iptv' AND position<?""", (job['id'], cutoff))}
        return [key for key in keys if key not in settled]

    @staticmethod
    def _web_research_keys(connection, row, service, generation):
        request = json.loads(row['request_json'])
        if json.loads(row['selection_json'])['domain_id'] != service.provider_id:
            raise AIJobError('iptv_selection_changed')
        if (row['state'] != 'completed' or row['feature'] != 'F5' or json.loads(row['cursor_json']).get('bulk_web_research')
                or not request.get('bulk_auto_apply')
                or request.get('bulk_protocol_hash') != IPTV_INTERPRETATION_PROTOCOL_HASH
                or request.get('bulk_recovery_protocol_hash')):
            return []
        candidates = connection.execute(f"""SELECT identity,payload FROM result_items WHERE job_id=?
            AND domain='iptv' AND {_OUTCOME} IN ('unmatched','review') AND {_APPLY_STATE} IN ('','stale')
            AND json_type(payload,'$.evidence.interpretation')='object'
            AND json_type(payload,'$.evidence.verification_error') IS NULL
            AND json_type(payload,'$.evidence.web_research') IS NULL ORDER BY position""", (row['id'],))
        keys = []
        while chunk := candidates.fetchmany(100):
            sources = service.store.bulk_sources([item['identity'] for item in chunk], generation)
            for item in chunk:
                key = item['identity']
                if key in sources and service.web_research_eligible(sources[key], json.loads(item['payload'])):
                    keys.append(key)
        if not service.store.bulk_selection_current(generation):
            raise AIJobError('iptv_selection_changed')
        return keys

    def web_research_keys(self, job_id, service):
        with self._connection() as connection:
            connection.execute('BEGIN')
            row = self._job(connection, job_id)
            return self._web_research_keys(connection, row, service, service.store.source_generation())

    def start_web_research(self, job_id, revision, request_key, service, *, account_id, expected_count):
        if (type(revision) is not int or type(expected_count) is not int or expected_count < 1
                or not isinstance(request_key, str) or not 1 <= len(request_key) <= 160):
            raise AIJobError('invalid_web_research_request', 400)
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            if row['account_id'] != account_id or json.loads(row['selection_json'])['domain_id'] != service.provider_id:
                raise AIJobError('web_research_owner_mismatch', 403)
            cursor = json.loads(row['cursor_json'])
            previous = cursor.get('bulk_web_research', {})
            if previous.get('request_key') == request_key:
                if previous['revision'] != revision or len(previous['keys']) != expected_count:
                    raise AIJobError('request_key_conflict')
                return self.snapshot(job_id)
            if previous:
                raise AIJobError('web_research_already_started')
            if row['state'] != 'completed' or row['revision'] != revision:
                raise AIJobError('stale_or_unresumable_job')
            self._guard_bulk_slot(connection, account_id, service.provider_id, except_id=job_id)
            self._guard_bulk_apply(cursor)
            generation = service.store.source_generation()
            keys = self._web_research_keys(connection, row, service, generation)
            if not keys or len(keys) != expected_count:
                raise AIJobError('web_research_candidates_changed')
            request = json.loads(row['request_json'])
            if generation != bulk_catalog_generation({'request': request, 'cursor': cursor}):
                # Settle historical proposals against the new generation before the first new write.
                self._refresh_bulk_catalog(connection, job_id, request, cursor, self._observed_bulk_apply(cursor),
                    False, service.bulk_catalog_continuation)
                if generation != bulk_catalog_generation({'request': request, 'cursor': cursor}):
                    raise AIJobError('iptv_selection_changed')
            cursor['bulk_web_research'] = {'request_key': request_key, 'revision': revision, 'active': True,
                'keys': keys, 'processed': 0, 'verified': 0, 'skipped': 0, 'requests': 0}
            cursor.setdefault('bulk_work', {})['phase'] = 'web_research'
            cursor['run_number'] = cursor.get('run_number', 0) + 1
            connection.execute("""UPDATE jobs SET state='queued',message='',owner_pid=?,last_continue_key=NULL,
                cursor_json=?,revision=revision+1,updated=? WHERE id=?""",
                (os.getpid(), _json(cursor), self.clock(), job_id))
        return self.snapshot(job_id)

    def checkpoint_web_request(self, job_id, key, revisions, *, answer=None):
        """One admission per title. Keep the paid answer even if Pause or disconnect races its return."""
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            phase = cursor.get('bulk_web_research') or {}
            late_answer = answer is not None and phase.get('state') == 'cancelled'
            if not (phase.get('active') or late_answer) or phase['keys'][phase['processed']:phase['processed'] + 1] != [key]:
                raise AIJobError('web_research_scope_changed')
            if answer is None:
                if row['state'] != 'running' or row['owner_pid'] != os.getpid():
                    raise AIJobError('job_not_running')
                if cursor.get('bulk_pause_requested'):
                    raise AIJobError('bulk_pause_requested')
                if phase.get('pending'):
                    raise AIJobError('web_research_already_admitted')
                phase['pending'] = {'key': key, 'revisions': revisions}
                phase['requests'] += 1
                cursor['bulk_work']['phase'] = 'web_research'
            else:
                pending = phase.get('pending', {})
                if pending.get('key') != key or pending.get('revisions') != revisions:
                    raise AIJobError('web_research_scope_changed')
                pending['answer'] = answer
                cursor['bulk_work']['phase'] = 'web_verifying'
            self._save_bulk_cursor(connection, job_id, cursor)

    def mark_bulk_applied(self, job_id, source_keys):
        if not source_keys:
            return
        with self._connection(write=True) as connection:
            connection.executemany("""UPDATE result_items SET payload=json_set(payload,'$.apply_state','applied')
                WHERE job_id=? AND domain='iptv' AND identity=?""", ((job_id, key) for key in source_keys))
            connection.execute('UPDATE jobs SET revision=revision+1 WHERE id=?', (job_id,))

    def start_run(self, job_id, revision):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            if row['revision'] != revision or row['state'] != 'queued':
                raise AIJobError('stale_job_revision')
            if json.loads(row['request_json']).get('enrichment_run_id') and row['owner_pid'] != os.getpid():
                raise AIJobError('stale_job_revision')
            connection.execute("UPDATE jobs SET state='running',owner_pid=?,revision=revision+1,updated=? WHERE id=?",
                               (os.getpid(), self.clock(), job_id))
        with self._progress_lock:
            self._progress[job_id] = {'phase': 'preparing', 'account_id': row['account_id']}
        return self.snapshot(job_id)

    def prepare_action(self, job_id, kind, payload, *, request_key, depends_on=(), lifetime=900):
        """Persist a domain owner's prepared reference, never permission to execute it."""
        if not isinstance(request_key, str) or not 1 <= len(request_key) <= 160:
            raise AIJobError('invalid_request_key', 400)
        if not isinstance(kind, str) or not kind or not isinstance(payload, dict):
            raise AIJobError('invalid_action', 400)
        dependencies = list(dict.fromkeys(depends_on))
        digest = hashlib.sha256(_json([kind, payload, dependencies]).encode()).hexdigest()
        with self._connection(write=True) as connection:
            job = self._job(connection, job_id)
            self._session(connection, job['session_id'], job['account_id'])
            if job['state'] != 'running':
                raise AIJobError('job_not_running')
            existing = connection.execute('SELECT * FROM action_receipts WHERE scope_id=? AND request_key=?',
                                          (job_id, request_key)).fetchone()
            if existing:
                if existing['digest'] != digest:
                    raise AIJobError('request_key_conflict')
                return json.loads(existing['owner_reference'])
            self._require_settled_actions(connection, job['session_id'])
            for identity in dependencies:
                dependency = self._action(connection, identity)
                if dependency['session_id'] != job['session_id'] or dependency['account_id'] != job['account_id']:
                    raise AIJobError('foreign_action_dependency')
            now = self.clock()
            action = {'action_id': uuid.uuid4().hex, 'job_id': job_id, 'session_id': job['session_id'],
                'account_id': job['account_id'], 'selection': json.loads(job['selection_json']),
                'kind': kind, 'payload': payload, 'depends_on': dependencies, 'state': 'prepared',
                'revision': 0, 'expires': now + lifetime, 'outcome': None}
            connection.execute('INSERT INTO action_receipts VALUES (?,?,?,?,?,?)',
                (job_id, request_key, digest, 'prepared', _json(action), now))
        return action

    def _action(self, connection, action_id):
        row = connection.execute("SELECT owner_reference FROM action_receipts WHERE json_extract(owner_reference,'$.action_id')=?",
                                 (action_id,)).fetchone()
        if not row:
            raise AIJobError('action_not_found', 404)
        return json.loads(row['owner_reference'])

    def save_result_set(self, job_id, result_set):
        from services.ai_catalog import ResultSet
        from dataclasses import fields
        if not isinstance(result_set, ResultSet):
            raise AIJobError('invalid_result_set', 400)
        payload = {field.name: getattr(result_set, field.name) for field in fields(ResultSet)}
        payload['movies'] = [dict(movie) for movie in result_set.movies]
        encoded = _json(payload)
        with self._connection(write=True) as connection:
            job = self._job(connection, job_id)
            if job['state'] != 'running':
                raise AIJobError('job_not_running')
            existing = connection.execute("""SELECT e.payload FROM events e JOIN jobs j ON j.id=e.job_id
                WHERE j.session_id=? AND e.kind='result_set' AND json_extract(e.payload,'$.id')=?""",
                (job['session_id'], result_set.id)).fetchone()
            if existing:
                if existing['payload'] != encoded:
                    raise AIJobError('immutable_result_set')
                return
            connection.execute('INSERT INTO events(job_id,kind,payload,created) VALUES (?,?,?,?)',
                               (job_id, 'result_set', encoded, self.clock()))

    def result_sets(self, session_id, account_id):
        from services.ai_catalog import ResultSet
        from types import MappingProxyType
        with self._connection() as connection:
            self._session(connection, session_id, account_id)
            rows = connection.execute("""SELECT e.payload FROM events e JOIN jobs j ON j.id=e.job_id
                WHERE j.session_id=? AND e.kind='result_set' ORDER BY e.sequence""", (session_id,)).fetchall()
            result = {}
            for row in rows:
                value = json.loads(row['payload'])
                value['movies'] = tuple(MappingProxyType(movie) for movie in value['movies'])
                value['local_files'] = tuple(value['local_files'])
                value['library_roots'] = tuple(value['library_roots'])
                result[value['id']] = ResultSet(**value)
            return result

    def save_checkpoint(self, job_id, key, payload):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            if row['state'] != 'running':
                raise AIJobError('job_not_running')
            cursor = json.loads(row['cursor_json'])
            cursor[key] = payload
            connection.execute('UPDATE jobs SET cursor_json=?,revision=revision+1,updated=? WHERE id=?',
                               (_json(cursor), self.clock(), job_id))

    def action(self, action_id, account_id):
        with self._connection() as connection:
            action = self._action(connection, action_id)
            if action['account_id'] != account_id:
                raise AIJobError('action_account_mismatch')
            self._session(connection, action['session_id'], account_id)
            return action

    @staticmethod
    def _require_settled_actions(connection, session_id):
        if connection.execute("""SELECT 1 FROM action_receipts
            WHERE json_extract(owner_reference,'$.session_id')=? AND state IN ('uncertain','executing') LIMIT 1""",
            (session_id,)).fetchone():
            raise AIJobError('action_outcome_requires_review')

    def _save_action(self, connection, action):
        connection.execute("UPDATE action_receipts SET state=?,owner_reference=?,updated=? WHERE scope_id=? AND json_extract(owner_reference,'$.action_id')=?",
            (action['state'], _json(action), self.clock(), action['job_id'], action['action_id']))

    def claim_action(self, action_id, revision, *, confirmation=None):
        with self._connection(write=True) as connection:
            action = self._action(connection, action_id)
            self._session(connection, action['session_id'], action['account_id'])
            if 'confirmation' in action and action['confirmation'] != confirmation:
                raise AIJobError('request_key_conflict')
            # A repeated browser submission returns the authoritative receipt, never another write.
            if action['state'] == 'completed':
                return dict(action, already_completed=True)
            if action['state'] != 'prepared':
                raise AIJobError('action_outcome_requires_review')
            self._require_settled_actions(connection, action['session_id'])
            job = self._job(connection, action['job_id'])
            if job['state'] in ('cancelled', 'interrupted'):
                raise AIJobError('action_cancelled')
            if action['revision'] != revision or action['expires'] <= self.clock():
                raise AIJobError('stale_action_revision')
            receipts = [self._action(connection, identity) for identity in action['depends_on']]
            if any(row['state'] != 'completed' for row in receipts):
                raise AIJobError('action_dependency_not_completed')
            action.update(state='executing', revision=action['revision'] + 1,
                          confirmation=confirmation,
                          dependency_receipts=[{'action_id': row['action_id'], 'outcome': row['outcome']} for row in receipts])
            self._save_action(connection, action)
        return action

    def complete_action(self, action_id, revision, outcome, *, state):
        if state not in ('completed', 'failed', 'uncertain', 'partial') or not isinstance(outcome, dict):
            raise AIJobError('invalid_action_outcome', 400)
        with self._connection(write=True) as connection:
            action = self._action(connection, action_id)
            if action['state'] != 'executing' or action['revision'] != revision:
                raise AIJobError('stale_action_revision')
            action.update(state=state, outcome=outcome, revision=revision + 1)
            self._save_action(connection, action)
        return action

    def refresh_action(self, action_id, revision, payload):
        with self._connection(write=True) as connection:
            action = self._action(connection, action_id)
            if action['state'] != 'prepared' or action['revision'] != revision or action['expires'] <= self.clock():
                raise AIJobError('stale_action_revision')
            action.update(payload=payload, revision=revision + 1)
            self._save_action(connection, action)
        return action

    def cancel_action(self, action_id, revision):
        with self._connection(write=True) as connection:
            action = self._action(connection, action_id)
            if action['state'] == 'cancelled':
                return action
            if action['state'] != 'prepared' or action['revision'] != revision:
                raise AIJobError('stale_action_revision')
            action.update(state='cancelled', revision=revision + 1, outcome={'message': 'Action cancelled before execution.'})
            self._save_action(connection, action)
        self.finalize_actions(action['job_id'])
        return action

    def finalize_actions(self, job_id):
        with self._connection(write=True) as connection:
            origin = self._job(connection, job_id)
            for job in connection.execute('SELECT * FROM jobs WHERE session_id=?', (origin['session_id'],)).fetchall():
                if job['state'] in ('running', 'queued', 'cancelled', 'interrupted'):
                    continue
                actions = {row['action_id']: row for row in (json.loads(row['owner_reference']) for row in connection.execute(
                    'SELECT owner_reference FROM action_receipts WHERE scope_id=?', (job['id'],)))}
                for reference in json.loads(job['cursor_json']).get('agent', {}).get('prepared', []):
                    action = self._action(connection, reference['action_id'])
                    if action['session_id'] == origin['session_id'] and action['account_id'] == origin['account_id']:
                        actions[action['action_id']] = action
                actions = list(actions.values())
                if not actions or any(row['state'] in ('prepared', 'executing') for row in actions):
                    continue
                complete = all(row['state'] == 'completed' for row in actions) and job['coverage'] != 'partial'
                state = 'completed' if complete else 'cancelled' if all(row['state'] == 'cancelled' for row in actions) else 'partial'
                output = json.loads(job['output_json']) if job['output_json'] else {}
                output['action_receipts'] = [{'action_id': row['action_id'], 'state': row['state']} for row in actions]
                connection.execute('UPDATE jobs SET state=?,output_json=?,revision=revision+1,updated=? WHERE id=?',
                    (state, _json(output), self.clock(), job['id']))

    def reserve_inference(self, job_id, *, recovery_batch=None):
        paused = False
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            if row['state'] != 'running' or row['owner_pid'] != os.getpid():
                raise AIJobError('job_not_running')
            budgets = [row]
            request = json.loads(row['request_json'])
            cursor = json.loads(row['cursor_json'])
            bulk = 'bulk_call_budget' in request
            if bulk and cursor.get('bulk_pause_requested'):
                raise AIJobError('bulk_pause_requested')
            parent_id = request.get('parent_job_id')
            if parent_id:
                parent = self._job(connection, parent_id)
                if parent['state'] != 'running':
                    raise AIJobError('job_not_running')
                budgets.append(parent)
            limit = _inference_budget(request, cursor)
            if any(budget['run_calls'] >= limit for budget in budgets):
                paused = True
                if request.get('enrichment_run_id'):
                    state, coverage = 'partial', 'partial'
                    message = 'Automatic matching reached its request limit. Review the remaining listings in Maintenance.'
                else:
                    state, coverage = 'paused_budget', None
                    message = ('ChatGPT call budget reached. Add calls to resume.' if bulk else
                               'Inference budget reached; Continue starts the next run.')
                for budget in budgets:
                    connection.execute("""UPDATE jobs SET state=?,coverage=coalesce(?,coverage),
                        revision=revision+1,message=?,updated=? WHERE id=?""",
                        (state, coverage, message, self.clock(), budget['id']))
                    self._clear_progress(budget['id'])
            else:
                if recovery_batch is not None:
                    work = cursor.get('bulk_work', {})
                    recovery = work.get('recovery', {})
                    indices = [entry['index'] for entry in recovery_batch]
                    if (not request.get('bulk_recovery_protocol_hash') or recovery.get('in_flight') or
                            not indices or len(indices) != len(set(indices)) or
                            recovery.get('pending', [])[:len(indices)] != indices):
                        raise AIJobError('invalid_recovery_admission')
                    del recovery['pending'][:len(indices)]
                    recovery['in_flight'] = recovery_batch
                    recovery['requests'] += 1
                    recovery['admitted'] += len(indices)
                    work['phase'] = 'recovery_comparing'
                    self._save_bulk_cursor(connection, job_id, cursor)
                for budget in budgets:
                    connection.execute('UPDATE jobs SET run_calls=run_calls+1,revision=revision+1,updated=? WHERE id=?',
                                       (self.clock(), budget['id']))
        if paused:
            raise AIJobError('paused_budget')

    def add_results(self, job_id, results, *, cursor=None, limit_to_target=False, bulk_work=None,
                    replace_bulk_results=False, settle_cancelled=False, recheck_work=None, web_work=None):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            if row['state'] != 'running' and not (settle_cancelled and row['state'] == 'cancelled' and
                    all(result['card']['outcome'] != 'verified' for result in results)):
                raise AIJobError('job_not_running')
            checkpoint = json.loads(row['cursor_json'])
            if bulk_work is not None:
                counts = checkpoint.setdefault('bulk_counts', dict.fromkeys(BULK_OUTCOMES, 0))
                checkpoint['bulk_work'] = bulk_work
                if recheck_work is not None:
                    checkpoint['bulk_search_recheck'] = recheck_work
                if web_work is not None:
                    checkpoint['bulk_web_research'] = web_work
                checkpoint['checkpoint_at'] = self.clock()
                position = accepted = sum(counts.values())
                request = json.loads(row['request_json'])
            else:
                request = json.loads(row['request_json'])
                accepted = connection.execute('SELECT count(*) FROM result_items WHERE job_id=?', (job_id,)).fetchone()[0]
                position = connection.execute('SELECT COALESCE(MAX(position),-1)+1 FROM result_items WHERE job_id=?', (job_id,)).fetchone()[0]
            for result in results:
                if limit_to_target and row['target'] is not None and (len(str(accepted)), str(accepted)) >= (len(row['target']), row['target']):
                    break
                domain, identity, card = result['domain'], result['identity'], result['card']
                if not isinstance(identity, str) or not identity or not isinstance(domain, str) or not domain or not isinstance(card, dict):
                    raise AIJobError('invalid_result_identity', 400)
                if row['feature'] == 'F1' and not request.get('include_previous', False):
                    prior = connection.execute('''SELECT 1 FROM result_items r JOIN jobs j ON j.id=r.job_id
                        WHERE j.session_id=? AND r.domain=? AND r.identity=? LIMIT 1''', (row['session_id'], domain, identity)).fetchone()
                    if prior:
                        continue
                if replace_bulk_results or recheck_work is not None or web_work is not None:
                    previous = connection.execute('SELECT payload,position FROM result_items WHERE job_id=? AND domain=? AND identity=?',
                                                  (job_id, domain, identity)).fetchone()
                    if not previous:
                        raise AIJobError('missing_first_pass_result')
                    previous_position, previous = previous['position'], json.loads(previous['payload'])
                    followup = recheck_work is not None or web_work is not None
                    allowed_apply_states = (None, '', 'stale') if followup else (None, '')
                    if previous.get('apply_state') not in allowed_apply_states or previous.get('evidence', {}).get('recovery'):
                        raise AIJobError('recovery_already_settled')
                    if followup and previous.get('classification_apply_state') == 'applied':
                        card = {**card, 'classification_apply_state': 'applied',
                                'classification_previous_category': previous.get(
                                    'classification_previous_category', previous.get('previous_category'))}
                    connection.execute('UPDATE result_items SET payload=? WHERE job_id=? AND domain=? AND identity=?',
                                       (_json(card), job_id, domain, identity))
                    counts[previous['outcome']] -= 1
                    counts[card['outcome']] += 1
                    if web_work is None or card['outcome'] == 'verified':
                        self._track_bulk_automatic(checkpoint, card, previous_position)
                    continue
                inserted = connection.execute('INSERT OR IGNORE INTO result_items VALUES (?,?,?,?,?)',
                                               (job_id, domain, identity, position, _json(card)))
                if inserted.rowcount:
                    position += 1
                    accepted += 1
                    if bulk_work is not None:
                        counts[card['outcome']] += 1
                        self._track_bulk_automatic(checkpoint, card, position - 1)
            connection.execute('UPDATE jobs SET revision=revision+1,cursor_json=?,updated=? WHERE id=?',
                (_json(cursor if cursor is not None else checkpoint), self.clock(), job_id))
        if bulk_work is not None:
            return None
        return self.snapshot(job_id)

    @staticmethod
    def _track_bulk_automatic(checkpoint, card, position):
        if card.get('bulk_automatic') and card['outcome'] == 'verified':
            prefix = 'bulk_automatic'
        elif card.get('classification_automatic') and not card.get('classification_apply_state'):
            prefix = 'bulk_classification'
        else:
            return
        checkpoint[f'{prefix}_pending'] = checkpoint.get(f'{prefix}_pending', 0) + 1
        first, last = checkpoint.get(f'{prefix}_range', (position, position))
        checkpoint[f'{prefix}_range'] = [min(first, position), max(last, position)]

    def bulk_control(self, job_id):
        with self._connection() as connection:
            row = connection.execute("""SELECT state, json_extract(cursor_json,'$.bulk_pause_requested')
                FROM jobs WHERE id=?""", (job_id,)).fetchone()
        return row['state'], bool(row[1])

    def inference_evidence_scopes(self, job_id):
        with self._connection() as connection:
            row = self._job(connection, job_id)
            if 'bulk_call_budget' in json.loads(row['request_json']):
                return ['iptv_titles']
            session = self._session(connection, row['session_id'], row['account_id'])
            return json.loads(session['constraints_json']).get('evidence_scopes', [])

    def request_bulk_pause(self, job_id, run_number):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            waiting = row['state'] == 'paused' and cursor.get('bulk_wait_reason') == 'chatgpt_reconnect'
            if ('bulk_call_budget' not in json.loads(row['request_json']) or type(run_number) is not int
                    or run_number != cursor.get('run_number', 0) or (row['state'] not in ('queued', 'running') and not waiting)):
                raise AIJobError('stale_or_unpausable_job')
            state = row['state']
            message = 'Pausing at the next checkpoint.'
            if state == 'queued' or waiting:
                state, message = 'paused', 'Paused by request.'
                cursor.pop('bulk_wait_reason', None)
                cursor.pop('bulk_handoff_blocker', None)
            else:
                cursor['bulk_pause_requested'] = True
            connection.execute('UPDATE jobs SET state=?,cursor_json=?,message=?,revision=revision+1,updated=? WHERE id=?',
                               (state, _json(cursor), message, self.clock(), job_id))
        return self.snapshot(job_id)

    def is_cancelled(self, job_id):
        with self._connection() as connection:
            row = self._job(connection, job_id)
            parent = json.loads(row['request_json']).get('parent_job_id')
            return row['state'] not in ('running', 'queued') or (parent is not None and
                self._job(connection, parent)['state'] not in ('running', 'queued'))

    def origin_jobs(self, job_id):
        with self._connection() as connection:
            identities = [row['id'] for row in connection.execute(
                "SELECT id FROM jobs WHERE json_extract(request_json,'$.origin_control_job_id')=?", (job_id,))]
        return [self.snapshot(identity) for identity in identities]

    def record_job_turn(self, job_id):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            if not cursor.get('turn_recorded'):
                session = self._session(connection, row['session_id'], row['account_id'])
                turns = json.loads(session['turns'])
                turns.append({'role': 'user', 'content': json.loads(row['request_json'])['prompt']})
                durable = json.loads(session['constraints_json'])
                durable.setdefault('initial_request', turns[0]['content'])
                connection.execute('UPDATE sessions SET turns=?,constraints_json=?,updated=? WHERE id=?',
                    (_json(turns[-20:]), _json(durable), self.clock(), session['id']))
                cursor['turn_recorded'] = True
                connection.execute('UPDATE jobs SET cursor_json=?,revision=revision+1 WHERE id=?', (_json(cursor), job_id))

    def fix_scope(self, job_id, scope, *, target=None):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            if row['state'] != 'running':
                raise AIJobError('job_not_running')
            cursor = json.loads(row['cursor_json'])
            target = canonical_count(target) if target is not None else row['target']
            if cursor.get('scope_fixed') and (cursor.get('scope') != scope or target != row['target']):
                raise AIJobError('scope_changed_during_operation')
            if cursor.get('scope_fixed'):
                return self.snapshot(job_id)
            cursor.update(scope_fixed=True, scope=scope)
            connection.execute('UPDATE jobs SET target=?,cursor_json=?,revision=revision+1,updated=? WHERE id=?',
                               (target, _json(cursor), self.clock(), job_id))
        return self.snapshot(job_id)

    def update_constraints(self, session_id, account_id, updates):
        with self._connection(write=True) as connection:
            row = self._session(connection, session_id, account_id)
            durable = json.loads(row['constraints_json'])
            durable.update(updates)
            connection.execute('UPDATE sessions SET constraints_json=?,updated=? WHERE id=?',
                               (_json(durable), self.clock(), session_id))

    def _mark_evidence(self, connection, session_id, account_id, scope):
        if scope not in ('iptv_titles', 'movie_identity_hints'):
            raise AIJobError('unknown_evidence_scope', 400)
        row = self._session(connection, session_id, account_id)
        durable = json.loads(row['constraints_json'])
        durable['evidence_scopes'] = sorted(set(durable.get('evidence_scopes', [])) | {scope})
        connection.execute('UPDATE sessions SET constraints_json=?,updated=? WHERE id=?',
                           (_json(durable), self.clock(), session_id))

    def mark_evidence_scope(self, session_id, account_id, scope):
        with self._connection(write=True) as connection:
            self._mark_evidence(connection, session_id, account_id, scope)

    def result_seen(self, session_id, domain, identity):
        with self._connection() as connection:
            return connection.execute('''SELECT 1 FROM result_items r JOIN jobs j ON j.id=r.job_id
                WHERE j.session_id=? AND r.domain=? AND r.identity=? LIMIT 1''', (session_id, domain, identity)).fetchone() is not None

    def recent_results(self, job_id, limit=20):
        with self._connection() as connection:
            return [json.loads(row['payload']) for row in connection.execute(
                'SELECT payload FROM result_items WHERE job_id=? ORDER BY position DESC LIMIT ?', (job_id, limit)).fetchall()][::-1]

    def finish(self, job_id, state, *, coverage='unknown', message='', output=None, run_number=None):
        if state not in STATES or coverage not in COVERAGE:
            raise AIJobError('invalid_job_state', 400)
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            cursor = json.loads(row['cursor_json'])
            if (row['state'] in ('cancelled', 'paused', 'paused_budget', 'interrupted')
                    or (run_number is not None and cursor.get('run_number', 0) != run_number)):
                return self.snapshot(job_id)
            request = json.loads(row['request_json'])
            if state == 'failed' and message == 'account_disconnected' and request.get('enrichment_run_id'):
                # Another worker can observe cleared credentials before the disconnect callback
                # reaches this job. A deliberate sign-out cancels this wait in either order.
                state, coverage, message = 'paused', 'partial', _pause_disconnected_handoff(cursor)
            if state == 'completed' and cursor.get('bulk_pause_requested'):
                state, coverage, message = 'paused', 'partial', 'Paused by request.'
            if state == 'completed' and (cursor.get('bulk_automatic_pending') or cursor.get('bulk_classification_pending')):
                state, coverage, message = 'interrupted', 'partial', 'Some results still need to be applied.'
            now = self.clock()
            if state == 'completed' and 'bulk_call_budget' in request:
                if cursor.get('bulk_web_research', {}).get('active'):
                    cursor['bulk_web_research'].update(active=False, state='completed')
                else:
                    cursor['completed_at'] = now
            connection.execute('UPDATE jobs SET state=?,coverage=?,message=?,output_json=?,cursor_json=?,revision=revision+1,updated=? WHERE id=?',
                               (state, coverage, message, _json(output) if output is not None else None, _json(cursor), now, job_id))
        self._clear_progress(job_id)
        return self.snapshot(job_id)

    def cancel(self, job_id, revision, *, run_number=None):
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            # Progress advances revisions while a request is in flight. Cancellation
            # may target that run, but must never cancel a later explicit Continue.
            cursor = json.loads(row['cursor_json'])
            same_run = type(run_number) is int and run_number >= 0 and cursor.get('run_number', 0) == run_number
            if (run_number is not None and not same_run) or (run_number is None and row['revision'] != revision):
                raise AIJobError('stale_job_revision')
            if row['state'] not in ('completed', 'cancelled'):
                message = '' if 'bulk_call_budget' in json.loads(row['request_json']) else row['message']
                if cursor.get('bulk_web_research', {}).get('active'):
                    cursor['bulk_web_research'].update(active=False, state='cancelled')
                connection.execute("UPDATE jobs SET state='cancelled',message=?,cursor_json=?,revision=revision+1,updated=? WHERE id=?",
                                   (message, _json(cursor), self.clock(), job_id))
                self._cancel_prepared_actions(connection, job_id=job_id, message='Future work cancelled before execution.')
        self.finalize_actions(job_id)
        self._clear_progress(job_id)
        return self.snapshot(job_id)

    def continue_job(self, job_id, revision, request_key, *, extra_calls=None, refresh_catalog=None,
                     recheck_search_limits=False, reconnect_account_id=None, web_research_resume=False):
        if not isinstance(request_key, str) or not 1 <= len(request_key) <= 160:
            raise AIJobError('invalid_request_key', 400)
        with self._connection(write=True) as connection:
            row = self._job(connection, job_id)
            request = json.loads(row['request_json'])
            bulk = 'bulk_call_budget' in request
            cursor = json.loads(row['cursor_json'])
            web_active = bool(cursor.get('bulk_web_research', {}).get('active'))
            if (web_active != web_research_resume or
                    web_active and (reconnect_account_id or recheck_search_limits or extra_calls not in (None, 0))):
                raise AIJobError('web_research_manual_resume_required')
            waiting = row['state'] == 'paused' and cursor.get('bulk_wait_reason') == 'chatgpt_reconnect'
            if reconnect_account_id is not None and (not waiting or not request.get('enrichment_run_id')
                    or row['account_id'] != reconnect_account_id or extra_calls not in (0, None)):
                raise AIJobError('reconnect_not_authorized')
            if not bulk:
                if extra_calls is not None:
                    raise AIJobError('invalid_bulk_budget', 400)
                self._session(connection, row['session_id'], row['account_id'])
            if connection.execute("SELECT 1 FROM action_receipts WHERE scope_id=? AND state IN ('uncertain','executing') LIMIT 1", (job_id,)).fetchone():
                raise AIJobError('mutation_outcome_requires_review')
            if row['last_continue_key'] == request_key:
                return self.snapshot(job_id)
            interrupted = (row['state'] == 'running' or (bulk and row['state'] == 'queued')) and (
                row['owner_pid'] is not None and not self.process_alive(row['owner_pid']))
            resumable = ('paused', 'paused_budget', 'interrupted') if bulk else ('paused_budget', 'partial', 'failed', 'interrupted')
            refresh_catalog = refresh_catalog if supports_bulk_catalog_resume(request) else None
            start_recheck = recheck_search_limits and row['state'] == 'completed' and bool(refresh_catalog)
            stale_failure = bool(refresh_catalog and _stale_catalog_failure(row['state'], row['message']))
            if row['revision'] != revision or (row['state'] not in resumable and not interrupted and not stale_failure and not start_recheck):
                raise AIJobError('stale_or_unresumable_job')
            if recheck_search_limits and not start_recheck:
                raise AIJobError('stale_or_unresumable_job')
            calls = 0
            message = row['message']
            if bulk:
                if stale_failure or start_recheck or request.get('enrichment_run_id') or web_active:
                    selection = json.loads(row['selection_json'])
                    self._guard_bulk_slot(connection, row['account_id'], selection['domain_id'], except_id=job_id)
                apply = self._observed_bulk_apply(cursor)
                if not (request.get('bulk_auto_apply') and apply and apply.get('automatic') and
                        apply['state'] == 'interrupted'):
                    self._guard_bulk_apply(cursor)
                extra_calls = 0 if extra_calls is None else extra_calls
                limit = _inference_budget(request, cursor)
                if (type(extra_calls) is not int or not 0 <= extra_calls <= BULK_MAX_CALLS - limit
                        or (row['state'] == 'paused_budget' and not extra_calls)):
                    raise AIJobError('invalid_bulk_budget', 400)
                if 'titles_per_request' in request:
                    offered = bulk_extra_calls(request, cursor) if row['state'] == 'paused_budget' else 0
                    if extra_calls != offered:
                        raise AIJobError('stale_bulk_allowance')
                if refresh_catalog:
                    self._refresh_bulk_catalog(connection, job_id, request, cursor, apply,
                                               stale_failure, refresh_catalog)
                if start_recheck:
                    keys = [item[0] for item in connection.execute(f"""SELECT identity FROM result_items
                        WHERE job_id=? AND domain='iptv' AND {_SEARCH_RECHECK} ORDER BY position""",
                        (job_id, *_SEARCH_LIMIT_MESSAGES))]
                    if not keys:
                        raise AIJobError('no_search_recheck_candidates')
                    cursor['bulk_search_recheck'] = {'keys': keys, 'processed': 0, 'verified': 0}
                cursor['bulk_budget'] = limit + extra_calls
                cursor.pop('bulk_pause_requested', None)
                cursor.pop('bulk_wait_reason', None)
                cursor.pop('bulk_handoff_blocker', None)
                calls, message = row['run_calls'], ''
            cursor['run_number'] = cursor.get('run_number', 0) + 1
            connection.execute("UPDATE jobs SET state='queued',run_calls=?,message=?,owner_pid=?,last_continue_key=?,cursor_json=?,revision=revision+1,updated=? WHERE id=?",
                               (calls, message, os.getpid() if bulk else None, request_key, _json(cursor), self.clock(), job_id))
            connection.execute('UPDATE sessions SET updated=? WHERE id=?', (self.clock(), row['session_id']))
        return self.snapshot(job_id)

    def _refresh_bulk_catalog(self, connection, job_id, request, cursor, apply, stale_failure, refresh_catalog):
        selection = request['selection_snapshot']
        bound_generation = bulk_catalog_generation({'request': request, 'cursor': cursor})
        finished = {row[0] for row in connection.execute(
            "SELECT identity FROM result_items WHERE job_id=? AND domain='iptv'", (job_id,))}
        remaining = [key for key in selection['source_keys'] if key not in finished]
        if stale_failure and not (remaining or cursor.get('bulk_automatic_pending') or
                                  cursor.get('bulk_classification_pending') or _unfinished_search_recheck(cursor)):
            raise AIJobError('stale_or_unresumable_job')
        receipt_rows = {}
        if apply and apply['state'] in ('interrupted', 'stale'):
            predicate = _bulk_apply_predicate(apply['scope'])
            receipt_rows = {row[0]: bool(row[1]) for row in connection.execute(f"""SELECT identity,
                json_extract(payload,'$.bulk_automatic') FROM result_items
                WHERE job_id=? AND domain='iptv' AND position<=? AND ({predicate})
                AND coalesce(json_extract(payload,'$.apply_id'),'')<>?""",
                (job_id, apply['cutoff'], apply['id']))}
        generation, eligible, receipts = refresh_catalog(remaining, selection.get('filters', {}),
                                                         apply['id'] if receipt_rows else None, list(receipt_rows))
        skipped = [key for key in remaining if key not in eligible]
        if generation == bound_generation and not stale_failure:
            if request.get('enrichment_run_id') and skipped:
                self._refresh_bulk_work(connection, job_id, request, cursor, finished, remaining, skipped, generation)
            return
        if receipts:
            self._record_bulk_apply_outcomes(connection, job_id, cursor, apply,
                (({'source_key': key, 'bulk_automatic': receipt_rows[key]}, 'applied', '', False)
                 for key in receipts), advance=False)
        if apply and apply['state'] in ('interrupted', 'stale'):
            apply.update(state='stale', reason='The catalog changed. Any unapplied proposals need a fresh review.')
            cursor['bulk_apply'] = apply

        # A saved result belongs to its earlier catalogue. Only its receipt may cross the fence.
        connection.execute(f"""UPDATE result_items SET payload=json_set(payload,'$.classification_apply_state','stale',
            '$.classification_apply_reason','The provider catalog changed. Review this source again before applying.')
            WHERE job_id=? AND domain='iptv' AND ({_AUTOMATIC_CATEGORY_PENDING})""", (job_id,))
        connection.execute(f"""UPDATE result_items SET payload=json_set(payload,'$.apply_state','stale',
            '$.apply_reason','The provider catalog changed. Review this source again before applying.',
            '$.apply_retryable',json('false')) WHERE job_id=? AND domain='iptv'
            AND (({_BULK_REVIEW['pending_matches']}) OR ({_RETRYABLE_WRITE})
                 OR ({_CLASSIFICATION_PENDING}))""", (job_id,))
        connection.execute(f"""UPDATE result_items SET payload=json_set(payload,'$.catalog_stale',json('true'))
            WHERE job_id=? AND domain='iptv' AND {_APPLY_STATE}<>'applied'
              AND coalesce(json_extract(payload,'$.catalog_stale'),0)=0""", (job_id,))
        for prefix in ('bulk_automatic', 'bulk_classification'):
            pending = cursor.pop(f'{prefix}_pending', 0)
            cursor.pop(f'{prefix}_range', None)
            if pending:
                counts = cursor.setdefault(f'{prefix}_counts', dict.fromkeys(('applied', 'locked', 'skipped', 'failed'), 0))
                counts['skipped'] += pending

        self._refresh_bulk_work(connection, job_id, request, cursor, finished, remaining, skipped, generation)

    def _refresh_bulk_work(self, connection, job_id, request, cursor, finished, remaining, skipped, generation):
        counts = cursor.setdefault('bulk_counts', dict.fromkeys(BULK_OUTCOMES, 0))
        reason = 'This source is no longer eligible in the refreshed selection.'
        connection.executemany('INSERT INTO result_items VALUES (?,?,?,?,?)',
            ((job_id, 'iptv', key, position, _json({'source_key': key, 'proposal_id': key, 'outcome': 'review',
                'category': 'unclassified', 'review_reason': reason, 'catalog_stale': True}))
             for position, key in enumerate(skipped, start=len(finished))))
        counts['review'] += len(skipped)
        cursor['bulk_catalog_generation'] = generation
        cursor['checkpoint_at'] = self.clock()
        work = cursor.get('bulk_work', {})
        if request.get('enrichment_run_id'):
            # The provider has revalidated the original evidence for each surviving key.
            # Only the array indices change when completed or edited listings drop out.
            cutoff = work.get('source_cutoff', 0)
            old_exclusions = {row[0] for row in connection.execute("""SELECT identity FROM result_items
                WHERE job_id=? AND domain='iptv' AND position<?""", (job_id, cutoff))} if cutoff else set()
            old_keys = [key for key in request['selection_snapshot']['source_keys'] if key not in old_exclusions]
            excluded = finished.union(skipped)
            index_map = {}
            for index, key in enumerate(old_keys):
                if key not in excluded:
                    index_map[index] = len(index_map)
            old_offset = work.get('offset', 0)
            offset = sum(index < old_offset for index in index_map)
            cursor['bulk_work'] = {**work, 'offset': offset,
                'window_end': sum(index < work.get('window_end', 0) for index in index_map),
                'answers': {str(index_map[int(i)]): answer for i, answer in work.get('answers', {}).items()
                            if int(i) in index_map},
                'pending': [[index_map[i], attempt] for i, attempt in work.get('pending', []) if i in index_map],
                'throttles': work.get('throttles', 0), 'source_cutoff': len(excluded), 'source_count': len(index_map),
                'previously_checked': work.get('previously_checked', 0) + old_offset - offset}
            return
        cursor['bulk_work'] = {'offset': 0, 'pending': [], 'answers': {}, 'throttles': 0,
            'source_cutoff': len(finished) + len(skipped), 'source_count': len(remaining) - len(skipped),
            'previously_checked': len(finished), 'first_pass_resolved': work.get('first_pass_resolved', 0)}

    def session(self, session_id, account_id):
        with self._connection() as connection:
            row = self._session(connection, session_id, account_id)
            return {'id': row['id'], 'turns': json.loads(row['turns']), 'constraints': json.loads(row['constraints_json'])}

    def append_turn(self, session_id, account_id, turn, *, constraints=None):
        if not isinstance(turn, dict) or turn.get('role') not in ('user', 'assistant') or not isinstance(turn.get('content'), str):
            raise AIJobError('invalid_turn', 400)
        with self._connection(write=True) as connection:
            row = self._session(connection, session_id, account_id)
            durable = json.loads(row['constraints_json'])
            if constraints:
                durable.update(constraints)
            turns = (json.loads(row['turns']) + [turn])[-20:]
            connection.execute('UPDATE sessions SET turns=?,constraints_json=?,updated=? WHERE id=?',
                               (_json(turns), _json(durable), self.clock(), session_id))

    def acquire_inference_slot(self, job_id, cancel=None):
        if cancel is not None and cancel.is_set():
            raise AIJobError('cancelled')
        with self._connection(write=True) as connection:
            now = self.clock()
            for row in connection.execute('SELECT id,owner_pid FROM inference_leases WHERE expires<?', (now,)).fetchall():
                if not self.process_alive(row['owner_pid']):
                    connection.execute('DELETE FROM inference_leases WHERE id=?', (row['id'],))
            if connection.execute('SELECT count(*) FROM inference_leases').fetchone()[0] >= 2:
                return None
            lease_id = uuid.uuid4().hex
            connection.execute('INSERT INTO inference_leases VALUES (?,?,?,?,?)',
                               (lease_id, job_id, os.getpid(), self.owner_id, now + 240))
            return lease_id

    def release_inference_slot(self, lease_id):
        with self._connection(write=True) as connection:
            connection.execute('DELETE FROM inference_leases WHERE id=? AND owner_id=?', (lease_id, self.owner_id))

    @contextmanager
    def inference_slot(self, job_id, cancel):
        deadline = time.monotonic() + 180
        lease = None
        while lease is None:
            lease = self.acquire_inference_slot(job_id, cancel)
            if lease is None:
                if time.monotonic() >= deadline:
                    raise AIJobError('inference_busy')
                if cancel.wait(0.1):
                    raise AIJobError('cancelled')
        try:
            yield
        finally:
            self.release_inference_slot(lease)

    def disconnect(self, account_id, reason='signed_out'):
        if not self.path.is_file():
            return
        with self._connection(write=True) as connection:
            renewal = reason in ('invalid_grant', 'invalid_token', 'account_identity_mismatch')
            now = self.clock()
            renewable_job = f"({_ENRICHMENT_JOB} OR {_ACTIVE_WEB_RESEARCH})"
            if renewal:
                for row in connection.execute(f"""SELECT id,state,owner_pid,cursor_json FROM jobs WHERE
                        account_id=? AND {renewable_job} AND state IN ('queued','running')""", (account_id,)).fetchall():
                    if self._observed_state(row, bulk=True) == 'interrupted':
                        continue
                    cursor = json.loads(row['cursor_json'])
                    message = _pause_disconnected_handoff(cursor)
                    connection.execute("""UPDATE jobs SET state='paused',coverage='partial',cursor_json=?,
                        message=?,revision=revision+1,updated=? WHERE id=?""", (_json(cursor), message, now, row['id']))
            existing_active = """state IN ('queued','running','paused','paused_budget','awaiting_clarification','awaiting_confirmation')"""
            eligible = (f"({existing_active} AND NOT {renewable_job})" if renewal else
                        f"({existing_active} OR (state='interrupted' AND {renewable_job}))")
            connection.execute(f"""UPDATE jobs SET state='cancelled',message='Account disconnected',
                cursor_json=json_remove(CASE WHEN {_ACTIVE_WEB_RESEARCH}
                    THEN json_set(cursor_json,'$.bulk_web_research.active',json('false'),'$.bulk_web_research.state','cancelled')
                    ELSE cursor_json END,'$.bulk_wait_reason','$.bulk_handoff_blocker'),revision=revision+1,updated=?
                WHERE account_id=? AND {eligible}""", (now, account_id))
            self._cancel_prepared_actions(connection, account_id=account_id, message='Account disconnected.')
        with self._progress_lock:
            for identity, entry in list(self._progress.items()):
                if entry['account_id'] == account_id:
                    self._progress.pop(identity, None)

    def _cancel_prepared_actions(self, connection, *, message, job_id=None, account_id=None):
        query, parameters = "SELECT owner_reference FROM action_receipts WHERE state='prepared'", []
        if job_id is not None:
            query += ' AND scope_id=?'
            parameters.append(job_id)
        if account_id is not None:
            query += " AND json_extract(owner_reference,'$.account_id')=?"
            parameters.append(account_id)
        for row in connection.execute(query, parameters).fetchall():
            action = json.loads(row['owner_reference'])
            action.update(state='cancelled', revision=action['revision'] + 1, outcome={'message': message})
            self._save_action(connection, action)


class AIJobService:
    """Dispatch only. Persistent claims, budgets and domain behavior have their owners."""
    def __init__(self, store, handlers=None, *, cancel_handlers=None, reconcile_bulk_cancel=None):
        self.store, self.handlers = store, dict(handlers or {})
        self.cancel_handlers = dict(cancel_handlers or {})
        self.reconcile_bulk_cancel = reconcile_bulk_cancel
        self._lock = threading.RLock()
        self._active = {}
        self._executor = None
        self._bulk_executor = None
        self._apply_executor = None
        self._apply_serialization = threading.Lock()
        self._apply_shutdown = threading.Event()
        self._closing = False

    def start_bulk_apply(self, job_id, apply_id, handler):
        from concurrent.futures import ThreadPoolExecutor
        with self._lock:
            if self._closing:
                self.store.checkpoint_bulk_apply(job_id, apply_id, state='interrupted', reason='CP is shutting down.')
                return
            if self._apply_executor is None:
                self._apply_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='cp-iptv-apply')
            def execute():
                try:
                    return self.serialize_bulk_apply(lambda: handler(self._apply_shutdown.is_set))
                except Exception:
                    return self.store.checkpoint_bulk_apply(job_id, apply_id, state='interrupted',
                        reason='Apply stopped unexpectedly. Resume to reconcile saved catalogue writes.')
            future = self._apply_executor.submit(execute)
            future.add_done_callback(lambda result: self._apply_done(job_id, apply_id, result))
            return future

    def serialize_bulk_apply(self, operation):
        with self._apply_serialization:
            return operation()

    def _apply_done(self, job_id, apply_id, future):
        if future.cancelled() or future.exception() is not None:
            self.store.checkpoint_bulk_apply(job_id, apply_id, state='interrupted',
                reason='Apply stopped unexpectedly. Resume Apply to reconcile saved catalog writes.')

    def start(self, job_id):
        with self._lock:
            job = self.store.snapshot(job_id)
            if self._closing or job['state'] != 'queued' or job_id in self._active:
                return job
            handler = self.handlers.get(job['feature'])
            if handler is None:
                raise AIJobError('feature_not_implemented')
            from concurrent.futures import ThreadPoolExecutor
            if 'bulk_call_budget' in job['request']:
                if self._bulk_executor is None:
                    self._bulk_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='cp-iptv-bulk')
                executor = self._bulk_executor
            else:
                if self._executor is None:
                    self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='cp-gpt-job')
                executor = self._executor
            run_number = job['cursor'].get('run_number', 0)
            if job['request'].get('enrichment_run_id') or job['cursor'].get('bulk_web_research', {}).get('active'):
                future = executor.submit(self.store.run_enrichment_handler, handler, job_id, run_number)
            else:
                future = executor.submit(handler, job_id)
            self._active[job_id] = future
            future.add_done_callback(lambda completed: self._done(job_id, run_number, completed))
            return job

    def _done(self, job_id, run_number, future):
        with self._lock:
            self._active.pop(job_id, None)
            if not future.cancelled() and future.exception() is not None:
                self.store.finish(job_id, 'failed', message='ai_job_failed', run_number=run_number)
            operation = self.store.snapshot(job_id)
            if not future.cancelled() and operation['cursor'].get('run_number', 0) > run_number:
                # Resume can queue the next run while the previous worker is returning.
                self.start(job_id)
        self._reconcile_cancelled_bulk(operation)

    def _reconcile_cancelled_bulk(self, operation):
        if (self.reconcile_bulk_cancel and operation['state'] == 'cancelled' and
                operation['request'].get('bulk_auto_apply')):
            return self.serialize_bulk_apply(lambda: self.reconcile_bulk_cancel(self.store.snapshot(operation['id'])))
        return operation

    def cancel(self, job_id, revision, *, run_number=None):
        with self._lock:
            operation = self.store.cancel(job_id, revision, run_number=run_number)
            inactive = job_id not in self._active
        if inactive:
            operation = self._reconcile_cancelled_bulk(operation)
        handler = self.cancel_handlers.get(operation['feature'])
        if handler is not None and operation['state'] == 'cancelled':
            handler(operation)
        return operation

    def close(self):
        with self._lock:
            self._closing = True
            self._apply_shutdown.set()
            active = list(self._active)
        for job_id in active:
            operation = self.store.snapshot(job_id)
            if operation['state'] in ('queued', 'running'):
                self.store.finish(job_id, 'interrupted', message='CP stopped; Continue explicitly to resume.')
        for executor in (self._executor, self._bulk_executor, self._apply_executor):
            if executor:
                executor.shutdown(wait=True, cancel_futures=True)
