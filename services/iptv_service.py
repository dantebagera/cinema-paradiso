import base64
import hashlib
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from .iptv_store import IPTVStore, image_cache_key
from .iptv_movie_store import IPTVMovieStore
from .iptv_xtream import XtreamClient, XtreamError, normalize_server_url


def _decode_epg(value):
    text = str(value or "")
    if not text:
        return ""
    try:
        decoded = base64.b64decode(text, validate=True).decode("utf-8")
        return decoded if decoded else text
    except (ValueError, UnicodeDecodeError):
        return text


def _safe_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class IPTVSeekUnavailable(ValueError):
    pass


class IPTVService:
    ORPHANED_PLAYBACK_MAX_AGE = 24 * 60 * 60

    def __init__(self, provider_root, provider_id, ffmpeg_path=None, on_catalog_committed=None):
        self.provider_id = str(provider_id or "")
        if not self.provider_id:
            raise ValueError("An IPTV provider ID is required")
        self.root = Path(provider_root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.config_path = self.root / "provider.json"
        self.store = IPTVStore(self.root / "iptv.sqlite", legacy_account=self.account_key(self._load_config()))
        self.image_cache = self.root / "images"
        self.playback_root = self.root / "playback"
        self.image_cache.mkdir(exist_ok=True)
        self.playback_root.mkdir(exist_ok=True)
        self._cleanup_orphaned_playback_directories()
        self.ffmpeg_path = self._find_ffmpeg(ffmpeg_path)
        self._sync_lock = threading.RLock()
        self._sync_state = {"state": "idle", "phase": "", "error": "", "started_at": 0, "finished_at": 0}
        self._sessions = {}
        self._session_lock = threading.RLock()
        self.on_catalog_committed = on_catalog_committed

    def _cleanup_orphaned_playback_directories(self, max_age=None):
        cutoff = time.time() - max(60, int(max_age or self.ORPHANED_PLAYBACK_MAX_AGE))
        removed = 0
        for candidate in self.playback_root.iterdir():
            try:
                if candidate.is_dir() and candidate.stat().st_mtime < cutoff:
                    shutil.rmtree(candidate)
                    removed += 1
            except OSError:
                continue
        return removed

    def _find_ffmpeg(self, explicit):
        candidates = [
            explicit,
            os.environ.get("CP_FFMPEG_PATH"),
            Path(__file__).resolve().parents[1] / "runtime" / "ffmpeg" / "bin" / "ffmpeg.exe",
            shutil.which("ffmpeg"),
        ]
        for candidate in candidates:
            if candidate and Path(candidate).is_file():
                return str(Path(candidate).resolve())
        return ""

    def _load_config(self):
        try:
            payload = json.loads(self.config_path.read_text(encoding="utf-8-sig"))
            return payload if isinstance(payload, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def public_config(self):
        config = self._load_config()
        username = str(config.get("username") or "")
        server_url = str(config.get("server_url") or "")
        return {
            "server_url": server_url,
            "username_hint": (f"{username[:2]}{'*' * max(2, len(username) - 4)}{username[-2:]}" if len(username) > 4 else "Configured") if username else "",
            "has_username": bool(username),
            "has_password": bool(config.get("password")),
            "allow_insecure_tls": bool(config.get("allow_insecure_tls")),
            "configured": bool(server_url and username and config.get("password")),
        }

    def save_config(self, server_url, username="", password="", allow_insecure_tls=None, clear=False):
        if clear:
            try:
                self.config_path.unlink()
            except FileNotFoundError:
                pass
            return self.public_config()
        current = self._load_config()
        normalized = normalize_server_url(server_url or current.get("server_url"))
        next_config = {
            "server_url": normalized,
            "username": str(username or current.get("username") or "").strip(),
            "password": str(password or current.get("password") or ""),
            "allow_insecure_tls": bool(current.get("allow_insecure_tls") if allow_insecure_tls is None else allow_insecure_tls),
        }
        if not next_config["username"] or not next_config["password"]:
            raise ValueError("Xtream username and password are required")
        temporary = self.config_path.with_suffix(".tmp")
        temporary.write_text(json.dumps(next_config, indent=2), encoding="utf-8")
        os.replace(temporary, self.config_path)
        self.store.legacy_account = self.account_key(next_config)
        return self.public_config()

    def client(self, config=None):
        config = self._load_config() if config is None else config
        if not config.get("server_url") or not config.get("username") or not config.get("password"):
            raise ValueError("Configure an Xtream provider in Settings first")
        return XtreamClient(
            config["server_url"],
            config["username"],
            config["password"],
            verify_tls=not bool(config.get("allow_insecure_tls")),
        )

    def _redact(self, value):
        message = str(value or "")
        config = self._load_config()
        for secret in (config.get("username"), config.get("password")):
            if secret:
                message = message.replace(str(secret), "[redacted]")
        message = re.sub(r"(?i)(username|password)=([^&\s]+)", r"\1=[redacted]", message)
        return message

    @staticmethod
    def account_key(config):
        server_url = str(config.get("server_url") or "")
        username = str(config.get("username") or "")
        if not server_url or not username:
            return ""
        identity = json.dumps({"server_url": normalize_server_url(server_url), "username": username}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(identity.encode("utf-8")).hexdigest()

    def provider_key(self):
        account = self.account_key(self._load_config())
        if not account:
            raise ValueError("Configure an Xtream provider in Settings first")
        return account

    def list_items(self, kind, **options):
        return self.store.list_items(kind, provider_key=self.provider_key(), **options)

    def list_favorites(self, **options):
        return self.store.list_favorites(provider_key=self.provider_key(), **options)

    def set_favorite(self, kind, item_id, favorite):
        return self.store.set_favorite(kind, item_id, favorite, provider_key=self.provider_key())

    def any_favorite(self, kind, item_ids):
        return self.store.any_favorite(kind, item_ids, provider_key=self.provider_key())

    def lists(self, **options):
        return self.store.lists(self.provider_key(), **options)

    def create_list(self, name):
        return self.store.create_list(self.provider_key(), name)

    def rename_list(self, list_id, name):
        return self.store.rename_list(self.provider_key(), list_id, name)

    def delete_list(self, list_id):
        return self.store.delete_list(self.provider_key(), list_id)

    def list_entries(self, list_id, **options):
        return self.store.list_entries(self.provider_key(), list_id, **options)

    def set_list_item(self, list_id, kind, item_id, included):
        if included:
            return self.store.add_list_item(self.provider_key(), list_id, kind, item_id)
        return self.store.remove_list_item(self.provider_key(), list_id, kind, item_id)

    def move_list_item(self, list_id, kind, item_id, direction):
        return self.store.move_list_item(self.provider_key(), list_id, kind, item_id, direction)

    def recent(self, limit=12):
        return self.store.recent(limit, provider_key=self.provider_key())

    def test_connection(self):
        payload = self.client().authenticate()
        user = payload.get("user_info", {})
        server = payload.get("server_info", {})
        return {
            "connected": True,
            "status": str(user.get("status") or "Active"),
            "expires_at": str(user.get("exp_date") or ""),
            "server_timezone": str(server.get("timezone") or ""),
        }

    def status(self):
        self.cleanup_playback_sessions()
        sync = self.sync_status()
        return {
            "provider_id": self.provider_id,
            **self.public_config(),
            **self.store.status(),
            "sync": sync,
            "playback": {"ffmpeg_available": bool(self.ffmpeg_path)},
        }

    def sync_status(self):
        with self._sync_lock:
            return dict(self._sync_state)

    def start_sync(self):
        with self._sync_lock:
            if self._sync_state["state"] == "running":
                return False
            self._sync_state = {"state": "running", "phase": "Authenticating", "error": "", "started_at": time.time(), "finished_at": 0}
        threading.Thread(target=self._sync_worker, name="cp-iptv-sync", daemon=True).start()
        return True

    def _set_sync_phase(self, phase):
        with self._sync_lock:
            self._sync_state["phase"] = phase

    def _sync_worker(self):
        try:
            client = self.client()
            client.authenticate()
            catalog = {}
            steps = (
                ("live", "Loading live television", client.live_categories, client.live_streams),
                ("movie", "Loading movies", client.movie_categories, client.movies),
                ("series", "Loading series", client.series_categories, client.series),
            )
            for kind, phase, categories, items in steps:
                self._set_sync_phase(phase)
                catalog[kind] = {"categories": categories(), "items": items()}
            self._set_sync_phase("Saving IPTV catalog")
            self.store.replace_catalog(catalog)
            if self.on_catalog_committed:
                self.on_catalog_committed(self.provider_id)
            with self._sync_lock:
                self._sync_state.update({"state": "complete", "phase": "", "finished_at": time.time()})
        except Exception as error:
            message = self._redact(error)
            with self._sync_lock:
                self._sync_state.update({"state": "error", "phase": "", "error": message[:300], "finished_at": time.time()})

    def detail(self, kind, item_id, *, account=None, client=None):
        if kind not in {"movie", "series"}:
            raise ValueError("Details are available for movies and series")
        item = self.store.get_item(kind, item_id, provider_key=account or self.provider_key())
        if not item:
            raise KeyError("IPTV item was not found")
        cached = self.store.get_cached_detail(kind, item_id)
        if cached is None:
            client = client or self.client()
            cached = client.movie_info(item_id) if kind == "movie" else client.series_info(item_id)
            self.store.cache_detail(kind, item_id, cached)
        return self._normalize_movie_detail(item, cached) if kind == "movie" else self._normalize_series_detail(item, cached)

    def enrichment_movie_detail(self, item_id):
        """Fetch movie evidence without writing the replaceable raw detail cache."""
        item = self.store.get_item("movie", item_id, provider_key=self.provider_key())
        if not item:
            raise KeyError("IPTV item was not found")
        payload = self.client().movie_info(item_id)
        return self._normalize_movie_detail(item, payload)

    @staticmethod
    def _normalize_movie_detail(item, payload):
        info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
        movie = payload.get("movie_data") if isinstance(payload.get("movie_data"), dict) else {}
        merged = {**item}
        mapping = {
            "name": info.get("name") or movie.get("name"),
            "plot": info.get("plot") or info.get("description"),
            "cast_names": info.get("cast"),
            "director": info.get("director"),
            "genre": info.get("genre"),
            "duration": info.get("duration"),
            "year": info.get("year") or info.get("releasedate"),
            "rating": info.get("rating") or info.get("rating_5based"),
            "tmdb_id": next((value for value in (info.get("tmdb_id"), info.get("tmdb")) if _safe_int(value) > 0), None),
            "container_extension": movie.get("container_extension"),
        }
        for key, value in mapping.items():
            if value not in (None, ""):
                merged[key] = value
        backdrops = info.get("backdrop_path") or []
        if backdrops:
            merged["backdrop_url"] = backdrops[0] if isinstance(backdrops, list) else backdrops
        return merged

    @staticmethod
    def _normalize_series_detail(item, payload):
        info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
        seasons = payload.get("seasons") if isinstance(payload.get("seasons"), list) else []
        episodes_payload = payload.get("episodes") if isinstance(payload.get("episodes"), dict) else {}
        episodes = []
        for season_key, season_rows in episodes_payload.items():
            for row in season_rows if isinstance(season_rows, list) else []:
                if not isinstance(row, dict):
                    continue
                episode_info = row.get("info") if isinstance(row.get("info"), dict) else {}
                episodes.append({
                    "id": str(row.get("id") or ""),
                    "season": _safe_int(row.get("season") or season_key),
                    "episode": _safe_int(row.get("episode_num")),
                    "title": str(row.get("title") or f"Episode {row.get('episode_num') or ''}").strip(),
                    "plot": str(episode_info.get("plot") or ""),
                    "duration": str(episode_info.get("duration") or ""),
                    "image_url": str(episode_info.get("movie_image") or episode_info.get("cover_big") or ""),
                    "container_extension": str(row.get("container_extension") or "mp4"),
                })
        merged = {**item}
        for key, value in {
            "name": info.get("name"), "plot": info.get("plot"), "cast_names": info.get("cast"),
            "director": info.get("director"), "genre": info.get("genre"), "year": info.get("releaseDate"),
            "rating": info.get("rating"),
        }.items():
            if value not in (None, ""):
                merged[key] = value
        merged["seasons"] = seasons
        merged["episodes"] = episodes
        return merged

    def epg(self, stream_id, limit=4):
        listings = self.client().short_epg(stream_id, limit)
        return [{**row, "title": _decode_epg(row.get("title")), "description": _decode_epg(row.get("description"))} for row in listings]

    def history_image(self, key):
        if not re.fullmatch(r"[0-9a-f]{64}\.(?:jpeg|jpg|png|webp|img)", key):
            raise FileNotFoundError("Saved artwork was not found")
        path = self.image_cache / key
        if not path.is_file():
            raise FileNotFoundError("Saved artwork was not found")
        return path

    def cached_image(self, kind, item_id, backdrop=False):
        url = self.store.image_url(kind, item_id, backdrop=backdrop)
        if not url:
            raise FileNotFoundError("IPTV image was not found")
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Provider image URL is invalid")
        provider_host = urllib.parse.urlsplit(str(self._load_config().get("server_url") or "")).hostname
        image_host = parsed.hostname
        if not image_host:
            raise ValueError("Provider image URL is invalid")
        if image_host.lower() != str(provider_host or "").lower():
            try:
                addresses = {entry[4][0] for entry in socket.getaddrinfo(image_host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
            except socket.gaierror:
                raise ValueError("Provider image host could not be resolved") from None
            for address in addresses:
                ip = ipaddress.ip_address(address)
                if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
                    raise ValueError("Provider image URL points to a private network")
        target = self.image_cache / image_cache_key(url)
        if target.is_file() and target.stat().st_size:
            return target
        request = urllib.request.Request(url, headers={"User-Agent": "Cinema-Paradiso/2.8", "Accept": "image/*"})
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                content_type = str(response.headers.get("Content-Type") or "")
                if not content_type.startswith("image/"):
                    raise ValueError("Provider returned a non-image response")
                body = response.read(8 * 1024 * 1024 + 1)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            raise FileNotFoundError(f"Provider image could not be loaded: {getattr(error, 'reason', error)}") from None
        if len(body) > 8 * 1024 * 1024:
            raise ValueError("Provider image exceeds the 8 MB limit")
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_bytes(body)
        os.replace(temporary, target)
        return target

    def start_playback(self, kind, item_id, extension="", title="", local_base_url="",
                       *, intent="normal", parent_id="", account_key="", expected_tmdb_id=None, expected_target=None):
        self.cleanup_playback_sessions()
        if not self.ffmpeg_path:
            raise RuntimeError("FFmpeg is required for integrated IPTV playback")
        parsed_local = urllib.parse.urlsplit(str(local_base_url or ""))
        if parsed_local.scheme != "http" or parsed_local.hostname not in {"127.0.0.1", "localhost"}:
            raise ValueError("A loopback playback relay is required")
        config = self._load_config()
        client = self.client(config)
        account = self.account_key(config)
        if account_key and account != account_key:
            raise ValueError("The saved IPTV account has changed")
        if kind not in {"movie", "live", "episode"} or intent not in {"normal", "restart", "resume"}:
            raise ValueError("Invalid IPTV playback target")
        parent_id = str(parent_id or "") if kind == "episode" else ""
        item_id = str(item_id or "")
        if not item_id or (kind == "episode" and not parent_id):
            raise ValueError("The original item and episode parent are required")
        catalog_kind, catalog_id = ("series", parent_id) if parent_id else (kind, item_id)
        item = self.store.get_item(catalog_kind, catalog_id, provider_key=account)
        if not item:
            raise KeyError("The original IPTV item was not found")
        token = uuid.uuid4().hex
        # A persisted writer identity orders updates without storing the playable relay token.
        writer = hashlib.sha256(token.encode("ascii")).hexdigest()
        saved, previous = self.store.begin_playback(account, kind, item_id, parent_id, writer)
        trusted_id = None
        if kind == "movie" and (self.root / "movies.sqlite").is_file():
            trusted_id = IPTVMovieStore.history_identities(self.root, self.provider_id, [item_id]).get(item_id)
        original_ids = {str(value) for value in (expected_tmdb_id, previous.get("tmdb_id")) if value}
        if account_key and trusted_id and original_ids and original_ids != {str(trusted_id)}:
            raise ValueError("This provider listing now belongs to a different movie")

        exact = {}
        if kind == "episode":
            item = self.detail("series", parent_id, account=account, client=client)
            episode = next((row for row in item["episodes"] if row["id"] == item_id), None)
            if not episode:
                raise KeyError("The original episode is no longer available in this series")
            exact = {"season_number": episode["season"], "episode_number": episode["episode"]}
            episode_label = f"S{episode['season']:02}E{episode['episode']:02} · {episode['title']}"
            current_extension = episode["container_extension"]
        else:
            current_extension = item["container_extension"]
            episode_label = ""
            if kind == "live" and item.get("epg_channel_id"):
                exact = {"epg_channel_id": item["epg_channel_id"]}
        recorded = (previous, expected_target or {})
        if account_key and any(key in target and target[key] != value
                               for target in recorded for key, value in exact.items()):
            raise ValueError("This listing no longer identifies the original episode or channel")
        if account_key and extension and current_extension and extension != current_extension:
            raise ValueError("The original IPTV version is no longer available")
        extension = current_extension or extension
        source_url = client.stream_url(kind, item_id, extension)
        offset = saved if kind != "live" and intent == "resume" else 0
        session_dir = self.playback_root / token
        session_dir.mkdir(parents=True, exist_ok=False)
        manifest = session_dir / "index.m3u8"
        live = kind == "live"
        relay_url = (
            f"{str(local_base_url).rstrip('/')}/api/iptv/providers/"
            f"{urllib.parse.quote(self.provider_id, safe='')}/upstream/{token}"
        )
        session = {
            "token": token,
            "process": None,
            "directory": session_dir,
            "kind": kind,
            "item_id": str(item_id),
            "title": str(title or ""),
            "created_at": time.time(),
            "source_url": source_url,
            "allow_insecure_tls": bool(config.get("allow_insecure_tls")),
            "stopping": False,
            "account_key": account,
            "parent_id": parent_id,
            "writer": writer,
            "snapshot": {
                **exact,
                "title": item["name"], "episode_label": episode_label,
                "extension": extension or "", "art_key": image_cache_key(item.get("image_url")),
                "tmdb_id": trusted_id or (previous.get("tmdb_id") if account_key else None),
            },
        }
        with self._session_lock:
            self._sessions[token] = session
        duration = 0 if live else self._indexed_duration(token, relay_url)
        session.update(duration=duration, seekable=duration > 0, timeline_origin=offset, full_asset_read=False)
        if offset and not 0 < offset < duration:
            self.stop_playback(token)
            raise IPTVSeekUnavailable("This version cannot seek to the saved time. Start from the beginning to play it.")
        command = self._hls_command(relay_url, session_dir, manifest, live, offset)
        try:
            process = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except OSError:
            self.stop_playback(token)
            raise RuntimeError("FFmpeg could not be started") from None
        session["process"] = process
        session["stderr_tail"] = ""
        threading.Thread(target=self._drain_process_stderr, args=(session,), name=f"cp-iptv-ffmpeg-{token[:8]}", daemon=True).start()
        deadline = time.time() + 12
        while time.time() < deadline:
            if manifest.is_file() and manifest.stat().st_size:
                return {
                    "token": token,
                    "provider_id": self.provider_id,
                    "kind": kind, "item_id": item_id, "parent_id": parent_id, "account_key": account,
                    "timeline_origin": offset, "seekable": duration > 0, "duration_seconds": duration or None,
                    "manifest_url": (
                        f"/api/iptv/providers/{urllib.parse.quote(self.provider_id, safe='')}"
                        f"/playback/{token}/index.m3u8"
                    ),
                }
            if process.poll() is not None:
                detail = self._redact(str(session.get("stderr_tail") or "")[-500:])
                self.stop_playback(token)
                if offset:
                    raise IPTVSeekUnavailable("The relay could not reach the saved time. Start from the beginning to play it.")
                raise RuntimeError(detail or "FFmpeg could not open this IPTV stream")
            time.sleep(0.2)
        self.stop_playback(token)
        if offset:
            raise IPTVSeekUnavailable("Seeking to the saved time timed out. Start from the beginning to play it.")
        raise RuntimeError("IPTV stream did not start within 12 seconds")

    def _indexed_duration(self, token, relay_url):
        # A complete indexed file and a working nonzero HTTP Range are prerequisites for seeking.
        # A finite EVENT playlist or a provider's advertised runtime is insufficient evidence.
        probe = Path(self.ffmpeg_path).with_name("ffprobe.exe" if os.name == "nt" else "ffprobe")
        executable = str(probe) if probe.is_file() else shutil.which("ffprobe")
        if not executable:
            return 0
        try:
            with self.open_upstream(token, "bytes=1-1", timeout=4) as response:
                if (response.status != 206 or not re.fullmatch(r"bytes 1-1/[1-9]\d*",
                        str(response.headers.get("Content-Range", ""))) or len(response.read(2)) != 1):
                    return 0
            result = subprocess.run(
                [executable, "-v", "error", "-show_entries", "format=format_name,duration", "-of", "json", relay_url],
                capture_output=True, timeout=5, check=True, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            info = json.loads(result.stdout)["format"]
            if not {"mov", "matroska"}.intersection(info.get("format_name", "").split(",")):
                return 0
            duration = float(info["duration"])
            return duration if math.isfinite(duration) and duration > 0 else 0
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            return 0

    def record_playback(self, kind, item_id, data):
        token = data.get("token")
        with self._session_lock:
            session = self._sessions.get(token)
            if not session or session.get("stopping"):
                return False
            if (kind != session["kind"] or str(item_id) != session["item_id"]
                    or str(data.get("parent_id") or "") != session["parent_id"]):
                raise ValueError("Playback history does not match the session target")
            event = data.get("event")
            if event == "ended":
                # A client can reach the end of a partial/failed playlist. Only a finished relay is final.
                manifest = session["directory"] / "index.m3u8"
                position = data.get("position_seconds")
                if not session["duration"] and not session.get("full_asset_read"):
                    event = "checkpoint"
                elif session["duration"] and isinstance(position, (float, int)) and position < session["duration"] - 2:
                    event = "checkpoint"
                elif (session["process"].poll() != 0 or not manifest.is_file()
                        or "#EXT-X-ENDLIST" not in manifest.read_text(encoding="utf-8")):
                    event = "checkpoint"
            return self.store.record_playback(
                session["account_key"], kind, item_id, session["parent_id"], session["writer"],
                data.get("sequence"), event, data.get("position_seconds"), duration=session["duration"],
                seekable=session["seekable"], snapshot=session["snapshot"],
            )

    def _hls_command(self, relay_url, session_dir, manifest, live, offset=0):
        command = [self.ffmpeg_path, "-hide_banner", "-loglevel", "error", "-nostdin"]
        if offset:
            # Accurate input seeking decodes from the preceding keyframe and discards preroll.
            command.extend(["-ss", str(offset)])
        command.extend(["-i", relay_url, "-map", "0:v:0?", "-map", "0:a:0?"])
        if offset:
            command.extend(["-c:v", "libx264", "-preset", "ultrafast", "-force_key_frames", "expr:gte(t,n_forced*6)",
                            "-c:a", "aac"])
        else:
            command.extend(["-c", "copy"])
        command.extend([
            "-f", "hls", "-hls_time", "3" if live else "6",
            "-hls_segment_filename", str(session_dir / "segment-%06d.ts"),
        ])
        if live:
            command.extend([
                "-hls_list_size", "16", "-hls_delete_threshold", "4",
                "-hls_flags", "delete_segments+omit_endlist+split_by_time",
            ])
        else:
            command.extend(["-hls_list_size", "0", "-hls_playlist_type", "event"])
        command.append(str(manifest))
        return command

    @staticmethod
    def _drain_process_stderr(session):
        stream = session.get("process").stderr if session.get("process") else None
        if not stream:
            return
        with stream:
            while True:
                chunk = stream.read(1024)
                if not chunk:
                    break
                text = chunk.decode("utf-8", errors="replace")
                session["stderr_tail"] = (str(session.get("stderr_tail") or "") + text)[-2000:]

    def playback_file(self, token, filename):
        with self._session_lock:
            session = self._sessions.get(token)
        if not session or filename not in {"index.m3u8"} and not (filename.startswith("segment-") and filename.endswith(".ts")):
            raise FileNotFoundError("Playback session was not found")
        path = session["directory"] / filename
        if not path.is_file():
            raise FileNotFoundError("Playback segment is not ready")
        return path

    def open_upstream(self, token, range_header="", *, timeout=30):
        with self._session_lock:
            session = self._sessions.get(token)
        if not session:
            raise FileNotFoundError("Playback session was not found")
        headers = {"User-Agent": "Cinema-Paradiso/2.8", "Accept": "*/*"}
        if range_header:
            headers["Range"] = str(range_header)
        request = urllib.request.Request(session["source_url"], headers=headers)
        context = None
        if session.get("allow_insecure_tls"):
            import ssl
            context = ssl._create_unverified_context()
        try:
            response = urllib.request.urlopen(request, timeout=timeout, context=context)
            if session.get("timeline_origin") and range_header.startswith("bytes="):
                start = range_header[6:].split("-",1)[0]
                if start.isdigit() and int(start) and (response.status != 206
                        or not response.headers.get("Content-Range","").startswith(f"bytes {start}-")):
                    response.close()
                    raise FileNotFoundError("The provider refused the requested byte range")
            return response
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as error:
            raise FileNotFoundError(f"Provider stream could not be opened: {getattr(error, 'reason', error)}") from None

    def confirm_asset_read(self, token, upstream, byte_count):
        size = str(upstream.headers.get("Content-Length", ""))
        if not size.isdecimal() or byte_count <= 0 or byte_count != int(size):
            return
        content_range = upstream.headers.get("Content-Range", "")
        if upstream.status != 200 and not (
                upstream.status == 206 and content_range == f"bytes 0-{byte_count - 1}/{byte_count}"):
            return
        with self._session_lock:
            session = self._sessions.get(token)
            if session and session.get("process") is not None:
                session["full_asset_read"] = True

    def stop_playback(self, token):
        with self._session_lock:
            session = self._sessions.get(token)
            if session and session.get("stopping"):
                return False
            if session:
                session["stopping"] = True
        if not session:
            return False
        process = session.get("process")
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    threading.Thread(
                        target=self._finish_stopping_playback,
                        args=(token, session),
                        name=f"cp-iptv-stop-{str(token)[:8]}",
                        daemon=True,
                    ).start()
                    return True
        self._finalize_playback_session(token, session)
        return True

    def _finish_stopping_playback(self, token, session):
        process = session.get("process")
        try:
            if process:
                process.wait()
        finally:
            self._finalize_playback_session(token, session)

    def _finalize_playback_session(self, token, session):
        with self._session_lock:
            if self._sessions.get(token) is session:
                self._sessions.pop(token, None)
        shutil.rmtree(session["directory"], ignore_errors=True)

    def cleanup_playback_sessions(self, max_age=6 * 60 * 60):
        cutoff = time.time() - max(60, int(max_age))
        with self._session_lock:
            stale_tokens = [token for token, session in self._sessions.items() if session.get("created_at", 0) < cutoff]
        for token in stale_tokens:
            self.stop_playback(token)
        return len(stale_tokens)

    def close(self):
        with self._session_lock:
            tokens = list(self._sessions)
        for token in tokens:
            self.stop_playback(token)
