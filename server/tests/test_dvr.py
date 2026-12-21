"""Comprehensive unit & integration test suite for the modular Twitch DVR package and FastAPI admin UI."""

from collections import deque, namedtuple
import gzip
import io
import json
import os
import shutil
import subprocess
import time
import urllib.error
import urllib.request

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from twitch_dvr.capture import _pump_streamlink_output
from twitch_dvr.chat import compress_jsonl_to_gz, download_twitch_vod_chat, extract_twitch_vod_id, parse_twitch_irc_line
from twitch_dvr.config import ConfigStore, load_config, save_config
from twitch_dvr.db import DVRDatabase
from twitch_dvr.media import merge_chapters_lists
from twitch_dvr.mirrors import (
    check_youtube_video_status,
    upload_to_gofile,
    upload_to_mirrors,
    upload_to_transferit,
)
from twitch_dvr.notify import DiscordNotifier
from twitch_dvr.thumbnail import (
    _score_frame_quality,
    extract_best_frame,
    generate_preview_thumbnail,
    generate_pro_thumbnail,
    get_video_duration,
    pick_thumbnail_timestamps,
)
from twitch_dvr.twitch_api import TwitchHelixClient
from twitch_dvr.utils import (
    MAX_THUMBNAIL_BYTES,
    StreamMediaClock,
    build_playlist_lines,
    build_youtube_description,
    build_youtube_title,
    check_disk_space,
    escape_vtt_text,
    sanitize_youtube_text,
    unescape_irc_tag,
)
from twitch_dvr.catalog_export import (
    build_public_catalog_payload,
    publish_catalog_to_github,
)
from twitch_dvr.public.app import create_public_app
from twitch_dvr.web.app import create_app
from twitch_dvr.worker import _handle_copyright_check, _handle_remux, classify_youtube_error
from twitch_dvr.youtube_import import (
    evaluate_video_block_status,
    extract_chat_gh_ref,
    import_youtube_catalog,
    parse_iso8601_duration,
    parse_youtube_title_metadata,
)


class FakeNotifier:
    def __init__(self):
        self.events = []

    def notify_error(self, category, streamer, natural_message, error_detail=None, cooldown_seconds=1800, ping=True):
        self.events.append((category, streamer, natural_message, error_detail, ping))
        return True


class FakeResp:
    def __init__(self, obj):
        self.obj = obj

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return json.dumps(self.obj).encode("utf-8")


