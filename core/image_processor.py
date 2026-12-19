import cv2
import numpy as np
import os
from core.crypto import seeded_shuffle, seeded_invert_mask, normalize_color_invert, pad_tile_guard_band, strip_tile_guard_band, stamp_optical_markers, restore_optical_markers, detect_optical_markers, inpaint_optical_markers
from core.metadata_prober import writable_image_ext
from core.grid_utils import find_best_grid, get_outer_blocks, get_blocks, parse_guard_band, guard_band_frame_size, guard_band_orig_size, expand_blocks_with_guard_band, get_roi_blocks, center_inner_grid
from core.logger import LiveDebugger

def save_image(path, img):
    base_p, ext = os.path.splitext(path)
    ext = ext.lower()
    if ext in ('.mp4', '.mkv', '.avi', '.mov', '.webm', ''):
        path = base_p + '.png'
        ext = '.png'
    if ext in ('.jfif', '.jif', '.jfi', '.ico'):
        # No OpenCV writer for these aliases (see WRITER_ALIASES in
        # core/metadata_prober.py): normalize so the export never crashes.
        # Normally job_manager already picks a writable out_ext; this is the
        # last-resort safety net for direct pipeline callers.
        path = base_p + writable_image_ext(ext)
        ext = writable_image_ext(ext)
    if ext in ('.jpg', '.jpeg'):
        # Route JPEG through Pillow for reliable, high-quality output that does
        # not depend on which encoders the system OpenCV build bundles.
        try:
            from PIL import Image
            img_rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            Image.fromarray(img_rgb).save(path, 'JPEG', quality=95, optimize=True)
            return
        except Exception as e:
            raise RuntimeError(f"Failed to save as JPEG: {e}. Ensure 'pillow' is installed.")
    if ext == '.avif':
        try:
            from PIL import Image
            img_rgb = cv2.cvtColor(img, cv2.COLOR_BGR2RGB)
            pil_img = Image.fromarray(img_rgb)
            pil_img.save(path)
            return
        except Exception as e:
            raise RuntimeError(f"Failed to save as AVIF: {e}. Ensure 'pillow' and a suitable writer plugin are installed.")
    cv2.imwrite(path, img)

