"""Offline tests for the /appy API (Appy, the desk assistant, driving DUMMY) - no arm, camera or mic.

Run with:  python test_appy_link.py        (or: pytest test_appy_link.py)

The first half checks appy_link.py on its own. The second half runs server.py's /appy endpoints
through aiohttp's test client, against the real 50 Hz control loop with a fake serial port.
"""
import asyncio
import time, contextlib, copy, io, json

import appy_link as A


class Clock:
    def __init__(self, t=1000.0): self.t = t
    def __call__(self): return self.t


# --------------------------------------------------------------------------- appy_link on its own

def test_alive_window():
    c = Clock(); L = A.Link(c)
    assert not L.alive()
    L.seen("focus"); assert L.alive() and L.mode == "focus"
    c.t += A.APPY_ALIVE_S; assert L.alive()
    c.t += 0.1; assert not L.alive() and not L.routing()
    L.seen("nonsense"); assert L.mode == "focus"           # an unknown mode keeps the last one


def test_seen_counts_only_once_mode_and_ear_are_in():
    """Read from the hearing thread too: there with the last poll's mode or ear would be wrong."""
    order = []
    class L(A.Link):
        def __setattr__(self, k, v): order.append(k); super().__setattr__(k, v)
    l = L(Clock()); order.clear(); l.seen("focus", ear=True)
    assert order[-1] == "last_seen" and {"mode", "ear"} <= set(order), order


def test_events_since():
    L = A.Link(Clock())
    a = L.push("live", on=True); b = L.push("heard", text="hello")
    assert [e["seq"] for e in L.events_since(0)] == [a["seq"], b["seq"]]
    assert L.events_since(a["seq"]) == [b] and L.events_since(b["seq"]) == []


def test_wait_returns_at_once_with_news_and_after_the_timeout_without():
    L = A.Link(Clock())
    L.push("live", on=True)
    assert len(asyncio.run(L.wait(0, 5))) == 1
    assert asyncio.run(L.wait(1, 0.2)) == []


def test_duplicate_command_dropped():
    c = Clock(); L = A.Link(c)
    assert not L.duplicate("up", None, "dummy", c.t)
    assert L.duplicate("up", None, "appy", c.t + 1.0)                  # the other ear, 1 s later: the same thing said
    assert not L.duplicate("up", None, "dummy", c.t + 2.0)             # the next "up" is a new one...
    assert L.duplicate("up", None, "appy", c.t + 2.5)                  # ...heard by both ears too
    assert not L.duplicate("up", None, "dummy", c.t + 10)
    assert not L.duplicate("up", None, "appy", c.t + 10 + A.DEDUPE_S + 0.1)    # too late: said again
    assert not L.duplicate("left", None, "dummy", c.t + 20)
    assert not L.duplicate("left", None, "dummy", c.t + 20.5)          # the same ear twice: said twice
    assert not L.duplicate("up", {"n": 3, "unit": "cm"}, "dummy", c.t + 30)
    assert not L.duplicate("up", {"n": 5, "unit": "cm"}, "appy", c.t + 30.5)   # another amount: another command


def test_ear_decision_table():
    stop = {"kind": "command", "cmd": "stop", "text": "dummy stop", "wake": True}
    up = {"kind": "command", "cmd": "up", "text": "dummy up", "wake": True}
    chat = {"kind": "nowake", "text": "appy what's the weather"}
    bare = {"kind": "wake", "text": "dummy", "wake": True}
    empty = {"kind": "empty", "text": ""}
    for mode in ("banter", "focus"):
        assert A.ear_decision(stop, mode, True) == "act"               # stop never waits for anyone
        assert A.ear_decision(up, mode, False) == "act"                # no Appy: as it always was
        assert A.ear_decision(chat, mode, False) == "act"
        assert A.ear_decision(empty, mode, True) == "act"
    assert A.ear_decision(up, "banter", True) == "forward"             # banter: Appy routes everything
    assert A.ear_decision(chat, "banter", True) == "forward"
    assert A.ear_decision(bare, "banter", True) == "forward"
    assert A.ear_decision(up, "focus", True) == "act"                  # focus: his own name, he answers
    assert A.ear_decision(bare, "focus", True) == "act"
    assert A.ear_decision(chat, "focus", True) == "forward"            # not for him: maybe for Appy or fifi


def test_ear_decision_with_appys_ear():
    """Appy's ReSpeaker works: DUMMY's own ear is left with the stop, in both modes."""
    stop = {"kind": "command", "cmd": "stop", "text": "dummy stop", "wake": True}
    up = {"kind": "command", "cmd": "up", "text": "dummy up", "wake": True}
    chat = {"kind": "nowake", "text": "appy what's the weather"}
    bare = {"kind": "wake", "text": "dummy", "wake": True}
    empty = {"kind": "empty", "text": ""}
    for mode in ("banter", "focus"):
        assert A.ear_decision(stop, mode, True, ear=True) == "act"
        assert A.ear_decision(empty, mode, True, ear=True) == "act"
        assert A.ear_decision({"kind": "train", "text": "dummy up"}, mode, True, ear=True) == "act"   # calibration
        for m in (up, chat, bare): assert A.ear_decision(m, mode, True, ear=True) == "ignore"
        assert A.ear_decision(up, mode, False, ear=True) == "act"      # Appy gone: his own ear again
    assert A.ear_decision({**up, "source": "ptt"}, "focus", True, ear=True) == "act"      # push to talk: as today
    assert A.ear_decision({**up, "source": "ptt"}, "banter", True, ear=True) == "forward"


def test_ear_counts_only_while_the_poll_says_so():
    c = Clock(); L = A.Link(c)
    assert L.ear is False
    L.seen("focus", ear=True); assert L.ear is True
    L.seen("focus"); assert L.ear is False                             # an older Appy, or the ReSpeaker unplugged


def test_job_outcome_last_log_line():
    L = A.Link(Clock())
    j = L.new_job("pick")
    L.job_log("info", "PICK start: object (1, 2)")                     # info says nothing about how it went
    L.job_log("err", "camera pose UNHEALTHY: camera pose unreliable")  # nor does the camera's health
    L.job_log("ok", "PICK finished: holding it above where it was")
    assert L.outcome(j) == ("PICK finished: holding it above where it was", "ok")
    ev = L.finish(j, True, held="pliers")
    assert ev["kind"] == "done" and ev["id"] == j and ev["ok"] and ev["result"].startswith("PICK finished") and ev["held"] == "pliers"
    assert L.finish(j, True) is None                                   # once only
    k = L.new_job("pick")
    ev = L.finish(k, False, "refused: Live is off")
    assert ev["result"] == "refused: Live is off" and not ev["ok"]


def test_a_stop_or_live_off_fails_the_running_jobs():
    L = A.Link(Clock())
    j, k = L.new_job("up"), L.new_job("wave")
    L.interrupted("stopped before it finished")
    later = L.new_job("down")                                          # after the stop: a new job
    ev = L.finish(j, True, "moved up 20 mm")                           # a stopped step still "settles"
    assert not ev["ok"] and ev["result"] == "stopped before it finished", ev
    assert not L.finish(k, True)["ok"]
    assert L.finish(later, True, "moved down")["ok"]
    s = L.new_job("stop"); L.interrupted("stopped before it finished")
    assert L.finish(s, True, "stopped")["ok"]                          # the stop itself did what it said


def test_only_job_lines_reach_a_job():
    L = A.Link(Clock())
    j = L.new_job("relax")
    L.job_log("ok", "Voice: relaxed in the rest pose")
    L.job_log("err", "Voice: could not save voice.json: disk full")   # not about the job
    L.job_log("warn", 'Voice: "Dummy, up" -> up: refused')             # the ear's own command
    assert L.outcome(j) == ("Voice: relaxed in the rest pose", "ok")


def test_echo_window():
    c = Clock(); L = A.Link(c)
    assert not L.echo()
    L.talking(True); c.t += 10
    assert L.echo()
    L.talking(False); c.t += 2
    assert L.echo()                                                    # the tail still being transcribed
    c.t += 2
    assert not L.echo()
    L.talking(True); c.t += A.TALK_MAX_S + 1
    assert not L.echo()                                                # Appy never said he stopped


