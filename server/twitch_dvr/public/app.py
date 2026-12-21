"""Separate public-facing FastAPI app serving the VOD catalog and manual Request form.

Strictly exposes NO admin endpoints, NO local paths, NO credentials, NO Google email,
and NO streamers excluded via include_in_public_site.
"""

import hashlib
import os
import time
from typing import Optional
import urllib.parse

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from twitch_dvr.catalog_export import build_public_catalog_payload
from twitch_dvr.config import (
    BASE_DIR,
    DEFAULT_CONFIG_PATH,
    DEFAULT_ENV_PATH,
    ConfigStore,
    load_dotenv,
)
from twitch_dvr.db import DVRDatabase
from twitch_dvr.notify import DiscordNotifier
from twitch_dvr.utils import sanitize_discord_text

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
DIST_DIR = os.path.join(BASE_DIR, "public-web", "dist")
ALLOWED_REASONS = {
    "blocked_no_mirror": "VOD bloquée sans miroir actif",
    "mirror_expired": "Lien Transfer.it / Gofile expiré",
    "missing_chat": "Archive chat manquante",
    "other": "Autre problème",
}
TRANSFERIT_RETENTION_DAYS = 90
BUZZHEAVIER_RETENTION_DAYS = 60
GOFILE_RETENTION_DAYS = 10
REQUEST_DEDUP_SECONDS = 21600  # 6 hours
REQUEST_IP_WINDOW_SECONDS = 3600  # 1 hour
REQUEST_IP_MAX_PER_WINDOW = 3


class VodRequestBody(BaseModel):
    yt_video_id: str
    reason: str = "blocked_no_mirror"
    message: Optional[str] = ""
    streamer: Optional[str] = None
    title: Optional[str] = None


def _public_streamer_maps(cfg):
    public_groups = {}
    excluded_lower = set()
    display_map = {}
    default_logins = set()
    for name, scfg in cfg.get("streamers", {}).items():
        vis = scfg.get("public_visibility")
        if vis not in ("default", "opt_in", "hidden"):
            inc = bool(
                scfg.get("include_in_public_site", scfg.get("include_in_general_playlist", True))
            )
            vis = "default" if inc else "hidden"
        if vis == "hidden":
            excluded_lower.add(name.lower())
            continue
        display_name = (scfg.get("public_display_name") or name).strip() or name
        display_map[name.lower()] = display_name
        default_vis = vis == "default"
        if default_vis:
            default_logins.add(name.lower())
        if display_name not in public_groups:
            public_groups[display_name] = {
                "name": display_name,
                "text_color": scfg.get("text_color", "#e4e7eb"),
                "playlist_id": (scfg.get("playlist_id") or "").strip(),
                "default_visible": default_vis,
                "logins": [name],
                "enabled": bool(scfg.get("enabled", True)),
            }
        else:
            grp = public_groups[display_name]
            grp["logins"].append(name)
            grp["default_visible"] = grp["default_visible"] or default_vis
            grp["enabled"] = grp["enabled"] or bool(scfg.get("enabled", True))
            if not grp["playlist_id"] and scfg.get("playlist_id"):
                grp["playlist_id"] = scfg.get("playlist_id", "").strip()
    return public_groups, excluded_lower, display_map, default_logins


def _format_chat_url(chat_gh_ref, github_repo):
    chat_ref = (chat_gh_ref or "").strip()
    repo = (github_repo or "").strip()
    if chat_ref and repo and "/" in chat_ref:
        tag, filename = chat_ref.split("/", 1)
        return (
            f"https://github.com/{repo}/releases/download/"
            f"{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(filename, safe='')}"
        )
    return ""


def _mirror_days_left(mirrored_at, retention_days, now_ts):
    if not mirrored_at:
        return None
    expires_at = float(mirrored_at) + float(retention_days) * 86400.0
    return round((expires_at - now_ts) / 86400.0, 1)


