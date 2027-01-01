// auto_quality.js — Auto Quality: one slider drives the whole encode.
//
// The Auto Quality slider expresses the desired output size as a delta
// against the INPUT file size (0% = same size, +20% = 20% bigger). The
// backend turns that into a bitrate plan (core/auto_quality.py); this file
// owns the UI: the switch, the slider, the live estimate and the conflict
// with the 🌊 wave (an explicit wave replaces the size target).

const AUTO_QUALITY_MIN_PCT = -50;
const AUTO_QUALITY_MAX_PCT = 100;
const AUTO_QUALITY_MIN_KBPS = 100;
const AUTO_QUALITY_MAX_KBPS = 25000;
const AUTO_QUALITY_OVERHEAD_RATIO = 0.02;
const SMART_AUTO_ENCRYPT_HEADROOM = 0.60;

function smartAutoCodecMultiplier(codec) {
    const c = String(codec || '').toLowerCase();
    if (c.includes('x265') || c.includes('hevc') || c.includes('h265')) return 0.75;
    if (c.includes('vp9') || c.includes('libvpx')) return 0.75;
    if (c.includes('av1') || c.includes('libaom') || c.includes('svtav1')) return 0.65;
    return 1.0;
}

function smartAutoPctForCodec(codec) {
    const mult = smartAutoCodecMultiplier(codec);
    const ratio = Math.max(1.0, (1.0 + SMART_AUTO_ENCRYPT_HEADROOM) * mult);
    return Math.round((ratio - 1.0) * 100);
}

let autoQualityLastVideoKbps = 0;
let vidQualityMode = 'auto';        // strictly 'auto' | 'manual'
let manualRateSource = 'size';      // inside manual: 'size' (% slider) | 'bitrate' (slider / wave)

// ── State helpers ────────────────────────────────────────────────────────────

function getQualityMode() {
    return vidQualityMode === 'manual' ? 'manual' : 'auto';
}

function autoQualityIsEnabled() {
    return vidQualityMode === 'auto' || manualRateSource === 'size';
}

function autoQualityPct() {
    if (vidQualityMode === 'auto') return 0;
    const el = document.getElementById('autoQualityPct');
    let v = el ? parseInt(el.value, 10) : 0;
    if (!isFinite(v)) v = 0;
    return Math.max(AUTO_QUALITY_MIN_PCT, Math.min(AUTO_QUALITY_MAX_PCT, v));
}

function getAutoQualityState() {
    if (vidQualityMode === 'auto') {
        return { enabled: true, mode: 'smart', pct: 0 };
    }
    return { enabled: manualRateSource === 'size', mode: 'size', pct: autoQualityPct() };
}

// ── Mode switching ──────────────────────────────────────────────────────────

function setQualityMode(mode, skipSave) {
    // Strictly one of 'auto' or 'manual' — cannot select both or turn both off.
    vidQualityMode = (mode === 'manual') ? 'manual' : 'auto';
    const isManual = (vidQualityMode === 'manual');

    const autoBtn = document.getElementById('vidQualityModeAuto');
    const manualBtn = document.getElementById('vidQualityModeManual');
    if (autoBtn) {
        autoBtn.classList.toggle('active', !isManual);
        autoBtn.setAttribute('aria-checked', String(!isManual));
    }
    if (manualBtn) {
        manualBtn.classList.toggle('active', isManual);
        manualBtn.setAttribute('aria-checked', String(isManual));
    }

    const summaryCard = document.getElementById('autoQualitySummaryCard');
    const manualPanel = document.getElementById('manualQualityPanel');
    if (summaryCard) summaryCard.classList.toggle('hidden', isManual);
    if (manualPanel) manualPanel.classList.toggle('hidden', !isManual);

    if (!isManual) {
        const env = document.getElementById('vid_bitrate_envelope');
        if (env && env.value) {
            if (typeof clearBitrateWave === 'function') clearBitrateWave();
            else env.value = '';
        }
    }

    _syncManualRateBadges();
    updateAutoQualityWaveState();
    updateAutoQualityReadout();
    if (!skipSave && typeof saveAllSettings === 'function') {
        try { saveAllSettings(); } catch (e) {}
    }
}

function _syncManualRateBadges() {
    const sizeActive = (manualRateSource === 'size');
    const sizeBadge = document.getElementById('manualSizeActiveBadge');
    const bitBadge = document.getElementById('manualBitrateActiveBadge');
    const body = document.getElementById('autoQualityBody');
    if (sizeBadge) sizeBadge.style.display = sizeActive ? 'inline' : 'none';
    if (bitBadge) bitBadge.style.display = sizeActive ? 'none' : 'inline';
    if (body) body.classList.toggle('auto-quality-disabled', !sizeActive);
}

