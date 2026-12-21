"""FastAPI admin API and static frontend serving for Twitch DVR."""

from datetime import datetime
import io
import os
import re
import secrets
import threading
import time
from typing import Optional
import urllib.parse

from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel

from twitch_dvr.catalog_export import export_and_publish_catalog
from twitch_dvr.config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_ENV_PATH,
    ConfigStore,
    load_dotenv,
)
from twitch_dvr.db import ACTIVE_STATES, DVRDatabase
from twitch_dvr.mirrors import check_youtube_oauth_health
from twitch_dvr.notify import DiscordNotifier
from twitch_dvr.thumbnail import generate_preview_thumbnail
from twitch_dvr.utils import _safe_remove, get_disk_stats, sanitize_filename
from twitch_dvr.youtube_import import import_youtube_catalog

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
STREAMER_RE = re.compile(r"^[A-Za-z0-9_-]{2,32}$")
COLOR_RE = re.compile(r"^(#[0-9A-Fa-f]{3,6}|[a-zA-Z]{3,20})$")
DURATION_RE = re.compile(r"^\d+[hms]$")
ALLOWED_PLATFORMS = ("twitch", "kick")
ALLOWED_PRIORITIES = ("normal", "low")
ALLOWED_MIRROR_MODES = ("on_copyright", "always", "never")
ALLOWED_PUBLIC_VISIBILITIES = ("default", "opt_in", "hidden")
TWITCH_VOD_URL_RE = re.compile(r"^https://(?:(?:www|m)\.)?twitch\.tv/videos/\d+(?:[/?#].*)?$", re.I)
KICK_VOD_URL_RE = re.compile(r"^https://(?:www\.)?kick\.com/[A-Za-z0-9_-]+/videos/[A-Za-z0-9-]+(?:[/?#].*)?$", re.I)
TRANSFERIT_URL_RE = re.compile(r"^https://transfer\.it/t/[A-Za-z0-9_-]{6,32}/?$", re.I)
BUZZHEAVIER_URL_RE = re.compile(r"^https://(?:[a-z0-9-]+\.)?buzzheavier\.com/\S+$", re.I)
GOFILE_URL_RE = re.compile(r"^https://(?:[a-z0-9-]+\.)?gofile\.io/\S+$", re.I)
MAX_BG_UPLOAD_BYTES = 15 * 1024 * 1024

_security = HTTPBasic(auto_error=False)


class SettingsUpdate(BaseModel):
    concat_grace_seconds: Optional[int] = None
    max_concat_total_seconds: Optional[int] = None
    poll_interval_seconds: Optional[int] = None
    chapter_poll_seconds: Optional[int] = None
    max_hls_duration: Optional[str] = None
    enable_vtt_captions: Optional[bool] = None
    enable_copyright_mirror: Optional[bool] = None
    copyright_check_delay_seconds: Optional[int] = None
    copyright_check_max_attempts: Optional[int] = None
    copyright_block_countries: Optional[list[str]] = None
    min_free_disk_gb: Optional[float] = None
    critical_free_disk_gb: Optional[float] = None
    low_priority_window_start_hour: Optional[int] = None
    low_priority_safety_margin_units: Optional[int] = None
    low_priority_reserve_units: Optional[int] = None


class JobOverrides(BaseModel):
    upload_priority: Optional[str] = None
    upload_to_youtube: Optional[bool] = None
    enable_vtt_captions: Optional[bool] = None
    mirror_mode: Optional[str] = None
    mirror_transferit: Optional[bool] = None
    mirror_gofile: Optional[bool] = None


class StreamerCreate(BaseModel):
    name: str
    platform: str = "twitch"
    playlist_id: str = ""
    text_color: str = "white"
    bg_darken: float = 0.5
    enabled: bool = True
    upload_priority: str = "normal"
    upload_to_youtube: bool = True
    enable_vtt_captions: Optional[bool] = None
    mirror_mode: str = "on_copyright"
    mirror_transferit: bool = True
    mirror_gofile: bool = True
    include_in_general_playlist: bool = True
    include_in_description: bool = True
    include_in_public_site: bool = True
    public_visibility: Optional[str] = None
    public_display_name: str = ""
    create_white_bg: bool = False


class StreamerUpdate(BaseModel):
    platform: Optional[str] = None
    playlist_id: Optional[str] = None
    text_color: Optional[str] = None
    bg_darken: Optional[float] = None
    enabled: Optional[bool] = None
    upload_priority: Optional[str] = None
    upload_to_youtube: Optional[bool] = None
    enable_vtt_captions: Optional[bool] = None
    clear_vtt_override: Optional[bool] = None
    mirror_mode: Optional[str] = None
    mirror_transferit: Optional[bool] = None
    mirror_gofile: Optional[bool] = None
    include_in_general_playlist: Optional[bool] = None
    include_in_description: Optional[bool] = None
    include_in_public_site: Optional[bool] = None
    public_visibility: Optional[str] = None
    public_display_name: Optional[str] = None


class CatalogMirrorsUpdate(BaseModel):
    transferit_url: Optional[str] = None
    buzzheavier_url: Optional[str] = None
    gofile_url: Optional[str] = None


class PreviewRequest(BaseModel):
    title: str = "APERCU MINIATURE STREAM EN DIRECT"
    text_color: Optional[str] = None
    bg_darken: Optional[float] = None


class LocalRattrapageRequest(BaseModel):
    streamer: str
    file_path: str
    title: Optional[str] = None
    date_str: Optional[str] = None
    overrides: Optional[JobOverrides] = None


class TwitchVodRequest(BaseModel):
    streamer: str
    vod_url: str
    title: Optional[str] = None
    date_str: Optional[str] = None
    overrides: Optional[JobOverrides] = None


