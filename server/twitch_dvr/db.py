"""SQLite WAL persistence for jobs, live statuses, YouTube quota tracking, and heartbeats."""

from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
import shutil
import sqlite3
import threading
import time
import uuid
from zoneinfo import ZoneInfo

from twitch_dvr.utils import extract_categories_from_chapters, sanitize_filename

PACIFIC_TZ = ZoneInfo("America/Los_Angeles")
DAILY_YT_QUOTA_LIMIT = 10000

ACTIVE_STATES = (
    "pending_download",
    "pending_remux",
    "pending_upload",
    "pending_copyright_check",
    "pending_force_mirror",
)

_CORE_COLUMNS = {
    "job_id",
    "streamer",
    "raw_title",
    "date_str",
    "state",
    "remux_attempts",
    "gh_attempts",
    "yt_attempts",
    "copyright_checks",
    "next_retry_at",
    "last_error",
    "created_at",
    "updated_at",
    "finished_at",
}


class DVRDatabase:
    """Thread-safe and multi-process-safe SQLite WAL store under <root_dir>/dvr.db."""

    def __init__(self, root_dir, db_filename="dvr.db"):
        self.root_dir = root_dir
        self.db_path = os.path.join(root_dir, db_filename)
        self.failed_chats_dir = os.path.join(root_dir, "failed_chats")
        os.makedirs(root_dir, exist_ok=True)
        os.makedirs(self.failed_chats_dir, exist_ok=True)

        self._lock = threading.RLock()
        self.wakeup_event = threading.Event()
        self._init_schema()

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA busy_timeout=10000;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_schema(self):
        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    streamer TEXT NOT NULL,
                    raw_title TEXT NOT NULL,
                    date_str TEXT NOT NULL,
                    state TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    remux_attempts INTEGER NOT NULL DEFAULT 0,
                    gh_attempts INTEGER NOT NULL DEFAULT 0,
                    yt_attempts INTEGER NOT NULL DEFAULT 0,
                    copyright_checks INTEGER NOT NULL DEFAULT 0,
                    next_retry_at REAL NOT NULL DEFAULT 0.0,
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL,
                    finished_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_jobs_state_retry ON jobs(state, next_retry_at, created_at);
                CREATE INDEX IF NOT EXISTS idx_jobs_streamer ON jobs(streamer, created_at DESC);

                CREATE TABLE IF NOT EXISTS live_status (
                    streamer TEXT PRIMARY KEY,
                    is_live INTEGER NOT NULL DEFAULT 0,
                    title TEXT NOT NULL DEFAULT '',
                    game_name TEXT NOT NULL DEFAULT '',
                    phase TEXT NOT NULL DEFAULT 'idle',
                    segment_index INTEGER NOT NULL DEFAULT 0,
                    recording_bytes INTEGER NOT NULL DEFAULT 0,
                    recording_seconds REAL NOT NULL DEFAULT 0.0,
                    ad_breaks INTEGER NOT NULL DEFAULT 0,
                    ad_paused_seconds REAL NOT NULL DEFAULT 0.0,
                    grace_until REAL NOT NULL DEFAULT 0.0,
                    active_files_json TEXT NOT NULL DEFAULT '[]',
                    updated_at REAL NOT NULL DEFAULT 0.0
                );

                CREATE TABLE IF NOT EXISTS quota_usage (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at REAL NOT NULL,
                    units INTEGER NOT NULL,
                    action TEXT NOT NULL,
                    streamer TEXT NOT NULL DEFAULT '',
                    job_id TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_quota_created ON quota_usage(created_at);

                CREATE TABLE IF NOT EXISTS service_heartbeat (
                    service_name TEXT PRIMARY KEY,
                    pid INTEGER NOT NULL,
                    mode TEXT NOT NULL DEFAULT '',
                    started_at REAL NOT NULL,
                    last_heartbeat REAL NOT NULL,
                    extra_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE TABLE IF NOT EXISTS vod_catalog (
                    yt_video_id TEXT PRIMARY KEY,
                    streamer TEXT NOT NULL,
                    title TEXT NOT NULL,
                    raw_title TEXT NOT NULL DEFAULT '',
                    date_str TEXT NOT NULL DEFAULT '',
                    published_at REAL NOT NULL DEFAULT 0.0,
                    duration_seconds INTEGER NOT NULL DEFAULT 0,
                    thumbnail_url TEXT NOT NULL DEFAULT '',
                    playlist_id TEXT NOT NULL DEFAULT '',
                    source TEXT NOT NULL DEFAULT 'dvr',
                    is_blocked INTEGER NOT NULL DEFAULT 0,
                    block_reason TEXT NOT NULL DEFAULT '',
                    transferit_url TEXT NOT NULL DEFAULT '',
                    buzzheavier_url TEXT NOT NULL DEFAULT '',
                    gofile_url TEXT NOT NULL DEFAULT '',
                    mirrored_at REAL,
                    chat_gh_ref TEXT NOT NULL DEFAULT '',
                    categories_json TEXT NOT NULL DEFAULT '[]',
                    hidden INTEGER NOT NULL DEFAULT 0,
                    updated_at REAL NOT NULL DEFAULT 0.0
                );
                CREATE INDEX IF NOT EXISTS idx_vod_catalog_streamer_pub ON vod_catalog(streamer, published_at DESC);
                CREATE INDEX IF NOT EXISTS idx_vod_catalog_pub ON vod_catalog(published_at DESC);

                CREATE TABLE IF NOT EXISTS vod_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    yt_video_id TEXT NOT NULL,
                    streamer TEXT NOT NULL,
                    title TEXT NOT NULL,
                    reason TEXT NOT NULL DEFAULT 'blocked_no_mirror',
                    message TEXT NOT NULL DEFAULT '',
                    requester_ip_hash TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    created_at REAL NOT NULL,
                    resolved_at REAL
                );
                CREATE INDEX IF NOT EXISTS idx_vod_requests_status_created ON vod_requests(status, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_vod_requests_video_created ON vod_requests(yt_video_id, created_at DESC);
                """
            )
            cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(live_status)").fetchall()
            }
            if "active_files_json" not in cols:
                conn.execute(
                    "ALTER TABLE live_status ADD COLUMN active_files_json TEXT NOT NULL DEFAULT '[]'"
                )
            vod_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(vod_catalog)").fetchall()
            }
            if "transferit_url" not in vod_cols:
                conn.execute(
                    "ALTER TABLE vod_catalog ADD COLUMN transferit_url TEXT NOT NULL DEFAULT ''"
                )
            if "categories_json" not in vod_cols:
                conn.execute(
                    "ALTER TABLE vod_catalog ADD COLUMN categories_json TEXT NOT NULL DEFAULT '[]'"
                )

    def _row_to_job(self, row):
        payload = {}
        try:
            payload = json.loads(row["payload_json"])
        except Exception:
            payload = {}
        job = dict(payload)
        job.update({
            "job_id": row["job_id"],
            "streamer": row["streamer"],
            "raw_title": row["raw_title"],
            "date_str": row["date_str"],
            "state": row["state"],
            "remux_attempts": row["remux_attempts"],
            "gh_attempts": row["gh_attempts"],
            "yt_attempts": row["yt_attempts"],
            "copyright_checks": row["copyright_checks"],
            "next_retry_at": row["next_retry_at"],
            "last_error": row["last_error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
            "finished_at": row["finished_at"],
        })
        return job

    def _job_to_row(self, job):
        now = time.time()
        payload = {k: v for k, v in job.items() if k not in _CORE_COLUMNS}
        return (
            job["job_id"],
            job.get("streamer", "unknown"),
            job.get("raw_title", "Live"),
            job.get("date_str", datetime.now().strftime("%d-%m-%Y")),
            job.get("state", "pending_remux"),
            json.dumps(payload, ensure_ascii=False),
            int(job.get("remux_attempts", 0) or 0),
            int(job.get("gh_attempts", 0) or 0),
            int(job.get("yt_attempts", 0) or 0),
            int(job.get("copyright_checks", 0) or 0),
            float(job.get("next_retry_at", 0.0) or 0.0),
            str(job.get("last_error") or ""),
            float(job.get("created_at") or now),
            now,
            job.get("finished_at"),
        )

    def save(self, job):
        params = self._job_to_row(job)
        job["updated_at"] = params[13]
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    job_id, streamer, raw_title, date_str, state, payload_json,
                    remux_attempts, gh_attempts, yt_attempts, copyright_checks,
                    next_retry_at, last_error, created_at, updated_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    streamer=excluded.streamer,
                    raw_title=excluded.raw_title,
                    date_str=excluded.date_str,
                    state=excluded.state,
                    payload_json=excluded.payload_json,
                    remux_attempts=excluded.remux_attempts,
                    gh_attempts=excluded.gh_attempts,
                    yt_attempts=excluded.yt_attempts,
                    copyright_checks=excluded.copyright_checks,
                    next_retry_at=excluded.next_retry_at,
                    last_error=excluded.last_error,
                    updated_at=excluded.updated_at,
                    finished_at=excluded.finished_at
                """,
                params,
            )
        return job["job_id"]

    def enqueue(self, job):
        now = time.time()
        job.setdefault(
            "job_id",
            f"{int(now)}_{sanitize_filename(job.get('streamer', 'vod'))}_{uuid.uuid4().hex[:6]}",
        )
        job.setdefault("state", "pending_remux")
        job.setdefault("created_at", now)
        job.setdefault("next_retry_at", 0.0)
        job.setdefault("remux_attempts", 0)
        job.setdefault("gh_attempts", 0)
        job.setdefault("yt_attempts", 0)
        job.setdefault("copyright_checks", 0)
        job.setdefault("last_error", "")
        job.setdefault("chat_gh_ref", None)
        job.setdefault("has_thumbnail", False)
        self.save(job)
        self.wakeup_event.set()
        return job["job_id"]

    def get_job(self, job_id):
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            return self._row_to_job(row) if row else None

    def list_jobs(self):
        """Return active jobs ordered by next_retry_at, created_at (worker interface)."""
        placeholders = ",".join("?" for _ in ACTIVE_STATES)
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM jobs WHERE state IN ({placeholders}) ORDER BY next_retry_at ASC, created_at ASC",
                ACTIVE_STATES,
            ).fetchall()
            return [self._row_to_job(r) for r in rows]

    def list_all_jobs(self, state=None, streamer=None, query=None, limit=200):
        clauses = []
        params = []
        if state == "active":
            placeholders = ",".join("?" for _ in ACTIVE_STATES)
            clauses.append(f"state IN ({placeholders})")
            params.extend(ACTIVE_STATES)
        elif state:
            clauses.append("state = ?")
            params.append(state)
        if streamer:
            clauses.append("streamer = ?")
            params.append(streamer)
        if query:
            clauses.append("(LOWER(raw_title) LIKE ? OR LOWER(streamer) LIKE ? OR LOWER(job_id) LIKE ?)")
            like = f"%{query.lower()}%"
            params.extend([like, like, like])

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM jobs {where} ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [self._row_to_job(r) for r in rows]

    def get_job_counts(self):
        placeholders = ",".join("?" for _ in ACTIVE_STATES)
        with self._lock, self._connect() as conn:
            active = conn.execute(
                f"SELECT COUNT(*) FROM jobs WHERE state IN ({placeholders})", ACTIVE_STATES
            ).fetchone()[0]
            failed = conn.execute("SELECT COUNT(*) FROM jobs WHERE state = 'failed'").fetchone()[0]
            done = conn.execute("SELECT COUNT(*) FROM jobs WHERE state = 'done'").fetchone()[0]
            return {"active": active, "failed": failed, "done": done}

    def mark_done(self, job):
        job["state"] = "done"
        job["finished_at"] = time.time()
        job["next_retry_at"] = 0.0
        self.save(job)

    def remove(self, job):
        """Delete a job row permanently (used when split into child parts or manually deleted)."""
        job_id = job["job_id"] if isinstance(job, dict) else str(job)
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM jobs WHERE job_id = ?", (job_id,))

    def move_to_failed(self, job, reason):
        job["state"] = "failed"
        job["last_error"] = str(reason)
        job["failed_reason"] = str(reason)
        job["failed_at"] = datetime.now().isoformat()
        job["next_retry_at"] = 0.0
        self.save(job)

    def retry_now(self, job_id):
        job = self.get_job(job_id)
        if not job:
            return None
        if job["state"] == "failed":
            opt_file = job.get("opt_file", "")
            raw_file = job.get("raw_file", "")
            segments = job.get("segments") or []
            if opt_file and os.path.exists(opt_file):
                job["state"] = "pending_upload"
            elif segments or (raw_file and os.path.exists(raw_file)):
                job["state"] = "pending_remux"
            elif job.get("source_vod_url"):
                job["state"] = "pending_download"
            else:
                job["state"] = "pending_upload"
            job["remux_attempts"] = 0
            job["gh_attempts"] = 0
            job["yt_attempts"] = 0
        job["next_retry_at"] = 0.0
        job["last_error"] = ""
        if job.get("deferred_reason") or job.get("state") == "pending_upload":
            job["bypass_priority_defer"] = True
        job["deferred_reason"] = ""
        self.save(job)
        self.wakeup_event.set()
        return job

    def force_upload_now(self, job_id):
        """Bypass low-priority/quota deferral and schedule an upload job immediately."""
        job = self.get_job(job_id)
        if not job:
            return None
        if job.get("state") != "pending_upload":
            return False
        job["bypass_priority_defer"] = True
        job["deferred_reason"] = ""
        job["next_retry_at"] = 0.0
        self.save(job)
        self.wakeup_event.set()
        return job

    def force_mirror_now(self, job_id):
        job = self.get_job(job_id)
        if not job:
            return None
        opt_file = job.get("opt_file", "")
        if not opt_file or not os.path.exists(opt_file):
            return False
        job["state"] = "pending_force_mirror"
        job["next_retry_at"] = 0.0
        self.save(job)
        self.wakeup_event.set()
        return job

    def migrate_legacy_queue(self):
        """Import any legacy JSON files from <root_dir>/queue/ and queue/failed/ into SQLite."""
        legacy_dir = os.path.join(self.root_dir, "queue")
        if not os.path.isdir(legacy_dir):
            return 0
        migrated_dir = os.path.join(legacy_dir, "migrated")
        imported = 0

        for sub, forced_state in ((legacy_dir, None), (os.path.join(legacy_dir, "failed"), "failed")):
            if not os.path.isdir(sub):
                continue
            for name in sorted(os.listdir(sub)):
                if not name.endswith(".json"):
                    continue
                path = os.path.join(sub, name)
                try:
                    with open(path, "r", encoding="utf-8") as f:
                        job = json.load(f)
                    if not isinstance(job, dict) or not job.get("streamer"):
                        continue
                    job.setdefault("job_id", os.path.splitext(name)[0])
                    if forced_state:
                        job["state"] = forced_state
                        job.setdefault("last_error", job.get("failed_reason", "migrated failed job"))
                    if self.get_job(job["job_id"]) is None:
                        self.enqueue(job)
                        imported += 1
                    os.makedirs(migrated_dir, exist_ok=True)
                    shutil.move(path, os.path.join(migrated_dir, name))
                except Exception as e:
                    logging.warning(f"[DB] Impossible de migrer {path} : {e}")
        if imported > 0:
            logging.info(f"[DB] {imported} job(s) legacy migre(s) vers SQLite ({self.db_path}).")
        return imported

    # --- Live Status ---

    def upsert_live_status(self, streamer, **fields):
        now = time.time()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM live_status WHERE streamer = ?", (streamer,)
            ).fetchone()
            cur = dict(existing) if existing else {
                "streamer": streamer,
                "is_live": 0,
                "title": "",
                "game_name": "",
                "phase": "idle",
                "segment_index": 0,
                "recording_bytes": 0,
                "recording_seconds": 0.0,
                "ad_breaks": 0,
                "ad_paused_seconds": 0.0,
                "grace_until": 0.0,
                "active_files_json": "[]",
                "updated_at": now,
            }
            for k, v in fields.items():
                if k in cur and v is not None:
                    cur[k] = int(v) if k == "is_live" else v
            cur["updated_at"] = now
            conn.execute(
                """
                INSERT INTO live_status (
                    streamer, is_live, title, game_name, phase, segment_index,
                    recording_bytes, recording_seconds, ad_breaks, ad_paused_seconds,
                    grace_until, active_files_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(streamer) DO UPDATE SET
                    is_live=excluded.is_live,
                    title=excluded.title,
                    game_name=excluded.game_name,
                    phase=excluded.phase,
                    segment_index=excluded.segment_index,
                    recording_bytes=excluded.recording_bytes,
                    recording_seconds=excluded.recording_seconds,
                    ad_breaks=excluded.ad_breaks,
                    ad_paused_seconds=excluded.ad_paused_seconds,
                    grace_until=excluded.grace_until,
                    active_files_json=excluded.active_files_json,
                    updated_at=excluded.updated_at
                """,
                (
                    cur["streamer"],
                    int(bool(cur["is_live"])),
                    str(cur["title"] or ""),
                    str(cur["game_name"] or ""),
                    str(cur["phase"] or "idle"),
                    int(cur["segment_index"] or 0),
                    int(cur["recording_bytes"] or 0),
                    float(cur["recording_seconds"] or 0.0),
                    int(cur["ad_breaks"] or 0),
                    float(cur["ad_paused_seconds"] or 0.0),
                    float(cur["grace_until"] or 0.0),
                    str(cur.get("active_files_json") or "[]"),
                    now,
                ),
            )

    def get_all_live_statuses(self):
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM live_status ORDER BY streamer ASC").fetchall()
            out = {}
            for r in rows:
                d = dict(r)
                d["is_live"] = bool(d["is_live"])
                try:
                    af = json.loads(d.get("active_files_json") or "[]")
                    d["active_files"] = af if isinstance(af, list) else []
                except Exception:
                    d["active_files"] = []
                out[d["streamer"]] = d
            return out

    def remove_live_status(self, streamer):
        with self._lock, self._connect() as conn:
            conn.execute("DELETE FROM live_status WHERE streamer = ?", (streamer,))

    # --- Quota Tracking ---

    def record_quota_usage(self, units, action, streamer="", job_id=""):
        now = time.time()
        with self._lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO quota_usage (created_at, units, action, streamer, job_id) VALUES (?, ?, ?, ?, ?)",
                (now, int(units), str(action), str(streamer or ""), str(job_id or "")),
            )

    def get_today_quota_summary(self, daily_limit=DAILY_YT_QUOTA_LIMIT, now_utc=None):
        """Sum quota units since the most recent midnight America/Los_Angeles (YouTube API reset)."""
        now_dt = now_utc or datetime.now(timezone.utc)
        pacific_now = now_dt.astimezone(PACIFIC_TZ)
        reset_start_pacific = pacific_now.replace(hour=0, minute=0, second=0, microsecond=0)
        next_reset_pacific = reset_start_pacific + timedelta(days=1)
        since_ts = reset_start_pacific.timestamp()

        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT COALESCE(SUM(units), 0) AS total_units FROM quota_usage WHERE created_at >= ?",
                (since_ts,),
            ).fetchone()
            uploads = conn.execute(
                "SELECT COUNT(*) FROM quota_usage WHERE created_at >= ? AND action = 'video_upload'",
                (since_ts,),
            ).fetchone()[0]

        used = int(row["total_units"] or 0)
        return {
            "used_units": used,
            "daily_limit": int(daily_limit),
            "remaining_units": max(0, int(daily_limit) - used),
            "used_percent": round(min(100.0, (used / daily_limit * 100.0) if daily_limit else 0.0), 1),
            "uploads_today": int(uploads),
            "reset_start_ts": reset_start_pacific.timestamp(),
            "next_reset_ts": next_reset_pacific.timestamp(),
            "next_reset_iso": next_reset_pacific.astimezone().isoformat(),
        }

    # --- Service Heartbeat ---

    def update_heartbeat(self, service_name, pid, mode="", started_at=None, extra=None):
        now = time.time()
        started = float(started_at or now)
        extra_str = json.dumps(extra or {}, ensure_ascii=False)
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO service_heartbeat (service_name, pid, mode, started_at, last_heartbeat, extra_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(service_name) DO UPDATE SET
                    pid=excluded.pid,
                    mode=excluded.mode,
                    started_at=excluded.started_at,
                    last_heartbeat=excluded.last_heartbeat,
                    extra_json=excluded.extra_json
                """,
                (service_name, int(pid), str(mode), started, now, extra_str),
            )

    def get_heartbeat(self, service_name="dvr"):
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM service_heartbeat WHERE service_name = ?", (service_name,)
            ).fetchone()
            if not row:
                return None
            d = dict(row)
            try:
                d["extra"] = json.loads(d.pop("extra_json", "{}"))
            except Exception:
                d["extra"] = {}
            d["alive"] = (time.time() - d["last_heartbeat"]) < 90.0
            return d

    # --- Public VOD Catalog ---

    def _row_to_vod(self, row):
        if not row:
            return None
        d = dict(row)
        d["is_blocked"] = bool(d.get("is_blocked"))
        d["hidden"] = bool(d.get("hidden"))
        cats = []
        raw_cats = d.get("categories_json") or "[]"
        try:
            parsed = json.loads(raw_cats)
            if isinstance(parsed, list):
                cats = [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            cats = []
        d["categories"] = cats
        return d

    def upsert_vod_catalog(self, entry, force_mirrors=False):
        yt_video_id = (entry.get("yt_video_id") or "").strip()
        if not yt_video_id:
            return None
        now = time.time()
        with self._lock, self._connect() as conn:
            existing_row = conn.execute(
                "SELECT * FROM vod_catalog WHERE yt_video_id = ?", (yt_video_id,)
            ).fetchone()
            existing = dict(existing_row) if existing_row else None

            streamer = (entry.get("streamer") or (existing["streamer"] if existing else "unknown")).strip()
            title = (entry.get("title") or (existing["title"] if existing else "VOD")).strip()
            raw_title = (entry.get("raw_title") or (existing["raw_title"] if existing else "") or title).strip()
            date_str = (entry.get("date_str") or (existing["date_str"] if existing else "")).strip()

            incoming_pub = float(entry.get("published_at") or 0.0)
            existing_pub = float(existing["published_at"] or 0.0) if existing else 0.0
            if incoming_pub > 0 and (
                existing is None
                or existing_pub <= 0
                or entry.get("source") == "youtube_import"
            ):
                published_at = incoming_pub
            else:
                published_at = existing_pub if existing_pub > 0 else incoming_pub

            incoming_dur = int(entry.get("duration_seconds") or 0)
            existing_dur = int(existing["duration_seconds"] or 0) if existing else 0
            duration_seconds = incoming_dur if incoming_dur > 0 else existing_dur

            incoming_thumb = (entry.get("thumbnail_url") or "").strip()
            existing_thumb = (existing["thumbnail_url"] or "").strip() if existing else ""
            if incoming_thumb and (
                not existing_thumb
                or entry.get("source") == "youtube_import"
                or "hqdefault.jpg" in existing_thumb
            ):
                thumbnail_url = incoming_thumb
            else:
                thumbnail_url = existing_thumb or f"https://i.ytimg.com/vi/{yt_video_id}/hqdefault.jpg"

            playlist_id = (entry.get("playlist_id") or (existing["playlist_id"] if existing else "")).strip()
            source = (entry.get("source") or (existing["source"] if existing else "dvr")).strip()
            if existing and existing.get("source") == "youtube_import" and source == "dvr":
                source = "youtube_import"

            if "is_blocked" in entry and entry["is_blocked"] is not None:
                is_blocked = int(bool(entry["is_blocked"]))
                block_reason = str(entry.get("block_reason") or "")
                if not is_blocked and existing and existing.get("is_blocked") and entry.get("source") == "youtube_import" and entry.get("block_reason") == "":
                    # Keep explicit block status if YouTube API doesn't contradict it via regionRestriction
                    block_reason = ""
            elif existing:
                is_blocked = int(bool(existing["is_blocked"]))
                block_reason = str(existing["block_reason"] or "")
            else:
                is_blocked = 0
                block_reason = ""

            if force_mirrors:
                transferit_url = str(entry.get("transferit_url") or "").strip()
                buzzheavier_url = str(entry.get("buzzheavier_url") or "").strip()
                gofile_url = str(entry.get("gofile_url") or "").strip()
                mirrored_at = entry.get("mirrored_at")
            else:
                transferit_url = (entry.get("transferit_url") or "").strip() or (
                    (existing.get("transferit_url") or "").strip() if existing else ""
                )
                buzzheavier_url = (entry.get("buzzheavier_url") or "").strip() or (
                    (existing["buzzheavier_url"] or "").strip() if existing else ""
                )
                gofile_url = (entry.get("gofile_url") or "").strip() or (
                    (existing["gofile_url"] or "").strip() if existing else ""
                )
                mirrored_at = entry.get("mirrored_at") or (existing["mirrored_at"] if existing else None)

            chat_gh_ref = (entry.get("chat_gh_ref") or "").strip() or (
                (existing["chat_gh_ref"] or "").strip() if existing else ""
            )
            incoming_cats = entry.get("categories")
            clean_incoming_cats = []
            if isinstance(incoming_cats, list):
                seen_c = set()
                for c_item in incoming_cats:
                    c_str = str(c_item or "").strip()
                    if c_str and c_str.lower() not in seen_c:
                        seen_c.add(c_str.lower())
                        clean_incoming_cats.append(c_str)
            if clean_incoming_cats:
                categories_json = json.dumps(clean_incoming_cats, ensure_ascii=False)
            elif existing:
                categories_json = existing.get("categories_json") or "[]"
            else:
                categories_json = "[]"

            hidden = int(bool(entry["hidden"])) if "hidden" in entry and entry["hidden"] is not None else (
                int(bool(existing["hidden"])) if existing else 0
            )

            conn.execute(
                """
                INSERT INTO vod_catalog (
                    yt_video_id, streamer, title, raw_title, date_str, published_at,
                    duration_seconds, thumbnail_url, playlist_id, source,
                    is_blocked, block_reason, transferit_url, buzzheavier_url, gofile_url,
                    mirrored_at, chat_gh_ref, categories_json, hidden, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(yt_video_id) DO UPDATE SET
                    streamer=excluded.streamer,
                    title=excluded.title,
                    raw_title=excluded.raw_title,
                    date_str=excluded.date_str,
                    published_at=excluded.published_at,
                    duration_seconds=excluded.duration_seconds,
                    thumbnail_url=excluded.thumbnail_url,
                    playlist_id=excluded.playlist_id,
                    source=excluded.source,
                    is_blocked=excluded.is_blocked,
                    block_reason=excluded.block_reason,
                    transferit_url=excluded.transferit_url,
                    buzzheavier_url=excluded.buzzheavier_url,
                    gofile_url=excluded.gofile_url,
                    mirrored_at=excluded.mirrored_at,
                    chat_gh_ref=excluded.chat_gh_ref,
                    categories_json=excluded.categories_json,
                    hidden=excluded.hidden,
                    updated_at=excluded.updated_at
                """,
                (
                    yt_video_id, streamer, title, raw_title, date_str, published_at,
                    duration_seconds, thumbnail_url, playlist_id, source,
                    is_blocked, block_reason, transferit_url, buzzheavier_url, gofile_url,
                    mirrored_at, chat_gh_ref, categories_json, hidden, now,
                ),
            )
        return yt_video_id

    def update_vod_mirrors(
        self,
        yt_video_id,
        transferit_url=None,
        buzzheavier_url=None,
        gofile_url=None,
        mirrored_at=None,
        is_blocked=None,
        block_reason=None,
    ):
        yt_video_id = (yt_video_id or "").strip()
        if not yt_video_id:
            return None
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM vod_catalog WHERE yt_video_id = ?", (yt_video_id,)
            ).fetchone()
            if not row:
                return None
            cur = dict(row)
            new_ti = (cur.get("transferit_url") or "") if transferit_url is None else str(transferit_url).strip()
            new_bh = cur["buzzheavier_url"] if buzzheavier_url is None else str(buzzheavier_url).strip()
            new_gf = cur["gofile_url"] if gofile_url is None else str(gofile_url).strip()
            new_mt = cur["mirrored_at"] if mirrored_at is None else mirrored_at
            if (new_ti or new_bh or new_gf) and new_mt is None:
                new_mt = time.time()
            new_blk = cur["is_blocked"] if is_blocked is None else int(bool(is_blocked))
            new_rsn = cur["block_reason"] if block_reason is None else str(block_reason)
            now = time.time()
            conn.execute(
                """
                UPDATE vod_catalog
                SET transferit_url = ?, buzzheavier_url = ?, gofile_url = ?, mirrored_at = ?,
                    is_blocked = ?, block_reason = ?, updated_at = ?
                WHERE yt_video_id = ?
                """,
                (new_ti, new_bh, new_gf, new_mt, new_blk, new_rsn, now, yt_video_id),
            )
            updated = conn.execute(
                "SELECT * FROM vod_catalog WHERE yt_video_id = ?", (yt_video_id,)
            ).fetchone()
            return self._row_to_vod(updated)

    def sync_job_to_catalog(self, job):
        if not isinstance(job, dict):
            return None
        ti_url = (job.get("transferit_url") or "").strip()
        bh_url = (job.get("buzzheavier_url") or "").strip()
        gf_url = (job.get("gofile_url") or "").strip()
        yt_video_id = (job.get("yt_video_id") or "").strip()
        is_mirror_only = False
        if not yt_video_id:
            if ti_url or bh_url or gf_url:
                yt_video_id = f"mirror_{job['job_id']}"
                is_mirror_only = True
            else:
                return None

        raw_title = (job.get("raw_title") or "Live").strip()
        date_str = (job.get("date_str") or "").strip()
        published_at = float(job.get("finished_at") or job.get("created_at") or 0.0)
        if published_at <= 0 and date_str:
            try:
                published_at = datetime.strptime(date_str, "%d-%m-%Y").replace(tzinfo=timezone.utc).timestamp()
            except ValueError:
                published_at = time.time()

        copyright_status = str(job.get("copyright_status") or "")
        if is_mirror_only:
            is_blocked = True
            block_reason = "Miroir uniquement"
        else:
            is_blocked = copyright_status.startswith("blocked")
            block_reason = ""
            if is_blocked:
                if "(" in copyright_status and copyright_status.endswith(")"):
                    block_reason = copyright_status.split("(", 1)[1][:-1].strip()
                else:
                    block_reason = copyright_status

        mirrored_at = job.get("mirrored_at")
        if (ti_url or bh_url or gf_url) and not mirrored_at:
            mirrored_at = job.get("finished_at") or job.get("updated_at") or job.get("created_at")

        cats = []
        seen_c = set()
        for c_item in list(job.get("categories") or []) + extract_categories_from_chapters(job.get("chapters_list") or []):
            cs = str(c_item or "").strip()
            if cs and cs.lower() not in seen_c:
                seen_c.add(cs.lower())
                cats.append(cs)

        thumb_url = "" if is_mirror_only else f"https://i.ytimg.com/vi/{yt_video_id}/hqdefault.jpg"
        return self.upsert_vod_catalog({
            "yt_video_id": yt_video_id,
            "streamer": job.get("streamer", "unknown"),
            "title": raw_title,
            "raw_title": raw_title,
            "date_str": date_str,
            "published_at": published_at,
            "duration_seconds": int(job.get("duration_seconds") or 0),
            "thumbnail_url": thumb_url,
            "source": "dvr",
            "is_blocked": is_blocked if (copyright_status or is_mirror_only) else None,
            "block_reason": block_reason,
            "transferit_url": ti_url,
            "buzzheavier_url": bh_url,
            "gofile_url": gf_url,
            "mirrored_at": mirrored_at,
            "chat_gh_ref": (job.get("chat_gh_ref") or "").strip(),
            "categories": cats,
        })

    def sync_all_done_jobs_to_catalog(self, excluded_streamers=None):
        excluded_lower = {s.lower() for s in (excluded_streamers or ())}
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE state IN ('done', 'pending_copyright_check', 'pending_force_mirror') ORDER BY created_at DESC"
            ).fetchall()
        synced = 0
        for row in rows:
            job = self._row_to_job(row)
            if (job.get("streamer") or "").lower() in excluded_lower:
                continue
            if self.sync_job_to_catalog(job):
                synced += 1
        return synced

    def get_vod(self, yt_video_id):
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM vod_catalog WHERE yt_video_id = ?", ((yt_video_id or "").strip(),)
            ).fetchone()
            return self._row_to_vod(row)

    def delete_vods_by_streamers(self, streamer_names):
        names_lower = [s.strip().lower() for s in (streamer_names or ()) if s and s.strip()]
        if not names_lower:
            return 0
        placeholders = ",".join("?" for _ in names_lower)
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                f"DELETE FROM vod_catalog WHERE LOWER(streamer) IN ({placeholders})",
                names_lower,
            )
            return cur.rowcount

    def query_vod_catalog(
        self,
        allowed_streamers=None,
        excluded_streamers=None,
        streamer=None,
        query=None,
        status_filter=None,
        category=None,
        year=None,
        sort="newest",
        page=1,
        per_page=24,
    ):
        page = max(1, int(page or 1))
        per_page = max(1, min(100, int(per_page or 24)))
        clauses = ["hidden = 0"]
        params = []

        if excluded_streamers:
            ex_lower = sorted({s.strip().lower() for s in excluded_streamers if s and s.strip()})
            if ex_lower:
                ph = ",".join("?" for _ in ex_lower)
                clauses.append(f"LOWER(streamer) NOT IN ({ph})")
                params.extend(ex_lower)

        if allowed_streamers is not None:
            al_lower = sorted({s.strip().lower() for s in allowed_streamers if s and s.strip()})
            if not al_lower:
                return {"items": [], "total": 0, "page": page, "per_page": per_page, "total_pages": 1}
            ph = ",".join("?" for _ in al_lower)
            clauses.append(f"LOWER(streamer) IN ({ph})")
            params.extend(al_lower)

        if streamer:
            clauses.append("LOWER(streamer) = ?")
            params.append(streamer.strip().lower())

        if query:
            tokens = [t.strip().lower() for t in str(query).split() if t.strip()]
            for tok in tokens[:8]:
                like = f"%{tok}%"
                clauses.append(
                    "(LOWER(title) LIKE ? OR LOWER(raw_title) LIKE ? OR LOWER(streamer) LIKE ? OR LOWER(date_str) LIKE ?)"
                )
                params.extend([like, like, like, like])

        if status_filter == "available":
            clauses.append("is_blocked = 0")
        elif status_filter == "blocked":
            clauses.append("is_blocked = 1")
        elif status_filter == "with_chat":
            clauses.append("chat_gh_ref != ''")

        if year:
            yr_str = str(year).strip()
            if yr_str.isdigit() and len(yr_str) == 4:
                yr_int = int(yr_str)
                start_ts = datetime(yr_int, 1, 1, tzinfo=timezone.utc).timestamp()
                end_ts = datetime(yr_int + 1, 1, 1, tzinfo=timezone.utc).timestamp()
                clauses.append("(date_str LIKE ? OR (published_at >= ? AND published_at < ?))")
                params.extend([f"%-{yr_str}", start_ts, end_ts])

        order_map = {
            "newest": "published_at DESC, updated_at DESC",
            "oldest": "published_at ASC, updated_at ASC",
            "longest": "duration_seconds DESC, published_at DESC",
        }
        order_sql = order_map.get(sort, order_map["newest"])
        where = f"WHERE {' AND '.join(clauses)}"

        with self._lock, self._connect() as conn:
            raw_rows = conn.execute(
                f"SELECT * FROM vod_catalog {where} ORDER BY {order_sql}",
                params,
            ).fetchall()

        all_items = [self._row_to_vod(r) for r in raw_rows]
        if category:
            cat_clean = str(category).strip().lower()
            if cat_clean:
                all_items = [
                    it for it in all_items
                    if any(c.lower() == cat_clean for c in (it.get("categories") or []))
                ]
        total = len(all_items)
        total_pages = max(1, math.ceil(total / per_page)) if total else 1
        offset = (page - 1) * per_page
        page_items = all_items[offset : offset + per_page]

        return {
            "items": page_items,
            "total": total,
            "page": page,
            "per_page": per_page,
            "total_pages": total_pages,
        }

    def get_catalog_stats(self, excluded_streamers=None, allowed_streamers=None):
        clauses = ["hidden = 0"]
        params = []
        if excluded_streamers:
            ex_lower = sorted({s.strip().lower() for s in excluded_streamers if s and s.strip()})
            if ex_lower:
                ph = ",".join("?" for _ in ex_lower)
                clauses.append(f"LOWER(streamer) NOT IN ({ph})")
                params.extend(ex_lower)
        if allowed_streamers is not None:
            al_lower = sorted({s.strip().lower() for s in allowed_streamers if s and s.strip()})
            if not al_lower:
                return {"total_vods": 0, "blocked_vods": 0, "by_streamer": {}, "years": [], "categories": []}
            ph = ",".join("?" for _ in al_lower)
            clauses.append(f"LOWER(streamer) IN ({ph})")
            params.extend(al_lower)
        where = f"WHERE {' AND '.join(clauses)}"

        with self._lock, self._connect() as conn:
            total = int(conn.execute(f"SELECT COUNT(*) FROM vod_catalog {where}", params).fetchone()[0])
            blocked = int(
                conn.execute(f"SELECT COUNT(*) FROM vod_catalog {where} AND is_blocked = 1", params).fetchone()[0]
            )
            by_rows = conn.execute(
                f"SELECT streamer, COUNT(*) AS cnt FROM vod_catalog {where} GROUP BY streamer ORDER BY cnt DESC",
                params,
            ).fetchall()
            date_rows = conn.execute(
                f"SELECT date_str, published_at, categories_json FROM vod_catalog {where}",
                params,
            ).fetchall()

        by_streamer = {r["streamer"]: int(r["cnt"]) for r in by_rows}
        years = set()
        cat_counts = {}
        cat_display = {}
        for r in date_rows:
            ds = (r["date_str"] or "").strip()
            if len(ds) >= 10 and ds[-4:].isdigit():
                years.add(ds[-4:])
            elif float(r["published_at"] or 0.0) > 0:
                years.add(str(datetime.fromtimestamp(float(r["published_at"]), tz=timezone.utc).year))
            try:
                cats = json.loads(r["categories_json"] or "[]")
                if isinstance(cats, list):
                    for c_item in cats:
                        cs = str(c_item or "").strip()
                        if cs:
                            k = cs.lower()
                            cat_counts[k] = cat_counts.get(k, 0) + 1
                            cat_display.setdefault(k, cs)
            except Exception:
                pass

        sorted_cats = [
            cat_display[k]
            for k, _ in sorted(cat_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        return {
            "total_vods": total,
            "blocked_vods": blocked,
            "by_streamer": by_streamer,
            "years": sorted(years, reverse=True),
            "categories": sorted_cats,
        }

    # --- Public VOD Requests ---

    def has_recent_open_request(self, yt_video_id, within_seconds=21600):
        since = time.time() - float(within_seconds)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM vod_requests
                WHERE yt_video_id = ? AND status = 'open' AND created_at >= ?
                """,
                ((yt_video_id or "").strip(), since),
            ).fetchone()
            return int(row[0]) > 0

    def count_recent_requests_by_ip(self, ip_hash, within_seconds=3600):
        if not ip_hash:
            return 0
        since = time.time() - float(within_seconds)
        with self._lock, self._connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) FROM vod_requests
                WHERE requester_ip_hash = ? AND created_at >= ?
                """,
                (ip_hash, since),
            ).fetchone()
            return int(row[0])

    def create_vod_request(self, yt_video_id, streamer, title, reason, message, ip_hash):
        now = time.time()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO vod_requests (
                    yt_video_id, streamer, title, reason, message, requester_ip_hash, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (
                    str(yt_video_id).strip(),
                    str(streamer).strip(),
                    str(title).strip()[:300],
                    str(reason).strip()[:64],
                    str(message or "").strip()[:300],
                    str(ip_hash or ""),
                    now,
                ),
            )
            req_id = cur.lastrowid
            row = conn.execute("SELECT * FROM vod_requests WHERE id = ?", (req_id,)).fetchone()
            return dict(row) if row else None

    def get_open_request_video_ids(self):
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT DISTINCT yt_video_id FROM vod_requests WHERE status = 'open'"
            ).fetchall()
            return {r["yt_video_id"] for r in rows}

    def list_vod_requests(self, status=None, limit=100):
        clauses = []
        params = []
        if status in ("open", "resolved"):
            clauses.append("status = ?")
            params.append(status)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"""
            SELECT r.*, c.transferit_url, c.buzzheavier_url, c.gofile_url, c.mirrored_at, c.is_blocked, c.block_reason
            FROM vod_requests r
            LEFT JOIN vod_catalog c ON c.yt_video_id = r.yt_video_id
            {where}
            ORDER BY r.created_at DESC
            LIMIT ?
        """
        params.append(int(limit))
        with self._lock, self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def resolve_vod_request(self, req_id):
        now = time.time()
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                "UPDATE vod_requests SET status = 'resolved', resolved_at = ? WHERE id = ?",
                (now, int(req_id)),
            )
            if cur.rowcount == 0:
                return None
            row = conn.execute("SELECT * FROM vod_requests WHERE id = ?", (int(req_id),)).fetchone()
            return dict(row) if row else None

    def delete_vod_request(self, req_id):
        with self._lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM vod_requests WHERE id = ?", (int(req_id),))
            return cur.rowcount > 0
