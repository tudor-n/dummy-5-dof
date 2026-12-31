"""Offline tests for camctl.py - camera controls, light metering, auto-exposure. No camera needed.

Run with:  python test_camctl.py        (or: pytest test_camctl.py)

The V4L2 tests talk to FakeDevice, which answers the three ioctls the way the kernel does
(same struct layouts, same clamping is NOT done for us - the driver rejects out-of-range
values, so Controls must clamp itself). test_real_camera_reads_back reads (never writes)
a real /dev/video* when one is present, to pin the struct layout against a live driver.
"""
import fcntl, json, os, struct, tempfile
from pathlib import Path
import numpy as np

import camctl as C
import vision as V

Q = "<II32siiiiI2I"


class FakeDevice:
    """Kernel side of VIDIOC_QUERYCTRL / G_CTRL / S_CTRL for a made-up camera."""
    def __init__(self, ctrls):
        # cid -> dict(name, min, max, step, default, value, flags)
        self.c = {cid: dict(v, value=v.get("value", v["default"]), flags=v.get("flags", 0)) for cid, v in ctrls.items()}
        self.writes = []

    def ioctl(self, fd, req, buf):
        if req == C.VIDIOC_QUERYCTRL:
            cid = struct.unpack_from("<I", buf)[0]
            if cid not in self.c: raise OSError(22, "Invalid argument")
            d = self.c[cid]
            struct.pack_into(Q, buf, 0, cid, 1, d["name"].encode(), d["min"], d["max"], d["step"], d["default"], d["flags"], 0, 0)
        elif req in (C.VIDIOC_G_CTRL, C.VIDIOC_S_CTRL):
            cid, val = struct.unpack_from("<Ii", buf)
            if cid not in self.c: raise OSError(22, "Invalid argument")
            d = self.c[cid]
            if req == C.VIDIOC_G_CTRL:
                struct.pack_into("<Ii", buf, 0, cid, d["value"])
            else:
                if not d["min"] <= val <= d["max"]: raise OSError(34, "Numerical result out of range")
                # uvcvideo: the exposure time is inactive, and writing it EACCES, unless exposure is manual
                if cid == C.EXPOSURE_ABS and self.c.get(C.EXPOSURE_AUTO, {}).get("value", C.MANUAL) != C.MANUAL:
                    raise OSError(13, "Permission denied")
                d["value"] = val; self.writes.append((cid, val))
        else:
            raise OSError(25, "Inappropriate ioctl for device")
        return 0

    def controls(self):
        return C.Controls(fd=-1, ioctl=self.ioctl)


def uvc(over=None):
    """A typical UVC webcam: auto exposure menu, exposure time in 100 us, gain, backlight, power line."""
    d = {C.EXPOSURE_AUTO: dict(name="Auto Exposure", min=0, max=3, step=1, default=3),
         C.EXPOSURE_ABS: dict(name="Exposure Time, Absolute", min=3, max=2047, step=1, default=250),
         C.EXPOSURE_PRIORITY: dict(name="Exposure, Dynamic Framerate", min=0, max=1, step=1, default=1),
         C.GAIN: dict(name="Gain", min=0, max=255, step=1, default=0),
         C.BACKLIGHT: dict(name="Backlight Compensation", min=0, max=1, step=1, default=0),
         C.POWER_LINE: dict(name="Power Line Frequency", min=0, max=2, step=1, default=2)}
    d.update(over or {})
    return FakeDevice(d)


def settings(**s):
    base = {k: V.DEFAULT_SETTINGS[k] for k in V.DEFAULT_SETTINGS if k.startswith("cam_")}
    base.update(s)
    return base


# --------------------------------------------------------------------------- ioctl plumbing

def test_ioctl_numbers_match_the_kernel_headers():
    # videodev2.h on every Linux ABI with 32-bit int: _IOWR('V', 27/28/36, ...)
    assert C.VIDIOC_G_CTRL == 0xC008561B
    assert C.VIDIOC_S_CTRL == 0xC008561C
    assert C.VIDIOC_QUERYCTRL == 0xC0445624


def test_query_reports_the_range():
    q = uvc().controls().query(C.EXPOSURE_ABS)
    assert (q["min"], q["max"], q["step"], q["default"]) == (3, 2047, 1, 250), q
    assert q["name"] == "Exposure Time, Absolute"


def test_query_of_a_missing_control_is_none():
    dev = uvc(); del dev.c[C.GAIN]
    assert dev.controls().query(C.GAIN) is None


