"""life.py - DUMMY's own life: a lasting mood (and, later, the things he does unprompted).

Pure, so it is tested offline: no server, no asyncio, and time only through the injected clock
(epoch seconds) and wall (a datetime). server.py owns everything that touches the arm.

The mood has four parts:
  score      -1..1, lifted by praise and thanks, dropped by scolding; halves every 8 hours
  energy     0..1, from the hour of the day (low in quiet hours, best late morning)
  attention  0..1, how much he wants company; grows while nobody touches him
  grudge     0..1, held against Appy after being teased; halves every 2 hours
Mood only changes size, tempo, variant and earcon pitch. It never refuses a real task.
"""

import random
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime

import gestures

SCORE_HALF_LIFE_S = 8 * 3600
GRUDGE_HALF_LIFE_S = 2 * 3600
ATTENTION_FULL_S = 1800          # ignored this long = he wants company as much as he can
RECENT_S = 600                   # an interaction this recent gives a little energy

MOOD_EFFECT = {
    "praise": ("score", +0.25),
    "scold": ("score", -0.3),
    "thanks": ("score", +0.1),
    "hello": ("score", +0.05),
    "command": None,
    "appy_tease": ("grudge", +0.2),
    "appy_praise": ("grudge", -0.15),
}


def in_quiet(hour, quiet):
    """True if the hour is inside the quiet hours (start, end); wraps midnight, end excluded.
    start == end means no quiet hours (not quiet all day)."""
    a, b = quiet
    if a == b: return False
    return a <= hour < b if a < b else (hour >= a or hour < b)


def _clamp(v, lo, hi):
    return max(lo, min(hi, v))


def _num(v, default, lo, hi):
    try:
        v = float(v)
    except (TypeError, ValueError):
        return default
    if v != v:                   # NaN
        return default
    return _clamp(v, lo, hi)


def _decay(v, stamp, now, half_life):
    """v decayed from its stamp to now; a stamp in the future counts as no time passed."""
    return v * 0.5 ** (max(0.0, now - stamp) / half_life)


