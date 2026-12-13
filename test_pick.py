"""Offline pick tests - no camera, no arm, no serial port required.

Run with:  python test_pick.py        (or: pytest test_pick.py)

The first part checks vertical_path() on its own. The second runs server.py's pick and put-down
sequences against the real 50 Hz control loop, with a fake camera and serial port, and samples
where the tool is every tick.
"""
import asyncio, contextlib, copy, io, math, time, types

import server as sv
import vision

S = sv.S
CFG = S.cfg
TABLE_Z = 5.2
SPOTS = [(x, y) for x in (140, 180, 220, 260, 300) for y in (-150, -60, 0, 60, 150)]


def tool(servo): return sv.fk(list(servo[:5]) + [90.0] * (6 - len(servo[:5])), CFG)[0][-1]


def settings(**kw):
    s = dict(vision.DEFAULT_SETTINGS)
    s.update({"z_grasp_offset": -13.6, "z_floor": -11.0, "hover": 130.0, "pick_pitch": None})
    s.update(kw)
    return s


def heights(**kw):
    s = settings(**kw)
    return max(s["z_floor"], TABLE_Z + s["z_grasp_offset"]), TABLE_Z + s["hover"]


# --------------------------------------------------------------------------- vertical_path

def test_vertical_path_waypoints_are_exact_and_the_pitch_moves_smoothly():
    lo, hi = heights()
    for x, y in SPOTS:
        path = sv.vertical_path(x, y, lo, hi, None, 90.0)
        assert path, (x, y)
        assert abs(path[0][0] - lo) < 1e-6 and abs(path[-1][0] - hi) < 1e-6
        for z, p, servo in path:
            assert math.dist(tool(list(servo) + [90.0]), (x, y, z)) <= 2.0, (x, y, z)
        for a, b in zip(path, path[1:]):
            assert b[0] - a[0] <= sv.PICK_STEP_MM + 1e-6
            assert abs(b[1] - a[1]) <= sv.PICK_PITCH_JUMP, (x, y, a, b)


def test_joint_moves_between_waypoints_stay_on_the_line():
    lo, hi = heights()
    for x, y in SPOTS:
        path = sv.vertical_path(x, y, lo, hi, None, 90.0)
        for a, b in zip(path, path[1:]):
            for k in range(1, 10):
                t = k / 10
                q = [a[2][i] + (b[2][i] - a[2][i]) * t for i in range(4)] + [90.0]
                px, py, _ = tool(q)
                assert math.hypot(px - x, py - y) < 1.0, (x, y, a[0], t)


def test_the_grasp_is_as_steep_as_reaches():
    lo, hi = heights()
    for x, y in SPOTS:
        g = sv.vertical_path(x, y, lo, hi, None, 90.0)[0][1]
        steeper = sv.reachable_target(x, y, lo, -90.0, CFG, 90.0, exact_only=True)
        assert abs(g - steeper[3]) < 1e-6, (x, y, g, steeper)


def test_can_pick_says_whether_a_pick_could_go_straight_down():
    saved = sv.V; sv.V = FakeVision()
    try:
        assert sv.can_pick(200.0, 0.0) and sv.can_pick(150.0, -150.0)
        assert not sv.can_pick(430.0, 0.0) and not sv.can_pick(-40.0, 0.0)
    finally: sv.V = saved


def test_a_pick_pitch_is_used_at_the_grasp():
    lo, hi = heights()
    path = sv.vertical_path(200, 0, lo, hi, -85.0, 90.0)
    assert path and path[0][1] == -85.0


def test_out_of_reach_has_no_path():
    lo, hi = heights()
    assert sv.vertical_path(450, 0, lo, hi, None, 90.0) is None
    assert sv.vertical_path(-50, 0, lo, hi, None, 90.0) is None


# --------------------------------------------------------------------------- against the control loop

class _Ser:
    def __init__(self): self.sent = []
    def write(self, b): self.sent.append(b.decode().strip())


class FakeVision:
    """What the pick sequences read from vision.Vision, without a camera."""
    near = vision.Vision.near

    def __init__(self, **kw):
        self.s = settings(**kw); self.roll = {"zero": 168.6, "sign": -1}
        self.tip_cur = self.tip_tgt = self.jaw_deg = None
        self.dets, self.dets_t, self.detect_on = [], 0.0, True

    def table_z(self, x, y): return TABLE_Z
    def pose_health(self): return True, "ok"


def fake_vision(**kw): return FakeVision(**kw)


