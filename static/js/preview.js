/* Visual Layout & Audio Track Timeline Preview Manager */

let activePreviewTarget = 'external'; // 'external' (blue background) or 'center' (red overlay)
let durBg = 10;      // Background video duration in seconds (default demo)
let durCenter = 3;   // Center video duration in seconds (default demo)

function initVisualPreview() {
    // Bind change listeners to settings dropdowns & inputs
    ['center_size', 'img_center_size'].forEach(id => {
        const slider = document.getElementById(id);
        if (slider) {
            slider.addEventListener('input', function() {
                updateCenterOverlaySize(this.value);
            });
            slider.addEventListener('change', function() {
                updateCenterOverlaySize(this.value);
            });
        }
    });
    syncCenterSizeControls();

    const videoEncModeSelect = document.getElementById('video_encrypt_mode') || document.getElementById('img_video_encrypt_mode');
    if (videoEncModeSelect) {
        videoEncModeSelect.addEventListener('change', function() {
            syncEncBadgesFromMode(this.value);
        });
    }

    const outerEndSelect = document.getElementById('outer_end_action');
    if (outerEndSelect) {
        outerEndSelect.addEventListener('change', function() {
            updateTimelineVisualization();
        });
    }

    const centerEndSelect = document.getElementById('center_end_action');
    if (centerEndSelect) {
        centerEndSelect.addEventListener('change', function() {
            updateTimelineVisualization();
        });
    }

    const audMethodSelect = document.getElementById('v_aud_method') || document.getElementById('aud_method');
    if (audMethodSelect) {
        audMethodSelect.addEventListener('change', function() {
            updateTimelineVisualization();
        });
    }

    // Media file upload duration probers
    const mediaUpload = document.getElementById('mediaUpload');
    if (mediaUpload) {
        mediaUpload.addEventListener('change', function(e) {
            if (e.target.files && e.target.files[0]) {
                probeFileDuration(e.target.files[0], function(d) {
                    if (d > 0) durBg = Math.round(d);
                    updateTimelineVisualization();
                });
            }
        });
    }

    const centerVideoUpload = document.getElementById('centerVideoUpload');
    if (centerVideoUpload) {
        centerVideoUpload.addEventListener('change', function(e) {
            if (e.target.files && e.target.files[0]) {
                probeFileDuration(e.target.files[0], function(d) {
                    if (d > 0) durCenter = Math.round(d);
                    updateTimelineVisualization();
                });
            }
        });
    }

    // Initial render
    updateTimelineVisualization();
    relocateVolumeControl();
}

function selectPreviewTarget(target, event) {
    if (event) event.stopPropagation();

    activePreviewTarget = target;
    const bgBox = document.getElementById('previewBgBox');
    const centerBox = document.getElementById('previewCenterBox');
    const badge = document.getElementById('previewTargetBadge');
    const modeSelect = document.getElementById('video_encrypt_mode') || document.getElementById('img_video_encrypt_mode');

    if (target === 'center') {
        if (centerBox) centerBox.classList.add('active-selection');
        if (bgBox) bgBox.classList.remove('active-selection');
        if (badge) {
            badge.innerText = 'Target: Center Overlay (Red)';
            badge.style.background = 'rgba(255, 59, 48, 0.12)';
            badge.style.color = '#ff3b30';
            badge.style.borderColor = 'rgba(255, 59, 48, 0.3)';
        }
        if (modeSelect && modeSelect.value === 'external') {
            modeSelect.value = 'center';
            syncEncBadgesFromMode('center');
        }
    } else {
        if (bgBox) bgBox.classList.add('active-selection');
        if (centerBox) centerBox.classList.remove('active-selection');
        if (badge) {
            badge.innerText = 'Target: Background (Blue)';
            badge.style.background = 'rgba(0, 122, 255, 0.12)';
            badge.style.color = '#007aff';
            badge.style.borderColor = 'rgba(0, 122, 255, 0.3)';
        }
        if (modeSelect && modeSelect.value === 'center') {
            modeSelect.value = 'external';
            syncEncBadgesFromMode('external');
        }
    }
}

// Normalize any center-size representation to slider units N in [1, 3].
// Accepts legacy labels ('1/4', '2/4', '3/4'), plain numbers, and 'N/4'.
function normalizeCenterValueJS(val) {
    let n = 1.0;
    if (typeof val === 'number' && isFinite(val)) {
        n = val;
    } else if (typeof val === 'string') {
        const s = val.trim();
        if (s.indexOf('/') !== -1) {
            const parts = s.split('/');
            const a = parseFloat(parts[0]);
            const b = parseFloat(parts[1]);
            if (isFinite(a) && isFinite(b) && b !== 0) n = (a / b) * 4.0;
        } else {
            const f = parseFloat(s);
            if (isFinite(f)) n = f;
        }
    }
    if (!isFinite(n)) n = 1.0;
    return Math.max(1, Math.min(3, n));
}

