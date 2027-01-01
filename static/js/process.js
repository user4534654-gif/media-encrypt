let activeJobPollingInterval = null;
let currentJobStartTime = null;

/* POST the job with XHR instead of fetch so the upload progress of the
   multipart body (including the file bytes) can feed the background Colab
   file indicator. fetch() has no upload progress events. Behavior on the
   caller side is unchanged: resolves with the parsed JSON, rejects on a
   network or parse error. */
function postJobStartWithProgress(fd) {
    return new Promise(function (resolve, reject) {
        const xhr = new XMLHttpRequest();
        xhr.open('POST', '/api/job/start', true);
        if (xhr.upload) {
            xhr.upload.onprogress = function (event) {
                if (typeof window.updateColabFileStatus !== 'function') return;
                const pct = event.lengthComputable
                    ? Math.round(event.loaded / event.total * 100)
                    : null;
                window.updateColabFileStatus('uploading', pct);
            };
        }
        xhr.onload = function () {
            let data;
            try {
                data = JSON.parse(xhr.responseText);
            } catch (err) {
                reject(new Error('Invalid server response'));
                return;
            }
            resolve(data);
        };
        xhr.onerror = function () { reject(new Error('Network error')); };
        xhr.send(fd);
    });
}

async function startBatch(action) {
    let rawFiles = [];
    let isVaultSelection = false;
    
    if (action === 'scramble') {
        if (activeMediaType === 'video') {
            if (upload.files && upload.files.length > 0) {
                rawFiles = Array.from(upload.files);
            } else if (selectedVaultMedia.video) {
                rawFiles = [selectedVaultMedia.video];
                isVaultSelection = true;
            }
            if (!rawFiles.length) return alert("Select video files to encrypt first!");
            if (!encVideo.checked && !encAudio.checked) return alert("Select at least one encryption method!");
            if (encryptionMode === 'center' && !centerUpload.files.length && !selectedVaultMedia.videoCenter) {
                return alert("Select a central video file!");
            }
        } else if (activeMediaType === 'image') {
            if (imageUpload.files && imageUpload.files.length > 0) {
                rawFiles = Array.from(imageUpload.files);
            } else if (selectedVaultMedia.image) {
                rawFiles = [selectedVaultMedia.image];
                isVaultSelection = true;
            }
            if (!rawFiles.length) return alert("Select image files to encrypt first!");
            if (imgEncryptionMode === 'center' && !centerImageUpload.files.length && !selectedVaultMedia.imageCenter) {
                return alert("Select a central image file!");
            }
        } else if (activeMediaType === 'audio') {
            if (audioUpload.files && audioUpload.files.length > 0) {
                rawFiles = Array.from(audioUpload.files);
            } else if (selectedVaultMedia.audio) {
                rawFiles = [selectedVaultMedia.audio];
                isVaultSelection = true;
            }
            if (!rawFiles.length) return alert("Select audio files to encrypt first!");
        }
    } else {
        if (decryptUpload.files && decryptUpload.files.length > 0) {
            rawFiles = Array.from(decryptUpload.files);
        } else if (selectedVaultMedia.decrypt && selectedVaultMedia.decrypt.length > 0) {
            rawFiles = Array.from(selectedVaultMedia.decrypt);
            isVaultSelection = true;
        }
        if (!rawFiles.length) return alert("Select encrypted files to decrypt first!");
        if (!document.getElementById('decKey').value.trim()) return alert("Please enter the decryption key!");
    }
    
    const progBox = document.getElementById('progBox');
    const spinner = document.getElementById('progSpinner');
    const cancelCont = document.getElementById('progCancelContainer');
    const cancelBtn = document.getElementById('progCancelBtn');
    const statusMsg = document.getElementById('progStatusMessage');
    const keysOut = document.getElementById('keysOutput');
    const progTitle = document.getElementById('progTitle');
    const progFill = document.getElementById('progFill');
    const progText = document.getElementById('progText');

    if (progBox) progBox.style.display = 'block';
    if (spinner) {
        spinner.style.display = 'inline-block';
        spinner.style.animationPlayState = 'running';
    }
    if (cancelCont) cancelCont.style.display = 'block';
    if (cancelBtn) {
        cancelBtn.disabled = false;
        cancelBtn.innerText = '✕ Cancel Processing';
        cancelBtn.style.opacity = '1';
    }
    if (statusMsg) {
        statusMsg.style.display = 'none';
        statusMsg.innerText = '';
    }
    if (keysOut) {
        keysOut.style.display = 'none';
        keysOut.innerHTML = '';
    }
    if (progFill) {
        progFill.style.width = '0%';
        progFill.classList.remove('complete');
        progFill.classList.remove('indeterminate');
    }
    if (progText) progText.innerText = '0%';
    if (progTitle) progTitle.innerText = `Starting batch job (${rawFiles.length} file(s))...`;

    currentJobStartTime = Date.now();

    const fd = new FormData();
    fd.append('action', action);

    // Developer mode gates dev outputs (SVG grids, QR codes, timeline
    // exports): with dev mode off they are forced off regardless of the
    // (hidden) checkboxes. Falls back to legacy behavior if ui.js is absent.
    const devMode = (typeof isDevMode === 'function') ? isDevMode() : true;

    if (isVaultSelection) {
        fd.append('vault_filenames', JSON.stringify(rawFiles));
        let chosenFolder = 'input';
        if (action === 'scramble') {
            if (activeMediaType === 'video' && selectedVaultMedia.videoFolder) chosenFolder = selectedVaultMedia.videoFolder;
            else if (activeMediaType === 'image' && selectedVaultMedia.imageFolder) chosenFolder = selectedVaultMedia.imageFolder;
            else if (activeMediaType === 'audio' && selectedVaultMedia.audioFolder) chosenFolder = selectedVaultMedia.audioFolder;
        } else {
            chosenFolder = selectedVaultMedia.decryptFolder || 'encrypted';
        }
        fd.append('vault_folder', chosenFolder);
    } else {
        rawFiles.forEach(f => {
            fd.append('files', f);
        });
    }

            if (action === 'scramble') {
        if (activeMediaType === 'video') {
            const fmtVal = document.getElementById('v_fmt').value;
            // Keep in sync with IMAGE_EXTENSIONS in core/metadata_prober.py.
            const IMG_RE = /\.(jpe?g|jpe|jfif|jif|jfi|png|webp|avif|bmp|tiff?|gif|ico)$/i;
            const isInputImage = rawFiles.length > 0 && (
                typeof rawFiles[0] === 'string'
                    ? IMG_RE.test(rawFiles[0])
                    : (rawFiles[0].type ? rawFiles[0].type.startsWith('image/') : IMG_RE.test(rawFiles[0].name))
            );

            if (isInputImage) {
                let imgFmt = fmtVal;
                if (imgFmt === 'auto' || ['.mp4', '.mkv', '.avi', '.webm', '.mov'].includes(imgFmt)) {
                    imgFmt = (typeof activeImageFormat !== 'undefined' && activeImageFormat) ? activeImageFormat : 'auto';
                }
                fd.append('img_format', imgFmt);
                fd.append('enc_video', 'true');
                fd.append('enc_audio', 'false');
            } else {
                fd.append('enc_video', encVideo.checked); 
                fd.append('enc_audio', encAudio.checked);
                fd.append('vid_format', fmtVal); 
            }
            fd.append('cols', document.getElementById('cols').value); 
            fd.append('rows', document.getElementById('rows').value);
            fd.append('sid', document.getElementById('sid').value); 
            fd.append('vid_codec', document.getElementById('v_codec').value);
            
            // Auto Quality: the bitrate is computed from the target output
            // size (percent of the input file size). 'auto' tells the
            // backend to resolve it; the percentage drives the plan.
            const aq = (typeof getAutoQualityState === 'function') ? getAutoQualityState() : { enabled: false, mode: 'smart', pct: 0 };
            const isAutoBitrate = aq.enabled
                || (document.getElementById('autoVidBitrate') ? document.getElementById('autoVidBitrate').checked : false);
            fd.append('vid_bitrate', isAutoBitrate ? 'auto' : document.getElementById('v_bit_slider').value + 'k');
            if (aq.enabled) {
                fd.append('auto_quality_mode', aq.mode || 'smart');
                if (aq.mode === 'size') {
                    fd.append('auto_quality_pct', String(aq.pct));
                }
            }
            // Shaped dynamic wave (🌊 editor): {points:[start,mid,end],avg,max}.
            // Sent alongside vid_bitrate; the backend encodes constrained VBR
            // (target=avg, ceiling=max). Cleared with 🧹 in the wave modal.
            const waveEnv = document.getElementById('vid_bitrate_envelope');
            if (waveEnv && waveEnv.value) {
                fd.append('vid_bitrate_envelope', waveEnv.value);
            }
            
            const spatialMode = document.getElementById('v_spatial_mode') ? document.getElementById('v_spatial_mode').value : 'off';
            fd.append('spatial_compression_mode', spatialMode);
            const zoneStrength = document.getElementById('zone_priority_strength');
            fd.append('zone_priority_strength', zoneStrength ? zoneStrength.value : '40');
            
            fd.append('vid_preset', document.getElementById('v_preset').value);
            const scrambleTuneEl = document.getElementById('scrambleTune');
            fd.append('scramble_tune', scrambleTuneEl && scrambleTuneEl.checked ? 'on' : 'off');
            const gridAlignEl = document.getElementById('gridAlign');
            fd.append('grid_align', gridAlignEl ? gridAlignEl.value : 'off');
            const vidGuardBandEl = document.getElementById('vidGuardBand');
            fd.append('guard_band', vidGuardBandEl ? vidGuardBandEl.value : 'off');
            const vidAdvEl = document.getElementById('vidAdvancedToggle');
            const vidCiEl = document.getElementById('vidColorInvert');
            fd.append('color_invert', (vidAdvEl && vidAdvEl.checked && vidCiEl) ? vidCiEl.value : 'off');
            const vidTsEl = document.getElementById('vidTemporalSplit');
            const vidTsIvEl = document.getElementById('vidTemporalInterval');
            fd.append('temporal_split', (vidAdvEl && vidAdvEl.checked && vidTsEl) ? vidTsEl.value : 'off');
            fd.append('temporal_interval', vidTsIvEl ? vidTsIvEl.value : '1.0');
            const aSrAuto = document.getElementById('a_sr_auto') ? document.getElementById('a_sr_auto').checked : true;
            fd.append('aud_sr', aSrAuto ? 'auto' : document.getElementById('a_sr_slider').value);
            const aCodecVal = document.getElementById('a_codec').value;
            const aBitAuto = document.getElementById('a_bit_auto') ? document.getElementById('a_bit_auto').checked : true;
            const aLossless = typeof getCodecBitrateConfig === 'function' && getCodecBitrateConfig(aCodecVal).lossless;
            const aBitVal = document.getElementById('a_bit_slider') ? document.getElementById('a_bit_slider').value + 'k' : 'auto';
            fd.append('aud_codec', aCodecVal);
            fd.append('aud_bitrate', (aBitAuto || aLossless) ? 'auto' : aBitVal);
            fd.append('resize_w', document.getElementById('resW').value); 
            fd.append('resize_h', document.getElementById('resH').value);
            fd.append('no_scale', document.getElementById('noScale').checked);
            fd.append('center_mode', encryptionMode === 'center');
            if (encryptionMode === 'center') {
                if (centerUpload.files.length) {
                    fd.append('center_file', centerUpload.files[0]);
                } else if (selectedVaultMedia.videoCenter) {
                    fd.append('center_vault_filename', selectedVaultMedia.videoCenter);
                    if (selectedVaultMedia.videoCenterFolder) {
                        fd.append('center_vault_folder', selectedVaultMedia.videoCenterFolder);
                    }
                }
            }
            fd.append('aud_method', document.getElementById('v_aud_method').value);
            const volBgElem = document.getElementById('vol_factor_bg_slider') || document.getElementById('vol_factor_slider');
            const volCenterElem = document.getElementById('vol_factor_center_slider');
            const volBgVal = volBgElem ? (parseFloat(volBgElem.value) / 100.0) : 1.0;
            const volCenterVal = volCenterElem ? (parseFloat(volCenterElem.value) / 100.0) : 1.0;

            fd.append('vol_factor', volBgVal);
            fd.append('vol_factor_bg', volBgVal);
            fd.append('vol_factor_center', volCenterVal);
            // Dual-track is no longer a checkbox: it follows from the timeline
            // L/R routing (different sources = two-track job).
            const isDualTrack = typeof getDualTrackState === 'function' ? getDualTrackState() : false;
            fd.append('dual_track', isDualTrack);
            fd.append('center_size', document.getElementById('center_size').value);
            fd.append('video_encrypt_mode', document.getElementById('video_encrypt_mode').value);
            fd.append('aud_track', document.getElementById('aud_track') ? document.getElementById('aud_track').value : 'both');
            fd.append('outer_end_action', document.getElementById('outer_end_action').value);
            fd.append('center_end_action', document.getElementById('center_end_action').value);            const centerAudActionElem = document.getElementById('center_aud_action');
            fd.append('center_aud_action', centerAudActionElem ? centerAudActionElem.value : 'silence');
            fd.append('export_svg', devMode && document.getElementById('exportSvg').checked);
            fd.append('export_timeline', devMode && (document.getElementById('exportTimeline') ? document.getElementById('exportTimeline').checked : true));
            fd.append('use_gpu', document.getElementById('useGpu') ? document.getElementById('useGpu').checked : false);
            fd.append('save_key_file', document.getElementById('saveKeyFile') ? document.getElementById('saveKeyFile').checked : true);
            fd.append('generate_qr', devMode && (document.getElementById('generateQr') ? document.getElementById('generateQr').checked : false));

            // Per-channel audio routing matrix (L/R tracks in center mode):
            // each channel resolves from background / center / custom audio.
            // Sources are only sent when custom files are involved or the
            // routing differs from the legacy dual-track default
            // (L=background, R=center), keeping legacy jobs byte-identical.
            if (typeof getCustomAudioFiles === 'function') {
                const customAud = getCustomAudioFiles();
                const useRouted = !!(customAud.fileL || customAud.fileR || customAud.vaultL || customAud.vaultR ||
                    (customAud.srcL && customAud.srcL !== 'background' && customAud.srcL !== '') ||
                    (customAud.srcR && customAud.srcR !== 'center' && customAud.srcR !== ''));
                if (customAud.fileL) {
                    fd.append('custom_audio_l', customAud.fileL);
                } else if (customAud.vaultL) {
                    fd.append('custom_audio_l_vault', customAud.vaultL.name);
                }
                if (customAud.fileR) {
                    fd.append('custom_audio_r', customAud.fileR);
                } else if (customAud.vaultR) {
                    fd.append('custom_audio_r_vault', customAud.vaultR.name);
                }
                if (useRouted) {
                    if (customAud.srcL) fd.append('track_l_source', customAud.srcL);
                    if (customAud.srcR) fd.append('track_r_source', customAud.srcR);
                    // Per-channel encrypt toggles rule in routed mode; the
                    // legacy aud_track selector would double-filter channels.
                    fd.set('aud_track', 'both');
                }
                fd.append('custom_audio_l_enc', customAud.encL ? 'true' : 'false');
                fd.append('custom_audio_r_enc', customAud.encR ? 'true' : 'false');
            }

            // Optional Selective Spatial Zones & Timeline Patches
            const enableSpatial = document.getElementById('enableSpatialZones') ? document.getElementById('enableSpatialZones').checked : false;
            if (enableSpatial && typeof getSpatialPatchConfig === 'function') {
                const patchCfg = getSpatialPatchConfig();
                if (patchCfg.patch_roi) {
                    fd.append('patch_roi', JSON.stringify(patchCfg.patch_roi));
                }
                if (patchCfg.patch_segments && patchCfg.patch_segments.length > 0) {
                    fd.append('patch_segments', JSON.stringify(patchCfg.patch_segments));
                }
                if (patchCfg.patch_intervals && patchCfg.patch_intervals.length > 0) {
                    fd.append('patch_intervals', JSON.stringify(patchCfg.patch_intervals));
                }
                fd.append('roi_invert', patchCfg.roi_invert ? 'true' : 'false');
                fd.append('optical_markers', patchCfg.optical_markers ? 'true' : 'false');
                fd.append('marker_placement', patchCfg.marker_placement || 'outside');
            }
        } else if (activeMediaType === 'image') {
            fd.append('enc_video', 'true'); 
            fd.append('enc_audio', 'false');
            fd.append('cols', document.getElementById('img_cols').value); 
            fd.append('rows', document.getElementById('img_rows').value); 
            fd.append('sid', document.getElementById('img_sid').value); 
            fd.append('img_format', activeImageFormat);
            fd.append('center_mode', imgEncryptionMode === 'center');
            if (imgEncryptionMode === 'center') {
                if (centerImageUpload.files.length) {
                    fd.append('center_file', centerImageUpload.files[0]);
                } else if (selectedVaultMedia.imageCenter) {
                    fd.append('center_vault_filename', selectedVaultMedia.imageCenter);
                    if (selectedVaultMedia.imageCenterFolder) {
                        fd.append('center_vault_folder', selectedVaultMedia.imageCenterFolder);
                    }
                }
            }
            fd.append('center_size', document.getElementById('img_center_size').value);
            fd.append('video_encrypt_mode', document.getElementById('img_video_encrypt_mode').value);
            fd.append('export_svg', devMode && document.getElementById('imgExportSvg').checked);
            fd.append('save_key_file', document.getElementById('imgSaveKeyFile') ? document.getElementById('imgSaveKeyFile').checked : true);
            fd.append('generate_qr', devMode && (document.getElementById('imgGenerateQr') ? document.getElementById('imgGenerateQr').checked : false));
            const imgGuardBandEl = document.getElementById('imgGuardBand');
            fd.append('guard_band', imgGuardBandEl ? imgGuardBandEl.value : 'off');
            const imgAdvEl = document.getElementById('imgAdvancedToggle');
            const imgCiEl = document.getElementById('imgColorInvert');
            fd.append('color_invert', (imgAdvEl && imgAdvEl.checked && imgCiEl) ? imgCiEl.value : 'off');
            const enableZones = document.getElementById('imgEnableSpatialZones');
            if (enableZones && enableZones.checked) {
                // 0 is a valid coordinate (Full Frame = [0,0,1,1]); only
                // fall back when the field is empty or not a number.
                const roiVal = (id, fallback) => {
                    const v = parseFloat(document.getElementById(id).value);
                    return Number.isFinite(v) ? Math.max(0, Math.min(1, v)) : fallback;
                };
                const x1 = roiVal('imgCoordX1', 0.20);
                const y1 = roiVal('imgCoordY1', 0.20);
                const x2 = roiVal('imgCoordX2', 0.80);
                const y2 = roiVal('imgCoordY2', 0.80);

                fd.append('patch_roi', JSON.stringify([x1, y1, x2, y2]));
                fd.append('roi_invert', document.getElementById('imgRoiInvert').checked ? 'true' : 'false');
                fd.append('optical_markers', document.getElementById('imgOpticalMarkers').checked ? 'true' : 'false');
                const imgPlaceEl = document.getElementById('imgMarkerPlacement');
                fd.append('marker_placement', imgPlaceEl ? imgPlaceEl.value : 'outside');
            }
        } else if (activeMediaType === 'audio') {
            fd.append('enc_video', 'false'); 
            fd.append('enc_audio', 'true');
            fd.append('carrier_freq', document.getElementById('carrier_freq_slider').value);
            const audioSrAuto = document.getElementById('audio_sr_auto') ? document.getElementById('audio_sr_auto').checked : true;
            fd.append('aud_sr', audioSrAuto ? 'auto' : document.getElementById('audio_sr_slider').value); 
            const audioCodecVal = document.getElementById('audio_codec').value;
            const audioBitAuto = document.getElementById('audio_bit_auto') ? document.getElementById('audio_bit_auto').checked : true;
            const audioLossless = typeof getCodecBitrateConfig === 'function' && getCodecBitrateConfig(audioCodecVal).lossless;
            const audioBitVal = document.getElementById('audio_bit_slider') ? document.getElementById('audio_bit_slider').value + 'k' : 'auto';
            fd.append('aud_codec', audioCodecVal);
            fd.append('aud_bitrate', (audioBitAuto || audioLossless) ? 'auto' : audioBitVal);
            fd.append('aud_format', document.getElementById('audio_fmt').value);
            fd.append('aud_method', document.getElementById('aud_method').value);
            fd.append('aud_splits', document.getElementById('aud_splits').value);
            fd.append('sid', document.getElementById('aud_seed').value);
            fd.append('vol_factor', parseFloat(document.getElementById('aud_vol_factor_slider').value) / 100.0);
            fd.append('aud_track', document.getElementById('audio_track_select').value);
            fd.append('save_key_file', document.getElementById('audSaveKeyFile') ? document.getElementById('audSaveKeyFile').checked : true);
            fd.append('generate_qr', devMode && (document.getElementById('audGenerateQr') ? document.getElementById('audGenerateQr').checked : false));
        }
    } else {
        fd.append('key', document.getElementById('decKey').value);
        fd.append('vid_format', 'auto'); 
        fd.append('vid_codec', 'auto');
        fd.append('vid_bitrate', 'auto');
        fd.append('vid_preset', 'auto');
        fd.append('aud_sr', 'auto'); 
        fd.append('aud_codec', 'auto');
        fd.append('aud_bitrate', 'auto');
        fd.append('use_gpu', document.getElementById('useGpu') ? document.getElementById('useGpu').checked : false);
    }

    try {
        const data = await postJobStartWithProgress(fd);
        if (data.status === 'ok') {
            if (typeof window.updateColabFileStatus === 'function') window.updateColabFileStatus('checking');
            startJobPolling();
        } else {
            if (typeof window.updateColabFileStatus === 'function') window.updateColabFileStatus('error');
            if (spinner) spinner.style.display = 'none';
            if (cancelCont) cancelCont.style.display = 'none';
            alert("Could not start processing: " + (data.message || "Unknown error"));
        }
    } catch (err) {
        if (typeof window.updateColabFileStatus === 'function') window.updateColabFileStatus('error');
        if (spinner) spinner.style.display = 'none';
        if (cancelCont) cancelCont.style.display = 'none';
        openDebugger("Network error submitting batch job", err.stack || err.toString());
    }
}

