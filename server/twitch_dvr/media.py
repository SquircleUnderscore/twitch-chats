"""Media probing and multi-segment merge helpers (video signature, VTT, chat .json.gz, chapters)."""

import gzip
import json
import logging
import os
import re
import subprocess

from twitch_dvr.utils import (
    _safe_remove,
    format_chapter_time,
    format_vtt_time,
    sanitize_youtube_text,
)


def probe_stream_signature(video_path, ffprobe_path):
    """Return a hashable (video_sig, audio_sig) tuple to verify ffmpeg -c copy concat compatibility."""
    cmd = [
        ffprobe_path,
        "-v", "error",
        "-show_entries", "stream=codec_type,codec_name,width,height,pix_fmt,sample_rate,channels",
        "-of", "json",
        video_path,
    ]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
        if result.returncode != 0:
            return None
        data = json.loads(result.stdout or "{}")
        streams = data.get("streams") or []
        video_sig = None
        audio_sig = None
        for st in streams:
            ctype = st.get("codec_type")
            if ctype == "video" and video_sig is None:
                video_sig = (
                    st.get("codec_name"),
                    st.get("width"),
                    st.get("height"),
                    st.get("pix_fmt"),
                )
            elif ctype == "audio" and audio_sig is None:
                audio_sig = (
                    st.get("codec_name"),
                    str(st.get("sample_rate")),
                    st.get("channels"),
                )
        if video_sig is None:
            return None
        return (video_sig, audio_sig)
    except Exception:
        return None


def parse_vtt_timestamp(ts_str):
    """Parse HH:MM:SS.mmm or MM:SS.mmm into float seconds."""
    ts_str = (ts_str or "").strip().replace(",", ".")
    parts = ts_str.split(":")
    if len(parts) == 3:
        h, m, s = parts
        return int(h) * 3600 + int(m) * 60 + float(s)
    if len(parts) == 2:
        m, s = parts
        return int(m) * 60 + float(s)
    raise ValueError(f"Invalid VTT timestamp: {ts_str}")


def merge_vtt_files(segment_specs, output_vtt_path):
    """Merge [(vtt_path, offset_sec), ...] into a single WebVTT file with shifted timestamps."""
    tmp_path = output_vtt_path + ".tmp"
    cue_count = 0
    ts_pattern = re.compile(r"^(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})\s*-->\s*(\d{1,2}:\d{2}(?::\d{2})?[.,]\d{3})(.*)$")

    try:
        with open(tmp_path, "w", encoding="utf-8") as out:
            out.write("WEBVTT\n\n")
            for vtt_path, offset_sec in segment_specs:
                if not vtt_path or not os.path.exists(vtt_path):
                    continue
                with open(vtt_path, "r", encoding="utf-8") as inp:
                    raw_content = inp.read().replace("\r\n", "\n").replace("\r", "\n")
                blocks = re.split(r"\n{2,}", raw_content.strip())
                for block in blocks:
                    lines = block.split("\n")
                    if not lines:
                        continue
                    first = lines[0].strip()
                    if first.startswith("WEBVTT") or first.startswith("NOTE"):
                        continue
                    ts_idx = 0
                    m = ts_pattern.match(lines[0].strip())
                    if not m and len(lines) > 1:
                        m = ts_pattern.match(lines[1].strip())
                        ts_idx = 1
                    if not m:
                        continue
                    try:
                        t_start = parse_vtt_timestamp(m.group(1)) + float(offset_sec)
                        t_end = parse_vtt_timestamp(m.group(2)) + float(offset_sec)
                    except ValueError:
                        continue
                    cue_text = "\n".join(lines[ts_idx + 1:]).strip()
                    if not cue_text or t_end <= t_start:
                        continue
                    settings = m.group(3) or ""
                    out.write(f"{format_vtt_time(t_start)} --> {format_vtt_time(t_end)}{settings}\n{cue_text}\n\n")
                    cue_count += 1

        if cue_count > 0:
            os.replace(tmp_path, output_vtt_path)
            return True
        _safe_remove(tmp_path)
        return False
    except Exception:
        _safe_remove(tmp_path)
        raise


def merge_chat_gz_files(streamer, segment_specs, output_gz_path):
    """Stream-merge [(gz_path, offset_sec), ...] into a single {"channel":...,"comments":[...]} gzip."""
    tmp_gz = output_gz_path + ".tmp"
    count = 0
    prefix = json.dumps({"channel": streamer}, ensure_ascii=False, separators=(",", ":"))[:-1] + ',"comments":['

    try:
        with gzip.open(tmp_gz, "wt", encoding="utf-8") as out:
            out.write(prefix)
            first = True
            for gz_path, offset_sec in segment_specs:
                if not gz_path or not os.path.exists(gz_path):
                    continue
                try:
                    with gzip.open(gz_path, "rt", encoding="utf-8") as inp:
                        data = json.load(inp)
                except Exception as e:
                    logging.warning(f"[{streamer}] Archive chat ignoree lors de la fusion ({gz_path}) : {e}")
                    continue
                comments = data.get("comments") if isinstance(data, dict) else None
                if not isinstance(comments, list):
                    continue
                for comment in comments:
                    if not isinstance(comment, dict):
                        continue
                    updated = dict(comment)
                    base_ts = float(updated.get("content_offset_seconds", 0.0) or 0.0)
                    updated["content_offset_seconds"] = round(base_ts + float(offset_sec), 2)
                    if not first:
                        out.write(",")
                    else:
                        first = False
                    out.write(json.dumps(updated, ensure_ascii=False, separators=(",", ":")))
                    count += 1
            out.write("]}")

        if count > 0:
            os.replace(tmp_gz, output_gz_path)
            return True
        _safe_remove(tmp_gz)
        return False
    except Exception:
        _safe_remove(tmp_gz)
        raise


def parse_chapter_line(line):
    """Parse 'MM:SS Title' or 'HH:MM:SS Title' into (seconds, title) or None."""
    m = re.match(r"^\s*(\d+):(\d{2})(?::(\d{2}))?\s+(.+?)\s*$", line or "")
    if not m:
        return None
    if m.group(3) is not None:
        secs = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + int(m.group(3))
    else:
        secs = int(m.group(1)) * 60 + int(m.group(2))
    return secs, m.group(4).strip()


def merge_chapters_lists(segment_specs):
    """Merge [(chapters_list, offset_sec), ...], shifting timestamps and dropping duplicate consecutive titles."""
    merged = []
    last_title = None
    last_sec = -10.0

    for chapters, offset_sec in segment_specs:
        if not chapters:
            continue
        for entry in chapters:
            parsed = parse_chapter_line(entry)
            if not parsed:
                continue
            rel_sec, title = parsed
            abs_sec = max(0.0, rel_sec + float(offset_sec))
            clean_title = sanitize_youtube_text(title, single_line=True)
            if not clean_title:
                continue
            if last_title is not None and clean_title.lower() == last_title.lower():
                continue
            if merged and (abs_sec - last_sec) < 10.0:
                continue
            merged.append(f"{format_chapter_time(abs_sec)} {clean_title}")
            last_title = clean_title
            last_sec = abs_sec

    return merged
