const upload = document.getElementById('mediaUpload');
const centerUpload = document.getElementById('centerVideoUpload');
const imageUpload = document.getElementById('imageUpload');
const centerImageUpload = document.getElementById('centerImageUpload');
const audioUpload = document.getElementById('audioUpload');
const decryptUpload = document.getElementById('decryptUpload');

const encVideo = document.getElementById('encVideo');
const encAudio = document.getElementById('encAudio');
const vidSettings = document.getElementById('vidSettings');
const audSettings = document.getElementById('audSettings');
const encParams = document.getElementById('encryptionParams');
const exportSection = document.getElementById('exportSettings');


function updateVisibility() {
    if (encVideo) {
        encVideo.checked ? (vidSettings.classList.remove('hidden'), encParams.classList.remove('hidden')) : (vidSettings.classList.add('hidden'), encParams.classList.add('hidden'));
    }
    if (encAudio) {
        encAudio.checked ? audSettings.classList.remove('hidden') : audSettings.classList.add('hidden');
    }
    if (encVideo && encAudio && exportSection) {
        (!encVideo.checked && !encAudio.checked) ? exportSection.classList.add('hidden') : exportSection.classList.remove('hidden');
    }
}

if (encVideo) encVideo.addEventListener('change', updateVisibility);
if (encAudio) encAudio.addEventListener('change', updateVisibility);

function setRatio(w, h) {
    origRatio = w / h;
    const resWEl = document.getElementById('resW');
    const resHEl = document.getElementById('resH');
    if (resWEl) resWEl.placeholder = w + " (Orig)";
    if (resHEl) resHEl.placeholder = h + " (Orig)";
    const lockEl = document.getElementById('aspectLock');
    if (lockEl && lockEl.checked && resWEl && resWEl.value && resHEl) {
        resHEl.value = evenDimension(resWEl.value / origRatio);
    }
}

// Video encoders (H.264 and most 4:2:0 codecs) reject odd dimensions.
// Keep the aspect-locked companion field even so the derived size is usable.
function evenDimension(v) {
    return Math.max(2, Math.floor(v / 2) * 2);
}

const resWInput = document.getElementById('resW');
const resHInput = document.getElementById('resH');
if (resWInput) {
    resWInput.addEventListener('input', function() {
        if (document.getElementById('aspectLock').checked && this.value) {
            const hInput = document.getElementById('resH');
            if (hInput) hInput.value = evenDimension(this.value / origRatio);
        }
    });
}
if (resHInput) {
    resHInput.addEventListener('input', function() {
        if (document.getElementById('aspectLock').checked && this.value) {
            const wInput = document.getElementById('resW');
            if (wInput) wInput.value = evenDimension(this.value * origRatio);
        }
    });
}
const aspectLockEl = document.getElementById('aspectLock');
if (aspectLockEl) {
    aspectLockEl.addEventListener('change', function() {
        if (this.checked && resWInput && resWInput.value && resHInput) {
            resHInput.value = evenDimension(resWInput.value / origRatio);
        }
    });
}

function setEncryptionMode(mode) {
    encryptionMode = mode;
    const normBtn = document.getElementById('modeNormal');
    const centBtn = document.getElementById('modeCenter');
    if (normBtn) normBtn.classList.toggle('active', mode === 'normal');
    if (centBtn) centBtn.classList.toggle('active', mode === 'center');
    
    const centerSection = document.getElementById('centerVideoSection');
    if (centerSection) {
        if (mode === 'center') centerSection.classList.remove('hidden');
        else centerSection.classList.add('hidden');
    }
    
    // The volume control lives in the timeline in Center mode and in the Audio
    // section otherwise; it must follow the mode switch.
    if (typeof relocateVolumeControl === 'function') relocateVolumeControl();
    saveAllSettings();
}

function setImageEncryptionMode(mode) {
    imgEncryptionMode = mode;
    const normBtn = document.getElementById('imgModeNormal');
    const centBtn = document.getElementById('imgModeCenter');
    if (normBtn) normBtn.classList.toggle('active', mode === 'normal');
    if (centBtn) centBtn.classList.toggle('active', mode === 'center');
    
    const centerSection = document.getElementById('centerImageSection');
    if (centerSection) {
        if (mode === 'center') centerSection.classList.remove('hidden');
        else centerSection.classList.add('hidden');
    }
    saveAllSettings();
}

