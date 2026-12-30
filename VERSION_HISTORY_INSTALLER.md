# Installer release preparation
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
