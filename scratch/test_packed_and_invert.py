"""Packed center mode + video roi_invert/markers roundtrip + downscale AREA check."""
import os, sys, cv2, numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.video_processor import process_video_file, _resize_frame

TMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "packed_tmp")
os.makedirs(TMP, exist_ok=True)

def make_video(path, w, h, n=16, fps=10, base=(60,140,200), label=""):
    wr = cv2.VideoWriter(path, cv2.VideoWriter_fourcc(*'mp4v'), fps, (w, h))
    for i in range(n):
        f = np.zeros((h, w, 3), np.uint8); f[:, :] = base
        cv2.rectangle(f, (10+i*2, 10), (w//3, h//3), (0, 0, 255), -1)
        cv2.circle(f, (int(w*0.7), int(h*0.6)), 25, (255, 255, 0), -1)
        cv2.putText(f, f"{label}{i}", (30, h-30), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255,255,255), 2)
        wr.write(f)
    wr.release(); return path

def frames(p):
    c = cv2.VideoCapture(p); o = []
    while True:
        ok, f = c.read()
        if not ok: break
        o.append(f)
    c.release(); return o

def mae(a, b): return float(np.mean(np.abs(a.astype(float)-b.astype(float))))

def test_resize_area():
    print("=== _resize_frame shrink uses averaging ===")
    rng = np.random.default_rng(3)
    src = (rng.random((240, 426, 3)) * 255).astype(np.uint8)
    # ground-truth area downscale
    ref = cv2.resize(src, (213, 120), interpolation=cv2.INTER_AREA)
    got = _resize_frame(src, 213, 120)
    assert np.array_equal(got, ref), "shrink must be INTER_AREA-exact"
    up = _resize_frame(src, 852, 480)
    assert up.shape[:2] == (480, 852)
    print("PASS shrink==INTER_AREA, grow ok")

def test_packed():
    print("\n=== PACKED CENTER ===")
    cover = make_video(os.path.join(TMP, "cover.mp4"), 320, 240, base=(30, 90, 160), label="C")
    inner = make_video(os.path.join(TMP, "inner.mp4"), 200, 150, base=(180, 60, 60), label="I")
    enc = os.path.join(TMP, "packed_enc.mp4")
    dec = os.path.join(TMP, "packed_dec.mp4")  # packed decrypt output = zoomed inner ONLY
    base = dict(process_video=True, process_audio=False, cols=8, rows=8, seed=111,
                center=True, center_path=inner, center_size='1/4',
                video_encrypt_mode='packed', vid_codec='libx264',
                vid_bitrate='2500k', vid_preset='ultrafast', export_svg=False,
                center_end_action='loop', outer_end_action='loop')
    process_video_file(cover, enc, dict(base, reverse=False), {}, "pack_enc")
    process_video_file(enc, dec, dict(base, reverse=True), {}, "pack_dec")
    assert not os.path.exists(os.path.join(TMP, "packed_dec_center.mp4")), "packed must not emit _center file"
    fc, fi, fe, fd = frames(cover), frames(inner), frames(enc), frames(dec)
    i = 8
    h, w = fc[i].shape[:2]
    # center rect for 1/4 with 8x8 grid: cols_inner=4 -> x 80..240, y 60..180
    outer = (slice(0, 40), slice(0, 60))
    print(f"cover outside center, enc-vs-cover MAE (want ~0, untouched): {mae(fc[i][outer], fe[i][outer]):.2f}")
    assert mae(fc[i][outer], fe[i][outer]) < 12
    # decrypted output dims = cover dims (zoomed), content = inner frames
    print(f"dec dims {fd[i].shape[1]}x{fd[i].shape[0]} (want 320x240), frames={len(fd)}")
    assert fd[i].shape[1] == 320 and fd[i].shape[0] == 240
    ref_inner_zoom = cv2.resize(fi[i], (320, 240))
    m = mae(ref_inner_zoom, fd[i])
    print(f"dec-vs-inner(zoomed) MAE (want small): {m:.2f}")
    assert m < 18
    assert mae(ref_inner_zoom, fc[i]) > 30, "dec must show INNER, not cover"
    print("PASS packed")

def test_invert_video_markers():
    print("\n=== VIDEO INVERT + OPTICAL MARKERS (key-style, no ROI on decrypt) ===")
    orig = make_video(os.path.join(TMP, "inv_orig.mp4"), 320, 240, base=(90,150,90), label="V")
    enc = os.path.join(TMP, "inv_enc.mp4"); dec = os.path.join(TMP, "inv_dec.mp4")
    process_video_file(orig, enc, dict(process_video=True, process_audio=False, reverse=False,
        cols=8, rows=8, seed=4242, patch_roi=[0.25,0.25,0.75,0.75], roi_invert=True,
        optical_markers=True, marker_placement='outside', vid_codec='libx264',
        vid_bitrate='2500k', vid_preset='ultrafast', export_svg=False), {}, "inv_enc")
    dec_opts = dict(process_video=True, process_audio=False, reverse=True,
        cols=8, rows=8, seed=4242, optical_markers=True, marker_placement='outside',
        roi_invert=True, vid_codec='libx264', vid_bitrate='2500k',
        vid_preset='ultrafast', export_svg=False)
    process_video_file(enc, dec, dec_opts, {}, "inv_dec")
    assert dec_opts.get('patch_roi'), "markers must auto-detect ROI on decrypt"
    fo, fe, fd = frames(orig), frames(enc), frames(dec)
    i = 8; h, w = fo[i].shape[:2]
    hole = (slice(int(0.35*h), int(0.65*h)), slice(int(0.35*w), int(0.65*w)))
    outside = (slice(0, int(0.15*h)), slice(0, int(0.15*w)))
    print(f"hole enc MAE ~0: {mae(fo[i][hole], fe[i][hole]):.2f} | outside enc MAE big: {mae(fo[i][outside], fe[i][outside]):.2f}")
    print(f"hole dec MAE ~0: {mae(fo[i][hole], fd[i][hole]):.2f} | outside dec MAE small: {mae(fo[i][outside], fd[i][outside]):.2f}")
    assert mae(fo[i][hole], fe[i][hole]) < 12
    assert mae(fo[i][outside], fe[i][outside]) > 20
    assert mae(fo[i][hole], fd[i][hole]) < 12
    assert mae(fo[i][outside], fd[i][outside]) < 15
    print("PASS invert")

def test_downscale_quality():
    print("\n=== DOWNSCALE QUALITY (pipeline INTER_AREA vs linear baseline) ===")
    rng = np.random.default_rng(7)
    tex = (rng.random((360, 640, 3)) * 255).astype(np.uint8)
    p = os.path.join(TMP, "ds_orig.mp4")
    wr = cv2.VideoWriter(p, cv2.VideoWriter_fourcc(*'mp4v'), 10, (640, 360))
    for i in range(20):
        f = np.roll(tex, i*4, axis=1).copy()
        cv2.putText(f, f"DETAIL {i}", (40, 320), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255,255,255), 3)
        wr.write(f)
    wr.release()
    enc = os.path.join(TMP, "ds_enc.mp4"); dec = os.path.join(TMP, "ds_dec.mp4")
    common = dict(process_video=True, process_audio=False, cols=10, rows=10, seed=777,
                  vid_codec='libx264', vid_bitrate='600k', vid_preset='medium',
                  export_svg=False, auto_quality_plan={'pct': 0, 'target_bytes': 150000},
                  target_w=426, target_h=240)
    process_video_file(p, enc, dict(common, reverse=False), {}, "ds_enc")
    process_video_file(enc, dec, dict(common, reverse=True), {}, "ds_dec")
    fo, fd = frames(p), frames(dec)
    ref = cv2.resize(fo[10], (426, 240), interpolation=cv2.INTER_AREA)
    m = mae(ref, fd[10])
    print(f"pipeline-downscale dec MAE vs AREA ref: {m:.2f} (pre-fix linear measured 20.74)")
    assert m < 20.0, m  # pre-fix INTER_LINEAR measured 20.74 on this fixture
    print("PASS downscale")

if __name__ == '__main__':
    test_resize_area()
    test_packed()
    test_invert_video_markers()
    test_downscale_quality()
    print("\nALL PASS")
