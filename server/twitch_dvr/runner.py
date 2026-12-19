"""Main DVR supervisor with SQLite persistence and live config hot-reload."""

import logging
import os
import signal
import threading

from twitch_dvr.capture import record_streamer_loop
from twitch_dvr.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_ENV_PATH,
    ConfigStore,
    load_dotenv,
    setup_logging,
)
from twitch_dvr.db import DVRDatabase
from twitch_dvr.notify import DiscordNotifier
from twitch_dvr.twitch_api import LiveMonitor, TwitchHelixClient
from twitch_dvr.worker import upload_worker_loop


def _enabled_streamers(cfg):
    return [
        name for name, scfg in cfg.get("streamers", {}).items()
        if scfg.get("enabled", True)
    ]


def main(config_path=DEFAULT_CONFIG_PATH, env_path=DEFAULT_ENV_PATH):
    load_dotenv(env_path)
    config_store = ConfigStore(config_path)
    cfg = config_store.get()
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

    db = DVRDatabase(cfg["root_dir"])
    db.migrate_legacy_queue()

    twitch_client_id = os.environ.get("TWITCH_CLIENT_ID", "").strip()
    twitch_client_secret = os.environ.get("TWITCH_CLIENT_SECRET", "").strip()
    helix_client = None
    if twitch_client_id and twitch_client_secret:
        helix_client = TwitchHelixClient(twitch_client_id, twitch_client_secret)
        mode_label = "Twitch Helix API (avec fallback GQL)"
    else:
        mode_label = "Twitch GQL"
    logging.info(f"Mode detection live : {mode_label}")

    active_streamers = _enabled_streamers(cfg)
    live_monitor = LiveMonitor(
        streamers=active_streamers,
        streamlink_path=cfg["streamlink_path"],
        poll_interval=cfg.get("poll_interval_seconds", 25),
        shutdown_event=shutdown_event,
        notifier=notifier,
        helix_client=helix_client,
        config_store=config_store,
        db=db,
        mode_label=mode_label,
    )

    logging.info(
        f"Demarrage du DVR Twitch modulaire + SQLite ({len(active_streamers)} streamers actifs)"
    )

    live_monitor.start()

    worker_thread = threading.Thread(
        target=upload_worker_loop,
        args=(config_store, db, shutdown_event, notifier),
        name="UploadWorker",
        daemon=True,
    )
    worker_thread.start()

    # Dynamic capture threads keyed by streamer name: {name: (Thread, stop_event)}
    capture_workers = {}

    def _sync_capture_threads(desired_names):
        desired_set = set(desired_names)
        current_set = set(capture_workers.keys())

        # Start threads for newly added / enabled streamers
        for name in desired_names:
            if name not in capture_workers:
                stop_ev = threading.Event()
                t = threading.Thread(
                    target=record_streamer_loop,
                    args=(name, config_store, live_monitor, db, shutdown_event, notifier, stop_ev),
                    name=f"Capture-{name}",
                    daemon=True,
                )
                t.start()
                capture_workers[name] = (t, stop_ev)
                db.upsert_live_status(name, phase="idle")

        # Stop threads for removed / disabled streamers
        for name in list(current_set - desired_set):
            t, stop_ev = capture_workers.pop(name)
            stop_ev.set()
            logging.info(f"[{name}] Streamer desactive/supprime : arret du thread de capture.")

    _sync_capture_threads(active_streamers)

    try:
        while not shutdown_event.is_set():
            if config_store.reload_if_changed():
                new_cfg = config_store.get()
                new_streamers = _enabled_streamers(new_cfg)
                live_monitor.set_streamers(new_streamers)
                _sync_capture_threads(new_streamers)
                logging.info(
                    f"[HotReload] config.json recharge ({len(new_streamers)} streamers actifs)."
                )
            shutdown_event.wait(5.0)
    finally:
        shutdown_event.set()
        db.wakeup_event.set()
        for _t, stop_ev in capture_workers.values():
            stop_ev.set()
        live_monitor.join(timeout=5)
        for t, _stop_ev in capture_workers.values():
            t.join(timeout=30)
        worker_thread.join(timeout=10)
        logging.info("Arret complet effectue.")
