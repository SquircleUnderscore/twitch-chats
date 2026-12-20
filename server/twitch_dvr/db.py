"""SQLite WAL persistence for jobs, live statuses, YouTube quota tracking, and heartbeats."""

from datetime import datetime, timedelta, timezone
import json
import logging
import os
import shutil
import sqlite3
import threading
import time
import uuid
from zoneinfo import ZoneInfo

from twitch_dvr.utils import sanitize_filename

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
