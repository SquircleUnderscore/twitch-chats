"""Historical YouTube VOD catalog importer for the public archive page.

Uses read-only OAuth access tokens (never modifies request.token) to fetch all
videos from configured public YouTube playlists via YouTube Data API v3, enriches
them with metadata/duration/regionRestriction/[TwChat:...] tags, and merges
cleanly with DVR SQLite jobs and mirror_links.log.
"""

from datetime import datetime, timezone
import json
import logging
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from twitch_dvr.config import DEFAULT_CONFIG_PATH, load_config
from twitch_dvr.db import DVRDatabase
from twitch_dvr.mirrors import _load_youtube_access_token
from twitch_dvr.utils import extract_categories_from_chapters

_TITLE_PATTERN = re.compile(
    r"^(?P<title>.+?)\s*\|\s*(?P<streamer>[A-Za-z0-9_]+)\s*\((?P<date>\d{2}-\d{2}-\d{4})\)\s*$"
)
_ISO_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?$"
)
_TWCHAT_RE = re.compile(r"\[TwChat:([^\s\]]+)\]")
_DATE_RE = re.compile(r"\b(\d{2}-\d{2}-\d{4})\b")
_YT_URL_ID_RE = re.compile(r"(?:youtu\.be/|youtube\.com/watch\?v=)([A-Za-z0-9_-]{6,20})")
_MIRROR_TS_RE = re.compile(r"^\[(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\]")


def parse_iso8601_duration(iso_str):
    """Parse an ISO-8601 YouTube duration string (e.g. PT3H42M10S) into integer seconds."""
    if not iso_str:
        return 0
    m = _ISO_DURATION_RE.match(str(iso_str).strip())
    if not m:
        return 0
    days = int(m.group("days") or 0)
    hours = int(m.group("hours") or 0)
    minutes = int(m.group("minutes") or 0)
    seconds = int(m.group("seconds") or 0)
    return days * 86400 + hours * 3600 + minutes * 60 + seconds


_DESC_CAT_RE = re.compile(r"^Cat[ée]gories?\s*:\s*(.+)$", re.IGNORECASE | re.MULTILINE)


def extract_categories_from_description(description):
    """Extract deduplicated categories/games from YouTube description ('Catégorie(s) :' and chapter lines)."""
    if not description:
        return []
    text = str(description)
    seen = set()
    cats = []

    def _add(val):
        cs = str(val or "").strip()
        if cs and cs.lower() not in seen:
            seen.add(cs.lower())
            cats.append(cs)

    for m in _DESC_CAT_RE.finditer(text):
        for part in m.group(1).split(","):
            _add(part)

    for ch_cat in extract_categories_from_chapters(text.splitlines()):
        _add(ch_cat)

    return cats


def extract_chat_gh_ref(description):
    """Extract [TwChat:<tag>/<filename>] reference from a YouTube video description."""
    if not description:
        return ""
    m = _TWCHAT_RE.search(str(description))
    return m.group(1).strip() if m else ""


def parse_youtube_title_metadata(yt_title, published_at_iso="", description="", known_streamers=None):
    """Extract (clean_title, inferred_streamer, date_str) from title/description/publishedAt."""
    title_raw = (yt_title or "").strip()
    known_map = {s.lower(): s for s in (known_streamers or ())}
    clean_title = title_raw or "VOD"
    inferred_streamer = ""
    date_str = ""

    m = _TITLE_PATTERN.match(title_raw)
    if m:
        clean_title = m.group("title").strip() or title_raw
        cand = m.group("streamer").strip()
        inferred_streamer = known_map.get(cand.lower(), cand)
        date_str = m.group("date").strip()

    if description and (not inferred_streamer or not date_str):
        desc_no_chat = _TWCHAT_RE.sub("", str(description)).strip()
        tail_lines = [ln.strip() for ln in desc_no_chat.splitlines() if ln.strip()][-6:]
        for ln in reversed(tail_lines):
            if not inferred_streamer and ln.lower() in known_map:
                inferred_streamer = known_map[ln.lower()]
            if not date_str:
                dm = _DATE_RE.search(ln)
                if dm:
                    date_str = dm.group(1)

    if not date_str and published_at_iso:
        try:
            dt = datetime.fromisoformat(str(published_at_iso).replace("Z", "+00:00"))
            date_str = dt.strftime("%d-%m-%Y")
        except Exception:
            pass

    return clean_title, inferred_streamer, date_str


