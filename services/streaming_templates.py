from hashlib import sha256
from itertools import product
import re
from string import Formatter
from urllib.parse import urlsplit, urlunsplit


TV_TOKENS = {'tmdb_id', 'season_number', 'episode_number'}
MOVIE_TOKENS = {'tmdb_id', 'imdb_id'}
PLAYBACK_MODES = {'embed', 'browser'}

STREAMING_PROVIDERS = (
    {
        'id': 'streamimdb',
        'label': 'StreamIMDB',
        'url_template': 'https://streamimdb.ru/embed/movie/{tmdb_id}',
        'tv_url_template': 'https://streamimdb.ru/embed/tv/{tmdb_id}/{season_number}/{episode_number}',
    },
    {
        'id': 'vsembed',
        'label': 'VSEmbed',
        'url_template': 'https://vsembed.ru/embed/movie/{tmdb_id}/',
        'tv_url_template': 'https://vsembed.ru/embed/tv/{tmdb_id}/{season_number}-{episode_number}',
    },
)

DEFAULT_STREAMING_MOVIE_TEMPLATE = STREAMING_PROVIDERS[0]['url_template']


def streaming_provider_options():
    return [dict(provider) for provider in STREAMING_PROVIDERS]


def movie_streaming_sources(enabled, template, label="Stream", streamers=None):
    if not enabled:
        return []
    sources = [{"id": provider["id"], "label": provider["label"], "url_template": provider["url_template"]}
               for provider in STREAMING_PROVIDERS]
    selected = next((source for source in sources if source["url_template"] == template), None)
    if template and selected is None:
        selected = {"id": "custom", "label": label if label and label != "Stream" else "Custom URL",
                    "url_template": template}
        sources.insert(0, selected)
    elif selected:
        sources.remove(selected)
        sources.insert(0, selected)
    used_templates = {(source['url_template'], 'embed', False) for source in sources}
    for streamer in (streamers or {}).values():
        movie = streamer.get('movie')
        if not movie:
            continue
        sandboxed = movie['mode'] == 'embed' and not streamer.get('legacy', False)
        key = (movie['template'], movie['mode'], sandboxed)
        if key not in used_templates:
            sources.append({'id': streamer['id'], 'label': streamer['label'],
                            'url_template': movie['template'], 'mode': movie['mode'], 'sandboxed': sandboxed})
            used_templates.add(key)
    return sources


def identify_streaming_provider(movie_template, tv_template=''):
    return next((provider['id'] for provider in STREAMING_PROVIDERS
                 if movie_template == provider['url_template']
                 and effective_tv_template(movie_template, tv_template) == provider['tv_url_template']), 'custom')


def validate_tv_template(template):
    template = str(template or '').strip()
    if not template:
        return ''
    if len(template) > 2048:
        raise ValueError('TV streaming template is too long')
    try:
        parsed = urlsplit(template)
        fields = [(name, spec, conversion) for _, name, spec, conversion in Formatter().parse(template) if name is not None]
    except ValueError as error:
        raise ValueError('Invalid TV streaming template') from error
    if parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username or parsed.password:
        raise ValueError('TV streaming template must be an http or https URL without credentials')
    if {field[0] for field in fields} != TV_TOKENS or any(spec or conversion for _, spec, conversion in fields):
        raise ValueError('TV streaming requires tmdb_id, season_number and episode_number placeholders')
    if '{' in parsed.netloc or '}' in parsed.netloc:
        raise ValueError('TV identifiers cannot change the streaming host')
    return template


def effective_tv_template(movie_template, tv_template=''):
    if tv_template:
        return validate_tv_template(tv_template)
    parsed = urlsplit(str(movie_template or '').strip())
    if parsed.scheme in {'https', 'http'} and not parsed.username and not parsed.password:
        for provider in STREAMING_PROVIDERS:
            movie = urlsplit(provider['url_template'])
            if parsed.hostname in {movie.hostname, f'www.{movie.hostname}'} and parsed.path.startswith('/embed/movie/'):
                return f"{parsed.scheme}://{parsed.netloc}{urlsplit(provider['tv_url_template']).path}"
    return ''


def legacy_streamer(movie, tv, label):
    if identify_streaming_provider(movie, tv) != 'custom' or not (movie or tv):
        return None
    parsed = urlsplit(movie or tv)
    tv_template = effective_tv_template(movie, tv)
    return {
        'id': 'custom', 'label': label if label != 'Stream' else 'Custom URL',
        'url': f'{parsed.scheme}://{parsed.netloc}', 'legacy': True,
        **({'movie': {'template': movie, 'mode': 'embed'}} if movie else {}),
        **({'tv': {'template': tv_template, 'mode': 'embed'}} if tv_template else {}),
    }


