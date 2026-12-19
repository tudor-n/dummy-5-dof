"""Offline detection tests - no camera, no model, no arm required.

Run with:  python test_detect.py        (or: pytest test_detect.py)

These check what vision.py does with the boxes YOLO-World returns.
"""
import math, sys, threading, time, types

import cv2, numpy as np

import vision as V


def box(x1, y1, x2, y2, conf, name="yellow pliers"):
    return {"box": (x1, y1, x2, y2), "conf": conf, "name": name}


# what YOLO-World v1 returned for one pair of pliers on the bench (1920x1080, prompt "yellow pliers")
BENCH = [box(873, 483, 1281, 783, 0.61), box(943, 565, 1276, 783, 0.54),
         box(963, 483, 1282, 584, 0.39), box(864, 482, 1282, 595, 0.30)]
# ...and v2, where a part scored higher than the whole
BENCH_V2 = [box(960, 481, 1280, 584, 0.48), box(860, 481, 1277, 780, 0.33), box(871, 482, 1279, 640, 0.31)]


def test_the_parts_of_one_object_are_one_box():
    out = V.merge_parts(BENCH)
    assert len(out) == 1, out
    assert out[0]["box"] == (873, 483, 1281, 783) and out[0]["conf"] == 0.61


def test_the_whole_box_survives_with_the_best_confidence():
    out = V.merge_parts(BENCH_V2)
    assert len(out) == 1, out
    assert out[0]["box"] == (860, 481, 1277, 780) and out[0]["conf"] == 0.48


def test_the_best_name_wins():
    out = V.merge_parts([box(0, 0, 100, 100, 0.2, "pliers"), box(10, 10, 90, 60, 0.5, "pencil")])
    assert len(out) == 1 and out[0]["name"] == "pencil" and out[0]["box"] == (0, 0, 100, 100), out


def test_two_objects_side_by_side_stay_two():
    out = V.merge_parts([box(0, 0, 100, 50, 0.6), box(90, 0, 200, 50, 0.5)])
    assert len(out) == 2, out


def test_a_small_object_inside_a_loose_box_stays_separate():
    # a coin lying inside a big box: inside it, but far too small to be a part of it
    out = V.merge_parts([box(0, 0, 400, 300, 0.4, "plate"), box(100, 100, 140, 140, 0.7, "coin")])
    assert len(out) == 2 and out[0]["name"] == "coin", out


def test_most_confident_first_and_the_input_is_untouched():
    ins = [box(0, 0, 10, 10, 0.2), box(50, 50, 60, 60, 0.9)]
    out = V.merge_parts(ins)
    assert [d["conf"] for d in out] == [0.9, 0.2]
    out[0]["conf"] = 0.0
    assert ins[1]["conf"] == 0.9


# --------------------------------------------------------------------------- what can be picked

def test_the_arm_through_the_middle_of_a_box_is_the_arm():
    chain = [(0, 0), (500, 500), (520, 600)]
    assert V.arm_in_box((450, 450, 600, 650), chain)


def test_the_arm_past_the_edge_of_a_box_is_not():
    chain = [(0, 0), (100, 100)]
    assert not V.arm_in_box((450, 450, 600, 650), chain)
    # clips a corner of the box but not its middle half
    assert not V.arm_in_box((0, 0, 200, 200), [(0, 60), (60, 0)])
    assert not V.arm_in_box((0, 0, 200, 200), None)


class _Vis:
    """Just what _why_not reads."""
    _why_not = V.Vision._why_not

    def __init__(self, conf=0.25, reach=lambda x, y: x < 300):
        self.s = {"detect_conf": conf}; self.can_pick = reach


def det(x, conf=0.5, box=(0, 0, 10, 10)):
    return {"box": box, "conf": conf, "name": "pen", "x": x, "y": 0.0, "closing": None}


def test_why_not():
    v = _Vis()
    assert v._why_not(det(100), (100, 0), None) is None
    assert v._why_not(det(100, conf=0.2), (100, 0), None) == "weak"
    assert v._why_not(det(350), (350, 0), None) == "reach"
    assert v._why_not(det(100, box=(0, 0, 100, 100)), (100, 0), [(0, 0), (100, 100)]) == "arm"
    def boom(x, y): raise RuntimeError
    v.can_pick = boom
    assert v._why_not(det(100), (100, 0), None) == "reach"      # can't tell: not a target


