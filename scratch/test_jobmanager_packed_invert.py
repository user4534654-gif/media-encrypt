"""JobManager-level: packed key |em_pack roundtrip + invert |opt_out_inv roundtrip."""
import os, sys, time, json, cv2, numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from core.job_manager import JobManager

TMP = os.path.join(os.path.dirname(os.path.abspath(__file__)), "jm_tmp")
for d in ("in", "enc", "dec"):
    os.makedirs(os.path.join(TMP, d), exist_ok=True)

def save_key_stub(name, key):
    p = os.path.join(TMP, "enc", "keys.txt")
    with open(p, "a") as f: f.write(f"{name} {key}\n")
    return p

def resolve_stub(path, options):
    return options

def sr_stub(sr, codec):
    return sr

jm = JobManager(os.path.join(TMP, "in"), os.path.join(TMP, "enc"), os.path.join(TMP, "dec"),
                save_key_stub, resolve_stub, sr_stub)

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

def run_job(action, filename, form, folder="in"):
    ok, msg, _ = jm.start_job(action, [{'filename': filename, 'path': os.path.join(TMP, folder, filename)}], form)
    assert ok, msg
    for _ in range(600):
        st = jm.get_status()
        if st['status'] in ('completed', 'error', 'cancelled'): break
        time.sleep(0.2)
    assert st['status'] == 'completed', (st['status'], st['errors'])
    return st

BASE_FORM = dict(vid_format='.mp4', vid_codec='libx264', vid_bitrate='2500k', vid_preset='ultrafast',
                 aud_sr='48000', aud_codec='aac', aud_bitrate='192k', enc_video='true', enc_audio='true',
                 cols='8', rows='8', sid='testseed', export_svg='false', export_timeline='false',
                 scramble_tune='off')

print("=== JM PACKED ===")
cover = make_video(os.path.join(TMP, "in", "cover.mp4"), 320, 240, base=(30,90,160), label="C")
inner = make_video(os.path.join(TMP, "in", "inner.mp4"), 200, 150, base=(180,60,60), label="I")
form = dict(BASE_FORM, center_mode='true', center_path=inner, center_size='1/4', video_encrypt_mode='packed')
st = run_job('scramble', 'cover.mp4', form)
key = st['keys'][0]['key']
print("key:", key)
assert '|em_pack' in key and '|c' in key, key
assert '|a|' not in key and not key.endswith('|a'), f"packed key must have no audio tag: {key}"
enc_path = st['keys'][0]['path']
st2 = run_job('unscramble', os.path.basename(enc_path), dict(BASE_FORM, key=key), folder="enc")
outs = [k['path'] for k in st2['keys']]
print("decrypt outputs:", outs)
assert len(outs) == 1, f"packed decrypt must yield ONE file (inner only): {outs}"
fd = frames(outs[0]); fi = frames(inner)
ref = cv2.resize(fi[8], (320, 240))
print(f"zoomed-inner MAE: {mae(ref, fd[8]):.2f}")
assert mae(ref, fd[8]) < 18
print("PASS JM packed")

print("\n=== JM INVERT VIDEO + MARKERS ===")
orig = make_video(os.path.join(TMP, "in", "orig.mp4"), 320, 240, base=(90,150,90), label="V")
segs = [{"start": 0.0, "end": 999.0, "roi": [0.25,0.25,0.75,0.75], "invert": True}]
form = dict(BASE_FORM, patch_roi=json.dumps([0.25,0.25,0.75,0.75]),
            patch_segments=json.dumps(segs), patch_intervals=json.dumps([[0.0, 999.0]]),
            roi_invert='true', optical_markers='true', marker_placement='outside')
st = run_job('scramble', 'orig.mp4', form)
key = st['keys'][0]['key']
print("key:", key)
assert '|opt_out_inv' in key, key
enc_path = st['keys'][0]['path']
fo, fe = frames(orig), frames(enc_path)
i = 8; h, w = fo[i].shape[:2]
hole = (slice(int(0.35*h), int(0.65*h)), slice(int(0.35*w), int(0.65*w)))
outside = (slice(0, int(0.15*h)), slice(0, int(0.15*w)))
print(f"enc hole MAE ~0: {mae(fo[i][hole], fe[i][hole]):.2f} | outside scrambled: {mae(fo[i][outside], fe[i][outside]):.2f}")
assert mae(fo[i][hole], fe[i][hole]) < 12 and mae(fo[i][outside], fe[i][outside]) > 20
st2 = run_job('unscramble', os.path.basename(enc_path), dict(BASE_FORM, key=key), folder="enc")
fd = frames(st2['keys'][0]['path'])
print(f"dec hole MAE ~0: {mae(fo[i][hole], fd[i][hole]):.2f} | outside restored: {mae(fo[i][outside], fd[i][outside]):.2f}")
assert mae(fo[i][hole], fd[i][hole]) < 12 and mae(fo[i][outside], fd[i][outside]) < 15
print("PASS JM invert")
print("\nALL PASS")
