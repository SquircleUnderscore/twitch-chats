"""Static public catalog exporter and automatic GitHub publisher for Cloudflare Pages."""

import base64
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
import urllib.error
import urllib.request

from twitch_dvr.config import BASE_DIR, DEFAULT_CONFIG_PATH, load_config, load_dotenv
from twitch_dvr.db import DVRDatabase
from twitch_dvr.utils import USER_AGENT_GITHUB


def _public_streamer_maps(cfg):
    public_streamers = {}
    excluded_lower = set()
    for name, scfg in (cfg.get("streamers") or {}).items():
        include = bool(
            scfg.get("include_in_public_site", scfg.get("include_in_general_playlist", True))
        )
        if include:
            public_streamers[name] = scfg
        else:
            excluded_lower.add(name.lower())
    return public_streamers, excluded_lower


def _format_chat_url(chat_gh_ref, github_repo):
    import urllib.parse

    chat_ref = (chat_gh_ref or "").strip()
    repo = (github_repo or "").strip()
    if chat_ref and repo and "/" in chat_ref:
        tag, filename = chat_ref.split("/", 1)
        return (
            f"https://github.com/{repo}/releases/download/"
            f"{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(filename, safe='')}"
        )
    return ""


def build_public_catalog_payload(cfg, db):
    """Build a strictly public-safe JSON-serializable catalog payload."""
    public_streamers, excluded_lower = _public_streamer_maps(cfg)
    github_repo = (cfg.get("github_chat_repo") or "").strip()
    general_pid = (cfg.get("general_playlist_id") or "").strip()
    stats = db.get_catalog_stats(excluded_streamers=excluded_lower)
    by_lower = {k.lower(): v for k, v in stats["by_streamer"].items()}

    # Fetch all public rows (high limit; typical archive is hundreds-to-few-thousands of VODs)
    res = db.query_vod_catalog(
        excluded_streamers=excluded_lower,
        sort="newest",
        page=1,
        per_page=100,
    )
    rows = list(res["items"])
    total_pages = int(res.get("total_pages") or 1)
    for page_num in range(2, total_pages + 1):
        more = db.query_vod_catalog(
            excluded_streamers=excluded_lower,
            sort="newest",
            page=page_num,
            per_page=100,
        )
        rows.extend(more["items"])

    streamers_list = []
    for name, scfg in public_streamers.items():
        pid = (scfg.get("playlist_id") or "").strip()
        streamers_list.append({
            "name": name,
            "text_color": scfg.get("text_color", "#a1a1aa"),
            "playlist_url": f"https://youtube.com/playlist?list={pid}" if pid else "",
            "vod_count": int(by_lower.get(name.lower(), 0)),
        })

    vods_list = []
    for row in rows:
        vid = (row.get("yt_video_id") or "").strip()
        if not vid:
            continue
        is_blocked = bool(row.get("is_blocked"))
        chat_ref = (row.get("chat_gh_ref") or "").strip()
        vods_list.append({
            "yt_video_id": vid,
            "streamer": row.get("streamer", ""),
            "title": row.get("title", ""),
            "date_str": row.get("date_str", ""),
            "published_at": float(row.get("published_at") or 0.0),
            "duration_seconds": int(row.get("duration_seconds") or 0),
            "thumbnail_url": (
                row.get("thumbnail_url")
                or f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            ),
            "is_blocked": is_blocked,
            "block_reason": row.get("block_reason", "") if is_blocked else "",
            "transferit_url": (row.get("transferit_url") or "").strip(),
            "buzzheavier_url": (row.get("buzzheavier_url") or "").strip(),
            "gofile_url": (row.get("gofile_url") or "").strip(),
            "mirrored_at": row.get("mirrored_at"),
            "chat_gh_url": _format_chat_url(chat_ref, github_repo),
        })

    return {
        "generated_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "general_playlist_url": (
            f"https://youtube.com/playlist?list={general_pid}" if general_pid else ""
        ),
        "chat_repo_url": f"https://github.com/{github_repo}" if github_repo else "",
        "streamers": streamers_list,
        "vods": vods_list,
    }


