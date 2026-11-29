"""Validate hosted search receipts and extract the final cited JSON answer."""
import json
import re
from urllib.parse import urlsplit

from services.chatgpt_tools import model_safe
from services.chatgpt_transport import ChatGPTError


def plain_text(value, maximum):
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= maximum
            and all(char.isprintable() or char in '\u200c\u200d\u00a0' for char in value)
            and model_safe(value) == value)


def source_url(url):
    if not isinstance(url, str) or len(url) > 2048 or any(
            char.isspace() or not char.isprintable() or char == '\\' for char in url):
        return False
    try:
        parts = urlsplit(url)
        return (parts.scheme in ('http', 'https') and bool(parts.hostname) and
                parts.username is None and parts.password is None and parts.port in (None, 80, 443))
    except ValueError:
        return False


def is_tmdb_movie_page(url, movie_id):
    if not source_url(url) or type(movie_id) is not int or movie_id <= 0:
        return False
    parts = urlsplit(url)
    return (parts.hostname in ('www.themoviedb.org', 'themoviedb.org')
            and bool(re.fullmatch(rf'/movie/{movie_id}(?:-[^/]+)?/?', parts.path)))


def _search_sources(output, annotations):
    searched = False
    sources = {}
    for item in output:
        if item.get('type') != 'web_search_call' or item.get('status') != 'completed':
            continue
        action = item.get('action') or {}
        if not isinstance(action, dict):
            raise ChatGPTError('web_search_unverified')
        if action.get('type') == 'search':
            searched = True
            retrieved = action.get('sources', [])
            if not isinstance(retrieved, list):
                raise ChatGPTError('web_search_unverified')
            for source in retrieved:
                if isinstance(source, dict) and source.get('type') == 'url' and source_url(source.get('url')):
                    title = source.get('title')
                    sources[source['url']] = title if plain_text(title, 500) else sources.get(source['url'], '')
        elif action.get('type') in ('open_page', 'find_in_page') and source_url(action.get('url')):
            sources.setdefault(action['url'], '')
    if not searched:
        raise ChatGPTError('web_search_unverified')
    for annotation in annotations:
        if annotation.get('url') in sources and plain_text(annotation.get('title'), 500):
            sources[annotation['url']] = annotation['title']
    return sources


def _unique_fields(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError('Duplicate JSON field')
    return value


def _read_answer(text, annotations):
    # Native citation markers can follow the JSON. Only discard spans actually annotated by the API.
    start = len(text) - len(text.lstrip())
    try:
        body, end = json.JSONDecoder(object_pairs_hook=_unique_fields).raw_decode(text, start)
    except (ValueError, RecursionError):
        raise ChatGPTError('invalid_research_result') from None
    spans = [(row.get('start_index'), row.get('end_index')) for row in annotations]
    for left, right in sorted((a, b) for a, b in spans if type(a) is int and type(b) is int
                              and end <= a < b <= len(text)):
        if text[end:left].strip():
            break
        end = right
    if text[end:].strip() or not isinstance(body, dict):
        raise ChatGPTError('invalid_research_result')
    return body


def read_search_response(response):
    if not isinstance(response.output, (list, tuple)) or not all(isinstance(item, dict) for item in response.output):
        raise ChatGPTError('invalid_research_result')
    messages = [item for item in response.output if item.get('type') == 'message'
                and item.get('phase') in (None, 'final_answer')]
    if (len(messages) != 1 or messages[0].get('role') != 'assistant' or
            messages[0].get('status') != 'completed'):
        raise ChatGPTError('invalid_research_result')
    content = messages[0].get('content') or []
    if (not isinstance(content, list) or len(content) != 1 or not isinstance(content[0], dict)
            or content[0].get('type') != 'output_text' or not isinstance(content[0].get('text'), str)
            or not isinstance(content[0].get('annotations', []), list)):
        raise ChatGPTError('invalid_research_result')
    annotations = [row for row in content[0].get('annotations') or []
                   if isinstance(row, dict) and row.get('type') == 'url_citation' and source_url(row.get('url'))]
    sources = _search_sources(response.output, annotations)
    body = _read_answer(content[0]['text'], annotations)
    return body, sources
