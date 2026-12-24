"""appy_link.py - the bookkeeping behind the /appy API, through which Appy (the desk assistant) drives
DUMMY. server.py owns the arm and the endpoints; this file knows nothing about the arm and is tested
offline (test_appy_link.py).

What it keeps:
- whether Appy is there: Appy long-polls /appy/events, and each poll says which mode it is in
  ("banter": Appy routes everything said in the lab; "focus": each one answers to its own name)
  and whether Appy's own mic array is working (ear: DUMMY's ear then leaves everything but a stop to it);
- the event feed Appy reads (a job finished, Live changed, something the ear heard for Appy);
- Appy's jobs (a spoken command Appy sent that finishes later, like a pick), with the last line
  the log gave about it, which becomes its outcome;
- the dedupe between the two ears: Appy's mic and DUMMY's webcam mic can both hear one "Dummy, up",
  and it must move once.

Appy is never one of the server's page clients: a page means a STOP button on a screen, and Appy
is a voice. See docs/APPY.md.
"""
import collections
import json
import re
import threading
import uuid
import time

APPY_ALIVE_S = 8.0      # Appy counts as there this long after its last poll (it polls every <= 5 s)
DEDUPE_S = 3.0          # the same command from the other ear within this long is the same thing said
ECHO_S = 3.0            # after Appy stops talking, DUMMY's ear may still be transcribing his voice
TALK_MAX_S = 60.0       # a "talking" Appy never ended (it crashed mid-sentence) stops counting after this
MODES = ("banter", "focus")
REACTIONS = ("nod", "huh")  # what a bare name, or a phrase he doesn't know, gets (no command ids)
# Where Tudor is, in Appy's own place names (Appy: presence/places.py)
PLACES = ("desk", "workbench", "doorway", "corner", "out", "unknown")
PRESENCE_STALE_S = 120.0  # Appy resends every 60 s; older than this, his place is unknown

# The log lines that tell how a job went. Anything else (the camera pose health, follow, serial noise)
# may be logged while a pick runs and says nothing about it.
JOB_LINE = re.compile(r"^(PICK|Pick|pick |Hand-over|hand-over|Here you go|Put |Put down|Put back|put down|put back"
                      r"|Carry|carry|Voice: (?:not relaxing|relaxed|relax cancelled))")  # not every "Voice:" line
                                                                                     # (a save error, the ear's own commands)
OUTCOME_LEVELS = ("ok", "warn", "err")


def ear_decision(match, mode, routing, ear=False):
    """What DUMMY's own ear does with what it heard (match: hearing's event, with kind, cmd, wake).
    "act": as it always has; "forward": hand the words to Appy, don't act; "ignore": neither.
    A stop always acts here, at once. With no Appy routing, everything acts as before. In banter,
    Appy routes everything said; in focus, DUMMY answers to his name and forwards the rest (it may
    be for Appy or fifi). ear: Appy's own mic array works and brings DUMMY what is his, so this ear is
    left with the stop (hearing.py makes one without his name a stop too); push to talk on DUMMY's page isn't the room's ear and works as without it."""
    kind = match.get("kind")
    if match.get("cmd") == "stop" or not routing or kind in ("empty", "noise", "train") or not match.get("text"):
        return "act"
    if ear and match.get("source") != "ptt": return "ignore"
    if mode == "focus":
        return "forward" if kind == "nowake" else "act"
    return "forward"


UNSEEN = object()   # Link.arm_was before the control loop's first look: that first look is no news


