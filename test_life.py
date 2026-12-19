"""test_life.py - tests for life.py (DUMMY's mood). Run: python test_life.py"""
import random
import re
from datetime import datetime


from life import Mood, in_quiet, Life, Ctx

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


def life(hour=11):
    t[0] = 1_000_000.0
    return Life(clock=clock, wall=lambda: datetime(2026, 1, 1, hour, 0), rng=random.Random(0))

def ctx(**kw):
    d = dict(mode="awake", can_move=True, pose="perch", quiet=(23, 8))
    d.update(kw)
    return Ctx(**d)

def test_praise_feeds_the_score_and_returns_a_varied_dance_or_perk():
    L = life(); b = L.react("praise", ctx())
    assert L.mood.score_now() > 0 and b.kind == "gesture" and b.frames and b.names[0] in ("dance", "perk")

def test_the_same_variant_never_runs_twice_in_a_row():
    L = life(); names = [L.react("praise", ctx()).names for _ in range(30)]
    assert all(a != b for a, b in zip(names, names[1:]))

def test_a_low_score_makes_a_small_hello_and_a_high_one_adds_a_nod():
    lo = life()
    for _ in range(4): lo.mood.feed("scold")
    b = lo.react("hello", ctx()); assert b.size < 0.75
    hi = life()
    for _ in range(4): hi.mood.feed("praise")
    assert any(hi.react("hello", ctx()).names == ("wave", "nod") for _ in range(10))

def test_mode_off_reacts_exactly_as_today_but_still_remembers():
    L = life(); b = L.react("praise", ctx(mode="off"))
    assert b.names == ("dance",) and b.frames is None and b.size == 1.0 and b.tempo == 1.0
    assert L.mood.score_now() > 0

def test_off_never_moves_on_its_own():
    L = life(); t[0] += 3600
    assert L.step(ctx(mode="off")) is None

def test_nothing_unprompted_when_the_server_says_no():
    L = life(); assert L.step(ctx()) is None
    due = t[0] + L.snapshot(ctx())["next"]
    while t[0] < due - 2: t[0] += 1; assert L.step(ctx()) is None
    for _ in range(10): t[0] += 1; assert L.step(ctx(can_move=False)) is None     # at and after the due time
    assert t[0] > due and L.step(ctx()) is None                                   # dropped, not queued
    for _ in range(400):
        t[0] += 1
        if L.step(ctx()): return
    assert False, "a move never fired again"

def test_dozing_idle_moves_dont_delay_settling():
    L = life(); L.touch(); t0 = t[0]; idles = 0; settled = None
    while settled is None and t[0] < t0 + 300:
        t[0] += 1; b = L.step(ctx(mode="dozing", idle_every=30.0))
        if b and b.kind == "settle": settled = t[0] - t0
        elif b and t[0] < t0 + 120: idles += 1
    assert idles >= 1 and settled is not None and 119 <= settled <= 121, (idles, settled)

def test_an_unknown_reaction_nods_in_every_mode():
    for m in ("off", "awake"): assert life().react("bogus", ctx(mode=m)).names == ("nod",)

def test_awake_idles_about_every_idle_every_seconds_with_small_gestures():
    L = life(); got = []
    for _ in range(3600):
        t[0] += 1; b = L.step(ctx())
        if b: got.append((t[0], b))
    assert 15 <= len(got) <= 60, len(got)            # idle_every 120 s, x0.5-1.5, over an hour
    assert all(b.kind == "gesture" and set(b.names) <= {"breathe", "glance", "fidget", "perk", "wave", "yawn"} for _, b in got)

def test_quiet_hours_and_calm_mean_no_idle_moves():
    L = life(hour=2)
    for _ in range(1800): t[0] += 1; assert L.step(ctx()) is None
    L = life()
    for _ in range(1800): t[0] += 1; assert L.step(ctx(calm=True)) is None

def test_dozing_settles_after_a_quiet_spell_on_the_perch_and_stays_at_rest():
    L = life(); L.touch()
    t[0] += 119; assert all(b is None or b.kind != "settle" for b in [L.step(ctx(mode="dozing"))])
    t[0] += 2; b = L.step(ctx(mode="dozing")); assert b is not None and b.kind == "settle"
    for _ in range(600): t[0] += 1; assert L.step(ctx(mode="dozing", pose="rest")) is None

def test_awake_at_rest_rises_and_never_settles():
    L = life(); t[0] += 10
    assert L.step(ctx(pose="rest")).kind == "rise"
    for _ in range(600):
        t[0] += 1; b = L.step(ctx())
        assert b is None or b.kind != "settle"

def test_a_limp_arm_gets_nothing():
    L = life()
    for _ in range(600): t[0] += 1; assert L.step(ctx(pose="limp")) is None

def test_snapshot_says_mode_mood_and_when_the_next_idle_is():
    L = life(); L.react("praise", ctx()); s = L.snapshot(ctx())
    assert s["mode"] == "awake" and s["score"] > 0 and s["events"][0]["what"] == "praise" and "next" in s



# ------------------------------------------------------------------------------- final review fixes

