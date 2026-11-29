"""Verify cited film listings from their public evidence, independent of model-supplied hints."""
import hashlib
import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from services.chatgpt_search_sources import is_tmdb_movie_page, source_url
from services.public_stream_page import public_https_url
from services.youtube_movies import normalized
from services.youtube_playlist import duration_seconds


_LANGUAGES = dict(pair.split("=", 1) for pair in (
    "en=English fr=French es=Spanish de=German it=Italian pt=Portuguese ru=Russian ja=Japanese "
    "ko=Korean zh=Chinese ar=Arabic hi=Hindi tr=Turkish nl=Dutch sv=Swedish pl=Polish da=Danish "
    "fi=Finnish no=Norwegian th=Thai vi=Vietnamese id=Indonesian cs=Czech hu=Hungarian ro=Romanian "
    "bn=Bengali ta=Tamil te=Telugu ur=Urdu fa=Persian he=Hebrew uk=Ukrainian el=Greek "
    "ml=Malayalam mr=Marathi kn=Kannada pa=Punjabi tl=Tagalog fil=Filipino ms=Malay "
    "is=Icelandic sw=Swahili ca=Catalan eu=Basque gl=Galician sr=Serbian hr=Croatian "
    "sk=Slovak sl=Slovenian bg=Bulgarian et=Estonian lv=Latvian lt=Lithuanian ka=Georgian"
).split())
_SHORT_FORM = re.compile(r"\b(trailers?|teaser|recaps?|clips?|review|behind the scenes|reaction|"
                         r"highlights|explained|soundtrack|part \d+ of \d+)\b", re.I)
_SHORT_DESCRIPTION = re.compile(r"^(?:(?:the|an?|official|movie|film|theatrical|exclusive|original)\s+)*"
                                r"(?:trailer|teaser|recap|clip|review|highlights|behind the scenes)\b", re.I)
_CUT = re.compile(r"\b(director.s cut|extended (?:cut|edition)|theatrical (?:cut|version)|"
                  r"restored (?:cut|version)|alternate cut)\b", re.I)
_WATCH = re.compile(r"\b(?:watch|stream|play|rent|buy)\s+(?:(?:the|this|entire|full|feature length)\s+)*"
                    r"(?:movie|film|feature|now|online)\b(?!\s+(?:review|trailer|recap|clip))|"
                    r"\b(?:regarder le film|voir le film|ver pel[ií]cula|مشاهدة الفيلم)\b", re.I)
_FULL = re.compile(r"\b(?:full (?:movie|film)|complete (?:film|movie)|film complet|película completa|فيلم كامل)\b", re.I)
_DOWNLOAD = re.compile(r"\bdownload (?:the )?(?:full|complete) (?:movie|film|feature)\b", re.I)
_BLOCKED = re.compile(r"\b(?:embedding (?:disabled|restricted|not allowed)|cannot be embedded|"
                      r"watch (?:only on|on .*? only))\b", re.I)
_UNAVAILABLE = re.compile(r"\b(?:no longer available|unavailable to (?:watch|stream)|"
                          r"not (?:currently )?available (?:to (?:watch|stream)|for streaming)|"
                          r"no (?:streaming|watch) options)\b", re.I)
_YEAR = re.compile(r"\b(?:18|19|20)\d{2}\b")
_ACCESS = {"Subscription required": r"\b(?:subscription required|requires (?:an? )?subscription)\b",
           "Sign-in required": r"\b(?:sign[ -]in required|sign in to (?:stream|watch))\b",
           "Rental required": r"\b(?:rental required|rent (?:this|the) (?:film|movie))\b"}


def _string(value, limit=2000):
    return value[:limit].strip() if isinstance(value, str) else ""


def _items(value):
    return value if isinstance(value, list) else [value]


def _typed(node, kind):
    return isinstance(node, dict) and kind in _items(node.get("@type"))