# --------------------------------------------------------------------------- the server's /appy endpoints

import server as sv
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

S = sv.S
START = list(sv.START_POSE)


class _Ser:
    def __init__(self): self.sent = []
    def write(self, b): self.sent.append(b.decode().strip())


class _Page:
    async def send_json(self, m): pass


class _Hear:
    """Hearing without a mic: the real matcher, and the settings the voice code reads."""
    def __init__(self, **kw):
        from hearing import Matcher
        self.s = {"dry_run": False, "mode": "wake", "sounds": False, "wake_word": "dummy", "personality": True,
                  "gesture_size": 1.0, "gesture_speed": 240.0, "dance_clap": True, "pick_confirm": True,
                  "awake_window": 6.0}
        self.s.update(kw); self.gen = 0; self.sounds = []
        self.matcher = Matcher("dummy")
    def sound(self, n): self.sounds.append(n)
    def ptt(self, on): pass
    def keep_awake(self, secs, only=None): pass
    def cancel_pending(self): self.gen += 1
    def status(self): return {"type": "voice"}
    def catalog(self): return []


def _run(scenario, page=True, live=False, limp=0x3F, **hear):
    keep = ("ser", "live", "speed", "clients", "follow", "cur", "tgt", "limp", "pick_task", "voice_task", "gesture",
            "gesture_home", "held", "voice_ask", "engaged", "port", "up_at", "lost_at",
            "tool", "link_err", "voice_again", "voice_again_at", "voice_undo", "voice_undo_at")
    saved = {k: copy.copy(getattr(S, k)) for k in keep}; saved_g = (sv.HEAR, sv.V, sv.APPY)

    async def main():
        sv.HEAR = _Hear(**hear); sv.APPY = A.Link()
        S.ser, S.live, S.speed, S.follow, S.limp = _Ser(), live, 120.0, False, limp
        S.clients = {_Page()} if page else set()
        S.voice_again, S.voice_undo_at = None, float("-inf"); S.voice_undo.clear()
        S.cur, S.tgt, S.pick_task, S.voice_task, S.gesture, S.held, S.voice_ask = list(START), list(START), None, None, None, None, None
        loop = asyncio.create_task(sv.control_loop())
        app = web.Application(); sv.add_appy_routes(app)
        client = TestClient(TestServer(app)); await client.start_server()
        try: await scenario(client)
        finally: await client.close(); loop.cancel()

    try:
        with contextlib.redirect_stdout(io.StringIO()): asyncio.run(main())
    finally:
        for k, v in saved.items(): setattr(S, k, v)
        sv.HEAR, sv.V, sv.APPY = saved_g


async def _get(c, path): r = await c.get(path); assert r.status == 200, (path, r.status); return await r.json()
async def _post(c, path, body=None): r = await c.post(path, json=body or {}); assert r.status == 200, (path, r.status); return await r.json()


async def _done_event(c, job, secs=20.0):
    since, t0 = 0, asyncio.get_running_loop().time()
    while asyncio.get_running_loop().time() - t0 < secs:
        for e in (await _get(c, f"/appy/events?since={since}&mode=banter&wait=1"))["events"]:
            since = max(since, e["seq"])
            if e["kind"] == "done" and e["id"] == job: return e
    raise AssertionError(f"job {job} never finished")


def test_state_shape():
    async def go(c):
        st = await _get(c, "/appy/state")
        for k in ("live", "awake", "arm", "page_open", "busy", "held", "voice_mode", "moving"):
            assert k in st, k
        assert st["live"] is False and st["awake"] is False and st["limp"] is True and st["page_open"] is True
        assert st["arm"] == "sim"
    _run(go)


def test_each_process_has_its_own_boot_id():
    a, b = A.Link(), A.Link()
    assert isinstance(a.boot, str) and a.boot and a.boot != b.boot


def test_events_and_state_carry_the_boot_id():
    async def go(c):
        assert (await _get(c, "/appy/events?since=0&wait=0"))["boot"] == sv.APPY.boot
        assert (await _get(c, "/appy/state"))["boot"] == sv.APPY.boot
    _run(go)


def test_appy_is_never_a_client():
    async def go(c):
        n = len(S.clients)
        await _get(c, "/appy/state"); await _get(c, "/appy/events?since=0&wait=0")
        await _post(c, "/appy/say", {"text": "where are you"})
        assert len(S.clients) == n
    _run(go)
    async def nobody(c):
        r = await _post(c, "/appy/say", {"text": "up"})       # Live on, but no page with a STOP on it: refused
        assert not r["ok"] and "no page" in r["result"], r
    _run(nobody, page=False, live=True, limp=0)


def test_live_off_refuses():
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "up 2 cm"})
        assert not r["ok"] and r["result"] == "refused: Live is off", r
        assert S.tgt == START
        r = await _post(c, "/appy/say", {"text": "where are you"})   # a question still answers
        assert r["ok"] and "tool at" in r["result"], r
        assert S.live is False
    _run(go)


def test_say_needs_a_command():
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "what a lovely day"})
        assert not r["ok"] and r["kind"] == "unknown", r
        r = await _post(c, "/appy/say", {"text": "what a lovely day", "need_wake": True})
        assert not r["ok"] and r["kind"] == "nowake", r            # focus: not addressed to him
    _run(go, live=True, limp=0)


def test_say_step_moves_and_finishes():
    async def go(c):
        z0 = sv.fk(S.tgt, S.cfg)[0][-1][2]
        r = await _post(c, "/appy/say", {"text": "up 2 cm"})
        assert r["ok"] and r["cmd"] == "up" and r["pending"], r          # done once it got there
        e = await _done_event(c, r["id"])
        assert max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 0.8
        assert e["ok"] and "moved" in e["result"], e
        assert abs(sv.fk(S.tgt, S.cfg)[0][-1][2] - z0 - 20) < 1.0
    _run(go, live=True, limp=0)


def test_wake_needs_page():
    async def go(c):
        r = await _post(c, "/appy/wake")
        assert not r["ok"] and "no page" in r["result"], r
        assert S.live is False
    _run(go, page=False)


def test_wake_turns_live_on_goes_home_and_stretches():
    async def go(c):
        S.tgt = list(START); S.tgt[0] = 60.0; S.cur = list(S.tgt)       # wherever it was parked
        r = await _post(c, "/appy/wake")
        assert r["ok"], r
        assert S.live is True
        e = await _done_event(c, r["id"], 30)
        assert e["ok"] and "awake" in e["result"], e
        assert S.limp == 0 and S.tgt[:5] == START[:5], (S.limp, S.tgt)
        assert sv.HEAR.s["personality"]
        assert "R 0" in S.ser.sent
        kinds = [x["kind"] for x in (await _get(c, "/appy/events?since=0&wait=0"))["events"]]
        assert "live" in kinds
    _run(go)


class _Dead:
    """The arm's link once its power is cut: every write fails."""
    def write(self, b): raise TimeoutError(110, "Connection timed out")
    def close(self): pass


def test_wake_refused_while_the_arm_link_is_lost():
    """13 Dec: the arm's power was cut with the app open. Appy's wake turned Live ON with no link, "settled"
    at the perch, stretched against nothing and said awake; life then moved a dead arm. With a real port
    and no link, wake is refused before Live goes on, and so is Live from the page."""
    async def go(c):
        S.port, S.ser, S.limp = "/dev/ttyACM0", None, 0
        seq = (await _get(c, "/appy/state"))["seq"]
        r = await _post(c, "/appy/wake")
        assert r == {"ok": False, "id": None, "pending": False, "result": "refused: the arm isn't connected"}, r
        await asyncio.sleep(0.1)
        assert S.live is False and S.voice_task is None
        st = await _get(c, "/appy/state")
        assert st["arm"] == "lost" and st["live"] is False and st["awake"] is False, st     # never awake while lost
        assert not [x for x in (await _get(c, f"/appy/events?since={seq}&wait=0"))["events"] if x["kind"] == "live"]
        page = next(iter(S.clients))
        await sv.handle(page, {"type": "live", "on": True})          # the page's LIVE: nothing to drive either
        assert S.live is False
        assert any("isn't connected" in e["msg"] for e in sv.LOGQ), "no word on why Live stayed off"
        await sv.handle(page, {"type": "live", "on": False})         # off is always fine
        assert S.live is False
    _run(go)


