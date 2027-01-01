// Headless smoke test for the audio settings UI (static/js/ui.js).
// Usage: node scratch/test_audio_settings_ui.js
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const ROOT = path.resolve(__dirname, '..');

function makeEl(id, props) {
    return Object.assign({
        id, value: '', checked: false, disabled: false, textContent: '',
        innerText: '', innerHTML: '', style: {}, options: [],
        selectedIndex: 0,
        addEventListener() {}
    }, props || {});
}

const els = {};
function el(id, props) {
    const e = makeEl(id, props);
    els[id] = e;
    return e;
}

function codecSelect(id, options) {
    const e = el(id, {
        value: options[0][0],
        options: options.map(([value, text]) => ({ value, text })),
        selectedIndex: 0
    });
    e.refresh = () => {
        e.selectedIndex = e.options.findIndex(o => o.value === e.value);
    };
    return e;
}

const codecs = [
    ['auto', 'Auto (Match Input)'], ['aac', 'AAC'], ['libmp3lame', 'MP3'],
    ['libopus', 'Opus'], ['flac', 'FLAC'], ['pcm_s16le', 'PCM 16-bit']
];
for (const prefix of ['audio', 'a']) {
    const sel = codecSelect(prefix + '_codec', codecs);
    el(prefix + '_bit_slider', { value: '320', min: '32', max: '320', step: '32' });
    el(prefix + '_bit_val');
    el(prefix + '_bit_label');
    el(prefix + '_bit_auto', { checked: true });
    el(prefix === 'a' ? 'aBitSliderContainer' : 'audioBitSliderContainer', { style: { display: 'none' } });
    // Keep selectedIndex in sync with value after direct assignment in tests.
    Object.defineProperty(sel, 'value', {
        get() { return this._value; },
        set(v) { this._value = v; this.refresh(); }
    });
    sel.value = 'auto';
}
el('audio_fmt', { value: 'auto' });
el('v_fmt', { value: 'auto' });

const sandbox = {
    document: { getElementById: (id) => els[id] || null, addEventListener() {} },
    window: { addEventListener() {} }, console, Math, parseInt, parseFloat, isFinite, Number, String,
    Object, Array, setTimeout, setInterval: () => 0, clearInterval() {}
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(path.join(ROOT, 'static/js/ui.js'), 'utf8'), sandbox);

let failures = 0;
function check(name, cond, extra) {
    if (cond) console.log('  OK   ' + name);
    else { console.log('  FAIL ' + name + (extra !== undefined ? ' -> ' + extra : '')); failures++; }
}

const audioHtml = fs.readFileSync(path.join(ROOT, 'templates/components/audio_studio.html'), 'utf8');
const videoHtml = fs.readFileSync(path.join(ROOT, 'templates/components/video_studio.html'), 'utf8');
check('audio_studio Auto checked by default', /id="audio_bit_auto"[^>]*checked/.test(audioHtml));
check('video_studio Auto checked by default', /id="a_bit_auto"[^>]*checked/.test(videoHtml));
check('audio_studio slider hidden by default', /id="audioBitSliderContainer"[^>]*display:\s*none/.test(audioHtml));
check('video_studio slider hidden by default', /id="aBitSliderContainer"[^>]*display:\s*none/.test(videoHtml));

// Auto selects the best bitrate for each codec, with no stale value leaking
// when the user switches between codecs.
for (const which of ['audio', 'video']) {
    const prefix = which === 'video' ? 'a' : 'audio';
    const container = els[prefix === 'a' ? 'aBitSliderContainer' : 'audioBitSliderContainer'];
    const auto = els[prefix + '_bit_auto'];
    const slider = els[prefix + '_bit_slider'];
    const label = els[prefix + '_bit_label'];
    const codec = els[prefix + '_codec'];

    codec.value = 'libopus';
    sandbox.onAudioCodecChanged(which);
    check(which + ': Opus auto=512k', auto.checked === true && Number(slider.max) === 512 && String(slider.value) === '512',
        `checked=${auto.checked} max=${slider.max} val=${slider.value}`);
    check(which + ': Opus auto label + hidden slider',
        label.innerHTML.includes('Best for Opus') && container.style.display === 'none', label.innerHTML);

    codec.value = 'aac';
    sandbox.onAudioCodecChanged(which);
    check(which + ': switching to AAC resets to 320k', auto.checked === true && Number(slider.max) === 320 && String(slider.value) === '320',
        `checked=${auto.checked} max=${slider.max} val=${slider.value}`);
    check(which + ': AAC label has no Opus ceiling', label.innerHTML.includes('320k'), label.innerHTML);

    sandbox.toggleAudioBitAuto(false, which);
    check(which + ': manual mode shows slider', container.style.display === 'flex' && label.innerHTML.includes('320k'), label.innerHTML);
    sandbox.toggleAudioBitAuto(true, which);
    check(which + ': Auto hides slider again', container.style.display === 'none' && label.innerHTML.includes('Best for AAC'));

    codec.value = 'flac';
    sandbox.onAudioCodecChanged(which);
    check(which + ': FLAC is lossless & Auto stays on',
        auto.checked === true && auto.disabled === true && container.style.display === 'none' &&
        label.innerHTML.includes('Lossless'), label.innerHTML);

    codec.value = 'libopus';
    sandbox.onAudioCodecChanged(which);
    check(which + ': leaving lossless restores Auto + 512k',
        auto.checked === true && auto.disabled === false && Number(slider.max) === 512 && String(slider.value) === '512');
}

// Container compatibility: unsupported codec + format is corrected in the UI.
els['audio_fmt'].value = '.ogg';
els['audio_codec'].value = 'aac';
sandbox.syncCodecWithContainer('audio');
check('container sync: .ogg switches AAC -> Opus',
    els['audio_codec'].value === 'libopus' && els['audio_bit_auto'].checked === true && String(els['audio_bit_slider'].value) === '512',
    els['audio_codec'].value);
els['audio_fmt'].value = '.m4a';
sandbox.syncCodecWithContainer('audio');
check('container sync: .m4a switches Opus -> AAC', els['audio_codec'].value === 'aac', els['audio_codec'].value);
els['v_fmt'].value = '.webm';
els['a_codec'].value = 'aac';
sandbox.syncCodecWithContainer('video');
check('container sync: .webm switches AAC -> Opus', els['a_codec'].value === 'libopus', els['a_codec'].value);

console.log('RESULT: ' + (failures ? 'FAIL' : 'PASS'));
process.exit(failures ? 1 : 0);
