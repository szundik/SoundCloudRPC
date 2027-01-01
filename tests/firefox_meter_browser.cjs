/* Browser integration check with a synthetic signal sent to a CI-only null sink. */
const assert = require('node:assert/strict');
const path = require('node:path');
const {firefox} = require('playwright');

(async () => {
    const browser = await firefox.launch({headless: true});
    try {
        const page = await browser.newPage();
        await page.setContent('<button id="start">Start</button><button id="interact">Interact</button><audio id="test-audio"></audio>');
        await page.evaluate(() => {
            window.fixtureContexts = [];
            const OriginalAudioContext = window.AudioContext;
            window.AudioContext = class extends OriginalAudioContext {
                constructor(...args) { super(...args); window.fixtureContexts.push(this); }
            };
        });
        await page.addScriptTag({path: path.join(__dirname, '../firefox-extension/level_meter.js')});
        await page.evaluate(() => {
            document.querySelector('#start').addEventListener('click', async () => {
                // A short synthetic sine wave exercises ordinary file-backed media,
                // rather than a MediaStream-backed element. CI routes it to a null sink.
                const rate = 48000, count = rate;
                const bytes = new ArrayBuffer(44 + count * 2);
                const view = new DataView(bytes);
                const str = (offset, text) => [...text].forEach((ch, i) => view.setUint8(offset + i, ch.charCodeAt(0)));
                str(0, 'RIFF'); view.setUint32(4, 36 + count * 2, true);
                str(8, 'WAVE'); str(12, 'fmt '); view.setUint32(16, 16, true);
                view.setUint16(20, 1, true); view.setUint16(22, 1, true);
                view.setUint32(24, rate, true); view.setUint32(28, rate * 2, true);
                view.setUint16(32, 2, true); view.setUint16(34, 16, true);
                str(36, 'data'); view.setUint32(40, count * 2, true);
                for (let i = 0; i < count; i++)
                    view.setInt16(44 + i * 2, Math.round(16000 * Math.sin(2 * Math.PI * 440 * i / rate)), true);
                const audio = document.querySelector('#test-audio');
                audio.loop = true;
                audio.src = URL.createObjectURL(new Blob([bytes], {type: 'audio/wav'}));
                await audio.play();
                document.body.dataset.ready = 'yes';
                // Attach from a user gesture where the browser requires one.
                soundCloudLevelMeter.read();
            });
        });
        await page.click('#start');
        await page.waitForFunction(() => document.body.dataset.ready === 'yes', null, {timeout: 10000});
        // Autoplay restrictions may require a gesture after the meter exists.
        await page.click('#interact');
        let available;
        try {
            available = await page.waitForFunction(() => {
                const levels = soundCloudLevelMeter.read();
                return levels && levels.length === 12 && levels.some(value => value > 0);
            }, null, {timeout: 15000});
        } catch (error) {
            console.error('Media diagnostics:', await page.evaluate(() => {
                const audio = document.querySelector('#test-audio');
                let captureTracks = [];
                try { captureTracks = audio.mozCaptureStream().getAudioTracks().map(t => ({state: t.readyState, muted: t.muted, enabled: t.enabled})); } catch (_) {}
                return {contexts: window.fixtureContexts.map(c => c.state), captureTracks, paused: audio.paused, muted: audio.muted, currentTime: audio.currentTime,
                    readyState: audio.readyState, captureStream: typeof audio.captureStream,
                    mozCaptureStream: typeof audio.mozCaptureStream, levels: soundCloudLevelMeter.read()};
            }));
            throw error;
        }
        assert.ok(available);
        await page.evaluate(() => soundCloudLevelMeter.stop());
        console.log('Firefox produced nonzero aggregate levels through the CI-only null sink.');
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
