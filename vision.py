"""vision.py - camera, ArUco pose, table raycast, YOLO-World detection and an annotated MJPEG stream.
Runs in background threads inside server.py. Everything it knows is published through status().
Needs: pip install opencv-contrib-python numpy ultralytics   (ultralytics only if you use Detect)
"""
import itertools, json, math, os, threading, time
from collections import deque
from pathlib import Path
import cv2, numpy as np
import camctl

# Hand-measured layout from the OLD base position. Re-measure with the arm (Camera tab -> Marker calibration).
DEFAULT_MARKERS = {0: [36.1, 185.8, 7.4], 1: [52.1, -181.8, 7.2], 2: [206.2, 263.9, 10.4], 3: [244.7, -236.3, 7.5]}
DEFAULT_SETTINGS = {
    "x_trim": 0.0, "y_trim": 0.0,          # leave at 0 once markers are measured with the arm
    "object_z": 5.0,                       # height above the table plane that the raycast aims at
    "hover": 130.0,                        # hover height above the table plane
    "z_grasp_offset": -34.0,               # grasp z = table z + this (never below z_floor)
    "z_floor": 0.0,                        # the arm will not command a tip lower than this
    "pick_pitch": None,                    # None = keep current tool pitch (as before); -90 = straight down
    "grip_open": 130.0, "grip_close": 50.0,
    # the 360 gripper has no position, only a speed and a time: open drives grip_open_s (it should take the
    # jaws from shut to fully open), close squeezes grip_close_s before the lift, then the brake holds
    "grip_open_s": 1.5, "grip_close_s": 1.5,
    # seconds the pick waits at the bottom before closing: the servos lag the command, more so loaded
    "pick_settle": 0.5,
    # after the lift the camera looks for the object where it was: still there is a miss, and the pick
    # tries again from where it sees it now, this many times
    "pick_retries": 1,
    # the least confidence a detection needs to be picked; weaker ones are only used to check a pick
    "detect_conf": 0.25,
    # outline each detection with MobileSAM (weights/mobile_sam.pt, ~40 MB, downloaded on first use):
    # the grasp point and jaw angle then come from the object itself, not from its box
    "detect_segment": True,
    # the detector's weights: a file in the repo root, or in weights/ (where a missing one downloads to).
    # yoloe-* is YOLOE, anything else YOLO-World. On a bench frame with a 9 V battery on the mat, YOLOE-26m
    # gave "battery" 0.21 where the medium YOLO-World v2 (yolov8m-worldv2.pt) found nothing over 0.01;
    # ~30 ms a frame on the GPU. Its text encoder (~250 MB) also downloads to weights/ on first use.
    "detect_model": "yoloe-26m-seg.pt",
    # where "bring it to me" holds what was picked: toward the operator, up, a little to their right
    "handover_x": 310.0, "handover_y": 30.0, "handover_z": 240.0, "handover_pitch": -15.0,
    "show_grid": True, "show_tip": True, "show_markers": True,
    # finger follow (server.py): the arm hovers follow_hover above the table (never under 20 mm,
    # never lower because of the finger), over the spot follow_lead mm ahead of the fingertip.
    # follow_finger_z is the height the fingertip is assumed to be at for the raycast: one camera
    # has no depth, so a finger held higher than this aims further from the camera.
    "follow_hover": 110.0, "follow_finger_z": 15.0, "follow_lead": 30.0,
    "follow_pitch": None,                  # None = the tool pitch when follow is switched on
    "follow_deadband": 3.0,                # mm the aim must move before the arm is sent anywhere
    # the camera's own controls (camctl.py), pushed to it on open and on every change. Blank = the
    # camera's default: auto exposure, its own gain. Auto-set exposure (Setup -> Camera image) fills
    # cam_exposure and cam_gain in, never going past cam_max_exposure (driver units, UVC 100 us).
    "cam_exposure": None, "cam_gain": None, "cam_backlight": None, "cam_powerline": None,
    "cam_keep_fps": False, "cam_max_exposure": 200,
}
CAM_BLANK = ("cam_exposure", "cam_gain", "cam_backlight", "cam_powerline")
# MediaPipe's 21-landmark hand: thumb, index, middle, ring, pinky, and the palm across them
HAND_EDGES = ((0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11),
              (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18), (18, 19), (19, 20), (0, 17))
# Hand-measured distances between marker centres, "<lo>-<hi>" -> mm. This is the only
# ground truth in the system that does not come from the arm itself, so it is what catches
# a forward-kinematics error - everything else is FK-derived and therefore self-consistent
# even when wrong. Measure all six pairs for four markers.
DEFAULT_TAPE = {}
DEFAULT_ARUCO_MM = 0.0      # black-square edge length, for the future 16-corner pose
TAPE_WARN_MM = 10.0         # shape disagreement above this is reported loudly
# Words the tablet's in-app keyboard suggests for the detect prompt (vision.json "vocab" overrides).
DEFAULT_VOCAB = ["pen", "pencil", "pliers", "phone", "paper clip", "plate", "cup", "cube", "cutter", "coin", "cap", "cable",
                 "block", "bottle", "bolt", "battery", "ball", "box", "tape", "tape measure", "scissors", "screw", "sponge",
                 "spoon", "marker", "mug", "nut", "key", "knife", "eraser", "glue stick", "wrench", "remote", "lego brick",
                 "usb stick", "washer", "die", "dice", "fork", "hex key", "lid", "toy car", "screwdriver"]
DEFAULT_ROLL = {"zero": 90.0, "sign": 1}   # servo value where the jaws close along the arm; +1 = servo up turns jaws CCW from above
DISP_W = 960

MIN_CAM_HEIGHT_MM = 100.0    # a solve putting the camera lower than this above the table is
                             # the mirrored branch of the coplanar-PnP ambiguity - reject it
MAX_SOLVE_REPROJ_PX = 4.0    # per-frame solves worse than this never enter the average
MAX_POSE_REPROJ_PX = 3.0     # MEAN reprojection above this means the pose is not trustworthy
MAX_POSE_WORST_PX = 8.0      # one marker this far out is broken, however good the mean is
HEALTH_RECOVER = 0.8         # hysteresis: recover below this fraction of the limit


def shape_from_distances(tape, ids):
    """Reconstruct marker XY from pairwise distances alone, up to placement and reflection.

    Puts ids[0] at the origin and ids[1] on +x, then trilaterates the other two. Each has a
    two-fold choice of side, so all four combinations are tried and the one whose remaining
    pair distance best matches the tape is kept. Returns (points, closure_error_mm); the
    closure error is how self-consistent the six measurements are, which is a direct check
    on the measuring rather than on the arm.
    """
    a, b, c, d = ids

    def g(i, j):
        v = tape.get(f"{min(i, j)}-{max(i, j)}")
        if v is None:
            raise ValueError(f"no tape measurement for pair {min(i, j)}-{max(i, j)}")
        return float(v)

    if g(a, b) <= 0:
        raise ValueError("tape distances must be positive")
    best = None
    for signs in itertools.product((1.0, -1.0), repeat=2):
        P = {a: np.zeros(2), b: np.array([g(a, b), 0.0])}
        ok = True
        for k, sg in zip((c, d), signs):
            d0, d1 = g(a, k), g(b, k)
            x = (d0 * d0 - d1 * d1 + P[b][0] ** 2) / (2 * P[b][0])
            h2 = d0 * d0 - x * x
            if h2 < -1.0:                       # the triangle does not close at all
                ok = False
                break
            P[k] = np.array([x, sg * math.sqrt(max(0.0, h2))])
        if not ok:
            continue
        err = abs(float(np.linalg.norm(P[c] - P[d])) - g(c, d))
        if best is None or err < best[0]:
            best = (err, P)
    if best is None:
        raise ValueError("these tape distances do not describe a planar quadrilateral")
    return best[1], best[0]


def fit_rigid_2d(old, new):
    old, new = np.asarray(old, float), np.asarray(new, float)
    co, cn = old.mean(0), new.mean(0)
    U, _, Vt = np.linalg.svd((old - co).T @ (new - cn))
    R = Vt.T @ U.T
    if np.linalg.det(R) < 0:
        Vt[-1] *= -1
        R = Vt.T @ U.T
    return R, cn - R @ co


def avg_rotation(rvecs):
    """Mean of rotations supplied as Rodrigues vectors.

    Rodrigues vectors must NOT be averaged componentwise. R(a, t) == R(-a, 2pi - t), so
    every rotation has two vector forms, and near |rvec| = pi the axis sign flips between
    frames - which is exactly where a camera looking down at a +Z-up table frame sits.
    Averaging the vectors there collapses toward identity and the projected world comes
    out mirrored. Average the rotation matrices instead, then project back onto SO(3)
    using the same determinant guard as fit_rigid_2d.
    """
    M = np.mean([cv2.Rodrigues(np.asarray(r, float).reshape(3, 1))[0] for r in rvecs], axis=0)
    U, _, Vt = np.linalg.svd(M)
    if np.linalg.det(U @ Vt) < 0:
        U[:, -1] *= -1
    return cv2.Rodrigues(U @ Vt)[0]


def camera_centre(rvec, tvec):
    """Camera position expressed in the arm's base frame."""
    R, _ = cv2.Rodrigues(np.asarray(rvec, float).reshape(3, 1))
    return (-R.T @ np.asarray(tvec, float).reshape(3, 1)).ravel()