def test_equal_quiet_hours_mean_no_quiet_hours():
    assert not any(in_quiet(h, (8, 8)) for h in range(24))
    assert not any(in_quiet(h, (0, 0)) for h in range(24))
    L = life(hour=3); got = 0
    for _ in range(1800):
        t[0] += 1
        if L.step(ctx(quiet=(8, 8))): got += 1
    assert got >= 1, "from == to counted as quiet all day"

def test_load_clamps_future_stamps_to_now():
    m = mood(); now = t[0]
    m.load({"score": 0.5, "score_t": now + 86400, "grudge": 0.5, "grudge_t": now + 86400, "last_touch": now + 86400})
    assert m._score_t == now and m._grudge_t == now and m.last_touch == now, (m._score_t, m._grudge_t, m.last_touch, now)
    t[0] += 8 * 3600
    assert abs(m.score_now() - 0.25) < 1e-6 and abs(m.grudge_now() - 0.5 / 16) < 1e-6   # it decays from now, not from tomorrow
    assert m.attention() == 1.0

def test_awake_told_to_rest_stays_down_until_touched_spoken_to_or_the_mode_changes():
    for wake in ("touch", "react", "mode"):
        L = life(); t[0] += 10
        L.told_to_rest()
        for _ in range(600): t[0] += 1; assert L.step(ctx(pose="rest")) is None, wake
        if wake == "touch": L.touch()
        elif wake == "react": L.react("hello", ctx(pose="rest"))
        else: assert L.step(ctx(mode="dozing", pose="rest")) is None
        t[0] += 1; b = L.step(ctx(pose="rest"))
        assert b is not None and b.kind == "rise", wake

def test_dozing_never_settles_a_pose_you_placed_but_does_from_the_perch():
    L = life(); L.touch()
    for _ in range(600):
        t[0] += 1; b = L.step(ctx(mode="dozing", pose="other", placed=True, idle_every=600.0))
        assert b is None or b.kind != "settle", t[0]
    t[0] += 1; b = L.step(ctx(mode="dozing", pose="perch", placed=True))      # back at the perch: he may settle
    assert b is not None and b.kind == "settle"
    L = life(); L.touch(); t[0] += 121                                          # a pose life itself left him in
    b = L.step(ctx(mode="dozing", pose="other", placed=False)); assert b is not None and b.kind == "settle"

def test_left_facing_a_spot_his_next_move_takes_him_back_to_the_perch():
    """A seq leaves him facing its spot ("until the next behaviour or settling"): when his next move comes due
    there, it is the way back to the perch. Never from a pose a person placed, never while held still; in Appy's
    focus and quiet hours too (easing back isn't seeking attention)."""
    def first(c, secs=400):
        for _ in range(secs):
            t[0] += 1; b = L.step(c)
            if b is not None: return b
    for mode in ("awake", "dozing"):
        for calm in ({}, dict(calm=True), dict(quiet=(10, 13))):              # (11:00 is in 10-13)
            L = life(); L.touch()
            b = first(ctx(mode=mode, pose="other", placed=False, idle_every=30.0, **calm))
            assert b is not None and b.kind == "back", (mode, calm, b)
    L = life(); L.touch(); kinds = set()
    for _ in range(600):
        t[0] += 1; b = L.step(ctx(pose="other", placed=True, idle_every=30.0))
        if b is not None: kinds.add(b.kind)
    assert kinds == {"gesture"}, kinds                                          # placed there: idles from there
    L = life(); L.touch()
    assert first(ctx(pose="other", placed=False, idle_every=30.0, can_move=False), 600) is None
    L = life(); L.touch()
    assert first(ctx(pose="perch", idle_every=30.0)).kind == "gesture"         # at the perch: an idle move

# ------------------------------------------------------------------------------- chatty test mode

def _gaps(L, c, secs=3600):
    """The seconds between his own moves over secs, stepping a second at a time."""
    at = []
    for _ in range(secs):
        t[0] += 1
        if L.step(c): at.append(t[0])
    return [b - a for a, b in zip(at, at[1:])]

def test_chatty_idles_every_20_to_40_s_and_normal_keeps_idle_every():
    g = _gaps(life(), ctx(chatty=True))
    assert len(g) >= 80 and min(g) >= 20 and max(g) <= 41, (len(g), min(g), max(g))
    g = _gaps(life(), ctx(idle_every=120.0))
    assert min(g) >= 60 and max(g) <= 181, (min(g), max(g))

def test_switching_chatty_on_draws_the_next_idle_again():
    L = life(); c = ctx(idle_every=600.0)
    L.step(c); assert L.snapshot(c)["next"] > 40
    c = ctx(idle_every=600.0, chatty=True)
    L.step(c); assert 20 <= L.snapshot(c)["next"] <= 40 and L.snapshot(c)["chatty"] is True

def test_chatty_keeps_every_no_of_the_normal_mode():
    """Only the gap changes: quiet hours, calm, the server's gates, Off and a limp arm still mean nothing."""
    for chatty in (False, True):
        L = life(hour=2)
        for _ in range(1800): t[0] += 1; assert L.step(ctx(chatty=chatty)) is None
        for kw in (dict(calm=True), dict(can_move=False), dict(mode="off"), dict(pose="limp")):
            L = life()
            for _ in range(600): t[0] += 1; assert L.step(ctx(chatty=chatty, **kw)) is None, (chatty, kw)

