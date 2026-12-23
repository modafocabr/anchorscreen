# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.6.0] - 2026-12-23

### Fixed
- False fault alarm after a boot with the anchor down: Signal K takes about 45 s to answer after the Pi boots
  (OpenPlotter v4), and "no Signal K" / "no GPS" rang about 40 s after power-on. Until the first Signal K connection
  they now wait until the system has been up for `AS_BOOT_GRACE_S` (90 s, from `/proc/uptime`), and the GPS and
  plugin deadlines count from that first connection. A restart of the service later (update, crash loop) gets no
  grace. After the first connection nothing changes: losing Signal K with the anchor down still alarms in 30 s.
- "Sound ok" now means the audio device really works: a silent self-test at start-up (0.2 s of silence through
  `aplay` on `AS_AUDIO_DEVICE`) catches a busy or missing device and shows "Sem som no Pi". While sound has an
  error the self-test runs again every minute, so a short-lived "device busy" doesn't stay on screen. The
  self-test never clears a permanent error (no player, alarm sounds that could not be written), an `aplay` that
  hangs is killed after 3 s without holding the sound thread, and an alarm that starts during the self-test
  stops it at once. `/api/state` has `sound.verified`.

### Changed
- Lighter on the Pi (OpenPlotter v4 / Bookworm):
  - the map no longer rebuilds the whole SVG on every state: scale rings, radii, track and anchor are redrawn
    only when they change; each update just moves the boat, the line to the anchor and the end of the track. Theme
    colours are read once per theme. Same picture as before.
  - `xrandr --current` (reads the layout X already has instead of probing every output: ~60 ms instead of ~140 ms
    on a Pi 4), and the TV hotplug check only calls it when a video connector changes in `/sys/class/drm` (or every
    30 s as a fallback), instead of every 3 s.
  - Chromium kiosk: `--disable-component-update` and `--disable-background-networking` (no background traffic on a
    boat that is often offline or on 4G); removed the obsolete `--disable-infobars` and `--disable-translate`
    (translation stays off with `--disable-features=Translate,TranslateUI`).

## [0.5.2] - 2026-12-18

### Security
- `install.sh` makes `anchorscreen.env` readable only by its user (it may hold `AS_SK_TOKEN`).
- README: the Signal K token file is created with `umask 077`, so it is never readable by others, not even for a
  moment before `chmod 600`.

### Fixed
- README (own domain guide): adding the sites to an existing Caddyfile instead of replacing it; windscreen 1.3.0+
  needs its domain in `WS_ALLOWED_HOSTS` (the guide said it had no checks); how to allow only the Pi and Tailscale,
  since Caddy and the app ports also answer on the boat network.
- `install.sh` / `uninstall.sh` warn when the old backlight script could not be stopped (started by another user),
  instead of saying it was restarted.

## [0.5.1] - 2026-12-18

### Fixed
- README (own domain guide): `caddy validate` now loads `/etc/caddy/.env` first; run by hand it failed with
  `API token '' appears invalid` because only the systemd service reads that file.

## [0.5.0] - 2026-12-18

### Added
- Works behind a reverse proxy on the Pi (for example Caddy serving your own domain with HTTPS): the client
  address comes from `X-Forwarded-For`, trusted only on loopback connections and only its last entry, so
  `AS_ALLOWED_NETS` still applies; a request with a proxy header is never treated as the kiosk (`/kiosk`,
  `POST /api/where`, the open pages cap).
- README: "Your own domain with HTTPS" (Cloudflare DNS, DNS-01, Pi-hole v6 web port, Caddy).

## [0.4.0] - 2026-12-18

### Added
- Minimum DSI brightness while the wind or anchor screen is open: `install.sh` adds a line to windscreen's
  `screen-idle.sh` so the backlight is at least `AS_SCREEN_MIN_PCT` (25 %) while `/dev/shm/wind_active` or
  `/dev/shm/anchor_screen` exists. At night the sun-based brightness went down to 8 %, hard to read at anchor.
  Without those screens nothing changes. Running `install.sh` again updates the value; the uninstaller removes it.

## [0.3.1] - 2026-12-18

### Fixed
- `install.sh` didn't copy the new frame page `static/kiosk.html`, so setting the anchor opened a white screen with
  "kiosk.html nao encontrado" on the DSI. It now copies every page in `static/`.

## [0.3.0] - 2026-12-17

### Added
- Half/half DSI screen: with the anchor down and the instruments on, wind (windscreen's compact page, needs
  windscreen 1.2.0) and anchor side by side. An alarm takes the full screen until it clears or is silenced.
  It is a single full-screen window (`/kiosk` frame page), so switching layouts doesn't close or reopen anything.
