import subprocess
import time
import threading
import os
import logging
from logging.handlers import RotatingFileHandler
import socket
from datetime import datetime
import urllib.request
import urllib.parse
import urllib.error
import json
import gzip
import re
import textwrap
import unicodedata
import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageFilter, ImageOps

# Configuration
ROOT_DIR = ""
STREAMLINK_PATH = ""
FFMPEG_PATH = ""

YOUTUBE_UPLOADER_PATH = ""
YT_SECRETS_PATH = ""
YT_TOKEN_PATH = ""

GENERAL_PLAYLIST_ID = "PLZ9GAjmmch538fjAwNP41lIPD90Ks5aty"

GITHUB_CHAT_REPO = ""
GITHUB_TOKEN = ""
ENABLE_VTT_CAPTIONS = True

STREAMERS = {
    "Zawa_Prod": {
        "playlist_id": "PLZ9GAjmmch51bh_ERWgWd-m0wBbJxRp1W",
        "base_image": "./img/zawa.jpg",
        "text_color": "yellow"
    },
    "Cass_Andre": {
        "playlist_id": "PLZ9GAjmmch508c3bnFPWrZRVxqJwpIRYn",
        "base_image": "./img/cass.jpg",
        "text_color": "yellow"
    },
    "Wissam_Xelka": {
        "playlist_id": "PLZ9GAjmmch513hqGFkXmXR75dfZLrsW8t",
        "base_image": "./img/wiwi.jpg",
        "text_color": "yellow"
    },
    "Mouffette_": {
        "playlist_id": "PLZ9GAjmmch52-amPwOC_piY9at5SNd4VU",
        "base_image": "./img/mouffette.jpg",
        "text_color": "yellow"
    },
    "iliesomg": {
        "playlist_id": "PLZ9GAjmmch51_XH9eJWjzOSP_n5nspzn-",
        "base_image": "./img/ilies.jpg",
        "text_color": "yellow"
    },
    "raz404": {
        "playlist_id": "PLZ9GAjmmch52kGwtLv7z3bavMBXTnUa6D",
        "base_image": "./img/raz.jpg",
        "text_color": "yellow"
    },
    "tobi_lofi": {
        "playlist_id": "PLMbOB5cjYOBE",
        "base_image": "./img/tobi.jpg",
        "text_color": "yellow"
    }
}

os.makedirs(ROOT_DIR, exist_ok=True)
shutdown_event = threading.Event()

log_handler = RotatingFileHandler(
    os.path.join(ROOT_DIR, "recorder.log"), maxBytes=10*1024*1024, backupCount=5
)
logging.basicConfig(
    level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s',
    handlers=[log_handler, logging.StreamHandler()]
)

def remove_accents(input_str):
    nfkd_form = unicodedata.normalize('NFKD', input_str)
    return u"".join([c for c in nfkd_form if not unicodedata.combining(c)])

def sanitize_filename(name):
    clean = re.sub(r'[\\/*?:"<>|]', "", name)
    clean = clean.replace('\n', ' ').replace('\r', '').strip()
    return re.sub(r'\s+', ' ', clean)[:100]

def check_is_live(streamer):
    cmd = [STREAMLINK_PATH, f"twitch.tv/{streamer}", "best", "--stream-url"]
    try:
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        return result.returncode == 0
    except subprocess.TimeoutExpired:
        return False

def get_stream_title(streamer):
    url = 'https://gql.twitch.tv/gql'
    headers = {'Client-ID': 'kimne78kx3ncx6brgo4mv6wki5h1ko'}
    query = {"query": f'query {{ user(login: "{streamer.lower()}") {{ stream {{ title }} }} }}'}
    data = json.dumps(query).encode('utf-8')
    
    for _ in range(3):
        try:
            req = urllib.request.Request(url, data=data, headers=headers)
            with urllib.request.urlopen(req, timeout=5) as response:
                res = json.loads(response.read().decode('utf-8'))
                stream_data = res.get('data', {}).get('user', {}).get('stream')
                if stream_data and stream_data.get('title'):
                    return stream_data['title']
        except Exception:
            pass
        if shutdown_event.wait(10): break
        
    return "Live"

def get_video_duration(video_path):
    cmd = [FFMPEG_PATH.replace('ffmpeg', 'ffprobe'), "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", video_path]
    try:
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return float(result.stdout.strip())
    except: return 3600.0

