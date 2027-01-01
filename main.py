import os
import sys
import secrets
import time
import webbrowser
import mimetypes
import re
import platform
import traceback
import argparse
import logging
import shlex
import subprocess
import shutil
import json
import io
import urllib.parse
import requests
from PIL import Image
from flask import Flask, request, jsonify, render_template, send_from_directory, Response, send_file
from core.crypto import (
    clean_key, hash_str, normalize_color_invert,
    parse_temporal_split, parse_temporal_interval,
    format_temporal_split_tag, parse_temporal_split_tag,
)
from core.grid_utils import format_center_key, parse_grid_align, parse_guard_band
from core.pipeline import process_media
from core.metadata_prober import probe_media_file, is_image_filename, writable_image_ext
from core.metadata import load_project_metadata
from core.logger import LiveDebugger
from core.job_manager import JobManager
from static.icons.icons import ICON_MAPPINGS

# Silence Werkzeug/Flask default GET/POST polling logs
werkzeug_log = logging.getLogger('werkzeug')
werkzeug_log.setLevel(logging.ERROR)

mimetypes.add_type('video/webm', '.webm')
mimetypes.add_type('video/mp4', '.mp4')
mimetypes.add_type('video/ogg', '.ogv')
mimetypes.add_type('audio/webm', '.weba')

from core.metadata_prober import sanitize_audio_sr

if getattr(sys, 'frozen', False):
    # Running inside PyInstaller EXE bundle
    base_dir = sys._MEIPASS
    vault_base_dir = os.path.dirname(sys.executable)
else:
    # Running from raw Python source
    base_dir = os.path.abspath(os.path.dirname(__file__))
    vault_base_dir = base_dir

app = Flask(__name__, template_folder=os.path.join(base_dir, 'templates'), static_folder=os.path.join(base_dir, 'static'))
PORT = 5050

# Responsive Web Design layout: "desktop" (default, unchanged UI) or "mobile"
# (compact touch-friendly scale). Plain `python main.py` always uses desktop;
# mobile activates only via an explicit --layout mobile flag or WEB_LAYOUT env.
WEB_LAYOUT = os.environ.get("WEB_LAYOUT", "desktop").strip().lower()
if WEB_LAYOUT not in ("desktop", "mobile"):
    WEB_LAYOUT = "desktop"

@app.context_processor
def inject_metadata():
    return {'metadata': load_project_metadata()}

@app.route('/api/metadata')
def get_metadata():
    return jsonify(load_project_metadata())

VAULT_FOLDER = os.path.join(vault_base_dir, 'media_encrypt_vault')
INPUT_FOLDER = os.path.join(VAULT_FOLDER, 'input')
ENCRYPTED_FOLDER = os.path.join(VAULT_FOLDER, 'encrypted')
DECRYPTED_FOLDER = os.path.join(VAULT_FOLDER, 'decrypted')

def _create_vault_tree(base_dir):
    """Create the vault folders, falling back to the user home directory.

    The vault lives next to the executable, which is the writable spot on
    Windows. On Linux the binary may sit in a system location
    (/usr/local/bin, /opt/...) that the user cannot write to, so the
    fallback keeps the app usable instead of crashing at import time.
    """
    folders = [os.path.join(base_dir, 'input'),
               os.path.join(base_dir, 'encrypted'),
               os.path.join(base_dir, 'decrypted')]
    try:
        for folder in folders:
            if not os.path.exists(folder):
                os.makedirs(folder)
        return base_dir
    except OSError:
        fallback = os.path.join(os.path.expanduser('~'), '.media-encrypt-studio', 'media_encrypt_vault')
        for folder in (os.path.join(fallback, 'input'),
                       os.path.join(fallback, 'encrypted'),
                       os.path.join(fallback, 'decrypted')):
            os.makedirs(folder, exist_ok=True)
        print(f"[Vault] '{base_dir}' is not writable — using '{fallback}' instead.")
        return fallback

VAULT_FOLDER = _create_vault_tree(VAULT_FOLDER)
INPUT_FOLDER = os.path.join(VAULT_FOLDER, 'input')
ENCRYPTED_FOLDER = os.path.join(VAULT_FOLDER, 'encrypted')
DECRYPTED_FOLDER = os.path.join(VAULT_FOLDER, 'decrypted')

def save_key_file(filename, key):
    """Write the encryption key to a .key.txt file next to the encrypted media."""
    try:
        base_name, _ = os.path.splitext(filename)
        key_path = os.path.join(ENCRYPTED_FOLDER, f"{base_name}.key.txt")
        with open(key_path, 'w', encoding='utf-8') as f:
            f.write(f"Media-Encrypt Studio Key\n")
            f.write(f"File: {filename}\n")
            f.write(f"Key: {key}\n")
        return key_path
    except Exception as e:
        return None

task_progress = {}
job_manager = None  # Initialized after resolve_auto_quality definition

# ── pywebview JS-Python Fullscreen Bridge ──────────────────────────────────────
class WebviewApi:
    def __init__(self):
        self._window = None

    def set_window(self, window):
        self._window = window

    def toggle_fullscreen(self):
        if self._window:
            self._window.toggle_fullscreen()
            return self._window.fullscreen
        return False

# ── Simultaneous Connection Limits (Max 2 tabs/sessions) ───────────────────────
active_sessions = {}  # session_id -> last_active_time
MAX_SESSIONS = 2      # Allows maximum of 2 concurrent client sessions/tabs
SESSION_TIMEOUT = 12  # seconds (cleanup after 2 missed pings)

@app.before_request
def limit_connections():
    # Always allow static resources to load
    if request.path.startswith('/static/'):
        return

    # Clean up expired sessions
    now = time.time()
    expired = [sid for sid, last_active in active_sessions.items() if now - last_active > SESSION_TIMEOUT]
    for sid in expired:
        active_sessions.pop(sid, None)

    # Special handling for heartbeat endpoint to avoid creating session loops
    if request.path == '/api/heartbeat':
        session_id = request.cookies.get('session_id')
        if session_id and session_id in active_sessions:
            active_sessions[session_id] = now
            return jsonify({"status": "ok"})
        return jsonify({"status": "unauthorized"}), 401

    # Retrieve session ID cookie
    session_id = request.cookies.get('session_id')

    # If it is an active valid session, update activity time and allow
    if session_id and session_id in active_sessions:
        active_sessions[session_id] = now
        return

    # For new/unregistered sessions, check if the limit is reached
    if len(active_sessions) >= MAX_SESSIONS:
        # Serve a clean 403 Page limit message
        return Response(
            "<html><head><title>403 Forbidden</title><style>body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; text-align: center; padding: 60px 20px; background: #f4f6f8; color: #333; } h1 { color: #ff3b30; font-size: 32px; margin-bottom: 10px; } p { font-size: 16px; color: #555; line-height: 1.5; max-width: 500px; margin: 0 auto; }</style></head><body><h1>403 Forbidden</h1><p>Connection limit reached. This application is configured to allow a maximum of 2 simultaneous browser tabs or client sessions.</p></body></html>",
            status=403
        )

    # Allocate new session (will set cookie in after_request)
    from flask import g
    g.new_session_id = secrets.token_hex(16)
    active_sessions[g.new_session_id] = now

@app.after_request
def set_session_cookie(response):
    from flask import g
    new_sid = getattr(g, 'new_session_id', None)
    if new_sid:
        response.set_cookie('session_id', new_sid, max_age=3600, httponly=True, samesite='Lax')
    return response

@app.route('/api/heartbeat')
def heartbeat_endpoint():
    return jsonify({"status": "ok"})

@app.route('/api/icons')
def get_icons():
    return jsonify(ICON_MAPPINGS)

def is_colab():
    try:
        import google.colab
        from IPython import get_ipython
        return get_ipython() is not None
    except (ImportError, NameError):
        return False