class Link:
    def __init__(self, clock=time.time):
        self.clock = clock
        self.last_seen = None
        self.mode = "banter"
        self.ear = False                    # Appy's mic array works, as of its last poll (counts only while routing)
        self.seq = 0
        self.boot = uuid.uuid4().hex[:12]   # new per process: seq starts over on a restart, this says so
        self.feed = collections.deque(maxlen=300)
        self.jobs = {}                      # id -> {"cmd", "line", "lvl"} while running
        self.next_job = 0
        self.recent = {}                    # (cmd, arg) -> (source, t): the last time each command was said
        self.lock = threading.Lock()        # log() is called from the camera and hearing threads too
        self.live_was = False               # Live as last seen by the control loop (server.appy_live_tick); boots off
        self.arm_was = UNSEEN               # the arm's link as last seen by the control loop (server.appy_arm_tick)
        self.talk_from = None               # Appy started talking (POST /appy/talking), or None
        self.talk_end = float("-inf")       # ... and when he stopped
        self._presence = (None, None)       # (Appy's last POST /appy/presence body, when it came)
        self.stops = 0                      # STOPs and Live-offs so far: a job that saw one didn't finish
        self.stop_why = ""

    # ---------- is Appy there ----------
    def seen(self, mode, now=None, ear=False):
        if mode in MODES: self.mode = mode
        self.ear = bool(ear)
        self.last_seen = self.clock() if now is None else now      # last: once he counts as there, the rest is his

    def alive(self, now=None):
        now = self.clock() if now is None else now
        return self.last_seen is not None and now - self.last_seen <= APPY_ALIVE_S

    routing = alive          # Appy routes the ear exactly while it is there

    # ---------- where Tudor is (from Appy's cameras) ----------
    def set_presence(self, body, now=None):
        with self.lock: self._presence = (dict(body), self.clock() if now is None else now)

    def presence(self):
        """(body, received_at) as Appy last sent it, or (None, None). Whoever reads it decides how
        old is too old (PRESENCE_STALE_S)."""
        with self.lock: return self._presence

    # ---------- Appy's own voice ----------
    def talking(self, on, now=None):
        now = self.clock() if now is None else now
        if on: self.talk_from = now
        elif self.talk_from is not None: self.talk_from, self.talk_end = None, now

    def echo(self, now=None):
        """DUMMY's ear is hearing Appy talk (or the tail of it): not Tudor, so not an order."""
        now = self.clock() if now is None else now
        if self.talk_from is not None and now - self.talk_from <= TALK_MAX_S: return True
        return now - self.talk_end <= ECHO_S

    # ---------- the event feed ----------
    def push(self, kind, **data):
        with self.lock:
            self.seq += 1
            ev = {"seq": self.seq, "kind": kind, "t": round(self.clock(), 3), **data}
            self.feed.append(ev)
            return ev

    def events_since(self, seq):
        with self.lock: return [e for e in self.feed if e["seq"] > seq]

    async def wait(self, seq, timeout, step=0.1):
        """The events after seq, waiting up to timeout for one to come (the long poll)."""
        import asyncio
        t0 = time.monotonic()
        while True:
            got = self.events_since(seq)
            if got or time.monotonic() - t0 >= timeout: return got
            await asyncio.sleep(step)

    # ---------- Appy's jobs ----------
    def new_job(self, cmd):
        with self.lock:
            self.next_job += 1
            self.jobs[self.next_job] = {"cmd": cmd, "line": "", "lvl": "", "stops": self.stops}
            return self.next_job

    def job_log(self, lvl, msg):
        """A log line: the last one that says how a job is going becomes its outcome."""
        if lvl not in OUTCOME_LEVELS or not JOB_LINE.match(msg or ""): return
        with self.lock:
            for j in self.jobs.values(): j["line"], j["lvl"] = msg, lvl

    def interrupted(self, why):
        """STOP, or Live off: every job running now is cut short, whatever its own ending looks like
        (a stopped step "settles" where it stands; a gesture cut by Live off just ends)."""
        with self.lock: self.stops += 1; self.stop_why = why

    def outcome(self, job_id):
        with self.lock:
            j = self.jobs.get(job_id)
            return (j["line"], j["lvl"]) if j else ("", "")

    def finish(self, job_id, ok, result=None, **extra):
        """The job is over: a "done" event with how it went (result, else the last log line about it)."""
        with self.lock:
            j = self.jobs.pop(job_id, None)
            cut = j is not None and j["cmd"] != "stop" and j["stops"] != self.stops
            why = self.stop_why
        if j is None: return None
        if cut and ok: ok, result = False, why
        text = result or j["line"] or ("done" if ok else "it didn't work")
        return self.push("done", id=job_id, cmd=j["cmd"], ok=bool(ok), result=text, **extra)

    # ---------- two ears, one command ----------
    def duplicate(self, cmd, arg, source, now=None):
        """True when this command (with the same amount or object) came from the other ear within
        DEDUPE_S: both mics heard the one thing said. A matched pair is forgotten, so "up ... up" said
        twice, each heard by both ears, moves twice."""
        now = self.clock() if now is None else now
        key = (cmd, json.dumps(arg, sort_keys=True))
        with self.lock:
            for k, (_, t) in list(self.recent.items()):
                if now - t > DEDUPE_S: del self.recent[k]
            last = self.recent.get(key)
            if last is not None and last[0] != source:
                del self.recent[key]        # the pair is matched: the next "up" (from either ear) is a new one
                return True
            self.recent[key] = (source, now)
            return False

    def note(self, what, source, now=None):
        """This ear made him do something duplicate() doesn't see (a stop, which is never dropped)."""
        now = self.clock() if now is None else now
        with self.lock: self.recent[(what, source)] = (source, now)

    def other_did(self, source, take=False, now=None):
        """Whether the other ear made him act or react within DEDUPE_S: the two may write one line differently
        ("Dummy, open" / "Dummy"), so what it was doesn't matter. take: this line is that one, so a reaction is
        forgotten (the next name is a new one); a command stays, for duplicate() to drop if it still comes."""
        now = self.clock() if now is None else now
        with self.lock:
            keys = [k for k, (s, t) in self.recent.items() if s != source and now - t <= DEDUPE_S]
            if take:
                for k in [k for k in keys if k[0] in REACTIONS][:1]: del self.recent[k]
            return bool(keys)