class _Listing(HTMLParser):
    """Collect visible listing text, selected structured metadata, and genuine media links."""
    _void = set("area base br col embed hr img input link meta param source track wbr".split())
    _skip = set("style noscript template nav aside footer svg".split())

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.text = []
        self.trailer_label = False
        self.trailer_description = False
        self.headings = []
        self.meta = {}
        self.nodes = []
        self.media = []
        self.iframes = []
        self.downloads = []
        self.has_player = False
        self.yt = {}

    def handle_starttag(self, tag, attrs):
        if len(self.stack) >= 128:
            raise ValueError("Listing exceeds nesting limit")
        attrs = dict(attrs)
        ignored = (bool(self.stack and self.stack[-1][1]) or tag in self._skip or "hidden" in attrs
                   or attrs.get("aria-hidden") == "true"
                   or re.search(r"(?:display\s*:\s*none|visibility\s*:\s*hidden)", attrs.get("style") or "", re.I))
        if not ignored:
            if tag == "meta":
                key = attrs.get("property") or attrs.get("itemprop") or attrs.get("name")
                if key and attrs.get("content"):
                    self.meta.setdefault(key, attrs["content"][:4000])
            if tag in ("iframe", "video"):
                self.has_player |= bool(attrs.get("src") or tag == "video")
            if tag == "iframe" and attrs.get("src"):
                self.iframes.append(attrs["src"])
            if (tag == "video" or (tag == "source" and any(entry[0] == "video" for entry in self.stack))) and attrs.get("src"):
                self.media.append(attrs["src"])
        if tag not in self._void:
            self.stack.append((tag, ignored, attrs, [] if tag in ("script", "title", "h1", "a") else None))

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                _, ignored, attrs, chunks = self.stack[i]
                del self.stack[i:]
                if not ignored and chunks:
                    value = " ".join(chunks).strip()
                    if tag == "script":
                        self._script(attrs.get("type"), value)
                    elif tag in ("h1", "title"):
                        self.headings.append((tag, value[:400]))
                    elif tag == "a" and _DOWNLOAD.search(value) and attrs.get("href"):
                        self.downloads.append(attrs["href"])
                break

    def handle_data(self, data):
        if not data.strip() or (self.stack and self.stack[-1][1]):
            return
        if not self.stack or self.stack[-1][0] not in ("script", "title"):
            self.text.append(data.strip())
            if _SHORT_DESCRIPTION.match(data.strip()):
                if any(tag in ("a", "button") for tag, *_ in self.stack):
                    self.trailer_label = True
                else:
                    self.trailer_description = True
        for _, _, _, chunks in reversed(self.stack):
            if chunks is not None:
                chunks.append(data)
                break

    def _script(self, kind, value):
        try:
            if kind == "application/ld+json":
                for node in _items(json.loads(value)):
                    if isinstance(node, dict):
                        self.nodes.extend(_items(node.get("@graph", node))[:64])
            elif not self.yt:
                match = re.search(r"\bytInitialPlayerResponse\s*=\s*", value)
                if match:
                    response = json.JSONDecoder().raw_decode(value[match.end():])[0]
                    if isinstance(response, dict):
                        self.yt = response
        except (ValueError, RecursionError):
            pass


def _matches_title(title, movie):
    names = [movie.get("title"), movie.get("original_title"),
             *_items(movie.get("titles")), *_items(movie.get("alternative_titles"))]
    title = normalized(title)
    for name in names:
        alias = normalized(_string(name))
        if not alias:
            continue
        match = re.search(r"(?:^| )" + re.escape(alias) + r"(?:$| )", title)
        if match:
            before, after = title[:match.start()].strip(), title[match.end():].strip()
            if (not before or re.fullmatch(r"(?:watch|stream|play|فيلم|مشاهدة)(?: the)?(?: full (?:film|movie))?", before)) and (
                not after or re.match(r"(?:18\d\d|19\d\d|20\d\d|full\b|online\b|complete\b|"
                                      r"director\b|extended\b|theatrical\b|فيلم\b|كامل\b)", after)
            ):
                return True
    return False