def _build_size_target_plan(file_path, info, options):
    """Build the Auto Quality bitrate plan for one source file.

    The plan turns the requested output-size delta into a bitrate: the
    target size's budget is split between video and audio, the container
    overhead is subtracted, and a pasted center video sets a floor so it
    is never starved. Returns None when the size or the duration is
    unknown (the caller then keeps its legacy bitrate path).
    """
    from core.auto_quality import plan_size_target, plan_smart_auto, estimate_audio_kbps
    from core.metadata_prober import parse_bitrate_kbps

    try:
        in_bytes = os.path.getsize(file_path) if file_path and os.path.exists(file_path) else 0
    except OSError:
        in_bytes = 0
    duration = info.get('duration_sec') or 0

    # Audio only takes part of the budget when the source really carries an
    # audio stream (the encoder always carries the input audio over).
    has_audio = bool(info.get('audio_codec'))
    audio_kbps = estimate_audio_kbps(
        options.get('aud_bitrate'), options.get('aud_sr'), options.get('aud_codec')
    ) if has_audio else 0

    # Floor: the pasted center video is part of the composited frame, so
    # encoding it below its own source bitrate would visibly ruin it.
    floor_kbps = 0
    center_path = options.get('center_path')
    if center_path and os.path.exists(center_path):
        try:
            center_br = parse_bitrate_kbps(probe_media_file(center_path).get('video_bitrate'))
            floor_kbps = center_br or 0
        except Exception as e:
            LiveDebugger.log("AUTO_QUALITY_WARN", f"Center probe failed, no center bitrate floor: {e}", level="WARNING", module="HTTP")

    aq_mode = str(options.get('auto_quality_mode') or '').strip().lower()
    use_smart = (aq_mode == 'smart') or (aq_mode != 'size' and options.get('auto_quality_pct') is None)
    if use_smart:
        return plan_smart_auto(
            in_bytes, duration,
            codec=options.get('vid_codec'),
            audio_kbps=audio_kbps,
            floor_kbps=floor_kbps,
            reverse=bool(options.get('reverse')),
        )

    return plan_size_target(
        in_bytes, duration, options.get('auto_quality_pct'),
        audio_kbps=audio_kbps, floor_kbps=floor_kbps
    )


def resolve_auto_quality(file_path, options):
    is_auto = any(val == 'auto' for val in options.values())
    if not is_auto:
        return options
        
    info = probe_media_file(file_path)
    
    # 1. Video Format Auto Resolution
    if options.get('vid_format') == 'auto':
        options['vid_format'] = info.get('format', '.mp4')
        if options['vid_format'] not in ['.mp4', '.mkv', '.avi', '.webm', '.mov']:
            options['vid_format'] = '.mp4'
            
    # 2. Video Codec Auto Resolution
    if options.get('vid_codec') == 'auto':
        fmt = options.get('vid_format', '.mp4')
        if fmt == '.webm':
            options['vid_codec'] = 'libvpx-vp9'
        else:
            in_codec = info.get('video_codec')
            if in_codec == 'h264':
                options['vid_codec'] = 'libx264'
            elif in_codec in ['hevc', 'h265']:
                options['vid_codec'] = 'libx265'
            elif in_codec == 'vp9':
                options['vid_codec'] = 'libvpx-vp9'
            elif in_codec == 'av1':
                options['vid_codec'] = 'libaom-av1'
            elif in_codec == 'mpeg4':
                options['vid_codec'] = 'mpeg4'
            elif in_codec == 'prores':
                options['vid_codec'] = 'prores'
            else:
                options['vid_codec'] = 'libx264'

    # 3. Audio (resolved BEFORE the video bitrate: the Auto Quality size
    # target splits its budget between the video and the audio stream, so
    # the reserved audio bitrate has to be known first).
    if options.get('aud_sr') == 'auto':
        options['aud_sr'] = info.get('audio_sr') or '48000'

    if options.get('aud_codec') == 'auto':
        fmt = options.get('vid_format', '.mp4')
        if fmt == '.webm':
            options['aud_codec'] = 'libopus'
        else:
            in_aud = info.get('audio_codec')
            if in_aud == 'aac':
                options['aud_codec'] = 'aac'
            elif in_aud == 'mp3':
                options['aud_codec'] = 'libmp3lame'
            elif in_aud == 'opus':
                options['aud_codec'] = 'libopus'
            elif in_aud == 'flac':
                options['aud_codec'] = 'flac'
            else:
                options['aud_codec'] = 'aac'

    from core.metadata_prober import best_audio_bitrate, sanitize_audio_bitrate, audio_codec_limits
    channels = info.get('audio_channels')
    if channels:
        options['aud_channels'] = channels
    codec = options.get('aud_codec', 'aac')
    if audio_codec_limits(codec, channels)['lossless']:
        # Lossless codecs ignore -b:a; keep 'auto' so downstream helpers do not
        # mistake a placeholder bitrate for a real rate.
        options['aud_bitrate'] = 'auto'
    elif options.get('aud_bitrate') == 'auto':
        options['aud_bitrate'] = best_audio_bitrate(codec, channels) or '320k'
    else:
        options['aud_bitrate'] = sanitize_audio_bitrate(options.get('aud_bitrate'), codec, channels) or '320k'

    # 4. Video Bitrate Auto Resolution
    # Three sources, in priority order:
    #   a) An explicit 🌊 wave envelope always wins: it already carries its
    #      own avg/max, so 'auto' + envelope resolves to the wave average.
    #   b) Auto Quality: the size target (input size x (1 + N%)) decides the
    #      bitrate; see core/auto_quality.py.
    #   c) Legacy auto: max() of the probed sources. The composited output
    #      carries BOTH sources (background + pasted center video), so the
    #      ceiling must cover the most demanding one -> max(). Probing only
    #      the background systematically under-encodes jobs whose center
    #      video is sharper (the classic "center looks bad on auto" bug).
    _env = options.get('vid_bitrate_envelope')
    _env_avg = None
    if isinstance(_env, dict) and _env.get('points'):
        try:
            _env_avg = max(100, int(round(sum(_env['points']) / len(_env['points']))))
        except Exception:
            _env_avg = None
    if options.get('vid_bitrate') == 'auto':
        if _env_avg:
            options['vid_bitrate'] = f"{_env_avg}k"
            LiveDebugger.log("AUTO_BR", f"Auto bitrate overridden by wave envelope (avg={_env_avg}k, max={_env.get('max')}k)", level="INFO", module="HTTP")
        else:
            plan = None
            aq_mode = str(options.get('auto_quality_mode') or '').strip().lower()
            want_plan = (aq_mode in ('smart', 'size')) or (options.get('auto_quality_pct') is not None) or (aq_mode == '')
            if want_plan:
                try:
                    plan = _build_size_target_plan(file_path, info, options)
                except Exception as e:
                    LiveDebugger.log("AUTO_QUALITY_WARN", f"Auto Quality plan failed: {e}", level="WARNING", module="HTTP")
                    plan = None
                if plan:
                    from core.auto_quality import format_plan
                    options['vid_bitrate'] = f"{plan['video_kbps']}k"
                    options['auto_quality_plan'] = plan
                    LiveDebugger.log("AUTO_QUALITY", f"Auto Quality: {format_plan(plan)}", level="INFO", module="HTTP")
                else:
                    LiveDebugger.log("AUTO_QUALITY_WARN", "Auto Quality: size or duration unknown, falling back to the probed bitrate", level="WARNING", module="HTTP")
            if not plan:
                from core.metadata_prober import pick_max_video_bitrate
                bg_br = info.get('video_bitrate')
                center_br = None
                center_path = options.get('center_path')
                if center_path and os.path.exists(center_path):
                    try:
                        center_br = probe_media_file(center_path).get('video_bitrate')
                    except Exception as e:
                        LiveDebugger.log("AUTO_BR_WARN", f"Center probe failed, using background bitrate: {e}", level="WARNING", module="HTTP")
                # Match-original-weight: derive bitrate from container size so the
                # encrypted output weighs ~like the input (Colab parity). Audio
                # reserve 128k, floor 500k. max() with probed streams keeps the
                # center-paste fix: the ceiling must cover the sharpest source.
                weight_br = None
                try:
                    dur = info.get('duration_sec') or 0
                    fsize = os.path.getsize(file_path) if file_path and os.path.exists(file_path) else 0
                    if dur > 0 and fsize > 0:
                        weight_br = f"{max(int((fsize * 8) / dur / 1000) - 128, 500)}k"
                except Exception as e:
                    LiveDebugger.log("AUTO_BR_WARN", f"Weight-derived bitrate failed: {e}", level="WARNING", module="HTTP")
                options['vid_bitrate'] = pick_max_video_bitrate(bg_br, center_br, weight_br)
                LiveDebugger.log("AUTO_BR", f"Auto bitrate: background={bg_br or 'unknown'} center={center_br or 'unknown'} weight={weight_br or 'unknown'} -> picked {options['vid_bitrate']} (max)", level="INFO", module="HTTP")
        
    # 5. Preset
    if options.get('vid_preset') == 'auto':
        options['vid_preset'] = 'medium'
        
    # 6. Audio Method, Splits, and Volume Factor
    if options.get('aud_method') == 'auto':
        options['aud_method'] = 'inversion'
    if options.get('aud_splits') == 'auto':
        options['aud_splits'] = 10
    if options.get('vol_factor') == 'auto':
        options['vol_factor'] = 1.0
        
    options['aud_sr'] = sanitize_audio_sr(options.get('aud_sr', '48000'), options.get('aud_codec', 'aac'))
    return options