function startJobPolling() {
    if (activeJobPollingInterval) {
        clearInterval(activeJobPollingInterval);
    }
    activeJobPollingInterval = setInterval(pollJobStatus, 500);
    pollJobStatus();
}

async function pollJobStatus() {
    try {
        const res = await fetch('/api/job/status');
        const data = await res.json();
        renderJobState(data);
    } catch (err) {
        console.warn("Polling status error:", err);
    }
}

function renderJobState(data) {
    if (!data || data.status === 'idle') return;

    const progBox = document.getElementById('progBox');
    const spinner = document.getElementById('progSpinner');
    const cancelCont = document.getElementById('progCancelContainer');
    const cancelBtn = document.getElementById('progCancelBtn');
    const statusMsg = document.getElementById('progStatusMessage');
    const progTitle = document.getElementById('progTitle');
    const progFill = document.getElementById('progFill');
    const progText = document.getElementById('progText');

    if (progBox) progBox.style.display = 'block';

    if (data.status === 'running') {
        if (spinner) {
            spinner.style.display = 'inline-block';
            spinner.style.animationPlayState = 'running';
        }
        if (cancelCont) cancelCont.style.display = 'block';
        if (cancelBtn) {
            cancelBtn.disabled = false;
            cancelBtn.innerText = '✕ Cancel Processing';
        }
        if (statusMsg) statusMsg.style.display = 'none';

        if (progTitle) {
            const curIdx = data.current_index || 1;
            const tot = data.total_files || 1;
            const curFile = data.current_file || '';
            progTitle.innerText = `Processing ${curIdx}/${tot}: ${curFile}`;
        }

        const pct = parseInt(data.progress) || 0;
        if (progFill) {
            progFill.style.width = `${pct}%`;
            if (pct === 0) {
                progFill.classList.add('indeterminate');
            } else {
                progFill.classList.remove('indeterminate');
            }
        }
        if (progText) {
            let display = `${pct}%`;
            if (pct > 0 && pct < 100 && currentJobStartTime) {
                const elapsedSec = (Date.now() - currentJobStartTime) / 1000;
                const remaining = (elapsedSec / pct) * (100 - pct);
                display += `  ·  ≈ ${Math.round(remaining)}s left`;
            }
            progText.innerText = display;
        }

        if (data.keys && data.keys.length > 0) {
            renderKeysOutput(data.keys);
        }

    } else if (data.status === 'completed') {
        if (activeJobPollingInterval) {
            clearInterval(activeJobPollingInterval);
            activeJobPollingInterval = null;
        }
        if (spinner) {
            spinner.style.display = 'none';
            spinner.style.animationPlayState = 'paused';
        }
        if (cancelCont) cancelCont.style.display = 'none';

        if (progTitle) progTitle.innerText = `All Files Processed! (${data.total_files} file(s))`;
        if (progFill) {
            progFill.style.width = '100%';
            progFill.classList.remove('indeterminate');
            progFill.classList.add('complete');
        }
        if (progText) progText.innerText = '100%';

        if (statusMsg) {
            statusMsg.style.display = 'block';
            statusMsg.style.background = '#e8f5e9';
            statusMsg.style.color = '#2e7d32';
            statusMsg.style.border = '1px solid #c8e6c9';
            statusMsg.innerText = '✅ Processing complete!';
        }

        if (data.keys && data.keys.length > 0) {
            renderKeysOutput(data.keys);
        }

        // Auto refresh vault folders if vault tab is active or switch
        if (typeof loadVaultFiles === 'function') {
            loadVaultFiles(data.action === 'scramble' ? 'encrypted' : 'decrypted');
        }

    } else if (data.status === 'cancelled') {
        if (activeJobPollingInterval) {
            clearInterval(activeJobPollingInterval);
            activeJobPollingInterval = null;
        }
        if (spinner) {
            spinner.style.display = 'none';
            spinner.style.animationPlayState = 'paused';
        }
        if (cancelCont) cancelCont.style.display = 'none';

        if (progTitle) progTitle.innerText = `Processing Cancelled`;
        if (progFill) {
            progFill.classList.remove('indeterminate');
            progFill.classList.remove('complete');
        }
        if (progText) progText.innerText = 'Cancelled';

        if (statusMsg) {
            statusMsg.style.display = 'block';
            statusMsg.style.background = '#ffebee';
            statusMsg.style.color = '#c62828';
            statusMsg.style.border = '1px solid #ffcdd2';
            statusMsg.innerText = '⚠️ Processing has been cancelled.';
        }

        if (data.keys && data.keys.length > 0) {
            renderKeysOutput(data.keys);
        }

        if (typeof loadVaultFiles === 'function') {
            loadVaultFiles(data.action === 'scramble' ? 'encrypted' : 'decrypted');
        }

    } else if (data.status === 'error') {
        if (activeJobPollingInterval) {
            clearInterval(activeJobPollingInterval);
            activeJobPollingInterval = null;
        }
        if (spinner) {
            spinner.style.display = 'none';
            spinner.style.animationPlayState = 'paused';
        }
        if (cancelCont) cancelCont.style.display = 'none';

        if (progTitle) progTitle.innerText = `Processing Error`;
        if (statusMsg) {
            statusMsg.style.display = 'block';
            statusMsg.style.background = '#ffebee';
            statusMsg.style.color = '#c62828';
            statusMsg.style.border = '1px solid #ffcdd2';
            statusMsg.innerText = '❌ An error occurred during processing.';
        }

        if (data.errors && data.errors.length > 0) {
            const err = data.errors[0];
            openDebugger(`Error processing ${err.file}: ${err.error}`, err.traceback, err.diagnostic);
        }
    }
}

