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


def fake_vision(**kw):
    return types.SimpleNamespace(
        s=settings(**kw), roll={"zero": 168.6, "sign": -1},
        table_z=lambda x, y: TABLE_Z, pose_health=lambda: (True, "ok"),
        tip_cur=None, tip_tgt=None, jaw_deg=None, dets=[], detect_on=False, track=[])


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