def test_chatty_settles_and_reacts_exactly_like_normal():
    settled = {}
    for chatty in (False, True):
        L = life(); L.touch(); t0 = t[0]
        while t[0] < t0 + 300:
            t[0] += 1; b = L.step(ctx(mode="dozing", chatty=chatty))
            if b and b.kind == "settle": settled[chatty] = t[0] - t0; break
    assert settled[False] == settled[True] and 119 <= settled[True] <= 121, settled
    a, b = life(), life()
    for r in ("praise", "hello", "scold", "trick", "praise"):
        x, y = a.react(r, ctx()), b.react(r, ctx(chatty=True))
        assert (x.names, x.frames, x.size, x.tempo) == (y.names, y.frames, y.size, y.tempo), r


# ------------------------------------------------------------------------------- place reactions (Part B)

from life import CALM_SIZE

def _arrive(L, place="doorway", first=True, away=40000.0):
    if not first and away is None and L._place is None:      # a plain move needs a baseline before it
        L.presence({"place": "doorway" if place != "doorway" else "desk", "first_today": False, "away_s": None, "t": t[0]})
    L.presence({"place": place, "first_today": first, "away_s": away, "t": t[0]})

def _dz(**kw):
    return ctx(mode="dozing", **kw)

def test_first_arrival_of_the_day_is_a_big_greeting_toward_the_door():
    L = life(); _arrive(L)
    b = L.step(_dz(place="doorway"))
    assert b.kind == "seq" and b.spot == "door" and b.names[0] == "wave" and "perk" in b.names
    assert L.mood.greeted == "2026-01-01"
    L2 = life(); L2.mood.greeted = "2026-01-01"; _arrive(L2, "desk", False, 3600.0)
    assert b.size > L2.step(_dz(place="desk")).size

def test_a_later_long_absence_gets_a_wave_and_a_bounce():
    L = life(); L.mood.greeted = "2026-01-01"; _arrive(L, "desk", False, 3600.0)
    b = L.step(_dz(place="desk")); assert b.names == ("wave", "perk") and b.spot == "desk"
    L = life(); L.mood.greeted = "2026-01-01"; _arrive(L, "workbench", False, 3600.0)
    assert L.step(_dz(place="workbench")).spot == "bench"
    L = life(); L.mood.greeted = "2026-01-01"; _arrive(L, "doorway", False, 3600.0)
    assert L.step(_dz(place="doorway")).spot == "door"

def test_a_short_return_on_a_greeted_day_is_no_event():
    L = life(); L.mood.greeted = "2026-01-01"; _arrive(L, "doorway", False, 100.0)
    assert L.step(_dz(place="doorway")) is None

def test_the_same_place_again_is_no_event():
    L = life(); L.mood.greeted = "2026-01-01"; _arrive(L, "desk", False, 3600.0)
    assert L.step(_dz(place="desk")).kind == "seq"
    L.presence({"place": "desk", "first_today": False, "away_s": None, "t": t[0]})
    b = L.step(_dz(place="desk")); assert b is None or b.kind != "seq"

def test_settling_at_the_desk_looks_and_waves_small():
    L = life(); _arrive(L, "corner", False, None); L.step(_dz(place="corner"))
    _arrive(L, "desk", False, None)
    b = L.step(_dz(place="desk"))
    assert b.spot == "desk" and b.names == ("wave",) and b.size <= 0.8 * L.mood.size_mult((23, 8)) + 1e-9

def test_the_bench_is_exciting_unless_appy_is_in_focus():
    L = life(); _arrive(L, "workbench", False, None)
    b = L.step(ctx(place="workbench", pose="perch"))
    assert b.spot == "bench" and b.names == ("dance",)       # noon: energy > 0.6
    L = life(hour=2); _arrive(L, "workbench", False, None)
    assert L.step(ctx(place="workbench")).names == ("perk",)
    L = life(); _arrive(L, "workbench", False, None)
    b = L.step(ctx(place="workbench", calm=True)); assert b.spot == "bench" and b.names == () and b.kind == "seq"

def test_the_corner_gets_a_glance_and_nothing_at_rest():
    L = life(); _arrive(L, "corner", False, None)
    b = L.step(ctx(place="corner")); assert b.names == ("glance",) and b.spot == ""
    L = life(); _arrive(L, "corner", False, None)
    assert L.step(_dz(place="corner", pose="rest")) is None

def test_going_out_droops_if_he_likes_tudor_then_dozing_settles():
    L = life(); L.mood.score = 0.5; _arrive(L, "out", False, None)
    b = L.step(_dz(place="out")); assert b.names == ("sad",) and b.size <= 0.5 * L.mood.size_mult((23, 8)) + 1e-9
    t[0] += 1; b = L.step(_dz(place="out")); assert b.kind == "settle"
    L = life(); L.mood.score = -0.5; _arrive(L, "out", False, None)
    b = L.step(_dz(place="out")); assert b is None or b.kind != "seq"
    L = life(); L.mood.score = 0.5; _arrive(L, "out", False, None)
    assert L.step(_dz(place="out", pose="rest")) is None

