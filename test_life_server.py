"""Offline tests for the life glue in server.py: spoken reactions go through Life, the mood is saved,
the beeps follow the mood, and the life settings validate. Run with:  python test_life_server.py"""
import asyncio, copy, io, json, math, pathlib, random, sys, tempfile, time, types
from datetime import datetime

import finger, hearing, life
import server as sv
import test_gestures as TG
from test_gestures import _done, START

S = sv.S
_NOON = lambda: datetime(2026, 1, 1, 11, 0)          # R5: energy and pitch must not depend on the hour tests run


def _life(): return life.Life(wall=_NOON, rng=random.Random(0))


_KEEP = ("life_move", "manual_at", "life_why", "hand_at", "life_task", "life_resume", "held", "voice_ask", "slow", "speed",
         "rise_task", "life_placed", "voice_undo", "life_fed")


def _run(scenario, **hear):
    """test_gestures' harness, plus everything life touches put back afterwards. Life starts unhushed,
    with no hand seen, and S.cfg changes (setperch) never reach config.json on disk."""
    saved = {k: copy.copy(getattr(S, k, None)) for k in _KEEP}
    saved_g = (sv.LIFE, sv.LIFE_PATH, sv.CFG_PATH, getattr(sv, "LIFE_HT_WHY", ""), copy.deepcopy(S.cfg), sv.REST_DESCENT_DPS)
    with tempfile.TemporaryDirectory() as d:
        if sv.LIFE_PATH.parent == sv.HERE: sv.LIFE_PATH = pathlib.Path(d) / "life_state.json"   # unless the test chose one
        sv.CFG_PATH = pathlib.Path(d) / "config.json"
        S.manual_at, S.hand_at, S.held, S.voice_ask, S.life_task, S.life_resume = 0.0, 0.0, None, None, None, False
        S.rise_task, S.life_placed, S.life_fed = None, False, {}
        try: return TG._run(scenario, **hear)
        finally:
            for k, v in saved.items(): setattr(S, k, v)
            sv.LIFE, sv.LIFE_PATH, sv.CFG_PATH, sv.LIFE_HT_WHY, S.cfg, sv.REST_DESCENT_DPS = saved_g


def test_good_boy_lifts_the_score_and_dances_a_varied_dance():
    async def go():
        sv.LIFE = _life()
        r, ok = await sv.voice_act("praise", "good boy", None, {})
        assert ok and sv.LIFE.mood.score_now() > 0 and S.voice_task is not None, (r, ok)
        await _done()
        assert S.cur[:5] == START[:5]
    with tempfile.TemporaryDirectory() as d:
        saved = sv.LIFE_PATH; sv.LIFE_PATH = pathlib.Path(d) / "life_state.json"
        try: _run(go)
        finally: sv.LIFE_PATH = saved


def test_his_own_moves_make_their_sound_and_what_he_is_told_beeps_once():
    """14 Dec: no sound when he waved, reacted to Appy or moved on his own; only commands said to him beeped. A move
    of his own (by_life) now plays its gesture's sound, pitched by his mood; a told one (spoken, Appy's order, a Try
    button) doesn't here, because voice_event / appy_say already beep for it."""
    import hearing
    for g in sv.gestures.GESTURES:
        assert g in sv.LIFE_SOUND, f"{g}: no sound chosen (None for a silent one)"
        assert sv.LIFE_SOUND[g] is None or sv.LIFE_SOUND[g] in hearing.SOUNDS, (g, sv.LIFE_SOUND[g])
    async def go():
        sv.LIFE = _life()
        for _ in range(4): sv.LIFE.mood.feed("praise")
        n = len(sv.HEAR.sounds)
        r, ok = await sv.voice_gesture("wave", by_life=True); assert ok, r
        assert len(sv.HEAR.sounds) == n + 1 and sv.HEAR.sounds[-1][0] == "hello" and sv.HEAR.sounds[-1][1] > 1.0, sv.HEAR.sounds
        await _done()
        r, ok = await sv.voice_gesture("nod", spoken=True); assert ok, r
        await _done()
        r, ok = await sv.voice_gesture("shake"); assert ok, r                    # a Try button
        await _done()
        assert len(sv.HEAR.sounds) == n + 1, sv.HEAR.sounds
        r, ok = await sv.voice_gesture("glance", by_life=True); assert ok, r
        assert sv.HEAR.sounds[-1][0] == "glance", sv.HEAR.sounds
        await _done()
    with tempfile.TemporaryDirectory() as d:
        saved = sv.LIFE_PATH; sv.LIFE_PATH = pathlib.Path(d) / "life_state.json"
        try: _run(go)
        finally: sv.LIFE_PATH = saved


def test_mode_off_keeps_todays_exact_dance():
    seen, real = [], sv.gestures.plan
    def spy(name, *a, **k): seen.append((name, k.get("frames"), k.get("size"))); return real(name, *a, **k)
    async def go():
        sv.LIFE = _life()
        await sv.voice_act("praise", "good boy", None, {}); await _done()
    sv.gestures.plan = spy
    with tempfile.TemporaryDirectory() as d:
        saved = sv.LIFE_PATH; sv.LIFE_PATH = pathlib.Path(d) / "life_state.json"
        try: _run(go, life_mode="off")
        finally: sv.gestures.plan = real; sv.LIFE_PATH = saved
    assert seen and seen[0][0] == "dance" and seen[0][1] is None and seen[0][2] == 1.0, seen


def test_a_reaction_sound_is_pitched_by_mood():
    async def go():
        sv.LIFE = _life()
        for _ in range(4): sv.LIFE.mood.feed("praise")
        await sv.voice_event({"kind": "command", "cmd": "praise", "say": "good boy", "gen": sv.HEAR.gen})
        assert sv.HEAR.sounds[-1][0] == "happy" and sv.HEAR.sounds[-1][1] > 1.0, sv.HEAR.sounds
    with tempfile.TemporaryDirectory() as d:
        saved = sv.LIFE_PATH; sv.LIFE_PATH = pathlib.Path(d) / "life_state.json"
        try: _run(go)
        finally: sv.LIFE_PATH = saved


def test_the_mood_is_saved_after_a_change_and_loaded_at_boot():
    with tempfile.TemporaryDirectory() as d:
        saved = sv.LIFE_PATH; sv.LIFE_PATH = pathlib.Path(d) / "life_state.json"
        try:
            async def go():
                sv.LIFE = _life()
                await sv.voice_act("praise", "good boy", None, {}); await _done()
            _run(go)
            L = life.Life(); L.mood.load(json.loads(sv.LIFE_PATH.read_text()))
            assert L.mood.score_now() > 0.2
            assert not sv.LIFE_PATH.with_suffix(".tmp").exists()
        finally: sv.LIFE_PATH = saved


def test_the_chatty_switch_is_saved_and_reaches_the_page():
    h = hearing.Hearing({}, print, lambda e: None, lambda s: None)
    assert h.s["chatty"] is False and h.status()["settings"]["chatty"] is False      # off by default
    h.set("chatty", 1); assert h.s["chatty"] is True and h.status()["settings"]["chatty"] is True
    h.set("chatty", 0); assert h.s["chatty"] is False


def test_life_settings_validate():
    h = hearing.Hearing({}, print, lambda e: None, lambda s: None)
    assert h.s["life_mode"] == "dozing"
    assert h.set("life_mode", "sleepy").startswith("unknown life mode")
    h.set("idle_every", 5); assert h.s["idle_every"] == 30
    h.set("quiet_from", 30); assert h.s["quiet_from"] == 23


def _spied(go, **hear):
    """Run go() with plan() and LIFE.react() spied on; returns (plan calls, behaviours, speeds)."""
    plans, behaviours, real = [], [], sv.gestures.plan
    def spy(name, *a, **k): plans.append((name, k.get("frames"), k.get("size"))); return real(name, *a, **k)
    sv.gestures.plan = spy
    with tempfile.TemporaryDirectory() as d:
        saved = sv.LIFE_PATH; sv.LIFE_PATH = pathlib.Path(d) / "life_state.json"
        try: _run(go, **hear)
        finally: sv.gestures.plan = real; sv.LIFE_PATH = saved
    return plans


def test_with_life_on_the_mood_shapes_the_planned_motion():
    got = {}
    async def go():
        sv.LIFE = _life()
        for _ in range(4): sv.LIFE.mood.feed("praise")
        real = sv.LIFE.react
        def rec(*a, **k): got["b"] = real(*a, **k); return got["b"]
        sv.LIFE.react = rec
        r, ok = await sv.voice_act("praise", "good boy", None, {})
        got["speed"] = S.gesture_speed
        await _done()
    plans = _spied(go, life_mode="dozing", gesture_speed=100.0)
    b = got["b"]
    assert plans and plans[0][1] is not None, plans
    assert abs(plans[0][2] - 1.0 * b.size) < 1e-6, (plans[0], b.size)
    assert abs(got["speed"] - 100.0 * sv.gestures.TEMPO.get(plans[0][0], 1.0) * b.tempo) < 1e-6, (got["speed"], b.tempo)


def test_the_mood_never_pushes_the_gesture_speed_past_the_slider_ceiling():
    got = {}
    async def go():
        sv.LIFE = _life()
        for _ in range(8): sv.LIFE.mood.feed("praise")
        await sv.voice_act("praise", "good boy", None, {})
        got["speed"] = S.gesture_speed
        await _done()
    _spied(go, life_mode="dozing", gesture_speed=180.0)
    assert 0 < got["speed"] <= 180.0, got
    assert got["speed"] == 180.0, got      # the mood wanted more: the cap held it


def test_voice_status_carries_life():
    async def go():
        sv.LIFE = _life()
        sv.LIFE.mood.feed("praise")
        S.life_why = "Live is off"
        L = sv.voice_status()["life"]
        for k in ("mode", "score", "energy", "attention", "grudge", "events", "next", "why"): assert k in L, (k, L)
        assert L["events"][0]["what"] == "praise" and len(L["events"]) <= 5, L["events"]
        assert L["why"] == "Live is off" and L["score"] > 0, L
    _run(go)


def test_voice_status_carries_place_and_spots():
    async def go():
        sv.LIFE = _life()
        S.cfg["spots"] = {"desk": {"base": 10.0, "pitch": 0.0}, "appy": {"base": -30.0, "pitch": 5.0}}
        L = sv.voice_status()["life"]
        assert L["place"] == "unknown", L                      # Appy has said nothing
        assert sorted(L["spots"]) == ["appy", "desk"], L
        sv.APPY.set_presence({"place": "workbench", "first_today": False, "away_s": None})
        assert sv.voice_status()["life"]["place"] == "workbench"
        S.cfg["spots"] = None
        assert sv.voice_status()["life"]["spots"] == []        # a config with no spots says so
    _run(go)


def test_voice_status_life_is_none_without_life():
    async def go():
        sv.LIFE = None
        assert sv.voice_status()["life"] is None
    _run(go)


# --------------------------------------------------------------------------- moving on his own (Task 5)

class _Clock:
    """Life's clock: the test moves it on, so minutes of his life pass in a fraction of a second."""
    def __init__(self): self.t = time.time()
    def __call__(self): return self.t


def _eyes():
    """A fake camera and hand tracker: HT.latest is refreshed every 0.1 s by _alive's task while
    HT.fresh, and sees a hand while HT.hand."""
    V = types.SimpleNamespace(table_z=lambda x, y: 5.0, s={}, follow_overlay=None, roll={"zero": 90.0, "sign": 1},
                              tip_cur=None, tip_tgt=None, jaw_deg=None, pose_health=lambda: (True, ""),
                              status=lambda: {"type": "vision"}, markers={0: [], 1: [], 2: [], 3: []}, seen=[0, 1, 2, 3])
    HT = types.SimpleNamespace(latest=finger.Observation(time.time()), error="", hz=5, running=True, hand=False,
                               fresh=True, stops=0, available=lambda: (True, ""), on_obs=None)
    HT.start = lambda: setattr(HT, "running", True)
    def stop(): HT.stops += 1; HT.running = False
    HT.stop = stop
    return V, HT


def _alive(clk, rng=0):
    """Life on a fake clock, a camera, and a hand tracker that sees no hand. Returns the tracker."""
    sv.LIFE = life.Life(clock=clk, wall=_NOON, rng=random.Random(rng))
    V, HT = _eyes()
    sv.V, sv.HT = V, HT
    async def refresh():
        while True:
            if HT.fresh: HT.latest = finger.Observation(time.time(), hand=HT.hand)
            await asyncio.sleep(0.1)
    HT.task = asyncio.create_task(refresh())
    return HT


async def _pass(clk, secs, step=10.0, until=lambda: False):
    """Move Life's clock on by secs, step at a time, while the server runs; stop early once until()."""
    end = clk.t + secs
    while clk.t < end:
        clk.t += step
        await asyncio.sleep(0.03)
        if until(): return True
    return until()


async def _wait(cond, timeout):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if cond(): return True
        await asyncio.sleep(0.02)
    return cond()


def _idle(): return S.voice_task is None or S.voice_task.done()


async def _until_life_moves(clk):
    """Advance Life's clock until one of his own gestures is moving the arm; returns its task."""
    assert await _pass(clk, 600.0, until=lambda: S.life_move and S.gesture is not None), ("no life move", S.life_why)
    return S.voice_task


def _off(pose): return max(abs(S.cur[i] - pose[i]) for i in range(len(pose)))


def _tip(): return sv.fk(S.cur, S.cfg)[0][-1][2]


def _rest(): return sv.rest_servos()[0] + [90.0, 90.0]


def _logged(text): return any(text in e["msg"] for e in sv.LOGQ)


def _heights():
    """Sample the tool height every tick into a list, from now on."""
    zs = []
    async def watch():
        while True: zs.append(_tip()); await asyncio.sleep(0.02)
    return zs, asyncio.create_task(watch())


def _never_back_down(zs):
    """The tool never pushed into the desk, and once it was clear of it (table + 5 mm) it never came back down."""
    rest_z = sv.fk(_rest(), S.cfg)[0][-1][2]
    assert min(zs) >= rest_z - 0.5, (min(zs), rest_z)
    up = next((i for i, z in enumerate(zs) if z > 5.0 + 5.0), None)
    assert up is not None, max(zs)
    assert min(zs[up:]) > 5.0 + 5.0, min(zs[up:])


def test_awake_idles_from_the_perch_and_comes_back_to_it():
    seen = []
    async def go():
        clk = _Clock(); _alive(clk)
        real = sv.voice_gesture
        async def spy(name, *a, **k):
            r = await real(name, *a, **k); seen.append((name, k.get("by_life"), r[1])); return r
        sv.voice_gesture = spy
        try:
            await _pass(clk, 90.0, step=1.0)          # about 3 s of real time: life_tick runs every 0.2 s
            assert await _wait(lambda: _idle() and not S.life_move, 15)
        finally: sv.voice_gesture = real
        assert any(by_life and ok for _, by_life, ok in seen), seen
        await asyncio.sleep(0.2)
        assert _off(START[:5]) < 0.5, S.cur
    _run(go, life_mode="awake", idle_every=30.0)


def test_life_never_moves_a_limp_arm():
    for pose in (_rest(), list(START)):              # at rest, awake would rise; perched, it would idle
        async def go(pose=pose):
            S.cur, S.tgt, S.limp = list(pose), list(pose), 0x3F
            await asyncio.sleep(0.05)                # (a pose set before the loop's first tick, not a move)
            clk = _Clock(); _alive(clk)
            await _pass(clk, 600.0)
            assert S.cur == pose and S.tgt == pose and S.limp == 0x3F, (S.cur, S.limp)
            assert S.voice_task is None and sv.life_pose() == "limp", S.voice_task
            assert S.life_why.startswith("the arm is relaxed"), S.life_why
            assert not any(w.startswith("R") for w in S.ser.sent), S.ser.sent
        _run(go, life_mode="awake", idle_every=30.0)


