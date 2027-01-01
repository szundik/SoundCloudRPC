/* Browser integration check with a silent, synthetic diagnostic signal. */
const assert = require('node:assert/strict');
const path = require('node:path');
const {firefox} = require('playwright');

(async () => {
    const browser = await firefox.launch({headless: true});
    try {
        const page = await browser.newPage();
        await page.setContent('<button id="start">Start</button><audio id="test-audio" muted></audio>');
        await page.addScriptTag({path: path.join(__dirname, '../firefox-extension/level_meter.js')});
        await page.evaluate(() => {
            document.querySelector('#start').addEventListener('click', async () => {
                const context = new AudioContext();
                const oscillator = context.createOscillator();
                const destination = context.createMediaStreamDestination();
                oscillator.frequency.value = 440;
                oscillator.connect(destination);
                oscillator.start();
                const audio = document.querySelector('#test-audio');
                audio.srcObject = destination.stream;
                await audio.play();
                document.body.dataset.ready = 'yes';
                // Attach from a user gesture where the browser requires one.
                soundCloudLevelMeter.read();
            });
        });
        await page.click('#start');
        await page.waitForFunction(() => document.body.dataset.ready === 'yes', null, {timeout: 10000});
        const available = await page.waitForFunction(() => {
            const levels = soundCloudLevelMeter.read();
            return levels && levels.length === 12 && levels.some(value => value > 0);
        }, null, {timeout: 15000});
        assert.ok(available);
        await page.evaluate(() => soundCloudLevelMeter.stop());
        console.log('Firefox produced nonzero aggregate levels from a muted test element.');
    } finally {
        await browser.close();
    }
})().catch(error => { console.error(error); process.exitCode = 1; });