// Legacy compatibility bridge (called by bitrate_wave.js, settings.js, etc.):
// setAutoQualityEnabled(true)  -> size-target active (or Auto if in auto mode)
// setAutoQualityEnabled(false) -> switches into Manual mode with bitrate/wave active
function setAutoQualityEnabled(on, skipSave) {
    if (on) {
        manualRateSource = 'size';
        const env = document.getElementById('vid_bitrate_envelope');
        if (env && env.value) {
            if (typeof clearBitrateWave === 'function') clearBitrateWave();
            else env.value = '';
        }
        _syncManualRateBadges();
    } else {
        vidQualityMode = 'manual';
        manualRateSource = 'bitrate';
        setQualityMode('manual', true);
        if (autoQualityLastVideoKbps > 0) {
            const slider = document.getElementById('v_bit_slider');
            const val = document.getElementById('v_bit_val');
            const label = document.getElementById('v_bit_label_text');
            if (slider) {
                slider.value = String(Math.max(500, Math.min(25000, Math.round(autoQualityLastVideoKbps / 500) * 500)));
                if (val) val.innerText = slider.value + 'k';
                if (label) label.textContent = 'Max Dynamic Bitrate: ' + slider.value + 'k';
            }
        }
    }

    updateAutoQualityWaveState();
    updateAutoQualityReadout();
    if (!skipSave && typeof saveAllSettings === 'function') {
        try { saveAllSettings(); } catch (e) {}
    }
}

function onManualBitrateInput() {
    const slider = document.getElementById('v_bit_slider');
    const val = document.getElementById('v_bit_val');
    if (slider && val) val.innerText = slider.value + 'k';
    if (vidQualityMode === 'manual') {
        manualRateSource = 'bitrate';
        _syncManualRateBadges();
        updateAutoQualityWaveState();
        updateAutoQualityReadout();
    }
}

function onAutoQualityPct(val, skipSave) {
    const v = parseInt(val, 10);
    const pct = isFinite(v) ? v : 0;
    const el = document.getElementById('autoQualityPctVal');
    if (el) el.textContent = (pct > 0 ? '+' : '') + pct + '%';
    if (vidQualityMode === 'manual') {
        manualRateSource = 'size';
        const env = document.getElementById('vid_bitrate_envelope');
        if (env && env.value) {
            if (typeof clearBitrateWave === 'function') clearBitrateWave();
            else env.value = '';
        }
        _syncManualRateBadges();
        updateAutoQualityWaveState();
    }
    updateAutoQualityReadout();
    if (!skipSave && typeof saveAllSettings === 'function') {
        try { saveAllSettings(); } catch (e) {}
    }
}

// ── Live estimate ───────────────────────────────────────────────────────────

function autoQualityFormatBytes(bytes) {
    if (!bytes || bytes <= 0) return '—';
    const mb = bytes / 1048576;
    if (mb >= 1024) return (mb / 1024).toFixed(2) + ' GB';
    if (mb >= 10) return mb.toFixed(1) + ' MB';
    return mb.toFixed(2) + ' MB';
}

// Input size + duration of the source currently loaded in the video tab.
function autoQualitySource() {
    let sizeBytes = 0;
    let durationSec = 0;
    try {
        const lb = window._lastBitrates || null;
        if (lb) {
            if (lb.sizeBytes) sizeBytes = lb.sizeBytes;
            if (lb.durationSec) durationSec = lb.durationSec;
        }
    } catch (e) {}
    if (!sizeBytes) {
        try { sizeBytes = window._lastVaultMediaSize || 0; } catch (e) {}
    }
    if (!durationSec) {
        try { durationSec = window._lastVaultMediaDuration || 0; } catch (e) {}
    }
    return { sizeBytes: sizeBytes, durationSec: durationSec };
}

// Audio bitrate reserved for the estimate (the backend does the exact
// split; this is the preview shown while the slider moves).
function autoQualityAudioKbps() {
    const auto = document.getElementById('a_bit_auto');
    const codecEl = document.getElementById('a_codec');
    const cfg = (typeof getCodecBitrateConfig === 'function' && codecEl)
        ? getCodecBitrateConfig(codecEl.value) : null;
    if (auto && auto.checked) {
        if (cfg && cfg.lossless) return 307;  // ~FLAC 16-bit stereo estimate
        return cfg ? cfg.def : 320;
    }
    const el = document.getElementById('a_bit_slider');
    const v = el ? parseInt(el.value, 10) : (cfg ? cfg.def : 320);
    return isFinite(v) && v > 0 ? v : 320;
}

