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

import time
from collections import deque
from datetime import datetime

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
    """True if the hour is inside the quiet hours (start, end); wraps midnight, end excluded."""
    a, b = quiet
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

    def energy(self, quiet):
        """0..1 from the hour: 0.2 in quiet hours; 0.5 at their end, 0.9 at 11:00, 0.7 at 15:00,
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
        return _clamp(base, 0.0, 1.0)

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
        """Restore from dump(); anything missing or bad falls back to its default."""
        if not isinstance(d, dict):
            return
        now = self.clock()
        self.score = _num(d.get("score"), 0.0, -1.0, 1.0)
        self._score_t = _num(d.get("score_t"), now, 0.0, float("inf"))
        self.grudge = _num(d.get("grudge"), 0.0, 0.0, 1.0)
        self._grudge_t = _num(d.get("grudge_t"), now, 0.0, float("inf"))
        self.last_touch = _num(d.get("last_touch"), now, 0.0, float("inf"))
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