def _make_ts(out_path, duration, size="640x360"):
    subprocess.run(
        [
            "/usr/bin/ffmpeg", "-y",
            "-f", "lavfi", "-i", f"testsrc=duration={duration}:size={size}:rate=25",
            "-f", "lavfi", "-i", f"sine=frequency=440:duration={duration}",
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-ar", "44100", "-ac", "2",
            "-f", "mpegts",
            out_path,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=True,
    )


def _make_test_env(tmp_path):
    root_dir = tmp_path / "replay"
    bg_dir = tmp_path / "backgrounds"
    root_dir.mkdir()
    bg_dir.mkdir()
    Image.new("RGB", (1280, 720), (40, 40, 60)).save(bg_dir / "zawa.jpg", format="JPEG")
    Image.new("RGB", (1280, 720), (255, 255, 255)).save(bg_dir / "mao.jpg", format="JPEG")

    cfg = {
        "root_dir": str(root_dir),
        "backgrounds_dir": str(bg_dir),
        "streamlink_path": "/usr/local/bin/streamlink",
        "ffmpeg_path": "/usr/bin/ffmpeg",
        "ffprobe_path": "/usr/bin/ffprobe",
        "curl_path": "/usr/bin/curl",
        "yt_dlp_path": "/usr/local/bin/yt-dlp",
        "youtube_uploader_path": "/usr/local/bin/youtubeuploader",
        "yt_secrets_path": str(tmp_path / "client_secret.json"),
        "yt_token_path": str(tmp_path / "request.token"),
        "general_playlist_id": "PL_GEN",
        "extra_description_playlists": ["https://youtube.com/playlist?list=PL_EXTRA"],
        "github_chat_repo": "SquircleUnderscore/twitch-chats",
        "enable_vtt_captions": True,
        "enable_copyright_mirror": True,
        "copyright_check_delay_seconds": 60,
        "copyright_check_max_attempts": 2,
        "copyright_block_countries": ["FR"],
        "min_free_disk_gb": 0,
        "critical_free_disk_gb": 0,
        "streamers": {
            "Zawa_Prod": {"playlist_id": "PL_ZAWA", "base_image": "zawa.jpg", "text_color": "yellow"},
            "maobigschlong": {
                "playlist_id": "PL_MAO",
                "base_image": "mao.jpg",
                "text_color": "#FF4DA6",
                "bg_darken": 0.0,
            },
        },
    }
    cfg_path = tmp_path / "config.json"
    save_config(cfg, str(cfg_path))
    env_path = tmp_path / ".env"
    env_path.write_text("", encoding="utf-8")
    return str(cfg_path), str(env_path), str(root_dir)


def test_sqlite_db_migration_and_quota(tmp_path):
    legacy_q = tmp_path / "queue"
    legacy_failed = legacy_q / "failed"
    legacy_failed.mkdir(parents=True)
    (legacy_q / "job_legacy_1.json").write_text(
        json.dumps({"streamer": "Zawa_Prod", "raw_title": "Old", "state": "pending_upload", "opt_file": "/tmp/x.mp4"}),
        encoding="utf-8",
    )
    (legacy_failed / "job_legacy_2.json").write_text(
        json.dumps({"streamer": "Zawa_Prod", "raw_title": "OldFail", "failed_reason": "boom"}),
        encoding="utf-8",
    )

    db = DVRDatabase(str(tmp_path))
    imported = db.migrate_legacy_queue()
    assert imported == 2
    assert (legacy_q / "migrated" / "job_legacy_1.json").exists()

    counts = db.get_job_counts()
    assert counts["active"] == 1
    assert counts["failed"] == 1

    # Quota tracking & heartbeat & live status
    db.record_quota_usage(1600, "video_upload", streamer="Zawa_Prod", job_id="j1")
    db.record_quota_usage(400, "caption_upload", streamer="Zawa_Prod", job_id="j1")
    q = db.get_today_quota_summary()
    assert q["used_units"] == 2000
    assert q["uploads_today"] == 1
    assert q["remaining_units"] == 8000

    db.upsert_live_status("Zawa_Prod", is_live=True, title="Hello", phase="recording", recording_bytes=123456)
    st = db.get_all_live_statuses()
    assert st["Zawa_Prod"]["is_live"] is True
    assert st["Zawa_Prod"]["recording_bytes"] == 123456

    db.update_heartbeat("dvr", pid=1234, mode="Twitch Helix API")
    hb = db.get_heartbeat("dvr")
    assert hb["alive"] is True and hb["pid"] == 1234


def test_config_store_hot_reload(tmp_path):
    cfg_path, _, _ = _make_test_env(tmp_path)
    store = ConfigStore(cfg_path)
    assert "Zawa_Prod" in store.get()["streamers"]
    assert store.reload_if_changed() is False

    # External write with bumped mtime
    time.sleep(0.02)
    cfg = load_config(cfg_path)
    cfg["streamers"]["NewStreamer"] = {"playlist_id": "PL_NEW", "base_image": "zawa.jpg", "text_color": "#0ACEFF"}
    save_config(cfg, cfg_path)
    os.utime(cfg_path, (time.time() + 2, time.time() + 2))

    assert store.reload_if_changed() is True
    assert "NewStreamer" in store.get()["streamers"]


def test_irc_vtt_gzip_and_media_clock(tmp_path):
    assert unescape_irc_tag(r"\\s") == r"\s"
    assert unescape_irc_tag(r"a\:b\sc") == "a;b c"
    assert escape_vtt_text("a < b & c > d --> e\nf") == "a &lt; b &amp; c &gt; d --&gt; e f"

    body = "😀 Kappa"
    line = f"@badges=subscriber/12;color=#FF0000;display-name=Test\\sUser;emotes=25:2-6;id=abc :u!u@tmi PRIVMSG #c :{body}"
    user, msg, obj = parse_twitch_irc_line(line, 12.345)
    assert user == "Test User" and obj["message"]["emotes"] == [{"emoticon_id": "25", "start": 3, "end": 8}]

    action_line = "@display-name=Bot;emotes=25:6-10;id=a1 :b!b@tmi PRIVMSG #c :\x01ACTION waves Kappa\x01"
    _, msg2, obj2 = parse_twitch_irc_line(action_line, 5.0)
    assert msg2 == "waves Kappa" and obj2["message"]["emotes"] == [{"emoticon_id": "25", "start": 6, "end": 11}]

    jsonl = str(tmp_path / "c.tmp.jsonl")
    gz_path = str(tmp_path / "c.json.gz")
    with open(jsonl, "w", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")
    assert compress_jsonl_to_gz("Zawa_Prod", jsonl, gz_path) is True
    with gzip.open(gz_path, "rt", encoding="utf-8") as gz:
        assert len(json.load(gz)["comments"]) == 1

    clock = StreamMediaClock()
    clock.start()
    time.sleep(0.08)
    clock.pause()
    frozen = clock.elapsed()
    time.sleep(0.10)
    assert abs(clock.elapsed() - frozen) < 0.001
    clock.resume()
    assert clock.ad_breaks == 1 and clock.total_paused >= 0.08

    c2 = StreamMediaClock()
    c2.start()
    fake_log = io.StringIO(
        "[stream.hls][info] Filtering out segments and pausing stream output\n"
        "[stream.hls][info] Resuming stream output\n"
    )
    _pump_streamlink_output(fake_log, "Zawa_Prod", deque(maxlen=10), media_clock=c2)
    assert c2.ad_breaks == 1 and not c2.is_paused()


def test_youtube_metadata_and_thumbnails(tmp_path):
    cfg_path, _, _ = _make_test_env(tmp_path)
    cfg = load_config(cfg_path)

    title = build_youtube_title("A" * 150 + " <3", "Zawa_Prod", "19-12-2026")
    assert len(title) <= 100 and title.endswith(" | Zawa_Prod (19-12-2026)") and "<" not in title

    desc = build_youtube_description(
        cfg, "Stream <Live>", "Zawa_Prod", "19-12-2026",
        ["00:00 A", "01:00 B", "02:00 C"], "chats-2026-12/x.json.gz",
    )
    assert "<" not in desc and "[TwChat:chats-2026-12/x.json.gz]" in desc
    assert len(build_playlist_lines(cfg)) == 4

    # White background thumbnail + chat peak selection + preview bytes
    vid = str(tmp_path / "sample.mp4")
    subprocess.run(
        [
            "/usr/bin/ffmpeg", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=640x360:d=5:r=15",
            "-f", "lavfi", "-i", "testsrc=duration=6:size=640x360:rate=15",
            "-filter_complex", "[0:v][1:v]concat=n=2:v=1:a=0[v]",
            "-map", "[v]", "-c:v", "libx264", "-pix_fmt", "yuv420p",
            vid,
        ],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
    )
    best_img = str(tmp_path / "best.jpg")
    assert extract_best_frame(vid, 2.0, 0.0, 10.5, best_img, "/usr/bin/ffmpeg") is True
    assert _score_frame_quality(best_img)[0] is True

    out_mao = str(tmp_path / "mao_thumb.jpg")
    mao = cfg["streamers"]["maobigschlong"]
    assert generate_pro_thumbnail(
        "TEST ROSE", "maobigschlong", "19-12-2026",
        mao["base_image_path"], vid, out_mao, mao["text_color"],
        bg_darken=mao["bg_darken"],
    ) is True
    assert os.path.getsize(out_mao) < MAX_THUMBNAIL_BYTES
    with Image.open(out_mao) as im:
        assert im.size == (1280, 720)
        assert im.getpixel((5, 715))[0] > 235

    preview = generate_preview_thumbnail("TEST", "maobigschlong", mao["base_image_path"], "#FF4DA6", 0.0)
    assert len(preview) > 5000

    # Chat peaks
    gz = str(tmp_path / "peaks.json.gz")
    comments = [{"content_offset_seconds": 896.0 + i * 0.5} for i in range(10)]
    comments += [{"content_offset_seconds": 1546.0 + i * 0.5} for i in range(12)]
    comments += [{"content_offset_seconds": 2896.0 + i * 0.5} for i in range(8)]
    with gzip.open(gz, "wt", encoding="utf-8") as f:
        json.dump({"channel": "Zawa_Prod", "comments": comments}, f)
    picked = pick_thumbnail_timestamps(3600.0, gz)
    assert 890.0 <= picked[0][0] <= 900.0
    assert 1540.0 <= picked[1][0] <= 1550.0
    assert 2890.0 <= picked[2][0] <= 2900.0


def test_concat_and_incompatible_split(tmp_path):
    cfg_path, _, root_dir = _make_test_env(tmp_path)
    cfg = load_config(cfg_path)
    db = DVRDatabase(root_dir)
    notifier = FakeNotifier()

    seg1 = str(tmp_path / "s1.ts")
    seg2 = str(tmp_path / "s2.ts")
    _make_ts(seg1, 3, "640x360")
    _make_ts(seg2, 2, "640x360")
    dur1 = get_video_duration(seg1, cfg["ffprobe_path"])

    opt = str(tmp_path / "merged.mp4")
    job = {
        "streamer": "Zawa_Prod",
        "raw_title": "Concat",
        "date_str": "19-12-2026",
        "raw_file": seg1,
        "opt_file": opt,
        "chat_file": "",
        "chat_gz_file": "",
        "thumb_file": str(tmp_path / "m.jpg"),
        "chapters_list": [],
        "segments": [
            {"raw_file": seg1, "chat_file": "", "chat_gz_file": "", "chapters_list": ["00:00 A"], "duration": dur1},
            {"raw_file": seg2, "chat_file": "", "chat_gz_file": "", "chapters_list": ["00:00 A"], "duration": 2.0},
        ],
        "state": "pending_remux",
    }
    db.enqueue(job)
    _handle_remux(job, cfg, db, notifier)
    assert db.get_job(job["job_id"])["state"] == "pending_upload"
    assert os.path.exists(opt) and not os.path.exists(seg1) and not os.path.exists(seg2)

    assert merge_chapters_lists([(["00:00 Intro", "00:30 A"], 0.0), (["00:00 A", "01:00 B"], 120.0)]) == [
        "00:00 Intro", "00:30 A", "03:00 B"
    ]

    # Incompatible resolution -> split into 2 jobs
    inc1 = str(tmp_path / "inc1.ts")
    inc2 = str(tmp_path / "inc2.ts")
    _make_ts(inc1, 2, "640x360")
    _make_ts(inc2, 2, "320x240")
    job2 = {
        "streamer": "Zawa_Prod",
        "raw_title": "Inc",
        "date_str": "19-12-2026",
        "raw_file": inc1,
        "opt_file": str(tmp_path / "inc.mp4"),
        "segments": [
            {"raw_file": inc1, "chat_file": "", "chat_gz_file": "", "chapters_list": [], "duration": 2.0},
            {"raw_file": inc2, "chat_file": "", "chat_gz_file": "", "chapters_list": [], "duration": 2.0},
        ],
        "state": "pending_remux",
    }
    db.enqueue(job2)
    _handle_remux(job2, cfg, db, notifier)
    assert db.get_job(job2["job_id"]) is None
    assert any(e[0] == "concat_split_fallback" for e in notifier.events)


def test_copyright_mirrors_and_helix(tmp_path, monkeypatch):
    cfg_path, _, root_dir = _make_test_env(tmp_path)
    cfg = load_config(cfg_path)
    db = DVRDatabase(root_dir)
    notifier = FakeNotifier()

    assert classify_youtube_error("Error 429: Quota exceeded") == "quota_exceeded"
    assert classify_youtube_error('oauth2: "invalid_grant"') == "invalid_grant"
    assert classify_youtube_error("The thumbnail can't be set") == "thumbnail_only"

    # Mock YouTube copyright blocked -> Transfer.it + Gofile
    v_path = tmp_path / "blocked.mp4"
    v_path.write_bytes(b"mp4bytes")
    j = {
        "streamer": "Zawa_Prod",
        "raw_title": "Music Stream",
        "date_str": "19-12-2026",
        "opt_file": str(v_path),
        "yt_video_id": "yt123",
        "state": "pending_copyright_check",
    }
    db.enqueue(j)

    monkeypatch.setattr("twitch_dvr.worker.check_youtube_video_status", lambda *a, **k: ("blocked", "Bloque dans FR"))
    monkeypatch.setattr(
        "twitch_dvr.worker.upload_to_mirrors",
        lambda *a, **k: {"transferit": "https://transfer.it/t/AbCdEf123456", "gofile": "https://gofile.io/d/gf1", "errors": {}},
    )
    _handle_copyright_check(j, cfg, db, notifier)
    saved = db.get_job(j["job_id"])
    assert saved["state"] == "done"
    assert saved["transferit_url"] == "https://transfer.it/t/AbCdEf123456"
    assert saved["gofile_url"] == "https://gofile.io/d/gf1"
    assert not v_path.exists()
    assert notifier.events[0][0] == "yt_copyright_mirrored"

    # Helix client token refresh on 401
    calls = []
    def fake_urlopen(req, timeout=12):
        calls.append(req.full_url)
        if "oauth2/token" in req.full_url:
            return FakeResp({"access_token": "tok_ok", "expires_in": 3600})
        return FakeResp({"data": [{"id": "1", "user_login": "zawa_prod", "title": "Hi", "game_name": "GTA"}]})

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    helix = TwitchHelixClient("cid", "csec")
    st = helix.fetch_streams(["Zawa_Prod"])
    assert st["Zawa_Prod"]["is_live"] is True and st["Zawa_Prod"]["game_name"] == "GTA"

    # Transfer.it retry + Gofile curl parser
    attempts = {"n": 0}
    class FakeTxRes:
        url = "https://transfer.it/t/TestHandle12"
    class FakeTransferit:
        def __init__(self, default_concurrency=4):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def upload(self, path, title=None):
            attempts["n"] += 1
            if attempts["n"] == 1:
                raise RuntimeError("transient ws drop")
            return FakeTxRes()

    monkeypatch.setattr("twitch_dvr.mirrors.Transferit", FakeTransferit)
    monkeypatch.setattr("twitch_dvr.mirrors.time.sleep", lambda *a: None)

    def fake_run(cmd, capture_output=True, text=True, timeout=None):
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps({"status": "ok", "data": {"downloadPage": "https://gofile.io/d/xyz"}}), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    dummy = tmp_path / "a #1.mp4"
    dummy.write_bytes(b"123")
    assert upload_to_transferit(str(dummy), title="T", max_attempts=2) == ("https://transfer.it/t/TestHandle12", None)
    assert attempts["n"] == 2
    assert upload_to_gofile(str(dummy)) == ("https://gofile.io/d/xyz", None)
    res = upload_to_mirrors(str(dummy), cfg, "Zawa_Prod", "T", "vid")
    assert res["transferit"] == "https://transfer.it/t/TestHandle12" and res["gofile"] == "https://gofile.io/d/xyz"
    mirror_log = (tmp_path / "replay" / "mirror_links.log").read_text(encoding="utf-8")
    assert "transferit=https://transfer.it/t/TestHandle12" in mirror_log
    assert "gofile=https://gofile.io/d/xyz" in mirror_log


def test_fastapi_admin_panel_endpoints(tmp_path, monkeypatch):
    cfg_path, env_path, root_dir = _make_test_env(tmp_path)
    monkeypatch.delenv("WEB_ADMIN_PASSWORD", raising=False)

    # Create an orphan .mp4 inside Zawa_Prod
    zawa_dir = tmp_path / "replay" / "Zawa_Prod"
    zawa_dir.mkdir(parents=True)
    orphan = zawa_dir / "old_stream.mp4"
    orphan.write_bytes(b"0" * 1024)

    app = create_app(config_path=cfg_path, env_path=env_path)
    client = TestClient(app)

    assert client.get("/api/health").status_code == 200
    assert "Twitch DVR" in client.get("/").text

    ov = client.get("/api/overview").json()
    assert len(ov["streamers"]) == 2
    assert "quota" in ov and "disk" in ov

    # Streamers CRUD + background upload + preview thumbnail
    r = client.post("/api/streamers", json={
        "name": "Test_Channel",
        "playlist_id": "PL_TEST",
        "text_color": "#0ACEFF",
        "bg_darken": 0.0,
        "create_white_bg": True,
    })
    assert r.status_code == 200
    assert client.put("/api/streamers/Test_Channel", json={"enabled": False}).status_code == 200

    img_buf = io.BytesIO()
    Image.new("RGB", (640, 360), (20, 120, 220)).save(img_buf, format="PNG")
    up = client.post(
        "/api/streamers/Test_Channel/background",
        files={"file": ("bg.png", img_buf.getvalue(), "image/png")},
    )
    assert up.status_code == 200

    prev = client.post("/api/streamers/Test_Channel/preview-thumbnail", json={"title": "HELLO"})
    assert prev.status_code == 200 and prev.headers["content-type"] == "image/jpeg"
    assert len(prev.content) > 4000

    # Rattrapage: orphans scan + enqueue local + enqueue twitch VOD
    orphans = client.get("/api/rattrapage/orphans").json()["orphans"]
    assert len(orphans) == 1 and orphans[0]["filename"] == "old_stream.mp4"

    enq = client.post("/api/rattrapage/enqueue-local", json={
        "streamer": "Zawa_Prod",
        "file_path": str(orphan),
        "title": "Rattrapage Local",
    })
    assert enq.status_code == 200
    job_id = enq.json()["job_id"]
    assert enq.json()["job"]["state"] == "pending_upload"

    # Now orphan list should be empty because job is active
    assert len(client.get("/api/rattrapage/orphans").json()["orphans"]) == 0

    # Retry + Force mirror + Delete
    assert client.post(f"/api/jobs/{job_id}/retry").status_code == 200
    assert client.post(f"/api/jobs/{job_id}/mirror").status_code == 200
    assert client.delete(f"/api/jobs/{job_id}").status_code == 200

    # Twitch VOD URL rattrapage
    vod_enq = client.post("/api/rattrapage/twitch-vod", json={
        "streamer": "Zawa_Prod",
        "vod_url": "https://www.twitch.tv/videos/123456789",
    })
    assert vod_enq.status_code == 200
    assert vod_enq.json()["job"]["state"] == "pending_download"

    # Logs endpoint
    assert client.get("/api/logs").status_code == 200

    # Optional Basic Auth protection
    monkeypatch.setenv("WEB_ADMIN_PASSWORD", "secret123")
    assert client.get("/api/overview").status_code == 401
    assert client.get("/api/overview", auth=("admin", "wrong")).status_code == 401
    assert client.get("/api/overview", auth=("admin", "secret123")).status_code == 200


def test_vod_chat_download_and_new_web_endpoints(tmp_path, monkeypatch):
    assert extract_twitch_vod_id("https://www.twitch.tv/videos/234567890?filter=archives") == "234567890"
    assert extract_twitch_vod_id("https://example.com/nope") is None

    # Mock 2-page GQL VideoCommentsByOffsetOrCursor response
    page_calls = [0]

    def fake_vod_urlopen(req, timeout=20):
        page_calls[0] += 1
        if page_calls[0] == 1:
            return FakeResp([{
                "data": {
                    "video": {
                        "comments": {
                            "edges": [{
                                "cursor": "cur_1",
                                "node": {
                                    "id": "m1",
                                    "contentOffsetSeconds": 5,
                                    "commenter": {"displayName": "Alice", "login": "alice"},
                                    "message": {
                                        "userColor": "#FF00AA",
                                        "userBadges": [{"setID": "subscriber", "version": "6"}],
                                        "fragments": [
                                            {"text": "😀 ", "emote": None},
                                            {"text": "Kappa", "emote": {"emoteID": "25"}},
                                        ],
                                    },
                                },
                            }],
                            "pageInfo": {"hasNextPage": True},
                        }
                    }
                }
            }])
        return FakeResp([{
            "data": {
                "video": {
                    "comments": {
                        "edges": [{
                            "cursor": "cur_2",
                            "node": {
                                "id": "m2",
                                "contentOffsetSeconds": 18,
                                "commenter": {"displayName": "Bob", "login": "bob"},
                                "message": {
                                    "userColor": "#00AAFF",
                                    "userBadges": [],
                                    "fragments": [{"text": "Salut <3", "emote": None}],
                                },
                            },
                        }],
                        "pageInfo": {"hasNextPage": False},
                    }
                }
            }
        }])

    monkeypatch.setattr(urllib.request, "urlopen", fake_vod_urlopen)
    gz_out = str(tmp_path / "vod_chat.json.gz")
    vtt_out = str(tmp_path / "vod_chat.vtt")
    prog = []
    count, has_vtt = download_twitch_vod_chat(
        "https://www.twitch.tv/videos/234567890",
        "Zawa_Prod",
        gz_out,
        out_vtt_path=vtt_out,
        progress_cb=lambda n: prog.append(n),
    )
    assert count == 2 and has_vtt is True and prog[-1] == 2
    with gzip.open(gz_out, "rt", encoding="utf-8") as f:
        data = json.load(f)
    assert data["channel"] == "Zawa_Prod" and len(data["comments"]) == 2
    assert data["comments"][0]["badges"] == [{"_id": "subscriber", "version": "6"}]
    # "😀 " is 3 UTF-16 code units, "Kappa" is 5 -> [3, 8]
    assert data["comments"][0]["message"]["emotes"] == [{"emoticon_id": "25", "start": 3, "end": 8}]
    assert "&lt;3" in open(vtt_out, encoding="utf-8").read()

    # Test new web endpoints + self-hosted Tabler CSS/JS
    cfg_path, env_path, _ = _make_test_env(tmp_path)
    monkeypatch.delenv("WEB_ADMIN_PASSWORD", raising=False)
    monkeypatch.setenv("DISCORD_WEBHOOK_URL", "https://discord.com/api/webhooks/0/fake")
    monkeypatch.setenv("DISCORD_USER_ID", "123456")
    monkeypatch.setattr("twitch_dvr.web.app.check_youtube_oauth_health", lambda *a, **k: {"valid": True, "detail": "OK"})
    monkeypatch.setattr("twitch_dvr.notify.DiscordNotifier.notify_error", lambda self, *a, **k: True)

    app = create_app(config_path=cfg_path, env_path=env_path)
    client = TestClient(app)

    assert client.get("/static/vendor/tabler.min.css").status_code == 200
    assert client.get("/static/vendor/tabler.min.js").status_code == 200
    assert "tabler.min.css" in client.get("/").text
    assert "cdn.jsdelivr.net" not in client.get("/").text

    s = client.get("/api/settings").json()
    assert s["concat_grace_seconds"] == 600
    up = client.put("/api/settings", json={"concat_grace_seconds": 300, "enable_vtt_captions": False, "copyright_block_countries": ["fr", "be"]})
    assert up.status_code == 200
    s2 = up.json()["settings"]
    assert s2["concat_grace_seconds"] == 300 and s2["enable_vtt_captions"] is False and s2["copyright_block_countries"] == ["FR", "BE"]

    assert client.post("/api/health/youtube").json()["valid"] is True
    assert client.post("/api/test-discord").json()["ok"] is True

    # Test FFmpeg progress reporting inside _handle_remux
    seg = str(tmp_path / "prog.ts")
    _make_ts(seg, 3, "640x360")
    cfg = load_config(cfg_path)
    db = DVRDatabase(cfg["root_dir"])
    job = {
        "streamer": "Zawa_Prod",
        "raw_title": "ProgTest",
        "date_str": "19-12-2026",
        "raw_file": seg,
        "opt_file": str(tmp_path / "prog.mp4"),
        "segments": [],
        "state": "pending_remux",
    }
    db.enqueue(job)
    _handle_remux(job, cfg, db, FakeNotifier())
    assert db.get_job(job["job_id"])["state"] == "pending_upload"
    assert db.get_job(job["job_id"]).get("progress_label") == ""


def test_isolation_discord_formatting_orphans_and_streamlink_flags(tmp_path, monkeypatch):
    from twitch_dvr.worker import _handle_upload

    cfg_path, env_path, root_dir = _make_test_env(tmp_path)
    cfg = load_config(cfg_path)
    cfg["streamers"]["maobigschlong"]["include_in_general_playlist"] = False
    cfg["streamers"]["maobigschlong"]["include_in_description"] = False
    save_config(cfg, cfg_path)
    cfg = load_config(cfg_path)

    # 1. Description isolation: Zawa omits maobigschlong; maobigschlong omits all playlists
    zawa_desc = build_youtube_description(cfg, "Zawa Live", "Zawa_Prod", "20-12-2026", [], "chats-2026-12/z.json.gz")
    assert "PL_GEN" in zawa_desc and "PL_ZAWA" in zawa_desc and "PL_EXTRA" in zawa_desc
    assert "PL_MAO" not in zawa_desc

    mao_desc = build_youtube_description(cfg, "Mao Live", "maobigschlong", "20-12-2026", [], "chats-2026-12/m.json.gz")
    assert "# Playlists :" not in mao_desc
    assert "PL_GEN" not in mao_desc and "PL_ZAWA" not in mao_desc and "PL_EXTRA" not in mao_desc and "PL_MAO" not in mao_desc
    assert "[TwChat:chats-2026-12/m.json.gz]" in mao_desc

    # _handle_upload omits general_playlist_id for maobigschlong
    db = DVRDatabase(root_dir)
    mao_mp4 = tmp_path / "mao.mp4"
    mao_mp4.write_bytes(b"mp4")
    captured_cmds = []

    def fake_upload_run(cmd, capture_output=True, text=True):
        captured_cmds.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_upload_run)
    monkeypatch.setattr("twitch_dvr.worker._extract_yt_video_id", lambda *a, **k: "vid_mao")
    mao_job = {
        "streamer": "maobigschlong",
        "raw_title": "Mao Upload",
        "date_str": "20-12-2026",
        "opt_file": str(mao_mp4),
        "has_thumbnail": False,
        "state": "pending_upload",
    }
    db.enqueue(mao_job)
    _handle_upload(mao_job, cfg, db, FakeNotifier())
    assert len(captured_cmds) == 1
    assert "PL_MAO" in captured_cmds[0]
    assert "PL_GEN" not in captured_cmds[0]

    # 2. DiscordNotifier ping=False vs ping=True
    dn = DiscordNotifier(webhook_url="https://discord.com/api/webhooks/0/fake", user_id="999888")
    p_no_ping = dn.build_payload("raz404", "Msg", ping=False)
    assert "<@999888>" not in p_no_ping["content"]
    assert p_no_ping["allowed_mentions"] == {"parse": []}

    p_ping = dn.build_payload("raz404", "Err", ping=True)
    assert p_ping["content"].startswith("<@999888> [raz404] ")
    assert p_ping["allowed_mentions"] == {"users": ["999888"]}

    # 3. _handle_copyright_check uses ping=False, bold labels, no boilerplate, sets mirrored_at
    v_path = tmp_path / "copy.mp4"
    v_path.write_bytes(b"mp4bytes")
    cj = {
        "streamer": "raz404",
        "raw_title": "Music Night",
        "date_str": "20-12-2026",
        "opt_file": str(v_path),
        "yt_video_id": "yt999",
        "chat_gh_ref": "chats-2026-12/raz_test.json.gz",
        "state": "pending_copyright_check",
    }
    db.enqueue(cj)
    n_copy = FakeNotifier()
    monkeypatch.setattr("twitch_dvr.worker.check_youtube_video_status", lambda *a, **k: ("blocked", "Bloque dans FR"))
    monkeypatch.setattr(
        "twitch_dvr.worker.upload_to_mirrors",
        lambda *a, **k: {"transferit": "https://transfer.it/t/AbCdEf12345X", "gofile": "https://gofile.io/d/gfX", "errors": {}},
    )
    _handle_copyright_check(cj, cfg, db, n_copy)
    saved_cj = db.get_job(cj["job_id"])
    assert saved_cj["mirrored_at"] > 0
    assert len(n_copy.events) == 1
    cat, _, msg, _, ping_flag = n_copy.events[0]
    assert cat == "yt_copyright_mirrored" and ping_flag is False
    assert "copie miroir automatiquement" not in msg
    assert "**YouTubeBlocked** : https://youtu.be/yt999" in msg
    assert "**Transfer.it** : https://transfer.it/t/AbCdEf12345X" in msg
    assert "**Gofile** : https://gofile.io/d/gfX" in msg
    assert "**Chat** : [TwChat:chats-2026-12/raz_test.json.gz]" in msg

    # 4. /api/jobs returns chat_gh_url and /api/rattrapage/orphans filters active/failed/download files
    zawa_dir = tmp_path / "replay" / "Zawa_Prod"
    zawa_dir.mkdir(parents=True, exist_ok=True)
    active_ts = zawa_dir / "live_seg1.ts"
    active_ts.write_bytes(b"ts")
    active_ts2 = zawa_dir / "live_other.ts"
    active_ts2.write_bytes(b"ts2")
    failed_mp4 = zawa_dir / "failed_vod.mp4"
    failed_mp4.write_bytes(b"mp4")
    dl_frag = zawa_dir / "vod_dl.f123.mp4"
    dl_frag.write_bytes(b"frag")
    real_orphan = zawa_dir / "real_orphan.mp4"
    real_orphan.write_bytes(b"orphan")

    db.upsert_live_status(
        "Zawa_Prod",
        is_live=True,
        phase="recording",
        active_files_json=json.dumps([str(active_ts)]),
    )
    db.enqueue({
        "streamer": "Zawa_Prod",
        "raw_title": "FailedVOD",
        "date_str": "20-12-2026",
        "opt_file": str(failed_mp4),
        "state": "failed",
    })
    db.enqueue({
        "streamer": "Zawa_Prod",
        "raw_title": "DLVOD",
        "date_str": "20-12-2026",
        "opt_file": str(zawa_dir / "vod_dl.mp4"),
        "state": "pending_download",
    })

    monkeypatch.delenv("WEB_ADMIN_PASSWORD", raising=False)
    app = create_app(config_path=cfg_path, env_path=env_path)
    client = TestClient(app)

    jobs_resp = client.get("/api/jobs").json()["jobs"]
    raz_job = next(j for j in jobs_resp if j["job_id"] == cj["job_id"])
    assert raz_job["chat_gh_url"] == (
        "https://github.com/SquircleUnderscore/twitch-chats/releases/download/"
        "chats-2026-12/raz_test.json.gz"
    )

    orphans = client.get("/api/rattrapage/orphans").json()["orphans"]
    orphan_names = [o["filename"] for o in orphans]
    assert orphan_names == ["real_orphan.mp4"]

    # Streamer visibility toggle via API
    assert client.put(
        "/api/streamers/Zawa_Prod",
        json={"include_in_general_playlist": False, "include_in_description": False},
    ).status_code == 200
    st_list = {s["name"]: s for s in client.get("/api/streamers").json()["streamers"]}
    assert st_list["Zawa_Prod"]["include_in_general_playlist"] is False
    assert st_list["Zawa_Prod"]["include_in_description"] is False

    # 5. capture.py uses --stream-segmented-duration and dropped deprecated flags
    capture_path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "twitch_dvr", "capture.py")
    with open(capture_path, "r", encoding="utf-8") as cf:
        capture_src = cf.read()
    assert "--stream-segmented-duration" in capture_src
    assert "--twitch-disable-ads" not in capture_src
    assert "--hls-duration" not in capture_src


