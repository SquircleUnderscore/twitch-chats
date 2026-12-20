"""Twitch live status detection via Helix API (primary), batched GraphQL (fallback), and streamlink."""

import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from twitch_dvr.utils import (
    GQL_ALERT_THRESHOLD_SECONDS,
    TWITCH_GQL_CLIENT_ID,
    TWITCH_GQL_URL,
    check_disk_space,
)


def check_is_live_streamlink(streamer, streamlink_path):
    cmd = [streamlink_path, f"twitch.tv/{streamer}", "best", "--stream-url"]
    try:
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        return result.returncode == 0
    except Exception:
        return False


def check_kick_live_streamlink(channel, streamlink_path):
    """Check whether a Kick channel is live via streamlink --json (no browser challenge)."""
    safe_channel = re.sub(r"[^a-zA-Z0-9_-]", "", str(channel or ""))
    if not safe_channel:
        return None
    cmd = [
        streamlink_path,
        "--webbrowser=false",
        "--json",
        f"https://kick.com/{safe_channel}",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=20)
    except Exception as e:
        logging.warning(f"[LiveMonitor][Kick] Verification echouee pour {safe_channel} : {e}")
        return None

    data = {}
    if res.stdout:
        try:
            parsed = json.loads(res.stdout)
            if isinstance(parsed, dict):
                data = parsed
        except Exception:
            data = {}

    now = time.time()
    if res.returncode == 0 and isinstance(data.get("streams"), dict) and data["streams"]:
        meta = data.get("metadata") or {}
        raw_id = meta.get("id")
        return {
            "is_live": True,
            "title": meta.get("title") or "Live",
            "game_name": meta.get("category") or "",
            "stream_id": str(raw_id) if raw_id is not None else None,
            "updated_at": now,
        }

    err_text = f"{data.get('error', '')} {res.stderr or ''} {res.stdout or ''}".lower()
    if "no playable streams found" in err_text:
        return {
            "is_live": False,
            "title": None,
            "game_name": "",
            "stream_id": None,
            "updated_at": now,
        }

    logging.warning(
        f"[LiveMonitor][Kick] Verification echouee pour {safe_channel} : {err_text.strip()[:200]}"
    )
    return None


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
    if not streamers:
        return {}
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
    """Central polling thread supporting hot-reloaded streamer list, SQLite status sync, and heartbeats."""

    def __init__(self, streamers, streamlink_path, poll_interval, shutdown_event, notifier,
                 helix_client=None, config_store=None, db=None, mode_label="Twitch GQL"):
        self.streamlink_path = streamlink_path
        self.poll_interval = max(10, int(poll_interval))
        self.shutdown_event = shutdown_event
        self.notifier = notifier
        self.helix_client = helix_client
        self.config_store = config_store
        self.db = db
        self.mode_label = mode_label
        self.started_at = time.time()

        self._lock = threading.Lock()
        self._streamers = list(streamers)
        self._status = {
            s: {"is_live": False, "title": None, "game_name": "", "stream_id": None, "updated_at": 0.0}
            for s in self._streamers
        }
        self._events = {s: threading.Event() for s in self._streamers}
        self._consecutive_failures = 0
        self._outage_start = None
        self._poll_count = 0
        self._last_kick_poll = 0.0
        self._thread = None

    def start(self):
        self._thread = threading.Thread(target=self._run, name="LiveMonitor", daemon=True)
        self._thread.start()

    def join(self, timeout=None):
        if self._thread is not None:
            self._thread.join(timeout=timeout)

    def set_streamers(self, streamers):
        """Hot-update monitored streamer list without restarting the monitor thread."""
        new_list = list(streamers)
        with self._lock:
            removed = set(self._streamers) - set(new_list)
            self._streamers = new_list
            for s in new_list:
                self._status.setdefault(
                    s, {"is_live": False, "title": None, "game_name": "", "stream_id": None, "updated_at": 0.0}
                )
                self._events.setdefault(s, threading.Event())
            for s in removed:
                self._status.pop(s, None)
                ev = self._events.pop(s, None)
                if ev:
                    ev.clear()
        if self.db is not None:
            for s in removed:
                self.db.remove_live_status(s)

    def get_streamers(self):
        with self._lock:
            return list(self._streamers)

    def get_status(self, streamer):
        with self._lock:
            return dict(
                self._status.get(streamer, {"is_live": False, "title": None, "game_name": "", "stream_id": None})
            )

    def wait_until_live(self, streamer, timeout=None):
        with self._lock:
            ev = self._events.setdefault(streamer, threading.Event())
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
                if streamer not in self._events:
                    continue
                self._status[streamer] = info
                if info["is_live"]:
                    self._events[streamer].set()
                else:
                    self._events[streamer].clear()

        if self.db is not None:
            for streamer, info in updates.items():
                self.db.upsert_live_status(
                    streamer,
                    is_live=info["is_live"],
                    title=info.get("title") or "",
                    game_name=info.get("game_name") or "",
                )

    def _poll_fallback_streamlink(self, streamers):
        now = time.time()
        updates = {}
        for streamer in streamers:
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

    def _split_streamers_by_platform(self, streamers, cfg):
        streamers_cfg = (cfg or {}).get("streamers", {})
        twitch_list = []
        kick_list = []
        for s in streamers:
            platform = str(streamers_cfg.get(s, {}).get("platform") or "twitch").strip().lower()
            if platform == "kick":
                kick_list.append(s)
            else:
                twitch_list.append(s)
        return twitch_list, kick_list

    def _poll_kick_streamers(self, kick_streamers):
        updates = {}
        for channel in kick_streamers:
            if self.shutdown_event.is_set():
                return
            info = check_kick_live_streamlink(channel, self.streamlink_path)
            if info is not None:
                updates[channel] = info
        if updates:
            self._update_statuses(updates)

    def _run(self):
        while not self.shutdown_event.is_set():
            self._poll_count += 1
            cfg = self.config_store.get() if self.config_store is not None else None
            if cfg and (self._poll_count == 1 or self._poll_count % 10 == 0):
                check_disk_space(cfg["root_dir"], cfg, self.notifier)

            streamers = self.get_streamers()
            if self.db is not None:
                self.db.update_heartbeat(
                    "dvr",
                    pid=os.getpid(),
                    mode=self.mode_label,
                    started_at=self.started_at,
                    extra={"monitored_streamers": len(streamers)},
                )

            twitch_streamers, kick_streamers = self._split_streamers_by_platform(streamers, cfg)

            if twitch_streamers:
                try:
                    if self.helix_client is not None:
                        try:
                            updates = self.helix_client.fetch_streams(twitch_streamers)
                        except Exception as helix_err:
                            logging.warning(f"[LiveMonitor] Echec Helix ({helix_err}), fallback GQL...")
                            updates = fetch_batch_live_status(twitch_streamers)
                    else:
                        updates = fetch_batch_live_status(twitch_streamers)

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
                        self._poll_fallback_streamlink(twitch_streamers)
                    if outage_duration >= GQL_ALERT_THRESHOLD_SECONDS:
                        self.notifier.notify_error(
                            "gql_outage",
                            "LiveMonitor",
                            "La détection des lives via l'API Twitch ne répond plus depuis plus de 5 minutes. "
                            "J'ai basculé temporairement sur streamlink pour ne rien rater, le temps que ça revienne.",
                            error_detail=str(e),
                            cooldown_seconds=3600,
                        )

            if kick_streamers:
                kick_interval = max(15, int((cfg or {}).get("kick_poll_interval_seconds", 45)))
                now_m = time.monotonic()
                if self._last_kick_poll == 0.0 or (now_m - self._last_kick_poll) >= kick_interval:
                    self._poll_kick_streamers(kick_streamers)
                    self._last_kick_poll = time.monotonic()

            self.shutdown_event.wait(self.poll_interval)