def extract_frame(video_path, time_sec, output_img):
    cmd = [FFMPEG_PATH, "-y", "-ss", str(time_sec), "-i", video_path, "-vframes", "1", "-q:v", "2", output_img]
    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return os.path.exists(output_img)

def style_and_rotate_image(img_path, width, angle):
    img = Image.open(img_path).convert("RGBA")
    height = int(width * 9 / 16)
    img = img.resize((width, height), Image.Resampling.LANCZOS)
    
    radius = 20
    mask = Image.new("L", img.size, 0)
    draw = ImageDraw.Draw(mask)
    draw.rounded_rectangle((0, 0, img.size[0], img.size[1]), radius=radius, fill=255)
    img_rounded = img.copy()
    img_rounded.putalpha(mask)
    
    padding = 60
    canvas_size = (img.size[0] + padding*2, img.size[1] + padding*2)
    shadow = Image.new("RGBA", canvas_size, (0, 0, 0, 0))
    
    shadow_mask = Image.new("L", canvas_size, 0)
    shadow_draw = ImageDraw.Draw(shadow_mask)
    shadow_draw.rounded_rectangle(
        (padding + 10, padding + 20, padding + img.size[0] + 10, padding + img.size[1] + 20),
        radius=radius, fill=160
    )
    shadow_mask = shadow_mask.filter(ImageFilter.GaussianBlur(25))
    shadow.putalpha(shadow_mask)
    shadow.paste(img_rounded, (padding, padding), img_rounded)
    
    return shadow.rotate(angle, expand=True, resample=Image.Resampling.BICUBIC)

def generate_pro_thumbnail(title, streamer, date_str, base_bg, video_path, output_path, text_color):
    if not os.path.exists(base_bg): return False

    bg = Image.open(base_bg).convert("RGB")
    bg = bg.resize((1920, 1080), Image.Resampling.LANCZOS)
    bg = bg.filter(ImageFilter.GaussianBlur(radius=25))
    bg_dark = Image.new("RGB", bg.size, (0, 0, 0))
    bg = Image.blend(bg, bg_dark, 0.5)

    dur = get_video_duration(video_path)
    
    tmp_f1 = f"{output_path}_f1.jpg"
    tmp_f2 = f"{output_path}_f2.jpg"
    tmp_f3 = f"{output_path}_f3.jpg"

    extract_frame(video_path, min(1200, dur*0.2), tmp_f1)
    extract_frame(video_path, dur*0.5, tmp_f2)
    extract_frame(video_path, dur*0.75, tmp_f3)

    layer_cards = Image.new("RGBA", (1920, 1080), (0, 0, 0, 0))

    if os.path.exists(tmp_f1):
        card1 = style_and_rotate_image(tmp_f1, width=1100, angle=4)
        layer_cards.paste(card1, (750, -80), card1)
        os.remove(tmp_f1)
    if os.path.exists(tmp_f2):
        card2 = style_and_rotate_image(tmp_f2, width=950, angle=-2)
        layer_cards.paste(card2, (820, 320), card2)
        os.remove(tmp_f2)
    if os.path.exists(tmp_f3):
        card3 = style_and_rotate_image(tmp_f3, width=750, angle=5)
        layer_cards.paste(card3, (1100, 600), card3)
        os.remove(tmp_f3)

    bg = Image.alpha_composite(bg.convert("RGBA"), layer_cards)

    font_impact_path = "/usr/share/fonts/truetype/msttcorefonts/Impact.ttf"
    if not os.path.exists(font_impact_path): font_impact_path = "/usr/share/fonts/truetype/msttcorefonts/impact.ttf"
    if not os.path.exists(font_impact_path): font_impact_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

    try: font_title = ImageFont.truetype(font_impact_path, 150)
    except: font_title = ImageFont.load_default()

    clean_title = remove_accents(title).upper()
    lines = textwrap.wrap(clean_title, width=10)
    text_block_width = 800  
    text_block_height = 1080 
    master_text = Image.new("RGBA", (text_block_width, text_block_height), (0, 0, 0, 0))
    
    if len(lines) > 0:
        line_height = text_block_height // len(lines)
        for i, line in enumerate(lines):
            temp = Image.new("RGBA", (3000, 500), (0, 0, 0, 0))
            draw_temp = ImageDraw.Draw(temp)
            draw_temp.text((0, 0), line, font=font_title, fill=text_color) 
            
            bbox = draw_temp.textbbox((0, 0), line, font=font_title)
            cropped_line = temp.crop((bbox[0], bbox[1], bbox[2], bbox[3]))
            stretched_line = cropped_line.resize((text_block_width, line_height), Image.Resampling.LANCZOS)
            master_text.paste(stretched_line, (0, i * line_height))

        bg.paste(master_text, (0, 0), master_text) 

    font_arial_path = "/usr/share/fonts/truetype/msttcorefonts/Arial_Bold.ttf"
    if not os.path.exists(font_arial_path): font_arial_path = "/usr/share/fonts/truetype/msttcorefonts/arialbd.ttf"
    if not os.path.exists(font_arial_path): font_arial_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

    draw = ImageDraw.Draw(bg)
    try: font_date = ImageFont.truetype(font_arial_path, 50)
    except: font_date = ImageFont.load_default()

    date_text = f"VOD du {date_str} • {streamer}"
    bbox_date = draw.textbbox((0, 0), date_text, font=font_date)
    x_date = 1920 - (bbox_date[2] - bbox_date[0]) - 40
    y_date = 1080 - 70
    draw.text((x_date, y_date), date_text, font=font_date, fill="white", stroke_width=4, stroke_fill="black")

    bg.convert("RGB").save(output_path, quality=95)
    return True

