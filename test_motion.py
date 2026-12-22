"""Offline tests of how smoothly the arm moves - no arm, no serial port required.

Run with:  python test_motion.py        (or: pytest test_motion.py)

The server's ramp() and the firmware's src/motion.h (compiled here with the PC's C compiler) are run
one after the other, as they are on the arm, and the servo pulses that come out are checked. Without
a C compiler the firmware half is skipped.
"""
import asyncio, ctypes, math, os, random, shutil, subprocess, tempfile, time

import server as sv

S = sv.S
HERE = os.path.dirname(os.path.abspath(__file__))
CC = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
_lib = None


def firmware():
    """src/motion.h as a library, or None without a C compiler."""
    global _lib
    if _lib is None and CC:
        with tempfile.TemporaryDirectory() as d:
            src, so = os.path.join(d, "m.c"), os.path.join(d, "m.so")
            with open(src, "w") as f:
                f.write('#include "motion.h"\n'
                        "float step(float c, float t, float dt) { return motion_step(c, t, dt); }\n"
                        "int due(int64_t now, int64_t last) { return motion_due(now, last); }\n"
                        "int pulse(float deg) { return motion_pulse(deg); }\n")
            subprocess.run([CC, "-shared", "-fPIC", "-Wall", "-Werror", "-I", os.path.join(HERE, "src"), src, "-o", so, "-lm"], check=True)
            _lib = ctypes.CDLL(so)
        _lib.step.restype = ctypes.c_float; _lib.step.argtypes = [ctypes.c_float] * 3
        _lib.due.argtypes = [ctypes.c_int64] * 2; _lib.pulse.argtypes = [ctypes.c_float]
    return _lib


def ramp_move(dist, spd, dt=0.021):
    """One joint, start to stop: its speed at every tick, and where it ended."""
    x, v, speeds = 0.0, [0.0], []
    while abs(dist - x) > 1e-6 and len(speeds) < 2000:
        v = sv.ramp([dist - x], v, spd, dt); x += v[0] * dt; speeds.append(v[0])
    return speeds, x


# --------------------------------------------------------------------------- the server's ramp

def test_ramp_lands_on_the_target_without_overshoot_or_jumps():
    for dist in (0.3, 3, -10, 40, 160):
        for spd in (5, 20, 60, 180):
            speeds, x = ramp_move(dist, spd)
            assert abs(x - dist) < 1e-6, (dist, spd, x)
            assert all(v * dist > 0 and abs(v) <= spd + 1e-9 for v in speeds), (dist, spd)
            top = sv.RAMP_DPS2 * 0.021 * 1.25          # a hop of a few ticks ends on a part step
            assert all(abs(b - a) <= top for a, b in zip([0.0] + speeds, speeds + [0.0])), (dist, spd)


def test_ramp_keeps_the_joints_in_step():
    want = [40.0, -10.0, 5.0, 0.0]; x = [0.0] * 4; v = [0.0] * 4
    for _ in range(20):
        v = sv.ramp([w - p for w, p in zip(want, x)], v, 60, 0.02)
        x = [p + q * 0.02 for p, q in zip(x, v)]
        assert all(abs(p - w * x[0] / 40.0) < 1e-6 for p, w in zip(x, want)), x


def test_ramp_never_coasts_away_from_the_target():
    assert sv.ramp([0.0], [60.0], 60, 0.02) == [0.0]
    v = sv.ramp([-10.0], [60.0], 60, 0.02)[0]
    assert -sv.RAMP_DPS2 * 0.02 - 1e-9 <= v < 0
    assert sv.ramp([5.0], [0.0], 60, 0.0) == [0.0]


# --------------------------------------------------------------------------- the firmware's half

def test_servo_updates_are_evenly_spaced():
    fw = firmware()
    if fw is None: return
    r = random.Random(3); last = 123; gaps = []
    for k in range(1, 2000):                       # the 10 ms tick, a few microseconds early or late
        now = k * 10000 + r.randint(-40, 40)
        if fw.due(now, last): gaps.append(now - last); last = now
    assert all(abs(g - 20000) < 100 for g in gaps[1:]), sorted(set(round(g, -3) for g in gaps))