def _run(scenario, **kw):
    """Run scenario(samples) with the control loop going; samples collects (tool xyz, gripper) per tick."""
    keep = ("ser", "live", "speed", "clients", "follow", "cur", "tgt", "limp", "pick_task", "voice_task", "held", "slow")
    saved = {k: copy.copy(getattr(S, k)) for k in keep}; saved_v = sv.V
    samples, logs = [], []
    saved_log = sv.log

    async def main():
        sv.V = fake_vision(**kw)
        sv.log = lambda msg, lvl="info": logs.append((lvl, msg))
        S.ser, S.live, S.speed, S.clients, S.follow, S.limp = _Ser(), True, 90.0, set(), False, 0
        home = list(sv.START_POSE[:5]) + [90.0]                 # gripper braked, as Live on leaves it
        S.cur, S.tgt, S.pick_task, S.voice_task, S.held, S.slow = list(home), list(home), None, None, None, 0.0
        loop = asyncio.create_task(sv.control_loop())

        async def watch():
            while True: samples.append((tool(S.cur), S.cur[5])); await asyncio.sleep(0.02)
        w = asyncio.create_task(watch())
        try: await scenario(samples)
        finally: loop.cancel(); w.cancel()

    try:
        with contextlib.redirect_stdout(io.StringIO()): asyncio.run(main())
    finally:
        for k, v in saved.items(): setattr(S, k, v)
        sv.V, sv.log = saved_v, saved_log
    return logs


async def _finish():
    await asyncio.wait_for(asyncio.shield(S.pick_task), 60)


def _off_line(samples, x, y, below):
    """Worst horizontal distance from (x, y) while the tool is lower than `below`."""
    return max((math.hypot(p[0] - x, p[1] - y) for p, _ in samples if p[2] < below), default=0.0)


def test_pick_goes_straight_down_and_up_and_holds_it():
    x, y = 174.2, -85.8                          # a pick from the bench log that swung 13 mm off the line
    lo, hi = heights()

    async def go(samples):
        assert sv.start_pick(x, y, 72.0, "pliers")
        await _finish()
        bottom = min(p[2] for p, _ in samples)
        assert abs(bottom - lo) < 1.5, bottom
        assert _off_line(samples, x, y, hi - 5.0) < 2.0, _off_line(samples, x, y, hi - 5.0)
        assert S.held and S.held["name"] == "pliers"
        assert abs(tool(S.cur)[2] - hi) < 2.0
        assert S.cur[5] == 90.0 and S.tgt[5] == 90.0
    _run(go)


def test_the_jaws_close_only_after_the_arm_has_stopped_for_pick_settle():
    async def go(samples):
        moved, closed, step = [None], [None], [0.0]
        async def watch():
            last, t_last = list(S.cur[:4]), time.monotonic()
            while closed[0] is None:
                now = time.monotonic(); step[0] = max(step[0], now - t_last); t_last = now
                if max(abs(a - b) for a, b in zip(S.cur[:4], last)) > 1e-6: moved[0] = now
                last = list(S.cur[:4])
                if S.cur[5] == sv.V.s["grip_close"]: closed[0] = now
                await asyncio.sleep(0.005)
        w = asyncio.create_task(watch())
        assert sv.start_pick(220.0, -40.0, None); await _finish(); await w
        # Each event is seen up to one sampling step after it happened, so the measured gap can read
        # short by up to the longest step (~5 ms; more on a loaded machine). Without the wait it is ~0.
        assert step[0] < 0.1, step[0]
        assert closed[0] - moved[0] >= 1.0 - step[0], (closed[0] - moved[0], step[0])
    _run(go, pick_settle=1.0)


def test_the_gripper_keeps_driving_open_from_the_start_until_it_closes():
    # A 360 servo braked at 90 doesn't hold the jaws open: they came down half shut and missed. The
    # pick drives open from its start, all the way down, until the close.
    lo, hi = heights()

    async def go(samples):
        assert sv.start_pick(210.0, 20.0, None); await _finish()
        first = next(i for i, (_, g) in enumerate(samples) if g == sv.V.s["grip_open"])
        close = next(i for i, (_, g) in enumerate(samples) if g == sv.V.s["grip_close"])
        assert all(g == sv.V.s["grip_open"] for _, g in samples[first:close]), \
            sorted({g for _, g in samples[first:close]})
        assert min(p[2] for p, _ in samples[first:close]) < lo + 1.5     # open right down to the grasp
        assert (close - first) * 0.02 >= 1.2 - 0.05                       # and for at least grip_open_s
    _run(go, grip_open_s=1.2)


