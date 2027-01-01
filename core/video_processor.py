import cv2
import numpy as np
import os
import sys
import math
import subprocess
import imageio_ffmpeg

creation_flags = 0
if sys.platform == "win32":
    creation_flags = subprocess.CREATE_NO_WINDOW
from core.crypto import (
    seeded_shuffle, seeded_invert_mask, normalize_color_invert,
    pad_tile_guard_band, strip_tile_guard_band,
    stamp_optical_markers, restore_optical_markers, detect_optical_markers,
    detect_all_optical_markers, inpaint_optical_markers, check_marker_presence,
    _calculate_marker_boxes, forensic_marker_window,
    parse_temporal_split, parse_temporal_interval,
    split_frame_into_parts, merge_parts_into_frame,
    stamp_temporal_marker, detect_temporal_marker,
    has_temporal_marker, inpaint_temporal_marker,
    stamp_zone_temporal_marker, detect_zone_temporal_marker,
    inpaint_zone_temporal_marker,
    stamp_center_temporal_border, detect_center_temporal_border,
)
from core.audio import process_audio_file
from core.grid_utils import find_best_grid, get_outer_blocks, get_blocks, get_aligned_blocks, parse_grid_align, parse_guard_band, guard_band_frame_size, guard_band_orig_size, expand_blocks_with_guard_band, get_roi_blocks, center_inner_grid
from core.svg_generator import export_grid_to_svg, export_scrambled_grid_to_svg
from core.svg_generator import export_zone_to_svg, export_scrambled_zone_to_svg
from core.tempdir import get_temp_file_path
from core.logger import LiveDebugger

_AVAILABLE_HW_ENCODERS = None

def _resize_frame(frame, width, height):
    """Resize a frame to (width, height) with proper anti-aliasing.

    cv2.resize defaults to INTER_LINEAR, which SAMPLES instead of averaging
    when shrinking: high-frequency detail (fine texture, text) aliases into
    incompressible noise that the encoder then spends the bitrate fighting,
    and the decrypted restore inherits the mess. That is the classic
    "1080p -> 720p at the same file size looks terrible" trap: same bitrate,
    fewer pixels, but aliased noise eats the budget. Shrinking uses
    INTER_AREA (box averaging); growing keeps INTER_LINEAR.
    """
    if frame is None or width <= 0 or height <= 0:
        return frame
    h, w = frame.shape[:2]
    if w == width and h == height:
        return frame
    interp = cv2.INTER_AREA if (width < w or height < h) else cv2.INTER_LINEAR
    return cv2.resize(frame, (width, height), interpolation=interp)

def get_available_hw_encoders():
    """Detect available FFmpeg hardware-accelerated video encoders."""
    global _AVAILABLE_HW_ENCODERS
    if _AVAILABLE_HW_ENCODERS is not None:
        return _AVAILABLE_HW_ENCODERS

    encoders = set()
    try:
        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        res = subprocess.run(
            [ffmpeg_exe, '-encoders'],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=creation_flags
        )
        if res.returncode == 0:
            for line in res.stdout.splitlines():
                parts = line.strip().split()
                if len(parts) >= 2 and parts[0].startswith('V'):
                    encoders.add(parts[1].lower())
    except Exception as e:
        LiveDebugger.log("GPU_PROBE_WARN", f"Failed to probe FFmpeg encoders: {e}", level="WARNING", module="VIDEO")

    _AVAILABLE_HW_ENCODERS = encoders
    return _AVAILABLE_HW_ENCODERS

def resolve_video_encoder(requested_codec, use_gpu=False):
    """Resolve best video encoder and settings based on hardware acceleration availability."""
    if not use_gpu:
        return requested_codec, 'software', {}

    hw_encoders = get_available_hw_encoders()
    req = (requested_codec or '').lower()

    is_h264 = req in ['libx264', 'h264', 'auto', '']
    is_h265 = req in ['libx265', 'hevc', 'h265']

    candidate_chain = []
    if is_h264:
        candidate_chain = [
            ('h264_nvenc', 'NVIDIA NVENC'),
            ('h264_videotoolbox', 'Apple VideoToolbox'),
            ('h264_qsv', 'Intel QuickSync'),
            ('h264_amf', 'AMD AMF')
        ]
    elif is_h265:
        candidate_chain = [
            ('hevc_nvenc', 'NVIDIA NVENC'),
            ('hevc_videotoolbox', 'Apple VideoToolbox'),
            ('hevc_qsv', 'Intel QuickSync'),
            ('hevc_amf', 'AMD AMF')
        ]

    for enc_name, hw_type in candidate_chain:
        if enc_name in hw_encoders:
            extra_args = {}
            if 'nvenc' in enc_name:
                extra_args['preset'] = 'p4'
            return enc_name, hw_type, extra_args

    return requested_codec, 'software', {}


def _adjust_audio_length(y, target_len, action='silence'):
    """Crop or extend audio array y to target_len samples.
    action='loop'    → tile/repeat the audio
    action='silence' → pad with zeros
    """
    if len(y) >= target_len:
        return y[:target_len]
    shortage = target_len - len(y)
    if action == 'loop' and len(y) > 0:
        repeats = (target_len // len(y)) + 1
        if y.ndim == 1:
            y_tiled = np.tile(y, repeats)
        else:
            y_tiled = np.tile(y, (repeats, 1))
        return y_tiled[:target_len]
    else:
        if y.ndim == 1:
            return np.pad(y, (0, shortage))
        else:
            return np.pad(y, ((0, shortage), (0, 0)))

def _load_or_extract_audio_channel(file_path, target_sr, ffmpeg_exe, creation_flags):
    """Extracts or loads mono audio from an audio or video file, resampled to target_sr."""
    if not file_path or not os.path.exists(file_path):
        return None
    import soundfile as sf
    temp_wav = get_temp_file_path("extract_track.wav")
    try:
        cmd = [ffmpeg_exe, '-y', '-i', file_path, '-vn', '-ar', str(target_sr), temp_wav]
        res = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creation_flags)
        if res.returncode == 0 and os.path.exists(temp_wav):
            data, sr = sf.read(temp_wav)
            if len(data.shape) > 1:
                # Stereo (or more) custom/center source: proper mono downmix.
                # Taking data[:, 0] (the old behavior) silently dropped every
                # channel but left — a stereo custom track lost its right side.
                data = data.mean(axis=1)
            return data
    except Exception as e:
        LiveDebugger.log("AUD_EXTRACT_ERR", f"Failed to extract audio from {file_path}: {e}", level="WARNING", module="AUDIO")
    finally:
        if os.path.exists(temp_wav):
            try:
                os.remove(temp_wav)
            except Exception:
                pass
    return None

def _probe_audio_duration_sec(file_path):
    """Best-effort media duration in seconds (0.0 when unknown)."""
    if not file_path or not os.path.exists(file_path):
        return 0.0
    try:
        from core.metadata_prober import probe_media_file
        dur = probe_media_file(file_path).get('duration_sec')
        return float(dur) if dur else 0.0
    except Exception:
        return 0.0

def _extract_center_mono(center_path, target_sr, ffmpeg_exe, creation_flags, target_len, vol=1.0, loop_action='silence'):
    """Extract center-video audio as mono at target_sr, length-fitted.

    Returns None when the center file has no usable audio (caller falls back
    to silence) — never raises for missing/quiet sources.
    """
    import soundfile as sf
    data = _load_or_extract_audio_channel(center_path, target_sr, ffmpeg_exe, creation_flags)
    if data is None:
        return None
    data = _adjust_audio_length(data, target_len, loop_action)
    if vol != 1.0:
        data = data * vol
    return data

def _close_ffmpeg_proc(p, name="FFmpeg"):
    if p is None:
        return
    if p.stdin and not p.stdin.closed:
        try:
            p.stdin.close()
        except Exception:
            pass
    p.stdin = None
    _, stderr_bytes = p.communicate()
    if p.returncode != 0 and stderr_bytes:
        err_text = stderr_bytes.decode('utf-8', errors='ignore')
        LiveDebugger.log("FFMPEG_ERROR", f"{name} encoding failed with returncode {p.returncode}: {err_text.strip()}", level="ERROR", module="VIDEO")


class _PyAVVideoReader:
    """cv2.VideoCapture-compatible frame reader backed by PyAV.

    Some OpenCV builds (notably the ones shipped in Google Colab) demux an
    AV1/libdav1d file successfully but cannot decode its frames: isOpened()
    is true while the first read() returns False. The old pipeline treated
    that as an empty source and wrote a zero-byte "completed" output. PyAV
    bundles a modern FFmpeg with the AV1 decoder, so it acts as a drop-in
    reader for those streams.

    Implements only the surface the video pipeline uses: isOpened, get, set,
    read and release.
    """
    def __init__(self, path):
        import av
        self._path = path
        self._container = av.open(path)
        video_streams = [s for s in self._container.streams if s.type == 'video']
        if not video_streams:
            self._container.close()
            raise RuntimeError(f"No video stream in '{path}'")
        self._stream = video_streams[0]
        rate = self._stream.average_rate
        self._fps = float(rate) if rate and float(rate) > 0 else 30.0
        count = int(self._stream.frames or 0)
        if count <= 0 and self._container.duration:
            count = int(round((float(self._container.duration) / 1_000_000.0) * self._fps))
        self._frame_count = count
        self._width = int(self._stream.width or 0)
        self._height = int(self._stream.height or 0)
        self._pos = 0
        self._frames = self._container.decode(video=0)

    def isOpened(self):
        return self._container is not None

    def get(self, prop):
        if prop == cv2.CAP_PROP_FPS:
            return self._fps
        if prop == cv2.CAP_PROP_FRAME_COUNT:
            return self._frame_count
        if prop == cv2.CAP_PROP_FRAME_WIDTH:
            return self._width
        if prop == cv2.CAP_PROP_FRAME_HEIGHT:
            return self._height
        if prop == cv2.CAP_PROP_POS_FRAMES:
            return self._pos
        return 0.0

    def set(self, prop, value):
        if prop != cv2.CAP_PROP_POS_FRAMES:
            return False
        idx = max(0, int(value))
        try:
            if idx == 0:
                self._container.seek(0, stream=self._stream, backward=True)
            else:
                tb = self._stream.time_base
                offset = int((idx / self._fps) / float(tb)) if tb else int(idx / self._fps * 1_000_000)
                self._container.seek(offset, stream=self._stream, backward=True)
            self._frames = self._container.decode(video=0)
            self._pos = idx
            return True
        except Exception:
            # A few demuxers reject seeking; reopen and decode up to the index.
            self.release()
            self.__init__(self._path)
            skipped = 0
            while skipped < idx:
                ok, _ = self.read()
                if not ok:
                    break
                skipped += 1
            return True

    def read(self):
        if self._container is None:
            return False, None
        try:
            frame = next(self._frames)
            arr = frame.to_ndarray(format='bgr24')
            self._pos += 1
            return True, arr
        except StopIteration:
            return False, None
        except Exception as e:
            LiveDebugger.log("PYAV_FRAME_ERR", f"PyAV frame decode failed at {self._pos}: {e}", level="WARNING", module="VIDEO")
            return False, None

    def release(self):
        if self._container is not None:
            try:
                self._container.close()
            except Exception:
                pass
            self._container = None
            self._frames = None


def _open_video_reader(path):
    """Open `path` for sequential frame reads, with a PyAV fallback.

    The first frame is decoded as a capability probe and then rewound, so the
    caller always starts at frame 0. If OpenCV cannot decode the source, the
    PyAV reader is returned instead; if neither can, a clear error is raised
    rather than letting an empty stream produce a broken output file.
    """
    cap = cv2.VideoCapture(path)
    if cap.isOpened():
        ok, _ = cap.read()
        cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
        if ok:
            return cap
        cap.release()

    try:
        reader = _PyAVVideoReader(path)
    except Exception as e:
        raise RuntimeError(
            f"Cannot open '{os.path.basename(path)}': OpenCV could not decode its frames "
            f"and the PyAV fallback failed: {e}"
        ) from e
    ok, _ = reader.read()
    reader.set(cv2.CAP_PROP_POS_FRAMES, 0)
    if not ok:
        reader.release()
        raise RuntimeError(
            f"Cannot decode any frame from '{os.path.basename(path)}' "
            "(OpenCV and PyAV both failed)."
        )
    LiveDebugger.log("VIDEO_READER", f"OpenCV could not decode '{os.path.basename(path)}'; using the PyAV frame reader.", level="INFO", module="VIDEO")
    return reader


def _parse_bitrate_envelope(envelope):
    """Validate a 🌊 wave envelope -> (avg_kbps, max_kbps) or (None, None).

    Envelope shape: {'points': [start, mid, end, ...], ...} in kbps.
    Encoded as constrained VBR: average = target, peak = ceiling.
    """
    try:
        if not isinstance(envelope, dict):
            return None, None
        pts = [int(v) for v in (envelope.get('points') or []) if int(v) > 0]
        if len(pts) < 2:
            return None, None
        pts = [max(100, min(25000, v)) for v in pts]
        return max(100, int(round(sum(pts) / len(pts)))), max(pts)
    except Exception:
        return None, None


def build_video_encoder_args(chosen_codec, vid_bitrate, vid_preset, spatial_mode='off', rows=1, cols=1, extra_hw_args=None, envelope=None, scramble_tune=False, size_target=False):
    """
    Construct video encoding arguments for FFmpeg supporting spatial compression modes:
      - 'off': Standard capped ABR (target = ceiling).
      - 'priority': Zone Priority (Constrained VBR + AQ core; the actual zone
        steering is in-frame background simplification via
        _soften_outside_zones). 'zone' is accepted as a legacy alias.

    envelope: optional 🌊 wave dict {'points': [...]}. In 'off' mode it turns
    the fixed bitrate into constrained VBR (-b:v avg -maxrate max -bufsize
    2*max); in 'zone'/'tiles' modes the peak becomes the maxrate ceiling.

    size_target: the bitrate comes from an Auto Quality plan (Smart Auto or
    Target Size %). Uses Constrained CRF (CRF + maxrate/bufsize ceiling) so
    simple scenes save bits while complex scrambled scenes stay bounded under
    the budget instead of ballooning.

    scramble_tune: measured scramble preset (experiments/scramble_codec_study.py):
      libx264 -> no-deblock + psy=0 + tune ssim + chromaoffset -2 (+3.6 dB);
      libx265 -> no-deblock + tune ssim (+4.8 dB). VP9/AV1 showed no measurable
      effect in 1-pass capped mode, so no flags are added for them.
    """
    if extra_hw_args is None:
        extra_hw_args = {}

    args = ['-c:v', chosen_codec]
    env_avg, env_max = _parse_bitrate_envelope(envelope)
    # 'zone' is a legacy alias of 'priority' (old UI/saved settings).
    _prio = spatial_mode in ('priority', 'zone')
    if env_avg and _prio:
        # Ceiling semantics in this mode: the wave peak is the maxrate.
        b_val = f"{env_max}k"
    elif env_avg and spatial_mode == 'off':
        # Constrained-VBR target; the ceiling is applied below.
        b_val = f"{env_avg}k"
    else:
        b_val = vid_bitrate or '3000k'

    # Compute a safe buffer size (2x bitrate) for constrained VBV
    buf_val = '6000k'
    try:
        raw_num = int(''.join(filter(str.isdigit, str(b_val))))
        unit = ''.join(filter(str.isalpha, str(b_val))) or 'k'
        buf_val = f"{raw_num * 2}{unit}"
    except Exception:
        buf_val = '6000k'

    codec_lower = (chosen_codec or '').lower()
    is_h264 = any(x in codec_lower for x in ['x264', 'h264'])
    is_h265 = any(x in codec_lower for x in ['x265', 'hevc', 'h265'])
    is_vp9 = any(x in codec_lower for x in ['vp9', 'libvpx'])
    is_av1 = any(x in codec_lower for x in ['av1', 'libaom', 'svtav1'])
    is_nvenc = 'nvenc' in codec_lower
    is_qsv = 'qsv' in codec_lower
    is_vt = 'videotoolbox' in codec_lower
    is_amf = 'amf' in codec_lower
    is_prores = 'prores' in codec_lower

    # Auto Quality size target uses CRF + maxrate (Constrained CRF) instead of
    # strict CBR so simple scenes save bits while complex scrambled scenes stay
    # capped under the target size budget.
    _aq_crf = bool(size_target and not _prio and not env_avg and not is_prores)

    if _prio:
        # ── Mode 'priority': Zone Priority (Constrained VBR + AQ + steering)
        # Rate-control core kept from the old Mode 1 (CRF with maxrate ceiling
        # + variance AQ — the only part of it that ever worked). The actual
        # zone bitrate steering happens in-frame via _soften_outside_zones
        # (background simplification), not via codec options: spatial QP maps
        # cannot be passed through the ffmpeg CLI.
        if is_nvenc:
            args.extend(['-rc', 'vbr', '-cq', '19', '-b:v', b_val, '-maxrate', b_val, '-bufsize', buf_val])
            args.extend(['-preset', extra_hw_args.get('preset', 'p4'), '-pix_fmt', 'yuv420p'])
        elif is_h264:
            args.extend(['-crf', '19', '-maxrate', b_val, '-bufsize', buf_val, '-aq-mode', '2'])
            args.extend(['-preset', vid_preset, '-pix_fmt', 'yuv420p'])
        elif is_h265:
            args.extend(['-crf', '21', '-maxrate', b_val, '-bufsize', buf_val, '-aq-mode', '2'])
            args.extend(['-preset', vid_preset, '-pix_fmt', 'yuv420p'])
        elif is_vp9:
            args.extend(['-crf', '22', '-b:v', b_val, '-deadline', 'good', '-cpu-used', '2', '-pix_fmt', 'yuv420p'])
        elif is_qsv:
            args.extend(['-b:v', b_val, '-maxrate', b_val, '-bufsize', buf_val, '-preset', 'medium', '-pix_fmt', 'nv12'])
        elif is_vt or is_amf:
            args.extend(['-b:v', b_val, '-maxrate', b_val, '-bufsize', buf_val, '-pix_fmt', 'yuv420p'])
        elif is_prores:
            args.extend(['-profile:v', '3'])
        else:
            args.extend(['-b:v', b_val, '-maxrate', b_val, '-bufsize', buf_val, '-preset', vid_preset, '-pix_fmt', 'yuv420p'])

    else:
        # ── Mode 'off' / Capped ABR ────────────────────────────────────
        # -b:v is the target AND the enforced ceiling (-maxrate/-bufsize).
        # Without the cap x264 ABR overshoots freely on hard (scrambled)
        # content (measured 2.7x over the slider) — the "Max" in the UI label
        # would be a lie. With a 🌊 envelope this becomes constrained VBR:
        # the wave average is the target, the wave peak is the ceiling
        # (complex scenes may burst up to it, simple scenes save bits).
        if env_avg and env_max and not is_prores:
            args.extend(['-b:v', f'{env_avg}k', '-maxrate', f'{env_max}k', '-bufsize', f'{env_max * 2}k'])
        elif _aq_crf:
            if is_nvenc:
                args.extend(['-rc', 'vbr', '-cq', '21', '-b:v', '0', '-maxrate', b_val, '-bufsize', buf_val])
            elif is_h264:
                args.extend(['-crf', '20', '-maxrate', b_val, '-bufsize', buf_val])
            elif is_h265:
                args.extend(['-crf', '22', '-maxrate', b_val, '-bufsize', buf_val])
            elif is_vp9:
                args.extend(['-crf', '24', '-b:v', b_val, '-maxrate', b_val, '-bufsize', buf_val])
            elif is_av1:
                args.extend(['-crf', '28', '-b:v', '0', '-maxrate', b_val, '-bufsize', buf_val])
            else:
                args.extend(['-b:v', b_val])
                if not is_prores:
                    args.extend(['-maxrate', b_val, '-bufsize', buf_val])
        else:
            args.extend(['-b:v', b_val])
            if not is_prores:
                args.extend(['-maxrate', b_val, '-bufsize', buf_val])
        if is_vp9:
            args.extend(['-deadline', 'good', '-cpu-used', '2'])
        elif is_nvenc:
            args.extend(['-preset', extra_hw_args.get('preset', 'p4'), '-pix_fmt', 'yuv420p'])
        elif is_vt:
            args.extend(['-pix_fmt', 'yuv420p'])
        elif is_qsv:
            args.extend(['-preset', 'medium', '-pix_fmt', 'nv12'])
        elif is_amf:
            args.extend(['-pix_fmt', 'yuv420p'])
        elif not is_prores:
            args.extend(['-preset', vid_preset])
        if not is_prores and not is_qsv:
            args.extend(['-pix_fmt', 'yuv420p'])

    if scramble_tune:
        # Software x264/x265 only (exact encoder match — never HW wrappers).
        if codec_lower == 'libx264':
            args.extend(['-x264-params', 'no-deblock=1', '-psy', '0', '-tune', 'ssim', '-chromaoffset', '-2'])
        elif codec_lower == 'libx265':
            args.extend(['-x265-params', 'no-deblock=1:no-sao=1', '-tune', 'ssim'])

    return args


