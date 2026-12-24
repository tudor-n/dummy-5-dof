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
- **Picks that come through Appy skip "say yes"**, in banter and in focus: Tudor doesn't want to have to
  say it, so "Dummy, pick up the pen" heard by Appy's mic starts the pick at once. Only DUMMY's own ear
  follows **Confirm picks** (Voice > Settings), so that counts when Appy's mic array isn't working.
- **Stop always works:** from Appy, from DUMMY's own ear, or from the page.
- **Only from this computer.** `/appy/*` answers only 127.0.0.1 and ::1.

## Endpoints

| | |
|---|---|
| `GET /appy/state` | `{live, awake, limp, arm: sim/up/lost, page_open, busy, follow, moving, held, voice_mode, appy_mode, seq, boot, uptime_s, arm_link, arm_up_s, life_mode, pose, own_move, life_chatty, talk_intents, debug}`. `busy` and `moving` are about what he was told (a pick, a gesture, a relax, a step); his own moves (life) are neither, since anything Appy asks cuts them short at once. `own_move`: one of them is running. `life_mode`: `off`, `dozing` or `awake`. `pose`: `rest` (down on the desk, engaged; `awake` is still true there), `perch`, `limp`, `other` or `unknown`. `life_chatty`: the chatty test mode is on (the Personality page's Chatty test switch): his own moves come every 20 to 40 s; nothing else changes, every safety check is the same. Read only: Appy can follow it, not set it. `talk_intents`: the `/appy/say` intents he treats as talk, never as orders (`["appy_tease", "appy_praise", "appy_about"]`, from `server.APPY_TALK_INTENTS`), so Appy needn't keep its own copy. `uptime_s`: whole seconds this server.py process has been running (monotonic, so a clock change doesn't move it; `boot` is the process's id, this its age). `arm_link`: how the arm is linked right now: `usb` (a serial device: the ESP32's cable), `wifi` (a `socket://` link, `--wifi`), `sim` (`--sim`, no arm), or `null` while the link is lost (`arm: lost`). `arm_up_s`: whole seconds since that link last came up (at start or on a reconnect); `null` when it is lost or `sim`. Read only, like the rest: for the Lab Hub's DUMMY card. `follow_up`: always true: this DUMMY knows `follow_up` in `/appy/say` (one that doesn't would take the line as an order, so don't send it there). `debug`: the Personality page's debug **No limits** is on: no 30 s hush after the controls, no 60 s gaps between his answers to Appy, idle moves every 5 to 10 s, no quiet hours (every other gate holds). Page only (no `/appy` route sets it) and off again at every restart. |
| `POST /appy/say {text, need_wake, intent, follow_up?, reply_to?}` | A phrase, as Tudor would say it ("pick up the pliers", "up 3 cm", "wave"). The reply is immediate: `{id, kind, cmd, ok, result, pending}`. A command that takes a while (`pending`: a pick, a gesture, even a step until the arm has got there) reports later with a `done` event. `need_wake`: Appy's mic heard it in focus mode, so it counts only if it names DUMMY. Just his name gets a nod, and his name with a short phrase he doesn't know (at most 4 words) a puzzled head tilt, as from his own ear; `ok` says whether he moved, and there is no `done`. `follow_up`: said without his name soon after a line to him. Only what his own no-name window takes counts (steps, again ("a bit more" too), undo, slower, faster, stop), and, a stop apart, only within 15 s of his last step or "again" (`server.AGAIN_S`; "undo" also of "point down" and "straighten"): "Right." after a wave is talk, not a move. Anything else, a phrase he doesn't know included, is `ok: false` and he does nothing at all. "Again" repeats only a step from within those 15 s, with his name too. A line with `need_wake` or `follow_up` that his own ear also heard is done once. `intent` (default `tudor_asked`) goes to `voice_act` in `ev["intent"]` for DUMMY's personality. `appy_tease` and `appy_praise` are Appy's words, never orders: a command in them isn't acted on (a stop apart). `appy_own` acts only on a gesture (the spoken reactions: wave, bow, dance, ...), never a pick, a carry or a move. An empty or null `intent` is `tudor_asked`, as none; one that isn't a string, or text or an intent that isn't valid Unicode (a lone surrogate), is a 400 and nothing starts. `reply_to`: for `appy_tease`, `appy_praise` and `appy_about` only, the `seq` of DUMMY's `report` this line answers (a rally, below); anything but an int is ignored, as is a stale one. |
| `POST /appy/wake` | Live on (or Wake all if it already was), his perch (Calibrate > Set perch here; the start pose if none is saved), then the wake-up stretch. Refused if no page is open, the arm isn't connected (`arm: lost`; the page's Live stays off then too, and `awake` is false), a pick is running, he is holding something, or, with Live on, the arm is where a person put it. The link going part way fails it: "the arm link was lost while waking up". |
| `POST /appy/sleep` | Park on the desk, then go limp (the spoken relax). Already down on the rest pose (Dozing), he goes limp where he is. The `done` event is ok only if DUMMY ended limp. |
| `POST /appy/stop` | STOP. |
| `POST /appy/presence {place, first_today, away_s, t}` | Where Tudor is, from Appy's cameras, in Appy's place names: `desk`, `workbench`, `doorway`, `corner`, `out`, `unknown` (any other place: 400). Sent on every change, every arrival (with `first_today` and `away_s`; otherwise false/null), and every 60 s; older than 120 s means unknown. An `away_s` or `t` that isn't a finite number (a string, NaN, inf, an integer too big for a float) counts as null (`t`: now). Stored (`APPY.presence()`) and handed to `server.APPY_ON_PRESENCE` (DUMMY's personality) if set. |
| `POST /appy/talking {on}` | Appy started (or stopped) talking. Until 3 s after it stops, DUMMY's own ear ignores what it hears (it's Appy's voice, "Dummy, put it down" in a reply), apart from a stop. A "talking" never ended stops counting after 60 s. |
| `GET /appy/events?since=N&mode=banter\|focus&wait=S&ear=1` | A long poll (at most 5 s): `{seq, boot, events}`. `boot` is a random id of this DUMMY process: when it changes, DUMMY restarted and `seq` started over, so read again from 0 (a restart that has already caught up to `since` shows in no other way). Each poll also tells DUMMY that Appy is there, which mode it is in, and with `ear=1` that Appy's own mic array is working (below); a poll without it says it isn't. |

