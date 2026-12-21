"""Sequential post-processing & upload worker: download (rattrapage), remux/concat, upload, copyright check, mirrors."""

from datetime import datetime, timedelta, timezone
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import uuid

from twitch_dvr.catalog_export import export_and_publish_catalog
from twitch_dvr.chat import download_twitch_vod_chat, extract_twitch_vod_id
from twitch_dvr.media import (
    merge_chapters_lists,
    merge_chat_gz_files,
    merge_vtt_files,
    probe_stream_signature,
)
from twitch_dvr.mirrors import (
    _extract_yt_video_id,
    check_youtube_video_status,
    upload_chat_to_github,
    upload_to_mirrors,
)
from twitch_dvr.thumbnail import generate_pro_thumbnail, get_video_duration
from twitch_dvr.utils import (
    GH_RETRY_DELAY_SECONDS,
    INVALID_GRANT_RETRY_SECONDS,
    MAX_GH_ATTEMPTS,
    MAX_REMUX_ATTEMPTS,
    MAX_TRANSIENT_ATTEMPTS,
    QUOTA_RETRY_SECONDS,
    REMUX_RETRY_DELAY_SECONDS,
    TRANSIENT_BACKOFF_SECONDS,
    _safe_remove,
    build_youtube_description,
    build_youtube_title,
    check_disk_space,
    extract_categories_from_chapters,
    sanitize_filename,
)


def resolve_job_options(job, cfg):
    """Resolve effective upload/caption/mirror/priority options: global -> streamer -> job.overrides."""
    streamer = (job or {}).get("streamer", "")
    scfg = (cfg or {}).get("streamers", {}).get(streamer, {})
    overrides = (job or {}).get("overrides") or {}

    prio = str(overrides.get("upload_priority") or scfg.get("upload_priority") or "normal").strip().lower()
    if prio not in ("normal", "low"):
        prio = "normal"

    if "upload_to_youtube" in overrides and overrides["upload_to_youtube"] is not None:
        upload_to_youtube = bool(overrides["upload_to_youtube"])
    else:
        upload_to_youtube = bool(scfg.get("upload_to_youtube", True))

    if "enable_vtt_captions" in overrides and overrides["enable_vtt_captions"] is not None:
        enable_vtt = bool(overrides["enable_vtt_captions"])
    elif scfg.get("enable_vtt_captions") is not None:
        enable_vtt = bool(scfg["enable_vtt_captions"])
    else:
        enable_vtt = bool((cfg or {}).get("enable_vtt_captions", True))

    mmode_raw = overrides.get("mirror_mode") or scfg.get("mirror_mode") or "on_copyright"
    mirror_mode = str(mmode_raw).strip().lower()
    if mirror_mode not in ("on_copyright", "always", "never"):
        mirror_mode = "on_copyright"

    if "mirror_transferit" in overrides and overrides["mirror_transferit"] is not None:
        use_ti = bool(overrides["mirror_transferit"])
    else:
        use_ti = bool(scfg.get("mirror_transferit", True))

    if "mirror_gofile" in overrides and overrides["mirror_gofile"] is not None:
        use_gf = bool(overrides["mirror_gofile"])
    else:
        use_gf = bool(scfg.get("mirror_gofile", True))

    targets = []
    if use_ti:
        targets.append("transferit")
    if use_gf:
        targets.append("gofile")

    return {
        "upload_priority": prio,
        "upload_to_youtube": upload_to_youtube,
        "enable_vtt_captions": enable_vtt,
        "mirror_mode": mirror_mode,
        "mirror_targets": tuple(targets),
    }


def estimate_job_quota_units(job, cfg, scfg, eff):
    """Estimate YouTube Data API v3 quota units required to upload this job."""
    units = 1600
    thumb_file = (job or {}).get("thumb_file", "")
    if thumb_file:
        units += 50
    chat_file = (job or {}).get("chat_file", "")
    if eff.get("enable_vtt_captions") and chat_file and os.path.exists(chat_file) and os.path.getsize(chat_file) > 10:
        units += 400
    if scfg.get("playlist_id"):
        units += 50
    if (cfg or {}).get("general_playlist_id") and scfg.get("include_in_general_playlist", True):
        units += 50
    return units