def _audio(text, structured, movie):
    names = _LANGUAGES.copy()
    for item in _items(movie.get("spoken_languages")):
        if isinstance(item, dict) and _string(item.get("iso_639_1")) and _string(item.get("english_name")):
            names[item["iso_639_1"]] = item["english_name"]
    lookup = {name.casefold(): code for code, name in names.items()}
    values = []
    denied = set()
    for value in _items(structured):
        value = _string(value.get("name") if isinstance(value, dict) else value, 60).casefold()
        code = lookup.get(value, value.partition("-")[0])
        if code in names or (re.fullmatch("[a-z]{2,3}", code) and code not in ("zxx", "und", "mul")):
            values.append(code)
    languages = "|".join(re.escape(name) for name in sorted(lookup, key=len, reverse=True))
    pattern = rf"\b(?:audio(?: tracks?| languages?)?|dubbed in|spoken language)\s*[:–-]?\s*((?:{languages})(?:\s*(?:,|/|&|\band\b)\s*(?:{languages}))*)\b|\b({languages})\s+(?:audio|dub(?:bed)?)\b"
    for match in re.finditer(pattern, text, re.I):
        words = re.split(r"\s*(?:,|/|&|\band\b)\s*", match.group(1) or match.group(2), flags=re.I)
        # Some listings use one comma-separated line for both tracks and captions.
        if re.match(r"\s+(?:subtitles?|captions?)\b", text[match.end():], re.I):
            words.pop()
        mentioned = [lookup[word.casefold()] for word in words]
        if _negated(text, match):
            denied.update(mentioned)
        else:
            values.extend(mentioned)
    codes = [code for code in dict.fromkeys(values) if code not in denied]
    original = _string(movie.get("original_language")).lower().split("-")[0]
    return ", ".join(names.get(code, code.upper()) for code in codes), (0 if original in codes else 1 if codes else 2)


def _host_id(url):
    parts = urlsplit(url)
    host = parts.hostname
    if host in ("www.youtube.com", "youtube.com", "m.youtube.com", "youtu.be"):
        value = parts.path.lstrip("/") if host == "youtu.be" else (
            parse_qs(parts.query).get("v", [""])[0] if parts.path == "/watch" else "")
        return "YouTube", value if re.fullmatch(r"[\w-]{11}", value, re.ASCII) else ""
    if host in ("dailymotion.com", "www.dailymotion.com", "dai.ly"):
        match = re.fullmatch(r"/" + ("" if host == "dai.ly" else "video/") + r"([a-zA-Z0-9]+)(?:_[^/]*)?/?", parts.path)
        return "Dailymotion", match[1] if match else ""
    return host, ""


def _dm_player(video_id, listing_embed, fetch):
    """Confirm the publisher's advertised player through Dailymotion's external oEmbed service."""
    try:
        parts = urlsplit(public_https_url(listing_embed))
        player = re.fullmatch(r"/player/([A-Za-z0-9]+)\.html", parts.path)
        if (parts.hostname != "geo.dailymotion.com" or not player
                or parse_qs(parts.query).get("video") != [video_id]):
            return ""
        canonical = f"https://www.dailymotion.com/video/{video_id}"
        expected = f"https://geo.dailymotion.com/player/{player[1]}.html?video={video_id}"
        api = "https://www.dailymotion.com/services/oembed?" + urlencode({"url": canonical, "player": player[1]})
        page = fetch(api)
        if page.url != api or page.content_type.split(";")[0] != "application/json":
            return ""
        data = json.loads(page.body)
        if isinstance(data, dict) and data.get("type") == "video" and data.get("provider_name") == "Dailymotion":
            markup = _Listing()
            markup.feed(_string(data.get("html"), 8000))
            if markup.iframes == [expected]:
                return expected
    except (OSError, ValueError, RecursionError):
        pass
    return ""