def test_closing_the_last_page_cancels_and_blocks_life():
    async def go():
        clk = _Clock(); _alive(clk)
        task = await _until_life_moves(clk)
        await asyncio.sleep(0.2)
        sv.client_gone(next(iter(S.clients)))
        await asyncio.sleep(0.05)
        assert task.done() and S.gesture is None, task
        assert max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 1.0, (S.tgt, S.cur)
        held = list(S.cur)
        await _pass(clk, 600.0)
        assert S.life_why == "no page is open", S.life_why
        assert S.voice_task is task and _off(held[:5]) < 0.5, (S.cur, held)
    _run(go, life_mode="awake", idle_every=30.0)


def test_no_hand_tracking_means_no_unprompted_motion_but_reactions_work():
    async def go():
        clk = _Clock(); ht = _alive(clk)
        sv.HT = None                                  # and finger.py can't load, so none can be made
        saved = sys.modules.get("finger"); sys.modules["finger"] = None
        try: await _pass(clk, 600.0)
        finally: sys.modules["finger"] = saved
        assert S.life_why == "can't see hands" and S.voice_task is None and S.cur == START, (S.life_why, S.cur)
        sv.HT = ht
        for blind in ("error", "stale", "no camera"):
            if blind == "error": ht.error = "the model would not load"
            if blind == "stale": ht.error = ""; ht.fresh = False; ht.latest = finger.Observation(time.time() - 2.0)
            if blind == "no camera": ht.fresh = True; sv.V = None
            await _pass(clk, 600.0)
            assert S.life_why == "can't see hands" and S.voice_task is None and S.cur == START, (blind, S.life_why)
        r, ok = await sv.voice_act("praise", "good boy", None, {})     # a spoken reaction still moves him
        assert ok and S.voice_task is not None, (r, ok)
        await _done()
        assert _off(START[:5]) < 0.5, S.cur
    _run(go, life_mode="awake", idle_every=30.0)


def test_a_hand_in_view_stops_a_life_move_where_it_is():
    async def go():
        clk = _Clock(); ht = _alive(clk)
        task = await _until_life_moves(clk)
        assert await _wait(lambda: _off(START[:5]) > 2.0, 5), S.cur    # well into it
        ht.hand = True
        await asyncio.sleep(0.4)
        assert task.done() and S.gesture is None, task
        assert max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 1.0, (S.tgt, S.cur)
        held = list(S.cur); await asyncio.sleep(0.5)
        assert _off(held[:5]) < 0.2 and _off(START[:5]) > 1.0, (held, S.cur)    # holds there, doesn't go home
        assert _logged("Life: a hand came close, stopped")
        ht.hand = False; await asyncio.sleep(0.3)
        assert _off(held[:5]) < 0.2 and S.life_why == "a hand is in view", S.life_why
        S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1     # R7: gone for 3 s
        assert await _wait(lambda: not _idle(), 2), S.life_why     # he eases back to the perch...
        assert await _wait(lambda: _idle() and _off(START[:5]) < 0.5, 15), S.cur
        assert sv.life_pose() == "perch"
    _run(go, life_mode="awake", idle_every=30.0)


def test_a_hand_in_view_blocks_new_moves_until_it_has_been_gone_3s():
    async def go():
        clk = _Clock(); ht = _alive(clk); ht.hand = True
        await asyncio.sleep(0.2)
        await _pass(clk, 600.0)
        assert S.life_why == "a hand is in view" and S.voice_task is None and S.cur == START, S.life_why
        ht.hand = False
        await _pass(clk, 600.0, step=20.0)      # under 3 s of real time: still waiting
        assert S.life_why == "a hand is in view" and S.voice_task is None, S.life_why
        S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1     # R7
        await _until_life_moves(clk)
    _run(go, life_mode="awake", idle_every=30.0)


def test_no_life_moves_while_holding_or_asking():
    async def go():
        clk = _Clock(); _alive(clk)
        S.held = {"x": 200.0, "y": 0.0, "name": "cup"}
        await _pass(clk, 600.0)
        assert S.life_why == "holding something" and S.voice_task is None and S.cur == START, S.life_why
        S.held = None
        S.voice_ask = {"what": "the cup", "until": time.time() + 60.0, "fut": asyncio.get_running_loop().create_future()}
        await _pass(clk, 600.0)
        assert S.life_why == "waiting for yes" and S.voice_task is None and S.cur == START, S.life_why
        S.voice_ask = None
        await _until_life_moves(clk)
    _run(go, life_mode="awake", idle_every=30.0)


def test_manual_control_hushes_life_for_30s():
    async def go():
        clk = _Clock(); _alive(clk)
        page = next(iter(S.clients))
        await sv.handle(page, {"type": "jog", "dx": 0, "dy": 0, "dz": 5})
        assert abs(S.manual_at - time.time()) < 1.0
        assert await _wait(lambda: max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 0.3, 5)
        await asyncio.sleep(0.3)
        assert S.life_why == "you touched the controls", S.life_why
        at = list(S.cur)
        await _pass(clk, 600.0)
        assert S.voice_task is None and _off(at[:5]) < 0.05, S.life_why
        S.manual_at = time.time() - sv.LIFE_HUSH_S - 0.1     # R7: 30 s later
        await _until_life_moves(clk)
        assert await _wait(_idle, 10)
        S.manual_at = 0.0
        await sv.handle(sv.VOICE, {"type": "jog", "dx": 0, "dy": 0, "dz": 5})     # a spoken step is not the controls
        assert S.manual_at == 0.0
    _run(go, life_mode="awake", idle_every=30.0)


def test_dozing_settles_to_rest_engaged_and_awake_rises_from_it():
    async def go():
        clk = _Clock(); _alive(clk); S.speed = 180.0
        sv.REST_DESCENT_DPS = 60.0                               # (only to keep the test short)
        rest = _rest()
        await _pass(clk, 125.0)                                   # perched, nobody around for 2 min
        assert await _wait(lambda: _idle() and sv.life_pose() == "rest", 18), (S.tgt, S.life_why)
        await asyncio.sleep(0.3)
        assert S.tgt[:4] == rest[:4] and _off(rest[:4]) < 0.5 and S.limp & 0x0F == 0, (S.cur, S.limp)
        assert not any(w.startswith("R") and int(w.split()[1]) & 0x0F for w in S.ser.sent), S.ser.sent
        assert _logged("Life: settled")
        done = S.voice_task
        await _pass(clk, 600.0)                                   # dozing at rest: he stays down
        assert S.voice_task is done and S.tgt[:4] == rest[:4]
        sv.HEAR.s["life_mode"] = "awake"
        zs, w = _heights()
        try:
            assert await _wait(lambda: not _idle(), 2), S.life_why
            assert await _wait(lambda: _idle() and sv.life_pose() == "perch", 18), (S.tgt, S.life_why)
        finally: w.cancel()
        await asyncio.sleep(0.3)
        assert _off(START[:5]) < 0.5, S.cur
        _never_back_down(zs)
    _run(go, life_mode="dozing", idle_every=600.0)


def test_live_off_mid_rise_stops_for_good():
    async def go():
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        task = asyncio.create_task(sv.rise())
        assert await _wait(lambda: S.tgt[:4] != rest[:4], 2)
        await asyncio.sleep(0.15)
        S.live = False
        assert (await asyncio.wait_for(task, 5)) is False
        assert S.slow == 0.0
        assert max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 0.01, (S.tgt, S.cur)   # nothing left queued
        held = list(S.cur); S.live = True
        await asyncio.sleep(0.5)
        assert S.cur == held, (held, S.cur)
    _run(go)


def test_setperch_saves_the_pose_and_life_uses_it():
    async def go():
        page = next(iter(S.clients))
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        await sv.handle(page, {"type": "setperch"})               # down on the desk: too low to perch
        assert "perch" not in S.cfg and not sv.CFG_PATH.exists(), S.cfg.get("perch")
        pose = list(START); pose[0] = 110.0
        S.cur, S.tgt = list(pose), list(pose)
        await sv.handle(page, {"type": "setperch"})
        assert S.cfg["perch"] == pose[:5] and json.loads(sv.CFG_PATH.read_text())["perch"] == pose[:5]
        assert sv.perch_servos() == pose[:5] and sv.life_pose() == "perch"
        S.cur, S.tgt = list(rest), list(rest)                      # awake at rest: he rises to the new perch
        S.manual_at = time.time() - sv.LIFE_HUSH_S - 0.1
        clk = _Clock(); _alive(clk); S.speed = 120.0
        assert await _wait(lambda: not _idle(), 2), S.life_why
        assert await _wait(lambda: _idle() and sv.life_pose() == "perch", 18), (S.tgt, S.life_why)
        await asyncio.sleep(0.3)
        assert _off(pose[:5]) < 0.5, S.cur
    _run(go, life_mode="awake", idle_every=600.0)


def test_follow_off_keeps_the_hand_tracker_for_life():
    async def go():
        clk = _Clock(); ht = _alive(clk); ht.running = False
        assert await _wait(lambda: ht.running, 1) and ht.hz == sv.LIFE_HAND_HZ     # life starts it, slowly
        assert sv.follow_on() is None and S.follow and ht.hz == finger.TRACK_HZ
        n = ht.stops; sv.follow_off("test")
        assert not S.follow and ht.running and ht.stops == n and ht.hz == sv.LIFE_HAND_HZ
        sv.HEAR.s["life_mode"] = "off"
        assert await _wait(lambda: not ht.running, 1)                                # life off: not needed
        assert sv.follow_on() is None and ht.running
        n = ht.stops; sv.follow_off("test")
        assert not ht.running and ht.stops == n + 1
    _run(go, life_mode="dozing")


def test_a_spoken_reaction_at_rest_rises_first_then_reacts():
    seen = []
    async def go():
        sv.LIFE = _life(); S.speed = 120.0
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        page = next(iter(S.clients))
        zs, w = _heights()
        try:
            r, ok = await sv.voice_act("praise", "good boy", None, {})
            assert ok and S.voice_task is not None, (r, ok)
            assert await _wait(lambda: S.gesture is not None, 18), (S.tgt, r)
            seen.append(list(S.gesture_home))
            assert await _wait(_idle, 18)
        finally: w.cancel()
        assert seen[0][:5] == START[:5], seen                     # the gesture ran from the perch
        await asyncio.sleep(0.2)
        assert _off(START[:5]) < 0.5, S.cur
        _never_back_down(zs)
        # STOP while he gets up cancels the lot: no gesture afterwards
        S.cur, S.tgt = list(rest), list(rest)
        r, ok = await sv.voice_act("praise", "good boy", None, {}); assert ok, r
        task = S.voice_task
        await asyncio.sleep(0.6)
        await sv.handle(page, {"type": "stop"})
        await asyncio.sleep(1.5)
        assert task.cancelled() and S.gesture is None and _idle() and _tip() < 100.0, (task, _tip())
        # mode off keeps today's refusal at rest
        sv.HEAR.s["life_mode"] = "off"
        S.cur, S.tgt = list(rest), list(rest)
        r, ok = await sv.voice_act("praise", "good boy", None, {})
        assert not ok and "no room" in r and S.cur == rest, (r, ok)
    _run(go, life_mode="dozing")


def test_relaxing_during_a_life_move_leaves_the_arm_limp():
    async def go():
        clk = _Clock(); _alive(clk)
        task = await _until_life_moves(clk)
        assert await _wait(lambda: _off(START[:5]) > 1.0, 5), S.cur
        await sv.handle(next(iter(S.clients)), {"type": "relax", "mask": 63})
        held = list(S.cur)
        await asyncio.sleep(0.6)
        assert task.done() and S.limp == 0x3F and S.cur[:5] == held[:5], (S.limp, held, S.cur)   # nothing left to wake it
    _run(go, life_mode="awake", idle_every=30.0)



# --------------------------------------------------------------------------- Task 5, fix round 1

def test_a_hand_seen_while_hushed_still_holds_him_for_3s():
    async def go():
        clk = _Clock(); ht = _alive(clk)
        S.manual_at = time.time(); ht.hand = True                 # hushed, with a hand right there
        await asyncio.sleep(0.6)
        assert S.life_why == "you touched the controls", S.life_why
        # in one go: the hand drops out of view (one missed frame is enough) and the hush runs out
        ht.hand = False; ht.latest = finger.Observation(time.time())
        S.manual_at = time.time() - sv.LIFE_HUSH_S - 0.1
        clk.t += 600.0                                            # an idle move is long due
        await asyncio.sleep(0.25)
        assert S.life_why == "a hand is in view" and _idle() and S.cur == START, (S.life_why, S.voice_task)
    _run(go, life_mode="awake", idle_every=30.0)


def test_turning_life_off_stops_his_settle_where_it_is():
    async def go():
        clk = _Clock(); ht = _alive(clk); S.speed = 20.0
        ht.stop = lambda: None            # the hand check keeps seeing: it is the mode itself that must stop him
        await _pass(clk, 125.0)
        assert await _wait(lambda: sv.life_owns() and S.gesture is None and S.tgt[:4] != START[:4], 10), S.life_why
        task = S.voice_task
        await asyncio.sleep(0.3)
        sv.HEAR.s["life_mode"] = "off"
        await asyncio.sleep(0.3)
        assert task.done() and max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 0.01, (S.tgt, S.cur)
        held = list(S.cur); await asyncio.sleep(0.5)
        assert S.cur == held and not S.life_resume and sv.life_pose() == "other", S.cur
    _run(go, life_mode="dozing", idle_every=600.0)


def test_personality_off_stops_his_rise_where_it_is():
    async def go():
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        clk = _Clock(); _alive(clk)
        assert await _wait(lambda: sv.life_owns() and S.tgt[:4] != rest[:4], 2), S.life_why
        task = S.voice_task
        await asyncio.sleep(0.4)
        sv.HEAR.s["personality"] = False
        await asyncio.sleep(0.3)
        assert task.done() and max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 0.01, (S.tgt, S.cur)
        held = list(S.cur); await asyncio.sleep(0.5)
        assert S.cur == held and not S.life_resume, S.cur
    _run(go, life_mode="awake", idle_every=600.0)


def test_a_spoken_reaction_takes_over_from_his_own_rise():
    async def go():
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        clk = _Clock(); _alive(clk); sv.REST_DESCENT_DPS = 40.0     # (only to keep the test short)
        assert await _wait(lambda: sv.life_owns() and S.tgt[:5] == sv.perch_servos() and _tip() > 130.0, 12), _tip()
        mine = S.voice_task
        r, ok = await sv.voice_act("praise", "good boy", None, {})
        assert ok, r
        await asyncio.sleep(0.05)
        assert mine.done(), mine
        assert S.gesture is not None and not sv.life_owns() and not S.life_move, (S.voice_task, S.life_task)
        home = list(S.gesture_home)
        assert _off(START[:5]) > 1.0 and abs(home[1] - S.cur[1]) < 1.5, (home, S.cur)   # from where he was, mid-rise
        await _done()
        assert _off(home[:5]) < 0.5, (home, S.cur)
    _run(go, life_mode="awake", idle_every=600.0)