def evaluate_low_priority_upload(job, cfg, db, eff, now_utc=None):
    """Decide whether a low-priority YouTube upload should proceed or be deferred.

    Returns (action, defer_until_ts, reason) where action is "proceed" or "defer".
    """
    if not eff.get("upload_to_youtube") or eff.get("upload_priority") != "low":
        return "proceed", None, ""
    if job.get("bypass_priority_defer"):
        return "proceed", None, ""

    now_dt = now_utc or datetime.now(timezone.utc)
    now_ts = now_dt.timestamp()
    streamers_cfg = (cfg or {}).get("streamers", {})
    high_prio_names = {
        name for name, sc in streamers_cfg.items()
        if str(sc.get("upload_priority") or "normal").strip().lower() != "low"
    }

    # Defer while any normal-priority streamer is live/recording/grace_wait
    try:
        live_map = db.get_all_live_statuses()
        for sname, st in live_map.items():
            if sname not in high_prio_names:
                continue
            updated = float(st.get("updated_at") or 0.0)
            if (now_ts - updated) < 1800 and (
                st.get("is_live") or st.get("phase") in ("recording", "grace_wait")
            ):
                return "defer", now_ts + 300, f"Priorité basse : {sname} est en live/enregistrement"
    except Exception:
        pass

    # Defer while any normal-priority job is downloading, remuxing, or uploading
    try:
        active_jobs = db.list_jobs()
        for other in active_jobs:
            if other.get("job_id") == job.get("job_id"):
                continue
            if other.get("streamer") in high_prio_names and other.get("state") in (
                "pending_download",
                "pending_remux",
                "pending_upload",
            ):
                return "defer", now_ts + 300, f"Priorité basse : job prioritaire actif ({other.get('streamer')})"
    except Exception:
        pass

    quota = db.get_today_quota_summary(now_utc=now_dt)
    remaining = int(quota.get("remaining_units", 0))
    reset_start_ts = float(quota.get("reset_start_ts") or 0.0)
    next_reset_ts = float(quota.get("next_reset_ts") or (now_ts + 3600))
    scfg = streamers_cfg.get(job.get("streamer", ""), {})
    needed_units = estimate_job_quota_units(job, cfg, scfg, eff)
    safety_margin = max(0, int((cfg or {}).get("low_priority_safety_margin_units", 200)))
    reserve_units = max(0, int((cfg or {}).get("low_priority_reserve_units", 6500)))
    window_start_hour = max(0, min(23, int((cfg or {}).get("low_priority_window_start_hour", 5))))

    local_tz = datetime.now().astimezone().tzinfo
    next_reset_local = datetime.fromtimestamp(next_reset_ts, tz=local_tz)
    window_start_dt = next_reset_local.replace(
        hour=window_start_hour, minute=0, second=0, microsecond=0
    )
    if window_start_dt.timestamp() > next_reset_ts:
        window_start_dt = window_start_dt - timedelta(days=1)
    window_start_ts = min(window_start_dt.timestamp(), next_reset_ts)

    if window_start_ts <= now_ts < next_reset_ts:
        if remaining >= needed_units + safety_margin:
            return "proceed", None, ""
        return (
            "defer",
            next_reset_ts + 120,
            f"Quota insuffisant avant reset ({remaining}u restants, ~{needed_units + safety_margin}u requis)",
        )

    created_at = float(job.get("created_at") or now_ts)
    if created_at < reset_start_ts and (remaining - needed_units) >= reserve_units:
        return "proceed", None, ""

    target_wait = window_start_ts if window_start_ts > now_ts else (next_reset_ts + 120)
    return (
        "defer",
        target_wait,
        f"Priorité basse : attente fenêtre fin de quota ({window_start_hour:02d}h00)",
    )


def _format_mirror_links_lines(video_id, ti_url, gf_url, targets, chat_gh_ref=None, include_yt_blocked=True):
    lines = []
    if include_yt_blocked and video_id:
        lines.append(f"**YouTubeBlocked** : https://youtu.be/{video_id}")
    if "transferit" in targets:
        lines.append(f"**Transfer.it** : {ti_url or 'échec'}")
    if "gofile" in targets:
        lines.append(f"**Gofile** : {gf_url or 'échec'}")
    if chat_gh_ref:
        lines.append(f"**Chat** : [TwChat:{chat_gh_ref}]")
    return lines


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


def _split_job_into_parts(job, valid_segments, db, notifier, reason_msg, error_detail):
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
        db.enqueue(part_job)

    db.remove(job)
    logging.warning(f"[{streamer}] Job decoupe en {len(valid_segments)} parties separees.")
    notifier.notify_error(
        "concat_split_fallback",
        streamer,
        f"{reason_msg} J'ai donc découpé automatiquement le stream en {len(valid_segments)} VOD séparées pour ne rien perdre.",
        error_detail=error_detail,
        cooldown_seconds=0,
    )


def _update_job_progress(db, job, pct, label, last_push_ref, force=False):
    """Persist throttled (max 1 write / 2s) live progress percentage and status label."""
    now = time.monotonic()
    if not force and (now - last_push_ref[0]) < 2.0:
        return
    last_push_ref[0] = now
    if pct is not None:
        job["progress_pct"] = max(0, min(100, int(round(pct))))
    else:
        job["progress_pct"] = None
    job["progress_label"] = str(label or "")
    try:
        db.save(job)
    except Exception:
        pass


def _clear_job_progress(job):
    job["progress_pct"] = None
    job["progress_label"] = ""


def _run_ffmpeg_with_progress(cmd, total_duration_sec, db, job, label_prefix, timeout=3600):
    """Run ffmpeg with -progress pipe:1 -nostats and stream progress into SQLite."""
    # Insert -progress pipe:1 -nostats right after ffmpeg binary
    full_cmd = [cmd[0], "-progress", "pipe:1", "-nostats"] + cmd[1:]
    stderr_lines = []
    last_push = [0.0]
    _update_job_progress(db, job, 0, f"{label_prefix} 0%", last_push, force=True)

    proc = subprocess.Popen(
        full_cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        bufsize=1,
    )

    def _read_stderr():
        try:
            for line in iter(proc.stderr.readline, ""):
                stderr_lines.append(line)
                if len(stderr_lines) > 200:
                    del stderr_lines[:50]
        except Exception:
            pass
        finally:
            try:
                proc.stderr.close()
            except Exception:
                pass

    err_thread = threading.Thread(target=_read_stderr, daemon=True)
    err_thread.start()

    try:
        for raw_line in iter(proc.stdout.readline, ""):
            line = raw_line.strip()
            if line.startswith("out_time_us=") and total_duration_sec and total_duration_sec > 0:
                try:
                    us = int(line.split("=", 1)[1])
                    if us > 0:
                        pct = min(99, (us / 1_000_000.0) / total_duration_sec * 100.0)
                        _update_job_progress(db, job, pct, f"{label_prefix} {int(pct)}%", last_push)
                except ValueError:
                    pass
            elif line == "progress=end":
                _update_job_progress(db, job, 100, f"{label_prefix} 100%", last_push, force=True)
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        err_thread.join(timeout=2)
        return subprocess.CompletedProcess(full_cmd, returncode=1, stdout="", stderr="ffmpeg timeout")
    finally:
        try:
            proc.stdout.close()
        except Exception:
            pass
    err_thread.join(timeout=5)
    return subprocess.CompletedProcess(full_cmd, returncode=rc, stdout="", stderr="".join(stderr_lines))


