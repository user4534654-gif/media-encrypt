"""Headless CLI for Media-Encrypt Studio.

Invoked as ``python main.py --headless <command> ...``. The server is never
started. Processing goes through the same JobManager the web UI uses, and
HTTP-only helpers (URL downloader, QR scan, vault, marker detection) go
through a Flask test client against the same route functions — so the CLI
cannot drift from the UI feature set.

stdout carries only the result (or ``--json``); LiveDebugger output is sent
to stderr (or discarded with ``--quiet``).
"""

import argparse
import io
import json
import os
import shutil
import sys
import time

from core.crypto import generate_qr_code
from core.metadata_prober import is_image_filename, probe_media_file

IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.webp', '.avif', '.bmp', '.gif')
AUDIO_EXTS = ('.mp3', '.wav', '.ogg', '.flac', '.m4a')


def _media_kind(path):
    lower = str(path).lower()
    if is_image_filename(lower) or lower.endswith(IMAGE_EXTS):
        return 'image'
    if lower.endswith(AUDIO_EXTS):
        return 'audio'
    return 'video'

ENCRYPT_COMMANDS = ('encrypt', 'scramble')
DECRYPT_COMMANDS = ('decrypt', 'unscramble')


class CLIError(Exception):
    """User-facing CLI error (exit code 1, no traceback)."""


def _json_arg(value):
    """Accept inline JSON, an @file path, or a path to a .json file."""
    if value is None or isinstance(value, (dict, list)):
        return value
    text = str(value).strip()
    if text.startswith('@'):
        target = text[1:]
    elif text.endswith('.json') and os.path.isfile(text):
        target = text
    else:
        target = None
    if target:
        try:
            with open(target, 'r', encoding='utf-8') as fh:
                return json.load(fh)
        except Exception as exc:
            raise argparse.ArgumentTypeError(f"cannot read JSON from {target}: {exc}") from exc
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise argparse.ArgumentTypeError(f"invalid JSON: {exc}") from exc


def _set_field(form, key, value, as_json=False):
    if value is None:
        return
    if isinstance(value, bool):
        form[key] = 'true' if value else 'false'
    elif as_json:
        form[key] = json.dumps(value, ensure_ascii=False)
    else:
        form[key] = str(value)