def merge_parts(boxes, inside=0.8, least=0.2):
    """One box per object. YOLO-World boxes parts of an object as well as the whole: on the bench, a
    pair of pliers came back as the whole, the jaws and the handles, three pickable targets with
    different centres. NMS doesn't merge them, because a part overlaps the whole by less than its
    IoU limit. A box that lies at least `inside` within a bigger one, and is at least `least` of its
    area (smaller is more likely a separate object lying inside a loose box), is folded into it: the
    bigger box stays, with the best confidence and name of the two. boxes: dicts with "box" (x1, y1,
    x2, y2), "conf" and "name". Returns them most confident first."""
    def area(b): return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    kept = []
    for d in sorted(boxes, key=lambda d: -area(d["box"])):
        a = area(d["box"])
        for k in kept:
            K = k["box"]; b = d["box"]
            ix = max(0.0, min(K[2], b[2]) - max(K[0], b[0])) * max(0.0, min(K[3], b[3]) - max(K[1], b[1]))
            if a > 0 and ix / a >= inside and a >= least * area(K):
                if d["conf"] > k["conf"]: k["conf"], k["name"] = d["conf"], d["name"]
                break
        else:
            kept.append(dict(d))
    return sorted(kept, key=lambda d: -d["conf"])


def arm_in_box(box, chain_px, keep=0.5):
    """Whether the arm's projected link chain (pixel points, shoulder first) passes through the middle
    `keep` of a box: then the box is most likely the arm itself (the default prompts include "metal
    tool" and "tool handle"), or an object under it that the arm hides part of."""
    if not chain_px or len(chain_px) < 2: return False
    x1, y1, x2, y2 = box; mx, my = (x2 - x1) * (1 - keep) / 2, (y2 - y1) * (1 - keep) / 2
    r = (int(x1 + mx), int(y1 + my), max(1, int(x2 - x1 - 2 * mx)), max(1, int(y2 - y1 - 2 * my)))
    for a, b in zip(chain_px, chain_px[1:]):
        ok, _, _ = cv2.clipLine(r, (int(a[0]), int(a[1])), (int(b[0]), int(b[1])))
        if ok: return True
    return False


def mean_axis(angles):
    """Mean of axis directions in degrees, where a and a + 180 are the same line (a jaw-closing
    direction): averaged as unit vectors at double the angle, so 179 and 1 average to 0, not 90."""
    if not angles: return None
    s = sum(math.sin(math.radians(2 * a)) for a in angles); c = sum(math.cos(math.radians(2 * a)) for a in angles)
    if math.hypot(s, c) < 1e-9: return None
    return (math.degrees(math.atan2(s, c)) / 2.0) % 180.0


class Tracks:
    """Objects followed from one detection round to the next, so the target is one object rather than
    whichever box scored highest this round. Before, only the top box was followed: two objects trading
    the top place reset it every round, and a spoken pick waiting for three steady frames timed out.

    A detection joins the nearest track within `gate` mm (each track takes one detection a round, the
    most confident first), or starts a new one; a track not seen for `keep` rounds is dropped. A track
    reports the median of its last `window` positions, the axis mean of its jaw angles, and the name it
    was given most often (one object can come back as "pen" one round and "pencil" the next).

    The target is locked: once a track has been seen `steady` rounds running and is pickable, it stays
    the target as long as it lives and stays pickable, however the confidences move."""

    def __init__(self, gate=30.0, keep=5, window=7, steady=3):
        self.gate, self.keep, self.window, self.steady = gate, keep, window, steady
        self.tracks = []; self.lock = None; self._next = 1; self._target = None

    def clear(self):
        self.tracks = []; self.lock = None; self._target = None

    def update(self, dets):
        """Fold one round of detections (dicts with x, y, conf, name, closing, why) in. Each det gets the
        id of its track as det["track"]."""
        free = list(self.tracks); seen = set()
        for d in sorted(dets, key=lambda d: -d["conf"]):
            if d.get("why") == "weak": d["track"] = None; continue
            t = min(free, key=lambda t: math.hypot(t["x"] - d["x"], t["y"] - d["y"]), default=None)
            if t is None or math.hypot(t["x"] - d["x"], t["y"] - d["y"]) > self.gate:
                t = {"id": self._next, "pos": deque(maxlen=self.window), "cl": deque(maxlen=self.window),
                     "names": {}, "run": 0, "miss": 0}
                self._next += 1; self.tracks.append(t)
            else:
                free.remove(t)
            # a round it can't be picked in (the arm over it, say) doesn't count toward steady, and what
            # was seen then - the arm inside its box and outline - is no part of its position or jaw angle
            why = d.get("why")
            if why is not None or t.get("dirty"): t["pos"].clear(); t["cl"].clear()
            t["dirty"] = why is not None
            t["pos"].append((d["x"], d["y"])); t["cl"].append(d.get("closing"))
            t["names"][d["name"]] = t["names"].get(d["name"], 0) + 1
            t["x"] = float(np.median([p[0] for p in t["pos"]])); t["y"] = float(np.median([p[1] for p in t["pos"]]))
            t["conf"], t["why"], t["run"], t["miss"] = d["conf"], why, 0 if why is not None else t["run"] + 1, 0
            d["track"] = t["id"]; seen.add(t["id"])
        for t in self.tracks:
            if t["id"] not in seen: t["miss"] += 1; t["run"] = 0
        self.tracks = [t for t in self.tracks if t["miss"] <= self.keep]
        self._relock()
        self._target = self._make_target()       # published whole: read from other threads, never built there

    def _relock(self):
        live = {t["id"]: t for t in self.tracks}
        t = live.get(self.lock)
        if t is not None and t["why"] is None and t["miss"] == 0: return
        if t is not None and t["miss"] == 0: self.lock = None                # seen, but no longer pickable
        if t is not None and t["miss"]: return                              # a missed round or two: keep it
        ok = [t for t in self.tracks if t["why"] is None and t["miss"] == 0 and t["run"] >= self.steady]
        self.lock = max(ok, key=lambda t: t["conf"])["id"] if ok else None

    def target(self):
        """The locked track as a pick target, or None: x, y, closing, name, conf, id, run. Safe from any
        thread: the server's control loop reads it (status) while the detection thread updates the tracks,
        and building it there iterated deques the other thread was appending to."""
        t = self._target
        return None if t is None else dict(t)

    def _make_target(self):
        t = next((t for t in self.tracks if t["id"] == self.lock), None)
        if t is None or t["why"] is not None or t["miss"] > 1: return None   # one missed round is a flicker
        return {"x": t["x"], "y": t["y"], "closing": mean_axis([c for c in t["cl"] if c is not None]),
                "name": max(t["names"], key=t["names"].get), "conf": t["conf"], "id": t["id"], "run": t["run"]}


def find_camera(sysfs="/sys/class/video4linux"):
    """Pick the arm's camera on Linux: the first one plugged into a removable USB port.

    A laptop's built-in webcam is also a USB device, so "USB" alone doesn't tell them apart;
    what does is that it sits on a port the firmware marks "fixed". Each camera also exposes
    a second, metadata-only node, so only nodes with index 0 are real capture devices.
    Falls back to a name without "integrated". Never the laptop's own webcam: it can't see the
    table, and Appy needs it for the desk (2026-12-20: with the arm's camera unplugged, DUMMY
    served the laptop's picture and Appy took it for the workbench). Nothing else plugged in:
    index None, and DUMMY runs without vision.
    Returns (index, name, reason).
    """
    def read(p):
        try: return Path(p).read_text().strip()
        except OSError: return ""
    found = []
    for dev in Path(sysfs).glob("video*"):
        num = dev.name[len("video"):]
        if not num.isdigit() or read(dev / "index") not in ("", "0"): continue
        usb = (dev / "device").resolve().parent      # interface -> the USB device it belongs to
        found.append((int(num), read(dev / "name"), read(usb / "removable")))
    found.sort()
    for idx, name, rem in found:
        if rem == "removable": return idx, name, "on a removable USB port"
    for idx, name, rem in found:
        if rem != "fixed" and "integrated" not in name.lower(): return idx, name, "not the built-in webcam"
    return None, "", "no camera but the laptop's own webcam, which DUMMY never uses"