def report_auto_quality(out_path, options, module_name='HTTP'):
    """Log the encoded size against the Auto Quality size target."""
    plan = options.get('auto_quality_plan') if isinstance(options, dict) else None
    if not plan or not out_path or not os.path.exists(out_path):
        return
    try:
        actual = os.path.getsize(out_path)
        target = plan.get('target_bytes') or 0
        delta = ((actual - target) / target * 100.0) if target else 0.0
        kind = 'ceiling' if plan.get('mode') == 'smart' else 'target'
        LiveDebugger.log(
            "AUTO_QUALITY",
            f"Encoded size {actual / 1048576:.1f} MB vs {kind} {target / 1048576:.1f} MB ({delta:+.1f}%)",
            level="INFO", module=module_name
        )
    except Exception as e:
        LiveDebugger.log("AUTO_QUALITY_WARN", f"Size report failed: {e}", level="WARNING", module=module_name)

job_manager = JobManager(
    INPUT_FOLDER, ENCRYPTED_FOLDER, DECRYPTED_FOLDER,
    save_key_file, resolve_auto_quality, sanitize_audio_sr
)

@app.route('/')
def index():
    return render_template('index.html', layout=WEB_LAYOUT)

@app.route('/api/progress')
def get_progress():
    return jsonify({"progress": task_progress.get(request.args.get('task_id'), 0)})

@app.route('/api/download/stream')
def download_stream():
    """Streams yt-dlp (for video/audio) or requests+Pillow (for images) via Server-Sent Events (SSE)."""
    raw_cmd = request.args.get('cmd', '').strip()
    media_type = request.args.get('media_type', 'video').strip().lower()
    is_center = request.args.get('is_center', 'false').lower() == 'true'

    if not raw_cmd:
        def error_gen():
            yield "data: " + json.dumps({"type": "stderr", "line": "Error: Empty URL or command.\n"}) + "\n\n"
            yield "data: " + json.dumps({"type": "completed", "status": "error", "error": "Empty command"}) + "\n\n"
        return Response(error_gen(), mimetype='text/event-stream')

    def generate():
        abs_input_dir = os.path.abspath(INPUT_FOLDER)
        before_files = set(os.listdir(INPUT_FOLDER)) if os.path.exists(INPUT_FOLDER) else set()

        # ── IMAGE DOWNLOAD ENGINE (requests + Pillow) ─────────────────────────
        if media_type == 'image':
            cleaned_url = raw_cmd
            # Strip any leading words if user typed 'download URL'
            url_match = re.search(r'https?://[^\s]+', cleaned_url)
            if url_match:
                img_url = url_match.group(0)
            else:
                img_url = cleaned_url.strip().strip('"\'')

            yield "data: " + json.dumps({"type": "stdout", "line": f"[Image Downloader] Connecting to: {img_url}\n"}) + "\n\n"
            LiveDebugger.log("Image Download", f"Fetching image via requests+Pillow from: {img_url}", level="INFO", module="HTTP")

            try:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
                }
                resp = requests.get(img_url, headers=headers, timeout=30)
                resp.raise_for_status()

                yield "data: " + json.dumps({"type": "stdout", "line": f"[Image Downloader] Downloaded {len(resp.content)} bytes. Validating image with Pillow...\n"}) + "\n\n"

                # Verify and open image with Pillow
                img = Image.open(io.BytesIO(resp.content))
                img_format = (img.format or 'png').lower()
                if img_format == 'jpeg':
                    img_format = 'jpg'

                # Determine clean filename
                parsed = urllib.parse.urlparse(img_url)
                path_part = os.path.basename(parsed.path)
                if path_part and '.' in path_part:
                    clean_name = re.sub(r'[^a-zA-Z0-9_\.\-]', '_', path_part)
                else:
                    clean_name = f"downloaded_image_{int(time.time())}.{img_format}"

                if not is_image_filename(clean_name):
                    clean_name = f"{clean_name}.{img_format}"

                target_file_path = os.path.join(abs_input_dir, clean_name)
                # Handle filename collisions
                counter = 1
                base_stem, ext = os.path.splitext(clean_name)
                while os.path.exists(target_file_path):
                    clean_name = f"{base_stem}_{counter}{ext}"
                    target_file_path = os.path.join(abs_input_dir, clean_name)
                    counter += 1

                with open(target_file_path, 'wb') as f:
                    f.write(resp.content)

                yield "data: " + json.dumps({"type": "stdout", "line": f"[Image Downloader] Verified image: {img.size[0]}x{img.size[1]} ({img.format}).\n"}) + "\n\n"
                yield "data: " + json.dumps({"type": "stdout", "line": f"[SUCCESS] Saved image to input vault: '{clean_name}'\n"}) + "\n\n"
                yield "data: " + json.dumps({
                    "type": "completed",
                    "status": "success",
                    "files": [clean_name],
                    "media_type": media_type,
                    "is_center": is_center
                }) + "\n\n"
            except Exception as e:
                err_msg = f"\n[ERROR] Failed to download image: {str(e)}\n"
                yield "data: " + json.dumps({"type": "stderr", "line": err_msg}) + "\n\n"
                yield "data: " + json.dumps({
                    "type": "completed",
                    "status": "error",
                    "files": [],
                    "media_type": media_type,
                    "is_center": is_center,
                    "error": str(e)
                }) + "\n\n"
            return

        # ── VIDEO / AUDIO DOWNLOAD ENGINE (yt-dlp) ───────────────────────────
        cleaned_cmd = raw_cmd
        if cleaned_cmd.startswith('yt-dlp '):
            cleaned_cmd = cleaned_cmd[7:].strip()
        elif cleaned_cmd.startswith('ytdlp '):
            cleaned_cmd = cleaned_cmd[6:].strip()

        try:
            tokens = shlex.split(cleaned_cmd, posix=False)
        except Exception:
            tokens = cleaned_cmd.split()

        extra_args = []
        if media_type == 'audio' and not any(arg in cleaned_cmd for arg in ['-x', '--extract-audio', '-f']):
            extra_args = ['-x', '--audio-format', 'mp3']

        if not any(arg in cleaned_cmd for arg in ['--no-playlist', '--yes-playlist']):
            extra_args.append('--no-playlist')

        # Determine execution strategy for yt-dlp (CLI vs in-process library)
        is_frozen = getattr(sys, 'frozen', False)
        yt_dlp_cli = shutil.which('yt-dlp') or shutil.which('yt-dlp.exe')

        use_subprocess = False
        if not is_frozen:
            cmd_list = [sys.executable, '-m', 'yt_dlp', '-P', abs_input_dir, '-o', '%(title)s.%(ext)s'] + extra_args + tokens
            use_subprocess = True
        elif yt_dlp_cli:
            cmd_list = [yt_dlp_cli, '-P', abs_input_dir, '-o', '%(title)s.%(ext)s'] + extra_args + tokens
            use_subprocess = True

        display_cmd = f"yt-dlp {' '.join(tokens)}"
        LiveDebugger.log("URL Download", f"Executing yt-dlp: {display_cmd} (mode={'subprocess' if use_subprocess else 'in-process'})", level="INFO", module="HTTP")
        yield "data: " + json.dumps({"type": "stdout", "line": f"$ {display_cmd}\n"}) + "\n\n"

        try:
            if use_subprocess:
                env = os.environ.copy()
                env['PYTHONIOENCODING'] = 'utf-8'
                env['PYTHONUNBUFFERED'] = '1'

                proc = subprocess.Popen(
                    cmd_list,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding='utf-8',
                    errors='replace',
                    bufsize=1,
                    universal_newlines=True,
                    env=env,
                    creationflags=subprocess.CREATE_NO_WINDOW if platform.system() == "Windows" else 0
                )

                for line in iter(proc.stdout.readline, ''):
                    if line:
                        yield "data: " + json.dumps({"type": "stdout", "line": line}) + "\n\n"

                proc.stdout.close()
                return_code = proc.wait()
            else:
                # In-process yt_dlp execution for frozen PyInstaller package without external binary
                import queue
                import threading
                import yt_dlp

                full_args = ['-P', abs_input_dir, '-o', '%(title)s.%(ext)s'] + extra_args + tokens
                log_q = queue.Queue()
                thread_done = threading.Event()
                result_holder = {'code': 0, 'error': None}

                class StreamLogger:
                    def debug(self, msg):
                        if not msg.startswith('[debug] '):
                            log_q.put(('stdout', msg + '\n'))
                    def info(self, msg):
                        log_q.put(('stdout', msg + '\n'))
                    def warning(self, msg):
                        log_q.put(('stderr', f"[WARNING] {msg}\n"))
                    def error(self, msg):
                        log_q.put(('stderr', f"[ERROR] {msg}\n"))

                def progress_hook(d):
                    if d.get('status') == 'downloading':
                        pct = d.get('_percent_str', '').strip()
                        speed = d.get('_speed_str', '').strip()
                        eta = d.get('_eta_str', '').strip()
                        total = d.get('_total_bytes_str', '') or d.get('_total_bytes_estimate_str', '')
                        log_q.put(('stdout', f"[download] {pct} of {total} at {speed} ETA {eta}\n"))
                    elif d.get('status') == 'finished':
                        log_q.put(('stdout', f"[download] 100% finished: '{os.path.basename(d.get('filename', ''))}'\n"))

                def run_yt_dlp():
                    try:
                        parser, opts, urls = yt_dlp.parse_options(full_args)
                        opts['logger'] = StreamLogger()
                        opts['progress_hooks'] = [progress_hook]
                        opts['outtmpl'] = {'default': os.path.join(abs_input_dir, '%(title)s.%(ext)s')}
                        opts['paths'] = {'home': abs_input_dir}
                        with yt_dlp.YoutubeDL(opts) as ydl:
                            result_holder['code'] = ydl.download(urls)
                    except Exception as ex:
                        result_holder['code'] = 1
                        result_holder['error'] = str(ex)
                        log_q.put(('stderr', f"[ERROR] {str(ex)}\n"))
                    finally:
                        thread_done.set()

                worker = threading.Thread(target=run_yt_dlp, daemon=True)
                worker.start()

                while not thread_done.is_set() or not log_q.empty():
                    try:
                        stream_type, text = log_q.get(timeout=0.1)
                        yield "data: " + json.dumps({"type": stream_type, "line": text}) + "\n\n"
                    except queue.Empty:
                        pass

                worker.join()
                return_code = result_holder['code']

            after_files = set(os.listdir(INPUT_FOLDER)) if os.path.exists(INPUT_FOLDER) else set()
            new_files = [f for f in (after_files - before_files) if os.path.isfile(os.path.join(INPUT_FOLDER, f))]
            new_files.sort(key=lambda x: os.path.getmtime(os.path.join(INPUT_FOLDER, x)), reverse=True)

            if return_code == 0:
                msg = f"\n[SUCCESS] Download completed. {len(new_files)} new file(s) saved to input vault.\n"
                yield "data: " + json.dumps({"type": "stdout", "line": msg}) + "\n\n"
                yield "data: " + json.dumps({
                    "type": "completed",
                    "status": "success",
                    "files": new_files,
                    "media_type": media_type,
                    "is_center": is_center
                }) + "\n\n"
            else:
                msg = f"\n[ERROR] Process exited with code {return_code}\n"
                yield "data: " + json.dumps({"type": "stderr", "line": msg}) + "\n\n"
                yield "data: " + json.dumps({
                    "type": "completed",
                    "status": "error",
                    "files": new_files,
                    "media_type": media_type,
                    "is_center": is_center
                }) + "\n\n"
        except Exception as e:
            err_msg = f"\n[EXCEPTION] {str(e)}\n{traceback.format_exc()}\n"
            yield "data: " + json.dumps({"type": "stderr", "line": err_msg}) + "\n\n"
            yield "data: " + json.dumps({"type": "completed", "status": "error", "error": str(e), "files": []}) + "\n\n"

    response = Response(generate(), mimetype='text/event-stream')
    response.headers['Cache-Control'] = 'no-cache'
    response.headers['X-Accel-Buffering'] = 'no'
    return response