def test_out_means_low_energy_in_awake():
    m = mood(hour=11); assert m.energy((23, 8)) > 0.3 and m.energy((23, 8), out=True) <= 0.3
    assert mood(hour=2).energy((23, 8), out=True) == mood(hour=2).energy((23, 8))

def test_a_pending_greeting_is_dropped_by_a_closed_gate():
    L = life(); _arrive(L)
    assert L.step(_dz(can_move=False, place="doorway")) is None        # busy, the controls, Live off...: dropped
    t[0] += 1; assert L.step(_dz(place="doorway")) is None
    assert L.mood.greeted == ""                                          # not greeted: the next arrival may

def test_a_pose_a_person_placed_gets_no_place_reaction():
    L = life(); _arrive(L)
    assert L.step(_dz(place="doorway", pose="other", placed=True)) is None
    t[0] += 1; assert L.step(_dz(place="doorway")) is None              # dropped, not kept for later
    assert L.mood.greeted == ""
    L = life(); _arrive(L, "workbench", False, None)
    assert L.step(_dz(place="workbench", pose="other", placed=True)) is None
    L = life(); _arrive(L)                                               # placed at the perch: he may still greet
    assert L.step(_dz(place="doorway", pose="perch", placed=True)).kind == "seq"
    L = life(); _arrive(L)                                               # a pose he got to himself: he may
    assert L.step(_dz(place="doorway", pose="other", placed=False)).kind == "seq"

def test_a_newer_place_event_replaces_a_pending_one():
    L = life(); _arrive(L, "corner", False, None); _arrive(L, "workbench", False, None)
    assert L.step(ctx(place="workbench")).spot == "bench"

def test_quiet_hours_and_focus_make_place_reactions_small():
    for kw, hr in ((dict(calm=True), 11), ({}, 2)):
        L = life(hour=hr); _arrive(L)
        b = L.step(_dz(place="doorway", **kw)); assert b.size <= CALM_SIZE * L.mood.size_mult((23, 8)) * 1.15 + 1e-9
    L = life(); _arrive(L, "desk", False, None)
    assert L.step(_dz(place="desk", calm=True)).size <= CALM_SIZE * 0.7 * L.mood.size_mult((23, 8)) + 1e-9

def test_mode_off_has_no_place_reactions():
    L = life(); _arrive(L)
    assert L.step(ctx(mode="off")) is None
    assert L.step(_dz(place="doorway")) is None

def test_seq_with_no_names_is_shaped_without_crashing():
    b = life()._shaped("seq", (), ctx(), "x"); assert b.names == () and b.frames == []


# ------------------------------------------------------------------------------- Appy's intents (Part C)

from life import APPY_REACT_GAP_S, APPY_ABOUT_GAP_S, RALLY_MAX, ANSWERS, APPY_LOG_N

def _asks(L, n=1):
    for _ in range(n): L.mood.feed("appy_tease")

def test_a_tease_raises_the_grudge_and_he_answers_at_appy():
    L = life(); b = L.appy("appy_tease", ctx())
    assert L.mood.grudge_now() > 0 and L.mood.score_now() == 0.0
    assert b.kind == "seq" and b.spot == "appy" and b.names in [o[0] for o in ANSWERS["appy_tease"]], b.names
    assert b.away == (b.names == ("turn_back",))
    assert b.report["round"] == 1 and b.report["ended"] is False
    assert b.report["at"] == "appy" and b.report["did"] and b.report["why"]
    assert L.appy("appy_tease", ctx(mode="off")) is None

def test_one_reaction_per_minute_at_appy_but_the_grudge_still_rises():
    L = life(); assert L.appy("appy_tease", ctx())
    g = L.mood.grudge_now()
    t[0] += APPY_REACT_GAP_S - 1
    assert L.appy("appy_tease", ctx()) is None and L.mood.grudge_now() > g * 0.99 and L.mood.grudge_now() > g - 0.05
    t[0] += 2; assert L.appy("appy_tease", ctx()) is not None

def test_no_comebacks_in_focus_or_quiet_hours():
    L = life(); assert L.appy("appy_tease", ctx(calm=True)) is None and L.mood.grudge_now() > 0
    assert L.appy("appy_tease", ctx(quiet=(0, 23))) is None
    assert L.appy("appy_praise", ctx(calm=True)) is None
    assert L.appy("appy_tease", ctx()) is not None            # the cooldown was never started

def test_a_tease_at_rest_in_quiet_hours_only_raises_the_grudge():
    L = life(hour=2); b = L.appy("appy_tease", ctx(pose="rest"))
    assert b is None and L.mood.grudge_now() > 0

def test_appy_praise_lowers_the_grudge_with_a_bounce_at_appy():
    L = life(); _asks(L, 2); g = L.mood.grudge_now()
    b = L.appy("appy_praise", ctx())
    assert L.mood.grudge_now() < g and b.kind == "seq" and b.spot == "appy"
    assert (b.names, b.report["did"]) in [o[:2] for o in ANSWERS["appy_praise"]], b
    assert b.report == {"did": b.report["did"], "why": "you praised him", "at": "appy", "round": 1, "ended": False}