def test_youtube_import_parsers_and_catalog_merge(tmp_path, monkeypatch):
    # Pure helper parsers
    assert parse_iso8601_duration("PT3H42M10S") == 3 * 3600 + 42 * 60 + 10
    assert parse_iso8601_duration("P1DT2M") == 86400 + 120
    assert parse_iso8601_duration("") == 0

    title, streamer, date_str = parse_youtube_title_metadata(
        "Super Live React | Zawa_Prod (19-12-2026)",
        published_at_iso="2026-12-19T23:00:00Z",
        known_streamers=["Zawa_Prod", "maobigschlong"],
    )
    assert title == "Super Live React"
    assert streamer == "Zawa_Prod"
    assert date_str == "19-12-2026"

    t2, s2, d2 = parse_youtube_title_metadata(
        "Ancien Live Sans Pipe",
        published_at_iso="2025-04-02T10:00:00Z",
        description="info\n02-04-2025\nzawa_prod\n[TwChat:chats-2025-04/zawa.json.gz]",
        known_streamers=["Zawa_Prod"],
    )
    assert t2 == "Ancien Live Sans Pipe"
    assert s2 == "Zawa_Prod"
    assert d2 == "02-04-2025"
    assert extract_chat_gh_ref("blabla [TwChat:chats-2025-04/zawa.json.gz]") == "chats-2025-04/zawa.json.gz"

    blocked, reason = evaluate_video_block_status(
        {"status": {"uploadStatus": "processed"}, "contentDetails": {"regionRestriction": {"blocked": ["FR", "US"]}}},
        block_countries=("FR",),
    )
    assert blocked is True and "FR" in reason
    ok_blk, _ = evaluate_video_block_status(
        {"status": {"uploadStatus": "processed"}, "contentDetails": {}},
        block_countries=("FR",),
    )
    assert ok_blk is False

    # Full importer test with mocked API
    cfg_path, env_path, root_dir = _make_test_env(tmp_path)
    cfg = load_config(cfg_path)
    cfg["general_playlist_id"] = "PLGEN"
    cfg["streamers"]["Zawa_Prod"]["playlist_id"] = "PLZAWA"
    cfg["streamers"]["Zawa_Prod"]["include_in_public_site"] = True
    cfg["streamers"]["missing_pl"] = {
        "playlist_id": "PL404",
        "base_image": "zawa.jpg",
        "text_color": "white",
        "enabled": True,
        "include_in_public_site": True,
    }
    cfg["streamers"]["maobigschlong"]["include_in_public_site"] = False
    save_config(cfg, cfg_path)
    cfg = load_config(cfg_path)

    db = DVRDatabase(str(root_dir))
    # Pre-seed an existing DVR mirror link that MUST be preserved by youtube_import
    db.upsert_vod_catalog({
        "yt_video_id": "vid_blk",
        "streamer": "Zawa_Prod",
        "title": "Blocked Live",
        "source": "dvr",
        "is_blocked": True,
        "buzzheavier_url": "https://buzzheavier.com/keepme",
        "gofile_url": "https://gofile.io/d/keepme",
        "mirrored_at": time.time() - 86400,
    })

    def fake_yt_api_get(url, secrets_path, token_path):
        if "playlistId=PL404" in url:
            raise urllib.error.HTTPError(url, 404, "Not Found", hdrs=None, fp=io.BytesIO(b"missing"))
        if "playlistId=PLZAWA" in url:
            return {
                "items": [
                    {"contentDetails": {"videoId": "vid_ok"}, "status": {"privacyStatus": "unlisted"}},
                    {"contentDetails": {"videoId": "vid_blk"}, "status": {"privacyStatus": "unlisted"}},
                ]
            }
        if "playlistId=PLGEN" in url:
            return {
                "items": [
                    {"contentDetails": {"videoId": "vid_ok"}, "status": {"privacyStatus": "unlisted"}},
                    {"contentDetails": {"videoId": "vid_mao"}, "status": {"privacyStatus": "unlisted"}},
                ]
            }
        if "/youtube/v3/videos" in url:
            return {
                "items": [
                    {
                        "id": "vid_ok",
                        "snippet": {
                            "title": "Chill Soiree Mario | Zawa_Prod (10-12-2026)",
                            "description": "hello [TwChat:chats-2026-12/ok.json.gz]",
                            "publishedAt": "2026-12-10T22:00:00Z",
                            "thumbnails": {"high": {"url": "https://i.ytimg.com/vi/vid_ok/hqdefault.jpg"}},
                        },
                        "contentDetails": {"duration": "PT2H00M00S"},
                        "status": {"privacyStatus": "unlisted", "uploadStatus": "processed"},
                    },
                    {
                        "id": "vid_blk",
                        "snippet": {
                            "title": "Blocked Live | Zawa_Prod (12-12-2026)",
                            "description": "desc",
                            "publishedAt": "2026-12-12T22:00:00Z",
                            "thumbnails": {"maxres": {"url": "https://i.ytimg.com/vi/vid_blk/maxresdefault.jpg"}},
                        },
                        "contentDetails": {
                            "duration": "PT4H00M00S",
                            "regionRestriction": {"blocked": ["FR", "BE"]},
                        },
                        "status": {"privacyStatus": "unlisted", "uploadStatus": "processed"},
                    },
                    {
                        "id": "vid_mao",
                        "snippet": {
                            "title": "Secret Stream | maobigschlong (15-12-2026)",
                            "description": "desc",
                            "publishedAt": "2026-12-15T22:00:00Z",
                            "thumbnails": {},
                        },
                        "contentDetails": {"duration": "PT1H00M00S"},
                        "status": {"privacyStatus": "unlisted", "uploadStatus": "processed"},
                    },
                ]
            }
        raise AssertionError(f"Unexpected URL: {url}")

    monkeypatch.setattr("twitch_dvr.youtube_import._yt_api_get", fake_yt_api_get)
    summary = import_youtube_catalog(cfg, db)
    assert summary["imported"] == 2
    assert summary["skipped_excluded"] == 1
    assert summary["playlists_ok"] == 2
    assert len(summary["playlists_failed"]) == 1
    assert summary["quota_units"] == 3

    assert db.get_vod("vid_mao") is None
    blk = db.get_vod("vid_blk")
    assert blk is not None
    assert blk["buzzheavier_url"] == "https://buzzheavier.com/keepme"
    assert blk["gofile_url"] == "https://gofile.io/d/keepme"
    assert blk["duration_seconds"] == 14400
    assert blk["is_blocked"] is True
    assert db.get_today_quota_summary()["used_units"] == 3