def test_a_spoken_reaction_takes_over_from_his_own_settle():
    async def go():
        clk = _Clock(); _alive(clk); S.speed = 20.0
        await _pass(clk, 125.0)
        assert await _wait(lambda: sv.life_owns() and S.gesture is None and S.tgt[:4] != START[:4], 10), S.life_why
        mine = S.voice_task
        await asyncio.sleep(0.2)
        r, ok = await sv.voice_act("yes", "a yes question", None, {})
        assert ok, r
        await asyncio.sleep(0.05)
        assert S.gesture is not None and not sv.life_owns(), (S.voice_task, S.life_task)
        home = list(S.gesture_home)
        await _done(); await asyncio.sleep(0.2)
        assert mine.done() and _off(home[:5]) < 0.5 and _tip() > 150.0, (home, S.cur)   # not parked on the desk
    _run(go, life_mode="dozing", idle_every=600.0)


def test_a_spoken_command_after_a_hand_stop_wins_over_easing_back():
    async def go():
        clk = _Clock(); ht = _alive(clk)
        await _until_life_moves(clk)
        assert await _wait(lambda: _off(START[:5]) > 2.0, 5), S.cur
        ht.hand = True
        assert await _wait(lambda: S.life_resume and _idle(), 2)
        ht.hand = False
        r, ok = await sv.voice_act("left", "move left", None, {})
        assert ok and not S.life_resume, r
        there = list(S.tgt)
        S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1
        await asyncio.sleep(1.0)
        assert _idle() and S.tgt == there, (there, S.tgt)           # no ease back to the perch
        S.life_resume = True                                          # and the last page closing forgets it too
        sv.client_gone(next(iter(S.clients)))
        assert not S.life_resume
    _run(go, life_mode="awake", idle_every=30.0)


async def _rise_speed(seconds):
    """Run rise() from rest, and return the fastest any joint went (deg/s) during its crossing to the perch."""
    rest = _rest(); S.cur, S.tgt = list(rest), list(rest); S.speed = 180.0
    task = asyncio.create_task(sv.rise())
    assert await _wait(lambda: S.tgt[:5] == sv.perch_servos(), 8), S.tgt
    fastest, t0, prev = 0.0, time.time(), (time.time(), list(S.cur))
    while time.time() - t0 < seconds:
        await asyncio.sleep(0.1)
        now = (time.time(), list(S.cur))
        fastest = max(fastest, max(abs(a - b) for a, b in zip(now[1][:5], prev[1][:5])) / (now[0] - prev[0]))
        prev = now
    moved = _off(rest[:5])
    task.cancel(); await asyncio.sleep(0.05)
    return fastest, moved


def test_his_rise_crosses_to_the_perch_slowly_whatever_the_slider_says():
    async def go():
        fastest, moved = await _rise_speed(1.5)
        assert moved > 5.0 and fastest <= sv.REST_DESCENT_DPS * 1.15, (fastest, moved)
        real = sv.rest_approach
        sv.rest_approach = lambda rest: []                        # no way straight up: still slow
        try: fastest, moved = await _rise_speed(1.5)
        finally: sv.rest_approach = real
        assert moved > 5.0 and fastest <= sv.REST_DESCENT_DPS * 1.15, (fastest, moved)
    _run(go)


def test_losing_the_link_mid_life_move_leaves_nothing_queued():
    class Dead:
        def write(self, b): raise OSError("unplugged")
        def close(self): pass
    async def go():
        clk = _Clock(); _alive(clk)
        task = await _until_life_moves(clk)
        assert await _wait(lambda: _off(START[:5]) > 1.0, 5), S.cur
        S.ser = Dead()
        await asyncio.sleep(0.2)
        assert task.done() and not S.live
        S.ser = TG._Ser(); S.live = True                         # link back, Live on again
        held = list(S.cur); await asyncio.sleep(0.6)
        assert S.cur[:5] == held[:5], (held, S.cur)
    _run(go, life_mode="awake", idle_every=30.0)



# --------------------------------------------------------------------------- Task 5, fix round 2

def test_a_spoken_open_mid_rise_leaves_the_arm_where_it_was():
    async def go():
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest); S.speed = 180.0
        clk = _Clock(); _alive(clk)
        assert await _wait(lambda: sv.life_owns() and S.tgt[:4] != rest[:4], 2), S.life_why
        mine = S.voice_task
        await asyncio.sleep(0.15)
        r, ok = await sv.voice_act("open", "open", None, {})
        assert ok, r
        held = list(S.cur)
        assert max(abs(S.tgt[i] - held[i]) for i in range(5)) < 0.01, (S.tgt, held)   # nothing of the rise left
        await asyncio.sleep(0.6)
        assert mine.done() and S.cur[:5] == held[:5], (held, S.cur)
    _run(go, life_mode="awake", idle_every=600.0)


def test_his_settle_parks_slowly_whatever_the_slider_says():
    async def go():
        clk = _Clock(); _alive(clk); S.speed = 120.0
        await _pass(clk, 125.0)
        assert await _wait(lambda: sv.life_owns() and S.gesture is None and S.tgt[:4] != START[:4], 10), S.life_why
        fastest, prev = 0.0, (time.time(), list(S.cur))
        while sv.life_owns():
            await asyncio.sleep(0.1)
            now = (time.time(), list(S.cur))
            fastest = max(fastest, max(abs(a - b) for a, b in zip(now[1][:5], prev[1][:5])) / (now[0] - prev[0]))
            prev = now
        assert sv.life_pose() == "rest", S.tgt
        assert fastest <= sv.REST_DESCENT_DPS * 1.15, fastest
    _run(go, life_mode="dozing", idle_every=600.0)


def test_a_spoken_stop_after_a_hand_stop_means_be_still():
    async def go():
        clk = _Clock(); ht = _alive(clk)
        await _until_life_moves(clk)
        assert await _wait(lambda: _off(START[:5]) > 2.0, 5), S.cur
        ht.hand = True
        assert await _wait(lambda: S.life_resume and _idle(), 2)
        r, ok = await sv.voice_act("stop", "stop", None, {})
        assert ok and not S.life_resume and abs(S.manual_at - time.time()) < 1.0, (r, S.manual_at)
        there = list(S.tgt)
        ht.hand = False; S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1
        await asyncio.sleep(0.6)
        assert S.life_why == "you touched the controls" and _idle() and S.tgt == there, (S.life_why, S.tgt)
    _run(go, life_mode="awake", idle_every=30.0)


def test_a_spoken_reaction_as_his_settle_comes_down_onto_rest_gets_up_first():
    async def go():
        clk = _Clock(); _alive(clk); sv.REST_DESCENT_DPS = 60.0     # (only to keep the test short)
        await _pass(clk, 125.0)
        assert await _wait(lambda: sv.life_owns() and S.gesture is None and sv.life_pose() == "rest", 12), S.tgt
        mine = S.voice_task
        r, ok = await sv.voice_act("praise", "good boy", None, {})
        assert ok and r.startswith("getting up"), r
        await asyncio.sleep(0.05)
        assert mine.done() and not sv.life_owns(), mine
        assert await _wait(lambda: S.gesture is not None, 12), (S.tgt, S.life_why)
        assert S.gesture_home[:5] == START[:5], S.gesture_home                     # the reaction ran from the perch
        assert await _wait(_idle, 10)
    _run(go, life_mode="dozing", idle_every=600.0)


# --------------------------------------------------------------------------- final review fixes

async def _mid_spoken_rise():
    """From rest, "good boy": wait until his spoken rise is crossing over to the perch. Returns its task."""
    sv.LIFE = _life(); S.speed = 120.0
    rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
    r, ok = await sv.voice_act("praise", "good boy", None, {})
    assert ok and r.startswith("getting up"), r
    task = S.voice_task
    assert await _wait(lambda: S.tgt[:5] == sv.perch_servos(), 20), S.tgt
    await asyncio.sleep(0.3)
    assert not task.done() and _off(sv.perch_servos()) > 5.0, S.cur          # well short of the perch
    return task


async def _held_still(task):
    """The arm's target is where it is (set at the caller, before anything else ran), and it stays there."""
    assert max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 0.01, (S.tgt, S.cur)
    held = list(S.cur)
    await asyncio.sleep(0.6)
    assert task.done() and S.cur[:5] == held[:5], (held, S.cur)


def test_closing_the_last_page_mid_spoken_rise_holds_the_arm():
    async def go():
        task = await _mid_spoken_rise()
        sv.client_gone(next(iter(S.clients)))
        await _held_still(task)
    _run(go, life_mode="dozing")


def test_voice_off_or_dry_run_mid_spoken_rise_holds_the_arm():
    for key, value in (("mode", "off"), ("dry_run", True)):
        async def go(key=key, value=value):
            sv.HEAR.set = lambda k, v: sv.HEAR.s.__setitem__(k, v)
            task = await _mid_spoken_rise()
            await sv.voice_msg("voice_set", {"key": key, "value": value})
            await _held_still(task)
        _run(go, life_mode="dozing")


def test_a_spoken_open_mid_spoken_rise_holds_the_arm():
    async def go():
        task = await _mid_spoken_rise()
        r, ok = await sv.voice_act("open", "open", None, {})
        assert ok, r
        await _held_still(task)
    _run(go, life_mode="dozing")


def test_a_spoken_up_mid_spoken_rise_moves_from_where_the_arm_is():
    async def go():
        task = await _mid_spoken_rise()
        x, y, z = sv.fk(S.cur, S.cfg)[0][-1]
        r, ok = await sv.voice_act("up", "up", None, {})
        assert ok, r
        nx, ny, nz = sv.fk(S.tgt, S.cfg)[0][-1]
        assert math.dist((nx, ny, nz), (x, y, z + 20.0)) < 2.0, ((x, y, z), (nx, ny, nz))
        await asyncio.sleep(0.1)
        assert task.done(), task
    _run(go, life_mode="dozing")


def test_awake_told_to_rest_stays_down_until_spoken_to():
    for how in ("voice", "page"):
        async def go(how=how):
            clk = _Clock(); _alive(clk); S.speed = 120.0; sv.REST_DESCENT_DPS = 60.0     # (only to keep the test short)
            await asyncio.sleep(0.3)
            if how == "voice":
                r, ok = await sv.voice_act("rest", "rest pose", None, {}); assert ok, r
            else: await sv.handle(next(iter(S.clients)), {"type": "rest"})
            assert await _wait(lambda: sv.life_pose() == "rest" and _idle(), 20), (S.tgt, sv.life_pose())
            S.manual_at = time.time() - sv.LIFE_HUSH_S - 0.1                  # R7: past the hush the page's Rest started
            await _pass(clk, 600.0)
            assert sv.life_pose() == "rest" and _idle() and S.life_why == "", (how, sv.life_pose(), S.life_why)
            r, ok = await sv.voice_act("slower", "slower", None, {}); assert ok, r     # spoken to: he gets up again
            assert await _wait(lambda: not _idle(), 2), (how, S.life_why)
        _run(go, life_mode="awake", idle_every=600.0)


def test_dozing_never_settles_a_pose_you_placed_until_a_reaction():
    for how in ("jog", "voice"):
        async def go(how=how):
            clk = _Clock(); _alive(clk); S.speed = 120.0
            kinds, real = [], sv.LIFE.step
            def spy(ctx): b = real(ctx); kinds.append(b and b.kind); return b
            sv.LIFE.step = spy
            await asyncio.sleep(0.3)
            if how == "jog": await sv.handle(next(iter(S.clients)), {"type": "jog", "dx": 0, "dy": 0, "dz": 5})
            else: r, ok = await sv.voice_act("left", "left", None, {}); assert ok, r
            assert await _wait(lambda: max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 0.3, 5)
            at = list(S.tgt)
            assert sv.life_pose() == "other", S.tgt
            S.manual_at = time.time() - sv.LIFE_HUSH_S - 0.1                  # R7
            await _pass(clk, 250.0, step=5.0)                                 # over 2 min, under the first idle
            assert "settle" not in kinds and _idle() and S.tgt == at and S.life_why == "", (how, kinds, S.life_why)
            r, ok = await sv.voice_act("yes", "yes", None, {}); assert ok, r   # a reaction: he may settle again
            await _done()
            await _pass(clk, 250.0, step=5.0, until=lambda: "settle" in kinds)
            assert "settle" in kinds, (how, kinds)
        _run(go, life_mode="dozing", idle_every=600.0)


def test_hand_edited_life_settings_never_break_a_spoken_reaction():
    async def go():
        sv.LIFE = _life()
        assert sv.life_quiet() == (23, 8) and sv.life_ctx().idle_every == 120.0
        r, ok = await sv.voice_act("praise", "good boy", None, {})
        assert ok, r
        await _done()
    _run(go, quiet_from="late", quiet_to=None, idle_every="often")


def test_without_hearing_life_is_off():
    saved = sv.HEAR; sv.HEAR = None
    try: assert sv.life_mode() == "off", sv.life_mode()
    finally: sv.HEAR = saved


def test_the_hand_check_runs_only_while_he_could_move():
    async def go():
        clk = _Clock(); ht = _alive(clk); ht.running = False
        def stop(): ht.stops += 1; ht.running = False; ht.latest = None; ht.fresh = False   # as finger.HandTracker
        ht.stop = stop
        assert await _wait(lambda: ht.running, 1), S.life_why
        page = next(iter(S.clients))
        for why in ("Live off", "a limp joint", "no page"):
            if why == "Live off": S.live = False
            if why == "a limp joint": S.limp = 0x02
            if why == "no page": sv.client_gone(page)
            assert await _wait(lambda: not ht.running, 1), why
            S.live, S.limp = True, 0; S.clients.add(page)
            assert await _wait(lambda: ht.running, 1), why
            at = list(S.cur); S.manual_at = 0.0; clk.t += 600.0                # a move is long due...
            await asyncio.sleep(0.3)
            assert S.life_why == "can't see hands" and _idle() and _off(at[:5]) < 0.01, (why, S.life_why, _idle(), at, S.cur)   # ...not before a fresh look
            ht.fresh = True
            await _until_life_moves(clk)
            assert await _wait(lambda: _idle() and _off(START[:5]) < 0.5, 10), S.cur
        sv.HEAR.s["life_mode"] = "off"
        assert await _wait(lambda: not ht.running, 1)
    _run(go, life_mode="awake", idle_every=30.0)


def test_after_he_gets_up_undo_cant_jump_back_to_an_old_pose():
    async def go():
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        old = list(START[:5]); old[0] = 120.0
        S.voice_undo.clear(); S.voice_undo.append(old)                       # a spoken step from long ago
        clk = _Clock(); _alive(clk); sv.REST_DESCENT_DPS = 60.0              # (only to keep the test short)
        assert await _wait(lambda: not _idle(), 2), S.life_why
        assert await _wait(lambda: _idle() and sv.life_pose() == "perch", 18), (S.tgt, S.life_why)
        r, ok = await sv.voice_act("undo", "undo", None, {})
        assert not ok and r == "nothing to undo" and sv.life_pose() == "perch", (r, S.tgt)
    _run(go, life_mode="awake", idle_every=600.0)


# --------------------------------------------------------------------------- with Appy (appy-link) and the bench review

class _Req:
    """A stand-in aiohttp request from Appy on this computer."""
    def __init__(self, body=None): self.remote, self._b, self.query = "127.0.0.1", body or {}, {}
    async def json(self): return self._b


async def _appy(handler, body=None):
    return json.loads((await handler(_Req(body))).body)