def _add_processing_args(sp, decrypt=False):
    sp.add_argument('inputs', nargs='+', help='media paths or vault filenames')
    sp.add_argument('--config', type=_json_arg,
                    help='JSON object of UI form fields; explicit flags override it')
    sp.add_argument('--out', help='copy results into this directory (default: vault folder)')
    sp.add_argument('--vault-folder', choices=('input', 'encrypted', 'decrypted'), default='input',
                    help='folder used when an input is a bare vault filename (default: input)')

    sp.add_argument('--key', help='decryption key (decrypt only)')
    sp.add_argument('--cols', type=int)
    sp.add_argument('--rows', type=int)
    sp.add_argument('--seed', dest='sid', type=int)
    sp.add_argument('--no-video', dest='enc_video', action='store_false', default=None)
    sp.add_argument('--video', dest='enc_video', action='store_true', default=None)
    sp.add_argument('--no-audio', dest='enc_audio', action='store_false', default=None)
    sp.add_argument('--audio', dest='enc_audio', action='store_true', default=None)

    sp.add_argument('--format', dest='vid_format', help='video container (.mp4/.mkv/...)')
    sp.add_argument('--vid-format')
    sp.add_argument('--img-format')
    sp.add_argument('--aud-format')
    sp.add_argument('--codec', dest='vid_codec')
    sp.add_argument('--vid-codec')
    sp.add_argument('--preset', dest='vid_preset')
    sp.add_argument('--vid-preset')
    sp.add_argument('--bitrate', dest='vid_bitrate')
    sp.add_argument('--vid-bitrate')
    sp.add_argument('--auto-quality-mode', choices=('smart', 'size'), default=None,
                    help='smart (CRF + adaptive ceiling) or size (strict pct target)')
    sp.add_argument('--auto-quality-pct', type=int)
    sp.add_argument('--wave', dest='vid_bitrate_envelope', type=_json_arg,
                    help='bitrate wave JSON (inline, @file, or .json path)')

    sp.add_argument('--spatial', dest='spatial_compression_mode', choices=('off', 'priority', 'zone'))
    sp.add_argument('--zone-strength', dest='zone_priority_strength', type=int)
    sp.add_argument('--scramble-tune', action='store_true', default=None)
    sp.add_argument('--no-scramble-tune', dest='scramble_tune', action='store_false', default=None)
    sp.add_argument('--grid-align', dest='grid_align', choices=('off', '8', '16', '32'),
                    help='macroblock-aligned tile grid for ordinary video (experimental)')
    sp.add_argument('--guard-band', dest='guard_band', choices=('off', '0', '1', '2', '4'),
                    help='tile guard band padding in px per side (seam protection)')
    sp.add_argument('--color-invert', dest='color_invert', choices=('off', 'full', 'blocks'),
                    help='color inversion mode: full frame or 50/50 seeded blocks')
    sp.add_argument('--temporal-split', dest='temporal_split', choices=('off', '2', '4', '6', '8'),
                    help='split video frames into even parts alternating over time (higher quality)')
    sp.add_argument('--temporal-interval', dest='temporal_interval', type=float,
                    help='seconds between temporal split part switches (default 1.0)')
    sp.add_argument('--gpu', dest='use_gpu', action='store_true', default=None)
    sp.add_argument('--no-gpu', dest='use_gpu', action='store_false', default=None)

    sp.add_argument('--resize-w', type=int)
    sp.add_argument('--resize-h', type=int)
    sp.add_argument('--no-scale', action='store_true', default=None)

    sp.add_argument('--center', dest='center_path', help='center video/image path or vault filename')
    sp.add_argument('--center-file', dest='center_path', help=argparse.SUPPRESS)
    sp.add_argument('--center-size')
    sp.add_argument('--encrypt-mode', dest='video_encrypt_mode',
                    choices=('external', 'center', 'both', 'packed'))
    sp.add_argument('--center-end', dest='center_end_action', choices=('loop', 'freeze', 'black'))
    sp.add_argument('--outer-end', dest='outer_end_action', choices=('stop', 'freeze', 'black', 'loop'))
    sp.add_argument('--center-aud', dest='center_aud_action', choices=('silence', 'loop'))

    sp.add_argument('--aud-sr')
    sp.add_argument('--aud-codec')
    sp.add_argument('--aud-bitrate')
    sp.add_argument('--aud-method', choices=('inversion', 'band_scramble', 'combined'))
    sp.add_argument('--aud-splits', type=int)
    sp.add_argument('--carrier-freq', type=int)
    sp.add_argument('--aud-track', choices=('both', 'left', 'right'))
    sp.add_argument('--vol', type=float)
    sp.add_argument('--vol-center', type=float)
    sp.add_argument('--dual-track', action='store_true', default=None)
    sp.add_argument('--no-dual-track', dest='dual_track', action='store_false', default=None)

    sp.add_argument('--track-l-source', choices=('background', 'center', 'custom'))
    sp.add_argument('--track-r-source', choices=('background', 'center', 'custom'))
    sp.add_argument('--custom-audio-l')
    sp.add_argument('--custom-audio-r')
    sp.add_argument('--track-l-enc', action='store_true', default=None)
    sp.add_argument('--no-track-l-enc', dest='track_l_enc', action='store_false', default=None)
    sp.add_argument('--track-r-enc', action='store_true', default=None)
    sp.add_argument('--no-track-r-enc', dest='track_r_enc', action='store_false', default=None)

    sp.add_argument('--patch-roi', type=_json_arg, help='ROI JSON [x1,y1,x2,y2] or @file')
    sp.add_argument('--patch-segments', type=_json_arg, help='timed zones JSON array or @file')
    sp.add_argument('--patch-intervals', type=_json_arg, help='patch intervals JSON array or @file')
    sp.add_argument('--roi-invert', action='store_true', default=None)
    sp.add_argument('--optical-markers', action='store_true', default=None)
    sp.add_argument('--marker-placement', choices=('outside', 'inside'))

    sp.add_argument('--export-svg', action='store_true', default=None)
    sp.add_argument('--export-timeline', action='store_true', default=None)
    sp.add_argument('--generate-qr', action='store_true', default=None)
    sp.add_argument('--no-generate-qr', dest='generate_qr', action='store_false', default=None)
    sp.add_argument('--save-key', dest='save_key_file', action='store_true', default=None)
    sp.add_argument('--no-save-key', dest='save_key_file', action='store_false', default=None)