function centerValueToLinearPct(val) {
    const n = normalizeCenterValueJS(val);
    return Math.sqrt(n / 4.0) * 100.0;
}

function updateCenterOverlaySize(val) {
    const centerBox = document.getElementById('previewCenterBox');
    if (centerBox) {
        const pct = centerValueToLinearPct(val).toFixed(2);
        centerBox.classList.remove('size-1-4', 'size-2-4', 'size-3-4');
        centerBox.style.width = pct + '%';
        centerBox.style.height = pct + '%';
    }
    const n = normalizeCenterValueJS(val);
    const badge = document.getElementById('centerSizeVal');
    if (badge) badge.innerText = n.toFixed(2);
    const imgBadge = document.getElementById('imgCenterSizeVal');
    if (imgBadge) imgBadge.innerText = n.toFixed(2);
}

// Slider handler shared by the video and image center-size sliders.
function onCenterSizeSlider(val, isImage) {
    const slider = document.getElementById(isImage ? 'img_center_size' : 'center_size');
    if (slider && slider.value !== String(val)) slider.value = val;
    updateCenterOverlaySize(val);
}

// Normalize legacy stored values ('1/4' etc.) into the sliders on load.
function syncCenterSizeControls() {
    ['center_size', 'img_center_size'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.value = normalizeCenterValueJS(el.value);
    });
    const active = document.getElementById('center_size') || document.getElementById('img_center_size');
    if (active) updateCenterOverlaySize(active.value);
}

function syncEncBadgesFromMode(mode) {
    const bgBadge = document.getElementById('bgEncStatusBadge');
    const centerBadge = document.getElementById('centerEncStatusBadge');

    if (!bgBadge || !centerBadge) return;

    if (mode === 'packed') {
        bgBadge.innerText = '🔓 Untouched';
        bgBadge.style.color = '#333';
        centerBadge.innerText = '📦 Packed (pre-encrypted)';
        centerBadge.style.color = '#7a3b00';
    } else if (mode === 'center') {
        bgBadge.innerText = '🔓 Untouched';
        bgBadge.style.color = '#333';
        centerBadge.innerText = '🔒 Encrypted';
        centerBadge.style.color = '#d70015';
    } else if (mode === 'both') {
        bgBadge.innerText = '🔒 Encrypted';
        bgBadge.style.color = '#0056b3';
        centerBadge.innerText = '🔒 Encrypted';
        centerBadge.style.color = '#d70015';
    } else {
        bgBadge.innerText = '🔒 Encrypted';
        bgBadge.style.color = '#0056b3';
        centerBadge.innerText = '🔓 Untouched';
        centerBadge.style.color = '#333';
    }
}

let customTrackLFile = null;
let customTrackRFile = null;
let customTrackLVault = null; // {name, folder} when picked from vault
let customTrackRVault = null;

function switchTrackSourceToCustom(channel) {
    // A picked file/vault entry is only sent to the backend while the
    // channel source is 'custom' (see getCustomAudioFiles) — silently
    // dropping it otherwise was the "uploaded audio does nothing" bug.
    // So selecting a file auto-switches the dropdown, which also reveals
    // the custom row, repaints the badge and syncs dual-track.
    const selectElem = document.getElementById(`track${channel}SourceSelect`);
    if (selectElem && selectElem.value !== 'custom') {
        selectElem.value = 'custom';
    }
    if (typeof updateTrackRouting === 'function') {
        updateTrackRouting(channel, 'custom');
    }
}

function onCustomTrackFileSelected(channel, file) {
    if (!file) return;
    if (channel === 'L') {
        customTrackLFile = file;
        customTrackLVault = null;
        const nameElem = document.getElementById('trackLCustomName');
        if (nameElem) nameElem.innerText = `(${file.name})`;
    } else {
        customTrackRFile = file;
        customTrackRVault = null;
        const nameElem = document.getElementById('trackRCustomName');
        if (nameElem) nameElem.innerText = `(${file.name})`;
    }
    switchTrackSourceToCustom(channel);
    probeFileDuration(file, function(d) {
        if (d > 0) {
            updateTimelineVisualization();
        }
    });
}

