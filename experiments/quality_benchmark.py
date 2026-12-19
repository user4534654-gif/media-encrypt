#!/usr/bin/env python3
"""Visual & quantitative quality benchmark for encrypt -> decrypt pipelines.

Measures PSNR, SSIM, Sharpness retention (Laplacian variance ratio), and
Seam Energy Ratio across:
  - Full-frame vs Center (both outer + center restored streams)
  - guard_band=0 vs guard_band=2 vs guard_band=4 vs grid_align=16
  - Simulated messenger/platform re-encoding (CRF 23 with default deblocking)

Saves a side-by-side visual comparison PNG so you can inspect blur vs noise.

Usage:
  python experiments/quality_benchmark.py
  python experiments/quality_benchmark.py --out experiments/quality_comparison.png
"""
import argparse
import os
import subprocess
import sys
import tempfile

import cv2
import imageio_ffmpeg
import numpy as np

PROJ = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, PROJ)

from core.grid_utils import get_blocks  # noqa: E402
from core.video_processor import process_video_file  # noqa: E402


def compute_psnr(a, b):
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    if mse < 1e-10:
        return 99.0
    return 10.0 * np.log10((255.0 ** 2) / mse)


def compute_ssim(a, b):
    """Mean luminance SSIM (Wang et al. 2004) implemented in OpenCV/NumPy."""
    ga = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY).astype(np.float64)
    gb = cv2.cvtColor(b, cv2.COLOR_BGR2GRAY).astype(np.float64)
    c1 = (0.01 * 255) ** 2
    c2 = (0.03 * 255) ** 2
    mu1 = cv2.GaussianBlur(ga, (11, 11), 1.5)
    mu2 = cv2.GaussianBlur(gb, (11, 11), 1.5)
    mu1_sq, mu2_sq, mu1_mu2 = mu1 * mu1, mu2 * mu2, mu1 * mu2
    sigma1_sq = cv2.GaussianBlur(ga * ga, (11, 11), 1.5) - mu1_sq
    sigma2_sq = cv2.GaussianBlur(gb * gb, (11, 11), 1.5) - mu2_sq
    sigma12 = cv2.GaussianBlur(ga * gb, (11, 11), 1.5) - mu1_mu2
    num = (2.0 * mu1_mu2 + c1) * (2.0 * sigma12 + c2)
    den = (mu1_sq + mu2_sq + c1) * (sigma1_sq + sigma2_sq + c2)
    return float(np.mean(num / np.maximum(den, 1e-12)))