def test_public_app_filters_isolation_requests_and_admin_sync(tmp_path, monkeypatch):
    cfg_path, env_path, root_dir = _make_test_env(tmp_path)
    cfg = load_config(cfg_path)
    cfg["streamers"]["Zawa_Prod"]["include_in_public_site"] = True
    cfg["streamers"]["maobigschlong"]["include_in_public_site"] = False
    save_config(cfg, cfg_path)

    db = DVRDatabase(str(root_dir))
    now = time.time()
    db.upsert_vod_catalog({
        "yt_video_id": "pub_1",
        "streamer": "Zawa_Prod",
        "title": "Mario Kart Tournoi",
        "date_str": "15-12-2026",
        "published_at": now - 1000,
        "duration_seconds": 3600,
        "is_blocked": False,
        "chat_gh_ref": "chats-2026-12/zawa_1.json.gz",
    })
    db.upsert_vod_catalog({
        "yt_video_id": "pub_2",
        "streamer": "Zawa_Prod",
        "title": "Soiree Musique Bloquee",
        "date_str": "10-05-2025",
        "published_at": now - 86400 * 500,
        "duration_seconds": 7200,
        "is_blocked": True,
        "block_reason": "Bloque dans FR",
        "transferit_url": "https://transfer.it/t/OldTiLink123",
        "buzzheavier_url": "https://buzzheavier.com/abc",
        "mirrored_at": now - 86400 * 2,
    })
    db.upsert_vod_catalog({
        "yt_video_id": "priv_mao",
        "streamer": "maobigschlong",
        "title": "Cache Public",
        "date_str": "16-12-2026",
        "published_at": now - 500,
        "duration_seconds": 1800,
        "is_blocked": False,
    })

    fake_notifier = FakeNotifier()
    pub_app = create_public_app(config_path=cfg_path, env_path=env_path, notifier=fake_notifier)
    pub_client = TestClient(pub_app, client=("127.0.0.1", 50000))

    meta = pub_client.get("/api/public/meta").json()
    assert meta["total_vods"] == 2
    assert meta["blocked_vods"] == 1
    assert all(s["name"] != "maobigschlong" for s in meta["streamers"])
    assert "2026" in meta["available_years"] and "2025" in meta["available_years"]

    # Explicit query for hidden streamer returns empty list
    assert pub_client.get("/api/public/vods?streamer=maobigschlong").json()["total"] == 0

    # Multi-word search & chat URL
    search_res = pub_client.get("/api/public/vods?q=mario+tournoi").json()
    assert search_res["total"] == 1
    item = search_res["items"][0]
    assert item["yt_video_id"] == "pub_1"
    assert "releases/download/chats-2026-12/zawa_1.json.gz" in item["chat_gh_url"]

    # Status / year / sort filters
    assert pub_client.get("/api/public/vods?status=blocked").json()["items"][0]["yt_video_id"] == "pub_2"
    assert pub_client.get("/api/public/vods?year=2025").json()["items"][0]["yt_video_id"] == "pub_2"
    assert pub_client.get("/api/public/vods?sort=longest").json()["items"][0]["yt_video_id"] == "pub_2"
    assert pub_client.get("/api/public/vods?sort=oldest").json()["items"][0]["yt_video_id"] == "pub_2"

    # Mirror countdown present
    blk_item = pub_client.get("/api/public/vods?status=blocked").json()["items"][0]
    assert blk_item["transferit_days_left"] > 80
    assert blk_item["buzzheavier_days_left"] > 50

    # Requests: hidden & unknown -> 404
    assert pub_client.post("/api/public/request", json={"yt_video_id": "priv_mao"}).status_code == 404
    assert pub_client.post("/api/public/request", json={"yt_video_id": "does_not_exist"}).status_code == 404

    # Valid request creates row and triggers Discord ping=True
    r1 = pub_client.post(
        "/api/public/request",
        json={"yt_video_id": "pub_2", "reason": "mirror_expired", "message": "Lien mort merci"},
        headers={"X-Forwarded-For": "10.0.0.5"},
    )
    assert r1.status_code == 200 and r1.json()["status"] == "ok"
    assert len(fake_notifier.events) == 1
    assert fake_notifier.events[0][0] == "public_vod_request"
    assert fake_notifier.events[0][4] is True  # ping=True

    # Dedup repeat request for same video
    r_dup = pub_client.post(
        "/api/public/request",
        json={"yt_video_id": "pub_2", "reason": "mirror_expired"},
        headers={"X-Forwarded-For": "10.0.0.6"},
    )
    assert r_dup.status_code == 200 and r_dup.json()["status"] == "already_requested"

    # Per-IP rate limit (3 per hour max)
    db.upsert_vod_catalog({"yt_video_id": "pub_3", "streamer": "Zawa_Prod", "title": "V3", "published_at": now})
    db.upsert_vod_catalog({"yt_video_id": "pub_4", "streamer": "Zawa_Prod", "title": "V4", "published_at": now})
    db.upsert_vod_catalog({"yt_video_id": "pub_5", "streamer": "Zawa_Prod", "title": "V5", "published_at": now})
    assert pub_client.post("/api/public/request", json={"yt_video_id": "pub_3"}, headers={"X-Forwarded-For": "10.0.0.5"}).status_code == 200
    assert pub_client.post("/api/public/request", json={"yt_video_id": "pub_4"}, headers={"X-Forwarded-For": "10.0.0.5"}).status_code == 200
    assert pub_client.post("/api/public/request", json={"yt_video_id": "pub_5"}, headers={"X-Forwarded-For": "10.0.0.5"}).status_code == 429

    # Admin API integration
    monkeypatch.delenv("WEB_ADMIN_PASSWORD", raising=False)
    admin_app = create_app(config_path=cfg_path, env_path=env_path)
    admin_client = TestClient(admin_app)

    reqs = admin_client.get("/api/requests?status=open").json()
    assert reqs["open_count"] == 3
    req_id = next(r["id"] for r in reqs["requests"] if r["yt_video_id"] == "pub_2")

    # Update mirrors manually
    upd = admin_client.put(
        "/api/catalog/pub_2/mirrors",
        json={"transferit_url": "https://transfer.it/t/NewTiLink123", "gofile_url": "https://gofile.io/d/newgf"},
    )
    assert upd.status_code == 200
    assert db.get_vod("pub_2")["transferit_url"] == "https://transfer.it/t/NewTiLink123"
    assert db.get_vod("pub_2")["gofile_url"] == "https://gofile.io/d/newgf"

    # Resolve request
    assert admin_client.post(f"/api/requests/{req_id}/resolve").status_code == 200
    assert admin_client.get("/api/requests?status=open").json()["open_count"] == 2

    # include_in_public_site toggle persists and removes streamer from catalog when disabled
    assert admin_client.put("/api/streamers/Zawa_Prod", json={"include_in_public_site": False}).status_code == 200
    assert db.get_vod("pub_1") is None
    st_map = {s["name"]: s for s in admin_client.get("/api/streamers").json()["streamers"]}
    assert st_map["Zawa_Prod"]["include_in_public_site"] is False


