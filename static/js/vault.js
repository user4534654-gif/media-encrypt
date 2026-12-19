function vaultHtml(s) {
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}

function vaultJsArg(s) {
    // Safe inside a single-quoted JS string in a double-quoted HTML attribute.
    return String(s == null ? '' : s)
        .replace(/\\/g, '\\\\').replace(/'/g, "\\'").replace(/"/g, '\\"')
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/"/g, '&quot;');
}

function vaultServeUrl(folder, filename) {
    // Query parameters keep a leading '#' in filenames intact through tunnel
    // proxies, which may decode %23 in the path and truncate it.
    return `/api/vault/serve?folder=${encodeURIComponent(folder)}&filename=${encodeURIComponent(filename)}`;
}

function vaultDownloadUrl(folder, filename) {
    return `/api/vault/download?folder=${encodeURIComponent(folder)}&filename=${encodeURIComponent(filename)}`;
}

async function loadVault() {
    const res = await fetch(`/api/vault?folder=${activeFolder}`);
    const data = await res.json();
    const grid = document.getElementById('vaultGrid');
    if (!grid) return;
    grid.innerHTML = '';
    
    if (!data.files || data.files.length === 0) {
        grid.innerHTML = '<p style="color:#666; grid-column: 1 / -1; text-align:center; font-weight:bold; margin-top:20px;">Directory is empty.</p>';
        return;
    }
    
    data.files.forEach(f => {
        const isVideo = f.match(/\.(mp4|mkv|avi|webm|mov|m4v|3gp)$/i);
        const isAudio = f.match(/\.(mp3|wav|ogg|flac|m4a)$/i);
        const isImage = f.match(/\.(jpg|jpeg|png|bmp|gif|webp|avif)$/i);
        
        let preview = '';
        if (isImage) {
            preview = `<img src="${vaultServeUrl(activeFolder, f)}" style="width: 100px; height: 75px; object-fit: cover; border-radius: 6px; border: 1px solid #c8c7cc; margin-bottom: 5px;" alt="Image preview">`;
        } else if (isVideo) {
            preview = `
                <div style="width: 100px; height: 75px; position: relative; border-radius: 6px; border: 1px solid #c8c7cc; overflow: hidden; margin-bottom: 5px; background: rgba(0,0,0,0.05); display: flex; align-items: center; justify-content: center;">
                    <div class="video-fallback" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; display: flex; align-items: center; justify-content: center; font-size: 2.2em; z-index: 1;">🎬</div>
                    <video src="${vaultServeUrl(activeFolder, f)}#t=0.1" style="position: absolute; top: 0; left: 0; width: 100%; height: 100%; object-fit: cover; z-index: 2; display: none;" preload="metadata" muted onloadedmetadata="this.style.display='block';" onerror="this.style.display='none';"></video>
                </div>
            `;
        } else if (isAudio) {
            preview = `<div style="font-size: 2.5em; margin-bottom:5px; height: 75px; display: flex; align-items: center; justify-content: center;">🎵</div>`;
        } else {
            preview = `<div style="font-size: 2.5em; margin-bottom:5px; height: 75px; display: flex; align-items: center; justify-content: center;">📄</div>`;
        }

        grid.innerHTML += `
            <div class="vault-item">
                <div style="width: 100%; display: flex; justify-content: center; align-items: center;">${preview}</div>
                <span title="${vaultHtml(f)}">${vaultHtml(f)}</span>
                <div class="vault-actions" style="display: flex; flex-direction: column; gap: 4px; width: 100%;">
                    <div style="display: flex; gap: 4px; width: 100%;">
                        <button class="vault-btn" style="flex: 1;" onclick="viewMedia('${vaultJsArg(activeFolder)}', '${vaultJsArg(f)}')">View</button>
                        <button class="vault-btn" style="flex: 1; background: linear-gradient(to bottom, #9eb0c0 0%, #304f69 100%); color: #fff; border-color: #1a3348;" onclick="openMedia('${vaultJsArg(activeFolder)}', '${vaultJsArg(f)}')">Open</button>
                    </div>
                    <div style="display: flex; gap: 4px; width: 100%;">
                        <a href="${vaultDownloadUrl(activeFolder, f)}" download="${vaultHtml(f)}" class="vault-btn" style="flex: 1; text-decoration: none; text-align: center; line-height: 18px;">Download</a>
                        <button class="vault-btn delete" style="flex: 1;" onclick="deleteMedia('${vaultJsArg(activeFolder)}', '${vaultJsArg(f)}')">Delete</button>
                    </div>
                </div>
            </div>
        `;
    });
}