def _handle_download(job, cfg, db, notifier):
    """Download a Twitch/Kick VOD via yt-dlp (+ optional Twitch VOD chat via GQL) with live progress."""
    streamer = job["streamer"]
    vod_url = job.get("source_vod_url", "").strip()
    if not vod_url:
        db.move_to_failed(job, "source_vod_url manquant")
        return

    eff = resolve_job_options(job, cfg)
    yt_dlp_path = cfg.get("yt_dlp_path", "/usr/local/bin/yt-dlp")
    streamer_dir = os.path.join(cfg["root_dir"], streamer)
    os.makedirs(streamer_dir, exist_ok=True)
    last_push = [0.0]

    # Probe title & category if missing
    need_title = not job.get("raw_title") or job["raw_title"] == "VOD Rattrapage"
    need_cat = not job.get("categories")
    if need_title or need_cat:
        _update_job_progress(db, job, 0, "Lecture infos VOD...", last_push, force=True)
        try:
            probe = subprocess.run(
                [yt_dlp_path, "--print", "%(title)s\n%(categories.0)s", "--no-warnings", "--", vod_url],
                capture_output=True, text=True, timeout=60,
            )
            if probe.returncode == 0 and probe.stdout.strip():
                lines = [ln.strip() for ln in probe.stdout.strip().splitlines()]
                if need_title and lines and lines[0] and lines[0] != "NA":
                    job["raw_title"] = lines[0]
                if need_cat and len(lines) >= 2 and lines[1] and lines[1] != "NA":
                    job["categories"] = [lines[1]]
        except Exception:
            pass

    safe_title = sanitize_filename(job.get("raw_title", "VOD"))
    date_str = job.get("date_str") or datetime.now().strftime("%d-%m-%Y")
    file_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    base_name = f"{safe_title}_{date_str}_rattrapage"
    counter = 1
    orig = base_name
    while os.path.exists(os.path.join(streamer_dir, f"{base_name}.mp4")):
        base_name = f"{orig}_{counter}"
        counter += 1

    opt_file = os.path.join(streamer_dir, f"{base_name}.mp4")
    thumb_file = os.path.join(streamer_dir, f"{base_name}.jpg")
    chat_gz_file = os.path.join(streamer_dir, f"{streamer}_{file_ts}_rattrapage.json.gz")
    chat_vtt_file = os.path.join(streamer_dir, f"{base_name}_chat.vtt")

    logging.info(f"[{streamer}] Telechargement rattrapage yt-dlp : {vod_url}")
    cmd = [
        yt_dlp_path,
        "--newline",
        "--progress",
        "--no-part",
        "-f", "bestvideo+bestaudio/best",
        "--merge-output-format", "mp4",
        "-o", opt_file,
        "--",
        vod_url,
    ]
    pct_re = re.compile(r"\[download\]\s+(\d+(?:\.\d+)?)%")
    out_tail = []
    job["opt_file"] = opt_file
    job["thumb_file"] = thumb_file
    _update_job_progress(db, job, 0, "Téléchargement yt-dlp 0%", last_push, force=True)

    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1
        )
        for raw_line in iter(proc.stdout.readline, ""):
            line = raw_line.strip()
            if not line:
                continue
            out_tail.append(line)
            if len(out_tail) > 50:
                del out_tail[:10]
            m = pct_re.search(line)
            if m:
                pct_val = float(m.group(1))
                _update_job_progress(db, job, pct_val, f"Téléchargement yt-dlp {int(pct_val)}%", last_push)
        rc = proc.wait(timeout=14400)
        try:
            proc.stdout.close()
        except Exception:
            pass
    except Exception as e:
        rc = 1
        out_tail.append(str(e))

    if rc == 0 and os.path.exists(opt_file) and os.path.getsize(opt_file) > 0:
        job["opt_file"] = opt_file
        job["thumb_file"] = thumb_file

        # Try downloading Twitch VOD chat (non-fatal)
        if extract_twitch_vod_id(vod_url):
            _update_job_progress(db, job, None, "Téléchargement chat VOD...", last_push, force=True)
            try:
                enable_vtt = bool(eff["enable_vtt_captions"])
                count, has_vtt = download_twitch_vod_chat(
                    vod_url,
                    streamer,
                    chat_gz_file,
                    out_vtt_path=(chat_vtt_file if enable_vtt else None),
                    progress_cb=lambda n: _update_job_progress(
                        db, job, None, f"Chat VOD ({n} msgs)...", last_push
                    ),
                )
                if count > 0 and os.path.exists(chat_gz_file):
                    job["chat_gz_file"] = chat_gz_file
                    logging.info(f"[{streamer}] Chat VOD recupere : {count} message(s).")
                if has_vtt and os.path.exists(chat_vtt_file):
                    job["chat_file"] = chat_vtt_file
            except Exception as ce:
                logging.warning(f"[{streamer}] Impossible de recuperer le chat VOD ({vod_url}) : {ce}")

        _clear_job_progress(job)
        job["state"] = "pending_upload"
        job["next_retry_at"] = 0.0
        job["last_error"] = ""
        db.save(job)
        _sync_catalog_safe(db, job, cfg)
        logging.info(f"[{streamer}] Telechargement rattrapage termine ({os.path.basename(opt_file)}).")
        return

    _clear_job_progress(job)
    err_tail = "\n".join(out_tail)[-600:]
    logging.error(f"[{streamer}] Echec telechargement yt-dlp : {err_tail}")
    notifier.notify_error(
        "rattrapage_download_failed",
        streamer,
        f"Le téléchargement de rattrapage ({vod_url}) avec yt-dlp a échoué.",
        error_detail=err_tail,
        cooldown_seconds=0,
    )
    db.move_to_failed(job, f"yt-dlp failed: {err_tail[:250]}")