def test_catalog_export_and_github_publish(tmp_path, monkeypatch):
    import base64

    cfg_path, env_path, root_dir = _make_test_env(tmp_path)
    cfg = load_config(cfg_path)
    cfg["streamers"]["Zawa_Prod"]["include_in_public_site"] = True
    cfg["streamers"]["maobigschlong"]["include_in_public_site"] = False
    cfg["publish_catalog_to_github"] = True
    cfg["github_catalog_path"] = "web/public/catalog.json"
    save_config(cfg, cfg_path)
    cfg = load_config(cfg_path)

    db = DVRDatabase(str(root_dir))
    now = time.time()
    db.upsert_vod_catalog({
        "yt_video_id": "exp_1",
        "streamer": "Zawa_Prod",
        "title": "Public Export VOD",
        "date_str": "20-12-2026",
        "published_at": now,
        "duration_seconds": 3600,
        "is_blocked": True,
        "block_reason": "Bloque FR",
        "transferit_url": "https://transfer.it/t/ExportTi1234",
        "buzzheavier_url": "https://buzzheavier.com/xyz",
        "gofile_url": "https://gofile.io/d/xyz",
        "mirrored_at": now,
        "chat_gh_ref": "chats-2026-12/exp_1.json.gz",
    })
    db.upsert_vod_catalog({
        "yt_video_id": "exp_mao",
        "streamer": "maobigschlong",
        "title": "Hidden Export VOD",
        "published_at": now,
    })

    payload = build_public_catalog_payload(cfg, db)
    assert len(payload["vods"]) == 1
    assert payload["vods"][0]["yt_video_id"] == "exp_1"
    assert payload["vods"][0]["transferit_url"] == "https://transfer.it/t/ExportTi1234"
    assert "releases/download/chats-2026-12/exp_1.json.gz" in payload["vods"][0]["chat_gh_url"]
    assert all(s["name"] != "maobigschlong" for s in payload["streamers"])
    raw_dump = json.dumps(payload)
    assert "maobigschlong" not in raw_dump
    assert str(root_dir) not in raw_dump

    # Test /catalog.json and /api/request alias on public app
    fake_notifier = FakeNotifier()
    pub_app = create_public_app(config_path=cfg_path, env_path=env_path, notifier=fake_notifier)
    pub_client = TestClient(pub_app, client=("127.0.0.1", 50000))
    cat_resp = pub_client.get("/catalog.json")
    assert cat_resp.status_code == 200
    assert len(cat_resp.json()["vods"]) == 1
    assert cat_resp.json()["open_request_ids"] == []
    req_resp = pub_client.post(
        "/api/request",
        json={"yt_video_id": "exp_1", "reason": "mirror_expired", "message": "alias test"},
    )
    assert req_resp.status_code == 200
    assert req_resp.json()["status"] == "ok"
    assert len(fake_notifier.events) == 1
    assert pub_client.get("/catalog.json").json()["open_request_ids"] == ["exp_1"]
    reqs_open = db.list_vod_requests(status="open")
    assert len(reqs_open) == 1
    assert db.delete_vod_request(reqs_open[0]["id"]) is True
    assert pub_client.get("/catalog.json").json()["open_request_ids"] == []

    # Mock GitHub Contents API: 1) create (404 -> PUT), 2) unchanged (same hash -> no PUT), 3) update (new VOD -> PUT with sha)
    remote_store = {"sha": None, "content": None}
    put_calls = []

    def fake_urlopen(req, timeout=20):
        method = req.get_method()
        if method == "GET":
            if remote_store["content"] is None:
                raise urllib.error.HTTPError(req.full_url, 404, "Not Found", hdrs=None, fp=io.BytesIO(b""))
            return FakeResp({
                "sha": remote_store["sha"],
                "content": base64.b64encode(remote_store["content"]).decode("ascii"),
            })
        if method == "PUT":
            body = json.loads(req.data.decode("utf-8"))
            put_calls.append(body)
            remote_store["sha"] = f"sha_{len(put_calls)}"
            remote_store["content"] = base64.b64decode(body["content"])
            return FakeResp({"content": {"sha": remote_store["sha"]}})
        raise AssertionError(f"Unexpected method {method}")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)

    r1 = publish_catalog_to_github(cfg, db, token="fake_tok")
    assert r1["status"] == "published"
    assert len(put_calls) == 1
    assert "sha" not in put_calls[0]

    # Same data (only generated_at changes) -> unchanged, no new PUT
    r2 = publish_catalog_to_github(cfg, db, token="fake_tok")
    assert r2["status"] == "unchanged"
    assert len(put_calls) == 1

    # Add a new VOD -> PUT with existing sha
    db.upsert_vod_catalog({
        "yt_video_id": "exp_2",
        "streamer": "Zawa_Prod",
        "title": "Second Public VOD",
        "published_at": now + 10,
    })
    r3 = publish_catalog_to_github(cfg, db, token="fake_tok")
    assert r3["status"] == "published"
    assert len(put_calls) == 2
    assert put_calls[1]["sha"] == "sha_1"