# --------------------------------------------------------------------------- following objects across rounds

def obj(x, y, conf=0.5, name="pen", why=None, closing=None):
    return {"x": x, "y": y, "conf": conf, "name": name, "why": why, "closing": closing}


def rounds(tr, *frames):
    for f in frames: tr.update([dict(d) for d in f])


def test_the_target_skips_what_cant_be_picked():
    tr = V.Tracks()
    rounds(tr, *[[obj(350, 0, 0.9, why="reach"), obj(120, 0, 0.6)]] * 3)
    t = tr.target()
    assert t and abs(t["x"] - 120) < 1e-6 and t["conf"] == 0.6, t
    tr = V.Tracks()
    rounds(tr, *[[obj(350, 0, 0.9, why="reach")]] * 5)
    assert tr.target() is None


def test_a_target_needs_a_few_steady_rounds():
    tr = V.Tracks(steady=3)
    rounds(tr, [obj(200, 0)], [obj(201, 1)])
    assert tr.target() is None
    rounds(tr, [obj(199, -1)])
    assert tr.target() and abs(tr.target()["x"] - 200) < 1e-6


def test_two_objects_trading_the_top_place_dont_move_the_target():
    tr = V.Tracks()
    a, b = (150, -80), (240, 60)
    rounds(tr, *[[obj(*a, 0.6), obj(*b, 0.5)]] * 3)
    first = tr.target()["id"]
    for k in range(10):                                   # b and a swap the top place every round
        hi, lo = (0.7, 0.4) if k % 2 else (0.4, 0.7)
        rounds(tr, [obj(*a, hi), obj(*b, lo)])
        t = tr.target()
        assert t and t["id"] == first and abs(t["x"] - a[0]) < 1e-6, (k, t)


def test_the_target_moves_on_when_it_goes():
    tr = V.Tracks(keep=2)
    rounds(tr, *[[obj(150, 0, 0.8), obj(250, 0, 0.5)]] * 3)
    assert tr.target()["x"] == 150
    rounds(tr, [obj(250, 0, 0.5)])                         # one missed round: still the target
    assert tr.target()["x"] == 150
    rounds(tr, *[[obj(250, 0, 0.5)]] * 3)                  # gone: the other, steady already, takes over
    assert tr.target() and tr.target()["x"] == 250, tr.target()


def test_the_target_moves_on_when_it_cant_be_picked_any_more():
    tr = V.Tracks()
    rounds(tr, *[[obj(150, 0, 0.8), obj(250, 0, 0.5)]] * 3)
    rounds(tr, [obj(150, 0, 0.8, why="arm"), obj(250, 0, 0.5)])     # the arm moved over it
    assert tr.target()["x"] == 250


def test_one_object_with_two_names_is_one_track_called_what_it_is_called_most():
    tr = V.Tracks()
    rounds(tr, [obj(200, 0, name="pen")], [obj(203, 1, name="pencil")], [obj(201, 0, name="pencil")])
    assert len(tr.tracks) == 1 and tr.target()["name"] == "pencil"


def test_position_is_the_median_and_jaws_the_axis_mean():
    tr = V.Tracks()
    rounds(tr, [obj(200, 0)], [obj(260, 0)])
    assert len(tr.tracks) == 2                             # 60 mm away is another object
    tr2 = V.Tracks()
    rounds(tr2, [obj(200, 0, closing=178)], [obj(215, 0, closing=2)], [obj(202, 0, closing=0)], [obj(201, 0)])
    g = tr2.target()
    assert abs(g["x"] - 201.5) < 1e-6, g                   # median of 200, 215, 202, 201
    assert min(abs(g["closing"] - 0), abs(g["closing"] - 180)) < 1.0, g


def test_rounds_it_cant_be_picked_in_dont_count_and_dont_stick():
    # the arm over it for three rounds (its box and outline full of arm), then clear: not steady yet,
    # and when it is, nothing seen under the arm is in its position or jaw angle
    tr = V.Tracks()
    rounds(tr, *[[obj(x, 0, why="arm", closing=10)] for x in (230, 228, 232)])
    rounds(tr, [obj(220, 0, closing=80)])
    assert tr.target() is None
    rounds(tr, [obj(221, 0, closing=80)], [obj(219, 0, closing=80)])
    t = tr.target()
    assert t and abs(t["x"] - 220) < 1e-6 and abs(t["closing"] - 80) < 1e-6, t


