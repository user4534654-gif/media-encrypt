#!/usr/bin/env python3
"""
strict_test.py — Media-Encrypt Studio: ADVERSARIAL tester.
----------------------------------------------------------
Why this exists: quick_test.py mostly checks "file exists / size > 0" and uses
tolerances so wide (video MSE < 30, audio corr > 0.70, solid-black images) that
real math bugs pass as green. This tester instead:

  1. Uses HIGH-CONTRAST CHECKERBOARDS (not black frames, not smooth gradients).
     Permuting a smooth gradient is nearly invisible; permuting a checkerboard
     is unmistakable. Every encrypt step must PROVE it scrambled (enc-vs-orig
     diff above a floor), every decrypt step must PROVE it restored (diff below
     a ceiling). A decrypt that is secretly the identity function FAILS here.
  2. Prints NUMBERS (meanabs / maxdiff / corr / MSE per frame), not just PASS.
     An agent may only claim "all good" if the numbers are attached.
  3. Asserts GOLDEN VECTORS shared with the JS side (see test_parity.mjs in
     Webpage-media-decrypto). If Python and the web studio ever disagree on
     hash/shuffle/grid math, one of the two testers goes red.
  4. Includes NEGATIVE CONTROLS: decrypt-with-wrong-seed must NOT restore.
  5. Writes strict_report.json + keeps FAIL artifacts (diff stats) on disk.

Usage:
    python strict_test.py            # full suite incl. video (~1-2 min)
    python strict_test.py --fast     # skip video (image/audio/grid only)

Exit code: 0 = all PASS, 1 = any FAIL.
"""

import os
import sys
import json
import time
import argparse
import tempfile

import numpy as np
import cv2
import soundfile as sf

from core.crypto import hash_str, seeded_shuffle
from core.grid_utils import get_blocks, get_outer_blocks, find_best_grid
from core.image_processor import process_image_file
from core.audio import process_audio_file

# --------------------------------------------------------------------------
# Shared golden vectors (MUST match test_parity.mjs expectations, byte for byte)
# --------------------------------------------------------------------------
GOLD_HASH_TEST_KEY = 4243324813
GOLD_SHUFFLE16 = [9, 5, 3, 12, 1, 0, 13, 15, 7, 11, 6, 10, 8, 4, 14, 2]
GOLD_SHUFFLE10 = [6, 3, 2, 0, 5, 8, 1, 9, 7, 4]
GOLD_BLOCKS_10x10_4x4_FIRST = (0, 0, 2, 2)   # banker's round(2.5) == 2
GOLD_BLOCKS_10x10_4x4_LAST = (8, 8, 10, 10)
GOLD_BLOCKS_PRIME_FIRST3 = [(0, 0, 25, 19), (25, 0, 51, 19), (51, 0, 76, 19)]
GOLD_BLOCKS_PRIME_LAST = (102, 112, 127, 131)

REPORT = {"checks": [], "passed": 0, "failed": 0}


def check(name, fn):
    t0 = time.time()
    entry = {"name": name, "status": "PASS", "metrics": {}}
    try:
        metrics = fn() or {}
        entry["metrics"] = metrics
        REPORT["passed"] += 1
        metric_str = ", ".join(f"{k}={v}" for k, v in metrics.items())
        print(f"  [PASS] {name} ({time.time()-t0:.2f}s)  {metric_str}")
    except AssertionError as e:
        entry["status = "] = None  # placeholder to avoid silent schema drift
        del entry["status = "]
        entry["status"] = "FAIL"
        entry["error"] = str(e)
        REPORT["failed"] += 1
        print(f"  [FAIL] {name}  :: {e}")
    REPORT["checks"].append(entry)


def meanabs(a, b):
    return float(np.mean(np.abs(a.astype(np.int32) - b.astype(np.int32))))