def _clean_job_overrides(ov: Optional[JobOverrides]) -> dict:
    if ov is None:
        return {}
    out = {}
    if ov.upload_priority is not None and ov.upload_priority.strip().lower() in ALLOWED_PRIORITIES:
        out["upload_priority"] = ov.upload_priority.strip().lower()
    if ov.upload_to_youtube is not None:
        out["upload_to_youtube"] = bool(ov.upload_to_youtube)
    if ov.enable_vtt_captions is not None:
        out["enable_vtt_captions"] = bool(ov.enable_vtt_captions)
    if ov.mirror_mode is not None and ov.mirror_mode.strip().lower() in ALLOWED_MIRROR_MODES:
        out["mirror_mode"] = ov.mirror_mode.strip().lower()
    if ov.mirror_transferit is not None:
        out["mirror_transferit"] = bool(ov.mirror_transferit)
    if ov.mirror_gofile is not None:
        out["mirror_gofile"] = bool(ov.mirror_gofile)
    return out


def _tail_file(path, max_lines=200, level_filter=None):
    if not path or not os.path.exists(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
    except OSError:
        return []
    if level_filter and level_filter.upper() in ("INFO", "WARNING", "ERROR"):
        token = f"[{level_filter.upper()}]"
        lines = [ln for ln in lines if token in ln]
    return [ln.rstrip("\r\n") for ln in lines[-max_lines:]]


def create_app(config_path=DEFAULT_CONFIG_PATH, env_path=DEFAULT_ENV_PATH):
    load_dotenv(env_path)
    config_store = ConfigStore(config_path)
    cfg = config_store.get()
    db = DVRDatabase(cfg["root_dir"])
    db.migrate_legacy_queue()
    _is_prod_cfg = os.path.abspath(config_path) == os.path.abspath(DEFAULT_CONFIG_PATH)

    def _trigger_catalog_publish():
        if not _is_prod_cfg:
            return
        threading.Thread(
            target=export_and_publish_catalog,
            args=(_get_cfg(), db),
            kwargs={"publish_github": True},
            daemon=True,
        ).start()

    app = FastAPI(title="Twitch DVR Admin", docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    @app.middleware("http")
    async def security_and_csrf_middleware(request: Request, call_next):
        if request.method in ("POST", "PUT", "DELETE", "PATCH"):
            sfs = (request.headers.get("sec-fetch-site") or "").strip().lower()
            if sfs and sfs not in ("same-origin", "same-site", "none"):
                return JSONResponse(
                    status_code=403,
                    content={"detail": "Requête cross-origin bloquée"},
                )
            origin = (request.headers.get("origin") or "").strip()
            if origin:
                origin_netloc = urllib.parse.urlparse(origin).netloc.lower()
                host = (request.headers.get("host") or "").strip().lower()
                if not origin_netloc or origin_netloc != host:
                    return JSONResponse(
                        status_code=403,
                        content={"detail": "Requête cross-origin bloquée"},
                    )
        response = await call_next(request)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        return response

    def require_auth(credentials: Optional[HTTPBasicCredentials] = Depends(_security)):
        password = os.environ.get("WEB_ADMIN_PASSWORD", "").strip()
        if not password:
            return True
        if credentials is None or not secrets.compare_digest(credentials.password or "", password):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentification requise",
                headers={"WWW-Authenticate": 'Basic realm="Twitch DVR Admin"'},
            )
        return True

    def _get_cfg():
        config_store.reload_if_changed()
        return config_store.get()

    _oauth_cache = {"checked_at": 0.0, "result": None}

    def _get_yt_oauth_status(force=False):
        now_m = time.monotonic()
        if not force and _oauth_cache["result"] is not None and (now_m - _oauth_cache["checked_at"]) < 300.0:
            return _oauth_cache["result"]
        c = _get_cfg()
        res = check_youtube_oauth_health(c.get("yt_secrets_path", ""), c.get("yt_token_path", ""))
        res["checked_at"] = time.time()
        _oauth_cache["checked_at"] = now_m
        _oauth_cache["result"] = res
        return res

    @app.get("/", response_class=HTMLResponse)
    def index(_auth: bool = Depends(require_auth)):
        with open(os.path.join(STATIC_DIR, "index.html"), "r", encoding="utf-8") as f:
            return HTMLResponse(content=f.read())

    @app.get("/api/health")
    def health():
        return {"status": "ok", "time": time.time()}

    @app.get("/api/overview")
    def overview(_auth: bool = Depends(require_auth)):
        c = _get_cfg()
        hb = db.get_heartbeat("dvr")
        live_map = db.get_all_live_statuses()
        streamers_rows = []
        live_count = 0
        recording_count = 0

        for name, scfg in c.get("streamers", {}).items():
            st = live_map.get(name, {})
            is_live = bool(st.get("is_live", False))
            phase = st.get("phase", "idle")
            if is_live:
                live_count += 1
            if phase == "recording":
                recording_count += 1
            streamers_rows.append({
                "name": name,
                "platform": str(scfg.get("platform") or "twitch").strip().lower(),
                "enabled": bool(scfg.get("enabled", True)),
                "text_color": scfg.get("text_color", "white"),
                "playlist_id": scfg.get("playlist_id", ""),
                "is_live": is_live,
                "title": st.get("title", ""),
                "game_name": st.get("game_name", ""),
                "phase": phase,
                "segment_index": st.get("segment_index", 0),
                "recording_bytes": st.get("recording_bytes", 0),
                "recording_seconds": st.get("recording_seconds", 0.0),
                "ad_breaks": st.get("ad_breaks", 0),
                "ad_paused_seconds": st.get("ad_paused_seconds", 0.0),
                "grace_until": st.get("grace_until", 0.0),
                "updated_at": st.get("updated_at", 0.0),
            })

        return {
            "now": time.time(),
            "dvr": hb,
            "disk": get_disk_stats(c["root_dir"]),
            "disk_thresholds": {
                "min_free_gb": c.get("min_free_disk_gb", 20),
                "critical_free_gb": c.get("critical_free_disk_gb", 5),
            },
            "quota": db.get_today_quota_summary(),
            "youtube_oauth": _get_yt_oauth_status(force=False),
            "counts": db.get_job_counts(),
            "live_count": live_count,
            "recording_count": recording_count,
            "streamers": streamers_rows,
        }

    # --- Jobs & History ---

    @app.get("/api/jobs")
    def list_jobs(
        state: Optional[str] = Query(default=None),
        streamer: Optional[str] = Query(default=None),
        q: Optional[str] = Query(default=None),
        limit: int = Query(default=150, ge=1, le=500),
        _auth: bool = Depends(require_auth),
    ):
        c = _get_cfg()
        github_repo = c.get("github_chat_repo", "").strip()
        jobs = db.list_all_jobs(state=state, streamer=streamer, query=q, limit=limit)
        for j in jobs:
            opt_path = j.get("opt_file", "")
            j["has_local_mp4"] = bool(opt_path and os.path.exists(opt_path))
            chat_ref = (j.get("chat_gh_ref") or "").strip()
            if chat_ref and github_repo and "/" in chat_ref:
                tag, filename = chat_ref.split("/", 1)
                j["chat_gh_url"] = (
                    f"https://github.com/{github_repo}/releases/download/"
                    f"{urllib.parse.quote(tag, safe='')}/{urllib.parse.quote(filename, safe='')}"
                )
            if (j.get("transferit_url") or j.get("buzzheavier_url") or j.get("gofile_url")) and not j.get("mirrored_at"):
                j["mirrored_at"] = j.get("finished_at") or j.get("updated_at") or j.get("created_at")
        return {"jobs": jobs, "counts": db.get_job_counts()}

    @app.post("/api/jobs/{job_id}/retry")
    def retry_job(job_id: str, _auth: bool = Depends(require_auth)):
        job = db.retry_now(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job introuvable")
        return {"status": "ok", "job": job}

    @app.post("/api/jobs/{job_id}/force-upload")
    def force_upload_job(job_id: str, _auth: bool = Depends(require_auth)):
        res = db.force_upload_now(job_id)
        if res is None:
            raise HTTPException(status_code=404, detail="Job introuvable")
        if res is False:
            raise HTTPException(status_code=400, detail="Ce job n'est pas en attente d'upload.")
        return {"status": "ok", "job": res}

    @app.post("/api/jobs/{job_id}/mirror")
    def force_mirror(job_id: str, _auth: bool = Depends(require_auth)):
        res = db.force_mirror_now(job_id)
        if res is None:
            raise HTTPException(status_code=404, detail="Job introuvable")
        if res is False:
            raise HTTPException(status_code=400, detail="Le fichier .mp4 local n'existe plus pour ce job.")
        return {"status": "ok", "job": res}

    @app.delete("/api/jobs/{job_id}")
    def delete_job(
        job_id: str,
        delete_files: bool = Query(default=False),
        _auth: bool = Depends(require_auth),
    ):
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job introuvable")
        if delete_files:
            for key in ("raw_file", "opt_file", "chat_file", "chat_gz_file", "thumb_file"):
                _safe_remove(job.get(key, ""))
            for seg in job.get("segments") or []:
                for key in ("raw_file", "chat_file", "chat_gz_file"):
                    _safe_remove(seg.get(key, ""))
        db.remove(job_id)
        return {"status": "deleted", "job_id": job_id}

    # --- Streamers & Thumbnails ---

    @app.get("/api/streamers")
    def list_streamers(_auth: bool = Depends(require_auth)):
        c = _get_cfg()
        items = []
        for name, scfg in c.get("streamers", {}).items():
            bg_file = os.path.basename(scfg.get("base_image", "")) if scfg.get("base_image") else ""
            bg_path = scfg.get("base_image_path", "")
            items.append({
                "name": name,
                "platform": str(scfg.get("platform") or "twitch").strip().lower(),
                "playlist_id": scfg.get("playlist_id", ""),
                "text_color": scfg.get("text_color", "white"),
                "bg_darken": scfg.get("bg_darken", 0.5),
                "enabled": bool(scfg.get("enabled", True)),
                "upload_priority": scfg.get("upload_priority", "normal"),
                "upload_to_youtube": bool(scfg.get("upload_to_youtube", True)),
                "enable_vtt_captions": scfg.get("enable_vtt_captions"),
                "mirror_mode": scfg.get("mirror_mode", "on_copyright"),
                "mirror_transferit": bool(scfg.get("mirror_transferit", True)),
                "mirror_gofile": bool(scfg.get("mirror_gofile", True)),
                "include_in_general_playlist": bool(scfg.get("include_in_general_playlist", True)),
                "include_in_description": bool(scfg.get("include_in_description", True)),
                "include_in_public_site": bool(scfg.get("include_in_public_site", True)),
                "public_visibility": scfg.get("public_visibility", "default"),
                "public_display_name": scfg.get("public_display_name", ""),
                "base_image": bg_file,
                "has_background": bool(bg_path and os.path.exists(bg_path)),
                "background_url": f"/api/backgrounds/{bg_file}" if bg_file else None,
            })
        return {"streamers": items}

    @app.get("/api/backgrounds/{filename}")
    def get_background(filename: str, _auth: bool = Depends(require_auth)):
        safe_name = os.path.basename(filename)
        if safe_name != filename or ".." in filename or "/" in filename:
            raise HTTPException(status_code=400, detail="Nom de fichier invalide")
        c = _get_cfg()
        full = os.path.join(c["backgrounds_dir"], safe_name)
        if not os.path.exists(full):
            raise HTTPException(status_code=404, detail="Image introuvable")
        return FileResponse(full, headers={"Cache-Control": "no-cache"})

    @app.post("/api/streamers")
    def create_streamer(body: StreamerCreate, _auth: bool = Depends(require_auth)):
        name = body.name.strip()
        if not STREAMER_RE.match(name):
            raise HTTPException(status_code=400, detail="Login invalide (lettres, chiffres, _ ou - uniquement)")
        platform = (body.platform or "twitch").strip().lower()
        if platform not in ALLOWED_PLATFORMS:
            raise HTTPException(status_code=400, detail="Plateforme invalide (twitch ou kick)")
        prio = (body.upload_priority or "normal").strip().lower()
        if prio not in ALLOWED_PRIORITIES:
            raise HTTPException(status_code=400, detail="Priorité invalide (normal ou low)")
        mmode = (body.mirror_mode or "on_copyright").strip().lower()
        if mmode not in ALLOWED_MIRROR_MODES:
            raise HTTPException(status_code=400, detail="Mode miroir invalide")
        vis = (body.public_visibility or ("default" if body.include_in_public_site else "hidden")).strip().lower()
        if vis not in ALLOWED_PUBLIC_VISIBILITIES:
            raise HTTPException(status_code=400, detail="Visibilité publique invalide")
        if not COLOR_RE.match(body.text_color.strip()):
            raise HTTPException(status_code=400, detail="Couleur invalide (ex. #0ACEFF ou yellow)")

        c = _get_cfg()
        if name in c.get("streamers", {}):
            raise HTTPException(status_code=409, detail="Ce streamer existe deja")

        bg_filename = f"{name.lower()}.jpg"
        bg_path = os.path.join(c["backgrounds_dir"], bg_filename)
        if body.create_white_bg or not os.path.exists(bg_path):
            os.makedirs(c["backgrounds_dir"], exist_ok=True)
            color = (255, 255, 255) if body.create_white_bg else (28, 32, 44)
            Image.new("RGB", (1280, 720), color).save(bg_path, format="JPEG", quality=92)

        def _mutate(cfg_dict):
            cfg_dict.setdefault("streamers", {})[name] = {
                "platform": platform,
                "playlist_id": body.playlist_id.strip(),
                "base_image": bg_filename,
                "text_color": body.text_color.strip(),
                "bg_darken": float(body.bg_darken),
                "enabled": bool(body.enabled),
                "upload_priority": prio,
                "upload_to_youtube": bool(body.upload_to_youtube),
                "enable_vtt_captions": body.enable_vtt_captions,
                "mirror_mode": mmode,
                "mirror_transferit": bool(body.mirror_transferit),
                "mirror_gofile": bool(body.mirror_gofile),
                "include_in_general_playlist": bool(body.include_in_general_playlist),
                "include_in_description": bool(body.include_in_description),
                "include_in_public_site": vis != "hidden",
                "public_visibility": vis,
                "public_display_name": (body.public_display_name or "").strip(),
            }

        config_store.update(_mutate)
        return {"status": "created", "name": name}

    @app.put("/api/streamers/{name}")
    def update_streamer(name: str, body: StreamerUpdate, _auth: bool = Depends(require_auth)):
        c = _get_cfg()
        if name not in c.get("streamers", {}):
            raise HTTPException(status_code=404, detail="Streamer introuvable")
        if body.platform is not None:
            plat_val = body.platform.strip().lower()
            if plat_val not in ALLOWED_PLATFORMS:
                raise HTTPException(status_code=400, detail="Plateforme invalide (twitch ou kick)")
        if body.upload_priority is not None and body.upload_priority.strip().lower() not in ALLOWED_PRIORITIES:
            raise HTTPException(status_code=400, detail="Priorité invalide")
        if body.mirror_mode is not None and body.mirror_mode.strip().lower() not in ALLOWED_MIRROR_MODES:
            raise HTTPException(status_code=400, detail="Mode miroir invalide")
        if body.public_visibility is not None and body.public_visibility.strip().lower() not in ALLOWED_PUBLIC_VISIBILITIES:
            raise HTTPException(status_code=400, detail="Visibilité publique invalide")
        if body.text_color is not None and not COLOR_RE.match(body.text_color.strip()):
            raise HTTPException(status_code=400, detail="Couleur invalide")

        became_hidden = False
        vis_changed = False

        def _mutate(cfg_dict):
            nonlocal became_hidden, vis_changed
            sc = cfg_dict["streamers"][name]
            if body.platform is not None:
                sc["platform"] = body.platform.strip().lower()
            if body.playlist_id is not None:
                sc["playlist_id"] = body.playlist_id.strip()
            if body.text_color is not None:
                sc["text_color"] = body.text_color.strip()
            if body.bg_darken is not None:
                sc["bg_darken"] = max(0.0, min(1.0, float(body.bg_darken)))
            if body.enabled is not None:
                sc["enabled"] = bool(body.enabled)
            if body.upload_priority is not None:
                sc["upload_priority"] = body.upload_priority.strip().lower()
            if body.upload_to_youtube is not None:
                sc["upload_to_youtube"] = bool(body.upload_to_youtube)
            if body.clear_vtt_override:
                sc["enable_vtt_captions"] = None
            elif body.enable_vtt_captions is not None:
                sc["enable_vtt_captions"] = bool(body.enable_vtt_captions)
            if body.mirror_mode is not None:
                sc["mirror_mode"] = body.mirror_mode.strip().lower()
            if body.mirror_transferit is not None:
                sc["mirror_transferit"] = bool(body.mirror_transferit)
            if body.mirror_gofile is not None:
                sc["mirror_gofile"] = bool(body.mirror_gofile)
            if body.include_in_general_playlist is not None:
                sc["include_in_general_playlist"] = bool(body.include_in_general_playlist)
            if body.include_in_description is not None:
                sc["include_in_description"] = bool(body.include_in_description)
            if body.public_visibility is not None:
                new_vis = body.public_visibility.strip().lower()
                sc["public_visibility"] = new_vis
                sc["include_in_public_site"] = new_vis != "hidden"
                became_hidden = new_vis == "hidden"
                vis_changed = True
            elif body.include_in_public_site is not None:
                sc["include_in_public_site"] = bool(body.include_in_public_site)
                sc["public_visibility"] = "default" if body.include_in_public_site else "hidden"
                became_hidden = not body.include_in_public_site
                vis_changed = True
            if body.public_display_name is not None:
                sc["public_display_name"] = body.public_display_name.strip()
                vis_changed = True

        config_store.update(_mutate)
        if became_hidden:
            db.delete_vods_by_streamers([name])
        if vis_changed:
            _trigger_catalog_publish()
        return {"status": "updated", "name": name}

    @app.post("/api/streamers/{name}/background")
    async def upload_background(name: str, file: UploadFile = File(...), _auth: bool = Depends(require_auth)):
        c = _get_cfg()
        if name not in c.get("streamers", {}):
            raise HTTPException(status_code=404, detail="Streamer introuvable")

        chunks = []
        total_read = 0
        while True:
            chunk = await file.read(65536)
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > MAX_BG_UPLOAD_BYTES:
                raise HTTPException(status_code=400, detail="Image vide ou trop lourde (max 15 Mo)")
            chunks.append(chunk)
        raw = b"".join(chunks)
        if not raw:
            raise HTTPException(status_code=400, detail="Image vide ou trop lourde (max 15 Mo)")

        try:
            with Image.open(io.BytesIO(raw)) as im:
                rgb = im.convert("RGB")
                os.makedirs(c["backgrounds_dir"], exist_ok=True)
                bg_filename = f"{name.lower()}.jpg"
                dest = os.path.join(c["backgrounds_dir"], bg_filename)
                rgb.save(dest, format="JPEG", quality=92, optimize=True)
        except Exception:
            raise HTTPException(status_code=400, detail="Image invalide")

        def _mutate(cfg_dict):
            cfg_dict["streamers"][name]["base_image"] = bg_filename

        config_store.update(_mutate)
        return {"status": "uploaded", "base_image": bg_filename}

    @app.delete("/api/streamers/{name}")
    def delete_streamer(name: str, _auth: bool = Depends(require_auth)):
        c = _get_cfg()
        if name not in c.get("streamers", {}):
            raise HTTPException(status_code=404, detail="Streamer introuvable")

        def _mutate(cfg_dict):
            cfg_dict["streamers"].pop(name, None)

        config_store.update(_mutate)
        db.remove_live_status(name)
        return {"status": "deleted", "name": name}

    @app.post("/api/streamers/{name}/preview-thumbnail")
    def preview_thumbnail(name: str, body: PreviewRequest, _auth: bool = Depends(require_auth)):
        c = _get_cfg()
        scfg = c.get("streamers", {}).get(name)
        if not scfg:
            raise HTTPException(status_code=404, detail="Streamer introuvable")
        color = (body.text_color or scfg.get("text_color") or "white").strip()
        darken = body.bg_darken if body.bg_darken is not None else scfg.get("bg_darken", 0.5)
        jpg_bytes = generate_preview_thumbnail(
            title=body.title,
            streamer=name,
            base_bg=scfg.get("base_image_path", ""),
            text_color=color,
            bg_darken=darken,
        )
        return Response(content=jpg_bytes, media_type="image/jpeg")

    # --- Rattrapage ---

    @app.get("/api/rattrapage/orphans")
    def list_orphan_files(_auth: bool = Depends(require_auth)):
        c = _get_cfg()
        root_dir = c["root_dir"]
        active_jobs = db.list_all_jobs(state="active", limit=500)
        failed_jobs = db.list_all_jobs(state="failed", limit=500)
        tracked = set()
        download_prefixes = set()
        for j in active_jobs + failed_jobs:
            for k in ("raw_file", "opt_file"):
                p = j.get(k)
                if p:
                    tracked.add(os.path.abspath(p))
            for seg in j.get("segments") or []:
                p = seg.get("raw_file")
                if p:
                    tracked.add(os.path.abspath(p))
            if j.get("state") == "pending_download" and j.get("opt_file"):
                download_prefixes.add(os.path.splitext(os.path.abspath(j["opt_file"]))[0])

        now_ts = time.time()
        live_map = db.get_all_live_statuses()
        active_recording_streamers = set()
        for st_name, st in live_map.items():
            for p in st.get("active_files") or []:
                if p:
                    tracked.add(os.path.abspath(p))
            if (
                st.get("phase") in ("recording", "grace_wait")
                and (now_ts - float(st.get("updated_at") or 0.0)) < 1800
            ):
                active_recording_streamers.add(st_name)

        orphans = []
        for streamer in c.get("streamers", {}).keys():
            sdir = os.path.join(root_dir, streamer)
            if not os.path.isdir(sdir):
                continue
            for entry in sorted(os.listdir(sdir)):
                if not (entry.endswith(".mp4") or entry.endswith(".ts")):
                    continue
                full = os.path.abspath(os.path.join(sdir, entry))
                if full in tracked:
                    continue
                if any(full.startswith(pref) for pref in download_prefixes):
                    continue
                if entry.endswith(".ts") and streamer in active_recording_streamers:
                    continue
                try:
                    st = os.stat(full)
                except OSError:
                    continue
                stem = os.path.splitext(entry)[0]
                vtt_candidate = os.path.join(sdir, f"{stem}_chat.vtt")
                orphans.append({
                    "streamer": streamer,
                    "filename": entry,
                    "file_path": full,
                    "size_bytes": st.st_size,
                    "modified_at": st.st_mtime,
                    "has_vtt": os.path.exists(vtt_candidate),
                })

        orphans.sort(key=lambda x: x["modified_at"], reverse=True)
        return {"orphans": orphans}

    @app.post("/api/rattrapage/enqueue-local")
    def enqueue_local_rattrapage(body: LocalRattrapageRequest, _auth: bool = Depends(require_auth)):
        c = _get_cfg()
        if body.streamer not in c.get("streamers", {}):
            raise HTTPException(status_code=400, detail="Streamer inconnu dans config.json")
        root_abs = os.path.realpath(c["root_dir"])
        target_abs = os.path.realpath(body.file_path)
        if not target_abs.startswith(root_abs + os.sep):
            raise HTTPException(status_code=400, detail="Chemin hors du dossier replay interdit")
        if not os.path.exists(target_abs):
            raise HTTPException(status_code=404, detail="Fichier introuvable")
        if not (target_abs.endswith(".mp4") or target_abs.endswith(".ts")):
            raise HTTPException(status_code=400, detail="Seuls les fichiers .mp4 et .ts sont pris en charge")

        stem, ext = os.path.splitext(target_abs)
        title = (body.title or os.path.basename(stem)).strip()
        date_str = (body.date_str or datetime.now().strftime("%d-%m-%Y")).strip()
        vtt_path = f"{stem}_chat.vtt" if os.path.exists(f"{stem}_chat.vtt") else ""

        if ext == ".ts":
            job = {
                "streamer": body.streamer,
                "raw_title": title,
                "date_str": date_str,
                "raw_file": target_abs,
                "opt_file": f"{stem}.mp4",
                "chat_file": vtt_path,
                "chat_gz_file": "",
                "thumb_file": f"{stem}.jpg",
                "chapters_list": [],
                "segments": [],
                "state": "pending_remux",
            }
        else:
            job = {
                "streamer": body.streamer,
                "raw_title": title,
                "date_str": date_str,
                "raw_file": "",
                "opt_file": target_abs,
                "chat_file": vtt_path,
                "chat_gz_file": "",
                "thumb_file": f"{stem}.jpg",
                "chapters_list": [],
                "segments": [],
                "state": "pending_upload",
            }

        cleaned_ov = _clean_job_overrides(body.overrides)
        if cleaned_ov:
            job["overrides"] = cleaned_ov
        job_id = db.enqueue(job)
        return {"status": "enqueued", "job_id": job_id, "job": db.get_job(job_id)}

    @app.post("/api/rattrapage/twitch-vod")
    def enqueue_twitch_vod(body: TwitchVodRequest, _auth: bool = Depends(require_auth)):
        c = _get_cfg()
        if body.streamer not in c.get("streamers", {}):
            raise HTTPException(status_code=400, detail="Streamer inconnu dans config.json")
        vod_url = body.vod_url.strip()
        if not (TWITCH_VOD_URL_RE.match(vod_url) or KICK_VOD_URL_RE.match(vod_url)):
            raise HTTPException(
                status_code=400,
                detail="URL VOD invalide (attendu : Twitch /videos/... ou Kick /videos/...)",
            )

        date_str = (body.date_str or datetime.now().strftime("%d-%m-%Y")).strip()
        job = {
            "streamer": body.streamer,
            "raw_title": (body.title or "VOD Rattrapage").strip(),
            "date_str": date_str,
            "source_vod_url": vod_url,
            "raw_file": "",
            "opt_file": "",
            "chat_file": "",
            "chat_gz_file": "",
            "thumb_file": "",
            "chapters_list": [],
            "segments": [],
            "state": "pending_download",
        }
        cleaned_ov = _clean_job_overrides(body.overrides)
        if cleaned_ov:
            job["overrides"] = cleaned_ov
        job_id = db.enqueue(job)
        return {"status": "enqueued", "job_id": job_id, "job": db.get_job(job_id)}

    # --- Health, Settings & Discord Test ---

    @app.post("/api/health/youtube")
    def recheck_youtube_health(_auth: bool = Depends(require_auth)):
        return _get_yt_oauth_status(force=True)

    @app.get("/api/settings")
    def get_settings(_auth: bool = Depends(require_auth)):
        c = _get_cfg()
        return {
            "concat_grace_seconds": int(c.get("concat_grace_seconds", 600)),
            "max_concat_total_seconds": int(c.get("max_concat_total_seconds", 37800)),
            "poll_interval_seconds": int(c.get("poll_interval_seconds", 25)),
            "chapter_poll_seconds": int(c.get("chapter_poll_seconds", 120)),
            "max_hls_duration": str(c.get("max_hls_duration", "11h")),
            "enable_vtt_captions": bool(c.get("enable_vtt_captions", True)),
            "enable_copyright_mirror": bool(c.get("enable_copyright_mirror", True)),
            "copyright_check_delay_seconds": int(c.get("copyright_check_delay_seconds", 900)),
            "copyright_check_max_attempts": int(c.get("copyright_check_max_attempts", 4)),
            "copyright_block_countries": list(c.get("copyright_block_countries", ["FR"])),
            "min_free_disk_gb": float(c.get("min_free_disk_gb", 20)),
            "critical_free_disk_gb": float(c.get("critical_free_disk_gb", 5)),
            "low_priority_window_start_hour": int(c.get("low_priority_window_start_hour", 5)),
            "low_priority_safety_margin_units": int(c.get("low_priority_safety_margin_units", 200)),
            "low_priority_reserve_units": int(c.get("low_priority_reserve_units", 6500)),
        }

    @app.put("/api/settings")
    def update_settings(body: SettingsUpdate, _auth: bool = Depends(require_auth)):
        if body.concat_grace_seconds is not None and not (0 <= body.concat_grace_seconds <= 3600):
            raise HTTPException(status_code=400, detail="concat_grace_seconds doit être entre 0 et 3600")
        if body.max_concat_total_seconds is not None and not (600 <= body.max_concat_total_seconds <= 43200):
            raise HTTPException(status_code=400, detail="max_concat_total_seconds doit être entre 600 et 43200")
        if body.poll_interval_seconds is not None and not (10 <= body.poll_interval_seconds <= 300):
            raise HTTPException(status_code=400, detail="poll_interval_seconds doit être entre 10 et 300")
        if body.chapter_poll_seconds is not None and not (30 <= body.chapter_poll_seconds <= 600):
            raise HTTPException(status_code=400, detail="chapter_poll_seconds doit être entre 30 et 600")
        if body.max_hls_duration is not None and not DURATION_RE.match(body.max_hls_duration.strip()):
            raise HTTPException(status_code=400, detail="max_hls_duration invalide (ex. 11h)")
        if body.copyright_check_delay_seconds is not None and not (60 <= body.copyright_check_delay_seconds <= 7200):
            raise HTTPException(status_code=400, detail="copyright_check_delay_seconds doit être entre 60 et 7200")
        if body.copyright_check_max_attempts is not None and not (1 <= body.copyright_check_max_attempts <= 12):
            raise HTTPException(status_code=400, detail="copyright_check_max_attempts doit être entre 1 et 12")
        if body.min_free_disk_gb is not None and body.min_free_disk_gb < 1:
            raise HTTPException(status_code=400, detail="min_free_disk_gb doit être >= 1")
        if body.critical_free_disk_gb is not None and body.critical_free_disk_gb < 0.5:
            raise HTTPException(status_code=400, detail="critical_free_disk_gb doit être >= 0.5")
        if body.low_priority_window_start_hour is not None and not (0 <= body.low_priority_window_start_hour <= 23):
            raise HTTPException(status_code=400, detail="low_priority_window_start_hour doit être entre 0 et 23")
        if body.low_priority_safety_margin_units is not None and not (0 <= body.low_priority_safety_margin_units <= 5000):
            raise HTTPException(status_code=400, detail="low_priority_safety_margin_units invalide")
        if body.low_priority_reserve_units is not None and not (0 <= body.low_priority_reserve_units <= 10000):
            raise HTTPException(status_code=400, detail="low_priority_reserve_units invalide")

        def _mutate(cfg_dict):
            if body.concat_grace_seconds is not None:
                cfg_dict["concat_grace_seconds"] = int(body.concat_grace_seconds)
            if body.max_concat_total_seconds is not None:
                cfg_dict["max_concat_total_seconds"] = int(body.max_concat_total_seconds)
            if body.poll_interval_seconds is not None:
                cfg_dict["poll_interval_seconds"] = int(body.poll_interval_seconds)
            if body.chapter_poll_seconds is not None:
                cfg_dict["chapter_poll_seconds"] = int(body.chapter_poll_seconds)
            if body.max_hls_duration is not None:
                cfg_dict["max_hls_duration"] = body.max_hls_duration.strip()
            if body.enable_vtt_captions is not None:
                cfg_dict["enable_vtt_captions"] = bool(body.enable_vtt_captions)
            if body.enable_copyright_mirror is not None:
                cfg_dict["enable_copyright_mirror"] = bool(body.enable_copyright_mirror)
            if body.copyright_check_delay_seconds is not None:
                cfg_dict["copyright_check_delay_seconds"] = int(body.copyright_check_delay_seconds)
            if body.copyright_check_max_attempts is not None:
                cfg_dict["copyright_check_max_attempts"] = int(body.copyright_check_max_attempts)
            if body.copyright_block_countries is not None:
                cleaned = [c.strip().upper() for c in body.copyright_block_countries if c and len(c.strip()) == 2]
                cfg_dict["copyright_block_countries"] = cleaned
            if body.min_free_disk_gb is not None:
                cfg_dict["min_free_disk_gb"] = float(body.min_free_disk_gb)
            if body.critical_free_disk_gb is not None:
                cfg_dict["critical_free_disk_gb"] = float(body.critical_free_disk_gb)
            if body.low_priority_window_start_hour is not None:
                cfg_dict["low_priority_window_start_hour"] = int(body.low_priority_window_start_hour)
            if body.low_priority_safety_margin_units is not None:
                cfg_dict["low_priority_safety_margin_units"] = int(body.low_priority_safety_margin_units)
            if body.low_priority_reserve_units is not None:
                cfg_dict["low_priority_reserve_units"] = int(body.low_priority_reserve_units)

        config_store.update(_mutate)
        return {"status": "saved", "settings": get_settings(_auth=True)}

    @app.post("/api/test-discord")
    def test_discord_webhook(_auth: bool = Depends(require_auth)):
        webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
        user_id = os.environ.get("DISCORD_USER_ID", "").strip()
        if not webhook_url:
            raise HTTPException(status_code=400, detail="DISCORD_WEBHOOK_URL non configuré dans .env")
        notifier = DiscordNotifier(webhook_url=webhook_url, user_id=user_id)
        ok = notifier.notify_error(
            "manual_test",
            "Admin Web",
            "Test manuel du webhook Discord depuis le panel admin : tout fonctionne correctement !",
            cooldown_seconds=0,
        )
        if not ok:
            raise HTTPException(status_code=502, detail="Échec de l'envoi vers le webhook Discord")
        return {"ok": True}

    # --- Logs ---

    @app.get("/api/logs")
    def get_logs(
        lines: int = Query(default=200, ge=10, le=1000),
        level: Optional[str] = Query(default=None),
        _auth: bool = Depends(require_auth),
    ):
        c = _get_cfg()
        rec_log = os.path.join(c["root_dir"], "recorder.log")
        mir_log = os.path.join(c["root_dir"], "mirror_links.log")
        return {
            "recorder": _tail_file(rec_log, max_lines=lines, level_filter=level),
            "mirrors": _tail_file(mir_log, max_lines=100),
        }

    # --- Public Catalog Import & Visitor Requests ---

    _import_lock = threading.Lock()
    _import_state = {
        "running": False,
        "message": "",
        "last_started_at": None,
        "last_finished_at": None,
        "last_result": None,
        "last_error": "",
    }

    def _excluded_public_streamers(c):
        out = set()
        for name, sc in c.get("streamers", {}).items():
            vis = sc.get("public_visibility")
            if vis == "hidden" or (
                vis is None and not sc.get("include_in_public_site", sc.get("include_in_general_playlist", True))
            ):
                out.add(name.lower())
        return out

    @app.post("/api/catalog/import")
    def start_catalog_import(_auth: bool = Depends(require_auth)):
        with _import_lock:
            if _import_state["running"]:
                return {"status": "already_running", "state": dict(_import_state)}
            _import_state["running"] = True
            _import_state["message"] = "Démarrage de la synchronisation..."
            _import_state["last_started_at"] = time.time()
            _import_state["last_error"] = ""

        def _worker():
            try:
                c = _get_cfg()
                res = import_youtube_catalog(
                    c,
                    db,
                    progress_cb=lambda msg: _import_state.__setitem__("message", str(msg)),
                )
                if _is_prod_cfg:
                    try:
                        _import_state.__setitem__("message", "Export et publication du catalogue...")
                        export_and_publish_catalog(c, db, publish_github=True)
                    except Exception:
                        pass
                with _import_lock:
                    _import_state["last_result"] = res
                    _import_state["last_finished_at"] = time.time()
                    _import_state["message"] = "Synchronisation terminée."
                    _import_state["running"] = False
            except Exception as e:
                with _import_lock:
                    _import_state["last_error"] = str(e)
                    _import_state["last_finished_at"] = time.time()
                    _import_state["message"] = "Échec de la synchronisation."
                    _import_state["running"] = False

        threading.Thread(target=_worker, daemon=True).start()
        return {"status": "started", "state": dict(_import_state)}

    @app.get("/api/catalog/import/status")
    def catalog_import_status(_auth: bool = Depends(require_auth)):
        c = _get_cfg()
        with _import_lock:
            snapshot = dict(_import_state)
        snapshot["catalog_stats"] = db.get_catalog_stats(
            excluded_streamers=_excluded_public_streamers(c)
        )
        return snapshot

    @app.put("/api/catalog/{yt_video_id}/mirrors")
    def update_catalog_mirrors(
        yt_video_id: str,
        body: CatalogMirrorsUpdate,
        _auth: bool = Depends(require_auth),
    ):
        ti = body.transferit_url.strip() if body.transferit_url is not None else None
        bh = body.buzzheavier_url.strip() if body.buzzheavier_url is not None else None
        gf = body.gofile_url.strip() if body.gofile_url is not None else None
        if ti and not TRANSFERIT_URL_RE.match(ti):
            raise HTTPException(status_code=400, detail="URL Transfer.it invalide")
        if bh and not BUZZHEAVIER_URL_RE.match(bh):
            raise HTTPException(status_code=400, detail="URL Buzzheavier invalide")
        if gf and not GOFILE_URL_RE.match(gf):
            raise HTTPException(status_code=400, detail="URL Gofile invalide")
        mirrored_at = time.time() if (ti or bh or gf) else None
        updated = db.update_vod_mirrors(
            yt_video_id,
            transferit_url=ti,
            buzzheavier_url=bh,
            gofile_url=gf,
            mirrored_at=mirrored_at,
        )
        if not updated:
            raise HTTPException(status_code=404, detail="VOD introuvable dans le catalogue")
        _trigger_catalog_publish()
        return {"status": "updated", "vod": updated}

    @app.get("/api/requests")
    def list_requests(
        status_filter: Optional[str] = Query(default=None, alias="status"),
        limit: int = Query(default=100, ge=1, le=500),
        _auth: bool = Depends(require_auth),
    ):
        items = db.list_vod_requests(status=status_filter, limit=limit)
        open_count = len(db.get_open_request_video_ids())
        return {"requests": items, "open_count": open_count}

    @app.post("/api/requests/{req_id}/resolve")
    def resolve_request(req_id: int, _auth: bool = Depends(require_auth)):
        row = db.resolve_vod_request(req_id)
        if not row:
            raise HTTPException(status_code=404, detail="Demande introuvable")
        return {"status": "resolved", "request": row}

    @app.delete("/api/requests/{req_id}")
    def delete_request(req_id: int, _auth: bool = Depends(require_auth)):
        ok = db.delete_vod_request(req_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Demande introuvable")
        return {"status": "deleted", "id": req_id}

    return app


def run_server(config_path=DEFAULT_CONFIG_PATH, env_path=DEFAULT_ENV_PATH):
    import uvicorn

    load_dotenv(env_path)
    cfg = ConfigStore(config_path).get()
    host = cfg.get("web_host", "0.0.0.0")
    port = int(cfg.get("web_port", 8090))
    app = create_app(config_path=config_path, env_path=env_path)
    uvicorn.run(app, host=host, port=port, log_level="info")
