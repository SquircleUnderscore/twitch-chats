"""Per-streamer capture loop with 10-min concat grace window, ad-aware clock, and SQLite live status."""

from collections import deque
from datetime import datetime
import json
import logging
import os
import subprocess
import threading
import time

from twitch_dvr.chat import record_chat, track_chapters
from twitch_dvr.thumbnail import get_video_duration
from twitch_dvr.twitch_api import get_stream_title
from twitch_dvr.utils import (
    StreamMediaClock,
    _safe_remove,
    check_disk_space,
    extract_categories_from_chapters,
    sanitize_filename,
)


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


def record_streamer_loop(streamer, config_store, live_monitor, db, shutdown_event, notifier,
                         streamer_stop_event=None):
    """Capture loop for a single streamer; respects both global shutdown and per-streamer hot-reload stop."""
    def _should_stop():
        return shutdown_event.is_set() or (streamer_stop_event is not None and streamer_stop_event.is_set())

    def _wait_stop(seconds):
        end = time.monotonic() + seconds
        while not _should_stop():
            rem = end - time.monotonic()
            if rem <= 0:
                return False
            shutdown_event.wait(min(0.5, rem))
        return True

    def _update_phase(**kwargs):
        if db is not None:
            try:
                db.upsert_live_status(streamer, **kwargs)
            except Exception:
                pass

    while not _should_stop():
        try:
            cfg = config_store.get()
            scfg = cfg.get("streamers", {}).get(streamer, {})
            is_kick = str(scfg.get("platform") or "twitch").strip().lower() == "kick"
            root_dir = cfg["root_dir"]
            streamer_dir = os.path.join(root_dir, streamer)
            os.makedirs(streamer_dir, exist_ok=True)
            min_bytes = int(cfg.get("min_recording_bytes", 5 * 1024 * 1024))
            max_hls_duration = cfg.get("max_hls_duration", "11h")
            chapter_poll = int(cfg.get("chapter_poll_seconds", 120))
            if scfg.get("enable_vtt_captions") is not None:
                enable_vtt = bool(scfg["enable_vtt_captions"])
            else:
                enable_vtt = bool(cfg.get("enable_vtt_captions", True))
            concat_grace_seconds = max(0, int(cfg.get("concat_grace_seconds", 600)))
            max_concat_total_seconds = max(0, int(cfg.get("max_concat_total_seconds", 37800)))
            ffprobe_path = cfg["ffprobe_path"]

            if not live_monitor.wait_until_live(streamer, timeout=2.0):
                continue

            status = live_monitor.get_status(streamer)
            if not status.get("is_live"):
                continue

            if check_disk_space(root_dir, cfg, notifier) == "critical":
                _update_phase(phase="paused_disk")
                _wait_stop(60)
                continue

            if is_kick:
                session_title = status.get("title") or "Live"
            else:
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

            while not _should_stop():
                seg_index += 1
                cur_status = live_monitor.get_status(streamer)
                seg_title = cur_status.get("title") or session_title
                seg_game = cur_status.get("game_name", "")

                seg_raw_file = os.path.join(streamer_dir, f"{session_base}_seg{seg_index}.ts")
                seg_chat_file = "" if is_kick else os.path.join(streamer_dir, f"{session_base}_seg{seg_index}_chat.vtt")
                seg_chat_gz_file = "" if is_kick else os.path.join(streamer_dir, f"{streamer}_{file_ts}_seg{seg_index}.json.gz")

                if seg_index == 1:
                    logging.info(f"[{streamer}] Live detecte : {seg_title}")
                else:
                    logging.info(
                        f"[{streamer}] Reprise du live dans la fenetre de grace (segment {seg_index}) : {seg_title}"
                    )

                stop_aux_event = threading.Event()
                chapters_list = []
                media_clock = StreamMediaClock()

                chat_thread = None
                if not is_kick:
                    chat_thread = threading.Thread(
                        target=record_chat,
                        args=(streamer, seg_chat_file, seg_chat_gz_file, seg_raw_file, stop_aux_event, enable_vtt, media_clock),
                        daemon=True,
                    )
                chapters_thread = threading.Thread(
                    target=track_chapters,
                    args=(streamer, seg_raw_file, seg_title, chapters_list, stop_aux_event, chapter_poll,
                          media_clock, live_monitor, seg_game),
                    kwargs={"allow_twitch_gql_fallback": not is_kick},
                    daemon=True,
                )
                if chat_thread is not None:
                    chat_thread.start()
                chapters_thread.start()

                if is_kick:
                    cmd_record = [
                        cfg["streamlink_path"],
                        "--loglevel", "info",
                        "--webbrowser=false",
                        f"https://kick.com/{streamer}",
                        "1080p60,1080p,best",
                        "--stream-segmented-duration", max_hls_duration,
                        "-o", seg_raw_file,
                    ]
                else:
                    cmd_record = [
                        cfg["streamlink_path"],
                        "--loglevel", "info",
                        f"twitch.tv/{streamer}",
                        "1080p60,1080p,best",
                        "--stream-segmented-duration", max_hls_duration,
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

                last_db_push = 0.0
                active_files_payload = json.dumps([s["raw_file"] for s in segments] + [seg_raw_file])
                _update_phase(
                    is_live=True,
                    title=seg_title,
                    game_name=seg_game,
                    phase="recording",
                    segment_index=seg_index,
                    recording_bytes=0,
                    recording_seconds=total_duration,
                    ad_breaks=0,
                    ad_paused_seconds=0.0,
                    grace_until=0.0,
                    active_files_json=active_files_payload,
                )

                while proc.poll() is None:
                    if _should_stop():
                        proc.terminate()
                        try:
                            proc.wait(timeout=15)
                        except subprocess.TimeoutExpired:
                            logging.warning(f"[{streamer}] streamlink ne s'est pas arrete proprement, kill force.")
                            proc.kill()
                            proc.wait()
                        break

                    now_m = time.monotonic()
                    if now_m - last_db_push >= 5.0:
                        last_db_push = now_m
                        cur_bytes = os.path.getsize(seg_raw_file) if os.path.exists(seg_raw_file) else 0
                        _update_phase(
                            phase="recording",
                            segment_index=seg_index,
                            recording_bytes=cur_bytes,
                            recording_seconds=round(total_duration + media_clock.elapsed(), 1),
                            ad_breaks=media_clock.ad_breaks,
                            ad_paused_seconds=round(media_clock.total_paused, 1),
                            active_files_json=active_files_payload,
                        )
                    time.sleep(1)

                rc = proc.wait()
                pump_thread.join(timeout=5)

                stop_aux_event.set()
                if chat_thread is not None:
                    chat_thread.join(timeout=15)
                chapters_thread.join(timeout=10)

                if media_clock.ad_breaks > 0:
                    logging.info(
                        f"[{streamer}] Synchronisation chat : {media_clock.ad_breaks} coupure(s) pub "
                        f"({media_clock.total_paused:.1f}s compensees)."
                    )

                live_monitor.mark_offline(streamer)

                tail_text = "\n".join(tail_buffer)
                is_normal_end = "no playable streams found" in tail_text.lower()
                if rc != 0 and not _should_stop() and not is_normal_end:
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
                        "chat_file": seg_chat_file if (enable_vtt and seg_chat_file and os.path.exists(seg_chat_file)) else "",
                        "chat_gz_file": seg_chat_gz_file if (seg_chat_gz_file and os.path.exists(seg_chat_gz_file)) else "",
                        "chapters_list": list(chapters_list),
                        "duration": seg_dur,
                    })
                    total_duration += max(0.0, seg_dur)
                else:
                    _safe_remove(seg_raw_file)
                    _safe_remove(seg_chat_file)
                    _safe_remove(seg_chat_gz_file)

                if (
                    _should_stop()
                    or not segments
                    or concat_grace_seconds <= 0
                    or (max_concat_total_seconds > 0 and total_duration >= max_concat_total_seconds)
                ):
                    break

                logging.info(
                    f"[{streamer}] Fin de segment ({len(segments)} seg, {int(total_duration)}s). "
                    f"Attente de {concat_grace_seconds}s avant envoi pour concatener si reprise..."
                )
                grace_until_ts = time.time() + concat_grace_seconds
                _update_phase(
                    is_live=False,
                    phase="grace_wait",
                    segment_index=len(segments),
                    recording_seconds=round(total_duration, 1),
                    grace_until=grace_until_ts,
                    active_files_json=json.dumps([s["raw_file"] for s in segments]),
                )

                deadline = time.monotonic() + concat_grace_seconds
                reconnected = False
                while not _should_stop():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    if live_monitor.wait_until_live(streamer, timeout=min(2.0, remaining)):
                        if live_monitor.get_status(streamer).get("is_live"):
                            reconnected = True
                            break

                if not reconnected:
                    break

            _update_phase(
                phase="idle",
                segment_index=0,
                recording_bytes=0,
                recording_seconds=0.0,
                ad_breaks=0,
                ad_paused_seconds=0.0,
                grace_until=0.0,
                active_files_json="[]",
            )

            if segments:
                all_chapters = []
                for s in segments:
                    all_chapters.extend(s.get("chapters_list") or [])
                cats = extract_categories_from_chapters(all_chapters)
                if not cats and status.get("game_name"):
                    cats = [str(status.get("game_name")).strip()]
                job = {
                    "streamer": streamer,
                    "raw_title": session_title,
                    "date_str": date_str,
                    "raw_file": segments[0]["raw_file"],
                    "opt_file": opt_file,
                    "chat_file": final_chat_file if (enable_vtt and not is_kick) else "",
                    "chat_gz_file": final_chat_gz_file if not is_kick else "",
                    "thumb_file": thumb_file,
                    "chapters_list": list(segments[0]["chapters_list"]),
                    "categories": cats,
                    "segments": segments,
                    "state": "pending_remux",
                }
                db.enqueue(job)
                logging.info(
                    f"[{streamer}] Session ajoutee a la file d'attente "
                    f"({len(segments)} segment(s) -> {os.path.basename(opt_file)})."
                )

            if _wait_stop(5):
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
            _wait_stop(30)