def test_security_hardening(tmp_path, monkeypatch):
    from twitch_dvr.utils import sanitize_discord_text, sanitize_filename

    # 1. Filename & Discord sanitization
    assert ";" not in sanitize_filename("title;type=text/html,extra")
    assert "," not in sanitize_filename("title;type=text/html,extra")
    cleaned_disc = sanitize_discord_text("hello @everyone [click](https://evil.example) ```code```\nline2")
    assert "@everyone" not in cleaned_disc
    assert "[click]" not in cleaned_disc
    assert "```" not in cleaned_disc
    assert "\n" not in cleaned_disc

    # 2. app.js has no inline dynamic onclick interpolations
    app_js_path = os.path.join(
        os.path.dirname(os.path.dirname(__file__)), "twitch_dvr", "web", "static", "app.js"
    )
    with open(app_js_path, "r", encoding="utf-8") as f:
        app_js = f.read()
    assert 'onclick="openMirrorModal(' not in app_js
    assert 'onclick="enqueueOrphan(' not in app_js
    assert "&#39;" in app_js

    # 3. Admin panel CSRF, docs disabled, URL validation, symlink protection, security headers
    cfg_path, env_path, root_dir = _make_test_env(tmp_path)
    monkeypatch.delenv("WEB_ADMIN_PASSWORD", raising=False)
    db = DVRDatabase(str(root_dir))
    db.upsert_vod_catalog({
        "yt_video_id": "sec_1",
        "streamer": "Zawa_Prod",
        "title": "Sec VOD",
        "published_at": time.time(),
    })
    admin_app = create_app(config_path=cfg_path, env_path=env_path)
    admin_client = TestClient(admin_app)

    res_health = admin_client.get("/api/health")
    assert res_health.status_code == 200
    assert res_health.headers.get("X-Frame-Options") == "DENY"
    assert res_health.headers.get("X-Content-Type-Options") == "nosniff"
    assert admin_client.get("/api/docs").status_code == 404

    assert admin_client.post(
        "/api/rattrapage/twitch-vod",
        json={"streamer": "Zawa_Prod", "vod_url": "https://www.twitch.tv/videos/123456"},
        headers={"Origin": "https://evil.example"},
    ).status_code == 403
    assert admin_client.post(
        "/api/rattrapage/twitch-vod",
        json={"streamer": "Zawa_Prod", "vod_url": "https://www.twitch.tv/videos/123456"},
        headers={"Sec-Fetch-Site": "cross-site"},
    ).status_code == 403
    assert admin_client.post(
        "/api/rattrapage/twitch-vod",
        json={"streamer": "Zawa_Prod", "vod_url": "http://127.0.0.1:8090/"},
    ).status_code == 400
    assert admin_client.post(
        "/api/rattrapage/twitch-vod",
        json={"streamer": "Zawa_Prod", "vod_url": "https://evil.example/v/1"},
    ).status_code == 400
    assert admin_client.post(
        "/api/rattrapage/twitch-vod",
        json={"streamer": "Zawa_Prod", "vod_url": "https://www.twitch.tv/videos/123456"},
        headers={"Origin": "http://testserver"},
    ).status_code == 200

    assert admin_client.put(
        "/api/catalog/sec_1/mirrors",
        json={"transferit_url": "https://evil.example/x"},
    ).status_code == 400
    assert admin_client.put(
        "/api/catalog/sec_1/mirrors",
        json={"buzzheavier_url": "https://evil.example/x"},
    ).status_code == 400
    assert admin_client.put(
        "/api/catalog/sec_1/mirrors",
        json={"transferit_url": "https://transfer.it/t/ValidLink123", "gofile_url": "https://gofile.io/d/xyz"},
    ).status_code == 200

    # Symlink escape rejected
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"secret")
    zawa_dir = tmp_path / "replay" / "Zawa_Prod"
    zawa_dir.mkdir(parents=True, exist_ok=True)
    link_path = zawa_dir / "escape.mp4"
    os.symlink(str(outside), str(link_path))
    assert admin_client.post(
        "/api/rattrapage/enqueue-local",
        json={"streamer": "Zawa_Prod", "file_path": str(link_path)},
    ).status_code == 400

    # 4. Public server: headers, cross-origin rejection, XFF spoofing blocked
    now = time.time()
    for vid in ("sp_1", "sp_2", "sp_3", "sp_4"):
        db.upsert_vod_catalog({"yt_video_id": vid, "streamer": "Zawa_Prod", "title": vid, "published_at": now})
    pub_app = create_public_app(config_path=cfg_path, env_path=env_path, notifier=FakeNotifier())
    pub_ext = TestClient(pub_app, client=("203.0.113.9", 50000))

    p_health = pub_ext.get("/api/health")
    assert p_health.headers.get("X-Frame-Options") == "DENY"
    assert p_health.headers.get("X-Content-Type-Options") == "nosniff"
    assert pub_ext.post(
        "/api/request",
        json={"yt_video_id": "sp_1"},
        headers={"Origin": "https://evil.example"},
    ).status_code == 403

    assert pub_ext.post("/api/request", json={"yt_video_id": "sp_1"}, headers={"X-Forwarded-For": "1.1.1.1"}).status_code == 200
    assert pub_ext.post("/api/request", json={"yt_video_id": "sp_2"}, headers={"X-Forwarded-For": "2.2.2.2"}).status_code == 200
    assert pub_ext.post("/api/request", json={"yt_video_id": "sp_3"}, headers={"X-Forwarded-For": "3.3.3.3"}).status_code == 200
    assert pub_ext.post("/api/request", json={"yt_video_id": "sp_4"}, headers={"X-Forwarded-For": "4.4.4.4"}).status_code == 429