def test_set_clamps_into_the_range_instead_of_failing():
    dev = uvc(); ctl = dev.controls(); dev.c[C.EXPOSURE_AUTO]["value"] = C.MANUAL
    assert ctl.set(C.EXPOSURE_ABS, 99999) == 2047
    assert dev.c[C.EXPOSURE_ABS]["value"] == 2047
    assert ctl.set(C.EXPOSURE_ABS, -5) == 3


def test_set_snaps_to_the_step():
    dev = uvc({C.GAIN: dict(name="Gain", min=0, max=100, step=10, default=0)})
    assert dev.controls().set(C.GAIN, 47) == 50


def test_set_of_a_missing_control_writes_nothing():
    dev = uvc(); del dev.c[C.GAIN]
    assert dev.controls().set(C.GAIN, 10) is None
    assert dev.writes == []


def test_disabled_control_is_treated_as_missing():
    dev = uvc(); dev.c[C.GAIN]["flags"] = C.FLAG_DISABLED
    assert dev.controls().query(C.GAIN) is None


def test_real_camera_reads_back():
    """Read-only: the struct layout against a real driver, when this machine has a camera."""
    nodes = sorted(Path("/dev").glob("video*"))
    if not nodes: print("    (no /dev/video*, skipped)"); return
    try: ctl = C.Controls.open(str(nodes[0]))
    except OSError as e: print(f"    ({nodes[0]} not openable: {e}, skipped)"); return
    try:
        found = [cid for cid in (C.EXPOSURE_AUTO, C.EXPOSURE_ABS, C.BRIGHTNESS) if ctl.query(cid)]
        if not found: print("    (camera exposes none of the probed controls, skipped)"); return
        for cid in found:
            q = ctl.query(cid)
            assert q["min"] <= q["default"] <= q["max"], q
            assert q["min"] <= ctl.get(cid) <= q["max"]
    finally:
        ctl.close()


# --------------------------------------------------------------------------- apply settings

def test_manual_exposure_switches_auto_off_before_writing_the_time():
    # A UVC camera ignores (or rejects) the exposure time while auto exposure is on.
    dev = uvc()
    C.apply(dev.controls(), settings(cam_exposure=120))
    order = [cid for cid, _ in dev.writes]
    assert (C.EXPOSURE_AUTO, C.MANUAL) in dev.writes
    assert order.index(C.EXPOSURE_AUTO) < order.index(C.EXPOSURE_ABS)
    assert dev.c[C.EXPOSURE_ABS]["value"] == 120


def test_blank_exposure_gives_the_camera_its_auto_exposure_back():
    dev = uvc(); dev.c[C.EXPOSURE_AUTO]["value"] = C.MANUAL
    C.apply(dev.controls(), settings(cam_exposure=None))
    assert dev.c[C.EXPOSURE_AUTO]["value"] == 3


def test_blank_settings_restore_the_camera_defaults():
    dev = uvc(); dev.c[C.GAIN]["value"] = 200; dev.c[C.POWER_LINE]["value"] = 0
    C.apply(dev.controls(), settings())
    assert dev.c[C.GAIN]["value"] == 0
    assert dev.c[C.POWER_LINE]["value"] == 2


def test_keep_fps_stops_the_camera_stretching_the_exposure():
    dev = uvc()
    C.apply(dev.controls(), settings(cam_keep_fps=True))
    assert dev.c[C.EXPOSURE_PRIORITY]["value"] == 0
    C.apply(dev.controls(), settings(cam_keep_fps=False))
    assert dev.c[C.EXPOSURE_PRIORITY]["value"] == 1


def test_apply_says_when_the_camera_lacks_a_control_that_was_set():
    dev = uvc(); del dev.c[C.GAIN]
    notes = C.apply(dev.controls(), settings(cam_gain=40))
    assert any("gain" in n.lower() for n in notes), notes


def test_apply_is_quiet_about_missing_controls_left_blank():
    dev = uvc(); del dev.c[C.GAIN]; del dev.c[C.BACKLIGHT]
    assert C.apply(dev.controls(), settings()) == []


def test_ranges_report_what_the_ui_needs():
    r = C.ranges(uvc().controls())
    assert r["cam_exposure"] == {"min": 3, "max": 2047, "default": 250}
    dev = uvc(); del dev.c[C.GAIN]
    assert "cam_gain" not in C.ranges(dev.controls())


# --------------------------------------------------------------------------- metering

def test_meter_leaves_glare_out_of_the_brightness():
    g = np.full((100, 200), 120, np.uint8); g[:, :100] = 255
    m = C.meter(g)
    assert abs(m["mean"] - 120) < 1, m
    assert abs(m["sat"] - 0.5) < 0.02, m