def test_the_descent_is_smooth_and_at_slider_speed():
    # Waypoint by waypoint the loop eased into each one and sped up again: a pick from 130 mm up took
    # 3.5 s down and lurched every 10 mm. It drives through them at the slider's speed, easing only
    # into the last.
    lo, hi = heights()

    async def go(samples):
        t = {}
        async def watch():
            while "bottom" not in t:
                z = tool(S.cur)[2]; now = time.monotonic()
                if z > hi - 1.0: t["hover"] = now                   # over the object at hover height
                if "hover" in t and "top" not in t and z < hi - 2.0: t["top"] = now
                if "top" in t and z < lo + 1.5: t["bottom"] = now
                await asyncio.sleep(0.005)
        w = asyncio.create_task(watch())
        assert sv.start_pick(210.0, 20.0, None); await _finish(); await asyncio.wait_for(w, 5.0)
        assert t["bottom"] - t["top"] < 1.5, t["bottom"] - t["top"]
    _run(go, pick_retries=0)


def test_pick_refuses_without_moving_where_it_cannot_go_straight_down():
    async def go(samples):
        start = list(S.cur)
        assert sv.start_pick(430.0, 0.0, None)
        await _finish()
        assert S.cur == start and S.tgt == start and S.held is None
        assert all(g == 90.0 for _, g in samples)            # the gripper never driven
    logs = _run(go)
    assert any("PICK refused" in m for _, m in logs), logs


def test_live_off_on_the_way_down_stops_and_brakes():
    async def go(samples):
        assert sv.start_pick(220.0, 40.0, None)
        while not any(p[2] < 80.0 for p, _ in samples): await asyncio.sleep(0.02)
        S.live = False
        await _finish()
        assert S.held is None and S.cur[5] == 90.0 and S.tgt[5] == 90.0
    logs = _run(go)
    assert any("stopped on the way down" in m for _, m in logs), logs


def test_put_down_goes_straight_down_opens_and_comes_back_up():
    x, y = 206.5, -66.9
    lo, hi = heights()

    async def go(samples):
        assert sv.start_pick(x, y, None, "pliers"); await _finish()
        samples.clear()
        assert sv.start_seq(sv.place_seq(), "a put down"); await _finish()
        assert S.held is None
        assert min(p[2] for p, _ in samples) < lo + 1.5
        assert _off_line(samples, x, y, hi - 5.0) < 2.0, _off_line(samples, x, y, hi - 5.0)
        assert abs(tool(S.cur)[2] - hi) < 2.0 and S.cur[5] == 90.0
        assert any(g == sv.V.s["grip_open"] for _, g in samples)
    _run(go)


def test_put_back_carries_it_over_where_it_came_from_first():
    x, y = 180.0, 60.0
    lo, hi = heights()

    async def go(samples):
        assert sv.start_pick(x, y, None, "pliers"); await _finish()
        assert sv.start_seq(sv.carry_seq(240.0, -60.0, hi), "a carry"); await _finish()
        samples.clear()
        assert sv.start_seq(sv.place_seq(back=True), "a put back"); await _finish()
        assert S.held is None
        low = [p for p, _ in samples if p[2] < lo + 1.5]
        assert low and all(math.hypot(p[0] - x, p[1] - y) < 2.0 for p in low)
    _run(go)


# --------------------------------------------------------------------------- did it really pick it up?

class _Table:
    """A fake object and the detector watching it. The object leaves the table when the jaws close
    on it (within 5 mm, at the bottom), unless `slips` says that grasp fails; a failed grasp nudges
    it by `nudge` mm. Runs as a task, refreshing V.dets every 50 ms while Detect is on."""
    def __init__(self, x, y, slips=0, nudge=(0.0, 0.0)):
        self.x, self.y, self.on_table, self.slips, self.nudge, self.closes = x, y, True, slips, nudge, 0

    async def run(self):
        was = False
        while True:
            closing = S.cur[5] == sv.V.s["grip_close"]
            if closing and not was and self.on_table:
                px, py, pz = tool(S.cur)
                if math.hypot(px - self.x, py - self.y) < 5.0 and pz < 0.0:
                    self.closes += 1
                    if self.slips: self.slips -= 1; self.x += self.nudge[0]; self.y += self.nudge[1]
                    else: self.on_table = False
            was = closing
            V = sv.V
            if V.detect_on:
                V.dets = ([{"name": "pliers", "conf": 0.9, "x": self.x, "y": self.y, "closing": 30.0}]
                          if self.on_table else [])
                V.dets_t = time.time()
            await asyncio.sleep(0.05)


