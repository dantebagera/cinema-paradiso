"""Public movie discovery. The verifier determines every published row and playback action."""
import json
import re
import time
from functools import partial
from urllib.error import HTTPError

from services.ai_jobs import AIJobError
from services.ai_provider import AIProviderError, AISelection
from services.chatgpt_recommendations import JobCancellation
from services.chatgpt_search_sources import read_search_response
from services.chatgpt_skills import load
from services.chatgpt_transport import ChatGPTError


SEARCH_SECONDS = 150
VERIFICATION_SECONDS = 25
MAX_CANDIDATES = 8


def _text(value, limit=240):
    return value.strip()[:limit] if isinstance(value, str) else ''


def public_movie_profile(raw, identity):
    if not isinstance(raw, dict) or str(raw.get('id')) != identity:
        raise ChatGPTError('movie_identity_required')
    title, original = _text(raw.get('title')), _text(raw.get('original_title'))
    if not title and not original:
        raise ChatGPTError('movie_identity_required')
    credits = raw.get('credits') or {}
    cast = [_text(row.get('name')) for row in credits.get('cast', [])[:8] if isinstance(row, dict)]
    directors = (_text(row.get('name')) for row in credits.get('crew', [])
                 if isinstance(row, dict) and row.get('job') == 'Director')
    alternatives = (_text(row.get('title')) for row in (raw.get('alternative_titles') or {}).get('titles', [])
                    if isinstance(row, dict))
    runtime = raw.get('runtime')
    date = _text(raw.get('release_date'))
    imdb = _text(raw.get('imdb_id'))
    return {'tmdb_id': identity, 'imdb_id': imdb if re.fullmatch(r'tt[0-9]+', imdb) else '',
            'title': title or original, 'original_title': original, 'original_language': _text(raw.get('original_language'), 12),
            'year': date[:4] if re.fullmatch(r'[0-9]{4}', date[:4]) else '',
            'runtime': runtime if type(runtime) is int and runtime > 0 else None,
            'cast': [name for name in cast if name], 'director': next((name for name in directors if name), ''),
            'alternative_titles': list(dict.fromkeys(name for name in alternatives if name and name not in (title, original)))[:16]}


def _cited_candidates(response):
    body, sources = read_search_response(response)
    candidates = body.get('candidates')
    if set(body) != {'candidates'} or not isinstance(candidates, list) or len(candidates) > MAX_CANDIDATES:
        raise ChatGPTError('invalid_research_result')
    urls = {}
    for row in candidates:
        if not isinstance(row, dict) or not isinstance(row.get('url'), str):
            raise ChatGPTError('invalid_research_result')
        url = row['url']
        if url in sources and url.startswith('https://'):
            urls[url] = {'url': url}
    return list(urls.values())


class MovieStreamSearchJob:
    def __init__(self, store, transport_factory, details, *, check_permission, verify, fetch):
        self.store, self.transport_factory, self.details = store, transport_factory, details
        self.check_permission, self.verify, self.fetch = check_permission, verify, fetch

    def run(self, job_id):
        job = self.store.snapshot(job_id)
        if job['state'] != 'queued':
            return job
        try:
            job = self.store.start_run(job_id, job['revision'])
        except AIJobError as error:
            if error.code == 'stale_job_revision':
                return self.store.snapshot(job_id)
            raise
        deadline = time.monotonic() + SEARCH_SECONDS
        cancel = JobCancellation(self.store, job_id, deadline=deadline)
        try:
            selection = AISelection(**job['selection'])
            skill = load('F7')
            if selection.feature != 'F7' or selection.skill_hash != skill['hash']:
                raise ChatGPTError('skill_changed')
            self.check_permission(selection)
            identity = job['request']['tmdb_id']
            if selection.domain_id != identity:
                raise ChatGPTError('movie_identity_required')
            try:
                raw = self.details(identity)
            except HTTPError as error:
                code = 'movie_identity_required' if error.code == 404 else 'movie_metadata_unavailable'
                raise ChatGPTError(code) from error
            except Exception as error:
                raise ChatGPTError('movie_metadata_unavailable') from error
            movie = public_movie_profile(raw, identity)
            transport = self.transport_factory(selection, job_id)
            response = transport.run(selection, instructions=skill['instructions'], tools=[], required_web_search=True,
                input_items=[{'role': 'user', 'content': json.dumps(movie, ensure_ascii=False)}],
                cancel=cancel, admit_request=lambda: self.check_permission(selection))
            candidates = _cited_candidates(response)
            self.check_permission(selection)
            verify_deadline = min(deadline, time.monotonic() + VERIFICATION_SECONDS)
            fetch = partial(self.fetch, deadline=verify_deadline, cancelled=cancel.is_set)
            rows = self.verify(movie, candidates, fetch, cancel.is_set)
            if self.store.is_cancelled(job_id):
                return self.store.snapshot(job_id)
            if time.monotonic() >= deadline:
                raise ChatGPTError('inference_deadline')
            self.check_permission(selection)
            return self.store.finish(job_id, 'completed', coverage='partial', output={'items': rows})
        except (ChatGPTError, AIProviderError, AIJobError, OSError) as error:
            if self.store.is_cancelled(job_id):
                return self.store.snapshot(job_id)
            code = 'stream_pages_unavailable' if isinstance(error, OSError) else error.code
            if time.monotonic() >= deadline:
                code = 'inference_deadline'
            return self.store.finish(job_id, 'failed', message=code)