def build_parser():
    p = argparse.ArgumentParser(
        prog='main.py --headless',
        description='Media-Encrypt Studio headless CLI (full UI feature parity).')
    p.add_argument('--json', action='store_true', help='machine-readable JSON result on stdout')
    p.add_argument('--quiet', action='store_true', help='discard debugger logs')
    p.add_argument('--debug', action='store_true', help='keep debugger logs on stdout')
    sub = p.add_subparsers(dest='command', required=True)

    sp = sub.add_parser('encrypt', aliases=['scramble'], help='scramble video/image/audio')
    _add_processing_args(sp)
    sp = sub.add_parser('decrypt', aliases=['unscramble'], help='restore video/image/audio')
    _add_processing_args(sp, decrypt=True)

    sp = sub.add_parser('probe', help='probe media metadata')
    sp.add_argument('inputs', nargs='+')

    sp = sub.add_parser('vault', help='vault file management')
    vsub = sp.add_subparsers(dest='vault_command', required=True)
    vp = vsub.add_parser('list')
    vp.add_argument('--folder', choices=('input', 'encrypted', 'decrypted'), default='input')
    vp = vsub.add_parser('delete')
    vp.add_argument('name')
    vp.add_argument('--folder', choices=('input', 'encrypted', 'decrypted'), default='input')
    vp = vsub.add_parser('download')
    vp.add_argument('name')
    vp.add_argument('--folder', choices=('input', 'encrypted', 'decrypted'), default='input')
    vp.add_argument('--out', required=True, help='destination file path')
    vp = vsub.add_parser('info')
    vp.add_argument('name')
    vp.add_argument('--folder', choices=('input', 'encrypted', 'decrypted'), default='input')

    sp = sub.add_parser('download', help='fetch media by URL / yt-dlp arguments into the input vault')
    sp.add_argument('cmd', help='URL or yt-dlp arguments (as the UI URL field sends them)')
    sp.add_argument('--type', dest='media_type', choices=('video', 'audio', 'image'), default='video')
    sp.add_argument('--center', action='store_true', help='save as center media')

    sp = sub.add_parser('qr', help='QR key tools')
    qsub = sp.add_subparsers(dest='qr_command', required=True)
    qp = qsub.add_parser('generate')
    qp.add_argument('key')
    qp.add_argument('--out', required=True, help='output .png path')
    qp = qsub.add_parser('scan')
    qp.add_argument('image')

    sp = sub.add_parser('markers', help='optical marker detection')
    msub = sp.add_subparsers(dest='markers_command', required=True)
    mp = msub.add_parser('detect')
    mp.add_argument('image')
    mp.add_argument('--placement', dest='marker_placement', choices=('outside', 'inside'), default='outside')

    sp = sub.add_parser('keys', help='key file tools')
    ksub = sp.add_subparsers(dest='keys_command', required=True)
    kp = ksub.add_parser('save')
    kp.add_argument('key')
    kp.add_argument('--filename', required=True, help='encrypted output filename')
    return p


PROCESS_FIELDS = (
    'cols', 'rows', 'sid', 'enc_video', 'enc_audio', 'vid_format', 'img_format', 'aud_format',
    'vid_codec', 'vid_preset', 'vid_bitrate', 'auto_quality_mode', 'auto_quality_pct',
    'vid_bitrate_envelope', 'spatial_compression_mode', 'zone_priority_strength',
    'scramble_tune', 'grid_align', 'guard_band', 'color_invert', 'temporal_split', 'temporal_interval', 'use_gpu', 'resize_w', 'resize_h', 'no_scale',
    'center_path', 'center_size', 'video_encrypt_mode', 'center_end_action',
    'outer_end_action', 'center_aud_action', 'aud_sr', 'aud_codec', 'aud_bitrate',
    'aud_method', 'aud_splits', 'carrier_freq', 'aud_track', 'vol_factor',
    'vol_factor_center', 'dual_track', 'track_l_source', 'track_r_source',
    'custom_audio_l', 'custom_audio_r', 'track_l_enc', 'track_r_enc',
    'patch_roi', 'patch_segments', 'patch_intervals', 'roi_invert',
    'optical_markers', 'marker_placement', 'export_svg', 'export_timeline',
    'generate_qr', 'save_key_file', 'key',
)
JSON_FIELDS = ('vid_bitrate_envelope', 'patch_roi', 'patch_segments', 'patch_intervals')


def _resolve_input(name, folders, vault_folder):
    if os.path.isfile(name):
        return name, os.path.basename(name)
    for folder in (folders.get(vault_folder), folders.get('input'),
                   folders.get('encrypted'), folders.get('decrypted')):
        if not folder:
            continue
        candidate = os.path.join(folder, name)
        if os.path.isfile(candidate):
            return candidate, os.path.basename(candidate)
    raise CLIError(f"input not found: {name}")


