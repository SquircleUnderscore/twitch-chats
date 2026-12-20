"""Discord webhook error notifications with ping and per-(category, streamer) cooldown."""

import json
import logging
import threading
import time
import urllib.request

from twitch_dvr.utils import MAX_DISCORD_CONTENT_LEN, USER_AGENT_DISCORD


class DiscordNotifier:
    """Sends natural French error notifications to Discord with ping and cooldown."""

    def __init__(self, webhook_url="", user_id=""):
        self.webhook_url = (webhook_url or "").strip()
        self.user_id = (user_id or "").strip()
        self._lock = threading.Lock()
        self._last_sent = {}

    def build_payload(self, streamer, natural_message, error_detail=None, ping=True):
        prefix = f"<@{self.user_id}> " if (ping and self.user_id) else ""
        context = f"[{streamer}] " if streamer else ""
        body = f"{prefix}{context}{natural_message}".strip()

        if error_detail:
            detail_clean = str(error_detail).strip().replace("```", "'''")
            header_and_fence = "\n```\n\n```"
            remaining = MAX_DISCORD_CONTENT_LEN - len(body) - len(header_and_fence)
            if remaining > 40:
                if len(detail_clean) > remaining:
                    detail_clean = detail_clean[: remaining - 3] + "..."
                body = f"{body}\n```\n{detail_clean}\n```"

        if len(body) > MAX_DISCORD_CONTENT_LEN:
            body = body[: MAX_DISCORD_CONTENT_LEN - 3] + "..."

        payload = {"content": body}
        if ping and self.user_id:
            payload["allowed_mentions"] = {"users": [self.user_id]}
        else:
            payload["allowed_mentions"] = {"parse": []}
        return payload

    def notify_error(self, category, streamer, natural_message, error_detail=None, cooldown_seconds=1800, ping=True):
        if not self.webhook_url:
            return False

        key = (category, streamer or "_global_")
        now = time.monotonic()
        with self._lock:
            last = self._last_sent.get(key)
            if last is not None and (now - last) < cooldown_seconds:
                return False
            self._last_sent[key] = now

        payload = self.build_payload(streamer, natural_message, error_detail, ping=ping)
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