function autoQualityComputePlan() {
    const src = autoQualitySource();
    if (!src.sizeBytes || !src.durationSec || src.durationSec <= 0) return null;
    const isSmart = (vidQualityMode === 'auto');
    const codecEl = document.getElementById('v_codec');
    const codec = codecEl ? codecEl.value : 'libx264';
    const pct = isSmart ? smartAutoPctForCodec(codec) : autoQualityPct();
    const targetBytes = Math.round(src.sizeBytes * (1 + pct / 100));
    const totalKbps = (targetBytes * 8) / src.durationSec / 1000;
    const overhead = totalKbps * AUTO_QUALITY_OVERHEAD_RATIO;
    const audioKbps = autoQualityAudioKbps();
    let videoKbps = totalKbps - overhead - audioKbps;
    let clamped = null;
    if (videoKbps < AUTO_QUALITY_MIN_KBPS) {
        videoKbps = AUTO_QUALITY_MIN_KBPS;
        clamped = 'min';
    } else if (videoKbps > AUTO_QUALITY_MAX_KBPS) {
        videoKbps = AUTO_QUALITY_MAX_KBPS;
        clamped = 'max';
    }
    return {
        mode: isSmart ? 'smart' : 'size',
        pct: pct,
        inputBytes: src.sizeBytes,
        targetBytes: targetBytes,
        durationSec: src.durationSec,
        audioKbps: audioKbps,
        videoKbps: Math.round(videoKbps),
        clamped: clamped
    };
}

function updateAutoQualityReadout() {
    const readout = document.getElementById('autoQualityReadout');
    const autoReadout = document.getElementById('autoModeReadout');
    const targetVal = document.getElementById('autoQualityTargetVal');
    const label = document.getElementById('v_bit_label_text');
    const plan = autoQualityComputePlan();

    if (!plan) {
        if (readout) {
            readout.innerHTML = 'Select a video to see the size target.';
            readout.classList.remove('auto-quality-warn');
        }
        if (autoReadout) {
            autoReadout.textContent = 'Select a video to see the auto estimate.';
            autoReadout.classList.remove('auto-quality-warn');
        }
        if (targetVal) targetVal.textContent = '—';
        if (label) {
            label.textContent = (manualRateSource === 'size')
                ? 'Max Dynamic Bitrate (inactive — Target Size % is active)'
                : 'Max Dynamic Bitrate: ' + (document.getElementById('v_bit_slider') ? document.getElementById('v_bit_slider').value : '3000') + 'k';
        }
        return;
    }

    autoQualityLastVideoKbps = plan.videoKbps;
    if (targetVal) {
        targetVal.textContent = autoQualityFormatBytes(plan.targetBytes);
    }
    const labelWord = plan.mode === 'smart'
        ? ('smart ceiling (up to +' + plan.pct + '%)')
        : 'target';
    let txt = 'Input ' + autoQualityFormatBytes(plan.inputBytes)
        + ' → ' + labelWord + ' ' + autoQualityFormatBytes(plan.targetBytes)
        + ' → ≈' + plan.videoKbps + 'k video + ' + plan.audioKbps + 'k audio';
    if (plan.clamped === 'max') {
        txt += ' · clamped to the 25 Mbps encoder ceiling';
    } else if (plan.clamped === 'min') {
        txt += ' · clamped to the 100 kbps floor';
    }
    if (readout) {
        readout.textContent = txt;
        readout.classList.toggle('auto-quality-warn', !!plan.clamped);
    }
    if (autoReadout) {
        autoReadout.textContent = txt;
        autoReadout.classList.toggle('auto-quality-warn', !!plan.clamped);
    }
    if (label) {
        label.textContent = (manualRateSource === 'size')
            ? 'Max Dynamic Bitrate: ≈' + plan.videoKbps + 'k (Target Size % active)'
            : 'Max Dynamic Bitrate: ' + (document.getElementById('v_bit_slider') ? document.getElementById('v_bit_slider').value : '3000') + 'k';
    }
}

// ── Wave interaction ────────────────────────────────────────────────────────

// In Manual mode, wave/bitrate and Target Size (%) are mutually exclusive.
function updateAutoQualityWaveState() {
    const btn = document.getElementById('bitrateWaveBtn');
    const hint = document.getElementById('autoQualityWaveHint');
    const env = document.getElementById('vid_bitrate_envelope');
    const hasWave = !!(env && env.value);
    if (btn) {
        btn.disabled = false;
        btn.style.opacity = '1';
        btn.title = 'Shape the dynamic bitrate as a wave: drag timeline points, shift everything with the master slider';
    }
    if (hint) {
        if (hasWave) {
            hint.textContent = 'The wave drives the bitrate (Target Size % paused).';
            hint.classList.remove('auto-quality-warn');
        } else if (manualRateSource === 'size') {
            hint.textContent = 'Target Size (%) is active — opening and applying a wave switches to Bitrate/Wave.';
            hint.classList.remove('auto-quality-warn');
        } else {
            hint.textContent = 'Manual bitrate slider drives the encode.';
            hint.classList.remove('auto-quality-warn');
        }
    }
}

// ── Boot ────────────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
    const pctEl = document.getElementById('autoQualityPct');
    if (pctEl) {
        const pct = autoQualityPct();
        pctEl.value = String(pct);
        const label = document.getElementById('autoQualityPctVal');
        if (label) label.textContent = (pct > 0 ? '+' : '') + pct + '%';
    }
    const codecEl = document.getElementById('v_codec');
    if (codecEl) {
        codecEl.addEventListener('change', () => updateAutoQualityReadout());
    }
    setQualityMode(getQualityMode(), true);
});