def _scramble_frame_ordinary(frame, cols, rows, seed, reverse=False):
    """Treat `frame` as an ordinary standalone video frame and run it through
    the standard full-frame block permutation (exactly the mapping used when
    no center/zone options are active).

    This is the shared primitive behind the Zone+Center pipeline: the zone is
    a cropped "separate video" and the center media is encrypted "as always",
    as an ordinary video, before being pasted into the zone (encrypt) or
    cropped out of it (decrypt). Block geometry is derived from the frame
    handed in, so callers must resize to the zone size BEFORE scrambling on
    encrypt (mirroring the fixed-center pipeline) for the decrypt roundtrip
    to line up exactly.
    """
    h, w = frame.shape[:2]
    blocks = get_blocks(w, h, cols, rows)
    n = len(blocks)
    dest_to_src = {}
    if reverse:
        fwd = seeded_shuffle(list(range(n)), seed)
        for i, v in enumerate(fwd):
            dest_to_src[v] = i
    else:
        shf = seeded_shuffle(list(range(n)), seed)
        for i, v in enumerate(shf):
            dest_to_src[i] = v
    out = np.zeros_like(frame)
    for i in range(n):
        t_idx = dest_to_src[i]
        sx1, sy1, sx2, sy2 = blocks[t_idx]
        dx1, dy1, dx2, dy2 = blocks[i]
        tile = frame[sy1:sy2, sx1:sx2]
        dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
        if tile.shape[1] != dw_blk or tile.shape[0] != dh_blk:
            tile = cv2.resize(tile, (dw_blk, dh_blk))
        out[dy1:dy2, dx1:dx2] = tile
    return out


def _resolve_zone_pixels(s_roi, out_w, out_h):
    """Normalize an ROI (relative 0..1 or absolute pixels) to integer pixels,
    clamped to the frame bounds (callers skip the zone if px2<=px1)."""
    rx1, ry1, rx2, ry2 = s_roi
    if rx1 <= 1.0 and ry1 <= 1.0 and rx2 <= 1.0 and ry2 <= 1.0:
        px1, py1 = int(round(rx1 * out_w)), int(round(ry1 * out_h))
        px2, py2 = int(round(rx2 * out_w)), int(round(ry2 * out_h))
    else:
        px1, py1, px2, py2 = int(rx1), int(ry1), int(rx2), int(ry2)
    px1 = max(0, min(out_w, px1))
    py1 = max(0, min(out_h, py1))
    px2 = max(0, min(out_w, px2))
    py2 = max(0, min(out_h, py2))
    return px1, py1, px2, py2


def _soften_outside_zones(frame, keep_rects=None, cut_rects=None,
                          marker_boxes=None, strength=0, feather=8):
    """Blur everything EXCEPT the encrypt zones ("Zone Priority" steering).

    The encoder's rate control spends bits on detail: a softened background
    costs few bits, so the saved budget flows into the sharp scrambled zone.
    Approximate (no exact ratio), encoder-agnostic, works on any codec/HW.

    - frame: HxWx3 BGR uint8, modified in place and returned.
    - keep_rects: [(x1,y1,x2,y2)] kept sharp (normal encrypt zones).
    - cut_rects: subtracted from sharp area (inverted zones: the box interior
      is background, everything around it is important).
    - marker_boxes: [{x1,y1,x2,y2}] optical fiducials, always kept sharp so
      the decryptor can still detect them.
    - strength 0..100 → Gaussian sigma 0..6. 0 = no-op.
    - feather: px width of the soft transition (no visible seam).
    """
    if frame is None or strength <= 0:
        return frame
    h, w = frame.shape[:2]
    keep_rects = keep_rects or []
    cut_rects = cut_rects or []
    if not keep_rects and not cut_rects:
        return frame
    keep = np.zeros((h, w), dtype=np.float32)
    if not keep_rects and cut_rects:
        keep[:] = 1.0  # pure-invert: everything important except the boxes
    for (x1, y1, x2, y2) in keep_rects:
        try:
            keep[max(0, y1):min(h, y2), max(0, x1):min(w, x2)] = 1.0
        except Exception:
            pass
    for (x1, y1, x2, y2) in cut_rects:
        try:
            keep[max(0, y1):min(h, y2), max(0, x1):min(w, x2)] = 0.0
        except Exception:
            pass
    for b in (marker_boxes or []):
        try:
            keep[max(0, b['y1']):min(h, b['y2']),
                 max(0, b['x1']):min(w, b['x2'])] = 1.0
        except Exception:
            pass
    if keep.mean() >= 1.0:
        return frame  # whole frame important: nothing to steer
    if keep.mean() <= 0.0:
        return frame  # nothing important (should not happen): be safe
    sigma = max(0.3, min(6.0, strength / 100.0 * 6.0))
    k = max(3, int(sigma * 4) | 1)  # odd kernel
    fw = max(3, int(feather) * 2 + 1)
    keep_soft = cv2.GaussianBlur(keep, (fw, fw), 0)
    blurred = cv2.GaussianBlur(frame, (k, k), sigma)
    m = keep_soft[:, :, None]
    out = frame.astype(np.float32) * m + blurred.astype(np.float32) * (1.0 - m)
    np.copyto(frame, np.clip(out, 0, 255).astype(np.uint8))
    return frame


def _sample_curve(pts, t):
    """Linear sample of a wave curve at normalized time t (0..1)."""
    if not pts:
        return 0.0
    if len(pts) == 1:
        return float(pts[0])
    t = max(0.0, min(1.0, float(t)))
    pos = t * (len(pts) - 1)
    i0 = int(pos)
    i1 = min(len(pts) - 1, i0 + 1)
    f = pos - i0
    return float(pts[i0]) * (1.0 - f) + float(pts[i1]) * f


def _dynamic_steer_strength(rest_pts, zone_pts, t):
    """Per-frame Zone Priority strength from the green/blue wave ratio.

    When the zone curve runs above rest, steer proportionally (up to 85);
    when at/below rest, no steering is needed there (0). Mirrors the
    frontend auto-strength formula so preview and encode agree.
    """
    r = _sample_curve(rest_pts, t)
    z = _sample_curve(zone_pts, t)
    if z <= 0 or r <= 0 or z <= r:
        return 0
    return max(0, min(85, int(round(70.0 * (1.0 - r / z)))))


def _collect_priority_rects(active_segs, out_w, out_h, want_markers=False, placement='outside'):
    """Split active encrypt-zone rects into keep/cut lists + marker boxes.

    Returns (keep, cut, marks): keep = sharp zones, cut = inverted-zone
    interiors (background), marks = optical fiducial boxes (always sharp).
    """
    keep, cut, marks = [], [], []
    for seg in (active_segs or []):
        if not isinstance(seg, dict):
            continue
        s_roi = seg.get("roi")
        if not s_roi:
            continue
        try:
            qx1, qy1, qx2, qy2 = _resolve_zone_pixels(s_roi, out_w, out_h)
        except Exception:
            continue
        if qx2 <= qx1 or qy2 <= qy1:
            continue
        if seg.get("invert", False):
            cut.append((qx1, qy1, qx2, qy2))
        else:
            keep.append((qx1, qy1, qx2, qy2))
        if want_markers:
            # _calculate_marker_boxes is imported at module top (core.crypto).
            try:
                marks.extend(_calculate_marker_boxes(out_w, out_h, qx1, qy1, qx2, qy2,
                                                     placement=placement, size=18))
            except Exception:
                pass
    return keep, cut, marks


def _zone_nested_geometry(zw, zh, cols, rows, center_size, seed):
    """Fixed-center layout *inside* a zone rect (zone = mini-frame).

    Mirrors the regular center-video pipeline but with dimensions (zw, zh):
    the zone background is packed into the outer ring (C1xR1 -> outer) and the
    center video lives in the inner rect (cx1,cy1,cx2,cy2). Returns everything
    encrypt/decrypt need so both sides agree exactly.
    """
    outer_indices, inner_indices, (cx1, cy1, cx2, cy2) = get_outer_blocks(
        cols, rows, zw, zh, center_size=center_size)
    n_outer = len(outer_indices)
    c1, r1 = find_best_grid(n_outer, target_ratio=(cols / rows) if rows else 1.0)
    all_blocks_zone = get_blocks(zw, zh, cols, rows)
    src_blocks_outer_zone = get_blocks(zw, zh, c1, r1)
    shuffled_outer = seeded_shuffle(list(outer_indices), seed)

    cols_inner, rows_inner = center_inner_grid(cols, rows, center_size)
    cw, ch = max(2, cx2 - cx1), max(2, cy2 - cy1)
    center_blocks = get_blocks(cw, ch, cols_inner, rows_inner)
    shuffled_center = seeded_shuffle(list(range(cols_inner * rows_inner)), seed)
    # Encrypt mapping: dest i <- src shuffled_center[i]; decrypt is the inverse.
    dest_to_src_enc = {i: v for i, v in enumerate(shuffled_center)}
    dest_to_src_dec = {v: i for i, v in enumerate(shuffled_center)}
    return {
        "outer_indices": outer_indices,
        "inner_indices": inner_indices,
        "cx1": cx1, "cy1": cy1, "cx2": cx2, "cy2": cy2,
        "cw": cw, "ch": ch,
        "cols_inner": cols_inner, "rows_inner": rows_inner,
        "c1": c1, "r1": r1, "n_outer": n_outer,
        "all_blocks_zone": all_blocks_zone,
        "src_blocks_outer_zone": src_blocks_outer_zone,
        "shuffled_outer": shuffled_outer,
        "center_blocks": center_blocks,
        "dest_to_src_enc": dest_to_src_enc,
        "dest_to_src_dec": dest_to_src_dec,
    }


def _encrypt_zone_nested(zone_bg, center_frame, cols, rows, center_size, seed, video_encrypt_mode, color_invert='off', guard_band=0):
    """Encrypt one zone with a regular center-video pipeline inside it.

    - zone_bg: zh x zw BGR background content for this zone.
    - center_frame: arbitrary-size BGR center video frame (or None).
    Returns new_zone (zh x zw) with scrambled outer per external/both and
    scrambled inner center per center/both, mirroring fixed-center semantics.
    """
    zh, zw = zone_bg.shape[:2]
    g = _zone_nested_geometry(zw, zh, cols, rows, center_size, seed)
    new_zone = np.zeros((zh, zw, 3), dtype=np.uint8)
    if video_encrypt_mode in ['external', 'both']:
        outer_inv = seeded_invert_mask(g["n_outer"], seed) if color_invert == 'blocks' else None
        for j in range(g["n_outer"]):
            x1, y1, x2, y2 = g["src_blocks_outer_zone"][j]
            tile = zone_bg[y1:y2, x1:x2]
            if color_invert == 'full' or (outer_inv is not None and outer_inv[j]):
                tile = cv2.bitwise_not(tile)
            idx = g["shuffled_outer"][j]
            dx1, dy1, dx2, dy2 = g["all_blocks_zone"][idx]
            tile_resized = pad_tile_guard_band(tile, dx2 - dx1, dy2 - dy1, guard_band, shrink_to_fit=True)
            new_zone[dy1:dy2, dx1:dx2] = tile_resized
    else:
        for idx in g["outer_indices"]:
            dx1, dy1, dx2, dy2 = g["all_blocks_zone"][idx]
            new_zone[dy1:dy2, dx1:dx2] = zone_bg[dy1:dy2, dx1:dx2]
    cx1, cy1, cx2, cy2, cw, ch = g["cx1"], g["cy1"], g["cx2"], g["cy2"], g["cw"], g["ch"]
    if center_frame is not None:
        frame_c = _resize_frame(center_frame, cw, ch)
        if video_encrypt_mode in ['center', 'both']:
            scrambled = np.zeros((ch, cw, 3), dtype=np.uint8)
            cb = g["center_blocks"]
            m = g["dest_to_src_enc"]
            n_c = g["cols_inner"] * g["rows_inner"]
            c_inv = seeded_invert_mask(n_c, seed) if color_invert == 'blocks' else None
            for i in range(n_c):
                t_idx = m[i]
                sx1, sy1, sx2, sy2 = cb[t_idx]
                dx1, dy1, dx2, dy2 = cb[i]
                tile = frame_c[sy1:sy2, sx1:sx2]
                if color_invert == 'full' or (c_inv is not None and c_inv[t_idx]):
                    tile = cv2.bitwise_not(tile)
                dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                tile = pad_tile_guard_band(tile, dw_blk, dh_blk, guard_band, shrink_to_fit=True)
                scrambled[dy1:dy2, dx1:dx2] = tile
            frame_c = scrambled
        new_zone[cy1:cy2, cx1:cx2] = frame_c
    else:
        # No center frame available: keep the zone background inner as-is so we
        # never punch a black hole into the output.
        new_zone[cy1:cy2, cx1:cx2] = zone_bg[cy1:cy2, cx1:cx2]
    return new_zone


def _decrypt_zone_nested(zone_enc, cols, rows, center_size, seed, video_encrypt_mode, color_invert='off', guard_band=0):
    """Inverse of _encrypt_zone_nested.

    Returns (restored_zone_bg, clean_center_inner). restored_zone_bg is the
    full zw x zh background with the center overlay deleted (outer descrambled
    per external/both). clean_center_inner is the descrambled cw x ch center.
    """
    zh, zw = zone_enc.shape[:2]
    g = _zone_nested_geometry(zw, zh, cols, rows, center_size, seed)
    cx1, cy1, cx2, cy2, cw, ch = g["cx1"], g["cy1"], g["cx2"], g["cy2"], g["cw"], g["ch"]
    center_enc = zone_enc[cy1:cy2, cx1:cx2]
    if center_enc.shape[1] != cw or center_enc.shape[0] != ch:
        center_enc = cv2.resize(center_enc, (cw, ch))
    if video_encrypt_mode in ['center', 'both']:
        clean_center = np.zeros((ch, cw, 3), dtype=np.uint8)
        cb = g["center_blocks"]
        m = g["dest_to_src_dec"]
        n_c = g["cols_inner"] * g["rows_inner"]
        c_inv = seeded_invert_mask(n_c, seed) if color_invert == 'blocks' else None
        for i in range(n_c):
            t_idx = m[i]
            sx1, sy1, sx2, sy2 = cb[t_idx]
            dx1, dy1, dx2, dy2 = cb[i]
            tile = center_enc[sy1:sy2, sx1:sx2]
            if color_invert == 'full' or (c_inv is not None and c_inv[i]):
                tile = cv2.bitwise_not(tile)
            dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
            tile = strip_tile_guard_band(tile, dw_blk, dh_blk, guard_band)
            clean_center[dy1:dy2, dx1:dx2] = tile
    else:
        clean_center = center_enc
    if video_encrypt_mode in ['external', 'both']:
        restored = np.zeros((zh, zw, 3), dtype=np.uint8)
        outer_inv = seeded_invert_mask(g["n_outer"], seed) if color_invert == 'blocks' else None
        for j in range(g["n_outer"]):
            idx = g["shuffled_outer"][j]
            dx1, dy1, dx2, dy2 = g["all_blocks_zone"][idx]
            tile = zone_enc[dy1:dy2, dx1:dx2]
            if color_invert == 'full' or (outer_inv is not None and outer_inv[j]):
                tile = cv2.bitwise_not(tile)
            x1, y1, x2, y2 = g["src_blocks_outer_zone"][j]
            tile_resized = strip_tile_guard_band(tile, x2 - x1, y2 - y1, guard_band)
            restored[y1:y2, x1:x2] = tile_resized
    else:
        # Center-only: background was never packed, so the inner background is
        # unrecoverable. Keep the outer as-is and show the descrambled center
        # in place (mirrors fixed-center decrypt which keeps the overlay).
        restored = zone_enc.copy()
        restored[cy1:cy2, cx1:cx2] = clean_center
    return restored, clean_center

