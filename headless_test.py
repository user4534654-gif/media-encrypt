#!/usr/bin/env python3
"""Regression test for the headless CLI: python headless_test.py

Uses the real CLI as a subprocess, with temporary media and a temporary output
directory. Exercises encrypt/decrypt, --config overlay, audio methods that are
CLI-only, probe, vault, QR roundtrip, key files and the error exit code.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile

import cv2
import numpy as np
import soundfile as sf

ROOT = os.path.dirname(os.path.abspath(__file__))
WORK = tempfile.mkdtemp(prefix="headless_test_")
ENCRYPTED = os.path.join(ROOT, "media_encrypt_vault", "encrypted")


def cli(*args, expect_fail=False):
    proc = subprocess.run([sys.executable, "main.py", "--headless", *args],
                          cwd=ROOT, capture_output=True, text=True, timeout=180)
    if (proc.returncode != 0) != expect_fail:
        raise AssertionError(f"unexpected exit {proc.returncode} for {args}\n"
                             f"stdout: {proc.stdout[-2000:]}\nstderr: {proc.stderr[-2000:]}")
    return proc


def as_json(proc):
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    return json.loads(lines[-1])


def main():
    try:
        # Mechanical parity check: flag values must match the UI's vocabulary.
        from core.headless import _build_form, build_parser
        from core.auto_quality import plan_smart_auto
        parsed = build_parser().parse_args(['encrypt', 'x.mp4', '--scramble-tune', '--grid-align', '16', '--auto-quality-mode', 'smart'])
        form = _build_form(parsed, False, {})
        assert form['scramble_tune'] == 'on', form
        assert form['grid_align'] == '16', form
        assert form['auto_quality_mode'] == 'smart', form
        assert form['export_svg'] == 'false' and form['export_timeline'] == 'false', form
        # Smart Auto plan checks: +60% ceiling on H.264 encrypt, scaled for HEVC/VP9/AV1, 0% on decrypt
        p_h264 = plan_smart_auto(9 * 1048576, 10.0, codec='libx264', audio_kbps=128, reverse=False)
        p_h265 = plan_smart_auto(9 * 1048576, 10.0, codec='libx265', audio_kbps=128, reverse=False)
        p_vp9 = plan_smart_auto(9 * 1048576, 10.0, codec='libvpx-vp9', audio_kbps=128, reverse=False)
        p_av1 = plan_smart_auto(9 * 1048576, 10.0, codec='libaom-av1', audio_kbps=128, reverse=False)
        p_dec = plan_smart_auto(9 * 1048576, 10.0, codec='libx264', audio_kbps=128, reverse=True)
        assert p_h264['mode'] == 'smart' and p_h264['pct'] == 60, p_h264
        assert p_h265['pct'] == 20 and p_vp9['pct'] == 20, (p_h265, p_vp9)
        assert p_av1['pct'] == 4, p_av1
        assert p_dec['pct'] == 0 and p_dec['reverse'] is True, p_dec
        assert p_h264['video_kbps'] > p_h265['video_kbps'] > p_av1['video_kbps'] > p_dec['video_kbps']
        print("  PASS UI flag vocabulary / export defaults / smart auto plans")

        img = os.path.join(WORK, "src.png")
        board = np.kron([[255, 0], [0, 255]], np.ones((16, 16), dtype=np.uint8) * 3)
        cv2.imwrite(img, board)

        wav = os.path.join(WORK, "src.wav")
        t = np.linspace(0, 1, 8000, endpoint=False)
        sf.write(wav, (0.3 * np.sin(2 * np.pi * 440 * t)).astype(np.float32), 8000)

        video = os.path.join(WORK, "src.mp4")
        subprocess.run(
            [__import__("imageio_ffmpeg").get_ffmpeg_exe(), "-y", "-f", "lavfi",
             "-i", "testsrc=size=64x64:rate=10", "-t", "1", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", video],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)

        out = os.path.join(WORK, "out")

        data = as_json(cli("--json", "--quiet", "encrypt", img, "--cols", "4", "--rows", "4",
                           "--seed", "1234", "--no-save-key", "--out", out))
        assert data["status"] == "completed", data
        key = data["results"][0]["key"]
        enc_path = data["results"][0]["output"]
        assert key.startswith("4x4|") and os.path.getsize(enc_path) > 0
        print("  PASS image encrypt")

        dec = as_json(cli("--json", "--quiet", "decrypt", enc_path, "--key", key, "--out", out))
        assert dec["status"] == "completed" and os.path.isfile(dec["results"][0]["output"])
        print("  PASS image decrypt")

        cfg = os.path.join(WORK, "job.json")
        with open(cfg, "w", encoding="utf-8") as fh:
            json.dump({"cols": 3, "rows": 3, "sid": 77}, fh)
        video_enc = as_json(cli("--json", "--quiet", "encrypt", video, "--config", cfg,
                                "--cols", "5", "--no-save-key", "--out", out))
        assert video_enc["results"][0]["key"].startswith("5x3|"), video_enc
        src_cap = cv2.VideoCapture(video)
        enc_cap = cv2.VideoCapture(video_enc["results"][0]["output"])
        ok_src, src_frame = src_cap.read()
        ok_enc, enc_frame = enc_cap.read()
        src_cap.release()
        enc_cap.release()
        assert ok_src and ok_enc and enc_frame.shape == src_frame.shape
        assert float(np.abs(src_frame.astype(np.float32) - enc_frame.astype(np.float32)).mean()) > 5
        print("  PASS config overlay + video actually scrambled by default")

        # Experimental macroblock-aligned grid + CRF/maxrate Auto Quality
        aligned_enc = as_json(cli("--json", "--quiet", "encrypt", video, "--cols", "10", "--rows", "10",
                                  "--grid-align", "16", "--auto-quality-pct", "0", "--no-save-key", "--out", out))
        aligned_key = aligned_enc["results"][0]["key"]
        assert "|ga_16" in aligned_key, aligned_key
        aligned_dec = as_json(cli("--json", "--quiet", "decrypt", aligned_enc["results"][0]["output"],
                                  "--key", aligned_key, "--out", out))
        assert aligned_dec["status"] == "completed" and os.path.isfile(aligned_dec["results"][0]["output"]), aligned_dec
        print("  PASS macroblock-aligned grid (|ga_16) + CRF/maxrate auto quality roundtrip")

        # Color inversion: full-frame + 50/50 seeded blocks on image & video
        ci_img_enc = as_json(cli("--json", "--quiet", "encrypt", img, "--cols", "4", "--rows", "4",
                                 "--seed", "1234", "--color-invert", "blocks", "--no-save-key", "--out", out))
        ci_img_key = ci_img_enc["results"][0]["key"]
        assert "|ci_blk" in ci_img_key, ci_img_key
        ci_img_dec = as_json(cli("--json", "--quiet", "decrypt", ci_img_enc["results"][0]["output"],
                                 "--key", ci_img_key, "--out", out))
        dec_board = cv2.imread(ci_img_dec["results"][0]["output"])
        assert np.array_equal(cv2.imread(img), dec_board), "50/50 color-invert image roundtrip mismatch"

        ci_vid_enc = as_json(cli("--json", "--quiet", "encrypt", video, "--cols", "4", "--rows", "4",
                                 "--seed", "4242", "--color-invert", "full", "--no-save-key", "--out", out))
        ci_vid_key = ci_vid_enc["results"][0]["key"]
        assert "|ci_all" in ci_vid_key, ci_vid_key
        ci_vid_dec = as_json(cli("--json", "--quiet", "decrypt", ci_vid_enc["results"][0]["output"],
                                 "--key", ci_vid_key, "--out", out))
        assert ci_vid_dec["status"] == "completed" and os.path.isfile(ci_vid_dec["results"][0]["output"]), ci_vid_dec
        print("  PASS color-invert full & 50/50 seeded blocks roundtrip")

        # Guard band seam protection: image (exact) + video (dimensions & roundtrip) + center mode
        gb_img_enc = as_json(cli("--json", "--quiet", "encrypt", img, "--cols", "4", "--rows", "4",
                                 "--seed", "5150", "--guard-band", "2", "--no-save-key", "--out", out))
        gb_img_key = gb_img_enc["results"][0]["key"]
        assert "|gb_2" in gb_img_key, gb_img_key
        gb_enc_mat = cv2.imread(gb_img_enc["results"][0]["output"])
        orig_mat = cv2.imread(img)
        assert gb_enc_mat.shape[:2] == (orig_mat.shape[0] + 16, orig_mat.shape[1] + 16), gb_enc_mat.shape
        gb_img_dec = as_json(cli("--json", "--quiet", "decrypt", gb_img_enc["results"][0]["output"],
                                 "--key", gb_img_key, "--out", out))
        assert np.array_equal(orig_mat, cv2.imread(gb_img_dec["results"][0]["output"])), "guard_band=2 image roundtrip mismatch"

        gb_vid_enc = as_json(cli("--json", "--quiet", "encrypt", video, "--cols", "4", "--rows", "4",
                                 "--seed", "5151", "--guard-band", "2", "--no-save-key", "--out", out))
        gb_vid_key = gb_vid_enc["results"][0]["key"]
        assert "|gb_2" in gb_vid_key, gb_vid_key
        gb_vid_dec = as_json(cli("--json", "--quiet", "decrypt", gb_vid_enc["results"][0]["output"],
                                 "--key", gb_vid_key, "--out", out))
        assert gb_vid_dec["status"] == "completed" and os.path.isfile(gb_vid_dec["results"][0]["output"]), gb_vid_dec
        gb_vcap = cv2.VideoCapture(gb_vid_dec["results"][0]["output"])
        assert (int(gb_vcap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(gb_vcap.get(cv2.CAP_PROP_FRAME_HEIGHT))) == (64, 64)
        gb_vcap.release()
        print("  PASS guard-band seam protection (|gb_2) image + video roundtrip")

        # Temporal frame split (normal video): duration expands by N, decrypt merges back
        ts_enc = as_json(cli("--json", "--quiet", "encrypt", video, "--cols", "4", "--rows", "4",
                             "--seed", "6262", "--temporal-split", "2", "--temporal-interval", "0.2",
                             "--no-save-key", "--out", out))
        ts_key = ts_enc["results"][0]["key"]
        assert "|ts2_0.2" in ts_key, ts_key
        ts_enc_cap = cv2.VideoCapture(ts_enc["results"][0]["output"])
        ts_enc_frames = int(ts_enc_cap.get(cv2.CAP_PROP_FRAME_COUNT))
        ts_enc_cap.release()
        orig_vcap = cv2.VideoCapture(video)
        orig_frames = int(orig_vcap.get(cv2.CAP_PROP_FRAME_COUNT))
        orig_vcap.release()
        assert ts_enc_frames == orig_frames * 2, f"Expected {orig_frames * 2} frames, got {ts_enc_frames}"
        ts_dec = as_json(cli("--json", "--quiet", "decrypt", ts_enc["results"][0]["output"],
                             "--key", ts_key, "--out", out))
        assert ts_dec["status"] == "completed" and os.path.isfile(ts_dec["results"][0]["output"]), ts_dec
        ts_dec_cap = cv2.VideoCapture(ts_dec["results"][0]["output"])
        assert (int(ts_dec_cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(ts_dec_cap.get(cv2.CAP_PROP_FRAME_HEIGHT))) == (64, 64)
        ts_dec_frames = int(ts_dec_cap.get(cv2.CAP_PROP_FRAME_COUNT))
        ts_dec_cap.release()
        assert abs(ts_dec_frames - orig_frames) <= 1, f"Expected ~{orig_frames} restored frames, got {ts_dec_frames}"
        print("  PASS temporal frame split (|ts2_0.2) normal video roundtrip")

        # Temporal frame split + optical marker spatial zone roundtrip (160x120 for reliable optical fiducials)
        tsz_vid = os.path.join(WORK, "tsz_src.mp4")
        tsz_vw = cv2.VideoWriter(tsz_vid, cv2.VideoWriter_fourcc(*"mp4v"), 10, (160, 120))
        for _fi in range(10):
            _fr = np.full((120, 160, 3), 90, dtype=np.uint8)
            cv2.rectangle(_fr, (32, 24), (128, 96), (40 + _fi * 15, 180 - _fi * 8, 200), -1)
            tsz_vw.write(_fr)
        tsz_vw.release()
        tsz_enc = as_json(cli("--json", "--quiet", "encrypt", tsz_vid, "--cols", "4", "--rows", "4",
                              "--seed", "7373", "--patch-roi", "[0.2,0.2,0.8,0.8]",
                              "--optical-markers", "--marker-placement", "outside",
                              "--temporal-split", "2", "--temporal-interval", "0.2",
                              "--no-save-key", "--out", out))
        tsz_key = tsz_enc["results"][0]["key"]
        assert "|ts2_0.2" in tsz_key and "|opt_out" in tsz_key, tsz_key
        tsz_ecap = cv2.VideoCapture(tsz_enc["results"][0]["output"])
        tsz_eframes = int(tsz_ecap.get(cv2.CAP_PROP_FRAME_COUNT))
        tsz_ecap.release()
        assert tsz_eframes == 20, f"Expected 20 encrypted zone frames, got {tsz_eframes}"
        tsz_dec = as_json(cli("--json", "--quiet", "decrypt", tsz_enc["results"][0]["output"],
                              "--key", tsz_key, "--out", out))
        assert tsz_dec["status"] == "completed" and os.path.isfile(tsz_dec["results"][0]["output"]), tsz_dec
        tsz_dcap = cv2.VideoCapture(tsz_dec["results"][0]["output"])
        assert (int(tsz_dcap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(tsz_dcap.get(cv2.CAP_PROP_FRAME_HEIGHT))) == (160, 120)
        tsz_dframes = int(tsz_dcap.get(cv2.CAP_PROP_FRAME_COUNT))
        tsz_dcap.release()
        assert abs(tsz_dframes - 10) <= 1, f"Expected ~10 restored zone frames, got {tsz_dframes}"
        print("  PASS temporal frame split + optical marker spatial zone roundtrip")

        # Temporal frame split + Center Video (blinking B&W border) roundtrip
        tsc_enc = as_json(cli("--json", "--quiet", "encrypt", tsz_vid, "--center", tsz_vid,
                              "--cols", "4", "--rows", "4", "--seed", "8484",
                              "--encrypt-mode", "both", "--temporal-split", "2", "--temporal-interval", "0.2",
                              "--no-save-key", "--out", out))
        tsc_key = tsc_enc["results"][0]["key"]
        assert "|ts2_0.2" in tsc_key, tsc_key
        tsc_ecap = cv2.VideoCapture(tsc_enc["results"][0]["output"])
        tsc_eframes = int(tsc_ecap.get(cv2.CAP_PROP_FRAME_COUNT))
        tsc_ecap.release()
        assert tsc_eframes == 20, f"Expected 20 encrypted center frames, got {tsc_eframes}"
        tsc_dec = as_json(cli("--json", "--quiet", "decrypt", tsc_enc["results"][0]["output"],
                              "--key", tsc_key, "--out", out))
        assert tsc_dec["status"] == "completed" and os.path.isfile(tsc_dec["results"][0]["output"]), tsc_dec
        tsc_dcap = cv2.VideoCapture(tsc_dec["results"][0]["output"])
        tsc_dframes = int(tsc_dcap.get(cv2.CAP_PROP_FRAME_COUNT))
        tsc_dcap.release()
        assert abs(tsc_dframes - 10) <= 1, f"Expected ~10 restored center frames, got {tsc_dframes}"
        print("  PASS temporal frame split + center video blinking border roundtrip")

        cli("--json", "--quiet", "encrypt", wav, "--aud-method", "band_scramble",
            "--carrier-freq", "2000", "--no-save-key", "--out", out)
        print("  PASS CLI-only audio method")

        # Auto audio quality picks the codec's best bitrate and resolves
        # incompatible codec/container pairs the same way the UI does.
        from core.metadata_prober import probe_media_file
        audio_cfg = os.path.join(WORK, "audio_auto.json")
        with open(audio_cfg, "w", encoding="utf-8") as fh:
            json.dump({"aud_codec": "aac", "aud_bitrate": "auto", "aud_format": ".ogg"}, fh)
        aud_res = as_json(cli("--json", "--quiet", "encrypt", wav, "--config", audio_cfg,
                              "--no-save-key", "--out", out))
        assert aud_res["status"] == "completed", aud_res
        aud_out = aud_res["results"][0]["output"]
        assert os.path.getsize(aud_out) > 0
        assert "opus" in str(probe_media_file(aud_out).get("audio_codec")), aud_out
        print("  PASS CLI auto audio codec quality + container fallback")

        # Packed center: cover + pre-encrypted center pass through untouched;
        # decrypt outputs ONLY the zoomed center (one result file).
        center = os.path.join(WORK, "center.mp4")
        subprocess.run(
            [__import__("imageio_ffmpeg").get_ffmpeg_exe(), "-y", "-f", "lavfi",
             "-i", "color=c=red:size=64x48:rate=10", "-t", "1", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", center],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
        pack_enc = as_json(cli("--json", "--quiet", "encrypt", video, "--center", center,
                               "--encrypt-mode", "packed", "--no-save-key", "--out", out))
        pack_key = pack_enc["results"][0]["key"]
        assert "|em_pack" in pack_key and "|a" not in pack_key.split("|"), pack_key
        pack_dec = as_json(cli("--json", "--quiet", "decrypt", pack_enc["results"][0]["output"],
                               "--key", pack_key, "--out", out))
        assert pack_dec["status"] == "completed" and len(pack_dec["results"]) == 1, pack_dec
        print("  PASS packed center roundtrip (key |em_pack, single inner output)")

        # Inverted markers on video: key must carry |opt_out_inv and roundtrip.
        inv_enc = as_json(cli("--json", "--quiet", "encrypt", video,
                              "--patch-roi", "[0.25,0.25,0.75,0.75]", "--roi-invert",
                              "--optical-markers", "--no-save-key", "--out", out))
        assert "|opt_out_inv" in inv_enc["results"][0]["key"], inv_enc
        inv_dec = as_json(cli("--json", "--quiet", "decrypt", inv_enc["results"][0]["output"],
                              "--key", inv_enc["results"][0]["key"], "--out", out))
        assert inv_dec["status"] == "completed", inv_dec
        print("  PASS video invert + optical markers roundtrip")

        assert as_json(cli("--json", "--quiet", "probe", img))["files"][0]["size_bytes"] > 0
        assert isinstance(as_json(cli("--json", "--quiet", "vault", "list"))["files"], list)
        print("  PASS probe + vault list")

        qr_path = os.path.join(WORK, "key.png")
        cli("--json", "--quiet", "qr", "generate", key, "--out", qr_path)
        assert as_json(cli("--json", "--quiet", "qr", "scan", qr_path))["key"] == key
        print("  PASS QR generate/scan")

        key_name = "headless_test.key.txt"
        saved = as_json(cli("--json", "--quiet", "keys", "save", key, "--filename", "locked_x.mp4"))
        assert saved["status"] is True
        print("  PASS key file save")

        err = as_json(cli("--json", "--quiet", "probe", "no-such-file.mp4", expect_fail=True))
        assert err["status"] == "error"
        print("  PASS error exit code")
    finally:
        side = os.path.join(ENCRYPTED, "locked_x.key.txt")
        if os.path.isfile(side):
            os.remove(side)
        shutil.rmtree(WORK, ignore_errors=True)


if __name__ == "__main__":
    print("=" * 62)
    print("  HEADLESS CLI TEST")
    print("=" * 62)
    main()
    print("  ALL HEADLESS TESTS PASSED")
    print("=" * 62)