def evaluate_video_block_status(item, block_countries=("FR",)):
    """Evaluate YouTube copyright/region block status from a videos.list item."""
    if not isinstance(item, dict):
        return False, ""
    status = item.get("status") or {}
    content = item.get("contentDetails") or {}
    upload_status = (status.get("uploadStatus") or "").lower()
    block_set = {c.upper() for c in (block_countries or ())}

    if upload_status == "rejected":
        reason = status.get("rejectionReason") or "rejected"
        return True, f"uploadStatus=rejected ({reason})"

    rr = content.get("regionRestriction") or {}
    blocked = [c.upper() for c in (rr.get("blocked") or [])]
    allowed = [c.upper() for c in (rr.get("allowed") or [])]

    if blocked:
        matched = sorted(set(blocked) & block_set)
        if matched:
            return True, f"Bloque dans {', '.join(matched)} ({len(blocked)} pays)"
        if len(blocked) >= 100:
            return True, f"Blocage quasi mondial ({len(blocked)} pays)"

    if allowed and block_set and not (set(allowed) & block_set):
        return True, f"Non autorise en {', '.join(sorted(block_set))} (allowed={len(allowed)} pays)"

    return False, ""


def pick_best_thumbnail(thumbnails_dict, video_id):
    """Pick the sharpest thumbnail URL from YouTube snippet.thumbnails."""
    thumbs = thumbnails_dict or {}
    for key in ("maxres", "standard", "high", "medium", "default"):
        entry = thumbs.get(key)
        if isinstance(entry, dict) and entry.get("url"):
            return str(entry["url"])
    return f"https://i.ytimg.com/vi/{video_id}/hqdefault.jpg"