def test_state_says_how_long_he_and_the_arm_link_have_been_up():
    """For the Lab Hub's DUMMY card: uptime_s (this process), arm_link (usb / wifi / sim / null when lost)
    and arm_up_s (since the link last came up; null when lost or sim)."""
    saved = sv.STARTED
    async def go(c):
        st = await _get(c, "/appy/state")                            # --sim: no port
        assert st["arm_link"] == "sim" and st["arm_up_s"] is None, st
        assert isinstance(st["uptime_s"], int) and 3600 <= st["uptime_s"] < 3700, st
        S.port, S.ser, S.up_at = "/dev/ttyACM0", _Ser(), time.monotonic() - 42.5     # the USB cable, up 42 s
        st = await _get(c, "/appy/state")
        assert st["arm"] == "up" and st["arm_link"] == "usb" and st["arm_up_s"] == 42, st
        S.ser = _Dead(); sv.ser_write(b"GET\n")                    # the link dies
        st = await _get(c, "/appy/state")
        assert st["arm"] == "lost" and st["arm_link"] is None and st["arm_up_s"] is None and S.up_at is None, st
        assert st["uptime_s"] >= 3600, st                           # the server itself is still up
        S.port, S.ser, S.up_at = sv.wifi_url(sv.WIFI_HOST), _Ser(), time.monotonic() - 7
        st = await _get(c, "/appy/state")
        assert st["arm_link"] == "wifi" and st["arm_up_s"] == 7, st
    try:
        sv.STARTED = time.monotonic() - 3600
        _run(go)
    finally: sv.STARTED = saved


def test_a_reconnect_restarts_the_arm_link_clock():
    saved = sv.connect_serial
    async def go(c):
        S.port, S.ser, S.up_at = "/dev/ttyACM0", None, None
        assert (await _get(c, "/appy/state"))["arm_up_s"] is None
        sv.connect_serial = lambda port: (_Ser(), list(START))      # the cable back in, the arm answering
        rc = asyncio.create_task(sv.reconnect_loop())
        try:
            t0 = asyncio.get_running_loop().time()
            while S.ser is None and asyncio.get_running_loop().time() - t0 < 5: await asyncio.sleep(0.05)
        finally: rc.cancel()
        st = await _get(c, "/appy/state")
        assert st["arm"] == "up" and st["arm_link"] == "usb" and st["arm_up_s"] == 0, st
        assert S.up_at is not None and time.monotonic() - S.up_at < 1
    try: _run(go)
    finally: sv.connect_serial = saved


def test_the_arm_link_changing_is_an_event():
    """Appy re-reads /appy/state on news: the link going, coming back or moving between USB and WiFi is an
    "arm" event with the new arm_link. Nothing changing (or the first look) sends none."""
    async def arms(c, n):
        t0 = asyncio.get_running_loop().time()
        while asyncio.get_running_loop().time() - t0 < 5:
            got = [x["link"] for x in (await _get(c, "/appy/events?since=0&wait=0"))["events"] if x["kind"] == "arm"]
            if len(got) >= n: return got
            await asyncio.sleep(0.02)
        return got
    async def go(c):
        await asyncio.sleep(0.1)
        assert await arms(c, 1) == [], "the first look is no news"           # sim at the start
        S.port, S.ser = "/dev/ttyACM0", _Ser()                               # the cable
        assert await arms(c, 1) == ["usb"]
        await asyncio.sleep(0.1); assert await arms(c, 2) == ["usb"], "nothing changed: no event"
        S.ser = _Dead(); sv.ser_write(b"GET\n")                              # the link dies
        assert await arms(c, 2) == ["usb", None]
        assert (await _get(c, "/appy/state"))["arm_link"] is None
        S.ser = _Ser()                                                       # what reconnect_loop does
        assert await arms(c, 3) == ["usb", None, "usb"]
        S.port = sv.wifi_url(sv.WIFI_HOST)                                   # over WiFi now
        assert await arms(c, 4) == ["usb", None, "usb", "wifi"]
        S.port, S.ser = None, None                                           # (and back to no arm)
        assert await arms(c, 5) == ["usb", None, "usb", "wifi", "sim"]
    _run(go)


async def _seen_live():
    """Until the control loop has seen Live as it is now (appy_live_tick, once a tick)."""
    t0 = asyncio.get_running_loop().time()
    while sv.APPY.live_was != S.live and asyncio.get_running_loop().time() - t0 < 5: await asyncio.sleep(0.01)
    assert sv.APPY.live_was == S.live, "the control loop never saw Live change"


def test_live_off_says_why_when_the_arm_link_was_lost():
    """Appy tells Tudor once when the link took Live down (the server never turns it back on), and says nothing
    when Live was switched off by hand: the off event carries why="link_lost" only for the first."""
    async def go(c):
        page = next(iter(S.clients))
        await _seen_live()
        seq = (await _get(c, "/appy/state"))["seq"]
        async def lives():
            return [(x["on"], x.get("why")) for x in (await _get(c, f"/appy/events?since={seq}&wait=0"))["events"]
                    if x["kind"] == "live"]
        await sv.handle(page, {"type": "live", "on": False}); await _seen_live()     # by hand: no why
        await sv.handle(page, {"type": "live", "on": True}); await _seen_live()
        S.port = "/dev/ttyACM0"; S.ser = _Dead(); sv.ser_write(b"GET\n")             # the link dies
        assert S.live is False; await _seen_live()
        assert await lives() == [(False, None), (True, None), (False, "link_lost")], await lives()
        S.ser = _Ser(); await sv.handle(page, {"type": "live", "on": True}); await _seen_live()
        await sv.handle(page, {"type": "live", "on": False}); await _seen_live()     # a later off by hand doesn't inherit it
        assert (await lives())[-1] == (False, None), await lives()
    _run(go, live=True, limp=0)


def test_debug_no_limits_from_the_page_and_what_appy_sees():
    """Debug "No limits": the page only (no /appy route turns it on), in memory only, so a restart has it off.
    /appy/state says whether it is on. There is no hand check to turn off (life never needs the camera)."""
    async def go(c):
        page = next(iter(S.clients))
        st = await _get(c, "/appy/state")
        assert st["debug"] is False and "hand_check" not in st, st
        sv.life_hush(); now = time.time()
        assert sv.life_hushed(now) == "you touched the controls"
        await sv.handle(page, {"type": "debug", "timing": True})
        assert S.debug_timing and S.manual_at <= now, "the switch itself is not a touch on the controls"
        assert sv.life_hushed(now) == ""                                  # the hush is gone
        assert sv.life_ctx("").no_gaps is True
        st = await _get(c, "/appy/state")
        assert st["debug"] is True, st
        assert any("No limits ON" in e["msg"] for e in sv.LOGQ)
        await sv.handle(page, {"type": "debug", "timing": False})       # off: every limit back
        assert not S.debug_timing and sv.life_ctx("").no_gaps is False
        assert sv.life_hushed(now) == "you touched the controls"
        assert (await _get(c, "/appy/state"))["debug"] is False
    _run(go, live=True, limp=0)


def test_wake_fails_if_the_arm_link_drops_part_way():
    """The link going while he gets up (on the way to the perch, or mid-stretch) is never "awake"."""
    for stage in ("perch", "stretch"):
        async def go(c, stage=stage):
            S.port = "/dev/ttyACM0"
            S.tgt = list(START); S.tgt[0] = 40.0; S.cur = list(S.tgt)
            r = await _post(c, "/appy/wake")
            assert r["ok"] and r["pending"], r
            if stage == "perch": await asyncio.sleep(0.2)
            else:
                t0 = asyncio.get_running_loop().time()
                while S.gesture is None and asyncio.get_running_loop().time() - t0 < 20: await asyncio.sleep(0.02)
                assert S.gesture is not None, "the stretch never started"
            S.ser = _Dead()
            e = await _done_event(c, r["id"], 30)
            assert not e["ok"] and e["result"] == "the arm link was lost while waking up", (stage, e)
            st = await _get(c, "/appy/state")
            assert st["live"] is False and st["arm"] == "lost" and st["awake"] is False, st
        _run(go)