async function openMedia(folder, filename) {
    try {
        const res = await fetch('/api/open_file', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ folder: folder, filename: filename })
        });
        const data = await res.json();
        if (data.error) {
            alert(`Error opening file: ${data.error}`);
        }
    } catch (err) {
        alert("Failed to open file via server.");
    }
}

function viewMedia(folder, filename) {
    const ext = filename.split('.').pop().toLowerCase();
    const url = vaultServeUrl(folder, filename);
    const downloadUrl = vaultDownloadUrl(folder, filename);
    let content = '';
    
    if (['mp4', 'webm', 'ogg', 'mov', 'mkv', 'avi', 'm4v', '3gp'].includes(ext)) {
        const mimeType = ext === 'webm' ? 'video/webm' : (ext === 'ogg' ? 'video/ogg' : 'video/mp4');
        content = `
            <div style="display: flex; flex-direction: column; align-items: center; gap: 10px; padding: 10px;">
                <video controls autoplay style="max-width:85vw; max-height:75vh; border-radius:4px; outline:none;">
                    <source src="${url}" type="${mimeType}">
                </video>
                <div style="display: flex; gap: 8px; flex-wrap: wrap; justify-content: center;">
                    <button class="ios-btn-small" style="max-width: 200px;" onclick="openMedia('${vaultJsArg(folder)}', '${vaultJsArg(filename)}')">📺 Open in System Player</button>
                    <a href="${downloadUrl}" download="${vaultHtml(filename)}" class="ios-btn-small" style="text-decoration: none; line-height: 14px;">⬇️ Download</a>
                </div>
            </div>
        `;
    } else if (['mp3', 'wav', 'flac', 'm4a'].includes(ext)) {
        content = `
            <div style="padding:40px; text-align:center;">
                <div style="font-size:4em; margin-bottom:20px;">🎵</div>
                <audio src="${url}" controls autoplay style="outline:none; margin-bottom: 15px;"></audio>
                <div>
                    <button class="ios-btn-small" onclick="openMedia('${vaultJsArg(folder)}', '${vaultJsArg(filename)}')">🔊 Open in System Player</button>
                    <a href="${downloadUrl}" download="${vaultHtml(filename)}" class="ios-btn-small" style="text-decoration: none; line-height: 14px;">⬇️ Download</a>
                </div>
            </div>`;
    } else if (['jpg', 'jpeg', 'png', 'bmp', 'gif', 'webp', 'avif'].includes(ext)) {
        content = `
            <div style="display: flex; flex-direction: column; align-items: center; gap: 10px; padding: 10px;">
                <img src="${url}" style="max-width:85vw; max-height:75vh; border-radius:4px; box-shadow: 0 4px 20px rgba(0,0,0,0.8);">
                <button class="ios-btn-small" style="max-width: 200px;" onclick="openMedia('${vaultJsArg(folder)}', '${vaultJsArg(filename)}')">🖼️ Open in System Viewer</button>
                <a href="${downloadUrl}" download="${vaultHtml(filename)}" class="ios-btn-small" style="text-decoration: none; line-height: 14px;">⬇️ Download</a>
            </div>
        `;
    } else {
        content = `
            <div style="padding:40px; text-align:center;">
                <div style="font-size:3em; margin-bottom:15px;">⚠️</div>
                <p style="font-weight: bold; margin-bottom: 15px;">Browser playback not supported for .${ext} files.</p>
                <div style="display:flex; gap:10px; justify-content:center;">
                    <button class="ios-btn-small" onclick="openMedia('${vaultJsArg(folder)}', '${vaultJsArg(filename)}')">Open in System Player</button>
                    <a href="${downloadUrl}" download="${vaultHtml(filename)}" class="ios-btn-small" style="text-decoration:none; line-height:14px; background:linear-gradient(to bottom, #ffffff 0%, #c8c8c8 100%); color:#333; border-color:#a0a0a0;">Download</a>
                </div>
            </div>`;
    }

    // Pre-processing metadata block: size, resolution, duration, codecs.
    content += `<div id="vaultMediaMeta" class="mi-meta-loading">⏳ Loading file data…</div>`;

    const contentEl = document.getElementById('mediaViewerContent');
    const modalEl = document.getElementById('mediaModal');
    if (contentEl) contentEl.innerHTML = content;
    if (modalEl) modalEl.classList.remove('hidden');

    // Fetch exact data from the server (ffprobe/PyAV) without blocking the player.
    fetch(`/api/vault_file_info?filename=${encodeURIComponent(filename)}&folder=${encodeURIComponent(folder)}`)
        .then(r => r.ok ? r.json() : null)
        .then(d => {
            const metaEl = document.getElementById('vaultMediaMeta');
            if (!metaEl || !d) { if (metaEl) metaEl.innerHTML = ''; return; }
            const info = d.info || {};
            const sizeBytes = d.size_bytes;
            const fmtSize = (function (b) {
                if (b == null) return info.file_size_mb != null ? info.file_size_mb + ' MB' : '—';
                if (b < 1024) return b + ' B';
                const u = ['B', 'KB', 'MB', 'GB']; let i = 0; let v = b;
                while (v >= 1024 && i < u.length - 1) { v /= 1024; i++; }
                return v.toFixed(v >= 100 ? 1 : 2) + ' ' + u[i];
            })(sizeBytes);
            const rows = [
                ['📄 File', filename],
                ['💾 Size', fmtSize],
                ['📐 Resolution', info.resolution || '—'],
                ['⏱ Duration', info.duration || '—'],
                ['🎬 Video', [info.video_codec, info.video_bitrate].filter(Boolean).join(' · ') || '—'],
                ['🎵 Audio', [info.audio_codec, info.audio_sr ? info.audio_sr + ' Hz' : null, info.audio_bitrate].filter(Boolean).join(' · ') || '—'],
                ['📦 Format', info.format || '—'],
            ].map(([k, v]) => {
                const safeV = String(v).replace(/&/g, '&amp;').replace(/</g, '&lt;');
                return `<div class="mi-row"><span class="mi-label">${k}</span><span class="mi-value">${safeV}</span></div>`;
            }).join('');
            metaEl.classList.remove('mi-meta-loading');
            metaEl.innerHTML = `<div style="max-width:520px; margin:0 auto; width:100%;"><div class="mi-table">${rows}</div></div>`;
        })
        .catch(() => {
            const metaEl = document.getElementById('vaultMediaMeta');
            if (metaEl) metaEl.innerHTML = '';
        });
}