function setCustomTrackVault(channel, filename, folder) {
    const nameElem = document.getElementById(channel === 'L' ? 'trackLCustomName' : 'trackRCustomName');
    if (channel === 'L') {
        customTrackLVault = { name: filename, folder: folder || 'input' };
        customTrackLFile = null;
        const fileInput = document.getElementById('trackLCustomFile');
        if (fileInput) fileInput.value = '';
    } else {
        customTrackRVault = { name: filename, folder: folder || 'input' };
        customTrackRFile = null;
        const fileInput = document.getElementById('trackRCustomFile');
        if (fileInput) fileInput.value = '';
    }
    if (nameElem) nameElem.innerText = `📁 Vault [${folder || 'input'}]: ${filename}`;
    switchTrackSourceToCustom(channel);
    updateTimelineVisualization();
}

function getCustomAudioFiles() {
    const srcL = document.getElementById('trackLSourceSelect') ? document.getElementById('trackLSourceSelect').value : '';
    const srcR = document.getElementById('trackRSourceSelect') ? document.getElementById('trackRSourceSelect').value : '';
    const encL = document.getElementById('trackLEncCheckbox') ? document.getElementById('trackLEncCheckbox').checked : true;
    const encR = document.getElementById('trackREncCheckbox') ? document.getElementById('trackREncCheckbox').checked : true;
    return {
        fileL: (srcL === 'custom') ? customTrackLFile : null,
        fileR: (srcR === 'custom') ? customTrackRFile : null,
        vaultL: (srcL === 'custom') ? customTrackLVault : null,
        vaultR: (srcR === 'custom') ? customTrackRVault : null,
        srcL: srcL,
        srcR: srcR,
        encL: encL,
        encR: encR
    };
}

function updateTrackRouting(channel, source) {
    const selectElem = document.getElementById(`track${channel}SourceSelect`);
    const badgeElem = document.getElementById(`badge${channel}`);
    const customRow = document.getElementById(`track${channel}CustomRow`);

    if (selectElem && badgeElem) {
        if (source === 'center') {
            selectElem.className = 'track-source-select red-source';
            badgeElem.className = 'channel-badge red-badge';
        } else if (source === 'custom') {
            selectElem.className = 'track-source-select custom-source';
            badgeElem.className = 'channel-badge custom-badge';
        } else {
            selectElem.className = 'track-source-select blue-source';
            badgeElem.className = 'channel-badge blue-badge';
        }
    }

    if (customRow) {
        customRow.style.display = (source === 'custom') ? 'flex' : 'none';
    }

    // Dual-track no longer has its own checkbox: the job flag is derived from
    // this routing matrix at submit time (getDualTrackState).
    updateTimelineVisualization();
    syncVolumeRowVisibility();
}

function updateTrackEncState(channel, isEncrypted) {
    updateTimelineVisualization();
    syncVolumeRowVisibility();
}

// Dual-track is implied by the L/R matrix: when Left and Right resolve to
// different sources the job carries two tracks. The removed #dual_track
// checkbox only ever mirrored this rule.
function getDualTrackState() {
    const selectL = document.getElementById('trackLSourceSelect');
    const selectR = document.getElementById('trackRSourceSelect');
    const srcL = selectL ? selectL.value : 'background';
    const srcR = selectR ? selectR.value : 'center';
    return srcL !== srcR;
}

// Encrypted Audio Volume sits in the Audio section in Normal mode and moves
// into the Timeline Duration Preview in Center mode, right below the tracks.
function relocateVolumeControl() {
    const row = document.getElementById('volFactorRow');
    if (!row) return;
    const inCenter = (typeof encryptionMode !== 'undefined') && encryptionMode === 'center';
    const target = document.getElementById(inCenter ? 'audioTimelineVolumeSlot' : 'volFactorHome');
    if (target && row.parentElement !== target) {
        target.appendChild(row);
    }
    syncVolumeRowVisibility();
}

// The volume only matters while at least one track keeps Encrypt on, so it
// hides when both tracks pass through untouched.
function syncVolumeRowVisibility() {
    const row = document.getElementById('volFactorRow');
    if (!row) return;
    const inCenter = (typeof encryptionMode !== 'undefined') && encryptionMode === 'center';
    if (!inCenter) {
        row.classList.remove('hidden');
        return;
    }
    const encL = document.getElementById('trackLEncCheckbox');
    const encR = document.getElementById('trackREncCheckbox');
    const anyEncrypted = (encL ? encL.checked : true) || (encR ? encR.checked : true);
    row.classList.toggle('hidden', !anyEncrypted);
}

function probeFileDuration(file, callback) {
    const url = URL.createObjectURL(file);
    const media = document.createElement(file.type.startsWith('audio') ? 'audio' : 'video');
    media.preload = 'metadata';
    media.onloadedmetadata = function() {
        URL.revokeObjectURL(url);
        callback(media.duration);
    };
    media.onerror = function() {
        URL.revokeObjectURL(url);
        callback(10);
    };
    media.src = url;
}