def _own(grudge_feeds, **kw):
    L = life(); _asks(L, grudge_feeds)
    return L, L.react("yes", ctx(**kw), intent="appy_own")

def test_appy_own_order_attitude_follows_the_grudge():
    L, b = _own(0)                                            # < 0.3: a tilt first
    assert b.kind == "seq" and b.spot == "appy" and b.names == ("huh", "nod") and not b.look_last
    assert b.report["at"] == "appy"
    L, b = _own(2)                                            # 0.3 .. 0.6: done, then a shake at Appy
    assert 0.3 <= L.mood.grudge_now() < 0.6
    assert b.names == ("nod", "shake") and b.spot == "appy" and b.look_last and b.report["did"]
    _, plain = _own(2, mode="off"); assert plain.kind == "gesture"
    L2 = life(); L2.mood.feed("command"); base = L2.react("yes", ctx())
    assert abs(b.tempo - 0.7 * base.tempo) < 1e-9
    L, b = _own(4)                                            # >= 0.6: refused
    assert L.mood.grudge_now() >= 0.6 and b.kind == "seq" and b.spot == "appy"
    assert b.names in (("shake",), ("mock",)) and b.report["did"].startswith("refused")
    assert b.report.get("refused") is True                    # the server reads this, not the words
    assert b.report["did"] == {"shake": "refused and shook his head at you", "mock": "refused and mocked you"}[b.names[0]]
    L, b = _own(2); assert "refused" not in b.report          # done with attitude: not a refusal
    L, b = _own(0); assert "refused" not in b.report
    for seed in range(20):                                    # either refusal, its own words
        L, b = _own(4); L.rng = random.Random(seed); L._appy_at = None
        b = L.react("hello", ctx(), intent="appy_own")
        assert b.report["refused"] and b.report["did"] in ("refused and shook his head at you", "refused and mocked you"), b.report

def test_appy_own_order_is_plain_in_focus():
    for g in (0, 2, 4):
        L, b = _own(g, calm=True)
        assert b.kind == "gesture" and b.names == ("nod",) and b.report is None and not b.spot
    L = life(); _asks(L, 4); L.appy("appy_tease", ctx())
    b = L.react("yes", ctx(calm=True), intent="appy_own"); assert b.kind == "gesture"   # focus beats the grudge

def test_appy_own_order_inside_the_gap_is_refused_at_a_high_grudge():
    """Appy's order right after a dig and his comeback, the usual way it comes: at 0.6 or more he refuses it
    anyway (a refusal is a small move, and the fight just now is the reason). Below that it is done plainly."""
    L = life(); _asks(L, 2); L.appy("appy_tease", ctx())       # comeback: the 60 s gap starts, grudge ~0.6
    _asks(L, 1); assert L.mood.grudge_now() >= 0.6
    t[0] += 5
    b = L.react("hello", ctx(), intent="appy_own", text="Dummy, wave")
    assert b.kind == "seq" and b.report.get("refused") is True, b
    assert L.appy_log[-1]["did"].startswith("refused"), L.appy_log[-1]
    L = life(); L.appy("appy_tease", ctx())                    # grudge 0.2: inside the gap, done plainly
    t[0] += 5
    b = L.react("hello", ctx(), intent="appy_own"); assert b.kind == "gesture" and b.report is None

def test_appy_own_order_is_plain_in_quiet_hours_and_starts_no_cooldown():
    L = life(); _asks(L, 4); b = L.react("yes", ctx(quiet=(0, 23)), intent="appy_own")
    assert b.kind == "gesture" and b.names == ("nod",) and b.report is None and not b.spot
    assert L.appy("appy_tease", ctx()) is not None            # no cooldown was started

def test_tudor_asked_is_unchanged():
    L = life(); _asks(L, 4); a = L.react("praise", ctx())
    L = life(); _asks(L, 4); b = L.react("praise", ctx(), intent="tudor_asked")
    assert a == b and a.kind == "gesture" and a.report is None and not a.spot

def test_feed_false_moves_without_feeding():
    L = life(); b = L.react("praise", ctx(), feed=False)
    assert b.kind == "gesture" and L.mood.score_now() == 0.0 and not L.mood.events

def test_tease_variants_never_repeat_twice_in_a_row():
    L = life(); _asks(L, 4); last = None
    for _ in range(40):
        t[0] += APPY_REACT_GAP_S
        b = L.appy("appy_tease", ctx())
        assert b.names != last; last = b.names

def test_a_higher_grudge_turns_his_back_or_mocks_more():
    def share(n):
        L = life(); k = 0
        for _ in range(300):
            L.mood.grudge, L.mood._grudge_t = n, t[0]; t[0] += APPY_REACT_GAP_S
            k += L.appy("appy_tease", ctx()).names != ("shake",)
        return k
    assert share(0.9) > share(0.0)

def test_mood_brief_rounds_to_two_places():
    L = life(); L.mood.feed("praise"); L.mood.feed("appy_tease")
    assert L.mood_brief() == {"score": 0.25, "energy": L.mood_brief()["energy"], "grudge": 0.2}

