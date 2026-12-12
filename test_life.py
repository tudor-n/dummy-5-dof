"""test_life.py - tests for life.py (DUMMY's mood). Run: python test_life.py"""
from datetime import datetime

from life import Mood, in_quiet

t = [1_000_000.0]


def clock():
    return t[0]


def mood(hour=11):
    t[0] = 1_000_000.0
    return Mood(clock=clock, wall=lambda: datetime(2026, 1, 1, hour, 0))


def test_praise_lifts_and_scold_drops_the_score_within_bounds():
    m = mood(); m.feed("praise"); assert abs(m.score_now() - 0.25) < 1e-9
    for _ in range(10): m.feed("praise")
    assert m.score_now() == 1.0
    for _ in range(20): m.feed("scold")
    assert m.score_now() == -1.0

def test_score_halves_in_eight_hours_and_grudge_in_two():
    m = mood(); m.feed("praise"); m.feed("appy_tease")
    t[0] += 8 * 3600; assert abs(m.score_now() - 0.125) < 1e-6
    m2 = mood(); m2.feed("appy_tease"); t[0] += 2 * 3600; assert abs(m2.grudge_now() - 0.1) < 1e-6

def test_appy_teasing_never_touches_the_score():
    m = mood(); m.feed("appy_tease"); assert m.score_now() == 0.0 and m.grudge_now() > 0

def test_quiet_hours_wrap_midnight():
    assert in_quiet(23, (23, 8)) and in_quiet(0, (23, 8)) and in_quiet(7, (23, 8)) and not in_quiet(8, (23, 8))
    assert in_quiet(14, (13, 15)) and not in_quiet(15, (13, 15))

def test_energy_is_low_in_quiet_hours_and_high_late_morning():
    assert mood(hour=2).energy((23, 8)) <= 0.3
    assert mood(hour=11).energy((23, 8)) >= 0.8

def test_attention_need_grows_while_ignored_and_resets_on_any_interaction():
    m = mood(); m.feed("command"); assert m.attention() == 0.0
    t[0] += 900; assert abs(m.attention() - 0.5) < 1e-6
    t[0] += 5000; assert m.attention() == 1.0
    m.feed("command"); assert m.attention() == 0.0

def test_mood_shapes_size_and_tempo_monotonically_and_within_bounds():
    hi, lo = mood(hour=11), mood(hour=11)
    for _ in range(4): hi.feed("praise"); lo.feed("scold")
    assert hi.size_mult((23, 8)) > lo.size_mult((23, 8))
    assert 0.6 <= lo.size_mult((23, 8)) and hi.size_mult((23, 8)) <= 1.2
    assert mood(hour=2).tempo_mult((23, 8)) < mood(hour=11).tempo_mult((23, 8))
    assert 0.6 <= mood(hour=2).tempo_mult((23, 8)) and mood(hour=11).tempo_mult((23, 8)) <= 1.2
    assert 0.85 <= lo.pitch((23, 8)) < hi.pitch((23, 8)) <= 1.15

def test_dump_and_load_round_trip_and_keep_decaying_across_a_restart():
    m = mood(); m.feed("praise"); d = m.dump()
    assert set(d) == {"score", "score_t", "grudge", "grudge_t", "last_touch", "greeted", "events"}
    t[0] += 8 * 3600; m2 = Mood(clock=clock, wall=lambda: datetime(2026, 1, 1, 11, 0)); m2.load(d)
    assert abs(m2.score_now() - 0.125) < 1e-6 and m2.events[-1]["what"] == "praise"

def test_load_survives_garbage_and_a_clock_that_went_back():
    m = mood(); m.load({"score": "x", "events": 5}); assert m.score_now() == 0.0
    m = mood(); m.load({"score": 0.5, "score_t": t[0] + 3600}); assert m.score_now() == 0.5   # a future stamp: no growth, no crash
    m = mood(); m.load({"score": 7}); assert m.score_now() == 1.0

def test_every_mood_change_is_logged_with_its_effect():
    m = mood(); m.feed("praise"); m.feed("appy_tease")
    whats = [e["what"] for e in m.snapshot((23, 8))["events"]]
    assert whats[:2] == ["appy_tease", "praise"] and m.snapshot((23, 8))["events"][0]["effect"] == "grudge+"


# ------------------------------------------------------------------------------- runner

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