def test_meter_counts_crushed_blacks():
    g = np.full((100, 100), 100, np.uint8); g[:24] = 3      # 24 rows: whole multiples of the stride
    assert abs(C.meter(g)["dark"] - 0.24) < 0.02


def test_meter_only_looks_inside_the_roi():
    g = np.full((100, 100), 30, np.uint8); g[40:60, 40:60] = 200
    m = C.meter(g, roi=(40, 40, 60, 60))
    assert abs(m["mean"] - 200) < 1, m


def test_meter_of_a_blown_out_frame_reads_as_too_bright():
    m = C.meter(np.full((50, 50), 255, np.uint8))
    assert m["mean"] == 255 and m["sat"] == 1.0


def test_sat_near_finds_glare_on_one_spot():
    g = np.full((200, 200), 90, np.uint8); g[40:80, 40:80] = 255
    assert C.sat_near(g, (60, 60), 20) > 0.9
    assert C.sat_near(g, (150, 150), 20) == 0.0
    assert C.sat_near(g, (-500, 60), 20) == 0.0     # off frame: nothing to see, not a crash


def test_verdict_dark():
    v = C.verdict({"mean": 30, "sat": 0.0, "dark": 0.4})
    assert v and v[0] == "dark", v


def test_verdict_glare():
    v = C.verdict({"mean": 120, "sat": 0.05, "dark": 0.0})
    assert v and v[0] == "glare", v


def test_verdict_fine():
    assert C.verdict({"mean": 115, "sat": 0.001, "dark": 0.01}) is None


# --------------------------------------------------------------------------- auto exposure

E, G = (3, 2047), (0, 255)


def test_ae_step_dark_raises_exposure_first():
    exp, gain, done = C.ae_step(50, 0, 40, E, G, cap=300)
    assert not done and exp > 50 and gain == 0


def test_ae_step_dark_at_the_cap_raises_gain():
    exp, gain, done = C.ae_step(300, 0, 40, E, G, cap=300)
    assert not done and exp == 300 and gain > 0


def test_ae_step_never_goes_past_the_cap():
    exp, _, _ = C.ae_step(280, 0, 5, E, G, cap=300)
    assert exp <= 300


def test_ae_step_bright_drops_gain_before_exposure():
    exp, gain, done = C.ae_step(200, 100, 220, E, G, cap=300)
    assert not done and gain < 100 and exp == 200


def test_ae_step_bright_without_gain_left_lowers_exposure():
    exp, gain, done = C.ae_step(200, 0, 220, E, G, cap=300)
    assert not done and exp < 200 and gain == 0


def test_ae_step_on_target_is_done():
    assert C.ae_step(100, 0, C.AE_TARGET, E, G, cap=300)[2]


def test_ae_step_without_a_gain_control_still_works():
    exp, gain, done = C.ae_step(300, None, 40, E, None, cap=300)
    assert done and exp == 300 and gain is None      # nothing left to turn: best it can do


def sim(dev, scene):
    """A camera that is linear in exposure and in (1 + gain/64), clipped at white."""
    def measure():
        e = dev.c[C.EXPOSURE_ABS]["value"]; g = dev.c[C.GAIN]["value"] if C.GAIN in dev.c else 0
        return {"mean": min(255.0, scene * e * (1 + g / 64)), "sat": 0.0, "dark": 0.0}
    return measure


def test_auto_expose_converges_in_a_dim_room():
    dev = uvc()
    r = C.auto_expose(dev.controls(), sim(dev, scene=0.15), cap=200, settle=lambda: None)
    assert r["ok"], r
    assert abs(r["mean"] - C.AE_TARGET) <= C.AE_TOL * C.AE_TARGET, r
    assert r["exposure"] == 200 and r["gain"] > 0, r        # capped for blur, gain makes up the rest
    assert dev.c[C.EXPOSURE_AUTO]["value"] == C.MANUAL


def test_auto_expose_converges_in_a_bright_room():
    dev = uvc(); dev.c[C.GAIN]["value"] = 80
    r = C.auto_expose(dev.controls(), sim(dev, scene=3.0), cap=200, settle=lambda: None)
    assert r["ok"], r
    assert r["gain"] == 0 and r["exposure"] < 60, r


def test_auto_expose_reports_failure_when_the_room_is_too_dark():
    dev = uvc()
    r = C.auto_expose(dev.controls(), sim(dev, scene=0.001), cap=200, settle=lambda: None)
    assert not r["ok"] and r["exposure"] == 200 and r["gain"] == 255, r