async function cancelProcessing() {
    const cancelBtn = document.getElementById('progCancelBtn');
    if (cancelBtn) {
        cancelBtn.disabled = true;
        cancelBtn.innerText = '⏳ Cancelling...';
        cancelBtn.style.opacity = '0.7';
    }

    try {
        const res = await fetch('/api/job/cancel', { method: 'POST' });
        const data = await res.json();
        const statusMsg = document.getElementById('progStatusMessage');
        if (statusMsg) {
            statusMsg.style.display = 'block';
            statusMsg.style.background = '#ffebee';
            statusMsg.style.color = '#c62828';
            statusMsg.style.border = '1px solid #ffcdd2';
            statusMsg.innerText = '⚠️ Processing has been cancelled.';
        }
        pollJobStatus();
    } catch (err) {
        console.error("Cancel request failed:", err);
    }
}

function keyHtml(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function renderKeysOutput(keys) {
    const keysOut = document.getElementById('keysOutput');
    if (!keysOut || !keys || !keys.length) return;

    keysOut.style.display = 'block';
    keysOut.innerHTML = '';

    keys.forEach(item => {
        const itemName = item.file || item.name || '';
        const keyVal = item.key || '';
        const outFile = item.out_file || '';
        const qrFile = item.qr_file || '';
        const isK85 = keyVal.startsWith('K85:');

        const k85Badge = isK85 
            ? `<span style="font-size: 10px; background: #ede9fe; color: #6d28d9; padding: 1px 5px; border-radius: 3px; font-weight: 700; border: 1px solid #ddd6fe;" title="Algorithmic Base85 Compressed Key">K85</span>` 
            : '';

        const qrBtn = qrFile ? `
            <a href="/api/vault/download?folder=encrypted&filename=${encodeURIComponent(qrFile)}" download="${keyHtml(qrFile)}" class="ios-btn-small" style="text-decoration: none; padding: 2px 6px; font-size: 11px; margin: 0; background: #e8f5e9; color: #2e7d32; border: 1px solid #81c784; cursor: pointer; border-radius: 4px; font-weight: bold; display: inline-flex; align-items: center; gap: 2px;" title="Download Key QR Code">📱 QR</a>
        ` : '';

        // Narrow screens used to clip the key and push the Copy button out of
        // the row (overflow:hidden on a nowrap flex row). Wrap the row, let the
        // key break across lines and keep the buttons on a full-width line.
        keysOut.innerHTML += `
            <div class="key-row" data-key="${keyHtml(keyVal)}" style="display: flex; flex-wrap: wrap; align-items: flex-start; gap: 6px; margin-bottom: 8px; background: rgba(0,0,0,0.03); padding: 6px 8px; border-radius: 6px; border: 1px solid #e1e4e8; box-sizing: border-box; max-width: 100%;">
                <span style="font-weight: 500; color: #333; font-size: 12px; flex: 1 1 100%; min-width: 0; word-break: break-all; overflow-wrap: anywhere;" title="${keyHtml(itemName)}">${keyHtml(itemName)}</span>
                <code title="${keyHtml(keyVal)}" style="flex: 1 1 100%; min-width: 0; display: block; background: #e1f5fe; color: #0288d1; padding: 4px 6px; border-radius: 4px; font-weight: bold; font-size: 12px; border: 1px dashed #0288d1; font-family: monospace; word-break: break-all; overflow-wrap: anywhere; white-space: normal; user-select: all; -webkit-user-select: all;">${keyHtml(keyVal)}</code>
                <div style="display: flex; flex-wrap: wrap; align-items: center; gap: 6px; width: 100%; min-width: 0;">
                    ${k85Badge}
                    ${qrBtn}
                    <button type="button" class="ios-btn-small" data-file="${keyHtml(outFile)}" onclick="saveKeyToFile(this.closest('.key-row').dataset.key, this.dataset.file, this)" style="padding: 2px 6px; font-size: 11px; margin: 0; background: linear-gradient(to bottom, #ffffff 0%, #eaeaea 100%); cursor: pointer; border-radius: 4px; font-weight: bold; border: 1px solid #b0b0b0;">💾 Save</button>
                    <button type="button" class="ios-btn-small" onclick="copyKeyToClipboard(this.closest('.key-row').dataset.key, this)" style="padding: 2px 6px; font-size: 11px; margin: 0; background: linear-gradient(to bottom, #ffffff 0%, #eaeaea 100%); cursor: pointer; border-radius: 4px; font-weight: bold; border: 1px solid #b0b0b0;">📋 Copy</button>
                </div>
            </div>
        `;
    });
}

function onDecKeyChanged(val) {
    val = (val || '').trim();
    const k85Badge = document.getElementById('decKeyK85Badge');
    const modeBadge = document.getElementById('decKeyModeBadge');
    const patchBadge = document.getElementById('decKeyPatchBadge');
    const spatialBadge = document.getElementById('decKeySpatialBadge');

    if (k85Badge) k85Badge.classList.toggle('hidden', !val.startsWith('K85:'));
    if (modeBadge) modeBadge.classList.toggle('hidden', !val.includes('|c') && !val.includes('|ext'));
    if (patchBadge) patchBadge.classList.toggle('hidden', !val.includes('|p:') && !val.includes('|psegs:'));
    if (spatialBadge) spatialBadge.classList.toggle('hidden', !val.includes('|roi:') && !val.includes('|psegs:'));
}

async function handleQrFileUpload(event) {
    const file = event.target.files && event.target.files[0];
    if (!file) return;

    const fd = new FormData();
    fd.append('qr_image', file);

    try {
        const res = await fetch('/api/scan_qr', { method: 'POST', body: fd });
        const data = await res.json();
        if (data.status === 'ok' && data.key) {
            const decKeyInput = document.getElementById('decKey');
            if (decKeyInput) {
                decKeyInput.value = data.key;
                onDecKeyChanged(data.key);
            }
            alert("✅ Decryption Key successfully extracted from QR Code!");
        } else {
            alert("Could not read QR code: " + (data.message || "Unknown error"));
        }
    } catch (err) {
        alert("Error scanning QR code: " + err.message);
    } finally {
        event.target.value = '';
    }
}

async function triggerAutoDetectMarkers() {
    const decryptUpload = document.getElementById('decryptUpload');
    let file = null;
    if (decryptUpload && decryptUpload.files && decryptUpload.files.length > 0) {
        file = decryptUpload.files[0];
    }

    if (!file && typeof selectedVaultMedia !== 'undefined' && selectedVaultMedia.decrypt && selectedVaultMedia.decrypt.length > 0) {
        const filename = selectedVaultMedia.decrypt[0];
        const folder = selectedVaultMedia.decryptFolder || 'encrypted';
        const fd = new FormData();
        fd.append('vault_filename', filename);
        fd.append('vault_folder', folder);
        return doDetectOpticalMarkers(fd);
    }

    if (!file) {
        alert("Please select or upload an encrypted media file in Step 1 first.");
        return;
    }

    const fd = new FormData();
    fd.append('file', file);
    return doDetectOpticalMarkers(fd);
}

async function doDetectOpticalMarkers(fd) {
    try {
        const res = await fetch('/api/detect_optical_markers', { method: 'POST', body: fd });
        const data = await res.json();
        if (data.status === 'ok' && data.roi) {
            const roi = data.roi;
            const roiStr = `|roi:${roi.join(',')}`;
            const decKeyInput = document.getElementById('decKey');
            if (decKeyInput) {
                let curVal = decKeyInput.value.trim();
                if (!curVal.includes('|roi:')) {
                    decKeyInput.value = (curVal ? curVal : '10x10|seed') + roiStr;
                }
                onDecKeyChanged(decKeyInput.value);
            }
            alert(`🎯 Optical B&W Corner Markers Detected!\nROI Coordinates: [${roi.join(', ')}]`);
        } else {
            alert(data.message || "No optical markers detected in this file.");
        }
    } catch (err) {
        alert("Error detecting optical markers: " + err.message);
    }
}

// Auto-check for running or recently completed jobs when page loads / reconnects
document.addEventListener('DOMContentLoaded', () => {
    fetch('/api/job/status').then(r => r.json()).then(data => {
        if (data && data.status && data.status !== 'idle') {
            renderJobState(data);
            if (data.status === 'running') {
                startJobPolling();
            }
        }
    }).catch(() => {});
});

function openDebugger(errorMessage, tracebackText, diagnostic) {
    const errorEl = document.getElementById('debugErrorMessage');
    const locationEl = document.getElementById('debugLocation');
    const rootCauseEl = document.getElementById('debugRootCause');
    const helpEl = document.getElementById('debugDiagnosticHelp');
    const snippetContainer = document.getElementById('debugCodeSnippetContainer');
    const snippetEl = document.getElementById('debugCodeSnippet');
    const localsBody = document.getElementById('debugLocalsBody');
    const tbEl = document.getElementById('debugTraceback');
    const modal = document.getElementById('debugModal');

    const diag = diagnostic || {};

    if (errorEl) {
        errorEl.innerText = diag.error_type ? `${diag.error_type}: ${diag.error_message || errorMessage}` : (errorMessage || 'Unknown Error');
    }
    
    if (locationEl) {
        locationEl.innerText = diag.file ? `Location: ${diag.file}:${diag.line || 0} in ${diag.function || 'unknown'}()` : 'Location: Unknown';
    }

    if (rootCauseEl) {
        rootCauseEl.innerText = diag.root_cause || 'Process execution interrupted by runtime exception.';
    }

    if (helpEl) {
        helpEl.innerText = diag.suggestion || 'Inspect the stack traceback and local variables below for details.';
    }

    if (snippetEl && snippetContainer) {
        if (diag.code_line && diag.code_line !== 'N/A') {
            snippetEl.innerText = `Line ${diag.line}: ${diag.code_line}`;
            snippetContainer.style.display = 'block';
        } else {
            snippetContainer.style.display = 'none';
        }
    }

    if (localsBody) {
        localsBody.innerHTML = '';
        const vars = diag.local_vars || {};
        const keys = Object.keys(vars);
        if (keys.length > 0) {
            keys.forEach(k => {
                const tr = document.createElement('tr');
                tr.style.borderBottom = '1px solid #e0e0e0';
                tr.innerHTML = `<td style="padding: 6px 10px; font-weight: bold; color: #0066cc;">${k}</td><td style="padding: 6px 10px; color: #333; word-break: break-all;">${vars[k]}</td>`;
                localsBody.appendChild(tr);
            });
        } else {
            localsBody.innerHTML = '<tr><td colspan="2" style="padding: 8px 10px; color: #888;">No local variables captured at failure.</td></tr>';
        }
    }

    if (tbEl) {
        tbEl.innerText = diag.traceback || tracebackText || "No Python traceback was generated.";
    }

    if (modal) modal.classList.remove('hidden');
}


function closeDebugger() {
    const modal = document.getElementById('debugModal');
    if (modal) modal.classList.add('hidden');
}

function copyTracebackToClipboard() {
    const errorEl = document.getElementById('debugErrorMessage');
    const tbEl = document.getElementById('debugTraceback');
    const copyBtn = document.getElementById('copyDebugLogBtn');
    
    const errorText = errorEl ? errorEl.innerText : '';
    const tracebackText = tbEl ? tbEl.innerText : '';
    const log = `Error: ${errorText}\n\nTraceback:\n${tracebackText}`;
    
    navigator.clipboard.writeText(log).then(() => {
        if (copyBtn) {
            const originalText = copyBtn.innerHTML;
            copyBtn.innerHTML = "✅ Copied!";
            setTimeout(() => {
                copyBtn.innerHTML = originalText;
            }, 2000);
        }
    }).catch(err => {
        console.error('Failed to copy text: ', err);
        alert('Failed to copy traceback to clipboard.');
    });
}

async function saveKeyToFile(key, filename, btn) {
    if (!filename) {
        alert("Key saved automatically next to the encrypted file.");
        return;
    }
    try {
        const res = await fetch('/api/save_key', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ filename: filename, key: key })
        });
        const data = await res.json();
        if (data.success) {
            const originalText = btn.innerHTML;
            btn.innerHTML = "✅ Saved";
            btn.style.color = "#34c759";
            btn.style.borderColor = "#34c759";
            setTimeout(() => {
                btn.innerHTML = originalText;
                btn.style.color = "";
                btn.style.borderColor = "#b0b0b0";
            }, 1500);
        } else {
            alert("Failed to save key file: " + (data.error || "unknown error"));
        }
    } catch (err) {
        alert("Failed to save key file.");
    }
}

