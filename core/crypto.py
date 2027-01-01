import zlib
import base64
import json
import os
import cv2
import numpy as np
import qrcode

def clean_key(raw_key):
    if not raw_key: return ""
    return raw_key.replace("KEY:", "").strip()

def hash_str(s):
    h = 5381
    for c in s: h = (h * 33 + ord(c)) & 0xFFFFFFFF
    return h

def seeded_shuffle(arr, seed):
    rng_state = seed & 0xFFFFFFFF
    for i in range(len(arr) - 1, 0, -1):
        rng_state = (rng_state * 1103515245 + 12345) & 0xFFFFFFFF
        r = rng_state % (i + 1)
        arr[i], arr[r] = arr[r], arr[i]
    return arr


def normalize_color_invert(value):
    """Normalize color inversion mode: 'off', 'full', or 'blocks'."""
    if value is None or value is False:
        return 'off'
    s = str(value).strip().lower()
    if s in ('full', 'all', '1', 'true'):
        return 'full'
    if s in ('blocks', 'blk', '50', 'random'):
        return 'blocks'
    return 'off'


def seeded_invert_mask(n, seed):
    """Deterministic 50/50 per-block boolean mask derived from `seed` (matches JS)."""
    rng_state = (int(seed) ^ 0x9E3779B9) & 0xFFFFFFFF
    mask = []
    for _ in range(int(n)):
        rng_state = (rng_state * 1103515245 + 12345) & 0xFFFFFFFF
        mask.append(((rng_state >> 16) & 1) == 1)
    return mask


def pad_tile_guard_band(tile, dst_w, dst_h, pad, shrink_to_fit=False):
    """Resize/pad a tile with `pad` replicated border pixels on all 4 sides.

    - shrink_to_fit=False (full-frame / center): `tile` is resized to the inner
      core `(dst_w - 2*pad, dst_h - 2*pad)` if needed, then padded by `pad` via
      BORDER_REPLICATE to `(dst_w, dst_h)`.
    - shrink_to_fit=True (fixed-size ROI / zone): shrinks `tile` into
      `(dst_w - 2*pad, dst_h - 2*pad)` so the padded cell still fits `(dst_w, dst_h)`.
    """
    if pad <= 0 or dst_w <= 2 * pad or dst_h <= 2 * pad:
        if tile.shape[1] != dst_w or tile.shape[0] != dst_h:
            return cv2.resize(tile, (dst_w, dst_h))
        return tile
    core_w = dst_w - 2 * pad
    core_h = dst_h - 2 * pad
    if tile.shape[1] != core_w or tile.shape[0] != core_h:
        interp = cv2.INTER_AREA if shrink_to_fit and (core_w < tile.shape[1] or core_h < tile.shape[0]) else cv2.INTER_LINEAR
        tile = cv2.resize(tile, (core_w, core_h), interpolation=interp)
    return cv2.copyMakeBorder(tile, pad, pad, pad, pad, cv2.BORDER_REPLICATE)


def strip_tile_guard_band(tile, dst_w, dst_h, pad):
    """Crop `pad` guard-band pixels from all 4 sides of `tile`, then fit `(dst_w, dst_h)`."""
    if pad > 0 and tile.shape[1] > 2 * pad and tile.shape[0] > 2 * pad:
        tile = tile[pad:-pad, pad:-pad]
    if tile.shape[1] != dst_w or tile.shape[0] != dst_h:
        return cv2.resize(tile, (dst_w, dst_h))
    return tile

# ── Key Compression & QR Code Utilities ─────────────────────────────────────

def compress_key(key_str, extra_payload=None):
    """
    Key compression has been completely removed as requested.
    Always returns the clean, standard canonical key string.
    """
    return str(key_str)

def decompress_key(key_input):
    """
    If key_input is compressed with 'K85:', decompresses it and returns
    (canonical_key_str, extra_payload_dict).
    Otherwise returns (clean_key(key_input), None).
    """
    cleaned = clean_key(key_input)
    if cleaned.startswith("K85:"):
        b85_part = cleaned[4:].strip()
        try:
            compressed = base64.b85decode(b85_part.encode('ascii'))
            raw_bytes = zlib.decompress(compressed)
            payload = json.loads(raw_bytes.decode('utf-8'))
            return payload.get("k", ""), payload.get("d", None)
        except Exception:
            return cleaned, None
    return cleaned, None

def generate_qr_code(data_str, output_path):
    """Generates a high-quality QR code PNG file for the given key string."""
    try:
        qr = qrcode.QRCode(
            version=None,
            error_correction=qrcode.constants.ERROR_CORRECT_M,
            box_size=8,
            border=3,
        )
        qr.add_data(data_str)
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white")
        img.save(output_path)
        return output_path
    except Exception as e:
        print(f"Warning: Failed to generate QR code: {e}")
        return None

# ── Optical Marker Stamping, Restoration & Detection ────────────────────────