@LiveDebugger.trace(module_name="VIDEO")
def process_video_file(input_path, output_path, options, progress_dict, task_id):
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()

    proc_vid, proc_aud = options.get('process_video'), options.get('process_audio')
    reverse = options.get('reverse') or (options.get('action') == 'unscramble')
    cols, rows, seed = options.get('cols', 1), options.get('rows', 1), options.get('seed', 0)
    target_w, target_h = options.get('target_w'), options.get('target_h')
    no_scale = options.get('no_scale', False)
    carrier_freq = options.get('carrier_freq', 8000)
    video_encrypt_mode = options.get('video_encrypt_mode', 'external') # 'external', 'center', 'both', 'packed'
    color_invert = normalize_color_invert(options.get('color_invert'))
    guard_band = parse_guard_band(options.get('guard_band'))
    temporal_split = parse_temporal_split(options.get('temporal_split'))
    temporal_interval = parse_temporal_interval(options.get('temporal_interval', 1.0))
    # Packed mode: the center video is already encrypted by a separate job.
    # This job only composites it, untouched, into the cover frame (cover is
    # NOT scrambled either), and on decrypt outputs just the zoomed center.
    # Audio scrambling is forced off so the key never promises an audio
    # restore that the packed composite cannot carry (job_manager/main.py
    # mirror this before building the key).
    _packed = (video_encrypt_mode == 'packed')
    if _packed:
        proc_aud = False
        LiveDebugger.log("PACKED", "Packed center mode: cover and center pass through untouched (video only, no audio scrambling).", level="INFO", module="VIDEO")
        if not reverse and not options.get('center_path'):
            LiveDebugger.log("PACKED_WARN", "Packed mode on encrypt but no center_path: the center rect will stay black. Upload/pick the pre-encrypted center video.", level="WARNING", module="VIDEO")
    patch_intervals = options.get('patch_intervals') # list of (start_sec, end_sec) tuples

    LiveDebugger.log("START_VIDEO", f"Processing video '{os.path.basename(input_path)}' | grid={cols}x{rows}, seed={seed}, mode={video_encrypt_mode}, patch_intervals={patch_intervals}, reverse={reverse}", level="INFO", module="VIDEO")


    # End-action options (what happens when a video runs out of frames)
    center_end_action = options.get('center_end_action', 'loop')   # 'loop', 'freeze', 'black'
    center_aud_action = options.get('center_aud_action', 'silence') # 'silence', 'loop'
    outer_end_action  = options.get('outer_end_action',  'stop')   # 'stop', 'freeze', 'black', 'loop'

    temp_aud = get_temp_file_path(os.path.basename(input_path) + "_aud.wav")
    temp_center_aud_out = get_temp_file_path(os.path.basename(input_path) + "_center_aud_out.wav")
    has_audio = subprocess.run([ffmpeg_exe, '-y', '-i', input_path, '-vn', temp_aud], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creation_flags).returncode == 0
    if has_audio and not os.path.exists(temp_aud):
        has_audio = False

    _custom_l_path = options.get('custom_audio_l')
    _custom_r_path = options.get('custom_audio_r')
    _has_custom_audio = bool(_custom_l_path or _custom_r_path)
    _wants_routed_audio = bool(
        options.get('track_l_source') in ('background', 'center', 'custom')
        or options.get('track_r_source') in ('background', 'center', 'custom'))

    if proc_aud and not reverse and not has_audio and (_has_custom_audio or (
            options.get('center') and options.get('center_path') and (
                options.get('dual_track') or (
                    _wants_routed_audio and (
                        (options.get('track_l_source') or 'background') != 'background'
                        or (options.get('track_r_source') or 'background') != 'center'))))):
        # Silent background but the mix needs audio (center/custom sources):
        # synthesize a silent base track so center/custom audio still lands in
        # the output instead of being dropped with '-an'. Length covers the
        # longest source so looped tracks have room to breathe.
        _synth_dur = max(1.0, _probe_audio_duration_sec(input_path),
                         _probe_audio_duration_sec(options.get('center_path')),
                         _probe_audio_duration_sec(_custom_l_path),
                         _probe_audio_duration_sec(_custom_r_path))
        try:
            import soundfile as _sf
            _sf.write(temp_aud, np.zeros(int(round(_synth_dur * 48000)), dtype=np.float32), 48000)
            has_audio = True
            LiveDebugger.log("AUD_SYNTH_SILENCE", f"Background '{os.path.basename(input_path)}' has no audio; synthesized {_synth_dur:.2f}s silent base so center/custom tracks are preserved.", level="INFO", module="AUDIO")
        except Exception as e:
            LiveDebugger.log("AUD_SYNTH_ERR", f"Failed to synthesize silent audio base: {e}", level="WARNING", module="AUDIO")

    if has_audio and proc_aud:
        import soundfile as sf
        # Probe main audio to find its sample rate
        main_sr = 48000
        try:
            info_main = sf.info(temp_aud)
            main_sr = info_main.samplerate
        except Exception as e:
            LiveDebugger.log("AUDIO_SR_WARN", f"Failed to read main audio sample rate: {e}", level="WARNING", module="VIDEO")

        has_custom_audio = bool(options.get('custom_audio_l') or options.get('custom_audio_r'))
        _tl0 = options.get('track_l_source')
        _tr0 = options.get('track_r_source')
        _explicit_routing = bool(
            _tl0 in ('background', 'center', 'custom')
            or _tr0 in ('background', 'center', 'custom'))
        # Explicit default routing (L=background, R=center) stays on the legacy
        # dual-track/standard paths so old jobs and keys are byte-identical;
        # only custom files or non-default routing take the matrix assembly
        # (which the |ca key tag then mirrors on decrypt).
        _nondefault_routing = bool(
            (_tl0 or 'background') != 'background' or (_tr0 or 'background') != 'center')
        if not reverse and (has_custom_audio or (_explicit_routing and _nondefault_routing)):
            # Per-channel audio routing matrix (L/R tracks, used by the center
            # video channel matrix): each channel resolves independently from
            # 'background', 'center' video audio, or an uploaded 'custom' file,
            # then is encrypted per its own toggle. Unset sources keep legacy
            # semantics (custom file if given, else the main channel) so old
            # jobs produce byte-identical output.
            main_data = None
            if os.path.exists(temp_aud):
                try:
                    main_data, _ = sf.read(temp_aud)
                except Exception:
                    main_data = None

            # Output length from probed durations (the video pipe sets the
            # frame-exact length; audio is fitted to cover the longest source).
            _dur = max(1.0, _probe_audio_duration_sec(input_path),
                       _probe_audio_duration_sec(options.get('center_path')),
                       _probe_audio_duration_sec(options.get('custom_audio_l')),
                       _probe_audio_duration_sec(options.get('custom_audio_r')))
            target_samples = int(round(_dur * main_sr))

            _center_path = options.get('center_path')

            def _eff_source(which, custom_path):
                v = options.get(f'track_{which}_source')
                if v in ('background', 'center', 'custom'):
                    return v
                if custom_path and os.path.exists(custom_path):
                    return 'custom'
                return 'background'

            src_l = _eff_source('l', options.get('custom_audio_l'))
            src_r = _eff_source('r', options.get('custom_audio_r'))

            center_mono = None
            if (src_l == 'center' or src_r == 'center') and _center_path and os.path.exists(_center_path):
                center_mono = _extract_center_mono(
                    _center_path, main_sr, ffmpeg_exe, creation_flags,
                    target_samples, vol=1.0, loop_action=center_aud_action)
                if center_mono is None:
                    LiveDebugger.log("AUD_CENTER_MISSING", f"Channel source 'center' selected but '{os.path.basename(_center_path)}' has no audio; using silence.", level="WARNING", module="AUDIO")

            def _resolve_channel(which, src, custom_path, main_idx, length_action):
                data = None
                if src == 'custom' and custom_path and os.path.exists(custom_path):
                    data = _load_or_extract_audio_channel(custom_path, main_sr, ffmpeg_exe, creation_flags)
                    if data is None:
                        LiveDebugger.log("AUD_CUSTOM_MISSING", f"Custom {which.upper()} audio unreadable; falling back.", level="WARNING", module="AUDIO")
                if data is None and src == 'center' and center_mono is not None:
                    data = center_mono
                if data is None and main_data is not None:
                    if len(main_data.shape) > 1:
                        data = main_data[:, main_idx] if main_data.shape[1] > main_idx else main_data[:, 0]
                    else:
                        data = main_data
                if data is None:
                    data = np.zeros(target_samples, dtype=np.float32)
                data = _adjust_audio_length(data, target_samples, action=length_action)
                return data

            vol_bg = options.get('vol_factor_bg', options.get('vol_factor', 1.0))
            vol_center = options.get('vol_factor_center', 1.0)
            vol_cus = options.get('vol_factor', 1.0)
            _vol_for = {'background': vol_bg, 'center': vol_center, 'custom': vol_cus}
            data_l = _resolve_channel('l', src_l, options.get('custom_audio_l'), 0,
                                      options.get('track_l_action', 'loop'))
            data_r = _resolve_channel('r', src_r, options.get('custom_audio_r'), 1,
                                      options.get('track_r_action', 'loop'))

            enc_l = options.get('track_l_enc', options.get('custom_audio_l_enc', True))
            enc_r = options.get('track_r_enc', options.get('custom_audio_r_enc', True))
            if enc_l not in (True, False):
                enc_l = str(enc_l).lower() not in ('false', '0', 'no', 'off')
            if enc_r not in (True, False):
                enc_r = str(enc_r).lower() not in ('false', '0', 'no', 'off')
            if options.get('dual_track') and 'track_r_enc' not in options and 'custom_audio_r_enc' not in options:
                enc_r = False

            def _enc_channel(data, tmp_name, vol):
                tmp_p = get_temp_file_path(tmp_name)
                sf.write(tmp_p, data, main_sr)
                process_audio_file(tmp_p, tmp_p, is_decrypt=False, method=options.get('aud_method', 'inversion'),
                                   key=options.get('aud_key', 42), num_splits=options.get('aud_splits', 10),
                                   carrier_freq=carrier_freq, vol_factor=vol,
                                   aud_track='both', patch_intervals=patch_intervals)
                out, _ = sf.read(tmp_p)
                if len(out.shape) > 1:
                    out = out[:, 0]
                if os.path.exists(tmp_p):
                    try:
                        os.remove(tmp_p)
                    except Exception:
                        pass
                return out

            # Volume is applied inside the encryptor only: a channel left in the
            # clear (|cal0 / |car0) is never scaled back on decryption, so
            # scaling it here would leave it permanently quiet.
            if enc_l:
                data_l = _enc_channel(data_l, "track_l_proc.wav", _vol_for.get(src_l, 1.0))
            if enc_r:
                data_r = _enc_channel(data_r, "track_r_proc.wav", _vol_for.get(src_r, 1.0))

            stereo_data = np.vstack((data_l, data_r)).T
            sf.write(temp_aud, stereo_data, main_sr)
        elif not reverse and options.get('center') and options.get('dual_track'):
            vol_bg = options.get('vol_factor_bg', options.get('vol_factor', 1.0))
            vol_center = options.get('vol_factor_center', 1.0)
            
            # Dual Track Audio mode: Left = encrypted background, Right = center video audio
            process_audio_file(
                temp_aud, temp_aud, is_decrypt=False,
                method=options.get('aud_method', 'inversion'),
                key=options.get('aud_key', 42),
                num_splits=options.get('aud_splits', 10),
                carrier_freq=carrier_freq,
                vol_factor=vol_bg,
                aud_track='left',
                patch_intervals=patch_intervals
            )
            # Extract central video audio, resampling it to match main_sr exactly
            temp_center_aud = get_temp_file_path(os.path.basename(options['center_path']) + "_center_aud.wav")
            has_center_audio = subprocess.run([ffmpeg_exe, '-y', '-i', options['center_path'], '-vn', '-ar', str(main_sr), temp_center_aud], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creation_flags).returncode == 0

            # Load both and combine Left/Right
            main_data, main_sr = sf.read(temp_aud)
            if len(main_data.shape) > 1:
                main_data = main_data[:, 0]

            center_data = None
            if has_center_audio and os.path.exists(temp_center_aud):
                center_data, center_sr = sf.read(temp_center_aud)
                if len(center_data.shape) > 1:
                    center_data = center_data[:, 0]
                # Extend or trim center audio to match main audio length and apply center volume factor
                center_data = _adjust_audio_length(center_data, len(main_data), center_aud_action) * vol_center
                os.remove(temp_center_aud)
            else:
                center_data = np.zeros_like(main_data)

            stereo_data = np.vstack((main_data, center_data)).T
            sf.write(temp_aud, stereo_data, main_sr)
        elif reverse and (options.get('dual_track') or options.get('has_custom_audio')):
            # Decrypting routed/dual-track audio. Positional contract (same as
            # legacy dual-track): Left -> main audio, Right -> center audio out.
            # With a |ca key each channel is decrypted per its own flag
            # (|cal0/|car0 mean "left in the clear"); legacy |dm keys always
            # decrypt Left and pass Right through.
            if not os.path.exists(temp_aud):
                LiveDebugger.log("AUD_DEC_MISSING", "Encrypted audio track missing; skipping audio decrypt.", level="WARNING", module="AUDIO")
            else:
                stereo_data, sr = sf.read(temp_aud)
                if len(stereo_data.shape) > 1 and stereo_data.shape[1] > 1:
                    left_data = stereo_data[:, 0]
                    right_data = stereo_data[:, 1]
                else:
                    left_data = stereo_data[:, 0] if len(stereo_data.shape) > 1 else stereo_data
                    right_data = None

                use_custom = bool(options.get('has_custom_audio'))
                dec_l = options.get('track_l_enc', True) if use_custom else True
                dec_r = options.get('track_r_enc', True) if use_custom else False
                if dec_l not in (True, False):
                    dec_l = str(dec_l).lower() not in ('false', '0', 'no', 'off')
                if dec_r not in (True, False):
                    dec_r = str(dec_r).lower() not in ('false', '0', 'no', 'off')
                if options.get('dual_track') and 'track_r_enc' not in options:
                    dec_r = False

                def _dec_channel(data, tmp_name):
                    tmp_p = get_temp_file_path(tmp_name)
                    sf.write(tmp_p, data, sr)
                    process_audio_file(
                        tmp_p, tmp_p, is_decrypt=True,
                        method=options.get('aud_method', 'inversion'),
                        key=options.get('aud_key', 42),
                        num_splits=options.get('aud_splits', 10),
                        carrier_freq=carrier_freq,
                        vol_factor=options.get('vol_factor', 1.0),
                        aud_track='both',
                        patch_intervals=patch_intervals
                    )
                    out, _ = sf.read(tmp_p)
                    if len(out.shape) > 1:
                        out = out[:, 0]
                    if os.path.exists(tmp_p):
                        try:
                            os.remove(tmp_p)
                        except Exception:
                            pass
                    return out

                if dec_l:
                    left_data = _dec_channel(left_data, "track_l_dec.wav")
                sf.write(temp_aud, left_data, sr)

                if right_data is not None:
                    if dec_r:
                        right_data = _dec_channel(right_data, "track_r_dec.wav")
                    _rc = right_data if len(right_data.shape) == 1 else right_data[:, 0]
                    sf.write(temp_center_aud_out, _rc, sr)

                if not options.get('center'):
                    # No center video: restore a plain stereo main track.
                    if right_data is not None:
                        _rd = right_data if len(right_data.shape) == 1 else right_data[:, 0]
                        _n = min(len(left_data), len(_rd))
                        sf.write(temp_aud, np.vstack((left_data[:_n], _rd[:_n])).T, sr)
                else:
                    # Duplicate decrypted mono to stereo for normalization.
                    dec_data, dec_sr = sf.read(temp_aud)
                    if len(dec_data.shape) == 1:
                        dec_stereo = np.vstack((dec_data, dec_data)).T
                        sf.write(temp_aud, dec_stereo, dec_sr)
        else:
            # Standard audio mode
            if reverse and not os.path.exists(temp_aud):
                LiveDebugger.log("AUD_DEC_MISSING", "Encrypted audio track missing; skipping audio decrypt.", level="WARNING", module="AUDIO")
            else:
                process_audio_file(
                    temp_aud, temp_aud, is_decrypt=reverse,
                    method=options.get('aud_method', 'inversion'),
                    key=options.get('aud_key', 42),
                    num_splits=options.get('aud_splits', 10),
                    carrier_freq=carrier_freq,
                    vol_factor=options.get('vol_factor', 1.0),
                    aud_track=options.get('aud_track', 'both'),
                    patch_intervals=patch_intervals
                )

    if _packed and reverse:
        # Packed decrypt outputs ONLY the zoomed center: the composite's
        # audio track is the cover's, so muxing it under the inner video
        # would be wrong. Video-only output.
        has_audio = False

    # ── Video capture setup ──────────────────────────────────────────
    cap = _open_video_reader(input_path)
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if total_frames <= 0:
        from core.metadata_prober import probe_media_file
        info = probe_media_file(input_path)
        dur_sec = info.get('duration_sec')
        if dur_sec and dur_sec > 0:
            total_frames = int(dur_sec * fps)
        else:
            total_frames = 999999

    out_w = target_w if target_w else int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    out_h = target_h if target_h else int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    # Most 4:2:0 encoders (libx264, h264_nvenc, ...) reject odd dimensions.
    # Snap to the nearest even size before any geometry is derived so the
    # frame loop, grid and FFmpeg pipe all agree on the same dimensions.
    out_w = max(2, int(round(int(out_w) / 2.0)) * 2)
    out_h = max(2, int(round(int(out_h) / 2.0)) * 2)
    LiveDebugger.log("DIM_EVEN", f"Output dimensions normalized to {out_w}x{out_h}", level="DEBUG", module="VIDEO")
    _cap_w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or out_w)
    _cap_h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or out_h)
    if out_w < _cap_w or out_h < _cap_h:
        LiveDebugger.log("DOWNSCALE", f"Downscaling {_cap_w}x{_cap_h} -> {out_w}x{out_h} (INTER_AREA anti-aliased). The restored video will be at the target resolution.", level="INFO", module="VIDEO")

    # ── Block grid (lossless: last block absorbs edge pixels, or macroblock-aligned) ──
    grid_align = parse_grid_align(options.get('grid_align'))
    _has_zones = bool(
        options.get('patch_segments')
        or options.get('patch_roi')
        or (reverse and options.get('optical_markers'))
    )
    _expand_gb = bool(guard_band > 0 and proc_vid and not _has_zones)
    _ts_normal = bool(temporal_split >= 2 and proc_vid and not _has_zones and not options.get('center'))
    _ts_zones = bool(temporal_split >= 2 and proc_vid and _has_zones and not options.get('center'))
    _ts_center = bool(temporal_split >= 2 and proc_vid and options.get('center') and not _has_zones and not _packed)
    _ts_chunk_frames = max(1, int(round(fps * temporal_interval))) if (_ts_normal or _ts_zones or _ts_center) else 0
    if _ts_normal:
        LiveDebugger.log("TEMPORAL_SPLIT", f"Temporal Frame Split active (normal): parts={temporal_split}, interval={temporal_interval}s ({_ts_chunk_frames} frames/chunk), reverse={reverse}", level="INFO", module="VIDEO")
    elif _ts_zones:
        LiveDebugger.log("TEMPORAL_SPLIT", f"Temporal Frame Split active (zones): parts={temporal_split}, interval={temporal_interval}s ({_ts_chunk_frames} frames/chunk), reverse={reverse}", level="INFO", module="VIDEO")
    elif _ts_center:
        LiveDebugger.log("TEMPORAL_SPLIT", f"Temporal Frame Split active (center): parts={temporal_split}, interval={temporal_interval}s ({_ts_chunk_frames} frames/chunk), reverse={reverse}", level="INFO", module="VIDEO")
    if reverse and _expand_gb:
        in_w, in_h = out_w, out_h
        out_w, out_h = guard_band_orig_size(in_w, in_h, cols, rows, guard_band)
    else:
        in_w, in_h = out_w, out_h

    _use_aligned = (
        grid_align > 0
        and proc_vid
        and not options.get('center')
        and not options.get('patch_segments')
        and not options.get('patch_roi')
    )
    if _use_aligned:
        all_blocks = get_aligned_blocks(out_w, out_h, cols, rows, align=grid_align)
        eff_cols = max(1, min(cols, out_w // grid_align)) if out_w >= grid_align else cols
        eff_rows = max(1, min(rows, out_h // grid_align)) if out_h >= grid_align else rows
        if all_blocks:
            _bw = all_blocks[0][2] - all_blocks[0][0]
            _bh = all_blocks[0][3] - all_blocks[0][1]
            LiveDebugger.log("GRID_ALIGN", f"Macroblock-aligned grid ({grid_align}px): {len(all_blocks)} uniform {_bw}x{_bh} blocks on {out_w}x{out_h}", level="INFO", module="VIDEO")
    else:
        all_blocks = get_blocks(out_w, out_h, cols, rows)  # exactly cols*rows entries
        eff_cols, eff_rows = cols, rows
    n_blocks = len(all_blocks)

    if _expand_gb:
        enc_w, enc_h = guard_band_frame_size(out_w, out_h, eff_cols, eff_rows, guard_band)
        enc_blocks = expand_blocks_with_guard_band(all_blocks, eff_cols, guard_band)
        LiveDebugger.log("GUARD_BAND", f"Tile guard band ({guard_band}px): {out_w}x{out_h} <-> {enc_w}x{enc_h}", level="INFO", module="VIDEO")
    else:
        enc_w, enc_h = out_w, out_h
        enc_blocks = all_blocks
    read_w, read_h = (enc_w, enc_h) if reverse else (out_w, out_h)
    pipe_w, pipe_h = (out_w, out_h) if reverse else (enc_w, enc_h)

    dest_to_src = {idx: idx for idx in range(n_blocks)}

    center_size = options.get('center_size', '1/4')
    outer_indices, inner_indices, (cx1, cy1, cx2, cy2) = get_outer_blocks(cols, rows, out_w, out_h, center_size=center_size)
    N_outer = len(outer_indices)
    C1, R1 = find_best_grid(N_outer, target_ratio=cols/rows)
    src_blocks_outer = get_blocks(out_w, out_h, C1, R1)
    shuffled_outer = seeded_shuffle(list(outer_indices), seed)

    # Precise gapless dimensions for central video
    cw = cx2 - cx1
    ch = cy2 - cy1

    # Calculate inner columns/rows for central video scrambling
    cols_inner, rows_inner = center_inner_grid(cols, rows, center_size)
    center_blocks = get_blocks(cw, ch, cols_inner, rows_inner)
    if _expand_gb:
        enc_center_blocks = expand_blocks_with_guard_band(center_blocks, cols_inner, guard_band)
        _c_start = (cols - cols_inner) // 2
        _r_start = (rows - rows_inner) // 2
        cx1_enc, cy1_enc = enc_blocks[_r_start * cols + _c_start][0], enc_blocks[_r_start * cols + _c_start][1]
        cx2_enc, cy2_enc = enc_blocks[(_r_start + rows_inner - 1) * cols + (_c_start + cols_inner - 1)][2], enc_blocks[(_r_start + rows_inner - 1) * cols + (_c_start + cols_inner - 1)][3]
        cw_enc, ch_enc = cx2_enc - cx1_enc, cy2_enc - cy1_enc
    else:
        enc_center_blocks = center_blocks
        cx1_enc, cy1_enc, cx2_enc, cy2_enc, cw_enc, ch_enc = cx1, cy1, cx2, cy2, cw, ch

    # Setup central video tile scrambling
    dest_to_src_center = {idx: idx for idx in range(cols_inner * rows_inner)}
    shuffled_center = seeded_shuffle(list(range(cols_inner * rows_inner)), seed)
    if reverse:
        for i, v in enumerate(shuffled_center):
            dest_to_src_center[v] = i
    else:
        for i, v in enumerate(shuffled_center):
            dest_to_src_center[i] = v

    if proc_vid and not options.get('center'):
        if reverse:
            fwd = seeded_shuffle(list(range(n_blocks)), seed)
            for i, v in enumerate(fwd):
                dest_to_src[v] = i
        else:
            shuffled = seeded_shuffle(list(range(n_blocks)), seed)
            for i, v in enumerate(shuffled):
                dest_to_src[i] = v

    # ── Spatial Patch per segment or global ROI setup ────────────────
    patch_segments_cfg = options.get('patch_segments')
    global_roi = options.get('patch_roi')
    global_invert = options.get('roi_invert', False)
    placement = options.get('marker_placement', 'outside')

    # Marker placement for every zone dict, marker box and ROI block built
    # below (see effective_marker_placement in core.crypto): 'inside' is
    # honored even for Zone+Center — the nested center overlay sits in the
    # middle of the zone, corner markers survive on the scrambled ring, and
    # decrypt erases them inpaint-first (|mif| rule).

    # Full-layout inside markers (matches images): scramble the FULL roi and
    # stamp markers inside the chaos (no unscrambled margin). job_manager sets
    # the same flag pre-key and records |mif|; direct API calls land here.
    # An explicit False preserves the legacy shrunk layout (old-file tests).
    if 'marker_inside_full' not in options and options.get('optical_markers') \
            and placement == 'inside' and (patch_segments_cfg or global_roi):
        options['marker_inside_full'] = True

    discovered_zones = []

    def _get_effective_roi_blocks(r_roi, inv):
        if not r_roi:
            return None
        rx1, ry1, rx2, ry2 = r_roi
        # Legacy shrunk layout (pre-|mif| files): inside markers lived in an
        # 18px unscrambled margin around a smaller scrambled core, so they
        # LOOKED outside the scrambled zone (unlike images, which always
        # scramble the full ROI). New files stamp inside the chaos and set
        # marker_inside_full (|mif| in the key); decrypt then inpaints the
        # markers BEFORE descrambling the full ROI.
        if options.get('optical_markers') and placement == 'inside' \
                and not options.get('marker_inside_full'):
            if rx1 <= 1.0 and ry1 <= 1.0 and rx2 <= 1.0 and ry2 <= 1.0:
                px1, py1 = int(math.floor(rx1 * out_w)), int(math.floor(ry1 * out_h))
                px2, py2 = int(math.ceil(rx2 * out_w)), int(math.ceil(ry2 * out_h))
            else:
                px1, py1 = int(math.floor(rx1)), int(math.floor(ry1))
                px2, py2 = int(math.ceil(rx2)), int(math.ceil(ry2))
            m_size = 18
            inner_px1 = min(px2, px1 + m_size)
            inner_py1 = min(py2, py1 + m_size)
            inner_px2 = max(inner_px1, px2 - m_size)
            inner_py2 = max(inner_py1, py2 - m_size)
            if (inner_px2 - inner_px1) >= 20 and (inner_py2 - inner_py1) >= 20:
                inner_roi = [inner_px1 / out_w, inner_py1 / out_h, inner_px2 / out_w, inner_py2 / out_h]
                return get_roi_blocks(out_w, out_h, inner_roi, cols, rows, invert=inv)
        return get_roi_blocks(out_w, out_h, r_roi, cols, rows, invert=inv)

    def _create_zone_dict(roi_norm):
        rx1, ry1, rx2, ry2 = roi_norm
        px1, py1 = int(math.floor(rx1 * out_w)), int(math.floor(ry1 * out_h))
        px2, py2 = int(math.ceil(rx2 * out_w)), int(math.ceil(ry2 * out_h))
        m_boxes = _calculate_marker_boxes(out_w, out_h, px1, py1, px2, py2, placement=placement, size=18)
        z_blocks = _get_effective_roi_blocks(roi_norm, global_invert)
        n_b = len(z_blocks)
        z_map = {}
        if reverse:
            fwd = seeded_shuffle(list(range(n_b)), seed)
            for i, v in enumerate(fwd): z_map[v] = i
        else:
            shf = seeded_shuffle(list(range(n_b)), seed)
            for i, v in enumerate(shf): z_map[i] = v
        return {
            "roi": [rx1, ry1, rx2, ry2],
            "pixel_roi": [px1, py1, px2, py2],
            "marker_coords": m_boxes,
            "blocks": z_blocks,
            "mapping": z_map,
            "invert": global_invert
        }

    # Auto-detect optical markers in video if key indicates markers but no explicit ROI was in the key
    if reverse and options.get('optical_markers') and not global_roi and not patch_segments_cfg:
        LiveDebugger.log("MARKER_DETECT", f"Optical marker tag found in key (|opt_{placement[:3]}). Auto-scanning video for markers across timeline...", level="INFO", module="VIDEO")
        probe_cap = _open_video_reader(input_path)
        if probe_cap.isOpened():
            tot_p = int(probe_cap.get(cv2.CAP_PROP_FRAME_COUNT))
            sample_count = min(30, tot_p) if tot_p > 0 else 10
            step = max(1, tot_p // sample_count) if tot_p > 0 else 1

            def _scan_timeline(plc):
                found = []
                cur_idx = 0
                cap = _open_video_reader(input_path)
                try:
                    while cur_idx < tot_p:
                        cap.set(cv2.CAP_PROP_POS_FRAMES, cur_idx)
                        ret_p, frame_p = cap.read()
                        if not ret_p or frame_p is None:
                            break
                        for f_roi in detect_all_optical_markers(frame_p, placement=plc):
                            if not any(
                                abs(f_roi[0] - ex[0]) < 0.02 and
                                abs(f_roi[1] - ex[1]) < 0.02 and
                                abs(f_roi[2] - ex[2]) < 0.02 and
                                abs(f_roi[3] - ex[3]) < 0.02
                                for ex in found
                            ):
                                found.append(f_roi)
                        cur_idx += step
                finally:
                    cap.release()
                return found

            for f_roi in _scan_timeline(placement):
                discovered_zones.append(_create_zone_dict(f_roi))
            # Rescue for pre-fix files: key says opt_ins but Zone+Center
            # coercion stamped outside markers. One-directional (inside->
            # outside only): the reverse direction cannot occur from our
            # encoder, and cross-placement scans can false-positive.
            if not discovered_zones and placement == 'inside':
                LiveDebugger.log("MARKER_DETECT", "No 'inside' markers found; retrying 'outside' (pre-fix Zone+Center files).", level="WARNING", module="VIDEO")
                placement = 'outside'
                options['marker_placement'] = 'outside'
                for f_roi in _scan_timeline(placement):
                    discovered_zones.append(_create_zone_dict(f_roi))
            probe_cap.release()

        if discovered_zones:
            global_roi = list(discovered_zones[0]["roi"])
            options['patch_roi'] = global_roi
            LiveDebugger.log("MARKER_DETECT", f"Auto-detected {len(discovered_zones)} optical marker zone(s)! ROIs: {[z['roi'] for z in discovered_zones]}", level="SUCCESS", module="VIDEO")
        else:
            LiveDebugger.log("MARKER_DETECT", "Warning: Optical marker tag present in key, but markers could not be detected in probed video frames.", level="WARNING", module="VIDEO")

    elif options.get('optical_markers') and global_roi:
        norm_g_roi = list(global_roi)
        if norm_g_roi[0] > 1.0 or norm_g_roi[1] > 1.0 or norm_g_roi[2] > 1.0 or norm_g_roi[3] > 1.0:
            norm_g_roi = [norm_g_roi[0] / out_w, norm_g_roi[1] / out_h, norm_g_roi[2] / out_w, norm_g_roi[3] / out_h]
        discovered_zones.append(_create_zone_dict(norm_g_roi))

    marker_coords = discovered_zones[0]["marker_coords"] if discovered_zones else None

    segment_lookup = []
    if patch_segments_cfg and isinstance(patch_segments_cfg, list):
        for seg in patch_segments_cfg:
            s_start = float(seg.get('start', 0.0))
            s_end = float(seg.get('end', 999999.0))
            s_roi = seg.get('roi', global_roi)
            s_inv = seg.get('invert', global_invert)
            blocks = None
            mapping = None
            if s_roi:
                blocks = _get_effective_roi_blocks(s_roi, s_inv)
                n_b = len(blocks)
                mapping = {}
                if reverse:
                    fwd = seeded_shuffle(list(range(n_b)), seed)
                    for i, v in enumerate(fwd): mapping[v] = i
                else:
                    shf = seeded_shuffle(list(range(n_b)), seed)
                    for i, v in enumerate(shf): mapping[i] = v
            segment_lookup.append({
                "start": s_start, "end": s_end, "roi": s_roi, "invert": s_inv,
                "blocks": blocks, "mapping": mapping
            })
    elif global_roi:
        g_blocks = _get_effective_roi_blocks(global_roi, global_invert)
        n_b = len(g_blocks)
        g_mapping = {}
        if reverse:
            fwd = seeded_shuffle(list(range(n_b)), seed)
            for i, v in enumerate(fwd): g_mapping[v] = i
        else:
            shf = seeded_shuffle(list(range(n_b)), seed)
            for i, v in enumerate(shf): g_mapping[i] = v
        segment_lookup.append({
            "start": 0.0, "end": 999999.0, "roi": global_roi, "invert": global_invert,
            "blocks": g_blocks, "mapping": g_mapping
        })

    # Export grid SVGs during encryption
    if not reverse and options.get('export_svg', True):
        try:
            base, _ = os.path.splitext(output_path)
            export_grid_to_svg(f"{base}_grid.svg", out_w, out_h, cols, rows, has_center=options.get('center', False), center_size=center_size)
            export_scrambled_grid_to_svg(f"{base}_grid_original.svg", out_w, out_h, cols, rows, seed, has_center=options.get('center', False), center_size=center_size, prefix_original=True)
            export_scrambled_grid_to_svg(f"{base}_grid_scrambled.svg", out_w, out_h, cols, rows, seed, has_center=options.get('center', False), center_size=center_size, prefix_original=False)
            # Zone+markers set (separate files): one per timed segment, or a
            # single set for a global roi. Blocks are the EFFECTIVE shuffled
            # blocks (full roi, or the shrunk inner core for legacy
            # pre-|mif| inside-marker files); markers drawn black on top.
            _zone_jobs = []
            if segment_lookup and any(s.get('roi') and s.get('blocks') for s in segment_lookup):
                for _i, _s in enumerate(segment_lookup):
                    if _s.get('roi') and _s.get('blocks'):
                        _zone_jobs.append((f"{base}_zone_seg{_i}", _s['roi'], _s['blocks']))
            elif global_roi:
                _g_blocks = _get_effective_roi_blocks(global_roi, global_invert)
                if _g_blocks:
                    _zone_jobs.append((f"{base}_zone", list(global_roi), _g_blocks))
            if _zone_jobs:
                _want_marks = bool(options.get('optical_markers'))
                for _zp, _zr, _zb in _zone_jobs:
                    _mboxes = None
                    if _want_marks:
                        try:
                            _qx1, _qy1, _qx2, _qy2 = _resolve_zone_pixels(_zr, out_w, out_h)
                            _mboxes = _calculate_marker_boxes(out_w, out_h, _qx1, _qy1, _qx2, _qy2, placement=placement, size=18)
                        except Exception:
                            _mboxes = None
                    _cap = f"placement={placement}" if _want_marks else "markers=off"
                    try:
                        export_zone_to_svg(f"{_zp}.svg", out_w, out_h, _zr, _zb, marker_boxes=_mboxes, caption=_cap)
                        export_scrambled_zone_to_svg(f"{_zp}_original.svg", out_w, out_h, _zr, _zb, seed, marker_boxes=_mboxes, prefix_original=True, caption=_cap)
                        export_scrambled_zone_to_svg(f"{_zp}_scrambled.svg", out_w, out_h, _zr, _zb, seed, marker_boxes=_mboxes, prefix_original=False, caption=_cap)
                    except Exception as _ze:
                        LiveDebugger.log("SVG_EXPORT_WARN", f"Failed to export zone SVG set {_zp}: {_ze}", level="WARNING", module="VIDEO")
        except Exception as e:
            LiveDebugger.log("SVG_EXPORT_WARN", f"Failed to export SVG grids: {e}", level="WARNING", module="VIDEO")

    # Export machine-readable gridmap during encryption (opt-in; SVG stays legacy)
    if not reverse and options.get('export_map', False):
        try:
            from core.gridmap import build_gridmap, export_gridmap_json, export_gridmap_png
            base, _ = os.path.splitext(output_path)
            _gm = build_gridmap(out_w, out_h, cols, rows, seed,
                                has_center=bool(options.get('center', False)),
                                center_size=center_size)
            export_gridmap_json(f"{base}_gridmap.json", _gm)
            export_gridmap_png(f"{base}_gridmap.png", _gm)
        except Exception as e:
            LiveDebugger.log("GRIDMAP_EXPORT_WARN", f"Failed to export gridmap: {e}", level="WARNING", module="VIDEO")

    # ── Center video capture + FPS step accumulation ─────────────────
    # Opened for the fixed-center pipeline AND for the Zone+Center pipeline
    # (a zone acts as a cropped "separate video" that the center media is
    # pasted into, so the center capture is needed whenever zones are armed).
    cap_center = None
    fps_c = 30.0
    total_frames_c = 0
    frame_step_c = 1.0
    wants_center = bool(options.get('center')) or bool(segment_lookup)
    if wants_center and not reverse and options.get('center_path'):
        cap_center = _open_video_reader(options['center_path'])
        fps_c = cap_center.get(cv2.CAP_PROP_FPS) or 30.0
        total_frames_c = int(cap_center.get(cv2.CAP_PROP_FRAME_COUNT))
        if total_frames_c <= 0:
            from core.metadata_prober import probe_media_file
            info_c = probe_media_file(options['center_path'])
            dur_sec_c = info_c.get('duration_sec')
            if dur_sec_c and dur_sec_c > 0:
                total_frames_c = int(dur_sec_c * fps_c)
        # How many center frames to advance per one outer frame
        frame_step_c = fps_c / fps

    # Determine total output frames
    if cap_center and total_frames_c > 0 and outer_end_action != 'stop':
        center_frames_adapted = int(total_frames_c / frame_step_c)
        output_total_frames = max(total_frames, center_frames_adapted)
    else:
        output_total_frames = total_frames  # main video determines length

    # Encrypt timeline (optional .txt, ms precision): where the output video
    # is scrambled vs passthrough. Encrypt-only; decrypt restores whatever
    # this timeline scrambled.
    if not reverse and options.get('export_timeline', True):
        try:
            from core.timeline_txt import export_timeline_txt as _export_tl
            _base, _ = os.path.splitext(output_path)
            _dur = (output_total_frames / fps) if fps else 0.0
            _export_tl(f"{_base}_timeline.txt", options, _dur, fps=fps,
                       source_name=os.path.basename(output_path))
        except Exception as _te:
            LiveDebugger.log("TIMELINE_EXPORT_WARN", f"Failed to export encrypt timeline: {_te}", level="WARNING", module="VIDEO")

    vid_codec = options.get('vid_codec', 'libx264')
    vid_preset = options.get('vid_preset', 'medium')
    use_gpu = options.get('use_gpu', False)
    spatial_mode = options.get('spatial_compression_mode', 'off')

    # Zone Priority steering strength (0..100, 0 = no background softening).
    # Static fallback = slider. Dynamic = green/blue wave ratio over time
    # (needs zone_points + duration in the envelope; slider ignored then).
    # Active only on encrypt with spatial_mode 'priority' (legacy 'zone').
    _steer_strength = 0
    try:
        _steer_strength = max(0, min(100, int(options.get('zone_priority_strength', 40))))
    except Exception:
        _steer_strength = 40
    _steer_base_on = bool(not reverse and spatial_mode in ('priority', 'zone'))
    _steer_dyn = None
    try:
        _env_s = options.get('vid_bitrate_envelope') or {}
        _zp = _env_s.get('zone_points')
        _rp = _env_s.get('points')
        _dur = float(_env_s.get('duration')) if _env_s.get('duration') else 0
        if isinstance(_zp, list) and len(_zp) >= 2 and isinstance(_rp, list) \
                and len(_rp) >= 2 and _dur > 0:
            _steer_dyn = ([max(100.0, min(25000.0, float(v))) for v in _rp],
                          [max(100.0, min(25000.0, float(v))) for v in _zp],
                          _dur)
    except Exception:
        _steer_dyn = None
    _steer_now = _steer_strength
    _steer_active = bool(_steer_base_on and _steer_now > 0)

    chosen_codec, hw_type, extra_hw_args = resolve_video_encoder(vid_codec, use_gpu=use_gpu)
    if hw_type != 'software':
        LiveDebugger.log("GPU_ACCEL", f"Hardware acceleration enabled: using {chosen_codec} ({hw_type})", level="INFO", module="VIDEO")
    if spatial_mode != 'off':
        LiveDebugger.log("SPATIAL_COMP", f"Spatial compression mode active: '{spatial_mode}' (rows={rows}, cols={cols})", level="INFO", module="VIDEO")
    if _steer_active:
        if _steer_dyn is not None:
            LiveDebugger.log("ZONE_PRIORITY", f"Zone Priority DYNAMIC steering (green/blue wave ratio over time, #{len(_steer_dyn[0])} pts, { _steer_dyn[2]:.1f}s)", level="INFO", module="VIDEO")
        else:
            LiveDebugger.log("ZONE_PRIORITY", f"Zone Priority steering ON (strength={_steer_strength}): background outside encrypt zones is softened so rate control feeds the zones", level="INFO", module="VIDEO")

    # Truncate audio to match output video duration if video is being processed
    if proc_vid and has_audio and os.path.exists(temp_aud) and fps and fps > 0 and output_total_frames > 0:
        try:
            import soundfile as _sf_trim
            _vid_dur = output_total_frames / fps
            _aud_d, _aud_sr = _sf_trim.read(temp_aud)
            _max_aud_samples = int(round(_vid_dur * _aud_sr))
            if len(_aud_d) > _max_aud_samples:
                _sf_trim.write(temp_aud, _aud_d[:_max_aud_samples], _aud_sr)
                LiveDebugger.log("AUD_TRUNC_VID", f"Audio track truncated to match video duration ({_vid_dur:.2f}s, {_max_aud_samples} samples)", level="INFO", module="AUDIO")
        except Exception as _e_trim:
            LiveDebugger.log("AUD_TRUNC_ERR", f"Failed to trim audio to video duration: {_e_trim}", level="WARNING", module="AUDIO")

    # ── FFmpeg output writers ────────────────────────────────────────
    cmd = [ffmpeg_exe, '-y', '-f', 'rawvideo', '-vcodec', 'rawvideo',
           '-s', f'{pipe_w}x{pipe_h}', '-pix_fmt', 'bgr24', '-r', str(fps), '-i', '-']
    if has_audio:
        cmd.extend(['-i', temp_aud])

    enc_args = build_video_encoder_args(
        chosen_codec,
        options.get('vid_bitrate', '3000k'),
        vid_preset,
        spatial_mode=spatial_mode,
        rows=rows,
        cols=cols,
        extra_hw_args=extra_hw_args,
        envelope=options.get('vid_bitrate_envelope'),
        scramble_tune=options.get('scramble_tune') == 'on',
        size_target=bool(options.get('auto_quality_plan'))
    )
    if options.get('vid_bitrate_envelope'):
        _ea, _em = _parse_bitrate_envelope(options.get('vid_bitrate_envelope'))
        if _ea and _em:
            LiveDebugger.log("WAVE_BR", f"Wave envelope active: target={_ea}k ceiling={_em}k (constrained VBR)", level="INFO", module="VIDEO")
    if options.get('auto_quality_plan'):
        # The size target only holds when the encoder actually spends the
        # budget: Zone Priority (CRF) and ProRes (fixed profile) size the
        # file themselves, so the target degrades to a ceiling there.
        _plan = options.get('auto_quality_plan') or {}
        if spatial_mode in ('priority', 'zone'):
            LiveDebugger.log("AUTO_QUALITY", f"Zone Priority is quality-driven (CRF): the size target ({_plan.get('pct', 0):+d}%) acts as a ceiling", level="WARNING", module="VIDEO")
        elif 'prores' in (chosen_codec or '').lower():
            LiveDebugger.log("AUTO_QUALITY", "ProRes ignores the bitrate (fixed profile): the size target cannot be met exactly", level="WARNING", module="VIDEO")
        else:
            LiveDebugger.log("AUTO_QUALITY", f"Size target rate control: CRF + maxrate {options.get('vid_bitrate')} (capped quality)", level="INFO", module="VIDEO")
    cmd.extend(enc_args)

    if has_audio:
        aud_c = options.get('aud_codec', 'aac')
        aud_sr = str(options.get('aud_sr', '48000'))
        from core.metadata_prober import sanitize_audio_bitrate, sanitize_audio_sr
        aud_channels = options.get('aud_channels')
        if not aud_channels:
            try:
                import soundfile as _sf_ch
                aud_channels = _sf_ch.info(temp_aud).channels if os.path.exists(temp_aud) else None
            except Exception:
                aud_channels = None
        aud_b = sanitize_audio_bitrate(options.get('aud_bitrate', 'auto'), aud_c, channels=aud_channels)
        aud_sr = sanitize_audio_sr(aud_sr, aud_c)
        if aud_b:
            cmd.extend(['-c:a', aud_c, '-b:a', aud_b, '-ar', aud_sr])
        else:
            cmd.extend(['-c:a', aud_c, '-ar', aud_sr])
        # Keep the full expanded video when temporal split is encrypting:
        # audio stays at its original duration unless the user supplied a longer track.
        if not (not reverse and (_ts_normal or _ts_zones or _ts_center)):
            cmd.append('-shortest')
    else:
        cmd.extend(['-an'])
    cmd.append(output_path)
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creation_flags)

    # Optional Center writer for Decryption
    proc_center = None
    center_w, center_h = cw, ch
    if center_w % 2 or center_h % 2:
        center_w = max(2, int(round(center_w / 2.0)) * 2)
        center_h = max(2, int(round(center_h / 2.0)) * 2)
        LiveDebugger.log("DIM_EVEN_CENTER", f"Center output dimensions normalized to {center_w}x{center_h}", level="DEBUG", module="VIDEO")
    if reverse and options.get('center') and not _packed:
        base, ext = os.path.splitext(output_path)
        output_path_center = f"{base}_center{ext}"
        has_center_aud_out = os.path.exists(temp_center_aud_out)
        if proc_vid and has_center_aud_out and fps and fps > 0 and output_total_frames > 0:
            try:
                import soundfile as _sf_c_trim
                _vid_dur = output_total_frames / fps
                _c_aud_d, _c_aud_sr = _sf_c_trim.read(temp_center_aud_out)
                _c_max_samples = int(round(_vid_dur * _c_aud_sr))
                if len(_c_aud_d) > _c_max_samples:
                    _sf_c_trim.write(temp_center_aud_out, _c_aud_d[:_c_max_samples], _c_aud_sr)
            except Exception:
                pass

        # In Zone+Center mode, the center file holds the nested inner center
        # (regular center-video pipeline inside the zone), not the full zone.
        if options.get('center_in_zone', True) and (segment_lookup or global_roi or discovered_zones):
            target_roi = None
            if segment_lookup and segment_lookup[0].get('roi'):
                target_roi = segment_lookup[0].get('roi')
            elif global_roi:
                target_roi = global_roi
            elif discovered_zones:
                target_roi = discovered_zones[0].get('roi')
            if target_roi:
                zx1, zy1, zx2, zy2 = _resolve_zone_pixels(target_roi, out_w, out_h)
                zw_v = max(2, zx2 - zx1)
                zh_v = max(2, zy2 - zy1)
                try:
                    _zg = _zone_nested_geometry(zw_v, zh_v, cols, rows, center_size, seed)
                    _cw_v, _ch_v = max(2, _zg["cw"]), max(2, _zg["ch"])
                except Exception:
                    _cw_v, _ch_v = zw_v, zh_v
                if _cw_v % 2 != 0: _cw_v += 1
                if _ch_v % 2 != 0: _ch_v += 1
                center_w, center_h = _cw_v, _ch_v

        cmd_center = [ffmpeg_exe, '-y', '-f', 'rawvideo', '-vcodec', 'rawvideo',
                      '-s', f'{center_w}x{center_h}', '-pix_fmt', 'bgr24', '-r', str(fps), '-i', '-']
        if has_center_aud_out:
            cmd_center.extend(['-i', temp_center_aud_out])

        enc_args_center = build_video_encoder_args(
            chosen_codec,
            options.get('vid_bitrate', '3000k'),
            vid_preset,
            spatial_mode=spatial_mode,
            rows=rows_inner if options.get('center') else rows,
            cols=cols_inner if options.get('center') else cols,
            extra_hw_args=extra_hw_args,
            envelope=options.get('vid_bitrate_envelope'),
            scramble_tune=options.get('scramble_tune') == 'on',
            size_target=bool(options.get('auto_quality_plan'))
        )
        cmd_center.extend(enc_args_center)

        if has_center_aud_out:
            aud_c = options.get('aud_codec', 'aac')
            aud_sr = str(options.get('aud_sr', '48000'))
            # Center extracted audio is always mono, so clamp codecs like libopus to mono limits.
            aud_b = sanitize_audio_bitrate(options.get('aud_bitrate', 'auto'), aud_c, channels=1)
            aud_sr = sanitize_audio_sr(aud_sr, aud_c)
            if aud_b:
                cmd_center.extend(['-c:a', aud_c, '-b:a', aud_b, '-ar', aud_sr])
            else:
                cmd_center.extend(['-c:a', aud_c, '-ar', aud_sr])
            cmd_center.append('-shortest')
        else:
            cmd_center.extend(['-an'])
        cmd_center.append(output_path_center)
        proc_center = subprocess.Popen(cmd_center, stdin=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=creation_flags)

    def write_pipe_frame(p, data):
        try:
            p.stdin.write(data)
        except (BrokenPipeError, OSError) as err:
            stderr_msg = ""
            try:
                if p.stdin and not p.stdin.closed:
                    p.stdin.close()
                p.stdin = None
                _, err_bytes = p.communicate(timeout=2)
                if err_bytes:
                    stderr_msg = err_bytes.decode('utf-8', errors='ignore')
            except Exception:
                pass
            raise RuntimeError(f"FFmpeg process ended unexpectedly: {stderr_msg.strip() or str(err)}") from err

    try:
        # ── Main frame loop ──────────────────────────────────────────────
        frame_count = 0
        last_outer_frame = None     # for freeze action on outer video
        last_center_frame = None    # for freeze action on center video
        outer_exhausted = False
        center_exhausted = False
        zone_miss_counts = {}

        def _run_zone_forensic(zone):
            """±1s frame-by-frame refinement on a freshly lost optical zone.

            Opens a SEPARATE probe capture so the sequential main cap is
            never disturbed. Pinpoints the exact loss/recovery second and
            detects moves (mirrors the web studio forensicWindowScan).
            Runs at most once per loss episode (see _was_active flags).
            """
            try:
                fcap = _open_video_reader(input_path)
                if not fcap.isOpened():
                    return
                try:
                    probe_fps = fcap.get(cv2.CAP_PROP_FPS) or fps
                    total_p = int(fcap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
                    try:
                        center_sec = frame_count / fps
                    except Exception:
                        center_sec = 0.0
                    center_idx = int(round(center_sec * probe_fps))

                    def _get_frame(i):
                        if i < 0 or (total_p > 0 and i >= total_p):
                            return None
                        fcap.set(cv2.CAP_PROP_POS_FRAMES, int(i))
                        ok, fr = fcap.read()
                        if not ok or fr is None:
                            return None
                        # Shape exactly like the main loop checks presence
                        # (resized output dims; no_scale centers on canvas).
                        if out_w != fr.shape[1] or out_h != fr.shape[0]:
                            if no_scale:
                                canvas = np.zeros((out_h, out_w, 3), dtype=np.uint8)
                                oh, ow = fr.shape[:2]
                                cw, ch = min(out_w, ow), min(out_h, oh)
                                cxo, cyo = (out_w - cw) // 2, (out_h - ch) // 2
                                fxo, fyo = (ow - cw) // 2, (oh - ch) // 2
                                canvas[cyo:cyo + ch, cxo:cxo + cw] = fr[fyo:fyo + ch, fxo:fxo + cw]
                                fr = canvas
                            else:
                                fr = _resize_frame(fr, out_w, out_h)
                        return fr

                    res = forensic_marker_window(
                        _get_frame, probe_fps, center_idx,
                        zone["marker_coords"], zone["roi"],
                        placement=placement, marker_size=18, window_sec=1.0)
                    zone["forensic"] = res
                    if res.get("moved_roi"):
                        LiveDebugger.log("FORENSIC_MOVED", f"Optical zone {zone['roi']} MOVED at ~{res['lost_sec']}s -> {res['moved_roi']} (frame {res['lost_idx']})", level="WARNING", module="VIDEO")
                    elif res.get("glitch"):
                        LiveDebugger.log("FORENSIC_GLITCH", f"Optical zone {zone['roi']} present on every +-1s resample around frame {center_idx} - transient miss, zone kept", level="INFO", module="VIDEO")
                    else:
                        LiveDebugger.log("FORENSIC_LOSS", f"Optical zone {zone['roi']} lost ~{res['lost_sec']}s (frame {res['lost_idx']}) recovered ~{res['recovered_sec']}s", level="WARNING", module="VIDEO")
                finally:
                    try:
                        fcap.release()
                    except Exception:
                        pass
            except Exception as e:
                LiveDebugger.log("FORENSIC_ERR", f"Forensic scan failed: {e}", level="WARNING", module="VIDEO")

        # Center FPS accumulator
        accumulated_c = 0.0         # fractional center-frame index
        center_read_cursor = 0      # how many frames we've sequentially read from cap_center

        # Temporal frame split state (Step 1: Normal, Step 2: Spatial Zones)
        _ts_enc_buf = []
        _ts_dec_runs = {}           # part_idx -> list of unscrambled frames in current cycle
        _ts_dec_last_part = None
        _ts_z_enc_buf = []          # list of (frame, active_segs)
        _ts_z_dec_runs = {}         # part_idx -> list of (unscrambled_frame, zone_rois)
        _ts_z_dec_last_part = None
        _ts_c_enc_buf = []          # list of (outer_frame, center_frame_or_None)
        _ts_c_dec_runs = {}         # part_idx -> list of (restored_outer, center_frame_to_write)
        _ts_c_dec_last_part = None

        def _ts_flush_center_enc_buf():
            if not _ts_c_enc_buf:
                return
            for p_idx in range(temporal_split):
                for (o_src, c_src) in _ts_c_enc_buf:
                    if video_encrypt_mode in ['external', 'both']:
                        o_part = split_frame_into_parts(o_src, temporal_split, out_w, out_h)[p_idx]
                    else:
                        o_part = o_src
                    nf = np.zeros((enc_h, enc_w, 3), dtype=np.uint8)
                    if video_encrypt_mode in ['external', 'both']:
                        outer_inv_mask = seeded_invert_mask(N_outer, seed) if color_invert == 'blocks' else None
                        for j in range(N_outer):
                            x1, y1, x2, y2 = src_blocks_outer[j]
                            tile = o_part[y1:y2, x1:x2]
                            if color_invert == 'full' or (outer_inv_mask is not None and outer_inv_mask[j]):
                                tile = cv2.bitwise_not(tile)
                            idx = shuffled_outer[j]
                            dx1, dy1, dx2, dy2 = enc_blocks[idx]
                            nf[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
                    else:
                        for idx in outer_indices:
                            sx1, sy1, sx2, sy2 = all_blocks[idx]
                            dx1, dy1, dx2, dy2 = enc_blocks[idx]
                            nf[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                o_part[sy1:sy2, sx1:sx2], dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
                    if c_src is not None:
                        c_part = split_frame_into_parts(c_src, temporal_split, cw, ch)[p_idx] if video_encrypt_mode in ['center', 'both'] else c_src
                        if video_encrypt_mode in ['center', 'both']:
                            c_inv = seeded_invert_mask(cols_inner * rows_inner, seed) if color_invert == 'blocks' else None
                            sc = np.zeros((ch_enc, cw_enc, 3), dtype=np.uint8)
                            for i in range(cols_inner * rows_inner):
                                t_idx = dest_to_src_center[i]
                                sx1, sy1, sx2, sy2 = center_blocks[t_idx]
                                dx1, dy1, dx2, dy2 = enc_center_blocks[i]
                                tile = c_part[sy1:sy2, sx1:sx2]
                                if color_invert == 'full' or (c_inv is not None and c_inv[t_idx]):
                                    tile = cv2.bitwise_not(tile)
                                sc[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                    tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
                            c_part = sc
                        elif _expand_gb:
                            c_part = _resize_frame(c_part, cw_enc, ch_enc)
                        nf[cy1_enc:cy2_enc, cx1_enc:cx2_enc] = c_part
                    nf = stamp_center_temporal_border(nf, cx1_enc, cy1_enc, cx2_enc, cy2_enc, p_idx, temporal_split)
                    write_pipe_frame(proc, nf.tobytes())
            _ts_c_enc_buf.clear()

        def _ts_flush_center_dec_cycle():
            if not _ts_c_dec_runs:
                return
            runs = [_ts_c_dec_runs.get(p_idx, []) for p_idx in range(temporal_split)]
            max_len = max((len(r) for r in runs), default=0)
            if max_len <= 0:
                _ts_c_dec_runs.clear()
                return
            base_run = runs[0] if runs[0] else next((r for r in runs if r), [])
            for k in range(max_len):
                base_o, base_c = base_run[min(k, len(base_run) - 1)]
                if video_encrypt_mode in ['external', 'both']:
                    o_parts = [r[min(k, len(r) - 1)][0] if r else None for r in runs]
                    out_o = merge_parts_into_frame(o_parts, temporal_split, out_w, out_h)
                else:
                    out_o = base_o
                write_pipe_frame(proc, out_o.tobytes())
                if proc_center:
                    if video_encrypt_mode in ['center', 'both']:
                        c_parts = [r[min(k, len(r) - 1)][1] if r else None for r in runs]
                        out_c = merge_parts_into_frame(c_parts, temporal_split, cw, ch)
                    else:
                        out_c = cv2.resize(base_c, (cw, ch))
                    write_pipe_frame(proc_center, out_c.tobytes())
            _ts_c_dec_runs.clear()

        def _ts_zone_local_scramble(zone_img, s_blocks, s_mapping, ox, oy, reverse_mode=False):
            zh_z, zw_z = zone_img.shape[:2]
            out_z = np.zeros((zh_z, zw_z, 3), dtype=np.uint8)
            _mask = seeded_invert_mask(len(s_blocks), seed) if color_invert == 'blocks' else None
            for i_b in range(len(s_blocks)):
                t_b = s_mapping[i_b]
                sx1, sy1, sx2, sy2 = s_blocks[t_b]
                dx1, dy1, dx2, dy2 = s_blocks[i_b]
                lsx1, lsy1, lsx2, lsy2 = max(0, sx1 - ox), max(0, sy1 - oy), min(zw_z, sx2 - ox), min(zh_z, sy2 - oy)
                ldx1, ldy1, ldx2, ldy2 = max(0, dx1 - ox), max(0, dy1 - oy), min(zw_z, dx2 - ox), min(zh_z, dy2 - oy)
                if lsx2 <= lsx1 or lsy2 <= lsy1 or ldx2 <= ldx1 or ldy2 <= ldy1:
                    continue
                tile = zone_img[lsy1:lsy2, lsx1:lsx2]
                if color_invert == 'full' or (_mask is not None and _mask[i_b if reverse_mode else t_b]):
                    tile = cv2.bitwise_not(tile)
                dw_b, dh_b = ldx2 - ldx1, ldy2 - ldy1
                if reverse_mode:
                    out_z[ldy1:ldy2, ldx1:ldx2] = strip_tile_guard_band(tile, dw_b, dh_b, guard_band)
                else:
                    out_z[ldy1:ldy2, ldx1:ldx2] = pad_tile_guard_band(tile, dw_b, dh_b, guard_band, shrink_to_fit=True)
            return out_z

        def _ts_flush_zone_enc_buf():
            if not _ts_z_enc_buf:
                return
            for p_idx in range(temporal_split):
                for (src_f, segs) in _ts_z_enc_buf:
                    nf = src_f.copy()
                    for seg in segs:
                        s_roi = seg.get("roi")
                        if not s_roi:
                            continue
                        px1, py1, px2, py2 = _resolve_zone_pixels(s_roi, out_w, out_h)
                        if px2 <= px1 or py2 <= py1:
                            continue
                        zw_z, zh_z = px2 - px1, py2 - py1
                        z_crop = src_f[py1:py2, px1:px2]
                        z_parts = split_frame_into_parts(z_crop, temporal_split, zw_z, zh_z)
                        z_part = z_parts[p_idx]
                        nf[py1:py2, px1:px2] = _ts_zone_local_scramble(
                            z_part, seg["blocks"], seg["mapping"], px1, py1, reverse_mode=False)
                        if options.get('optical_markers'):
                            nf, _ = stamp_optical_markers(nf, px1, py1, px2, py2, placement=placement)
                            nf = stamp_zone_temporal_marker(nf, px1, py1, px2, py2, p_idx, temporal_split, placement=placement)
                    if not options.get('optical_markers'):
                        nf = stamp_temporal_marker(nf, p_idx, temporal_split)
                    write_pipe_frame(proc, nf.tobytes())
            _ts_z_enc_buf.clear()

        def _ts_flush_zone_dec_cycle():
            if not _ts_z_dec_runs:
                return
            runs = [_ts_z_dec_runs.get(p_idx, []) for p_idx in range(temporal_split)]
            max_len = max((len(r) for r in runs), default=0)
            if max_len <= 0:
                _ts_z_dec_runs.clear()
                return
            # Prefer Part 0 frames for the unencrypted background so extra tail is trimmed cleanly.
            base_run = runs[0] if runs[0] else next((r for r in runs if r), [])
            for k in range(max_len):
                base_frame, zone_boxes = base_run[min(k, len(base_run) - 1)]
                out_f = base_frame.copy()
                for (px1, py1, px2, py2) in zone_boxes:
                    zw_z, zh_z = px2 - px1, py2 - py1
                    if zw_z <= 0 or zh_z <= 0:
                        continue
                    part_crops = []
                    for r in runs:
                        if not r:
                            part_crops.append(None)
                        else:
                            rf, _ = r[min(k, len(r) - 1)]
                            part_crops.append(rf[py1:py2, px1:px2])
                    out_f[py1:py2, px1:px2] = merge_parts_into_frame(part_crops, temporal_split, zw_z, zh_z)
                write_pipe_frame(proc, out_f.tobytes())
            _ts_z_dec_runs.clear()

        def _ts_scramble_single(src_frame, part_idx):
            nf = np.zeros((enc_h, enc_w, 3), dtype=np.uint8) if _expand_gb else src_frame.copy()
            _mask = seeded_invert_mask(n_blocks, seed) if color_invert == 'blocks' else None
            for i in range(n_blocks):
                t_idx = dest_to_src[i]
                sx1, sy1, sx2, sy2 = all_blocks[t_idx]
                dx1, dy1, dx2, dy2 = enc_blocks[i]
                tile = src_frame[sy1:sy2, sx1:sx2]
                if color_invert == 'full' or (_mask is not None and _mask[t_idx]):
                    tile = cv2.bitwise_not(tile)
                nf[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                    tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
            return stamp_temporal_marker(nf, part_idx, temporal_split)

        def _ts_unscramble_single(enc_frame):
            nf = enc_frame[0:out_h, 0:out_w].copy() if _expand_gb else enc_frame.copy()
            _mask = seeded_invert_mask(n_blocks, seed) if color_invert == 'blocks' else None
            for i in range(n_blocks):
                t_idx = dest_to_src[i]
                sx1, sy1, sx2, sy2 = enc_blocks[t_idx]
                dx1, dy1, dx2, dy2 = all_blocks[i]
                tile = enc_frame[sy1:sy2, sx1:sx2]
                if color_invert == 'full' or (_mask is not None and _mask[i]):
                    tile = cv2.bitwise_not(tile)
                nf[dy1:dy2, dx1:dx2] = strip_tile_guard_band(
                    tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
            return nf

        def _ts_flush_enc_buf():
            if not _ts_enc_buf:
                return
            per_part = [[] for _ in range(temporal_split)]
            for src_f in _ts_enc_buf:
                split_parts = split_frame_into_parts(src_f, temporal_split, out_w, out_h)
                for p_idx in range(temporal_split):
                    per_part[p_idx].append(split_parts[p_idx])
            for p_idx in range(temporal_split):
                for p_frame in per_part[p_idx]:
                    write_pipe_frame(proc, _ts_scramble_single(p_frame, p_idx).tobytes())
            _ts_enc_buf.clear()

        def _ts_flush_dec_cycle():
            if not _ts_dec_runs:
                return
            runs = [_ts_dec_runs.get(p_idx, []) for p_idx in range(temporal_split)]
            max_len = max((len(r) for r in runs), default=0)
            if max_len <= 0:
                _ts_dec_runs.clear()
                return
            for k in range(max_len):
                parts_k = []
                for r in runs:
                    if not r:
                        parts_k.append(None)
                    else:
                        parts_k.append(r[min(k, len(r) - 1)])
                merged = merge_parts_into_frame(parts_k, temporal_split, out_w, out_h)
                write_pipe_frame(proc, merged.tobytes())
            _ts_dec_runs.clear()

        while frame_count < output_total_frames:
            # ── Read outer frame ─────────────────────────────────────────
            ret, frame = cap.read()
            if not ret:
                outer_exhausted = True
                if outer_end_action == 'loop':
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ret, frame = cap.read()
                    if not ret:
                        break  # truly empty video
                elif outer_end_action == 'freeze' and last_outer_frame is not None:
                    frame = last_outer_frame.copy()
                elif outer_end_action == 'black' and last_outer_frame is not None:
                    frame = np.zeros_like(last_outer_frame)
                else:
                    break  # 'stop' or no prior frame

            if frame is not None:
                last_outer_frame = frame

            # ── Resize outer frame if needed ─────────────────────────────
            if frame is not None and (read_w != frame.shape[1] or read_h != frame.shape[0]):
                if no_scale:
                    canvas = np.zeros((read_h, read_w, 3), dtype=np.uint8)
                    _orig_fh, _orig_fw = frame.shape[:2]
                    copy_w, copy_h = min(read_w, _orig_fw), min(read_h, _orig_fh)
                    cxo, cyo = (read_w - copy_w) // 2, (read_h - copy_h) // 2
                    fxo, fyo = (_orig_fw - copy_w) // 2, (_orig_fh - copy_h) // 2
                    canvas[cyo:cyo+copy_h, cxo:cxo+copy_w] = frame[fyo:fyo+copy_h, fxo:fxo+copy_w]
                    frame = canvas
                else:
                    frame = _resize_frame(frame, read_w, read_h)

            # Determine if current frame timestamp falls in a patch segment
            current_sec = frame_count / fps
            is_in_patch = True
            if patch_intervals is not None:
                is_in_patch = any(start_s <= current_sec <= end_s for start_s, end_s in patch_intervals)

            # Per-frame steering strength: dynamic green/blue wave ratio when
            # available, else the static slider fallback.
            _steer_now = _steer_strength
            if _steer_dyn is not None and _steer_base_on:
                try:
                    _t = max(0.0, min(1.0, current_sec / _steer_dyn[2]))
                    _steer_now = _dynamic_steer_strength(_steer_dyn[0], _steer_dyn[1], _t)
                except Exception:
                    _steer_now = _steer_strength
            _steer_active = bool(_steer_base_on and _steer_now > 0)

            # In optical marker or temporal-split zone decrypt mode, presence is checked per-frame inside the frame processor
            if reverse and (options.get('optical_markers') or _ts_zones):
                is_in_patch = True

            if proc_vid and is_in_patch:
                if options.get('center'):
                    # Packed is a fixed-center composite only: zones are ignored
                    # (the nested Zone+Center pipeline would re-scramble layers).
                    _zc_dec = bool(reverse and not _packed and options.get('center_in_zone', True)
                                   and (segment_lookup or discovered_zones or options.get('optical_markers')))
                    _zc_enc = bool(not reverse and not _packed and options.get('center_in_zone', True)
                                   and segment_lookup and cap_center)
                    if _zc_dec:
                        # Zone+Center decrypt with a regular center-video pipeline
                        # INSIDE each zone: delete the nested center overlay and
                        # descramble the nested outer ring per external/both, so
                        # the main output shows the clean zone background and the
                        # _center file receives the clean nested center.
                        # Markers are detected first (inside markers are erased
                        # inpaint-first below, before the nested descramble).
                        zc_rects = []
                        if options.get('optical_markers'):
                            for z in discovered_zones:
                                z_id = id(z)
                                if check_marker_presence(frame, z["marker_coords"], marker_size=18):
                                    zone_miss_counts[z_id] = 0
                                    zc_rects.append(z["pixel_roi"])
                                elif zone_miss_counts.get(z_id, 99) < 2:
                                    zone_miss_counts[z_id] += 1
                                    zc_rects.append(z["pixel_roi"])
                            scan_interval = 5 if not zc_rects else 30
                            if (frame_count % scan_interval == 0) or (frame_count < 10 and not discovered_zones):
                                found_rois = detect_all_optical_markers(frame, placement=placement)
                                for f_roi in found_rois:
                                    if not any(
                                        abs(f_roi[0] - z["roi"][0]) < 0.02 and
                                        abs(f_roi[1] - z["roi"][1]) < 0.02 and
                                        abs(f_roi[2] - z["roi"][2]) < 0.02 and
                                        abs(f_roi[3] - z["roi"][3]) < 0.02
                                        for z in discovered_zones
                                    ):
                                        new_z = _create_zone_dict(f_roi)
                                        discovered_zones.append(new_z)
                                        if check_marker_presence(frame, new_z["marker_coords"], marker_size=18):
                                            zc_rects.append(new_z["pixel_roi"])
                        elif segment_lookup:
                            for s_info in segment_lookup:
                                if s_info["start"] <= current_sec <= s_info["end"] and s_info.get("roi"):
                                    qx1, qy1, qx2, qy2 = _resolve_zone_pixels(s_info["roi"], out_w, out_h)
                                    if qx2 > qx1 and qy2 > qy1:
                                        zc_rects.append([qx1, qy1, qx2, qy2])
                        if zc_rects:
                            new_frame = frame.copy()
                            for z_i, (px1, py1, px2, py2) in enumerate(zc_rects):
                                zw, zh = max(2, px2 - px1), max(2, py2 - py1)
                                patch = frame[py1:py2, px1:px2]
                                if patch.size == 0:
                                    continue
                                if patch.shape[1] != zw or patch.shape[0] != zh:
                                    patch = cv2.resize(patch, (zw, zh))
                                # Inside markers sit ON the scrambled ring: erase
                                # them BEFORE the nested descramble (|mif/
                                # full-layout rule), not after.
                                _in_first = bool(options.get('optical_markers') and placement == 'inside')
                                if _in_first:
                                    patch = inpaint_optical_markers(patch, 0, 0, zw, zh, placement='inside')
                                restored_zone, clean_center = _decrypt_zone_nested(
                                    patch, cols, rows, center_size, seed, video_encrypt_mode,
                                    color_invert=color_invert, guard_band=guard_band)
                                new_frame[py1:py2, px1:px2] = restored_zone
                                if options.get('optical_markers') and not _in_first:
                                    new_frame = inpaint_optical_markers(new_frame, px1, py1, px2, py2, placement=placement)
                                if proc_center and z_i == 0:
                                    # One center frame per outer frame; extra zones stay in main output.
                                    center_out = cv2.resize(clean_center, (center_w, center_h))
                                    write_pipe_frame(proc_center, center_out.tobytes())
                            write_pipe_frame(proc, new_frame.tobytes())
                        else:
                            write_pipe_frame(proc, frame.tobytes())
                            if proc_center:
                                write_pipe_frame(proc_center, np.zeros((center_h, center_w, 3), dtype=np.uint8).tobytes())
                    elif _zc_enc:
                        # Zone+Center encryption with a regular center-video
                        # pipeline INSIDE each active zone: the zone background
                        # is scrambled per external/both and the center video is
                        # overlaid into the nested inner rect per center/both.
                        # Optical markers stamped outside afterwards.
                        active_segs = [s for s in segment_lookup if s["start"] <= current_sec <= s["end"]]
                        if active_segs:
                            target_c_idx = int(accumulated_c)
                            while center_read_cursor <= target_c_idx:
                                rc, fc = cap_center.read()
                                if not rc:
                                    center_exhausted = True
                                    break
                                last_center_frame = fc
                                center_read_cursor += 1
                            if center_exhausted and center_end_action == 'loop':
                                cap_center.set(cv2.CAP_PROP_POS_FRAMES, 0)
                                center_read_cursor = 0
                                accumulated_c = 0.0
                                center_exhausted = False
                                rc, fc = cap_center.read()
                                if rc:
                                    last_center_frame = fc
                                    center_read_cursor = 1
                            elif center_exhausted and center_end_action == 'black':
                                last_center_frame = np.zeros((2, 2, 3), dtype=np.uint8)

                            center_patch = last_center_frame
                            accumulated_c += frame_step_c

                            new_frame = frame.copy()
                            for seg in active_segs:
                                s_roi = seg.get("roi")
                                if not s_roi:
                                    continue
                                px1, py1, px2, py2 = _resolve_zone_pixels(s_roi, out_w, out_h)
                                if px2 <= px1 or py2 <= py1:
                                    continue
                                zw, zh = max(2, px2 - px1), max(2, py2 - py1)
                                zone_bg = frame[py1:py2, px1:px2]
                                if zone_bg.shape[1] != zw or zone_bg.shape[0] != zh:
                                    zone_bg = cv2.resize(zone_bg, (zw, zh))

                                if center_patch is not None:
                                    new_zone = _encrypt_zone_nested(
                                        zone_bg, center_patch, cols, rows,
                                        center_size, seed, video_encrypt_mode,
                                        color_invert=color_invert, guard_band=guard_band)
                                    new_frame[py1:py2, px1:px2] = new_zone
                                else:
                                    s_blocks = seg.get("blocks")
                                    s_mapping = seg.get("mapping")
                                    if s_blocks and s_mapping:
                                        for i in range(len(s_blocks)):
                                            t_idx = s_mapping[i]
                                            sx1, sy1, sx2, sy2 = s_blocks[t_idx]
                                            dx1, dy1, dx2, dy2 = s_blocks[i]
                                            tile = frame[sy1:sy2, sx1:sx2]
                                            dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                                            new_frame[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                                tile, dw_blk, dh_blk, guard_band, shrink_to_fit=True)

                                if options.get('optical_markers'):
                                    new_frame, _ = stamp_optical_markers(new_frame, px1, py1, px2, py2, placement=placement)

                            if _steer_active and active_segs:
                                _k, _c, _m = _collect_priority_rects(
                                    active_segs, out_w, out_h,
                                    want_markers=bool(options.get('optical_markers')),
                                    placement=options.get('marker_placement', 'outside'))
                                if _k or _c:
                                    new_frame = _soften_outside_zones(
                                        new_frame, _k, _c, _m, _steer_now)
                            write_pipe_frame(proc, new_frame.tobytes())
                        else:
                            write_pipe_frame(proc, frame.tobytes())
                    elif reverse:
                        # ── Decrypt / restore outer background ───────────
                        restored_frame = np.zeros((out_h, out_w, 3), dtype=np.uint8)
                        if video_encrypt_mode in ['external', 'both']:
                            outer_inv_mask = seeded_invert_mask(N_outer, seed) if color_invert == 'blocks' else None
                            for j in range(N_outer):
                                idx = shuffled_outer[j]
                                dx1, dy1, dx2, dy2 = enc_blocks[idx]
                                tile = frame[dy1:dy2, dx1:dx2]
                                if color_invert == 'full' or (outer_inv_mask is not None and outer_inv_mask[j]):
                                    tile = cv2.bitwise_not(tile)
                                x1, y1, x2, y2 = src_blocks_outer[j]
                                restored_frame[y1:y2, x1:x2] = strip_tile_guard_band(
                                    tile, x2 - x1, y2 - y1, guard_band if _expand_gb else 0)
                        elif _expand_gb:
                            for idx in outer_indices:
                                sx1, sy1, sx2, sy2 = enc_blocks[idx]
                                dx1, dy1, dx2, dy2 = all_blocks[idx]
                                restored_frame[dy1:dy2, dx1:dx2] = strip_tile_guard_band(
                                    frame[sy1:sy2, sx1:sx2], dx2 - dx1, dy2 - dy1, guard_band)
                        else:
                            restored_frame = frame.copy()

                        # ── Decrypt / restore center video frame ─────────
                        center_frame = frame[cy1_enc:cy2_enc, cx1_enc:cx2_enc]
                        if video_encrypt_mode in ['center', 'both']:
                            center_inv_mask = seeded_invert_mask(cols_inner * rows_inner, seed) if color_invert == 'blocks' else None
                            unscrambled_c = np.zeros((ch, cw, 3), dtype=np.uint8)
                            for i in range(cols_inner * rows_inner):
                                t_idx = dest_to_src_center[i]
                                sx1, sy1, sx2, sy2 = enc_center_blocks[t_idx]
                                dx1, dy1, dx2, dy2 = center_blocks[i]
                                tile = center_frame[sy1:sy2, sx1:sx2]
                                if color_invert == 'full' or (center_inv_mask is not None and center_inv_mask[i]):
                                    tile = cv2.bitwise_not(tile)
                                dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                                unscrambled_c[dy1:dy2, dx1:dx2] = strip_tile_guard_band(
                                    tile, dw_blk, dh_blk, guard_band if _expand_gb else 0)
                            center_frame_to_write = unscrambled_c
                        else:
                            center_frame_to_write = center_frame

                        if _packed:
                            # Packed decrypt: zoom the untouched inner video to
                            # the full frame — it is the ONLY output (no cover
                            # restore, no separate _center file).
                            zoomed = _resize_frame(center_frame, out_w, out_h)
                            write_pipe_frame(proc, zoomed.tobytes())
                        elif _ts_center:
                            c_part_idx = detect_center_temporal_border(frame, cx1_enc, cy1_enc, cx2_enc, cy2_enc, temporal_split)
                            if (_ts_c_dec_last_part is not None
                                    and c_part_idx < _ts_c_dec_last_part
                                    and _ts_c_dec_runs):
                                _ts_flush_center_dec_cycle()
                            _ts_c_dec_runs.setdefault(c_part_idx, []).append((restored_frame, center_frame_to_write))
                            _ts_c_dec_last_part = c_part_idx
                        else:
                            write_pipe_frame(proc, restored_frame.tobytes())
                            if proc_center:
                                center_out = cv2.resize(center_frame_to_write, (cw, ch))
                                write_pipe_frame(proc_center, center_out.tobytes())
                    else:
                        if _ts_center:
                            c_buf_frame = None
                            if cap_center:
                                target_c_idx = int(accumulated_c)
                                while center_read_cursor <= target_c_idx:
                                    rc, fc = cap_center.read()
                                    if not rc:
                                        center_exhausted = True
                                        break
                                    last_center_frame = fc
                                    center_read_cursor += 1
                                if center_exhausted:
                                    if center_end_action == 'loop':
                                        cap_center.set(cv2.CAP_PROP_POS_FRAMES, 0)
                                        center_read_cursor = 0
                                        accumulated_c = 0.0
                                        center_exhausted = False
                                        rc, fc = cap_center.read()
                                        if rc:
                                            last_center_frame = fc
                                            center_read_cursor = 1
                                    elif center_end_action == 'black':
                                        last_center_frame = np.zeros((ch, cw, 3), dtype=np.uint8)
                                accumulated_c += frame_step_c
                                if last_center_frame is not None:
                                    c_buf_frame = _resize_frame(last_center_frame, cw, ch)
                            _ts_c_enc_buf.append((frame.copy(), c_buf_frame))
                            if len(_ts_c_enc_buf) >= _ts_chunk_frames:
                                _ts_flush_center_enc_buf()
                            frame_count += 1
                            if frame_count % 3 == 0:
                                is_cancelled_cb = options.get('is_cancelled')
                                if is_cancelled_cb and is_cancelled_cb():
                                    raise RuntimeError("Processing cancelled by user")
                            if total_frames > 0 and frame_count % 5 == 0:
                                progress_dict[task_id] = int((frame_count / max(output_total_frames, 1)) * 100)
                            continue
                        # ── Encrypt outer background ──────────────────────
                        new_frame = np.zeros((enc_h, enc_w, 3), dtype=np.uint8)
                        if video_encrypt_mode in ['external', 'both']:
                            outer_inv_mask = seeded_invert_mask(N_outer, seed) if color_invert == 'blocks' else None
                            for j in range(N_outer):
                                x1, y1, x2, y2 = src_blocks_outer[j]
                                tile = frame[y1:y2, x1:x2]
                                if color_invert == 'full' or (outer_inv_mask is not None and outer_inv_mask[j]):
                                    tile = cv2.bitwise_not(tile)
                                idx = shuffled_outer[j]
                                dx1, dy1, dx2, dy2 = enc_blocks[idx]
                                new_frame[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                    tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
                        else:
                            for idx in outer_indices:
                                sx1, sy1, sx2, sy2 = all_blocks[idx]
                                dx1, dy1, dx2, dy2 = enc_blocks[idx]
                                new_frame[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                    frame[sy1:sy2, sx1:sx2], dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)

                        # ── Read center video frame (FPS step accumulation) ─
                        if cap_center:
                            target_c_idx = int(accumulated_c)

                            while center_read_cursor <= target_c_idx:
                                rc, fc = cap_center.read()
                                if not rc:
                                    center_exhausted = True
                                    break
                                last_center_frame = fc
                                center_read_cursor += 1

                            if center_exhausted:
                                if center_end_action == 'loop':
                                    cap_center.set(cv2.CAP_PROP_POS_FRAMES, 0)
                                    center_read_cursor = 0
                                    accumulated_c = 0.0
                                    center_exhausted = False
                                    rc, fc = cap_center.read()
                                    if rc:
                                        last_center_frame = fc
                                        center_read_cursor = 1
                                elif center_end_action == 'black':
                                    last_center_frame = np.zeros((ch, cw, 3), dtype=np.uint8)

                            frame_c = last_center_frame
                            accumulated_c += frame_step_c

                            if frame_c is not None:
                                frame_c_resized = _resize_frame(frame_c, cw, ch)

                                if video_encrypt_mode in ['center', 'both']:
                                    center_inv_mask = seeded_invert_mask(cols_inner * rows_inner, seed) if color_invert == 'blocks' else None
                                    scrambled_c = np.zeros((ch_enc, cw_enc, 3), dtype=np.uint8)
                                    for i in range(cols_inner * rows_inner):
                                        t_idx = dest_to_src_center[i]
                                        sx1, sy1, sx2, sy2 = center_blocks[t_idx]
                                        dx1, dy1, dx2, dy2 = enc_center_blocks[i]
                                        tile = frame_c_resized[sy1:sy2, sx1:sx2]
                                        if color_invert == 'full' or (center_inv_mask is not None and center_inv_mask[t_idx]):
                                            tile = cv2.bitwise_not(tile)
                                        dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                                        scrambled_c[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                            tile, dw_blk, dh_blk, guard_band if _expand_gb else 0)
                                    frame_c_resized = scrambled_c
                                elif _expand_gb:
                                    frame_c_resized = _resize_frame(frame_c_resized, cw_enc, ch_enc)

                                new_frame[cy1_enc:cy2_enc, cx1_enc:cx2_enc] = frame_c_resized

                        write_pipe_frame(proc, new_frame.tobytes())
                else:
                    # ── Simple full-frame or Selective Spatial ROI scramble (no center) ────────────
                    matched_seg = None
                    if reverse and options.get('optical_markers'):
                        # Multi-Zone Optical Marker Decryption
                        active_marker_zones = []
                        for z in discovered_zones:
                            z_id = id(z)
                            if check_marker_presence(frame, z["marker_coords"], marker_size=18):
                                zone_miss_counts[z_id] = 0
                                active_marker_zones.append(z)
                            elif zone_miss_counts.get(z_id, 99) < 2:
                                # Temporal hysteresis: allow up to 2 frames of momentary compression drop
                                zone_miss_counts[z_id] += 1
                                active_marker_zones.append(z)

                        # Dynamic discovery for bursts or timestamps not caught during initial probe (throttled to 5 frames when searching, 30 when locked)
                        scan_interval = 5 if not active_marker_zones else 30
                        if (frame_count % scan_interval == 0) or (frame_count < 10 and not discovered_zones):
                            found_rois = detect_all_optical_markers(frame, placement=placement)
                            for f_roi in found_rois:
                                if not any(
                                    abs(f_roi[0] - z["roi"][0]) < 0.02 and
                                    abs(f_roi[1] - z["roi"][1]) < 0.02 and
                                    abs(f_roi[2] - z["roi"][2]) < 0.02 and
                                    abs(f_roi[3] - z["roi"][3]) < 0.02
                                    for z in discovered_zones
                                ):
                                    new_z = _create_zone_dict(f_roi)
                                    discovered_zones.append(new_z)
                                    if check_marker_presence(frame, new_z["marker_coords"], marker_size=18):
                                        if new_z not in active_marker_zones:
                                            active_marker_zones.append(new_z)

                        # Forensic ±1s refinement on freshly lost zones (once
                        # per episode): pinpoint the exact loss/recovery
                        # second + detect moves. Re-arms when the zone
                        # recovers (miss counter back to 0 while active).
                        for z in discovered_zones:
                            z_id = id(z)
                            _is_active = any(zz is z for zz in active_marker_zones)
                            if _is_active:
                                z["_was_active"] = True
                                if z.get("_forensic_done") and zone_miss_counts.get(z_id, 0) == 0:
                                    z["_forensic_done"] = False
                            elif z.get("_was_active", False):
                                z["_was_active"] = False
                                if not z.get("_forensic_done"):
                                    z["_forensic_done"] = True
                                    _run_zone_forensic(z)

                        if active_marker_zones:
                            if _ts_zones:
                                z0x1, z0y1, z0x2, z0y2 = active_marker_zones[0]["pixel_roi"]
                                part_idx = detect_zone_temporal_marker(frame, z0x1, z0y1, z0x2, z0y2, temporal_split, placement=placement)
                                new_frame = frame.copy()
                                z_boxes = []
                                for z in active_marker_zones:
                                    px1, py1, px2, py2 = z["pixel_roi"]
                                    new_frame[py1:py2, px1:px2] = _ts_zone_local_scramble(
                                        frame[py1:py2, px1:px2], z["blocks"], z["mapping"], px1, py1, reverse_mode=True)
                                    new_frame = inpaint_optical_markers(new_frame, px1, py1, px2, py2, placement=placement)
                                    new_frame = inpaint_zone_temporal_marker(new_frame, px1, py1, px2, py2, temporal_split, placement=placement)
                                    z_boxes.append((px1, py1, px2, py2))
                                if (_ts_z_dec_last_part is not None
                                        and part_idx < _ts_z_dec_last_part
                                        and _ts_z_dec_runs):
                                    _ts_flush_zone_dec_cycle()
                                _ts_z_dec_runs.setdefault(part_idx, []).append((new_frame, z_boxes))
                                _ts_z_dec_last_part = part_idx
                            else:
                                new_frame = frame.copy()
                                for z in active_marker_zones:
                                    s_blocks = z["blocks"]
                                    s_mapping = z["mapping"]
                                    n_s_blocks = len(s_blocks)
                                    for i in range(n_s_blocks):
                                        t_idx = s_mapping[i]
                                        sx1, sy1, sx2, sy2 = s_blocks[t_idx]
                                        dx1, dy1, dx2, dy2 = s_blocks[i]
                                        tile = frame[sy1:sy2, sx1:sx2]
                                        dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                                        new_frame[dy1:dy2, dx1:dx2] = strip_tile_guard_band(tile, dw_blk, dh_blk, guard_band)

                                    px1, py1, px2, py2 = z["pixel_roi"]
                                    new_frame = inpaint_optical_markers(new_frame, px1, py1, px2, py2, placement=placement)
                                write_pipe_frame(proc, new_frame.tobytes())
                        else:
                            if _ts_zones and _ts_z_dec_runs:
                                _ts_flush_zone_dec_cycle()
                                _ts_z_dec_last_part = None
                            write_pipe_frame(proc, frame.tobytes())

                    elif not reverse and segment_lookup:
                        # Zone+Center / Multi-Zone Timeline Segment Encryption.
                        # Combined mode (center media + active zone): a regular
                        # center-video pipeline runs INSIDE each active zone
                        # (nested outer ring + inner center per video_encrypt_mode).
                        # Background outside the zone stays untouched; optical
                        # markers are stamped afterwards (forced 'outside').
                        active_segs = [s for s in segment_lookup if s["start"] <= current_sec <= s["end"]]
                        if active_segs:
                            if _ts_zones and not (cap_center and options.get('center_in_zone', True)):
                                _ts_z_enc_buf.append((frame.copy(), active_segs))
                                if len(_ts_z_enc_buf) >= _ts_chunk_frames:
                                    _ts_flush_zone_enc_buf()
                                frame_count += 1
                                if frame_count % 3 == 0:
                                    is_cancelled_cb = options.get('is_cancelled')
                                    if is_cancelled_cb and is_cancelled_cb():
                                        raise RuntimeError("Processing cancelled by user")
                                if total_frames > 0 and frame_count % 5 == 0:
                                    progress_dict[task_id] = int((frame_count / max(output_total_frames, 1)) * 100)
                                continue
                            use_zone_center = bool(cap_center and options.get('center_in_zone', True))
                            center_patch = None
                            if use_zone_center:
                                target_c_idx = int(accumulated_c)
                                while center_read_cursor <= target_c_idx:
                                    rc, fc = cap_center.read()
                                    if not rc:
                                        center_exhausted = True
                                        break
                                    last_center_frame = fc
                                    center_read_cursor += 1
                                if center_exhausted and center_end_action == 'loop':
                                    cap_center.set(cv2.CAP_PROP_POS_FRAMES, 0)
                                    center_read_cursor = 0
                                    accumulated_c = 0.0
                                    center_exhausted = False
                                    rc, fc = cap_center.read()
                                    if rc:
                                        last_center_frame = fc
                                        center_read_cursor = 1
                                elif center_exhausted and center_end_action == 'black':
                                    last_center_frame = np.zeros((2, 2, 3), dtype=np.uint8)
                                # 'freeze' (or unknown): keep last_center_frame as-is.
                                center_patch = last_center_frame
                                accumulated_c += frame_step_c

                            new_frame = frame.copy()
                            for seg in active_segs:
                                s_roi = seg["roi"]
                                if not s_roi:
                                    continue
                                px1, py1, px2, py2 = _resolve_zone_pixels(s_roi, out_w, out_h)
                                if px2 <= px1 or py2 <= py1:
                                    continue
                                zw, zh = max(2, px2 - px1), max(2, py2 - py1)

                                if use_zone_center and center_patch is not None:
                                    zone_bg = frame[py1:py2, px1:px2]
                                    if zone_bg.shape[1] != zw or zone_bg.shape[0] != zh:
                                        zone_bg = cv2.resize(zone_bg, (zw, zh))
                                    new_zone = _encrypt_zone_nested(
                                        zone_bg, center_patch, cols, rows,
                                        center_size, seed, video_encrypt_mode,
                                        color_invert=color_invert, guard_band=guard_band)
                                    new_frame[py1:py2, px1:px2] = new_zone
                                else:
                                    # Standard zone scramble (scrambling background inside zone)
                                    s_blocks = seg["blocks"]
                                    s_mapping = seg["mapping"]
                                    for i in range(len(s_blocks)):
                                        t_idx = s_mapping[i]
                                        sx1, sy1, sx2, sy2 = s_blocks[t_idx]
                                        dx1, dy1, dx2, dy2 = s_blocks[i]
                                        tile = frame[sy1:sy2, sx1:sx2]
                                        dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                                        new_frame[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                            tile, dw_blk, dh_blk, guard_band, shrink_to_fit=True)

                                # Stamp corner optical markers if configured
                                if options.get('optical_markers'):
                                    new_frame, _ = stamp_optical_markers(new_frame, px1, py1, px2, py2, placement=placement)

                            if _steer_active and active_segs:
                                _k, _c, _m = _collect_priority_rects(
                                    active_segs, out_w, out_h,
                                    want_markers=bool(options.get('optical_markers')),
                                    placement=options.get('marker_placement', 'outside'))
                                if _k or _c:
                                    new_frame = _soften_outside_zones(
                                        new_frame, _k, _c, _m, _steer_now)
                            write_pipe_frame(proc, new_frame.tobytes())
                        else:
                            if _ts_zones and _ts_z_enc_buf:
                                _ts_flush_zone_enc_buf()
                            write_pipe_frame(proc, frame.tobytes())

                    elif reverse and segment_lookup:
                        # Timed-segment decrypt (legacy shrunk-inside layout and
                        # new full-inside |mif| layout alike: blocks were built
                        # per the effective layout via _get_effective_roi_blocks).
                        matched_seg = None
                        for s_info in segment_lookup:
                            # When temporal split is encrypting, a segment [start, end]
                            # expands in time by temporal_split, so match directly by
                            # temporal marker when _ts_zones is active.
                            if _ts_zones or (s_info["start"] <= current_sec <= s_info["end"]):
                                matched_seg = s_info
                                if not _ts_zones:
                                    break
                        if matched_seg and matched_seg["blocks"]:
                            if _ts_zones:
                                if not has_temporal_marker(frame, temporal_split):
                                    if _ts_z_dec_runs:
                                        _ts_flush_zone_dec_cycle()
                                        _ts_z_dec_last_part = None
                                    write_pipe_frame(proc, frame.tobytes())
                                    frame_count += 1
                                    if frame_count % 3 == 0:
                                        is_cancelled_cb = options.get('is_cancelled')
                                        if is_cancelled_cb and is_cancelled_cb():
                                            raise RuntimeError("Processing cancelled by user")
                                    if total_frames > 0 and frame_count % 5 == 0:
                                        progress_dict[task_id] = int((frame_count / max(output_total_frames, 1)) * 100)
                                    continue
                                s_roi_z = matched_seg.get("roi")
                                if s_roi_z:
                                    px1, py1, px2, py2 = _resolve_zone_pixels(s_roi_z, out_w, out_h)
                                else:
                                    px1, py1, px2, py2 = 0, 0, out_w, out_h
                                part_idx = detect_temporal_marker(frame, temporal_split)
                                new_frame = frame.copy()
                                new_frame[py1:py2, px1:px2] = _ts_zone_local_scramble(
                                    frame[py1:py2, px1:px2], matched_seg["blocks"], matched_seg["mapping"],
                                    px1, py1, reverse_mode=True)
                                new_frame = inpaint_temporal_marker(new_frame, temporal_split)
                                if (_ts_z_dec_last_part is not None
                                        and part_idx < _ts_z_dec_last_part
                                        and _ts_z_dec_runs):
                                    _ts_flush_zone_dec_cycle()
                                _ts_z_dec_runs.setdefault(part_idx, []).append((new_frame, [(px1, py1, px2, py2)]))
                                _ts_z_dec_last_part = part_idx
                                frame_count += 1
                                if frame_count % 3 == 0:
                                    is_cancelled_cb = options.get('is_cancelled')
                                    if is_cancelled_cb and is_cancelled_cb():
                                        raise RuntimeError("Processing cancelled by user")
                                if total_frames > 0 and frame_count % 5 == 0:
                                    progress_dict[task_id] = int((frame_count / max(output_total_frames, 1)) * 100)
                                continue
                            s_blocks = matched_seg["blocks"]
                            s_mapping = matched_seg["mapping"]
                            n_s_blocks = len(s_blocks)
                            # Full-layout inside markers sit ON the scrambled
                            # payload: erase them BEFORE descrambling, or their
                            # pixels permute into the restored zone.
                            src_img = frame
                            if options.get('optical_markers') and options.get('marker_inside_full') \
                                    and options.get('marker_placement', 'outside') == 'inside':
                                s_roi2 = matched_seg.get("roi")
                                if s_roi2:
                                    try:
                                        qx1, qy1, qx2, qy2 = _resolve_zone_pixels(s_roi2, out_w, out_h)
                                        if qx2 > qx1 and qy2 > qy1:
                                            src_img = inpaint_optical_markers(frame, qx1, qy1, qx2, qy2, placement='inside')
                                    except Exception:
                                        src_img = frame
                            new_frame = frame.copy()
                            _opt_inv_mask = seeded_invert_mask(n_s_blocks, seed) if color_invert == 'blocks' else None
                            for i in range(n_s_blocks):
                                t_idx = s_mapping[i]
                                sx1, sy1, sx2, sy2 = s_blocks[t_idx]
                                dx1, dy1, dx2, dy2 = s_blocks[i]
                                tile = src_img[sy1:sy2, sx1:sx2]
                                if color_invert == 'full' or (_opt_inv_mask is not None and _opt_inv_mask[i]):
                                    tile = cv2.bitwise_not(tile)
                                dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                                new_frame[dy1:dy2, dx1:dx2] = strip_tile_guard_band(tile, dw_blk, dh_blk, guard_band)
                            write_pipe_frame(proc, new_frame.tobytes())
                        else:
                            write_pipe_frame(proc, frame.tobytes())

                    elif matched_seg and matched_seg["blocks"]:
                        # ROI Scramble
                        s_blocks = matched_seg["blocks"]
                        s_mapping = matched_seg["mapping"]
                        n_s_blocks = len(s_blocks)
                        new_frame = frame.copy()
                        _roi_inv_mask = seeded_invert_mask(n_s_blocks, seed) if color_invert == 'blocks' else None
                        for i in range(n_s_blocks):
                            t_idx = s_mapping[i]
                            sx1, sy1, sx2, sy2 = s_blocks[t_idx]
                            dx1, dy1, dx2, dy2 = s_blocks[i]
                            tile = frame[sy1:sy2, sx1:sx2]
                            if color_invert == 'full' or (_roi_inv_mask is not None and _roi_inv_mask[i if reverse else t_idx]):
                                tile = cv2.bitwise_not(tile)
                            dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                            if reverse:
                                new_frame[dy1:dy2, dx1:dx2] = strip_tile_guard_band(tile, dw_blk, dh_blk, guard_band)
                            else:
                                new_frame[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                    tile, dw_blk, dh_blk, guard_band, shrink_to_fit=True)

                        # Optical markers (int(round()): stamp/inpaint zone must
                        # equal the descramble grid zone — see image_processor).
                        if not reverse and options.get('optical_markers'):
                            s_roi = matched_seg["roi"]
                            rx1, ry1, rx2, ry2 = s_roi
                            if rx1 <= 1.0 and ry1 <= 1.0 and rx2 <= 1.0 and ry2 <= 1.0:
                                rx1, ry1, rx2, ry2 = int(round(rx1 * out_w)), int(round(ry1 * out_h)), int(round(rx2 * out_w)), int(round(ry2 * out_h))
                            placement = options.get('marker_placement', 'outside')
                            new_frame, opt_payload = stamp_optical_markers(new_frame, rx1, ry1, rx2, ry2, placement=placement)
                            if 'optical_payload' not in options:
                                options['optical_payload'] = opt_payload
                        elif reverse and options.get('optical_markers'):
                            if options.get('optical_payload'):
                                new_frame = restore_optical_markers(new_frame, options['optical_payload'])
                            else:
                                s_roi = matched_seg.get("roi") or global_roi
                                if s_roi:
                                    rx1, ry1, rx2, ry2 = s_roi
                                    if rx1 <= 1.0 and ry1 <= 1.0 and rx2 <= 1.0 and ry2 <= 1.0:
                                        rx1, ry1, rx2, ry2 = int(round(rx1 * out_w)), int(round(ry1 * out_h)), int(round(rx2 * out_w)), int(round(ry2 * out_h))
                                    placement = options.get('marker_placement', 'outside')
                                    new_frame = inpaint_optical_markers(new_frame, rx1, ry1, rx2, ry2, placement=placement)

                        write_pipe_frame(proc, new_frame.tobytes())
                    else:
                        if _ts_normal:
                            if reverse:
                                part_idx = detect_temporal_marker(frame, temporal_split)
                                unscr = _ts_unscramble_single(frame)
                                # A transition back to an earlier part index starts a new cycle.
                                if (_ts_dec_last_part is not None
                                        and part_idx < _ts_dec_last_part
                                        and _ts_dec_runs):
                                    _ts_flush_dec_cycle()
                                _ts_dec_runs.setdefault(part_idx, []).append(unscr)
                                _ts_dec_last_part = part_idx
                            else:
                                _ts_enc_buf.append(frame.copy())
                                if len(_ts_enc_buf) >= _ts_chunk_frames:
                                    _ts_flush_enc_buf()
                        elif reverse:
                            new_frame = frame[0:out_h, 0:out_w].copy() if _expand_gb else frame.copy()
                            _full_inv_mask = seeded_invert_mask(n_blocks, seed) if color_invert == 'blocks' else None
                            for i in range(n_blocks):
                                t_idx = dest_to_src[i]
                                sx1, sy1, sx2, sy2 = enc_blocks[t_idx]
                                dx1, dy1, dx2, dy2 = all_blocks[i]
                                tile = frame[sy1:sy2, sx1:sx2]
                                if color_invert == 'full' or (_full_inv_mask is not None and _full_inv_mask[i]):
                                    tile = cv2.bitwise_not(tile)
                                new_frame[dy1:dy2, dx1:dx2] = strip_tile_guard_band(
                                    tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
                            write_pipe_frame(proc, new_frame.tobytes())
                        else:
                            new_frame = np.zeros((enc_h, enc_w, 3), dtype=np.uint8) if _expand_gb else frame.copy()
                            _full_inv_mask = seeded_invert_mask(n_blocks, seed) if color_invert == 'blocks' else None
                            for i in range(n_blocks):
                                t_idx = dest_to_src[i]
                                sx1, sy1, sx2, sy2 = all_blocks[t_idx]
                                dx1, dy1, dx2, dy2 = enc_blocks[i]
                                tile = frame[sy1:sy2, sx1:sx2]
                                if color_invert == 'full' or (_full_inv_mask is not None and _full_inv_mask[t_idx]):
                                    tile = cv2.bitwise_not(tile)
                                new_frame[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                    tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
                            write_pipe_frame(proc, new_frame.tobytes())

            else:
                write_pipe_frame(proc, frame.tobytes())
                if reverse and proc_center:
                    center_blank = np.zeros((center_h, center_w, 3), dtype=np.uint8)
                    write_pipe_frame(proc_center, center_blank.tobytes())

            frame_count += 1
            if frame_count % 3 == 0:
                is_cancelled_cb = options.get('is_cancelled')
                if is_cancelled_cb and is_cancelled_cb():
                    LiveDebugger.log("CANCEL", f"Video processing cancelled by user at frame {frame_count}/{max(output_total_frames, 1)}", level="WARNING", module="VIDEO")
                    raise RuntimeError("Processing cancelled by user")

            if total_frames > 0 and frame_count % 5 == 0:
                progress_dict[task_id] = int((frame_count / max(output_total_frames, 1)) * 100)

        # Flush any trailing partial temporal split chunk/cycle
        if _ts_normal:
            if reverse:
                _ts_flush_dec_cycle()
            else:
                _ts_flush_enc_buf()
        elif _ts_zones:
            if reverse:
                _ts_flush_zone_dec_cycle()
            else:
                _ts_flush_zone_enc_buf()
        elif _ts_center:
            if reverse:
                _ts_flush_center_dec_cycle()
            else:
                _ts_flush_center_enc_buf()

    finally:
        _close_ffmpeg_proc(proc, name="FFmpeg Main")
        if proc_center:
            _close_ffmpeg_proc(proc_center, name="FFmpeg Center")

        cap.release()
        if cap_center:
            cap_center.release()
        if os.path.exists(temp_aud):
            try:
                os.remove(temp_aud)
            except Exception:
                pass
        if os.path.exists(temp_center_aud_out):
            try:
                os.remove(temp_center_aud_out)
            except Exception:
                pass

        # Only delete output if cancelled by user
        is_cancelled_cb = options.get('is_cancelled')
        if is_cancelled_cb and is_cancelled_cb():
            if os.path.exists(output_path):
                try:
                    os.remove(output_path)
                except Exception:
                    pass
            if proc_center and 'output_path_center' in locals() and os.path.exists(output_path_center):
                try:
                    os.remove(output_path_center)
                except Exception:
                    pass

    if frame_count == 0:
        # A decoded-but-empty stream used to leave a zero-byte file behind while
        # the job still reported success. Never hand that to the user.
        bad_outputs = [output_path]
        if reverse and options.get('center'):
            _base, _ext = os.path.splitext(output_path)
            bad_outputs.append(f"{_base}_center{_ext}")
        for bad_path in bad_outputs:
            if os.path.exists(bad_path):
                try:
                    os.remove(bad_path)
                except Exception:
                    pass
        raise RuntimeError(
            f"No frames could be decoded from '{os.path.basename(input_path)}'; "
            "the output would be empty (OpenCV and PyAV both failed)."
        )
    if 0 < frame_count < output_total_frames:
        LiveDebugger.log("VIDEO_SHORT_READ", f"Only {frame_count}/{output_total_frames} frames were decoded from '{os.path.basename(input_path)}'; output may be shorter than the source.", level="WARNING", module="VIDEO")

    progress_dict[task_id] = 100