def format_vtt_time(seconds):
    if seconds < 0: seconds = 0
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"

def format_chapter_time(seconds):
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    if h > 0: return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"

def track_chapters(streamer, raw_file, first_title, chapters_list, stop_event):
    while not os.path.exists(raw_file) and not stop_event.is_set():
        time.sleep(0.5)
    
    start_time = time.time()
    chapters_list.append(f"00:00 {first_title}")
    last_title = first_title
    
    while not stop_event.is_set():
        if stop_event.wait(300): break 
        
        current_title = get_stream_title(streamer)
        if current_title and current_title != "Live" and current_title != last_title:
            elapsed = time.time() - start_time
            chapters_list.append(f"{format_chapter_time(elapsed)} {current_title}")
            last_title = current_title

def unescape_irc_tag(val):
    return val.replace(r'\:', ';').replace(r'\s', ' ').replace(r'\\', '\\').replace(r'\r', '\r').replace(r'\n', '\n')

def parse_twitch_irc_line(line, elapsed):
    tags = {}
    rest = line
    if line.startswith('@') and ' ' in line:
        tags_part, rest = line[1:].split(' ', 1)
        for tag in tags_part.split(';'):
            if '=' in tag:
                k, v = tag.split('=', 1)
                tags[k] = v

    if ' PRIVMSG ' not in rest:
        return None

    prefix, trailing = rest.split(' PRIVMSG ', 1)
    if ' :' not in trailing:
        return None

    login = prefix.split('!', 1)[0].lstrip(':')
    msg_body = trailing.split(' :', 1)[1]

    display_name = unescape_irc_tag(tags.get('display-name', '')) or login
    color = tags.get('color', '')
    msg_id = tags.get('id', '')

    badges = []
    raw_badges = tags.get('badges', '')
    if raw_badges:
        for b in raw_badges.split(','):
            if '/' in b:
                b_id, b_ver = b.split('/', 1)
                badges.append({"_id": b_id, "version": b_ver})

    emotes = []
    raw_emotes = tags.get('emotes', '')
    if raw_emotes:
        for em in raw_emotes.split('/'):
            if ':' in em:
                em_id, positions = em.split(':', 1)
                for pos in positions.split(','):
                    if '-' in pos:
                        try:
                            s_str, e_str = pos.split('-', 1)
                            py_start = int(s_str)
                            py_end = int(e_str) + 1
                            # Conversion en index UTF-16 pour JS
                            js_start = len(msg_body[:py_start].encode('utf-16-le')) // 2
                            js_end = len(msg_body[:py_end].encode('utf-16-le')) // 2
                            emotes.append({
                                "emoticon_id": em_id,
                                "start": js_start,
                                "end": js_end
                            })
                        except Exception:
                            pass

    comment_obj = {
        "_id": msg_id,
        "content_offset_seconds": round(elapsed, 2),
        "commenter": {
            "display_name": display_name,
            "color": color
        },
        "badges": badges,
        "message": {
            "body": msg_body,
            "emotes": emotes
        }
    }
    return display_name, msg_body, comment_obj