def _visible_duration(text):
    match = re.search(r"\b(?:runtime|running time|duration)\s*[:–-]?\s*"
                      r"(?:(\d{1,2})\s*(?:hours?|h)\b\s*)?(?:(\d{1,3})\s*(?:minutes?|mins?|m)\b)?", text, re.I)
    return (int(match[1] or 0) * 3600 + int(match[2] or 0) * 60) if match else 0


def _watch_offer(lines):
    # A viewing offer can stand alone without a player (a rental page or subscription gate).
    # Editorial prose such as “Where to watch the film?” is not such an offer.
    return any(_WATCH.match(phrase.strip()) for line in lines for phrase in re.split(r"[.!?\n|]", line))


def _negated(text, match):
    return bool(re.search(r"\b(?:no|not|without|lacks?)\s*$", text[max(0, match.start()-25):match.start()], re.I)
                or re.match(r"\s+(?:(?:is|are)\s+)?(?:unavailable|not (?:available|included|provided))\b",
                            text[match.end():match.end()+35], re.I))


def _mp4(url, link, fetch):
    try:
        page = fetch(public_https_url(urljoin(url, link)))
        header = page.body[:256]
        size = int.from_bytes(header[:4], "big")
        if (page.content_type.split(";")[0].lower() == "video/mp4" and 16 <= size <= len(header)
                and header[4:8] == b"ftyp"
                and any(header[i:i+4] in (b"isom", b"iso2", b"iso4", b"iso5", b"iso6", b"mp41", b"mp42",
                                           b"avc1", b"M4V ", b"dash") for i in [8, *range(16, size, 4)])):
            return public_https_url(page.url)
    except (OSError, ValueError):
        pass
    return ""


def _identity_facts(movie, movie_node, heading, text, lines):
    year = str(movie.get("year") or "")
    # Years that are part of the movie's name (e.g. 2001: A Space Odyssey) are not release evidence.
    intrinsic_years = set(_YEAR.findall(_string(movie.get("original_title")) + " " + _string(movie.get("title"))))
    title_years = set(_YEAR.findall(heading)) - intrinsic_years
    published = _string(movie_node.get("datePublished"), 10)[:4]
    declared_years = re.findall(r"\b(?:release(?:d| year| date)?|year|production from)\s*[:(]?\s*((?:18|19|20)\d{2})\b", text, re.I)
    if year and (any(y != year for y in [*title_years, *declared_years]) or (published.isdigit() and published != year)):
        return []
    credits = [_string(movie.get("director")), *(_string(item) for item in _items(movie.get("cast")))]
    people = " ".join(_string(p.get("name")) for key in ("director", "actor") for p in _items(movie_node.get(key))
                      if isinstance(p, dict))
    normalized_text = " " + normalized(text + " " + people) + " "
    facts = []
    if year and (year in title_years or year in declared_years or published == year or year in lines):
        facts.append(year)
    for credit in credits:
        if credit and f" {normalized(credit)} " in normalized_text:
            facts.append(credit)
            break
    same_as = [_string(value) for value in _items(movie_node.get("sameAs"))]
    imdb = _string(movie.get("imdb_id"))
    tmdb = str(movie.get("tmdb_id") or "")
    imdb_links = set()
    tmdb_links = set()
    for link in same_as:
        if not source_url(link):
            continue
        parts = urlsplit(link)
        imdb_match = re.fullmatch(r"/title/(tt[0-9]{5,12})/?", parts.path)
        if parts.hostname in ("www.imdb.com", "imdb.com", "m.imdb.com") and imdb_match:
            imdb_links.add(imdb_match[1])
        tmdb_match = re.match(r"/movie/([1-9][0-9]{0,9})(?:[-/]|$)", parts.path)
        if tmdb_match and is_tmdb_movie_page(link, int(tmdb_match[1])):
            tmdb_links.add(tmdb_match[1])
    if (imdb and imdb_links - {imdb}) or (tmdb and tmdb_links - {tmdb}):
        return []
    if imdb and (imdb in imdb_links or re.search(r"\b" + re.escape(imdb) + r"\b", text)):
        facts.append(imdb)
    if tmdb in tmdb_links:
        facts.append("TMDB " + tmdb)
    return facts