def _appy_on():
    """A fresh Appy link, and test_gestures' _Hear with what /appy/say needs (the real matcher)."""
    import appy_link
    sv.APPY = appy_link.Link()
    h = sv.HEAR; h.matcher = hearing.Matcher("dummy"); h.s.setdefault("pick_confirm", True); h.s.setdefault("awake_window", 6.0)
    h.keep_awake = lambda *a, **k: None; h.catalog = lambda: []


async def _appy_done(jid, secs=40.0):
    assert await _wait(lambda: any(e["kind"] == "done" and e.get("id") == jid for e in sv.APPY.events_since(0)), secs), \
        sv.APPY.events_since(0)
    return [e for e in sv.APPY.events_since(0) if e["kind"] == "done" and e.get("id") == jid][0]


def _with_appy(go, **hear):
    saved = sv.APPY
    try: _run(go, **hear)
    finally: sv.APPY = saved


def test_his_own_moves_are_not_busy_for_appy():
    """Appy waits (up to 20 s) while /appy/state says busy or moving. Anything it asks cuts his own move
    short at once, so his own moves are neither; own_move, life_mode and pose say what he is up to."""
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk)
        st = sv.appy_state()
        assert st["own_move"] is False and st["life_mode"] == "awake" and st["pose"] == "perch", st
        await _until_life_moves(clk)
        assert await _wait(lambda: _off(START[:5]) > 1.5, 5)
        st = sv.appy_state()
        assert st["own_move"] is True and st["busy"] is False and st["moving"] is False, st
        for k in ("live", "awake", "limp", "arm", "page_open", "follow", "held", "voice_mode", "appy_mode", "seq"):
            assert k in st, k
        assert await _wait(_idle, 15)
        r, ok = await sv.voice_gesture("nod", spoken=True); assert ok, r       # what he is told is busy
        assert await _wait(lambda: _off(START[:5]) > 1.5, 5)
        st = sv.appy_state()
        assert st["busy"] is True and st["moving"] is True and st["own_move"] is False, st
        await _done()
        S.cur, S.tgt = _rest(), _rest()
        assert sv.appy_state()["pose"] == "rest"
    _with_appy(go, life_mode="awake", idle_every=30.0)


def test_his_own_moves_need_the_camera_on_his_markers():
    """The hand check only means something while the camera looks at the arm. Turned away (Appy's
    whiteboard), or with what it sees unknown, he makes no moves of his own and stops one under way."""
    async def go():
        clk = _Clock(); _alive(clk)
        sv.V.seen = []                                            # turned away: none of his markers in view
        await _pass(clk, 600.0)
        assert _idle() and S.life_why == "the camera can't see the markers around him", S.life_why
        sv.V.seen = [7, 9]                                        # markers, but not his: still away
        await _pass(clk, 600.0)
        assert _idle() and S.life_why == "the camera can't see the markers around him", S.life_why
        sv.V.seen = None                                          # unknown is not safe either
        await _pass(clk, 600.0)
        assert _idle() and S.life_why == "the camera can't see the markers around him", S.life_why
        sv.V.seen = [2]                                           # one of his in view is enough: life goes on
        task = await _until_life_moves(clk)
        assert await _wait(lambda: _off(START[:5]) > 1.0, 5), S.cur
        sv.V.seen = []
        assert await _wait(task.done, 1.0), "his move went on with the camera turned away"
        held = list(S.cur); await asyncio.sleep(0.6)
        assert _off(held[:5]) < 0.05 and _logged("lost the markers around him"), (held, S.cur)
    _run(go, life_mode="awake", idle_every=30.0)


def test_the_calibration_never_holds_his_own_moves():
    """Live 18 Dec: the pose's mean reprojection flapped at its 3.0px limit with every marker in view, and each
    UNHEALTHY verdict stopped a wave as "the camera lost the markers around him". How well the calibration fits
    is for picks and the CV; his own moves only need the camera looking at him."""
    async def go():
        sv.LOGQ.clear()
        clk = _Clock(); _alive(clk)
        sv.V.pose_health = lambda: (False, "camera pose unreliable: mean reprojection 3.0px (limit 3.0px)")
        sv.V.seen = [0, 1, 2]
        assert sv.markers_seen() and sv.life_gates(time.time()) == "", sv.life_gates(time.time())
        task = await _until_life_moves(clk)
        assert await _wait(lambda: _off(START[:5]) > 1.0, 5), S.cur
        await asyncio.sleep(0.3)
        assert not _logged("lost the markers around him"), "a calibration verdict stopped him"
        assert await _wait(task.done, 15) and not _logged("lost the markers around him"), S.life_why
    _run(go, life_mode="awake", idle_every=30.0)


def test_a_page_roll_during_his_own_move_wins_and_hushes_him():
    """Roll, grip, jaws and the Try buttons are safe during follow, but they are a hand on the controls:
    his own move stops (it sets whole poses, so it would undo the roll) and he keeps still 30 s."""
    async def go():
        clk = _Clock(); _alive(clk)
        task = await _until_life_moves(clk)
        page = next(iter(S.clients))
        await sv.handle(page, {"type": "roll", "angle": 30.0})
        assert await _wait(task.done, 1.0), "his move went on"
        assert await _wait(_idle, 2) and await _wait(lambda: abs(S.cur[4] - 30.0) < 0.5, 5), S.cur
        await asyncio.sleep(0.3)
        assert S.tgt[4] == 30.0 and time.time() - S.manual_at < 5.0 and S.life_why == "you touched the controls", (S.tgt, S.life_why)
        S.manual_at = 0.0
        await sv.handle(page, {"type": "grip", "angle": 90.0})
        assert time.time() - S.manual_at < 1.0
    _run(go, life_mode="awake", idle_every=30.0)


def test_parking_when_already_at_rest_does_not_lift_off_the_desk():
    """Appy's bedtime (and the Rest button) while Dozing has him down on the rest pose: no 60 mm lift
    and back, straight to going limp."""
    async def go():
        _appy_on(); S.speed = 60.0
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        zs, w = _heights(); t0 = time.time()
        try:
            r = await _appy(sv.appy_sleep); assert r["ok"], r
            e = await _appy_done(r["id"])
        finally: w.cancel()
        rest_z = sv.fk(rest, S.cfg)[0][-1][2]
        assert e["ok"] and S.limp & 0x0F == 0x0F, (e, S.limp)
        assert max(zs) < rest_z + 1.0 and time.time() - t0 < 2.0, (max(zs), rest_z, time.time() - t0)
        S.limp = 0; S.cur, S.tgt = list(START), list(START)                    # from elsewhere it still parks
        assert await sv.park()
        assert await _wait(lambda: _off(rest[:4]) < 0.5, 3), S.cur
    _with_appy(go)


def test_after_a_stop_part_way_up_a_reaction_gets_up_first():
    """STOP while he gets up leaves the tool low over the rest pose; a reaction then got "no room
    (the table)" and he stayed down there. Now he gets up from there first, then reacts."""
    async def go():
        sv.LIFE = _life(); S.speed = 120.0
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        rest_z = sv.fk(rest, S.cfg)[0][-1][2]
        r, ok = await sv.voice_act("praise", "good boy", None, {}); assert ok and r.startswith("getting up"), r
        assert await _wait(lambda: _tip() > rest_z + 15.0, 10), _tip()
        await sv.handle(next(iter(S.clients)), {"type": "stop"})
        await asyncio.sleep(0.5)
        assert _idle() and sv.life_pose() == "other" and _tip() < rest_z + sv.REST_ABOVE_MM, (_tip(), S.tgt)
        zs, w = _heights()
        try:
            r, ok = await sv.voice_act("hello", "hello", None, {})
            assert ok and r.startswith("getting up"), r
            assert await _wait(lambda: S.gesture is not None, 20), (S.tgt, r)
            assert await _wait(_idle, 20)
            assert await _wait(lambda: _off(sv.perch_servos()) < 0.5, 3), S.cur     # (the last easing)
        finally: w.cancel()
        assert min(zs) >= rest_z - 0.5, (min(zs), rest_z)
    _run(go, life_mode="dozing")


def test_appy_wake_refused_with_a_hand_in_view():
    """Appy's wake drives to the perch: never with a hand in the camera's view, or one gone less than
    HAND_CLEAR_S ago (the hand check life uses). No hand: it wakes as before."""
    async def go():
        _appy_on(); clk = _Clock(); HT = _alive(clk)
        HT.hand = True; await asyncio.sleep(0.25)
        S.tgt = list(START); S.tgt[0] = 60.0; S.cur = list(S.tgt); before = list(S.tgt)
        r = await _appy(sv.appy_wake)
        assert not r["ok"] and r["id"] is None and r["result"] == "refused: a hand is in view", r
        HT.hand = False; await asyncio.sleep(0.25)                     # gone, but only just
        r = await _appy(sv.appy_wake)
        assert not r["ok"] and r["result"] == "refused: a hand is in view", r
        await asyncio.sleep(0.3); assert S.tgt == before and S.voice_task is None, S.tgt
        S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1
        r = await _appy(sv.appy_wake); assert r["ok"], r
        e = await _appy_done(r["id"])
        assert e["ok"] and "awake" in e["result"], e
    _with_appy(go, life_mode="awake", idle_every=600.0)


def test_appy_wake_never_drives_off_a_pose_a_person_placed():
    """Live on and the arm where a person put it (jogged, a spoken move: life_placed, as Dozing reads
    it): Appy's wake would drive it off to the perch, so it is refused. Live off hands the arm back."""
    async def go():
        _appy_on(); S.speed = 120.0
        S.tgt = list(START); S.tgt[0] = 60.0; S.cur = list(S.tgt); before = list(S.tgt)
        S.life_placed = True
        r = await _appy(sv.appy_wake)
        assert not r["ok"] and r["id"] is None and r["result"].startswith("refused: someone put the arm"), r
        await asyncio.sleep(0.3); assert S.tgt == before and S.live, S.tgt
        S.life_placed = False                                     # his own pose (or at the perch): wakes
        r = await _appy(sv.appy_wake); assert r["ok"], r
        e = await _appy_done(r["id"]); assert e["ok"], e
        S.life_placed = True; S.tgt = list(before); await asyncio.sleep(1.0)
        await sv.handle(next(iter(S.clients)), {"type": "live", "on": False})
        r = await _appy(sv.appy_wake); assert r["ok"], r          # Live off: nobody is driving it
        e = await _appy_done(r["id"]); assert e["ok"] and "awake" in e["result"], e
    _with_appy(go, life_mode="off")


def test_appy_wake_goes_to_a_saved_perch():
    async def go():
        _appy_on(); S.speed = 120.0; S.live = False; S.limp = 0x3F
        perch = list(START[:5]); perch[0] = 110.0; S.cfg["perch"] = perch
        r = await _appy(sv.appy_wake); assert r["ok"], r
        e = await _appy_done(r["id"])
        assert e["ok"] and "his perch" in e["result"], e
        assert await _wait(lambda: _off(perch) < 0.5, 3), S.cur
        del S.cfg["perch"]                                        # none saved: the start pose, as before
        r = await _appy(sv.appy_wake); assert r["ok"], r
        e = await _appy_done(r["id"])
        assert e["ok"] and "the start pose" in e["result"], e
        assert await _wait(lambda: _off(START[:5]) < 0.5, 3), S.cur
    _with_appy(go, life_mode="off")


def test_appy_wave_at_rest_reports_how_it_ended():
    """Asked to wave while down at rest, he gets up and then waves. Appy's "done" comes when the wave
    has finished, and says so, not "getting up to wave"."""
    async def go():
        _appy_on(); sv.LIFE = _life(); S.speed = 120.0
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        r = await _appy(sv.appy_say, {"text": "dummy wave"})
        assert r["ok"] and r["pending"] and r["result"].startswith("getting up"), r
        e = await _appy_done(r["id"])
        assert e["ok"] and e["result"] == "got up and waved", e
        assert S.gesture is None, S.gesture                                         # done means done
        assert await _wait(lambda: _off(sv.perch_servos()) < 0.5, 3), S.cur          # (the last easing)
        S.cur, S.tgt = list(rest), list(rest)                      # a STOP while he gets up: not ok
        r = await _appy(sv.appy_say, {"text": "dummy wave"}); assert r["ok"], r
        await asyncio.sleep(0.6)
        await _appy(sv.appy_stop)
        e = await _appy_done(r["id"])
        assert not e["ok"], e
    _with_appy(go, life_mode="dozing")


# --------------------------------------------------------------------------- spots, the look, and his composite moves (Part B)

def _spot(name, dbase, pitch=None):
    """Save spot `name` dbase joint degrees off the perch's base (in S.cfg only: _run puts it back)."""
    a = sv.joint_angles(sv.perch_servos(), S.cfg)
    if not isinstance(S.cfg.get("spots"), dict): S.cfg["spots"] = {}
    S.cfg["spots"][name] = {"base": a[0] + dbase, "pitch": pitch}


def _planned(plans):
    """Spy on gestures.plan for the rest of the scenario: appends (name, home, frames)."""
    real = sv.gestures.plan
    def spy(name, home, *a, **k): plans.append((name, list(home), k.get("frames"))); return real(name, home, *a, **k)
    sv.gestures.plan = spy
    return lambda: setattr(sv.gestures, "plan", real)


async def _seq(b, timeout=40.0):
    """Start b as a move of his own, as life_tick would, and wait for it; returns its task."""
    sv.life_start(b); task = S.life_task
    await asyncio.wait([task], timeout=timeout)
    assert task.done(), ("seq still running", S.tgt, S.cur)
    return task


def test_setspot_saves_the_direction_and_clearspot_removes_it():
    async def go():
        sv.LOGQ.clear()
        page = next(iter(S.clients))
        sv.V, _ = _eyes()
        pose = list(START); pose[0] = 120.0; pose[3] = 80.0
        S.cur, S.tgt = list(pose), list(pose)
        sv.V.seen = []                                            # facing it, the camera can't see his markers
        await sv.handle(page, {"type": "setspot", "name": "desk"})
        assert "desk" not in (S.cfg.get("spots") or {}) and not sv.CFG_PATH.exists(), S.cfg.get("spots")
        assert _logged('Spot "desk" not saved: the camera can\'t see his markers here')
        sv.V.seen = [0, 1, 2, 3]
        S.limp = 0x01                                             # a relaxed base: its target isn't where it is
        await sv.handle(page, {"type": "setspot", "name": "desk"})
        assert "desk" not in (S.cfg.get("spots") or {}) and not sv.CFG_PATH.exists(), S.cfg.get("spots")
        assert _logged("Spot not saved")
        S.limp = 0
        await sv.handle(page, {"type": "setspot", "name": "kitchen"})     # not one of the spots
        assert "kitchen" not in (S.cfg.get("spots") or {}), S.cfg.get("spots")
        await sv.handle(page, {"type": "setspot", "name": "desk"})
        a = sv.joint_angles(pose, S.cfg)
        want = {"base": round(a[0], 1), "pitch": round(a[3], 1)}
        assert S.cfg["spots"]["desk"] == want and json.loads(sv.CFG_PATH.read_text())["spots"]["desk"] == want, S.cfg["spots"]
        assert _logged(f'Spot "desk" saved here: base {a[0]:.0f}°')
        p = sv.perch_servos(); s = sv.spot_servos("desk")
        assert abs(s[0] - 120.0) < 0.2 and abs(s[3] - 80.0) < 0.2 and s[1:3] == p[1:3] and s[4] == p[4], (s, p)
        aw = sv.spot_servos("desk", away=True)                    # mirrored about the perch's base
        assert abs(aw[0] - (2 * p[0] - 120.0)) < 0.2 and aw[1:] == s[1:], (aw, s)
        S.cfg["spots"]["bench"] = {"base": a[0], "pitch": None}   # no pitch saved: the perch's wrist
        b = sv.spot_servos("bench"); assert abs(b[0] - 120.0) < 0.2 and b[1:] == p[1:], (b, p)
        assert sv.spot_servos("door") is None                     # never saved
        await sv.handle(page, {"type": "clearspot", "name": "desk"})
        assert "desk" not in S.cfg["spots"] and "desk" not in json.loads(sv.CFG_PATH.read_text())["spots"]
        assert sv.spot_servos("desk") is None
    _run(go)