def _polish_zone_roi(gray, w, h, roi_norm, cols, rows, seed, max_rounds=4):
    """Greedy ±1px hill-climb of an auto-detected zone on descrambled block-
    boundary smoothness. Detection (template peaks, blur plateaus) routinely
    lands 1px off, and every pixel shifts the whole descramble grid — the
    classic image-zone streak artifact. The true ROI minimizes boundary
    discontinuity by a wide margin (validated ~5x gap), so plain hill
    climbing with a 0.5% acceptance margin converges instead of wandering.
    Only the zone's central 50% is descrambled per candidate (phase errors
    are global, interiors don't discriminate) to keep this to ~seconds.
    Returns a normalized ROI; never worse than the input."""
    from core.grid_utils import get_roi_blocks as _grb
    try:
        cols, rows = max(1, int(cols)), max(1, int(rows))
    except Exception:
        return list(roi_norm)
    if cols * rows <= 1:
        return list(roi_norm)

    def to_px(roi):
        return [int(round(roi[0] * w)), int(round(roi[1] * h)),
                int(round(roi[2] * w)), int(round(roi[3] * h))]

    def boundary_cost(roi_px):
        x1, y1, x2, y2 = roi_px
        if x2 - x1 < 16 or y2 - y1 < 16:
            return float('inf')
        cx1, cy1 = x1 + (x2 - x1) // 4, y1 + (y2 - y1) // 4
        cx2, cy2 = x2 - (x2 - x1) // 4, y2 - (y2 - y1) // 4
        try:
            rb = _grb(w, h, [x1, y1, x2, y2], cols, rows, invert=False)
        except Exception:
            return float('inf')
        n = len(rb)
        if n != cols * rows:
            return float('inf')
        fwd = seeded_shuffle(list(range(n)), seed)
        d2s = {v: i for i, v in enumerate(fwd)}
        cw, ch = cx2 - cx1, cy2 - cy1
        out = np.zeros((ch, cw), dtype=np.uint8)
        for i in range(n):
            dx1, dy1, dx2, dy2 = rb[i]
            ix1, iy1, ix2, iy2 = max(dx1, cx1), max(dy1, cy1), min(dx2, cx2), min(dy2, cy2)
            if ix2 <= ix1 or iy2 <= iy1:
                continue
            t = d2s[i]
            sx1, sy1, sx2, sy2 = rb[t]
            tile = gray[sy1:sy2, sx1:sx2]
            dw, dh = dx2 - dx1, dy2 - dy1
            if tile.shape[1] != dw or tile.shape[0] != dh:
                tile = cv2.resize(tile, (dw, dh))
            ox, oy = ix1 - dx1, iy1 - dy1
            out[iy1 - cy1:iy2 - cy1, ix1 - cx1:ix2 - cx1] = tile[oy:oy + (iy2 - iy1), ox:ox + (ix2 - ix1)]
        xs = sorted(set([b[0] for b in rb] + [b[2] for b in rb]))
        ys = sorted(set([b[1] for b in rb] + [b[3] for b in rb]))
        cost, cnt = 0.0, 0
        for bx in xs:
            if bx <= cx1 or bx >= cx2:
                continue
            lx = bx - cx1
            cost += float(np.abs(out[:, lx - 1].astype(np.int32) - out[:, lx].astype(np.int32)).sum())
            cnt += ch
        for by in ys:
            if by <= cy1 or by >= cy2:
                continue
            ly = by - cy1
            cost += float(np.abs(out[ly - 1, :].astype(np.int32) - out[ly, :].astype(np.int32)).sum())
            cnt += cw
        return cost / max(1, cnt)

    cur = to_px(list(roi_norm))
    cur[0], cur[1] = max(0, cur[0]), max(0, cur[1])
    cur[2], cur[3] = min(w, cur[2]), min(h, cur[3])
    try:
        cur_cost = boundary_cost(cur)
    except Exception:
        return list(roi_norm)
    for _ in range(max_rounds):
        best, best_cost = cur, cur_cost
        for e in range(4):
            for d in (-1, 1):
                cand = list(cur)
                cand[e] += d
                if cand[2] - cand[0] < 16 or cand[3] - cand[1] < 16:
                    continue
                if cand[0] < 0 or cand[1] < 0 or cand[2] > w or cand[3] > h:
                    continue
                try:
                    c = boundary_cost(cand)
                except Exception:
                    continue
                if c < best_cost * 0.995:
                    best, best_cost = cand, c
        if best == cur:
            break
        cur, cur_cost = best, best_cost
    return [cur[0] / w, cur[1] / h, cur[2] / w, cur[3] / h]

