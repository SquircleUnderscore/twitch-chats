#!/usr/bin/env python3
"""Twitch DVR: records live streams, IRC chat, chapters, generates thumbnails, and uploads to YouTube/GitHub."""

from collections import deque
from datetime import datetime
import gzip
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import re
import shutil
import signal
import socket
import ssl
import subprocess
import textwrap
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import uuid

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageStat

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ENV_PATH = os.path.join(BASE_DIR, ".env")
DEFAULT_CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

TWITCH_GQL_URL = "https://gql.twitch.tv/gql"
TWITCH_GQL_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
TWITCH_IRC_HOST = "irc.chat.twitch.tv"
TWITCH_IRC_TLS_PORT = 6697
USER_AGENT_DISCORD = "TwitchDVR-Bot/1.0"
USER_AGENT_GITHUB = "TwitchDVR-Script"

MAX_THUMBNAIL_BYTES = 2_000_000
MAX_YOUTUBE_TITLE_LEN = 100
MAX_YOUTUBE_DESC_LEN = 4900
MAX_DISCORD_CONTENT_LEN = 1900

TRANSIENT_BACKOFF_SECONDS = (300, 900, 1800, 3600, 7200)
MAX_TRANSIENT_ATTEMPTS = 12
MAX_REMUX_ATTEMPTS = 3
REMUX_RETRY_DELAY_SECONDS = 120
MAX_GH_ATTEMPTS = 3
GH_RETRY_DELAY_SECONDS = 600
INVALID_GRANT_RETRY_SECONDS = 1800
QUOTA_RETRY_SECONDS = 7200
GQL_ALERT_THRESHOLD_SECONDS = 300

_IRC_ESCAPE_MAP = {
    "\\": "\\",
    ":": ";",
    "s": " ",
    "r": "\r",
    "n": "\n",
}

_github_release_lock = threading.Lock()


# ---------------------------------------------------------------------------
# Configuration & Environment
# ---------------------------------------------------------------------------

def load_dotenv(env_path=DEFAULT_ENV_PATH):
    """Load key=value pairs from a .env file into os.environ without overriding existing vars."""
    if not os.path.exists(env_path):
        return
    with open(env_path, "r", encoding="utf-8") as f:
        for raw_line in f:
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, val = line.split("=", 1)
            key = key.strip()
            val = val.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
                val = val[1:-1]
            if key:
                os.environ.setdefault(key, val)


def load_config(config_path=DEFAULT_CONFIG_PATH):
    """Load config.json and resolve relative background paths."""
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)

    backgrounds_dir = cfg.get("backgrounds_dir", os.path.join(BASE_DIR, "backgrounds"))
    cfg["backgrounds_dir"] = backgrounds_dir

    for streamer, scfg in cfg.get("streamers", {}).items():
        base_image = scfg.get("base_image", "")
        if base_image and not os.path.isabs(base_image):
            scfg["base_image_path"] = os.path.join(backgrounds_dir, base_image)
        else:
            scfg["base_image_path"] = base_image

    return cfg


def setup_logging(root_dir):
    os.makedirs(root_dir, exist_ok=True)
    log_path = os.path.join(root_dir, "recorder.log")
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
    # Avoid duplicate handlers if re-initialized
    if root_logger.handlers:
        root_logger.handlers.clear()

    formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")

    file_handler = RotatingFileHandler(
        log_path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(stream_handler)


# ---------------------------------------------------------------------------
# Text & Metadata Helpers
# ---------------------------------------------------------------------------

def remove_accents(input_str):
    nfkd_form = unicodedata.normalize("NFKD", input_str)
    return "".join(c for c in nfkd_form if not unicodedata.combining(c))


def sanitize_filename(name):
    clean = re.sub(r'[\\/*?:"<>|]', "", name or "")
    clean = clean.replace("\n", " ").replace("\r", "").strip()
    clean = re.sub(r"\s+", " ", clean)[:100]
    return clean or "Live"


def sanitize_youtube_text(text, single_line=False):
    """Replace characters rejected by YouTube Data API v3 (<, >, control chars)."""
    if not text:
        return ""
    cleaned = text.replace("<", "‹").replace(">", "›")
    if single_line:
        cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", cleaned)
        cleaned = re.sub(r"\s+", " ", cleaned).strip()
    else:
        cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", cleaned)
    return cleaned


def build_youtube_title(raw_title, streamer, date_str, max_len=MAX_YOUTUBE_TITLE_LEN):
    """Truncate only raw_title so streamer name and date are always preserved."""
    clean_title = sanitize_youtube_text(raw_title, single_line=True) or "Live"
    suffix = f" | {streamer} ({date_str})"
    allowed = max(1, max_len - len(suffix))
    if len(clean_title) > allowed:
        if allowed > 1:
            clean_title = clean_title[: allowed - 1].rstrip() + "…"
        else:
            clean_title = clean_title[:allowed]
    return f"{clean_title}{suffix}"[:max_len]


def build_playlist_lines(cfg):
    """Generate playlist URLs list from config (general + streamers + extras), deduplicated."""
    urls = []
    seen = set()

    def _add(url):
        if url and url not in seen:
            seen.add(url)
            urls.append(url)

    general_id = cfg.get("general_playlist_id", "").strip()
    if general_id:
        _add(f"https://youtube.com/playlist?list={general_id}")

    for scfg in cfg.get("streamers", {}).values():
        pid = scfg.get("playlist_id", "").strip()
        if pid:
            _add(f"https://youtube.com/playlist?list={pid}")

    for extra_url in cfg.get("extra_description_playlists", []):
        _add(extra_url.strip())

    return urls


def build_youtube_description(cfg, raw_title, streamer, date_str, chapters_list, chat_gh_ref=None):
    """Build YouTube description with dynamic playlists and safe length capping preserving [TwChat:...]."""
    safe_title = sanitize_youtube_text(raw_title, single_line=True) or "Live"
    safe_chapters = [sanitize_youtube_text(ch, single_line=True) for ch in chapters_list if ch]
    chapters_section = (
        "\n\n# Chapitres :\n" + "\n".join(safe_chapters)
        if len(safe_chapters) >= 3
        else ""
    )
    chat_tag = f"\n\n[TwChat:{chat_gh_ref}]" if chat_gh_ref else ""
    playlists_block = "\n".join(build_playlist_lines(cfg))

    description = (
        f"# Accéder au chat :\n"
        f"Pour une expérience la plus proche de Twitch, utilisez le script de R1 qui affiche un panneau à côté ou en dessous de la vidéo. Il conserve les emotes et permet même de rechercher des messages sur tout un stream. Installation en 3 clics : https://github.com/SquircleUnderscore/twitch-chats\n"
        f"Vous pouvez aussi activer les sous-titres YouTube, mais c'est moins ergonomique.\n\n"
        f"# Info :\n"
        f"Les VOD sont générées directement depuis le flux Twitch afin de conserver les musiques et de rester accessibles en cas de ban, de réclamation des ayants droit ou au-delà des 60 jours de conservation de Twitch.\n"
        f"Cependant, certaines productions bloquent la publication sur YouTube. Dans ce cas, contactez-moi sur Discord @squircleunderscore\n\n"
        f"# Playlists :\n"
        f"{playlists_block}"
        f"{chapters_section}\n\n"
        f"{safe_title}\n"
        f"{date_str}\n"
        f"{streamer}"
        f"{chat_tag}"
    )

    description = sanitize_youtube_text(description, single_line=False)

    if len(description) > MAX_YOUTUBE_DESC_LEN:
        body = description[: len(description) - len(chat_tag)] if chat_tag else description
        max_body = max(0, MAX_YOUTUBE_DESC_LEN - len(chat_tag) - 3)
        description = body[:max_body].rstrip() + "…" + chat_tag

    return description


def format_vtt_time(seconds):
    if seconds < 0:
        seconds = 0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds % 1) * 1000))
    if ms >= 1000:
        ms = 0
        s += 1
        if s >= 60:
            s = 0
            m += 1
            if m >= 60:
                m = 0
                h += 1
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def format_chapter_time(seconds):
    if seconds < 0:
        seconds = 0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def escape_vtt_text(text):
    """Escape HTML/WebVTT special sequences so chat messages cannot corrupt VTT cues."""
    if not text:
        return ""
    cleaned = text.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    cleaned = cleaned.replace("&", "&amp;")
    cleaned = cleaned.replace("<", "&lt;")
    cleaned = cleaned.replace(">", "&gt;")
    cleaned = cleaned.replace("-->", "--&gt;")
    return cleaned


def unescape_irc_tag(val):
    """Unescape IRCv3 tag values in a single pass so \\\\s becomes \\s instead of a space."""
    if not val:
        return ""
    return re.sub(r"\\(.)", lambda m: _IRC_ESCAPE_MAP.get(m.group(1), m.group(1)), val)


# ---------------------------------------------------------------------------
# Discord Notifier (errors only)
# ---------------------------------------------------------------------------

class DiscordNotifier:
    """Sends natural French error notifications to Discord with ping and per-(category, streamer) cooldown."""

    def __init__(self, webhook_url="", user_id=""):
        self.webhook_url = (webhook_url or "").strip()
        self.user_id = (user_id or "").strip()
        self._lock = threading.Lock()
        self._last_sent = {}

    def build_payload(self, streamer, natural_message, error_detail=None):
        prefix = f"<@{self.user_id}> " if self.user_id else ""
        context = f"[{streamer}] " if streamer else ""
        body = f"{prefix}{context}{natural_message}".strip()

        if error_detail:
            detail_clean = str(error_detail).strip().replace("```", "'''")
            header_and_fence = f"\n```\n\n```"
            remaining = MAX_DISCORD_CONTENT_LEN - len(body) - len(header_and_fence)
            if remaining > 40:
                if len(detail_clean) > remaining:
                    detail_clean = detail_clean[: remaining - 3] + "..."
                body = f"{body}\n```\n{detail_clean}\n```"

        if len(body) > MAX_DISCORD_CONTENT_LEN:
            body = body[: MAX_DISCORD_CONTENT_LEN - 3] + "..."

        payload = {"content": body}
        if self.user_id:
            payload["allowed_mentions"] = {"users": [self.user_id]}
        else:
            payload["allowed_mentions"] = {"parse": []}
        return payload

    def notify_error(self, category, streamer, natural_message, error_detail=None, cooldown_seconds=1800):
        if not self.webhook_url:
            return False

        key = (category, streamer or "_global_")
        now = time.monotonic()
        with self._lock:
            last = self._last_sent.get(key)
            if last is not None and (now - last) < cooldown_seconds:
                return False
            self._last_sent[key] = now

        payload = self.build_payload(streamer, natural_message, error_detail)
        data = json.dumps(payload).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT_DISCORD,
        }
        try:
            req = urllib.request.Request(self.webhook_url, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=10) as resp:
                _ = resp.read()
            return True
        except Exception as e:
            logging.error(f"Impossible d'envoyer l'alerte Discord ({category}/{streamer}) : {e}")
            return False


# ---------------------------------------------------------------------------
# Live Detection (Batched GraphQL + streamlink fallback)
# ---------------------------------------------------------------------------

def check_is_live_streamlink(streamer, streamlink_path):
    cmd = [streamlink_path, f"twitch.tv/{streamer}", "best", "--stream-url"]
    try:
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        return result.returncode == 0
    except Exception:
        return False


def get_stream_title(streamer, shutdown_event=None):
    headers = {
        "Client-ID": TWITCH_GQL_CLIENT_ID,
        "Content-Type": "application/json",
    }
    safe_login = re.sub(r"[^a-z0-9_]", "", streamer.lower())
    query = {"query": f'query {{ user(login: "{safe_login}") {{ stream {{ title }} }} }}'}
    data = json.dumps(query).encode("utf-8")

    for _ in range(3):
        try:
            req = urllib.request.Request(TWITCH_GQL_URL, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=8) as response:
                res = json.loads(response.read().decode("utf-8"))
                user_data = (res.get("data") or {}).get("user") or {}
                stream_data = user_data.get("stream")
                if stream_data and stream_data.get("title"):
                    return stream_data["title"]
                if user_data and stream_data is None:
                    return None
        except Exception:
            pass
        if shutdown_event is not None and shutdown_event.wait(5):
            break
        elif shutdown_event is None:
            time.sleep(2)

    return "Live"


def check_disk_space(root_dir, cfg, notifier):
    """Check free disk space under root_dir, alert Discord on low/critical thresholds, and return status."""
    min_free_gb = float(cfg.get("min_free_disk_gb", 20))
    critical_free_gb = float(cfg.get("critical_free_disk_gb", 5))
    try:
        usage = shutil.disk_usage(root_dir)
        free_gb = usage.free / (1024 ** 3)
        total_gb = usage.total / (1024 ** 3)
    except Exception as e:
        logging.warning(f"[DiskGuard] Impossible de verifier l'espace disque ({root_dir}) : {e}")
        return "ok"

    detail = f"Libre : {free_gb:.1f} Go / {total_gb:.1f} Go sur {root_dir}"
    if free_gb < critical_free_gb:
        logging.error(f"[DiskGuard] Espace disque CRITIQUE : {detail}")
        if notifier is not None:
            notifier.notify_error(
                "disk_critical",
                "Stockage",
                f"Il ne reste presque plus de place sur le disque (moins de {critical_free_gb:.0f} Go). "
                f"J'ai mis les nouveaux enregistrements en pause pour éviter de saturer le serveur et corrompre des fichiers.",
                error_detail=detail,
                cooldown_seconds=1800,
            )
        return "critical"

    if free_gb < min_free_gb:
        logging.warning(f"[DiskGuard] Espace disque faible : {detail}")
        if notifier is not None:
            notifier.notify_error(
                "disk_low",
                "Stockage",
                f"L'espace disque passe sous les {min_free_gb:.0f} Go. "
                f"Les enregistrements continuent pour l'instant, mais pense à vérifier la file d'attente ou faire un peu de ménage.",
                error_detail=detail,
                cooldown_seconds=3600,
            )
        return "low"

    return "ok"