function setImageFormat(format) {
    // Normalize the saved format so .jpeg and .jpg are treated identically.
    if (format === '.jpeg') format = '.jpg';
    activeImageFormat = format;
    // Map logical format -> actual button element id (JPEG button is imgFmtJpeg).
    const fmtButtons = {
        'auto': 'imgFmtAuto',
        '.png': 'imgFmtPng',
        '.avif': 'imgFmtAvif',
        '.jpg': 'imgFmtJpeg',
        '.webp': 'imgFmtWebp'
    };
    Object.entries(fmtButtons).forEach(([fmt, id]) => {
        const btn = document.getElementById(id);
        if (btn) btn.classList.toggle('active', fmt === format);
    });
    saveAllSettings();
}

function setMediaTypeTab(type) {
    if (type === 'patch') type = 'video';
    activeMediaType = type;
    const vTab = document.getElementById('mediaTabVideo');
    const pTab = document.getElementById('mediaTabPatch');
    const iTab = document.getElementById('mediaTabImage');
    const aTab = document.getElementById('mediaTabAudio');
    if (vTab) vTab.classList.toggle('active', type === 'video');
    if (pTab) pTab.classList.toggle('active', false);
    if (iTab) iTab.classList.toggle('active', type === 'image');
    if (aTab) aTab.classList.toggle('active', type === 'audio');
    
    const vStudio = document.getElementById('videoStudio');
    const pStudio = document.getElementById('patchStudio');
    const iStudio = document.getElementById('imageStudio');
    const aStudio = document.getElementById('audioStudio');
    if (vStudio) vStudio.classList.toggle('hidden', type !== 'video');
    if (pStudio) pStudio.classList.toggle('hidden', type !== 'patch');
    if (iStudio) iStudio.classList.toggle('hidden', type !== 'image');
    if (aStudio) aStudio.classList.toggle('hidden', type !== 'audio');
    saveAllSettings();
}

function switchMainTab(tab) {
    activeMainTab = tab;
    
    const encBtn = document.getElementById('tabBtnEncrypt');
    const decBtn = document.getElementById('tabBtnDecrypt');
    const vltBtn = document.getElementById('tabBtnVault');
    if (encBtn) encBtn.classList.toggle('active', tab === 'encrypt');
    if (decBtn) decBtn.classList.toggle('active', tab === 'decrypt');
    if (vltBtn) vltBtn.classList.toggle('active', tab === 'vault');
    
    const encCont = document.getElementById('tabContentEncrypt');
    const decCont = document.getElementById('tabContentDecrypt');
    const vltCont = document.getElementById('tabContentVault');
    if (encCont) encCont.classList.toggle('hidden', tab !== 'encrypt');
    if (decCont) decCont.classList.toggle('hidden', tab !== 'decrypt');
    if (vltCont) vltCont.classList.toggle('hidden', tab !== 'vault');
    
    if (tab === 'vault') {
        loadVault();
    }
}

function toggleTheme(isDark) {
    document.body.classList.toggle('ios-dark-theme', isDark);
    localStorage.setItem('ios-dark-theme', isDark ? 'true' : 'false');
    saveAllSettings();
}

// Developer mode: reveals dev-only UI (settings import/export, SVG grids,
// QR codes, timeline exports) and enables those outputs. Off by default;
// persisted separately from the settings preset so a preset import can
// never silently flip it.
function isDevMode() {
    try {
        return document.body.classList.contains('dev-mode');
    } catch (e) {
        return false;
    }
}

function syncDevModeBtn() {
    try {
        const btn = document.getElementById('devModeBtn');
        if (btn) btn.textContent = isDevMode() ? '🛠️ Dev: On' : '🛠️ Dev: Off';
    } catch (e) {}
}

function toggleDevMode() {
    const on = !isDevMode();
    document.body.classList.toggle('dev-mode', on);
    try {
        localStorage.setItem('media_encrypt_devmode_v20', on ? 'true' : 'false');
    } catch (e) {}
    syncDevModeBtn();
}

function toggleFullscreen() {
    const btn = document.getElementById('fullscreenBtn');
    
    // Check if running inside pywebview wrapper
    if (window.pywebview && window.pywebview.api && window.pywebview.api.toggle_fullscreen) {
        window.pywebview.api.toggle_fullscreen().then(isFullscreen => {
            if (btn) {
                btn.innerText = isFullscreen ? "Exit Fullscreen 🖥️" : "Fullscreen 🖥️";
            }
        }).catch(err => {
            console.error("Webview fullscreen error:", err);
        });
    } else {
        // Fallback to normal browser Fullscreen API
        if (!document.fullscreenElement) {
            document.documentElement.requestFullscreen().then(() => {
                if (btn) btn.innerText = "Exit Fullscreen 🖥️";
            }).catch(err => {
                console.error("Error enabling fullscreen:", err);
            });
        } else {
            document.exitFullscreen().then(() => {
                if (btn) btn.innerText = "Fullscreen 🖥️";
            });
        }
    }
}

