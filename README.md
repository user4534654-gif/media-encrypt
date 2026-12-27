<div align="center">
  <img src="icon.png" width="250" alt="Media-Encrypt Logo">
</div>

# Media-Encrypt Studio

Welcome to **Media-Encrypt Studio**! This tool uses visual matrix scrambling and audio ring-modulation to completely encrypt your videos, images, and audio files locally. Features include custom grid size scrambling, center media overlay, advanced audio scramblers, and auto-generated SVG sequence numbered grids.

In **Center Video** mode, the **Packed** encryption target pastes an already-encrypted video into the center of a plain cover video untouched by this job; decrypting a packed file gives back just that inner video, zoomed to full frame. Spatial zones support **inverted** encryption (everything *outside* the marker box is scrambled, the inside stays clean), including coordinate-free optical-marker keys (`|opt_out_inv`). Downscaling to a smaller output resolution now uses anti-aliased area averaging, so a same-size 720p output no longer wastes its bitrate on aliased noise.

### ⚡ Auto Quality (target output size)

The **Video Quality & Format Settings** panel opens with an **Auto Quality** switch and a single slider: how much bigger (or smaller) the finished video should be than the source file (`-50% … +100%`, `0%` = the same size, `+20%` = 20% bigger). Everything else is derived from it:

- the size budget is split between the video and the audio stream,
- the bitrate is spent as CBR, so the encoded file really lands on the target (the measured size is reported after every job),
- out-of-range targets are clamped to the encoder limits and flagged,
- in Center mode the pasted video sets a quality floor, so the result can come out larger than the target.

Turn the switch off to drive the bitrate by hand. The 🌊 Dynamic Bitrate Wave (and the other encoder-level knobs) live in the **Extended** tab.

### 🖥️ Headless CLI

No UI needed: `python main.py --headless encrypt clip.mp4 --cols 8 --rows 8 --seed 42`.
The CLI reuses the same processing pipeline and routes as the web interface, supports
every UI option via flags or a `--config` JSON job, and prints the full key to stdout.
See [docs/HEADLESS_CLI.md](docs/HEADLESS_CLI.md) for commands, examples and exit codes.

---

# 🚀 QUICK START: DOWNLOAD THE READY-TO-USE WINDOWS .EXE!

**No Python installation is required!** If you are on Windows, you can download the fully compiled, self-contained desktop application directly from the **[Releases](../../releases)** page. Simply download `MediaEncryptStudio.exe` and run it to launch the studio instantly.

---

### 🛠️ Manual Installation Guide

If you prefer to run the application from the source code, please follow these steps:


**Clone or Download the Repository**: Download this project repository to your local machine and open your terminal (Command Prompt, PowerShell, or Bash) inside the project folder.

**Install Dependencies**: Run the following command to install the required libraries for mathematical, GUI, and media processing:
   ```bash
   pip install -r requirements.txt
   ```
   *(If that fails, you can install the individual libraries manually: `pip install Flask opencv-python numpy soundfile imageio-ffmpeg pillow pywebview`)*

**Run the Server**: Start the application by running:
   ```bash
   python main.py
   ```

5. **Access the App**: A native application window will open via `pywebview`. If the window does not appear, open your web browser and navigate to `http://127.0.0.1:5050` to use the studio.

---

## 📸 Screenshots

### 1.
![Screenshot 1](screenshot/screenshot1.png)

### 2.
![Screenshot 2](screenshot/screenshot2.png)