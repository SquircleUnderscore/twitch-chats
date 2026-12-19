"""Thumbnail generation with 20/50/75% chat-peak selection, anti-black-frame guard, and web preview."""

from datetime import datetime
import gzip
import io
import json
import logging
import os
import subprocess
import textwrap

from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageStat

from twitch_dvr.utils import MAX_THUMBNAIL_BYTES, _safe_remove, remove_accents


def get_video_duration(video_path, ffprobe_path):
    cmd = [
        ffprobe_path,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        video_path,
    ]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, timeout=30)
        if result.returncode != 0:
            return None
        dur = float(result.stdout.strip())
        return dur if dur > 0 else None
    except Exception:
        return None


def extract_frame(video_path, time_sec, output_img, ffmpeg_path):
    cmd = [
        ffmpeg_path, "-y",
        "-ss", str(max(0.0, float(time_sec))),
        "-i", video_path,
        "-vframes", "1",
        "-q:v", "2",
        output_img,
    ]
    try:
        subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=45)
        return os.path.exists(output_img) and os.path.getsize(output_img) > 0
    except Exception:
        return False


def style_and_rotate_image(img_or_path, width, angle):
    if isinstance(img_or_path, Image.Image):
        img = img_or_path.convert("RGBA")
    else:
        with Image.open(img_or_path) as raw_img:
            img = raw_img.convert("RGBA")

    height = max(1, int(round(width * 9 / 16)))
    img = img.resize((width, height), Image.Resampling.LANCZOS)

    radius = 14
    mask = Image.new("L", img.size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, img.size[0], img.size[1]), radius=radius, fill=255)
    img_rounded = img.copy()
    img_rounded.putalpha(mask)

    padding = 40
    canvas_size = (img.size[0] + padding * 2, img.size[1] + padding * 2)
    shadow = Image.new("RGBA", canvas_size, (0, 0, 0, 0))

    shadow_mask = Image.new("L", canvas_size, 0)
    shadow_draw = ImageDraw.Draw(shadow_mask)
    shadow_draw.rounded_rectangle(
        (padding + 7, padding + 13, padding + img.size[0] + 7, padding + img.size[1] + 13),
        radius=radius,
        fill=160,
    )
    shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(17))
    shadow.putalpha(shadow_mask)
    shadow.paste(img_rounded, (padding, padding), img_rounded)

    return shadow.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)


def _find_font(candidates, size):
    for path in candidates:
        if os.path.exists(path):
            try:
                return ImageFont.truetype(path, size)
            except Exception:
                continue
    return ImageFont.load_default()


def load_chat_timestamps(chat_gz_path):
    """Load sorted content_offset_seconds values from a .json.gz chat archive."""
    if not chat_gz_path or not os.path.exists(chat_gz_path):
        return []
    try:
        with gzip.open(chat_gz_path, "rt", encoding="utf-8") as f:
            data = json.load(f)
        comments = data.get("comments") if isinstance(data, dict) else None
        if not isinstance(comments, list):
            return []
        timestamps = []
        for c in comments:
            if isinstance(c, dict):
                try:
                    timestamps.append(float(c.get("content_offset_seconds", 0.0)))
                except (TypeError, ValueError):
                    continue
        timestamps.sort()
        return timestamps
    except Exception as e:
        logging.warning(f"Impossible de lire les timestamps du chat ({chat_gz_path}) : {e}")
        return []


def find_peak_chat_timestamp(timestamps, zone_start, zone_end, fallback_ts, window_sec=15.0, lead_sec=4.0):
    """Find the busiest chat window inside [zone_start, zone_end] and return timestamp slightly before its center."""
    in_zone = [ts for ts in timestamps if zone_start <= ts <= zone_end]
    if len(in_zone) < 2:
        return fallback_ts

    best_count = 0
    best_center = fallback_ts
    left = 0
    for right in range(len(in_zone)):
        while in_zone[right] - in_zone[left] > window_sec:
            left += 1
        count = right - left + 1
        if count > best_count:
            best_count = count
            best_center = 0.5 * (in_zone[left] + in_zone[right])

    if best_count < 2:
        return fallback_ts
    return max(zone_start, min(zone_end, best_center - lead_sec))


def pick_thumbnail_timestamps(duration, chat_gz_path=None):
    """Return [(target_ts, zone_start, zone_end), ...] around 20%, 50%, 75% guided by chat activity."""
    if duration is None or duration <= 0:
        return [(10.0, 0.0, 30.0)]

    anchors = [
        (duration * 0.20, duration * 0.10, duration * 0.30),
        (duration * 0.50, duration * 0.40, duration * 0.60),
        (duration * 0.75, duration * 0.65, duration * 0.85),
    ]

    if duration < 30.0:
        return [
            (max(0.0, min(duration - 0.5, a)), max(0.0, s), max(0.0, min(duration - 0.2, e)))
            for a, s, e in anchors
        ]

    min_ts = 5.0
    max_ts = max(min_ts, duration - 5.0)
    chat_ts = load_chat_timestamps(chat_gz_path) if chat_gz_path else []

    results = []
    for anchor, z_start, z_end in anchors:
        z_s = max(min_ts, min(max_ts, z_start))
        z_e = max(z_s, min(max_ts, z_end))
        fallback = max(z_s, min(z_e, anchor))
        if chat_ts:
            picked = find_peak_chat_timestamp(chat_ts, z_s, z_e, fallback)
        else:
            picked = fallback
        results.append((picked, z_s, z_e))
    return results