def test_appy_talking_about_him_gets_a_tilt_at_appy_and_no_mood_change():
    L = life(); b = L.appy("appy_about", ctx())
    assert b.kind == "seq" and b.spot == "appy" and "huh" in b.names
    assert (b.names, b.report["did"]) in [o[:2] for o in ANSWERS["appy_about"]], b
    assert b.report == {"did": b.report["did"], "why": "you were talking about him", "at": "appy", "round": 1, "ended": False}
    assert L.mood.grudge_now() == 0.0 and L.mood.score_now() == 0.0 and not L.mood.events
    t[0] += APPY_ABOUT_GAP_S - 1; assert L.appy("appy_about", ctx()) is None
    t[0] += 2; assert L.appy("appy_about", ctx()) is not None
    assert L.appy("appy_about", ctx(calm=True)) is None and L.appy("appy_about", ctx(mode="off")) is None

def test_a_word_from_appy_dropped_at_a_closed_gate_starts_no_cooldown():
    # Live off, the hush after the controls, a hand: the server drops the move, so it must not use up the
    # minute either, or the next line (gate open by then) is "noted" too
    for intent in ("appy_tease", "appy_praise", "appy_about"):
        L = life(); g = L.mood.grudge_now()
        assert L.appy(intent, ctx(can_move=False)) is None
        if intent == "appy_tease": assert L.mood.grudge_now() > g         # the mood still heard it
        t[0] += 5; assert L.appy(intent, ctx()) is not None, intent

def test_no_gaps_debug_drops_every_timing_limit_but_not_the_gates():
    """Debug "No limits" (the page, reset at restart): no gap between Appy reactions or tilts, idle moves every
    DEBUG_IDLE_S, quiet hours ignored. A shut server gate, Off, Appy's focus, a limp arm and rest stay as they are."""
    from life import DEBUG_IDLE_S
    L = life(); d = ctx(no_gaps=True)
    for intent in ("appy_tease", "appy_praise", "appy_about", "appy_tease", "appy_about"):
        assert L.appy(intent, d) is not None, intent                       # back to back, no 60 s gap
    assert L.react("yes", d, intent="appy_own").report                     # attitude too, straight after
    g = _gaps(life(), ctx(no_gaps=True))
    assert min(g) >= DEBUG_IDLE_S[0] and max(g) <= DEBUG_IDLE_S[1] + 1, (min(g), max(g))
    L = life(hour=2)                                                       # quiet hours: ignored
    assert L.appy("appy_tease", ctx(no_gaps=True)) is not None
    assert any(L.step(ctx(no_gaps=True)) for _ in range(30) if not t.__setitem__(0, t[0] + 1))
    L = life()
    assert L.appy("appy_tease", ctx(no_gaps=True, can_move=False)) is None
    assert L.appy("appy_tease", ctx(no_gaps=True, calm=True)) is None
    assert L.appy("appy_tease", ctx(no_gaps=True, mode="off")) is None
    for _ in range(60): t[0] += 1; assert L.step(ctx(no_gaps=True, can_move=False)) is None
    for _ in range(60): t[0] += 1; assert L.step(ctx(no_gaps=True, pose="limp")) is None


def test_a_rally_with_appy_goes_on_for_a_few_rounds_then_he_ends_it():
    """Tudor, 14 Dec: Appy digs, DUMMY answers, Appy answers that, DUMMY again... "at times so it doesn't feel scripted".
    Round 1 is a fresh line (the 60 s gap applies); rounds 2+ answer Appy's reply to his report, with no gap. He keeps
    going with a falling chance, and ends with a closing gesture (report ended); by RALLY_MAX at the latest."""
    from life import RALLY_MAX
    lengths, closers = [], set()
    for seed in range(40):
        L = life(); L.rng = random.Random(seed)
        b = L.appy("appy_tease", ctx()); assert b.report["round"] == 1 and b.report["ended"] is False, b.report
        n = 1
        while not b.report["ended"]:
            n += 1; t[0] += 3
            b = L.appy(random.Random(seed + n).choice(("appy_tease", "appy_about", "appy_praise")), ctx(), round=n)
            assert b is not None and b.report["round"] == n, (n, b)
        assert n <= RALLY_MAX
        lengths.append(n); closers.add(b.names)
    assert min(lengths) <= 2 and max(lengths) >= 4, lengths          # sometimes short, sometimes long: not scripted
    assert len(set(lengths)) >= 3 and len(closers) >= 2, (lengths, closers)

def test_a_rally_round_skips_the_gap_but_never_a_gate_and_a_fresh_line_still_waits():
    L = life(); assert L.appy("appy_tease", ctx())
    t[0] += 5
    assert L.appy("appy_tease", ctx()) is None                           # a fresh line: the 60 s gap
    assert L.appy("appy_tease", ctx(), round=2) is not None              # Appy's reply to his report: no gap
    assert L.appy("appy_tease", ctx(can_move=False), round=3) is None    # every gate still holds
    assert L.appy("appy_tease", ctx(calm=True), round=3) is None
    assert L.appy("appy_tease", ctx(), round=RALLY_MAX + 1).report["ended"] is True   # past the cap: only a closer