def compute_sharpness_ratio(orig, dec):
    vo = float(cv2.Laplacian(cv2.cvtColor(orig, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())
    vd = float(cv2.Laplacian(cv2.cvtColor(dec, cv2.COLOR_BGR2GRAY), cv2.CV_64F).var())
    return vd / max(vo, 1e-9)


def compute_seam_ratio(orig, dec, cols, rows):
    """Compare residual error on tile boundaries vs interior pixels."""
    h, w = orig.shape[:2]
    diff = np.abs(orig.astype(np.float64) - dec.astype(np.float64)).mean(axis=2)
    mask = np.zeros((h, w), dtype=bool)
    for (x1, y1, x2, y2) in get_blocks(w, h, cols, rows):
        if 0 < x1 < w:
            mask[:, max(0, x1 - 1):min(w, x1 + 1)] = True
        if 0 < y1 < h:
            mask[max(0, y1 - 1):min(h, y1 + 1), :] = True
    seam_err = float(diff[mask].mean()) if mask.any() else 0.0
    inner_err = float(diff[~mask].mean()) if (~mask).any() else 1e-9
    return seam_err / max(inner_err, 1e-9)


def make_realistic_video(path, w=640, h=480, fps=20, nframes=24, mode="outer"):
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    vw = cv2.VideoWriter(path, fourcc, fps, (w, h))
    yy, xx = np.mgrid[0:h, 0:w]
    for f in range(nframes):
        frame = np.zeros((h, w, 3), dtype=np.uint8)
        if mode == "outer":
            frame[:, :, 0] = np.clip(40 + (xx * 140 // w), 0, 255).astype(np.uint8)
            frame[:, :, 1] = np.clip(60 + (yy * 130 // h), 0, 255).astype(np.uint8)
            frame[:, :, 2] = np.clip(180 - (xx * 90 // w), 0, 255).astype(np.uint8)
            # Fine texture + sharp text to expose blur vs noise
            cv2.circle(frame, (120 + f * 12, 160), 55, (140, 175, 225), -1)
            cv2.rectangle(frame, (w - 200 - f * 6, 260), (w - 60 - f * 6, 400), (220, 90, 50), -1)
            cv2.putText(frame, f"TEXT DETAIL #{f:02d}", (40, 75), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (255, 255, 255), 2)
            cv2.putText(frame, "SHARPNESS 123456", (40, h - 40), cv2.FONT_HERSHEY_SIMPLEX, 0.8, (20, 20, 20), 2)
        else:
            frame[:, :, 0] = np.clip(180 - (yy * 100 // h), 0, 255).astype(np.uint8)
            frame[:, :, 1] = np.clip(50 + (xx * 150 // w), 0, 255).astype(np.uint8)
            frame[:, :, 2] = np.clip(80 + (yy * 120 // h), 0, 255).astype(np.uint8)
            cv2.circle(frame, (w // 2, h // 2), 45 + (f % 6) * 4, (50, 230, 240), -1)
            cv2.putText(frame, f"CTR {f:02d}", (30, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (15, 15, 15), 2)
        vw.write(frame)
    vw.release()


def make_dynamic_video(path, w=1280, h=720, fps=30, nframes=30, mode="outer"):
    """Extreme dynamic video: camera pan + textured waves + fast moving objects + text."""
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    vw = cv2.VideoWriter(path, fourcc, fps, (w, h))
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    for f in range(nframes):
        # Continuous camera pan + multi-frequency texture across every pixel
        sx = xx + f * 14.0
        sy = yy + f * 7.0
        b = 127.5 + 65.0 * np.sin(sx * 0.045) + 40.0 * np.cos(sy * 0.08)
        g = 127.5 + 65.0 * np.sin((sx + sy) * 0.035) + 35.0 * np.sin(sy * 0.11)
        r = 127.5 + 65.0 * np.cos(sx * 0.055 - sy * 0.03) + 35.0 * np.cos(sx * 0.09)
        frame = np.stack([b, g, r], axis=-1).clip(0, 255).astype(np.uint8)
        if mode == "outer":
            cx = int((f * 37) % max(1, w - 180)) + 90
            cy = int((h // 2) + np.sin(f * 0.4) * (h // 3))
            cv2.circle(frame, (cx, cy), 65, (230, 195, 165), -1)
            rx = int(w - 220 - ((f * 29) % max(1, w - 260)))
            cv2.rectangle(frame, (rx, 110), (rx + 180, 290), (40, 210, 240), -1)
            cv2.putText(frame, f"PAN FRAME {f:02d}", (40 + (f * 8) % 300, 90),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.3, (255, 255, 255), 3)
            cv2.putText(frame, "DYNAMIC DETAIL 64x64", (60, h - 55),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.0, (15, 15, 15), 2)
        else:
            cx = int((f * 21) % max(1, w - 80)) + 40
            cv2.circle(frame, (cx, h // 2), 45, (240, 240, 60), -1)
            cv2.putText(frame, f"C{f:02d}", (25, h // 2 + 12),
                        cv2.FONT_HERSHEY_SIMPLEX, 1.1, (10, 10, 10), 2)
        vw.write(frame)
    vw.release()


def read_frames(path):
    cap = cv2.VideoCapture(path)
    out = []
    while True:
        ok, fr = cap.read()
        if not ok:
            break
        out.append(fr)
    cap.release()
    return out


def recompress_like_messenger(src_path, dst_path):
    """Simulate Telegram/YouTube re-encode (default deblocking + CRF 24)."""
    ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
    subprocess.run(
        [ffmpeg_exe, "-y", "-i", src_path, "-c:v", "libx264", "-crf", "24",
         "-preset", "medium", "-pix_fmt", "yuv420p", "-an", dst_path],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True,
    )


def evaluate_pair(orig_frames, dec_frames, cols, rows):
    n = min(len(orig_frames), len(dec_frames))
    psnrs, ssims, sharps, seams = [], [], [], []
    for i in range(n):
        o, d = orig_frames[i], dec_frames[i]
        if d.shape[:2] != o.shape[:2]:
            d = cv2.resize(d, (o.shape[1], o.shape[0]))
        psnrs.append(compute_psnr(o, d))
        ssims.append(compute_ssim(o, d))
        sharps.append(compute_sharpness_ratio(o, d))
        seams.append(compute_seam_ratio(o, d, cols, rows))
    return {
        "psnr": float(np.mean(psnrs)),
        "ssim": float(np.mean(ssims)),
        "sharp": float(np.mean(sharps)),
        "seam": float(np.mean(seams)),
        "sample": dec_frames[n // 2],
    }


def run_case(tmp, label, src_path, orig_frames, cols, rows, extra_opts, recompress=False, center_src=None, bitrate="1500k"):
    enc_path = os.path.join(tmp, f"{label}_enc.mp4")
    dec_path = os.path.join(tmp, f"{label}_dec.mp4")
    base_opts = {
        "process_video": True, "process_audio": False,
        "cols": cols, "rows": rows, "seed": 4242, "export_svg": False,
        "vid_codec": "libx264", "vid_bitrate": bitrate, "vid_preset": "medium",
        "scramble_tune": "on",
    }
    base_opts.update(extra_opts)
    if center_src:
        base_opts["center"] = True
        base_opts["center_path"] = center_src
        base_opts["center_size"] = "1/4"
        base_opts["video_encrypt_mode"] = "both"

    process_video_file(src_path, enc_path, dict(base_opts, reverse=False), {}, f"{label}_e")
    enc_size_kb = os.path.getsize(enc_path) / 1024.0

    dec_input = enc_path
    if recompress:
        dec_input = os.path.join(tmp, f"{label}_recomp.mp4")
        recompress_like_messenger(enc_path, dec_input)

    process_video_file(dec_input, dec_path, dict(base_opts, reverse=True), {}, f"{label}_d")
    dec_frames = read_frames(dec_path)
    res = evaluate_pair(orig_frames, dec_frames, cols, rows)
    res["size_kb"] = enc_size_kb

    if center_src:
        c_dec_path = os.path.join(tmp, f"{label}_dec_center.mp4")
        c_orig = read_frames(center_src)
        c_dec = read_frames(c_dec_path)
        res["center"] = evaluate_pair(c_orig, c_dec, cols // 2, rows // 2)
    return res


def save_strip(panels, out_path):
    """Save horizontal strip of labeled BGR frames."""
    w, h = 320, 240
    rendered = []
    for title, img in panels:
        tile = cv2.resize(img, (w, h))
        cv2.rectangle(tile, (0, 0), (w, 28), (18, 18, 18), -1)
        cv2.putText(tile, title, (8, 20), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (255, 255, 255), 1, cv2.LINE_AA)
        rendered.append(tile)
    strip = np.hstack(rendered)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    cv2.imwrite(out_path, strip)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(PROJ, "experiments", "quality_comparison.png"))
    ap.add_argument("--heavy", action="store_true", help="run extreme dynamic 1280x720 stress test (1200k, 20x15 & 64x64)")
    args = ap.parse_args()

    if args.heavy:
        w, h, bitrate = 1280, 720, "1200k"
        with tempfile.TemporaryDirectory(prefix="qbench_heavy_") as tmp:
            src = os.path.join(tmp, "dyn_orig.mp4")
            csrc = os.path.join(tmp, "dyn_center.mp4")
            make_dynamic_video(src, w, h, 30, 30, mode="outer")
            make_dynamic_video(csrc, w // 2, h // 2, 30, 30, mode="center")
            orig_frames = read_frames(src)

            cases = [
                ("20x15_gb0", 20, 15, {"guard_band": 0}, False, None),
                ("20x15_gb2", 20, 15, {"guard_band": 2}, False, None),
                ("20x15_ga16", 20, 15, {"grid_align": "16"}, False, None),
                ("64x64_gb0", 64, 64, {"guard_band": 0}, False, None),
                ("64x64_gb2", 64, 64, {"guard_band": 2}, False, None),
                ("64x64_ctr_gb0", 64, 64, {"guard_band": 0}, False, csrc),
                ("20x15_ctr_gb2", 20, 15, {"guard_band": 2}, False, csrc),
            ]
            print("=" * 84)
            print(f"  EXTREME DYNAMIC BENCHMARK ({w}x{h}, 30fps, {bitrate} x264)")
            print("=" * 84)
            print(f"  {'Case':<16} {'PSNR(dB)':>9} {'SSIM':>7} {'Sharp':>7} {'Seam':>7} {'Size(KB)':>9}")
            print("-" * 84)
            panels = [("Original", orig_frames[len(orig_frames) // 2])]
            for label, c, r_cnt, opts, recomp, cpath in cases:
                res = run_case(tmp, label, src, orig_frames, c, r_cnt, opts, recompress=recomp, center_src=cpath, bitrate=bitrate)
                print(f"  {label:<16} {res['psnr']:>9.2f} {res['ssim']:>7.3f} {res['sharp']:>7.2f} {res['seam']:>7.2f} {res['size_kb']:>9.1f}")
                if "center" in res:
                    rc = res["center"]
                    print(f"    -> center      {rc['psnr']:>9.2f} {rc['ssim']:>7.3f} {rc['sharp']:>7.2f} {rc['seam']:>7.2f}")
                if label in ("20x15_gb0", "20x15_gb2", "64x64_gb0", "64x64_gb2"):
                    panels.append((f"{label} SSIM={res['ssim']:.3f}", res["sample"]))
            out_heavy = os.path.join(os.path.dirname(os.path.abspath(args.out)), "quality_heavy_comparison.png")
            save_strip(panels, out_heavy)
            print("-" * 84)
            print(f"  Visual strip saved -> {out_heavy}")
        return

    cols, rows = 20, 15
    with tempfile.TemporaryDirectory(prefix="qbench_") as tmp:
        src = os.path.join(tmp, "orig.mp4")
        csrc = os.path.join(tmp, "center.mp4")
        make_realistic_video(src, 640, 480, 20, 20, mode="outer")
        make_realistic_video(csrc, 320, 240, 20, 20, mode="center")
        orig_frames = read_frames(src)

        cases = [
            ("full_gb0", {"guard_band": 0}, False, None),
            ("full_gb2", {"guard_band": 2}, False, None),
            ("full_ga16", {"grid_align": "16"}, False, None),
            ("recomp_gb0", {"guard_band": 0}, True, None),
            ("recomp_gb2", {"guard_band": 2}, True, None),
            ("center_gb0", {"guard_band": 0}, False, csrc),
            ("center_gb2", {"guard_band": 2}, False, csrc),
        ]

        print("=" * 84)
        print(f"  QUALITY BENCHMARK (640x480, grid={cols}x{rows}, 1500k x264)")
        print("=" * 84)
        print(f"  {'Case':<14} {'PSNR(dB)':>9} {'SSIM':>7} {'Sharp':>7} {'Seam':>7} {'Size(KB)':>9}")
        print("-" * 84)
        panels = [("Original", orig_frames[len(orig_frames) // 2])]
        for label, opts, recomp, cpath in cases:
            r = run_case(tmp, label, src, orig_frames, cols, rows, opts, recompress=recomp, center_src=cpath)
            print(f"  {label:<14} {r['psnr']:>9.2f} {r['ssim']:>7.3f} {r['sharp']:>7.2f} {r['seam']:>7.2f} {r['size_kb']:>9.1f}")
            if "center" in r:
                rc = r["center"]
                print(f"    -> center    {rc['psnr']:>9.2f} {rc['ssim']:>7.3f} {rc['sharp']:>7.2f} {rc['seam']:>7.2f}")
            if label in ("full_gb0", "full_gb2", "recomp_gb0", "recomp_gb2"):
                panels.append((f"{label} SSIM={r['ssim']:.3f}", r["sample"]))

        save_strip(panels, args.out)
        print("-" * 84)
        print(f"  Visual strip saved -> {args.out}")


if __name__ == "__main__":
    main()