function updateTimelineVisualization() {
    const audioWrapper = document.getElementById('audioTimelineWrapper');
    if (typeof activeMediaType !== 'undefined' && activeMediaType === 'image') {
        if (audioWrapper) audioWrapper.style.display = 'none';
        return;
    } else {
        if (audioWrapper) audioWrapper.style.display = 'block';
    }

    const centerEndSelect = document.getElementById('center_end_action');
    const centerEndAction = centerEndSelect ? centerEndSelect.value : 'loop'; // 'loop', 'freeze', 'black', 'stop'

    const outerEndSelect = document.getElementById('outer_end_action');
    const outerEndAction = outerEndSelect ? outerEndSelect.value : 'stop'; // 'stop', 'freeze', 'black', 'loop'

    const maxDuration = Math.max(durBg, durCenter, 1);

    renderTrackBar('L', 'background', durBg, durCenter, maxDuration, outerEndAction, centerEndAction);
    renderTrackBar('R', 'center', durBg, durCenter, maxDuration, outerEndAction, centerEndAction);
}

function renderTrackBar(chName, source, durBgVal, durCenterVal, totalMaxDur, outerEndAction, centerEndAction) {
    const activeSeg = document.getElementById(`track${chName}ActiveSeg`);
    const activeLabel = document.getElementById(`track${chName}ActiveLabel`);
    const endSeg = document.getElementById(`track${chName}EndSeg`);
    const endLabel = document.getElementById(`track${chName}EndLabel`);
    const ticks = document.getElementById(`track${chName}Ticks`);

    if (!activeSeg || !activeLabel || !endSeg || !endLabel || !ticks) return;

    ticks.innerHTML = '';

    const trackDur = (source === 'center') ? durCenterVal : durBgVal;
    const trackEndAction = (source === 'center') ? centerEndAction : outerEndAction;
    const remDur = totalMaxDur - trackDur;
    const isCenter = (source === 'center');

    // Active Video Segment (solid Blue or solid Red)
    activeSeg.className = 'track-active-segment';
    if (isCenter) {
        activeSeg.classList.add('red-segment');
    } else {
        activeSeg.classList.add('blue-segment');
    }

    const titleText = isCenter ? 'Center Overlay Video' : 'Background Video';

    if (remDur <= 0) {
        activeSeg.classList.add('full-width');
        activeSeg.style.width = '100%';
        activeLabel.innerText = `${titleText} (${trackDur}s)`;
        endSeg.classList.add('hidden');
        endSeg.style.width = '0%';
    } else {
        const activePct = Math.max(10, Math.min(90, Math.round((trackDur / totalMaxDur) * 100)));
        const endPct = 100 - activePct;

        activeSeg.style.width = activePct + '%';
        activeLabel.innerText = `${titleText} (${trackDur}s)`;

        endSeg.classList.remove('hidden');
        endSeg.style.width = endPct + '%';
        endSeg.className = 'track-end-segment';

        if (trackEndAction === 'loop') {
            endSeg.classList.add('loop-end');
            endLabel.innerText = `Looped (+${remDur}s)`;
        } else if (trackEndAction === 'freeze') {
            if (isCenter) {
                endSeg.classList.add('pale-red-end');
            } else {
                endSeg.classList.add('pale-blue-end');
            }
            endLabel.innerText = `Frozen (+${remDur}s)`;
        } else if (trackEndAction === 'black') {
            endSeg.classList.add('black-end');
            endLabel.innerText = `Black Screen (+${remDur}s)`;
        } else { // 'stop'
            endSeg.classList.add('stop-end');
            endLabel.innerText = `Ended (+${remDur}s)`;
        }
    }

    // Render second tick marks
    const stepCount = Math.min(totalMaxDur, 10);
    for (let i = 1; i <= stepCount; i++) {
        const tick = document.createElement('div');
        tick.className = 'timeline-tick-mark';
        ticks.appendChild(tick);
    }
}

// Volume Label Update Helpers
function updateVolBgLabel(val) {
    const valElem = document.getElementById('vol_factor_bg_val');
    if (valElem) valElem.innerText = val + '%';

    // Sync with main single volume slider if present
    const mainVolSlider = document.getElementById('vol_factor_slider');
    const mainVolVal = document.getElementById('vol_factor_val');
    if (mainVolSlider) mainVolSlider.value = val;
    if (mainVolVal) mainVolVal.innerText = val + '%';
}

function updateVolCenterLabel(val) {
    const valElem = document.getElementById('vol_factor_center_val');
    if (valElem) valElem.innerText = val + '%';
}

// Auto-initialize when DOM is ready
document.addEventListener('DOMContentLoaded', function() {
    initVisualPreview();
});