class Mood:
    def __init__(self, clock=time.time, wall=datetime.now):
        self.clock, self.wall = clock, wall
        now = clock()
        self.score, self._score_t = 0.0, now
        self.grudge, self._grudge_t = 0.0, now
        self.last_touch = now
        self.greeted = ""
        self.events = deque(maxlen=20)

    def score_now(self):
        return _decay(self.score, self._score_t, self.clock(), SCORE_HALF_LIFE_S)

    def grudge_now(self):
        return _decay(self.grudge, self._grudge_t, self.clock(), GRUDGE_HALF_LIFE_S)

    def feed(self, kind):
        """Something happened: decay first, apply its effect, note the touch, log it."""
        now = self.clock()
        self.score, self._score_t = self.score_now(), now
        self.grudge, self._grudge_t = self.grudge_now(), now
        self.last_touch = now
        eff = MOOD_EFFECT.get(kind)
        if not eff:
            return                       # a plain command only resets the attention clock
        which, amount = eff
        if which == "score":
            self.score = _clamp(self.score + amount, -1.0, 1.0)
        else:
            self.grudge = _clamp(self.grudge + amount, 0.0, 1.0)
        self.events.append({"t": now, "what": kind, "effect": which + ("+" if amount > 0 else "-")})

    def energy(self, quiet, out=False):
        """With out (Tudor is out), at most 0.3. 0..1 from the hour: 0.2 in quiet hours; 0.5 at their end, 0.9 at 11:00, 0.7 at 15:00,
        0.5 again by their start; a little extra just after an interaction."""
        w = self.wall()
        h = w.hour + w.minute / 60.0
        if in_quiet(w.hour, quiet):
            return 0.2                   # asleep: company doesn't perk him up
        else:
            qs, qe = quiet
            span = (qs - qe) % 24 or 24
            pts = [(0.0, 0.5)] + [(d, v) for d, v in (((11 - qe) % 24, 0.9), ((15 - qe) % 24, 0.7)) if 0 < d < span]
            pts.append((float(span), 0.5))
            d = (h - qe) % 24
            base = pts[-1][1]
            for (d0, v0), (d1, v1) in zip(pts, pts[1:]):
                if d0 <= d <= d1:
                    base = v0 + (v1 - v0) * ((d - d0) / (d1 - d0) if d1 > d0 else 0)
                    break
        if self.clock() - self.last_touch < RECENT_S:
            base += 0.1
        base = _clamp(base, 0.0, 1.0)
        return min(base, 0.3) if out else base

    def attention(self):
        """0..1: how long since anyone touched him, over ATTENTION_FULL_S."""
        return _clamp((self.clock() - self.last_touch) / ATTENTION_FULL_S, 0.0, 1.0)

    def size_mult(self, quiet):
        """Gesture size: bigger when pleased and lively, smaller when scolded or sleepy (0.6..1.2)."""
        return _clamp(1.0 + 0.12 * self.score_now() + 0.25 * (self.energy(quiet) - 0.7), 0.6, 1.2)

    def tempo_mult(self, quiet):
        """Gesture speed: livelier by day, slower at night (0.6..1.2)."""
        return _clamp(0.85 + 0.2 * self.score_now() * 0.5 + 0.45 * (self.energy(quiet) - 0.5), 0.6, 1.2)

    def pitch(self, quiet):
        """Earcon pitch: higher when happy and lively (0.85..1.15)."""
        return _clamp(1.0 + 0.08 * self.score_now() + 0.1 * (self.energy(quiet) - 0.6), 0.85, 1.15)

    def dump(self):
        return {"score": self.score, "score_t": self._score_t, "grudge": self.grudge,
                "grudge_t": self._grudge_t, "last_touch": self.last_touch,
                "greeted": self.greeted, "events": list(self.events)}

    def load(self, d):
        """Restore from dump(); anything missing or bad falls back to its default. A stamp in the future
        (the clock went back) counts as now, so nothing waits for it to come round again."""
        if not isinstance(d, dict):
            return
        now = self.clock()
        self.score = _num(d.get("score"), 0.0, -1.0, 1.0)
        self._score_t = _num(d.get("score_t"), now, 0.0, now)
        self.grudge = _num(d.get("grudge"), 0.0, 0.0, 1.0)
        self._grudge_t = _num(d.get("grudge_t"), now, 0.0, now)
        self.last_touch = _num(d.get("last_touch"), now, 0.0, now)
        g = d.get("greeted")
        self.greeted = g if isinstance(g, str) else ""
        self.events.clear()
        ev = d.get("events")
        if isinstance(ev, list):
            for e in ev[-20:]:
                if isinstance(e, dict):
                    try:
                        self.events.append({"t": float(e.get("t", 0.0)), "what": str(e.get("what", "")),
                                            "effect": str(e.get("effect", ""))})
                    except (TypeError, ValueError):
                        pass

    def snapshot(self, quiet):
        """What the panel shows; events newest first."""
        return {"score": self.score_now(), "energy": self.energy(quiet), "attention": self.attention(),
                "grudge": self.grudge_now(), "events": list(reversed(self.events))}


# ---------------------------------------------------------------------------- what he does

SETTLE_AFTER_S = 120.0           # Dozing: perched and left alone this long, then he settles
DEBUG_IDLE_S = (5.0, 10.0)       # debug "No limits" (Ctx.no_gaps): his own moves this far apart
CHATTY_IDLE_S = (20.0, 40.0)     # the chatty test mode: his own moves this far apart, whatever idle_every
                                 # says. Only this gap changes: every gate, the hush and quiet hours stay

