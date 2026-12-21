"""Shared constants, text/metadata helpers, disk guard, and ad-aware media clock."""

import logging
import os
import re
import shutil
import threading
import time
import unicodedata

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


def _safe_remove(path):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def remove_accents(input_str):
    nfkd_form = unicodedata.normalize("NFKD", input_str)
    return "".join(c for c in nfkd_form if not unicodedata.combining(c))


def sanitize_filename(name):
    clean = re.sub(r'[\\/*?:"<>|;,\x00-\x1f\x7f]', "", name or "")
    clean = clean.replace("\n", " ").replace("\r", "").strip()
    clean = re.sub(r"\s+", " ", clean)[:100]
    return clean or "Live"


def sanitize_discord_text(text, max_len=300):
    """Collapse control chars and neutralize Discord Markdown links/mentions/code fences."""
    if not text:
        return ""
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text))
    s = s.replace("```", "'''")
    s = s.replace("[", "(").replace("]", ")")
    s = s.replace("<", "‹").replace(">", "›")
    s = s.replace("@", "@\u200b")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_len]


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


def build_playlist_lines(cfg, current_streamer=None):
    """Generate deduplicated playlist URLs from config respecting per-streamer isolation flags."""
    urls = []
    seen = set()

    def _add(url):
        if url and url not in seen:
            seen.add(url)
            urls.append(url)

    streamers = cfg.get("streamers", {})
    if current_streamer is not None:
        cur_scfg = streamers.get(current_streamer, {})
        if not cur_scfg.get("include_in_general_playlist", True):
            if cur_scfg.get("include_in_description", True):
                pid = cur_scfg.get("playlist_id", "").strip()
                if pid:
                    _add(f"https://youtube.com/playlist?list={pid}")
            return urls

    general_id = cfg.get("general_playlist_id", "").strip()
    if general_id:
        _add(f"https://youtube.com/playlist?list={general_id}")

    for scfg in streamers.values():
        if not scfg.get("include_in_description", True):
            continue
        pid = scfg.get("playlist_id", "").strip()
        if pid:
            _add(f"https://youtube.com/playlist?list={pid}")

    for extra_url in cfg.get("extra_description_playlists", []):
        _add(extra_url.strip())

    return urls


_CHAPTER_CAT_RE = re.compile(r"^\d{1,2}:\d{2}(?::\d{2})?\s*\[([^\[\]\n]{1,64})\]")


def extract_categories_from_chapters(chapters_list):
    """Extract deduplicated stream categories/games from chapter lines in order."""
    seen = set()
    cats = []
    for raw in (chapters_list or []):
        m = _CHAPTER_CAT_RE.match(str(raw or "").strip())
        if not m:
            continue
        cat = sanitize_youtube_text(m.group(1), single_line=True).strip()
        if not cat:
            continue
        key = cat.lower()
        if key not in seen:
            seen.add(key)
            cats.append(cat)
    return cats


def build_youtube_description(cfg, raw_title, streamer, date_str, chapters_list, chat_gh_ref=None):
    """Build YouTube description with dynamic playlists and safe length capping preserving [TwChat:...]."""
    safe_title = sanitize_youtube_text(raw_title, single_line=True) or "Live"
    safe_chapters = [sanitize_youtube_text(ch, single_line=True) for ch in (chapters_list or []) if ch]
    chapters_section = (
        "\n\n# Chapitres :\n" + "\n".join(safe_chapters)
        if len(safe_chapters) >= 3
        else ""
    )
    categories = extract_categories_from_chapters(safe_chapters)
    cat_line = ""
    if categories:
        label = "Catégories" if len(categories) > 1 else "Catégorie"
        cat_line = f"\n{label} : {', '.join(categories)}"
    chat_tag = f"\n\n[TwChat:{chat_gh_ref}]" if chat_gh_ref else ""
    playlist_urls = build_playlist_lines(cfg, current_streamer=streamer)
    playlists_section = (
        "# Playlists :\n" + "\n".join(playlist_urls)
        if playlist_urls
        else ""
    )
    middle_parts = [p for p in (playlists_section,) if p]
    middle_block = "\n\n" + "\n\n".join(middle_parts) if middle_parts else ""

    is_kick = str((cfg.get("streamers") or {}).get(streamer, {}).get("platform") or "twitch").strip().lower() == "kick"
    if is_kick:
        description = (
            f"# Info :\n"
            f"Les VOD sont générées directement depuis le flux Kick afin de rester accessibles en cas de suppression ou de coupure.\n"
            f"Cependant, certaines productions bloquent la publication sur YouTube. Dans ce cas, contactez-moi sur Discord @squircleunderscore"
            f"{cat_line}"
            f"{middle_block}"
            f"{chapters_section}\n\n"
            f"{safe_title}\n"
            f"{date_str}\n"
            f"{streamer}"
            f"{chat_tag}"
        )
    else:
        description = (
            f"# Accéder au chat :\n"
            f"Pour une expérience la plus proche de Twitch, utilisez le script de R1 qui affiche un panneau à côté ou en dessous de la vidéo. Il conserve les emotes et permet même de rechercher des messages sur tout un stream. Installation en 3 clics : https://github.com/SquircleUnderscore/twitch-chats\n"
            f"Vous pouvez aussi activer les sous-titres YouTube, mais c'est moins ergonomique.\n\n"
            f"# Info :\n"
            f"Les VOD sont générées directement depuis le flux Twitch afin de conserver les musiques et de rester accessibles en cas de ban, de réclamation des ayants droit ou au-delà des 60 jours de conservation de Twitch.\n"
            f"Cependant, certaines productions bloquent la publication sur YouTube. Dans ce cas, contactez-moi sur Discord @squircleunderscore"
            f"{cat_line}"
            f"{middle_block}"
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


def get_disk_stats(root_dir):
    usage = shutil.disk_usage(root_dir)
    gb = 1024 ** 3
    free_gb = usage.free / gb
    total_gb = usage.total / gb
    used_gb = usage.used / gb
    used_pct = (usage.used / usage.total * 100.0) if usage.total else 0.0
    return {
        "free_gb": round(free_gb, 2),
        "used_gb": round(used_gb, 2),
        "total_gb": round(total_gb, 2),
        "used_percent": round(used_pct, 1),
    }


def check_disk_space(root_dir, cfg, notifier=None):
    """Check free disk space under root_dir, alert Discord on low/critical thresholds, and return status."""
    min_free_gb = float(cfg.get("min_free_disk_gb", 20))
    critical_free_gb = float(cfg.get("critical_free_disk_gb", 5))
    try:
        stats = get_disk_stats(root_dir)
        free_gb = stats["free_gb"]
        total_gb = stats["total_gb"]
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