class StreamMediaClock:
    """Thread-safe media clock that freezes during streamlink ad-filtering pauses."""

    def __init__(self):
        self._lock = threading.Lock()
        self._started = False
        self._paused = False
        self._accumulated = 0.0
        self._segment_start = 0.0
        self._pause_started = 0.0
        self._total_paused = 0.0
        self._ad_breaks = 0

    def start(self):
        with self._lock:
            if not self._started:
                self._started = True
                self._segment_start = time.monotonic()
                if self._paused:
                    self._pause_started = self._segment_start

    def pause(self):
        with self._lock:
            if self._paused:
                return
            now = time.monotonic()
            if self._started:
                self._accumulated += max(0.0, now - self._segment_start)
            self._paused = True
            self._pause_started = now
            self._ad_breaks += 1

    def resume(self):
        with self._lock:
            if not self._paused:
                return
            now = time.monotonic()
            if self._started:
                self._total_paused += max(0.0, now - self._pause_started)
            self._paused = False
            self._segment_start = now

    def is_paused(self):
        with self._lock:
            return self._paused

    def elapsed(self):
        with self._lock:
            if not self._started:
                return 0.0
            if self._paused:
                return self._accumulated
            return self._accumulated + max(0.0, time.monotonic() - self._segment_start)

    @property
    def ad_breaks(self):
        with self._lock:
            return self._ad_breaks

    @property
    def total_paused(self):
        with self._lock:
            extra = 0.0
            if self._started and self._paused:
                extra = max(0.0, time.monotonic() - self._pause_started)
            return self._total_paused + extra


class TwitchHelixClient:
    """Official Twitch Helix API client using OAuth2 client_credentials (stdlib only)."""

    TOKEN_URL = "https://id.twitch.tv/oauth2/token"
    STREAMS_URL = "https://api.twitch.tv/helix/streams"

    def __init__(self, client_id, client_secret):
        self.client_id = (client_id or "").strip()
        self.client_secret = (client_secret or "").strip()
        self._lock = threading.Lock()
        self._access_token = None
        self._expires_at = 0.0

    def _get_token(self, force_refresh=False):
        with self._lock:
            now = time.monotonic()
            if not force_refresh and self._access_token and now < self._expires_at:
                return self._access_token

            form_data = urllib.parse.urlencode({
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "grant_type": "client_credentials",
            }).encode("utf-8")
            req = urllib.request.Request(
                self.TOKEN_URL,
                data=form_data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=12) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            token = payload.get("access_token")
            expires_in = int(payload.get("expires_in", 3600))
            if not token:
                raise ValueError(f"Reponse OAuth Twitch Helix invalide : {str(payload)[:200]}")
            self._access_token = token
            # Refresh 2 minutes before expiry
            self._expires_at = now + max(60, expires_in - 120)
            return self._access_token

    def fetch_streams(self, streamers):
        """Fetch live status, title, and game_name for all streamers in one Helix request."""
        if not streamers:
            return {}
        params = [("user_login", s.lower()) for s in streamers]
        url = f"{self.STREAMS_URL}?{urllib.parse.urlencode(params)}"

        payload = None
        for attempt in range(2):
            token = self._get_token(force_refresh=(attempt == 1))
            headers = {
                "Client-ID": self.client_id,
                "Authorization": f"Bearer {token}",
            }
            req = urllib.request.Request(url, headers=headers, method="GET")
            try:
                with urllib.request.urlopen(req, timeout=12) as resp:
                    payload = json.loads(resp.read().decode("utf-8"))
                break
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 0:
                    continue
                raise

        if not isinstance(payload, dict) or "data" not in payload:
            raise ValueError(f"Reponse Helix inattendue : {str(payload)[:200]}")

        live_by_login = {}
        for item in payload.get("data") or []:
            login = (item.get("user_login") or "").lower()
            if login:
                live_by_login[login] = item

        now = time.time()
        result = {}
        for streamer in streamers:
            item = live_by_login.get(streamer.lower())
            if item and item.get("id"):
                result[streamer] = {
                    "is_live": True,
                    "title": item.get("title") or "Live",
                    "game_name": item.get("game_name") or "",
                    "stream_id": item.get("id"),
                    "updated_at": now,
                }
            else:
                result[streamer] = {
                    "is_live": False,
                    "title": None,
                    "game_name": "",
                    "stream_id": None,
                    "updated_at": now,
                }
        return result


def fetch_batch_live_status(streamers):
    """Fetch live status, title, and game for all streamers in a single batched Twitch GraphQL request."""
    aliases = {}
    fields = []
    for idx, streamer in enumerate(streamers):
        alias = f"u{idx}"
        safe_login = re.sub(r"[^a-z0-9_]", "", streamer.lower())
        aliases[alias] = streamer
        fields.append(f'{alias}: user(login: "{safe_login}") {{ stream {{ id title type game {{ name }} }} }}')

    query_str = "query { " + " ".join(fields) + " }"
    data = json.dumps({"query": query_str}).encode("utf-8")
    headers = {
        "Client-ID": TWITCH_GQL_CLIENT_ID,
        "Content-Type": "application/json",
    }
    req = urllib.request.Request(TWITCH_GQL_URL, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=12) as response:
        payload = json.loads(response.read().decode("utf-8"))

    if "data" not in payload or not isinstance(payload["data"], dict):
        raise ValueError(f"Reponse GQL inattendue : {str(payload)[:200]}")

    now = time.time()
    result = {}
    for alias, streamer in aliases.items():
        user_obj = payload["data"].get(alias) or {}
        stream_obj = user_obj.get("stream")
        if stream_obj and stream_obj.get("id"):
            game_obj = stream_obj.get("game") or {}
            result[streamer] = {
                "is_live": True,
                "title": stream_obj.get("title") or "Live",
                "game_name": game_obj.get("name") or "",
                "stream_id": stream_obj.get("id"),
                "updated_at": now,
            }
        else:
            result[streamer] = {
                "is_live": False,
                "title": None,
                "game_name": "",
                "stream_id": None,
                "updated_at": now,
            }
    return result


class LiveMonitor:
    """Central polling thread querying Twitch Helix (if configured) or batched GQL for all streamers."""

    def __init__(self, streamers, streamlink_path, poll_interval, shutdown_event, notifier,
                 helix_client=None, cfg=None):
        self.streamers = list(streamers)
        self.streamlink_path = streamlink_path
        self.poll_interval = max(10, int(poll_interval))
        self.shutdown_event = shutdown_event
        self.notifier = notifier
        self.helix_client = helix_client
        self.cfg = cfg

        self._lock = threading.Lock()
        self._status = {
            s: {"is_live": False, "title": None, "game_name": "", "stream_id": None, "updated_at": 0.0}
            for s in self.streamers
        }
        self._events = {s: threading.Event() for s in self.streamers}
        self._consecutive_failures = 0
        self._outage_start = None
        self._poll_count = 0
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="LiveMonitor", daemon=True)
        self._thread.start()

    def join(self, timeout=None):
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def get_status(self, streamer):
        with self._lock:
            return dict(self._status.get(streamer, {"is_live": False, "title": None, "game_name": "", "stream_id": None}))

    def wait_until_live(self, streamer, timeout=None):
        ev = self._events[streamer]
        if ev.is_set():
            return True
        return ev.wait(timeout=timeout)

    def mark_offline(self, streamer):
        """Force local state offline right after streamlink stops so we wait for a fresh poll."""
        with self._lock:
            if streamer in self._status:
                self._status[streamer]["is_live"] = False
                self._status[streamer]["stream_id"] = None
            if streamer in self._events:
                self._events[streamer].clear()

    def _update_statuses(self, updates):
        with self._lock:
            for streamer, info in updates.items():
                self._status[streamer] = info
                if info["is_live"]:
                    self._events[streamer].set()
                else:
                    self._events[streamer].clear()

    def _poll_fallback_streamlink(self):
        now = time.time()
        updates = {}
        for streamer in self.streamers:
            if self.shutdown_event.is_set():
                return
            is_live = check_is_live_streamlink(streamer, self.streamlink_path)
            prev = self.get_status(streamer)
            title = prev.get("title") or "Live" if is_live else None
            if is_live and not prev.get("is_live"):
                fetched_title = get_stream_title(streamer, self.shutdown_event)
                if fetched_title:
                    title = fetched_title
            updates[streamer] = {
                "is_live": is_live,
                "title": title,
                "game_name": prev.get("game_name", "") if is_live else "",
                "stream_id": prev.get("stream_id") if is_live else None,
                "updated_at": now,
            }
        self._update_statuses(updates)

    def _run(self):
        while not self.shutdown_event.is_set():
            self._poll_count += 1
            if self.cfg and (self._poll_count == 1 or self._poll_count % 10 == 0):
                check_disk_space(self.cfg["root_dir"], self.cfg, self.notifier)

            try:
                if self.helix_client is not None:
                    try:
                        updates = self.helix_client.fetch_streams(self.streamers)
                    except Exception as helix_err:
                        logging.warning(f"[LiveMonitor] Echec Helix ({helix_err}), fallback GQL...")
                        updates = fetch_batch_live_status(self.streamers)
                else:
                    updates = fetch_batch_live_status(self.streamers)

                self._update_statuses(updates)
                self._consecutive_failures = 0
                self._outage_start = None
            except Exception as e:
                self._consecutive_failures += 1
                if self._outage_start is None:
                    self._outage_start = time.monotonic()
                outage_duration = time.monotonic() - self._outage_start
                logging.warning(
                    f"[LiveMonitor] Echec detection Twitch ({self._consecutive_failures}) : {e}"
                )
                if self._consecutive_failures >= 3:
                    self._poll_fallback_streamlink()
                if outage_duration >= GQL_ALERT_THRESHOLD_SECONDS:
                    self.notifier.notify_error(
                        "gql_outage",
                        "LiveMonitor",
                        "La détection des lives via l'API Twitch ne répond plus depuis plus de 5 minutes. "
                        "J'ai basculé temporairement sur streamlink pour ne rien rater, le temps que ça revienne.",
                        error_detail=str(e),
                        cooldown_seconds=3600,
                    )

            self.shutdown_event.wait(self.poll_interval)


# ---------------------------------------------------------------------------
# Thumbnails
# ---------------------------------------------------------------------------

def get_video_duration(video_path, ffprobe_path):
    cmd = [
        ffprobe_path,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        video_path,
    ]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
        if result.returncode != 0:
            return None
        dur = float(result.stdout.strip())
        return dur if dur > 0 else None
    except Exception:
        return None


def extract_frame(video_path, time_sec, output_img, ffmpeg_path):
    cmd = [
        ffmpeg_path, "-y",
        "-ss", str(max(0.0, float(time_sec))),
        "-i", video_path,
        "-vframes", "1",
        "-q:v", "2",
        output_img,
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
        return os.path.exists(output_img) and os.path.getsize(output_img) > 0
    except Exception:
        return False


def style_and_rotate_image(img_path, width, angle):
    with Image.open(img_path) as raw_img:
        img = raw_img.convert("RGBA")

    height = max(1, int(round(width * 9 / 16)))
    img = img.resize((width, height), Image.Resampling.LANCZOS)

    radius = 14
    mask = Image.new("L", img.size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, img.size[0], img.size[1]), radius=radius, fill=255)
    img_rounded = img.copy()
    img_rounded.putalpha(mask)

    padding = 40
    canvas_size = (img.size[0] + padding * 2, img.size[1] + padding * 2)
    shadow = Image.new("RGBA", canvas_size, (0, 0, 0, 0))

    shadow_mask = Image.new("L", canvas_size, 0)
    shadow_draw = ImageDraw.Draw(shadow_mask)
    shadow_draw.rounded_rectangle(
        (padding + 7, padding + 13, padding + img.size[0] + 7, padding + img.size[1] + 13),
        radius=radius,
        fill=160,
    )
    shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(17))
    shadow.putalpha(shadow_mask)
    shadow.paste(img_rounded, (padding, padding), img_rounded)

    return shadow.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)