def record_chat(streamer, chat_file, json_gz_file, raw_file, stop_event):
    while not os.path.exists(raw_file) and not stop_event.is_set():
        time.sleep(0.5)
        
    start_time = time.time()
    jsonl_file = json_gz_file + ".tmp.jsonl"
    messages = []
    last_state_text = ""
    last_state_start = 0.0

    vtt_handle = open(chat_file, 'w', encoding='utf-8') if ENABLE_VTT_CAPTIONS else None
    if vtt_handle:
        vtt_handle.write("WEBVTT\n\n")

    try:
        with open(jsonl_file, 'w', encoding='utf-8') as jf:
            while not stop_event.is_set():
                sock = socket.socket()
                try:
                    sock.connect(('irc.chat.twitch.tv', 6667))
                    sock.send("CAP REQ :twitch.tv/tags twitch.tv/commands\r\n".encode('utf-8'))
                    sock.send("NICK justinfan12345\r\n".encode('utf-8'))
                    sock.send(f"JOIN #{streamer.lower()}\r\n".encode('utf-8'))
                    sock.settimeout(0.5)
                    recv_buffer = ""
                    
                    while not stop_event.is_set():
                        try:
                            chunk = sock.recv(4096).decode('utf-8', errors='ignore')
                            if not chunk:
                                break
                            recv_buffer += chunk
                            while '\r\n' in recv_buffer:
                                line, recv_buffer = recv_buffer.split('\r\n', 1)
                                if not line: continue
                                if line.startswith('PING'):
                                    sock.send((line.replace('PING', 'PONG') + '\r\n').encode('utf-8'))
                                    continue

                                elapsed = time.time() - start_time
                                parsed = parse_twitch_irc_line(line, elapsed)
                                if parsed:
                                    user, msg, comment_obj = parsed
                                    jf.write(json.dumps(comment_obj, ensure_ascii=False) + '\n')
                                    if vtt_handle:
                                        messages.append((elapsed, f"<b>{user}</b>: {msg}"))
                            jf.flush()
                        except socket.timeout: 
                            pass 
                        
                        if vtt_handle:
                            current_time = time.time() - start_time
                            active_msgs = [m[1] for m in messages if current_time - m[0] <= 10.0][-4:]
                            current_state_text = "\n".join(active_msgs)
                            
                            if current_state_text != last_state_text:
                                if last_state_text != "":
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
                    sock.close()
                
        if vtt_handle and last_state_text != "":
            t_start = format_vtt_time(last_state_start)
            t_end = format_vtt_time(time.time() - start_time)
            vtt_handle.write(f"{t_start} --> {t_end}\n{last_state_text}\n\n")
    finally:
        if vtt_handle:
            vtt_handle.close()

    if os.path.exists(jsonl_file):
        if os.path.getsize(jsonl_file) > 0:
            comments = []
            with open(jsonl_file, 'r', encoding='utf-8') as jf:
                for line in jf:
                    line = line.strip()
                    if line:
                        try:
                            comments.append(json.loads(line))
                        except Exception:
                            pass
            payload = {"channel": streamer, "comments": comments}
            with gzip.open(json_gz_file, 'wt', encoding='utf-8') as gz:
                json.dump(payload, gz, ensure_ascii=False, separators=(',', ':'))
        os.remove(jsonl_file)