@app.route('/api/vault_file_info', methods=['GET'])
def vault_file_info():
    filename = request.args.get('filename')
    folder = request.args.get('folder', 'input')
    if not filename:
        return jsonify({"error": "filename required"}), 400
    target_dir = INPUT_FOLDER if folder == 'input' else (ENCRYPTED_FOLDER if folder == 'encrypted' else DECRYPTED_FOLDER)
    safe_filename = os.path.basename(filename)
    path = os.path.join(target_dir, safe_filename)
    if not os.path.exists(path):
        return jsonify({"error": "file not found"}), 404
    info = probe_media_file(path)
    try:
        size_bytes = os.path.getsize(path)
    except OSError:
        size_bytes = 0
    return jsonify({
        "info": info,
        "filename": safe_filename,
        "folder": folder,
        "size_bytes": size_bytes,
        "url": f"/api/vault/serve?folder={urllib.parse.quote(folder, safe='')}&filename={urllib.parse.quote(safe_filename, safe='')}",
    })

@app.route('/api/process', methods=['POST'])
def process_api():
    try:
        action = request.form['action']
        task_id = request.form['task_id']
        task_progress[task_id] = 0

        # Check if file was uploaded via multipart or referenced from vault
        if 'file' in request.files and request.files['file'].filename:
            file = request.files['file']
            filename = file.filename
            base_name, _ = os.path.splitext(filename)
            path = os.path.join(INPUT_FOLDER, filename)
            file.save(path)
        elif request.form.get('vault_filename'):
            filename = os.path.basename(request.form.get('vault_filename'))
            base_name, _ = os.path.splitext(filename)
            vault_src = request.form.get('vault_folder', 'input')
            target_dir = ENCRYPTED_FOLDER if vault_src == 'encrypted' else (DECRYPTED_FOLDER if vault_src == 'decrypted' else INPUT_FOLDER)
            path = os.path.join(target_dir, filename)
            if not os.path.exists(path):
                path = os.path.join(INPUT_FOLDER, filename)
                if not os.path.exists(path):
                    return jsonify({"error": f"File not found: {filename}"}), 404
        else:
            return jsonify({"error": "No file provided"}), 400

        # Probe file metadata and log load event
        info = probe_media_file(path)
        meta_str = f"Format: {info.get('format', 'unknown')} | Size: {info.get('file_size_mb', 'unknown')} MB"
        if info.get('resolution'): meta_str += f" | Res: {info.get('resolution')}"
        if info.get('duration'): meta_str += f" | Dur: {info.get('duration')}"
        if info.get('video_codec'): meta_str += f" | Video Codec: {info.get('video_codec')}"
        if info.get('audio_codec'): meta_str += f" | Audio Codec: {info.get('audio_codec')} ({info.get('audio_sr', 'unknown')} Hz)"
        
        LiveDebugger.log("Load File", f"Loaded user file '{filename}' for action '{action}' | Location: {path} | Metadata: {meta_str}", level="INFO", module="HTTP", extra="Modules: Flask, os, subprocess, imageio-ffmpeg")

        raw_aud_sr = request.form.get('aud_sr', '48000')
        raw_aud_codec = request.form.get('aud_codec', 'aac')
        options = {
            'vid_format': request.form.get('vid_format', '.mp4'),
            'vid_codec': request.form.get('vid_codec', 'libx264'),
            'vid_bitrate': request.form.get('vid_bitrate', '3000k'),
            'vid_preset': request.form.get('vid_preset', 'medium'),
            'scramble_tune': request.form.get('scramble_tune', 'off'),
            'grid_align': request.form.get('grid_align', 'off'),
            'guard_band': parse_guard_band(request.form.get('guard_band', 'off')),
            'color_invert': normalize_color_invert(request.form.get('color_invert', 'off')),
            'temporal_split': parse_temporal_split(request.form.get('temporal_split', 'off')),
            'temporal_interval': parse_temporal_interval(request.form.get('temporal_interval', 1.0)),
            'aud_sr': sanitize_audio_sr(raw_aud_sr, raw_aud_codec),
            'aud_codec': raw_aud_codec,
            'aud_bitrate': request.form.get('aud_bitrate', 'auto'),
            'carrier_freq': int(request.form.get('carrier_freq', 8000)) if request.form.get('carrier_freq') and request.form.get('carrier_freq').isdigit() else 8000,
            'no_scale': request.form.get('no_scale') == 'true',
            'aud_method': request.form.get('aud_method', 'inversion'),
            'aud_splits': int(request.form.get('aud_splits', 10)) if request.form.get('aud_splits') and request.form.get('aud_splits').isdigit() else 10,
            'vol_factor': float(request.form.get('vol_factor_bg', request.form.get('vol_factor', 1.0))),
            'vol_factor_bg': float(request.form.get('vol_factor_bg', request.form.get('vol_factor', 1.0))),
            'vol_factor_center': float(request.form.get('vol_factor_center', 1.0)),
            'dual_track': request.form.get('dual_track') == 'true',
            'center_size': request.form.get('center_size', '1/4'),
            'video_encrypt_mode': request.form.get('video_encrypt_mode', 'external'),
            'aud_track': request.form.get('aud_track', 'both'),
            'center_end_action': request.form.get('center_end_action', 'loop'),
            'center_aud_action': request.form.get('center_aud_action', 'silence'),
            'outer_end_action': request.form.get('outer_end_action', 'stop'),
            'spatial_compression_mode': request.form.get('spatial_compression_mode', 'off'),
        }
        # Auto Quality: 'smart' (CRF + adaptive ceiling) or 'size' (explicit % target).
        # Set reverse before resolve_auto_quality so decrypt skips encrypt headroom.
        options['reverse'] = (action == 'unscramble')
        _aq_mode = (request.form.get('auto_quality_mode') or '').strip().lower()
        if _aq_mode in ('smart', 'size'):
            options['auto_quality_mode'] = _aq_mode
        if request.form.get('auto_quality_pct') is not None:
            try:
                options['auto_quality_pct'] = int(request.form.get('auto_quality_pct'))
            except (TypeError, ValueError):
                options['auto_quality_pct'] = 0
        # Normalize spatial mode ('zone' = legacy alias of 'priority').
        if options['spatial_compression_mode'] == 'zone':
            options['spatial_compression_mode'] = 'priority'
        elif options['spatial_compression_mode'] not in ('off', 'priority'):
            options['spatial_compression_mode'] = 'off'
        try:
            options['zone_priority_strength'] = max(
                0, min(100, int(request.form.get('zone_priority_strength', 40))))
        except Exception:
            options['zone_priority_strength'] = 40
        # Per-channel audio routing (L/R track matrix): sources are
        # 'background' | 'center' | 'custom'; honoured only when valid.
        for _ch in ('l', 'r'):
            _src = request.form.get(f'track_{_ch}_source')
            if _src in ('background', 'center', 'custom'):
                options[f'track_{_ch}_source'] = _src
            _enc = request.form.get(f'track_{_ch}_enc',
                     request.form.get(f'custom_audio_{_ch}_enc',
                     request.form.get(f'enc_custom_{_ch}', 'true')))
            options[f'track_{_ch}_enc'] = str(_enc).lower() not in ('false', '0', 'no', 'off')
            options[f'custom_audio_{_ch}_enc'] = options[f'track_{_ch}_enc']
        
        # Resolve auto quality values
        options = resolve_auto_quality(path, options)
        
        # Output extension logic based on file type
        fn_lower = filename.lower()
        if is_image_filename(fn_lower):
            out_ext = request.form.get('img_format', '.png')
            if out_ext == 'auto':
                out_ext = writable_image_ext(os.path.splitext(filename)[1])
        elif fn_lower.endswith(('.mp3', '.wav', '.ogg', '.flac', '.m4a')):
            out_ext = request.form.get('aud_format', '.wav')
            if out_ext == 'auto':
                out_ext = os.path.splitext(filename)[1].lower()
        else:
            out_ext = options['vid_format']
        
        # Capture Resolution Details
        req_w, req_h = request.form.get('resize_w'), request.form.get('resize_h')
        if req_w and req_w.isdigit(): options['target_w'] = int(req_w)
        if req_h and req_h.isdigit(): options['target_h'] = int(req_h)

        if action == "scramble":
            options.update({
                'process_video': request.form.get('enc_video') == 'true',
                'process_audio': request.form.get('enc_audio') == 'true',
                'reverse': False,
                'cols': int(request.form.get('cols', 10)) if request.form.get('cols') and request.form.get('cols').isdigit() else 10,
                'rows': int(request.form.get('rows', 10)) if request.form.get('rows') and request.form.get('rows').isdigit() else 10,
                'export_svg': request.form.get('export_svg', 'true') == 'true',
                'export_timeline': request.form.get('export_timeline', 'true') == 'true'
            })
            if options.get('video_encrypt_mode') == 'packed':
                # Packed: composite only; no audio scrambling, no |a key tag.
                options['process_audio'] = False
            
            sid = request.form.get('sid', '').strip() or secrets.token_hex(4)
            options['seed'] = hash_str(sid)
            options['aud_key'] = hash_str(sid)

            # Central video/image processing
            center_path = None
            is_center = request.form.get('center_mode') == 'true'
            if is_center:
                if 'center_file' in request.files and request.files['center_file'].filename:
                    center_file = request.files['center_file']
                    center_path = os.path.join(INPUT_FOLDER, f"center_{center_file.filename}")
                    center_file.save(center_path)
                    options['center'] = True
                    options['center_path'] = center_path
                elif request.form.get('center_vault_filename'):
                    c_name = os.path.basename(request.form.get('center_vault_filename'))
                    c_folder = request.form.get('center_vault_folder', 'input')
                    c_dir = ENCRYPTED_FOLDER if c_folder == 'encrypted' else (DECRYPTED_FOLDER if c_folder == 'decrypted' else INPUT_FOLDER)
                    center_path = os.path.join(c_dir, c_name)
                    if not os.path.exists(center_path):
                        center_path = os.path.join(INPUT_FOLDER, c_name)
                    if os.path.exists(center_path):
                        options['center'] = True
                        options['center_path'] = center_path

            # Custom L/R replacement audio (uploads or vault picks)
            for _ch in ('l', 'r'):
                _up_key = f'custom_audio_{_ch}'
                if _up_key in request.files and request.files[_up_key].filename:
                    _up = request.files[_up_key]
                    _cp = os.path.join(INPUT_FOLDER, f"audio_{_ch}_{os.path.basename(_up.filename)}")
                    _up.save(_cp)
                    options[_up_key] = _cp
                elif request.form.get(f'{_up_key}_vault'):
                    _vn = os.path.basename(request.form.get(f'{_up_key}_vault'))
                    for _fld in (INPUT_FOLDER, ENCRYPTED_FOLDER, DECRYPTED_FOLDER):
                        _cand = os.path.join(_fld, _vn)
                        if os.path.exists(_cand):
                            options[_up_key] = _cand
                            break

            # Construct key string with all audio options embedded
            method_tag = 'ainv'
            if options['aud_method'] == 'band_scramble':
                method_tag = 'abs'
            elif options['aud_method'] == 'combined':
                method_tag = 'acb'

            if options['process_video'] and options['process_audio']:
                key = f"{options['cols']}x{options['rows']}|{sid}"
                if options.get('center'):
                    key += format_center_key(options.get('center_size', '1/4'))
                elif parse_grid_align(options.get('grid_align')) > 0:
                    key += f"|ga_{parse_grid_align(options.get('grid_align'))}"
                if parse_guard_band(options.get('guard_band')) > 0:
                    key += f"|gb_{parse_guard_band(options.get('guard_band'))}"
                if options.get('color_invert') == 'full':
                    key += "|ci_all"
                elif options.get('color_invert') == 'blocks':
                    key += "|ci_blk"
                if parse_temporal_split(options.get('temporal_split')) >= 2:
                    key += format_temporal_split_tag(options.get('temporal_split'), options.get('temporal_interval', 1.0))
                        
                # Append video encryption mode tag
                if options['video_encrypt_mode'] == 'center':
                    key += "|em_cnt"
                elif options['video_encrypt_mode'] == 'both':
                    key += "|em_both"
                elif options['video_encrypt_mode'] == 'packed':
                    key += "|em_pack"
                    
                key += "|a"
                key += f"|{method_tag}"
                key += f"|as_{options['aud_splits']}"
                key += f"|cf_{options['carrier_freq']}"
                if options.get('dual_track'):
                    key += "|dm"
                _routed_key = bool(options.get('custom_audio_l') or options.get('custom_audio_r'))
                if not _routed_key:
                    _el = options.get('track_l_source', 'background')
                    _er = options.get('track_r_source', 'background')
                    _routed_key = (_el != 'background' or _er != 'center')
                if _routed_key:
                    key += "|ca"
                    if not options.get('track_l_enc', True):
                        key += "|cal0"
                    if not options.get('track_r_enc', True):
                        key += "|car0"
                if options.get('vol_factor', 1.0) != 1.0:
                    key += f"|v_{options['vol_factor']}"
                    
                # Append audio track selection tag
                if options['aud_track'] == 'left':
                    key += "|at_l"
                elif options['aud_track'] == 'right':
                    key += "|at_r"
            elif options['process_audio']:
                # For audio-only, encode the seed so it affects the audio permutation and is visible in the key
                key = f"|a|{sid}"
                key += f"|{method_tag}"
                key += f"|as_{options['aud_splits']}"
                key += f"|cf_{options['carrier_freq']}"
                if options.get('vol_factor', 1.0) != 1.0:
                    key += f"|v_{options['vol_factor']}"
                    
                # Append audio track selection tag
                if options['aud_track'] == 'left':
                    key += "|at_l"
                elif options['aud_track'] == 'right':
                    key += "|at_r"
            else:
                key = f"{options['cols']}x{options['rows']}|{sid}"
                if options.get('center'):
                    key += format_center_key(options.get('center_size', '1/4'))
                elif parse_grid_align(options.get('grid_align')) > 0:
                    key += f"|ga_{parse_grid_align(options.get('grid_align'))}"
                if parse_guard_band(options.get('guard_band')) > 0:
                    key += f"|gb_{parse_guard_band(options.get('guard_band'))}"
                if options.get('color_invert') == 'full':
                    key += "|ci_all"
                elif options.get('color_invert') == 'blocks':
                    key += "|ci_blk"
                if parse_temporal_split(options.get('temporal_split')) >= 2:
                    key += format_temporal_split_tag(options.get('temporal_split'), options.get('temporal_interval', 1.0))
                        
                # Append video encryption mode tag
                if options['video_encrypt_mode'] == 'center':
                    key += "|em_cnt"
                elif options['video_encrypt_mode'] == 'both':
                    key += "|em_both"
                elif options['video_encrypt_mode'] == 'packed':
                    key += "|em_pack"

            out_path = os.path.join(ENCRYPTED_FOLDER, f"locked_{base_name}{out_ext}")
            LiveDebugger.log("Start Process", f"Encrypting '{filename}' -> '{out_path}' | Key: '{key}'", level="INFO", module="HTTP", extra="Modules: Flask, core.pipeline")
            process_media(path, out_path, options, task_progress, task_id)
            report_auto_quality(out_path, options, module_name='HTTP')
            LiveDebugger.log("Process Complete", f"Successfully encrypted and saved output file: '{out_path}'", level="INFO", module="HTTP", extra="Modules: Flask, core.pipeline, os")

            # Auto-save the key next to the encrypted media file
            key_path = save_key_file(os.path.basename(out_path), key)
            if key_path:
                LiveDebugger.log("Save Key", f"Auto-saved encryption key to: {key_path}", level="INFO", module="HTTP", extra="Modules: os")

            return jsonify({"status": "ok", "key": key, "file": out_path})

        elif action == "unscramble":
            raw_key = clean_key(request.form.get('key'))
            options.update({
                'process_audio': False,
                'process_video': False,
                'reverse': True,
                'center': False,
                'center_size': '1/4',
                'aud_method': 'inversion',
                'aud_splits': 10,
                'vol_factor': 1.0,
                'dual_track': False,
                'video_encrypt_mode': 'external',
                'aud_track': 'both',
                'has_custom_audio': False,
                'track_l_enc': True,
                'track_r_enc': True,
                'grid_align': 'off',
                'guard_band': 0,
                'color_invert': 'off',
                'temporal_split': 0,
                'temporal_interval': 1.0,
            })
            
            if raw_key.startswith("|a"):
                options['process_audio'] = True
                parts = raw_key.split('|')
                # The part after |a is the seed, if it is not a tag
                if len(parts) > 2:
                    p2 = parts[2]
                    if not (p2.startswith('am_') or p2.startswith('as_') or p2.startswith('cf_') or p2.startswith('v_') or p2 in ['abs', 'acb', 'ainv', 'inversion', 'band_scramble', 'combined'] or p2.startswith('at_')):
                        options['seed'] = hash_str(p2)
                        options['aud_key'] = hash_str(p2)
                for part in parts[2:]:
                    if part.startswith('am_'):
                        options['aud_method'] = part[3:]
                    elif part == 'abs':
                        options['aud_method'] = 'band_scramble'
                    elif part == 'acb':
                        options['aud_method'] = 'combined'
                    elif part == 'ainv':
                        options['aud_method'] = 'inversion'
                    elif part.startswith('as_'):
                        options['aud_splits'] = int(part[3:])
                    elif part.startswith('cf_'):
                        options['carrier_freq'] = int(part[3:])
                    elif part.startswith('v_'):
                        options['vol_factor'] = float(part[2:])
                    elif part.startswith('ga_'):
                        options['grid_align'] = part[3:]
                    elif part.startswith('gb_'):
                        options['guard_band'] = parse_guard_band(part[3:])
                    elif part == 'ci_all':
                        options['color_invert'] = 'full'
                    elif part == 'ci_blk':
                        options['color_invert'] = 'blocks'
                    elif part.startswith('ts') and len(part) > 2 and part[2].isdigit():
                        _ts_n, _ts_iv = parse_temporal_split_tag(part)
                        options['temporal_split'] = _ts_n
                        options['temporal_interval'] = _ts_iv
                    elif part == 'at_l':
                        options['aud_track'] = 'left'
                    elif part == 'at_r':
                        options['aud_track'] = 'right'
            else:
                parts = raw_key.split('|')
                dim = parts[0]
                seed_str = parts[1]
                
                options['process_video'] = True
                options['cols'], options['rows'] = map(int, dim.split('x'))
                options['seed'] = hash_str(seed_str)
                options['aud_key'] = hash_str(seed_str)
                
                for part in parts[2:]:
                    if part == 'a':
                        options['process_audio'] = True
                    elif part == 'c':
                        options['center'] = True
                        options['center_size'] = '1/4'
                    elif part.startswith('c_'):
                        options['center'] = True
                        options['center_size'] = part[2:]
                    elif part == 'dm':
                        options['dual_track'] = True
                    elif part == 'ca':
                        options['has_custom_audio'] = True
                    elif part == 'cal0':
                        options['has_custom_audio'] = True
                        options['track_l_enc'] = False
                    elif part == 'car0':
                        options['has_custom_audio'] = True
                        options['track_r_enc'] = False
                    elif part == 'em_ext':
                        options['video_encrypt_mode'] = 'external'
                    elif part == 'em_cnt':
                        options['video_encrypt_mode'] = 'center'
                    elif part == 'em_both':
                        options['video_encrypt_mode'] = 'both'
                    elif part == 'em_pack':
                        options['video_encrypt_mode'] = 'packed'
                    elif part == 'at_l':
                        options['aud_track'] = 'left'
                    elif part == 'at_r':
                        options['aud_track'] = 'right'
                    elif part.startswith('am_'):
                        options['process_audio'] = True
                        options['aud_method'] = part[3:]
                    elif part == 'abs':
                        options['process_audio'] = True
                        options['aud_method'] = 'band_scramble'
                    elif part == 'acb':
                        options['process_audio'] = True
                        options['aud_method'] = 'combined'
                    elif part == 'ainv':
                        options['process_audio'] = True
                        options['aud_method'] = 'inversion'
                    elif part.startswith('as_'):
                        options['aud_splits'] = int(part[3:])
                    elif part.startswith('cf_'):
                        options['carrier_freq'] = int(part[3:])
                    elif part.startswith('v_'):
                        options['vol_factor'] = float(part[2:])
                    elif part.startswith('ga_'):
                        options['grid_align'] = part[3:]
                    elif part.startswith('gb_'):
                        options['guard_band'] = parse_guard_band(part[3:])
                    elif part == 'ci_all':
                        options['color_invert'] = 'full'
                    elif part == 'ci_blk':
                        options['color_invert'] = 'blocks'
                    elif part.startswith('ts') and len(part) > 2 and part[2].isdigit():
                        _ts_n, _ts_iv = parse_temporal_split_tag(part)
                        options['temporal_split'] = _ts_n
                        options['temporal_interval'] = _ts_iv

            out_path = os.path.join(DECRYPTED_FOLDER, f"restored_{base_name}{out_ext}")
            LiveDebugger.log("Start Process", f"Decrypting '{filename}' -> '{out_path}' | Key: '{raw_key}'", level="INFO", module="HTTP", extra="Modules: Flask, core.pipeline")
            process_media(path, out_path, options, task_progress, task_id)
            LiveDebugger.log("Process Complete", f"Successfully decrypted and saved output file: '{out_path}'", level="INFO", module="HTTP", extra="Modules: Flask, core.pipeline, os")
            return jsonify({"status": "ok", "file": out_path})

    except Exception as e:
        tb = traceback.format_exc()
        diagnostic = LiveDebugger.analyze_exception(e, module_name="HTTP", func_name="process_api")
        return jsonify({
            "status": "error",
            "message": str(e),
            "traceback": tb,
            "diagnostic": diagnostic
        })