def test_the_page_names_appy_where_the_report_says_you():
    """The report goes to Appy, so it says "mocked you"; the page is read by Tudor, so there it is "mocked Appy"."""
    for _ in range(20):
        L = life()
        b = L.appy("appy_tease", ctx(), text="toaster")
        e = L.appy_log[-1]
        assert " you" in b.report["did"], b.report
        assert " you" not in e["did"] and "Appy" in e["did"], e
        assert "you " not in e["why"][1] and not e["why"][1].endswith("you"), e["why"]
    L = life(); L.mood.feed("appy_tease"); L.mood.feed("appy_tease"); L.mood.feed("appy_tease")
    b = L.react("wave", ctx(), intent="appy_own", text="wave, toaster")
    assert b.report["did"] in ("refused and shook his head at you", "refused and mocked you"), b.report
    assert L.appy_log[-1]["did"] == b.report["did"].replace("you", "Appy"), L.appy_log[-1]


def test_the_appy_log_says_what_he_picked_and_why():
    """The page's Appy tab: each of Appy's lines, what he did (or that he didn't answer, and why), the grudge before
    and after, the options he picked from with their weights, and the roll that kept an exchange going or ended it."""
    L = life()
    b = L.appy("appy_tease", ctx(), text="you overgrown toaster")
    e = L.appy_log[-1]
    assert (e["intent"], e["text"], e["did"], e["grudge"], e["round"]) == (
        "appy_tease", "you overgrown toaster", b.report["did"].replace("you", "Appy"), [0.0, 0.2], 1), e
    assert e["why"][0] == "a fresh line: he answers in kind", e["why"]
    assert e["why"][1].startswith("picked from: shook his head at Appy 2.0, mocked Appy 1.4"), e["why"]
    assert e["why"][2] == "grudge 0.20 weights the spiteful ones x1.4", e["why"]
    t[0] += 3
    L.appy("appy_tease", ctx(), round=2, text="still a toaster")
    e = L.appy_log[-1]
    assert re.match(r"round 2: (kept it going|ended it) \(85% \+ 8% grudge = 93% chance, rolled \d+%\)$", e["why"][0]), e["why"]
    assert e["grudge"] == [0.2, 0.4] and e["ended"] == (e["why"][0].startswith("round 2: ended")), e
    t[0] += 3
    L.appy("appy_tease", ctx(), round=RALLY_MAX, text="last word")
    assert L.appy_log[-1]["why"][0] == f"round {RALLY_MAX}, the most an exchange goes: he ends it", L.appy_log[-1]
    L.appy("appy_praise", ctx(can_move=False), text="nice one", gate="you touched the controls")
    e = L.appy_log[-1]
    assert (e["did"], e["why"]) == (None, ["you touched the controls"]) and e["grudge"][1] < e["grudge"][0], e
    t[0] += 1
    assert L.appy("appy_tease", ctx(), text="puppy") is None                 # inside the minute after his answer
    assert re.match(r"answered Appy \d+ s ago \(once every 60 s\)$", L.appy_log[-1]["why"][0]), L.appy_log[-1]
    L.appy("appy_tease", ctx(calm=True), text="focus")
    assert L.appy_log[-1]["why"] == ["Appy is in focus mode"]
    snap = L.snapshot(ctx())
    assert [x["text"] for x in snap["appy"][:2]] == ["focus", "puppy"] and snap["appy_free_in"] > 0, snap["appy"]
    assert len(L.appy_log) <= APPY_LOG_N


def test_the_appy_log_has_his_attitude_to_appys_own_orders():
    for feeds, said in ((0, "under 0.3: does Appy's order, with a tilt first"),
                        (2, "0.3-0.6: does Appy's order, slowly, then shakes his head"),
                        (4, "0.6 or more: he refuses Appy's orders")):
        L = life(); _asks(L, feeds)
        b = L.react("yes", ctx(), intent="appy_own", text="Dummy, nod")
        e = L.appy_log[-1]
        assert (e["intent"], e["text"], e["did"]) == ("appy_own", "Dummy, nod", b.report["did"].replace("you", "Appy")), e
        assert e["why"][0].endswith(said), e["why"]
    t[0] += 1                                                     # too soon for another, at grudge 0.8: still refused
    b = L.react("yes", ctx(), intent="appy_own", text="Dummy, nod again")
    assert b.report["refused"] and L.appy_log[-1]["did"].startswith("refused"), L.appy_log[-1]
    L = life(); L.react("yes", ctx(), intent="appy_own", text="Dummy, nod")
    t[0] += 1                                                     # too soon, at grudge 0: done plainly, and said why
    b = L.react("yes", ctx(), intent="appy_own", text="Dummy, nod again")
    assert b.kind == "gesture" and L.appy_log[-1]["did"] == "did it plainly (yes)", L.appy_log[-1]
    assert L.appy_log[-1]["why"][0].startswith("answered Appy"), L.appy_log[-1]


