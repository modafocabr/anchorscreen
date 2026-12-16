# anchorscreen: an anchor alarm screen for Signal K

*[Versão em português](README.pt-BR.md)*

> **Work in progress.** Nothing to install yet. This repository is being set up; the first usable
> version will be listed in the [changelog](CHANGELOG.md).

An anchor watch for a Raspberry Pi running **Signal K / OpenPlotter**: a page to drop the anchor,
set the swing radius and watch the boat's track, plus an **audible alarm played by the Pi itself**
through a small powered speaker, so it works with no internet and no phone.

Built aboard S/V *Sailing Utopia* (Skysail 39). Sister project of
**[windscreen](https://github.com/modafocabr/windscreen)**, the wind display. The two are
independent: each one installs and runs on its own. When both are installed on the same Pi they
share the small DSI screen (planned, see below).

## Planned

- **The watch itself is done by [signalk-anchoralarm-plugin](https://github.com/sbender9/signalk-anchoralarm-plugin)**
  (Scott Bender). anchorscreen does not recompute it: it reads the plugin's `navigation.anchor.*`
  values and the `notifications.navigation.anchor` notification, and sends commands through the
  plugin's REST API (drop, set radius, raise). See the plugin's
  [`src/index.ts`](https://github.com/sbender9/signalk-anchoralarm-plugin/blob/master/src/index.ts).
- **Sound on board**: loops while the anchor notification is in an alarm state and its `method`
  contains `"sound"`; stops when it goes back to `normal` or is silenced.
- **Map with no internet**: anchor, swing radius, boat position and track drawn locally, no map
  tiles needed.
- **Kiosk on the DSI screen**, same approach as windscreen. Shared with windscreen when both are
  active: wind on the left half, anchor on the right; an alarm brings the anchor screen to full
  screen.
- Python standard library only and a single HTML page, like windscreen. pt-BR interface.

## License

[MIT](LICENSE)