def test_wake_refused_while_holding_something():
    async def go(c):
        S.held = {"x": 200.0, "y": 0.0, "name": "pliers"}
        r = await _post(c, "/appy/wake")
        assert not r["ok"] and r["id"] is None and r["result"] == "refused: holding pliers", r
        assert S.live is False and S.tgt == START
        S.held = {"x": 200.0, "y": 0.0, "name": ""}
        r = await _post(c, "/appy/wake")
        assert not r["ok"] and r["result"] == "refused: holding something", r
    _run(go)


def test_stop_always_works():
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "right 5 cm"})
        assert r["ok"], r
        await asyncio.sleep(0.05)
        r = await _post(c, "/appy/stop")
        assert r["ok"]
        await asyncio.sleep(0.05)
        assert S.tgt[:5] == S.cur[:5] or max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 1.5
    _run(go, live=True, limp=0)
    async def off(c):
        assert (await _post(c, "/appy/stop"))["ok"]                  # Live off, no page: still answers
    _run(off, page=False)


def test_sleep_parks_and_goes_limp():
    async def go(c):
        r = await _post(c, "/appy/sleep")
        assert r["ok"], r
        e = await _done_event(c, r["id"], 40)
        assert e["ok"] and S.limp == 0x3F, (e, S.limp)
        assert (await _get(c, "/appy/state"))["awake"] is False
    _run(go, live=True, limp=0)


def test_a_relax_waits_for_the_last_fraction_of_a_degree():
    # settle() calls < 0.8 degrees "there": going limp then, the control loop's last easing steps
    # moved a joint by more than the firmware's "moved: wake it" threshold, and one joint woke up
    # again a tick later (caught in Appy's end-to-end test: limp, then a joint engaged, power left on)
    async def go(c):
        real = sv.park
        async def almost():                                            # the fold ends 0.6 degrees short
            rest = sv.rest_servos()[0]
            S.tgt[:4] = list(rest); S.cur[:4] = list(rest); S.cur[1] = rest[1] + 0.6
            return True
        sv.park = almost
        try: await sv.voice_relax(appy=True)
        finally: sv.park = real
        await asyncio.sleep(0.5)
        assert S.limp == 0x3F, f"a joint woke up again after the relax: {S.limp:#x}"
    _run(go, live=True, limp=0)


def test_live_off_by_hand_is_an_event_and_locks_appy_out():
    async def go(c):
        await asyncio.sleep(0.1)                                     # the control loop has seen Live on
        await sv.handle(_Page(), {"type": "live", "on": False})
        await asyncio.sleep(0.1)                                     # the control loop notices
        ev = [e for e in (await _get(c, "/appy/events?since=0&wait=0"))["events"] if e["kind"] == "live"]
        assert ev and ev[-1]["on"] is False
        r = await _post(c, "/appy/say", {"text": "up"})
        assert r["result"] == "refused: Live is off"
    _run(go, live=True, limp=0)


def test_a_pick_from_appy_skips_the_yes():
    asked = []
    async def go(c):
        class _V:
            track = [1, 2, 3]; detect_on = True; s = {"hover": 60, "pick_pitch": -90}
            def pose_health(self): return True, ""
            def best_target(self): return {"name": "pliers", "conf": 0.9, "x": 250.0, "y": 0.0, "closing": 0.0}
            def table_z(self, x, y): return 5.0
        sv.V = _V()
        real_ask, real_start = sv.voice_ask, sv.start_pick
        async def ask(what): asked.append(what); return False
        sv.voice_ask = ask
        def fake_pick(x, y, closing, name="", bring=False): S.held = {"x": x, "y": y, "name": name}; return True
        sv.start_pick = fake_pick
        try:
            r = await _post(c, "/appy/say", {"text": "pick up the pliers"})
            assert r["ok"] and r["cmd"] == "pick", r
            e = await _done_event(c, r["id"], 15)
            assert e["ok"], e
        finally: sv.voice_ask, sv.start_pick = real_ask, real_start
        assert asked == []
    _run(go, live=True, limp=0)


def test_the_ear_forwards_in_banter_and_acts_on_stop():
    async def go(c):
        sv.APPY.seen("banter")
        await sv.voice_event({"kind": "command", "cmd": "up", "say": "up", "text": "Dummy, up.", "wake": True, "gen": 0, "source": "vad"})
        assert S.tgt == START                                         # not acted on: Appy decides
        heard = [e for e in (await _get(c, "/appy/events?since=0&wait=0&mode=banter"))["events"] if e["kind"] == "heard"]
        assert heard and heard[-1]["text"] == "Dummy, up.", heard
        await sv.voice_event({"kind": "command", "cmd": "stop", "say": "stop", "text": "Dummy stop", "wake": True, "gen": 0, "source": "vad"})
        assert not [e for e in (await _get(c, f"/appy/events?since={heard[-1]['seq']}&wait=0"))["events"] if e["kind"] == "heard"]
    _run(go, live=True, limp=0)


def test_the_ear_acts_on_its_name_in_focus_and_both_ears_move_once():
    async def go(c):
        sv.APPY.seen("focus")
        z0 = sv.fk(S.tgt, S.cfg)[0][-1][2]
        await sv.voice_event({"kind": "command", "cmd": "up", "say": "up", "text": "Dummy, up.", "wake": True, "gen": 0, "source": "vad"})
        await asyncio.sleep(0.05)
        r = await _post(c, "/appy/say", {"text": "Dummy, up.", "need_wake": True})    # Appy's mic heard it too
        assert not r["ok"] and "both" in r["result"], r
        assert abs(sv.fk(S.tgt, S.cfg)[0][-1][2] - z0 - 20) < 1.0                     # one step, not two
    _run(go, live=True, limp=0)


def test_an_unmatched_phrase_with_an_intent_reaches_the_personality_hook():
    got = []
    async def go(c):
        async def hook(text, intent, m): got.append((text, intent, m["kind"])); return "turned his back on Appy", True
        sv.APPY_ON_UNMATCHED = hook
        try:
            r = await _post(c, "/appy/say", {"text": "you golden retriever", "intent": "appy_tease"})
            assert r["ok"] and r["result"] == "turned his back on Appy", r
            r = await _post(c, "/appy/say", {"text": "you golden retriever"})          # Tudor's ask: no hook
            assert not r["ok"] and r["kind"] == "unknown", r
        finally: sv.APPY_ON_UNMATCHED = None
        assert got == [("you golden retriever", "appy_tease", "unknown")]
    _run(go, live=True, limp=0)


def test_the_intent_reaches_voice_act():
    seen = []
    async def go(c):
        real = sv.voice_act
        async def spy(cmd, say, arg=None, ev=None): seen.append(ev.get("intent")); return await real(cmd, say, arg, ev)
        sv.voice_act = spy
        try: await _post(c, "/appy/say", {"text": "Dummy, wave", "intent": "appy_own"})
        finally: sv.voice_act = real
        assert seen == ["appy_own"]
    _run(go, live=True, limp=0)


def test_a_stopped_step_is_reported_stopped_not_done():
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "right 5 cm"})
        assert r["ok"] and r["pending"], r
        await asyncio.sleep(0.05)
        await _post(c, "/appy/stop")
        e = await _done_event(c, r["id"])
        assert not e["ok"] and "stopped" in e["result"], e
    _run(go, live=True, limp=0)


def test_dry_run_is_not_done():
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "up 2 cm"})
        assert not r["ok"] and "dry run" in r["result"], r
    _run(go, live=True, limp=0, dry_run=True)


def test_the_ear_ignores_appys_voice_but_not_a_stop():
    async def go(c):
        sv.APPY.seen("focus")
        assert (await _post(c, "/appy/talking", {"on": True}))["ok"]
        await sv.voice_event({"kind": "command", "cmd": "up", "say": "up", "text": "Dummy, up.", "wake": True, "gen": 0, "source": "vad"})
        await asyncio.sleep(0.05)
        assert S.tgt == START                                         # Appy said it: not an order
        S.tgt[0] += 10
        await sv.voice_event({"kind": "command", "cmd": "stop", "say": "stop", "text": "Dummy stop", "wake": True, "gen": 0, "source": "vad"})
        assert S.tgt[:5] == S.cur[:5]                                 # a stop still acts
        await _post(c, "/appy/talking", {"on": False})
    _run(go, live=True, limp=0)