def create_marker_pattern(size=24):
    """
    Creates a concentric square fiducial marker pattern:
    Black outer border, white middle ring, black center dot.
    """
    pattern = np.zeros((size, size, 3), dtype=np.uint8)
    w1 = max(2, size // 6)
    pattern[w1 : size - w1, w1 : size - w1] = 255
    w2 = max(w1 + 2, size // 3)
    pattern[w2 : size - w2, w2 : size - w2] = 0
    return pattern

def _calculate_marker_boxes(w, h, rx1, ry1, rx2, ry2, placement='outside', size=18):
    """
    Calculate the 4 bounding boxes [x1, y1, x2, y2] for corner markers.
    Strict geometry:
      - 'outside': marker inner edges align exactly to zone borders (rx1, ry1, rx2, ry2).
      - 'inside': marker outer edges align exactly to zone borders (rx1, ry1, rx2, ry2).
    Integer boundary expansion (floor for min, ceil for max) ensures no 0.5px cutoffs.
    """
    import math
    rx1, rx2 = min(rx1, rx2), max(rx1, rx2)
    ry1, ry2 = min(ry1, ry2), max(ry1, ry2)
    rx1_i = int(math.floor(rx1))
    ry1_i = int(math.floor(ry1))
    rx2_i = int(math.ceil(rx2))
    ry2_i = int(math.ceil(ry2))

    if placement == 'outside':
        # Shift (never clip): when the zone touches a frame edge there is no
        # background outside it, so the size×size box slides along the edge
        # INTO the frame. Clipping (the old max(0,…)/min(w,…) on one side
        # only) collapsed edge markers to zero height — stamp skipped them
        # and the file lost all markers (undecodable by key). Fully in-frame
        # boxes are bit-identical to the old geometry.
        def _shift(x1, y1):
            if w > size:
                x1 = min(max(x1, 0), w - size)
            else:
                x1 = 0
            if h > size:
                y1 = min(max(y1, 0), h - size)
            else:
                y1 = 0
            return (x1, y1, min(w, x1 + size), min(h, y1 + size))
        tl = _shift(rx1_i - size, ry1_i - size)
        tr = _shift(rx2_i, ry1_i - size)
        bl = _shift(rx1_i - size, ry2_i)
        br = _shift(rx2_i, ry2_i)
    else: # inside
        tl = (rx1_i, ry1_i, min(rx2_i, rx1_i + size), min(ry2_i, ry1_i + size))
        tr = (max(rx1_i, rx2_i - size), ry1_i, rx2_i, min(ry2_i, ry1_i + size))
        bl = (rx1_i, max(ry1_i, ry2_i - size), min(rx2_i, rx1_i + size), ry2_i)
        br = (max(rx1_i, rx2_i - size), max(ry1_i, ry2_i - size), rx2_i, ry2_i)

    return [tl, tr, bl, br]


def effective_marker_placement(center=False, center_path=None,
                               patch_segments=None, patch_roi=None,
                               optical_markers=False, placement='outside'):
    """Marker placement policy — SINGLE source of truth.

    'inside' is honored everywhere, including Zone+Center jobs: the nested
    center overlay is pasted into the CENTER of the zone, so the zone-corner
    markers survive on the scrambled ring; decrypt erases them with
    inpaint-first (|mif| full-layout rule) before the nested descramble.
    'outside' markers live on untouched background.

    Kept (and still called) so the key and the encoder always agree: a key
    saying opt_ins over outside markers (or vice versa) makes decrypt
    search the wrong placement and the media unrestorable. Used by
    job_manager (pre-key), video_processor and image_processor (encode).
    """
    return placement or 'outside'

_CACHED_PATTERNS = {}

def get_cached_marker_pattern_gray(size=18):
    if size not in _CACHED_PATTERNS:
        pat = create_marker_pattern(size)
        _CACHED_PATTERNS[size] = cv2.cvtColor(pat, cv2.COLOR_BGR2GRAY)
    return _CACHED_PATTERNS[size]

def _marker_match_scores(img, boxes, marker_size=18):
    """
    Template-match peak (TM_CCOEFF_NORMED, 0..1) of the fiducial pattern
    inside each marker box. Degenerate boxes score 0.0. Used by both the
    boolean presence check and best-size ROI selection below.
    """
    if img is None or not boxes:
        return []
    h, w = img.shape[:2]
    pat_gray = get_cached_marker_pattern_gray(marker_size)
    pw, ph = pat_gray.shape[1], pat_gray.shape[0]
    scores = []
    for (x1, y1, x2, y2) in boxes:
        if x2 <= x1 or y2 <= y1:
            scores.append(0.0)
            continue
        sx1 = max(0, x1 - 3)
        sy1 = max(0, y1 - 3)
        sx2 = min(w, x2 + 3)
        sy2 = min(h, y2 + 3)
        if (sx2 - sx1) < pw or (sy2 - sy1) < ph:
            scores.append(0.0)
            continue
        search_patch = img[sy1:sy2, sx1:sx2]
        if len(search_patch.shape) == 3:
            patch_gray = cv2.cvtColor(search_patch, cv2.COLOR_BGR2GRAY)
        else:
            patch_gray = search_patch
        res = cv2.matchTemplate(patch_gray, pat_gray, cv2.TM_CCOEFF_NORMED)
        _min_val, max_val, _min_loc, _max_loc = cv2.minMaxLoc(res)
        scores.append(float(max_val))
    return scores

def check_marker_presence(img, coords, marker_size=18, threshold=0.65, search_padding=3):
    """
    Fast sub-millisecond check whether optical markers are present on img at coords.
    Searches a small neighborhood (+/- search_padding) around each expected marker location
    to withstand video compression / macroblock shifts.
    Returns True if at least 3 of 4 markers correlate strongly with the fiducial pattern.
    """
    if img is None or not coords or len(coords) < 4:
        return False
    h, w = img.shape[:2]
    pat_gray = get_cached_marker_pattern_gray(marker_size)
    pw, ph = pat_gray.shape[1], pat_gray.shape[0]
    matches = 0
    for (x1, y1, x2, y2) in coords:
        if x2 <= x1 or y2 <= y1:
            continue
        sx1 = max(0, x1 - search_padding)
        sy1 = max(0, y1 - search_padding)
        sx2 = min(w, x2 + search_padding)
        sy2 = min(h, y2 + search_padding)
        if (sx2 - sx1) < pw or (sy2 - sy1) < ph:
            continue
        search_patch = img[sy1:sy2, sx1:sx2]
        if len(search_patch.shape) == 3:
            patch_gray = cv2.cvtColor(search_patch, cv2.COLOR_BGR2GRAY)
        else:
            patch_gray = search_patch
        res = cv2.matchTemplate(patch_gray, pat_gray, cv2.TM_CCOEFF_NORMED)
        _min_val, max_val, _min_loc, _max_loc = cv2.minMaxLoc(res)
        if max_val >= threshold:
            matches += 1
            if matches >= 3:
                return True
    return matches >= 3

def forensic_marker_window(get_frame, fps, center_idx, marker_coords, roi,
                           placement='outside', marker_size=18,
                           window_sec=1.0, step_frames=None):
    """
    Frame-by-frame ±window probe around a zone-loss moment: pinpoints the
    exact transition instead of just going dark (mirrors the web studio's
    MarkerDetector.forensicWindowScan).

    get_frame(i) -> BGR frame (output dims, like the decode loop checks) or
    None when index i is unreadable. fps maps indices to seconds.
    Returns dict {lost_idx, recovered_idx, moved_roi, samples, glitch}:
      lost_idx      first idx with absent markers after a present one
                    (None when nothing in the window is present)
      recovered_idx first present idx after lost_idx (None if never recovers)
      moved_roi     full redetect at the loss frame differing from roi
                    (>0.02), else None  → markers MOVED, not vanished
      samples       [(idx, present), ...] in time order
      glitch        True when every sampled frame HAS markers (the loss was
                    a transient miss — caller may keep the zone)
    """
    try:
        fps = float(fps or 0) or 25.0
    except Exception:
        fps = 25.0
    try:
        span = max(1, int(round(float(window_sec) * fps)))
    except Exception:
        span = int(fps)
    if step_frames is None:
        step_frames = max(1, span // 10)
    try:
        step_frames = max(1, int(step_frames))
    except Exception:
        step_frames = 1

    idxs = list(range(int(center_idx) - span, int(center_idx) + span + 1, step_frames))
    samples = []
    frames = {}
    for i in idxs:
        if i < 0:
            continue
        try:
            fr = get_frame(i)
        except Exception:
            fr = None
        if fr is None:
            continue
        frames[i] = fr
        try:
            present = bool(check_marker_presence(fr, marker_coords,
                                                 marker_size=marker_size))
        except Exception:
            present = False
        samples.append((i, present))

    lost_idx, recovered_idx = None, None
    seen_present = False
    for (i, present) in samples:
        if present:
            seen_present = True
            if lost_idx is not None and recovered_idx is None:
                recovered_idx = i
        elif seen_present and lost_idx is None:
            lost_idx = i
    glitch = bool(seen_present and lost_idx is None)

    moved_roi = None
    if lost_idx is not None and lost_idx in frames:
        try:
            for cand in detect_all_optical_markers(frames[lost_idx],
                                                   placement=placement):
                if (abs(cand[0] - roi[0]) >= 0.02 or abs(cand[1] - roi[1]) >= 0.02 or
                        abs(cand[2] - roi[2]) >= 0.02 or abs(cand[3] - roi[3]) >= 0.02):
                    moved_roi = [float(v) for v in cand]
                    break
        except Exception:
            moved_roi = None

    def _sec(i):
        return round(i / fps, 2) if i is not None else None

    return {
        "lost_idx": lost_idx,
        "recovered_idx": recovered_idx,
        "moved_roi": moved_roi,
        "samples": samples,
        "glitch": glitch,
        "lost_sec": _sec(lost_idx),
        "recovered_sec": _sec(recovered_idx),
        "fps": fps,
    }


def stamp_optical_markers(img, rx1, ry1, rx2, ry2, placement='outside', marker_size=18):
    """
    Stamps 4 B&W optical corner markers on img.
    Returns: (modified_img, preserved_payload)
    The preserved payload contains the original pixel patches for 100% lossless restoration on decryption.
    """
    h, w = img.shape[:2]
    coords = _calculate_marker_boxes(w, h, rx1, ry1, rx2, ry2, placement, marker_size)
    pattern = create_marker_pattern(marker_size)

    patches_b64 = []
    out_img = img.copy()

    for (x1, y1, x2, y2) in coords:
        bw, bh = x2 - x1, y2 - y1
        if bw <= 0 or bh <= 0:
            patches_b64.append("")
            continue
        orig_patch = out_img[y1:y2, x1:x2].copy()
        ret, buf = cv2.imencode('.png', orig_patch)
        if ret:
            patches_b64.append(base64.b64encode(buf).decode('ascii'))
        else:
            patches_b64.append("")

        pat_resized = cv2.resize(pattern, (bw, bh), interpolation=cv2.INTER_NEAREST)
        out_img[y1:y2, x1:x2] = pat_resized

    payload = {
        "coords": coords,
        "placement": placement,
        "size": marker_size,
        "patches": patches_b64
    }
    return out_img, payload

def inpaint_optical_markers(img, rx1, ry1, rx2, ry2, placement='outside', marker_size=18):
    """
    Erases 4 corner optical markers using cv2.inpaint, seamlessly restoring the area
    without leaving the high-contrast B&W fiducial squares on decrypted media.
    """
    if img is None:
        return img
    h, w = img.shape[:2]
    if rx1 <= 1.0 and ry1 <= 1.0 and rx2 <= 1.0 and ry2 <= 1.0:
        # int(round()): must match the descramble grid (get_roi_blocks) and
        # stamp pixel-for-pixel — plain int() truncates (21.6 -> 21 while the
        # grid uses 22) and every zone decrypt streaks by that pixel.
        rx1, ry1, rx2, ry2 = int(round(rx1 * w)), int(round(ry1 * h)), int(round(rx2 * w)), int(round(ry2 * h))

    coords = _calculate_marker_boxes(w, h, rx1, ry1, rx2, ry2, placement, marker_size)
    mask = np.zeros((h, w), dtype=np.uint8)
    for (x1, y1, x2, y2) in coords:
        mx1, my1 = max(0, x1 - 1), max(0, y1 - 1)
        mx2, my2 = min(w, x2 + 1), min(h, y2 + 1)
        if mx2 > mx1 and my2 > my1:
            mask[my1:my2, mx1:mx2] = 255

    try:
        inpainted = cv2.inpaint(img, mask, inpaintRadius=3, flags=cv2.INPAINT_TELEA)
        return inpainted
    except Exception as e:
        print(f"Warning: inpaint_optical_markers failed: {e}")
        return img

def restore_optical_markers(img, optical_payload=None, rx1=None, ry1=None, rx2=None, ry2=None, placement='outside', marker_size=18):
    """
    Restores original pixels under optical markers from optical_payload (lossless),
    or falls back to inpaint_optical_markers to cleanly remove markers on decryption.
    """
    if img is None:
        return img

    if optical_payload and isinstance(optical_payload, dict):
        coords = optical_payload.get("coords", [])
        patches = optical_payload.get("patches", [])
        has_valid_patches = any(p for p in patches)
        if has_valid_patches:
            out_img = img.copy()
            restored_any = False
            for (x1, y1, x2, y2), p_b64 in zip(coords, patches):
                if not p_b64:
                    continue
                try:
                    buf = base64.b64decode(p_b64.encode('ascii'))
                    patch = cv2.imdecode(np.frombuffer(buf, dtype=np.uint8), cv2.IMREAD_COLOR)
                    if patch is not None:
                        bh, bw = patch.shape[:2]
                        out_img[y1 : y1 + bh, x1 : x1 + bw] = patch
                        restored_any = True
                except Exception as e:
                    print(f"Warning: Failed to restore optical marker patch: {e}")
            if restored_any:
                return out_img

    # Fallback to OpenCV inpainting if coordinates or payload coords exist
    if rx1 is not None and ry1 is not None and rx2 is not None and ry2 is not None:
        return inpaint_optical_markers(img, rx1, ry1, rx2, ry2, placement=placement, marker_size=marker_size)

    if optical_payload and isinstance(optical_payload, dict):
        coords = optical_payload.get("coords", [])
        if len(coords) == 4:
            h, w = img.shape[:2]
            mask = np.zeros((h, w), dtype=np.uint8)
            for (x1, y1, x2, y2) in coords:
                mx1, my1 = max(0, x1 - 1), max(0, y1 - 1)
                mx2, my2 = min(w, x2 + 1), min(h, y2 + 1)
                if mx2 > mx1 and my2 > my1:
                    mask[my1:my2, mx1:mx2] = 255
            try:
                return cv2.inpaint(img, mask, inpaintRadius=3, flags=cv2.INPAINT_TELEA)
            except Exception:
                pass

    return img

def _group_markers_into_rois(clustered_pts, m_size, w, h, placement='outside', img_for_verification=None):
    """
    Groups corner fiducial markers into distinct rectangular ROIs.
    Enforces strict rectangularity, orthogonality, and pattern verification.
    Prevents crooked zones and eliminates false positives.
    """
    if len(clustered_pts) < 4:
        return []

    pts = sorted(clustered_pts, key=lambda p: (p[1], p[0]))
    tol = max(4, min(10, m_size // 3))
    detected_rois = []
    used_pts = set()
    n = len(pts)

    for i in range(n):
        if i in used_pts:
            continue
        tl = pts[i]
        for j in range(i + 1, n):
            if j in used_pts:
                continue
            tr = pts[j]
            # TR must be to the right of TL by at least 2*m_size
            if tr[0] <= tl[0] + (2 * m_size):
                continue
            # TR and TL must have nearly identical Y (horizontal line)
            if abs(tr[1] - tl[1]) > tol:
                continue

            for k in range(i + 1, n):
                if k in used_pts or k == j:
                    continue
                bl = pts[k]
                # BL must be below TL by at least 2*m_size
                if bl[1] <= tl[1] + (2 * m_size):
                    continue
                # BL and TL must have nearly identical X (vertical line)
                if abs(bl[0] - tl[0]) > tol:
                    continue

                for l in range(i + 1, n):
                    if l in used_pts or l == j or l == k:
                        continue
                    br = pts[l]
                    # BR must align with TR vertically and BL horizontally
                    if abs(br[0] - tr[0]) <= tol and abs(br[1] - bl[1]) <= tol:
                        if placement == 'inside':
                            # Inside: outermost marker pixels define zone boundary
                            rx1 = max(0, min(tl[0], bl[0]))
                            ry1 = max(0, min(tl[1], tr[1]))
                            rx2 = min(w, max(tr[0] + m_size, br[0] + m_size))
                            ry2 = min(h, max(bl[1] + m_size, br[1] + m_size))
                        else:  # 'outside'
                            # Outside: innermost marker pixels define zone boundary
                            rx1 = max(0, max(tl[0] + m_size, bl[0] + m_size))
                            ry1 = max(0, max(tl[1] + m_size, tr[1] + m_size))
                            rx2 = min(w, min(tr[0], br[0]))
                            ry2 = min(h, min(bl[1], br[1]))

                        if (rx2 - rx1) >= (2 * m_size) and (ry2 - ry1) >= (2 * m_size):
                            # Verify fiducial markers at candidate corners if image provided
                            if img_for_verification is not None:
                                test_boxes = _calculate_marker_boxes(w, h, rx1, ry1, rx2, ry2, placement, m_size)
                                if not check_marker_presence(img_for_verification, test_boxes, marker_size=m_size, threshold=0.65):
                                    continue

                            norm_roi = (
                                round(rx1 / w, 4),
                                round(ry1 / h, 4),
                                round(rx2 / w, 4),
                                round(ry2 / h, 4)
                            )
                            if not any(
                                abs(norm_roi[0] - ex[0]) < 0.03 and
                                abs(norm_roi[1] - ex[1]) < 0.03 and
                                abs(norm_roi[2] - ex[2]) < 0.03 and
                                abs(norm_roi[3] - ex[3]) < 0.03
                                for ex in detected_rois
                            ):
                                detected_rois.append(norm_roi)
                                used_pts.update([i, j, k, l])
                        break
                if i in used_pts:
                    break
            if i in used_pts:
                break

    return detected_rois

def _refine_marker_box(img, approx_box, radius=8):
    """Joint (size, position) argmax of the 18px fiducial resized to fit,
    mirroring stamp_optical_markers (which resizes the pattern into clipped /
    edge boxes). Handles square, resampled AND edge-clipped markers uniformly:
    the zone is rebuilt from box EDGES, never centers ± assumed size.
    Returns (x1, y1, x2, y2, score) or None below threshold."""
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    base = get_cached_marker_pattern_gray(18)
    ax1, ay1, ax2, ay2 = approx_box
    best = None
    for sw in range(12, 33, 2):
        for sh in range(12, 33, 2):
            pat = base if (sw == 18 and sh == 18) else cv2.resize(base, (sw, sh), interpolation=cv2.INTER_NEAREST)
            sx1, sy1 = max(0, ax1 - radius), max(0, ay1 - radius)
            sx2, sy2 = min(w, ax2 + radius), min(h, ay2 + radius)
            if sx2 - sx1 < sw or sy2 - sy1 < sh:
                continue
            res = cv2.matchTemplate(gray[sy1:sy2, sx1:sx2], pat, cv2.TM_CCOEFF_NORMED)
            _mn, mx, _mnl, mxl = cv2.minMaxLoc(res)
            cand = (float(mx), sx1 + mxl[0], sy1 + mxl[1], sw, sh)
            if best is None or cand[0] > best[0] + 1e-9 or (abs(cand[0] - best[0]) <= 1e-9 and sw * sh > best[3] * best[4]):
                best = cand
    if best is None or best[0] < 0.45:
        return None
    _v, bx, by, sw, sh = best
    return (bx, by, bx + sw, by + sh, _v)

def refine_roi_from_centers(img, roi, placement='outside', m_size=18):
    """
    Pixel-exact ROI refinement for decrypt-time zones. Zone descramble grids
    shift with every ROI pixel (1px error already streaks at 100 cols), while
    template top-lefts quantize to ~±2px — especially when the stamped size
    differs from the searched size (rescaled media), and edge-clipped markers
    are not square at all. Jointly argmaxes each marker's (size, position)
    the same way stamp_optical_markers sizes its pattern, then rebuilds the
    zone from box EDGES (never centers ± assumed size). Keeps the original
    ROI unless at least 3 corners refine.
    Returns a normalized (rx1, ry1, rx2, ry2) tuple.
    """
    if img is None or not roi or len(roi) < 4:
        return roi
    h, w = img.shape[:2]
    rx1, ry1, rx2, ry2 = roi
    if max(rx1, ry1, rx2, ry2) <= 1.0 and min(rx1, ry1, rx2, ry2) >= 0:
        px1, py1, px2, py2 = int(round(rx1 * w)), int(round(ry1 * h)), int(round(rx2 * w)), int(round(ry2 * h))
    else:
        px1, py1, px2, py2 = int(rx1), int(ry1), int(rx2), int(ry2)
    boxes = _calculate_marker_boxes(w, h, px1, py1, px2, py2, placement, m_size)
    refined = []
    for box in boxes:
        bw, bh = box[2] - box[0], box[3] - box[1]
        if bw <= 4 or bh <= 4:
            refined.append(None)
            continue
        refined.append(_refine_marker_box(img, box))
    TL, TR, BL, BR = refined
    if sum(1 for b in refined if b) < 3:
        return roi
    if placement == 'inside':
        ex1 = [b[0] for b in (TL, BL) if b]
        ey1 = [b[1] for b in (TL, TR) if b]
        ex2 = [b[2] for b in (TR, BR) if b]
        ey2 = [b[3] for b in (BL, BR) if b]
    else:
        ex1 = [b[2] for b in (TL, BL) if b]
        ey1 = [b[3] for b in (TL, TR) if b]
        ex2 = [b[0] for b in (TR, BR) if b]
        ey2 = [b[1] for b in (BL, BR) if b]
    nx1 = int(round(sum(ex1) / len(ex1))) if ex1 else px1
    ny1 = int(round(sum(ey1) / len(ey1))) if ey1 else py1
    nx2 = int(round(sum(ex2) / len(ex2))) if ex2 else px2
    ny2 = int(round(sum(ey2) / len(ey2))) if ey2 else py2
    nx1, ny1 = max(0, nx1), max(0, ny1)
    nx2, ny2 = min(w, nx2), min(h, ny2)
    if nx2 <= nx1 or ny2 <= ny1:
        return roi
    return (round(nx1 / w, 4), round(ny1 / h, 4), round(nx2 / w, 4), round(ny2 / h, 4))

def _find_marker_core_centers(gray, min_area=20, max_area=400, max_candidates=60):
    """Template-free marker-center proposals: dark cores of concentric
    fiducials are small solid blobs regardless of the marker's outer size or
    aspect (square-resampled AND non-uniformly squashed markers alike).
    Strictly prefiltered (solid cores only) and capped: scrambled content is
    full of dark specks, and every survivor costs a size measurement."""
    mask = np.where(gray < 80, 255, 0).astype(np.uint8)
    n, _labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    scored = []
    for i in range(1, n):
        area = int(stats[i, cv2.CC_STAT_AREA])
        if area < min_area or area > max_area:
            continue
        w = int(stats[i, cv2.CC_STAT_WIDTH])
        h = int(stats[i, cv2.CC_STAT_HEIGHT])
        if w <= 0 or h <= 0 or max(w, h) / max(1, min(w, h)) > 2.0:
            continue
        if area < 0.6 * w * h:
            continue
        scored.append((area, float(centroids[i][0]), float(centroids[i][1])))
    scored.sort(key=lambda t: -t[0])
    out = []
    for (_a, cx, cy) in scored[:max_candidates]:
        if not any(abs(cx - qx) < 6 and abs(cy - qy) < 6 for (qx, qy) in out):
            out.append((cx, cy))
    return out


def _anamorphic_pattern(sw, sh):
    """Concentric fiducial with independent width/height (square case is
    bit-identical to create_marker_pattern)."""
    w1x = max(2, sw // 6)
    w2x = max(w1x + 2, sw // 3)
    w1y = max(2, sh // 6)
    w2y = max(w1y + 2, sh // 3)
    pat = np.zeros((sh, sw), dtype=np.uint8)
    pat[w1y:sh - w1y, w1x:sw - w1x] = 255
    pat[w2y:sh - w2y, w2x:sw - w2x] = 0
    return pat


def _anamorphic_score(gray, cx, cy, sw, sh):
    """NCC of the sw×sh pattern centered at (cx, cy). -1 when out of frame."""
    h, w = gray.shape[:2]
    x1, y1 = int(round(cx - sw / 2)), int(round(cy - sh / 2))
    if x1 < 0 or y1 < 0 or x1 + sw > w or y1 + sh > h:
        return -1.0
    win = gray[y1:y1 + sh, x1:x1 + sw].astype(np.float32).ravel()
    pat = _anamorphic_pattern(sw, sh).astype(np.float32).ravel()
    win -= win.mean()
    pat -= pat.mean()
    denom = float(np.sqrt((win * win).sum() * (pat * pat).sum()))
    if denom <= 1e-9:
        return -1.0
    return float((win * pat).sum() / denom)


def _measure_anamorphic_size(gray, cx, cy, sizes=range(10, 37, 2)):
    """Argmax (sw, sh, score) over pattern sizes at a fixed center."""
    best = (18, 18, -1.0)
    for sw in sizes:
        for sh in sizes:
            v = _anamorphic_score(gray, cx, cy, sw, sh)
            if v > best[2]:
                best = (sw, sh, v)
    return best


def _measure_corner_marker(gray, corner, win=56):
    """Measure the dark marker box touching one frame corner.
    Near-full-frame zones stamp markers at the extreme corners; their outer
    black borders touch the frame edges, so the dark bounding box IS the
    marker box (per-axis sizes included — no squareness assumed). Anchored
    argmax over ±3px picks the exact size; returns (x1, y1, x2, y2, score)
    or None."""
    h, w = gray.shape[:2]
    win = max(24, min(win, w // 2, h // 2))
    if corner == 'tl':
        patch, ox, oy = gray[0:win, 0:win], 0, 0
        touch = lambda x, y, bw, bh: x <= 2 and y <= 2
        anchor = lambda sw, sh: (ox, oy, ox + sw, oy + sh)
    elif corner == 'tr':
        patch, ox, oy = gray[0:win, w - win:w], w - win, 0
        touch = lambda x, y, bw, bh: x + bw >= win - 1 - 2 and y <= 2
        anchor = lambda sw, sh: (ox + win - sw, oy, ox + win, oy + sh)
    elif corner == 'bl':
        patch, ox, oy = gray[h - win:h, 0:win], 0, h - win
        touch = lambda x, y, bw, bh: x <= 2 and y + bh >= win - 1 - 2
        anchor = lambda sw, sh: (ox, oy + win - sh, ox + sw, oy + win)
    else:
        patch, ox, oy = gray[h - win:h, w - win:w], w - win, h - win
        touch = lambda x, y, bw, bh: x + bw >= win - 1 - 2 and y + bh >= win - 1 - 2
        anchor = lambda sw, sh: (ox + win - sw, oy + win - sh, ox + win, oy + win)
    dark = (patch < 100).astype(np.uint8) * 255
    n, _labels, stats, _cent = cv2.connectedComponentsWithStats(dark, 8)
    best, best_area = None, 0
    for i in range(1, n):
        x, y = int(stats[i, cv2.CC_STAT_LEFT]), int(stats[i, cv2.CC_STAT_TOP])
        bw, bh = int(stats[i, cv2.CC_STAT_WIDTH]), int(stats[i, cv2.CC_STAT_HEIGHT])
        area = int(stats[i, cv2.CC_STAT_AREA])
        if bw < 8 or bh < 8 or bw > win or bh > win:
            continue
        if area < 0.30 * bw * bh or area <= best_area:
            continue
        if not touch(x, y, bw, bh):
            continue
        best, best_area = (x, y, bw, bh), area
    if best is None:
        return None
    _x, _y, bw0, bh0 = best
    # Anchor-constrained argmax: sizes near the dark extent, boxes pinned
    # to the corner, so scrambled content elsewhere cannot win.
    top = None
    for sw in range(max(8, bw0 - 3), min(win, bw0 + 3) + 1):
        for sh in range(max(8, bh0 - 3), min(win, bh0 + 3) + 1):
            ax1, ay1, ax2, ay2 = anchor(sw, sh)
            cx, cy = (ax1 + ax2) / 2.0, (ay1 + ay2) / 2.0
            v = _anamorphic_score(gray, cx, cy, sw, sh)
            if top is None or v > top[0]:
                top = (v, ax1, ay1, ax2, ay2)
    if top is None or top[0] < 0.50:
        return None
    return (top[1], top[2], top[3], top[4], top[0])


def _detect_corner_anchored_roi(img, placement='outside'):
    """Zone recovery for near-full-frame zones whose (possibly non-square)
    markers sit at the extreme frame corners. Returns [roi] or []."""
    if img is None:
        return []
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    h, w = gray.shape[:2]
    if h < 32 or w < 32:
        return []
    boxes = {}
    for corner in ('tl', 'tr', 'bl', 'br'):
        m = _measure_corner_marker(gray, corner)
        if m is None:
            return []
        boxes[corner] = m
    if placement == 'inside':
        nx1 = min(boxes['tl'][0], boxes['bl'][0])
        ny1 = min(boxes['tl'][1], boxes['tr'][1])
        nx2 = max(boxes['tr'][2], boxes['br'][2])
        ny2 = max(boxes['bl'][3], boxes['br'][3])
    else:
        nx1 = max(boxes['tl'][2], boxes['bl'][2])
        ny1 = max(boxes['tl'][3], boxes['tr'][3])
        nx2 = min(boxes['tr'][0], boxes['br'][0])
        ny2 = min(boxes['bl'][1], boxes['br'][1])
    nx1, ny1 = max(0, nx1), max(0, ny1)
    nx2, ny2 = min(w, nx2), min(h, ny2)
    if nx2 <= nx1 + 10 or ny2 <= ny1 + 10:
        return []
    return [(round(nx1 / w, 4), round(ny1 / h, 4), round(nx2 / w, 4), round(ny2 / h, 4))]


def _detect_anamorphic_roi(img, placement='outside', min_score=0.50):
    """Fallback zone recovery for markers no square template matches
    (non-uniformly rescaled / heavily JPEG-degraded): corner-anchored
    measurement first (cheap, exact — the near-full-frame case), then blob
    centers + per-axis size measurement + quad assembly. Returns [roi] or [].
    """
    corner = _detect_corner_anchored_roi(img, placement)
    if corner:
        return corner
    if img is None:
        return []
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
    h, w = gray.shape[:2]
    if h < 32 or w < 32:
        return []
    centers = _find_marker_core_centers(gray)
    if len(centers) < 4:
        return []
    measured = []
    for (cx, cy) in centers:
        sw, sh, v = _measure_anamorphic_size(gray, cx, cy)
        if v >= min_score:
            measured.append((cx, cy, sw, sh, v))
    if len(measured) < 4:
        return []
    # Single-zone quad among VERIFIED markers only: two topmost (TL, TR by
    # x), two bottommost (BL, BR). Unverified specks must not steer geometry.
    by_y = sorted(measured, key=lambda t: t[1])
    top = sorted(by_y[:2], key=lambda t: t[0])
    bot = sorted(by_y[-2:], key=lambda t: t[0])
    (tlx, tly, tlsw, tlsh) = (top[0][0], top[0][1], top[0][2], top[0][3])
    (trx, try_, trsw, trsh) = (top[1][0], top[1][1], top[1][2], top[1][3])
    (blx, bly, blsw, blsh) = (bot[0][0], bot[0][1], bot[0][2], bot[0][3])
    (brx, bry, brsw, brsh) = (bot[1][0], bot[1][1], bot[1][2], bot[1][3])
    # Rectangularity gate (shared marker transform => aligned rows/cols).
    tol = 12
    if abs(tly - try_) > tol or abs(bly - bry) > tol:
        return []
    if abs(tlx - blx) > tol or abs(trx - brx) > tol:
        return []
    if trx <= tlx + 30 or bry <= tly + 30:
        return []
    # One shared size (median per axis): all four markers went through the
    # same rescale, so per-corner jitter must not fork the zone.
    import statistics
    sw = int(round(statistics.median([tlsw, trsw, blsw, brsw])))
    sh = int(round(statistics.median([tlsh, trsh, blsh, brsh])))
    if placement == 'inside':
        nx1 = min(tlx - sw / 2, blx - sw / 2)
        ny1 = min(tly - sh / 2, try_ - sh / 2)
        nx2 = max(trx + sw / 2, brx + sw / 2)
        ny2 = max(bly + sh / 2, bry + sh / 2)
    else:
        nx1 = max(tlx + sw / 2, blx + sw / 2)
        ny1 = max(tly + sh / 2, try_ + sh / 2)
        nx2 = min(trx - sw / 2, brx - sw / 2)
        ny2 = min(bly - sh / 2, bry - sh / 2)
    nx1, ny1 = max(0, int(round(nx1))), max(0, int(round(ny1)))
    nx2, ny2 = min(w, int(round(nx2))), min(h, int(round(ny2)))
    if nx2 - nx1 < 2 * sw or ny2 - ny1 < 2 * sh:
        return []
    # Final witness: rebuild corner boxes at the measured size and demand
    # at least 3 of 4 to correlate (lower bar than the square path — the
    # media reaching this fallback is degraded by definition).
    verify = []
    for (cx, cy) in ((tlx, tly), (trx, try_), (blx, bly), (brx, bry)):
        verify.append(_anamorphic_score(gray, cx, cy, sw, sh))
    if sum(1 for v in verify if v >= 0.45) < 3:
        return []
    return [(round(nx1 / w, 4), round(ny1 / h, 4), round(nx2 / w, 4), round(ny2 / h, 4))]


def detect_all_optical_markers(img, placement='outside'):
    """
    Detects all sets of 4 optical markers in an image using fast template matching
    and strict quadrilateral verification.
    Eliminates false positives and crooked zones.
    Returns list of normalized bounding boxes [(rx1, ry1, rx2, ry2), ...].
    """
    if img is None:
        return []
    h, w = img.shape[:2]
    if h < 32 or w < 32:
        return []

    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img

    all_rois = []
    # Search every standard marker size: rescaled media carries resampled
    # markers (e.g. 18px stamped then x1.25 -> 22.5px) that the first size
    # matches with shifted top-lefts. Collect all candidates, then keep the
    # best-verified one instead of the first found.
    candidates = []  # (roi, m_size)
    # Fast multi-scale search across standard marker sizes
    for m_size in [18, 24, 16, 32]:
        pattern = create_marker_pattern(m_size)
        pat_gray = cv2.cvtColor(pattern, cv2.COLOR_BGR2GRAY)
        res = cv2.matchTemplate(gray, pat_gray, cv2.TM_CCOEFF_NORMED)
        loc = np.where(res >= 0.78)
        pts = list(zip(*loc[::-1]))  # (x, y)

        if len(pts) >= 4:
            clustered = []
            half = max(4, m_size // 2)
            for (px, py) in pts:
                if not any(abs(px - cx) < half and abs(py - cy) < half for (cx, cy) in clustered):
                    clustered.append((int(px), int(py)))

            if len(clustered) >= 4:
                rois = _group_markers_into_rois(clustered, m_size, w, h, placement=placement, img_for_verification=img)
                for r in rois:
                    if not any(
                        abs(r[0] - ex[0]) < 0.03 and
                        abs(r[1] - ex[1]) < 0.03 and
                        abs(r[2] - ex[2]) < 0.03 and
                        abs(r[3] - ex[3]) < 0.03
                        for ex in all_rois
                    ):
                        all_rois.append(r)
                        candidates.append((r, m_size))

    if not candidates:
        # No square template matched (non-uniformly rescaled or heavily
        # JPEG-degraded markers): fall back to template-free blob centers +
        # per-axis size measurement before giving up.
        try:
            return _detect_anamorphic_roi(img, placement=placement)
        except Exception:
            return []
    # Score every candidate by verification (most boxes above threshold,
    # tie-break by total template score — a nearer-size reconstruction
    # correlates better), refine each via marker centers, best first.
    scored = []
    for (r, m) in candidates:
        boxes = _calculate_marker_boxes(w, h, r[0], r[1], r[2], r[3], placement, m)
        scores = _marker_match_scores(img, boxes, m)
        scored.append(((sum(1 for v in scores if v >= 0.65), sum(scores)), r, m))
    scored.sort(key=lambda t: t[0], reverse=True)
    refined_rois = []
    for (_key, r, m) in scored:
        try:
            rr = refine_roi_from_centers(img, r, placement, m)
        except Exception:
            rr = r
        if not any(
            abs(rr[0] - ex[0]) < 0.03 and abs(rr[1] - ex[1]) < 0.03 and
            abs(rr[2] - ex[2]) < 0.03 and abs(rr[3] - ex[3]) < 0.03
            for ex in refined_rois
        ):
            refined_rois.append(rr)
    return refined_rois

def detect_optical_markers(img, placement='outside'):
    """
    Detects 4 concentric square optical markers in an image.
    Returns normalized bounding box (rx1, ry1, rx2, ry2) from 0.0 to 1.0, or None if not found.
    """
    rois = detect_all_optical_markers(img, placement=placement)
    return rois[0] if rois else None


# ── Temporal Frame Split Helpers ────────────────────────────────────────────

def parse_temporal_split(value):
    """Normalize temporal split part count: 0 (off) or even integer >= 2."""
    if value is None or value is False:
        return 0
    s = str(value).strip().lower()
    if s in ('', 'off', '0', 'none', 'false'):
        return 0
    try:
        n = int(float(s))
    except (ValueError, TypeError):
        return 0
    if n < 2:
        return 0
    if n % 2 != 0:
        raise ValueError(f"temporal_split must be an even integer >= 2 (got {n})")
    return n


def parse_temporal_interval(value, default=1.0):
    """Normalize temporal split switch interval in seconds (>= 0.1)."""
    if value is None or str(value).strip() == '':
        return float(default)
    try:
        iv = float(value)
    except (ValueError, TypeError):
        return float(default)
    if iv <= 0:
        return float(default)
    return max(0.1, round(iv, 3))


def format_temporal_split_tag(n, interval):
    """Format canonical key tag '|ts<N>_<interval>' (e.g. '|ts2_1' or '|ts4_1.5')."""
    n = parse_temporal_split(n)
    if n < 2:
        return ""
    iv = parse_temporal_interval(interval)
    iv_str = str(int(iv)) if iv == int(iv) else f"{iv:g}"
    return f"|ts{n}_{iv_str}"


def parse_temporal_split_tag(tag_body):
    """Parse 'ts<N>_<interval>' (without leading '|') -> (n, interval)."""
    s = str(tag_body).strip()
    if s.startswith('ts'):
        s = s[2:]
    if '_' in s:
        n_s, iv_s = s.split('_', 1)
    else:
        n_s, iv_s = s, '1.0'
    n = parse_temporal_split(n_s)
    iv = parse_temporal_interval(iv_s, default=1.0)
    return n, iv


def temporal_split_grid(n):
    """Return balanced (cols, rows) split layout for even part count `n`.

    Examples: 2 -> (2, 1), 4 -> (2, 2) ['+' cross], 6 -> (3, 2), 8 -> (4, 2).
    """
    n = parse_temporal_split(n)
    if n < 2:
        return (1, 1)
    best = (n, 1)
    best_diff = n - 1
    sr = 1
    while sr * sr <= n:
        if n % sr == 0:
            sc = n // sr
            if sc - sr < best_diff:
                best = (sc, sr)
                best_diff = sc - sr
        sr += 1
    return best


def _temporal_slice_boxes(w, h, n):
    """Exact integer (x1, y1, x2, y2) boxes covering w x h with no gaps."""
    sc, sr = temporal_split_grid(n)
    boxes = []
    for ry in range(sr):
        y1 = (ry * h) // sr
        y2 = ((ry + 1) * h) // sr
        for cx in range(sc):
            x1 = (cx * w) // sc
            x2 = ((cx + 1) * w) // sc
            boxes.append((x1, y1, x2, y2))
    return boxes


def split_frame_into_parts(frame, n, out_w, out_h):
    """Split BGR frame into `n` parts, each resized up to (out_w, out_h)."""
    h, w = frame.shape[:2]
    boxes = _temporal_slice_boxes(w, h, n)
    parts = []
    for (x1, y1, x2, y2) in boxes:
        crop = frame[y1:y2, x1:x2]
        if crop.shape[1] != out_w or crop.shape[0] != out_h:
            interp = cv2.INTER_CUBIC if (out_w >= crop.shape[1] and out_h >= crop.shape[0]) else cv2.INTER_AREA
            crop = cv2.resize(crop, (out_w, out_h), interpolation=interp)
        else:
            crop = crop.copy()
        parts.append(crop)
    return parts


def merge_parts_into_frame(parts, n, out_w, out_h):
    """Merge `n` stretched parts back into a single (out_h, out_w, 3) frame."""
    boxes = _temporal_slice_boxes(out_w, out_h, n)
    canvas = np.zeros((out_h, out_w, 3), dtype=np.uint8)
    for idx, (x1, y1, x2, y2) in enumerate(boxes):
        if idx >= len(parts) or parts[idx] is None:
            continue
        p = parts[idx]
        tw, th = x2 - x1, y2 - y1
        if tw <= 0 or th <= 0:
            continue
        if p.shape[1] != tw or p.shape[0] != th:
            interp = cv2.INTER_AREA if (tw <= p.shape[1] or th <= p.shape[0]) else cv2.INTER_CUBIC
            p = cv2.resize(p, (tw, th), interpolation=interp)
        canvas[y1:y2, x1:x2] = p
    return canvas


def temporal_marker_layout(w, h, n):
    """Return marker geometry dict for binary B&W blinking corner marker."""
    import math
    n = max(2, int(n))
    n_bits = max(1, int(math.ceil(math.log2(n))))
    cell = max(12, min(w, h) // 40)
    border = max(3, cell // 5)
    margin = max(6, cell // 3)
    total_w = n_bits * cell + 2 * border
    total_h = cell + 2 * border
    x1 = max(0, w - margin - total_w)
    y1 = max(0, h - margin - total_h)
    return {
        'n_bits': n_bits,
        'cell': cell,
        'border': border,
        'x1': x1,
        'y1': y1,
        'x2': min(w, x1 + total_w),
        'y2': min(h, y1 + total_h),
    }


def stamp_temporal_marker(frame, part_idx, n):
    """Stamp a compact high-contrast B&W binary marker in the bottom-right corner.

    Bit 0 is the leftmost square (MSB-first so 00, 01, 10, 11 read left-to-right).
    White (245) = 1, Black (10) = 0, framed by a mid-gray guard border (128).
    """
    h, w = frame.shape[:2]
    lay = temporal_marker_layout(w, h, n)
    out = frame.copy()
    x1, y1, x2, y2 = lay['x1'], lay['y1'], lay['x2'], lay['y2']
    out[y1:y2, x1:x2] = (128, 128, 128)
    n_bits = lay['n_bits']
    cell = lay['cell']
    border = lay['border']
    val = int(part_idx) & ((1 << n_bits) - 1)
    for b in range(n_bits):
        bit = (val >> (n_bits - 1 - b)) & 1
        bx1 = x1 + border + b * cell
        by1 = y1 + border
        bx2 = min(w, bx1 + cell)
        by2 = min(h, by1 + cell)
        color = (245, 245, 245) if bit else (10, 10, 10)
        out[by1:by2, bx1:bx2] = color
    return out


def detect_temporal_marker(frame, n):
    """Decode `part_idx` (0 .. n-1) from the corner B&W binary marker."""
    h, w = frame.shape[:2]
    lay = temporal_marker_layout(w, h, n)
    n_bits = lay['n_bits']
    cell = lay['cell']
    border = lay['border']
    x1, y1 = lay['x1'], lay['y1']
    # Sample inner 50% of each cell to avoid codec edge ringing.
    pad = max(1, cell // 4)
    val = 0
    for b in range(n_bits):
        bx1 = x1 + border + b * cell + pad
        by1 = y1 + border + pad
        bx2 = min(w, x1 + border + (b + 1) * cell - pad)
        by2 = min(h, y1 + border + cell - pad)
        if bx2 <= bx1 or by2 <= by1:
            bx1 = x1 + border + b * cell
            by1 = y1 + border
            bx2 = min(w, bx1 + cell)
            by2 = min(h, by1 + cell)
        patch = frame[by1:by2, bx1:bx2]
        if patch.size == 0:
            bit = 0
        else:
            # Luminance (ITU-R BT.601) from BGR.
            lum = float(0.114 * patch[:, :, 0].mean() + 0.587 * patch[:, :, 1].mean() + 0.299 * patch[:, :, 2].mean())
            bit = 1 if lum >= 128.0 else 0
        val = (val << 1) | bit
    return min(max(0, val), max(0, int(n) - 1))


def has_temporal_marker(frame, n):
    """Return True if the corner B&W binary temporal marker appears present."""
    if frame is None:
        return False
    h, w = frame.shape[:2]
    lay = temporal_marker_layout(w, h, n)
    n_bits = lay['n_bits']
    cell = lay['cell']
    border = lay['border']
    x1, y1, x2, y2 = lay['x1'], lay['y1'], lay['x2'], lay['y2']
    if x2 <= x1 + 2 * border or y2 <= y1 + 2 * border:
        return False
    # Guard border: check top/bottom thin strips are neutral mid-gray (~128).
    top_b = frame[y1:min(y2, y1 + max(1, border - 1)), x1:x2]
    bot_b = frame[max(y1, y2 - max(1, border - 1)):y2, x1:x2]
    border_pixels = np.concatenate([top_b.reshape(-1, 3), bot_b.reshape(-1, 3)], axis=0).astype(np.float32)
    if border_pixels.size == 0:
        return False
    b_mean = border_pixels.mean(axis=0)
    if not (90.0 <= b_mean.mean() <= 166.0):
        return False
    if float(b_mean.max() - b_mean.min()) > 30.0:
        return False
    # Every bit cell inner core must be strongly black (< 85) or strongly white (> 170)
    # and low saturation (neutral B&W).
    pad = max(1, cell // 4)
    for b in range(n_bits):
        bx1 = x1 + border + b * cell + pad
        by1 = y1 + border + pad
        bx2 = min(w, x1 + border + (b + 1) * cell - pad)
        by2 = min(h, y1 + border + cell - pad)
        if bx2 <= bx1 or by2 <= by1:
            return False
        patch = frame[by1:by2, bx1:bx2].astype(np.float32)
        p_mean = patch.mean(axis=(0, 1))
        if float(p_mean.max() - p_mean.min()) > 35.0:
            return False
        lum = float(0.114 * p_mean[0] + 0.587 * p_mean[1] + 0.299 * p_mean[2])
        if 85.0 <= lum <= 170.0:
            return False
    return True


def inpaint_temporal_marker(frame, n):
    """Erase the corner B&W binary temporal marker using inpainting."""
    if frame is None:
        return frame
    h, w = frame.shape[:2]
    lay = temporal_marker_layout(w, h, n)
    mask = np.zeros((h, w), dtype=np.uint8)
    mask[max(0, lay['y1'] - 1):min(h, lay['y2'] + 1), max(0, lay['x1'] - 1):min(w, lay['x2'] + 1)] = 255
    return cv2.inpaint(frame, mask, 3, cv2.INPAINT_TELEA)


def zone_temporal_marker_layout(w, h, rx1, ry1, rx2, ry2, n, placement='outside', marker_size=18):
    """Compute binary B&W part-index strip anchored next to the top-left optical marker."""
    import math
    n = max(2, int(n))
    n_bits = max(1, int(math.ceil(math.log2(n))))
    coords = _calculate_marker_boxes(w, h, rx1, ry1, rx2, ry2, placement, marker_size)
    tl_x1, tl_y1, tl_x2, tl_y2 = coords[0]
    cell = max(8, min(14, (tl_y2 - tl_y1) - 4))
    border = 2
    total_w = n_bits * cell + 2 * border
    total_h = cell + 2 * border
    # Place immediately to the right of the top-left marker; clamp inside frame.
    x1 = min(max(0, tl_x2 + 2), max(0, w - total_w))
    y1 = min(max(0, tl_y1), max(0, h - total_h))
    return {
        'n_bits': n_bits,
        'cell': cell,
        'border': border,
        'x1': x1,
        'y1': y1,
        'x2': min(w, x1 + total_w),
        'y2': min(h, y1 + total_h),
    }


def stamp_zone_temporal_marker(frame, rx1, ry1, rx2, ry2, part_idx, n, placement='outside', marker_size=18):
    """Stamp compact B&W binary part index next to a zone's top-left optical marker."""
    h, w = frame.shape[:2]
    lay = zone_temporal_marker_layout(w, h, rx1, ry1, rx2, ry2, n, placement=placement, marker_size=marker_size)
    out = frame.copy()
    x1, y1, x2, y2 = lay['x1'], lay['y1'], lay['x2'], lay['y2']
    out[y1:y2, x1:x2] = (128, 128, 128)
    n_bits = lay['n_bits']
    cell = lay['cell']
    border = lay['border']
    val = int(part_idx) & ((1 << n_bits) - 1)
    for b in range(n_bits):
        bit = (val >> (n_bits - 1 - b)) & 1
        bx1 = x1 + border + b * cell
        by1 = y1 + border
        bx2 = min(w, bx1 + cell)
        by2 = min(h, by1 + cell)
        out[by1:by2, bx1:bx2] = (245, 245, 245) if bit else (10, 10, 10)
    return out


def detect_zone_temporal_marker(frame, rx1, ry1, rx2, ry2, n, placement='outside', marker_size=18):
    """Decode `part_idx` (0 .. n-1) from a zone's blinking B&W binary strip."""
    h, w = frame.shape[:2]
    lay = zone_temporal_marker_layout(w, h, rx1, ry1, rx2, ry2, n, placement=placement, marker_size=marker_size)
    n_bits = lay['n_bits']
    cell = lay['cell']
    border = lay['border']
    x1, y1 = lay['x1'], lay['y1']
    pad = max(1, cell // 4)
    val = 0
    for b in range(n_bits):
        bx1 = x1 + border + b * cell + pad
        by1 = y1 + border + pad
        bx2 = min(w, x1 + border + (b + 1) * cell - pad)
        by2 = min(h, y1 + border + cell - pad)
        if bx2 <= bx1 or by2 <= by1:
            bx1 = x1 + border + b * cell
            by1 = y1 + border
            bx2 = min(w, bx1 + cell)
            by2 = min(h, by1 + cell)
        patch = frame[by1:by2, bx1:bx2]
        if patch.size == 0:
            bit = 0
        else:
            lum = float(0.114 * patch[:, :, 0].mean() + 0.587 * patch[:, :, 1].mean() + 0.299 * patch[:, :, 2].mean())
            bit = 1 if lum >= 128.0 else 0
        val = (val << 1) | bit
    return min(max(0, val), max(0, int(n) - 1))


def inpaint_zone_temporal_marker(frame, rx1, ry1, rx2, ry2, n, placement='outside', marker_size=18):
    """Inpaint the small B&W temporal part-index strip next to the zone's top-left marker."""
    if frame is None:
        return frame
    h, w = frame.shape[:2]
    lay = zone_temporal_marker_layout(w, h, rx1, ry1, rx2, ry2, n, placement=placement, marker_size=marker_size)
    mask = np.zeros((h, w), dtype=np.uint8)
    mask[max(0, lay['y1'] - 1):min(h, lay['y2'] + 1), max(0, lay['x1'] - 1):min(w, lay['x2'] + 1)] = 255
    return cv2.inpaint(frame, mask, 3, cv2.INPAINT_TELEA)


def stamp_center_temporal_border(frame, cx1, cy1, cx2, cy2, part_idx, n):
    """Draw a blinking B&W border frame strictly INSIDE the center video rect.

    Outer background pixels outside [cx1:cx2, cy1:cy2] are never modified.
    For N == 2: the entire inner border blinks Black (part 0) vs White (part 1).
    For N > 2: the top inner edge is split into ceil(log2(N)) B&W binary segments
    (MSB-first left-to-right; White = 1, Black = 0), remaining edges stay mid-gray.
    """
    import math
    h, w = frame.shape[:2]
    n = max(2, int(n))
    cx1, cy1 = max(0, int(cx1)), max(0, int(cy1))
    cx2, cy2 = min(w, int(cx2)), min(h, int(cy2))
    cw, ch = cx2 - cx1, cy2 - cy1
    if cw < 4 or ch < 4:
        return frame
    thickness = max(2, min(cw, ch) // 30)
    thickness = min(thickness, cw // 3, ch // 3)
    ix1 = cx1 + thickness
    iy1 = cy1 + thickness
    ix2 = cx2 - thickness
    iy2 = cy2 - thickness
    out = frame.copy()
    if n == 2:
        color = (245, 245, 245) if (int(part_idx) & 1) else (10, 10, 10)
        out[cy1:iy1, cx1:cx2] = color
        out[iy2:cy2, cx1:cx2] = color
        out[cy1:cy2, cx1:ix1] = color
        out[cy1:cy2, ix2:cx2] = color
    else:
        gray = (128, 128, 128)
        out[iy2:cy2, cx1:cx2] = gray
        out[cy1:cy2, cx1:ix1] = gray
        out[cy1:cy2, ix2:cx2] = gray
        n_bits = max(1, int(math.ceil(math.log2(n))))
        val = int(part_idx) & ((1 << n_bits) - 1)
        span = max(1, cx2 - cx1)
        for b in range(n_bits):
            bit = (val >> (n_bits - 1 - b)) & 1
            bx1 = cx1 + (b * span) // n_bits
            bx2 = cx1 + ((b + 1) * span) // n_bits
            color = (245, 245, 245) if bit else (10, 10, 10)
            out[cy1:iy1, bx1:bx2] = color
    return out


def detect_center_temporal_border(frame, cx1, cy1, cx2, cy2, n):
    """Decode `part_idx` (0 .. n-1) from the inner blinking B&W border of Center Video."""
    import math
    h, w = frame.shape[:2]
    n = max(2, int(n))
    cx1, cy1 = max(0, int(cx1)), max(0, int(cy1))
    cx2, cy2 = min(w, int(cx2)), min(h, int(cy2))
    cw, ch = cx2 - cx1, cy2 - cy1
    if cw < 4 or ch < 4:
        return 0
    thickness = max(2, min(cw, ch) // 30)
    thickness = min(thickness, cw // 3, ch // 3)
    iy1 = min(cy2, cy1 + thickness)
    top_strip = frame[cy1:max(cy1 + 1, iy1), cx1:cx2]
    if n == 2:
        if top_strip.size == 0:
            return 0
        lum = float(0.114 * top_strip[:, :, 0].mean() + 0.587 * top_strip[:, :, 1].mean() + 0.299 * top_strip[:, :, 2].mean())
        return 1 if lum >= 128.0 else 0
    n_bits = max(1, int(math.ceil(math.log2(n))))
    span = max(1, cx2 - cx1)
    val = 0
    for b in range(n_bits):
        bx1 = cx1 + (b * span) // n_bits
        bx2 = cx1 + ((b + 1) * span) // n_bits
        # Sample inner 50% of each top-edge segment to avoid edge bleeding.
        pad = max(1, (bx2 - bx1) // 4)
        sx1 = min(bx2 - 1, bx1 + pad) if (bx2 - bx1) > 2 else bx1
        sx2 = max(sx1 + 1, bx2 - pad) if (bx2 - bx1) > 2 else bx2
        seg = frame[cy1:max(cy1 + 1, iy1), sx1:sx2]
        if seg.size == 0:
            bit = 0
        else:
            lum = float(0.114 * seg[:, :, 0].mean() + 0.587 * seg[:, :, 1].mean() + 0.299 * seg[:, :, 2].mean())
            bit = 1 if lum >= 128.0 else 0
        val = (val << 1) | bit
    return min(max(0, val), n - 1)