// Check Decryption Key to show Badge
const decKeyInput = document.getElementById('decKey');
if (decKeyInput) {
    decKeyInput.addEventListener('input', function() {
        const val = this.value || '';
        const badge = document.getElementById('decKeyModeBadge');
        const patchBadge = document.getElementById('decKeyPatchBadge');
        const cleanVal = val.replace(/\s+/g, '');
        
        if (badge) {
            if (cleanVal.includes('|c') || cleanVal.includes('|c|')) {
                badge.classList.remove('hidden');
            } else {
                badge.classList.add('hidden');
            }
        }

        if (patchBadge) {
            if (cleanVal.includes('|patch:') || cleanVal.includes('|p:')) {
                patchBadge.classList.remove('hidden');
            } else {
                patchBadge.classList.add('hidden');
            }
        }
    });
}

function switchFolder(folder) {
    activeFolder = folder;
    const inTab = document.getElementById('folderTabInput');
    const encTab = document.getElementById('folderTabEncrypted');
    const decTab = document.getElementById('folderTabDecrypted');
    if (inTab) inTab.classList.toggle('active', folder === 'input');
    if (encTab) encTab.classList.toggle('active', folder === 'encrypted');
    if (decTab) decTab.classList.toggle('active', folder === 'decrypted');
    loadVault();
}

async function openActiveFolder() {
    await fetch('/api/open_folder', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ folder: activeFolder })
    });
}

if (upload) {
    upload.addEventListener('change', (e) => {
        const files = Array.from(e.target.files);
        const list = document.getElementById('fileList');
        if (list) list.innerText = files.map(f => f.name).join(', ');
        displayUploadVideoBitrate(files);
        if (!files.length) return;
        
        const url = URL.createObjectURL(files[0]);
        if (files[0].type.startsWith('video/')) {
            const vid = document.createElement('video');
            vid.onloadedmetadata = () => setRatio(vid.videoWidth, vid.videoHeight);
            vid.src = url;
        }
    });
}

// Show the uploaded video bitrate immediately, before any processing starts.
// Probes BOTH the background and the center video: Auto bitrate encodes the
// composited frame (both sources), so it picks max(background, center).
function probeFileKbps(file) {
    return new Promise((resolve) => {
        if (!file || !file.type || !file.type.startsWith('video/')) return resolve(null);
        const url = URL.createObjectURL(file);
        const vid = document.createElement('video');
        vid.preload = 'metadata';
        vid.onloadedmetadata = () => {
            let kbps = null;
            let duration = null;
            if (isFinite(vid.duration) && vid.duration > 0) duration = vid.duration;
            if (duration && file.size > 0) {
                kbps = Math.max(1, Math.round((file.size * 8) / duration / 1000));
            }
            URL.revokeObjectURL(url);
            resolve({ kbps, duration });
        };
        vid.onerror = () => {
            URL.revokeObjectURL(url);
            resolve(null);
        };
        vid.src = url;
    });
}

async function refreshUploadBitrateInfo() {
    const infoEl = document.getElementById('uploadVideoBitrateInfo');
    if (!infoEl) return;
    const mainFiles = (typeof upload !== 'undefined' && upload && upload.files)
        ? Array.from(upload.files).filter(f => f.type.startsWith('video/')) : [];
    const centerFiles = (typeof centerUpload !== 'undefined' && centerUpload && centerUpload.files)
        ? Array.from(centerUpload.files).filter(f => f.type.startsWith('video/')) : [];
    if (!mainFiles.length && !centerFiles.length) {
        infoEl.style.display = 'none';
        infoEl.innerHTML = '';
        return;
    }
    infoEl.style.display = 'block';
    infoEl.innerHTML = 'Computing upload bitrate…';
    const rows = [];
    let best = 0;
    let bgBest = 0, centerBest = 0, durationSec = null;
    let sizeBytes = 0;
    for (const file of mainFiles) {
        const probe = await probeFileKbps(file);
        const kbps = probe ? probe.kbps : null;
        if (probe && probe.duration && durationSec === null) durationSec = probe.duration;
        if (!sizeBytes && file.size) sizeBytes = file.size;
        if (kbps) {
            best = Math.max(best, kbps);
            bgBest = Math.max(bgBest, kbps);
            rows.push(`<div style="font-size: 12px; color: #007aff;">📊 ${file.name} — upload bitrate: ${kbps} kbps</div>`);
        }
    }
    for (const file of centerFiles) {
        const probe = await probeFileKbps(file);
        const kbps = probe ? probe.kbps : null;
        if (kbps) {
            best = Math.max(best, kbps);
            centerBest = Math.max(centerBest, kbps);
            rows.push(`<div style="font-size: 12px; color: #c0392b;">📊 Center ${file.name} — upload bitrate: ${kbps} kbps</div>`);
        }
    }
    // Remember the probed sources so the Wave editor can seed
    // left = background, right = center video out of the box, and map
    // wave points to seconds for time-varying Zone Priority steering.
    // sizeBytes feeds the Auto Quality size target estimate.
    try { window._lastBitrates = { bg: bgBest, center: centerBest, max: best, durationSec: durationSec, sizeBytes: sizeBytes }; } catch (e) {}
    if (typeof updateAutoQualityReadout === 'function') {
        try { updateAutoQualityReadout(); } catch (e) {}
    }
    if (best > 0 && (mainFiles.length + centerFiles.length) > 1) {
        rows.push(`<div style="font-size: 12px; font-weight: 700; color: #2e7d32;">⚡ Auto will encode at max = ${best} kbps (covers the sharper source)</div>`);
    } else if (best > 0 && centerFiles.length > 0) {
        rows.push(`<div style="font-size: 12px; font-weight: 700; color: #2e7d32;">⚡ Auto will encode at max = ${best} kbps</div>`);
    }
    infoEl.innerHTML = rows.join('');
}

