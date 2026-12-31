"""camctl.py - the camera's own exposure controls, and how much light the image really has.

Three things, all independent of the rest of vision:
  Controls     V4L2 controls through raw ioctls on Linux (no v4l2-ctl, no extra package).
               Opened on a second file descriptor next to OpenCV's: V4L2 allows that while streaming.
  meter        brightness of a frame with the blown-out pixels left OUT. Glare is the thing to
               meter around, not with: averaged in, one reflection darkens the whole table.
  auto_expose  a software auto-exposure that runs once and then stays put. The camera's own AE
               meters the whole frame, keeps hunting as a hand moves through, and in a dim room
               stretches the exposure (blur, lost frame rate). This one caps the exposure for
               blur and makes up the rest with gain, then the values are saved.

Settings (vision.json "settings", blank = the camera's own default / auto):
  cam_exposure  exposure time in the driver's units (UVC: 100 us, so 200 = 20 ms); blank = auto
  cam_gain, cam_backlight, cam_powerline (0 off, 1 = 50 Hz, 2 = 60 Hz)
  cam_keep_fps  True = the camera may not slow the frame rate to expose longer
  cam_max_exposure  the cap auto_expose uses (motion blur grows with it)
"""
import os, struct, time

try:
    import fcntl
except ImportError:          # Windows: no V4L2, Controls.open fails and the camera keeps its own settings
    fcntl = None


def _iowr(nr, size):
    return (3 << 30) | (size << 16) | (ord("V") << 8) | nr


_QUERY = "<II32siiiiI2I"    # struct v4l2_queryctrl
_CTRL = "<Ii"               # struct v4l2_control
VIDIOC_G_CTRL = _iowr(27, struct.calcsize(_CTRL))
VIDIOC_S_CTRL = _iowr(28, struct.calcsize(_CTRL))
VIDIOC_QUERYCTRL = _iowr(36, struct.calcsize(_QUERY))
FLAG_DISABLED = 0x0001

BRIGHTNESS = 0x00980900
GAIN = 0x00980913
POWER_LINE = 0x00980918
BACKLIGHT = 0x0098091C
EXPOSURE_AUTO = 0x009A0901       # menu: 1 = manual, 3 = aperture priority (UVC's "auto")
EXPOSURE_ABS = 0x009A0902        # UVC: units of 100 us
EXPOSURE_PRIORITY = 0x009A0903   # 1 = the camera may drop the frame rate to expose longer
MANUAL = 1

SAT = 250            # a pixel at or above this is blown out
DARK = 16            # at or below this is crushed black
DARK_MEAN = 60       # metered mean under this: too dark to trust detection
GLARE_SAT = 0.01     # more than this fraction of the table blown out: glare
AE_TARGET = 110.0    # metered mean auto_expose aims for (leaves headroom under the glare)
AE_TOL = 0.12        # within this fraction of the target is done
AE_WASHED = 0.15     # more of the table blown out than this: it's the table itself, not a glare spot
AE_BACKOFF = 0.6     # how far each step then dims
AE_REFLECTION = 30   # the rest this dark and it's still blown out: a reflection after all, ignore it


class Controls:
    """V4L2 controls of one /dev/video node. ioctl is injectable for tests."""

    def __init__(self, fd, ioctl=None):
        self.fd = fd
        self._ioctl = ioctl or fcntl.ioctl

    @classmethod
    def open(cls, path):
        if fcntl is None: raise OSError("camera controls need Linux (V4L2)")
        return cls(os.open(path, os.O_RDWR | os.O_NONBLOCK))

    def close(self):
        if self.fd >= 0:
            os.close(self.fd); self.fd = -1

    def query(self, cid):
        """{name, min, max, step, default} or None if the camera lacks (or disabled) it."""
        buf = bytearray(struct.pack(_QUERY, cid, 0, b"", 0, 0, 0, 0, 0, 0, 0))
        try: self._ioctl(self.fd, VIDIOC_QUERYCTRL, buf)
        except OSError: return None
        _, _, name, lo, hi, step, default, flags, _, _ = struct.unpack(_QUERY, buf)
        if flags & FLAG_DISABLED: return None
        return {"name": name.split(b"\0")[0].decode(errors="replace"), "min": lo, "max": hi,
                "step": max(1, step), "default": default}

    def get(self, cid):
        buf = bytearray(struct.pack(_CTRL, cid, 0))
        self._ioctl(self.fd, VIDIOC_G_CTRL, buf)
        return struct.unpack(_CTRL, buf)[1]

    def set(self, cid, value):
        """Write value clamped into the range and snapped to the step. Returns what was written,
        None if the camera has no such control. OSError if the driver refuses it."""
        q = self.query(cid)
        if q is None: return None
        v = q["min"] + round((float(value) - q["min"]) / q["step"]) * q["step"]
        v = int(min(q["max"], max(q["min"], v)))
        self._ioctl(self.fd, VIDIOC_S_CTRL, bytearray(struct.pack(_CTRL, cid, v)))
        return v