def test_the_target_can_be_read_while_the_tracks_change():
    tr = V.Tracks(); stop = [False]; errs = []
    def writer():
        k = 0
        while not stop[0]:
            k += 1; tr.update([obj(200 + k % 5, 0, closing=k % 180, name="pen" if k % 2 else "pencil")])
    th = threading.Thread(target=writer); th.start()
    try:
        t0 = time.time()
        while time.time() - t0 < 1.0:
            try: tr.target()
            except Exception as e: errs.append(e)
    finally:
        stop[0] = True; th.join()
    assert not errs, errs[:3]


def test_mean_axis():
    assert abs(V.mean_axis([10, 20]) - 15) < 1e-6
    assert min(V.mean_axis([179, 1]), 180 - V.mean_axis([179, 1])) < 1e-6
    assert V.mean_axis([]) is None and V.mean_axis([0, 90]) is None


def test_weak_detections_follow_nothing():
    tr = V.Tracks()
    d = obj(200, 0, why="weak"); tr.update([d])
    assert d["track"] is None and not tr.tracks


# --------------------------------------------------------------------------- the detection thread, end to end

class _Box:
    def __init__(self, xyxy, conf, cls):
        self.xyxy = [types.SimpleNamespace(cpu=lambda a=np.array(xyxy, float): types.SimpleNamespace(numpy=lambda: a))]
        self.conf, self.cls = [conf], [cls]


class _Model:
    """Stands in for YOLOWorld: returns BOXES whatever the frame."""
    BOXES = []
    def __init__(self, *a, **k): self.names = {}
    def set_classes(self, names): self.names = dict(enumerate(names))
    def predict(self, frame, **kw):
        return [types.SimpleNamespace(names=self.names, boxes=[_Box(*b) for b in self.BOXES])]


def scene():
    """A Vision with no camera, posed like the bench camera (about X-12 Y-368 Z356), on a grey frame."""
    vis = V.Vision(".", 0, lambda *a, **k: None)
    cam = np.array([-12.0, -368.0, 356.0]); fwd = np.array([200.0, 0.0, 5.0]) - cam; fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, [0.0, 0.0, 1.0]); right /= np.linalg.norm(right); down = np.cross(fwd, right)
    R = np.vstack([right, down, fwd])
    vis.rvec, vis.tvec = cv2.Rodrigues(R)[0], (-R @ cam).reshape(3, 1)
    vis.frame = np.full((1080, 1920, 3), 200, np.uint8); vis.frame_t = time.time(); vis.res = (1920, 1080)
    return vis


def box_at(vis, x, y, half=40, z=5.0):
    u, v = vis.project([[x, y, z]])[0]
    return (u - half, v - half, u + half, v + half)


def run_detect(vis, boxes, prompts=("pen",), secs=0.6):
    saved = sys.modules.get("ultralytics")
    sys.modules["ultralytics"] = types.SimpleNamespace(YOLOWorld=_Model)     # no SAM: the box-axis fallback
    _Model.BOXES = boxes
    vis.prompts = list(prompts); vis.detect_on = True; vis.running = True
    t = threading.Thread(target=vis._detect_loop, daemon=True); t.start()
    try: time.sleep(secs)
    finally:
        vis.running = False; t.join(2)
        if saved is None: sys.modules.pop("ultralytics", None)
        else: sys.modules["ultralytics"] = saved