function displayUploadVideoBitrate(files) {
    refreshUploadBitrateInfo();
}

if (centerUpload) {
    centerUpload.addEventListener('change', (e) => {
        const files = Array.from(e.target.files);
        const list = document.getElementById('centerFileList');
        if (list) list.innerText = files.map(f => f.name).join(', ');
        refreshUploadBitrateInfo();
    });
}

if (imageUpload) {
    imageUpload.addEventListener('change', (e) => {
        const files = Array.from(e.target.files);
        const list = document.getElementById('imageList');
        if (list) list.innerText = files.map(f => f.name).join(', ');
    });
}

if (centerImageUpload) {
    centerImageUpload.addEventListener('change', (e) => {
        const files = Array.from(e.target.files);
        const list = document.getElementById('centerImageList');
        if (list) list.innerText = files.map(f => f.name).join(', ');
    });
}

if (audioUpload) {
    audioUpload.addEventListener('change', (e) => {
        const files = Array.from(e.target.files);
        const list = document.getElementById('audioList');
        if (list) list.innerText = files.map(f => f.name).join(', ');
    });
}

if (decryptUpload) {
    decryptUpload.addEventListener('change', (e) => {
        const files = Array.from(e.target.files);
        const list = document.getElementById('decryptFileList');
        if (list) list.innerText = files.map(f => f.name).join(', ');
    });
}

const bitSlider = document.getElementById('v_bit_slider');
const bitVal = document.getElementById('v_bit_val');
const bitLabel = document.getElementById('v_bit_label_text');
if (bitSlider && bitVal && bitLabel) {
    bitSlider.addEventListener('input', function() {
        bitVal.innerText = this.value + 'k';
        bitLabel.textContent = 'Max Dynamic Bitrate: ' + this.value + 'k';
    });
}

const freqSlider = document.getElementById('carrier_freq_slider');
const freqVal = document.getElementById('carrier_freq_val');
const freqLabel = document.getElementById('carrier_freq_label');
if (freqSlider && freqVal && freqLabel) {
    freqSlider.addEventListener('input', function() {
        freqVal.innerText = this.value + ' Hz';
        freqLabel.innerText = 'Carrier Frequency: ' + this.value + ' Hz';
    });
}

// Audio sample rate sliders (Standard Inversion & others)
function syncAudioSrLabel(which) {
    const slider = which === 'video' ? document.getElementById('a_sr_slider') : document.getElementById('audio_sr_slider');
    const val = which === 'video' ? document.getElementById('a_sr_val') : document.getElementById('audio_sr_val');
    if (slider && val) val.innerText = slider.value + ' Hz';
}

function toggleAudioSrAuto(isAuto, which) {
    const container = which === 'video' ? document.getElementById('aSrSliderContainer') : document.getElementById('audioSrSliderContainer');
    if (container) container.style.display = isAuto ? 'none' : 'flex';
    if (typeof saveAllSettings === 'function') saveAllSettings();
}

// Audio bitrate limits mirror core/metadata_prober.py AUDIO_CODEC_LIMITS.
// Auto always resolves to the best bitrate the selected codec supports.
const AUDIO_CODEC_QUALITY = {
    auto:       { min: 32, max: 512, step: 32, def: 512, lossless: false },
    aac:        { min: 32, max: 320, step: 32, def: 320, lossless: false },
    libmp3lame: { min: 32, max: 320, step: 32, def: 320, lossless: false },
    libopus:    { min: 32, max: 512, step: 32, def: 512, lossless: false },
    flac:       { lossless: true },
    pcm_s16le:  { lossless: true }
};