@app.route('/api/job/start', methods=['POST'])
def start_job_api():
    try:
        action = request.form.get('action', 'scramble')
        files_info = []

        # 1. Check for uploaded files (multi-file support: request.files.getlist('files') or request.files.get('file'))
        uploaded_files = request.files.getlist('files')
        if not uploaded_files and 'file' in request.files:
            uploaded_files = [request.files['file']]

        for f in uploaded_files:
            if f and f.filename:
                safe_name = os.path.basename(f.filename)
                save_path = os.path.join(INPUT_FOLDER, safe_name)
                f.save(save_path)
                files_info.append({
                    'filename': safe_name,
                    'path': save_path,
                    'display_name': safe_name
                })

        # 2. Check for vault files
        vault_raw = request.form.get('vault_filenames')
        if vault_raw:
            try:
                v_list = json.loads(vault_raw)
            except Exception:
                v_list = [s.strip() for s in vault_raw.split(',') if s.strip()]
            v_folder = request.form.get('vault_folder', 'input')
            target_dir = ENCRYPTED_FOLDER if v_folder == 'encrypted' else (DECRYPTED_FOLDER if v_folder == 'decrypted' else INPUT_FOLDER)
            for v_name in v_list:
                safe_vname = os.path.basename(v_name)
                v_path = os.path.join(target_dir, safe_vname)
                if os.path.exists(v_path):
                    files_info.append({
                        'filename': safe_vname,
                        'path': v_path,
                        'display_name': safe_vname
                    })
        elif request.form.get('vault_filename'):
            v_name = os.path.basename(request.form.get('vault_filename'))
            v_folder = request.form.get('vault_folder', 'input')
            target_dir = ENCRYPTED_FOLDER if v_folder == 'encrypted' else (DECRYPTED_FOLDER if v_folder == 'decrypted' else INPUT_FOLDER)
            v_path = os.path.join(target_dir, v_name)
            if os.path.exists(v_path):
                files_info.append({
                    'filename': v_name,
                    'path': v_path,
                    'display_name': v_name
                })

        if not files_info:
            return jsonify({"status": "error", "message": "No media files provided to process."}), 400

        # Central file support
        center_path = None
        if 'center_file' in request.files and request.files['center_file'].filename:
            c_file = request.files['center_file']
            center_path = os.path.join(INPUT_FOLDER, f"center_{os.path.basename(c_file.filename)}")
            c_file.save(center_path)
        elif request.form.get('center_vault_filename'):
            c_name = os.path.basename(request.form.get('center_vault_filename'))
            c_folder = request.form.get('center_vault_folder', 'input')
            c_dir = ENCRYPTED_FOLDER if c_folder == 'encrypted' else (DECRYPTED_FOLDER if c_folder == 'decrypted' else INPUT_FOLDER)
            cp = os.path.join(c_dir, c_name)
            if not os.path.exists(cp):
                cp = os.path.join(INPUT_FOLDER, c_name)
            if os.path.exists(cp):
                center_path = cp

        # Custom Audio Tracks support
        custom_audio_l_path = None
        if 'custom_audio_l' in request.files and request.files['custom_audio_l'].filename:
            cal_file = request.files['custom_audio_l']
            custom_audio_l_path = os.path.join(INPUT_FOLDER, f"audio_l_{os.path.basename(cal_file.filename)}")
            cal_file.save(custom_audio_l_path)
        elif request.form.get('custom_audio_l_vault'):
            v_name = os.path.basename(request.form.get('custom_audio_l_vault'))
            for fld in [INPUT_FOLDER, ENCRYPTED_FOLDER, DECRYPTED_FOLDER]:
                cand = os.path.join(fld, v_name)
                if os.path.exists(cand):
                    custom_audio_l_path = cand
                    break

        custom_audio_r_path = None
        if 'custom_audio_r' in request.files and request.files['custom_audio_r'].filename:
            car_file = request.files['custom_audio_r']
            custom_audio_r_path = os.path.join(INPUT_FOLDER, f"audio_r_{os.path.basename(car_file.filename)}")
            car_file.save(custom_audio_r_path)
        elif request.form.get('custom_audio_r_vault'):
            v_name = os.path.basename(request.form.get('custom_audio_r_vault'))
            for fld in [INPUT_FOLDER, ENCRYPTED_FOLDER, DECRYPTED_FOLDER]:
                cand = os.path.join(fld, v_name)
                if os.path.exists(cand):
                    custom_audio_r_path = cand
                    break

        form_data = dict(request.form)
        if center_path:
            form_data['center_path'] = center_path
        if custom_audio_l_path:
            form_data['custom_audio_l'] = custom_audio_l_path
        if custom_audio_r_path:
            form_data['custom_audio_r'] = custom_audio_r_path

        ok, msg, jid = job_manager.start_job(action, files_info, form_data)
        if not ok:
            return jsonify({"status": "error", "message": msg, "job_id": jid}), 409

        return jsonify({"status": "ok", "job_id": jid, "total_files": len(files_info)})

    except Exception as e:
        tb = traceback.format_exc()
        diag = LiveDebugger.analyze_exception(e, module_name="HTTP", func_name="start_job_api")
        return jsonify({"status": "error", "message": str(e), "traceback": tb, "diagnostic": diag}), 500

