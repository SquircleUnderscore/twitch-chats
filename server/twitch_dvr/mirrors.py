"""GitHub Releases chat upload, YouTube copyright verification, and Transfer.it/Gofile mirrors."""

from datetime import datetime
import json
import logging
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from twitch_dvr.utils import USER_AGENT_GITHUB, sanitize_youtube_text

try:
    from transferit import Transferit
except ImportError:
    Transferit = None

_github_release_lock = threading.Lock()


def _get_or_create_github_release(repo, tag, headers):
    release_url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    with _github_release_lock:
        try:
            req = urllib.request.Request(release_url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code != 404:
                raise

        create_url = f"https://api.github.com/repos/{repo}/releases"
        payload = json.dumps({
            "tag_name": tag,
            "name": f"Chat Archives {tag}",
            "body": "Archives automatiques des chats Twitch",
            "draft": False,
            "prerelease": False,
        }).encode("utf-8")
        create_headers = dict(headers)
        create_headers["Content-Type"] = "application/json"

        try:
            req_create = urllib.request.Request(create_url, data=payload, headers=create_headers, method="POST")
            with urllib.request.urlopen(req_create, timeout=15) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as ce:
            if ce.code == 422:
                req_retry = urllib.request.Request(release_url, headers=headers)
                with urllib.request.urlopen(req_retry, timeout=15) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            raise


def upload_chat_to_github(gz_path, repo, token):
    """Upload a .json.gz chat file to monthly GitHub Release with locking, retries, and collision handling."""
    if not repo or not token or not os.path.exists(gz_path):
        return None, "Repository, token ou fichier manquant"

    tag = datetime.now().strftime("chats-%Y-%m")
    base_filename = os.path.basename(gz_path)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT_GITHUB,
    }

    with open(gz_path, "rb") as f:
        file_bytes = f.read()

    backoffs = (5, 15, 30)
    filename = base_filename
    last_error = ""

    for attempt in range(3):
        try:
            release_data = _get_or_create_github_release(repo, tag, headers)
            upload_base = release_data.get("upload_url", "").split("{")[0]
            if not upload_base:
                last_error = "upload_url vide dans la reponse GitHub"
                continue

            upload_url = f"{upload_base}?name={urllib.parse.quote(filename)}"
            up_headers = dict(headers)
            up_headers["Content-Type"] = "application/gzip"
            up_headers["Content-Length"] = str(len(file_bytes))

            req_up = urllib.request.Request(upload_url, data=file_bytes, headers=up_headers, method="POST")
            with urllib.request.urlopen(req_up, timeout=120) as resp:
                asset_data = json.loads(resp.read().decode("utf-8"))
                return f"{tag}/{asset_data['name']}", None
        except urllib.error.HTTPError as e:
            body = ""
            try:
                body = e.read().decode("utf-8", errors="replace")[:300]
            except Exception:
                pass
            last_error = f"HTTP {e.code}: {body}"
            if e.code == 422:
                suffix = uuid.uuid4().hex[:6]
                if base_filename.endswith(".json.gz"):
                    stem = base_filename[: -len(".json.gz")]
                    filename = f"{stem}_{suffix}.json.gz"
                else:
                    filename = f"{suffix}_{base_filename}"
                continue
            if 400 <= e.code < 500 and e.code != 429:
                break
        except Exception as e:
            last_error = str(e)

        if attempt < len(backoffs):
            time.sleep(backoffs[attempt])

    logging.error(f"Erreur upload asset GitHub ({base_filename}) : {last_error}")
    return None, last_error


def _extract_yt_video_id(meta_json_path):
    if not meta_json_path or not os.path.exists(meta_json_path):
        return None
    try:
        with open(meta_json_path, "r", encoding="utf-8") as f:
            meta = json.load(f)
        if isinstance(meta, dict):
            vid = meta.get("id")
            if isinstance(vid, str) and vid.strip():
                return vid.strip()
    except Exception:
        pass
    return None


def _is_token_expired(expiry_str):
    if not expiry_str:
        return True
    try:
        dt = datetime.fromisoformat(str(expiry_str).replace("Z", "+00:00"))
        now = datetime.now(tz=dt.tzinfo) if dt.tzinfo is not None else datetime.now()
        return (dt - now).total_seconds() < 60
    except Exception:
        return True


