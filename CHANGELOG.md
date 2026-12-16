# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project follows [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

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

[Unreleased]: https://github.com/modafocabr/anchorscreen/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/modafocabr/anchorscreen/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/modafocabr/anchorscreen/releases/tag/v0.1.0
