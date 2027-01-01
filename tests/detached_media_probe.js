/* Experimental detached media detection; no SoundCloud installation uses this file. */
(() => {
    const original = HTMLMediaElement.prototype.play;
    let last = null;
    HTMLMediaElement.prototype.play = function (...args) {
        last = typeof WeakRef === 'function' ? new WeakRef(this) : {deref: () => this};
        return Reflect.apply(original, this, args);
    };
    window.__soundCloudExperimentalMedia = () => {
        const media = last && last.deref();
        return media && !media.paused && !media.ended ? media : null;
    };
})();