def _canonical_content_hash(payload):
    """Hash catalog payload ignoring generated_at so unchanged data never triggers empty commits."""
    comparable = {k: v for k, v in payload.items() if k != "generated_at"}
    raw = json.dumps(comparable, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _atomic_write_json(path, payload):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp_path = f"{path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, path)


def export_catalog_local(cfg, db, paths=None):
    """Write catalog.json atomically to local public-web/public and (if present) dist."""
    payload = build_public_catalog_payload(cfg, db)
    if paths is None:
        public_web_dir = os.path.join(BASE_DIR, "public-web")
        target_paths = [os.path.join(public_web_dir, "public", "catalog.json")]
        dist_dir = os.path.join(public_web_dir, "dist")
        if os.path.isdir(dist_dir):
            target_paths.append(os.path.join(dist_dir, "catalog.json"))
    else:
        target_paths = list(paths)

    for path in target_paths:
        _atomic_write_json(path, payload)

    return {"status": "exported", "vod_count": len(payload["vods"]), "paths": target_paths}


def publish_catalog_to_github(cfg, db, token=None, payload=None):
    """Publish catalog.json to GitHub via Contents API if content hash changed."""
    if not cfg.get("publish_catalog_to_github", True):
        return {"status": "disabled"}

    repo = (cfg.get("github_chat_repo") or "").strip()
    catalog_path = (cfg.get("github_catalog_path") or "web/public/catalog.json").strip().lstrip("/")
    gh_token = (token if token is not None else os.environ.get("GITHUB_TOKEN", "")).strip()

    if not repo or not gh_token or not catalog_path:
        return {"status": "skipped", "reason": "missing_config_or_token"}

    if payload is None:
        payload = build_public_catalog_payload(cfg, db)

    new_hash = _canonical_content_hash(payload)
    api_url = f"https://api.github.com/repos/{repo}/contents/{catalog_path}"
    headers = {
        "Authorization": f"Bearer {gh_token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT_GITHUB,
    }

    existing_sha = None
    try:
        req_get = urllib.request.Request(api_url, headers=headers, method="GET")
        with urllib.request.urlopen(req_get, timeout=20) as resp:
            remote_meta = json.loads(resp.read().decode("utf-8"))
        existing_sha = remote_meta.get("sha")
        remote_b64 = (remote_meta.get("content") or "").replace("\n", "")
        if remote_b64:
            remote_obj = json.loads(base64.b64decode(remote_b64).decode("utf-8"))
            if _canonical_content_hash(remote_obj) == new_hash:
                return {"status": "unchanged", "vod_count": len(payload["vods"])}
    except urllib.error.HTTPError as e:
        if e.code != 404:
            detail = f"HTTP {e.code}"
            logging.warning(f"[CatalogExport] Impossible de lire {catalog_path} sur GitHub : {detail}")
            return {"status": "error", "error": detail}
    except Exception as e:
        logging.warning(f"[CatalogExport] Erreur lecture GitHub ({catalog_path}) : {e}")
        return {"status": "error", "error": str(e)}

    content_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    body = {
        "message": f"Update public VOD catalog ({len(payload['vods'])} VODs)",
        "content": base64.b64encode(content_bytes).decode("ascii"),
    }
    if existing_sha:
        body["sha"] = existing_sha

    put_headers = dict(headers)
    put_headers["Content-Type"] = "application/json"
    try:
        req_put = urllib.request.Request(
            api_url,
            data=json.dumps(body).encode("utf-8"),
            headers=put_headers,
            method="PUT",
        )
        with urllib.request.urlopen(req_put, timeout=30) as resp:
            _ = resp.read()
        logging.info(
            f"[CatalogExport] Catalogue publie sur GitHub ({catalog_path}, {len(payload['vods'])} VODs)."
        )
        return {"status": "published", "vod_count": len(payload["vods"])}
    except urllib.error.HTTPError as e:
        err_msg = f"HTTP {e.code}"
        logging.warning(f"[CatalogExport] Echec publication GitHub ({catalog_path}) : {err_msg}")
        return {"status": "error", "error": err_msg}
    except Exception as e:
        logging.warning(f"[CatalogExport] Echec publication GitHub ({catalog_path}) : {e}")
        return {"status": "error", "error": str(e)}


def export_and_publish_catalog(cfg, db, publish_github=True):
    """Write local catalog.json and optionally publish changes to GitHub."""
    if os.environ.get("PYTEST_CURRENT_TEST"):
        return {"vod_count": 0, "github": {"status": "skipped_test"}}
    payload = build_public_catalog_payload(cfg, db)
    public_web_dir = os.path.join(BASE_DIR, "public-web")
    target_paths = [os.path.join(public_web_dir, "public", "catalog.json")]
    dist_dir = os.path.join(public_web_dir, "dist")
    if os.path.isdir(dist_dir):
        target_paths.append(os.path.join(dist_dir, "catalog.json"))
    for path in target_paths:
        try:
            _atomic_write_json(path, payload)
        except Exception as e:
            logging.warning(f"[CatalogExport] Echec ecriture locale {path} : {e}")

    gh_res = {"status": "skipped"}
    if publish_github:
        try:
            gh_res = publish_catalog_to_github(cfg, db, payload=payload)
        except Exception as e:
            gh_res = {"status": "error", "error": str(e)}
    return {"vod_count": len(payload["vods"]), "github": gh_res}


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    load_dotenv()
    cfg = load_config(DEFAULT_CONFIG_PATH)
    db = DVRDatabase(cfg["root_dir"])
    res = export_catalog_local(cfg, db)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