def test_kick_streamer_detection_isolation_and_description(tmp_path, monkeypatch):
    import threading
    from twitch_dvr.twitch_api import LiveMonitor, check_kick_live_streamlink

    # 1. check_kick_live_streamlink: live, offline, error
    def fake_run_live(cmd, capture_output=True, text=True, timeout=20):
        assert "--webbrowser=false" in cmd
        assert cmd[-1] == "https://kick.com/maobigchelong"
        payload = {
            "metadata": {"id": 42, "title": "Kick Test", "category": "Just Chatting"},
            "streams": {"best": {"url": "https://example.com/a.m3u8"}},
        }
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(payload), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run_live)
    st_live = check_kick_live_streamlink("maobigchelong", "/home/squircle/.local/bin/streamlink")
    assert st_live["is_live"] is True
    assert st_live["title"] == "Kick Test"
    assert st_live["game_name"] == "Just Chatting"
    assert st_live["stream_id"] == "42"

    def fake_run_off(cmd, capture_output=True, text=True, timeout=20):
        return subprocess.CompletedProcess(
            cmd, 1,
            stdout=json.dumps({"error": "No playable streams found on this URL: https://kick.com/maobigchelong"}),
            stderr="",
        )

    monkeypatch.setattr(subprocess, "run", fake_run_off)
    st_off = check_kick_live_streamlink("maobigchelong", "/home/squircle/.local/bin/streamlink")
    assert st_off["is_live"] is False

    def fake_run_err(cmd, capture_output=True, text=True, timeout=20):
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="404 Client Error: Not Found")

    monkeypatch.setattr(subprocess, "run", fake_run_err)
    assert check_kick_live_streamlink("maobigchelong", "/home/squircle/.local/bin/streamlink") is None

    # 2. LiveMonitor routes Twitch & Kick separately (Kick never passed to Twitch)
    cfg_path, env_path, root_dir = _make_test_env(tmp_path)
    cfg = load_config(cfg_path)
    cfg["streamers"]["maobigschlong"]["include_in_general_playlist"] = False
    cfg["streamers"]["maobigschlong"]["include_in_description"] = False
    cfg["streamers"]["maobigschlong"]["include_in_public_site"] = False
    cfg["streamers"]["maobigchelong"] = {
        "platform": "kick",
        "playlist_id": "PL_MAO",
        "base_image": "mao.jpg",
        "text_color": "#FF4DA6",
        "bg_darken": 0.0,
        "include_in_general_playlist": False,
        "include_in_description": False,
        "include_in_public_site": False,
        "enabled": True,
    }
    save_config(cfg, cfg_path)
    cfg_store = ConfigStore(cfg_path)
    db = DVRDatabase(str(root_dir))
    lm = LiveMonitor(
        ["Zawa_Prod", "maobigchelong"],
        "/home/squircle/.local/bin/streamlink",
        25,
        threading.Event(),
        FakeNotifier(),
        config_store=cfg_store,
        db=db,
    )
    tw_list, kick_list = lm._split_streamers_by_platform(["Zawa_Prod", "maobigchelong"], cfg_store.get())
    assert tw_list == ["Zawa_Prod"]
    assert kick_list == ["maobigchelong"]

    # 3. Description & public catalog isolation for Kick maobigchelong
    cfg = load_config(cfg_path)
    kick_desc = build_youtube_description(cfg, "Kick Live", "maobigchelong", "20-12-2026", [], None)
    assert "flux Kick" in kick_desc
    assert "script de R1" not in kick_desc
    assert "# Playlists :" not in kick_desc
    assert "PL_GEN" not in kick_desc
    assert "PL_MAO" not in kick_desc

    zawa_desc = build_youtube_description(cfg, "Zawa Live", "Zawa_Prod", "20-12-2026", [], None)
    assert "PL_MAO" not in zawa_desc

    db.upsert_vod_catalog({
        "yt_video_id": "kick_hidden_1",
        "streamer": "maobigchelong",
        "title": "Hidden Kick VOD",
        "published_at": time.time(),
    })
    pub_payload = build_public_catalog_payload(cfg, db)
    assert "maobigchelong" not in json.dumps(pub_payload).lower()

    # 4. Admin API platform field + validation
    monkeypatch.delenv("WEB_ADMIN_PASSWORD", raising=False)
    admin_app = create_app(config_path=cfg_path, env_path=env_path)
    client = TestClient(admin_app)
    s_map = {s["name"]: s for s in client.get("/api/streamers").json()["streamers"]}
    assert s_map["maobigchelong"]["platform"] == "kick"
    assert s_map["Zawa_Prod"]["platform"] == "twitch"

    assert client.post("/api/streamers", json={"name": "bad_plat", "platform": "youtube"}).status_code == 400
    assert client.post("/api/streamers", json={"name": "kick-user", "platform": "kick"}).status_code == 200
    s_map2 = {s["name"]: s for s in client.get("/api/streamers").json()["streamers"]}
    assert s_map2["kick-user"]["platform"] == "kick"