def _watch_key(url):
    # Drop marketing parameters while preserving edition and language selectors.
    parts = urlsplit(url)
    query = urlencode([(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                       if not key.lower().startswith("utm_") and key not in ("fbclid", "gclid")])
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def _verify_page(movie, page, fetch, cancelled):
    url = public_https_url(page.url)
    if page.content_type.split(";")[0].lower() not in ("text/html", "application/xhtml+xml"):
        return None
    parser = _Listing()
    parser.feed(page.body[:512_000].decode("utf-8", "replace"))
    parser.close()
    host, video_id = _host_id(url)
    host_video = host in ("YouTube", "Dailymotion")
    if host_video and not video_id:
        return None
    visible = " ".join(parser.text)
    headings = [text for kind in ("h1", "title") for tag, text in parser.headings if tag == kind]
    structured = [node for node in parser.nodes if _typed(node, "VideoObject") or _typed(node, "Movie")]
    movie_node = next((n for n in structured if _typed(n, "Movie") and _matches_title(n.get("name"), movie)), {})
    videos = [n for n in [*structured, *_items(movie_node.get("video"))] if _typed(n, "VideoObject")]
    video = next((n for n in videos if _matches_title(n.get("name"), movie)), {})
    # A wrong primary video must never inherit evidence from another title on the page.
    primary = next((text for tag, text in parser.headings if tag == "h1"), "")
    other_titles = any(node.get("name") and not _matches_title(node["name"], movie) for node in structured)
    if (videos and not video) or (primary and not _matches_title(primary, movie)) or (other_titles and not primary):
        return None
    player = parser.yt if host == "YouTube" else {}
    details = player.get("videoDetails") or {}
    permission = player.get("playabilityStatus") or {}
    if not isinstance(details, dict) or not isinstance(permission, dict):
        return None
    if details and (details.get("videoId") != video_id or details.get("isLiveContent")):
        return None
    if permission.get("status") in ("ERROR", "UNPLAYABLE", "LIVE_STREAM_OFFLINE"):
        return None
    title = next((s for s in [details.get("title"), video.get("name"), primary, movie_node.get("name"),
                              parser.meta.get("og:title"), *headings] if _string(s)), "")
    if (not _matches_title(title, movie) or _SHORT_FORM.search(title)
            or any(_SHORT_FORM.search(h) for h in headings[:1])):
        return None
    description = " ".join(_string(i) for i in [details.get("shortDescription"), video.get("description"),
                                                movie_node.get("description"), parser.meta.get("description")])
    if (_SHORT_DESCRIPTION.match(description.strip()) or parser.trailer_description
            or (parser.trailer_label and not any(_FULL.search(line) for line in parser.text))):
        return None
    text = " ".join([title, description, visible])
    facts = _identity_facts(movie, movie_node, title + " " + primary, text, parser.text)
    if not facts or _UNAVAILABLE.search(text):
        return None

    seconds = 0
    length = details.get("lengthSeconds")
    if re.fullmatch(r"\d{1,6}", str(length)):
        seconds = int(length)
    else:
        seconds = int(duration_seconds(_string(video.get("duration") or movie_node.get("duration")
                                               or parser.meta.get("duration"), 50))) or _visible_duration(text)
    runtime = float(movie.get("runtime") or 0) * 60
    matches_runtime = bool(seconds and runtime and .92 * runtime <= seconds <= 1.08 * runtime)
    if seconds and runtime and not matches_runtime and not (_CUT.search(text) and .65 * runtime <= seconds <= 1.8 * runtime):
        return None
    media = [_string(video.get("contentUrl")), *parser.media]
    has_video = bool(details or video.get("embedUrl") or any(media) or parser.has_player or (video and host_video))
    watch_action = any(_typed(a, "WatchAction") for a in _items(movie_node.get("potentialAction")))
    watch = bool(watch_action or _watch_offer([*parser.text, description])
                 or (has_video and (matches_runtime or _FULL.search(text) or _CUT.search(text))))
    if not watch and not parser.downloads:
        return None
    tracks = [*_items(video.get("inLanguage"))]
    for track in _items(video.get("audio")):
        if _typed(track, "AudioObject"):
            tracks.extend(_items(track.get("inLanguage")))
    audio, group = _audio(text, tracks, movie)
    status = "Embedding restricted" if _BLOCKED.search(text) else ""
    play_url, mode = "", "website"
    if permission.get("playableInEmbed") is False:
        status = "Embedding restricted"
    if not status and not cancelled():
        if host == "YouTube" and permission.get("status") == "OK" and permission.get("playableInEmbed") is True:
            play_url = f"https://www.youtube.com/embed/{video_id}"
        elif host == "Dailymotion":
            play_url = _dm_player(video_id, _string(video.get("embedUrl")) or next(iter(parser.iframes), ""), fetch)
        if play_url:
            mode = "embed"
        elif not host_video:
            for link in list(dict.fromkeys(link for link in [*media, *parser.downloads] if link))[:2]:
                if cancelled():
                    return None
                play_url = _mp4(url, link, fetch)
                if play_url:
                    mode = "video"
                    break
    if not watch and not play_url:
        return None
    if host == "YouTube":
        url = f"https://www.youtube.com/watch?v={video_id}"
    elif host == "Dailymotion":
        url = f"https://www.dailymotion.com/video/{video_id}"
    key = play_url if mode == "video" else _watch_key(url)
    access = [label for label, pattern in _ACCESS.items()
              if any(not _negated(text, match) for match in re.finditer(pattern, text, re.I))]
    row = dict(id=hashlib.sha256(key.encode()).hexdigest()[:20], title=title[:250],
               host=host if watch else urlsplit(play_url).hostname,
               url=url if watch else "", audio=audio, duration_seconds=seconds or None,
               detail=" · ".join(["Matched " + ", ".join(facts), *access]), mode=mode, play_url=play_url,
               status=status or ("Playback unverified" if mode == "website" else ""))
    if mode == "video":
        row["page_url"] = url
        row["expected_duration_seconds"] = seconds or int(runtime) or None
    return (group, mode == "website", -len(facts), not matches_runtime), row


def verify_candidates(movie, candidates, fetch, cancelled):
    """The caller admits exact search citations; fetch pins public destinations on every hop."""
    found, seen = {}, set()
    attempts = outages = 0
    for candidate in candidates[:12]:
        if cancelled():
            return []
        try:
            url = public_https_url(candidate.get("url") if isinstance(candidate, dict) else "")
            if url in seen:
                continue
            seen.add(url)
            attempts += 1
            page = fetch(url)
        except OSError:
            outages += 1
            continue
        except ValueError:
            continue
        try:
            result = _verify_page(movie, page, fetch, cancelled)
        except (ValueError, RecursionError, AssertionError):
            # Malformed HTML, JSON, or an unsafe secondary URL invalidates just this candidate.
            continue
        if result:
            rank, row = result
            prior = found.get(row["id"])
            if not prior or (not row["url"], rank) < (not prior[1]["url"], prior[0]):
                found[row["id"]] = result
    if cancelled():
        return []
    if attempts and attempts == outages:
        raise OSError("Could not reach any cited film pages.")
    return [row for _, row in sorted(found.values(), key=lambda result: result[0])]
