"""Configuration loading, atomic saving, and mtime-based hot-reload."""

import copy
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import threading

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_ENV_PATH = os.path.join(BASE_DIR, ".env")
DEFAULT_CONFIG_PATH = os.path.join(BASE_DIR, "config.json")


def load_dotenv(env_path=DEFAULT_ENV_PATH):
    """Load key=value pairs from a .env file into os.environ without overriding existing vars."""
    if not env_path or not os.path.exists(env_path):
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


def _normalize_config(cfg):
    backgrounds_dir = cfg.get("backgrounds_dir", os.path.join(BASE_DIR, "backgrounds"))
    cfg["backgrounds_dir"] = backgrounds_dir
    cfg.setdefault("web_host", "0.0.0.0")
    cfg.setdefault("web_port", 8090)
    cfg.setdefault("public_host", "0.0.0.0")
    cfg.setdefault("public_port", 8091)
    cfg.setdefault("publish_catalog_to_github", True)
    cfg.setdefault("github_catalog_path", "web/public/catalog.json")
    cfg.setdefault("yt_dlp_path", "/usr/local/bin/yt-dlp")
    cfg.setdefault("curl_path", "/usr/bin/curl")
    cfg.setdefault("enable_copyright_mirror", True)
    cfg.setdefault("copyright_check_delay_seconds", 900)
    cfg.setdefault("copyright_check_max_attempts", 4)
    cfg.setdefault("copyright_block_countries", ["FR"])
    cfg.setdefault("min_free_disk_gb", 20)
    cfg.setdefault("critical_free_disk_gb", 5)
    cfg.setdefault("concat_grace_seconds", 600)
    cfg.setdefault("max_concat_total_seconds", 37800)
    cfg.setdefault("kick_poll_interval_seconds", 45)
    cfg.setdefault("low_priority_window_start_hour", 5)
    cfg.setdefault("low_priority_safety_margin_units", 200)
    cfg.setdefault("low_priority_reserve_units", 6500)

    for _streamer, scfg in cfg.get("streamers", {}).items():
        scfg["platform"] = str(scfg.get("platform") or "twitch").strip().lower()
        scfg.setdefault("enabled", True)
        scfg.setdefault("include_in_general_playlist", True)
        scfg.setdefault("include_in_description", True)

        prio = str(scfg.get("upload_priority") or "normal").strip().lower()
        scfg["upload_priority"] = prio if prio in ("normal", "low") else "normal"
        scfg["upload_to_youtube"] = bool(scfg.get("upload_to_youtube", True))
        if "enable_vtt_captions" not in scfg or scfg["enable_vtt_captions"] is None:
            scfg["enable_vtt_captions"] = None
        else:
            scfg["enable_vtt_captions"] = bool(scfg["enable_vtt_captions"])

        mmode = str(scfg.get("mirror_mode") or "on_copyright").strip().lower()
        scfg["mirror_mode"] = mmode if mmode in ("on_copyright", "always", "never") else "on_copyright"
        scfg["mirror_transferit"] = bool(scfg.get("mirror_transferit", True))
        scfg["mirror_gofile"] = bool(scfg.get("mirror_gofile", True))

        if "public_visibility" in scfg and scfg["public_visibility"] in ("default", "opt_in", "hidden"):
            vis = scfg["public_visibility"]
            if vis != "hidden" and scfg.get("include_in_public_site") is False:
                vis = "hidden"
        else:
            inc_pub = bool(
                scfg.get("include_in_public_site", scfg.get("include_in_general_playlist", True))
            )
            vis = "default" if inc_pub else "hidden"
        scfg["public_visibility"] = vis
        scfg["include_in_public_site"] = vis != "hidden"
        scfg["public_display_name"] = str(scfg.get("public_display_name") or "").strip()

        base_image = scfg.get("base_image", "")
        if base_image and not os.path.isabs(base_image):
            scfg["base_image_path"] = os.path.join(backgrounds_dir, base_image)
        else:
            scfg["base_image_path"] = base_image
    return cfg


def load_config(config_path=DEFAULT_CONFIG_PATH):
    """Load config.json and resolve relative background paths."""
    with open(config_path, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    return _normalize_config(cfg)


def save_config(cfg, config_path=DEFAULT_CONFIG_PATH):
    """Atomically persist config.json, stripping derived runtime-only keys."""
    clean = copy.deepcopy(cfg)
    for scfg in clean.get("streamers", {}).values():
        scfg.pop("base_image_path", None)

    tmp_path = f"{config_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(clean, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, config_path)


class ConfigStore:
    """Thread-safe configuration store supporting hot-reload via file mtime."""

    def __init__(self, config_path=DEFAULT_CONFIG_PATH):
        self.config_path = config_path
        self._lock = threading.RLock()
        self._mtime = 0.0
        self._cfg = {}
        self.reload()

    def reload(self):
        with self._lock:
            self._cfg = load_config(self.config_path)
            try:
                self._mtime = os.path.getmtime(self.config_path)
            except OSError:
                self._mtime = 0.0
            return copy.deepcopy(self._cfg)

    def reload_if_changed(self):
        try:
            current_mtime = os.path.getmtime(self.config_path)
        except OSError:
            return False
        with self._lock:
            if current_mtime > self._mtime:
                self._cfg = load_config(self.config_path)
                self._mtime = current_mtime
                return True
            return False

    def get(self):
        with self._lock:
            return copy.deepcopy(self._cfg)

    def update(self, mutate_fn):
        """Atomically read-modify-write config.json under lock."""
        with self._lock:
            cfg = load_config(self.config_path)
            mutate_fn(cfg)
            save_config(cfg, self.config_path)
            self._cfg = _normalize_config(cfg)
            try:
                self._mtime = os.path.getmtime(self.config_path)
            except OSError:
                pass
            return copy.deepcopy(self._cfg)


def setup_logging(root_dir, log_filename="recorder.log"):
    os.makedirs(root_dir, exist_ok=True)
    log_path = os.path.join(root_dir, log_filename)
    root_logger = logging.getLogger()
    root_logger.setLevel(logging.INFO)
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