def _handle_remux_single(job, raw_file, opt_file, cfg, db, notifier):
    streamer = job["streamer"]

    if os.path.exists(opt_file) and os.path.getsize(opt_file) > 0 and not os.path.exists(raw_file):
        job["state"] = "pending_upload"
        job["next_retry_at"] = 0.0
        db.save(job)
        return

    if not os.path.exists(raw_file):
        msg = "Le fichier vidéo brut (.ts) est introuvable avant la conversion FFmpeg. Le job est passé en échec."
        logging.error(f"[{streamer}] {msg} ({raw_file})")
        notifier.notify_error("remux_missing", streamer, msg, error_detail=raw_file, cooldown_seconds=0)
        db.move_to_failed(job, "raw_file missing")
        return

    logging.info(f"[{streamer}] Conversion FFmpeg en cours...")
    total_dur = get_video_duration(raw_file, cfg["ffprobe_path"]) or 0.0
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
        result = _run_ffmpeg_with_progress(cmd_optimize, total_dur, db, job, "FFmpeg remux", timeout=3600)
    except Exception as e:
        result = subprocess.CompletedProcess(cmd_optimize, returncode=1, stdout="", stderr=str(e))

    if result.returncode == 0 and os.path.exists(opt_file) and os.path.getsize(opt_file) > 0:
        _safe_remove(raw_file)
        _clear_job_progress(job)
        job["segments"] = []
        job["state"] = "pending_upload"
        job["next_retry_at"] = 0.0
        job["last_error"] = ""
        db.save(job)
        _sync_catalog_safe(db, job, cfg)
        logging.info(f"[{streamer}] VOD prete ({os.path.basename(opt_file)}).")
        return

    _clear_job_progress(job)

    job["remux_attempts"] = job.get("remux_attempts", 0) + 1
    err_tail = (result.stderr or "")[-600:]
    job["last_error"] = err_tail[:300]
    logging.error(f"[{streamer}] Erreur FFmpeg (essai {job['remux_attempts']}/{MAX_REMUX_ATTEMPTS}) : {err_tail}")

    if job["remux_attempts"] >= MAX_REMUX_ATTEMPTS:
        notifier.notify_error(
            "remux_failed",
            streamer,
            f"La conversion FFmpeg en .mp4 a échoué {MAX_REMUX_ATTEMPTS} fois de suite. "
            f"Le fichier brut a été conservé et tu peux relancer le job depuis le panel web.",
            error_detail=err_tail,
            cooldown_seconds=0,
        )
        db.move_to_failed(job, f"ffmpeg failed after {MAX_REMUX_ATTEMPTS} attempts")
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
        db.save(job)