# settings key -> (control, what to call it in a note)
_PLAIN = (("cam_gain", GAIN, "gain"), ("cam_backlight", BACKLIGHT, "backlight compensation"),
          ("cam_powerline", POWER_LINE, "power line frequency"))
_RANGED = (("cam_exposure", EXPOSURE_ABS),) + tuple((k, c) for k, c, _ in _PLAIN)


def apply(ctl, s):
    """Push the cam_* settings to the camera. Blank (None) = the camera's own default.
    Returns notes about settings this camera could not take."""
    notes = []

    def put(cid, value, what):
        try:
            if ctl.set(cid, value) is None and what: notes.append(f"This camera has no {what} control.")
        except OSError as e:
            notes.append(f"The camera refused {what or 'a control'} = {value}: {e.strerror or e}")

    def default(cid):
        q = ctl.query(cid)
        if q is not None: put(cid, q["default"], None)

    if s.get("cam_exposure") is not None:
        if ctl.query(EXPOSURE_ABS) is None:
            notes.append("This camera has no manual exposure control.")
        else:
            put(EXPOSURE_AUTO, MANUAL, None)     # before the time: UVC ignores it while auto is on
            put(EXPOSURE_ABS, s["cam_exposure"], "exposure")
    else:
        default(EXPOSURE_AUTO)
    if s.get("cam_keep_fps"): put(EXPOSURE_PRIORITY, 0, "keep-frame-rate (dynamic framerate)")
    else: default(EXPOSURE_PRIORITY)
    for key, cid, what in _PLAIN:
        if s.get(key) is None: default(cid)
        else: put(cid, s[key], what)
    return notes


def ranges(ctl):
    """settings key -> {min, max, default}, for the controls this camera has."""
    out = {}
    for key, cid in _RANGED:
        q = ctl.query(cid)
        if q is not None: out[key] = {"min": q["min"], "max": q["max"], "default": q["default"]}
    return out


# --------------------------------------------------------------------------- metering

def meter(gray, roi=None, stride=4):
    """{mean, sat, dark} of a grayscale frame, inside roi = (x0, y0, x1, y1) if given.
    mean leaves the blown-out pixels out; a frame that is nearly all blown out reads 255."""
    if roi is not None:
        h, w = gray.shape[:2]
        x0, y0, x1, y1 = (int(round(v)) for v in roi)
        x0, x1 = max(0, x0), min(w, x1); y0, y1 = max(0, y0), min(h, y1)
        if x1 > x0 and y1 > y0: gray = gray[y0:y1, x0:x1]
    g = gray[::stride, ::stride]
    n = g.size
    if n == 0: return {"mean": 0.0, "sat": 0.0, "dark": 0.0}
    hot = g >= SAT
    sat = float(hot.sum()) / n
    lit = g[~hot]
    mean = 255.0 if lit.size < 0.02 * n else float(lit.mean())
    return {"mean": mean, "sat": sat, "dark": float((g <= DARK).sum()) / n}


def sat_near(gray, pt, r):
    """Fraction of blown-out pixels in the square of half-size r around pt (0 if off frame)."""
    h, w = gray.shape[:2]
    x, y = int(round(pt[0])), int(round(pt[1]))
    win = gray[max(0, y - r):min(h, y + r), max(0, x - r):min(w, x + r)]
    return float((win >= SAT).mean()) if win.size else 0.0