def _streamer_url(value, *, template=False):
    value = str(value or '').strip()
    if (not value or len(value) > 2048 or re.search(r'[\x00-\x20\x7f\\]', value)
            or (not template and ('{' in value or '}' in value))):
        raise ValueError('Enter a valid HTTP or HTTPS provider URL')
    parsed = urlsplit(value)
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username is not None
            or '{' in parsed.netloc or '}' in parsed.netloc or parsed.port == 0):
        raise ValueError('Enter an HTTP or HTTPS provider URL without credentials')
    port = parsed.port
    authority = parsed.hostname
    if ':' in authority:
        authority = f'[{authority}]'
    if port and (parsed.scheme, port) not in {('http', 80), ('https', 443)}:
        authority = f'{authority}:{port}'
    return parsed._replace(netloc=authority)


def _same_origin_url(value, origin, *, template=False):
    parsed = _streamer_url(value, template=template)
    if (parsed.scheme, parsed.netloc) != (origin.scheme, origin.netloc):
        raise ValueError('Use example links from the same site as the streamer URL')
    return parsed


def _target(raw, media):
    if not isinstance(raw, dict):
        return {}
    fields = {}
    for key in (TV_TOKENS if media == 'tv' else MOVIE_TOKENS):
        value = str(raw.get(key, '')).strip()
        if key == 'imdb_id':
            if re.fullmatch(r'tt[0-9]{7,12}', value):
                fields[key] = value
        elif re.fullmatch(r'0|[1-9][0-9]{0,9}', value) and (key == 'season_number' or value != '0'):
            fields[key] = value
    return fields


def _valid_target(target, media):
    return TV_TOKENS <= target.keys() if media == 'tv' else 'tmdb_id' in target


def _inferred_templates(example, target, media):
    route = urlunsplit(('', '', example.path, example.query, example.fragment))

    def positions(key):
        value = re.escape(target[key])
        # Match an identifier in a path or query field, including season/episode suffixes.
        pattern = rf'(?<=[/#._?&=\-])(?:[sSeE])?({value})(?![a-zA-Z0-9%])'
        return [(match.start(1), match.end(1), key) for match in re.finditer(pattern, route)]

    groups = [positions(key) for key in sorted(target)]
    choices = product(*groups) if media == 'tv' and all(len(group) <= 8 for group in groups) else (
        ((item,) for group in groups for item in group) if media == 'movie' else ()
    )
    origin = urlunsplit((example.scheme, example.netloc, '', '', ''))
    for choice in choices:
        if len({item[0] for item in choice}) != len(choice):
            continue
        candidate = route
        for start, end, key in sorted(choice, reverse=True):
            candidate = candidate[:start] + '{' + key + '}' + candidate[end:]
        yield origin + candidate


def _preview(template, first, check, expected):
    try:
        preview = template.format_map(check)
        if preview != template.format_map(first) and (not expected or preview == expected):
            return preview
    except KeyError:
        pass
    return ''


def analyze_streamer(data):
    if not isinstance(data, dict) or data.get('media') not in ('movie', 'tv'):
        raise ValueError('Choose Movies or TV episodes to analyze')
    source = _streamer_url(data.get('url'))
    origin = urlunsplit((source.scheme, source.netloc, '', '', ''))
    media = data['media']
    result = {'id': 'streamer-' + sha256(origin.encode()).hexdigest()[:24],
              'url': origin, 'label': source.hostname, 'media': media,
              'template': '', 'preview_url': ''}
    example = _same_origin_url(data.get('example_url') or source.geturl(), source)
    expected = (_same_origin_url(data['check_url'], source).geturl() if data.get('check_url') else '')
    manual = data.get('manual_template')
    if manual:
        manual = _same_origin_url(manual, source, template=True).geturl()
        tokens = set(re.findall(r'\{([a-z_]+)\}', manual))
        if re.search(r'[{}]', re.sub(r'\{[a-z_]+\}', '', manual)):
            raise ValueError('Use plain placeholders such as {tmdb_id} in the URL')
        if media == 'tv':
            validate_tv_template(manual)
        elif not tokens or not tokens <= MOVIE_TOKENS:
            raise ValueError('Movie streaming requires a TMDB or IMDb ID placeholder')
    first, check = (_target(data.get(key), media) for key in ('example', 'check'))
    identity_fields = ('tmdb_id', 'season_number', 'episode_number') if media == 'tv' else ('tmdb_id',)
    if (not _valid_target(first, media) or not _valid_target(check, media)
            or all(first[key] == check[key] for key in identity_fields)):
        return {**result, 'message': 'Choose two different titles or episodes to check the format.'}

    known = next((provider for provider in STREAMING_PROVIDERS
                  if urlsplit(provider['url_template']).netloc == source.netloc), None)
    key = 'tv_url_template' if media == 'tv' else 'url_template'
    if manual:
        templates = [manual]
    elif known:
        templates = [known[key].replace('https://', f'{source.scheme}://', 1)]
    else:
        templates = _inferred_templates(example, first, media)

    candidates = {template: url for template in templates if (url := _preview(template, first, check, expected))}
    if len(candidates) != 1:
        message = ('Several formats fit. Paste a working link for the second title.'
                   if candidates else 'No supported format matched. Check the examples or enter a format in Advanced.')
        return {**result, 'message': message}
    template, url = next(iter(candidates.items()))
    return {**result, 'template': template, 'preview_url': url,
            'message': 'Format found. Preview the second title and confirm that the correct video starts.'}