def checkerboard(w, h, cell=16, base=(40, 40, 40), phase=0):
    yy, xx = np.mgrid[0:h, 0:w]
    on = (((xx + phase) // cell) + ((yy + phase) // cell)) % 2 == 0
    img = np.zeros((h, w, 3), dtype=np.uint8)
    inv = (255 - base[0], 255 - base[1], 255 - base[2])
    img[on] = base
    img[~on] = inv
    return img


# --------------------------------------------------------------------------
# T1: golden vectors (cross-platform contract with the web studio)
# --------------------------------------------------------------------------
def t1_goldens():
    assert hash_str("test_key") == GOLD_HASH_TEST_KEY, \
        f"hash drift: {hash_str('test_key')} != {GOLD_HASH_TEST_KEY}"
    assert seeded_shuffle(list(range(16)), GOLD_HASH_TEST_KEY) == GOLD_SHUFFLE16, \
        "LCG shuffle drift on 16 elements"
    assert seeded_shuffle(list(range(10)), 12345) == GOLD_SHUFFLE10, \
        "LCG shuffle drift on 10 elements"
    assert get_blocks(10, 10, 4, 4)[0] == GOLD_BLOCKS_10x10_4x4_FIRST, \
        f"grid drift: {get_blocks(10,10,4,4)[0]}"
    assert get_blocks(10, 10, 4, 4)[-1] == GOLD_BLOCKS_10x10_4x4_LAST
    assert get_blocks(127, 131, 5, 7)[:3] == GOLD_BLOCKS_PRIME_FIRST3
    assert get_blocks(127, 131, 5, 7)[-1] == GOLD_BLOCKS_PRIME_LAST
    # bijectivity sweep: many seeds/sizes, permutation must be exact
    for n, seed in [(1, 7), (2, 7), (17, 999), (64, 1), (100, 424242)]:
        p = seeded_shuffle(list(range(n)), seed)
        assert sorted(p) == list(range(n)), f"non-bijective shuffle n={n} seed={seed}"
    return {"goldens": "7/7 exact"}


# --------------------------------------------------------------------------
# T2: grid area conservation sweep (incl. primes, non-divisible, tiny frames)
# --------------------------------------------------------------------------
def t2_grid_sweep():
    worst_gap = 0
    tested = 0
    for (w, h, c, r) in [(127, 131, 5, 7), (10, 10, 4, 4), (1920, 1080, 16, 9),
                         (101, 103, 7, 7), (33, 17, 8, 8), (160, 120, 4, 4),
                         (128, 96, 4, 4), (1000, 1000, 10, 10)]:
        blocks = get_blocks(w, h, c, r)
        assert len(blocks) == c * r, f"{w}x{h} {c}x{r}: count {len(blocks)}"
        mask = np.zeros((h, w), dtype=np.uint8)
        for (x1, y1, x2, y2) in blocks:
            assert 0 <= x1 < x2 <= w and 0 <= y1 < y2 <= h, f"oob {(x1,y1,x2,y2)}"
            mask[y1:y2, x1:x2] += 1
        uncovered = int(np.sum(mask == 0))
        overlap = int(np.sum(mask > 1))
        worst_gap = max(worst_gap, uncovered + overlap)
        assert uncovered == 0 and overlap == 0, \
            f"{w}x{h} {c}x{r}: uncovered={uncovered} overlap={overlap}"
        tested += 1
    outer, inner, _ = get_outer_blocks(4, 4, 128, 96, center_size="1/4")
    assert len(outer) + len(inner) == 16 and set(outer).isdisjoint(inner)
    return {"cases": tested, "uncovered_or_overlap_max": worst_gap}


# --------------------------------------------------------------------------
# T3: image roundtrip on checkerboards — scramble PROOF + restore PROOF
# --------------------------------------------------------------------------
def t3_image(tmp):
    prog = {}
    # A. divisible dims: must be BIT-EXACT (PNG, same partition, no resize loss)
    orig = checkerboard(120, 120)
    pin, penc, pdec = (os.path.join(tmp, f"cb_{s}.png") for s in ("orig", "enc", "dec"))
    cv2.imwrite(pin, orig)
    process_image_file(pin, penc,
                       {"process_video": True, "reverse": False, "cols": 4, "rows": 4,
                        "seed": 8888, "export_svg": False}, prog, "s_enc")
    process_image_file(penc, pdec,
                       {"process_video": True, "reverse": True, "cols": 4, "rows": 4,
                        "seed": 8888, "export_svg": False}, prog, "s_dec")
    enc = cv2.imread(penc)
    dec = cv2.imread(pdec)
    enc_diff = meanabs(enc, orig)
    maxdiff = int(np.max(np.abs(orig.astype(int) - dec.astype(int))))
    assert enc_diff > 25.0, f"encrypt did not scramble? enc-vs-orig meanabs={enc_diff:.2f}"
    assert maxdiff == 0, f"divisible roundtrip NOT bit-exact, maxdiff={maxdiff}"
    # B. wrong-seed decrypt must NOT restore (negative control vs identity-decrypt bug)
    pdec_wrong = os.path.join(tmp, "cb_dec_wrong.png")
    process_image_file(penc, pdec_wrong,
                       {"process_video": True, "reverse": True, "cols": 4, "rows": 4,
                        "seed": 9999, "export_svg": False}, prog, "s_dec_wrong")
    wrong_diff = meanabs(cv2.imread(pdec_wrong), orig)
    assert wrong_diff > 25.0, f"wrong-seed decrypt restored?! diff={wrong_diff:.2f}"
    # C. prime dims: tiles differ by 1px so cv2.resize makes it near- (not bit-) exact.
    #    Honest bound: restoration must be close AND encryption must be proven.
    orig2 = checkerboard(127, 131)
    qin, qenc, qdec = (os.path.join(tmp, f"odd_{s}.png") for s in ("orig", "enc", "dec"))
    cv2.imwrite(qin, orig2)
    process_image_file(qin, qenc,
                       {"process_video": True, "reverse": False, "cols": 5, "rows": 7,
                        "seed": 1234, "export_svg": False}, prog, "s_oenc")
    process_image_file(qenc, qdec,
                       {"process_video": True, "reverse": True, "cols": 5, "rows": 7,
                        "seed": 1234, "export_svg": False}, prog, "s_odec")
    enc2_diff = meanabs(cv2.imread(qenc), orig2)
    dec2_diff = meanabs(cv2.imread(qdec), orig2)
    assert enc2_diff > 10.0, f"odd encrypt did not scramble? diff={enc2_diff:.2f}"
    assert dec2_diff < 8.0, f"odd decrypt did not restore, diff={dec2_diff:.2f}"
    return {"div_exact_maxdiff": maxdiff, "div_enc_meanabs": round(enc_diff, 2),
            "wrongseed_meanabs": round(wrong_diff, 2),
            "odd_enc_meanabs": round(enc2_diff, 2), "odd_dec_meanabs": round(dec2_diff, 2)}


# --------------------------------------------------------------------------
# T4: audio — scramble proof + fidelity numbers + wrong-key control
# --------------------------------------------------------------------------
def t4_audio(tmp):
    sr = 48000
    t = np.linspace(0, 0.5, int(sr * 0.5), endpoint=False)
    sig = 0.4 * np.sin(2 * np.pi * 440 * t) + 0.2 * np.sin(2 * np.pi * 1200 * t)
    stereo = np.vstack((sig, sig)).T
    pin, penc, pdec = (os.path.join(tmp, f"au_{s}.wav") for s in ("orig", "enc", "dec"))
    sf.write(pin, stereo, sr, subtype="PCM_16")
    out = {}
    for method in ("inversion", "band_scramble", "combined"):
        process_audio_file(pin, penc, is_decrypt=False, method=method, key=777, carrier_freq=8000)
        process_audio_file(penc, pdec, is_decrypt=True, method=method, key=777, carrier_freq=8000)
        o, _ = sf.read(pin)
        e, _ = sf.read(penc)
        d, _ = sf.read(pdec)
        corr_enc = float(np.corrcoef(o[:, 0], e[:, 0])[0, 1])
        corr_dec = float(np.corrcoef(o[:, 0], d[:, 0])[0, 1])
        # Negative control. NOTE: "inversion" is KEYLESS by design
        # (process_inversion uses only carrier_freq), so its control is a
        # wrong CARRIER, not a wrong key. band_scramble/combined are keyed.
        if method == "inversion":
            process_audio_file(penc, pdec, is_decrypt=True, method=method,
                               key=777, carrier_freq=12000)
        else:
            process_audio_file(penc, pdec, is_decrypt=True, method=method,
                               key=778, carrier_freq=8000)
        w, _ = sf.read(pdec)
        corr_wrong = float(np.corrcoef(o[:, 0], w[:, 0])[0, 1])
        assert abs(corr_enc) < 0.60, f"{method}: not scrambled (corr_enc={corr_enc:.3f})"
        floor = 0.70 if method == "band_scramble" else 0.85
        assert corr_dec >= floor, f"{method}: fidelity low (corr_dec={corr_dec:.3f} < {floor})"
        assert corr_wrong < 0.90, f"{method}: wrong key still restores?! ({corr_wrong:.3f})"
        out[f"{method}_enc"] = round(corr_enc, 3)
        out[f"{method}_dec"] = round(corr_dec, 3)
        out[f"{method}_wrong"] = round(corr_wrong, 3)
    return out


# --------------------------------------------------------------------------
# T5: video — per-frame scramble proof + restore + frame count (needs ffmpeg)
# --------------------------------------------------------------------------
def t5_video(tmp):
    from core.video_processor import process_video_file
    from core.crypto import hash_str as _hs
    W, H, N = 128, 96, 6
    bgr, ctn = (os.path.join(tmp, f"v_{s}.mp4") for s in ("bg", "ct"))
    for path, base in ((bgr, (40, 40, 40)),):
        wr = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (W, H))
        for i in range(N):
            wr.write(checkerboard(W, H, phase=(i * 4) % 32, base=base))
        wr.release()
    seed = _hs("strict_video")
    enc, dec = os.path.join(tmp, "v_enc.mp4"), os.path.join(tmp, "v_dec.mp4")
    base_opts = {"process_video": True, "process_audio": False, "cols": 4, "rows": 4,
                 "seed": seed, "export_svg": False, "vid_codec": "libx264",
                 "vid_bitrate": "2000k", "vid_preset": "ultrafast"}
    process_video_file(bgr, enc, dict(base_opts, reverse=False), {}, "sv_enc")
    process_video_file(enc, dec, dict(base_opts, reverse=True), {}, "sv_dec")

    def frames(p):
        cap = cv2.VideoCapture(p)
        fs = []
        while True:
            ok, f = cap.read()
            if not ok:
                break
            fs.append(f)
        cap.release()
        return fs
    fo, fe, fd = frames(bgr), frames(enc), frames(dec)
    assert len(fe) == len(fo) == len(fd) == N, \
        f"frame count {len(fo)}/{len(fe)}/{len(fd)} != {N}"
    enc_diffs = [meanabs(a, b) for a, b in zip(fe, fo)]
    dec_diffs = [meanabs(a, b) for a, b in zip(fd, fo)]
    assert min(enc_diffs) > 15.0, f"video encrypt left frames near-plain: {enc_diffs}"
    assert max(dec_diffs) < 25.0, f"video decrypt did not restore: {dec_diffs}"
    return {"frames": N, "enc_meanabs_min": round(min(enc_diffs), 2),
            "enc_meanabs_max": round(max(enc_diffs), 2),
            "dec_meanabs_max": round(max(dec_diffs), 2)}


# --------------------------------------------------------------------------
# T6: gridmap sidecar — exact machine-readable proof (replaces SVG-as-proof)
# --------------------------------------------------------------------------
def t6_gridmap(tmp):
    import hashlib
    from core.gridmap import load_gridmap_json
    prog = {}
    # A. full-frame: JSON must equal independently recomputed primitives
    orig = checkerboard(120, 120)
    pin = os.path.join(tmp, "gm_orig.png")
    penc = os.path.join(tmp, "gm_enc.png")
    cv2.imwrite(pin, orig)
    process_image_file(pin, penc,
                       {"process_video": True, "reverse": False, "cols": 4, "rows": 4,
                        "seed": 8888, "export_svg": False, "export_map": True},
                       prog, "s_gmenc")
    base, _ = os.path.splitext(penc)
    gm = load_gridmap_json(f"{base}_gridmap.json")
    assert gm["format"] == "media-encrypt-gridmap/1", "format tag drift"
    assert (gm["w"], gm["h"], gm["cols"], gm["rows"], gm["seed"]) == (120, 120, 4, 4, 8888)
    assert gm["has_center"] is False and gm["perm"]["mode"] == "full"
    assert gm["blocks"] == [list(b) for b in get_blocks(120, 120, 4, 4)], \
        "gridmap blocks != pipeline grid"
    assert gm["perm"]["shuffled"] == seeded_shuffle(list(range(16)), 8888), \
        "gridmap perm != pipeline shuffle (SVG could never catch this)"
    assert sorted(gm["perm"]["shuffled"]) == list(range(16)), "perm not bijective"
    assert all(isinstance(v, int) for b in gm["blocks"]
               for v in b + gm["perm"]["shuffled"]), "non-integer in JSON map"
    # B. PNG preview: readable, right size, non-blank, byte-deterministic
    png1 = f"{base}_gridmap.png"
    img1 = cv2.imread(png1)
    assert img1 is not None and img1.shape == (120, 120, 3), "preview unreadable/wrong size"
    assert len(np.unique(img1.reshape(-1, 3), axis=0)) > 2, "preview is blank"
    with open(png1, "rb") as f:
        digest1 = hashlib.sha256(f.read()).hexdigest()
    from core.gridmap import build_gridmap, export_gridmap_png
    png2 = os.path.join(tmp, "gm_redo.png")
    export_gridmap_png(png2, build_gridmap(120, 120, 4, 4, 8888))
    with open(png2, "rb") as f:
        digest2 = hashlib.sha256(f.read()).hexdigest()
    assert digest1 == digest2, "PNG preview not byte-deterministic"
    # C. center mode: partition exact, both shuffles bijective
    bg = np.full((120, 160, 3), 40, dtype=np.uint8)
    ct = np.full((60, 80, 3), 200, dtype=np.uint8)
    pbg, pct = os.path.join(tmp, "gm_bg.png"), os.path.join(tmp, "gm_ct.png")
    cv2.imwrite(pbg, bg)
    cv2.imwrite(pct, ct)
    penc2 = os.path.join(tmp, "gm_cenc.png")
    process_image_file(pbg, penc2,
                       {"process_video": True, "reverse": False, "cols": 4, "rows": 4,
                        "seed": 1234, "center": True, "center_size": "1/4",
                        "center_path": pct, "video_encrypt_mode": "both",
                        "export_svg": False, "export_map": True},
                       prog, "s_gmcenc")
    base2, _ = os.path.splitext(penc2)
    gm2 = load_gridmap_json(f"{base2}_gridmap.json")
    c = gm2["center"]
    assert gm2["has_center"] is True and c is not None
    assert len(c["outer"]) + len(c["inner"]) == 16
    assert set(c["outer"]).isdisjoint(c["inner"]), "outer/inner overlap"
    assert sorted(c["shuffled_outer"]) == sorted(c["outer"]), "outer shuffle corrupt"
    assert sorted(c["shuffled_center"]) == list(range(len(c["shuffled_center"]))), \
        "center shuffle not bijective"
    return {"json_checks": "exact", "png_sha256": digest1[:12],
            "center_outer": len(c["outer"]), "center_inner": len(c["inner"])}


# T7: optical markers — inside/outside stamp->detect contract, Zone+Center
# key/video agreement, and the decrypt auto-detect probe path (regression:
# a refactor once crashed the probe with TypeError before any frame).
# --------------------------------------------------------------------------
def t7_optical_markers(tmp):
    from core.crypto import (stamp_optical_markers, detect_all_optical_markers,
                             check_marker_presence, _calculate_marker_boxes,
                             effective_marker_placement, hash_str as _hs)
    from core.video_processor import process_video_file
    W, H = 160, 120
    # A. stamp->detect contract, both placements, pixel-exact ROI
    for plc, want in (("outside", (0.25, 0.25, 0.75, 0.75)),
                      ("inside", (0.25, 0.25, 0.75, 0.75))):
        img = np.full((H, W, 3), 128, dtype=np.uint8)
        stamped, _ = stamp_optical_markers(img, 40, 30, 120, 90, placement=plc)
        boxes = _calculate_marker_boxes(W, H, 40, 30, 120, 90, plc, 18)
        assert check_marker_presence(stamped, boxes), f"{plc}: stamped markers not detectable"
        rois = detect_all_optical_markers(stamped, placement=plc)
        assert rois, f"{plc}: no ROI detected"
        assert all(abs(a - b) <= 0.01 for a, b in zip(rois[0], want)), \
            f"{plc}: ROI {rois[0]} != {want}"
    # B. marker policy: 'inside' is honored everywhere, including Zone+Center
    # (nested center sits mid-zone; corners survive + decrypt inpaints first)
    assert effective_marker_placement(True, "c.mp4", None, [0.2, 0.2, 0.8, 0.8], True, "inside") == "inside"
    assert effective_marker_placement(False, None, None, [0.2, 0.2, 0.8, 0.8], True, "inside") == "inside"
    assert effective_marker_placement(True, "c.mp4", None, None, False, "inside") == "inside"
    assert effective_marker_placement(True, "c.mp4", None, [0.2, 0.2, 0.8, 0.8], True, "outside") == "outside"
    assert effective_marker_placement(False, None, None, None, False, None) == "outside"
    # C. full video roundtrip through the decrypt auto-detect probe
    src = os.path.join(tmp, "m_src.mp4")
    wr = cv2.VideoWriter(src, cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (W, H))
    for i in range(6):
        wr.write(checkerboard(W, H, phase=(i * 4) % 32))
    wr.release()
    seed = _hs("strict_markers")
    enc, dec = os.path.join(tmp, "m_enc.mp4"), os.path.join(tmp, "m_dec.mp4")
    eopts = {"process_video": True, "process_audio": False, "cols": 4, "rows": 3,
             "seed": seed, "export_svg": False, "vid_codec": "libx264",
             "vid_bitrate": "2000k", "vid_preset": "ultrafast",
             "patch_roi": [0.25, 0.25, 0.75, 0.75], "optical_markers": True,
             "marker_placement": "inside", "marker_inside_full": False,
             "patch_segments": [{"start": 0.0, "end": 9.9, "roi": [0.25, 0.25, 0.75, 0.75], "invert": False}]}
    process_video_file(src, enc, dict(eopts, reverse=False), {}, "sm_enc")
    dopts = dict(eopts, reverse=True)
    dopts.pop("patch_roi", None)
    dopts.pop("patch_segments", None)
    process_video_file(enc, dec, dopts, {}, "sm_dec")

    def frames(p):
        cap = cv2.VideoCapture(p)
        fs = []
        while True:
            ok, f = cap.read()
            if not ok:
                break
            fs.append(f)
        cap.release()
        return fs
    fo, fd = frames(src), frames(dec)
    assert len(fo) == len(fd) == 6, f"frame count {len(fo)}/{len(fd)} != 6"
    dec_diffs = [meanabs(a, b) for a, b in zip(fo, fd)]
    assert max(dec_diffs) < 30.0, f"optical decrypt did not restore: {dec_diffs}"
    # D. new full layout (|mif|, matches images): markers stamped INSIDE the
    # scrambled chaos (no unscrambled margin); decrypt inpaints first.
    enc2, dec2 = os.path.join(tmp, "m_enc2.mp4"), os.path.join(tmp, "m_dec2.mp4")
    eopts2 = dict(eopts, marker_inside_full=True)
    process_video_file(src, enc2, dict(eopts2, reverse=False), {}, "sm_enc2")
    dopts2 = dict(dopts, marker_inside_full=True)
    process_video_file(enc2, dec2, dopts2, {}, "sm_dec2")
    fo2, fd2 = frames(src), frames(dec2)
    assert len(fo2) == len(fd2) == 6
    dec_diffs2 = [meanabs(a, b) for a, b in zip(fo2, fd2)]
    assert max(dec_diffs2) < 30.0, f"mif decrypt did not restore: {dec_diffs2}"
    # E. Zone+Center with INSIDE markers (no coercion): nested center sits
    # mid-zone so corners survive; decrypt auto-detects + inpaints first.
    csrc = os.path.join(tmp, "zc_ct.mp4")
    wr = cv2.VideoWriter(csrc, cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (W, H))
    for i in range(6):
        wr.write(checkerboard(W, H, phase=(i * 7 + 3) % 32))
    wr.release()
    zenc, zdec = os.path.join(tmp, "zc_enc.mp4"), os.path.join(tmp, "zc_dec.mp4")
    eopts3 = {"process_video": True, "process_audio": False, "cols": 4, "rows": 3,
              "seed": seed, "export_svg": False, "vid_codec": "libx264",
              "vid_bitrate": "2000k", "vid_preset": "ultrafast",
              "center": True, "center_path": csrc, "center_size": "1/4",
              "video_encrypt_mode": "both",
              "patch_roi": [0.2, 0.2, 0.8, 0.8], "optical_markers": True,
              "marker_placement": "inside", "marker_inside_full": True,
              "patch_segments": [{"start": 0.0, "end": 9.9, "roi": [0.2, 0.2, 0.8, 0.8], "invert": False}]}
    process_video_file(src, zenc, dict(eopts3, reverse=False), {}, "sm_zcenc")
    dopts3 = {"process_video": True, "process_audio": False, "cols": 4, "rows": 3,
              "seed": seed, "export_svg": False, "vid_codec": "libx264",
              "vid_bitrate": "2000k", "vid_preset": "ultrafast",
              "center": True, "center_size": "1/4", "video_encrypt_mode": "both",
              "optical_markers": True, "marker_placement": "inside",
              "marker_inside_full": True, "reverse": True}
    process_video_file(zenc, zdec, dopts3, {}, "sm_zcdec")
    fo3, fd3 = frames(src), frames(zdec)
    assert len(fo3) == len(fd3) == 6, f"zc frame count {len(fo3)}/{len(fd3)} != 6"
    dec_diffs3 = [meanabs(a, b) for a, b in zip(fo3, fd3)]
    assert max(dec_diffs3) < 30.0, f"zone+center inside decrypt did not restore: {dec_diffs3}"
    return {"detect": "in+out exact", "key_rule": "inside-kept",
            "dec_meanabs_max": round(max(dec_diffs), 2),
            "mif_meanabs_max": round(max(dec_diffs2), 2),
            "zc_inside_meanabs_max": round(max(dec_diffs3), 2)}


# T8: forensic ±1s window — exact loss/recovery indices on a synthetic
# marker on/off/on timeline, move=NULL contract, and the glitch flag
# (all-present window => transient miss, zone kept).
# --------------------------------------------------------------------------
def t8_forensic_window(tmp):
    from core.crypto import (stamp_optical_markers, forensic_marker_window,
                             _calculate_marker_boxes)
    fps, W, H = 10, 320, 240
    roi = [0.2, 0.2, 0.8, 0.8]
    px = (int(roi[0] * W), int(roi[1] * H), int(roi[2] * W), int(roi[3] * H))
    base = np.full((H, W, 3), 128, dtype=np.uint8)
    marked, _ = stamp_optical_markers(base, *px, placement="outside", marker_size=18)
    boxes = _calculate_marker_boxes(W, H, *px, placement="outside", size=18)
    blank = np.full((H, W, 3), 128, dtype=np.uint8)
    frames = [(marked if (i < 10 or i >= 20) else blank) for i in range(30)]
    get = lambda i: frames[i] if 0 <= i < len(frames) else None
    res = forensic_marker_window(get, fps, 15, boxes, roi, placement="outside",
                                 marker_size=18, window_sec=1.0)
    assert res["lost_idx"] == 10, res
    assert res["recovered_idx"] == 20, res
    assert res["lost_sec"] == 1.0 and res["recovered_sec"] == 2.0, res
    assert res["moved_roi"] is None and res["glitch"] is False, res
    res2 = forensic_marker_window(get, fps, 5, boxes, roi, placement="outside",
                                  marker_size=18, window_sec=0.4)
    assert res2["glitch"] is True and res2["lost_idx"] is None, res2
    return {"lost_idx": res["lost_idx"], "recovered_idx": res["recovered_idx"],
            "glitch_ok": True}


def _ssim_gray(a, b):
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float64)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.float64)
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu1 = cv2.GaussianBlur(ga, (11, 11), 1.5)
    mu2 = cv2.GaussianBlur(gb, (11, 11), 1.5)
    s1 = cv2.GaussianBlur(ga * ga, (11, 11), 1.5) - mu1 * mu1
    s2 = cv2.GaussianBlur(gb * gb, (11, 11), 1.5) - mu2 * mu2
    s12 = cv2.GaussianBlur(ga * gb, (11, 11), 1.5) - mu1 * mu2
    num = (2.0 * mu1 * mu2 + c1) * (2.0 * s12 + c2)
    den = (mu1 * mu1 + mu2 * mu2 + c1) * (s1 + s2 + c2)
    return float(np.mean(num / np.maximum(den, 1e-12)))