def test_the_detection_thread_marks_what_cant_be_picked():
    import server as sv
    vis = scene(); saved = sv.V; sv.V = vis; vis.can_pick = sv.can_pick
    arm = sv.fk(list(sv.START_POSE[:5]) + [90.0], sv.S.cfg)[0]; vis.arm_pts = arm
    try:
        tool = arm[-1]
        run_detect(vis, [(box_at(vis, 200, 40), 0.6, 0), (box_at(vis, 440, 0), 0.9, 0),
                         (box_at(vis, 150, -100), 0.2, 0),
                         (box_at(vis, *tool[:2], half=30, z=tool[2]), 0.7, 0)])
    finally: sv.V = saved
    why = sorted((round(d["x"] / 10) * 10, d["why"]) for d in vis.dets)
    assert len(vis.dets) == 4, vis.dets
    assert [w for x, w in why if abs(x - 200) <= 10] == [None], why
    assert [w for x, w in why if x >= 430] == ["reach"], why
    assert sorted(w for _, w in why if w in ("weak", "arm")) == ["arm", "weak"], why
    b = vis.best_target()
    assert b and abs(b["x"] - 200) < 10 and abs(b["y"] - 40) < 10, b
    vis._publish(vis.frame, [], None)                      # draws them all without raising
    st = vis.status()
    assert all(d["why"] != "weak" for d in st["dets"]), st["dets"]


# --------------------------------------------------------------------------- outlines laid onto the table

def table_rect(vis, cx, cy, length, width, axis_deg):
    """A mask of a flat length x width rectangle lying on the table at (cx, cy), long axis at axis_deg."""
    a = math.radians(axis_deg); ux, uy = math.cos(a), math.sin(a)
    z = vis.table_z(cx, cy) + vis.s["object_z"]
    corners = [[cx + sl * ux * length / 2 - sw * uy * width / 2, cy + sl * uy * length / 2 + sw * ux * width / 2, z]
               for sl, sw in ((1, 1), (1, -1), (-1, -1), (-1, 1))]
    m = np.zeros(vis.frame.shape[:2], np.uint8)
    cv2.fillPoly(m, [np.round(vis.project(corners)).astype(np.int32)], 255)
    return m


def axis_diff(a, b): return abs((a - b + 90.0) % 180.0 - 90.0)


def test_footprint_finds_the_centre_angle_and_width_on_the_table():
    vis = scene()
    for cx, cy, axis in ((200, 0, 0), (170, -90, 35), (240, 80, 120), (150, 120, 90)):
        fp = vis._footprint(table_rect(vis, cx, cy, 150, 30, axis))
        assert fp, (cx, cy)
        assert math.hypot(fp["x"] - cx, fp["y"] - cy) < 1.5, (cx, cy, fp["x"], fp["y"])
        assert axis_diff(fp["closing"], axis + 90) < 1.5, (axis, fp["closing"])          # jaws across it
        assert abs(fp["width"] - 30) < 3 and abs(fp["length"] - 150) < 3, (fp["width"], fp["length"])


def test_the_grasp_is_on_the_object_even_when_its_centre_is_not():
    # an L (like open pliers, a V): its centroid (172.5, 25) lies in the corner, off the object, and so
    # does its box centre; the grasp moves to the nearest solid part instead
    vis = scene()
    m = cv2.bitwise_or(table_rect(vis, 200, 0, 120, 20, 0), table_rect(vis, 145, 50, 120, 20, 90))
    fp = vis._footprint(m)
    u, v = vis.project([[fp["x"], fp["y"], vis.table_z(fp["x"], fp["y"]) + vis.s["object_z"]]])[0]
    assert m[int(round(v)), int(round(u))], ("grasp off the object", fp["x"], fp["y"])
    assert math.hypot(fp["x"] - 172.5, fp["y"] - 25) < 35, (fp["x"], fp["y"])
    assert abs(fp["width"] - 20) < 4, fp["width"]                 # across one bar, not the whole L
    ys, xs = np.nonzero(m)
    bu, bv = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
    assert not m[int(bv), int(bu)], "the test needs a box centre that is off the object"


def test_a_round_object_has_no_jaw_angle():
    vis = scene()
    m = np.zeros(vis.frame.shape[:2], np.uint8)
    z = vis.table_z(200, 0) + vis.s["object_z"]
    ring = [[200 + 25 * math.cos(t), 25 * math.sin(t), z] for t in np.linspace(0, 2 * math.pi, 60, endpoint=False)]
    cv2.fillPoly(m, [np.round(vis.project(ring)).astype(np.int32)], 255)
    fp = vis._footprint(m)
    assert fp["closing"] is None and math.hypot(fp["x"] - 200, fp["y"]) < 1.5 and abs(fp["width"] - 50) < 4, fp