@app.route('/api/detect_optical_markers', methods=['POST'])
def detect_optical_markers_api():
    try:
        from core.crypto import detect_optical_markers
        import cv2
        import numpy as np

        img = None
        if 'file' in request.files and request.files['file'].filename:
            file_bytes = np.frombuffer(request.files['file'].read(), np.uint8)
            img = cv2.imdecode(file_bytes, cv2.IMREAD_COLOR)
        elif request.form.get('vault_filename'):
            v_name = os.path.basename(request.form.get('vault_filename'))
            v_folder = request.form.get('vault_folder', 'encrypted')
            target_dir = ENCRYPTED_FOLDER if v_folder == 'encrypted' else (DECRYPTED_FOLDER if v_folder == 'decrypted' else INPUT_FOLDER)
            f_path = os.path.join(target_dir, v_name)
            if os.path.exists(f_path):
                ext = os.path.splitext(f_path)[1].lower()
                if ext in ['.mp4', '.mov', '.avi', '.mkv', '.webm']:
                    cap = cv2.VideoCapture(f_path)
                    ret, frame = cap.read()
                    cap.release()
                    if ret:
                        img = frame
                else:
                    img = cv2.imread(f_path)

        if img is None:
            return jsonify({"status": "error", "message": "Could not read media file or image frame."}), 400

        placement = request.form.get('marker_placement', 'outside')
        roi = detect_optical_markers(img, placement=placement)
        if roi:
            return jsonify({"status": "ok", "roi": roi, "placement": placement})
        else:
            return jsonify({"status": "not_found", "message": "No optical markers detected."})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

