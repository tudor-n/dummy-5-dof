# Changelog

DUMMY's version is `da` (dummy arm) and three numbers, `da1.2.3`:

- **1**: a different version of the same concept
- **2**: a large feature. Everything that belongs to it stays under its number
- **3**: patches and changes to what's already there

The number is in `VERSION`. The desktop app carries it without the letters, in
`desktop/src-tauri/` (`tauri.conf.json`, `Cargo.toml`, `Cargo.lock`).

Versions start at `da1.8.10`. The ones before it were worked out from the history afterwards.

## da1.8: a speaker on the arm (2026-12-17)

DUMMY's sounds play from his own speaker, and from the laptop's when he can't.

**da1.8.10** (2026-12-22) is this and the 10 pull requests after it:

- #50 an ESP32 that restarts under a live arm keeps holding it
- #49 an Appy page: his grudge, what he answered and why
- #48 his own moves never need the camera; the hand check is gone
- #51 the desktop window draws the UI sharp at any zoom
- #52 the Appy page says he mocked Appy, not "mocked you"
- #53 at a high grudge he refuses Appy's order even right after a comeback
- #54 detection with YOLOE, which finds what YOLO-World misses
- #56 `/appy/state` says how long he and the arm link have been up
- #55 he never takes the laptop's own webcam
- #57 the base turns smoothly

## Before that

| Version | Date | Large feature |
|---|---|---|
| da1.7 | 2026-12-13 | His own life (mood, idle moves, reactions) and the Appy link |
| da1.6 | 2026-12-01 | Control over WiFi |
| da1.5 | 2026-10-24 | Personality: nods, dances, gestures |
| da1.4 | 2026-10-24 | Voice commands |
| da1.3 | 2026-10-24 | The DUMMY desktop app |
| da1.2 | 2026-10-24 | Finger follow |
| da1.1 | 2026-10-09 | Computer vision: markers, calibration, picks with the camera |
| da1.0 | 2026-10-07 | First working prototype: IK, UI over the network, firmware |