function getCodecBitrateConfig(codec) {
    return AUDIO_CODEC_QUALITY[String(codec || 'auto').toLowerCase()] || AUDIO_CODEC_QUALITY.aac;
}

function getAudioQualityElements(which) {
    const prefix = which === 'video' ? 'a' : 'audio';
    const upper = which === 'video' ? 'aBit' : 'audioBit';
    return {
        codec: document.getElementById(prefix + '_codec'),
        slider: document.getElementById(prefix + '_bit_slider'),
        val: document.getElementById(prefix + '_bit_val'),
        label: document.getElementById(prefix + '_bit_label'),
        auto: document.getElementById(prefix + '_bit_auto'),
        container: document.getElementById(upper + 'SliderContainer')
    };
}

function refreshAudioBitrateUI(which, resetToBest) {
    const els = getAudioQualityElements(which);
    if (!els.codec || !els.slider) return;
    const config = getCodecBitrateConfig(els.codec.value);
    const selected = els.codec.options && els.codec.options[els.codec.selectedIndex];
    const codecName = selected ? selected.text.split(' (')[0].trim() : 'Codec';

    if (config.lossless) {
        // Auto stays checked for lossless codecs so the form submits 'auto'
        // and never a meaningless placeholder bitrate.
        if (els.auto) { els.auto.checked = true; els.auto.disabled = true; }
        els.slider.disabled = true;
        if (els.container) els.container.style.display = 'none';
        if (els.val) els.val.innerText = 'Lossless';
        if (els.label) {
            els.label.innerHTML = `Audio Bitrate: Auto · Lossless (${codecName})<span class="help-tip">❔<span class="tooltip-text">${codecName} is lossless/uncompressed: no bitrate setting is needed, maximum quality is preserved.</span></span>`;
        }
        return;
    }

    if (els.auto) els.auto.disabled = false;
    els.slider.disabled = false;
    els.slider.min = config.min;
    els.slider.max = config.max;
    els.slider.step = config.step;
    const current = parseInt(els.slider.value, 10);
    if (resetToBest || !Number.isFinite(current) || current < config.min || current > config.max) {
        els.slider.value = config.def;
    }

    const isAuto = els.auto ? els.auto.checked : false;
    if (els.container) els.container.style.display = isAuto ? 'none' : 'flex';
    const bestText = els.codec.value === 'libopus'
        ? '512k stereo / 256k mono'
        : els.codec.value === 'auto'
            ? '320k AAC & MP3, 512k Opus'
            : `${config.def}k`;
    if (els.val) els.val.innerText = els.slider.value + 'k';
    if (els.label) {
        if (isAuto) {
            els.label.innerHTML = `Audio Bitrate: Auto · Best for ${codecName} (${bestText})<span class="help-tip">❔<span class="tooltip-text">Automatically uses the highest quality supported by the selected codec and output format. Mono Opus is limited to 256k by the encoder.</span></span>`;
        } else {
            els.label.innerHTML = `Audio Bitrate: ${els.slider.value}k · ${codecName} (max ${config.max}k)<span class="help-tip">❔<span class="tooltip-text">Manual bitrate, clamped to the selected codec's maximum. Turn Auto on for the best quality without guesswork.</span></span>`;
        }
    }
}

function onAudioCodecChanged(which) {
    const els = getAudioQualityElements(which);
    if (!els.codec || !els.slider) return;
    // Switching codec resets to that codec's best quality: a bitrate from the
    // previous codec must never leak into the new one.
    if (els.auto) els.auto.checked = true;
    refreshAudioBitrateUI(which, true);
    if (typeof saveAllSettings === 'function') saveAllSettings();
}

function syncAudioBitLabel(which) {
    refreshAudioBitrateUI(which, false);
}

function toggleAudioBitAuto(isAuto, which) {
    const els = getAudioQualityElements(which);
    if (els.auto) els.auto.checked = !!isAuto;
    refreshAudioBitrateUI(which, false);
    if (typeof saveAllSettings === 'function') saveAllSettings();
}

// Containers only accept certain encoders (mirrors AUDIO_CONTAINER_CODECS in
// core/metadata_prober.py). Switching format replaces an unsupported codec so
// the UI never promises an encoding that FFmpeg cannot mux.
const AUDIO_CONTAINER_CODECS = {
    '.wav': ['pcm_s16le', 'flac'],
    '.mp3': ['libmp3lame'],
    '.ogg': ['libopus', 'flac'],
    '.flac': ['flac'],
    '.m4a': ['aac']
};

