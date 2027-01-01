/* Isolated receiver: accepts only bounded visual levels from this page. */
const soundCloudLevelMeter = (() => {
    const states = new Set(["waiting", "no_audio_element", "not_playing", "capture_unavailable", "no_audio_track", "capture_error", "context_suspended", "silent_stream", "warming_up", "active"]);
    let last = null, state = "waiting", receivedAt = 0;
    window.addEventListener("message", event => {
        if (event.source !== window || event.origin !== window.location.origin || !event.data || event.data.type !== "soundcloud-rpc-meter-v1") return;
        const data = event.data;
        if (!states.has(data.state)) return;
        if (data.levels !== null && (!Array.isArray(data.levels) || data.levels.length !== 12 || !data.levels.every(v => typeof v === "number" && Number.isFinite(v) && v >= 0 && v <= 1))) return;
        last = data.levels; state = data.state; receivedAt = Date.now();
    });
    return {
        read: () => Date.now() - receivedAt < 3000 ? last : null,
        status: () => Date.now() - receivedAt < 3000 ? state : "waiting",
        stop: () => { last = null; state = "waiting"; receivedAt = 0; }
    };
})();
