const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const test = require('node:test');

const code = fs.readFileSync(path.join(__dirname, '../firefox-extension/level_meter.js'), 'utf8');
const contentCode = fs.readFileSync(path.join(__dirname, '../firefox-extension/content.js'), 'utf8');

test('meter only exports aggregate levels and uses a silent output', () => {
    let stopped = false;
    let gain = null;
    const stream = {getAudioTracks: () => [{}], getTracks: () => [{stop: () => { stopped = true; }}]};
    const element = {paused: false, ended: false, captureStream: () => stream};
    class Context {
        constructor() { this.state = 'running'; this.destination = {}; }
        createMediaStreamSource() { return {connect() {}}; }
        createAnalyser() { return {frequencyBinCount: 128, connect() {}, getByteFrequencyData(a) { a.fill(128); }}; }
        createGain() { gain = {gain: {value: 1}, connect() {}}; return gain; }
        close() { return Promise.resolve(); }
    }
    const events = {};
    const sandbox = {document: {querySelectorAll: () => [element], addEventListener() {}},
        window: {AudioContext: Context, addEventListener: (name, fn) => {events[name] = fn;}},
        Uint8Array, Date, Math};
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);
    const levels = vm.runInContext('soundCloudLevelMeter.read()', sandbox);
    assert.equal(levels.length, 12);
    assert.ok(levels.every(value => value >= 0 && value <= 1));
    assert.equal(gain.gain.value, 0);
    events.pagehide();
    assert.equal(stopped, true);
});

test('a user gesture resumes a suspended Firefox audio context', () => {
    const listeners = {};
    const stream = {getAudioTracks: () => [{}], getTracks: () => []};
    const element = {paused: false, ended: false, captureStream: () => stream};
    let context;
    class Context {
        constructor() { context = this; this.state = 'suspended'; this.destination = {}; }
        createMediaStreamSource() { return {connect() {}}; }
        createAnalyser() { return {frequencyBinCount: 128, connect() {}, getByteFrequencyData(a) { a.fill(128); }}; }
        createGain() { return {gain: {value: 1}, connect() {}}; }
        resume() { this.state = 'running'; return Promise.resolve(); }
        close() { return Promise.resolve(); }
    }
    const sandbox = {document: {querySelectorAll: () => [element], addEventListener: (name, fn) => {listeners[name] = fn;}},
        window: {AudioContext: Context, addEventListener() {}}, Uint8Array, Date, Math};
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);
    listeners.pointerdown();
    assert.equal(context.state, 'running');
    assert.equal(vm.runInContext('soundCloudLevelMeter.read()', sandbox).length, 12);
});

test('missing audio capture falls back without disrupting playback', () => {
    const element = {paused: false, ended: false};
    const sandbox = {document: {querySelectorAll: () => [element], addEventListener() {}},
        window: {addEventListener() {}}, Uint8Array, Date, Math};
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);
    assert.equal(vm.runInContext('soundCloudLevelMeter.read()', sandbox), null);
    assert.equal(vm.runInContext('soundCloudLevelMeter.status()', sandbox), 'capture_unavailable');
});

test('prolonged zero output falls back and recovers when levels return', () => {
    let amplitude = 0;
    const stream = {getAudioTracks: () => [{}], getTracks: () => []};
    const element = {paused: false, ended: false, captureStream: () => stream};
    class Context {
        constructor() { this.state = 'running'; this.destination = {}; }
        createMediaStreamSource() { return {connect() {}}; }
        createAnalyser() { return {frequencyBinCount: 128, connect() {}, getByteFrequencyData(a) { a.fill(amplitude); }}; }
        createGain() { return {gain: {value: 1}, connect() {}}; }
        close() { return Promise.resolve(); }
    }
    const sandbox = {document: {querySelectorAll: () => [element], addEventListener() {}},
        window: {AudioContext: Context, addEventListener() {}}, Uint8Array, Date, Math};
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);
    for (let i = 0; i < 5; i++) assert.ok(vm.runInContext('soundCloudLevelMeter.read()', sandbox));
    assert.equal(vm.runInContext('soundCloudLevelMeter.read()', sandbox), null);
    assert.equal(vm.runInContext('soundCloudLevelMeter.status()', sandbox), 'silent_stream');
    amplitude = 128;
    assert.equal(vm.runInContext('soundCloudLevelMeter.read()', sandbox).length, 12);
    assert.equal(vm.runInContext('soundCloudLevelMeter.status()', sandbox), 'active');
});

test('meter distinguishes missing audio from a paused player', () => {
    let elements = [];
    const sandbox = {document: {querySelectorAll: () => elements, addEventListener() {}},
        window: {addEventListener() {}}, Uint8Array, Date, Math};
    vm.createContext(sandbox);
    vm.runInContext(code, sandbox);
    vm.runInContext('soundCloudLevelMeter.read()', sandbox);
    assert.equal(vm.runInContext('soundCloudLevelMeter.status()', sandbox), 'no_audio_element');
    elements = [{paused: true, ended: false}];
    vm.runInContext('soundCloudLevelMeter.read()', sandbox);
    assert.equal(vm.runInContext('soundCloudLevelMeter.status()', sandbox), 'not_playing');
});

test('a visualizer error does not prevent normal track metadata', () => {
    const title = {getAttribute: () => 'Example', innerText: 'Example'};
    const sandbox = {
        soundCloudLevelMeter: {read() {throw new Error('restricted');}, stop() {}},
        document: {querySelector: selector => selector === '.playbackSoundBadge__titleLink' ? title : null,
                   querySelectorAll: () => [], documentElement: {}},
        window: {location: {href: 'https://soundcloud.com/'}},
        console: {debug() {}},
        MutationObserver: class {observe() {}},
        setInterval() {}, clearTimeout() {}, setTimeout() {},
        fetch: async () => ({ok: true}),
    };
    vm.createContext(sandbox);
    vm.runInContext(contentCode, sandbox);
    const result = vm.runInContext('getNowPlaying()', sandbox);
    assert.equal(result.title, 'Example');
    assert.equal(result.audio_levels, undefined);
});