def _handle_remux(job, cfg, db, notifier):
    streamer = job["streamer"]
    opt_file = job.get("opt_file", "")
    segments = job.get("segments") or []

    if not segments:
        _handle_remux_single(job, job.get("raw_file", ""), opt_file, cfg, db, notifier)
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
            db.save(job)
            return
        msg = "Aucun segment vidéo (.ts) valide n'a été trouvé avant la conversion FFmpeg."
        logging.error(f"[{streamer}] {msg}")
        notifier.notify_error("remux_missing", streamer, msg, error_detail=str(segments), cooldown_seconds=0)
        db.move_to_failed(job, "no valid segment files")
        return

    if len(valid_segments) == 1:
        seg = valid_segments[0]
        job["raw_file"] = seg["raw_file"]
        job["chat_file"] = seg.get("chat_file", "")
        job["chat_gz_file"] = seg.get("chat_gz_file", "")
        job["chapters_list"] = list(seg.get("chapters_list") or job.get("chapters_list") or [])
        _handle_remux_single(job, seg["raw_file"], opt_file, cfg, db, notifier)
        return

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
            db,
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
        total_concat_dur = sum(max(0.0, d) for d in durations)
        try:
            result = _run_ffmpeg_with_progress(cmd_concat, total_concat_dur, db, job, "FFmpeg concat", timeout=3600)
        except Exception as e:
            result = subprocess.CompletedProcess(cmd_concat, returncode=1, stdout="", stderr=str(e))
    finally:
        _safe_remove(concat_list_path)
    _clear_job_progress(job)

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
        job["last_error"] = ""
        db.save(job)
        _sync_catalog_safe(db, job, cfg)
        logging.info(
            f"[{streamer}] Concatenation reussie ({len(valid_segments)} segments -> {os.path.basename(opt_file)})."
        )
        return

    job["remux_attempts"] = job.get("remux_attempts", 0) + 1
    err_tail = (result.stderr or "")[-600:]
    job["last_error"] = err_tail[:300]
    logging.error(
        f"[{streamer}] Erreur concat FFmpeg (essai {job['remux_attempts']}/{MAX_REMUX_ATTEMPTS}) : {err_tail}"
    )
    if job["remux_attempts"] >= MAX_REMUX_ATTEMPTS:
        _split_job_into_parts(
            job,
            valid_segments,
            db,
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
        db.save(job)


def _record_upload_quota(db, streamer, job_id, has_thumb, has_vtt, playlist_count):
    db.record_quota_usage(1600, "video_upload", streamer=streamer, job_id=job_id)
    if has_thumb:
        db.record_quota_usage(50, "thumbnail_set", streamer=streamer, job_id=job_id)
    if has_vtt:
        db.record_quota_usage(400, "caption_upload", streamer=streamer, job_id=job_id)
    if playlist_count > 0:
        db.record_quota_usage(50 * playlist_count, "playlist_insert", streamer=streamer, job_id=job_id)


def _sync_catalog_safe(db, job, cfg):
    """Best-effort sync of a DVR job into the public vod_catalog table."""
    if not job:
        return
    has_yt = bool((job.get("yt_video_id") or "").strip())
    has_mirror = bool((job.get("transferit_url") or "").strip() or (job.get("gofile_url") or "").strip())
    if not has_yt and not has_mirror:
        return
    streamer = job.get("streamer", "")
    scfg = (cfg or {}).get("streamers", {}).get(streamer, {})
    vis = scfg.get("public_visibility")
    if vis == "hidden" or (vis is None and not scfg.get("include_in_public_site", scfg.get("include_in_general_playlist", True))):
        return
    try:
        db.sync_job_to_catalog(job)
        export_and_publish_catalog(cfg, db, publish_github=True)
    except Exception as e:
        logging.warning(f"[{streamer}] Sync catalogue public ignoree : {e}")


def _finalize_uploaded_job(job, cfg, db, notifier, yt_video_id, chat_gh_ref,
                           opt_file, thumb_file, chat_file, chat_gz_file, eff=None):
    streamer = job["streamer"]
    raw_title = job.get("raw_title", "Live")
    if eff is None:
        eff = resolve_job_options(job, cfg)
    _safe_remove(thumb_file)
    _safe_remove(chat_file)
    if chat_gh_ref:
        _safe_remove(chat_gz_file)

    if yt_video_id:
        job["yt_video_id"] = yt_video_id
        job["yt_url"] = f"https://youtu.be/{yt_video_id}"

    mirror_mode = eff.get("mirror_mode", "on_copyright")
    mirror_targets = eff.get("mirror_targets") or ()

    if mirror_mode == "always" and mirror_targets and os.path.exists(opt_file):
        mirrors = upload_to_mirrors(
            opt_file, cfg, streamer, raw_title, yt_video_id,
            chat_gh_ref=chat_gh_ref, targets=mirror_targets,
        )
        ti_url = mirrors.get("transferit")
        gf_url = mirrors.get("gofile")
        if ti_url:
            job["transferit_url"] = ti_url
        if gf_url:
            job["gofile_url"] = gf_url
        if ti_url or gf_url:
            job["mirrored_at"] = time.time()
            job["already_mirrored"] = True
            _safe_remove(opt_file)
            links_lines = _format_mirror_links_lines(
                yt_video_id, ti_url, gf_url, mirror_targets,
                chat_gh_ref=chat_gh_ref, include_yt_blocked=False,
            )
            notifier.notify_error(
                "yt_always_mirrored",
                streamer,
                f"La VOD « {raw_title} » a été envoyée sur YouTube et sur les miroirs configurés.\n"
                f"**YouTube** : https://youtu.be/{yt_video_id}\n" + "\n".join(links_lines),
                error_detail=(json.dumps(mirrors["errors"], ensure_ascii=False) if mirrors["errors"] else None),
                cooldown_seconds=0,
                ping=False,
            )
        else:
            logging.error(f"[{streamer}] Echec miroirs systematiques (video conservee pour check copyright) : {mirrors['errors']}")

    enable_mirror = bool(cfg.get("enable_copyright_mirror", True))
    should_check_copyright = (
        enable_mirror
        and yt_video_id
        and mirror_mode != "never"
        and (
            job.get("already_mirrored")
            or (
                mirror_targets
                and os.path.exists(opt_file)
                and check_disk_space(cfg["root_dir"], cfg, notifier) != "critical"
            )
        )
    )
    if should_check_copyright:
        delay = max(60, int(cfg.get("copyright_check_delay_seconds", 900)))
        job["state"] = "pending_copyright_check"
        job["copyright_checks"] = 0
        job["next_retry_at"] = time.time() + delay
        job["last_error"] = ""
        db.save(job)
        _sync_catalog_safe(db, job, cfg)
        logging.info(
            f"[{streamer}] Verification copyright YouTube programmee dans {delay // 60} min "
            f"(https://youtu.be/{yt_video_id})."
        )
        return

    _safe_remove(opt_file)
    db.mark_done(job)
    _sync_catalog_safe(db, job, cfg)


def _handle_upload(job, cfg, db, notifier):
    streamer = job["streamer"]
    scfg = cfg.get("streamers", {}).get(streamer, {})
    eff = resolve_job_options(job, cfg)
    opt_file = job.get("opt_file", "")
    chat_file = job.get("chat_file", "")
    chat_gz_file = job.get("chat_gz_file", "")
    thumb_file = job.get("thumb_file", "")
    raw_title = job.get("raw_title", "Live")
    date_str = job.get("date_str", datetime.now().strftime("%d-%m-%Y"))
    chapters_list = job.get("chapters_list", [])

    if not os.path.exists(opt_file):
        msg = "Le fichier vidéo converti (.mp4) est introuvable avant l'upload."
        logging.error(f"[{streamer}] {msg} ({opt_file})")
        notifier.notify_error("upload_missing", streamer, msg, error_detail=opt_file, cooldown_seconds=0)
        db.move_to_failed(job, "opt_file missing")
        return

    if eff["upload_to_youtube"]:
        action, defer_until_ts, defer_reason = evaluate_low_priority_upload(job, cfg, db, eff)
        if action == "defer":
            if job.get("deferred_reason") != defer_reason:
                logging.info(f"[{streamer}] Upload differe : {defer_reason}")
            job["deferred_reason"] = defer_reason
            job["next_retry_at"] = float(defer_until_ts)
            db.save(job)
            return
        if job.get("deferred_reason"):
            job["deferred_reason"] = ""
            db.save(job)

    if not eff["upload_to_youtube"]:
        chat_gh_ref = job.get("chat_gh_ref")
        github_token = os.environ.get("GITHUB_TOKEN", "").strip()
        github_repo = cfg.get("github_chat_repo", "").strip()
        last_push = [0.0]
        if not chat_gh_ref and chat_gz_file and os.path.exists(chat_gz_file) and github_repo and github_token:
            _update_job_progress(db, job, None, "Upload chat GitHub...", last_push, force=True)
            gh_ref, _gh_err = upload_chat_to_github(chat_gz_file, github_repo, github_token)
            if gh_ref:
                chat_gh_ref = gh_ref
                job["chat_gh_ref"] = chat_gh_ref
                db.save(job)

        mirror_mode = eff["mirror_mode"]
        mirror_targets = eff["mirror_targets"]
        if mirror_mode != "never" and mirror_targets:
            _update_job_progress(db, job, None, "Upload miroirs (sans YouTube)...", last_push, force=True)
            mirrors = upload_to_mirrors(
                opt_file, cfg, streamer, raw_title, "",
                chat_gh_ref=chat_gh_ref, targets=mirror_targets,
            )
            _clear_job_progress(job)
            ti_url = mirrors.get("transferit")
            gf_url = mirrors.get("gofile")
            job["transferit_url"] = ti_url
            job["gofile_url"] = gf_url
            if ti_url or gf_url:
                job["mirrored_at"] = time.time()
                job["mirror_only"] = True
                _safe_remove(thumb_file)
                _safe_remove(chat_file)
                if chat_gh_ref:
                    _safe_remove(chat_gz_file)
                _safe_remove(opt_file)
                links_lines = _format_mirror_links_lines(
                    "", ti_url, gf_url, mirror_targets,
                    chat_gh_ref=chat_gh_ref, include_yt_blocked=False,
                )
                notifier.notify_error(
                    "mirror_only_done",
                    streamer,
                    f"La VOD « {raw_title} » a été envoyée uniquement sur les miroirs (YouTube désactivé).\n"
                    + "\n".join(links_lines),
                    error_detail=(json.dumps(mirrors["errors"], ensure_ascii=False) if mirrors["errors"] else None),
                    cooldown_seconds=0,
                    ping=False,
                )
                db.mark_done(job)
                _sync_catalog_safe(db, job, cfg)
            else:
                db.move_to_failed(job, f"mirror-only failed: {mirrors['errors']}")
        else:
            _clear_job_progress(job)
            job["local_only"] = True
            if chat_gh_ref:
                _safe_remove(chat_gz_file)
            logging.info(f"[{streamer}] Mode local uniquement : fichier conserve ({opt_file}).")
            db.mark_done(job)
        return

    has_thumbnail = job.get("has_thumbnail", False) and os.path.exists(thumb_file)
    last_push = [0.0]
    if not has_thumbnail and thumb_file:
        _update_job_progress(db, job, None, "Génération miniature...", last_push, force=True)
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
            db.save(job)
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

    chat_gh_ref = job.get("chat_gh_ref")
    github_token = os.environ.get("GITHUB_TOKEN", "").strip()
    github_repo = cfg.get("github_chat_repo", "").strip()

    if not chat_gh_ref and chat_gz_file and os.path.exists(chat_gz_file):
        if github_repo and github_token:
            _update_job_progress(db, job, None, "Upload chat GitHub...", last_push, force=True)
            logging.info(f"[{streamer}] Upload du chat vers GitHub Releases...")
            gh_ref, gh_err = upload_chat_to_github(chat_gz_file, github_repo, github_token)
            if gh_ref:
                chat_gh_ref = gh_ref
                job["chat_gh_ref"] = chat_gh_ref
                db.save(job)
            else:
                job["gh_attempts"] = job.get("gh_attempts", 0) + 1
                job["last_error"] = f"GitHub: {gh_err}"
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
                    db.save(job)
                    return
                else:
                    dest_path = os.path.join(db.failed_chats_dir, os.path.basename(chat_gz_file))
                    if os.path.exists(dest_path):
                        stem = os.path.basename(chat_gz_file)
                        dest_path = os.path.join(db.failed_chats_dir, f"{uuid.uuid4().hex[:6]}_{stem}")
                    try:
                        shutil.move(chat_gz_file, dest_path)
                    except Exception:
                        dest_path = chat_gz_file
                    job["chat_gz_file"] = ""
                    job["saved_failed_chat_path"] = dest_path
                    db.save(job)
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
    playlist_count = 0
    if scfg.get("playlist_id"):
        cmd_upload.extend(["-playlistID", scfg["playlist_id"]])
        playlist_count += 1
    if cfg.get("general_playlist_id") and scfg.get("include_in_general_playlist", True):
        cmd_upload.extend(["-playlistID", cfg["general_playlist_id"]])
        playlist_count += 1
    use_thumb = bool(has_thumbnail and os.path.exists(thumb_file))
    if use_thumb:
        cmd_upload.extend(["-thumbnail", thumb_file])
    use_vtt = bool(
        eff["enable_vtt_captions"]
        and chat_file
        and os.path.exists(chat_file)
        and os.path.getsize(chat_file) > 10
    )
    if use_vtt:
        cmd_upload.extend(["-caption", chat_file])

    _update_job_progress(db, job, None, "Upload YouTube en cours...", last_push, force=True)
    logging.info(f"[{streamer}] Debut de l'upload YouTube : {yt_title}")
    try:
        upload_result = subprocess.run(cmd_upload, capture_output=True, text=True)
    except Exception as e:
        upload_result = subprocess.CompletedProcess(cmd_upload, returncode=1, stdout="", stderr=str(e))
    _clear_job_progress(job)

    if upload_result.returncode == 0:
        yt_video_id = _extract_yt_video_id(meta_json_path)
        _safe_remove(meta_json_path)
        _record_upload_quota(db, streamer, job["job_id"], use_thumb, use_vtt, playlist_count)
        logging.info(f"[{streamer}] Upload reussi (id={yt_video_id or 'inconnu'}).")
        _finalize_uploaded_job(
            job, cfg, db, notifier, yt_video_id, chat_gh_ref,
            opt_file, thumb_file, chat_file, chat_gz_file, eff=eff,
        )
        return

    stderr_text = upload_result.stderr or upload_result.stdout or ""
    yt_video_id = _extract_yt_video_id(meta_json_path)
    err_kind = classify_youtube_error(stderr_text, meta_json_path)
    _safe_remove(meta_json_path)
    err_tail = stderr_text[-600:]
    job["last_error"] = f"{err_kind}: {err_tail[:250]}"
    logging.error(f"[{streamer}] Echec upload YouTube ({err_kind}) : {err_tail}")

    if err_kind == "thumbnail_only":
        _record_upload_quota(db, streamer, job["job_id"], False, use_vtt, playlist_count)
        notifier.notify_error(
            "yt_thumbnail_rejected",
            streamer,
            "La VOD est bien passée sur YouTube, par contre YouTube a refusé la miniature. "
            "Pas de ré-upload (pour éviter un doublon) ; tu pourras mettre la miniature à la main si besoin.",
            error_detail=err_tail,
            cooldown_seconds=0,
        )
        _finalize_uploaded_job(
            job, cfg, db, notifier, yt_video_id, chat_gh_ref,
            opt_file, thumb_file, chat_file, chat_gz_file, eff=eff,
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
        db.save(job)
        return

    if err_kind == "quota_exceeded":
        now_ts = time.time()
        try:
            q_info = db.get_today_quota_summary()
            retry_at = float(q_info.get("next_reset_ts") or (now_ts + QUOTA_RETRY_SECONDS)) + 120.0
            retry_at = max(now_ts + 300.0, min(now_ts + 86400.0, retry_at))
        except Exception:
            retry_at = now_ts + QUOTA_RETRY_SECONDS
        wait_min = max(1, int(round((retry_at - now_ts) / 60.0)))
        notifier.notify_error(
            "yt_quota_exceeded",
            streamer,
            f"Le quota quotidien d'uploads YouTube est atteint (limite API). "
            f"Pas de panique, la VOD reste bien en file d'attente et je retenterai automatiquement dans ~{wait_min} min (après le reset YouTube).",
            error_detail=err_tail,
            cooldown_seconds=7200,
        )
        job["deferred_reason"] = "Quota YouTube atteint — attente du reset"
        job["next_retry_at"] = retry_at
        db.save(job)
        return

    if err_kind == "invalid_metadata":
        notifier.notify_error(
            "yt_invalid_metadata",
            streamer,
            "YouTube a rejeté les métadonnées (titre ou description invalide). "
            "J'ai gardé tous les fichiers et mis le job en échec pour que tu puisses vérifier dans le panel web.",
            error_detail=err_tail,
            cooldown_seconds=0,
        )
        db.move_to_failed(job, "invalid youtube metadata")
        return

    job["yt_attempts"] = job.get("yt_attempts", 0) + 1
    if job["yt_attempts"] >= MAX_TRANSIENT_ATTEMPTS:
        notifier.notify_error(
            "yt_failed_final",
            streamer,
            f"L'upload YouTube a échoué {MAX_TRANSIENT_ATTEMPTS} fois malgré les retries. "
            f"Les fichiers sont conservés et tu peux relancer le job depuis le panel web.",
            error_detail=err_tail,
            cooldown_seconds=0,
        )
        db.move_to_failed(job, f"transient upload failed after {MAX_TRANSIENT_ATTEMPTS} attempts")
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
        db.save(job)


def _handle_copyright_check(job, cfg, db, notifier):
    streamer = job["streamer"]
    eff = resolve_job_options(job, cfg)
    opt_file = job.get("opt_file", "")
    video_id = job.get("yt_video_id", "")
    raw_title = job.get("raw_title", "Live")
    chat_gh_ref = job.get("chat_gh_ref")
    already_mirrored = bool(job.get("already_mirrored"))

    if (not opt_file or not os.path.exists(opt_file)) and not already_mirrored:
        logging.info(f"[{streamer}] Fichier local deja absent pour check copyright ({video_id}), job termine.")
        db.mark_done(job)
        _sync_catalog_safe(db, job, cfg)
        return

    block_countries = cfg.get("copyright_block_countries", ["FR"])
    state, reason = check_youtube_video_status(
        video_id,
        cfg["yt_secrets_path"],
        cfg["yt_token_path"],
        block_countries=block_countries,
    )
    db.record_quota_usage(1, "video_status_check", streamer=streamer, job_id=job["job_id"])
    logging.info(f"[{streamer}] Check copyright YouTube ({video_id}) : {state} ({reason})")

    if state == "ok":
        job["copyright_status"] = "ok"
        _safe_remove(opt_file)
        db.mark_done(job)
        _sync_catalog_safe(db, job, cfg)
        return

    if state == "blocked":
        job["copyright_status"] = f"blocked ({reason})"
        if already_mirrored:
            logging.info(f"[{streamer}] VOD bloquee ({reason}), miroirs deja envoyes.")
            db.mark_done(job)
            _sync_catalog_safe(db, job, cfg)
            return

        targets = eff.get("mirror_targets") or ("transferit", "gofile")
        mirrors = upload_to_mirrors(
            opt_file, cfg, streamer, raw_title, video_id,
            chat_gh_ref=chat_gh_ref, targets=targets,
        )
        ti_url = mirrors.get("transferit")
        gf_url = mirrors.get("gofile")
        job["transferit_url"] = ti_url
        job["gofile_url"] = gf_url

        links_lines = _format_mirror_links_lines(
            video_id, ti_url, gf_url, targets,
            chat_gh_ref=chat_gh_ref, include_yt_blocked=True,
        )

        if ti_url or gf_url:
            job["mirrored_at"] = time.time()
            msg = (
                f"La VOD « {raw_title} » a été bloquée sur YouTube ({reason}).\n"
                + "\n".join(links_lines)
            )
            detail = json.dumps(mirrors["errors"], ensure_ascii=False) if mirrors["errors"] else None
            notifier.notify_error(
                "yt_copyright_mirrored",
                streamer,
                msg,
                error_detail=detail,
                cooldown_seconds=0,
                ping=False,
            )
            _safe_remove(opt_file)
            db.mark_done(job)
            _sync_catalog_safe(db, job, cfg)
        else:
            targets_label = " et ".join(t.capitalize() if t != "transferit" else "Transfer.it" for t in targets)
            msg = (
                f"La VOD « {raw_title} » a été bloquée sur YouTube ({reason}), "
                f"et les uploads miroirs ({targets_label}) ont échoué. "
                f"J'ai gardé la vidéo locale ({opt_file}) et mis le job en échec."
            )
            notifier.notify_error(
                "yt_copyright_mirror_failed",
                streamer,
                msg,
                error_detail=json.dumps(mirrors["errors"], ensure_ascii=False),
                cooldown_seconds=0,
            )
            db.move_to_failed(job, "copyright blocked and mirror upload failed")
        return

    checks = job.get("copyright_checks", 0) + 1
    job["copyright_checks"] = checks
    max_checks = max(1, int(cfg.get("copyright_check_max_attempts", 4)))
    if checks < max_checks and check_disk_space(cfg["root_dir"], cfg, notifier) != "critical":
        delay = max(60, int(cfg.get("copyright_check_delay_seconds", 900)))
        job["next_retry_at"] = time.time() + delay
        db.save(job)
        return

    logging.info(
        f"[{streamer}] Fin de surveillance copyright ({checks}/{max_checks}, dernier etat={state}: {reason}). "
        f"Nettoyage du fichier local."
    )
    job["copyright_status"] = f"timeout ({state})"
    _safe_remove(opt_file)
    db.mark_done(job)
    _sync_catalog_safe(db, job, cfg)


def _handle_force_mirror(job, cfg, db, notifier):
    """Manually triggered mirror upload (Transfer.it and/or Gofile) from the web admin panel."""
    streamer = job["streamer"]
    eff = resolve_job_options(job, cfg)
    targets = eff.get("mirror_targets") or ("transferit", "gofile")
    opt_file = job.get("opt_file", "")
    video_id = job.get("yt_video_id", "")
    raw_title = job.get("raw_title", "Live")
    chat_gh_ref = job.get("chat_gh_ref")

    if not opt_file or not os.path.exists(opt_file):
        db.move_to_failed(job, "opt_file absent pour miroir manuel")
        return

    mirrors = upload_to_mirrors(
        opt_file, cfg, streamer, raw_title, video_id,
        chat_gh_ref=chat_gh_ref, targets=targets,
    )
    job["transferit_url"] = mirrors.get("transferit")
    job["gofile_url"] = mirrors.get("gofile")
    if job["transferit_url"] or job["gofile_url"]:
        job["mirrored_at"] = time.time()
        _safe_remove(opt_file)
        db.mark_done(job)
        _sync_catalog_safe(db, job, cfg)
    else:
        db.move_to_failed(job, f"force mirror failed: {mirrors['errors']}")


def _job_priority_rank(job, cfg):
    """Lower rank runs first: copyright checks > force mirror > remux > download > normal upload > low upload."""
    state = job.get("state", "pending_remux")
    if state == "pending_copyright_check":
        return 0
    if state == "pending_force_mirror":
        return 1
    if state == "pending_remux":
        return 2
    if state == "pending_download":
        return 3
    if state == "pending_upload":
        eff = resolve_job_options(job, cfg)
        if eff["upload_priority"] == "low" and not job.get("bypass_priority_defer"):
            return 5
        return 4
    return 6


def upload_worker_loop(config_store, db, shutdown_event, notifier):
    """Single sequential worker processing all jobs from SQLite with priority ordering."""
    logging.info("[UploadWorker] Demarre.")
    while not shutdown_event.is_set():
        try:
            cfg = config_store.get()
            jobs = db.list_jobs()
            now = time.time()
            ready_candidates = []
            next_wake = 5.0

            for job in jobs:
                retry_at = job.get("next_retry_at", 0.0)
                if retry_at <= now:
                    ready_candidates.append(job)
                else:
                    wait_for = retry_at - now
                    if wait_for < next_wake:
                        next_wake = wait_for

            if not ready_candidates:
                db.wakeup_event.wait(timeout=max(1.0, min(5.0, next_wake)))
                db.wakeup_event.clear()
                continue

            ready_candidates.sort(key=lambda j: (_job_priority_rank(j, cfg), float(j.get("created_at") or 0.0)))
            ready_job = ready_candidates[0]

            state = ready_job.get("state", "pending_remux")
            if state == "pending_download":
                _handle_download(ready_job, cfg, db, notifier)
            elif state == "pending_remux":
                _handle_remux(ready_job, cfg, db, notifier)
            elif state == "pending_upload":
                _handle_upload(ready_job, cfg, db, notifier)
            elif state == "pending_copyright_check":
                _handle_copyright_check(ready_job, cfg, db, notifier)
            elif state == "pending_force_mirror":
                _handle_force_mirror(ready_job, cfg, db, notifier)
            else:
                db.move_to_failed(ready_job, f"unknown state: {state}")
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