def _build_form(args, decrypt, folders):
    form = dict(args.config or {}) if isinstance(args.config, dict) else {}
    if not isinstance(form, dict):
        raise CLIError('--config must be a JSON object of UI form fields')
    values = vars(args)
    for field in PROCESS_FIELDS:
        if field not in values:
            continue
        value = values[field]
        if value is None:
            continue
        if field == 'vol_factor':
            _set_field(form, 'vol_factor', value)
            _set_field(form, 'vol_factor_bg', value)
        elif field == 'scramble_tune':
            # The encoder tests for the literal 'on' (UI sends on/off).
            form['scramble_tune'] = 'on' if value else 'off'
        else:
            _set_field(form, field, value, as_json=field in JSON_FIELDS)
    center = args.center_path or form.get('center_path')
    if center:
        path, _ = _resolve_input(str(center), folders, 'input')
        form['center_path'] = path
        form['center_mode'] = 'true'
    for field in ('custom_audio_l', 'custom_audio_r'):
        if form.get(field):
            form[field], _ = _resolve_input(str(form[field]), folders, 'input')
    # JobManager treats a missing export flag as enabled; the UI (dev mode off)
    # sends false. Match the UI when the caller did not ask for them.
    form.setdefault('export_svg', 'false')
    form.setdefault('export_timeline', 'false')
    if decrypt:
        # The UI forces every encode setting to 'auto' for unscramble jobs.
        for field in ('vid_codec', 'vid_preset', 'vid_bitrate', 'aud_sr',
                      'aud_codec', 'aud_bitrate', 'vid_format', 'img_format',
                      'aud_format'):
            form.setdefault(field, 'auto')
        if not form.get('key') and args.key:
            form['key'] = args.key
    return form


def _wait_for_job(manager, quiet):
    last_progress = -1
    while True:
        status = manager.get_status()
        if status['progress'] != last_progress and not quiet:
            last_progress = status['progress']
            sys.stderr.write(f"progress: {last_progress}%\n")
            sys.stderr.flush()
        if status['status'] in ('completed', 'error', 'cancelled'):
            return status
        time.sleep(0.1)


def _run_processing(args, action, ctx):
    folders = {
        'input': ctx['input_folder'],
        'encrypted': ctx['encrypted_folder'],
        'decrypted': ctx['decrypted_folder'],
    }
    files_info = []
    for name in args.inputs:
        path, base = _resolve_input(name, folders, args.vault_folder)
        files_info.append({'filename': base, 'path': path, 'display_name': base})

    form = _build_form(args, action in DECRYPT_COMMANDS, folders)
    # The UI always sends enc_video/enc_audio; JobManager defaults them to
    # False when absent. Pick the same defaults from the input media types so a
    # bare `encrypt clip.mp4` really scrambles video instead of passing frames.
    kinds = {_media_kind(info['path']) for info in files_info}
    form.setdefault('enc_video', 'false' if kinds == {'audio'} else 'true')
    form.setdefault('enc_audio', 'false' if kinds == {'image'} else 'true')
    if 'action' not in form:
        form['action'] = action

    manager = ctx['job_manager']
    ok, msg, job_id = manager.start_job(action, files_info, form)
    if not ok:
        raise CLIError(f"job start failed: {msg}")
    try:
        status = _wait_for_job(manager, args.quiet)
    except KeyboardInterrupt:
        manager.cancel_job()
        status = _wait_for_job(manager, args.quiet)

    keys = list(status.get('keys') or [])
    errors = list(status.get('errors') or [])
    results = []
    for key in keys:
        out_path = key.get('path') or ''
        item = {'input': key.get('file'), 'output': out_path, 'key': key.get('key')}
        if out_path and args.out:
            os.makedirs(args.out, exist_ok=True)
            target = os.path.join(args.out, os.path.basename(out_path))
            if os.path.abspath(target) != os.path.abspath(out_path):
                shutil.copy2(out_path, target)
                item['output'] = target
            if action in ENCRYPT_COMMANDS:
                base, _ = os.path.splitext(key.get('out_file') or os.path.basename(out_path))
                for suffix in ('.key.txt', '_qr.png'):
                    side = os.path.join(ctx['encrypted_folder'], base + suffix)
                    if os.path.isfile(side):
                        shutil.copy2(side, os.path.join(args.out, os.path.basename(side)))
        results.append(item)

    return {
        'action': action,
        'status': status['status'],
        'job_id': job_id,
        'results': results,
        'errors': [e.get('error') if isinstance(e, dict) else str(e) for e in errors],
    }


