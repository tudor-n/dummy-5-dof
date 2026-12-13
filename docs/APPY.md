# DUMMY and Appy

Appy is the voice assistant on the desk (repo `appy`). It can wake DUMMY, pass on what Tudor asks,
and put him to bed. This page is DUMMY's side of that link. Appy's side and the reasons behind it
are in Appy's `docs/superpowers/specs/2026-12-12-robots-design.md`.

## The rules

- **Appy is a voice, not a page.** It talks plain HTTP to `/appy/*` and never opens `/ws` or `/poll`,
  so it never counts as an open page. DUMMY still moves only while a real page, with its STOP
  button, is open: the desktop app, or the tablet.
- **Live is the gate.** While Live is off, Appy gets answers to questions and its stop goes
  through, and everything else is refused (`refused: Live is off`). If Tudor switches Live off by
  hand, Appy is locked out until Live is on again. The only Appy call that switches Live on is
  `/appy/wake`.
- **What Appy asks goes through the same voice layer** as DUMMY's own ear: the matcher,
  `voice_act` and all its checks (the held object, pose health, joint limits, the table).
- **Picks Appy asks for skip "say yes".** Tudor asking Appy was the confirmation.
- **Stop always works:** from Appy, from DUMMY's own ear, or from the page.
- **Only from this computer.** `/appy/*` answers only 127.0.0.1 and ::1.

## Endpoints

| | |
|---|---|
| `GET /appy/state` | `{live, awake, limp, arm: sim/up/lost, page_open, busy, follow, moving, held, voice_mode, appy_mode, seq, life_mode, pose, own_move, life_chatty}`. `busy` and `moving` are about what he was told (a pick, a gesture, a relax, a step); his own moves (life) are neither, since anything Appy asks cuts them short at once. `own_move`: one of them is running. `life_mode`: `off`, `dozing` or `awake`. `pose`: `rest` (down on the desk, engaged; `awake` is still true there), `perch`, `limp`, `other` or `unknown`. `life_chatty`: the chatty test mode is on (the Personality page's Chatty test switch): his own moves come every 20 to 40 s; nothing else changes, every safety check is the same. Read only: Appy can follow it, not set it. |
| `POST /appy/say {text, need_wake, intent}` | A phrase, as Tudor would say it ("pick up the pliers", "up 3 cm", "wave"). The reply is immediate: `{id, kind, cmd, ok, result, pending}`. A command that takes a while (`pending`: a pick, a gesture, even a step until the arm has got there) reports later with a `done` event. `need_wake`: Appy's mic heard it in focus mode, so it counts only if it names DUMMY. `intent` (default `tudor_asked`) goes to `voice_act` in `ev["intent"]` for DUMMY's personality. `appy_tease` and `appy_praise` are Appy's words, never orders: a command in them isn't acted on (a stop apart). `appy_own` acts only on a gesture (the spoken reactions: wave, bow, dance, ...), never a pick, a carry or a move. |
| `POST /appy/wake` | Live on (or Wake all if it already was), his perch (Calibrate > Set perch here; the start pose if none is saved), then the wake-up stretch. Refused if no page is open, the arm isn't connected (`arm: lost`; the page's Live stays off then too, and `awake` is false), a pick is running, he is holding something, a hand is in the camera's view (or was in the last 3 s), or, with Live on, the arm is where a person put it. The link going part way fails it: "the arm link was lost while waking up". |
| `POST /appy/sleep` | Park on the desk, then go limp (the spoken relax). Already down on the rest pose (Dozing), he goes limp where he is. The `done` event is ok only if DUMMY ended limp. |
| `POST /appy/stop` | STOP. |
| `POST /appy/presence {place, first_today, away_s, t}` | Where Tudor is, from Appy's cameras, in Appy's place names: `desk`, `workbench`, `doorway`, `corner`, `out`, `unknown` (any other place: 400). Sent on every change, every arrival (with `first_today` and `away_s`; otherwise false/null), and every 60 s; older than 120 s means unknown. Stored (`APPY.presence()`) and handed to `server.APPY_ON_PRESENCE` (DUMMY's personality) if set. |
| `POST /appy/talking {on}` | Appy started (or stopped) talking. Until 3 s after it stops, DUMMY's own ear ignores what it hears (it's Appy's voice, "Dummy, put it down" in a reply), apart from a stop. A "talking" never ended stops counting after 60 s. |
| `GET /appy/events?since=N&mode=banter\|focus&wait=S` | A long poll (at most 5 s): `{seq, events}`. Each poll also tells DUMMY that Appy is there, and which mode it is in. |

A reaction asked for while he is down at rest (or low over it, where a STOP left him getting up)
gets him up first: its `done` comes when the reaction has finished, and says how it ended ("got
up and waved", or not ok with why).

A job that a STOP or Live going off cut short is reported `ok: false` ("stopped before it finished",
"Live went off before it finished"), even a step that "settled" where it stood. In dry run (voice
settings) `/appy/say` answers `ok: false`: nothing was done.

Events: `done {id, cmd, ok, result, held}`, `live {on}`, `heard {text, heard_id, source}`, `stopped {by}`,
and `report` (DUMMY's personality, coming in `life.py`).

## DUMMY's own ear while Appy is there

Appy counts as there for 8 s after its last poll.

- **Banter** (Appy routes everything): what the ear hears goes to Appy as a `heard` event, and DUMMY
  doesn't act on it. The exception is "stop", which acts here at once.
- **Focus** (each answers to his own name): DUMMY acts on what names him, as always, and passes the
  rest to Appy.
- **Appy gone:** everything acts as it always has.

Both mics can hear one "Dummy, up". The same command from the other ear within 3 s is dropped, so
the arm moves once (`appy_link.Link.duplicate`).

## Files

`appy_link.py` keeps the bookkeeping: whether Appy is there, the event feed, jobs and their
outcomes, the dedupe, and the ear's decision. It is pure and tested offline. The `/appy` handlers
are at the end of `server.py`. Tests: `python test_appy_link.py`.