function closeViewer() {
    const modalEl = document.getElementById('mediaModal');
    const contentEl = document.getElementById('mediaViewerContent');
    if (modalEl) modalEl.classList.add('hidden');
    if (contentEl) contentEl.innerHTML = '';
}

async function deleteMedia(folder, filename) {
    if (!confirm(`Are you sure you want to delete ${filename}?`)) return;
    // POST with a JSON body keeps the whole filename intact: tunnel proxies
    // may decode %23 in a URL path to '#', truncating names that start with it.
    // Some proxies also drop non-GET/POST methods, so DELETE is only a fallback.
    try {
        let res = await fetch('/api/vault/delete', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ folder: folder, filename: filename })
        });
        if (res.status === 404 || res.status === 405) {
            res = await fetch(`/api/vault/${encodeURIComponent(folder)}/${encodeURIComponent(filename)}`, { method: 'DELETE' });
        }
        if (!res.ok) {
            alert(`Delete failed (HTTP ${res.status}). The file was not removed.`);
            return;
        }
        const data = await res.json().catch(() => ({}));
        if (data.error) {
            alert(`Delete failed: ${data.error}`);
            return;
        }
    } catch (err) {
        alert(`Delete failed: ${err.message || err}`);
        return;
    }
    loadVault();
}

// ── VAULT PICKER MODAL STATE & LOGIC ──────────────────────────────────────────
let vaultPickerTarget = { mediaType: 'video', isCenter: false };
let currentPickerFolder = 'input';
let selectedVaultMedia = {
    video: null,
    videoFolder: 'input',
    videoCenter: null,
    videoCenterFolder: 'input',
    image: null,
    imageFolder: 'input',
    imageCenter: null,
    imageCenterFolder: 'input',
    audio: null,
    audioFolder: 'input',
    decrypt: [],
    decryptFolder: 'encrypted'
};

async function openInputVaultPicker(mediaType, isCenter = false) {
    vaultPickerTarget = { mediaType, isCenter };
    const titleEl = document.getElementById('vaultPickerTitle');
    if (titleEl) {
        titleEl.innerText = `📂 Select ${isCenter ? 'Center ' : ''}${mediaType.toUpperCase()} from Vault`;
    }
    
    // Choose sensible default folder for the target media
    if (mediaType === 'decrypt') {
        currentPickerFolder = 'encrypted';
    } else {
        currentPickerFolder = 'input';
    }
    
    switchPickerFolder(currentPickerFolder, false);

    const modal = document.getElementById('vaultPickerModal');
    if (modal) modal.classList.remove('hidden');
    await refreshVaultPicker();
}

function closeVaultPicker() {
    const modal = document.getElementById('vaultPickerModal');
    if (modal) modal.classList.add('hidden');
}