@app.route('/api/scan_qr', methods=['POST'])
def scan_qr_api():
    try:
        import cv2
        import numpy as np

        img = None
        # The UI uploads this field as 'qr_image'; older callers use 'file'.
        uploaded = request.files.get('qr_image') or request.files.get('file')
        if uploaded and uploaded.filename:
            file_bytes = np.frombuffer(uploaded.read(), np.uint8)
            img = cv2.imdecode(file_bytes, cv2.IMREAD_COLOR)
        elif request.form.get('vault_filename'):
            v_name = os.path.basename(request.form.get('vault_filename'))
            f_path = os.path.join(ENCRYPTED_FOLDER, v_name)
            if not os.path.exists(f_path):
                f_path = os.path.join(INPUT_FOLDER, v_name)
            if os.path.exists(f_path):
                img = cv2.imread(f_path)

        if img is None:
            return jsonify({"status": "error", "message": "No image provided."}), 400

        detector = cv2.QRCodeDetector()
        decoded_text, points, _ = detector.detectAndDecode(img)
        if decoded_text:
            return jsonify({"status": "ok", "key": decoded_text.strip()})
        else:
            return jsonify({"status": "not_found", "message": "No QR code detected in image."})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500


@app.route('/api/job/status', methods=['GET'])
def get_job_status_api():
    status = job_manager.get_status()
    return jsonify(status)

@app.route('/api/job/cancel', methods=['POST'])
def cancel_job_api():
    ok, msg = job_manager.cancel_job()
    return jsonify({"status": "ok" if ok else "error", "message": msg})

@app.route('/api/save_key', methods=['POST'])
def save_key_api():
    data = request.json or {}
    filename = data.get('filename', '')
    key = data.get('key', '')
    if not filename or not key:
        return jsonify({"success": False, "error": "filename and key are required"}), 400
    key_path = save_key_file(filename, clean_key(key))
    if key_path:
        LiveDebugger.log("Save Key", f"Saved encryption key file to: {key_path}", level="INFO", module="HTTP", extra="Modules: os")
        return jsonify({"success": True, "path": key_path})
    return jsonify({"success": False, "error": "Could not write key file"})

@app.route('/api/save_debug_log', methods=['POST'])
def save_debug_log():
    try:
        filepath = LiveDebugger.save_to_file()
        if filepath:
            LiveDebugger.log("Save Debug Log", f"Saved debug log to: {filepath}", level="INFO", module="HTTP", extra="Modules: os, datetime")
            return jsonify({"success": True, "path": filepath})
        else:
            return jsonify({"success": False, "error": "Could not determine path"})
    except Exception as e:
        return jsonify({"success": False, "error": str(e)})

# --- VAULT APIS ---
@app.route('/api/vault', methods=['GET'])
def list_vault():
    folder = request.args.get('folder', 'input')
    if folder == 'input':
        target_dir = INPUT_FOLDER
    elif folder == 'encrypted':
        target_dir = ENCRYPTED_FOLDER
    elif folder == 'decrypted':
        target_dir = DECRYPTED_FOLDER
    else:
        return jsonify({"error": "invalid folder"}), 400
        
    if not os.path.exists(target_dir):
        return jsonify({"files": []})
        
    files = [f for f in os.listdir(target_dir) if os.path.isfile(os.path.join(target_dir, f))]
    # Sort files by modification/creation time in descending order (newest first)
    files.sort(key=lambda x: os.path.getmtime(os.path.join(target_dir, x)), reverse=True)
    return jsonify({"files": files})