def table(dev, *parts):
    """The same camera looking at a table made of (share of the picture, brightness per unit of light),
    clipped at white and metered by the real meter: sat and mean come out as they do on the bench."""
    def frame():
        light = dev.c[C.EXPOSURE_ABS]["value"] * (1 + dev.c[C.GAIN]["value"] / 64)
        rows = [np.full((int(round(1000 * share)), 100), min(255, scene * light), np.uint8) for share, scene in parts]
        return np.vstack(rows)
    return frame, lambda: C.meter(frame())


def test_auto_expose_backs_off_a_washed_out_table():
    # 2026-12-31: set in the dark (full gain), run again with the light on. The white table was blown
    # out and left out of the metering, and the black mat alone read 110, the target: "Exposure set",
    # nothing changed, and no marker could be seen.
    dev = uvc(); dev.c[C.EXPOSURE_ABS]["value"] = 200; dev.c[C.GAIN]["value"] = 255
    light = 200 * (1 + 255 / 64)
    frame, measure = table(dev, (0.55, 110 / light), (0.45, 5 * 110 / light))
    assert abs(measure()["mean"] - C.AE_TARGET) < 2 and measure()["sat"] > 0.4, measure()
    r = C.auto_expose(dev.controls(), measure, cap=200, settle=lambda: None)
    assert r["ok"], r
    assert measure()["sat"] == 0.0 and frame().max() > 120, (r, measure())    # nothing blown, and not dark


def test_auto_expose_still_ignores_a_big_reflection():
    # a lamp mirrored in the table stays white at any usable exposure: darkening for it only loses the table
    dev = uvc()
    frame, measure = table(dev, (0.8, 1.0), (0.2, 60.0))
    r = C.auto_expose(dev.controls(), measure, cap=200, settle=lambda: None)
    assert r["ok"] and abs(r["mean"] - C.AE_TARGET) <= C.AE_TOL * C.AE_TARGET, r


def test_auto_expose_settles_below_target_when_more_would_blow_the_table_out():
    # mostly black mat: on target the white part is blown out, just under it nothing is
    dev = uvc()
    frame, measure = table(dev, (0.75, 0.2), (0.25, 2.0))
    r = C.auto_expose(dev.controls(), measure, cap=200, settle=lambda: None)
    assert r["ok"] and measure()["sat"] == 0.0 and frame().max() > 120, (r, measure())
    assert r["steps"] < 16, r                        # settled, didn't hunt until the steps ran out


def test_auto_expose_says_too_bright_when_the_table_stays_blown_out():
    dev = uvc()
    frame, measure = table(dev, (0.5, 20.0), (0.5, 500.0))
    r = C.auto_expose(dev.controls(), measure, cap=200, settle=lambda: None)
    assert not r["ok"] and "too bright" in r["why"], r


def test_auto_expose_needs_a_manual_exposure_control():
    dev = uvc(); del dev.c[C.EXPOSURE_ABS]
    r = C.auto_expose(dev.controls(), sim(dev, 1.0), cap=200, settle=lambda: None)
    assert not r["ok"] and "exposure" in r["why"].lower(), r


# --------------------------------------------------------------------------- vision.json settings

def _vision(tmp):
    v = V.Vision(tmp, 0, lambda *a, **k: None)
    return v


def test_camera_settings_persist_and_blank_means_auto():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vision(tmp)
        v.set_setting("cam_exposure", "150")
        v.set_setting("cam_keep_fps", True)
        s = json.loads((Path(tmp) / "vision.json").read_text())["settings"]
        assert s["cam_exposure"] == 150 and s["cam_keep_fps"] is True, s
        v.set_setting("cam_exposure", "")
        assert v.s["cam_exposure"] is None


def test_camera_setting_change_reaches_the_camera():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vision(tmp); dev = uvc(); v.ctl = dev.controls()
        v.set_setting("cam_gain", 33)
        assert dev.c[C.GAIN]["value"] == 33


def test_status_reports_a_dark_image():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vision(tmp)
        v._meter_light(np.full((120, 160), 25, np.uint8), {})
        light = v.status()["light"]
        assert light["verdict"][0] == "dark", light


def test_glare_hiding_a_marker_is_named():
    with tempfile.TemporaryDirectory() as tmp:
        v = _vision(tmp)
        g = np.full((400, 400), 110, np.uint8); g[80:120, 280:320] = 255
        where = {0: (50, 50), 1: (300, 100), 2: (50, 350), 3: (350, 350)}
        v.project = lambda pts: np.array([where[i] for i in sorted(v.markers)], float)
        v.rvec = np.zeros(3); v.tvec = np.zeros(3)
        v._meter_light(g, {0: where[0], 2: where[2], 3: where[3]})   # marker 1 not detected
        assert v.status()["light"]["glare_markers"] == [1]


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