REACTIONS = {
    "hello": [("any", ("wave",)), ("high", ("wave", "nod")), ("low", ("wave",))],
    "praise": [("any", ("dance",)), ("any", ("perk", "nod")), ("high", ("dance", "perk"))],
    "yes": [("any", ("nod",))],
    "no": [("any", ("shake",))],
    "thanks": [("any", ("bow",))],
    "scold": [("any", ("sad",))],
    "huh": [("any", ("huh",))],
    "dance": [("any", ("dance",))],
    "wake": [("any", ("nod",)), ("any", ("perk",))],
    "trick": [("any", (n,)) for n in ("nod", "shake", "wave", "bow", "dance", "perk")],
}
FEEDS = {"praise": "praise", "dance": "praise", "scold": "scold", "thanks": "thanks", "hello": "hello"}
OFF_GESTURE = {"yes": "nod", "no": "shake", "praise": "dance", "dance": "dance", "hello": "wave",
               "thanks": "bow", "scold": "sad", "huh": "huh", "wake": "nod"}
OFF_TRICKS = ("nod", "shake", "wave", "bow", "dance")
HIGH, LOW = 0.3, -0.3
PLACE_WAIT_S = 10.0              # a place reaction waits this long for the hand to be free, then is dropped...
HAND_HOLD_S = 3.5                # ...plus this: the server's hand gate stays shut 3 s after the hand has gone
                                 # (server.HAND_CLEAR_S), so a hand leaving at 9 s still lets him greet
LONG_AWAY_S = 1800.0             # back after this long away: wave and bounce toward where he is now
CALM_SIZE = 0.6                  # place reactions in quiet hours or Appy's focus are this much smaller
SPOTS = {"desk": "desk", "workbench": "bench"}
UNKNOWN = [("any", ("nod",))]         # a reaction we don't know nods, in every mode

APPY_REACT_GAP_S = 60.0          # at most one Appy-directed reaction (dig comeback, praise, attitude) per this
APPY_ABOUT_GAP_S = 60.0          # his tilt at being talked about has its own gap; it never blocks a comeback
RALLY_MAX = 6                    # an exchange with Appy ends by this round at the latest (his closer)
RALLY_GO_ON = {2: 0.85, 3: 0.7, 4: 0.5, 5: 0.35}   # the chance he answers round n in kind rather than ending it
# His answers to Appy's talk: (names, what he did, weight); "g" = 1 + 2 x grudge. Never the same one twice in a row.
ANSWERS = {
    "appy_tease": [(("shake",), "shook his head at you", 2.0), (("mock",), "mocked you", "g"),
                   (("turn_back",), "turned his back on you", "g"), (("huh", "shake"), "tilted his head, then shook it at you", 1.0)],
    "appy_praise": [(("perk",), "gave you a pleased little bounce", 2.0), (("perk", "nod"), "bounced and nodded at you", 1.5),
                    (("bow",), "took a little bow at you", 1.0)],
    "appy_about": [(("huh",), "tilted his head at you", 2.0), (("huh", "nod"), "tilted his head, then nodded at you", 1.0),
                   (("glance", "huh"), "glanced over, then tilted his head at you", 1.0)],
}
# ...and how he ends an exchange (the report's ended)
CLOSERS = {
    "appy_tease": [(("turn_back",), "had enough and turned his back on you", "g"), (("shake",), "shook his head and let it go", 1.0),
                   (("sad",), "drooped and let you have the last word", 1.0)],
    "appy_praise": [(("perk",), "gave you one last happy bounce", 1.0), (("bow",), "bowed, and that was that", 1.0)],
    "appy_about": [(("huh",), "tilted his head one last time", 1.0), (("glance",), "glanced away, done talking", 1.0)],
}
WHY = {"appy_tease": "you teased him", "appy_praise": "you praised him", "appy_about": "you were talking about him"}
APPY_LOG_N = 8                   # his last reactions to Appy kept for the page (what he picked and why); memory only
OWN_REFUSE_G, OWN_SHAKE_G = 0.6, 0.3     # Appy's own orders: refused from this grudge up / done, then shaken at
APPY_TEMPO = 0.7                 # done-then-shake: the asked gesture runs this much slower


