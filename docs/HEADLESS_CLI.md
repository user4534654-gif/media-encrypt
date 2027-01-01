# Headless CLI

`python main.py --headless <command> ...` runs the studio without Flask, a browser,
a tunnel or a desktop window. Without `--headless`, `python main.py` behaves exactly
as before (UI server).

The CLI is not a second implementation: processing goes through the same
`JobManager` as the web UI, and the HTTP-only helpers (URL downloader, QR scan,
vault, marker detection, key files) go through a Flask **test client** against the
same route functions. Anything the UI can do is therefore reachable here.

## Global flags

Put these **before** the command:

| Flag | Meaning |
| --- | --- |
| `--json` | one machine-readable JSON object on stdout |
| `--quiet` | discard debugger logs (stderr stays clean too) |
| `--debug` | keep the full GDB-style log on stdout (ignored with `--json`) |

Without `--json`, stdout contains the result: `status`, each `input -> output`
pair and the **full key**. Debugger logs go to stderr. Exit codes: `0` success,
`1` processing/command error, `2` bad arguments.

## Commands

| Command | What it does |
| --- | --- |
| `encrypt` (`scramble`) | scramble one or more video/image/audio files |
| `decrypt` (`unscramble`) | restore files with `--key` (auto encode settings, like the UI) |
| `probe` | print metadata for files |
| `vault list/delete/download/info` | vault management; `download` needs `--out <file>` |
| `download` | URL / yt-dlp download into the input vault (`--type video\|audio\|image`, `--center`) |
| `qr generate/scan` | write a key QR PNG / read a key from an image |
| `markers detect` | detect optical marker ROIs (`--placement outside\|inside`) |
| `keys save` | write a `.key.txt` next to the encrypted output |

`python main.py --headless --help` and `<command> --help` list every flag.

## Files and paths

Positional inputs may be explicit paths or bare vault filenames. A bare name is
looked up in `--vault-folder` (default `input`), then in the other vault folders.
`--center`, `--custom-audio-l/r` resolve the same way. Outputs normally land in
the vault (`encrypted` / `decrypted`); `--out DIR` additionally copies the media,
key file and QR file into `DIR`.

## Options: flags + JSON config

All processing options have flags. For complex settings, `--config` accepts a JSON
object with the **same field names the web UI sends** (`form_data`). Flags override
config values; keys you do not set keep the UI defaults. `--config` accepts inline
JSON, an `@path/to/file.json` reference, or a `.json` file path.

If you do not pass `--video/--audio` (or `--no-video/--no-audio`), they default
from the input type the same way the UI tabs do: video → both on, image → video
only, audio → audio only. A config value still wins over that default.

Covered fields include: `cols/rows/sid`, `enc_video/enc_audio`, `vid_format`,
`img_format`, `aud_format`, `vid_codec`, `vid_preset`, `vid_bitrate`,
`auto_quality_mode` (`smart|size`; default is `smart` — CRF + adaptive ceiling, up to +60% on H.264 encrypt and no headroom on decrypt — unless `--auto-quality-pct` is passed),
`auto_quality_pct`, `vid_bitrate_envelope`, `spatial_compression_mode`,
`zone_priority_strength`, `scramble_tune`, `grid_align` (`--grid-align off|8|16|32`), `guard_band` (`--guard-band off|0|1|2|4`), `color_invert` (`--color-invert off|full|blocks`), `temporal_split` (`--temporal-split off|2|4|6|8`), `temporal_interval` (`--temporal-interval <sec>`, default `1.0`), `use_gpu`, `resize_w/resize_h`,
`no_scale`, `center_path`, `center_size`, `video_encrypt_mode`,
`center_end_action`, `outer_end_action`, `center_aud_action`, `aud_sr`,
`aud_codec`, `aud_bitrate`, `aud_method`, `aud_splits`, `carrier_freq`,
`aud_track`, `vol_factor`/`vol_factor_bg`/`vol_factor_center`, `dual_track`,
`track_l_source`/`track_r_source`, `custom_audio_l`/`custom_audio_r`,
`track_l_enc`/`track_r_enc`, `patch_roi`, `patch_segments`, `patch_intervals`,
`roi_invert`, `optical_markers`, `marker_placement`, `export_svg`,
`export_timeline`, `generate_qr`, `save_key_file`, `key`.

`--vol` sets both `vol_factor` and `vol_factor_bg`; `--format`/`--codec`/
`--preset`/`--bitrate` are short aliases for the `vid_*` fields. Audio methods
`band_scramble` and `combined` are available headlessly even though the UI only
exposes `inversion`.

`aud_bitrate: "auto"` (also the default when omitted) selects the maximum
quality supported by the resolved `aud_codec`: 320k for AAC/MP3, 512k for
stereo Opus and 256k for mono Opus, and no bitrate flag for lossless FLAC/PCM.
If a codec cannot be muxed into `aud_format`, the best supported codec for that
container is selected automatically instead of writing an empty file.

`--encrypt-mode packed` (with `--center`) composites an **already-encrypted**
center video into the cover without scrambling either layer; audio scrambling
is forced off and the key carries `|em_pack` (no `|a` tag). Decrypting a packed
file outputs **only** the center video, zoomed to the full frame — decrypt that
extracted file with its own key afterwards. Inverted zones work the same in
every mode: `--patch-roi "[x1,y1,x2,y2]" --roi-invert --optical-markers` emits
`|opt_out_inv` and decrypts automatically from the stamped markers.

## Examples

```bash
# Simple image job, full key printed on stdout
python main.py --headless encrypt photo.png --cols 8 --rows 8 --seed 42 --out ./result

# Multi-file video job with a wave envelope and a center overlay
python main.py --headless --json encrypt a.mp4 b.mp4 \
  --center center.mp4 --video --no-audio \
  --wave '{"points":[1200,3000,1200]}' \
  --patch-segments @zones.json --generate-qr --out ./result

# Config-driven job (same JSON the UI would submit as form fields)
python main.py --headless --quiet encrypt a.mp4 --config job.json

# Decrypt with a key from a QR image
KEY=$(python main.py --headless --json qr scan locked_qr.png | python -c "import json,sys;print(json.load(sys.stdin)['key'])")
python main.py --headless decrypt ./result/locked_a.mp4 --key "$KEY" --out ./restored

# Colab: run after the clone/setup cell
!python main.py --headless probe /content/drive/MyDrive/clip.mp4
```

All three notebooks in `colab/` now include a **Step 3: Headless CLI** form cell.
It passes the command as an argument list (`subprocess` + `shlex`, no shell), so
filenames starting with `#` and keys containing `|` are not mangled; tick
`json_output` for a clean JSON result.

## What is intentionally not in the CLI

Browser-only presentation features have no headless equivalent and do not affect
processing: the file picker, tunnel/Colab status badge, layout preview, theme,
dev-mode gating (all dev outputs are plain booleans here), browser clipboard
(the key is printed/written to a file), system-player/folder reveal, session
cookies and progress-polling UI (progress is printed to stderr unless `--quiet`).