function syncCodecWithContainer(which) {
    const fmtId = which === 'video' ? 'v_fmt' : 'audio_fmt';
    const fmtEl = document.getElementById(fmtId);
    const els = getAudioQualityElements(which);
    if (!fmtEl || !els.codec) return;
    const fmt = fmtEl.value;
    let allowed = AUDIO_CONTAINER_CODECS[fmt];
    if (which === 'video' && fmt === '.webm') allowed = ['libopus'];
    if (!allowed || allowed.includes(els.codec.value)) return;
    els.codec.value = allowed[0];
    onAudioCodecChanged(which);
}

const aBitSlider = document.getElementById('a_bit_slider');
if (aBitSlider) {
    aBitSlider.addEventListener('input', function() {
        syncAudioBitLabel('video');
    });
}

const audioBitSlider = document.getElementById('audio_bit_slider');
if (audioBitSlider) {
    audioBitSlider.addEventListener('input', function() {
        syncAudioBitLabel('audio');
    });
}

const aSrSlider = document.getElementById('a_sr_slider');
if (aSrSlider) {
    aSrSlider.addEventListener('input', function() {
        syncAudioSrLabel('video');
    });
}

const audioSrSlider = document.getElementById('audio_sr_slider');
if (audioSrSlider) {
    audioSrSlider.addEventListener('input', function() {
        syncAudioSrLabel('audio');
    });
}

const volSlider = document.getElementById('vol_factor_slider');
const volVal = document.getElementById('vol_factor_val');
const volLabel = document.getElementById('vol_factor_label');
if (volSlider && volVal && volLabel) {
    volSlider.addEventListener('input', function() {
        volVal.innerText = this.value + '%';
        volLabel.innerText = 'Encrypted Audio Volume: ' + this.value + '%';
    });
}

const audVolSlider = document.getElementById('aud_vol_factor_slider');
const audVolVal = document.getElementById('aud_vol_factor_val');
const audVolLabel = document.getElementById('aud_vol_factor_label');
if (audVolSlider && audVolVal && audVolLabel) {
    audVolSlider.addEventListener('input', function() {
        audVolVal.innerText = this.value + '%';
        audVolLabel.innerText = 'Encrypted Audio Volume: ' + this.value + '%';
    });
}

function toggleAudioMethodFields() {
    const method = document.getElementById('aud_method').value;
    const splitsRow = document.getElementById('aud_splits_row');
    const seedRow = document.getElementById('aud_seed_row');
    const carrierRow = document.getElementById('carrier_freq_row');
    
    if (method === 'band_scramble') {
        if (splitsRow) splitsRow.style.display = 'block';
        if (seedRow) seedRow.style.display = 'block';
        if (carrierRow) carrierRow.style.display = 'none';
    } else if (method === 'combined') {
        if (splitsRow) splitsRow.style.display = 'block';
        if (seedRow) seedRow.style.display = 'block';
        if (carrierRow) carrierRow.style.display = 'block';
    } else {
        if (splitsRow) splitsRow.style.display = 'none';
        if (seedRow) seedRow.style.display = 'none';
        if (carrierRow) carrierRow.style.display = 'block';
    }
}

function toggleVideoAudioMethodFields() {
    const method = document.getElementById('v_aud_method').value;
    const splitsRow = document.getElementById('v_aud_splits_row');
    
    if (method === 'band_scramble' || method === 'combined') {
        if (splitsRow) splitsRow.style.display = 'block';
    } else {
        if (splitsRow) splitsRow.style.display = 'none';
    }
}