def _client(ctx):
    if ctx.get('app') is None:
        raise CLIError('this command requires the Flask app context (run via main.py --headless)')
    return ctx['app'].test_client()


def _client_json(resp, what):
    try:
        data = resp.get_json()
    except Exception:
        data = None
    if resp.status_code >= 400 or not isinstance(data, dict):
        raise CLIError(f"{what} failed (HTTP {resp.status_code})")
    if data.get('error'):
        raise CLIError(f"{what} failed: {data['error']}")
    return data


def _run_probe(args, ctx):
    out = []
    for name in args.inputs:
        path, _ = _resolve_input(name, {
            'input': ctx['input_folder'], 'encrypted': ctx['encrypted_folder'],
            'decrypted': ctx['decrypted_folder']}, 'input')
        info = probe_media_file(path) or {}
        out.append({'file': path, 'info': info,
                    'size_bytes': os.path.getsize(path) if os.path.isfile(path) else 0})
    return {'files': out}


def _run_vault(args, ctx):
    client, folder = _client(ctx), args.folder
    if args.vault_command == 'list':
        data = _client_json(client.get('/api/vault', query_string={'folder': folder}), 'vault list')
        return {'folder': folder, 'files': data.get('files', [])}
    if args.vault_command == 'delete':
        data = _client_json(client.post('/api/vault/delete', json={'folder': folder, 'filename': args.name}),
                            'vault delete')
        return {'folder': folder, 'name': args.name, 'status': data.get('status')}
    if args.vault_command == 'info':
        data = _client_json(client.get('/api/vault_file_info',
                                       query_string={'folder': folder, 'filename': args.name}), 'vault info')
        return {'folder': folder, 'name': args.name, 'info': data.get('info'),
                'size_bytes': data.get('size_bytes')}
    # download
    resp = client.get('/api/vault/download', query_string={'folder': folder, 'filename': args.name})
    if resp.status_code >= 400:
        raise CLIError(f"vault download failed (HTTP {resp.status_code})")
    dest = args.out
    parent = os.path.dirname(os.path.abspath(dest))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(dest, 'wb') as fh:
        fh.write(resp.data)
    return {'folder': folder, 'name': args.name, 'out': dest, 'size_bytes': len(resp.data)}


def _run_download(args, ctx):
    client = _client(ctx)
    resp = client.get('/api/download/stream', query_string={
        'cmd': args.cmd, 'media_type': args.media_type,
        'is_center': 'true' if args.center else 'false'})
    completed = None
    for chunk in resp.response:
        for line in chunk.decode('utf-8', errors='replace').splitlines():
            if not line.startswith('data: '):
                continue
            try:
                event = json.loads(line[6:])
            except json.JSONDecodeError:
                continue
            kind = event.get('type')
            if kind in ('stdout', 'stderr'):
                if not args.quiet:
                    sys.stderr.write(event.get('line', ''))
                    sys.stderr.flush()
            elif kind == 'completed':
                completed = event
    if completed is None:
        raise CLIError('URL download produced no completion event')
    if completed.get('status') != 'success':
        raise CLIError(completed.get('error') or 'URL download failed')
    return {'status': 'success', 'files': completed.get('files', []),
            'media_type': args.media_type, 'is_center': args.center}


def _run_qr(args, ctx):
    if args.qr_command == 'generate':
        dest = args.out
        parent = os.path.dirname(os.path.abspath(dest))
        if parent:
            os.makedirs(parent, exist_ok=True)
        result = generate_qr_code(args.key, dest)
        if not result:
            raise CLIError('QR generation failed')
        return {'out': result, 'key': args.key}
    path, _ = _resolve_input(args.image, {
        'input': ctx['input_folder'], 'encrypted': ctx['encrypted_folder'],
        'decrypted': ctx['decrypted_folder']}, 'input')
    with open(path, 'rb') as fh:
        data = _client_json(_client(ctx).post(
            '/api/scan_qr', data={'file': (fh, os.path.basename(path))},
            content_type='multipart/form-data'), 'QR scan')
    if data.get('status') != 'ok':
        raise CLIError(data.get('message') or 'QR scan failed')
    return {'image': path, 'key': data.get('key')}


