# Installer release preparation

## Artwork colour preference
- Add a setting for choosing between artwork-derived colours and a consistent default palette.

## Artwork resource limits
- Limit cover download size and decoded image dimensions, while trying smaller variants when an image is too large.

## Lyrics cache recovery
- Ignore malformed cache entries and expire broken timestamps without discarding usable lyrics.

## Notification preference
- Add a setting to turn track notifications on or off; changes apply without restarting the bridge.

## Notification artwork
- Briefly wait for a new track's cover in the background and skip a delayed notification if playback has moved to another track.

## Cover cache isolation
- Keep separate artwork files per image URL so later tracks cannot replace the cover used by an earlier notification or cache entry.

## Windows shortcut icon refresh
- Point Lyrics shortcuts explicitly at the embedded icon so Windows can resolve it reliably.

## Windows large window icon
- Supply multiple icon sizes and set both Windows window icons on the Tk taskbar wrapper.

## Windows taskbar identity
- Give the Lyrics process and shortcuts a matching Windows taskbar identity so the shell can associate its own icon with the window.

## Windows update wizard and stable-release checks
- The installer detects an existing installation and offers an update while keeping user settings.
- The Windows Lyrics app checks official stable releases at startup and can download and verify an update after confirmation.

## Windows executable icon
- Embed the SoundCloud RPC icon in both Windows executables and the installer, replacing the default PyInstaller icon.

## Tray menu refresh
- Refresh cached tray menus when song availability changes, so Lyrics can be opened after playback starts.

## Linux application icon
- Install a transparent desktop icon and use it for notifications when no cover is available.

- Bundled the Mozilla-signed Firefox extension 1.0.5 for self-distribution.
- Added installer guidance for installing the XPI in Firefox.
- Includes Windows certificate trust fix from the previous release preparation.

- Enforce Unix line endings for shell scripts in Git checkouts.


## Linux launcher fix
- Start the background bridge and Lyrics together from the application menu; log launch errors under the user's state directory.
- Detect a missing signed Firefox extension before installation.

## Linux notification and tray update
- Identify Linux desktop notifications as SoundCloud RPC.
- Refine the tray image and document Firefox DRM prompts.

## Linux updater and extension download
- Back up existing installations before updating, refresh the application launcher, and keep user data.
- Download and verify the signed extension, using the verified bundled copy if offline.
- Show a waiting window before playback and avoid starting a second bridge when port 8765 is already in use.

## Fullscreen and Linux setup work in progress
- Align the fullscreen SoundCloud mark using the rendered wordmark bounds.
- Add an optional decorative fullscreen waveform animation that stops when paused or animations are disabled; this is not yet audio-reactive.
- Add a graphical Linux installer frontend that delegates to the existing backup-aware installer.

## Audio-reactive fullscreen prototype
- Add an optional local-only 12-band browser meter, with a decorative fallback when capture is blocked or silent. The 1.0.7 extension requires signing before distribution; no raw audio is sent or saved.
- Add independent fullscreen motion and always-on-top switches, a scrollable settings panel, and bounded bridge validation.
- Add a Firefox integration test using a synthetic diagnostic tone and an isolated virtual audio sink, plus graphical installer and animation tests.
- Pin the Firefox integration runner to a supported Ubuntu image.

- Resume suspended audio contexts after user interaction; use the decorative fallback when Firefox exposes no measurable signal, including the muted test element.
- Let users launch the Linux application directly from the installer after a successful install.
- Offer to launch both the Windows bridge and Lyrics after interactive setup.
- Detect unrelated services on port 8765 and show a useful Linux launch error instead of silently treating them as the bridge.
- Stop stale fullscreen motion and show a waiting state if player data becomes unavailable; resume when data returns.
- Verify a real graphical Linux installation and subsequent update in an isolated CI directory.
- Check that the packaged Linux desktop entry opens the graphical installer under a virtual display.
- Test the installed Linux application-menu entry with both Lyrics and the local bridge in a private virtual display.

## Signed Firefox 1.0.7
- Bundle the Mozilla-approved 1.0.7 add-on with the local level meter and verify its SHA-256 on Linux downloads.

## Firefox audio diagnostics (1.0.8 preparation)
- Add bounded, local-only meter status so unavailable player audio can be diagnosed without recording sound.
- Keep SoundCloud, local bridge and website-content permissions required.

## Signed Firefox 1.0.8 diagnostics
- Bundle the Mozilla-signed diagnostic add-on and verify the download and source contents.

## Experimental Firefox 1.0.9
- Test detecting off-document audio elements in the page world; show only bounded aggregate levels locally. Pending Mozilla signing and live verification.

- Mozilla signed 1.0.9; the experimental bundle is verified against source and awaits live testing.

## Tray exit
- Add a Quit command that requests graceful bridge shutdown and clears Discord presence.

## Protected media limitation
- Firefox reports that the active player uses EME-protected media, which cannot be captured for the audio meter. The existing decorative waveform remains the fallback.

## Fullscreen motion and logo
- Update timeline colors and labels in place instead of recreating waveform bars, increase animation frame rate, and align the SoundCloud mark with the heading.

## Settings recovery
- Recover safely from malformed or incorrectly typed settings and replace saved settings atomically, retaining the previous file if a write fails.

## Installer consistency
- Package and verify the Mozilla-signed Firefox 1.0.9 extension and its matching source files in both platform installers.
- Document the protected-media visualization fallback and self-distributed extension update behavior.

- Exercise the fullscreen canvas in a real hidden Tk window to verify logo alignment and stable waveform items during progress updates.

## Optional persistent tray
- Add a setting to keep the tray icon and Quit action available during pauses or while waiting for media; changes take effect without restarting the bridge.
- Make settings switches reachable with Tab and operable with Space or Enter.
- Initialize the startup switch from the actual bridge shortcut and reject a missing Windows APPDATA directory instead of targeting a relative path.
- Align Windows installer shortcut names with the app and recognize the earlier spaced name when checking or changing startup.
- Test both Windows startup shortcuts and their targets during an isolated silent installer run.

## Bridge startup and shutdown
- Reserve the local bridge port before starting the background worker and use exclusive binding on Windows.
- Exit a duplicate bridge without disturbing the existing instance; report conflicts with unrelated programs.
- Shut down and close the local server when the bridge exits.

## Artwork retrieval
- Share a time budget across cover-size attempts so a slow or unavailable image host does not delay later tracks for multiple full timeouts.