@app.route('/vault/<folder>/<path:filename>')
def serve_vault_file(folder, filename):
    if folder == 'input':
        target_dir = INPUT_FOLDER
    elif folder == 'encrypted':
        target_dir = ENCRYPTED_FOLDER
    elif folder == 'decrypted':
        target_dir = DECRYPTED_FOLDER
    else:
        return "Invalid folder", 400
        
    path = os.path.join(target_dir, filename)
    if not os.path.exists(path):
        return "File not found", 404
        
    mime, _ = mimetypes.guess_type(path)
    return send_file(path, conditional=True, mimetype=mime)

def _vault_query_path():
    """Resolve a vault file from query parameters.

    Tunnel proxies can decode %23 in a URL path to '#', which turns the rest
    of the path into a fragment before Flask ever sees it. Filenames that
    start with '#' therefore break path-based routes. Query strings keep the
    whole filename intact, so serve/download/delete below use this helper.
    """
    folder = request.args.get('folder', 'input')
    filename = request.args.get('filename', '')
    if folder == 'input':
        target_dir = INPUT_FOLDER
    elif folder == 'encrypted':
        target_dir = ENCRYPTED_FOLDER
    elif folder == 'decrypted':
        target_dir = DECRYPTED_FOLDER
    else:
        return None, None, (jsonify({"error": "invalid folder"}), 400)
    if not filename or os.path.basename(filename) != filename:
        return None, None, (jsonify({"error": "invalid filename"}), 400)
    return target_dir, os.path.join(target_dir, filename), None

@app.route('/api/vault/serve', methods=['GET'])
def serve_vault_file_query():
    _, path, error = _vault_query_path()
    if error:
        return error
    if not os.path.exists(path):
        return "File not found", 404
    mime, _ = mimetypes.guess_type(path)
    return send_file(path, conditional=True, mimetype=mime)

@app.route('/api/vault/download', methods=['GET'])
def download_vault_file():
    _, path, error = _vault_query_path()
    if error:
        return error
    if not os.path.exists(path):
        return "File not found", 404
    mime, _ = mimetypes.guess_type(path)
    return send_file(path, as_attachment=True, download_name=os.path.basename(path), mimetype=mime)

@app.route('/api/vault/delete', methods=['POST'])
def delete_vault_file_query():
    data = request.json or {}
    folder = data.get('folder', 'input')
    filename = data.get('filename', '')
    if folder == 'input':
        target_dir = INPUT_FOLDER
    elif folder == 'encrypted':
        target_dir = ENCRYPTED_FOLDER
    elif folder == 'decrypted':
        target_dir = DECRYPTED_FOLDER
    else:
        return jsonify({"error": "invalid folder"}), 400
    if not filename or os.path.basename(filename) != filename:
        return jsonify({"error": "invalid filename"}), 400
    path = os.path.join(target_dir, filename)
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError as e:
            return jsonify({"error": f"Could not delete file: {e}"}), 500
        return jsonify({"status": "ok"})
    return jsonify({"status": "not_found"}), 404

@app.route('/api/vault/<folder>/<path:filename>', methods=['DELETE'])
def delete_vault_file(folder, filename):
    if folder == 'input':
        target_dir = INPUT_FOLDER
    elif folder == 'encrypted':
        target_dir = ENCRYPTED_FOLDER
    elif folder == 'decrypted':
        target_dir = DECRYPTED_FOLDER
    else:
        return jsonify({"error": "invalid folder"}), 400
    path = os.path.join(target_dir, filename)
    if os.path.exists(path):
        os.remove(path)
        return jsonify({"status": "ok"})
    return jsonify({"status": "not_found"}), 404

@app.route('/api/open_folder', methods=['POST'])
def open_folder():
    data = request.json or {}
    folder = data.get('folder', 'input')
    if folder == 'input':
        target_dir = INPUT_FOLDER
    elif folder == 'encrypted':
        target_dir = ENCRYPTED_FOLDER
    elif folder == 'decrypted':
        target_dir = DECRYPTED_FOLDER
    else:
        target_dir = VAULT_FOLDER
    
    try:
        os.startfile(os.path.abspath(target_dir))
    except AttributeError:
        pass
    return jsonify({"status": "ok"})

@app.route('/api/open_file', methods=['POST'])
def open_file():
    data = request.json or {}
    folder = data.get('folder', 'input')
    filename = data.get('filename')
    if not filename:
        return jsonify({"error": "filename required"}), 400
        
    if folder == 'input':
        target_dir = INPUT_FOLDER
    elif folder == 'encrypted':
        target_dir = ENCRYPTED_FOLDER
    elif folder == 'decrypted':
        target_dir = DECRYPTED_FOLDER
    else:
        return jsonify({"error": "invalid folder"}), 400
        
    path = os.path.join(target_dir, filename)
    if not os.path.exists(path):
        return jsonify({"error": "file not found"}), 404
        
    try:
        if platform.system() == "Windows":
            os.startfile(os.path.abspath(path))
        elif platform.system() == "Darwin":
            import subprocess
            subprocess.call(["open", os.path.abspath(path)])
        else:
            import subprocess
            subprocess.call(["xdg-open", os.path.abspath(path)])
    except Exception as e:
        return jsonify({"error": str(e)}), 500
        
    return jsonify({"status": "ok"})

if __name__ == '__main__':
    if '--headless' in sys.argv:
        # No Flask server, no tunnel, no browser — same JobManager/routes as UI.
        from core.headless import run as headless_run
        sys.exit(headless_run(
            sys.argv[1:], app=app, job_manager=job_manager,
            save_key_file=save_key_file, resolve_auto_quality=resolve_auto_quality,
            sanitize_audio_sr=sanitize_audio_sr,
            input_folder=INPUT_FOLDER, encrypted_folder=ENCRYPTED_FOLDER,
            decrypted_folder=DECRYPTED_FOLDER))

    parser = argparse.ArgumentParser(description="Media-Encrypt Studio Local Server")
    parser.add_argument("--port", type=int, default=5050, help="Port to run Flask server on")
    parser.add_argument("--host", type=str, default=None, help="Host to bind Flask server to")
    parser.add_argument("--layout", type=str, default=None, choices=["desktop", "mobile"],
                        help="Responsive Web Design layout: desktop (default, unchanged UI) or mobile (compact touch-friendly scale). "
                             "WEB_LAYOUT env is used as a fallback; plain `python main.py` always runs desktop.")
    args = parser.parse_args()

    PORT = args.port
    host = args.host

    if args.layout:
        WEB_LAYOUT = args.layout
    elif os.environ.get("WEB_LAYOUT", "").strip().lower() in ("desktop", "mobile"):
        WEB_LAYOUT = os.environ["WEB_LAYOUT"].strip().lower()
    else:
        WEB_LAYOUT = "desktop"
    print(f"Web layout: {WEB_LAYOUT.upper()}")
    
    if is_colab():
        host = host or '0.0.0.0'
        from google.colab.output import eval_js
        public_url = eval_js(f"google.colab.kernel.proxyPort({PORT})")
        disp_mode = os.environ.get("COLAB_DISPLAY_MODE", "url")
        print("\n" + "="*70)
        print("Running in Google Colab environment!")
        print(f"Interface Mode: {disp_mode.upper()}")
        print("Please click the link below to open the Media-Encrypt Studio interface:")
        print(public_url)
        print("="*70 + "\n")
        app.run(host=host, port=PORT, debug=False)
    else:
        host = host or '127.0.0.1'
        use_webview = False
        if platform.system() == "Windows":
            try:
                import webview
                use_webview = True
            except ImportError:
                print("pywebview not found. Attempting to install pywebview for standalone window support...")
                try:
                    import subprocess
                    import sys
                    subprocess.check_call([sys.executable, "-m", "pip", "install", "pywebview"])
                    import webview
                    use_webview = True
                    print("pywebview successfully installed!")
                except Exception as e:
                    print(f"Could not auto-install pywebview: {e}")
                    print("Tip: Install 'pywebview' to run this app in a dedicated app window (pip install pywebview)")
                
        if use_webview:
            import webview
            from threading import Thread
            # Start Flask server in background thread
            t = Thread(target=lambda: app.run(host=host, port=PORT, debug=False, use_reloader=False))
            t.daemon = True
            t.start()
            
            # Start standalone app window
            print("Starting Media-Encrypt Studio in Webview window...")
            api = WebviewApi()
            window = webview.create_window("Media-Encrypt Studio", f"http://{host}:{PORT}", width=1020, height=820, js_api=api)
            api.set_window(window)
            webview.start()
        else:
            webbrowser.open(f"http://{host}:{PORT}")
            app.run(host=host, port=PORT, debug=False)