@dataclass
class Behaviour:
    kind: str                    # "gesture", "rise", "settle", "back" (to the perch) or "seq" (rise if down, look at spot, then names)
    names: tuple = ()            # the gestures, for gestures.vary
    frames: list = None          # jittered keyframes (None: play the plain gesture)
    size: float = 1.0            # x the gesture_size setting
    tempo: float = 1.0           # x the gesture speed
    why: str = ""                # for the log and the page
    spot: str = ""               # face this saved spot first
    away: bool = False           # face away from spot
    report: dict = None          # what the server tells Appy about it
    look_last: bool = False      # a "seq" with spot: play the names first, then turn to the spot (Appy's shake)
    reported: bool = False       # the server has sent its report (once, however it ends)


@dataclass
class Ctx:
    mode: str                    # "off", "dozing" or "awake"
    can_move: bool               # every server gate passed
    pose: str                    # "rest", "perch", "other" or "limp"
    quiet: tuple                 # quiet hours (start, end)
    calm: bool = False           # Appy's focus (Part C)
    idle_every: float = 120.0
    placed: bool = False         # a person put the arm where it is (manual or spoken move): Dozing won't settle it
    chatty: bool = False         # the chatty test mode (voice.json "chatty"): idle moves every CHATTY_IDLE_S
    place: str = "unknown"       # where Tudor is: fresh from Appy or "unknown" (the server decides)
    hand: bool = False           # the closed gate is a hand in view: the one a place greeting waits out
    no_gaps: bool = False        # debug "No limits" (the page; off at every restart): no gaps between Appy reactions,
                                 # idle moves every DEBUG_IDLE_S, quiet hours ignored. Every gate still holds


def _placed_off_perch(ctx):
    """A person put him somewhere other than the perch or rest: nothing of Appy's or of a place moves him from there."""
    return ctx.placed and ctx.pose == "other"