def _run_markers(args, ctx):
    path, _ = _resolve_input(args.image, {
        'input': ctx['input_folder'], 'encrypted': ctx['encrypted_folder'],
        'decrypted': ctx['decrypted_folder']}, 'input')
    with open(path, 'rb') as fh:
        data = _client_json(_client(ctx).post(
            '/api/detect_optical_markers',
            data={'file': (fh, os.path.basename(path)),
                  'marker_placement': args.marker_placement},
            content_type='multipart/form-data'), 'marker detection')
    return {'image': path, 'rois': data.get('rois'), 'status': data.get('status')}


def _run_keys(args, ctx):
    data = _client_json(_client(ctx).post('/api/save_key', json={
        'filename': args.filename, 'key': args.key}), 'key save')
    return {'filename': args.filename, 'key': args.key, 'status': data.get('success')}


def _print_human(command, result):
    if command in ENCRYPT_COMMANDS + DECRYPT_COMMANDS:
        print(f"status: {result['status']}")
        for item in result['results']:
            print(f"{item['input']} -> {item['output']}")
            if item.get('key'):
                print(f"KEY: {item['key']}")
        for error in result['errors']:
            print(f"ERROR: {error}")
    elif command == 'probe':
        for entry in result['files']:
            print(f"{entry['file']}: {entry['size_bytes']} bytes")
            for key, value in (entry.get('info') or {}).items():
                print(f"  {key}: {value}")
    elif command == 'vault':
        for value in result.get('files', []):
            print(value)
        for key, value in result.items():
            if key not in ('files',):
                print(f"{key}: {value}")
    elif command == 'download':
        print(f"downloaded: {', '.join(result['files']) or '(none)'}")
    elif command == 'qr':
        print(result.get('key') or result.get('out'))
    elif command == 'markers':
        print(json.dumps(result.get('rois'), ensure_ascii=False))
    elif command == 'keys':
        print(f"saved key for {result['filename']}")


def run(argv, *, app=None, job_manager=None, save_key_file=None,
        resolve_auto_quality=None, sanitize_audio_sr=None,
        input_folder=None, encrypted_folder=None, decrypted_folder=None):
    """Execute a headless command. Returns a process exit code."""
    if argv and argv[0] == '--headless':
        argv = argv[1:]
    args = build_parser().parse_args(argv)
    write_json = args.json
    real_stdout = sys.stdout
    if args.quiet:
        sink = io.StringIO()
    elif args.debug and not write_json:
        sink = real_stdout
    else:
        sink = sys.stderr
    ctx = {
        'app': app,
        'job_manager': job_manager,
        'save_key_file': save_key_file,
        'resolve_auto_quality': resolve_auto_quality,
        'sanitize_audio_sr': sanitize_audio_sr,
        'input_folder': input_folder,
        'encrypted_folder': encrypted_folder,
        'decrypted_folder': decrypted_folder,
    }
    exit_code = 0
    result = None
    sys.stdout = sink
    try:
        if args.command in ENCRYPT_COMMANDS + DECRYPT_COMMANDS:
            if ctx['job_manager'] is None:
                raise CLIError('JobManager is unavailable in this entry point')
            result = _run_processing(args,
                                     'scramble' if args.command in ENCRYPT_COMMANDS else 'unscramble',
                                     ctx)
            if result['status'] != 'completed' or result['errors']:
                exit_code = 1
        elif args.command == 'probe':
            result = _run_probe(args, ctx)
        elif args.command == 'vault':
            result = _run_vault(args, ctx)
        elif args.command == 'download':
            result = _run_download(args, ctx)
        elif args.command == 'qr':
            result = _run_qr(args, ctx)
        elif args.command == 'markers':
            result = _run_markers(args, ctx)
        elif args.command == 'keys':
            result = _run_keys(args, ctx)
    except CLIError as exc:
        sys.stdout = real_stdout
        message = str(exc)
        if write_json:
            print(json.dumps({'status': 'error', 'error': message}, ensure_ascii=False))
        else:
            print(f"error: {message}", file=sys.stderr)
        return 1
    except Exception as exc:  # unexpected: keep CLI usable, report cleanly
        sys.stdout = real_stdout
        message = f"{type(exc).__name__}: {exc}"
        if write_json:
            print(json.dumps({'status': 'error', 'error': message}, ensure_ascii=False))
        else:
            print(f"error: {message}", file=sys.stderr)
        return 1
    finally:
        sys.stdout = real_stdout

    if write_json:
        print(json.dumps(result, ensure_ascii=False, default=str))
    elif result is not None:
        _print_human(args.command, result)
    return exit_code