function switchPickerFolder(folder, doRefresh = true) {
    currentPickerFolder = folder;
    ['input', 'encrypted', 'decrypted'].forEach(f => {
        const cap = f.charAt(0).toUpperCase() + f.slice(1);
        const btn = document.getElementById('pickerTab' + cap);
        if (btn) btn.classList.toggle('active', f === folder);
    });

    const badge = document.getElementById('vaultPickerFolderBadge');
    if (badge) {
        const labels = { 'input': 'Inputs', 'encrypted': 'Encrypted', 'decrypted': 'Decrypted' };
        const colors = { 'input': '#007aff', 'encrypted': '#ff9500', 'decrypted': '#34c759' };
        badge.innerText = labels[folder] || folder;
        badge.style.color = colors[folder] || '#007aff';
    }

    if (doRefresh) {
        refreshVaultPicker();
    }
}

async function refreshVaultPicker() {
    const listEl = document.getElementById('vaultPickerList');
    if (!listEl) return;
    listEl.innerHTML = '<div style="padding: 20px; text-align: center; color: #888;">Loading vault files...</div>';

    const countEl = document.getElementById('vaultPickerCount');
    const folderLabels = { 'input': 'Inputs', 'encrypted': 'Encrypted', 'decrypted': 'Decrypted' };
    const folderColors = { 'input': '#007aff', 'encrypted': '#ff9500', 'decrypted': '#34c759' };
    const currentFolderLabel = folderLabels[currentPickerFolder] || currentPickerFolder;
    const currentFolderColor = folderColors[currentPickerFolder] || '#007aff';

    try {
        const res = await fetch(`/api/vault?folder=${currentPickerFolder}`);
        const data = await res.json();
        const files = data.files || [];

        if (countEl) countEl.innerText = `${files.length} file(s)`;

        if (files.length === 0) {
            listEl.innerHTML = `<div style="padding: 25px; text-align: center; color: #888;">No files found in <b>${currentFolderLabel}</b> folder.</div>`;
            return;
        }

        listEl.innerHTML = '';
        files.forEach(f => {
            const isVideo = f.match(/\.(mp4|mkv|avi|webm|mov|m4v|3gp)$/i);
            const isAudio = f.match(/\.(mp3|wav|ogg|flac|m4a)$/i);
            const isImage = f.match(/\.(jpg|jpeg|png|bmp|gif|webp|avif)$/i);

            let icon = '📄';
            if (isVideo) icon = '🎬';
            else if (isAudio) icon = '🎵';
            else if (isImage) icon = '🖼️';

            const item = document.createElement('div');
            item.className = 'vault-picker-item';
            item.innerHTML = `
                <div style="display: flex; align-items: center; gap: 8px; overflow: hidden; flex: 1; min-width: 0;">
                    <span style="font-size: 1.4em;">${icon}</span>
                    <div style="display: flex; flex-direction: column; overflow: hidden; gap: 2px;">
                        <span class="vault-picker-name" title="${f}" style="white-space: nowrap; overflow: hidden; text-overflow: ellipsis; font-weight: 500;">${f}</span>
                        <span style="font-size: 10px; color: ${currentFolderColor}; font-weight: 600;">[${currentFolderLabel}]</span>
                    </div>
                </div>
                <button type="button" class="ios-btn-small" style="padding: 4px 12px; font-weight: 600; white-space: nowrap;" onclick="selectVaultFile('${f.replace(/'/g, "\\'")}', '${currentPickerFolder}')">Select</button>
            `;
            listEl.appendChild(item);
        });
    } catch (e) {
        listEl.innerHTML = `<div style="padding: 20px; text-align: center; color: #ff3b30;">Error loading files: ${e.message}</div>`;
        if (countEl) countEl.innerText = 'Error';
    }
}

async function selectVaultFile(filename, folder = 'input') {
    const { mediaType, isCenter } = vaultPickerTarget;
    await selectVaultFileDirectly(filename, mediaType, isCenter, folder);
    closeVaultPicker();
}

