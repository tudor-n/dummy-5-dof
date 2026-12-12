"""Offline tests for the life glue in server.py: spoken reactions go through Life, the mood is saved,
the beeps follow the mood, and the life settings validate. Run with:  python test_life_server.py"""
import json, pathlib, random, tempfile
from datetime import datetime

import hearing, life
import server as sv
import test_gestures as TG
from test_gestures import _done, START

S = sv.S
_NOON = lambda: datetime(2026, 1, 1, 11, 0)          # R5: energy and pitch must not depend on the hour tests run


def _life(): return life.Life(wall=_NOON, rng=random.Random(0))


def _run(scenario, **hear):
    saved_life, saved_move = sv.LIFE, getattr(S, "life_move", False)
    try: return TG._run(scenario, **hear)
    finally: sv.LIFE = saved_life; S.life_move = saved_move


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


def test_life_settings_validate():
    h = hearing.Hearing({}, print, lambda e: None, lambda s: None)
    assert h.s["life_mode"] == "dozing"
    assert h.set("life_mode", "sleepy").startswith("unknown life mode")
    h.set("idle_every", 5); assert h.s["idle_every"] == 30
    h.set("quiet_from", 30); assert h.s["quiet_from"] == 23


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
