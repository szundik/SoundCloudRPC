let lastPayload = "";
let requestInProgress = false;
let scheduledSend = null;
let meterAvailable = false;


function cleanText(value) {
    let text = (value || "")
        .replace(/Current track:/gi, "")
        .replace(/\s+/g, " ")
        .trim();

    // Példa: "NautilusNautilus" → "Nautilus"
    const half = Math.floor(text.length / 2);

    if (
        text.length % 2 === 0 &&
        text.slice(0, half) === text.slice(half)
    ) {
        text = text.slice(0, half);
    }

    return text.trim();
}


function getText(selector) {
    const element = document.querySelector(selector);

    if (!element) {
        return "";
    }

    return cleanText(
        element.getAttribute("title") ||
        element.getAttribute("aria-label") ||
        element.innerText ||
        element.textContent ||
        ""
    );
}


function parseClock(value) {
    const text = (value || "").trim();
    const match = text.match(/(?:^|\D)(\d+):(\d{1,2})(?::(\d{1,2}))?(?:\.\d+)?/);

    if (!match) {
        return null;
    }

    const first = Number(match[1]);
    const second = Number(match[2]);
    if (match[3] !== undefined) {
        const third = Number(match[3]);
        return second < 60 && third < 60 ? first * 3600 + second * 60 + third : null;
    }
    return second < 60 ? first * 60 + second : null;
}


function getPlaybackPosition() {
    const audioElements = Array.from(
        document.querySelectorAll("audio")
    );

    // Elsőként az éppen aktív HTML audio elemet használjuk.
    const activeAudio = audioElements.find(
        audio => !audio.paused && !audio.ended
    );

    const fallbackAudio = audioElements.find(
        audio => Number.isFinite(audio.currentTime) && audio.currentTime > 0
    );

    const audio = activeAudio || fallbackAudio;

    let position = 0;
    let duration = 0;

    if (audio) {
        position = Number.isFinite(audio.currentTime)
            ? audio.currentTime
            : 0;
        duration = Number.isFinite(audio.duration)
            ? audio.duration
            : 0;
    }

    // SoundCloud újabb felületein a látható idővonal megbízhatóbb,
    // mint az audio elem, ezért másodlagos forrásként ezt is olvassuk.
    const passedElement = document.querySelector(
        ".playbackTimeline__timePassed, " +
        ".playbackTimeline__timePassed span, " +
        "[data-testid='playback-time-passed']"
    );

    const durationElement = document.querySelector(
        ".playbackTimeline__duration, " +
        ".playbackTimeline__duration span, " +
        "[data-testid='playback-time-duration']"
    );

    const domPosition = parseClock(
        passedElement?.getAttribute("aria-label") ||
        passedElement?.innerText ||
        passedElement?.textContent ||
        ""
    );

    const domDuration = parseClock(
        durationElement?.getAttribute("aria-label") ||
        durationElement?.innerText ||
        durationElement?.textContent ||
        ""
    );

    if (domPosition !== null) {
        position = domPosition;
    }

    if (domDuration !== null) {
        duration = domDuration;
    }

    return { position, duration };
}


function getNowPlaying() {
    const titleElement = document.querySelector(
        ".playbackSoundBadge__titleLink"
    );

    const title = cleanText(
        titleElement?.getAttribute("title") ||
        titleElement?.getAttribute("aria-label") ||
        titleElement?.innerText ||
        titleElement?.textContent ||
        ""
    );

    const artist =
        getText(".playbackSoundBadge__lightLink") ||
        getText(".playbackSoundBadge__titleContextContainer a");

    const playButton = document.querySelector(
        ".playControl, .playControls__play"
    );

    const ariaLabel = (
        playButton?.getAttribute("aria-label") || ""
    ).toLowerCase();

    const playing =
        playButton?.classList.contains("playing") ||
        ariaLabel.includes("pause");


    let position = 0;
    let duration = 0;

    try {
        const playback = getPlaybackPosition();
        position = playback.position;
        duration = playback.duration;
    } catch (error) {
        // A pozíció nem akadályozhatja meg a számadatok elküldését.
        console.debug(
            "SoundCloud pozíció nem olvasható:",
            error
        );
    }


    const artworkElement = document.querySelector(
        ".playbackSoundBadge__avatar img, " +
        ".playbackSoundBadge__avatar span"
    );

    let artwork = "";

    if (artworkElement) {
        if (artworkElement.tagName === "IMG") {
            artwork = artworkElement.src || "";
        } else {
            const background =
                artworkElement.style.backgroundImage ||
                window.getComputedStyle(artworkElement).backgroundImage;

            const match = background.match(
                /url\(["']?(.*?)["']?\)/
            );

            artwork = match?.[1] || "";
        }
    }

    if (!title) {
        meterAvailable = false;
        try {
            if (typeof soundCloudLevelMeter !== "undefined") soundCloudLevelMeter.stop();
        } catch (_error) {
            // Metadata updates must not depend on visualizer cleanup.
        }
        return null;
    }

    let audioLevels = null;
    try {
        if (typeof soundCloudLevelMeter !== "undefined") {
            audioLevels = soundCloudLevelMeter.read();
        }
    } catch (error) {
        // A visualizer failure must never block normal playback updates.
        console.debug("SoundCloud visualizer unavailable:", error);
    }
    meterAvailable = Array.isArray(audioLevels);
    const payload = {
        source: "soundcloud",
        title,
        artist: artist || "Unknown artist",
        playing,

        // Új adatok a lyrics rendszerhez
        position,
        duration,

        artwork,
        page_url: window.location.href
    };
    if (audioLevels) payload.audio_levels = audioLevels;
    try {
        if (typeof soundCloudLevelMeter !== "undefined" && typeof soundCloudLevelMeter.status === "function") {
            payload.audio_state = soundCloudLevelMeter.status();
        }
    } catch (_error) {
        // Diagnostics must not interrupt playback metadata.
    }
    return payload;
}


async function sendNowPlaying() {
    if (requestInProgress) {
        return;
    }

    const data = getNowPlaying();

    if (!data) {
        return;
    }

    const serialized = JSON.stringify(data);

    requestInProgress = true;

    try {
        const response = await fetch(
            "http://127.0.0.1:8765/now-playing",
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: serialized
            }
        );

        if (response.ok) {
            lastPayload = serialized;
        }
    } catch (error) {
        console.debug(
            "SoundCloud RPC bridge nem érhető el:",
            error
        );
    } finally {
        requestInProgress = false;
    }
}


function scheduleSend() {
    clearTimeout(scheduledSend);

    scheduledSend = setTimeout(() => {
        sendNowPlaying();
    }, 300);
}


const observer = new MutationObserver(scheduleSend);

observer.observe(document.documentElement, {
    subtree: true,
    childList: true,
    attributes: true,
    characterData: true
});


setInterval(sendNowPlaying, 1000);
setInterval(() => {
    if (meterAvailable) sendNowPlaying();
}, 250);

sendNowPlaying();