def _hash_client_ip(request: Request):
    peer_host = request.client.host if request.client and request.client.host else "unknown"
    raw_ip = peer_host
    if peer_host in ("127.0.0.1", "::1"):
        xff = request.headers.get("x-forwarded-for", "").strip()
        if xff:
            raw_ip = xff.split(",")[0].strip()
    salt = os.environ.get("PUBLIC_REQUEST_SALT", "twitch-dvr-public").strip()
    return hashlib.sha256(f"{salt}:{raw_ip}".encode("utf-8")).hexdigest()[:32]


def create_public_app(
    config_path=DEFAULT_CONFIG_PATH,
    env_path=DEFAULT_ENV_PATH,
    notifier=None,
):
    load_dotenv(env_path)
    config_store = ConfigStore(config_path)
    cfg = config_store.get()
    db = DVRDatabase(cfg["root_dir"])

    _, initial_excluded, _, _ = _public_streamer_maps(cfg)
    try:
        db.sync_all_done_jobs_to_catalog(excluded_streamers=initial_excluded)
    except Exception:
        pass

    if notifier is None:
        notifier = DiscordNotifier(
            webhook_url=os.environ.get("DISCORD_WEBHOOK_URL", ""),
            user_id=os.environ.get("DISCORD_USER_ID", ""),
        )

    app = FastAPI(title="VOD Archive", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response

    dist_index = os.path.join(DIST_DIR, "index.html")
    dist_assets = os.path.join(DIST_DIR, "assets")
    use_dist = os.path.isfile(dist_index)
    if use_dist and os.path.isdir(dist_assets):
        app.mount("/assets", StaticFiles(directory=dist_assets), name="assets")
    elif os.path.isdir(STATIC_DIR):
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    def _get_cfg():
        config_store.reload_if_changed()
        return config_store.get()

    @app.get("/", response_class=HTMLResponse)
    def index():
        target = dist_index if os.path.isfile(dist_index) else os.path.join(STATIC_DIR, "index.html")
        with open(target, "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read(), headers={"Cache-Control": "no-cache"})

    @app.get("/catalog.json")
    def catalog_json():
        c = _get_cfg()
        payload = build_public_catalog_payload(c, db)
        payload["open_request_ids"] = sorted(db.get_open_request_video_ids())
        return JSONResponse(content=payload, headers={"Cache-Control": "no-cache"})

    @app.get("/api/health")
    def health():
        return {"status": "ok", "time": time.time()}

    @app.get("/api/public/meta")
    def public_meta():
        c = _get_cfg()
        public_groups, excluded_lower, display_map, default_logins = _public_streamer_maps(c)
        stats_default = db.get_catalog_stats(
            excluded_streamers=excluded_lower,
            allowed_streamers=default_logins,
        )
        stats_all = db.get_catalog_stats(excluded_streamers=excluded_lower)
        live_map = db.get_all_live_statuses()
        github_repo = (c.get("github_chat_repo") or "").strip()
        general_pid = (c.get("general_playlist_id") or "").strip()

        counts_by_group = {}
        for raw_name, cnt in stats_all["by_streamer"].items():
            canon = display_map.get(raw_name.lower(), raw_name)
            counts_by_group[canon.lower()] = counts_by_group.get(canon.lower(), 0) + cnt

        streamers_list = []
        for display_name, grp in public_groups.items():
            is_live = False
            live_title = ""
            live_game = ""
            for login in grp["logins"]:
                st = live_map.get(login, {})
                if bool(st.get("is_live", False)) and bool((c.get("streamers") or {}).get(login, {}).get("enabled", True)):
                    is_live = True
                    live_title = st.get("title", "")
                    live_game = st.get("game_name", "")
                    break
            pid = grp["playlist_id"]
            streamers_list.append({
                "name": display_name,
                "text_color": grp["text_color"],
                "playlist_url": f"https://youtube.com/playlist?list={pid}" if pid else "",
                "vod_count": counts_by_group.get(display_name.lower(), 0),
                "default_visible": bool(grp["default_visible"]),
                "is_live": is_live,
                "live_title": live_title,
                "live_game": live_game,
            })

        return {
            "total_vods": stats_default["total_vods"],
            "blocked_vods": stats_default["blocked_vods"],
            "available_years": stats_all["years"],
            "available_categories": stats_all["categories"],
            "streamers": streamers_list,
            "chat_repo_url": f"https://github.com/{github_repo}" if github_repo else "",
            "general_playlist_url": (
                f"https://youtube.com/playlist?list={general_pid}" if general_pid else ""
            ),
        }

    @app.get("/api/public/vods")
    def public_vods(
        q: Optional[str] = Query(default=None, max_length=120),
        streamer: Optional[str] = Query(default=None, max_length=64),
        status: str = Query(default="all"),
        category: Optional[str] = Query(default=None, max_length=80),
        year: Optional[str] = Query(default=None, max_length=8),
        sort: str = Query(default="newest"),
        page: int = Query(default=1, ge=1, le=5000),
        per_page: int = Query(default=24, ge=1, le=60),
    ):
        c = _get_cfg()
        public_groups, excluded_lower, display_map, default_logins = _public_streamer_maps(c)
        github_repo = (c.get("github_chat_repo") or "").strip()
        color_by_lower = {k.lower(): grp["text_color"] for k, grp in public_groups.items()}

        allowed_scope = None
        if streamer and streamer.strip():
            s_clean = streamer.strip().lower()
            if s_clean in excluded_lower:
                return {"items": [], "total": 0, "page": page, "per_page": per_page, "total_pages": 1}
            matched_logins = [
                login.lower()
                for login, canon in display_map.items()
                if canon.lower() == s_clean or login == s_clean
            ]
            allowed_scope = set(matched_logins) if matched_logins else {s_clean}
        else:
            allowed_scope = default_logins

        status_filter = status if status in ("available", "blocked", "with_chat") else None
        sort_key = sort if sort in ("newest", "oldest", "longest") else "newest"

        res = db.query_vod_catalog(
            allowed_streamers=allowed_scope,
            excluded_streamers=excluded_lower,
            query=q,
            status_filter=status_filter,
            category=category,
            year=year,
            sort=sort_key,
            page=page,
            per_page=per_page,
        )
        open_req_ids = db.get_open_request_video_ids()
        now_ts = time.time()

        items = []
        for row in res["items"]:
            vid = row["yt_video_id"]
            is_mirror_only = vid.startswith("mirror_")
            canonical_streamer = display_map.get(row["streamer"].lower(), row["streamer"])
            ti_url = (row.get("transferit_url") or "").strip()
            bh_url = (row.get("buzzheavier_url") or "").strip()
            gf_url = (row.get("gofile_url") or "").strip()
            m_ts = row.get("mirrored_at")
            ti_days = _mirror_days_left(m_ts, TRANSFERIT_RETENTION_DAYS, now_ts) if ti_url else None
            bh_days = _mirror_days_left(m_ts, BUZZHEAVIER_RETENTION_DAYS, now_ts) if bh_url else None
            gf_days = _mirror_days_left(m_ts, GOFILE_RETENTION_DAYS, now_ts) if gf_url else None
            has_active_mirror = bool(
                (ti_url and (ti_days is None or ti_days > 0))
                or (bh_url and (bh_days is None or bh_days > 0))
                or (gf_url and (gf_days is None or gf_days > 0))
            )
            is_blocked = bool(row.get("is_blocked")) or is_mirror_only
            chat_ref = (row.get("chat_gh_ref") or "").strip()
            thumb_url = (row.get("thumbnail_url") or "").strip()
            if not thumb_url and not is_mirror_only:
                thumb_url = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg"
            items.append({
                "yt_video_id": vid,
                "yt_url": "" if is_mirror_only else f"https://youtu.be/{vid}",
                "streamer": canonical_streamer,
                "streamer_color": color_by_lower.get(canonical_streamer.lower(), "#9aa1a9"),
                "title": row["title"],
                "date_str": row.get("date_str", ""),
                "published_at": row.get("published_at", 0.0),
                "duration_seconds": int(row.get("duration_seconds") or 0),
                "thumbnail_url": thumb_url,
                "is_blocked": is_blocked,
                "is_mirror_only": is_mirror_only,
                "block_reason": row.get("block_reason", "") if is_blocked else "",
                "transferit_url": ti_url,
                "transferit_days_left": ti_days,
                "buzzheavier_url": bh_url,
                "buzzheavier_days_left": bh_days,
                "gofile_url": gf_url,
                "gofile_days_left": gf_days,
                "mirrored_at": m_ts,
                "mirrors_likely_expired": bool(is_blocked and not has_active_mirror),
                "chat_gh_ref": chat_ref,
                "chat_gh_url": _format_chat_url(chat_ref, github_repo),
                "categories": list(row.get("categories") or []),
                "has_open_request": vid in open_req_ids,
            })

        return {
            "items": items,
            "total": res["total"],
            "page": res["page"],
            "per_page": res["per_page"],
            "total_pages": res["total_pages"],
        }

    @app.post("/api/request")
    def submit_vod_request_alias(body: VodRequestBody, request: Request):
        return submit_vod_request(body, request)

    @app.post("/api/public/request")
    def submit_vod_request(body: VodRequestBody, request: Request):
        sfs = (request.headers.get("sec-fetch-site") or "").strip().lower()
        if sfs and sfs not in ("same-origin", "same-site", "none"):
            raise HTTPException(status_code=403, detail="Requête cross-origin bloquée.")
        origin = (request.headers.get("origin") or "").strip()
        if origin:
            origin_netloc = urllib.parse.urlparse(origin).netloc.lower()
            host = (request.headers.get("host") or "").strip().lower()
            if not origin_netloc or origin_netloc != host:
                raise HTTPException(status_code=403, detail="Requête cross-origin bloquée.")

        c = _get_cfg()
        _, excluded_lower, _, _ = _public_streamer_maps(c)

        vid = (body.yt_video_id or "").strip()
        vod = db.get_vod(vid)
        if not vod or vod.get("hidden") or (vod.get("streamer") or "").lower() in excluded_lower:
            raise HTTPException(status_code=404, detail="VOD introuvable.")

        reason_key = (body.reason or "blocked_no_mirror").strip()
        if reason_key not in ALLOWED_REASONS:
            reason_key = "other"
        reason_label = ALLOWED_REASONS[reason_key]
        clean_msg = sanitize_discord_text(body.message, max_len=300)

        if db.has_recent_open_request(vid, within_seconds=REQUEST_DEDUP_SECONDS):
            return {
                "status": "already_requested",
                "message": "Une demande est déjà en cours pour cette VOD.",
            }

        ip_hash = _hash_client_ip(request)
        if db.count_recent_requests_by_ip(ip_hash, within_seconds=REQUEST_IP_WINDOW_SECONDS) >= REQUEST_IP_MAX_PER_WINDOW:
            raise HTTPException(
                status_code=429,
                detail="Trop de demandes récentes. Merci de patienter avant de réessayer.",
            )

        db.create_vod_request(
            yt_video_id=vid,
            streamer=vod["streamer"],
            title=vod["title"],
            reason=reason_key,
            message=clean_msg,
            ip_hash=ip_hash,
        )

        lines = [
            f"Nouvelle demande sur la page publique pour « {vod['title']} »",
            f"**Motif** : {reason_label}",
            f"**YouTube** : https://youtu.be/{vid}",
        ]
        if clean_msg:
            lines.append(f"**Message** : {clean_msg}")

        notifier.notify_error(
            "public_vod_request",
            vod["streamer"],
            "\n".join(lines),
            cooldown_seconds=0,
            ping=True,
        )
        return {
            "status": "ok",
            "message": "Demande envoyée ! Merci pour le signalement.",
        }

    return app


def run_public_server(config_path=DEFAULT_CONFIG_PATH, env_path=DEFAULT_ENV_PATH):
    import uvicorn

    load_dotenv(env_path)
    cfg = ConfigStore(config_path).get()
    host = cfg.get("public_host", "0.0.0.0")
    port = int(cfg.get("public_port", 8091))
    app = create_public_app(config_path=config_path, env_path=env_path)
    uvicorn.run(app, host=host, port=port, log_level="info")
