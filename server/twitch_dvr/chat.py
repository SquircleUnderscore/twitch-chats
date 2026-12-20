"""Twitch TLS IRC chat recording, WebVTT generation, streaming gzip, and chapter tracking."""

import gzip
import json
import logging
import os
import re
import socket
import ssl
import time
import urllib.request

from twitch_dvr.twitch_api import get_stream_title
from twitch_dvr.utils import (
    TWITCH_GQL_CLIENT_ID,
    TWITCH_GQL_URL,
    TWITCH_IRC_HOST,
    TWITCH_IRC_TLS_PORT,
    escape_vtt_text,
    format_chapter_time,
    format_vtt_time,
    sanitize_youtube_text,
    unescape_irc_tag,
)

_VOD_COMMENTS_SHA256 = "b70a3591ff0f4e0313d126c6a1502d79a1c02baebb288227c582044aa76adf6a"


def extract_twitch_vod_id(vod_url):
    """Extract numeric Twitch VOD ID from URLs like https://www.twitch.tv/videos/123456789."""
    if not vod_url:
        return None
    m = re.search(r"twitch\.tv/videos/(\d+)", str(vod_url))
    return m.group(1) if m else None


def download_twitch_vod_chat(vod_url, streamer, out_gz_path, out_vtt_path=None,
                             progress_cb=None, max_pages=4000):
    """Download Twitch VOD chat via GQL VideoCommentsByOffsetOrCursor into .json.gz (and optional .vtt).

    Returns (comment_count, has_vtt).
    """
    vod_id = extract_twitch_vod_id(vod_url)
    if not vod_id:
        return 0, False

    headers = {
        "Client-ID": TWITCH_GQL_CLIENT_ID,
        "Content-Type": "application/json",
    }
    tmp_gz = out_gz_path + ".tmp"
    tmp_vtt = (out_vtt_path + ".tmp") if out_vtt_path else None
    prefix = json.dumps({"channel": streamer}, ensure_ascii=False, separators=(",", ":"))[:-1] + ',"comments":['

    count = 0
    cursor = None
    vtt_messages = []
    last_state_text = ""
    last_state_start = 0.0
    vtt_cues = 0
    vtt_handle = None

    try:
        if tmp_vtt:
            vtt_handle = open(tmp_vtt, "w", encoding="utf-8")
            vtt_handle.write("WEBVTT\n\n")

        with gzip.open(tmp_gz, "wt", encoding="utf-8") as gz:
            gz.write(prefix)
            first = True

            for _page in range(max_pages):
                variables = {"videoID": str(vod_id)}
                if cursor is None:
                    variables["contentOffsetSeconds"] = 0
                else:
                    variables["cursor"] = cursor

                body_payload = [{
                    "operationName": "VideoCommentsByOffsetOrCursor",
                    "variables": variables,
                    "extensions": {
                        "persistedQuery": {
                            "version": 1,
                            "sha256Hash": _VOD_COMMENTS_SHA256,
                        }
                    },
                }]
                req = urllib.request.Request(
                    TWITCH_GQL_URL,
                    data=json.dumps(body_payload).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=20) as resp:
                    parsed = json.loads(resp.read().decode("utf-8"))

                root = parsed[0] if isinstance(parsed, list) and parsed else parsed
                comments_obj = ((root.get("data") or {}).get("video") or {}).get("comments") or {}
                edges = comments_obj.get("edges") or []
                if not edges:
                    break

                for edge in edges:
                    node = (edge or {}).get("node") or {}
                    msg_obj = node.get("message") or {}
                    commenter = node.get("commenter") or {}
                    fragments = msg_obj.get("fragments") or []

                    body_parts = []
                    emotes = []
                    js_pos = 0
                    for frag in fragments:
                        text = frag.get("text") or ""
                        frag_len_utf16 = len(text.encode("utf-16-le")) // 2
                        emote_info = frag.get("emote")
                        if emote_info and emote_info.get("emoteID"):
                            emotes.append({
                                "emoticon_id": str(emote_info["emoteID"]),
                                "start": js_pos,
                                "end": js_pos + frag_len_utf16,
                            })
                        body_parts.append(text)
                        js_pos += frag_len_utf16

                    msg_body = "".join(body_parts) if fragments else (msg_obj.get("body") or "")
                    display_name = commenter.get("displayName") or commenter.get("login") or "Anonymous"
                    color = msg_obj.get("userColor") or ""
                    offset_sec = float(node.get("contentOffsetSeconds") or 0.0)

                    badges = []
                    for b in (msg_obj.get("userBadges") or []):
                        set_id = b.get("setID") or b.get("_id")
                        version = b.get("version") or "1"
                        if set_id:
                            badges.append({"_id": str(set_id), "version": str(version)})

                    comment_json = {
                        "_id": str(node.get("id") or ""),
                        "content_offset_seconds": round(offset_sec, 2),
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
                    if not first:
                        gz.write(",")
                    else:
                        first = False
                    gz.write(json.dumps(comment_json, ensure_ascii=False, separators=(",", ":")))
                    count += 1

                    if vtt_handle is not None:
                        safe_user = escape_vtt_text(display_name)
                        safe_msg = escape_vtt_text(msg_body)
                        vtt_messages.append((offset_sec, f"<b>{safe_user}</b>: {safe_msg}"))
                        active_msgs = [m[1] for m in vtt_messages if offset_sec - m[0] <= 10.0][-4:]
                        cur_state = "\n".join(active_msgs)
                        if cur_state != last_state_text:
                            if last_state_text and offset_sec > last_state_start:
                                vtt_handle.write(
                                    f"{format_vtt_time(last_state_start)} --> {format_vtt_time(offset_sec)}\n"
                                    f"{last_state_text}\n\n"
                                )
                                vtt_cues += 1
                            last_state_text = cur_state
                            last_state_start = offset_sec
                        vtt_messages = [m for m in vtt_messages if offset_sec - m[0] <= 15.0]

                    if progress_cb and count % 500 == 0:
                        progress_cb(count)

                page_info = comments_obj.get("pageInfo") or {}
                next_cursor = edges[-1].get("cursor")
                if not page_info.get("hasNextPage") or not next_cursor or next_cursor == cursor:
                    break
                cursor = next_cursor

            gz.write("]}")

        if vtt_handle is not None:
            if last_state_text:
                end_ts = last_state_start + 8.0
                vtt_handle.write(
                    f"{format_vtt_time(last_state_start)} --> {format_vtt_time(end_ts)}\n"
                    f"{last_state_text}\n\n"
                )
                vtt_cues += 1
            vtt_handle.close()
            vtt_handle = None

        has_vtt = False
        if count > 0:
            os.replace(tmp_gz, out_gz_path)
            if tmp_vtt and vtt_cues > 0:
                os.replace(tmp_vtt, out_vtt_path)
                has_vtt = True
            elif tmp_vtt and os.path.exists(tmp_vtt):
                os.remove(tmp_vtt)
        else:
            if os.path.exists(tmp_gz):
                os.remove(tmp_gz)
            if tmp_vtt and os.path.exists(tmp_vtt):
                os.remove(tmp_vtt)

        if progress_cb and count > 0:
            progress_cb(count)
        return count, has_vtt
    except Exception:
        if vtt_handle is not None:
            try:
                vtt_handle.close()
            except Exception:
                pass
        for p in (tmp_gz, tmp_vtt):
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        raise


def track_chapters(streamer, raw_file, first_title, chapters_list, stop_event,
                   chapter_poll_seconds=120, media_clock=None, live_monitor=None, first_game="",
                   allow_twitch_gql_fallback=True):
    while not (os.path.exists(raw_file) and os.path.getsize(raw_file) > 0) and not stop_event.is_set():
        time.sleep(0.5)
    if stop_event.is_set():
        return

    if media_clock is not None:
        media_clock.start()
    fallback_start = time.monotonic()

    def _elapsed():
        if media_clock is not None:
            return media_clock.elapsed()
        return time.monotonic() - fallback_start

    clean_first = sanitize_youtube_text(first_title, single_line=True) or "Live"
    last_game = sanitize_youtube_text(first_game, single_line=True)
    first_label = f"[{last_game}] {clean_first}" if last_game else clean_first
    chapters_list.append(f"00:00 {first_label}")
    last_title = clean_first

    while not stop_event.is_set():
        if stop_event.wait(chapter_poll_seconds):
            break

        current_title = None
        current_game = ""
        if live_monitor is not None:
            st = live_monitor.get_status(streamer)
            if st.get("is_live"):
                current_title = st.get("title")
                current_game = sanitize_youtube_text(st.get("game_name", ""), single_line=True)
        if not current_title and allow_twitch_gql_fallback:
            current_title = get_stream_title(streamer, shutdown_event=stop_event)

        if not current_title or current_title == "Live":
            continue
        clean_current = sanitize_youtube_text(current_title, single_line=True)
        if clean_current and (clean_current != last_title or (current_game and current_game != last_game)):
            elapsed = _elapsed()
            if elapsed >= 10:
                label = f"[{current_game}] {clean_current}" if current_game else clean_current
                chapters_list.append(f"{format_chapter_time(elapsed)} {label}")
                last_title = clean_current
                if current_game:
                    last_game = current_game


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


def record_chat(streamer, chat_file, json_gz_file, raw_file, stop_event, enable_vtt=True, media_clock=None):
    while not (os.path.exists(raw_file) and os.path.getsize(raw_file) > 0) and not stop_event.is_set():
        time.sleep(0.5)
    if stop_event.is_set():
        return

    if media_clock is not None:
        media_clock.start()
    fallback_start = time.monotonic()

    def _elapsed():
        if media_clock is not None:
            return media_clock.elapsed()
        return time.monotonic() - fallback_start

    def _is_paused():
        return media_clock is not None and media_clock.is_paused()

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

                                elapsed = _elapsed()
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

                        if vtt_handle and not _is_paused():
                            current_time = _elapsed()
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
            end_time = _elapsed()
            if end_time > last_state_start:
                t_start = format_vtt_time(last_state_start)
                t_end = format_vtt_time(end_time)
                vtt_handle.write(f"{t_start} --> {t_end}\n{last_state_text}\n\n")
    finally:
        if vtt_handle:
            vtt_handle.close()

    compress_jsonl_to_gz(streamer, jsonl_file, json_gz_file)