def test_a_spot_outside_the_limits_or_unsaved_skips_the_look():
    """Review Focus 2: no spot, a spot past the base limit, a hand-edited one, or one whose look would take
    the tool down near the table: he skips the look and still greets, from the perch, and nothing raises."""
    cases = ("unsaved", "past the limit", "hand-edited", "too low")
    for case in cases:
        plans = []
        async def go(case=case):
            sv.LOGQ.clear()
            clk = _Clock(); _alive(clk); S.speed = 120.0
            if case == "too low":                                 # a low perch, and the wrist tipped down there
                perch = [90.0, 90.0, 30.0, 100.0, 90.0]; S.cfg["perch"] = perch
                S.cur, S.tgt = perch + [90.0], perch + [90.0]
                low = list(perch); low[3] = 50.0
                assert sv.fk(low + [90.0], S.cfg)[0][-1][2] < 5.0 + sv.gestures.FLOOR_MM
                _spot("desk", 20.0, sv.joint_angles(low, S.cfg)[3])
                assert sv.spot_servos("desk") is not None          # within the limits: the table is the problem
            if case == "past the limit":
                _spot("desk", 80.0); assert sv.spot_servos("desk") is None
            if case == "hand-edited":
                S.cfg["spots"] = {"desk": {"base": "left"}}; assert sv.spot_servos("desk") is None
            perch = sv.perch_servos()
            undo = _planned(plans)
            try: task = await _seq(life.Behaviour("seq", ("wave",), spot="desk", why="test"))
            finally: undo()
            assert not task.cancelled() and task.exception() is None, task
            out = task.result()
            assert out.ok and "waved" in out.text, out
            assert [n for n, _, _ in plans] == ["wave"] and max(abs(a - b) for a, b in zip(plans[0][1][:5], perch)) < 1.0, plans
            assert await _wait(lambda: _off(perch) < 0.5, 3), S.cur
        _run(go, life_mode="dozing", idle_every=600.0)


def test_a_seq_at_rest_rises_first_then_looks_then_gestures():
    plans = []
    async def go():
        clk = _Clock(); _alive(clk); S.speed = 120.0
        sv.REST_DESCENT_DPS = 60.0                                 # (only to keep the test short)
        _spot("desk", 30.0); spot = sv.spot_servos("desk"); assert spot is not None
        rest = _rest(); S.cur, S.tgt = list(rest), list(rest)
        S.life_placed = True
        zs, w = _heights(); undo = _planned(plans)
        try: task = await _seq(life.Behaviour("seq", ("wave", "perk"), spot="desk", why="place: desk"))
        finally: w.cancel(); undo()
        out = task.result()
        assert out.ok, out
        _never_back_down(zs)
        assert [n for n, _, _ in plans] == ["wave", "perk"], plans
        for _, home, frames in plans:                              # both from the spot (the look came first)...
            assert max(abs(a - b) for a, b in zip(home[:5], spot)) < 1.0, (home, spot)
            assert frames is not None                              # ...each jittered on its own (R1)
        assert await _wait(lambda: _off(spot) < 0.5, 3), S.cur     # and he stays facing it
        assert sv.life_pose() == "other" and not S.life_placed
    _run(go, life_mode="dozing", idle_every=600.0)


def _fastest(seen, secs=0.2):
    """The fastest any joint moved over secs, in degrees a second, from (t, servo values) samples."""
    out = 0.0
    for i, (t, a) in enumerate(seen):
        for t2, b in seen[i + 1:]:
            if t2 - t >= secs: out = max(out, max(abs(b[j] - a[j]) for j in range(5)) / (t2 - t)); break
    return out


def test_the_look_is_no_faster_than_LOOK_DPS():
    """A look moves at LOOK_DPS at most, with the slider and the gesture speed flat out. From a pose off the
    perch (shoulder and elbow move too) it is a pose change nobody asked for: REST_DESCENT_DPS."""
    async def go():
        clk = _Clock(); _alive(clk); S.speed = 180.0
        _spot("desk", 60.0); spot = sv.spot_servos("desk")
        for start in ("perch", "placed"):
            if start == "placed":
                S.cur[:5] = S.tgt[:5] = [START[0], START[1] + 12.0, START[2] - 10.0, START[3], START[4]]
                await asyncio.sleep(0.1)
            far = max(abs(spot[i] - S.cur[i]) for i in range(5)); cap = sv.LOOK_DPS if start == "perch" else sv.REST_DESCENT_DPS
            seen = []
            async def watch():
                while True: seen.append((time.time(), list(S.cur))); await asyncio.sleep(0.02)
            w = asyncio.create_task(watch()); t0 = time.time()
            try: task = await _seq(life.Behaviour("seq", (), spot="desk", why="test"))
            finally: w.cancel()
            assert task.result().ok and _off(spot) < 1.0, (start, task.result(), S.cur)
            assert time.time() - t0 >= 0.95 * far / cap, (start, time.time() - t0, far)
            assert 0.5 * cap < _fastest(seen) <= 1.05 * cap, (start, _fastest(seen))
            assert await _wait(lambda: _off(spot) < 0.2, 3)
            S.cur[:5] = S.tgt[:5] = list(START[:5]); await asyncio.sleep(0.1)
    _run(go, life_mode="dozing", idle_every=600.0, gesture_speed=180.0)


def test_a_hand_during_the_look_stops_it_and_eases_back():
    """Review Focus 5, the movement half: a hand during the look, or during a gesture of the seq (a mock),
    stops him where he is, nothing more of the seq runs, and he eases back once it has gone 3 s."""
    for phase in ("look", "mock"):
        plans = []
        async def go(phase=phase):
            sv.LOGQ.clear()
            clk = _Clock(); ht = _alive(clk); S.speed = 120.0
            _spot("appy", 60.0); spot = sv.spot_servos("appy")
            undo = _planned(plans)
            try:
                sv.life_start(life.Behaviour("seq", ("mock", "perk"), spot="appy", why="test")); task = S.life_task
                if phase == "look": assert await _wait(lambda: abs(S.cur[0] - START[0]) > 10.0, 5), S.cur   # well into it
                else: assert await _wait(lambda: S.gesture is not None and _off(spot) > 1.0, 10), (S.cur, spot)
                ht.hand = True
                assert await _wait(task.done, 1.0), "the seq went on with a hand in view"
                assert await _wait(lambda: S.gesture is None, 1.0) and max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 1.0, (S.tgt, S.cur)
                held = list(S.cur); await asyncio.sleep(0.5)
                assert _off(held[:5]) < 0.2 and _off(START[:5]) > 5.0, (held, S.cur)
                assert _logged("Life: a hand came close, stopped")
                assert [n for n, _, _ in plans] == ([] if phase == "look" else ["mock"]), plans    # nothing more of it
                ht.hand = False; await asyncio.sleep(0.3)
                assert _off(held[:5]) < 0.2 and S.life_why == "a hand is in view", S.life_why
                S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1        # gone for 3 s
                assert await _wait(lambda: not _idle(), 2), S.life_why
                assert await _wait(lambda: _idle() and _off(START[:5]) < 0.5, 15), S.cur
                assert sv.life_pose() == "perch" and "perk" not in [n for n, _, _ in plans], plans
            finally: undo()
        _run(go, life_mode="dozing", idle_every=600.0)


def test_a_seq_not_his_own_cancelled_mid_look_or_rise_holds_where_it_is():
    """A seq run as some other voice task (an Appy order: not S.life_task, so voice_cancel() doesn't hold it)
    cancelled mid-look or mid-rise by something other than STOP holds where it is, never finishing the move at
    the slider's speed; and a target the canceller has already set is left alone."""
    for phase, how in (("look", "last page"), ("rise", "another command"), ("look", "new target"), ("rise", "new target")):
        async def go(phase=phase, how=how):
            sv.LIFE = None; S.speed = 180.0
            _spot("desk", 60.0); spot = sv.spot_servos("desk")
            rest = _rest(); rest_z = sv.fk(rest, S.cfg)[0][-1][2]
            if phase == "rise": S.cur, S.tgt = list(rest), list(rest)
            task = S.voice_task = asyncio.create_task(sv.life_seq(life.Behaviour("seq", ("wave",), spot="desk", why="test")))
            await asyncio.sleep(0)
            assert S.life_task is not task and S.rise_task is not task
            if phase == "look": assert await _wait(lambda: abs(S.cur[0] - START[0]) > 10.0, 5), S.cur
            else: assert await _wait(lambda: _tip() > rest_z + 15.0, 10), _tip()
            new = None
            if how == "last page": sv.client_gone(next(iter(S.clients)))
            else:
                sv.voice_cancel()
                if how == "new target": new = list(S.cur[:5]); new[1] += 3.0; S.tgt[:5] = list(new)   # a command's own move
            try: await asyncio.wait_for(task, 2)
            except asyncio.CancelledError: pass
            assert task.cancelled(), task
            if new is not None:
                assert S.tgt[:5] == new, (S.tgt, new)                  # left alone
                return
            assert max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 1.0, (S.tgt, S.cur)
            held = list(S.cur); await asyncio.sleep(0.6)
            assert _off(held[:5]) < 0.2, (phase, how, held, S.cur)       # held, not driven on
            assert _off(spot) > 5.0 and _off(START[:5]) > 1.0, (phase, S.cur)
            assert S.gesture is None
        _run(go, life_mode="dozing")


def test_turn_back_faces_away_from_the_appy_spot():
    for appy, start in ((50.0, "perch"), (-50.0, "perch"), (None, "perch"), (50.0, "desk")):
        plans = []
        async def go(appy=appy, start=start):
            clk = _Clock(); _alive(clk); S.speed = 120.0
            if appy is not None: _spot("appy", appy)
            perch = sv.perch_servos()
            if start == "desk":                                    # facing the desk: back to the perch first
                _spot("desk", -40.0); d = sv.spot_servos("desk"); S.cur, S.tgt = d + [90.0], d + [90.0]
            bases = []
            async def watch():
                while True: bases.append(S.cur[0]); await asyncio.sleep(0.02)
            w = asyncio.create_task(watch()); undo = _planned(plans)
            try: task = await _seq(life.Behaviour("seq", ("turn_back",), spot="appy", away=True, why="you teased him"))
            finally: w.cancel(); undo()
            assert task.result().ok, task.result()
            (name, home, frames), = plans
            assert name == "turn_back" and max(abs(a - b) for a, b in zip(home[:5], perch)) < 1.0, (home, perch)
            away = -1.0 if appy is not None and appy > 0 else 1.0       # the side away from Appy (+1 without one)
            offs = [o["base"] for _, o in frames if "base" in o]
            assert offs and all(v * away > 0 for v in offs), (appy, offs)
            if start == "perch":                                   # no look first: it swung from the perch, one way
                swing = [b - perch[0] for b in bases]
                assert max(v * away for v in swing) > 20.0 and min(v * away for v in swing) > -0.5, (appy, min(swing), max(swing))
            assert await _wait(lambda: _off(perch) < 0.5, 3), S.cur
        _run(go, life_mode="dozing", idle_every=600.0)


def test_a_jittered_mirrored_turn_back_never_leaves_the_joint_limits():
    """facing(vary(turn_back)) at the largest size the mood and the setting allow, from perches near either
    end of the base: every keyframe in the limits, scaled down by plan() where it would not fit, refused
    where even the smallest scale would not. Never sent as it is."""
    J = S.cfg["joints"]
    def inside(s): return all(min(J[i]["min"], J[i]["max"]) - 1e-6 <= s[i] <= max(J[i]["min"], J[i]["max"]) + 1e-6 for i in range(5))
    seen = {"full": 0, "scaled": 0, "refused": 0}
    async def go():
        for base in (20.0, START[0], 120.0, 160.0):
            home = list(START); home[0] = base
            for sign in (1.0, -1.0):
                for seed in range(30):
                    frames = sv.gestures.facing(sv.gestures.vary(("turn_back",), random.Random(seed)), sign)
                    (steps, scale, why), size = sv.plan_gesture("turn_back", home, 1.2, frames)
                    if steps is None: seen["refused"] += 1; continue
                    assert all(inside(t) for _, t in steps), (base, sign, seed)
                    seen["full" if scale >= size - 1e-6 else "scaled"] += 1
        # and for real, from a perch near the base's end with Appy on the other side: what is sent stays inside
        S.cfg["perch"] = [120.0] + list(START[1:5]); S.cur, S.tgt = S.cfg["perch"] + [90.0], S.cfg["perch"] + [90.0]
        clk = _Clock(); _alive(clk); S.speed = 120.0
        _spot("appy", -60.0)
        sent = []
        async def watch():
            while True: sent.append(list(S.tgt)); await asyncio.sleep(0.01)
        w = asyncio.create_task(watch())
        try: task = await _seq(life.Behaviour("seq", ("turn_back",), size=1.2, spot="appy", away=True, why="test"))
        finally: w.cancel()
        assert task.result().ok and "(at " in S.gesture_last, (task.result(), S.gesture_last)
        assert all(inside(s) for s in sent), max(s[0] for s in sent)
        assert max(s[0] for s in sent) > 145.0, max(s[0] for s in sent)     # it did swing toward that end
    _run(go, life_mode="dozing", idle_every=600.0, gesture_size=1.5)
    assert all(seen.values()), seen


# --------------------------------------------------------------------------- presence and Appy reach his life (Parts B, C)

def _hooked(go, **hear):
    """_with_appy, with Appy's presence and words wired into his life as voice_boot wires them."""
    saved = (sv.APPY_ON_PRESENCE, sv.APPY_ON_UNMATCHED)
    sv.APPY_ON_PRESENCE, sv.APPY_ON_UNMATCHED = sv.life_presence, sv.life_appy_said
    try: _with_appy(go, **hear)
    finally: sv.APPY_ON_PRESENCE, sv.APPY_ON_UNMATCHED = saved


def _reports(): return [e for e in sv.APPY.events_since(0) if e["kind"] == "report"]


def _seed(first):
    """A seed whose rng.choice(("shake", "mock")) comes out `first` (a refusal's first draw)."""
    return next(s for s in range(100) if random.Random(s).choice(("shake", "mock")) == first)


def test_presence_reaches_life_and_a_bench_arrival_greets():
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0
        _spot("bench", 40.0); bench = sv.spot_servos("bench")
        started, real = [], sv.life_start
        def spy(b): started.append(b); return real(b)
        sv.life_start = spy
        try:
            assert (await _appy(sv.appy_presence, {"place": "desk"}))["ok"]        # the first after a start: a baseline
            await asyncio.sleep(0.5)
            assert not started and _idle(), started
            assert (await _appy(sv.appy_presence, {"place": "workbench"}))["ok"]   # he sat down at the bench
            assert await _wait(lambda: started, 1.0), S.life_why                    # within a few ticks
        finally: sv.life_start = real
        b = started[0]
        assert b.kind == "seq" and b.spot == "bench" and b.why == "place: workbench", b
        await asyncio.wait([S.life_task], timeout=30)
        assert await _wait(lambda: _off(bench) < 0.5, 3), (S.cur, bench)            # he faced the bench
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_stale_presence_is_unknown_in_the_ctx():
    async def go():
        _appy_on(); sv.LIFE = _life()
        assert sv.life_ctx().place == "unknown"                                    # Appy never said
        sv.APPY.set_presence({"place": "workbench"}, now=time.time() - sv.appy_link.PRESENCE_STALE_S - 1.0)
        assert sv.life_ctx().place == "unknown"
        sv.APPY.set_presence({"place": "workbench"})
        assert sv.life_ctx().place == "workbench"
    _with_appy(go)