def _find_font(candidates, size):
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def load_chat_timestamps(chat_gz_path):
    """Load sorted content_offset_seconds values from a .json.gz chat archive."""
    if not chat_gz_path or not os.path.exists(chat_gz_path):
        return []
    try:
        with gzip.open(chat_gz_path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        comments = data.get("comments") if isinstance(data, dict) else None
        if not isinstance(comments, list):
            return []
        timestamps = []
        for c in comments:
            if isinstance(c, dict):
                try:
                    timestamps.append(float(c.get("content_offset_seconds", 0.0)))
                except (TypeError, ValueError):
                    continue
        timestamps.sort()
        return timestamps
    except Exception as e:
        logging.warning(f"Impossible de lire les timestamps du chat ({chat_gz_path}) : {e}")
        return []


def find_peak_chat_timestamp(timestamps, zone_start, zone_end, fallback_ts, window_sec=15.0, lead_sec=4.0):
    """Find the busiest chat window inside [zone_start, zone_end] and return timestamp slightly before its center."""
    in_zone = [ts for ts in timestamps if zone_start <= ts <= zone_end]
    if len(in_zone) < 2:
        return fallback_ts

    best_count = 0
    best_center = fallback_ts
    left = 0
    for right in range(len(in_zone)):
        while in_zone[right] - in_zone[left] > window_sec:
            left += 1
        count = right - left + 1
        if count > best_count:
            best_count = count
            best_center = 0.5 * (in_zone[left] + in_zone[right])

    if best_count < 2:
        return fallback_ts
    return max(zone_start, min(zone_end, best_center - lead_sec))


def pick_thumbnail_timestamps(duration, chat_gz_path=None):
    """Return [(target_ts, zone_start, zone_end), ...] around 20%, 50%, 75% guided by chat activity."""
    if duration is None or duration <= 0:
        return [(10.0, 0.0, 30.0)]

    anchors = [
        (duration * 0.20, duration * 0.10, duration * 0.30),
        (duration * 0.50, duration * 0.40, duration * 0.60),
        (duration * 0.75, duration * 0.65, duration * 0.85),
    ]

    if duration < 30.0:
        return [
            (max(0.0, min(duration - 0.5, a)), max(0.0, s), max(0.0, min(duration - 0.2, e)))
            for a, s, e in anchors
        ]

    min_ts = 5.0
    max_ts = max(min_ts, duration - 5.0)
    chat_ts = load_chat_timestamps(chat_gz_path) if chat_gz_path else []

    results = []
    for anchor, z_start, z_end in anchors:
        z_s = max(min_ts, min(max_ts, z_start))
        z_e = max(z_s, min(max_ts, z_end))
        fallback = max(z_s, min(z_e, anchor))
        if chat_ts:
            picked = find_peak_chat_timestamp(chat_ts, z_s, z_e, fallback)
        else:
            picked = fallback
        results.append((picked, z_s, z_e))
    return results


def _score_frame_quality(img_path):
    """Score frame usability: (is_good, stddev, mean). Rejects nearly black or flat frames."""
    try:
        with Image.open(img_path) as im:
            gray = im.convert("L")
            stat = ImageStat.Stat(gray)
            mean_val = float(stat.mean[0])
            std_val = float(stat.stddev[0])
        is_good = mean_val >= 18.0 and std_val >= 10.0
        return is_good, std_val, mean_val
    except Exception:
        return False, -1.0, 0.0


def extract_best_frame(video_path, target_ts, zone_start, zone_end, output_img, ffmpeg_path):
    """Extract frame at target_ts; if dark/flat, try nearby offsets inside [zone_start, zone_end]."""
    if not extract_frame(video_path, target_ts, output_img, ffmpeg_path):
        return False

    is_good, best_std, _ = _score_frame_quality(output_img)
    if is_good:
        return True

    candidate_path = f"{output_img}.cand.jpg"
    best_candidate_found = False
    offsets = (-5.0, 5.0, -15.0, 15.0)
    try:
        for off in offsets:
            cand_ts = max(zone_start, min(zone_end, target_ts + off))
            if abs(cand_ts - target_ts) < 0.5:
                continue
            if not extract_frame(video_path, cand_ts, candidate_path, ffmpeg_path):
                continue
            cand_good, cand_std, _ = _score_frame_quality(candidate_path)
            if cand_good or cand_std > best_std:
                os.replace(candidate_path, output_img)
                best_std = cand_std
                best_candidate_found = True
                if cand_good:
                    return True
    finally:
        _safe_remove(candidate_path)

    return os.path.exists(output_img) and os.path.getsize(output_img) > 0 or best_candidate_found


def generate_pro_thumbnail(title, streamer, date_str, base_bg, video_path, output_path, text_color,
                           ffmpeg_path="/usr/bin/ffmpeg", ffprobe_path="/usr/bin/ffprobe",
                           bg_darken=0.5, chat_gz_path=None):
    """Generate a 1280x720 JPEG thumbnail strictly under 2 MB with safe cleanup and emoji handling."""
    if not base_bg or not os.path.exists(base_bg):
        logging.warning(f"[{streamer}] Image de fond introuvable : {base_bg}")
        return False

    canvas_w, canvas_h = 1280, 720
    tmp_files = [
        f"{output_path}_f1.jpg",
        f"{output_path}_f2.jpg",
        f"{output_path}_f3.jpg",
    ]

    try:
        with Image.open(base_bg) as raw_bg:
            bg = raw_bg.convert("RGB")
        bg = bg.resize((canvas_w, canvas_h), Image.Resampling.LANCZOS)
        bg = bg.filter(ImageFilter.GaussianBlur(radius=17))
        darken = float(bg_darken) if bg_darken is not None else 0.5
        if darken > 0:
            bg_dark = Image.new("RGB", bg.size, (0, 0, 0))
            bg = Image.blend(bg, bg_dark, min(1.0, darken))

        dur = get_video_duration(video_path, ffprobe_path)
        ts_specs = pick_thumbnail_timestamps(dur, chat_gz_path=chat_gz_path)

        for (ts, z_s, z_e), tmp_path in zip(ts_specs, tmp_files):
            extract_best_frame(video_path, ts, z_s, z_e, tmp_path, ffmpeg_path)

        layer_cards = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        card_specs = [
            (tmp_files[0], 733, 4, (500, -53)),
            (tmp_files[1], 633, -2, (547, 213)),
            (tmp_files[2], 500, 5, (733, 400)),
        ]
        for tmp_path, width, angle, pos in card_specs:
            if os.path.exists(tmp_path) and os.path.getsize(tmp_path) > 0:
                card = style_and_rotate_image(tmp_path, width=width, angle=angle)
                layer_cards.paste(card, pos, card)

        bg = Image.alpha_composite(bg.convert("RGBA"), layer_cards)

        font_title = _find_font([
            "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf",
            "/usr/share/fonts/truetype/msttcorefonts/impact.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ], 100)

        clean_title = remove_accents(title or "").upper()
        # Keep lines that contain at least one visible character
        raw_lines = textwrap.wrap(clean_title, width=10)
        text_block_width = 533
        text_block_height = 720
        master_text = Image.new("RGBA", (text_block_width, text_block_height), (0, 0, 0, 0))

        rendered_lines = []
        for line in raw_lines:
            line = line.strip()
            if not line:
                continue
            temp_w = max(2200, len(line) * 120 + 200)
            temp_h = 340
            temp = Image.new("RGBA", (temp_w, temp_h), (0, 0, 0, 0))
            draw_temp = ImageDraw.Draw(temp)
            draw_temp.text((50, 50), line, font=font_title, fill=text_color)
            bbox = draw_temp.textbbox((50, 50), line, font=font_title)
            if bbox and bbox[2] > bbox[0] and bbox[3] > bbox[1]:
                cropped = temp.crop((bbox[0], bbox[1], bbox[2], bbox[3]))
                if cropped.width > 0 and cropped.height > 0:
                    rendered_lines.append(cropped)

        if not rendered_lines:
            temp = Image.new("RGBA", (1000, 300), (0, 0, 0, 0))
            draw_temp = ImageDraw.Draw(temp)
            draw_temp.text((50, 50), "LIVE", font=font_title, fill=text_color)
            bbox = draw_temp.textbbox((50, 50), "LIVE", font=font_title)
            if bbox and bbox[2] > bbox[0] and bbox[3] > bbox[1]:
                rendered_lines.append(temp.crop((bbox[0], bbox[1], bbox[2], bbox[3])))

        if rendered_lines:
            line_height = max(1, text_block_height // len(rendered_lines))
            for i, cropped_line in enumerate(rendered_lines):
                stretched_line = cropped_line.resize(
                    (text_block_width, line_height), Image.Resampling.LANCZOS
                )
                master_text.paste(stretched_line, (0, i * line_height))
            bg.paste(master_text, (0, 0), master_text)

        font_date = _find_font([
            "/usr/share/fonts/truetype/msttcorefonts/Arial_Bold.ttf",
            "/usr/share/fonts/truetype/msttcorefonts/arialbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        ], 34)

        draw = ImageDraw.Draw(bg)
        date_text = f"VOD du {date_str} • {streamer}"
        bbox_date = draw.textbbox((0, 0), date_text, font=font_date)
        x_date = canvas_w - (bbox_date[2] - bbox_date[0]) - 27
        y_date = canvas_h - 47
        draw.text(
            (x_date, y_date),
            date_text,
            font=font_date,
            fill="white",
            stroke_width=3,
            stroke_fill="black",
        )

        rgb_out = bg.convert("RGB")
        for quality in (92, 85, 75, 65):
            rgb_out.save(output_path, format="JPEG", quality=quality, optimize=True)
            if os.path.exists(output_path) and os.path.getsize(output_path) < MAX_THUMBNAIL_BYTES:
                break

        return os.path.exists(output_path) and os.path.getsize(output_path) > 0
    finally:
        for tmp_path in tmp_files:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass


# ---------------------------------------------------------------------------
# Chapters & IRC Chat Recording
# ---------------------------------------------------------------------------

def track_chapters(streamer, raw_file, first_title, chapters_list, stop_event,
                   chapter_poll_seconds=120, media_clock=None, live_monitor=None, first_game=""):
    while not (os.path.exists(raw_file) and os.path.getsize(raw_file) > 0) and not stop_event.is_set():
        time.sleep(0.5)
    if stop_event.is_set():
        return

    if media_clock is not None:
        media_clock.start()
    fallback_start = time.monotonic()

    def _elapsed():
        if media_clock is not None:
            return media_clock.elapsed()
        return time.monotonic() - fallback_start

    clean_first = sanitize_youtube_text(first_title, single_line=True) or "Live"
    last_game = sanitize_youtube_text(first_game, single_line=True)
    first_label = f"[{last_game}] {clean_first}" if last_game else clean_first
    chapters_list.append(f"00:00 {first_label}")
    last_title = clean_first

    while not stop_event.is_set():
        if stop_event.wait(chapter_poll_seconds):
            break

        current_title = None
        current_game = ""
        if live_monitor is not None:
            st = live_monitor.get_status(streamer)
            if st.get("is_live"):
                current_title = st.get("title")
                current_game = sanitize_youtube_text(st.get("game_name", ""), single_line=True)
        if not current_title:
            current_title = get_stream_title(streamer, shutdown_event=stop_event)

        if not current_title or current_title == "Live":
            continue
        clean_current = sanitize_youtube_text(current_title, single_line=True)
        if clean_current and (clean_current != last_title or (current_game and current_game != last_game)):
            elapsed = _elapsed()
            if elapsed >= 10:
                label = f"[{current_game}] {clean_current}" if current_game else clean_current
                chapters_list.append(f"{format_chapter_time(elapsed)} {label}")
                last_title = clean_current
                if current_game:
                    last_game = current_game


def parse_twitch_irc_line(line, elapsed):
    """Parse a Twitch IRC PRIVMSG line, handling /me ACTION and UTF-16 emote indices."""
    tags = {}
    rest = line
    if line.startswith("@") and " " in line:
        tags_part, rest = line[1:].split(" ", 1)
        for tag in tags_part.split(";"):
            if "=" in tag:
                k, v = tag.split("=", 1)
                tags[k] = v

    if " PRIVMSG " not in rest:
        return None

    prefix, trailing = rest.split(" PRIVMSG ", 1)
    if " :" not in trailing:
        return None

    login = prefix.split("!", 1)[0].lstrip(":")
    msg_body = trailing.split(" :", 1)[1]

    # Strip CTCP /me wrapper before computing UTF-16 emote indices
    if msg_body.startswith("\x01ACTION ") and msg_body.endswith("\x01"):
        msg_body = msg_body[len("\x01ACTION "): -1]

    display_name = unescape_irc_tag(tags.get("display-name", "")) or login
    color = tags.get("color", "")
    msg_id = tags.get("id", "")

    badges = []
    raw_badges = tags.get("badges", "")
    if raw_badges:
        for b in raw_badges.split(","):
            if "/" in b:
                b_id, b_ver = b.split("/", 1)
                badges.append({"_id": b_id, "version": b_ver})

    emotes = []
    raw_emotes = tags.get("emotes", "")
    if raw_emotes:
        for em in raw_emotes.split("/"):
            if ":" in em:
                em_id, positions = em.split(":", 1)
                for pos in positions.split(","):
                    if "-" in pos:
                        try:
                            s_str, e_str = pos.split("-", 1)
                            py_start = int(s_str)
                            py_end = int(e_str) + 1
                            if py_start < 0 or py_end > len(msg_body):
                                continue
                            js_start = len(msg_body[:py_start].encode("utf-16-le")) // 2
                            js_end = len(msg_body[:py_end].encode("utf-16-le")) // 2
                            emotes.append({
                                "emoticon_id": em_id,
                                "start": js_start,
                                "end": js_end,
                            })
                        except Exception:
                            pass

    comment_obj = {
        "_id": msg_id,
        "content_offset_seconds": round(elapsed, 2),
        "commenter": {
            "display_name": display_name,
            "color": color,
        },
        "badges": badges,
        "message": {
            "body": msg_body,
            "emotes": emotes,
        },
    }
    return display_name, msg_body, comment_obj


def compress_jsonl_to_gz(streamer, jsonl_file, json_gz_file):
    """Stream-compress a JSONL chat file into {"channel":...,"comments":[...]} gzip with O(1) RAM."""
    if not os.path.exists(jsonl_file):
        return False

    count = 0
    try:
        if os.path.getsize(jsonl_file) > 0:
            tmp_gz = json_gz_file + ".tmp"
            prefix = json.dumps({"channel": streamer}, ensure_ascii=False, separators=(",", ":"))[:-1] + ',"comments":['
            with open(jsonl_file, "r", encoding="utf-8") as jf, gzip.open(tmp_gz, "wt", encoding="utf-8") as gz:
                gz.write(prefix)
                first = True
                for raw_line in jf:
                    line = raw_line.strip()
                    if not line:
                        continue
                    # Validate JSON line before writing
                    try:
                        obj = json.loads(line)
                    except Exception:
                        continue
                    if not first:
                        gz.write(",")
                    else:
                        first = False
                    gz.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")))
                    count += 1
                gz.write("]}")

            if count > 0:
                os.replace(tmp_gz, json_gz_file)
            else:
                if os.path.exists(tmp_gz):
                    os.remove(tmp_gz)
    finally:
        if os.path.exists(jsonl_file):
            try:
                os.remove(jsonl_file)
            except OSError:
                pass

    return count > 0


def record_chat(streamer, chat_file, json_gz_file, raw_file, stop_event, enable_vtt=True, media_clock=None):
    while not (os.path.exists(raw_file) and os.path.getsize(raw_file) > 0) and not stop_event.is_set():
        time.sleep(0.5)
    if stop_event.is_set():
        return

    if media_clock is not None:
        media_clock.start()
    fallback_start = time.monotonic()

    def _elapsed():
        if media_clock is not None:
            return media_clock.elapsed()
        return time.monotonic() - fallback_start

    def _is_paused():
        return media_clock is not None and media_clock.is_paused()

    jsonl_file = json_gz_file + ".tmp.jsonl"
    messages = []
    last_state_text = ""
    last_state_start = 0.0
    ssl_ctx = ssl.create_default_context()

    vtt_handle = open(chat_file, "w", encoding="utf-8") if enable_vtt else None
    if vtt_handle:
        vtt_handle.write("WEBVTT\n\n")

    try:
        with open(jsonl_file, "w", encoding="utf-8") as jf:
            while not stop_event.is_set():
                sock = None
                try:
                    raw_sock = socket.create_connection((TWITCH_IRC_HOST, TWITCH_IRC_TLS_PORT), timeout=15)
                    sock = ssl_ctx.wrap_socket(raw_sock, server_hostname=TWITCH_IRC_HOST)
                    sock.sendall(b"CAP REQ :twitch.tv/tags twitch.tv/commands\r\n")
                    sock.sendall(b"NICK justinfan12345\r\n")
                    sock.sendall(f"JOIN #{streamer.lower()}\r\n".encode("utf-8"))
                    sock.settimeout(0.5)
                    recv_buffer = b""

                    while not stop_event.is_set():
                        try:
                            chunk = sock.recv(4096)
                            if not chunk:
                                break
                            recv_buffer += chunk
                            wrote_any = False
                            while b"\r\n" in recv_buffer:
                                raw_line, recv_buffer = recv_buffer.split(b"\r\n", 1)
                                if not raw_line:
                                    continue
                                line = raw_line.decode("utf-8", errors="replace")
                                if line.startswith("PING"):
                                    pong = line.replace("PING", "PONG", 1) + "\r\n"
                                    sock.sendall(pong.encode("utf-8"))
                                    continue

                                elapsed = _elapsed()
                                parsed = parse_twitch_irc_line(line, elapsed)
                                if parsed:
                                    user, msg, comment_obj = parsed
                                    jf.write(json.dumps(comment_obj, ensure_ascii=False) + "\n")
                                    wrote_any = True
                                    if vtt_handle:
                                        safe_user = escape_vtt_text(user)
                                        safe_msg = escape_vtt_text(msg)
                                        messages.append((elapsed, f"<b>{safe_user}</b>: {safe_msg}"))
                            if wrote_any:
                                jf.flush()
                        except socket.timeout:
                            pass

                        if vtt_handle and not _is_paused():
                            current_time = _elapsed()
                            active_msgs = [m[1] for m in messages if current_time - m[0] <= 10.0][-4:]
                            current_state_text = "\n".join(active_msgs)

                            if current_state_text != last_state_text:
                                if last_state_text != "" and current_time > last_state_start:
                                    t_start = format_vtt_time(last_state_start)
                                    t_end = format_vtt_time(current_time)
                                    vtt_handle.write(f"{t_start} --> {t_end}\n{last_state_text}\n\n")
                                    vtt_handle.flush()

                                last_state_text = current_state_text
                                last_state_start = current_time

                            messages = [m for m in messages if current_time - m[0] <= 15.0]
                except Exception as e:
                    logging.error(f"[{streamer}] Erreur thread Chat : {e}")
                    if stop_event.wait(5):
                        break
                finally:
                    if sock is not None:
                        try:
                            sock.close()
                        except OSError:
                            pass

        if vtt_handle and last_state_text != "":
            end_time = _elapsed()
            if end_time > last_state_start:
                t_start = format_vtt_time(last_state_start)
                t_end = format_vtt_time(end_time)
                vtt_handle.write(f"{t_start} --> {t_end}\n{last_state_text}\n\n")
    finally:
        if vtt_handle:
            vtt_handle.close()

    compress_jsonl_to_gz(streamer, jsonl_file, json_gz_file)


# ---------------------------------------------------------------------------
# GitHub Releases Chat Upload
# ---------------------------------------------------------------------------

def _get_or_create_github_release(repo, tag, headers):
    release_url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    with _github_release_lock:
        try:
            req = urllib.request.Request(release_url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise

        create_url = f"https://api.github.com/repos/{repo}/releases"
        payload = json.dumps({
            "tag_name": tag,
            "name": f"Chat Archives {tag}",
            "body": "Archives automatiques des chats Twitch",
            "draft": False,
            "prerelease": False,
        }).encode("utf-8")
        create_headers = dict(headers)
        create_headers["Content-Type"] = "application/json"

        try:
            req_create = urllib.request.Request(create_url, data=payload, headers=create_headers, method="POST")
            with urllib.request.urlopen(req_create, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as ce:
            if ce.code == 422:
                # Race condition: another process/thread created the release for this tag
                req_retry = urllib.request.Request(release_url, headers=headers)
                with urllib.request.urlopen(req_retry, timeout=15) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            raise


def upload_chat_to_github(gz_path, repo, token):
    """Upload a .json.gz chat file to monthly GitHub Release with locking, retries, and collision handling.

    Returns (gh_ref, error_str).
    """
    if not repo or not token or not os.path.exists(gz_path):
        return None, "Repository, token ou fichier manquant"

    tag = datetime.now().strftime("chats-%Y-%m")
    base_filename = os.path.basename(gz_path)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT_GITHUB,
    }

    with open(gz_path, "rb") as f:
        file_bytes = f.read()

    backoffs = (5, 15, 30)
    filename = base_filename
    last_error = ""

    for attempt in range(3):
        try:
            release_data = _get_or_create_github_release(repo, tag, headers)
            upload_base = release_data.get("upload_url", "").split("{")[0]
            if not upload_base:
                last_error = "upload_url vide dans la reponse GitHub"
                continue

            upload_url = f"{upload_base}?name={urllib.parse.quote(filename)}"
            up_headers = dict(headers)
            up_headers["Content-Type"] = "application/gzip"
            up_headers["Content-Length"] = str(len(file_bytes))

            req_up = urllib.request.Request(upload_url, data=file_bytes, headers=up_headers, method="POST")
            with urllib.request.urlopen(req_up, timeout=120) as resp:
                asset_data = json.loads(resp.read().decode("utf-8"))
                return f"{tag}/{asset_data['name']}", None
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            last_error = f"HTTP {e.code}: {body}"
            if e.code == 422:
                # Asset name collision: add short unique suffix before .json.gz
                suffix = uuid.uuid4().hex[:6]
                if base_filename.endswith(".json.gz"):
                    stem = base_filename[: -len(".json.gz")]
                    filename = f"{stem}_{suffix}.json.gz"
                else:
                    filename = f"{suffix}_{base_filename}"
                continue
            if 400 <= e.code < 500 and e.code != 429:
                break
        except Exception as e:
            last_error = str(e)

        if attempt < len(backoffs):
            time.sleep(backoffs[attempt])

    logging.error(f"Erreur upload asset GitHub ({base_filename}) : {last_error}")
    return None, last_error


# ---------------------------------------------------------------------------
# YouTube Error Classification
# ---------------------------------------------------------------------------

def classify_youtube_error(stderr, meta_json_path=None):
    """Classify youtubeuploader failure to decide cleanup vs retry vs manual action."""
    stderr_str = stderr or ""
    lower = stderr_str.lower()

    if meta_json_path and os.path.exists(meta_json_path):
        try:
            with open(meta_json_path, "r", encoding="utf-8") as f:
                meta = json.load(f)
            if isinstance(meta, dict) and meta.get("id"):
                return "thumbnail_only"
        except Exception:
            pass

    if "the thumbnail can't be set" in lower:
        return "thumbnail_only"

    if (
        "invalid_grant" in lower
        or "token has been expired or revoked" in lower
        or "error building oauth client" in lower
    ):
        return "invalid_grant"

    if (
        "429" in lower
        or "ratelimitexceeded" in lower
        or "quotaexceeded" in lower
        or "video uploads per day" in lower
    ):
        return "quota_exceeded"

    if (
        "invaliddescription" in lower
        or "invalidtitle" in lower
        or ("error 400" in lower and "invalid" in lower)
    ):
        return "invalid_metadata"

    return "transient"


# ---------------------------------------------------------------------------
# Persistent Job Queue
# ---------------------------------------------------------------------------

class JobQueue:
    """Atomic filesystem-backed queue under <root_dir>/queue/."""

    def __init__(self, root_dir):
        self.queue_dir = os.path.join(root_dir, "queue")
        self.failed_dir = os.path.join(self.queue_dir, "failed")
        self.failed_chats_dir = os.path.join(root_dir, "failed_chats")
        os.makedirs(self.queue_dir, exist_ok=True)
        os.makedirs(self.failed_dir, exist_ok=True)
        os.makedirs(self.failed_chats_dir, exist_ok=True)
        self._lock = threading.Lock()
        self.wakeup_event = threading.Event()

    def _job_path(self, job_id):
        return os.path.join(self.queue_dir, f"{job_id}.json")

    def save(self, job):
        job_id = job["job_id"]
        target = self._job_path(job_id)
        tmp = target + ".tmp"
        with self._lock:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(job, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, target)
        return target

    def enqueue(self, job):
        job.setdefault("job_id", f"{int(time.time())}_{sanitize_filename(job['streamer'])}_{uuid.uuid4().hex[:6]}")
        job.setdefault("state", "pending_remux")
        job.setdefault("created_at", time.time())
        job.setdefault("next_retry_at", 0.0)
        job.setdefault("remux_attempts", 0)
        job.setdefault("gh_attempts", 0)
        job.setdefault("yt_attempts", 0)
        job.setdefault("chat_gh_ref", None)
        job.setdefault("has_thumbnail", False)
        path = self.save(job)
        self.wakeup_event.set()
        return path

    def remove(self, job):
        path = self._job_path(job["job_id"])
        with self._lock:
            if os.path.exists(path):
                try:
                    os.remove(path)
                except OSError:
                    pass

    def move_to_failed(self, job, reason):
        job["failed_reason"] = reason
        job["failed_at"] = datetime.now().isoformat()
        src = self._job_path(job["job_id"])
        dst = os.path.join(self.failed_dir, f"{job['job_id']}.json")
        tmp = dst + ".tmp"
        with self._lock:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(job, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, dst)
            if os.path.exists(src):
                try:
                    os.remove(src)
                except OSError:
                    pass

    def list_jobs(self):
        jobs = []
        with self._lock:
            names = sorted(os.listdir(self.queue_dir))
            for name in names:
                if not name.endswith(".json"):
                    continue
                path = os.path.join(self.queue_dir, name)
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        jobs.append(json.load(f))
                except Exception as e:
                    logging.error(f"Impossible de lire le job {path} : {e}")
        jobs.sort(key=lambda j: (j.get("next_retry_at", 0.0), j.get("created_at", 0.0)))
        return jobs


def _safe_remove(path):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Upload / Post-processing Worker
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Concatenation & Merge Helpers
# ---------------------------------------------------------------------------

def probe_stream_signature(video_path, ffprobe_path):
    """Return a hashable (video_sig, audio_sig) tuple to verify ffmpeg -c copy concat compatibility."""
    cmd = [
        ffprobe_path,
        "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,width,height,pix_fmt,sample_rate,channels",
        "-of", "json",
        video_path,
    ]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
        if result.returncode != 0:
            return None
        data = json.loads(result.stdout or "{}")
        streams = data.get("streams") or []
        video_sig = None
        audio_sig = None
        for st in streams:
            ctype = st.get("codec_type")
            if ctype == "video" and video_sig is None:
                video_sig = (
                    st.get("codec_name"),
                    st.get("width"),
                    st.get("height"),
                    st.get("pix_fmt"),
                )
            elif ctype == "audio" and audio_sig is None:
                audio_sig = (
                    st.get("codec_name"),
                    str(st.get("sample_rate")),
                    st.get("channels"),
                )
        if video_sig is None:
            return None
        return (video_sig, audio_sig)
    except Exception:
        return None


def parse_vtt_timestamp(ts_str):
    """Parse HH:MM:SS.mmm or MM:SS.mmm into float seconds."""
    ts_str = (ts_str or "").strip().replace(",", ".")
    parts = ts_str.split(":")
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    raise ValueError(f"Invalid VTT timestamp: {ts_str}")


def merge_vtt_files(segment_specs, output_vtt_path):
    """Merge [(vtt_path, offset_sec), ...] into a single WebVTT file with shifted timestamps."""
    tmp_path = output_vtt_path + ".tmp"
    cue_count = 0
    ts_pattern = re.compile(r"^(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})\s*-->\s*(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})(.*)$")

    try:
        with open(tmp_path, "w", encoding="utf-8") as out:
            out.write("WEBVTT\n\n")
            for vtt_path, offset_sec in segment_specs:
                if not vtt_path or not os.path.exists(vtt_path):
                    continue
                with open(vtt_path, "r", encoding="utf-8") as inp:
                    raw_content = inp.read().replace("\r\n", "\n").replace("\r", "\n")
                blocks = re.split(r"\n{2,}", raw_content.strip())
                for block in blocks:
                    lines = block.split("\n")
                    if not lines:
                        continue
                    first = lines[0].strip()
                    if first.startswith("WEBVTT") or first.startswith("NOTE"):
                        continue
                    ts_idx = 0
                    m = ts_pattern.match(lines[0].strip())
                    if not m and len(lines) > 1:
                        m = ts_pattern.match(lines[1].strip())
                        ts_idx = 1
                    if not m:
                        continue
                    try:
                        t_start = parse_vtt_timestamp(m.group(1)) + float(offset_sec)
                        t_end = parse_vtt_timestamp(m.group(2)) + float(offset_sec)
                    except ValueError:
                        continue
                    cue_text = "\n".join(lines[ts_idx + 1:]).strip()
                    if not cue_text or t_end <= t_start:
                        continue
                    settings = m.group(3) or ""
                    out.write(f"{format_vtt_time(t_start)} --> {format_vtt_time(t_end)}{settings}\n{cue_text}\n\n")
                    cue_count += 1

        if cue_count > 0:
            os.replace(tmp_path, output_vtt_path)
            return True
        _safe_remove(tmp_path)
        return False
    except Exception:
        _safe_remove(tmp_path)
        raise


def merge_chat_gz_files(streamer, segment_specs, output_gz_path):
    """Stream-merge [(gz_path, offset_sec), ...] into a single {"channel":...,"comments":[...]} gzip."""
    tmp_gz = output_gz_path + ".tmp"
    count = 0
    prefix = json.dumps({"channel": streamer}, ensure_ascii=False, separators=(",", ":"))[:-1] + ',"comments":['

    try:
        with gzip.open(tmp_gz, "wt", encoding="utf-8") as out:
            out.write(prefix)
            first = True
            for gz_path, offset_sec in segment_specs:
                if not gz_path or not os.path.exists(gz_path):
                    continue
                try:
                    with gzip.open(gz_path, "rt", encoding="utf-8") as inp:
                        data = json.load(inp)
                except Exception as e:
                    logging.warning(f"[{streamer}] Archive chat ignoree lors de la fusion ({gz_path}) : {e}")
                    continue
                comments = data.get("comments") if isinstance(data, dict) else None
                if not isinstance(comments, list):
                    continue
                for comment in comments:
                    if not isinstance(comment, dict):
                        continue
                    updated = dict(comment)
                    base_ts = float(updated.get("content_offset_seconds", 0.0) or 0.0)
                    updated["content_offset_seconds"] = round(base_ts + float(offset_sec), 2)
                    if not first:
                        out.write(",")
                    else:
                        first = False
                    out.write(json.dumps(updated, ensure_ascii=False, separators=(",", ":")))
                    count += 1
            out.write("]}")

        if count > 0:
            os.replace(tmp_gz, output_gz_path)
            return True
        _safe_remove(tmp_gz)
        return False
    except Exception:
        _safe_remove(tmp_gz)
        raise


def parse_chapter_line(line):
    """Parse 'MM:SS Title' or 'HH:MM:SS Title' into (seconds, title) or None."""
    m = re.match(r"^\s*(\d+):(\d{2})(?::(\d{2}))?\s+(.+?)\s*$", line or "")
    if not m:
        return None
    if m.group(3) is not None:
        secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    else:
        secs = int(m.group(1)) * 60 + int(m.group(2))
    return secs, m.group(4).strip()


def merge_chapters_lists(segment_specs):
    """Merge [(chapters_list, offset_sec), ...], shifting timestamps and dropping duplicate consecutive titles."""
    merged = []
    last_title = None
    last_sec = -10.0

    for chapters, offset_sec in segment_specs:
        if not chapters:
            continue
        for entry in chapters:
            parsed = parse_chapter_line(entry)
            if not parsed:
                continue
            rel_sec, title = parsed
            abs_sec = max(0.0, rel_sec + float(offset_sec))
            clean_title = sanitize_youtube_text(title, single_line=True)
            if not clean_title:
                continue
            if last_title is not None and clean_title.lower() == last_title.lower():
                continue
            if merged and (abs_sec - last_sec) < 10.0:
                continue
            merged.append(f"{format_chapter_time(abs_sec)} {clean_title}")
            last_title = clean_title
            last_sec = abs_sec

    return merged


def _split_job_into_parts(job, valid_segments, queue, notifier, reason_msg, error_detail):
    """Fallback: enqueue each segment as its own standalone job (_part1, _part2, ...)."""
    streamer = job["streamer"]
    base_opt = job.get("opt_file", "")
    opt_root, opt_ext = os.path.splitext(base_opt)
    if not opt_ext:
        opt_ext = ".mp4"
    parent_job_id = job.get("job_id", uuid.uuid4().hex[:6])

    for idx, seg in enumerate(valid_segments, start=1):
        part_base = f"{opt_root}_part{idx}"
        part_job = {
            "job_id": f"{parent_job_id}_p{idx}",
            "streamer": streamer,
            "raw_title": f"{job.get('raw_title', 'Live')} (Partie {idx})",
            "date_str": job.get("date_str", datetime.now().strftime("%d-%m-%Y")),
            "raw_file": seg["raw_file"],
            "opt_file": f"{part_base}{opt_ext}",
            "chat_file": seg.get("chat_file", ""),
            "chat_gz_file": seg.get("chat_gz_file", ""),
            "thumb_file": f"{part_base}.jpg",
            "chapters_list": list(seg.get("chapters_list") or []),
            "segments": [],
            "state": "pending_remux",
        }
        queue.enqueue(part_job)

    queue.remove(job)
    logging.warning(f"[{streamer}] Job decoupe en {len(valid_segments)} parties separees.")
    notifier.notify_error(
        "concat_split_fallback",
        streamer,
        f"{reason_msg} J'ai donc découpé automatiquement le stream en {len(valid_segments)} VOD séparées pour ne rien perdre.",
        error_detail=error_detail,
        cooldown_seconds=0,
    )


def _handle_remux_single(job, raw_file, opt_file, cfg, queue, notifier):
    streamer = job["streamer"]

    if os.path.exists(opt_file) and os.path.getsize(opt_file) > 0 and not os.path.exists(raw_file):
        job["state"] = "pending_upload"
        job["next_retry_at"] = 0.0
        queue.save(job)
        return

    if not os.path.exists(raw_file):
        msg = "Le fichier vidéo brut (.ts) est introuvable avant la conversion FFmpeg. Ce job est déplacé dans queue/failed/."
        logging.error(f"[{streamer}] {msg} ({raw_file})")
        notifier.notify_error("remux_missing", streamer, msg, error_detail=raw_file, cooldown_seconds=0)
        queue.move_to_failed(job, "raw_file missing")
        return

    logging.info(f"[{streamer}] Conversion FFmpeg en cours...")
    cmd_optimize = [
        cfg["ffmpeg_path"],
        "-y",
        "-fflags", "+genpts",
        "-err_detect", "ignore_err",
        "-i", raw_file,
        "-c", "copy",
        "-movflags", "+faststart",
        opt_file,
    ]
    try:
        result = subprocess.run(cmd_optimize, capture_output=True, text=True, timeout=3600)
    except Exception as e:
        result = subprocess.CompletedProcess(cmd_optimize, returncode=1, stdout="", stderr=str(e))

    if result.returncode == 0 and os.path.exists(opt_file) and os.path.getsize(opt_file) > 0:
        _safe_remove(raw_file)
        job["segments"] = []
        job["state"] = "pending_upload"
        job["next_retry_at"] = 0.0
        queue.save(job)
        logging.info(f"[{streamer}] VOD prete ({os.path.basename(opt_file)}).")
        return

    job["remux_attempts"] = job.get("remux_attempts", 0) + 1
    err_tail = (result.stderr or "")[-600:]
    logging.error(f"[{streamer}] Erreur FFmpeg (essai {job['remux_attempts']}/{MAX_REMUX_ATTEMPTS}) : {err_tail}")

    if job["remux_attempts"] >= MAX_REMUX_ATTEMPTS:
        notifier.notify_error(
            "remux_failed",
            streamer,
            f"La conversion FFmpeg en .mp4 a échoué {MAX_REMUX_ATTEMPTS} fois de suite. "
            f"Le fichier brut a été conservé et le job a été déplacé dans queue/failed/ pour que tu puisses jeter un œil.",
            error_detail=err_tail,
            cooldown_seconds=0,
        )
        queue.move_to_failed(job, f"ffmpeg failed after {MAX_REMUX_ATTEMPTS} attempts")
    else:
        notifier.notify_error(
            "remux_retry",
            streamer,
            f"La conversion FFmpeg en .mp4 a planté (essai {job['remux_attempts']}/{MAX_REMUX_ATTEMPTS}). "
            f"Je réessaie automatiquement dans 2 minutes, rien n'est supprimé.",
            error_detail=err_tail,
            cooldown_seconds=600,
        )
        job["next_retry_at"] = time.time() + REMUX_RETRY_DELAY_SECONDS
        queue.save(job)


def _handle_remux(job, cfg, queue, notifier):
    streamer = job["streamer"]
    opt_file = job.get("opt_file", "")
    segments = job.get("segments") or []

    # Already remuxed (e.g. crash recovery before state save)
    if not segments:
        _handle_remux_single(job, job.get("raw_file", ""), opt_file, cfg, queue, notifier)
        return

    valid_segments = [
        seg for seg in segments
        if seg.get("raw_file") and os.path.exists(seg["raw_file"]) and os.path.getsize(seg["raw_file"]) > 0
    ]
    if not valid_segments:
        if os.path.exists(opt_file) and os.path.getsize(opt_file) > 0:
            job["segments"] = []
            job["state"] = "pending_upload"
            job["next_retry_at"] = 0.0
            queue.save(job)
            return
        msg = "Aucun segment vidéo (.ts) valide n'a été trouvé avant la conversion FFmpeg. Le job est déplacé dans queue/failed/."
        logging.error(f"[{streamer}] {msg}")
        notifier.notify_error("remux_missing", streamer, msg, error_detail=str(segments), cooldown_seconds=0)
        queue.move_to_failed(job, "no valid segment files")
        return

    # Single valid segment: standard fast remux and carry over its metadata paths
    if len(valid_segments) == 1:
        seg = valid_segments[0]
        job["raw_file"] = seg["raw_file"]
        job["chat_file"] = seg.get("chat_file", "")
        job["chat_gz_file"] = seg.get("chat_gz_file", "")
        job["chapters_list"] = list(seg.get("chapters_list") or job.get("chapters_list") or [])
        _handle_remux_single(job, seg["raw_file"], opt_file, cfg, queue, notifier)
        return

    # Multi-segment concatenation
    ffprobe_path = cfg["ffprobe_path"]
    durations = []
    signatures = []
    for seg in valid_segments:
        dur = get_video_duration(seg["raw_file"], ffprobe_path)
        if dur is None or dur <= 0:
            dur = float(seg.get("duration") or 0.0)
        durations.append(dur)
        signatures.append(probe_stream_signature(seg["raw_file"], ffprobe_path))

    first_sig = signatures[0]
    if first_sig is None or any(sig != first_sig for sig in signatures[1:]):
        detail = "; ".join(f"{os.path.basename(s['raw_file'])}={sig}" for s, sig in zip(valid_segments, signatures))
        _split_job_into_parts(
            job,
            valid_segments,
            queue,
            notifier,
            "Les segments enregistrés après la coupure n'ont pas les mêmes paramètres vidéo/audio (ex. changement de résolution ou de codec).",
            detail,
        )
        return

    concat_list_path = f"{opt_file}.concat.txt"
    logging.info(f"[{streamer}] Concatenation FFmpeg de {len(valid_segments)} segments en cours...")
    try:
        with open(concat_list_path, "w", encoding="utf-8") as cf:
            for seg in valid_segments:
                escaped = os.path.abspath(seg["raw_file"]).replace("'", "'\\''")
                cf.write(f"file '{escaped}'\n")

        cmd_concat = [
            cfg["ffmpeg_path"],
            "-y",
            "-fflags", "+genpts",
            "-err_detect", "ignore_err",
            "-f", "concat",
            "-safe", "0",
            "-i", concat_list_path,
            "-c", "copy",
            "-movflags", "+faststart",
            opt_file,
        ]
        try:
            result = subprocess.run(cmd_concat, capture_output=True, text=True, timeout=3600)
        except Exception as e:
            result = subprocess.CompletedProcess(cmd_concat, returncode=1, stdout="", stderr=str(e))
    finally:
        _safe_remove(concat_list_path)

    if result.returncode == 0 and os.path.exists(opt_file) and os.path.getsize(opt_file) > 0:
        offsets = []
        acc = 0.0
        for d in durations:
            offsets.append(acc)
            acc += max(0.0, d)

        final_vtt = job.get("chat_file", "")
        if final_vtt:
            vtt_specs = [(seg.get("chat_file", ""), off) for seg, off in zip(valid_segments, offsets)]
            has_vtt = merge_vtt_files(vtt_specs, final_vtt)
            job["chat_file"] = final_vtt if has_vtt else ""

        final_gz = job.get("chat_gz_file", "")
        if final_gz:
            gz_specs = [(seg.get("chat_gz_file", ""), off) for seg, off in zip(valid_segments, offsets)]
            has_gz = merge_chat_gz_files(streamer, gz_specs, final_gz)
            job["chat_gz_file"] = final_gz if has_gz else ""

        ch_specs = [(seg.get("chapters_list") or [], off) for seg, off in zip(valid_segments, offsets)]
        job["chapters_list"] = merge_chapters_lists(ch_specs)

        # Clean up temporary segment files (never delete merged final outputs)
        keep_paths = {p for p in (opt_file, job.get("chat_file", ""), job.get("chat_gz_file", "")) if p}
        for seg in valid_segments:
            for key in ("raw_file", "chat_file", "chat_gz_file"):
                p = seg.get(key, "")
                if p and p not in keep_paths:
                    _safe_remove(p)

        job["segments"] = []
        job["raw_file"] = ""
        job["state"] = "pending_upload"
        job["next_retry_at"] = 0.0
        queue.save(job)
        logging.info(
            f"[{streamer}] Concatenation reussie ({len(valid_segments)} segments -> {os.path.basename(opt_file)})."
        )
        return

    job["remux_attempts"] = job.get("remux_attempts", 0) + 1
    err_tail = (result.stderr or "")[-600:]
    logging.error(
        f"[{streamer}] Erreur concat FFmpeg (essai {job['remux_attempts']}/{MAX_REMUX_ATTEMPTS}) : {err_tail}"
    )
    if job["remux_attempts"] >= MAX_REMUX_ATTEMPTS:
        _split_job_into_parts(
            job,
            valid_segments,
            queue,
            notifier,
            f"La concaténation FFmpeg des segments a échoué {MAX_REMUX_ATTEMPTS} fois de suite.",
            err_tail,
        )
    else:
        notifier.notify_error(
            "remux_retry",
            streamer,
            f"La concaténation FFmpeg a planté (essai {job['remux_attempts']}/{MAX_REMUX_ATTEMPTS}). "
            f"Je réessaie dans 2 minutes ; si ça échoue encore, je découperai en parties séparées.",
            error_detail=err_tail,
            cooldown_seconds=600,
        )
        job["next_retry_at"] = time.time() + REMUX_RETRY_DELAY_SECONDS
        queue.save(job)


def _handle_upload(job, cfg, queue, notifier):
    streamer = job["streamer"]
    scfg = cfg.get("streamers", {}).get(streamer, {})
    opt_file = job.get("opt_file", "")
    chat_file = job.get("chat_file", "")
    chat_gz_file = job.get("chat_gz_file", "")
    thumb_file = job.get("thumb_file", "")
    raw_title = job.get("raw_title", "Live")
    date_str = job.get("date_str", datetime.now().strftime("%d-%m-%Y"))
    chapters_list = job.get("chapters_list", [])

    if not os.path.exists(opt_file):
        msg = "Le fichier vidéo converti (.mp4) est introuvable avant l'upload YouTube. Le job est déplacé dans queue/failed/."
        logging.error(f"[{streamer}] {msg} ({opt_file})")
        notifier.notify_error("upload_missing", streamer, msg, error_detail=opt_file, cooldown_seconds=0)
        queue.move_to_failed(job, "opt_file missing")
        return

    # 1. Thumbnail (non-fatal)
    has_thumbnail = job.get("has_thumbnail", False) and os.path.exists(thumb_file)
    if not has_thumbnail and thumb_file:
        logging.info(f"[{streamer}] Creation de la miniature...")
        try:
            has_thumbnail = generate_pro_thumbnail(
                title=raw_title,
                streamer=streamer,
                date_str=date_str,
                base_bg=scfg.get("base_image_path", ""),
                video_path=opt_file,
                output_path=thumb_file,
                text_color=scfg.get("text_color", "white"),
                ffmpeg_path=cfg["ffmpeg_path"],
                ffprobe_path=cfg["ffprobe_path"],
                bg_darken=scfg.get("bg_darken", 0.5),
                chat_gz_path=chat_gz_file,
            )
            job["has_thumbnail"] = has_thumbnail
            queue.save(job)
        except Exception as e:
            logging.error(f"[{streamer}] Echec generation miniature : {e}")
            notifier.notify_error(
                "thumbnail_failed",
                streamer,
                "La génération de la miniature a échoué, mais je continue l'upload YouTube sans miniature pour ne pas bloquer la VOD.",
                error_detail=str(e),
                cooldown_seconds=1800,
            )
            has_thumbnail = False

    # 2. GitHub chat upload (preserve chat_gz_file on failure)
    chat_gh_ref = job.get("chat_gh_ref")
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()
    github_repo = cfg.get("github_chat_repo", "").strip()

    if not chat_gh_ref and chat_gz_file and os.path.exists(chat_gz_file):
        if github_repo and github_token:
            logging.info(f"[{streamer}] Upload du chat vers GitHub Releases...")
            gh_ref, gh_err = upload_chat_to_github(chat_gz_file, github_repo, github_token)
            if gh_ref:
                chat_gh_ref = gh_ref
                job["chat_gh_ref"] = chat_gh_ref
                queue.save(job)
            else:
                job["gh_attempts"] = job.get("gh_attempts", 0) + 1
                if job["gh_attempts"] < MAX_GH_ATTEMPTS:
                    notifier.notify_error(
                        "github_retry",
                        streamer,
                        f"L'envoi du chat vers GitHub Releases a échoué (essai {job['gh_attempts']}/{MAX_GH_ATTEMPTS}). "
                        f"Je garde le fichier et je réessaie dans 10 minutes avant d'envoyer la VOD sur YouTube.",
                        error_detail=gh_err,
                        cooldown_seconds=900,
                    )
                    job["next_retry_at"] = time.time() + GH_RETRY_DELAY_SECONDS
                    queue.save(job)
                    return
                else:
                    dest_path = os.path.join(queue.failed_chats_dir, os.path.basename(chat_gz_file))
                    if os.path.exists(dest_path):
                        stem = os.path.basename(chat_gz_file)
                        dest_path = os.path.join(queue.failed_chats_dir, f"{uuid.uuid4().hex[:6]}_{stem}")
                    try:
                        shutil.move(chat_gz_file, dest_path)
                    except Exception:
                        dest_path = chat_gz_file
                    job["chat_gz_file"] = ""
                    job["saved_failed_chat_path"] = dest_path
                    queue.save(job)
                    notifier.notify_error(
                        "github_failed",
                        streamer,
                        f"Impossible d'envoyer le chat vers GitHub Releases après {MAX_GH_ATTEMPTS} essais. "
                        f"J'ai mis le fichier de côté dans {dest_path} (rien n'est perdu) et j'uploade quand même la VOD sur YouTube sans lien chat.",
                        error_detail=gh_err,
                        cooldown_seconds=0,
                    )
        else:
            logging.warning(f"[{streamer}] GITHUB_TOKEN absent : upload du chat ignore (fichier conserve).")

    # 3. Build YouTube metadata
    yt_title = build_youtube_title(raw_title, streamer, date_str)
    yt_description = build_youtube_description(cfg, raw_title, streamer, date_str, chapters_list, chat_gh_ref)

    meta_json_path = opt_file + ".meta_out.json"
    _safe_remove(meta_json_path)

    cmd_upload = [
        cfg["youtube_uploader_path"],
        "-quiet",
        "-filename", opt_file,
        "-title", yt_title,
        "-description", yt_description,
        "-privacy", "unlisted",
        "-language", "fr",
        "-categoryId", "24",
        "-secrets", cfg["yt_secrets_path"],
        "-cache", cfg["yt_token_path"],
        "-metaJSONout", meta_json_path,
    ]
    if scfg.get("playlist_id"):
        cmd_upload.extend(["-playlistID", scfg["playlist_id"]])
    if cfg.get("general_playlist_id"):
        cmd_upload.extend(["-playlistID", cfg["general_playlist_id"]])
    if has_thumbnail and os.path.exists(thumb_file):
        cmd_upload.extend(["-thumbnail", thumb_file])
    if cfg.get("enable_vtt_captions", True) and chat_file and os.path.exists(chat_file) and os.path.getsize(chat_file) > 10:
        cmd_upload.extend(["-caption", chat_file])

    logging.info(f"[{streamer}] Debut de l'upload YouTube : {yt_title}")
    try:
        upload_result = subprocess.run(cmd_upload, capture_output=True, text=True)
    except Exception as e:
        upload_result = subprocess.CompletedProcess(cmd_upload, returncode=1, stdout="", stderr=str(e))

    if upload_result.returncode == 0:
        yt_video_id = _extract_yt_video_id(meta_json_path)
        _safe_remove(meta_json_path)
        logging.info(f"[{streamer}] Upload reussi (id={yt_video_id or 'inconnu'}).")
        _finalize_uploaded_job(
            job, cfg, queue, notifier, yt_video_id, chat_gh_ref,
            opt_file, thumb_file, chat_file, chat_gz_file,
        )
        return

    stderr_text = upload_result.stderr or upload_result.stdout or ""
    yt_video_id = _extract_yt_video_id(meta_json_path)
    err_kind = classify_youtube_error(stderr_text, meta_json_path)
    _safe_remove(meta_json_path)
    err_tail = stderr_text[-600:]
    logging.error(f"[{streamer}] Echec upload YouTube ({err_kind}) : {err_tail}")

    if err_kind == "thumbnail_only":
        notifier.notify_error(
            "yt_thumbnail_rejected",
            streamer,
            "La VOD est bien passée sur YouTube, par contre YouTube a refusé la miniature. "
            "Pas de ré-upload (pour éviter un doublon) ; tu pourras mettre la miniature à la main si besoin.",
            error_detail=err_tail,
            cooldown_seconds=0,
        )
        _finalize_uploaded_job(
            job, cfg, queue, notifier, yt_video_id, chat_gh_ref,
            opt_file, thumb_file, chat_file, chat_gz_file,
        )
        return

    if err_kind == "invalid_grant":
        notifier.notify_error(
            "yt_oauth_expired",
            streamer,
            "Le token OAuth YouTube a expiré ou a été révoqué — il faut que tu le renouvelles. "
            "Je garde les VOD en attente et je réessaierai automatiquement toutes les 30 minutes dès que ce sera réparé.",
            error_detail=err_tail,
            cooldown_seconds=3600,
        )
        job["next_retry_at"] = time.time() + INVALID_GRANT_RETRY_SECONDS
        queue.save(job)
        return

    if err_kind == "quota_exceeded":
        notifier.notify_error(
            "yt_quota_exceeded",
            streamer,
            "Le quota quotidien d'uploads YouTube est atteint (limite API). "
            "Pas de panique, la VOD reste bien en file d'attente et je retenterai automatiquement dans 2 heures.",
            error_detail=err_tail,
            cooldown_seconds=7200,
        )
        job["next_retry_at"] = time.time() + QUOTA_RETRY_SECONDS
        queue.save(job)
        return

    if err_kind == "invalid_metadata":
        notifier.notify_error(
            "yt_invalid_metadata",
            streamer,
            "YouTube a rejeté les métadonnées (titre ou description invalide). "
            "J'ai gardé tous les fichiers et déplacé le job dans queue/failed/ pour que tu puisses vérifier.",
            error_detail=err_tail,
            cooldown_seconds=0,
        )
        queue.move_to_failed(job, "invalid youtube metadata")
        return

    # Transient error
    job["yt_attempts"] = job.get("yt_attempts", 0) + 1
    if job["yt_attempts"] >= MAX_TRANSIENT_ATTEMPTS:
        notifier.notify_error(
            "yt_failed_final",
            streamer,
            f"L'upload YouTube a échoué {MAX_TRANSIENT_ATTEMPTS} fois malgré les retries. "
            f"Les fichiers sont conservés et le job a été déplacé dans queue/failed/.",
            error_detail=err_tail,
            cooldown_seconds=0,
        )
        queue.move_to_failed(job, f"transient upload failed after {MAX_TRANSIENT_ATTEMPTS} attempts")
    else:
        idx = min(job["yt_attempts"] - 1, len(TRANSIENT_BACKOFF_SECONDS) - 1)
        delay = TRANSIENT_BACKOFF_SECONDS[idx]
        delay_min = max(1, delay // 60)
        notifier.notify_error(
            "yt_transient_retry",
            streamer,
            f"L'upload YouTube a eu un souci temporaire (essai {job['yt_attempts']}/{MAX_TRANSIENT_ATTEMPTS}). "
            f"La VOD est bien sauvegardée, je réessaie dans {delay_min} min.",
            error_detail=err_tail,
            cooldown_seconds=1800,
        )
        job["next_retry_at"] = time.time() + delay
        queue.save(job)


# ---------------------------------------------------------------------------
# YouTube Copyright Check & Anonymous Mirrors (Buzzheavier + Gofile)
# ---------------------------------------------------------------------------

def _extract_yt_video_id(meta_json_path):
    if not meta_json_path or not os.path.exists(meta_json_path):
        return None
    try:
        with open(meta_json_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        if isinstance(meta, dict):
            vid = meta.get("id")
            if isinstance(vid, str) and vid.strip():
                return vid.strip()
    except Exception:
        pass
    return None


def _is_token_expired(expiry_str):
    if not expiry_str:
        return True
    try:
        dt = datetime.fromisoformat(str(expiry_str).replace("Z", "+00:00"))
        now = datetime.now(tz=dt.tzinfo) if dt.tzinfo is not None else datetime.now()
        return (dt - now).total_seconds() < 60
    except Exception:
        return True


def _load_youtube_access_token(secrets_path, token_path, force_refresh=False):
    """Load YouTube OAuth access_token; refresh in memory only without modifying request.token."""
    if not os.path.exists(token_path):
        raise FileNotFoundError(f"Token OAuth introuvable : {token_path}")
    with open(token_path, "r", encoding="utf-8") as f:
        tok_data = json.load(f)

    access_token = tok_data.get("access_token")
    if not force_refresh and access_token and not _is_token_expired(tok_data.get("expiry")):
        return access_token

    refresh_token = tok_data.get("refresh_token")
    if not refresh_token:
        raise ValueError("refresh_token absent dans request.token")
    if not os.path.exists(secrets_path):
        raise FileNotFoundError(f"client_secret introuvable : {secrets_path}")

    with open(secrets_path, "r", encoding="utf-8") as f:
        sec_raw = json.load(f)
    sec = sec_raw.get("installed") or sec_raw.get("web") or sec_raw
    client_id = sec.get("client_id")
    client_secret = sec.get("client_secret")
    token_uri = sec.get("token_uri") or "https://oauth2.googleapis.com/token"
    if not client_id or not client_secret:
        raise ValueError("client_id/client_secret manquants dans client_secret.json")

    form = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(
        token_uri,
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        refreshed = json.loads(resp.read().decode("utf-8"))
    new_token = refreshed.get("access_token")
    if not new_token:
        raise ValueError("Reponse OAuth Google sans access_token")
    return new_token


def check_youtube_video_status(video_id, secrets_path, token_path, block_countries=("FR",)):
    """Check YouTube copyright/region block status via videos.list (1 quota unit).

    Returns (state, reason) where state in {"ok", "blocked", "processing", "unknown"}.
    """
    if not video_id:
        return "unknown", "video_id manquant"

    url = (
        "https://www.googleapis.com/youtube/v3/videos"
        f"?part=status,contentDetails&id={urllib.parse.quote(video_id)}"
    )
    block_set = {c.upper() for c in (block_countries or ())}

    payload = None
    for attempt in range(2):
        try:
            access_token = _load_youtube_access_token(secrets_path, token_path, force_refresh=(attempt == 1))
            req = urllib.request.Request(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0:
                continue
            return "unknown", f"HTTP {e.code}"
        except Exception as e:
            return "unknown", str(e)

    items = payload.get("items") if isinstance(payload, dict) else None
    if not items:
        return "unknown", "video introuvable dans la reponse API"

    item = items[0]
    status = item.get("status") or {}
    content = item.get("contentDetails") or {}
    upload_status = (status.get("uploadStatus") or "").lower()

    if upload_status == "rejected":
        reason = status.get("rejectionReason") or "rejected"
        return "blocked", f"uploadStatus=rejected ({reason})"

    rr = content.get("regionRestriction") or {}
    blocked = [c.upper() for c in (rr.get("blocked") or [])]
    allowed = [c.upper() for c in (rr.get("allowed") or [])]

    if blocked:
        matched = sorted(set(blocked) & block_set)
        if matched:
            return "blocked", f"Bloque dans {', '.join(matched)} ({len(blocked)} pays)"
        if len(blocked) >= 100:
            return "blocked", f"Blocage quasi mondial ({len(blocked)} pays)"

    if allowed:
        if block_set and not (set(allowed) & block_set):
            return "blocked", f"Non autorise en {', '.join(sorted(block_set))} (allowed={len(allowed)} pays)"

    if upload_status == "uploaded":
        return "processing", "uploadStatus=uploaded"
    if upload_status == "processed":
        return "ok", "processed"
    return "unknown", f"uploadStatus={upload_status or 'inconnu'}"


def upload_to_buzzheavier(file_path, curl_path="/usr/bin/curl"):
    """Stream-upload a file anonymously to Buzzheavier via curl PUT."""
    if not file_path or not os.path.exists(file_path):
        return None, "Fichier introuvable"

    raw_name = os.path.basename(file_path)
    clean_name = re.sub(r"[#?&]", "_", raw_name)[:200] or "vod.mp4"
    encoded_name = urllib.parse.quote(clean_name)
    url = f"https://w.buzzheavier.com/{encoded_name}"

    cmd = [
        curl_path,
        "-sS",
        "--fail-with-body",
        "--connect-timeout", "30",
        "--max-time", "7200",
        "-T", file_path,
        url,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=7300)
    except Exception as e:
        return None, str(e)

    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[:300]
        return None, f"curl exit {res.returncode}: {detail}"

    try:
        data = json.loads(res.stdout or "{}")
        inner = data.get("data") if isinstance(data.get("data"), dict) else data
        file_id = inner.get("id")
        if file_id:
            return f"https://buzzheavier.com/{file_id}", None
        return None, f"Reponse JSON sans id : {(res.stdout or '')[:200]}"
    except Exception as e:
        return None, f"Reponse JSON invalide ({e}) : {(res.stdout or '')[:200]}"


def upload_to_gofile(file_path, curl_path="/usr/bin/curl"):
    """Stream-upload a file anonymously to Gofile via curl multipart POST."""
    if not file_path or not os.path.exists(file_path):
        return None, "Fichier introuvable"

    cmd = [
        curl_path,
        "-sS",
        "--fail-with-body",
        "--connect-timeout", "30",
        "--max-time", "7200",
        "-X", "POST",
        "-F", f"file=@{file_path}",
        "https://upload.gofile.io/uploadfile",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=7300)
    except Exception as e:
        return None, str(e)

    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[:300]
        return None, f"curl exit {res.returncode}: {detail}"

    try:
        data = json.loads(res.stdout or "{}")
        if data.get("status") == "ok" and isinstance(data.get("data"), dict):
            dl_page = data["data"].get("downloadPage")
            if dl_page:
                return dl_page, None
        return None, f"Reponse Gofile invalide : {(res.stdout or '')[:200]}"
    except Exception as e:
        return None, f"Reponse JSON invalide ({e}) : {(res.stdout or '')[:200]}"


def upload_to_mirrors(file_path, cfg, streamer, raw_title, video_id, chat_gh_ref=None):
    """Upload a copyright-blocked VOD to both Buzzheavier and Gofile, log links and append mirror_links.log."""
    curl_path = cfg.get("curl_path", "/usr/bin/curl")
    results = {"buzzheavier": None, "gofile": None, "errors": {}}

    logging.info(f"[{streamer}] Upload miroir Buzzheavier en cours...")
    bh_url, bh_err = upload_to_buzzheavier(file_path, curl_path=curl_path)
    if bh_url:
        results["buzzheavier"] = bh_url
        logging.info(f"[{streamer}] Lien Buzzheavier : {bh_url}")
    else:
        results["errors"]["buzzheavier"] = bh_err or "erreur inconnue"
        logging.error(f"[{streamer}] Echec upload Buzzheavier : {bh_err}")

    logging.info(f"[{streamer}] Upload miroir Gofile en cours...")
    gf_url, gf_err = upload_to_gofile(file_path, curl_path=curl_path)
    if gf_url:
        results["gofile"] = gf_url
        logging.info(f"[{streamer}] Lien Gofile : {gf_url}")
    else:
        results["errors"]["gofile"] = gf_err or "erreur inconnue"
        logging.error(f"[{streamer}] Echec upload Gofile : {gf_err}")

    mirror_log_path = os.path.join(cfg["root_dir"], "mirror_links.log")
    yt_url = f"https://youtu.be/{video_id}" if video_id else "N/A"
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    line_parts = [
        f"[{ts}]",
        f"streamer={streamer}",
        f"title={sanitize_youtube_text(raw_title, single_line=True)}",
        f"youtube={yt_url}",
        f"buzzheavier={bh_url or 'FAILED'}",
        f"gofile={gf_url or 'FAILED'}",
    ]
    if chat_gh_ref:
        line_parts.append(f"chat=[TwChat:{chat_gh_ref}]")
    try:
        with open(mirror_log_path, "a", encoding="utf-8") as mf:
            mf.write(" | ".join(line_parts) + "\n")
    except Exception as e:
        logging.error(f"[{streamer}] Impossible d'ecrire dans {mirror_log_path} : {e}")

    return results


def _finalize_uploaded_job(job, cfg, queue, notifier, yt_video_id, chat_gh_ref,
                           opt_file, thumb_file, chat_file, chat_gz_file):
    streamer = job["streamer"]
    _safe_remove(thumb_file)
    _safe_remove(chat_file)
    if chat_gh_ref:
        _safe_remove(chat_gz_file)

    enable_mirror = bool(cfg.get("enable_copyright_mirror", True))
    if (
        enable_mirror
        and yt_video_id
        and os.path.exists(opt_file)
        and check_disk_space(cfg["root_dir"], cfg, notifier) != "critical"
    ):
        delay = max(60, int(cfg.get("copyright_check_delay_seconds", 900)))
        job["state"] = "pending_copyright_check"
        job["yt_video_id"] = yt_video_id
        job["copyright_checks"] = 0
        job["next_retry_at"] = time.time() + delay
        queue.save(job)
        logging.info(
            f"[{streamer}] Verification copyright YouTube programmee dans {delay // 60} min "
            f"(https://youtu.be/{yt_video_id})."
        )
        return

    _safe_remove(opt_file)
    queue.remove(job)


def _handle_copyright_check(job, cfg, queue, notifier):
    streamer = job["streamer"]
    opt_file = job.get("opt_file", "")
    video_id = job.get("yt_video_id", "")
    raw_title = job.get("raw_title", "Live")
    chat_gh_ref = job.get("chat_gh_ref")

    if not opt_file or not os.path.exists(opt_file):
        logging.info(f"[{streamer}] Fichier local deja absent pour check copyright ({video_id}), job retire.")
        queue.remove(job)
        return

    block_countries = cfg.get("copyright_block_countries", ["FR"])
    state, reason = check_youtube_video_status(
        video_id,
        cfg["yt_secrets_path"],
        cfg["yt_token_path"],
        block_countries=block_countries,
    )
    logging.info(f"[{streamer}] Check copyright YouTube ({video_id}) : {state} ({reason})")

    if state == "ok":
        _safe_remove(opt_file)
        queue.remove(job)
        return

    if state == "blocked":
        mirrors = upload_to_mirrors(opt_file, cfg, streamer, raw_title, video_id, chat_gh_ref=chat_gh_ref)
        bh_url = mirrors["buzzheavier"]
        gf_url = mirrors["gofile"]
        links_lines = [
            f"YouTube (bloqué) : https://youtu.be/{video_id}",
            f"Buzzheavier : {bh_url or 'échec'}",
            f"Gofile : {gf_url or 'échec'}",
        ]
        if chat_gh_ref:
            links_lines.append(f"Chat : [TwChat:{chat_gh_ref}]")

        if bh_url or gf_url:
            msg = (
                f"La VOD « {raw_title} » a été bloquée sur YouTube ({reason}). "
                f"J'ai envoyé une copie miroir automatiquement pour ne pas la perdre :\n"
                + "\n".join(links_lines)
            )
            detail = json.dumps(mirrors["errors"], ensure_ascii=False) if mirrors["errors"] else None
            notifier.notify_error("yt_copyright_mirrored", streamer, msg, error_detail=detail, cooldown_seconds=0)
            _safe_remove(opt_file)
            queue.remove(job)
        else:
            msg = (
                f"La VOD « {raw_title} » a été bloquée sur YouTube ({reason}), "
                f"et les uploads miroirs Buzzheavier et Gofile ont tous les deux échoué. "
                f"J'ai gardé la vidéo locale ({opt_file}) et déplacé le job dans queue/failed/."
            )
            notifier.notify_error(
                "yt_copyright_mirror_failed",
                streamer,
                msg,
                error_detail=json.dumps(mirrors["errors"], ensure_ascii=False),
                cooldown_seconds=0,
            )
            queue.move_to_failed(job, "copyright blocked and both mirrors failed")
        return

    # processing or unknown
    checks = job.get("copyright_checks", 0) + 1
    job["copyright_checks"] = checks
    max_checks = max(1, int(cfg.get("copyright_check_max_attempts", 4)))
    if checks < max_checks and check_disk_space(cfg["root_dir"], cfg, notifier) != "critical":
        delay = max(60, int(cfg.get("copyright_check_delay_seconds", 900)))
        job["next_retry_at"] = time.time() + delay
        queue.save(job)
        return

    logging.info(
        f"[{streamer}] Fin de surveillance copyright ({checks}/{max_checks}, dernier etat={state}: {reason}). "
        f"Nettoyage du fichier local."
    )
    _safe_remove(opt_file)
    queue.remove(job)


def upload_worker_loop(cfg, queue, shutdown_event, notifier):
    """Single sequential worker processing remux and upload jobs from the persistent queue."""
    logging.info("[UploadWorker] Demarre.")
    while not shutdown_event.is_set():
        try:
            jobs = queue.list_jobs()
            now = time.time()
            ready_job = None
            next_wake = 30.0

            for job in jobs:
                retry_at = job.get("next_retry_at", 0.0)
                if retry_at <= now:
                    ready_job = job
                    break
                wait_for = retry_at - now
                if wait_for < next_wake:
                    next_wake = wait_for

            if ready_job is None:
                queue.wakeup_event.wait(timeout=max(1.0, next_wake))
                queue.wakeup_event.clear()
                continue

            state = ready_job.get("state", "pending_remux")
            if state == "pending_remux":
                _handle_remux(ready_job, cfg, queue, notifier)
            elif state == "pending_upload":
                _handle_upload(ready_job, cfg, queue, notifier)
            elif state == "pending_copyright_check":
                _handle_copyright_check(ready_job, cfg, queue, notifier)
            else:
                queue.move_to_failed(ready_job, f"unknown state: {state}")
        except Exception as e:
            logging.exception(f"[UploadWorker] Exception inattendue : {e}")
            notifier.notify_error(
                "worker_exception",
                "UploadWorker",
                "Le worker d'upload a rencontré une erreur inattendue, mais il repart après une courte pause.",
                error_detail=str(e),
                cooldown_seconds=1800,
            )
            shutdown_event.wait(30)


# ---------------------------------------------------------------------------
# Stream Capture Loop
# ---------------------------------------------------------------------------

def _pump_streamlink_output(pipe, streamer, tail_buffer, media_clock=None):
    try:
        for raw_line in iter(pipe.readline, ""):
            line = raw_line.strip()
            if not line:
                continue
            tail_buffer.append(line)
            low = line.lower()
            if media_clock is not None:
                if "filtering out segments and pausing stream output" in low:
                    media_clock.pause()
                    logging.info(f"[{streamer}][streamlink] Pub detectee : horloge chat mise en pause.")
                    continue
                if "resuming stream output" in low:
                    media_clock.resume()
                    logging.info(f"[{streamer}][streamlink] Fin de pub : reprise horloge chat.")
                    continue
            if any(k in low for k in ("error", "warning", "ad ", "ads", "ended", "closing")):
                logging.info(f"[{streamer}][streamlink] {line}")
    except Exception:
        pass
    finally:
        try:
            pipe.close()
        except Exception:
            pass


def record_streamer_loop(streamer, cfg, live_monitor, queue, shutdown_event, notifier):
    root_dir = cfg["root_dir"]
    streamer_dir = os.path.join(root_dir, streamer)
    os.makedirs(streamer_dir, exist_ok=True)
    min_bytes = int(cfg.get("min_recording_bytes", 5 * 1024 * 1024))
    max_hls_duration = cfg.get("max_hls_duration", "11h")
    chapter_poll = int(cfg.get("chapter_poll_seconds", 120))
    enable_vtt = bool(cfg.get("enable_vtt_captions", True))
    concat_grace_seconds = max(0, int(cfg.get("concat_grace_seconds", 600)))
    max_concat_total_seconds = max(0, int(cfg.get("max_concat_total_seconds", 37800)))
    ffprobe_path = cfg["ffprobe_path"]

    while not shutdown_event.is_set():
        try:
            if not live_monitor.wait_until_live(streamer, timeout=2.0):
                continue

            status = live_monitor.get_status(streamer)
            if not status.get("is_live"):
                continue

            if check_disk_space(root_dir, cfg, notifier) == "critical":
                shutdown_event.wait(60)
                continue

            session_title = status.get("title") or get_stream_title(streamer, shutdown_event) or "Live"
            safe_title = sanitize_filename(session_title)
            date_str = datetime.now().strftime("%d-%m-%Y")
            file_ts = datetime.now().strftime("%Y%m%d_%H%M%S")

            session_base = f"{safe_title}_{date_str}"
            counter = 1
            original_base = session_base
            while (
                os.path.exists(os.path.join(streamer_dir, f"{session_base}.mp4"))
                or os.path.exists(os.path.join(streamer_dir, f"{session_base}.ts"))
                or os.path.exists(os.path.join(streamer_dir, f"{session_base}_seg1.ts"))
            ):
                session_base = f"{original_base}_part{counter}"
                counter += 1

            opt_file = os.path.join(streamer_dir, f"{session_base}.mp4")
            final_chat_file = os.path.join(streamer_dir, f"{session_base}_chat.vtt")
            final_chat_gz_file = os.path.join(streamer_dir, f"{streamer}_{file_ts}.json.gz")
            thumb_file = os.path.join(streamer_dir, f"{session_base}.jpg")

            segments = []
            total_duration = 0.0
            seg_index = 0

            while not shutdown_event.is_set():
                seg_index += 1
                cur_status = live_monitor.get_status(streamer)
                seg_title = cur_status.get("title") or session_title

                seg_raw_file = os.path.join(streamer_dir, f"{session_base}_seg{seg_index}.ts")
                seg_chat_file = os.path.join(streamer_dir, f"{session_base}_seg{seg_index}_chat.vtt")
                seg_chat_gz_file = os.path.join(streamer_dir, f"{streamer}_{file_ts}_seg{seg_index}.json.gz")

                if seg_index == 1:
                    logging.info(f"[{streamer}] Live detecte : {seg_title}")
                else:
                    logging.info(
                        f"[{streamer}] Reprise du live dans la fenetre de grace (segment {seg_index}) : {seg_title}"
                    )

                stop_aux_event = threading.Event()
                chapters_list = []
                media_clock = StreamMediaClock()
                seg_game = cur_status.get("game_name", "")

                chat_thread = threading.Thread(
                    target=record_chat,
                    args=(streamer, seg_chat_file, seg_chat_gz_file, seg_raw_file, stop_aux_event, enable_vtt, media_clock),
                    daemon=True,
                )
                chapters_thread = threading.Thread(
                    target=track_chapters,
                    args=(streamer, seg_raw_file, seg_title, chapters_list, stop_aux_event, chapter_poll,
                          media_clock, live_monitor, seg_game),
                    daemon=True,
                )
                chat_thread.start()
                chapters_thread.start()

                cmd_record = [
                    cfg["streamlink_path"],
                    "--loglevel", "info",
                    f"twitch.tv/{streamer}",
                    "1080p60,1080p,best",
                    "--twitch-disable-ads",
                    "--hls-duration", max_hls_duration,
                    "-o", seg_raw_file,
                ]
                tail_buffer = deque(maxlen=30)
                proc = subprocess.Popen(
                    cmd_record,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1,
                )
                pump_thread = threading.Thread(
                    target=_pump_streamlink_output,
                    args=(proc.stdout, streamer, tail_buffer, media_clock),
                    daemon=True,
                )
                pump_thread.start()

                while proc.poll() is None:
                    if shutdown_event.is_set():
                        proc.terminate()
                        try:
                            proc.wait(timeout=15)
                        except subprocess.TimeoutExpired:
                            logging.warning(f"[{streamer}] streamlink ne s'est pas arrete proprement, kill force.")
                            proc.kill()
                            proc.wait()
                        break
                    time.sleep(1)

                rc = proc.wait()
                pump_thread.join(timeout=5)

                stop_aux_event.set()
                chat_thread.join(timeout=15)
                chapters_thread.join(timeout=10)

                if media_clock.ad_breaks > 0:
                    logging.info(
                        f"[{streamer}] Synchronisation chat : {media_clock.ad_breaks} coupure(s) pub "
                        f"({media_clock.total_paused:.1f}s compensees)."
                    )

                # Clear cached live flag so grace-period wait requires a fresh GQL confirmation
                live_monitor.mark_offline(streamer)

                tail_text = "\n".join(tail_buffer)
                is_normal_end = "no playable streams found" in tail_text.lower()
                if rc != 0 and not shutdown_event.is_set() and not is_normal_end:
                    logging.warning(f"[{streamer}] streamlink s'est termine avec le code {rc} : {tail_text}")
                    notifier.notify_error(
                        "streamlink_crash",
                        streamer,
                        f"streamlink s'est coupé avec un code d'erreur ({rc}) pendant l'enregistrement. "
                        f"Si la vidéo dépasse le seuil minimum, j'attends {concat_grace_seconds // 60} min au cas où le live reprend pour recoller la suite.",
                        error_detail=tail_text or f"returncode={rc}",
                        cooldown_seconds=900,
                    )

                if os.path.exists(seg_raw_file) and os.path.getsize(seg_raw_file) > min_bytes:
                    seg_dur = get_video_duration(seg_raw_file, ffprobe_path) or 0.0
                    segments.append({
                        "raw_file": seg_raw_file,
                        "chat_file": seg_chat_file if (enable_vtt and os.path.exists(seg_chat_file)) else "",
                        "chat_gz_file": seg_chat_gz_file if os.path.exists(seg_chat_gz_file) else "",
                        "chapters_list": list(chapters_list),
                        "duration": seg_dur,
                    })
                    total_duration += max(0.0, seg_dur)
                else:
                    _safe_remove(seg_raw_file)
                    _safe_remove(seg_chat_file)
                    _safe_remove(seg_chat_gz_file)

                if (
                    shutdown_event.is_set()
                    or not segments
                    or concat_grace_seconds <= 0
                    or (max_concat_total_seconds > 0 and total_duration >= max_concat_total_seconds)
                ):
                    break

                # Grace period: wait up to concat_grace_seconds for the streamer to come back online
                logging.info(
                    f"[{streamer}] Fin de segment ({len(segments)} seg, {int(total_duration)}s). "
                    f"Attente de {concat_grace_seconds}s avant envoi pour concatener si reprise..."
                )
                deadline = time.monotonic() + concat_grace_seconds
                reconnected = False
                while not shutdown_event.is_set():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    if live_monitor.wait_until_live(streamer, timeout=min(2.0, remaining)):
                        if live_monitor.get_status(streamer).get("is_live"):
                            reconnected = True
                            break

                if not reconnected:
                    break

            if segments:
                job = {
                    "streamer": streamer,
                    "raw_title": session_title,
                    "date_str": date_str,
                    "raw_file": segments[0]["raw_file"],
                    "opt_file": opt_file,
                    "chat_file": final_chat_file if enable_vtt else "",
                    "chat_gz_file": final_chat_gz_file,
                    "thumb_file": thumb_file,
                    "chapters_list": list(segments[0]["chapters_list"]),
                    "segments": segments,
                    "state": "pending_remux",
                }
                queue.enqueue(job)
                logging.info(
                    f"[{streamer}] Session ajoutee a la file d'attente "
                    f"({len(segments)} segment(s) -> {os.path.basename(opt_file)})."
                )

            if shutdown_event.wait(5):
                break
        except Exception as e:
            logging.exception(f"[{streamer}] Exception dans la boucle de capture : {e}")
            notifier.notify_error(
                "capture_thread_error",
                streamer,
                "Le thread d'enregistrement a planté de façon inattendue, mais il est rattrapé et repart dans 30 secondes.",
                error_detail=str(e),
                cooldown_seconds=1800,
            )
            shutdown_event.wait(30)


# ---------------------------------------------------------------------------
# Entry Point
# ---------------------------------------------------------------------------

def main():
    load_dotenv(DEFAULT_ENV_PATH)
    cfg = load_config(DEFAULT_CONFIG_PATH)
    setup_logging(cfg["root_dir"])

    shutdown_event = threading.Event()

    def _handle_signal(signum, _frame):
        sig_name = signal.Signals(signum).name if signum in (signal.SIGINT, signal.SIGTERM) else str(signum)
        logging.info(f"Signal {sig_name} recu. Finalisation des enregistrements en cours...")
        shutdown_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    notifier = DiscordNotifier(
        webhook_url=os.environ.get("DISCORD_WEBHOOK_URL", ""),
        user_id=os.environ.get("DISCORD_USER_ID", ""),
    )
    queue = JobQueue(cfg["root_dir"])
    twitch_client_id = os.environ.get("TWITCH_CLIENT_ID", "").strip()
    twitch_client_secret = os.environ.get("TWITCH_CLIENT_SECRET", "").strip()
    helix_client = None
    if twitch_client_id and twitch_client_secret:
        helix_client = TwitchHelixClient(twitch_client_id, twitch_client_secret)
        logging.info("Mode detection live : Twitch Helix API (avec fallback GQL)")
    else:
        logging.info("Mode detection live : Twitch GQL")

    live_monitor = LiveMonitor(
        streamers=list(cfg["streamers"].keys()),
        streamlink_path=cfg["streamlink_path"],
        poll_interval=cfg.get("poll_interval_seconds", 25),
        shutdown_event=shutdown_event,
        notifier=notifier,
        helix_client=helix_client,
        cfg=cfg,
    )

    logging.info(f"Demarrage du DVR Twitch ({len(cfg['streamers'])} streamers surveilles)")

    live_monitor.start()

    worker_thread = threading.Thread(
        target=upload_worker_loop,
        args=(cfg, queue, shutdown_event, notifier),
        name="UploadWorker",
        daemon=True,
    )
    worker_thread.start()

    capture_threads = []
    for streamer_name in cfg["streamers"].keys():
        t = threading.Thread(
            target=record_streamer_loop,
            args=(streamer_name, cfg, live_monitor, queue, shutdown_event, notifier),
            name=f"Capture-{streamer_name}",
            daemon=True,
        )
        t.start()
        capture_threads.append(t)

    try:
        while not shutdown_event.is_set():
            shutdown_event.wait(1.0)
    finally:
        shutdown_event.set()
        queue.wakeup_event.set()
        live_monitor.join(timeout=5)
        for t in capture_threads:
            t.join(timeout=30)
        worker_thread.join(timeout=10)
        logging.info("Arret complet effectue.")


if __name__ == "__main__":
    main()