function copyKeyToClipboard(text, btn) {
    const copied = () => {
        const originalText = btn.innerHTML;
        btn.innerHTML = "✅ Copied!";
        btn.style.color = "#34c759";
        btn.style.borderColor = "#34c759";
        setTimeout(() => {
            btn.innerHTML = originalText;
            btn.style.color = "";
            btn.style.borderColor = "#b0b0b0";
        }, 1500);
    };
    const legacyCopy = () => {
        // Mobile browsers often deny navigator.clipboard outside a secure
        // context or without a user gesture; a temporary textarea still works.
        const ta = document.createElement('textarea');
        ta.value = text;
        ta.setAttribute('readonly', '');
        ta.style.position = 'fixed';
        ta.style.top = '0';
        ta.style.left = '0';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        ta.setSelectionRange(0, ta.value.length);
        let ok = false;
        try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
        document.body.removeChild(ta);
        return ok;
    };
    if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(copied).catch(() => {
            if (legacyCopy()) copied();
            else alert('Failed to copy key to clipboard. Select the key text and copy it manually.');
        });
    } else if (legacyCopy()) {
        copied();
    } else {
        alert('Failed to copy key to clipboard. Select the key text and copy it manually.');
    }
}

async function startBatchWithFormData(fd, action) {
    const progBox = document.getElementById('progBox');
    const spinner = document.getElementById('progSpinner');
    const cancelCont = document.getElementById('progCancelContainer');
    const cancelBtn = document.getElementById('progCancelBtn');
    const statusMsg = document.getElementById('progStatusMessage');
    const keysOut = document.getElementById('keysOutput');
    const progTitle = document.getElementById('progTitle');
    const progFill = document.getElementById('progFill');
    const progText = document.getElementById('progText');

    if (progBox) progBox.style.display = 'block';
    if (spinner) {
        spinner.style.display = 'inline-block';
        spinner.style.animationPlayState = 'running';
    }
    if (cancelCont) cancelCont.style.display = 'block';
    if (cancelBtn) {
        cancelBtn.disabled = false;
        cancelBtn.innerText = '✕ Cancel Processing';
        cancelBtn.style.opacity = '1';
    }
    if (statusMsg) {
        statusMsg.style.display = 'none';
        statusMsg.innerText = '';
    }
    if (keysOut) {
        keysOut.style.display = 'none';
        keysOut.innerHTML = '';
    }
    if (progFill) {
        progFill.style.width = '0%';
        progFill.classList.remove('complete');
        progFill.classList.remove('indeterminate');
    }
    if (progText) progText.innerText = '0%';
    if (progTitle) progTitle.innerText = `Starting batch job...`;

    currentJobStartTime = Date.now();

    try {
        const data = await postJobStartWithProgress(fd);
        if (data.status === 'ok') {
            if (typeof window.updateColabFileStatus === 'function') window.updateColabFileStatus('checking');
            startJobPolling();
        } else {
            if (typeof window.updateColabFileStatus === 'function') window.updateColabFileStatus('error');
            alert(data.error || "Failed to start job");
            if (progBox) progBox.style.display = 'none';
        }
    } catch (e) {
        if (typeof window.updateColabFileStatus === 'function') window.updateColabFileStatus('error');
        alert("Error starting job: " + e.message);
        if (progBox) progBox.style.display = 'none';
    }
}