def test_presence_is_stored_and_handed_to_the_hook():
    got = []
    async def go(c):
        async def hook(body): got.append(body)
        sv.APPY_ON_PRESENCE = hook
        try:
            r = await _post(c, "/appy/presence", {"place": "workbench", "first_today": True, "away_s": 3600.5, "t": 1765540000.0})
            assert r == {"ok": True}, r
        finally: sv.APPY_ON_PRESENCE = None
        body, at = sv.APPY.presence()
        assert body == {"place": "workbench", "first_today": True, "away_s": 3600.5, "t": 1765540000.0}, body
        assert at is not None and got == [body]
        await _post(c, "/appy/presence", {"place": "out"})            # no hook: still stored
        assert sv.APPY.presence()[0]["place"] == "out" and sv.APPY.presence()[0]["away_s"] is None
    _run(go)
    assert len(got) == 1


def test_presence_rejects_a_bad_place_and_other_computers():
    async def go(c):
        r = await c.post("/appy/presence", json={"place": "bench"})
        assert r.status == 400
        assert sv.APPY.presence() == (None, None)
        far = type("R", (), {"remote": "10.0.0.7"})()                  # another computer on the network
        assert (await sv.appy_presence(far)).status == 403
        assert sv.APPY.presence() == (None, None)
    _run(go)
    L = A.Link(Clock()); assert L.presence() == (None, None)


def test_appys_own_words_are_never_orders_and_its_own_orders_only_gestures():
    got = []
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "Dummy, pick up the pliers, you puppy", "intent": "appy_tease"})
        assert not r["ok"] and "not an order" in r["result"], r
        r = await _post(c, "/appy/say", {"text": "Dummy, up 5 cm", "intent": "appy_own"})
        assert not r["ok"] and "gestures" in r["result"], r
        assert S.tgt == START and S.pick_task is None                  # nothing moved
        r = await _post(c, "/appy/say", {"text": "Dummy, wave", "intent": "appy_own"})
        assert r["cmd"] == "hello" and not r["ok"] and r["result"].endswith("life is off"), r   # Appy's own ideas need life on
        assert S.tgt == START and S.voice_task is None
        r = await _post(c, "/appy/say", {"text": "Dummy, wave"})                     # Tudor's ask, relayed: as before
        assert r["ok"] and r["cmd"] == "hello", r
        async def hook(text, intent, m): got.append((intent, m["kind"], m.get("refused_cmd"))); return "rolled his eyes", True
        sv.APPY_ON_UNMATCHED = hook
        try:
            r = await _post(c, "/appy/say", {"text": "Dummy, put it down", "intent": "appy_praise"})
            assert r["ok"] and r["result"] == "rolled his eyes", r     # the personality answers instead
        finally: sv.APPY_ON_UNMATCHED = None
        r = await _post(c, "/appy/say", {"text": "Dummy, stop", "intent": "appy_tease"})
        assert r["ok"] and r["cmd"] == "stop", r                       # a stop is always a stop
    _run(go, live=True, limp=0)
    assert got and got[0][0] == "appy_praise" and got[0][1] == "unknown", got


def test_a_line_about_him_is_talk_never_an_order():
    """appy_about: Appy talking about DUMMY. Even with a command phrase in it, it is never acted on."""
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "Dummy could pick up the pliers", "intent": "appy_about"})
        assert r["cmd"] == "pick", r                                   # it did read as a command...
        assert not r["ok"] and "not an order" in r["result"], r       # ...and it is not one
        r = await _post(c, "/appy/say", {"text": "Dummy could pick up the pliers if he tried", "intent": "appy_about"})
        assert not r["ok"] and r["kind"] == "unknown", r
        assert S.tgt == START and S.pick_task is None and S.held is None
    _run(go, live=True, limp=0)


def test_an_unknown_intent_is_talk_never_an_order():
    """Fail-closed: an intent outside tudor_asked, appy_own and Appy's talk (a typo, a newer Appy) is talk."""
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "Dummy, wave", "intent": "appy_owm"})
        assert r["cmd"] == "hello" and not r["ok"] and "not an order" in r["result"], r
        r = await _post(c, "/appy/say", {"text": "Dummy could pick up the pliers", "intent": "appy_abuot"})
        assert r["cmd"] == "pick" and not r["ok"] and "not an order" in r["result"], r
        assert S.tgt == START and S.voice_task is None and S.pick_task is None
    _run(go, live=True, limp=0)


def _ear(cmd=None, text=None, kind="command", source="vad", **kw):
    """What DUMMY's own Hearing hands to voice_event."""
    ev = {"kind": kind, "text": text or f"Dummy, {cmd}", "wake": True, "gen": sv.HEAR.gen, "source": source, **kw}
    if cmd: ev.update(cmd=cmd, say=cmd)
    return ev


def test_the_poll_says_whether_appys_ear_works():
    async def go(c):
        assert (await _get(c, "/appy/state"))["follow_up"] is True
        await _get(c, "/appy/events?since=0&mode=focus&wait=0&ear=1"); assert sv.APPY.ear is True
        await _get(c, "/appy/events?since=0&mode=focus&wait=0"); assert sv.APPY.ear is False
        await _get(c, "/appy/events?since=0&mode=focus&wait=0&ear=1")
        await _get(c, "/appy/events?since=0&mode=focus&wait=0&ear=0"); assert sv.APPY.ear is False
        old = asyncio.create_task(_get(c, f"/appy/events?since={sv.APPY.seq}&mode=focus&wait=0.5&ear=1"))
        await asyncio.sleep(0.1)
        await _get(c, "/appy/events?since=0&mode=focus&wait=0")         # unplugged while an older poll still waits
        await old; assert sv.APPY.ear is False                          # its end doesn't bring the ear back
    _run(go)


def test_with_appys_ear_his_own_ear_only_stops():
    async def go(c):
        for mode in ("banter", "focus"):
            sv.APPY.seen(mode, ear=True); sv.VOICEQ.clear(); seq = sv.APPY.seq
            evs = [_ear("up"), _ear("praise", "Dummy, good boy"), _ear(kind="wake", text="Dummy"),
                   _ear(kind="unknown", text="Dummy, blah blah", words=2), _ear(kind="nowake", text="nice weather", wake=False)]
            for ev in evs:
                await sv.voice_event(ev)
                assert ev["result"] == "left to Appy's ear" and ev["ok"] is True, ev
            assert list(sv.VOICEQ) == evs                               # still in the Heard list
            await asyncio.sleep(0.05)
            assert S.tgt == START and S.voice_task is None and sv.HEAR.sounds == [], sv.HEAR.sounds
            assert not [e for e in sv.APPY.events_since(seq) if e["kind"] == "heard"]
            S.tgt[0] += 10
            await sv.voice_event(_ear("stop"))
            assert S.tgt[:5] == S.cur[:5]; S.cur, S.tgt = list(START), list(START); sv.HEAR.sounds.clear()
    _run(go, live=True, limp=0)


def test_with_appys_ear_push_to_talk_still_acts_and_gone_appy_gives_his_ear_back():
    async def go(c):
        sv.APPY.seen("focus", ear=True)
        ev = _ear("up", source="ptt"); await sv.voice_event(ev)
        assert ev["ok"] and S.tgt != START, ev
        S.cur, S.tgt = list(START), list(START)
        sv.APPY.last_seen -= A.APPY_ALIVE_S + 1                         # Appy quit, his ear flag still set
        ev = _ear("down"); await sv.voice_event(ev)
        assert ev["ok"] and S.tgt != START, ev
    _run(go, live=True, limp=0)


def test_with_appys_ear_good_boy_feeds_his_mood_only_through_appy():
    import life
    async def go(c):
        saved = (sv.LIFE, sv.life_save); fed = []
        sv.LIFE = life.Life(); sv.life_save = lambda: None
        sv.LIFE.mood.feed = lambda *a, **k: fed.append(a)
        try:
            for mode in ("banter", "focus"):
                sv.APPY.seen(mode, ear=True); await sv.voice_event(_ear("praise", "Dummy, good boy"))
            assert fed == []
        finally: sv.LIFE, sv.life_save = saved
    _run(go, live=True, limp=0)