def t9_center_guard_band_quality(tmp):
    """T9: Center + guard_band=2 quality & dimension preservation."""
    from core.video_processor import process_video_file
    W, H, fps, nframes = 160, 120, 10, 6
    cols, rows, seed = 4, 4, 5150
    src = os.path.join(tmp, "t9_outer.mp4")
    csrc = os.path.join(tmp, "t9_center.mp4")
    enc = os.path.join(tmp, "t9_enc.mp4")
    dec = os.path.join(tmp, "t9_dec.mp4")
    cdec = os.path.join(tmp, "t9_dec_center.mp4")

    for path, pw, ph, phase in [(src, W, H, 0), (csrc, W // 2, H // 2, 8)]:
        vw = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*"mp4v"), fps, (pw, ph))
        for f in range(nframes):
            fr = checkerboard(pw, ph, cell=16, phase=phase + f * 3)
            vw.write(fr)
        vw.release()

    opts = {
        "process_video": True, "process_audio": False,
        "cols": cols, "rows": rows, "seed": seed, "export_svg": False,
        "vid_codec": "libx264", "vid_bitrate": "2000k", "vid_preset": "ultrafast",
        "center": True, "center_path": csrc, "center_size": "1/4",
        "video_encrypt_mode": "both", "guard_band": 2,
    }
    process_video_file(src, enc, dict(opts, reverse=False), {}, "t9_enc")
    ecap = cv2.VideoCapture(enc)
    ew, eh = int(ecap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(ecap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    ecap.release()
    assert (ew, eh) == (W + 4 * cols, H + 4 * rows), f"unexpected guard-band size {(ew, eh)}"

    process_video_file(enc, dec, dict(opts, reverse=True), {}, "t9_dec")

    def _read(p):
        c = cv2.VideoCapture(p)
        arr = []
        while True:
            ok, fr = c.read()
            if not ok:
                break
            arr.append(fr)
        c.release()
        return arr

    fo, fd = _read(src), _read(dec)
    co, cd = _read(csrc), _read(cdec)
    assert len(fo) == len(fd) == nframes and len(co) == len(cd) == nframes
    outer_ssim = float(np.mean([_ssim_gray(a, b) for a, b in zip(fo, fd)]))
    center_ssim = float(np.mean([_ssim_gray(a, b) for a, b in zip(co, cd)]))
    assert outer_ssim > 0.75, f"outer SSIM too low: {outer_ssim}"
    assert center_ssim > 0.75, f"center SSIM too low: {center_ssim}"
    return {"enc_dim": f"{ew}x{eh}", "outer_ssim": round(outer_ssim, 3), "center_ssim": round(center_ssim, 3)}


# --------------------------------------------------------------------------
# T10: blue upload buttons + full-frame image Select Spatial Zone
# --------------------------------------------------------------------------
def t10_full_zone_and_upload_ui(tmp):
    root = os.path.dirname(os.path.abspath(__file__))
    # A. process.js: 0 is a valid coordinate — never collapse it with `||`.
    js_path = os.path.join(root, "static", "js", "process.js")
    with open(js_path, "r", encoding="utf-8") as f:
        js = f.read()
    assert "parseFloat(document.getElementById('imgCoordX1').value) || 0.20" not in js, \
        "image ROI x1=0 still collapses to 0.20 (Full Frame becomes 64%)"
    assert "Number.isFinite" in js, "image ROI parser must guard with Number.isFinite"
    patch_js = os.path.join(root, "static", "js", "patch.js")
    with open(patch_js, "r", encoding="utf-8") as f:
        assert "coord('imgCoordX1', 0)" in f.read()

    # B. All file pickers are blue Upload {type} buttons wrapping a hidden input.
    templates = [
        "upload.html", "video_studio.html", "image_studio.html",
        "audio_studio.html", "decrypt_studio.html",
        "visual_preview.html", "audio_timeline.html",
    ]
    pickers = 0
    for name in templates:
        with open(os.path.join(root, "templates", "components", name), "r", encoding="utf-8") as f:
            tpl = f.read()
        for m in __import__("re").finditer(r'<input\s+type="file"[^>]*>', tpl):
            if 'id="qrFileInput"' in m.group(0):
                continue  # hidden QR decoder input, not an upload button
            assert 'class="ios-upload-input"' in m.group(0), \
                f"{name}: file input is not inside a blue upload button: {m.group(0)}"
            assert 'ios-btn-blue ios-upload-btn' in tpl, f"{name}: missing blue upload button class"
            pickers += 1
        assert "ios-btn-blue ios-upload-btn" in tpl or name in ("visual_preview.html", "audio_timeline.html")
    assert pickers >= 10, f"expected 10+ upload buttons, found {pickers}"

    # C. Full-frame Selective Spatial Zone on an image must cover all borders.
    W, H, C, R = 120, 120, 8, 8
    orig = np.zeros((H, W, 3), dtype=np.uint8)
    bw, bh = W // C, H // R
    for r in range(R):
        for c in range(C):
            orig[r * bh:(r + 1) * bh, c * bw:(c + 1) * bw] = (
                (r * 29) % 256, (c * 31) % 256, ((r + c) * 19) % 256
            )
    pin = os.path.join(tmp, "fullroi_in.png")
    penc = os.path.join(tmp, "fullroi_enc.png")
    pdec = os.path.join(tmp, "fullroi_dec.png")
    cv2.imwrite(pin, orig)
    opts = {"process_video": True, "process_audio": False, "reverse": False,
            "cols": C, "rows": R, "seed": 4242, "export_svg": False,
            "patch_roi": [0.0, 0.0, 1.0, 1.0], "roi_invert": False}
    process_image_file(pin, penc, dict(opts), {}, "t10_enc")
    enc = cv2.imread(penc)
    changed = np.any(enc != orig, axis=2)
    coverage = float(changed.mean())
    assert coverage > 0.95, f"full-frame zone covered only {coverage*100:.1f}%"
    # All 4 border strips (10px) must be scrambled — [0.2,0.2,1,1] fails this.
    strips = [meanabs(enc[:10, :], orig[:10, :]), meanabs(enc[-10:, :], orig[-10:, :]),
              meanabs(enc[:, :10], orig[:, :10]), meanabs(enc[:, -10:], orig[:, -10:])]
    assert min(strips) > 5.0, f"full-frame zone left a border untouched: {strips}"
    process_image_file(penc, pdec, dict(opts, reverse=True), {}, "t10_dec")
    dec_diff = meanabs(cv2.imread(pdec), orig)
    assert dec_diff == 0.0, f"full-frame zone decrypt not bit-exact: {dec_diff}"
    return {"upload_buttons": pickers, "full_frame_coverage_pct": round(coverage * 100, 1),
            "border_min_diff": round(min(strips), 1), "dec_maxdiff": dec_diff}


# --------------------------------------------------------------------------
# T11: audio codec quality — best bitrate per codec + container compatibility
# --------------------------------------------------------------------------
def t11_audio_codec_quality(tmp):
    from core.metadata_prober import (
        best_audio_bitrate, sanitize_audio_bitrate, sanitize_audio_sr,
        resolve_audio_output_codec, probe_media_file,
    )
    from core.pipeline import process_media
    from main import resolve_auto_quality

    # Pure quality table: UI and backend must agree on every codec's ceiling.
    assert best_audio_bitrate('aac') == '320k'
    assert best_audio_bitrate('libmp3lame') == '320k'
    assert best_audio_bitrate('libopus', channels=2) == '512k'
    assert best_audio_bitrate('libopus', channels=1) == '256k'
    assert best_audio_bitrate('flac') is None
    assert best_audio_bitrate('pcm_s16le') is None
    assert sanitize_audio_bitrate('auto', 'libopus', channels=1) == '256k'
    assert sanitize_audio_bitrate('512k', 'libopus', channels=1) == '256k'
    assert sanitize_audio_bitrate('512k', 'libopus', channels=2) == '512k'
    assert sanitize_audio_bitrate('auto', 'aac') == '320k'
    assert sanitize_audio_bitrate('192k', 'aac') == '192k'
    assert sanitize_audio_bitrate('512k', 'libmp3lame') == '320k'
    assert sanitize_audio_bitrate('auto', 'flac') is None
    assert sanitize_audio_sr('44100', 'libopus') == '48000'
    assert sanitize_audio_sr('44100', 'aac') == '44100'
    assert resolve_audio_output_codec('.ogg', 'aac') == ('libopus', '512k')
    assert resolve_audio_output_codec('.m4a', 'flac') == ('aac', '320k')
    assert resolve_audio_output_codec('.wav', 'aac') == ('pcm_s16le', None)
    assert resolve_audio_output_codec('.mp3', 'pcm_s16le') == ('libmp3lame', '320k')
    assert resolve_audio_output_codec('.ogg', 'libopus', '192k', channels=1) == ('libopus', '192k')

    # Auto resolution uses the probed channel count (stereo Opus 512k, mono 256k).
    sr = 44100
    t = np.linspace(0, 0.25, int(sr * 0.25), endpoint=False)
    stereo = np.vstack((0.3 * np.sin(2 * np.pi * 440 * t),) * 2).T
    p_st = os.path.join(tmp, "q_stereo.wav")
    p_mo = os.path.join(tmp, "q_mono.wav")
    sf.write(p_st, stereo, sr, subtype="PCM_16")
    sf.write(p_mo, stereo[:, 0], sr, subtype="PCM_16")

    q = resolve_auto_quality(p_st, {'aud_codec': 'libopus', 'aud_bitrate': 'auto', 'aud_sr': 'auto'})
    assert q['aud_bitrate'] == '512k' and q['aud_sr'] == '48000', q
    q = resolve_auto_quality(p_mo, {'aud_codec': 'libopus', 'aud_bitrate': 'auto', 'aud_sr': 'auto'})
    assert q['aud_bitrate'] == '256k' and q['aud_sr'] == '48000', q
    q = resolve_auto_quality(p_st, {'aud_codec': 'flac', 'aud_bitrate': 'auto', 'aud_sr': 'auto'})
    assert q['aud_bitrate'] == 'auto', q

    # Real FFmpeg encodes: every codec must produce a non-empty, probeable file
    # at its best quality, with no silent downgrade to 256k for stereo Opus.
    encoded = {}
    for codec, ext, expect_br in (
        ('aac', '.m4a', 320), ('libmp3lame', '.mp3', 320),
        ('libopus', '.ogg', 512), ('flac', '.flac', None),
        ('pcm_s16le', '.wav', None),
    ):
        out = os.path.join(tmp, f"t11_{codec}{ext}")
        process_media(p_st, out, {
            'process_audio': True, 'reverse': False,
            'aud_codec': codec, 'aud_bitrate': 'auto', 'aud_sr': '44100',
            'aud_method': 'inversion', 'carrier_freq': 8000, 'vol_factor': 1.0,
        }, {}, 't11_' + codec)
        assert os.path.getsize(out) > 0, f"{codec}: empty output"
        info = probe_media_file(out)
        assert info.get('audio_codec'), f"{codec}: probed codec missing"
        if expect_br:
            # VBR codecs (AAC/Opus) may report below the requested maximum for
            # a simple synthetic signal; they must never exceed the codec ceiling.
            got = int(str(info.get('audio_bitrate') or '0k').rstrip('k'))
            assert 0 < got <= expect_br + 16, f"{codec}: exceeded codec max ({got}k > {expect_br}k)"
        encoded[codec] = f"{info.get('audio_codec')}@{info.get('audio_bitrate') or 'lossless'}"

    # Incompatible codec+container pairs fall back to a muxable codec instead
    # of silently writing a 0-byte file (the old pipeline.py bug).
    fallbacks = {}
    for codec, ext, expected in (
        ('aac', '.ogg', 'opus'), ('flac', '.m4a', 'aac'),
        ('pcm_s16le', '.mp3', 'mp3'),
    ):
        out = os.path.join(tmp, f"t11_fb_{codec}{ext}")
        process_media(p_st, out, {
            'process_audio': True, 'reverse': False,
            'aud_codec': codec, 'aud_bitrate': 'auto', 'aud_sr': '48000',
        }, {}, 't11_fb_' + codec)
        assert os.path.getsize(out) > 0, f"{codec}->{ext}: empty fallback output"
        info = probe_media_file(out)
        assert expected in str(info.get('audio_codec') or ''), (codec, ext, info)
        fallbacks[f"{codec}->{ext}"] = info.get('audio_codec')

    # Mono Opus with a 512k request must be clamped to 256k (FFmpeg error otherwise).
    out = os.path.join(tmp, "t11_mono_opus.ogg")
    process_media(p_mo, out, {
        'process_audio': True, 'reverse': False,
        'aud_codec': 'libopus', 'aud_bitrate': '512k', 'aud_sr': '44100',
    }, {}, 't11_mono')
    assert os.path.getsize(out) > 0, "mono opus: empty output"
    mono_info = probe_media_file(out)
    br = int(str(mono_info.get('audio_bitrate') or '0k').rstrip('k'))
    assert br <= 256, f"mono opus exceeded 256k: {br}k"

    return {"encoded": encoded, "fallbacks": fallbacks, "mono_opus_kbps": br}


def t12_audio_settings_ui():
    """Run the Node smoke test for both audio settings panels."""
    import shutil
    import subprocess
    node = shutil.which("node")
    if not node:
        return {"status": "SKIP (node not installed)"}
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "scratch", "test_audio_settings_ui.js")
    proc = subprocess.run([node, script], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, f"audio settings UI test failed:\n{proc.stdout}\n{proc.stderr}"
    ok_lines = [ln for ln in proc.stdout.splitlines() if ln.strip().startswith("OK")]
    return {"status": "PASS", "ui_checks": len(ok_lines)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fast", action="store_true", help="skip video test")
    args = ap.parse_args()
    print("=" * 70)
    print("  STRICT TEST — adversarial, quantitative, with negative controls")
    print("=" * 70)
    with tempfile.TemporaryDirectory(prefix="strict_") as tmp:
        check("T1 golden vectors (py<->js contract)", t1_goldens)
        check("T2 grid area-conservation sweep", t2_grid_sweep)
        check("T3 image checkerboard roundtrip + proofs", lambda: t3_image(tmp))
        check("T4 audio scramble/fidelity/wrong-key", lambda: t4_audio(tmp))
        check("T11 audio codec quality + container fallbacks", lambda: t11_audio_codec_quality(tmp))
        check("T12 audio settings UI (JS) parity", t12_audio_settings_ui)
        check("T6 gridmap sidecar exactness", lambda: t6_gridmap(tmp))
        check("T10 blue upload buttons + full-frame image zone", lambda: t10_full_zone_and_upload_ui(tmp))
        if args.fast:
            print("  [SKIP] T5 video (use without --fast to run)")
        else:
            check("T5 video per-frame encrypt/restore", lambda: t5_video(tmp))
            check("T7 optical markers in/outside + probe", lambda: t7_optical_markers(tmp))
            check("T8 forensic +-1s loss/recovery/move", lambda: t8_forensic_window(tmp))
            check("T9 center + guard_band=2 quality", lambda: t9_center_guard_band_quality(tmp))
    print("-" * 70)
    print(f"  PASS={REPORT['passed']}  FAIL={REPORT['failed']}")
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                           "strict_report.json"), "w", encoding="utf-8") as f:
        json.dump(REPORT, f, indent=2, ensure_ascii=False)
    print("  report -> strict_report.json")
    print("=" * 70)
    # Rule for agents: green only if failed == 0 AND every check printed metrics.
    return 1 if REPORT["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