def upload_chat_to_github(gz_path, repo, token):
    if not repo or not token or token == "TON_TOKEN_GITHUB_ICI" or not os.path.exists(gz_path):
        return None

    tag = datetime.now().strftime("chats-%Y-%m")
    filename = os.path.basename(gz_path)
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "TwitchDVR-Script"
    }

    release_url = f"https://api.github.com/repos/{repo}/releases/tags/{tag}"
    release_data = None
    try:
        req = urllib.request.Request(release_url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as resp:
            release_data = json.loads(resp.read().decode('utf-8'))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            create_url = f"https://api.github.com/repos/{repo}/releases"
            payload = json.dumps({
                "tag_name": tag,
                "name": f"Chat Archives {tag}",
                "body": "Archives automatiques des chats Twitch",
                "draft": False,
                "prerelease": False
            }).encode('utf-8')
            create_headers = dict(headers)
            create_headers["Content-Type"] = "application/json"
            try:
                req_create = urllib.request.Request(create_url, data=payload, headers=create_headers, method="POST")
                with urllib.request.urlopen(req_create, timeout=15) as resp:
                    release_data = json.loads(resp.read().decode('utf-8'))
            except Exception as ce:
                logging.error(f"Erreur creation GitHub Release : {ce}")
                return None
        else:
            logging.error(f"Erreur GitHub Release GET ({e.code})")
            return None
    except Exception as e:
        logging.error(f"Erreur connexion GitHub Release : {e}")
        return None

    upload_base = release_data.get("upload_url", "").split("{")[0]
    if not upload_base:
        return None

    upload_url = f"{upload_base}?name={urllib.parse.quote(filename)}"
    with open(gz_path, "rb") as f:
        file_bytes = f.read()

    up_headers = dict(headers)
    up_headers["Content-Type"] = "application/gzip"
    up_headers["Content-Length"] = str(len(file_bytes))

    try:
        req_up = urllib.request.Request(upload_url, data=file_bytes, headers=up_headers, method="POST")
        with urllib.request.urlopen(req_up, timeout=120) as resp:
            asset_data = json.loads(resp.read().decode('utf-8'))
            return f"{tag}/{asset_data['name']}"
    except Exception as e:
        logging.error(f"Erreur upload asset GitHub : {e}")
        return None

def record_and_optimize(streamer, config):
    streamer_dir = os.path.join(ROOT_DIR, streamer)
    os.makedirs(streamer_dir, exist_ok=True)

    while not shutdown_event.is_set():
        if not check_is_live(streamer):
            shutdown_event.wait(30)
            continue
            
        if shutdown_event.wait(15): break
        raw_title = get_stream_title(streamer)
        safe_title = sanitize_filename(raw_title)
        date_str = datetime.now().strftime("%d-%m-%Y")
        file_ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        
        base_name = f"{safe_title}_{date_str}"
        counter = 1
        original_base = base_name
        while os.path.exists(os.path.join(streamer_dir, f"{base_name}.mp4")) or \
              os.path.exists(os.path.join(streamer_dir, f"{base_name}.ts")):
            base_name = f"{original_base}_part{counter}"
            counter += 1

        raw_file = os.path.join(streamer_dir, f"{base_name}.ts")
        opt_file = os.path.join(streamer_dir, f"{base_name}.mp4")
        chat_file = os.path.join(streamer_dir, f"{base_name}_chat.vtt")
        chat_gz_file = os.path.join(streamer_dir, f"{streamer}_{file_ts}.json.gz")
        thumb_file = os.path.join(streamer_dir, f"{base_name}.jpg")

        logging.info(f"[{streamer}] Live detecte : {raw_title}")

        stop_aux_event = threading.Event()
        chapters_list = []
        
        chat_thread = threading.Thread(target=record_chat, args=(streamer, chat_file, chat_gz_file, raw_file, stop_aux_event))
        chapters_thread = threading.Thread(target=track_chapters, args=(streamer, raw_file, raw_title, chapters_list, stop_aux_event))
        
        chat_thread.start()
        chapters_thread.start()

        cmd_record = [
            STREAMLINK_PATH, f"twitch.tv/{streamer}", "1080p60,1080p,best",
            "--twitch-disable-ads", "--hls-duration", "11h", "-o", raw_file
        ]
        proc = subprocess.Popen(cmd_record)
        
        while proc.poll() is None:
            if shutdown_event.is_set():
                proc.terminate()
                break
            time.sleep(1)
        proc.wait()

        stop_aux_event.set()
        chat_thread.join()
        chapters_thread.join()

        if os.path.exists(raw_file) and os.path.getsize(raw_file) > 5 * 1024 * 1024:
            logging.info(f"[{streamer}] Conversion FFmpeg en cours...")
            cmd_optimize = [FFMPEG_PATH, "-y", "-i", raw_file, "-c", "copy", opt_file]
            result = subprocess.run(cmd_optimize, capture_output=True, text=True)

            if result.returncode == 0 and os.path.exists(opt_file) and os.path.getsize(opt_file) > 0:
                os.remove(raw_file)
                logging.info(f"[{streamer}] VOD prete. Creation de la miniature...")
                
                has_thumbnail = generate_pro_thumbnail(
                    title=raw_title, streamer=streamer, date_str=date_str, 
                    base_bg=config["base_image"], video_path=opt_file, 
                    output_path=thumb_file, text_color=config["text_color"]
                )

                chat_gh_ref = None
                if os.path.exists(chat_gz_file):
                    logging.info(f"[{streamer}] Upload du chat vers GitHub Releases...")
                    chat_gh_ref = upload_chat_to_github(chat_gz_file, GITHUB_CHAT_REPO, GITHUB_TOKEN)
                
                logging.info(f"[{streamer}] Debut de l'upload YouTube...")

                chapters_section = "\n\n# Chapitres :\n" + "\n".join(chapters_list) if len(chapters_list) > 1 else ""
                chat_tag = f"\n\n[TwChat:{chat_gh_ref}]" if chat_gh_ref else ""

                yt_description = (
                    f"*Titre* : {raw_title}\n"
                    f"*Date* : {date_str}\n"
                    f"*Streamer* : {streamer}\n\n"
                    f"# Accéder au chat :\n"
                    f"Pour une expérience la plus proche de Twitch, utilisez le script de R1 qui affiche un panneau à côté ou en dessous de la vidéo. Il conserve les emotes et permet même de rechercher des messages sur tout un stream. Installation en 3 clics : https://github.com/SquircleUnderscore/twitch-chats\n\n"
                    f"Vous pouvez aussi activer les sous-titres YouTube, mais c'est moins ergonomique.\n\n"
                    f"# Info :\n"
                    f"Les VOD sont générées directement depuis le flux Twitch afin de conserver les musiques et de rester accessibles en cas de ban, de réclamation des ayants droit ou au-delà des 60 jours de conservation de Twitch.\n\n"
                    f"Cependant, certaines productions bloquent la publication sur YouTube. Dans ce cas, contactez-moi sur Discord @squircleunderscore"
                    f"{chapters_section}"
                    f"{chat_tag}"
                )

                if len(yt_description) > 4900:
                    yt_description = yt_description[:4800 - len(chat_tag)] + "..." + chat_tag
                
                cmd_upload = [
                    YOUTUBE_UPLOADER_PATH,
                    "-filename", opt_file,
                    "-title", f"{raw_title} | {streamer} ({date_str})"[:100],
                    "-description", yt_description,
                    "-privacy", "unlisted",
                    "-language", "fr",
                    "-categoryId", "24",
                    "-secrets", YT_SECRETS_PATH,
                    "-cache", YT_TOKEN_PATH
                ]
                
                if config.get("playlist_id"): cmd_upload.extend(["-playlistID", config["playlist_id"]])
                if GENERAL_PLAYLIST_ID: cmd_upload.extend(["-playlistID", GENERAL_PLAYLIST_ID])
                if has_thumbnail and os.path.exists(thumb_file): cmd_upload.extend(["-thumbnail", thumb_file])
                if ENABLE_VTT_CAPTIONS and os.path.exists(chat_file): cmd_upload.extend(["-caption", chat_file])
                
                upload_result = subprocess.run(cmd_upload, capture_output=True, text=True)
                
                if upload_result.returncode == 0:
                    logging.info(f"[{streamer}] Upload reussi. Nettoyage...")
                    os.remove(opt_file)
                    if has_thumbnail and os.path.exists(thumb_file): os.remove(thumb_file)
                    if os.path.exists(chat_file): os.remove(chat_file)
                    if os.path.exists(chat_gz_file): os.remove(chat_gz_file)
                else:
                    logging.error(f"[{streamer}] Echec upload YouTube : {upload_result.stderr}")
            else:
                logging.error(f"[{streamer}] Erreur FFmpeg : {result.stderr}")
        else:
            if os.path.exists(raw_file): os.remove(raw_file)
            if os.path.exists(chat_file): os.remove(chat_file)
            if os.path.exists(chat_gz_file): os.remove(chat_gz_file)

        if shutdown_event.wait(10): break

if __name__ == "__main__":
    logging.info("Demarrage du DVR Twitch")
    threads = []
    for streamer_name, streamer_config in STREAMERS.items():
        t = threading.Thread(target=record_and_optimize, args=(streamer_name, streamer_config), daemon=True)
        t.start()
        threads.append(t)
        
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        logging.info("Arret manuel demande. Finalisation et sauvegarde des enregistrements en cours...")
        shutdown_event.set()
        for t in threads:
            t.join()
        logging.info("Arret complet effectue.")