def test_hearing_is_silent_on_what_it_leaves_to_appy():
    """Hearing chimes on the name, and on a short unknown phrase, before voice_event runs."""
    import numpy as np, hearing as H
    heard, beeps, leave = [], [], [True]
    h = H.Hearing({"mode": "wake"}, lambda *a: None, heard.append, lambda s: None, leaves=lambda ev: leave[0])
    h.ok = False; h.sound = lambda n, *a: beeps.append(n)
    def say(text):
        h._asr = lambda audio, hot: (text, 0.01, 0.0)
        h._handle(H.Utterance(np.zeros(H.SR, np.float32), 1.0, "vad", -20.0, time.time(), h.gen))
    say("Dummy"); say("Dummy, blah blah")
    assert [e["kind"] for e in heard] == ["wake", "unknown"] and beeps == [] and h.awake_until == 0.0, (heard, beeps)
    h.keep_awake(5.0, {"stop"}); until = h.awake_until; say("Dummy, up")
    assert h.awake_until == until                                       # nor does it close an open window
    leave[0] = False; say("Dummy"); say("Dummy, blah blah")
    assert beeps == ["wake", "huh"], beeps


def test_with_appys_ear_an_unnamed_stop_he_hears_still_stops():
    """Appy's mic may have missed it. The real Hearing, asking the real server what to leave."""
    import numpy as np, hearing as H
    async def go(c):
        heard = []
        h = H.Hearing({"mode": "wake"}, lambda *a: None, heard.append, lambda s: None, leaves=sv.voice_leaves)
        h.ok = False; h.sound = lambda n, *a: None
        async def say(text):
            h._asr = lambda audio, hot: (text, 0.01, 0.0); heard.clear()
            h._handle(H.Utterance(np.zeros(H.SR, np.float32), 1.0, "vad", -20.0, time.time(), h.gen))
            S.cur, S.tgt = list(START), list(START); S.tgt[0] += 10
            await sv.voice_event(heard[0]); return heard[0], S.tgt[:5] == S.cur[:5]
        for mode in ("banter", "focus"):
            for talking in (False, True):
                sv.APPY.seen(mode, ear=True); sv.APPY.talking(talking); seq = sv.APPY.seq
                for text in ("Stop!", "stop", "Stop, stop!", "stop stop stop", "No, stop!", "Oh stop", "stop moving",
                             "Stop the arm", "Dummy, stop stop!", "Stop Dummy"):
                    ev, stopped = await say(text)
                    assert stopped and ev["cmd"] == "stop" and ev["result"] == "stopped", (mode, talking, ev)
                for text in ("Stop the music.", "don't stop", "up", "nice weather", "Fifi, stop", "Appy, stop talking"):
                    ev, stopped = await say(text)
                    assert not stopped and ev["kind"] == "nowake" and ev.get("cmd") is None, (mode, talking, ev)
                assert not [e for e in sv.APPY.events_since(seq) if e["kind"] == "heard"]
        sv.APPY.seen("banter", ear=True); h.keep_awake(5.0, {"confirm", "cancel"})
        assert (await say("stop"))[1]                                   # whatever an open window takes
        sv.APPY.talking(False); sv.APPY.talk_end = float("-inf"); sv.APPY.seen("focus"); h.keep_awake(0)
        ev, stopped = await say("stop")                                 # Appy has no ear: his to decide, as ever
        assert not stopped and ev["result"] == "passed to Appy", ev
    _run(go, live=True, limp=0)


def test_a_stop_appy_didnt_send_is_told_to_him():
    """So a request already with him doesn't move the arm after it. His own he has dated himself."""
    import numpy as np, hearing as H
    async def go(c):
        def told(seq): return [(e["by"], e.get("ago")) for e in sv.APPY.events_since(seq) if e["kind"] == "stopped"]
        page = _Page(); S.clients.add(page)
        for mode, ear in (("banter", True), ("focus", True), ("banter", False), ("focus", False)):
            sv.APPY.seen(mode, ear=ear); seq = sv.APPY.seq
            await sv.voice_event(_ear("stop", began=time.time() - 2.5))
            (by, ago), = told(seq); assert by == "dummy" and 2.4 <= ago <= 3.5, (by, ago)
            seq = sv.APPY.seq; await sv.voice_event(_ear("stop")); assert told(seq) == [("dummy", 0.0)]
            seq = sv.APPY.seq; await sv.handle(page, {"type": "stop"}); assert told(seq) == [("page", 0.0)]
            seq = sv.APPY.seq; await _post(c, "/appy/stop"); assert [by for by, _ in told(seq)] == ["appy"]
            seq = sv.APPY.seq; await _post(c, "/appy/say", {"text": "stop"}); assert told(seq) == []
            seq = sv.APPY.seq; await sv.voice_event(_ear("up")); assert told(seq) == []
        heard = []                                                      # the real Hearing says when he began
        h = H.Hearing({"mode": "wake"}, lambda *a: None, heard.append, lambda s: None)
        h.ok = False; h.sound = lambda n, *a: None; h._asr = lambda audio, hot: ("Dummy, stop", 0.01, 0.0); t = time.time()
        h._handle(H.Utterance(np.zeros(2 * H.SR, np.float32), 1.0, "vad", -20.0, t - 1.0, h.gen))
        assert abs(heard[0]["began"] - (t - 3.0)) < 0.05, heard
    _run(go, live=True, limp=0)


def test_the_server_tells_hearing_what_to_leave():
    async def go(c):
        bare = _ear(kind="wake", text="Dummy")
        sv.APPY.seen("focus"); assert not sv.voice_leaves(bare)
        sv.APPY.seen("focus", ear=True); assert sv.voice_leaves(bare)
        assert not sv.voice_leaves(_ear("stop")) and not sv.voice_leaves({**bare, "source": "ptt"})
        sv.APPY.last_seen -= A.APPY_ALIVE_S + 1; assert not sv.voice_leaves(bare)
    _run(go)


def test_the_page_doesnt_say_he_listens_after_a_name_left_to_appy():
    """voice_panel.js line(), run by node (skipped without it)."""
    import pathlib, re, shutil, subprocess
    if shutil.which("node") is None: print("        (skipped: no node)"); return
    js = (pathlib.Path(sv.__file__).parent / "voice_panel.js").read_text()
    fn = re.search(r"\n  function line\(ev\) \{.*?\n  \}\n", js, re.S).group(0)
    async def go(c):
        bare = _ear(kind="wake", text="Dummy")
        sv.APPY.seen("focus", ear=True); left = dict(bare); await sv.voice_event(left)
        evs = [left, bare, {**bare, "result": "nodded", "ok": True}]
        out = subprocess.run(["node", "-e", "var A = {RARR: '>'}; function q(w) { return w; } function wakeWord() { return 'Dummy'; }"
                              + fn + f"console.log(JSON.stringify({json.dumps(evs)}.map(line)))"], capture_output=True, text=True, check=True)
        got.extend(json.loads(out.stdout))
    got = []; _run(go, live=True, limp=0)
    assert got == [["a", "Dummy > left to Appy's ear"], ["a", "Dummy > listening for the command"],
                   ["a", "Dummy > listening for the command \u00b7 nodded"]], got


def _stepped(ago=0.0):
    """As after a spoken step `ago` seconds ago."""
    S.voice_again, S.voice_again_at = ("up", None), time.monotonic() - ago