def test_footprint_of_nothing():
    vis = scene()
    assert vis._footprint(np.zeros(vis.frame.shape[:2], np.uint8)) is None


class _Sam:
    """Stands in for MobileSAM: returns MASKS whatever it is asked."""
    MASKS = []
    def __init__(self, *a, **k): pass
    def predict(self, frame, bboxes=None, **kw):
        data = np.array([m.astype(np.float32) / 255 for m in self.MASKS])
        return [types.SimpleNamespace(masks=types.SimpleNamespace(data=types.SimpleNamespace(cpu=lambda: types.SimpleNamespace(numpy=lambda: data))))]


def test_the_detection_thread_uses_the_outline():
    vis = scene()
    m = table_rect(vis, 180, -60, 140, 25, 30)
    ys, xs = np.nonzero(m)
    _Sam.MASKS = [m]
    saved = sys.modules.get("ultralytics")
    sys.modules["ultralytics"] = types.SimpleNamespace(YOLOWorld=_Model, SAM=_Sam)
    _Model.BOXES = [((xs.min() - 5, ys.min() - 5, xs.max() + 5, ys.max() + 5), 0.7, 0)]
    vis.prompts = ["pliers"]; vis.detect_on = True; vis.running = True
    t = threading.Thread(target=vis._detect_loop, daemon=True); t.start()
    try: time.sleep(0.6)
    finally:
        vis.running = False; t.join(2)
        if saved is None: sys.modules.pop("ultralytics", None)
        else: sys.modules["ultralytics"] = saved
    d = vis.dets[0]
    assert math.hypot(d["x"] - 180, d["y"] + 60) < 1.5 and axis_diff(d["closing"], 120) < 1.5, d
    assert abs(d["width"] - 25) < 3 and d["outline"] is not None
    vis._publish(vis.frame, [], None)
    assert vis.status()["dets"][0]["width"]


# --------------------------------------------------------------------------- which model

def test_model_path_prefers_the_repo_root_then_weights():
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        vis = V.Vision(d, 0, lambda *a, **k: None)
        assert vis._model_path("a.pt") == str(Path(d) / "weights" / "a.pt")     # missing: downloads there
        (Path(d) / "weights" / "a.pt").write_bytes(b"x")
        assert vis._model_path("a.pt") == str(Path(d) / "weights" / "a.pt")
        (Path(d) / "a.pt").write_bytes(b"x")
        assert vis._model_path("a.pt") == str(Path(d) / "a.pt")


def test_an_unavailable_model_falls_back_to_the_old_one_and_a_new_setting_reloads():
    loaded = []
    class Model(_Model):
        def __init__(self, path, *a, **k):
            name = path.split("/")[-1]; loaded.append(name)
            if name == "broken.pt": raise RuntimeError("no network")
            super().__init__()
    vis = scene(); logs = []
    vis.log = lambda m, l="info": logs.append((l, m))
    vis.s["detect_model"] = "broken.pt"; vis.s["detect_segment"] = False
    saved = sys.modules.get("ultralytics")
    sys.modules["ultralytics"] = types.SimpleNamespace(YOLOWorld=Model)
    _Model.BOXES = [(box_at(vis, 200, 0), 0.6, 0)]
    vis.prompts = ["pen"]; vis.detect_on = True; vis.running = True
    t = threading.Thread(target=vis._detect_loop, daemon=True); t.start()
    try:
        time.sleep(0.4)
        assert loaded == ["broken.pt", V.Vision.FALLBACK_MODEL] and vis.dets, (loaded, vis.dets)
        assert any(l == "warn" and "unavailable" in m for l, m in logs), logs
        vis.s["detect_model"] = "other.pt"; time.sleep(0.4)
        assert loaded[-1] == "other.pt" and vis.dets, loaded
    finally:
        vis.running = False; t.join(2)
        if saved is None: sys.modules.pop("ultralytics", None)
        else: sys.modules["ultralytics"] = saved


