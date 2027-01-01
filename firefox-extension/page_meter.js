/* Experimental: observe media.play() so off-document players can be measured. */
let soundCloudLastMedia = null;
try {
    const originalPlay = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function (...args) {
        soundCloudLastMedia = typeof WeakRef === "function" ? new WeakRef(this) : {deref: () => this};
        return Reflect.apply(originalPlay, this, args);
    };
} catch (_) { /* Keep the ordinary DOM-only fallback. */ }
/* Local-only, best-effort visualizer. Never records or transmits audio. */
const soundCloudLevelMeter = (() => {
    let audio = null;
    let context = null;
    let stream = null;
    let analyser = null;
    let samples = null;
    let retryAfter = 0;
    let silentReads = 0;
    let state = "waiting";

    function dispose() {
        if (stream) {
            for (const track of stream.getTracks()) track.stop();
        }
        if (context) context.close().catch(() => {});
        audio = context = stream = analyser = samples = null;
        silentReads = 0;
    }

    function resume() {
        if (context && context.state === "suspended") {
            context.resume().catch(() => {});
        }
    }

    function attach(element) {
        if (Date.now() < retryAfter) return;
        dispose();
        state = "waiting";
        try {
            const capture = element.captureStream || element.mozCaptureStream;
            const AudioContext = window.AudioContext || window.webkitAudioContext;
            if (!capture || !AudioContext) {
                state = "capture_unavailable";
                throw new Error("Media capture unavailable");
            }
            stream = capture.call(element);
            if (!stream.getAudioTracks().length) {
                state = "no_audio_track";
                throw new Error("No capturable audio track");
            }
            context = new AudioContext();
            const source = context.createMediaStreamSource(stream);
            analyser = context.createAnalyser();
            analyser.fftSize = 256;
            analyser.smoothingTimeConstant = 0.65;
            source.connect(analyser);
            // A silent output keeps the graph active without duplicating playback.
            const silent = context.createGain();
            silent.gain.value = 0;
            analyser.connect(silent);
            silent.connect(context.destination);
            samples = new Uint8Array(analyser.frequencyBinCount);
            audio = element;
            state = "context_suspended";
            resume();
        } catch (_error) {
            if (state !== "capture_unavailable" && state !== "no_audio_track") {
                state = "capture_error";
            }
            dispose();
            retryAfter = Date.now() + 5000;
        }
    }

    function read() {
        const elements = Array.from(document.querySelectorAll("audio, video"));
        const detached = soundCloudLastMedia && soundCloudLastMedia.deref();
        if (detached && !elements.includes(detached)) elements.push(detached);
        const element = elements.find(item => !item.paused && !item.ended);
        if (!element) {
            if (audio) dispose();
            state = elements.length ? "not_playing" : "no_audio_element";
            return null;
        }
        if (element !== audio) attach(element);
        if (!analyser || !context) return null;
        if (context.state !== "running") {
            state = "context_suspended";
            return null;
        }
        analyser.getByteFrequencyData(samples);
        const result = [];
        // 12 broad frequency bands; these are display levels, never raw samples.
        for (let band = 0; band < 12; band++) {
            const from = Math.floor(band * samples.length / 12);
            const to = Math.max(from + 1, Math.floor((band + 1) * samples.length / 12));
            let total = 0;
            for (let i = from; i < to; i++) total += samples[i];
            result.push(Math.round(total / (to - from)) / 255);
        }
        // A protected, muted or inaccessible stream may expose only zeroes.
        // After a short grace period let the UI use its decorative fallback.
        silentReads = result.every(value => value === 0) ? silentReads + 1 : 0;
        if (silentReads >= 6) {
            state = "silent_stream";
            return null;
        }
        state = result.some(value => value > 0) ? "active" : "warming_up";
        return result;
    }

    // Firefox may suspend an AudioContext created after a play promise resolves.
    // Retry from the next genuine user gesture, without changing playback.
    function onGesture() {
        read();
        resume();
    }
    document.addEventListener("pointerdown", onGesture, {passive: true});
    document.addEventListener("click", onGesture, {passive: true});
    document.addEventListener("keydown", onGesture, {passive: true});
    document.addEventListener("play", onGesture, true);
    window.addEventListener("pagehide", dispose, {once: true});
    return {read, stop: dispose, status: () => state};
})();

// Only coarse display bands and a bounded status leave this page, locally.
setInterval(() => {
    try {
        const levels = soundCloudLevelMeter.read();
        window.postMessage({type: "soundcloud-rpc-meter-v1", levels, state: soundCloudLevelMeter.status()}, window.location.origin);
    } catch (_) { /* Media visualization must never interfere with playback. */ }
}, 500);