def test_low_priority_quota_granular_options_opt_in_and_categories(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from twitch_dvr.catalog_export import build_public_catalog_payload
    from twitch_dvr.public.app import create_public_app
    from twitch_dvr.utils import extract_categories_from_chapters
    from twitch_dvr.worker import (
        _finalize_uploaded_job,
        _handle_copyright_check,
        _handle_upload,
        _job_priority_rank,
        evaluate_low_priority_upload,
        resolve_job_options,
    )
    from twitch_dvr.youtube_import import extract_categories_from_description

    cfg_path, env_path, root_dir = _make_test_env(tmp_path)
    cfg = load_config(cfg_path)
    cfg["low_priority_window_start_hour"] = 5
    cfg["low_priority_safety_margin_units"] = 200
    cfg["low_priority_reserve_units"] = 6500
    cfg["streamers"]["maobigschlong"].update({
        "upload_priority": "low",
        "include_in_general_playlist": False,
        "include_in_description": False,
        "public_visibility": "opt_in",
        "include_in_public_site": True,
    })
    cfg["streamers"]["maobigchelong"] = {
        "platform": "kick",
        "playlist_id": "PL_MAO",
        "base_image": "mao.jpg",
        "text_color": "#FF4DA6",
        "bg_darken": 0.0,
        "upload_priority": "low",
        "include_in_general_playlist": False,
        "include_in_description": False,
        "public_visibility": "opt_in",
        "include_in_public_site": True,
        "public_display_name": "maobigschlong",
        "enabled": True,
    }
    save_config(cfg, cfg_path)
    cfg = load_config(cfg_path)
    db = DVRDatabase(root_dir)
    notifier = FakeNotifier()

    # 1. Category extraction from chapters & descriptions
    chaps = [
        "00:00 [Just Chatting] Intro",
        "01:15:00 [ELDEN RING] Boss fight",
        "02:30:00 [Just Chatting] Debrief",
    ]
    assert extract_categories_from_chapters(chaps) == ["Just Chatting", "ELDEN RING"]
    desc = build_youtube_description(cfg, "Test", "Zawa_Prod", "21-12-2026", chaps[:1])
    assert "Catégorie : Just Chatting" in desc
    assert extract_categories_from_description(desc) == ["Just Chatting"]
    assert extract_categories_from_description("\n".join(chaps)) == ["Just Chatting", "ELDEN RING"]

    # 2. Low-priority deferral logic (evening vs pre-reset window vs post-reset leftover vs priority active)
    mao_job = {
        "job_id": "mao_lp_1",
        "streamer": "maobigschlong",
        "raw_title": "Late Mao",
        "date_str": "21-12-2026",
        "state": "pending_upload",
        "thumb_file": "t.jpg",
        "created_at": datetime(2026, 12, 21, 20, 0, tzinfo=timezone.utc).timestamp(),
    }
    db.enqueue(mao_job)
    eff_mao = resolve_job_options(mao_job, cfg)
    assert eff_mao["upload_priority"] == "low"

    # Priority ordering rank
    zawa_job = {"streamer": "Zawa_Prod", "state": "pending_upload"}
    assert _job_priority_rank(zawa_job, cfg) < _job_priority_rank(mao_job, cfg)

    # Evening (21:00 UTC) -> defer until pre-reset window
    act, until_ts, reason = evaluate_low_priority_upload(
        mao_job, cfg, db, eff_mao, now_utc=datetime(2026, 12, 21, 21, 0, tzinfo=timezone.utc)
    )
    assert act == "defer" and "fenêtre" in reason.lower() and until_ts is not None

    # Inside pre-reset window (05:30 local = 04:30 UTC in CET / check using local timezone)
    local_tz = datetime.now().astimezone().tzinfo
    q_now = db.get_today_quota_summary(now_utc=datetime(2026, 12, 21, 21, 0, tzinfo=timezone.utc))
    next_reset_local = datetime.fromtimestamp(q_now["next_reset_ts"], tz=local_tz)
    inside_window = next_reset_local.replace(hour=6, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    act, _, _ = evaluate_low_priority_upload(mao_job, cfg, db, eff_mao, now_utc=inside_window)
    assert act == "proceed"

    # Inside window but quota too low -> defer past reset
    db.record_quota_usage(8500, "video_upload", streamer="Zawa_Prod")
    act, until_ts, reason = evaluate_low_priority_upload(mao_job, cfg, db, eff_mao, now_utc=inside_window)
    assert act == "defer" and "quota" in reason.lower() and until_ts > q_now["next_reset_ts"]

    # Post-reset leftover job with plenty of quota remaining (reserve >= 6500) -> proceed
    post_reset = (next_reset_local.replace(hour=10, minute=0, second=0, microsecond=0)).astimezone(timezone.utc)
    act, _, _ = evaluate_low_priority_upload(mao_job, cfg, db, eff_mao, now_utc=post_reset)
    assert act == "proceed"

    # Active high-priority streamer live -> defer
    db.upsert_live_status("Zawa_Prod", is_live=True, phase="recording")
    with db._connect() as conn:
        conn.execute("UPDATE live_status SET updated_at = ? WHERE streamer = 'Zawa_Prod'", (post_reset.timestamp(),))
    act, _, reason = evaluate_low_priority_upload(mao_job, cfg, db, eff_mao, now_utc=post_reset)
    assert act == "defer" and "Zawa_Prod" in reason
    db.upsert_live_status("Zawa_Prod", is_live=False, phase="idle")

    # Manual force_upload_now bypasses deferral
    db.force_upload_now("mao_lp_1")
    mao_forced = db.get_job("mao_lp_1")
    assert mao_forced["bypass_priority_defer"] is True
    assert evaluate_low_priority_upload(mao_forced, cfg, db, eff_mao, now_utc=datetime(2026, 12, 21, 21, 0, tzinfo=timezone.utc))[0] == "proceed"

    # 3. Granular options: mirror-only (1 target: gofile), local-only (keeps mp4), always-mirror
    mp4_mo = tmp_path / "mirror_only.mp4"
    mp4_mo.write_bytes(b"mp4data")
    mo_job = {
        "job_id": "mo_1",
        "streamer": "maobigschlong",
        "raw_title": "No YT Mirror Only",
        "date_str": "21-12-2026",
        "opt_file": str(mp4_mo),
        "state": "pending_upload",
        "categories": ["Cinéma"],
        "overrides": {
            "upload_to_youtube": False,
            "mirror_mode": "always",
            "mirror_transferit": False,
            "mirror_gofile": True,
        },
    }
    db.enqueue(mo_job)
    seen_targets = []
    def fake_upload_mirrors(*a, **k):
        seen_targets.append(k.get("targets"))
        return {"transferit": None, "gofile": "https://gofile.io/d/onlygf", "errors": {}}
    monkeypatch.setattr("twitch_dvr.worker.upload_to_mirrors", fake_upload_mirrors)
    _handle_upload(mo_job, cfg, db, notifier)
    assert seen_targets == [("gofile",)]
    assert db.get_job("mo_1")["state"] == "done"
    assert not mp4_mo.exists()
    assert db.get_vod("mirror_mo_1")["gofile_url"] == "https://gofile.io/d/onlygf"
    assert db.get_vod("mirror_mo_1")["categories"] == ["Cinéma"]

    # Local-only keeps .mp4 on disk!
    mp4_lo = tmp_path / "local_only.mp4"
    mp4_lo.write_bytes(b"localmp4")
    lo_job = {
        "job_id": "lo_1",
        "streamer": "Zawa_Prod",
        "raw_title": "Local Keep",
        "date_str": "21-12-2026",
        "opt_file": str(mp4_lo),
        "state": "pending_upload",
        "overrides": {"upload_to_youtube": False, "mirror_mode": "never"},
    }
    db.enqueue(lo_job)
    _handle_upload(lo_job, cfg, db, notifier)
    assert db.get_job("lo_1")["state"] == "done"
    assert mp4_lo.exists()

    # Always-mirror + YouTube: uploads mirrors immediately, skips duplicate upload on copyright block
    mp4_am = tmp_path / "always_m.mp4"
    mp4_am.write_bytes(b"amdata")
    am_job = {
        "job_id": "am_1",
        "streamer": "Zawa_Prod",
        "raw_title": "Always Mirror",
        "date_str": "21-12-2026",
        "opt_file": str(mp4_am),
        "state": "pending_copyright_check",
        "overrides": {"mirror_mode": "always", "mirror_transferit": True, "mirror_gofile": True},
    }
    db.enqueue(am_job)
    _finalize_uploaded_job(
        am_job, cfg, db, notifier, "ytAM123", None, str(mp4_am), "", "", "",
        eff=resolve_job_options(am_job, cfg),
    )
    saved_am = db.get_job("am_1")
    assert saved_am["already_mirrored"] is True
    assert not mp4_am.exists()
    call_count_before = len(seen_targets)
    monkeypatch.setattr("twitch_dvr.worker.check_youtube_video_status", lambda *a, **k: ("blocked", "Bloque FR"))
    _handle_copyright_check(saved_am, cfg, db, notifier)
    assert len(seen_targets) == call_count_before  # no duplicate mirror upload!
    assert db.get_job("am_1")["state"] == "done"

    # 4. Opt-in grouping (maobigschlong + maobigchelong) + category filter in catalog_export & public API
    now_ts = time.time()
    db.upsert_vod_catalog({
        "yt_video_id": "pub_z_1",
        "streamer": "Zawa_Prod",
        "title": "Elden Run",
        "published_at": now_ts,
        "categories": ["Elden Ring"],
    })
    db.upsert_vod_catalog({
        "yt_video_id": "pub_mao_tw",
        "streamer": "maobigschlong",
        "title": "Mao Twitch",
        "published_at": now_ts - 10,
        "categories": ["Just Chatting"],
    })
    db.upsert_vod_catalog({
        "yt_video_id": "pub_mao_kick",
        "streamer": "maobigchelong",
        "title": "Mao Kick",
        "published_at": now_ts - 20,
        "categories": ["Cinéma"],
    })

    cat_payload = build_public_catalog_payload(cfg, db)
    s_by_name = {s["name"]: s for s in cat_payload["streamers"]}
    assert "maobigchelong" not in s_by_name
    assert s_by_name["maobigschlong"]["default_visible"] is False
    assert s_by_name["maobigschlong"]["vod_count"] == 3  # mo_1 + pub_mao_tw + pub_mao_kick
    assert s_by_name["Zawa_Prod"]["default_visible"] is True

    pub_app = create_public_app(config_path=cfg_path, env_path=env_path, notifier=notifier)
    pub_client = TestClient(pub_app, client=("127.0.0.1", 50000))
    # Default view hides opt_in Mao
    def_vods = pub_client.get("/api/public/vods").json()
    assert all(v["streamer"] != "maobigschlong" for v in def_vods["items"])
    # Selecting maobigschlong returns both Twitch + Kick grouped under maobigschlong
    mao_vods = pub_client.get("/api/public/vods?streamer=maobigschlong").json()
    assert mao_vods["total"] == 3
    # Unicode category filter works
    cin_vods = pub_client.get("/api/public/vods?streamer=maobigschlong&category=Cin%C3%A9ma").json()
    assert cin_vods["total"] == 2  # mo_1 + pub_mao_kick
    # Admin API force-upload & settings
    monkeypatch.delenv("WEB_ADMIN_PASSWORD", raising=False)
    admin_app = create_app(config_path=cfg_path, env_path=env_path)
    admin_client = TestClient(admin_app)
    s_upd = admin_client.put("/api/settings", json={"low_priority_window_start_hour": 4, "low_priority_reserve_units": 6000})
    assert s_upd.status_code == 200 and s_upd.json()["settings"]["low_priority_window_start_hour"] == 4
    r_ov = admin_client.post(
        "/api/rattrapage/twitch-vod",
        json={
            "streamer": "maobigchelong",
            "vod_url": "https://kick.com/maobigchelong/videos/abc-123",
            "overrides": {"upload_to_youtube": False, "mirror_mode": "always", "mirror_gofile": True},
        },
    )
    assert r_ov.status_code == 200
    assert r_ov.json()["job"]["overrides"]["upload_to_youtube"] is False