class Vision:
    def __init__(self, here, cam_index, log):
        self.here, self.cam_index, self.log = Path(here), cam_index, log
        self.file = self.here / "vision.json"
        self.markers = {k: list(v) for k, v in DEFAULT_MARKERS.items()}
        self.measured = False
        self.touched = {}
        self.s = dict(DEFAULT_SETTINGS)
        self.roll = dict(DEFAULT_ROLL)
        self.tape = dict(DEFAULT_TAPE)
        self.vocab = list(DEFAULT_VOCAB)
        self.aruco_mm = DEFAULT_ARUCO_MM
        self.fit_info = ""
        self._load()
        self._fit_plane()
        self.K = self.D = None
        self.Z = np.zeros((4, 1))
        self.problem = ""
        self.warn = []
        self.calib_res = None; self.calib_rms = None
        for d in (self.here, Path.cwd()):
            try:
                self.K = np.load(d / "camera_matrix.npy"); self.D = np.load(d / "dist_coeffs.npy")
                try:                      # written by calibrate_camera.py; older runs lack it
                    c = json.loads((d / "camera_calib.json").read_text())
                    self.calib_res = tuple(c["resolution"]); self.calib_rms = c.get("rms")
                except Exception:
                    pass
                break
            except Exception:
                pass
        if self.K is None:
            self.problem = "camera_matrix.npy / dist_coeffs.npy not found - run camera calibration first"
        import cv2.aruco as aruco
        self.aruco = aruco
        p = aruco.DetectorParameters(); p.cornerRefinementMethod = aruco.CORNER_REFINE_SUBPIX
        self.detector = aruco.ArucoDetector(aruco.getPredefinedDictionary(aruco.DICT_4X4_50), p)
        # pose
        self.hist = deque(maxlen=15); self.rvec = self.tvec = None
        self.H = None              # pixel -> table homography, independent of K and the pose
        self.pose_locked = False
        self.err, self.proj, self.seen, self.centers = {}, {}, [], {}
        # pose diagnostics: raw_err is the per-frame solve, avg_err the pose actually in use
        self.raw_err = self.avg_err = None
        self.rejects = 0; self.diag = ""; self._healthy = None
        # live data
        self.running = False
        self.frame = None; self.res = (0, 0); self.fps = 0.0
        self.jpg = None; self.seq = 0
        self.annot = None; self.small = None; self.small_key = None   # overlaid frame + its downscaled JPEG
        self.raw = None; self.raw_key = None                          # the plain frame as a small JPEG (Appy)
        self.full = None; self.full_key = None                        # ...and at full size (Appy's whiteboard)
        self.tip_cur = self.tip_tgt = None; self.jaw_deg = None
        self.follow_overlay = None   # set by server.py while following: {lm, tip, pointing, target, state}
        self.click = None          # (x, y, u, v) in full-res pixels
        self.detect_on = False; self.prompts = ["screwdriver", "tool handle", "metal tool", "pen", "pencil"]
        self.dets = []; self.tracks = Tracks()
        self.frame_t = 0.0; self.dets_t = 0.0   # when the frame was taken, and the frame self.dets came from
        # set by server.py: can_pick(x, y) says whether a pick could go straight down there, and arm_pts is
        # the arm's link chain (3D, arm frame) as the control loop last commanded it
        self.can_pick = None; self.arm_pts = None
        # camera controls and light (camctl.py)
        self.ctl = None; self.cam_ranges = {}; self.cam_notes = []
        self.light = None; self.light_n = 0; self.glare_markers = []
        self.ae = {"running": False, "last": None}

    # ---------- persistence ----------
    # the top-level sections this class reads and writes; anything else in vision.json (hand
    # measurements, a newer branch's data) is kept as it is and written back by save()
    KNOWN = ("markers", "touched", "measured", "settings", "roll", "tape", "aruco_mm", "vocab")

    def _load(self):
        self.extra, self.extra_settings = {}, {}
        try:
            d = json.loads(self.file.read_text())
            self.extra = {k: v for k, v in d.items() if k not in self.KNOWN}
            self.extra_settings = {k: v for k, v in d.get("settings", {}).items() if k not in DEFAULT_SETTINGS}
            self.markers = {int(k): v for k, v in d.get("markers", self.markers).items()}
            self.touched = {int(k): v for k, v in d.get("touched", {}).items()}
            self.measured = bool(d.get("measured", False))
            self.s.update({k: v for k, v in d.get("settings", {}).items() if k in DEFAULT_SETTINGS})
            self.roll.update(d.get("roll", {}))
            self.tape = {str(k): float(v) for k, v in (d.get("tape") or {}).items()}
            self.aruco_mm = float(d.get("aruco_mm", DEFAULT_ARUCO_MM))
            self.vocab = [str(w) for w in d.get("vocab", self.vocab)]
        except FileNotFoundError:
            pass
        except Exception as e:
            print("vision.json unreadable, using defaults:", e)

    def save(self):
        """Write vision.json. Sections and settings this class doesn't know are written back as they
        were read: save() used to drop them, and the first setting changed in the UI silently deleted
        the hand-measured "cartesian" block. Written to a temporary file and renamed into place, so a
        crash mid-write can't leave half a calibration behind. The temporary file is this thread's own:
        the camera thread (auto exposure) and the server can save at the same moment, and with one
        shared name the second rename finds the file already gone."""
        d = {"markers": self.markers, "touched": self.touched, "measured": self.measured,
             "settings": {**self.extra_settings, **self.s}, "roll": self.roll, "tape": self.tape,
             "aruco_mm": self.aruco_mm, "vocab": self.vocab, **self.extra}
        tmp = self.file.with_name(f"{self.file.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(d, indent=2)); os.replace(tmp, self.file)
        except BaseException:
            try: tmp.unlink()
            except OSError: pass
            raise

    def set_setting(self, key, val):
        if key not in DEFAULT_SETTINGS: return
        d = DEFAULT_SETTINGS[key]
        if isinstance(d, bool): val = bool(val)
        elif key in ("pick_pitch", "follow_pitch"): val = None if val in (None, "") else float(val)
        elif key == "pick_retries": val = max(0, int(round(float(val))))
        elif key == "detect_model": val = str(val).strip() or DEFAULT_SETTINGS["detect_model"]
        elif key.startswith("cam_"): val = None if val in (None, "") and key in CAM_BLANK else int(round(float(val)))
        else: val = float(val)
        self.s[key] = val; self.save()
        if key.startswith("cam_"): self.apply_camera()

    # ---------- camera controls + light ----------
    def apply_camera(self):
        """Push the cam_* settings to the camera (Linux; elsewhere the camera keeps its own)."""
        if self.ctl is None: return
        notes = camctl.apply(self.ctl, self.s)
        for n in notes:
            if n not in self.cam_notes: self.log(n, "warn")
        self.cam_notes = notes
        self.cam_ranges = camctl.ranges(self.ctl)

    def _meter_light(self, gray, centers):
        """Meter the table (the box around the markers) rather than the whole frame, and name
        any marker that should be in view but sits in a blown-out patch."""
        proj = {}
        if self.rvec is not None:
            ids = sorted(self.markers)
            proj = {i: p for i, p in zip(ids, self.project([self.markers[i] for i in ids]))}
        pts = list(proj.values()) or list(centers.values())
        roi = None
        if len(pts) >= 3:
            a = np.asarray(pts, float); lo, hi = a.min(axis=0), a.max(axis=0); pad = 0.1 * (hi - lo)
            roi = (*(lo - pad), *(hi + pad))
        self.light = camctl.meter(gray, roi)
        r = max(8, int(0.015 * gray.shape[1]))
        self.glare_markers = [i for i in sorted(proj) if i not in centers and camctl.sat_near(gray, proj[i], r) > 0.15]
        self.light_n += 1

    def start_auto_expose(self):
        """Software auto-exposure, once, in a thread; the result is saved as cam_exposure / cam_gain."""
        if self.ctl is None:
            self.log("Auto-set exposure needs the camera's controls (Linux, camera running).", "err"); return
        if self.ae["running"]: return
        self.ae["running"] = True
        threading.Thread(target=self._auto_expose, daemon=True).start()

    def _auto_expose(self):
        def measure():
            n = self.light_n
            t = time.time() + 2.0
            while self.light_n < n + 2 and time.time() < t: time.sleep(0.02)   # two fresh frames
            return self.light or {"mean": 0.0}
        try:
            self.log("Auto-setting exposure...", "info")
            r = camctl.auto_expose(self.ctl, measure, cap=int(self.s["cam_max_exposure"]))
            if r["exposure"] is not None:
                self.s["cam_exposure"] = r["exposure"]
                if r["gain"] is not None: self.s["cam_gain"] = r["gain"]
                self.save()
            gain = "" if r["gain"] is None else f", gain {r['gain']}"
            if r["ok"]: self.log(f"Exposure set: {r['exposure']}{gain}, brightness {r['mean']:.0f}/255.", "ok")
            else: self.log(f"Auto-set exposure: {r['why']} (exposure {r['exposure']}{gain}).", "warn")
            self.ae["last"] = {k: r[k] for k in ("ok", "exposure", "gain", "why")}
        except OSError as e:
            self.log(f"Auto-set exposure failed: {e}", "err")
        finally:
            self.ae["running"] = False

    # ---------- table plane + marker calibration ----------
    def _fit_plane(self):
        pts = list(self.markers.values())
        A = np.array([[p[0], p[1], 1.0] for p in pts]); z = np.array([p[2] for p in pts])
        self.plane = tuple(float(c) for c in np.linalg.lstsq(A, z, rcond=None)[0])

    def table_z(self, x, y):
        a, b, c = self.plane
        return a * x + b * y + c

    def record_marker(self, mid, xyz, pitch=None, roll=None):
        """Store an arm-measured marker centre as [x, y, z, tool_pitch, roll_servo].

        The tool pose is kept because the recorded point is only as good as the tool
        model at that pose: touch four markers at four different wrist pitches and the
        four Z values carry four different errors. Older 3-element entries still load.
        """
        rec = [round(float(v), 1) for v in xyz]
        rec += [None if pitch is None else round(float(pitch), 1),
                None if roll is None else round(float(roll), 1)]
        self.touched[int(mid)] = rec
        self.save()

    def apply_touched(self):
        t = self.touched
        if len(t) < 2: return False, "Touch at least 2 markers first (4 is best)."
        new = {k: list(v) for k, v in t.items()}
        info = []
        ids = sorted(t)
        for a in range(len(ids)):
            for b in range(a + 1, len(ids)):
                o = np.linalg.norm(np.subtract(DEFAULT_MARKERS[ids[a]][:2], DEFAULT_MARKERS[ids[b]][:2]))
                n = np.linalg.norm(np.subtract(t[ids[a]][:2], t[ids[b]][:2]))
                info.append(f"{ids[a]}<->{ids[b]}: old {o:.1f} mm, measured {n:.1f} mm (diff {n - o:+.1f})")
        poses = [(v[3], v[4]) for v in t.values() if len(v) > 4 and v[3] is not None]
        if len(poses) > 1:
            ps = [q[0] for q in poses]
            spread = max(ps) - min(ps)
            if spread > 5.0:
                info.append(f"WARNING: these markers were touched at tool pitches spanning "
                            f"{spread:.0f} deg ({min(ps):.0f}..{max(ps):.0f}). Unless the tool offset "
                            f"in config.json is correct, each Z carries a different error and the "
                            f"fitted table plane will be wrong. Re-touch them all at one pitch.")
            rs = [q[1] for q in poses if q[1] is not None]
            if rs and max(rs) - min(rs) > 5.0:
                info.append(f"WARNING: wrist roll varied by {max(rs) - min(rs):.0f} deg across these "
                            f"recordings. A grasp point off the roll axis moves with roll, so the "
                            f"measurements are not comparable.")
        if len(t) < len(DEFAULT_MARKERS):
            R, tr = fit_rigid_2d([DEFAULT_MARKERS[i][:2] for i in ids], [t[i][:2] for i in ids])
            dz = float(np.mean([t[i][2] - DEFAULT_MARKERS[i][2] for i in ids]))
            for k, p in DEFAULT_MARKERS.items():
                if k not in t:
                    xy = R @ np.array(p[:2]) + tr
                    new[k] = [round(float(xy[0]), 1), round(float(xy[1]), 1), round(p[2] + dz, 1)]
            info.append("unmeasured markers were deduced from the old layout (rigid fit)")
        self.markers = {int(k): v for k, v in new.items()}
        self.measured = True
        self._fit_plane(); self.hist.clear(); self.rvec = self.tvec = None
        self.fit_info = " | ".join(info); self.save()
        return True, self.fit_info

    # ---------- tape measurements: the only non-FK ground truth ----------
    def tape_check(self):
        """Compare the stored marker model's SHAPE against the hand-measured distances.

        Distances are invariant under rotation and translation, so this isolates shape error
        from placement error. A shape disagreement cannot be fixed by trims or by moving the
        model - it means the measurement that produced the model is distorted.
        """
        if not self.tape:
            return None
        rows, worst = [], 0.0
        for key in sorted(self.tape):
            try:
                i, j = (int(v) for v in key.split("-"))
            except ValueError:
                continue
            if i not in self.markers or j not in self.markers:
                continue
            t = float(self.tape[key])
            m = float(np.linalg.norm(np.subtract(self.markers[i][:2], self.markers[j][:2])))
            rows.append({"pair": key, "tape": round(t, 1), "model": round(m, 1), "diff": round(m - t, 1)})
            worst = max(worst, abs(m - t))
        if not rows:
            return None
        return {"rows": rows, "worst": round(worst, 1), "ok": worst <= TAPE_WARN_MM}

    def markers_from_tape(self, apply=False):
        """Build a shape-correct marker model from the tape, placed onto the touched points.

        The tape fixes the shape exactly; only where that shape sits in the arm's frame comes
        from the arm. So a distorted forward kinematics can still shift and rotate the result
        but can no longer deform it - which matters because solvePnP is far more sensitive to
        a wrong shape than to a wrong placement. A wrong shape gets partly absorbed as camera
        tilt and then throws off every raycast.

        Both reflections of the reconstructed shape are fitted and the better one kept, since
        a rigid fit cannot undo a mirror.
        """
        ids = sorted(self.markers)
        if len(ids) != 4:
            return None, "need exactly 4 markers"
        anchor = {i: self.touched.get(i) or self.markers.get(i) for i in ids}
        if any(anchor[i] is None for i in ids):
            return None, "no arm-measured positions to place the tape shape onto"
        try:
            shape, closure = shape_from_distances(self.tape, ids)
        except ValueError as e:
            return None, str(e)

        B = np.array([anchor[i][:2] for i in ids], float)
        best = None
        for mirror in (1.0, -1.0):
            A = np.array([[shape[i][0], mirror * shape[i][1]] for i in ids], float)
            R, t = fit_rigid_2d(A, B)
            fit = (R @ A.T).T + t
            res = np.linalg.norm(fit - B, axis=1)
            rms = float(np.sqrt((res ** 2).mean()))
            if best is None or rms < best[0]:
                best = (rms, fit, res)
        rms, fit, res = best

        out = {}
        for k, i in enumerate(ids):
            z = anchor[i][2] if len(anchor[i]) > 2 else self.table_z(fit[k][0], fit[k][1])
            out[i] = [round(float(fit[k][0]), 1), round(float(fit[k][1]), 1), round(float(z), 1)]
        info = (f"tape shape closes to {closure:.1f} mm | placed onto the arm-measured points with "
                f"{rms:.1f} mm RMS residual (per marker: "
                + ", ".join(f"{i}:{res[k]:.0f}" for k, i in enumerate(ids)) + " mm)")
        if rms > TAPE_WARN_MM:
            info += (f" | the arm-measured shape disagrees with the tape by {rms:.0f} mm RMS, so "
                     "forward kinematics is distorted - re-measure link lengths and joint zeros")
        if apply:
            self.markers = out
            self.measured = True
            self._fit_plane(); self.hist.clear(); self.rvec = self.tvec = None
            self.fit_info = info
            self.save()
        return out, info

    def reset_markers(self):
        self.markers = {k: list(v) for k, v in DEFAULT_MARKERS.items()}
        self.touched = {}; self.measured = False; self.fit_info = ""
        self._fit_plane(); self.hist.clear(); self.rvec = self.tvec = None; self.save()

    # ---------- camera pose ----------
    def pose_is_sane(self, rvec, tvec):
        """Reject the mirrored solution: the camera must be above the table, not under it.

        Four near-coplanar points admit two poses that both reproject almost perfectly,
        one of them reflected through the marker plane. The reflected one puts the camera
        below the table, which is physically impossible here, so this check removes it
        deterministically instead of hoping the solver picks the right branch.
        """
        cam = camera_centre(rvec, tvec)
        return bool(cam[2] > self.table_z(cam[0], cam[1]) + MIN_CAM_HEIGHT_MM)

    def solve_pose(self, obj, px):
        """Camera pose from marker object points and their pixel centres.

        Returns (rvec, tvec, mean_reproj_px), or None when the solve is unusable.
        Uses SQPNP, which is globally optimal, rather than ITERATIVE, which descends into
        a local minimum on near-coplanar point sets. (IPPE returns both planar branches
        explicitly but demands exact coplanarity; these markers have a ~0.4 mm Z spread.)
        """
        obj = np.asarray(obj, np.float32).reshape(-1, 3)
        px = np.asarray(px, np.float32).reshape(-1, 2)
        ok, rv, tv = cv2.solvePnP(obj, px, self.K, self.Z, flags=cv2.SOLVEPNP_SQPNP)
        if not ok:
            return None
        rv, tv = cv2.solvePnPRefineLM(obj, px, self.K, self.Z, rv, tv)
        if not self.pose_is_sane(rv, tv):
            return None
        pr = cv2.projectPoints(obj.reshape(-1, 1, 3), rv, tv, self.K, self.Z)[0].reshape(-1, 2)
        return rv, tv, float(np.mean(np.linalg.norm(pr - px, axis=1)))

    def pose_health(self):
        """(ok, message) - drives the UI badge and gates picking.

        Judged on the MEAN reprojection, not the worst marker. With only four markers, one
        sitting 2-3 mm off - which is inside hand-measurement precision, and worse for the
        markers furthest from the camera because a fixed error on the table subtends more
        pixels there - would otherwise condemn a pose that is demonstrably stable, and the
        verdict would flap sample to sample while picks were randomly refused.

        A separate and much looser worst-marker limit still catches one genuinely broken
        marker, and hysteresis stops the verdict oscillating at the boundary.
        """
        if self.K is None:
            return False, self.problem or "no camera calibration"
        if self.rvec is None:
            return False, "no camera pose yet (all 4 markers must be visible at once)"
        if not self.err:
            return False, "no markers visible - pose is stale"
        errs = list(self.err.values())
        mean, worst = float(np.mean(errs)), float(max(errs))
        # The outlier test comes first deliberately: a single wildly wrong marker also drags
        # the mean over its limit, and "marker 3 is wrong" is far more actionable than
        # "the mean is high".
        if worst > MAX_POSE_WORST_PX:
            bad = max(self.err, key=lambda k: self.err[k])
            return False, (f"marker {bad} reprojects {worst:.1f}px, far outside the rest - its "
                           f"stored position is probably wrong or it is mis-detected")
        # once unhealthy, require a clearly better reading before going healthy again
        lim = MAX_POSE_REPROJ_PX if self._healthy else MAX_POSE_REPROJ_PX * HEALTH_RECOVER
        if mean > lim:
            return False, (f"camera pose unreliable: mean reprojection {mean:.1f}px "
                           f"(limit {lim:.1f}px)")
        return True, f"pose ok (mean {mean:.1f}px, worst {worst:.1f}px)"

    def marker_offsets(self):
        """Each marker's residual as an offset on the table, in mm.

        Reprojection error is in pixels, which tangles how wrong a marker's recorded position
        is with how far it sits from the camera - the same millimetre of error subtends far
        more pixels up close. Raycasting each detected centre back onto the table and
        comparing against the stored coordinates gives the discrepancy in the units the
        markers were actually measured in, which is the form you can act on.
        """
        if self.rvec is None or not self.centers:
            return {}
        out = {}
        for i, uv in self.centers.items():
            if i not in self.markers:
                continue
            p = self.markers[i]
            hit = self.pixel_to_table(uv[0], uv[1], raw=True,
                                      z_off=p[2] - self.table_z(p[0], p[1]))
            if not hit:
                continue
            dx, dy = hit[0] - p[0], hit[1] - p[1]
            out[i] = {"dx": round(dx, 2), "dy": round(dy, 2),
                      "dist": round(math.hypot(dx, dy), 2)}
        return out

    # ---------- a second, independent pixel -> table mapping ----------
    def _update_homography(self, centers):
        """Fit pixels -> table plane straight from the four marker correspondences.

        This uses neither the camera matrix nor the solved pose - only where the markers are
        on the table and where they appear in the (already undistorted) frame. For points on
        the table plane it is exact.

        It is NOT a replacement for the PnP pose. Four points give 8 equations for a
        homography's 8 unknowns, so it fits them perfectly no matter how wrong the marker
        model is and carries no residual to warn you with. PnP has 6 unknowns for the same 8
        equations, and those 2 spare degrees of freedom are the only reason a bad marker
        model shows up as reprojection error at all. The homography also cannot handle a
        point above the table, having no camera position to cast a ray from.

        Its value is as a cross-check on the intrinsics, which it does not share.
        """
        need = sorted(self.markers)
        if not all(i in centers for i in need) or len(need) != 4:
            self.H = None
            return
        src = np.array([centers[i] for i in need], np.float32)
        dst = np.array([self.markers[i][:2] for i in need], np.float32)
        try:
            self.H = cv2.getPerspectiveTransform(src, dst)
        except cv2.error:
            self.H = None

    def pixel_to_table_h(self, u, v):
        """Table XY for a pixel, via the homography. No intrinsics, no pose, plane only."""
        if self.H is None:
            return None
        q = cv2.perspectiveTransform(np.array([[[float(u), float(v)]]], np.float64), self.H)[0, 0]
        return (float(q[0]), float(q[1]))

    def intrinsics_check(self, n=5):
        """Compare the two independent pixel -> table mappings across the marker area.

        The raycast goes through the camera matrix and the solved 3D pose; the homography uses
        neither. Both share the same marker model, so that error cancels and what is left
        implicates the INTRINSICS. Small disagreement means the camera matrix is good enough
        for this workspace, whatever its calibration RMS was.
        """
        if self.H is None or self.rvec is None or not self.proj:
            return None
        px = np.array(list(self.proj.values()), float)
        lo, hi = px.min(axis=0), px.max(axis=0)
        ds = []
        for i in range(n):
            for j in range(n):
                u = lo[0] + (hi[0] - lo[0]) * (i / (n - 1) if n > 1 else 0.5)
                v = lo[1] + (hi[1] - lo[1]) * (j / (n - 1) if n > 1 else 0.5)
                a = self.pixel_to_table(u, v, raw=True, z_off=0.0)
                b = self.pixel_to_table_h(u, v)
                if a and b:
                    ds.append(math.hypot(a[0] - b[0], a[1] - b[1]))
        if not ds:
            return None
        return {"mean": round(float(np.mean(ds)), 2), "worst": round(float(np.max(ds)), 2),
                "n": len(ds)}

    # ---------- geometry ----------
    def pixel_to_table(self, u, v, raw=False, z_off=None):
        if self.rvec is None or self.K is None: return None
        n = cv2.undistortPoints(np.array([[[float(u), float(v)]]], np.float32), self.K, self.Z)[0, 0]
        R, _ = cv2.Rodrigues(self.rvec)
        cam = (-R.T @ self.tvec).ravel(); ray = R.T @ np.array([n[0], n[1], 1.0])
        a, b, c = self.plane
        c += self.s["object_z"] if z_off is None else z_off
        den = ray[2] - a * ray[0] - b * ray[1]
        if abs(den) < 1e-9: return None
        t = (a * cam[0] + b * cam[1] + c - cam[2]) / den
        if t <= 0: return None
        x, y = cam[0] + t * ray[0], cam[1] + t * ray[1]
        return (float(x), float(y)) if raw else (float(x + self.s["x_trim"]), float(y + self.s["y_trim"]))

    def project(self, pts):
        pr, _ = cv2.projectPoints(np.array(pts, np.float32).reshape(-1, 1, 3), self.rvec, self.tvec, self.K, self.Z)
        return pr.reshape(-1, 2)

    # ---------- lifecycle ----------
    def start(self):
        chk = self.tape_check()
        if chk and not chk["ok"]:
            self.log(f"MARKER MODEL FAILS THE TAPE CHECK: worst pair is off by {chk['worst']:.0f} mm. "
                     "Pairwise distances do not depend on where the model sits, so this is a SHAPE "
                     "error - no trim or offset can fix it, and solvePnP will absorb part of it as "
                     "camera tilt and throw off every table coordinate. Rebuild the model from the "
                     "tape (Camera tab -> Marker calibration -> From tape).", "err")
            for r in chk["rows"]:
                self.log(f"  {r['pair']}: tape {r['tape']:.0f} mm, model {r['model']:.1f} mm "
                         f"({r['diff']:+.1f})", "warn")
        elif chk:
            self.log(f"marker model agrees with the tape (worst pair {chk['worst']:.1f} mm)", "ok")
        if self.K is None:
            self.log(f"Vision disabled: {self.problem}", "err"); return
        self.running = True
        threading.Thread(target=self._capture_loop, daemon=True).start()
        threading.Thread(target=self._detect_loop, daemon=True).start()

    def _open(self):
        cap = cv2.VideoCapture(self.cam_index, cv2.CAP_DSHOW) if os.name == "nt" else cv2.VideoCapture(self.cam_index)
        # Lock MJPG first: without it the camera may negotiate a different (often cropped)
        # mode than the one the intrinsics were calibrated at, which silently invalidates K.
        cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter.fourcc(*"MJPG"))
        w, h = self.calib_res or (1920, 1080)
        cap.set(cv2.CAP_PROP_FRAME_WIDTH, w); cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
        if self.ctl is not None: self.ctl.close(); self.ctl = None
        if os.name != "nt":
            try: self.ctl = camctl.Controls.open(f"/dev/video{self.cam_index}")
            except OSError as e: self.log(f"Camera controls unavailable ({e}): exposure stays on the camera's auto.", "warn")
        return cap

    def _capture_loop(self):
        cap = self._open(); size = None; fails = 0; t_fps = time.time(); n = 0
        while self.running:
            ok, raw = cap.read()
            if not ok:
                fails += 1; self.problem = "camera read failed"
                if fails > 30:
                    cap.release(); time.sleep(1); cap = self._open(); fails = 0
                time.sleep(0.05); continue
            self.problem = ""; fails = 0
            h, w = raw.shape[:2]
            if size != (w, h):
                size = (w, h); self.res = size
                self.m1, self.m2 = cv2.initUndistortRectifyMap(self.K, self.D, None, self.K, size, cv2.CV_16SC2)
                self.warn = []
                if self.calib_res and tuple(self.calib_res) != (w, h):
                    self.warn.append(f"Camera is streaming {w}x{h} but the intrinsics were calibrated at "
                                     f"{self.calib_res[0]}x{self.calib_res[1]}. camera_matrix.npy does not "
                                     "apply to this frame size, so every table coordinate will be wrong. "
                                     "Re-run calibrate_camera.py at this resolution.")
                elif not self.calib_res:
                    self.warn.append("camera_calib.json is missing, so the stream resolution cannot be checked "
                                     "against the calibration. Re-run calibrate_camera.py to record it.")
                    cx, cy = self.K[0, 2], self.K[1, 2]
                    if abs(cx - w / 2) > 0.15 * w or abs(cy - h / 2) > 0.15 * h:
                        self.warn.append(f"Calibration centre ({cx:.0f},{cy:.0f}) is far from the middle of a "
                                         f"{w}x{h} frame: it was probably calibrated at another resolution.")
                if self.calib_rms is not None and self.calib_rms > 1.0:
                    self.warn.append(f"Camera calibration RMS is {self.calib_rms:.2f}px. Above ~1px the intrinsics "
                                     "are too poor for millimetre work - recalibrate with a larger board.")
                elif self.calib_res and self.calib_rms is None:
                    # Deliberately not a warning. The fit quality was never recorded, but
                    # intrinsics_check() measures it empirically and is the better test anyway.
                    self.log("Camera calibration RMS was never recorded for these intrinsics. "
                             "Watch the intrinsics-check figure instead - under 2 mm means they "
                             "are good enough for this workspace.", "info")
                self.log(f"Camera running at {w}x{h}", "info")
                self.apply_camera()       # after the format is set and streaming: some cameras reset controls on it
                for m in self.warn: self.log(m, "warn")
            frame = cv2.remap(raw, self.m1, self.m2, cv2.INTER_LINEAR)
            self.frame_t = time.time(); self.frame = frame
            try:
                corners, ids = self._update_pose(frame)
                self._publish(frame, corners, ids)
            except Exception as e:
                self.log(f"vision error: {e}", "err")
            n += 1
            if time.time() - t_fps > 1.0:
                self.fps = n / (time.time() - t_fps); n = 0; t_fps = time.time()

    def _update_pose(self, frame):
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        corners, ids, _ = self.detector.detectMarkers(gray)
        centers = {}
        if ids is not None:
            centers = {int(i): c[0].mean(axis=0) for i, c in zip(ids.flatten(), corners)}
        self.seen = sorted(centers)
        self.centers = centers
        self._meter_light(gray, centers)
        need = sorted(self.markers)
        if all(i in centers for i in need) and not self.pose_locked:
            got = self.solve_pose([self.markers[i] for i in need], [centers[i] for i in need])
            if got is None:
                self._reject("the solve put the camera below the table (mirrored solution), or the "
                             "marker coordinates and the camera intrinsics disagree")
            else:
                rv, tv, self.raw_err = got
                if self.raw_err > MAX_SOLVE_REPROJ_PX:
                    self._reject(f"{self.raw_err:.1f}px raw reprojection, limit {MAX_SOLVE_REPROJ_PX:.0f}px - "
                                 "the stored marker coordinates or camera_matrix.npy are wrong")
                else:
                    first = self.rvec is None
                    self.rejects = 0
                    self.hist.append((rv.copy(), tv.copy()))
                    self.rvec = avg_rotation([h[0] for h in self.hist])
                    self.tvec = np.mean([h[1] for h in self.hist], axis=0)
                    if first: self.log("Camera pose found.", "info")
        self._update_homography(centers)
        self.err, self.proj = {}, {}
        if self.rvec is not None and centers:
            have = [i for i in centers if i in self.markers]
            if have:
                pr = self.project([self.markers[i] for i in have])
                for k, i in enumerate(have):
                    self.proj[i] = pr[k]; self.err[i] = float(np.linalg.norm(pr[k] - centers[i]))
                self.avg_err = float(np.mean(list(self.err.values())))
                cam = camera_centre(self.rvec, self.tvec)
                off = self.marker_offsets()
                self.diag = (f"raw {self.raw_err:.2f}px | in-use {self.avg_err:.2f}px | per-marker "
                             + " ".join(f"{i}:{self.err[i]:.1f}" for i in sorted(self.err))
                             + f" | camera at X{cam[0]:.0f} Y{cam[1]:.0f} Z{cam[2]:.0f}"
                             + (" | off-by-mm " + " ".join(f"{i}:{off[i]['dist']:.1f}"
                                                           for i in sorted(off)) if off else ""))
                self._health_transition()
        return corners, ids

    def _reject(self, why):
        """Throttled complaint about an unusable solve - never silently use a bad pose."""
        self.rejects += 1
        if self.rejects % 60 == 1:
            self.log(f"pose solve rejected ({self.rejects}x): {why}", "warn")

    def _health_transition(self):
        """Log only when pose health changes, so the UI log stays readable."""
        ok, msg = self.pose_health()
        if ok != self._healthy:
            self._healthy = ok
            self.log(f"camera pose {'HEALTHY' if ok else 'UNHEALTHY'}: {msg} | {self.diag}",
                     "ok" if ok else "err")

    def table_pts(self, uv, raw=True):
        """pixel_to_table for many pixels at once: an (N, 2) array in, (N, 2) arm-frame mm out (NaN where
        a ray misses the table)."""
        uv = np.asarray(uv, np.float64).reshape(-1, 2)
        n = cv2.undistortPoints(uv.reshape(-1, 1, 2).astype(np.float32), self.K, self.Z).reshape(-1, 2)
        R, _ = cv2.Rodrigues(self.rvec)
        cam = (-R.T @ self.tvec).ravel(); rays = (R.T @ np.column_stack([n, np.ones(len(n))]).T).T
        a, b, c = self.plane; c += self.s["object_z"]
        den = rays[:, 2] - a * rays[:, 0] - b * rays[:, 1]
        with np.errstate(divide="ignore", invalid="ignore"):
            t = (a * cam[0] + b * cam[1] + c - cam[2]) / den
        t[(np.abs(den) < 1e-9) | (t <= 0)] = np.nan
        xy = cam[:2] + t[:, None] * rays[:, :2]
        return xy if raw else xy + np.array([self.s["x_trim"], self.s["y_trim"]])

    @staticmethod
    def _axes(P, w):
        """Long-axis angle (radians), and the spread along / across it, of table points P (N, 2) weighted w."""
        m = np.average(P, axis=0, weights=w); C = np.cov((P - m).T, aweights=w)
        w, v = np.linalg.eigh(C)                       # ascending
        ang = math.atan2(v[1, 1], v[0, 1])
        return ang, math.sqrt(max(w[1], 0.0)), math.sqrt(max(w[0], 0.0))

    def _footprint(self, mask, off=(0, 0)):
        """Where and how to grip an object, from its outline (a binary mask, offset `off` in the frame),
        worked out on the table rather than in the image (the camera looks down at an angle, so pixel
        distances and angles are foreshortened differently each way).

        The grasp point is the object's area centroid when that is solidly on the object; otherwise (an
        open pair of pliers has its centroid in the gap between the handles) the nearest point of the
        object that is at least 60% as thick as its thickest. The jaws close across the long axis of the
        object around that point (within 3x its thickness), and their width is the object's extent across
        that axis there. An object that isn't elongated there (a coin, a ball) gets no jaw angle.

        Returns x, y (arm-frame mm, untrimmed), closing (table degrees, or None), width and length (mm),
        line (the axis, two pixel points, for drawing) and outline (pixel points), or None."""
        cs, _ = cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not cs: return None
        c = max(cs, key=cv2.contourArea)
        if cv2.contourArea(c) < 30: return None
        solid = np.zeros_like(mask); cv2.drawContours(solid, [c], -1, 255, -1)
        ys, xs = np.nonzero(solid)
        step = max(1, int(math.sqrt(len(xs) / 4000)))   # a few thousand pixels are plenty
        pix = np.column_stack([xs[::step], ys[::step]]).astype(np.float64) + off
        # sampled evenly in pixels, which covers less table near the camera than far from it: each sample
        # is weighted by the table area its pixel covers
        P = self.table_pts(pix); Pu = self.table_pts(pix + [1.0, 0.0]); Pv = self.table_pts(pix + [0.0, 1.0])
        W = np.abs((Pu[:, 0] - P[:, 0]) * (Pv[:, 1] - P[:, 1]) - (Pu[:, 1] - P[:, 1]) * (Pv[:, 0] - P[:, 0]))
        ok = ~(np.isnan(P).any(axis=1) | np.isnan(W)); P, W = P[ok], W[ok]
        if len(P) < 10: return None
        cx, cy = np.average(P, axis=0, weights=W)
        dt = cv2.distanceTransform(solid, cv2.DIST_L2, 5)
        g = self.project([[cx, cy, self.table_z(cx, cy) + self.s["object_z"]]])[0] - np.array(off)
        gu, gv = int(round(g[0])), int(round(g[1]))
        thick = float(dt.max())
        inside = 0 <= gv < dt.shape[0] and 0 <= gu < dt.shape[1] and dt[gv, gu] >= 0.6 * thick
        if inside:
            gp = np.array([gu, gv], np.float64)
        else:
            vv, uu = np.nonzero(dt >= 0.6 * thick)
            k = int(np.argmin((uu - g[0]) ** 2 + (vv - g[1]) ** 2)); gp = np.array([uu[k], vv[k]], np.float64)
        G = self.table_pts([gp + off])[0]
        if np.isnan(G).any(): return None
        # thickness in mm at the grasp, from the pixel thickness and the local scale
        T2 = self.table_pts([gp + off + np.array([thick, 0.0])])[0]
        r = 3.0 * max(5.0, float(np.hypot(*(T2 - G))))
        k = np.hypot(P[:, 0] - G[0], P[:, 1] - G[1]) <= r
        if k.sum() < 10: k = np.ones(len(P), bool)
        ang, sl, sw = self._axes(P[k], W[k])
        ax, ay = math.cos(ang), math.sin(ang)
        along = (P[:, 0] - G[0]) * ax + (P[:, 1] - G[1]) * ay; across = -(P[:, 0] - G[0]) * ay + (P[:, 1] - G[1]) * ax
        band = k & (np.abs(along) <= 5.0)
        width = float(across[band].max() - across[band].min()) if band.sum() >= 2 else 2.0 * float(np.hypot(*(T2 - G)))
        closing = (math.degrees(ang) + 90.0) % 180.0 if sl >= 1.3 * max(sw, 1e-6) else None
        tz = self.table_z(*G) + self.s["object_z"]; h = 0.5 * float(along[k].max() - along[k].min())
        a, b = self.project([[G[0] - ax * h, G[1] - ay * h, tz], [G[0] + ax * h, G[1] + ay * h, tz]])
        outline = cv2.approxPolyDP(c, 1.5, True).reshape(-1, 2) + np.array(off, np.int32)
        return {"x": float(G[0]), "y": float(G[1]), "closing": closing, "width": width,
                "length": float(along.max() - along.min()),
                "line": (tuple(map(float, a)), tuple(map(float, b))), "outline": outline.astype(np.int32)}

    def _segment(self, sam, frame, boxes):
        """MobileSAM masks for the boxes (full-frame uint8, one per box; None where it found nothing)."""
        if not boxes: return []
        r = sam.predict(frame, bboxes=[list(b) for b in boxes], verbose=False)[0]
        if r.masks is None: return [None] * len(boxes)
        H, W = frame.shape[:2]; out = []
        for m in r.masks.data.cpu().numpy():
            m = (m > 0.5).astype(np.uint8) * 255
            if m.shape != (H, W): m = cv2.resize(m, (W, H), interpolation=cv2.INTER_NEAREST)
            out.append(m if m.any() else None)
        return (out + [None] * len(boxes))[:len(boxes)]

    def _axis(self, frame, box):
        H, W = frame.shape[:2]
        x1, y1, x2, y2 = [int(v) for v in box]
        x1, y1, x2, y2 = max(0, x1), max(0, y1), min(W, x2), min(H, y2)
        roi = frame[y1:y2, x1:x2]
        if roi.size == 0: return None
        g = cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY)
        _, th = cv2.threshold(g, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
        if np.count_nonzero(th) / th.size > 0.40: _, th = cv2.threshold(g, 185, 255, cv2.THRESH_BINARY_INV)
        th = cv2.morphologyEx(th, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        cs, _ = cv2.findContours(th, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        best, bs = None, -1.0
        for c in cs:
            a = cv2.contourArea(c)
            if a < 30: continue
            (_, (rw, rh), _) = cv2.minAreaRect(c)
            asp = max(rw, rh) / max(1.0, min(rw, rh))
            sc = a * (asp if asp >= 2.0 else 0.15)
            if sc > bs: bs, best = sc, c
        if best is None: return None
        vx, vy, x0, y0 = [float(v[0]) for v in cv2.fitLine(best, cv2.DIST_L2, 0, 0.01, 0.01)]
        x0 += x1; y0 += y1
        p1, p2 = (x0 + vx * 50, y0 + vy * 50), (x0 - vx * 50, y0 - vy * 50)
        a, b = self.pixel_to_table(*p1, raw=True), self.pixel_to_table(*p2, raw=True)
        if not a or not b: return None
        axis = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0])) % 180.0
        return (axis + 90.0) % 180.0, (p1, p2)      # jaws close ACROSS the long axis

    # ---------- detection thread ----------
    def _load_sam(self):
        """MobileSAM, or None (logged once) when it can't be had: detection then falls back to the old
        threshold-in-the-box axis, which assumes a dark object on a light table."""
        try:
            from ultralytics import SAM
            (self.here / "weights").mkdir(exist_ok=True)
            self.log("Loading MobileSAM for object outlines (the first time downloads ~40 MB)...")
            sam = SAM(str(self.here / "weights" / "mobile_sam.pt")); self.log("MobileSAM ready.")
            return sam
        except Exception as e:
            self.log(f"MobileSAM unavailable ({e}); jaw angles come from the box, and are only good for a dark "
                     "object on a light table", "warn")
            return False

    FALLBACK_MODEL = "yolov8s-world.pt"

    def _model_path(self, name):
        """Where the weights `name` are: the repo root (where yolov8s-world.pt has always been), else weights/,
        which is also where ultralytics downloads a missing one to."""
        p = Path(name)
        if p.is_absolute(): return str(p)
        for d in (self.here, self.here / "weights"):
            if (d / name).exists(): return str(d / name)
        (self.here / "weights").mkdir(exist_ok=True)
        return str(self.here / "weights" / name)

    # YOLOE's text encoder, by the "text_model" in its weights. Kept in weights/: ultralytics would download it
    # into the working folder and load it again on every new prompt.
    TEXT_ENCODERS = {"mobileclip": "mobileclip_blt.ts", "mobileclip2": "mobileclip2_b.ts"}

    @staticmethod
    def _is_yoloe(name):
        return Path(name).name.lower().startswith("yoloe")

    def _open_model(self, name):
        """The detector `name`: YOLOE for yoloe-*, YOLO-World otherwise."""
        if not self._is_yoloe(name):
            from ultralytics import YOLOWorld
            return YOLOWorld(self._model_path(name))
        from ultralytics import YOLOE
        m = YOLOE(self._model_path(name))
        enc = self.TEXT_ENCODERS.get(str(getattr(m.model, "text_model", "mobileclip:blt")).split(":")[0])
        if enc:
            from ultralytics.nn.text_model import MobileCLIPTS
            from ultralytics.utils.downloads import attempt_download_asset
            import torch
            self.log(f"Loading YOLOE's text encoder {enc} (the first time downloads ~250 MB)...")
            m.model.clip_model = MobileCLIPTS(torch.device("cpu"), weight=attempt_download_asset(self._model_path(enc)))
        return m

    def _set_classes(self, model, name, names):
        """YOLOE (`name` is which detector `model` is) takes its classes as embeddings, made here with the
        encoder _open_model gave it. YOLO-World makes its own (and keeps a clip_model too)."""
        if self._is_yoloe(name) and getattr(model.model, "clip_model", None) is not None:
            model.set_classes(names, model.model.get_text_pe(names, cache_clip_model=True))
        else:
            model.set_classes(names)

    def _load_model(self, name):
        """The detector `name`, or the old small YOLO-World when that can't be had (offline, say). (model, name)."""
        self.log(f"Loading {name} (the first time downloads it)...")
        try:
            m = self._open_model(name); self.log(f"{name} ready."); return m, name
        except Exception as e:
            if name == self.FALLBACK_MODEL: raise
            self.log(f"{name} unavailable ({e}); using {self.FALLBACK_MODEL}", "warn")
            return self._open_model(self.FALLBACK_MODEL), self.FALLBACK_MODEL

    def _detect_loop(self):
        model, loaded, applied, sam, want = None, None, None, None, None
        while self.running:
            if not self.detect_on or self.rvec is None or self.frame is None:
                # stale detections would stay drawn on the stream and stay pickable after Detect is switched off
                if self.dets or self.tracks.tracks: self.dets = []; self.tracks.clear()
                time.sleep(0.1); continue
            try:
                if model is None or want != self.s.get("detect_model"):
                    want = self.s.get("detect_model") or self.FALLBACK_MODEL
                    model, loaded = self._load_model(want); applied = None
                if applied != self.prompts:
                    self._set_classes(model, loaded, self.prompts); applied = list(self.prompts); self.tracks.clear()
                frame, frame_t = self.frame, self.frame_t
                boxes = []
                # agnostic: one object found as both "pen" and "pencil" is one box, not two
                for r in model.predict(frame, conf=0.18, verbose=False, agnostic_nms=True):
                    for b in r.boxes:
                        boxes.append({"box": tuple(float(v) for v in b.xyxy[0].cpu().numpy()), "conf": float(b.conf[0]),
                                      "name": str(r.names.get(int(b.cls[0]), "?"))})
                dets = []
                arm = self.arm_pts; chain = [tuple(p) for p in self.project(arm[1:])] if arm is not None else None
                boxes = merge_parts(boxes)
                if self.s.get("detect_segment", True) and sam is None: sam = self._load_sam()
                masks = self._segment(sam, frame, [d["box"] for d in boxes]) if self.s.get("detect_segment", True) and sam else []
                for i, d in enumerate(boxes):
                    x1, y1, x2, y2 = d["box"]
                    fp = self._footprint(masks[i]) if i < len(masks) and masks[i] is not None else None
                    if fp:     # the object's own centre and long axis, laid onto the table
                        xy = (fp["x"] + self.s["x_trim"], fp["y"] + self.s["y_trim"])   # as pixel_to_table
                        dets.append({**d, "x": xy[0], "y": xy[1], "closing": fp["closing"], "line": fp["line"],
                                     "width": fp["width"], "length": fp["length"], "outline": fp["outline"],
                                     "why": self._why_not(d, xy, chain)})
                        continue
                    xy = self.pixel_to_table((x1 + x2) / 2, (y1 + y2) / 2)
                    if not xy: continue
                    ax = self._axis(frame, d["box"])
                    dets.append({**d, "x": xy[0], "y": xy[1], "closing": ax[0] if ax else None, "line": ax[1] if ax else None,
                                 "width": None, "length": None, "outline": None, "why": self._why_not(d, xy, chain)})
                if not self.detect_on: continue   # switched off during inference: drop the result
                self.tracks.update(dets)
                self.dets = dets; self.dets_t = frame_t
            except Exception as e:
                self.log(f"detection error: {e}", "err"); self.detect_on = False
            time.sleep(0.03)

    def _why_not(self, d, xy, chain):
        """Why a detection can't be picked: "weak" (under detect_conf), "arm" (the arm runs through it),
        "reach" (no straight way down onto it), or None when it can."""
        if d["conf"] < float(self.s.get("detect_conf", 0.25)): return "weak"
        if arm_in_box(d["box"], chain): return "arm"
        try:
            if self.can_pick is not None and not self.can_pick(*xy): return "reach"
        except Exception:
            return "reach"
        return None

    def best_target(self):
        """The locked target (see Tracks): an object seen steadily for a few rounds that can be picked, its
        position the median of its last few, its jaw angle their mean. None when there is none."""
        if not self.detect_on: return None
        return self.tracks.target()

    def near(self, x, y, r, name=None, skip=()):
        """The detection nearest (x, y), within r mm, named `name` if given and not flagged with any of
        `skip` (see _why_not), or None."""
        ds = [d for d in self.dets if (name is None or d["name"] == name) and d.get("why") not in skip
              and math.hypot(d["x"] - x, d["y"] - y) <= r]
        return min(ds, key=lambda d: math.hypot(d["x"] - x, d["y"] - y), default=None)

    def click_at(self, nu, nv):
        W, H = self.res
        if not W: return None
        u, v = nu * W, nv * H
        xy = self.pixel_to_table(u, v)
        if not xy: return None
        self.click = (xy[0], xy[1], u, v)
        return {"x": xy[0], "y": xy[1], "z": self.table_z(*xy)}

    # ---------- drawing ----------
    def _publish(self, frame, corners, ids):
        H, W = frame.shape[:2]
        dw = min(DISP_W, W); sc = dw / W
        d = cv2.resize(frame, (dw, int(H * sc)), interpolation=cv2.INTER_AREA)
        P = lambda u, v: (int(u * sc), int(v * sc))
        pose = self.rvec is not None
        if pose and self.s["show_grid"]: self._grid(d, P)
        if self.s["show_markers"]:
            if ids is not None:
                for i, c in zip(ids.flatten(), corners):
                    pts = (c[0] * sc).astype(np.int32)
                    cv2.polylines(d, [pts], True, (0, 255, 0), 1)
                    e = self.err.get(int(i))
                    cv2.putText(d, f"{int(i)}" + (f" {e:.1f}px" if e is not None else ""), tuple(pts[0]),
                                cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 0), 1)
                    if int(i) in self.proj:   # yellow = where the stored marker coordinates say it should be
                        cen = c[0].mean(axis=0); pp = self.proj[int(i)]
                        cv2.line(d, P(*cen), P(*pp), (0, 255, 255), 1); cv2.circle(d, P(*pp), 5, (0, 255, 255), 1)
        if pose and self.s["show_tip"] and self.tip_cur is not None:
            x, y, z = self.tip_cur
            tp, gp = self.project([[x, y, z], [x, y, self.table_z(x, y)]])
            cv2.line(d, P(*tp), P(*gp), (255, 255, 0), 1)
            cv2.drawMarker(d, P(*tp), (255, 255, 0), cv2.MARKER_CROSS, 22, 2)
            cv2.circle(d, P(*gp), 6, (255, 255, 0), 1)
            cv2.putText(d, f"TIP {x:.0f},{y:.0f},{z:.0f}", (P(*tp)[0] + 10, P(*tp)[1] - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 0), 1)
            if self.jaw_deg is not None:   # jaw closing axis, 25 mm either side, on the table under the tip
                r = math.radians(self.jaw_deg); dx, dy = 25 * math.cos(r), 25 * math.sin(r)
                a, b = self.project([[x - dx, y - dy, self.table_z(x, y)], [x + dx, y + dy, self.table_z(x, y)]])
                cv2.line(d, P(*a), P(*b), (0, 140, 255), 2)
            if self.tip_tgt is not None and np.hypot(self.tip_tgt[0] - x, self.tip_tgt[1] - y) > 1:
                g = self.project([self.tip_tgt])[0]; cv2.circle(d, P(*g), 4, (160, 160, 160), 1)
        if self.click is not None:
            _, _, u, v = self.click
            cv2.drawMarker(d, P(u, v), (255, 0, 255), cv2.MARKER_TILTED_CROSS, 24, 2)
            cv2.putText(d, f"{self.click[0]:.0f},{self.click[1]:.0f}", (P(u, v)[0] + 12, P(u, v)[1] + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 0, 255), 1)
        for dt in self.dets:
            why = dt.get("why")
            if why == "weak": continue                    # kept for checking a pick, not worth drawing
            x1, y1, x2, y2 = dt["box"]
            # bright: the locked target; dim: pickable, not (yet) the target; grey: can't be picked
            col = (128, 128, 128) if why else (255, 100, 0) if dt.get("track") == self.tracks.lock else (140, 90, 40)
            cv2.rectangle(d, P(x1, y1), P(x2, y2), col, 2)
            cv2.putText(d, f"{dt['name']} {dt['conf']:.2f} X{dt['x']:.0f} Y{dt['y']:.0f}" +
                        (f" jaws {dt['closing']:.0f}" if dt["closing"] is not None and not why else "") +
                        {"reach": " - out of reach", "arm": " - the arm?"}.get(why, ""), (P(x1, y1)[0], P(x1, y1)[1] - 6),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, col, 1)
            if dt.get("outline") is not None:
                cv2.polylines(d, [np.array([P(u, v) for u, v in dt["outline"]], np.int32)], True, col, 1)
            if dt["line"] and not why:
                cv2.line(d, P(*dt["line"][0]), P(*dt["line"][1]), (0, 0, 255), 2)
                if dt.get("outline") is not None:      # the grasp point: the middle of the axis line
                    cv2.circle(d, P((dt["line"][0][0] + dt["line"][1][0]) / 2, (dt["line"][0][1] + dt["line"][1][1]) / 2), 5, (0, 0, 255), -1)
        errs = list(self.err.values())
        if not pose:
            msg, col = "SEARCHING FOR ALL 4 MARKERS", (0, 0, 255)
        else:
            ok, _ = self.pose_health()
            msg = ("POSE LOCKED" if self.pose_locked else "POSE LIVE")
            if errs:
                msg += f"  worst {max(errs):.1f}px  mean {np.mean(errs):.1f}px"
            if self.raw_err is not None:
                msg += f"  (solve {self.raw_err:.1f}px)"
            col = (0, 255, 0) if ok else (0, 165, 255)
        cv2.putText(d, msg, (12, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.65, col, 2)
        if pose and self.rejects:
            cv2.putText(d, f"{self.rejects} solves rejected - pose is stale", (12, 46),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 165, 255), 1)
        fo = self.follow_overlay
        if fo:
            # Written by another thread and partly by MediaPipe: a bad value costs this frame's
            # hand drawing, never the stream.
            try: self._draw_follow(d, P, fo, pose, 68 if pose and self.rejects else 46)
            except Exception: pass
        ok, buf = cv2.imencode(".jpg", d, [cv2.IMWRITE_JPEG_QUALITY, 80])
        if ok: self.annot = d; self.jpg = buf.tobytes(); self.seq += 1

    def _draw_follow(self, d, P, fo, pose, y):
        """Finger follow: hand skeleton, fingertip ring, the arm's target and a banner line.
        Landmarks and the tip are full-res pixels; the target is a 3D arm-frame point."""
        lm, tip, tg = fo.get("lm"), fo.get("tip"), fo.get("target")
        if lm is not None and len(lm) == 21:
            q = [P(float(p[0]), float(p[1])) for p in lm]
            for a, b in HAND_EDGES: cv2.line(d, q[a], q[b], (170, 170, 170), 1)
        tp = None if tip is None else P(float(tip[0]), float(tip[1]))
        if tp is not None: cv2.circle(d, tp, 9, (0, 255, 0) if fo.get("pointing") else (160, 160, 160), 2)
        if pose and tg is not None:
            # on the table under the target, not at hover height: through a perspective camera a
            # point 110 mm up lands well off the fingertip, which reads as a bad aim and invites
            # "fixing" follow_finger_z, which really would break it
            x, y = float(tg[0]), float(tg[1])
            g = P(*self.project([[x, y, self.table_z(x, y)]])[0])
            if tp is not None: cv2.line(d, tp, g, (255, 255, 0), 1)
            cv2.drawMarker(d, g, (255, 255, 0), cv2.MARKER_CROSS, 16, 2)
        st = str(fo.get("state") or "")
        col = {"tracking": (0, 255, 0), "arming": (0, 165, 255), "holding": (0, 165, 255)}.get(st, (170, 170, 170))
        cv2.putText(d, f"FOLLOW {st.upper()}", (12, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, col, 2)

    def small_jpg(self, w, h, q=60):
        """The overlaid frame re-encoded at w x h: the old tablet then neither rescales nor decodes
        more pixels than it shows. Cached per frame, so several clients cost one encode."""
        d, key = self.annot, (self.seq, w, h, q)
        if d is None: return None
        if self.small_key != key:
            ok, buf = cv2.imencode(".jpg", cv2.resize(d, (w, h), interpolation=cv2.INTER_AREA), [cv2.IMWRITE_JPEG_QUALITY, q])
            if not ok: return None
            self.small, self.small_key = buf.tobytes(), key
        return self.small

    def raw_jpg(self, width=640, q=80):
        """The camera frame without any drawings, scaled to `width`: Appy's presence checks it
        for a person and a face, and the markers and hand lines would get in the way. Cached per
        frame, like small_jpg."""
        f = self.frame
        if f is None: return None
        key = (id(f), self.seq, width, q)
        if self.raw_key != key:
            h = round(f.shape[0] * width / f.shape[1])
            ok, buf = cv2.imencode(".jpg", cv2.resize(f, (width, h), interpolation=cv2.INTER_AREA), [cv2.IMWRITE_JPEG_QUALITY, q])
            if not ok: return None
            self.raw, self.raw_key = buf.tobytes(), key
        return self.raw

    def full_jpg(self, q=92):
        """The camera frame without any drawings, at the camera's own size: Appy reads the
        whiteboard from it, where 640 wide blurs the writing. Cached per frame apart from
        raw_jpg, so Appy polling both does not encode either twice."""
        f = self.frame
        if f is None: return None
        key = (id(f), self.seq, q)
        if self.full_key != key:
            ok, buf = cv2.imencode(".jpg", f, [cv2.IMWRITE_JPEG_QUALITY, q])
            if not ok: return None
            self.full, self.full_key = buf.tobytes(), key
        return self.full

    def _grid(self, d, P):
        for fixed_x in range(0, 401, 50):
            pts = [[fixed_x, y, self.table_z(fixed_x, y)] for y in range(-300, 301, 25)]
            pp = self.project(pts)
            cv2.polylines(d, [np.array([P(*p) for p in pp], np.int32)], False, (90, 90, 90), 1)
            if fixed_x: cv2.putText(d, f"X{fixed_x}", P(*pp[len(pp) // 2 - 6]), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (160, 160, 160), 1)
        for fixed_y in range(-300, 301, 50):
            pts = [[x, fixed_y, self.table_z(x, fixed_y)] for x in range(0, 401, 25)]
            pp = self.project(pts)
            cv2.polylines(d, [np.array([P(*p) for p in pp], np.int32)], False, (200, 200, 60) if fixed_y == 0 else (90, 90, 90), 1)
            cv2.putText(d, f"Y{fixed_y}", P(*pp[-1]), cv2.FONT_HERSHEY_SIMPLEX, 0.4, (160, 160, 160), 1)

    # ---------- status for the UI ----------
    def status(self):
        errs = self.err
        ok, health = self.pose_health()
        return {"type": "vision", "enabled": self.K is not None, "problem": self.problem, "warn": self.warn,
                "pose": self.rvec is not None, "locked": self.pose_locked, "seen": self.seen, "res": list(self.res),
                "healthy": ok, "health": health, "diag": self.diag, "rejects": self.rejects,
                "raw_err": None if self.raw_err is None else round(self.raw_err, 2),
                "calib": {"res": list(self.calib_res) if self.calib_res else None, "rms": self.calib_rms},
                "cam_pos": None if self.rvec is None else [round(float(v), 1) for v in camera_centre(self.rvec, self.tvec)],
                "fps": round(self.fps, 1), "err": {str(k): round(v, 2) for k, v in errs.items()},
                "markers": {str(k): v for k, v in self.markers.items()}, "touched": {str(k): v for k, v in self.touched.items()},
                "measured": self.measured, "fit_info": self.fit_info, "plane": [round(c, 5) for c in self.plane],
                "tape": self.tape, "tape_check": self.tape_check(), "aruco_mm": self.aruco_mm,
                "intrinsics_check": self.intrinsics_check(), "offsets": self.marker_offsets(),
                "settings": self.s, "roll": self.roll, "detect": self.detect_on, "prompts": self.prompts,
                "light": None if self.light is None else {
                    "mean": round(self.light["mean"], 1), "sat": round(self.light["sat"], 4), "dark": round(self.light["dark"], 3),
                    "verdict": camctl.verdict(self.light), "glare_markers": self.glare_markers},
                "cam": {"controls": self.ctl is not None, "ranges": self.cam_ranges, "notes": self.cam_notes, "ae": self.ae},
                "target": (lambda t: None if t is None else {k: (round(v, 1) if isinstance(v, float) else v) for k, v in t.items()})(self.best_target()),
                "dets": [{"name": d["name"], "conf": round(d["conf"], 2), "x": round(d["x"], 1), "y": round(d["y"], 1),
                          "closing": None if d["closing"] is None else round(d["closing"], 1), "why": d.get("why"),
                          "width": None if d.get("width") is None else round(d["width"], 1)}
                         for d in self.dets if d.get("why") != "weak"][:5],
                "click": None if self.click is None else {"x": round(self.click[0], 1), "y": round(self.click[1], 1),
                                                          "z": round(self.table_z(self.click[0], self.click[1]), 1)},
                "jaw": self.jaw_deg}