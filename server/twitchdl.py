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

from PIL import Image, ImageDraw, ImageFilter, ImageFont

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


def fetch_batch_live_status(streamers):
    """Fetch live status and title for all streamers in a single batched Twitch GraphQL request."""
    aliases = {}
    fields = []
    for idx, streamer in enumerate(streamers):
        alias = f"u{idx}"
        safe_login = re.sub(r"[^a-z0-9_]", "", streamer.lower())
        aliases[alias] = streamer
        fields.append(f'{alias}: user(login: "{safe_login}") {{ stream {{ id title type }} }}')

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
            result[streamer] = {
                "is_live": True,
                "title": stream_obj.get("title") or "Live",
                "stream_id": stream_obj.get("id"),
                "updated_at": now,
            }
        else:
            result[streamer] = {
                "is_live": False,
                "title": None,
                "stream_id": None,
                "updated_at": now,
            }
    return result


class LiveMonitor:
    """Central polling thread querying Twitch GQL once per interval for all configured streamers."""

    def __init__(self, streamers, streamlink_path, poll_interval, shutdown_event, notifier):
        self.streamers = list(streamers)
        self.streamlink_path = streamlink_path
        self.poll_interval = max(10, int(poll_interval))
        self.shutdown_event = shutdown_event
        self.notifier = notifier

        self._lock = threading.Lock()
        self._status = {
            s: {"is_live": False, "title": None, "stream_id": None, "updated_at": 0.0}
            for s in self.streamers
        }
        self._events = {s: threading.Event() for s in self.streamers}
        self._consecutive_failures = 0
        self._outage_start = None
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="LiveMonitor", daemon=True)
        self._thread.start()

    def join(self, timeout=None):
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def get_status(self, streamer):
        with self._lock:
            return dict(self._status.get(streamer, {"is_live": False, "title": None, "stream_id": None}))

    def wait_until_live(self, streamer, timeout=None):
        ev = self._events[streamer]
        if ev.is_set():
            return True
        return ev.wait(timeout=timeout)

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
                "stream_id": prev.get("stream_id") if is_live else None,
                "updated_at": now,
            }
        self._update_statuses(updates)

    def _run(self):
        while not self.shutdown_event.is_set():
            try:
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
                    f"[LiveMonitor] Echec GQL Twitch ({self._consecutive_failures}) : {e}"
                )
                if self._consecutive_failures >= 3:
                    self._poll_fallback_streamlink()
                if outage_duration >= GQL_ALERT_THRESHOLD_SECONDS:
                    self.notifier.notify_error(
                        "gql_outage",
                        "LiveMonitor",
                        "La détection des lives via l'API GraphQL de Twitch ne répond plus depuis plus de 5 minutes. "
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


def generate_pro_thumbnail(title, streamer, date_str, base_bg, video_path, output_path, text_color,
                           ffmpeg_path="/usr/bin/ffmpeg", ffprobe_path="/usr/bin/ffprobe"):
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
        bg_dark = Image.new("RGB", bg.size, (0, 0, 0))
        bg = Image.blend(bg, bg_dark, 0.5)

        dur = get_video_duration(video_path, ffprobe_path)
        if dur is not None and dur > 0:
            timestamps = [min(1200.0, dur * 0.2), dur * 0.5, dur * 0.75]
        else:
            # Unknown duration: extract a single safe frame near the start
            timestamps = [10.0]

        for ts, tmp_path in zip(timestamps, tmp_files):
            extract_frame(video_path, ts, tmp_path, ffmpeg_path)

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

def track_chapters(streamer, raw_file, first_title, chapters_list, stop_event, chapter_poll_seconds=120):
    while not os.path.exists(raw_file) and not stop_event.is_set():
        time.sleep(0.5)
    if stop_event.is_set():
        return

    start_time = time.time()
    clean_first = sanitize_youtube_text(first_title, single_line=True) or "Live"
    chapters_list.append(f"00:00 {clean_first}")
    last_title = clean_first

    while not stop_event.is_set():
        if stop_event.wait(chapter_poll_seconds):
            break

        current_title = get_stream_title(streamer, shutdown_event=stop_event)
        if not current_title or current_title == "Live":
            continue
        clean_current = sanitize_youtube_text(current_title, single_line=True)
        if clean_current and clean_current != last_title:
            elapsed = time.time() - start_time
            if elapsed >= 10:
                chapters_list.append(f"{format_chapter_time(elapsed)} {clean_current}")
                last_title = clean_current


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


def record_chat(streamer, chat_file, json_gz_file, raw_file, stop_event, enable_vtt=True):
    while not os.path.exists(raw_file) and not stop_event.is_set():
        time.sleep(0.5)
    if stop_event.is_set():
        return

    start_time = time.time()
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

                                elapsed = time.time() - start_time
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

                        if vtt_handle:
                            current_time = time.time() - start_time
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
            end_time = time.time() - start_time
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

def _handle_remux(job, cfg, queue, notifier):
    streamer = job["streamer"]
    raw_file = job.get("raw_file", "")
    opt_file = job.get("opt_file", "")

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
        logging.info(f"[{streamer}] Upload reussi. Nettoyage...")
        _safe_remove(opt_file)
        _safe_remove(thumb_file)
        _safe_remove(chat_file)
        _safe_remove(meta_json_path)
        if chat_gh_ref:
            _safe_remove(chat_gz_file)
        queue.remove(job)
        return

    stderr_text = upload_result.stderr or upload_result.stdout or ""
    err_kind = classify_youtube_error(stderr_text, meta_json_path)
    _safe_remove(meta_json_path)
    err_tail = stderr_text[-600:]
    logging.error(f"[{streamer}] Echec upload YouTube ({err_kind}) : {err_tail}")

    if err_kind == "thumbnail_only":
        notifier.notify_error(
            "yt_thumbnail_rejected",
            streamer,
            "La VOD est bien passée sur YouTube, par contre YouTube a refusé la miniature. "
            "J'ai nettoyé la vidéo locale pour éviter un doublon ; tu pourras mettre la miniature à la main si besoin.",
            error_detail=err_tail,
            cooldown_seconds=0,
        )
        _safe_remove(opt_file)
        _safe_remove(thumb_file)
        _safe_remove(chat_file)
        if chat_gh_ref:
            _safe_remove(chat_gz_file)
        queue.remove(job)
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

def _pump_streamlink_output(pipe, streamer, tail_buffer):
    try:
        for raw_line in iter(pipe.readline, ""):
            line = raw_line.strip()
            if not line:
                continue
            tail_buffer.append(line)
            low = line.lower()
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

    while not shutdown_event.is_set():
        try:
            if not live_monitor.wait_until_live(streamer, timeout=2.0):
                continue

            status = live_monitor.get_status(streamer)
            if not status.get("is_live"):
                continue

            raw_title = status.get("title") or get_stream_title(streamer, shutdown_event) or "Live"
            safe_title = sanitize_filename(raw_title)
            date_str = datetime.now().strftime("%d-%m-%Y")
            file_ts = datetime.now().strftime("%Y%m%d_%H%M%S")

            base_name = f"{safe_title}_{date_str}"
            counter = 1
            original_base = base_name
            while (
                os.path.exists(os.path.join(streamer_dir, f"{base_name}.mp4"))
                or os.path.exists(os.path.join(streamer_dir, f"{base_name}.ts"))
            ):
                base_name = f"{original_base}_part{counter}"
                counter += 1

            raw_file = os.path.join(streamer_dir, f"{base_name}.ts")
            opt_file = os.path.join(streamer_dir, f"{base_name}.mp4")
            chat_file = os.path.join(streamer_dir, f"{base_name}_chat.vtt")
            chat_gz_file = os.path.join(streamer_dir, f"{streamer}_{file_ts}.json.gz")
            thumb_file = os.path.join(streamer_dir, f"{base_name}.jpg")

            logging.info(f"[{streamer}] Live detecte : {raw_title}")

            stop_aux_event = threading.Event()
            chapters_list = []

            chat_thread = threading.Thread(
                target=record_chat,
                args=(streamer, chat_file, chat_gz_file, raw_file, stop_aux_event, enable_vtt),
                daemon=True,
            )
            chapters_thread = threading.Thread(
                target=track_chapters,
                args=(streamer, raw_file, raw_title, chapters_list, stop_aux_event, chapter_poll),
                daemon=True,
            )
            chat_thread.start()
            chapters_thread.start()

            cmd_record = [
                cfg["streamlink_path"],
                f"twitch.tv/{streamer}",
                "1080p60,1080p,best",
                "--twitch-disable-ads",
                "--hls-duration", max_hls_duration,
                "-o", raw_file,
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
                args=(proc.stdout, streamer, tail_buffer),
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

            if rc != 0 and not shutdown_event.is_set():
                tail_text = "\n".join(tail_buffer)
                logging.warning(f"[{streamer}] streamlink s'est termine avec le code {rc} : {tail_text}")
                notifier.notify_error(
                    "streamlink_crash",
                    streamer,
                    f"streamlink s'est coupé avec un code d'erreur ({rc}) pendant l'enregistrement. "
                    f"Si la vidéo dépasse le seuil minimum, elle part quand même en traitement et je continue de surveiller le live.",
                    error_detail=tail_text or f"returncode={rc}",
                    cooldown_seconds=900,
                )

            if os.path.exists(raw_file) and os.path.getsize(raw_file) > min_bytes:
                job = {
                    "streamer": streamer,
                    "raw_title": raw_title,
                    "date_str": date_str,
                    "raw_file": raw_file,
                    "opt_file": opt_file,
                    "chat_file": chat_file if (enable_vtt and os.path.exists(chat_file)) else "",
                    "chat_gz_file": chat_gz_file if os.path.exists(chat_gz_file) else "",
                    "thumb_file": thumb_file,
                    "chapters_list": list(chapters_list),
                    "state": "pending_remux",
                }
                queue.enqueue(job)
                logging.info(f"[{streamer}] Enregistrement ajoute a la file d'attente ({os.path.basename(raw_file)}).")
            else:
                _safe_remove(raw_file)
                _safe_remove(chat_file)
                _safe_remove(chat_gz_file)

            # Small cooldown before re-checking live state (do not miss quick restarts)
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
    live_monitor = LiveMonitor(
        streamers=list(cfg["streamers"].keys()),
        streamlink_path=cfg["streamlink_path"],
        poll_interval=cfg.get("poll_interval_seconds", 25),
        shutdown_event=shutdown_event,
        notifier=notifier,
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