class _Yoloe(_Model):
    """Stands in for YOLOE: takes its classes as text embeddings, which its inner model makes with the
    text encoder it was handed in clip_model (with cache_clip_model, else it would build its own)."""
    loaded = []
    def __init__(self, path, *a, **k):
        super().__init__(); _Yoloe.loaded.append(path)
        outer = self
        class Inner:
            text_model = "mobileclip2:b"; clip_model = None
            def get_text_pe(self, names, cache_clip_model=False):
                assert cache_clip_model and self.clip_model is not None, "would build (and download) its own encoder"
                outer.encoded = list(names); return ("pe", tuple(names))
        self.model = Inner()
    def set_classes(self, names, embeddings=None):
        assert embeddings == ("pe", tuple(names)), embeddings
        super().set_classes(names)


def run_with(modules, vis, secs=0.4):
    saved = {k: sys.modules.get(k) for k in modules}
    sys.modules.update(modules)
    vis.detect_on = True; vis.running = True
    t = threading.Thread(target=vis._detect_loop, daemon=True); t.start()
    try: time.sleep(secs)
    finally:
        vis.running = False; t.join(2)
        for k, v in saved.items():
            if v is None: sys.modules.pop(k, None)
            else: sys.modules[k] = v


def test_a_yoloe_model_loads_its_text_encoder_from_weights_once():
    import tempfile
    from pathlib import Path
    encoders, fetched = [], []
    def fetch(path): fetched.append(path); return path
    class Encoder:
        def __init__(self, device, weight): encoders.append(weight)
    with tempfile.TemporaryDirectory() as d:
        vis = scene(); vis.here = Path(d)
        vis.s["detect_model"] = "yoloe-26m-seg.pt"; vis.s["detect_segment"] = False
        _Yoloe.loaded = []; _Model.BOXES = [(box_at(vis, 200, 0), 0.6, 0)]
        vis.prompts = ["battery"]
        run_with({"ultralytics": types.SimpleNamespace(YOLOE=_Yoloe, YOLOWorld=_Model),
                  "ultralytics.nn.text_model": types.SimpleNamespace(MobileCLIPTS=Encoder),
                  "ultralytics.utils.downloads": types.SimpleNamespace(attempt_download_asset=fetch)}, vis)
        want = str(Path(d) / "weights" / "mobileclip2_b.ts")
        assert _Yoloe.loaded == [str(Path(d) / "weights" / "yoloe-26m-seg.pt")], _Yoloe.loaded
        assert fetched == [want] and encoders == [want], (fetched, encoders)
        assert vis.dets and vis.dets[0]["name"] == "battery", vis.dets


def test_yolo_world_keeps_taking_plain_names_after_a_new_prompt():
    class World(_Model):
        def __init__(self, *a, **k):
            super().__init__(); self.model = types.SimpleNamespace(clip_model=None)
        def set_classes(self, names):     # like YOLOWorld: no embeddings, and it caches its own CLIP
            super().set_classes(names); self.model.clip_model = object()
    vis = scene(); vis.s["detect_segment"] = False
    _Model.BOXES = [(box_at(vis, 200, 0), 0.6, 0)]
    vis.prompts = ["pen"]
    def change(): time.sleep(0.2); vis.prompts = ["cup"]
    threading.Thread(target=change, daemon=True).start()
    run_with({"ultralytics": types.SimpleNamespace(YOLOE=_Yoloe, YOLOWorld=World)}, vis, secs=0.5)
    assert vis.detect_on and vis.dets and vis.dets[0]["name"] == "cup", (vis.detect_on, vis.dets)


def test_a_yoloe_model_that_cant_load_falls_back_to_yolo_world():
    class Broken(_Yoloe):
        def __init__(self, path, *a, **k): raise RuntimeError("no network")
    vis = scene(); logs = []
    vis.log = lambda m, l="info": logs.append((l, m))
    vis.s["detect_model"] = "yoloe-26m-seg.pt"; vis.s["detect_segment"] = False
    _Model.BOXES = [(box_at(vis, 200, 0), 0.6, 0)]
    vis.prompts = ["pen"]
    run_with({"ultralytics": types.SimpleNamespace(YOLOE=Broken, YOLOWorld=_Model)}, vis)
    assert vis.dets and vis.dets[0]["name"] == "pen", vis.dets
    assert any(l == "warn" and "unavailable" in m for l, m in logs), logs


def main():
    tests =[(n, f) for n, f in sorted(globals().items()) if n.startswith("test_") and callable(f)]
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