function replaceEmojisInDOM(emojiMap) {
    const emojis = Object.keys(emojiMap);
    if (emojis.length === 0) return;

    // Normalize emoji mapping to handle standard and variation-selector (\ufe0f) variations
    const normalizedMap = {};
    const escapedPatterns = [];

    // Sort by length descending to match longer multi-character emojis first
    emojis.sort((a, b) => b.length - a.length);

    for (let e of emojis) {
        const base = e.replace(/\ufe0f/g, '');
        normalizedMap[base] = emojiMap[e];
        normalizedMap[base + '\ufe0f'] = emojiMap[e];

        const escapedBase = base.replace(/[-\/\\^$*+?.()|[\]{}]/g, '\\$&');
        // Match the base emoji with an optional variation selector
        escapedPatterns.push(escapedBase + '\\ufe0f?');
    }

    // Use 'gu' flags for correct surrogate pair / unicode parsing
    const regex = new RegExp(`(${escapedPatterns.join('|')})`, 'gu');

    function walk(node) {
        if (node.nodeType === Node.TEXT_NODE) {
            const text = node.nodeValue;
            // Reset regex state since it's global
            regex.lastIndex = 0;
            if (regex.test(text)) {
                const parent = node.parentNode;
                if (!parent || ['SCRIPT', 'STYLE', 'TEXTAREA', 'INPUT', 'SELECT'].includes(parent.tagName)) return;
                
                regex.lastIndex = 0;
                const parts = text.split(regex);
                const fragment = document.createDocumentFragment();
                
                for (let part of parts) {
                    if (normalizedMap[part]) {
                        const img = document.createElement('img');
                        img.src = `/static/icons/${normalizedMap[part]}`;
                        img.className = 'custom-emoji-icon';
                        img.alt = part;
                        fragment.appendChild(img);
                    } else if (part) {
                        fragment.appendChild(document.createTextNode(part));
                    }
                }
                parent.replaceChild(fragment, node);
            }
        } else {
            const children = Array.from(node.childNodes);
            for (let child of children) {
                walk(child);
            }
        }
    }
    walk(document.body);
}

async function loadCustomIcons() {
    try {
        const response = await fetch('/api/icons');
        if (!response.ok) return;
        const emojiMap = await response.json();
        if (emojiMap && Object.keys(emojiMap).length > 0) {
            replaceEmojisInDOM(emojiMap);
            const observer = new MutationObserver((mutations) => {
                let check = false;
                for (let mutation of mutations) {
                    if (mutation.addedNodes.length > 0) {
                        check = true;
                        break;
                    }
                }
                if (check) {
                    replaceEmojisInDOM(emojiMap);
                }
            });
            observer.observe(document.body, { childList: true, subtree: true });
        }
    } catch (e) {
        console.error("Error loading custom icons:", e);
    }
}

window.addEventListener('DOMContentLoaded', () => {
    loadAllSettings();
    initAutoSave();
    loadCustomIcons();
    syncDevModeBtn();
    switchMainTab('encrypt');
    switchFolder('input');
});

// Global hotkey to save the debug log (Ctrl+Shift+D)
document.addEventListener('keydown', function(event) {
    if (event.ctrlKey && event.shiftKey && event.key.toLowerCase() === 'd') {
        event.preventDefault();
        fetch('/api/save_debug_log', { method: 'POST' })
            .then(res => res.json())
            .then(data => {
                if (data.success) {
                    alert('Debug log saved successfully to: ' + data.path);
                } else {
                    alert('Failed to save debug log: ' + data.error);
                }
            })
            .catch(err => {
                console.error('Error saving debug log:', err);
                alert('Error sending request to save debug log: ' + err);
            });
    }
});

// Background heartbeat to keep the active session registered on the server (run every 5 seconds)
setInterval(() => {
    fetch('/api/heartbeat').catch(() => {});
}, 5000);

// Collapsible UI panels toggler
function toggleSection(triggerId, contentId) {
    const trigger = document.getElementById(triggerId);
    const content = document.getElementById(contentId);
    if (!trigger || !content) return;
    if (trigger.classList.contains('disabled')) return;

    const isActive = trigger.classList.contains('active');
    if (isActive) {
        trigger.classList.remove('active');
        content.classList.add('hidden');
    } else {
        trigger.classList.add('active');
        content.classList.remove('hidden');
    }
    saveAllSettings();
}

function onEncAudioToggle(checked) {
    const header = document.getElementById('audCollapseHeader');
    const content = document.getElementById('audCollapseContent');
    if (header) {
        header.classList.toggle('disabled', !checked);
    }
    if (!checked && content) {
        if (header) header.classList.remove('active');
        content.classList.add('hidden');
    }
    if (typeof saveAllSettings === 'function') saveAllSettings();
}

function onEnableSpatialZonesToggle(checked) {
    const header = document.getElementById('spatialZonesCollapseHeader');
    const content = document.getElementById('spatialZonesCollapseContent');
    if (header) {
        header.classList.toggle('disabled', !checked);
    }
    if (checked) {
        if (header) header.classList.add('active');
        if (content) content.classList.remove('hidden');
        if (typeof toggleSpatialZonesEditor === 'function') toggleSpatialZonesEditor(true);
    } else {
        if (header) header.classList.remove('active');
        if (content) content.classList.add('hidden');
        if (typeof toggleSpatialZonesEditor === 'function') toggleSpatialZonesEditor(false);
    }
    if (typeof saveAllSettings === 'function') saveAllSettings();
}