def test_focus_mode_is_calm_in_the_ctx():
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); _spot("appy", 50.0)
        assert not sv.life_ctx().calm                                              # no Appy
        sv.APPY.seen("banter"); assert not sv.life_ctx().calm
        sv.APPY.seen("focus"); assert sv.life_ctx().calm
        r = await _appy(sv.appy_say, {"text": "he's such a golden retriever", "intent": "appy_tease"})
        assert r["ok"] and r["result"] == "noted (grudge now 0.20), didn't answer: Appy is in focus mode" and _idle(), r   # focus: no comeback
        sv.APPY.last_seen = time.time() - sv.appy_link.APPY_ALIVE_S - 1.0
        assert not sv.life_ctx().calm                                              # Appy gone: its focus is over
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_a_tease_from_appy_gets_a_reaction_and_a_report():
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        r = await _appy(sv.appy_say, {"text": "he's such a golden retriever", "intent": "appy_tease"})
        assert r["ok"] and r["result"] in [o[1] for o in life.ANSWERS["appy_tease"]], r
        assert sv.life_owns(), "not started as a move of his own"
        task = S.life_task
        assert not _reports()                                                      # reported when it ends
        await asyncio.wait([task], timeout=30)
        assert task.done() and task.result().ok, task
        (e,) = _reports()
        assert e["at"] == "appy" and e["did"] == r["result"] and e["why"] == "you teased him", e
        assert e["mood"]["grudge"] > 0 and e["ok"] is True and e["interrupted"] is False, e
        assert not e.get("refused"), e                                             # only a refusal says refused
        assert e["round"] == 1 and e["ended"] is False, e                         # Appy may answer it (a rally)
        await asyncio.sleep(0.5)
        assert len(_reports()) == 1, _reports()                                    # once
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_a_rally_appys_reply_to_his_report_is_the_next_round_until_he_ends_it():
    """Tudor, 14 Dec: "1 dig by appy, 1 reaction by dummy, 1 reaction by appy could go to another by dummy...". Appy's
    reply_to (the seq of his report) makes the next round, with no 60 s gap; an old or unknown reply_to is a fresh
    line (the gap); his closer says ended, and a reply to that is fresh again."""
    saved = dict(life.RALLY_GO_ON)
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        async def say(intent, reply_to=None):
            n = len(_reports())
            body = {"text": "he's such a golden retriever", "intent": intent}
            if reply_to is not None: body["reply_to"] = reply_to
            r = await _appy(sv.appy_say, body)
            if r["result"].startswith("noted"): return r, None
            t0 = time.time()
            while len(_reports()) == n and time.time() - t0 < 30: await asyncio.sleep(0.05)
            return r, _reports()[-1]
        life.RALLY_GO_ON.update({2: 1.0, 3: 1.0})
        r, e1 = await say("appy_tease"); assert e1 and e1["round"] == 1 and not e1["ended"], (r, e1)
        r, e2 = await say("appy_about", reply_to=e1["seq"]); assert e2 and e2["round"] == 2 and not e2["ended"], (r, e2)
        r, none = await say("appy_tease", reply_to=e1["seq"])                    # an old report: a fresh line, the gap
        assert none is None and r["result"].startswith("noted"), r
        r, none = await say("appy_tease", reply_to="7")                          # not a seq: fresh too
        assert none is None, r
        r, e3 = await say("appy_praise", reply_to=e2["seq"]); assert e3 and e3["round"] == 3 and not e3["ended"], (r, e3)
        assert e3["why"] == "you praised him back", e3
        life.RALLY_GO_ON[4] = 0.0
        r, e4 = await say("appy_tease", reply_to=e3["seq"])                      # he ends it: a closer
        assert e4 and e4["round"] == 4 and e4["ended"] is True, (r, e4)
        assert e4["did"] in [o[1] for o in life.CLOSERS["appy_tease"]], e4
        r, none = await say("appy_tease", reply_to=e4["seq"])                    # ended: a fresh line again
        assert none is None and r["result"].startswith("noted"), r
    try: _hooked(go, life_mode="dozing", idle_every=600.0)
    finally: life.RALLY_GO_ON.clear(); life.RALLY_GO_ON.update(saved)


def test_a_tease_with_a_gate_closed_moves_nothing_and_queues_nothing():
    """A hand in view (or any closed gate) when Appy's dig comes: the grudge rises, he doesn't move, and nothing
    is left to happen once the hand has gone."""
    async def go():
        _appy_on(); clk = _Clock(); ht = _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        ht.hand = True; await asyncio.sleep(0.3)
        r = await _appy(sv.appy_say, {"text": "he's such a golden retriever", "intent": "appy_tease"})
        assert r["ok"] and r["result"] == "noted (grudge now 0.20), didn't answer: a hand is in view" and _idle(), r
        e = sv.LIFE.appy_log[-1]                       # the page's Appy log says the same, with his line
        assert (e["did"], e["why"], e["text"], e["grudge"]) == (None, ["a hand is in view"], "he's such a golden retriever",
                                                                [0.0, 0.2]), e
        ht.hand = False; await asyncio.sleep(0.3); S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1
        await asyncio.sleep(1.0)
        assert sv.life_gates(time.time()) == "" and _idle() and S.cur == START and not _reports(), (S.life_why, S.cur)
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_appys_words_in_dry_run_move_nothing_and_answer_not_ok():
    """Dry run is Tudor testing Appy's link with the arm not acting: a tease or praise still reaches the mood, but
    nothing moves, no report goes out, and /appy/say answers ok: false, as it does for an order in dry run."""
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        for intent, text in (("appy_tease", "he's such a golden retriever"), ("appy_praise", "he did well")):
            clk.t += 61.0                                                          # (a minute apart: each would answer)
            r = await _appy(sv.appy_say, {"text": text, "intent": intent})
            assert not r["ok"] and r["result"] == "not done: DUMMY's voice is in dry run (his voice settings)", r
        assert abs(sv.LIFE.mood.grudge_now() - 0.05) < 5e-3, sv.LIFE.mood.grudge_now()   # +0.2 then -0.15: heard
        await asyncio.sleep(0.5)
        assert _idle() and S.cur == START and not _reports(), (S.voice_task, S.cur, _reports())
        r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"})
        assert not r["ok"] and "dry run" in r["result"] and _idle(), r            # an order: as before
    _hooked(go, life_mode="dozing", idle_every=600.0, dry_run=True)


def test_an_intent_appy_doesnt_know_is_talk_never_an_order():
    """Fail-closed: a misspelt or newer intent is neither Tudor's order nor Appy's, so nothing it says is acted on
    (no hand gate would have applied to it as Tudor's), and life doesn't answer it either."""
    async def go():
        _appy_on(); clk = _Clock(); ht = _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        ht.hand = True; await asyncio.sleep(0.3)
        r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_owm"})
        assert r["cmd"] == "hello" and not r["ok"] and "not an order" in r["result"], r
        r = await _appy(sv.appy_say, {"text": "Dummy could pick up the pliers", "intent": "appy_abuot"})
        assert r["cmd"] == "pick" and not r["ok"] and "not an order" in r["result"], r
        await asyncio.sleep(0.3)
        assert _idle() and S.cur == START and S.pick_task is None and not _reports(), (S.voice_task, S.cur)
        assert sv.LIFE.mood.grudge_now() == 0.0
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_a_second_tease_within_a_minute_only_raises_the_grudge():
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        r = await _appy(sv.appy_say, {"text": "he's such a golden retriever", "intent": "appy_tease"})
        assert r["ok"] and not r["result"].startswith("noted"), r
        await asyncio.wait([S.life_task], timeout=30)
        g = sv.LIFE.mood.grudge_now()
        clk.t += 30.0
        r = await _appy(sv.appy_say, {"text": "what a puppy", "intent": "appy_tease"})
        assert r["ok"] and r["result"] == (f"noted (grudge now {sv.LIFE.mood.grudge_now():.2f}), "
                                           "didn't answer: answered Appy 30 s ago (once every 60 s)"), r
        assert sv.LIFE.mood.grudge_now() > g and _idle(), (g, S.voice_task)
        await asyncio.sleep(0.5)
        assert _idle() and len(_reports()) == 1, _reports()
        clk.t += 31.0                                                               # a minute after the first
        r = await _appy(sv.appy_say, {"text": "golden retriever", "intent": "appy_tease"})
        assert r["ok"] and not r["result"].startswith("noted") and sv.life_owns(), r
        await asyncio.wait([S.life_task], timeout=30)
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_appy_own_wave_with_a_high_grudge_is_refused_with_a_shake_and_reported():
    plans = []
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0
        _spot("appy", 50.0); appy = sv.spot_servos("appy")
        for _ in range(4): sv.LIFE.mood.feed("appy_tease")                         # grudge 0.8
        sv.LIFE.rng = random.Random(_seed("shake"))
        undo = _planned(plans)
        try:
            r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"})
            assert r["ok"] and r["pending"], r
            assert sv.life_owns()                                                  # watched as his own: a hand stops it
            e = await _appy_done(r["id"])
        finally: undo()
        assert not e["ok"] and e["result"] == "refused: refused and shook his head at you", e
        assert [n for n, _, _ in plans] == ["shake"], plans                        # no wave
        assert max(abs(a - b) for a, b in zip(plans[0][1][:5], appy)) < 1.0, (plans[0][1], appy)   # at Appy
        (rep,) = _reports()
        assert rep["did"] == "refused and shook his head at you" and rep["why"] == "you ordered him about", rep
        assert rep["at"] == "appy" and rep["ok"] is True and rep["interrupted"] is False and rep["refused"] is True, rep
        assert rep["mood"]["grudge"] >= 0.6, rep
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_a_hand_during_a_mock_reports_interrupted():
    """Review Focus 5, the report half: a hand during his rise, his look or his mock, and STOP during the look
    of an answer to Appy, each end in one report that says he was stopped."""
    rep = {"did": "mocked you", "why": "you teased him", "at": "appy"}
    for phase in ("rise", "look", "mock", "answer"):
        async def go(phase=phase):
            _appy_on(); clk = _Clock(); ht = _alive(clk); S.speed = 120.0
            _spot("appy", 60.0); spot = sv.spot_servos("appy")
            rest = _rest(); rest_z = sv.fk(rest, S.cfg)[0][-1][2]
            if phase == "rise": S.cur, S.tgt = list(rest), list(rest)
            if phase == "answer":
                r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"})   # a tilt at Appy first
                assert r["ok"] and r["pending"], r
                task = S.voice_task
            else:
                sv.life_start(life.Behaviour("seq", ("mock",), spot="appy", why="you teased him", report=dict(rep)))
                task = S.life_task
            if phase == "rise": assert await _wait(lambda: _tip() > rest_z + 15.0, 10), _tip()
            elif phase == "mock": assert await _wait(lambda: S.gesture is not None and _off(spot) > 1.0, 10), (S.cur, spot)
            else: assert await _wait(lambda: abs(S.cur[0] - START[0]) > 10.0, 5), S.cur
            assert not _reports()
            if phase == "answer": await _appy(sv.appy_stop)
            else: ht.hand = True
            assert await _wait(task.done, 1.0), (phase, "went on")
            assert await _wait(lambda: _reports(), 1.0), phase
            await asyncio.sleep(0.5)
            (e,) = _reports()
            did = "did it, with a tilt toward you first" if phase == "answer" else "mocked you"
            assert e["did"] == f"{did}, but was stopped partway" and e["at"] == "appy", (phase, e)
            assert e["ok"] is False and e["interrupted"] is True and "grudge" in e["mood"], (phase, e)
            if phase == "answer":
                d = [x for x in sv.APPY.events_since(0) if x["kind"] == "done" and x["id"] == r["id"]]
                assert d and not d[0]["ok"], d
        _with_appy(go, life_mode="dozing", idle_every=600.0)


def test_appy_own_never_starts_with_a_hand_in_view_plain_or_with_attitude():
    """Appy never moves the arm near Tudor's hands: its own order, with attitude or plain (Appy in focus), is
    refused with a hand in view (and for 3 s after), blind, or with life off. Tudor's ask relayed by Appy is not."""
    for how in ("attitude", "plain", "life off"):
        async def go(how=how):
            _appy_on(); clk = _Clock(); ht = _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
            if how == "plain": sv.APPY.seen("focus")                              # focus: no attitude
            async def own(): return await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"})
            if how == "life off":
                r = await own()
                assert not r["ok"] and "no hand check" in r["result"] and _idle() and S.cur == START, r
            else:
                ht.hand = True; await asyncio.sleep(0.3)
                r = await own()
                assert not r["ok"] and "a hand is in view" in r["result"] and _idle() and S.cur == START, r
                ht.hand = False; await asyncio.sleep(0.3)
                r = await own()
                assert not r["ok"] and "a hand is in view" in r["result"] and _idle(), r   # gone, but not 3 s yet
                S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1
                ht.fresh = False; ht.latest = finger.Observation(time.time() - 2.0)
                r = await own()
                assert not r["ok"] and "can't see hands" in r["result"] and _idle(), r
                ht.fresh = True; await asyncio.sleep(0.3)
                if how == "plain": sv.APPY.seen("focus")
                r = await own(); assert r["ok"], r                               # all clear: it goes
                assert (await _appy_done(r["id"]))["ok"]
                assert not _reports() if how == "plain" else len(_reports()) == 1, _reports()
                ht.hand = True; await asyncio.sleep(0.3)
            assert await _wait(_idle, 15), S.cur
            r = await _appy(sv.appy_say, {"text": "Dummy, wave"})                # Tudor's ask, relayed: as before
            assert r["ok"], r
            assert (await _appy_done(r["id"]))["ok"]
        _with_appy(go, life_mode="off" if how == "life off" else "dozing", idle_every=600.0)


def test_a_hand_mid_appy_own_stops_it_and_he_eases_back():
    """A hand coming into view during Appy's own order stops it where it is, as it stops his own moves: the job
    ends not ok, an attitude's report says it was stopped, and once the hand has gone 3 s he eases back."""
    for how in ("attitude", "plain", "plain at rest", "plain after rising"):
        async def go(how=how):
            sv.LOGQ.clear()
            _appy_on(); clk = _Clock(); ht = _alive(clk); S.speed = 120.0
            _spot("appy", 60.0); spot = sv.spot_servos("appy"); perch = sv.perch_servos()
            rest = _rest(); rest_z = sv.fk(rest, S.cfg)[0][-1][2]
            if how != "attitude": sv.APPY.seen("focus")                           # focus: a plain wave
            if how.startswith("plain a"): S.cur, S.tgt = list(rest), list(rest)
            r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"})
            assert r["ok"] and r["pending"], r
            if how == "attitude": assert await _wait(lambda: abs(S.cur[0] - START[0]) > 10.0, 5), S.cur      # the look
            elif how != "plain at rest":                                                                   # the wave
                assert await _wait(lambda: S.gesture is not None and _off(START[:5]) > 1.5, 20), S.cur
            else: assert await _wait(lambda: _tip() > rest_z + 15.0, 10), _tip()                            # the rise
            ht.hand = True
            e = await _appy_done(r["id"], 2.0)
            assert not e["ok"], e
            assert await _wait(lambda: S.gesture is None and _idle(), 1.0) and max(abs(S.tgt[i] - S.cur[i]) for i in range(5)) < 1.0, (S.tgt, S.cur)
            held = list(S.cur); await asyncio.sleep(0.5)
            assert _off(held[:5]) < 0.2 and _off(perch) > 1.0 and _logged("Life: a hand came close, stopped"), (held, S.cur)
            if how == "attitude":
                (rep,) = _reports()
                assert rep["did"] == "did it, with a tilt toward you first, but was stopped partway", rep
                assert rep["ok"] is False and rep["interrupted"] is True, rep
            ht.hand = False; await asyncio.sleep(0.3)
            assert _off(held[:5]) < 0.2, S.cur                                     # gone, but not 3 s yet
            S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1
            assert await _wait(lambda: not _idle(), 2), S.life_why
            assert await _wait(lambda: _idle() and _off(perch) < 0.5, 20), S.cur
            assert sv.life_pose() == "perch" and _off(spot) > 5.0
        _with_appy(go, life_mode="dozing", idle_every=600.0)


