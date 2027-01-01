const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const code = fs.readFileSync(require('node:path').join(__dirname, 'detached_media_probe.js'), 'utf8');
test('probe detects detached playing media without changing play result', () => {
  const expected = Promise.resolve();
  class Media { play() { return expected; } }
  const sandbox = {HTMLMediaElement: Media, window: {}, WeakRef, Reflect};
  vm.runInNewContext(code, sandbox);
  const media = new Media();
  media.paused = false; media.ended = false;
  assert.equal(media.play(), expected);
  assert.equal(sandbox.window.__soundCloudExperimentalMedia(), media);
  media.paused = true;
  assert.equal(sandbox.window.__soundCloudExperimentalMedia(), null);
});