def test_his_answers_to_appy_vary_round_to_round():
    L = life(); seen = []
    for n in range(1, 30):
        t[0] += 61; b = L.appy("appy_praise", ctx()); seen.append(b.names)
    assert len(set(seen)) >= 2 and all(a != b for a, b in zip(seen, seen[1:])), seen


def test_a_mention_never_blocks_the_next_digs_comeback():
    L = life(); assert L.appy("appy_about", ctx())
    assert L.appy("appy_tease", ctx()) is not None            # straight after the tilt
    t[0] += 5; assert L.appy("appy_about", ctx()) is None     # but a dig does start the tease cooldown

def test_appys_words_on_a_placed_pose_move_the_mood_but_not_him():
    for intent in ("appy_tease", "appy_praise", "appy_about"):
        L = life(); _asks(L, 1); g = L.mood.grudge_now()
        assert L.appy(intent, ctx(pose="other", placed=True)) is None, intent
        if intent == "appy_tease": assert L.mood.grudge_now() > g
        if intent == "appy_praise": assert L.mood.grudge_now() < g
        assert L.appy(intent, ctx()) is not None, intent                # no cooldown was started
    L = life(); assert L.appy("appy_tease", ctx(pose="perch", placed=True)) is not None

def test_appys_own_orders_never_touch_tudors_score():
    for reaction in ("praise", "dance", "hello", "thanks", "scold", "yes"):
        for kw in ({}, dict(calm=True), dict(mode="off"), dict(quiet=(0, 23))):
            L = life(); t0 = t[0]; t[0] += 100
            L.react(reaction, ctx(**kw), intent="appy_own")
            assert L.mood.score_now() == 0.0 and not L.mood.events, (reaction, kw, L.mood.events)
            assert L.mood.last_touch == t[0] != t0, (reaction, kw)         # but it resets the attention clock
    L = life(); L.react("praise", ctx(), intent="tudor_asked"); assert L.mood.score_now() > 0   # Tudor's ask does

def _seen(L, place):
    L.presence({"place": place, "first_today": False, "away_s": None, "t": t[0]})

def test_the_first_presence_after_a_start_is_a_baseline():
    L = life(); _seen(L, "workbench")
    assert L.step(ctx(place="workbench", pose="perch")) is None
    _seen(L, "desk"); assert L.step(ctx(place="desk")).spot == "desk"       # a real change
    _seen(L, "unknown"); _seen(L, "workbench")
    assert L.step(ctx(place="workbench")) is None                           # after unknown: a baseline again
    L = life(); L.presence({"place": "doorway", "first_today": True, "away_s": 40000.0, "t": t[0]})
    assert L.step(_dz(place="doorway")).spot == "door"                      # an arrival is never a baseline
    L = life(); L.presence({"place": "desk", "first_today": False, "away_s": 3600.0, "t": t[0]})
    assert L.step(_dz(place="desk")) is not None

def test_told_to_rest_neither_a_place_nor_appy_gets_him_up_until_tudor_does():
    """Tudor's explicit rest wins: at the rest pose, a place event, Appy's dig, praise or mention don't get him up
    (the mood still hears Appy); his next touch, word or a mode change does."""
    L = life(); _seen(L, "desk"); L.told_to_rest()
    for _ in range(30): t[0] += 1; assert L.step(ctx(pose="rest")) is None
    _seen(L, "workbench")
    t[0] += 1; assert L.step(ctx(pose="rest")) is None                       # dropped, not kept for later
    for intent in ("appy_tease", "appy_praise", "appy_about"):
        t[0] += APPY_REACT_GAP_S; assert L.appy(intent, ctx(pose="rest")) is None, intent
    assert L.mood.grudge_now() > 0 and L.resting("rest") and not L.resting("perch")
    L.touch()                                                               # Tudor: he may get up again
    assert not L.resting("rest") and L.appy("appy_tease", ctx(pose="rest")) is not None
    L = life(); _seen(L, "desk"); L.told_to_rest(); L.step(ctx(pose="rest"))
    L.step(ctx(mode="dozing", pose="rest")); _seen(L, "workbench")         # a mode change
    assert L.step(ctx(mode="dozing", pose="rest")).spot == "bench"
    L = life(); _seen(L, "desk"); L.told_to_rest(); _seen(L, "workbench")   # rest told, but up: a place reacts
    assert L.step(ctx(pose="perch")).spot == "bench"

def test_in_focus_or_quiet_hours_he_still_comes_back_from_a_spot():
    """Easing back to the perch after a place look isn't attention-seeking: Appy's focus and quiet hours don't keep
    him facing the spot (Awake has no settle to bring him back)."""
    for calm, hour in ((True, 11), (False, 2)):
        L = life(hour); _seen(L, "desk"); _seen(L, "workbench")
        b = L.step(ctx(calm=calm)); assert b.kind == "seq" and b.spot == "bench", b
        got = None
        for _ in range(600):
            t[0] += 1; got = L.step(ctx(pose="other", calm=calm))
            if got: break
        assert got is not None and got.kind == "back", (calm, hour, got)
        t[0] += 1000; assert L.step(ctx(calm=calm)) is None                # back on the perch: calm again
        assert L.step(ctx(pose="other", placed=True, calm=calm)) is None    # a pose a person placed stays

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