def test_good_boy_heard_by_both_ears_moves_once_and_feeds_once():
    """Review Focus 4: in banter DUMMY's ear forwards "good boy" to Appy and feeds the mood (+0.25); Appy's relay
    of it (tudor_asked) within 3 s dances without feeding it again. A relay the ear didn't hear feeds as before."""
    plans = []
    async def go():
        _appy_on(); sv.LIFE = _life(); S.speed = 120.0
        sv.APPY.seen("banter")
        undo = _planned(plans)
        try:
            await sv.voice_event({"kind": "command", "cmd": "praise", "say": "good boy", "text": "Good boy!", "wake": False,
                                  "gen": sv.HEAR.gen, "source": "vad"})
            assert S.tgt == START and _idle() and not plans, S.voice_task          # forwarded: Appy decides
            assert any(e["kind"] == "heard" for e in sv.APPY.events_since(0))
            assert abs(sv.LIFE.mood.score_now() - 0.25) < 1e-3, sv.LIFE.mood.score_now()
            r = await _appy(sv.appy_say, {"text": "good boy"}); assert r["ok"], r
            await _appy_done(r["id"])
            assert abs(sv.LIFE.mood.score_now() - 0.25) < 1e-3, sv.LIFE.mood.score_now()   # fed once
            assert len(plans) == 1, plans                                           # moved once
            r = await _appy(sv.appy_say, {"text": "good boy"}); assert r["ok"], r   # only Appy heard this one
            await _appy_done(r["id"])
            assert abs(sv.LIFE.mood.score_now() - 0.5) < 1e-3, sv.LIFE.mood.score_now()
        finally: undo()
    _with_appy(go, life_mode="dozing")


def test_appy_about_with_a_command_phrase_is_never_an_order():
    plans = []
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        undo = _planned(plans)
        try:
            r = await _appy(sv.appy_say, {"text": "Dummy could pick up the pliers", "intent": "appy_about"})
            answers = {did: names for names, did, _ in life.ANSWERS["appy_about"]}
            assert r["cmd"] == "pick" and r["ok"] and r["result"] in answers, r       # talk: a tilt (one of his)
            did = answers[r["result"]]
            await asyncio.wait([S.life_task], timeout=30)
            r = await _appy(sv.appy_say, {"text": "Dummy could pick up the pliers if he tried", "intent": "appy_about"})
            assert r["ok"] and r["result"].startswith("noted") and _idle(), r      # within its minute: nothing
            await asyncio.sleep(0.3)
        finally: undo()
        assert [n for n, _, _ in plans] == list(did) and S.pick_task is None and S.held is None, plans
        r = await _appy(sv.appy_say, {"text": "Dummy, up 5 cm", "intent": "appy_own"})
        assert not r["ok"] and "gestures" in r["result"], r                        # Appy's own move order: as before
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_without_life_the_hooks_stay_none():
    for has_life in (False, True):
        async def go(has_life=has_life):
            h = sv.HEAR
            saved = (sv.life, sv.APPY_ON_PRESENCE, sv.APPY_ON_UNMATCHED, sv.LOOP, sys.modules.get("hearing"))
            sv.LIFE = sv.APPY_ON_PRESENCE = sv.APPY_ON_UNMATCHED = None
            if not has_life: sv.life = None
            sys.modules["hearing"] = None                         # no microphone in a test: Hearing can't load
            try:
                sv.voice_boot()
                sv.HEAR = h
                if has_life:
                    assert sv.LIFE is not None and sv.APPY_ON_PRESENCE is sv.life_presence \
                        and sv.APPY_ON_UNMATCHED is sv.life_appy_said
                    return
                assert sv.LIFE is None and sv.APPY_ON_PRESENCE is None and sv.APPY_ON_UNMATCHED is None
                _appy_on()
                r = await _appy(sv.appy_say, {"text": "he's such a golden retriever", "intent": "appy_tease"})
                assert not r["ok"] and r["kind"] == "unknown", r                   # Appy's old answers
                r = await _appy(sv.appy_say, {"text": "Dummy, pick up the pliers", "intent": "appy_tease"})
                assert not r["ok"] and "not an order" in r["result"], r
                assert (await _appy(sv.appy_presence, {"place": "workbench"}))["ok"] and _idle()
            finally:
                sv.life, sv.APPY_ON_PRESENCE, sv.APPY_ON_UNMATCHED, sv.LOOP, sys.modules["hearing"] = saved
        _with_appy(go)


def test_after_a_look_his_next_move_takes_him_back_to_the_perch():
    """He stays facing the spot "until the next behaviour or settling": the next move of his own that comes due
    there is the way back to the perch, at REST_DESCENT_DPS, through the same gates (none while blind; Appy's focus
    doesn't hold it, easing back isn't seeking attention). After a seq of his own (Awake, in focus) and after an
    answer to Appy (Dozing, before its settle)."""
    for mode, who in (("awake", "his own"), ("dozing", "answer")):
        async def go(mode=mode, who=who):
            _appy_on(); clk = _Clock(); ht = _alive(clk); S.speed = 180.0
            _spot("appy", 30.0); spot = sv.spot_servos("appy"); perch = sv.perch_servos()
            if who == "his own": await _seq(life.Behaviour("seq", ("perk",), spot="appy", why="test"))
            else:
                r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"}); assert r["ok"], r
                assert (await _appy_done(r["id"]))["ok"]
            assert await _wait(lambda: _off(spot) < 0.5, 3) and sv.life_pose() == "other" and not S.life_placed, S.cur
            if mode == "awake":                                                    # (Dozing would settle meanwhile)
                ht.fresh = False; ht.latest = finger.Observation(time.time() - 2.0)   # blind: he stays
                await _pass(clk, 300.0, step=10.0)
                assert _idle() and _off(spot) < 0.5 and S.life_why == "can't see hands", (S.life_why, S.cur)
                ht.fresh = True; await asyncio.sleep(0.3)
                sv.APPY.seen("focus"); assert sv.life_ctx().calm                   # calm: back all the same
            kinds, real = [], sv.LIFE.step
            def spy(ctx): b = real(ctx); kinds.append(b and b.kind); return b
            sv.LIFE.step = spy
            seen = []
            async def watch():
                while True: seen.append((time.time(), list(S.cur))); await asyncio.sleep(0.02)
            w = asyncio.create_task(watch())
            try:
                assert await _pass(clk, 100.0, step=2.0, until=lambda: not _idle()), S.life_why
                assert await _wait(lambda: _idle() and _off(perch) < 0.5, 15), S.cur
            finally: w.cancel()
            assert [k for k in kinds if k] == ["back"], kinds                     # not a settle, not an idle there
            assert sv.life_pose() == "perch" and _fastest(seen) <= 1.05 * sv.REST_DESCENT_DPS, _fastest(seen)
        _with_appy(go, life_mode=mode, idle_every=30.0)


# --------------------------------------------------------------------------- the final review's fixes

def _placed_off_perch():
    """The arm where a person put it, off the perch: 15 servo degrees round on the base."""
    there = list(START); there[0] += 15.0
    S.cur, S.tgt = list(there), list(there); S.life_placed = True
    assert sv.life_pose() == "other"
    return there


def test_a_pose_a_person_placed_stays_put_for_places_and_appy():
    """A person put him there (life_placed, off the perch): no place reaction, no comeback to Appy's dig, praise or
    mention, and no order of Appy's own moves him. The mood still hears Appy."""
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0
        _spot("bench", 40.0); _spot("appy", 50.0)
        there = _placed_off_perch()
        started, real = [], sv.life_start
        def spy(b): started.append(b); return real(b)
        sv.life_start = spy
        try:
            assert (await _appy(sv.appy_presence, {"place": "desk"}))["ok"]            # a baseline
            assert (await _appy(sv.appy_presence, {"place": "workbench"}))["ok"]       # a place reaction would come
            await asyncio.sleep(0.6)
            assert not started and _idle() and _off(there) < 0.01, (started, S.cur)
            for intent in ("appy_tease", "appy_praise", "appy_about"):
                clk.t += 61.0
                r = await _appy(sv.appy_say, {"text": "what a golden retriever", "intent": intent})
                assert r["ok"] and r["result"].startswith("noted") and _idle(), (intent, r)
            assert sv.LIFE.mood.grudge_now() > 0                                        # the dig still stung
            clk.t += 61.0
            r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"})
            assert not r["ok"] and "put somewhere by hand" in r["result"], r
            await asyncio.sleep(0.5)
            assert not started and _idle() and _off(there) < 0.01 and not _reports(), (started, S.cur, _reports())
            assert S.life_placed
        finally: sv.life_start = real
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_appy_never_moves_him_while_he_holds_something_or_waits_for_yes():
    """Holding something (after a pick), Appy's own "Dummy, dance" would open the gripper on it: refused, and so are
    the comebacks to its words. With a pick waiting for Tudor's yes, Appy's order is refused and the question stays."""
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        S.held = {"x": 0.0, "y": 200.0, "name": "pliers"}
        for text in ("Dummy, dance", "Dummy, wave"):
            r = await _appy(sv.appy_say, {"text": text, "intent": "appy_own"})
            assert not r["ok"] and "holding something" in r["result"] and _idle(), r
        r = await _appy(sv.appy_say, {"text": "what a golden retriever", "intent": "appy_tease"})
        assert r["ok"] and r["result"].startswith("noted") and _idle(), r
        await asyncio.sleep(0.5)
        assert _idle() and S.cur == START and not _reports(), (S.cur, _reports())
        S.held = None
        fut = asyncio.get_running_loop().create_future()
        S.voice_ask = {"what": "pick up the pliers", "until": time.time() + 30.0, "fut": fut}
        try:
            r = await _appy(sv.appy_say, {"text": "Dummy, dance", "intent": "appy_own"})
            assert not r["ok"] and "waiting for yes" in r["result"] and _idle(), r
            assert S.voice_ask is not None and not fut.done(), "Appy's joke answered Tudor's question"
        finally: S.voice_ask = None; fut.cancel()
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_appys_own_dance_never_counts_as_tudors_praise():
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 180.0; _spot("appy", 30.0)
        r = await _appy(sv.appy_say, {"text": "Dummy, dance", "intent": "appy_own"})
        assert r["ok"], r
        assert (await _appy_done(r["id"], 60.0))["ok"]
        assert sv.LIFE.mood.score_now() == 0.0 and not sv.LIFE.mood.events, list(sv.LIFE.mood.events)
        saved = json.loads(sv.LIFE_PATH.read_text())
        assert not any(e["what"] == "praise" for e in saved["events"]), saved
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_a_seq_stops_between_steps_once_the_last_page_has_gone():
    """The last page closing between two of a seq's gestures (when voice_cancel has only the finished one to cancel):
    the next step doesn't start. Both his own seq and an answer to Appy."""
    for mine in (True, False):
        plans = []
        async def go(mine=mine):
            clk = _Clock(); _alive(clk); S.speed = 120.0
            real_hands = sv.life_hands; sv.life_hands = lambda mode: None      # (the tracker stays on: only the page goes)
            undo = _planned(plans)
            try:
                b = life.Behaviour("seq", ("nod", "shake"), why="test")
                if mine: sv.life_start(b); task = S.life_task
                else: task = S.voice_task = asyncio.create_task(sv.life_seq(b))
                assert await _wait(lambda: S.gesture is not None, 5), "no nod"
                S.clients.clear()                                              # gone, but nothing was cancelled
                assert await _wait(task.done, 10), "went on"
            finally: sv.life_hands = real_hands; undo()
            out = task.result()
            assert not out.ok and "no page is open" in out.text, out
            assert [n for n, _, _ in plans] == ["nod"], plans
        _run(go, life_mode="dozing", idle_every=600.0)


def test_debug_no_limits_reaches_a_seqs_check_between_steps():
    """14 Dec e2e: No limits on, Live switched by hand (the hush), then Appy's dig: the gates let the answer start, but
    the seq's own check between steps still stopped it ("you touched the controls"). That check follows the debug
    switches too: No limits drops its hush, no hand check drops its hand; with them off both stop it as before."""
    for timing, hands, stop in ((False, False, "you touched the controls"), (True, False, "a hand came close"), (True, True, "")):
        plans = []
        async def go(timing=timing, hands=hands, stop=stop):
            clk = _Clock(); _alive(clk); S.speed = 120.0
            real_hands = sv.life_hands; sv.life_hands = lambda mode: None
            undo = _planned(plans)
            try:
                b = life.Behaviour("seq", ("nod", "shake"), why="test")
                sv.life_start(b); task = S.life_task
                assert await _wait(lambda: S.gesture is not None, 5), "no nod"
                S.debug_timing, S.debug_hands = timing, hands
                S.manual_at = time.time()                                       # the hush, as a page touch leaves it
                if timing: S.hand_at = time.time()                              # and a hand seen just now
                assert await _wait(task.done, 15), "never ended"
            finally: sv.life_hands = real_hands; undo(); S.debug_timing = S.debug_hands = False
            out = task.result()
            if stop: assert not out.ok and stop in out.text and [n for n, _, _ in plans] == ["nod"], (out, plans)
            else: assert out.ok and [n for n, _, _ in plans] == ["nod", "shake"], (out, plans)
        _run(go, life_mode="dozing", idle_every=600.0)


def test_appy_watch_reports_a_task_that_raised_as_not_ok():
    async def go():
        _appy_on()
        async def boom(): raise RuntimeError("the arm fell over")
        t = asyncio.create_task(boom()); await asyncio.wait([t])
        jid = sv.APPY.new_job("dance")
        await sv.appy_watch(jid, {"cmd": "dance", "ok": True, "result": "danced"}, [t], S.pick_task)
        e = await _appy_done(jid, 1.0)
        assert not e["ok"] and "the arm fell over" in e["result"], e
    _with_appy(go)