def _parse_iso_timestamp(iso_str):
    if not iso_str:
        return 0.0
    try:
        dt = datetime.fromisoformat(str(iso_str).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return 0.0


def _yt_api_get(url, secrets_path, token_path):
    """Perform an authenticated GET to YouTube Data API v3 with one OAuth refresh retry."""
    last_err = None
    for attempt in range(2):
        try:
            access_token = _load_youtube_access_token(
                secrets_path, token_path, force_refresh=(attempt == 1)
            )
            req = urllib.request.Request(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code == 401 and attempt == 0:
                continue
            raise
    raise last_err


def _fetch_playlist_video_ids(playlist_id, secrets_path, token_path):
    """Fetch all video IDs from a YouTube playlist. Returns (ids_list, quota_units)."""
    ids = []
    seen = set()
    page_token = ""
    quota_units = 0

    while True:
        params = {
            "part": "contentDetails,status",
            "playlistId": playlist_id,
            "maxResults": "50",
        }
        if page_token:
            params["pageToken"] = page_token
        url = "https://www.googleapis.com/youtube/v3/playlistItems?" + urllib.parse.urlencode(params)
        payload = _yt_api_get(url, secrets_path, token_path)
        quota_units += 1

        for item in payload.get("items") or []:
            cd = item.get("contentDetails") or {}
            st = item.get("status") or {}
            privacy = (st.get("privacyStatus") or "").lower()
            vid = (cd.get("videoId") or "").strip()
            if not vid or privacy == "private":
                continue
            if vid not in seen:
                seen.add(vid)
                ids.append(vid)

        page_token = (payload.get("nextPageToken") or "").strip()
        if not page_token:
            break

    return ids, quota_units


def sync_mirror_log_to_catalog(root_dir, db):
    """Enrich vod_catalog entries from <root_dir>/mirror_links.log without overwriting newer links."""
    mirror_log = os.path.join(root_dir, "mirror_links.log")
    if not os.path.exists(mirror_log):
        return 0
    enriched = 0
    try:
        with open(mirror_log, "r", encoding="utf-8", errors="replace") as f:
            for raw_line in f:
                line = raw_line.strip()
                if not line:
                    continue
                parts = [p.strip() for p in line.split("|")]
                kv = {}
                for p in parts:
                    if "=" in p:
                        k, v = p.split("=", 1)
                        kv[k.strip().lower()] = v.strip()
                yt_raw = kv.get("youtube", "")
                m_vid = _YT_URL_ID_RE.search(yt_raw)
                if not m_vid:
                    continue
                vid = m_vid.group(1)
                existing = db.get_vod(vid)
                if not existing:
                    continue
                ti = kv.get("transferit", "")
                bh = kv.get("buzzheavier", "")
                gf = kv.get("gofile", "")
                if ti.upper() in ("", "FAILED", "N/A"):
                    ti = ""
                if bh.upper() in ("", "FAILED", "N/A"):
                    bh = ""
                if gf.upper() in ("", "FAILED", "N/A"):
                    gf = ""
                chat_ref = extract_chat_gh_ref(kv.get("chat", ""))

                mirrored_at = None
                m_ts = _MIRROR_TS_RE.match(line)
                if m_ts:
                    try:
                        mirrored_at = datetime.strptime(m_ts.group(1), "%Y-%m-%d %H:%M:%S").timestamp()
                    except Exception:
                        mirrored_at = None

                if (
                    (ti and not existing.get("transferit_url"))
                    or (bh and not existing.get("buzzheavier_url"))
                    or (gf and not existing.get("gofile_url"))
                    or (chat_ref and not existing.get("chat_gh_ref"))
                ):
                    db.upsert_vod_catalog({
                        "yt_video_id": vid,
                        "transferit_url": ti or None,
                        "buzzheavier_url": bh or None,
                        "gofile_url": gf or None,
                        "mirrored_at": mirrored_at,
                        "chat_gh_ref": chat_ref or None,
                    })
                    enriched += 1
    except Exception as e:
        logging.warning(f"[CatalogImport] Lecture mirror_links.log echouee : {e}")
    return enriched


def import_youtube_catalog(cfg, db, progress_cb=None):
    """Import all public historical YouTube VODs into SQLite vod_catalog and merge DVR jobs."""
    secrets_path = cfg.get("yt_secrets_path", "")
    token_path = cfg.get("yt_token_path", "")
    block_countries = cfg.get("copyright_block_countries", ["FR"])
    streamers_cfg = cfg.get("streamers", {})
    known_streamers = list(streamers_cfg.keys())

    excluded_lower = set()
    public_playlists = []
    seen_pids = set()
    for name, scfg in streamers_cfg.items():
        vis = scfg.get("public_visibility")
        if vis is not None:
            include = vis != "hidden"
        else:
            include = bool(scfg.get("include_in_public_site", scfg.get("include_in_general_playlist", True)))
        if not include:
            excluded_lower.add(name.lower())
            continue
        pid = (scfg.get("playlist_id") or "").strip()
        if pid and pid not in seen_pids:
            seen_pids.add(pid)
            attr_name = (scfg.get("public_display_name") or name).strip() or name
            public_playlists.append((attr_name, pid))

    general_playlist_id = (cfg.get("general_playlist_id") or "").strip()

    # Keep catalog clean if a streamer was newly marked hidden
    if excluded_lower:
        db.delete_vods_by_streamers(excluded_lower)

    summary = {
        "imported": 0,
        "skipped_excluded": 0,
        "skipped_unavailable": 0,
        "playlists_ok": 0,
        "playlists_failed": [],
        "quota_units": 0,
    }

    vid_meta = {}  # video_id -> {"streamer": str, "playlist_id": str}

    def _emit(msg):
        if progress_cb:
            try:
                progress_cb(msg)
            except Exception:
                pass

    # 1. Per-streamer playlists (authoritative attribution)
    for streamer_name, pid in public_playlists:
        _emit(f"Lecture playlist {streamer_name}...")
        try:
            vids, units = _fetch_playlist_video_ids(pid, secrets_path, token_path)
            summary["quota_units"] += units
            summary["playlists_ok"] += 1
            for vid in vids:
                vid_meta.setdefault(vid, {"streamer": streamer_name, "playlist_id": pid})
        except urllib.error.HTTPError as e:
            detail = f"HTTP {e.code}"
            try:
                body = e.read().decode("utf-8", errors="replace")[:200]
                if body:
                    detail = f"HTTP {e.code}: {body}"
            except Exception:
                pass
            logging.warning(f"[CatalogImport] Playlist {streamer_name} ({pid}) ignoree : {detail}")
            summary["playlists_failed"].append({"streamer": streamer_name, "playlist_id": pid, "error": detail})
            if e.code == 403 and "insufficient" in detail.lower():
                raise
        except Exception as e:
            logging.warning(f"[CatalogImport] Playlist {streamer_name} ({pid}) echouee : {e}")
            summary["playlists_failed"].append({"streamer": streamer_name, "playlist_id": pid, "error": str(e)})

    # 2. General playlist fallback for videos not already attributed
    if general_playlist_id:
        _emit("Lecture playlist générale...")
        try:
            vids, units = _fetch_playlist_video_ids(general_playlist_id, secrets_path, token_path)
            summary["quota_units"] += units
            summary["playlists_ok"] += 1
            for vid in vids:
                vid_meta.setdefault(vid, {"streamer": "", "playlist_id": general_playlist_id})
        except urllib.error.HTTPError as e:
            detail = f"HTTP {e.code}"
            try:
                body = e.read().decode("utf-8", errors="replace")[:200]
                if body:
                    detail = f"HTTP {e.code}: {body}"
            except Exception:
                pass
            logging.warning(f"[CatalogImport] Playlist generale ({general_playlist_id}) ignoree : {detail}")
            summary["playlists_failed"].append({"streamer": "_general_", "playlist_id": general_playlist_id, "error": detail})
            if e.code == 403 and "insufficient" in detail.lower():
                raise
        except Exception as e:
            logging.warning(f"[CatalogImport] Playlist generale ({general_playlist_id}) echouee : {e}")
            summary["playlists_failed"].append({"streamer": "_general_", "playlist_id": general_playlist_id, "error": str(e)})

    all_ids = list(vid_meta.keys())
    _emit(f"Récupération des détails ({len(all_ids)} vidéos)...")

    # 3. Fetch video metadata in batches of 50 (1 quota unit per batch)
    for idx in range(0, len(all_ids), 50):
        batch = all_ids[idx : idx + 50]
        url = (
            "https://www.googleapis.com/youtube/v3/videos"
            "?part=snippet,contentDetails,status&id="
            + urllib.parse.quote(",".join(batch), safe=",")
        )
        payload = _yt_api_get(url, secrets_path, token_path)
        summary["quota_units"] += 1

        seen_in_batch = set()
        for item in payload.get("items") or []:
            vid = (item.get("id") or "").strip()
            if not vid:
                continue
            seen_in_batch.add(vid)
            snippet = item.get("snippet") or {}
            content = item.get("contentDetails") or {}
            status = item.get("status") or {}

            privacy = (status.get("privacyStatus") or "").lower()
            yt_title = (snippet.get("title") or "").strip()
            if privacy == "private" or yt_title.lower() in ("private video", "deleted video"):
                summary["skipped_unavailable"] += 1
                continue

            description = snippet.get("description") or ""
            pub_iso = snippet.get("publishedAt") or ""
            clean_title, inferred_streamer, date_str = parse_youtube_title_metadata(
                yt_title,
                published_at_iso=pub_iso,
                description=description,
                known_streamers=known_streamers,
            )

            meta = vid_meta.get(vid, {})
            streamer = (meta.get("streamer") or inferred_streamer or "").strip()
            if not streamer:
                streamer = "Autre"

            if streamer.lower() in excluded_lower:
                summary["skipped_excluded"] += 1
                continue

            is_blocked, block_reason = evaluate_video_block_status(item, block_countries=block_countries)
            duration_sec = parse_iso8601_duration(content.get("duration") or "")
            thumb_url = pick_best_thumbnail(snippet.get("thumbnails"), vid)
            chat_gh_ref = extract_chat_gh_ref(description)
            categories = extract_categories_from_description(description)

            published_at = _parse_iso_timestamp(pub_iso)
            if published_at <= 0 and date_str:
                try:
                    published_at = datetime.strptime(date_str, "%d-%m-%Y").replace(tzinfo=timezone.utc).timestamp()
                except Exception:
                    published_at = 0.0

            db.upsert_vod_catalog({
                "yt_video_id": vid,
                "streamer": streamer,
                "title": clean_title,
                "raw_title": clean_title,
                "date_str": date_str,
                "published_at": published_at,
                "duration_seconds": duration_sec,
                "thumbnail_url": thumb_url,
                "playlist_id": meta.get("playlist_id", ""),
                "source": "youtube_import",
                "is_blocked": is_blocked,
                "block_reason": block_reason,
                "chat_gh_ref": chat_gh_ref,
                "categories": categories,
            })
            summary["imported"] += 1

        summary["skipped_unavailable"] += max(0, len(batch) - len(seen_in_batch))

    if summary["quota_units"] > 0:
        db.record_quota_usage(summary["quota_units"], "catalog_import")

    # 4. Merge DVR jobs & mirror_links.log so mirror URLs / recent uploads are always present
    db.sync_all_done_jobs_to_catalog(excluded_streamers=excluded_lower)
    sync_mirror_log_to_catalog(cfg["root_dir"], db)
    _emit("Synchronisation terminée.")
    return summary


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    cfg = load_config(DEFAULT_CONFIG_PATH)
    db = DVRDatabase(cfg["root_dir"])
    summary = import_youtube_catalog(cfg, db, progress_cb=lambda m: logging.info(f"[CatalogImport] {m}"))
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