def _load_youtube_access_token(secrets_path, token_path, force_refresh=False):
    """Load YouTube OAuth access_token; refresh in memory only without modifying request.token."""
    if not os.path.exists(token_path):
        raise FileNotFoundError(f"Token OAuth introuvable : {token_path}")
    with open(token_path, "r", encoding="utf-8") as f:
        tok_data = json.load(f)

    access_token = tok_data.get("access_token")
    if not force_refresh and access_token and not _is_token_expired(tok_data.get("expiry")):
        return access_token

    refresh_token = tok_data.get("refresh_token")
    if not refresh_token:
        raise ValueError("refresh_token absent dans request.token")
    if not os.path.exists(secrets_path):
        raise FileNotFoundError(f"client_secret introuvable : {secrets_path}")

    with open(secrets_path, "r", encoding="utf-8") as f:
        sec_raw = json.load(f)
    sec = sec_raw.get("installed") or sec_raw.get("web") or sec_raw
    client_id = sec.get("client_id")
    client_secret = sec.get("client_secret")
    token_uri = sec.get("token_uri") or "https://oauth2.googleapis.com/token"
    if not client_id or not client_secret:
        raise ValueError("client_id/client_secret manquants dans client_secret.json")

    form = urllib.parse.urlencode({
        "client_id": client_id,
        "client_secret": client_secret,
        "refresh_token": refresh_token,
        "grant_type": "refresh_token",
    }).encode("utf-8")
    req = urllib.request.Request(
        token_uri,
        data=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        refreshed = json.loads(resp.read().decode("utf-8"))
    new_token = refreshed.get("access_token")
    if not new_token:
        raise ValueError("Reponse OAuth Google sans access_token")
    return new_token


def check_youtube_oauth_health(secrets_path, token_path):
    """Validate YouTube OAuth token (refreshing in memory only if needed) without modifying request.token."""
    try:
        tok = _load_youtube_access_token(secrets_path, token_path, force_refresh=False)
        if tok:
            return {"valid": True, "detail": "Token OAuth valide"}
        return {"valid": False, "detail": "Token vide"}
    except Exception as e:
        return {"valid": False, "detail": str(e)}


def check_youtube_video_status(video_id, secrets_path, token_path, block_countries=("FR",)):
    """Check YouTube copyright/region block status via videos.list (1 quota unit)."""
    if not video_id:
        return "unknown", "video_id manquant"

    url = (
        "https://www.googleapis.com/youtube/v3/videos"
        f"?part=status,contentDetails&id={urllib.parse.quote(video_id)}"
    )
    block_set = {c.upper() for c in (block_countries or ())}

    payload = None
    for attempt in range(2):
        try:
            access_token = _load_youtube_access_token(secrets_path, token_path, force_refresh=(attempt == 1))
            req = urllib.request.Request(
                url,
                headers={"Authorization": f"Bearer {access_token}"},
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            if e.code == 401 and attempt == 0:
                continue
            return "unknown", f"HTTP {e.code}"
        except Exception as e:
            return "unknown", str(e)

    items = payload.get("items") if isinstance(payload, dict) else None
    if not items:
        return "unknown", "video introuvable dans la reponse API"

    item = items[0]
    status = item.get("status") or {}
    content = item.get("contentDetails") or {}
    upload_status = (status.get("uploadStatus") or "").lower()

    if upload_status == "rejected":
        reason = status.get("rejectionReason") or "rejected"
        return "blocked", f"uploadStatus=rejected ({reason})"

    rr = content.get("regionRestriction") or {}
    blocked = [c.upper() for c in (rr.get("blocked") or [])]
    allowed = [c.upper() for c in (rr.get("allowed") or [])]

    if blocked:
        matched = sorted(set(blocked) & block_set)
        if matched:
            return "blocked", f"Bloque dans {', '.join(matched)} ({len(blocked)} pays)"
        if len(blocked) >= 100:
            return "blocked", f"Blocage quasi mondial ({len(blocked)} pays)"

    if allowed:
        if block_set and not (set(allowed) & block_set):
            return "blocked", f"Non autorise en {', '.join(sorted(block_set))} (allowed={len(allowed)} pays)"

    if upload_status == "uploaded":
        return "processing", "uploadStatus=uploaded"
    if upload_status == "processed":
        return "ok", "processed"
    return "unknown", f"uploadStatus={upload_status or 'inconnu'}"


def upload_to_transferit(file_path, title=None, concurrency=4, max_attempts=2):
    """Stream-upload a file anonymously to Transfer.it (MEGA) with retries."""
    if not file_path or not os.path.exists(file_path):
        return None, "Fichier introuvable"
    if Transferit is None:
        return None, "Librairie transferit-py non installee"

    attempts = max(1, int(max_attempts or 1))
    conc = max(1, int(concurrency or 4))
    last_err = ""
    for attempt in range(attempts):
        try:
            with Transferit(default_concurrency=conc) as tx:
                res = tx.upload(file_path, title=title)
            url = getattr(res, "url", None) if res is not None else None
            if url and isinstance(url, str) and url.startswith("https://transfer.it/t/"):
                return url, None
            last_err = f"Reponse Transfer.it invalide : {url!r}"
        except Exception as e:
            last_err = str(e)
        if attempt < attempts - 1:
            logging.warning(
                f"[Transfer.it] Tentative {attempt + 1}/{attempts} echouee ({last_err}), nouvel essai dans 10s..."
            )
            time.sleep(10)
    return None, last_err or "erreur inconnue"


def upload_to_gofile(file_path, curl_path="/usr/bin/curl"):
    """Stream-upload a file anonymously to Gofile via curl multipart POST."""
    if not file_path or not os.path.exists(file_path):
        return None, "Fichier introuvable"

    escaped_path = file_path.replace("\\", "\\\\").replace('"', '\\"')
    cmd = [
        curl_path,
        "-sS",
        "--fail-with-body",
        "--connect-timeout", "30",
        "--max-time", "7200",
        "-X", "POST",
        "-F", f'file=@"{escaped_path}"',
        "https://upload.gofile.io/uploadfile",
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=7300)
    except Exception as e:
        return None, str(e)

    if res.returncode != 0:
        detail = (res.stderr or res.stdout or "").strip()[:300]
        return None, f"curl exit {res.returncode}: {detail}"

    try:
        data = json.loads(res.stdout or "{}")
        if data.get("status") == "ok" and isinstance(data.get("data"), dict):
            dl_page = data["data"].get("downloadPage")
            if dl_page:
                return dl_page, None
        return None, f"Reponse Gofile invalide : {(res.stdout or '')[:200]}"
    except Exception as e:
        return None, f"Reponse JSON invalide ({e}) : {(res.stdout or '')[:200]}"


def upload_to_mirrors(file_path, cfg, streamer, raw_title, video_id, chat_gh_ref=None, targets=None):
    """Upload a VOD to selected mirrors (Transfer.it and/or Gofile), log links and append mirror_links.log."""
    curl_path = cfg.get("curl_path", "/usr/bin/curl")
    ti_concurrency = int(cfg.get("transferit_concurrency", 4))
    clean_title = sanitize_youtube_text(raw_title, single_line=True)
    if targets is None:
        target_set = {"transferit", "gofile"}
    else:
        target_set = {str(t).strip().lower() for t in targets if t}

    results = {"transferit": None, "gofile": None, "errors": {}, "targets": sorted(target_set)}

    if "transferit" in target_set:
        logging.info(f"[{streamer}] Upload miroir Transfer.it en cours...")
        ti_url, ti_err = upload_to_transferit(
            file_path, title=clean_title or None, concurrency=ti_concurrency
        )
        if ti_url:
            results["transferit"] = ti_url
            logging.info(f"[{streamer}] Lien Transfer.it : {ti_url}")
        else:
            results["errors"]["transferit"] = ti_err or "erreur inconnue"
            logging.error(f"[{streamer}] Echec upload Transfer.it : {ti_err}")
    else:
        ti_url = None

    if "gofile" in target_set:
        logging.info(f"[{streamer}] Upload miroir Gofile en cours...")
        gf_url, gf_err = upload_to_gofile(file_path, curl_path=curl_path)
        if gf_url:
            results["gofile"] = gf_url
            logging.info(f"[{streamer}] Lien Gofile : {gf_url}")
        else:
            results["errors"]["gofile"] = gf_err or "erreur inconnue"
            logging.error(f"[{streamer}] Echec upload Gofile : {gf_err}")
    else:
        gf_url = None

    mirror_log_path = os.path.join(cfg["root_dir"], "mirror_links.log")
    yt_url = f"https://youtu.be/{video_id}" if video_id else "N/A"
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ti_log = ti_url or ("FAILED" if "transferit" in target_set else "SKIPPED")
    gf_log = gf_url or ("FAILED" if "gofile" in target_set else "SKIPPED")
    line_parts = [
        f"[{ts}]",
        f"streamer={streamer}",
        f"title={clean_title}",
        f"youtube={yt_url}",
        f"transferit={ti_log}",
        f"gofile={gf_log}",
    ]
    if chat_gh_ref:
        line_parts.append(f"chat=[TwChat:{chat_gh_ref}]")
    try:
        with open(mirror_log_path, "a", encoding="utf-8") as mf:
            mf.write(" | ".join(line_parts) + "\n")
    except Exception as e:
        logging.error(f"[{streamer}] Impossible d'ecrire dans {mirror_log_path} : {e}")

    return results