def test_a_place_greeting_waits_out_a_hand_but_not_another_gate():
    """Spec: with a hand in reach the greeting waits (up to PLACE_WAIT_S) for it to leave. Any other closed gate
    (here: holding something) drops it, not queued."""
    for gate in ("hand", "held"):
        async def go(gate=gate):
            _appy_on(); clk = _Clock(); ht = _alive(clk); S.speed = 120.0; _spot("bench", 40.0)
            assert sv.life_ctx("a hand is in view").hand and not sv.life_ctx("holding something").hand
            assert (await _appy(sv.appy_presence, {"place": "desk"}))["ok"]               # a baseline
            if gate == "hand": ht.hand = True
            else: S.held = {"x": 0.0, "y": 200.0, "name": "pliers"}
            await asyncio.sleep(0.3)
            assert (await _appy(sv.appy_presence, {"place": "workbench"}))["ok"]
            await asyncio.sleep(0.5); assert _idle(), S.life_why
            if gate == "hand":
                ht.hand = False; await asyncio.sleep(0.3); S.hand_at = time.time() - sv.HAND_CLEAR_S - 0.1
                assert await _wait(sv.life_owns, 2), S.life_why                            # greeted once it left
                assert await _wait(_idle, 30)
            else:
                S.held = None
                await asyncio.sleep(1.0)
                assert _idle() and S.cur == START, (S.life_why, S.cur)                     # dropped
        _hooked(go, life_mode="dozing", idle_every=600.0)


def test_a_place_greeting_is_saved_so_a_restart_wont_greet_twice():
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0
        assert (await _appy(sv.appy_presence, {"place": "doorway", "first_today": True, "away_s": 40000.0}))["ok"]
        assert await _wait(lambda: sv.life_owns(), 2), S.life_why
        assert json.loads(sv.LIFE_PATH.read_text())["greeted"] == "2026-01-01"
        await asyncio.wait([S.life_task], timeout=30)
    _hooked(go, life_mode="dozing", idle_every=600.0)


# --------------------------------------------------------------------------- the 13 Dec QA's fixes

def test_appy_own_never_moves_him_while_follow_is_on():
    """As with his own moves: follow on (Tudor drives him by hand), Appy's own order is refused, even with the
    finger out of view for a moment (no hand seen)."""
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0
        sv.follow_tick = lambda now: None          # follow on, nothing to follow (no finger seen); TG._run restores it
        S.follow = True; S.life_placed = True      # as follow_on() leaves it (at the perch)
        sv.APPY.seen("focus")                      # focus: Appy's order would be played plainly
        try:
            r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"})
            moved = await _wait(lambda: _off(START[:5]) > 1.0, 1.0)
        finally: S.follow = False
        assert not r["ok"] and "follow is on" in r["result"] and not moved and _idle(), (r, moved)
    _with_appy(go, life_mode="dozing", idle_every=600.0)


def test_told_to_rest_appy_gets_him_up_for_nothing_until_tudor_speaks():
    """Tudor's rest wins: down at rest after "Dummy, rest", Appy's own order is refused ("resting"), its dig only
    reaches the mood, and a place event does nothing. Tudor's own word gets him up again."""
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0); _spot("bench", 40.0)
        rest = _rest()
        S.cur, S.tgt = list(rest), list(rest)
        S.life_placed = True; sv.LIFE.told_to_rest()               # what "Dummy, rest" leaves behind
        assert sv.life_pose() == "rest"
        r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"})
        assert not r["ok"] and "resting" in r["result"], r
        r = await _appy(sv.appy_say, {"text": "he's such a golden retriever", "intent": "appy_tease"})
        assert r["ok"] and r["result"].startswith("noted"), r
        assert (await _appy(sv.appy_presence, {"place": "desk"}))["ok"]
        assert (await _appy(sv.appy_presence, {"place": "workbench"}))["ok"]
        await _pass(clk, 600.0)
        assert _idle() and _off(rest) < 0.01 and not _reports(), (S.voice_task, S.cur, _reports())
        r, ok = await sv.voice_act("slower", "slower", None, {}); assert ok, r     # Tudor speaks: he gets up again
        assert await _wait(lambda: not _idle(), 2), S.life_why
        sv.voice_cancel()
    _hooked(go, life_mode="awake", idle_every=600.0)


def test_with_life_crashed_appy_starts_no_move():
    """Life crashed (no moves of his own): Appy's tease is only noted and its own order refused, nothing starts
    (so nothing is cut 0.2 s later, and no "stopped partway" report)."""
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        def boom(ctx): raise RuntimeError("test")
        sv.LIFE.step = boom
        assert await _wait(lambda: S.life_why == "life crashed", 2), S.life_why
        r = await _appy(sv.appy_say, {"text": "he's such a golden retriever", "intent": "appy_tease"})
        assert r["ok"] and r["result"].startswith("noted") and _idle(), r
        r = await _appy(sv.appy_say, {"text": "Dummy, wave", "intent": "appy_own"})
        assert not r["ok"] and "life crashed" in r["result"] and _idle(), r
        await asyncio.sleep(0.5)
        assert S.cur == START and not _reports(), (S.cur, _reports())
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_a_bench_greeting_waits_out_a_hand_that_leaves_late_in_the_wait():
    """The hand gate holds HAND_CLEAR_S after the hand has gone: a hand leaving 8 s into the 10 s wait still greets."""
    async def go():
        _appy_on(); clk = _Clock(); ht = _alive(clk); S.speed = 120.0; _spot("bench", 40.0)
        assert (await _appy(sv.appy_presence, {"place": "desk"}))["ok"]                   # a baseline
        ht.hand = True; await asyncio.sleep(0.3)
        assert (await _appy(sv.appy_presence, {"place": "workbench"}))["ok"]
        clk.t += 8.0; ht.hand = False                                                     # Life's clock: 8 s in
        async def tick():                                                                 # and on with real time
            while True: clk.t += 0.05; await asyncio.sleep(0.05)
        ticking = asyncio.create_task(tick())
        try: greeted = await _wait(sv.life_owns, sv.HAND_CLEAR_S + 2.0)
        finally: ticking.cancel()
        assert greeted, (S.life_why, clk.t)
        assert await _wait(_idle, 30)
        assert life.HAND_HOLD_S > sv.HAND_CLEAR_S                                          # Life's wait outlasts it
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_in_dry_run_where_tudor_is_moves_nothing():
    """Dry run: nothing Appy causes moves him, a place reaction neither (the place is still known)."""
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("bench", 40.0)
        started, real = [], sv.life_start
        def spy(b): started.append(b); return real(b)
        sv.life_start = spy
        try:
            assert (await _appy(sv.appy_presence, {"place": "desk"}))["ok"]
            assert (await _appy(sv.appy_presence, {"place": "workbench"}))["ok"]
            assert (await _appy(sv.appy_presence, {"place": "doorway", "first_today": True, "away_s": 40000.0}))["ok"]
            await asyncio.sleep(1.0)
            assert not started and _idle() and S.cur == START, (started, S.cur)
            assert sv.life_ctx().place == "doorway" and sv.LIFE.mood.greeted == ""          # known; not greeted
        finally: sv.life_start = real
    _hooked(go, life_mode="dozing", idle_every=600.0, dry_run=True)


def test_a_comeback_cancelled_before_it_ever_ran_still_reports_once():
    """R3, however it ends: a STOP in the same loop turn as Appy's dig (or its own order with attitude) cancels the
    task before life_seq has run; Appy, told "mocked you", still gets exactly one "stopped partway" report."""
    for what in ("tease", "own"):
        async def go(what=what):
            _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
            body = {"text": "he's such a golden retriever", "intent": "appy_tease"} if what == "tease" \
                else {"text": "Dummy, wave", "intent": "appy_own"}
            r = await _appy(sv.appy_say, body); assert r["ok"], r
            task = S.voice_task
            sv.voice_cancel()                                   # no await since: the task never ran
            assert await _wait(task.done, 1.0) and task.cancelled(), task
            assert await _wait(lambda: _reports(), 1.0), what
            await asyncio.sleep(0.3)
            (e,) = _reports()
            assert e["ok"] is False and e["interrupted"] is True and e["did"].endswith(", but was stopped partway"), e
        _hooked(go, life_mode="dozing", idle_every=600.0)


def test_one_good_boy_heard_by_both_ears_feeds_once_whichever_comes_first():
    """Appy's relay of "good boy" comes after a model turn (up to about 30 s), or before DUMMY's own ear: fed once
    either way. Two said (the ear heard both) are two lifts; a relay 30 s on is a new one."""
    ear = {"kind": "command", "cmd": "praise", "say": "good boy", "text": "Good boy!", "wake": False, "source": "vad"}
    for order in ("ear, relay 25 s later", "relay, ear", "ear, ear, relay, relay", "ear, relay 31 s later"):
        async def go(order=order):
            _appy_on(); sv.LIFE = _life(); S.speed = 120.0
            sv.APPY.seen("banter")
            async def hear(): await sv.voice_event(dict(ear, gen=sv.HEAR.gen))
            async def relay():
                r = await _appy(sv.appy_say, {"text": "good boy"}); assert r["ok"], r
                await _appy_done(r["id"])
            def later(secs):                                    # (the ear's hearings, secs ago)
                S.life_fed[("ear", "praise")] = [t - secs for t in S.life_fed[("ear", "praise")]]
            if order.startswith("ear, relay"):
                await hear(); later(25.0 if "25" in order else 31.0); await relay()
            elif order == "relay, ear": await relay(); await hear()
            else: await hear(); await hear(); await relay(); await relay()
            want = 0.25 if order in ("ear, relay 25 s later", "relay, ear") else 0.5
            assert abs(sv.LIFE.mood.score_now() - want) < 1e-3, (order, sv.LIFE.mood.score_now())
        _with_appy(go, life_mode="dozing")


def test_appy_say_turns_away_bad_text_or_intent_before_anything_moves():
    """A lone surrogate (not text) is a 400 before anything starts, not a 500 after the tilt has; a non-string intent
    is a 400; an empty or null intent is Tudor's relay, as no intent. A console that can't show a line still logs."""
    async def go():
        _appy_on(); clk = _Clock(); _alive(clk); S.speed = 120.0; _spot("appy", 50.0)
        async def say(body):
            resp = await sv.appy_say(_Req(body)); return resp.status, json.loads(resp.body)
        for body in ({"text": "\u0000\udcff", "intent": "appy_about"}, {"text": "Dummy, wave", "intent": "appy_\udcff"},
                     {"text": "Dummy, wave", "intent": 42}, {"text": "Dummy, wave", "intent": ["appy_own"]},
                     {"text": "Dummy, wave", "intent": False}, {"text": "Dummy, wave", "intent": {}}):
            st, r = await say(body)
            assert st == 400 and r["ok"] is False and r["result"], (body, st, r)
        await asyncio.sleep(0.5)
        assert _idle() and S.cur == START and not _reports(), (S.voice_task, S.cur, _reports())
        for intent in ("", None):                                            # Tudor's relay, as with no intent
            st, r = await say({"text": "Dummy, wave", "intent": intent})
            assert st == 200 and r["ok"] and r["result"] == "waved", (intent, r)
            assert (await _appy_done(r["id"]))["ok"]
            sv.APPY.feed.clear()
        out = sys.stdout
        sys.stdout = io.TextIOWrapper(io.BytesIO(), encoding="ascii")        # (a Windows console redirected to a file)
        try: sv.log('Appy: "Dummy, wave \U0001F44B" -> waved')
        finally: sys.stdout = out
    _hooked(go, life_mode="dozing", idle_every=600.0)


def test_appy_presence_takes_numbers_a_float_cant_hold():
    async def go():
        _appy_on(); sv.LIFE = _life()
        for away, t in ((10 ** 400, 10 ** 400), (float("nan"), float("inf")), (-(10 ** 400), float("-inf"))):
            resp = await sv.appy_presence(_Req({"place": "desk", "away_s": away, "t": t}))
            assert resp.status == 200, (away, resp.status)
            body, _ = sv.APPY.presence()
            assert body["away_s"] is None and abs(body["t"] - time.time()) < 5.0, body
        resp = await sv.appy_presence(_Req({"place": "desk", "away_s": 3600, "t": 1234.5}))
        body, _ = sv.APPY.presence()
        assert body["away_s"] == 3600.0 and body["t"] == 1234.5, body
    _with_appy(go)


def test_appy_state_lists_the_intents_that_are_talk():
    """Appy's contract: the intents DUMMY treats as talk, never as orders, from the one constant."""
    async def go():
        _appy_on()
        st = await _appy(sv.appy_state_handler)
        assert st["talk_intents"] == ["appy_tease", "appy_praise", "appy_about"] == list(sv.APPY_TALK_INTENTS), st
    _with_appy(go)


# --------------------------------------------------------------------------- the chatty test mode

def test_chatty_test_mode_changes_only_how_soon_he_moves():
    async def go():
        clk = _Clock(); _alive(clk)
        await _pass(clk, 45.0, step=1.0)
        assert _idle() and not S.life_move, "moved within 45 s with idle_every 600"
        assert sv.appy_state()["life_chatty"] is False
        sv.HEAR.s["chatty"] = True
        assert await _pass(clk, 45.0, step=1.0, until=lambda: S.life_move and S.gesture is not None), S.life_why
        assert sv.appy_state()["life_chatty"] is True
        assert await _wait(_idle, 15)
    _run(go, life_mode="awake", idle_every=600.0)


def test_chatty_test_mode_keeps_every_safety_gate():
    """The same gates, the same answers, chatty or not: the hand check, the camera on his markers,
    the hush after the controls, Live, the page, something held, a question asked."""
    async def go():
        clk = _Clock(); ht = _alive(clk)
        await asyncio.sleep(0.3)
        def gate(): return sv.life_gates(time.time())
        conds = [
            ("hand", lambda: setattr(ht, "hand", True), lambda: setattr(ht, "hand", False)),
            ("camera away", lambda: setattr(sv.V, "seen", []), lambda: setattr(sv.V, "seen", [0, 1, 2, 3])),
            ("controls", lambda: setattr(S, "manual_at", time.time()), lambda: setattr(S, "manual_at", 0.0)),
            ("Live off", lambda: setattr(S, "live", False), lambda: setattr(S, "live", True)),
            ("no page", lambda: setattr(S, "clients", set()), None),
            ("held", lambda: setattr(S, "held", {"name": "pliers"}), lambda: setattr(S, "held", None)),
            ("asking", lambda: setattr(S, "voice_ask", object()), lambda: setattr(S, "voice_ask", None)),
        ]
        seen = {}
        for chatty in (False, True):
            sv.HEAR.s["chatty"] = chatty
            assert gate() == "", (chatty, gate())
            for name, on, off in conds:
                pages = set(S.clients)
                on(); await asyncio.sleep(0.25)
                seen[(name, chatty)] = gate()
                if off: off()
                else: S.clients = pages
                await asyncio.sleep(0.3); S.hand_at = 0.0          # (a hand gone counts after 3 s: not waited here)
                await asyncio.sleep(0.15)
                assert gate() == "", (name, chatty, gate())
        for name, _, _ in conds:
            assert seen[(name, False)] and seen[(name, False)] == seen[(name, True)], (name, seen)
        # and in motion: a hand stops his own move, and quiet hours keep him still, chatty on
        S.hand_at = 0.0
        task = await _until_life_moves(clk)
        ht.hand = True
        assert await _wait(task.done, 1.0), "his move went on with a hand in view"
        ht.hand = False; await asyncio.sleep(0.3); S.hand_at = 0.0
        assert await _wait(lambda: not _idle(), 2)                              # he eases back...
        assert await _wait(lambda: _idle() and _off(START[:5]) < 0.5, 15), S.cur  # ...to the perch
        sv.HEAR.s["quiet_from"], sv.HEAR.s["quiet_to"] = 10, 13                 # Life's clock says 11:00
        await asyncio.sleep(0.3)
        assert not await _pass(clk, 300.0, step=2.0, until=lambda: not _idle()), "moved in quiet hours"
    _run(go, life_mode="awake", idle_every=600.0, chatty=True)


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