def _score_frame_quality(img_path):
    """Score frame usability: (is_good, stddev, mean). Rejects nearly black or flat frames."""
    try:
        with Image.open(img_path) as im:
            gray = im.convert("L")
            stat = ImageStat.Stat(gray)
            mean_val = float(stat.mean[0])
            std_val = float(stat.stddev[0])
        is_good = mean_val >= 18.0 and std_val >= 10.0
        return is_good, std_val, mean_val
    except Exception:
        return False, -1.0, 0.0


def extract_best_frame(video_path, target_ts, zone_start, zone_end, output_img, ffmpeg_path):
    """Extract frame at target_ts; if dark/flat, try nearby offsets inside [zone_start, zone_end]."""
    if not extract_frame(video_path, target_ts, output_img, ffmpeg_path):
        return False

    is_good, best_std, _ = _score_frame_quality(output_img)
    if is_good:
        return True

    candidate_path = f"{output_img}.cand.jpg"
    best_candidate_found = False
    offsets = (-5.0, 5.0, -15.0, 15.0)
    try:
        for off in offsets:
            cand_ts = max(zone_start, min(zone_end, target_ts + off))
            if abs(cand_ts - target_ts) < 0.5:
                continue
            if not extract_frame(video_path, cand_ts, candidate_path, ffmpeg_path):
                continue
            cand_good, cand_std, _ = _score_frame_quality(candidate_path)
            if cand_good or cand_std > best_std:
                os.replace(candidate_path, output_img)
                best_std = cand_std
                best_candidate_found = True
                if cand_good:
                    return True
    finally:
        _safe_remove(candidate_path)

    return os.path.exists(output_img) and os.path.getsize(output_img) > 0 or best_candidate_found