document.addEventListener('DOMContentLoaded', () => {
    const encAudioCb = document.getElementById('encAudio');
    if (encAudioCb) {
        const header = document.getElementById('audCollapseHeader');
        if (header) header.classList.toggle('disabled', !encAudioCb.checked);
    }
    const spatialCb = document.getElementById('enableSpatialZones');
    if (spatialCb) {
        const header = document.getElementById('spatialZonesCollapseHeader');
        if (header) header.classList.toggle('disabled', !spatialCb.checked);
    }
});

// ── MINI TERMINAL & URL STREAMING HANDLERS ────────────────────────────────────
let activeDownloadEventSources = {};

function closeTerminal(terminalId) {
    const term = document.getElementById(terminalId);
    if (term) term.classList.add('hidden');
    if (activeDownloadEventSources[terminalId]) {
        try { activeDownloadEventSources[terminalId].close(); } catch(e) {}
        delete activeDownloadEventSources[terminalId];
    }
}

function triggerUrlDownload(mediaType, isCenter = false) {
    let inputId = 'videoUrlInput';
    let termId = 'videoTerminal';
    let logId = 'videoTerminalLog';
    let defaultTool = 'yt-dlp';

    if (mediaType === 'video') {
        inputId = isCenter ? 'centerVideoUrlInput' : 'videoUrlInput';
        termId = isCenter ? 'centerVideoTerminal' : 'videoTerminal';
        logId = isCenter ? 'centerVideoTerminalLog' : 'videoTerminalLog';
        defaultTool = 'yt-dlp';
    } else if (mediaType === 'image') {
        inputId = isCenter ? 'centerImageUrlInput' : 'imageUrlInput';
        termId = isCenter ? 'centerImageTerminal' : 'imageTerminal';
        logId = isCenter ? 'centerImageTerminalLog' : 'imageTerminalLog';
        defaultTool = 'requests';
    } else if (mediaType === 'audio') {
        inputId = 'audioUrlInput';
        termId = 'audioTerminal';
        logId = 'audioTerminalLog';
        defaultTool = 'yt-dlp';
    }

    const inputEl = document.getElementById(inputId);
    const termEl = document.getElementById(termId);
    const logEl = document.getElementById(logId);

    if (!inputEl || !inputEl.value.trim()) {
        alert("Please enter a URL or command arguments.");
        return;
    }

    const rawCmd = inputEl.value.trim();

    // Reveal mini terminal window
    if (termEl) termEl.classList.remove('hidden');
    if (logEl) {
        logEl.textContent = `[Connecting to download stream for ${mediaType} (${isCenter ? 'Center' : 'Primary'})...]\n`;
    }

    // Close any previous stream on this terminal
    if (activeDownloadEventSources[termId]) {
        try { activeDownloadEventSources[termId].close(); } catch(e) {}
    }

    const streamUrl = `/api/download/stream?cmd=${encodeURIComponent(rawCmd)}&tool=${defaultTool}&media_type=${mediaType}&is_center=${isCenter}`;
    const es = new EventSource(streamUrl);
    activeDownloadEventSources[termId] = es;

    es.onmessage = function(event) {
        try {
            const data = JSON.parse(event.data);
            if (data.type === 'stdout' || data.type === 'stderr') {
                if (logEl) {
                    logEl.textContent += data.line;
                    logEl.scrollTop = logEl.scrollHeight;
                }
            } else if (data.type === 'completed') {
                es.close();
                delete activeDownloadEventSources[termId];

                if (data.status === 'success' && data.files && data.files.length > 0) {
                    const firstFile = data.files[0];
                    if (logEl) {
                        logEl.textContent += `\n>> Auto-selected '${firstFile}' for encryption.\n`;
                        logEl.scrollTop = logEl.scrollHeight;
                    }
                    inputEl.value = '';
                    // Auto select the first downloaded file
                    selectVaultFileDirectly(firstFile, mediaType, isCenter);
                }
                if (typeof loadVault === 'function' && activeFolder === 'input') {
                    loadVault();
                }
            }
        } catch (err) {
            console.error("Error parsing download stream message:", err);
        }
    };

    es.onerror = function(err) {
        if (logEl) {
            logEl.textContent += "\n[Stream disconnected]\n";
            logEl.scrollTop = logEl.scrollHeight;
        }
        es.close();
        delete activeDownloadEventSources[termId];
    };
}

function onEnableImgSpatialZonesToggle(enabled) {
    const header = document.getElementById('imgSpatialZonesCollapseHeader');
    const content = document.getElementById('imgSpatialZonesCollapseContent');
    if (!enabled) {
        header.classList.add('disabled');
        header.classList.remove('active');
        content.classList.add('hidden');
    } else {
        header.classList.remove('disabled');
        header.classList.add('active');
        content.classList.remove('hidden');
    }
}