@LiveDebugger.trace(module_name="IMAGE")
def process_image_file(input_path, output_path, options, progress_dict, task_id):
    is_cancelled_cb = options.get('is_cancelled')
    if is_cancelled_cb and is_cancelled_cb():
        LiveDebugger.log("CANCEL", f"Image processing cancelled for task {task_id}", level="WARNING", module="IMAGE")
        raise RuntimeError("Processing cancelled by user")

    proc_vid = options.get('process_video', True)
    reverse = options.get('reverse') or (options.get('action') == 'unscramble')
    cols, rows, seed = options.get('cols', 1), options.get('rows', 1), options.get('seed', 0)
    target_w, target_h = options.get('target_w'), options.get('target_h')
    no_scale = options.get('no_scale', False)
    video_encrypt_mode = options.get('video_encrypt_mode', 'external') # 'external', 'center', 'both'
    color_invert = normalize_color_invert(options.get('color_invert'))
    guard_band = parse_guard_band(options.get('guard_band'))

    LiveDebugger.log("LOAD_IMAGE", f"Loading '{os.path.basename(input_path)}' | grid={cols}x{rows}, seed={seed}, reverse={reverse}", level="DEBUG", module="IMAGE")


    img = cv2.imread(input_path)
    if img is None:
        from PIL import Image
        pil_img = Image.open(input_path).convert('RGB')
        img = cv2.cvtColor(np.array(pil_img), cv2.COLOR_RGB2BGR)

    if target_w and target_h:
        if no_scale:
            canvas = np.zeros((target_h, target_w, 3), dtype=np.uint8)
            orig_h, orig_w = img.shape[:2]
            copy_w, copy_h = min(target_w, orig_w), min(target_h, orig_h)
            cx, cy = (target_w - copy_w) // 2, (target_h - copy_h) // 2
            fx, fy = (orig_w - copy_w) // 2, (orig_h - copy_h) // 2
            canvas[cy:cy+copy_h, cx:cx+copy_w] = img[fy:fy+copy_h, fx:fx+copy_w]
            img = canvas
        else:
            # INTER_AREA when shrinking (anti-aliased); INTER_LINEAR sampling
            # aliases fine detail into noise the encoder cannot afford.
            _interp = cv2.INTER_AREA if (target_w < img.shape[1] or target_h < img.shape[0]) else cv2.INTER_LINEAR
            img = cv2.resize(img, (target_w, target_h), interpolation=_interp)
    
    h, w, _ = img.shape

    _has_zones_img = bool(options.get('patch_roi') or (reverse and options.get('optical_markers')))
    _expand_gb = bool(guard_band > 0 and proc_vid and not _has_zones_img)
    if reverse and _expand_gb:
        in_w, in_h = w, h
        w, h = guard_band_orig_size(in_w, in_h, cols, rows, guard_band)
    else:
        in_w, in_h = w, h

    # ── Block grid (lossless: last block absorbs edge pixels) ──────────
    all_blocks = get_blocks(w, h, cols, rows)   # exactly cols*rows entries
    n_blocks = len(all_blocks)                   # == cols * rows
    if _expand_gb:
        enc_w, enc_h = guard_band_frame_size(w, h, cols, rows, guard_band)
        enc_blocks = expand_blocks_with_guard_band(all_blocks, cols, guard_band)
    else:
        enc_w, enc_h = w, h
        enc_blocks = all_blocks

    if not reverse and options.get('export_svg', True):
        try:
            from core.svg_generator import export_grid_to_svg, export_scrambled_grid_to_svg
            from core.svg_generator import export_zone_to_svg, export_scrambled_zone_to_svg
            base, _ = os.path.splitext(output_path)
            export_grid_to_svg(f"{base}_grid.svg", w, h, cols, rows, has_center=options.get('center', False), center_size=options.get('center_size', '1/4'))
            export_scrambled_grid_to_svg(f"{base}_grid_original.svg", w, h, cols, rows, seed, has_center=options.get('center', False), center_size=options.get('center_size', '1/4'), prefix_original=True)
            export_scrambled_grid_to_svg(f"{base}_grid_scrambled.svg", w, h, cols, rows, seed, has_center=options.get('center', False), center_size=options.get('center_size', '1/4'), prefix_original=False)
            # Zone+markers set (separate files): full-roi blocks the encoder
            # shuffles (images always use the full layout) + marker boxes.
            _zroi = options.get('patch_roi')
            if _zroi and len(_zroi) >= 4:
                from core.crypto import _calculate_marker_boxes as _img_mbox, effective_marker_placement as _img_eff
                from core.grid_utils import get_roi_blocks as _img_rb
                try:
                    _zblocks = _img_rb(w, h, list(_zroi)[:4], cols, rows, invert=bool(options.get('roi_invert', False)))
                except Exception:
                    _zblocks = None
                _eplc = options.get('marker_placement', 'outside')
                try:
                    _eplc = _img_eff(options.get('center'), options.get('center_path'), options.get('patch_segments'), _zroi, options.get('optical_markers'), _eplc)
                except Exception:
                    pass
                _mb = None
                if options.get('optical_markers'):
                    try:
                        _rx = [float(v) for v in list(_zroi)[:4]]
                        if all(v <= 1.0 for v in _rx):
                            _px = [int(round(_rx[0] * w)), int(round(_rx[1] * h)), int(round(_rx[2] * w)), int(round(_rx[3] * h))]
                        else:
                            _px = [int(_rx[0]), int(_rx[1]), int(_rx[2]), int(_rx[3])]
                        _mb = _img_mbox(w, h, _px[0], _px[1], _px[2], _px[3], placement=_eplc, size=18)
                    except Exception:
                        _mb = None
                if _zblocks:
                    _cap = f"placement={_eplc}" if options.get('optical_markers') else "markers=off"
                    export_zone_to_svg(f"{base}_zone.svg", w, h, list(_zroi)[:4], _zblocks, marker_boxes=_mb, caption=_cap)
                    export_scrambled_zone_to_svg(f"{base}_zone_original.svg", w, h, list(_zroi)[:4], _zblocks, seed, marker_boxes=_mb, prefix_original=True, caption=_cap)
                    export_scrambled_zone_to_svg(f"{base}_zone_scrambled.svg", w, h, list(_zroi)[:4], _zblocks, seed, marker_boxes=_mb, prefix_original=False, caption=_cap)
        except Exception as e:
            print("Failed to export SVG grids:", e)

    if not reverse and options.get('export_map', False):
        try:
            from core.gridmap import build_gridmap, export_gridmap_json, export_gridmap_png
            base, _ = os.path.splitext(output_path)
            _gm = build_gridmap(w, h, cols, rows, seed,
                                has_center=bool(options.get('center', False)),
                                center_size=options.get('center_size', '1/4'))
            export_gridmap_json(f"{base}_gridmap.json", _gm)
            export_gridmap_png(f"{base}_gridmap.png", _gm)
        except Exception as e:
            LiveDebugger.log("GRIDMAP_EXPORT_WARN", f"Failed to export gridmap: {e}", level="WARNING", module="IMAGE")

    if proc_vid:
        _center_path = options.get('center_path')
        _zone_roi = options.get('patch_roi')
        _img_combine_enc = (not reverse and options.get('center') and _center_path
                            and os.path.exists(_center_path) and bool(_zone_roi))
        _img_combine_dec = (reverse and options.get('center')
                            and (bool(_zone_roi) or bool(options.get('optical_markers'))))
        if _img_combine_enc or _img_combine_dec:
            # ── Zone+Center mode: a regular center-video pipeline runs INSIDE
            # the zone (nested outer ring + inner center per video_encrypt_mode),
            # mirroring the fixed-center pipeline. Background outside the zone
            # stays untouched. 'inside' markers are honored: the nested center
            # sits mid-zone, corner markers survive on the scrambled ring and
            # decrypt erases them inpaint-first (see below).
            from core.video_processor import _encrypt_zone_nested, _decrypt_zone_nested
            placement = options.get('marker_placement', 'outside')

            roi = list(_zone_roi) if _zone_roi else None
            if _img_combine_dec and options.get('optical_markers') and not roi:
                d_roi = detect_optical_markers(img, placement=placement)
                if d_roi:
                    roi = list(d_roi)
                    if not options.get('roi_invert', False):
                        try:
                            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
                            roi = _polish_zone_roi(gray, w, h, roi, cols, rows, seed)
                        except Exception:
                            pass
                    options['patch_roi'] = roi
                    LiveDebugger.log("MARKER_DETECT", f"Auto-detected optical markers in image! Reconstructed ROI: {roi}", level="SUCCESS", module="IMAGE")
                else:
                    LiveDebugger.log("MARKER_DETECT", "Warning: Optical markers specified in key, but could not be detected in image.", level="WARNING", module="IMAGE")
            if not roi:
                roi = [0.0, 0.0, 1.0, 1.0]

            rx1, ry1, rx2, ry2 = roi
            if rx1 <= 1.0 and ry1 <= 1.0 and rx2 <= 1.0 and ry2 <= 1.0:
                px1, py1 = int(round(rx1 * w)), int(round(ry1 * h))
                px2, py2 = int(round(rx2 * w)), int(round(ry2 * h))
            else:
                px1, py1, px2, py2 = int(rx1), int(ry1), int(rx2), int(ry2)
            px1, py1 = max(0, min(w, px1)), max(0, min(h, py1))
            px2, py2 = max(0, min(w, px2)), max(0, min(h, py2))
            zw, zh = max(2, px2 - px1), max(2, py2 - py1)

            if _img_combine_enc:
                center_img = cv2.imread(_center_path)
                if center_img is None:
                    from PIL import Image as _PILImage
                    center_img = cv2.cvtColor(np.array(_PILImage.open(_center_path).convert('RGB')), cv2.COLOR_RGB2BGR)
                zone_bg = img[py1:py2, px1:px2]
                if zone_bg.shape[1] != zw or zone_bg.shape[0] != zh:
                    zone_bg = cv2.resize(zone_bg, (zw, zh))
                new_zone = _encrypt_zone_nested(
                    zone_bg, center_img, cols, rows,
                    options.get('center_size', '1/4'), seed, video_encrypt_mode,
                    color_invert=color_invert, guard_band=guard_band)
                new_img = img.copy()
                new_img[py1:py2, px1:px2] = new_zone
                if options.get('optical_markers'):
                    new_img, optical_payload = stamp_optical_markers(new_img, px1, py1, px2, py2, placement=placement)
                    options['optical_payload'] = optical_payload
                save_image(output_path, new_img)
            else:
                patch = img[py1:py2, px1:px2]
                if patch.shape[1] != zw or patch.shape[0] != zh:
                    patch = cv2.resize(patch, (zw, zh))
                # Inside markers sit ON the scrambled ring: erase them BEFORE
                # the nested descramble (|mif/ full-layout rule), not after.
                _in_first = bool(options.get('optical_markers') and placement == 'inside')
                if _in_first:
                    patch = inpaint_optical_markers(patch, 0, 0, zw, zh, placement='inside')
                restored_zone, clean_center = _decrypt_zone_nested(
                    patch, cols, rows, options.get('center_size', '1/4'), seed, video_encrypt_mode,
                    color_invert=color_invert, guard_band=guard_band)
                new_img = img.copy()
                new_img[py1:py2, px1:px2] = restored_zone
                if options.get('optical_markers') and not _in_first:
                    if options.get('optical_payload'):
                        new_img = restore_optical_markers(new_img, options['optical_payload'])
                    else:
                        new_img = inpaint_optical_markers(new_img, px1, py1, px2, py2, placement=placement)
                save_image(output_path, new_img)
                base, ext = os.path.splitext(output_path)
                save_image(f"{base}_center{ext}", clean_center)
        elif options.get('center'):
            center_size = options.get('center_size', '1/4')
            outer_indices, inner_indices, (cx1, cy1, cx2, cy2) = get_outer_blocks(cols, rows, w, h, center_size=center_size)
            N_outer = len(outer_indices)
            C1, R1 = find_best_grid(N_outer, target_ratio=cols/rows)

            # Source layout blocks for the outer region
            src_blocks_outer = get_blocks(w, h, C1, R1)

            shuffled_outer = seeded_shuffle(list(outer_indices), seed)

            # Precise gapless dimensions for central image
            cw = cx2 - cx1
            ch = cy2 - cy1

            # Calculate inner columns/rows for central image scrambling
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

            # Setup central image tile scrambling
            dest_to_src_center = {idx: idx for idx in range(cols_inner * rows_inner)}
            shuffled_center = seeded_shuffle(list(range(cols_inner * rows_inner)), seed)
            if reverse:
                for i, v in enumerate(shuffled_center):
                    dest_to_src_center[v] = i
            else:
                for i, v in enumerate(shuffled_center):
                    dest_to_src_center[i] = v

            if reverse:
                # Restore Image 1 (Background)
                restored_img = np.zeros((h, w, 3), dtype=np.uint8)
                if video_encrypt_mode in ['external', 'both']:
                    outer_inv_mask = seeded_invert_mask(N_outer, seed) if color_invert == 'blocks' else None
                    # Unscramble outer background blocks
                    for j in range(N_outer):
                        # Destination block in the original layout (by flat index)
                        idx = shuffled_outer[j]
                        dx1, dy1, dx2, dy2 = enc_blocks[idx]
                        tile = img[dy1:dy2, dx1:dx2]
                        if color_invert == 'full' or (outer_inv_mask is not None and outer_inv_mask[j]):
                            tile = cv2.bitwise_not(tile)

                        # Source position in the packed source grid
                        x1, y1, x2, y2 = src_blocks_outer[j]
                        restored_img[y1:y2, x1:x2] = strip_tile_guard_band(
                            tile, x2 - x1, y2 - y1, guard_band if _expand_gb else 0)
                elif _expand_gb:
                    for idx in outer_indices:
                        sx1, sy1, sx2, sy2 = enc_blocks[idx]
                        dx1, dy1, dx2, dy2 = all_blocks[idx]
                        restored_img[dy1:dy2, dx1:dx2] = strip_tile_guard_band(
                            img[sy1:sy2, sx1:sx2], dx2 - dx1, dy2 - dy1, guard_band)
                else:
                    # Background is untouched, copy directly
                    restored_img = img.copy()

                # Extract Image 2 (Center)
                center_img = img[cy1_enc:cy2_enc, cx1_enc:cx2_enc]
                if video_encrypt_mode in ['center', 'both']:
                    center_inv_mask = seeded_invert_mask(cols_inner * rows_inner, seed) if color_invert == 'blocks' else None
                    # Unscramble center image using per-block coords
                    unscrambled_c = np.zeros((ch, cw, 3), dtype=np.uint8)
                    for i in range(cols_inner * rows_inner):
                        t_idx = dest_to_src_center[i]
                        sx1, sy1, sx2, sy2 = enc_center_blocks[t_idx]
                        dx1, dy1, dx2, dy2 = center_blocks[i]
                        tile = center_img[sy1:sy2, sx1:sx2]
                        if color_invert == 'full' or (center_inv_mask is not None and center_inv_mask[i]):
                            tile = cv2.bitwise_not(tile)
                        dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                        unscrambled_c[dy1:dy2, dx1:dx2] = strip_tile_guard_band(
                            tile, dw_blk, dh_blk, guard_band if _expand_gb else 0)
                    center_img_to_write = unscrambled_c
                else:
                    center_img_to_write = center_img

                save_image(output_path, restored_img)
                base, ext = os.path.splitext(output_path)
                save_image(f"{base}_center{ext}", center_img_to_write)
            else:
                # Encrypt (Scramble Background into outer blocks)
                new_img = np.zeros((enc_h, enc_w, 3), dtype=np.uint8)
                if video_encrypt_mode in ['external', 'both']:
                    outer_inv_mask = seeded_invert_mask(N_outer, seed) if color_invert == 'blocks' else None
                    for j in range(N_outer):
                        # Read from source packed grid
                        x1, y1, x2, y2 = src_blocks_outer[j]
                        tile = img[y1:y2, x1:x2]
                        if color_invert == 'full' or (outer_inv_mask is not None and outer_inv_mask[j]):
                            tile = cv2.bitwise_not(tile)

                        # Write to destination block in the shuffled outer layout
                        idx = shuffled_outer[j]
                        dx1, dy1, dx2, dy2 = enc_blocks[idx]
                        new_img[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                            tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
                else:
                    # Background is untouched, copy directly (padded if guard_band active)
                    for idx in outer_indices:
                        sx1, sy1, sx2, sy2 = all_blocks[idx]
                        dx1, dy1, dx2, dy2 = enc_blocks[idx]
                        new_img[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                            img[sy1:sy2, sx1:sx2], dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)

                # Write center media
                if options.get('center_path') and os.path.exists(options['center_path']):
                    center_img = cv2.imread(options['center_path'])
                    if center_img is not None:
                        center_resized = cv2.resize(center_img, (cw, ch))

                        if video_encrypt_mode in ['center', 'both']:
                            center_inv_mask = seeded_invert_mask(cols_inner * rows_inner, seed) if color_invert == 'blocks' else None
                            # Scramble center image frame using per-block coords
                            scrambled_c = np.zeros((ch_enc, cw_enc, 3), dtype=np.uint8)
                            for i in range(cols_inner * rows_inner):
                                t_idx = dest_to_src_center[i]
                                sx1, sy1, sx2, sy2 = center_blocks[t_idx]
                                dx1, dy1, dx2, dy2 = enc_center_blocks[i]
                                tile = center_resized[sy1:sy2, sx1:sx2]
                                if color_invert == 'full' or (center_inv_mask is not None and center_inv_mask[t_idx]):
                                    tile = cv2.bitwise_not(tile)
                                dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                                scrambled_c[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                                    tile, dw_blk, dh_blk, guard_band if _expand_gb else 0)
                            center_resized = scrambled_c
                        elif _expand_gb:
                            center_resized = cv2.resize(center_resized, (cw_enc, ch_enc))

                        new_img[cy1_enc:cy2_enc, cx1_enc:cx2_enc] = center_resized
                save_image(output_path, new_img)
        elif options.get('patch_roi') or (reverse and options.get('optical_markers')):
            # If decrypting with optical markers and no explicit patch_roi was specified in the key:
            roi = options.get('patch_roi')
            if reverse and options.get('optical_markers') and not roi:
                placement = options.get('marker_placement', 'outside')
                d_roi = detect_optical_markers(img, placement=placement)
                if d_roi:
                    roi = list(d_roi)
                    if not options.get('roi_invert', False):
                        try:
                            gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY) if len(img.shape) == 3 else img
                            roi = _polish_zone_roi(gray, w, h, roi, cols, rows, seed)
                        except Exception:
                            pass
                    options['patch_roi'] = roi
                    LiveDebugger.log("MARKER_DETECT", f"Auto-detected optical markers in image! Reconstructed ROI: {roi}", level="SUCCESS", module="IMAGE")
                else:
                    LiveDebugger.log("MARKER_DETECT", "Warning: Optical markers specified in key, but could not be detected in image.", level="WARNING", module="IMAGE")

            if not roi:
                roi = [0.0, 0.0, 1.0, 1.0]

            # Selective Spatial ROI scramble
            roi_invert = options.get('roi_invert', False)
            roi_blocks = get_roi_blocks(w, h, roi, cols, rows, invert=roi_invert)
            n_roi_blocks = len(roi_blocks)

            dest_to_src = {}
            if reverse:
                fwd = seeded_shuffle(list(range(n_roi_blocks)), seed)
                for i, v in enumerate(fwd):
                    dest_to_src[v] = i
            else:
                shuffled = seeded_shuffle(list(range(n_roi_blocks)), seed)
                for i, v in enumerate(shuffled):
                    dest_to_src[i] = v

            roi_inv_mask = seeded_invert_mask(n_roi_blocks, seed) if color_invert == 'blocks' else None
            new_img = img.copy()
            for i in range(n_roi_blocks):
                t_idx = dest_to_src[i]
                sx1, sy1, sx2, sy2 = roi_blocks[t_idx]
                dx1, dy1, dx2, dy2 = roi_blocks[i]
                tile = img[sy1:sy2, sx1:sx2]
                if color_invert == 'full' or (roi_inv_mask is not None and roi_inv_mask[i if reverse else t_idx]):
                    tile = cv2.bitwise_not(tile)
                dw_blk, dh_blk = dx2 - dx1, dy2 - dy1
                if reverse:
                    new_img[dy1:dy2, dx1:dx2] = strip_tile_guard_band(tile, dw_blk, dh_blk, guard_band)
                else:
                    new_img[dy1:dy2, dx1:dx2] = pad_tile_guard_band(tile, dw_blk, dh_blk, guard_band, shrink_to_fit=True)

            # Optical marker stamping on encrypt or restoration on decrypt.
            # int(round()): stamp/inpaint pixel zone must equal the descramble
            # grid zone (get_roi_blocks rounds) — truncation desyncs them.
            if not reverse and options.get('optical_markers'):
                rx1, ry1, rx2, ry2 = roi
                if rx1 <= 1.0 and ry1 <= 1.0 and rx2 <= 1.0 and ry2 <= 1.0:
                    rx1, ry1, rx2, ry2 = int(round(rx1 * w)), int(round(ry1 * h)), int(round(rx2 * w)), int(round(ry2 * h))
                placement = options.get('marker_placement', 'outside')
                new_img, optical_payload = stamp_optical_markers(new_img, rx1, ry1, rx2, ry2, placement=placement)
                options['optical_payload'] = optical_payload
            elif reverse and options.get('optical_markers'):
                if options.get('optical_payload'):
                    new_img = restore_optical_markers(new_img, options['optical_payload'])
                elif roi:
                    rx1, ry1, rx2, ry2 = roi
                    if rx1 <= 1.0 and ry1 <= 1.0 and rx2 <= 1.0 and ry2 <= 1.0:
                        rx1, ry1, rx2, ry2 = int(round(rx1 * w)), int(round(ry1 * h)), int(round(rx2 * w)), int(round(ry2 * h))
                    placement = options.get('marker_placement', 'outside')
                    new_img = inpaint_optical_markers(new_img, rx1, ry1, rx2, ry2, placement=placement)

            save_image(output_path, new_img)
        else:
            # Simple full-frame scramble
            dest_to_src = {}
            if reverse:
                fwd = seeded_shuffle(list(range(n_blocks)), seed)
                for i, v in enumerate(fwd):
                    dest_to_src[v] = i
            else:
                shuffled = seeded_shuffle(list(range(n_blocks)), seed)
                for i, v in enumerate(shuffled):
                    dest_to_src[i] = v

            if reverse:
                new_img = img[0:h, 0:w].copy() if _expand_gb else img.copy()
                full_inv_mask = seeded_invert_mask(n_blocks, seed) if color_invert == 'blocks' else None
                for i in range(n_blocks):
                    t_idx = dest_to_src[i]
                    sx1, sy1, sx2, sy2 = enc_blocks[t_idx]
                    dx1, dy1, dx2, dy2 = all_blocks[i]
                    tile = img[sy1:sy2, sx1:sx2]
                    if color_invert == 'full' or (full_inv_mask is not None and full_inv_mask[i]):
                        tile = cv2.bitwise_not(tile)
                    new_img[dy1:dy2, dx1:dx2] = strip_tile_guard_band(
                        tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
            else:
                new_img = np.zeros((enc_h, enc_w, 3), dtype=np.uint8) if _expand_gb else img.copy()
                full_inv_mask = seeded_invert_mask(n_blocks, seed) if color_invert == 'blocks' else None
                for i in range(n_blocks):
                    t_idx = dest_to_src[i]
                    sx1, sy1, sx2, sy2 = all_blocks[t_idx]
                    dx1, dy1, dx2, dy2 = enc_blocks[i]
                    tile = img[sy1:sy2, sx1:sx2]
                    if color_invert == 'full' or (full_inv_mask is not None and full_inv_mask[t_idx]):
                        tile = cv2.bitwise_not(tile)
                    new_img[dy1:dy2, dx1:dx2] = pad_tile_guard_band(
                        tile, dx2 - dx1, dy2 - dy1, guard_band if _expand_gb else 0)
            save_image(output_path, new_img)
    else:
        save_image(output_path, img)
        
    progress_dict[task_id] = 100