async function selectVaultFileDirectly(filename, mediaType, isCenter, folder = 'input') {
    const folderLabels = { 'input': 'Inputs', 'encrypted': 'Encrypted', 'decrypted': 'Decrypted' };
    const folderColors = { 'input': '#007aff', 'encrypted': '#ff9500', 'decrypted': '#34c759' };
    const folderLabel = folderLabels[folder] || folder;
    const folderColor = folderColors[folder] || '#007aff';

    try {
        const res = await fetch(`/api/vault_file_info?filename=${encodeURIComponent(filename)}&folder=${folder}`);
        const data = await res.json();
        const fileUrl = data.url || vaultServeUrl(folder, filename);

        if (mediaType === 'video') {
            if (isCenter) {
                selectedVaultMedia.videoCenter = filename;
                selectedVaultMedia.videoCenterFolder = folder;
                const cList = document.getElementById('centerFileList');
                if (cList) cList.innerHTML = `<span class="badge" style="background:${folderColor}; color:#fff;">📁 Vault [${folderLabel}] (Center): ${filename}</span>`;
                if (typeof loadCenterVideoPreview === 'function') {
                    loadCenterVideoPreview(fileUrl, filename);
                }
            } else {
                selectedVaultMedia.video = filename;
                selectedVaultMedia.videoFolder = folder;
                const fList = document.getElementById('fileList');
                if (fList) fList.innerHTML = `<span class="badge" style="background:${folderColor}; color:#fff;">📁 Vault [${folderLabel}]: ${filename}</span>`;
                if (typeof loadVideoPreview === 'function') {
                    loadVideoPreview(fileUrl, filename, data.info);
                }
            }
        } else if (mediaType === 'image') {
            if (isCenter) {
                selectedVaultMedia.imageCenter = filename;
                selectedVaultMedia.imageCenterFolder = folder;
                const cList = document.getElementById('centerImageList');
                if (cList) cList.innerHTML = `<span class="badge" style="background:${folderColor}; color:#fff;">📁 Vault [${folderLabel}] (Center): ${filename}</span>`;
                if (typeof loadCenterImagePreview === 'function') {
                    loadCenterImagePreview(fileUrl, filename);
                }
            } else {
                selectedVaultMedia.image = filename;
                selectedVaultMedia.imageFolder = folder;
                const iList = document.getElementById('imageList');
                if (iList) iList.innerHTML = `<span class="badge" style="background:${folderColor}; color:#fff;">📁 Vault [${folderLabel}]: ${filename}</span>`;
                if (typeof loadImagePreview === 'function') {
                    loadImagePreview(fileUrl, filename);
                }
            }
        } else if (mediaType === 'audio') {
            selectedVaultMedia.audio = filename;
            selectedVaultMedia.audioFolder = folder;
            const aList = document.getElementById('audioList');
            if (aList) aList.innerHTML = `<span class="badge" style="background:${folderColor}; color:#fff;">📁 Vault [${folderLabel}]: ${filename}</span>`;
            if (typeof loadAudioPreview === 'function') {
                loadAudioPreview(fileUrl, filename);
            }
        } else if (mediaType === 'patch_video') {
            const pList = document.getElementById('patchFileList');
            if (pList) pList.innerHTML = `<span class="badge" style="background:${folderColor}; color:#fff;">📁 Vault [${folderLabel}]: ${filename}</span>`;
            const player = document.getElementById('patchVideoPlayer');
            const editorGroup = document.getElementById('patchEditorGroup');
            if (player) {
                player.src = fileUrl;
                player.load();
            }
            if (editorGroup) {
                editorGroup.style.display = 'block';
            }
            fetch(fileUrl).then(r => r.blob()).then(blob => {
                patchBaseFile = new File([blob], filename, { type: blob.type || 'video/mp4' });
            }).catch(() => {
                patchBaseFile = { name: filename, isVault: true, folder: folder };
            });
        } else if (mediaType === 'patch_center') {
            const cList = document.getElementById('patchCenterFileList');
            if (cList) cList.innerHTML = `<span class="badge" style="background:${folderColor}; color:#fff;">📁 Vault [${folderLabel}]: ${filename}</span>`;
            fetch(fileUrl).then(r => r.blob()).then(blob => {
                patchCenterFile = new File([blob], filename, { type: blob.type || 'video/mp4' });
            }).catch(() => {
                patchCenterFile = { name: filename, isVault: true, folder: folder };
            });
        } else if (mediaType === 'decrypt') {
            selectedVaultMedia.decrypt = [filename];
            selectedVaultMedia.decryptFolder = folder;
            const dList = document.getElementById('decryptFileList');
            if (dList) dList.innerHTML = `<span class="badge" style="background:${folderColor}; color:#fff;">📁 Vault [${folderLabel}]: ${filename}</span>`;
        } else if (mediaType === 'track_l_custom' || mediaType === 'track_r_custom') {
            const channel = mediaType === 'track_l_custom' ? 'L' : 'R';
            if (typeof setCustomTrackVault === 'function') {
                setCustomTrackVault(channel, filename, folder);
            }
        }
    } catch (e) {
        console.error("Failed to select vault file:", e);
    }
}