def test_the_firmware_reaches_the_target_under_its_speed_cap():
    fw = firmware()
    if fw is None: return
    for tgt in (0.0, 89.9, 90.1, 90.2, 180.0):
        c = 90.0
        for _ in range(150):
            n = fw.step(c, tgt, 0.02)
            assert abs(n - c) <= 180 * 0.02 + 1e-3 and (n - c) * (tgt - c) >= 0
            c = n
        assert abs(c - tgt) < 1e-4, (tgt, c)


def test_a_late_update_does_not_change_the_speed():
    fw = firmware()
    if fw is None: return
    one = fw.step(90, 95, 0.03); two = fw.step(fw.step(90, 95, 0.01), 95, 0.02)
    assert abs(one - two) < 1e-3


def test_pulses_still_match_the_calibration():
    fw = firmware()
    if fw is None: return
    for deg in (0.0, 45.3, 90.0, 97.56, 179.9, 180.0):
        assert fw.pulse(deg) == int(150 + deg / 180 * 350), deg


def test_a_base_move_ends_without_creeping():
    """The jitter itself: the old pair ended a move with 3 or 4 single pulse steps 60-100 ms apart."""
    fw = firmware()
    if fw is None: return
    for dist, spd in ((3, 60), (10, 60), (40, 60), (40, 20), (-40, 120)):
        s = c = sent = 90.0; v = [0.0]; pulses = []; t = 0.0
        while t < 6.0:
            t += 0.02
            v = sv.ramp([90 + dist - s], v, spd, 0.02); s += v[0] * 0.02; sent = round(s, 1)
            c = fw.step(c, sent, 0.02); p = fw.pulse(c)
            if not pulses or pulses[-1][1] != p: pulses.append((t, p))
        gaps = [b[0] - a[0] for a, b in zip(pulses[1:], pulses[2:])]
        assert sum(g > 0.055 for g in gaps) <= 2, (dist, spd, gaps)
        assert abs(c - (90 + dist)) < 1e-3
        way = [(b[1] - a[1]) * dist > 0 for a, b in zip(pulses, pulses[1:])]
        assert all(way), "it went back on itself"


# --------------------------------------------------------------------------- the real control loop

def run_loop(steps):
    """The real control_loop, live, with a serial port that only records; steps is a coroutine."""
    keep = {k: getattr(S, k) for k in ("cur", "tgt", "live", "speed", "slow", "gesture", "path", "follow", "creep")}
    real, sent = sv.serial_send, []
    async def go():
        sv.serial_send = lambda a: sent.append((time.time(), list(a)))
        S.cur = list(sv.START_POSE); S.cur[5] = 90.0; S.tgt = list(S.cur)
        S.live, S.speed, S.slow, S.gesture, S.path, S.follow, S.creep = True, 60.0, 0.0, None, False, False, None
        loop = asyncio.create_task(sv.control_loop())
        try: await steps()
        finally:
            loop.cancel()
            await asyncio.gather(loop, return_exceptions=True)
    try: asyncio.run(go())
    finally:
        sv.serial_send = real
        for k, v in keep.items(): setattr(S, k, v)
    return sent


def test_the_loop_moves_the_base_and_only_the_base_onto_the_target():
    async def steps():
        S.tgt[0] = S.cur[0] + 20
        await asyncio.sleep(1.2)
        assert abs(S.cur[0] - S.tgt[0]) < 0.1, S.cur
    sent = run_loop(steps)
    assert all(a[1:] == sent[0][1][1:] for _, a in sent)
    base = [a[0] for _, a in sent]
    assert base == sorted(base) and max(base) <= base[-1]


def test_stop_is_still_instant():
    async def steps():
        S.tgt[0] = S.cur[0] + 60
        await asyncio.sleep(0.5)
        sv.do_stop(); at = S.cur[0]
        await asyncio.sleep(0.2)
        assert S.cur[0] == at, (at, S.cur[0])
    run_loop(steps)


if __name__ == "__main__":
    import sys
    tests = [(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
    bad = 0
    if not CC: print("  (no C compiler: the firmware's half is skipped)")
    for n, f in tests:
        try: f(); print("  PASS ", n)
        except Exception as e: bad += 1; print("  FAIL ", n, "-", type(e).__name__, e)
    print(f"\n{len(tests) - bad}/{len(tests)} passed")
    sys.exit(bool(bad))