A reaction asked for while he is down at rest (or low over it, where a STOP left him getting up)
gets him up first: its `done` comes when the reaction has finished, and says how it ended ("got
up and waved", or not ok with why).

A job that a STOP or Live going off cut short is reported `ok: false` ("stopped before it finished",
"Live went off before it finished"), even a step that "settled" where it stood. In dry run (voice
settings) `/appy/say` answers `ok: false`: nothing was done.

Events: `done {id, cmd, ok, result, held}`, `live {on, why?}`, `arm {link}`, `heard {text, heard_id, source}`,
`stopped {by, ago}`, and `report`.

`stopped {by, ago}`: a STOP. `by`: `dummy` (his own ear heard it), `page` (the STOP button or Esc) or `appy` (its own
`/appy/stop`, without `ago`). `ago`: seconds since Tudor began saying it, 0 for the page. Appy may not have heard it, so
what Tudor asked before it and Appy hasn't sent yet should be dropped.

`arm {link}`: the arm's link changed: lost (`link: null`), back (`usb` or `wifi`), or between them; `link` is the
new `arm_link` of `/appy/state`, so read the state again for `arm` and `arm_up_s`. It comes whether or not Live was
on (a lost link with Live on sends the `live` off event with `why: "link_lost"` as well). The control loop looks
once a tick (50 Hz): a link lost and back within one tick sends nothing, and the first look after a start says
nothing either (`boot` says the process is new). One server.py talks to the arm one way (`--port` or `--wifi`),
so `usb` <-> `wifi` happens only across a restart in practice.

`live {on: false, why: "link_lost"}`: the arm's link was lost (WiFi or the cable) and took Live down with it. The
server reconnects by itself but never turns Live back on, so Appy may tell Tudor. Every other off (the page's
LIVE switch, STOP, going to sleep) has no `why`. Read it as "absent unless link_lost": more values may come.

Report:

`report {did, why, at, mood, ok, interrupted, refused?}` is what DUMMY did at Appy: his answer to a tease, praise
or mention (`appy_tease`, `appy_praise`, `appy_about`), and an `appy_own` order answered with attitude (a tilt
first, a shake after, or a refusal). A plain `appy_own` order (Appy's focus, quiet hours, inside the 60 s brake below grudge 0.6)
has only its `done`; his own idle moves and his reactions to where Tudor is send no report. Each answer sends
exactly one report however it ends, even one stopped before it began. `did`: what he did,
past tense ("turned his back on you", "mocked you"); `why`: what set it off ("you teased him"); `at`: always
`"appy"` (the spot he faced); `mood`: his mood in brief (score, energy, grudge); `ok`; `interrupted`; and
`refused: true` when he refused an order and played that out.
Answers to Appy's talk (`appy_tease`, `appy_praise`, `appy_about`) also carry `round` and `ended`: a **rally**.
Round 1 answers a fresh line, which waits out the 60 s gap. When Appy answers that report with `reply_to: <its seq>`
within 45 s, and it hasn't `ended`, his answer is round 2, with no gap (every other gate holds), and so on. Each
round he goes on with a falling chance (more with a grudge, in a tease fight), else he ends it with a closing
gesture ("had enough and turned his back on you") and `ended: true`; by round 6 at the latest. A move cut short
ends it too. A reply to an ended report, an old one or none is a fresh line. His answers vary and never repeat
back to back. Only these reports carry `round`: rally only on those. Appy decides how often it answers (its
chatty level); DUMMY just plays along.
A move cut short (STOP, Live off, life off) reads "<did>, but was stopped partway" with `ok: false` and
`interrupted: true`. A refused `appy_own` job's `done` event is `ok: false` with "refused: <did>", and its report
also says it (`refused: true`), so Appy needn't parse words.

### Intents and DUMMY's personality

`POST /appy/say` `intent`: `tudor_asked` (default; Tudor's request relayed, always done plainly, however he
feels), `appy_own` (Appy's own idea: a gesture only), `appy_tease` and `appy_praise` (Appy's words about him, never
orders), `appy_about` (plain talk about him: a head tilt at Appy, with its own 60 s gap that never blocks a
comeback). **Any other intent is talk**, never an order. The mood hears teases and praise; he answers with attitude
by his grudge (see docs/ARCHITECTURE.md > Life), but at most once per 60 s (the bicker brake), never in quiet
hours, Appy's focus or with life off: then an `appy_own` order plays plainly. One exception: at grudge 0.6 or more
he refuses an `appy_own` order even inside the brake, since it usually comes right after a dig and his comeback.

Every move Appy causes (an `appy_own` answer, plain or with attitude; a tease, praise or about reaction) goes
through the same gates as his own moves, none of which uses the camera: it never starts in the 30 s hush after
the controls, and turning life off stops it. With life off, Appy's `appy_own` gesture orders are refused, and so they are while his life has crashed ("life
crashed"). They are refused too with follow on ("follow is on": Tudor drives him by hand), while he holds
something ("holding something": a dance or a mock would open the gripper on it), while a pick waits for Tudor's
yes ("waiting for yes": the question stays open), when a person has put him somewhere off the perch ("he's been
put somewhere by hand": that pose stays set), and down at rest after Tudor told him to rest ("resting: you told
him to rest": Tudor's rest wins until Tudor next talks to him, touches the controls or changes the mode). The same
holds for the tease, praise and about reactions: the mood hears Appy, he doesn't move. An `appy_own` order is attention for his mood, never Tudor's praise, hello or thanks. Tudor's
relayed requests are unchanged. In dry run Appy's
words still change his mood, but nothing moves and Appy gets `ok: false`; where Tudor is moves nothing either (no
place reactions). "Good boy" heard by both ears (DUMMY's own, passed to Appy in banter, and Appy's relay of it,
which may come up to 30 s later after a model turn, or first) feeds his mood once and moves him once; said twice,
it counts twice.

**The matching Appy-side change** is draft PR #76: Appy sends every dig and every bit of praise (`appy_tease`,
`appy_praise`) and `appy_about` for plain talk about him, including the "he" lines on Tudor's turns about Dummy.

## DUMMY's own ear while Appy is there

Appy counts as there for 8 s after its last poll was answered. A poll waits up to 5 s for its answer, so
when Appy hangs it can be 13 s before DUMMY's ear is his own again.

- **Banter** (Appy routes everything): what the ear hears goes to Appy as a `heard` event, and DUMMY
  doesn't act on it. The exception is "stop", which acts here at once.
- **Focus** (each answers to his own name): DUMMY acts on what names him, as always, and passes the
  rest to Appy.
- **Appy's mic array works** (`ear=1` in its poll), in either mode: Appy hears the room and sends DUMMY
  what is his, so his own ear acts only on a stop, with or without his name (Appy's mic may have missed
  it), also while Appy talks. Everything else it hears is left alone: no move, no
  beep, no `heard` event, nothing for his mood; the Heard list shows it as "left to Appy's ear". Push to
  talk and calibration on his page work as without it.
- **Appy gone:** everything acts as it always has.

Both mics can hear one "Dummy, up". The same command from the other ear within 3 s is dropped, so
the arm moves once (`appy_link.Link.duplicate`). The two may write
one line differently ("Dummy, open" / "Dummy"), so his bare name or a phrase he doesn't know gets no
reaction within 3 s of anything the other ear made him do. A reaction never holds back a command.

## Files

`appy_link.py` keeps the bookkeeping: whether Appy is there, the event feed, jobs and their
outcomes, the dedupe, and the ear's decision. It is pure and tested offline. The `/appy` handlers
are at the end of `server.py`. Tests: `python test_appy_link.py`.