def test_a_follow_up_counts_only_soon_after_a_step():
    async def go(c):
        say = lambda text: _post(c, "/appy/say", {"text": text, "need_wake": False, "follow_up": True})
        r = await _post(c, "/appy/say", {"text": "Dummy, wave", "need_wake": True}); assert r["ok"], r
        sv.voice_cancel(); await asyncio.sleep(0.05); S.cur, S.tgt = list(START), list(START); sv.HEAR.sounds.clear()
        for text in ("Right.", "a bit more", "undo", "faster"):         # talk after a wave: no step to go on from
            r = await say(text); assert r["ok"] is False and r["id"] is None and r["result"], (text, r)
        _stepped(sv.AGAIN_S + 1)
        for text in ("Right.", "a bit more", "undo"):
            r = await say(text); assert r["ok"] is False and r["id"] is None, (text, r)
        assert S.tgt == START and S.speed == 120.0 and sv.HEAR.sounds == [], (S.tgt, sv.HEAR.sounds)
        r = await say("stop"); assert r["ok"] and r["cmd"] == "stop", r  # a stop always counts
        _stepped(sv.AGAIN_S - 1)
        r = await say("Right."); assert r["ok"] and r["cmd"] == "right" and S.tgt != START, r
        assert time.monotonic() - S.voice_again_at < 1                  # and is a step to go on from itself
        S.voice_again_at -= sv.AGAIN_S - 1
        r = await say("a bit more"); assert r["ok"] and time.monotonic() - S.voice_again_at < 1, r
        S.voice_again_at -= sv.AGAIN_S - 1; at = S.voice_again_at
        r = await say("faster"); assert r["ok"] and S.voice_again_at == at, r
    _run(go, live=True, limp=0)


def test_undo_without_his_name_takes_back_point_down_and_straighten_too():
    async def go(c):
        def down(*a, **k): S.tgt[3] += 10; return True                  # straight down is in reach of few poses
        sv.move_tip = down
        S.tgt[4] += 20; S.cur = list(S.tgt)
        say = lambda text: _post(c, "/appy/say", {"text": text, "need_wake": False, "follow_up": True})
        for line in ("Dummy, straighten", "Dummy, point down"):
            before = list(S.tgt)
            r = await _post(c, "/appy/say", {"text": line, "need_wake": True}); assert r["ok"] and S.tgt != before, r
            for text in ("a bit more", "right", "faster"):              # nothing to repeat or go on from
                r = await say(text); assert not r["ok"], (line, text, r)
            S.voice_undo_at -= sv.AGAIN_S + 1; r = await say("undo"); assert not r["ok"], r
            S.voice_undo_at += sv.AGAIN_S + 1; r = await say("undo")
            assert r["ok"] and S.tgt[:5] == before[:5], (line, r)
            await _done_event(c, r["id"])
            S.voice_undo_at = float("-inf")
    saved = sv.move_tip
    try: _run(go, live=True, limp=0)
    finally: sv.move_tip = saved


def test_a_step_that_failed_opens_nothing():
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "Dummy, up", "need_wake": True}); assert not r["ok"], r   # relaxed
        S.limp = 0
        r = await _post(c, "/appy/say", {"text": "up", "follow_up": True}); assert not r["ok"] and S.tgt == START, r
    _run(go, live=True, limp=0x3F)


def test_again_repeats_only_a_recent_step_with_his_name_too():
    async def go(c):
        _stepped(sv.AGAIN_S + 1)
        r = await _post(c, "/appy/say", {"text": "Dummy, again", "need_wake": True})
        assert not r["ok"] and r["result"] == "nothing to repeat" and S.tgt == START, r
        ev = _ear("again", "Dummy, again"); await sv.voice_event(ev)
        assert not ev["ok"] and S.tgt == START, ev
        _stepped(sv.AGAIN_S - 1)
        r = await _post(c, "/appy/say", {"text": "Dummy, once more", "need_wake": True})
        assert r["ok"] and S.tgt != START, r
    _run(go, live=True, limp=0)


def test_a_follow_up_takes_only_steps():
    async def go(c):
        _stepped()
        say = lambda text: _post(c, "/appy/say", {"text": text, "need_wake": False, "follow_up": True})
        for text in ("wave", "pick up the pen", "relax", "yes", "blah blah", "up a bit more", "Dummy", ""):
            r = await say(text)
            assert r["ok"] is False and r["id"] is None and r["pending"] is False and r["result"], (text, r)
            await asyncio.sleep(0.02)
            assert S.tgt == START and S.voice_task is None and S.pick_task is None, text
        assert sv.HEAR.sounds == [], sv.HEAR.sounds
        r = await say("a bit more up")
        assert r["ok"] and r["cmd"] == "up" and S.tgt != START, r
        r = await say("stop"); assert r["ok"] and r["cmd"] == "stop", r
    _run(go, live=True, limp=0)


def test_a_bit_more_as_a_follow_up_repeats_the_last_step():
    async def go(c):
        S.voice_again = None
        more = lambda: _post(c, "/appy/say", {"text": "A bit more.", "need_wake": False, "follow_up": True})
        r = await more()
        assert r["ok"] is False and r["cmd"] == "again" and S.tgt == START, r
        r = await _post(c, "/appy/say", {"text": "Dummy, turn left", "need_wake": True}); assert r["ok"], r
        await _done_event(c, r["id"]); one = S.tgt[0] - START[0]; assert abs(one) > 1
        r = await more(); assert r["ok"] and r["cmd"] == "again", r
        assert abs(S.tgt[0] - START[0] - 2 * one) < 0.5, (S.tgt, one)     # the same step once more
    saved = S.voice_again
    try: _run(go, live=True, limp=0)
    finally: S.voice_again = saved


def test_a_follow_up_keeps_the_other_gates():
    async def go(c):
        _stepped()
        r = await _post(c, "/appy/say", {"text": "up", "follow_up": True})
        assert r["ok"] is False and "Live is off" in r["result"] and S.tgt == START, r
    _run(go, limp=0)
    async def dry(c):
        _stepped()
        r = await _post(c, "/appy/say", {"text": "up", "follow_up": True})
        assert r["ok"] is False and "dry run" in r["result"] and S.tgt == START, r
    _run(dry, live=True, limp=0, dry_run=True)


def test_a_follow_up_leaves_a_waiting_pick_alone_unless_it_is_a_step():
    """"wave" out of the blue is refused before voice_act, so it is no "no" to "shall I pick it up?"."""
    async def go(c):
        fut = asyncio.get_running_loop().create_future()
        S.voice_ask = {"what": "pen", "until": time.time() + 8, "fut": fut}
        await _post(c, "/appy/say", {"text": "wave", "follow_up": True}); assert not fut.done()
        _stepped()
        await _post(c, "/appy/say", {"text": "up", "follow_up": True}); assert fut.done() and fut.result() is False
    _run(go, live=True, limp=0)


def test_a_follow_up_and_his_own_ear_move_once():
    async def go(c):
        for own_first in (True, False):
            sv.APPY = A.Link(); sv.APPY.seen("focus"); S.cur, S.tgt = list(START), list(START); _stepped()
            own = lambda: sv.voice_event(_ear("up", "up", wake=False))
            appy = lambda: _post(c, "/appy/say", {"text": "up", "need_wake": False, "follow_up": True})
            await (own() if own_first else appy()); once = list(S.tgt); assert once != START
            r = await (appy() if own_first else own())
            assert S.tgt == once and (not own_first or "both ears" in r["result"]), r
    _run(go, live=True, limp=0)


def test_without_follow_up_a_relay_takes_every_command():
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "wave", "need_wake": False})
        assert r["ok"] and r["cmd"] == "hello", r
    _run(go, live=True, limp=0)


def test_his_bare_name_from_appy_nods():
    async def go(c):
        r = await _post(c, "/appy/say", {"text": "Dummy", "need_wake": True, "intent": "tudor_asked"})
        assert r["ok"] is True and r["kind"] == "wake" and "nod" in r["result"], r
        assert S.voice_task is not None and not S.voice_task.done()
        r = await _post(c, "/appy/say", {"text": "Dummy", "need_wake": True})
        assert r["ok"] is False and "busy" in r["result"], r            # never over a running gesture
    _run(go, live=True, limp=0)
    async def huh(c):
        for text in ("Dummy, that's a really funny name for a robot", "nice weather"):
            r = await _post(c, "/appy/say", {"text": text, "need_wake": True}); assert not r["ok"] and S.voice_task is None, r
        r = await _post(c, "/appy/say", {"text": "Dummy, blah blah", "need_wake": True, "intent": "appy_about"})
        assert not r["ok"] and S.voice_task is None, r                  # Appy's own words: no answer from here
        r = await _post(c, "/appy/say", {"text": "Dummy, blah blah", "need_wake": True})
        assert r["ok"] is True and r["kind"] == "unknown" and S.voice_task is not None, r
    _run(huh, live=True, limp=0)