def _compose_thumbnail_image(title, streamer, date_str, base_bg, card_inputs, text_color, bg_darken=0.5):
    canvas_w, canvas_h = 1280, 720
    if base_bg and os.path.exists(base_bg):
        with Image.open(base_bg) as raw_bg:
            bg = raw_bg.convert("RGB")
    else:
        bg = Image.new("RGB", (canvas_w, canvas_h), (30, 34, 45))

    bg = bg.resize((canvas_w, canvas_h), Image.Resampling.LANCZOS)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=17))
    darken = float(bg_darken) if bg_darken is not None else 0.5
    if darken > 0:
        bg_dark = Image.new("RGB", bg.size, (0, 0, 0))
        bg = Image.blend(bg, bg_dark, min(1.0, darken))

    layer_cards = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
    card_layout = [
        (733, 4, (500, -53)),
        (633, -2, (547, 213)),
        (500, 5, (733, 400)),
    ]
    for card_src, (width, angle, pos) in zip(card_inputs, card_layout):
        if card_src is None:
            continue
        if isinstance(card_src, str) and (not os.path.exists(card_src) or os.path.getsize(card_src) <= 0):
            continue
        card = style_and_rotate_image(card_src, width=width, angle=angle)
        layer_cards.paste(card, pos, card)

    bg = Image.alpha_composite(bg.convert("RGBA"), layer_cards)

    font_title = _find_font([
        "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf",
        "/usr/share/fonts/truetype/msttcorefonts/impact.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ], 100)

    clean_title = remove_accents(title or "").upper()
    raw_lines = textwrap.wrap(clean_title, width=10)
    text_block_width = 533
    text_block_height = 720
    master_text = Image.new("RGBA", (text_block_width, text_block_height), (0, 0, 0, 0))

    rendered_lines = []
    for line in raw_lines:
        line = line.strip()
        if not line:
            continue
        temp_w = max(2200, len(line) * 120 + 200)
        temp_h = 340
        temp = Image.new("RGBA", (temp_w, temp_h), (0, 0, 0, 0))
        draw_temp = ImageDraw.Draw(temp)
        draw_temp.text((50, 50), line, font=font_title, fill=text_color)
        bbox = draw_temp.textbbox((50, 50), line, font=font_title)
        if bbox and bbox[2] > bbox[0] and bbox[3] > bbox[1]:
            cropped = temp.crop((bbox[0], bbox[1], bbox[2], bbox[3]))
            if cropped.width > 0 and cropped.height > 0:
                rendered_lines.append(cropped)

    if not rendered_lines:
        temp = Image.new("RGBA", (1000, 300), (0, 0, 0, 0))
        draw_temp = ImageDraw.Draw(temp)
        draw_temp.text((50, 50), "LIVE", font=font_title, fill=text_color)
        bbox = draw_temp.textbbox((50, 50), "LIVE", font=font_title)
        if bbox and bbox[2] > bbox[0] and bbox[3] > bbox[1]:
            rendered_lines.append(temp.crop((bbox[0], bbox[1], bbox[2], bbox[3])))

    if rendered_lines:
        line_height = max(1, text_block_height // len(rendered_lines))
        for i, cropped_line in enumerate(rendered_lines):
            stretched_line = cropped_line.resize(
                (text_block_width, line_height), Image.Resampling.LANCZOS
            )
            master_text.paste(stretched_line, (0, i * line_height))
        bg.paste(master_text, (0, 0), master_text)

    font_date = _find_font([
        "/usr/share/fonts/truetype/msttcorefonts/Arial_Bold.ttf",
        "/usr/share/fonts/truetype/msttcorefonts/arialbd.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ], 34)

    draw = ImageDraw.Draw(bg)
    date_text = f"VOD du {date_str} • {streamer}"
    bbox_date = draw.textbbox((0, 0), date_text, font=font_date)
    x_date = canvas_w - (bbox_date[2] - bbox_date[0]) - 27
    y_date = canvas_h - 47
    draw.text(
        (x_date, y_date),
        date_text,
        font=font_date,
        fill="white",
        stroke_width=3,
        stroke_fill="black",
    )

    return bg.convert("RGB")


def generate_pro_thumbnail(title, streamer, date_str, base_bg, video_path, output_path, text_color,
                           ffmpeg_path="/usr/bin/ffmpeg", ffprobe_path="/usr/bin/ffprobe",
                           bg_darken=0.5, chat_gz_path=None):
    """Generate a 1280x720 JPEG thumbnail strictly under 2 MB with safe cleanup and emoji handling."""
    if not base_bg or not os.path.exists(base_bg):
        logging.warning(f"[{streamer}] Image de fond introuvable : {base_bg}")
        return False

    tmp_files = [
        f"{output_path}_f1.jpg",
        f"{output_path}_f2.jpg",
        f"{output_path}_f3.jpg",
    ]

    try:
        dur = get_video_duration(video_path, ffprobe_path)
        ts_specs = pick_thumbnail_timestamps(dur, chat_gz_path=chat_gz_path)

        for (ts, z_s, z_e), tmp_path in zip(ts_specs, tmp_files):
            extract_best_frame(video_path, ts, z_s, z_e, tmp_path, ffmpeg_path)

        rgb_out = _compose_thumbnail_image(
            title=title,
            streamer=streamer,
            date_str=date_str,
            base_bg=base_bg,
            card_inputs=tmp_files,
            text_color=text_color,
            bg_darken=bg_darken,
        )
        for quality in (92, 85, 75, 65):
            rgb_out.save(output_path, format="JPEG", quality=quality, optimize=True)
            if os.path.exists(output_path) and os.path.getsize(output_path) < MAX_THUMBNAIL_BYTES:
                break

        return os.path.exists(output_path) and os.path.getsize(output_path) > 0
    finally:
        for tmp_path in tmp_files:
            _safe_remove(tmp_path)


def _make_placeholder_card(label, color_rgb):
    im = Image.new("RGB", (640, 360), color_rgb)
    draw = ImageDraw.Draw(im)
    draw.rectangle((16, 16, 624, 344), outline=(255, 255, 255), width=3)
    font = _find_font(["/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"], 36)
    bbox = draw.textbbox((0, 0), label, font=font)
    tx = (640 - (bbox[2] - bbox[0])) // 2
    ty = (360 - (bbox[3] - bbox[1])) // 2
    draw.text((tx, ty), label, font=font, fill=(245, 245, 245))
    return im


def generate_preview_thumbnail(title, streamer, base_bg, text_color, bg_darken=0.5, date_str=None):
    """Render an in-memory 1280x720 JPEG preview thumbnail for the admin panel."""
    date_label = date_str or datetime.now().strftime("%d-%m-%Y")
    cards = [
        _make_placeholder_card("CAPTURE 20%", (45, 55, 72)),
        _make_placeholder_card("CAPTURE 50%", (64, 52, 86)),
        _make_placeholder_card("CAPTURE 75%", (44, 74, 78)),
    ]
    rgb_out = _compose_thumbnail_image(
        title=title or "APERCU MINIATURE LIVE",
        streamer=streamer,
        date_str=date_label,
        base_bg=base_bg,
        card_inputs=cards,
        text_color=text_color or "white",
        bg_darken=bg_darken,
    )
    buf = io.BytesIO()
    rgb_out.save(buf, format="JPEG", quality=88, optimize=True)
    return buf.getvalue()
