"""Offline detection tests - no camera, no model, no arm required.

Run with:  python test_detect.py        (or: pytest test_detect.py)

These check what vision.py does with the boxes YOLO-World returns.
"""
import sys, threading, time, types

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
    """Just what _why_not and best_target read."""
    _why_not = V.Vision._why_not
    best_target = V.Vision.best_target

    def __init__(self, conf=0.25, reach=lambda x, y: x < 300):
        self.s = {"detect_conf": conf}; self.can_pick = reach
        self.detect_on = True; self.dets = []; self.track = [(1.0, 2.0)]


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


def test_the_target_skips_what_cant_be_picked():
    v = _Vis()
    v.dets = [dict(det(350, conf=0.9), why="reach"), dict(det(120, conf=0.6), why=None)]
    b = v.best_target()
    assert b and b["conf"] == 0.6, b
    v.dets = [dict(det(350, conf=0.9), why="reach")]
    assert v.best_target() is None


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
    sys.modules["ultralytics"] = types.SimpleNamespace(YOLOWorld=_Model)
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