def _pick_on(table, **kw):
    async def go(samples):
        t = asyncio.create_task(table.run())
        try:
            assert sv.start_pick(table.x, table.y, 30.0, "pliers"); await _finish()
        finally: t.cancel()
    return _run(go, **kw)


def test_a_good_pick_is_checked_and_holds_it():
    table = _Table(200.0, 30.0)
    logs = _pick_on(table)
    assert not table.on_table and table.closes == 1
    assert any("PICK check" in m for _, m in logs) and not any("MISSED" in m for _, m in logs), logs
    assert any("PICK finished" in m for _, m in logs)


def test_a_miss_is_seen_and_the_pick_tries_again_where_it_is_now():
    table = _Table(200.0, 30.0, slips=1, nudge=(18.0, -6.0))
    held = {}
    async def go(samples):
        t = asyncio.create_task(table.run())
        try:
            assert sv.start_pick(200.0, 30.0, 30.0, "pliers"); await _finish(); held.update(S.held or {})
        finally: t.cancel()
    logs = _run(go)
    assert table.closes == 2 and not table.on_table, (table.closes, table.on_table)
    starts = [m for _, m in logs if m.startswith("PICK start")]
    assert len(starts) == 2 and "(218.0, 24.0)" in starts[1], starts
    assert sum("PICK MISSED" in m for _, m in logs) == 1
    assert held == {"x": 218.0, "y": 24.0, "name": "pliers"}, held


def test_it_gives_up_after_pick_retries_and_holds_nothing():
    table = _Table(200.0, 30.0, slips=99)
    seen = {}
    async def go(samples):
        t = asyncio.create_task(table.run())
        try:
            assert sv.start_pick(200.0, 30.0, 30.0, "pliers"); await _finish()
            seen.update(held=S.held, grip=(S.cur[5], S.tgt[5]))
        finally: t.cancel()
    logs = _run(go, pick_retries=1)
    assert table.closes == 2 and table.on_table
    assert seen == {"held": None, "grip": (90.0, 90.0)}, seen
    assert any("PICK gave up" in m for _, m in logs) and not any("PICK finished" in m for _, m in logs), logs


def test_a_miss_is_seen_whatever_name_the_detector_gives_it_now():
    table = _Table(200.0, 30.0, slips=99)
    real = table.run
    async def renamed():                                   # after the first close it is a "pencil"
        t = asyncio.create_task(real())
        try:
            while True:
                if table.closes and sv.V.dets: sv.V.dets = [dict(d, name="pencil") for d in sv.V.dets]
                await asyncio.sleep(0.01)
        finally: t.cancel()
    table.run = renamed
    logs = _pick_on(table, pick_retries=0)
    assert any("PICK MISSED" in m for _, m in logs) and not any("PICK check" in m for _, m in logs), logs


def test_the_arm_over_the_spot_is_not_the_object_still_there():
    table = _Table(200.0, 30.0)
    real = table.run
    async def with_arm():                                  # once lifted, the arm itself is boxed over the spot
        t = asyncio.create_task(real())
        try:
            while True:
                if not table.on_table:
                    sv.V.dets = [{"name": "metal tool", "conf": 0.8, "x": 205.0, "y": 28.0, "closing": None, "why": "arm"}]
                    sv.V.dets_t = time.time()
                await asyncio.sleep(0.02)
        finally: t.cancel()
    table.run = with_arm
    logs = _pick_on(table)
    assert any("PICK check" in m for _, m in logs) and not any("MISSED" in m for _, m in logs), logs


def test_no_retries_means_one_try():
    table = _Table(200.0, 30.0, slips=99)
    logs = _pick_on(table, pick_retries=0)
    assert table.closes == 1 and any("PICK gave up" in m for _, m in logs)


def test_with_detect_off_there_is_nothing_to_check_and_it_holds_it():
    table = _Table(200.0, 30.0, slips=99)
    async def go(samples):
        sv.V.detect_on = False
        assert sv.start_pick(200.0, 30.0, None, "pliers"); await _finish()
        assert S.held and S.held["name"] == "pliers"
    logs = _run(go)
    assert not any("PICK check" in m or "MISSED" in m for _, m in logs)


# ------------------------------------------------------------------------------- runner

def main():
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    fails = []
    for name, fn in tests:
        try:
            fn(); print(f"  PASS  {name}")
        except AssertionError as e:
            fails.append(name); print(f"  FAIL  {name}: {e}")
        except Exception as e:
            fails.append(name); print(f"  ERROR {name}: {type(e).__name__}: {e}")
    print(f"\n{len(tests) - len(fails)}/{len(tests)} passed")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