def verdict(m):
    """("dark" | "glare", what to do about it) or None when the light is fine."""
    if m["mean"] < DARK_MEAN:
        return ("dark", f"The image is dark (brightness {m['mean']:.0f}/255): markers and hands are found less "
                        "often and less precisely. Press Auto-set exposure (Setup, Camera image) or add light.")
    if m["sat"] > GLARE_SAT:
        return ("glare", f"Glare: {100 * m['sat']:.1f}% of the table is blown out to white. Nothing can be "
                         "seen inside those spots. Move or diffuse the lamp, or tilt the reflecting object.")
    return None


# --------------------------------------------------------------------------- auto exposure

def ae_step(exp, gain, mean, exp_rng, gain_rng, cap, target=AE_TARGET, tol=AE_TOL):
    """One step toward the target brightness. Dark: exposure up to the cap, then gain.
    Bright: gain down first (it adds noise), then exposure. Returns (exp, gain, done);
    done when on target or when nothing is left to turn."""
    if abs(mean - target) <= tol * target: return exp, gain, True
    r = min(4.0, max(0.25, target / max(mean, 1.0)))
    hi = min(exp_rng[1], cap) if cap else exp_rng[1]
    span = (gain_rng[1] - gain_rng[0]) if gain_rng else 0
    e, g = exp, gain
    if r > 1:
        if exp < hi:
            e = min(hi, max(exp + 1, round(exp * r)))
        elif gain is not None and gain < gain_rng[1]:
            g = min(gain_rng[1], max(gain + 1, round(gain + (r - 1) * 0.25 * span)))
    else:
        if gain is not None and gain > gain_rng[0]:
            g = max(gain_rng[0], min(gain - 1, round(gain - (1 - r) * 0.5 * span)))
        elif exp > exp_rng[0]:
            e = max(exp_rng[0], min(exp - 1, round(exp * r)))
    return e, g, (e, g) == (exp, gain)


def auto_expose(ctl, measure, cap, settle=lambda: time.sleep(0.5), target=AE_TARGET, max_steps=16):
    """Switch the camera to manual and walk exposure/gain until measure()["mean"] is on target.
    measure must meter a frame taken AFTER the last write (settle waits for one).
    The mean leaves the blown-out pixels out, so on a washed-out table it is only the dark things on
    it, and those can sit right on target. With more than AE_WASHED blown out this dims whatever the
    mean says, then stops at the first setting that isn't washed out, also when that is under target.
    Returns {ok, exposure, gain, mean, steps, why}."""
    qe = ctl.query(EXPOSURE_ABS)
    if qe is None:
        return {"ok": False, "exposure": None, "gain": None, "mean": None, "steps": 0,
                "why": "this camera has no manual exposure control"}
    qg = ctl.query(GAIN)
    erng, grng = (qe["min"], qe["max"]), ((qg["min"], qg["max"]) if qg else None)
    ctl.set(EXPOSURE_AUTO, MANUAL)
    exp = min(min(qe["max"], cap), max(qe["min"], ctl.get(EXPOSURE_ABS)))
    gain = ctl.get(GAIN) if qg else None
    ctl.set(EXPOSURE_ABS, exp)
    if gain is not None: ctl.set(GAIN, gain)
    mean, steps = None, 0
    washed = backed_off = reflection = False
    for steps in range(1, max_steps + 1):
        settle()
        m = measure(); mean = m["mean"]
        washed = not reflection and m.get("sat", 0.0) > AE_WASHED
        if washed and mean < AE_REFLECTION: reflection, washed, backed_off = True, False, False
        if washed: backed_off = True
        elif backed_off and mean < target: break      # brighter would wash it out again
        e, g, done = ae_step(exp, gain, target / AE_BACKOFF if washed else mean, erng, grng, cap, target)
        if done: break
        if e != exp: exp = ctl.set(EXPOSURE_ABS, e)
        if g != gain: gain = ctl.set(GAIN, g)
    ok = mean is not None and not washed and (abs(mean - target) <= AE_TOL * target or (backed_off and mean < target))
    why = "" if ok else ("too dark even at the exposure cap and full gain: add light or raise cam_max_exposure"
                         if mean < target and not washed else "too bright even at the shortest exposure")
    return {"ok": ok, "exposure": exp, "gain": gain, "mean": mean, "steps": steps, "why": why}