class Life:
    def __init__(self, clock=time.time, wall=datetime.now, rng=None):
        self.clock = clock
        self.mood = Mood(clock, wall)
        self.rng = rng or random.Random()
        self._last = {}                      # reaction -> the names it last played
        self._next_idle = None               # when the next idle move is due (drawn lazily)
        self._quiet_since = clock()          # last touch, reaction or rise (not Life's own idle moves)
        self._rest_told = False              # told to rest: Awake stays down until touched, spoken to or the mode changes
        self._mode = None                    # the mode step() last saw
        self._chatty = (False, False)        # (chatty, no_gaps) as step() last saw them
        self._place = None                   # the place Appy last reported
        self._pending = None                 # (body, t) of a place event waiting for the hand
        self._appy_at = None                 # when he last reacted at Appy (digs, praise, attitude)
        self._about_at = None                # when he last tilted at being talked about
        self._quiet = (23, 8)                # the quiet hours the last ctx carried (for mood_brief)
        self._answer_last = {}               # (intent, going on) -> the answer he last gave Appy
        self.appy_log = deque(maxlen=APPY_LOG_N)  # his reactions to Appy, newest last: what he picked, and why
        self._text = ""                      # the line of Appy's being answered (for appy_log)

    def _bump(self):
        self._quiet_since = self.clock()
        self._next_idle = None

    def told_to_rest(self):
        """A Rest command (spoken or the page's button): Awake doesn't get up again until the next touch,
        reaction or mode change. Called after the command's own touch()."""
        self._rest_told = True

    def resting(self, pose):
        """Told to rest and down at rest: Tudor's rest wins, so nothing of Appy's or of a place gets him up (only
        Tudor's next touch, word or a mode change). The cost: fewer reactions while he rests."""
        return self._rest_told and pose == "rest"

    def _shaped(self, kind, names, ctx, why, size=1.0):
        known = all(n in gestures.GESTURES for n in names)   # turn_back, mock: the server jitters those itself
        return Behaviour(kind, tuple(names), gestures.vary(names, self.rng) if known else None,
                         size * self.mood.size_mult(ctx.quiet), self.mood.tempo_mult(ctx.quiet), why)

    def presence(self, body):
        """Appy's {place, first_today, away_s, t}: keep an event when the place changed or he arrived."""
        place = body.get("place") or "unknown"
        arrived = bool(body.get("first_today")) or body.get("away_s") is not None
        changed = self._place not in (None, "unknown") and place != self._place   # the first one is a baseline
        self._place = place
        if arrived or changed:
            self._pending = (dict(body, place=place), self.clock())

    def drop_place(self):
        """Forget a place event still waiting (dry run: nothing Appy causes moves him). Where Tudor is stays known."""
        self._pending = None

    def _place_behaviour(self, ev, ctx):
        place, m = ev["place"], self.mood
        score, today = m.score_now(), m.wall().strftime("%Y-%m-%d")
        away = ev.get("away_s")
        spot, names, size = None, (), 1.0
        if bool(ev.get("first_today")) or (away is not None and m.greeted != today):
            m.greeted = today
            spot, names, size = "door", ("wave", "perk") + (("nod",) if score > HIGH else ()), 1.15
        elif away is not None and away >= LONG_AWAY_S:
            spot, names = SPOTS.get(place, "door"), ("wave", "perk")
        elif place == "desk":
            spot, names, size = "desk", ("wave",), 0.7
        elif place == "workbench":
            spot, size = "bench", 1.0
            names = () if ctx.calm else ("dance",) if m.energy(ctx.quiet) > 0.6 else ("perk",)
        elif place == "corner" and ctx.pose != "rest":
            spot, names, size = "", ("glance",), 0.8
        elif place == "out" and ctx.pose != "rest" and score > 0:
            spot, names, size = "", ("sad",), 0.5
        else:
            return None
        if in_quiet(m.wall().hour, ctx.quiet) or ctx.calm:
            size *= CALM_SIZE
        b = self._shaped("seq", names, ctx, "place: " + place, size)
        b.spot = spot
        return b

    def _pick(self, reaction):
        """A variant (when, names): mood-specific ones replace the plain ones; never the same twice
        in a row when there is a choice."""
        score = self.mood.score_now()
        ok = [v for v in REACTIONS.get(reaction, UNKNOWN)
              if v[0] == "any" or (v[0] == "high" and score > HIGH) or (v[0] == "low" and score < LOW)]
        pool = [v for v in ok if v[0] != "any"] or ok
        last = self._last.get(reaction)
        if len(ok) >= 2:
            fresh = [v for v in pool if v[1] != last] or [v for v in ok if v[1] != last]
            pool = fresh or pool
        v = self.rng.choice(pool)
        self._last[reaction] = v[1]
        return v

    def react(self, reaction, ctx, intent="tudor_asked", feed=True, text=""):
        self._quiet = ctx.quiet
        if feed:                             # Appy's own order is attention, never Tudor's praise, hello or thanks
            self.mood.feed("command" if intent == "appy_own" else FEEDS.get(reaction, "command"))
        self._bump(); self._rest_told = False
        if intent == "appy_own" and not self._appy_calm(ctx) and self._appy_free(ctx):
            self._text = text
            return self._own_order(reaction, ctx)
        if intent == "appy_own":             # his own order, too soon after the last or while calm: done plainly
            g = self.mood.grudge_now()
            self.note_appy("appy_own", text, f"did it plainly ({reaction})",
                           [self._calm_why(ctx) or self._gap_why("answered Appy", self._appy_at, ctx)
                            or "no attitude this time"], g, g)
        if ctx.mode == "off":
            if reaction == "trick":
                name = self.rng.choice(OFF_TRICKS)
            else:
                name = OFF_GESTURE.get(reaction, "nod")
            return Behaviour("gesture", (name,), None, 1.0, 1.0, reaction)
        when, names = self._pick(reaction)
        return self._shaped("gesture", names, ctx, reaction, 0.7 if when == "low" else 1.0)

    # ------------------------------------------------------------------- Appy's intents (Part C)

    def _appy_calm(self, ctx):
        """No comebacks or attitude: he is off, Appy is in focus, or it is quiet hours."""
        return ctx.mode == "off" or ctx.calm or self._quiet_now(ctx)

    def _quiet_now(self, ctx):
        """Quiet hours now (never in debug "No limits")."""
        return not ctx.no_gaps and in_quiet(self.mood.wall().hour, ctx.quiet)

    def _appy_free(self, ctx):
        return ctx.no_gaps or self._appy_at is None or self.clock() - self._appy_at >= APPY_REACT_GAP_S

    def _at_appy(self, names, ctx, did, why, size=1.0, away=False):
        b = self._shaped("seq", names, ctx, why, size)
        b.spot, b.away, b.report = "appy", away, {"did": did, "why": why, "at": "appy"}
        return b

    def _own_order(self, reaction, ctx):
        """Appy's own idea, done with attitude by the grudge: refused / done then shaken at / tilted at first."""
        why, g = "you ordered him about", self.mood.grudge_now()
        self._appy_at = self.clock()
        gs = f"grudge {g:.2f}"
        if g >= OWN_REFUSE_G:
            n = self.rng.choice(("shake", "mock"))
            b = self._at_appy((n,), ctx, "refused and shook his head at you" if n == "shake" else "refused and mocked you", why)
            b.report["refused"] = True       # Appy's order not done: the server ends its job not ok
            self.note_appy("appy_own", self._text, b.report["did"],
                           [f"{gs} is {OWN_REFUSE_G} or more: he refuses Appy's orders"], g, g)
            return b
        when, names = self._pick(reaction)
        size = 0.7 if when == "low" else 1.0
        if g >= OWN_SHAKE_G:
            b = self._at_appy(names + ("shake",), ctx, "did it, then shook his head at you", why, size)
            b.look_last, b.tempo = True, b.tempo * APPY_TEMPO
            self.note_appy("appy_own", self._text, b.report["did"],
                           [f"{gs} is {OWN_SHAKE_G}-{OWN_REFUSE_G}: does Appy's order, slowly, then shakes his head"], g, g)
            return b
        b = self._at_appy(("huh",) + names, ctx, "did it, with a tilt toward you first", why, size)
        self.note_appy("appy_own", self._text, b.report["did"],
                       [f"{gs} is under {OWN_SHAKE_G}: does Appy's order, with a tilt first"], g, g)
        return b

    def appy(self, intent, ctx, round=1, text="", gate=""):
        """Appy said something with no task: a dig, praise or a line about him. The mood always hears the first
        two; he answers only when free (not off, not Appy's focus, not quiet hours, every server gate open).
        round: 1 for a fresh line, which waits out the 60 s gap; n > 1 when Appy answered his last report (the server
        checks reply_to), the same exchange going on: no gap, and he keeps it going with a falling chance (RALLY_GO_ON,
        a grudge keeps a tease fight going longer), else ends it with a closing gesture. The report says round, ended.
        text, gate: Appy's line and the server gate that is shut ('' = none), for appy_log only."""
        self._quiet = ctx.quiet
        about = intent == "appy_about"
        g0 = self.mood.grudge_now()
        if not about:
            self.mood.feed(intent)
        g1 = self.mood.grudge_now()

        def skip(why):
            self.note_appy(intent, text, None, [why], g0, g1, round=round)
            return None
        if self._appy_calm(ctx) or _placed_off_perch(ctx) or self.resting(ctx.pose):    # placed by hand or told to
            return skip(self._calm_why(ctx) or ("a person put him where he is, off the perch" if _placed_off_perch(ctx)
                                                else "told to rest"))       # rest: the mood hears it, he stays put
        if not ctx.can_move:        # a server gate is shut (Live off, the hush, a hand): the server would drop the
            return skip(gate or "he can't move now")   # move, so it starts no gap either, or the next would be dropped too
        if intent not in ANSWERS:
            return skip(f"not a kind of line he answers ({intent})")
        now, rally = self.clock(), round > 1
        if not rally:
            if about and not ctx.no_gaps and self._about_at is not None and now - self._about_at < APPY_ABOUT_GAP_S:
                return skip(self._gap_why("tilted his head at talk about him", self._about_at, ctx, APPY_ABOUT_GAP_S))
            if not about and not self._appy_free(ctx):
                return skip(self._gap_why("answered Appy", self._appy_at, ctx))
        if about: self._about_at = now
        else: self._appy_at = now
        self._bump()
        g = self.mood.grudge_now()          # the higher it is, the more he turns his back or mocks, and fights on
        chance, roll = None, None
        if round < RALLY_MAX and rally:
            chance = min(0.95, RALLY_GO_ON.get(round, 0.0) + (0.2 * g if intent == "appy_tease" else 0.0))
            roll = self.rng.random()
        go_on = round < RALLY_MAX and (not rally or roll < chance)
        options = ANSWERS[intent] if go_on else CLOSERS[intent]
        last = self._answer_last.get((intent, go_on))
        fresh = [o for o in options if o[0] != last] or options
        weights = [1 + 2 * g if o[2] == "g" else o[2] for o in fresh]
        names, did, w = self.rng.choices(fresh, weights)[0]
        self._answer_last[(intent, go_on)] = names
        why = WHY[intent] + (" back" if rally and intent != "appy_about" else "")
        b = self._at_appy(names, ctx, did, why, away=names[0] == "turn_back")
        b.report.update(round=round, ended=not go_on)
        reasons = []
        if not rally:
            reasons.append("a fresh line: he answers in kind")
        elif chance is None:
            reasons.append(f"round {round}, the most an exchange goes: he ends it")
        else:
            extra = f" + {0.2 * g:.0%} grudge" if intent == "appy_tease" and g > 0 else ""
            reasons.append(f"round {round}: {'kept it going' if go_on else 'ended it'} "
                           f"({RALLY_GO_ON.get(round, 0.0):.0%}{extra} = {chance:.0%} chance, rolled {roll:.0%})")
        picks = ", ".join(f"{o[1]} {wt:.1f}" for o, wt in zip(fresh, weights))
        skipped = [o[1] for o in options if o not in fresh]
        reasons.append(f"picked from: {picks}" + (f" (not {skipped[0]} twice running)" if skipped else ""))
        if any(o[2] == "g" for o in fresh):
            reasons.append(f"grudge {g:.2f} weights the spiteful ones x{1 + 2 * g:.1f}")
        self.note_appy(intent, text, did, reasons, g0, g1, round=round, ended=not go_on)
        return b

    def note_appy(self, intent, text, did, why, g0, g1, **extra):
        """One reaction to Appy for the page: his line, what he did (None: he didn't answer), why, the grudge
        before and after. The server adds its own notes (a gate, the dry run) the same way."""
        self.appy_log.append({"t": self.clock(), "intent": intent, "text": (text or "")[:200], "did": did,
                              "why": [w for w in why if w], "grudge": [round(g0, 2), round(g1, 2)], **extra})

    def _calm_why(self, ctx):
        """Why he won't answer Appy at all now (off, Appy's focus, quiet hours), or ''."""
        return ("life is off" if ctx.mode == "off" else "Appy is in focus mode" if ctx.calm
                else "quiet hours" if self._quiet_now(ctx) else "")

    def _gap_why(self, what, at, ctx, gap=APPY_REACT_GAP_S):
        """'answered Appy 23 s ago (one a minute)', while that gap holds, else ''."""
        if at is None or ctx.no_gaps or self.clock() - at >= gap:
            return ""
        return f"{what} {self.clock() - at:.0f} s ago (once every {gap:.0f} s)"

    def mood_brief(self):
        m = self.mood
        return {"score": round(m.score_now(), 2), "energy": round(m.energy(self._quiet), 2), "grudge": round(m.grudge_now(), 2)}

    def touch(self):
        self.mood.feed("command")
        self._bump(); self._rest_told = False

    def _idle_gap(self, ctx):
        if ctx.no_gaps: return self.rng.uniform(*DEBUG_IDLE_S)
        if ctx.chatty: return self.rng.uniform(*CHATTY_IDLE_S)
        return ctx.idle_every * self.rng.uniform(0.5, 1.5)

    def _idle_names(self, ctx):
        att, en, r = self.mood.attention(), self.mood.energy(ctx.quiet, ctx.place == "out"), self.rng
        if att > 0.7 and en > 0.6:
            return (r.choice(("glance", "wave")),)
        if att > 0.7 and en <= 0.4:
            return ("yawn",)
        return (r.choices(("breathe", "glance", "fidget"), weights=(5, 3, 2))[0],)

    def step(self, ctx):
        self._quiet = ctx.quiet
        if ctx.mode != self._mode:
            if self._mode is not None: self._rest_told = False
            self._mode = ctx.mode
        if (ctx.chatty, ctx.no_gaps) != self._chatty:   # switched: the next idle move is drawn again at the new pace
            self._chatty = (ctx.chatty, ctx.no_gaps); self._next_idle = None
        if ctx.mode == "off":
            self._pending = None
            return None
        now = self.clock()
        if self._pending and (now - self._pending[1] > PLACE_WAIT_S + HAND_HOLD_S or not (ctx.can_move or ctx.hand)
                              or _placed_off_perch(ctx) or self.resting(ctx.pose)):
            self._pending = None             # only a hand is waited out (PLACE_WAIT_S); any other closed gate (a limp
                                             # arm too), a pose a person placed, or told to rest, drops it
        if ctx.pose == "limp":
            return None
        if self._pending and ctx.can_move:
            ev, self._pending = self._pending[0], None
            b = self._place_behaviour(ev, ctx)
            if b:
                self._bump()
                return b
        if not ctx.can_move:                 # a move that comes due now is dropped, never queued
            if self._next_idle is not None and now >= self._next_idle:
                self._next_idle = now + self._idle_gap(ctx)
            return None
        if ctx.pose == "rest":
            if ctx.mode == "awake" and not self._rest_told:
                self._bump()
                return self._shaped("rise", (), ctx, "awake")
            return None                      # dozing at rest: nothing
        # Dozing settles from the perch, or from a pose he got to himself; never from one a person placed
        if ctx.mode == "dozing" and (ctx.pose == "perch" or not ctx.placed) and now - self._quiet_since >= SETTLE_AFTER_S:
            self._bump()
            return self._shaped("settle", ("yawn",), ctx, "nobody around for %d min" % round(SETTLE_AFTER_S / 60))
        if ctx.mode == "dozing" and ctx.place == "out" and ctx.pose == "perch":
            self._bump()                     # Tudor went out: settle at once
            return self._shaped("settle", ("yawn",), ctx, "Tudor is out")
        # left facing a spot (a seq stays there "until the next behaviour"): the next move is the way back. That
        # isn't seeking attention, so it comes in Appy's focus and in quiet hours too (Awake has no settle)
        away = ctx.pose == "other" and not ctx.placed
        if (self._quiet_now(ctx) or ctx.calm) and not away:
            self._next_idle = None
            return None
        if self._next_idle is None:
            self._next_idle = now + self._idle_gap(ctx)
        if now < self._next_idle:
            return None
        self._next_idle = now + self._idle_gap(ctx)
        if away:
            return Behaviour("back", why="back to the perch")
        return self._shaped("gesture", self._idle_names(ctx), ctx, "idle", 0.8)

    def snapshot(self, ctx):
        s = self.mood.snapshot(ctx.quiet)
        s["mode"] = ctx.mode
        s["chatty"] = ctx.chatty
        s["next"] = None if ctx.mode == "off" or self._next_idle is None else max(0.0, self._next_idle - self.clock())
        s["appy"] = list(reversed(self.appy_log))       # his reactions to Appy, newest first
        s["appy_free_in"] = (0.0 if ctx.no_gaps or self._appy_at is None
                             else max(0.0, APPY_REACT_GAP_S - (self.clock() - self._appy_at)))
        return s