def test_his_bare_name_from_appy_goes_through_the_gates():
    async def refused(c):
        r = await _post(c, "/appy/say", {"text": "Dummy", "need_wake": True})
        assert r["ok"] is False and r["result"] and S.voice_task is None and S.tgt == START, r
    _run(refused, limp=0)                                               # Live off
    _run(refused, live=True, limp=0, page=False)
    _run(refused, live=True, limp=0, personality=False)
    _run(refused, live=True, limp=0, dry_run=True)
    async def relay(c):
        r = await _post(c, "/appy/say", {"text": "Dummy"})              # no need_wake: as before
        assert r["ok"] is False and r["result"] == "only his name" and S.voice_task is None, r
    _run(relay, live=True, limp=0)


def test_his_bare_name_heard_by_both_ears_nods_once():
    async def go(c):
        for own_first in (True, False):
            sv.APPY = A.Link(); sv.APPY.seen("focus"); S.voice_task = None
            own = lambda: sv.voice_event(_ear(kind="wake", text="Dummy"))
            appy = lambda: _post(c, "/appy/say", {"text": "Dummy", "need_wake": True})
            await (own() if own_first else appy()); first = S.voice_task; assert first is not None
            await asyncio.wait([first], timeout=2.5); assert first.done()
            await (appy() if own_first else own()); assert S.voice_task is first
    _run(go, live=True, limp=0)


def _own(text):
    """The line as his own ear heard it, through the real matcher."""
    m = sv.HEAR.matcher.match(text)
    return sv.voice_event({"text": text, "gen": sv.HEAR.gen, "source": "vad", **m, **({"say": m["cmd"]} if m.get("cmd") else {})})


def _both(scenario):
    """Focus, Appy there without his mic array: both ears hear each line."""
    async def go(c):
        async def fresh():
            sv.voice_cancel(); await asyncio.sleep(0.05)
            sv.APPY = A.Link(); sv.APPY.seen("focus")
            S.cur, S.tgt, S.voice_task, S.gesture = list(START), list(START), None, None; sv.HEAR.sounds.clear()
        await scenario(c, fresh, lambda text: _post(c, "/appy/say", {"text": text, "need_wake": True}))
    _run(go, live=True, limp=0)


def test_a_line_his_own_ear_acted_on_gets_no_reaction_when_appy_hears_it_differently():
    async def go(c, fresh, appy):
        for own, other in (("Dummy, open", "Dummy"), ("Dummy, open", "Dummy, blah"), ("Dummy, up", "Dummy, blah"),
                           ("Dummy", "Dummy, blah"), ("Dummy, blah", "Dummy"), ("Dummy, stop", "Dummy")):
            await fresh(); await _own(own)
            if S.voice_task: await asyncio.wait([S.voice_task], timeout=2.5)      # "busy" isn't what holds him
            task, tgt = S.voice_task, list(S.tgt); sv.HEAR.sounds.clear()
            r = await appy(other)
            assert r["ok"] is False and r["result"] == "already done: both ears heard it", (own, other, r)
            assert S.voice_task is task and S.tgt == tgt and sv.HEAR.sounds == [], (own, other)
    _both(go)


def test_a_line_appy_acted_on_gets_no_reaction_from_his_own_ear():
    async def go(c, fresh, appy):
        for first in ("Dummy, open", "Dummy, up", "Dummy, stop", None):
            for own in ("Dummy", "Dummy, blah"):
                await fresh()
                if first: await appy(first)
                else: await _post(c, "/appy/stop")                      # how Appy sends a stop with no name
                if S.voice_task: await asyncio.wait([S.voice_task], timeout=4)
                task, tgt = S.voice_task, list(S.tgt); sv.HEAR.sounds.clear()
                assert sv.voice_doubled(_ear(kind="wake", text=own))    # so Hearing doesn't chime either
                await _own(own)
                assert sv.VOICEQ[-1]["result"] == "already done: both ears heard it", (first, own, sv.VOICEQ[-1])
                assert S.voice_task is task and S.tgt == tgt and sv.HEAR.sounds == [], (first, own)
    _both(go)


def test_a_reaction_never_swallows_the_order_from_the_other_ear():
    async def go(c, fresh, appy):
        for reaction in ("Dummy, blah", "Dummy"):
            await fresh(); r = await appy(reaction); assert r["ok"], r
            await _own("Dummy, up"); assert sv.VOICEQ[-1]["ok"] and S.tgt[:5] != START[:5], sv.VOICEQ[-1]
            await fresh(); await _own(reaction); assert S.voice_task is not None
            r = await appy("Dummy, up"); assert r["ok"] and r["cmd"] == "up", r
        await fresh(); await _own("Dummy, stop"); S.tgt[0] += 10
        r = await appy("Dummy, stop"); assert r["ok"] and S.tgt[:5] == S.cur[:5], r      # nor is a stop ever dropped
        await fresh(); await _own("Dummy, open"); await appy("Dummy")   # "Dummy ... open", cut in two by Appy's ear
        r = await appy("Dummy, open"); assert "both ears" in r["result"], r              # still the one "open"
    _both(go)


def test_a_later_line_or_a_second_one_from_the_same_ear_is_its_own():
    async def go(c, fresh, appy):
        await fresh(); await _own("Dummy, open")
        real = sv.APPY.clock; sv.APPY.clock = lambda: real() + A.DEDUPE_S + 0.2; sv.APPY.seen("focus")
        S.voice_task = None; S.tgt[:5] = S.cur[:5]
        r = await appy("Dummy"); assert r["ok"] is True and "nod" in r["result"], r
        await fresh(); r = await appy("Dummy, turn left"); assert r["ok"], r
        await _done_event(c, r["id"]); sv.APPY.seen("focus")
        r = await appy("Dummy"); assert r["ok"] is True, r              # Appy's ear twice: said twice
    _both(go)


def test_hearing_doesnt_chime_on_a_line_the_other_ear_did():
    import numpy as np, hearing as H
    beeps, twice = [], [True]
    h = H.Hearing({"mode": "wake"}, lambda *a: None, lambda ev: None, lambda s: None, doubled=lambda ev: twice[0])
    h.ok = False; h.sound = lambda n, *a: beeps.append(n)
    def say(text):
        h._asr = lambda audio, hot: (text, 0.01, 0.0)
        h._handle(H.Utterance(np.zeros(H.SR, np.float32), 1.0, "vad", -20.0, time.time(), h.gen))
    say("Dummy, blah"); say("Dummy"); assert beeps == [] and h.awake_until > time.time()   # his name still opens the window
    twice[0] = False; h.keep_awake(0); say("Dummy, blah"); say("Dummy"); assert beeps == ["huh", "wake"], beeps


def test_only_this_computer():
    assert sv._appy_local(type("R", (), {"remote": "127.0.0.1"})())
    assert not sv._appy_local(type("R", (), {"remote": "192.168.0.40"})())


# ------------------------------------------------------------------------------- runner

def test_a_link_lost_mid_job_is_news_for_appy():
    """The arm's link dropping (fix/wifi-link-lost's link_lost) turns Live off: Appy gets a live event
    and the job it was running ends not ok, on the tick the link is found dead."""
    class Dead:
        def write(self, b): raise BrokenPipeError(32, "Broken pipe")
        def close(self): pass
    async def go(c):
        seq = (await _get(c, "/appy/state"))["seq"]
        r = await _post(c, "/appy/say", {"text": "dance"})
        assert r["ok"] and r["pending"], r
        await asyncio.sleep(0.3)
        S.ser = Dead()
        e = await _done_event(c, r["id"])
        assert not e["ok"] and e["result"] == "stopped before it finished", e
        await asyncio.sleep(0.1)                     # (the live event comes on the next control tick)
        live = [x for x in (await _get(c, f"/appy/events?since={seq}&wait=0"))["events"] if x["kind"] == "live"]
        assert live and live[-1]["on"] is False, live
        st = await _get(c, "/appy/state")
        assert st["live"] is False and not st["busy"], st
    _run(go, live=True, limp=0)


def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    fails = []
    for name, fn in tests:
        try:
            fn()
            print(f"  PASS  {name}")
        except AssertionError as e:
            fails.append(name)
            print(f"  FAIL  {name}: {e}")
        except Exception as e:
            fails.append(name)
            print(f"  ERROR {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - len(fails)}/{len(tests)} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