- Compact anchor layout for half of the DSI (map, status, distance and the buttons).
- `AS_WIND_URL`, `AS_SPLIT_SIDE`, and `/dev/shm/anchor_screen` (`AS_FLAG_SCREEN`), kept only while anchorscreen's
  window is on the DSI: windscreen 1.2 leaves the DSI to it only then (not with `AS_KIOSK=0` or no Chromium).

### Changed
- Shared flags are renewed every 10 s; a flag older than 60 s is ignored (also if the clock jumped back).
- The page can be framed by its own origin (the frame page); still not by other sites.
- Client disconnects no longer print tracebacks to the journal.

### Removed
- Reopening the window to cover windscreen's during alarms, and the optional `xdotool` raise (no longer needed).

### Fixed
- Requirements: the Signal K user needs **Admin** permission (Read/Write is refused on the plugin's routes).
- Requirements: where to set the GPS antenna distance from the bow, and that the plugin applies it on drop only
  with a true heading in Signal K.

## [0.2.0] - 2026-12-16

### Added
- Kiosk on the DSI screen: while the anchor is down the page opens full screen on the DSI (Chromium, monitor found
  with `xrandr --listmonitors`) and the screen stays on all night. While windscreen's screen is open
  (`/dev/shm/wind_active`) the DSI is left to it, except on alarms, when anchorscreen comes to the front until the
  alarm clears or is silenced.
- The window is reopened on the DSI after a TV hotplug (layout change, or the page reporting it is elsewhere).
- During an alarm, if windscreen opens or reopens its window, anchorscreen reopens its own after it (and raises it
  with `xdotool`, if installed). An alarm that clears by itself keeps the window `AS_ALARM_HOLD_S` longer.
- DSI backlight turned on on alarms (`AS_BACKLIGHT`).
- `install.sh` / `uninstall.sh`: systemd service, checks for Chromium, xset, xrandr, aplay, the audio group, a busy
  port and Wayland, and the `screen-idle.sh` line that keeps the screen on while anchored.

## [0.1.0] - 2026-12-16

First working version, tested against the simulator (not yet on the boat).

### Added
- `anchorscreen.py`: follows signalk-anchoralarm-plugin over the Signal K WebSocket and sends its commands
  (drop, radius, rode, raise) through the plugin's REST API.
- Audible alarm on the Pi with `aplay`: siren (outside the radius), double beep (warning radius) and a falling
  tone (fault), generated as WAV files at start-up. Sound test button.
- Silence until the alarm clears, re-armed when the alarm gets worse or the boat moves
  `AS_SILENCE_REARM_M` further away.
- Own watchdogs while anchored: Signal K unreachable or refusing the token, GPS without position, plugin missing
  or silent (then the radius is checked locally). Grace periods count from the last good data.
- Workaround for plugin 2.0.1 never clearing "No position received": ignored while positions arrive.
- Own radius check, independent of the plugin's notification: over the radius for `AS_OUT_CONFIRM_S` with the
  plugin quiet rings anyway (covers a GPS loss while dragging, when the plugin stays on "No position received").
- A silenced fault rings again after `AS_SILENCE_FAULT_S` (15 min).
- Anchor, radius and track remembered across restarts; only an explicit raise stops the watch.
- Single-page UI in Portuguese: offline SVG map with radius, warning radius and 24 h track, status, distance bar,
  bearing, rode and position age, radius stepper, confirmation to raise, red night mode by sun elevation, layouts
  for the 800x480 DSI, half DSI, TV and phones.
- Phone alarm: the SOM button makes a phone or tablet play the alarm and vibrate while the page is open.
- Security for a login-less page: client network allowlist, Host allowlist, custom header and Origin check on
  commands, no framing, CSP, socket timeouts and connection caps.
- Flag files `/dev/shm/anchor_active` and `/dev/shm/anchor_alarm` for the shared screen.
- Signal K and plugin simulator (`tools/sim_signalk.py`) and unit tests.
- Repository skeleton: English and Portuguese READMEs, MIT license, changelog and pull request template.

[Unreleased]: https://github.com/modafocabr/anchorscreen/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/modafocabr/anchorscreen/compare/v0.5.2...v0.6.0
[0.5.2]: https://github.com/modafocabr/anchorscreen/compare/v0.5.1...v0.5.2
[0.5.1]: https://github.com/modafocabr/anchorscreen/compare/v0.5.0...v0.5.1
[0.5.0]: https://github.com/modafocabr/anchorscreen/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/modafocabr/anchorscreen/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/modafocabr/anchorscreen/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/modafocabr/anchorscreen/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/modafocabr/anchorscreen/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/modafocabr/anchorscreen/releases/tag/v0.1.0
