"""Offline tests for /frame.jpg?raw=1 - the camera frame without the drawings, for Appy's
presence (it checks whether Tudor is at the workbench) - and /frame.jpg?raw=1&full=1, the
same at the camera's full size (Appy reads the whiteboard from it). No camera or arm needed.

Run with:  python test_frame_raw.py        (or: pytest test_frame_raw.py)
"""
import asyncio, types

import cv2, numpy as np

import server as sv
from vision import Vision


def fake_vision(frame, annot=None):
    v = object.__new__(Vision)          # no camera: only what the JPEG helpers read
    v.frame, v.annot, v.seq = frame, annot, 1
    v.jpg = None if annot is None else cv2.imencode(".jpg", annot)[1].tobytes()
    v.small = v.small_key = None
    v.raw = v.raw_key = None
    v.full = v.full_key = None
    return v


def plain(h=1080, w=1920):
    f = np.zeros((h, w, 3), np.uint8)
    f[:, : w // 2] = (40, 120, 200)       # left half one colour, right half black
    return f


def test_raw_jpg_is_the_plain_frame_scaled_to_640():
    frame = plain()
    annot = frame.copy(); cv2.rectangle(annot, (0, 0), (1919, 1079), (0, 255, 0), 80)
    v = fake_vision(frame, annot)
    img = cv2.imdecode(np.frombuffer(v.raw_jpg(), np.uint8), cv2.IMREAD_COLOR)
    assert img.shape == (360, 640, 3), img.shape
    assert abs(int(img[180, 100, 2]) - 200) < 12, img[180, 100]     # the frame's colour...
    assert int(img[5, 320].max()) < 30, img[5, 320]                 # ...and no green border


def test_raw_jpg_is_cached_per_frame():
    v = fake_vision(plain())
    first = v.raw_jpg()
    assert v.raw_jpg() is first
    v.frame = plain(); v.seq = 2
    assert v.raw_jpg() is not first


def test_no_frame_yet_is_none():
    assert fake_vision(None).raw_jpg() is None


def test_full_jpg_is_the_plain_frame_at_full_size():
    frame = plain()
    annot = frame.copy(); cv2.rectangle(annot, (0, 0), (1919, 1079), (0, 255, 0), 80)
    v = fake_vision(frame, annot)
    img = cv2.imdecode(np.frombuffer(v.full_jpg(), np.uint8), cv2.IMREAD_COLOR)
    assert img.shape == frame.shape, img.shape
    assert abs(int(img[540, 300, 2]) - 200) < 8, img[540, 300]      # the frame's colour...
    assert int(img[10, 960].max()) < 30, img[10, 960]               # ...and no green border
    assert int(img[10, 1600].max()) < 30, img[10, 1600]


def test_full_jpg_is_cached_per_frame_and_apart_from_the_small_one():
    v = fake_vision(plain())
    first = v.full_jpg()
    small = v.raw_jpg()                       # Appy polls both: neither may push the other out
    assert v.full_jpg() is first and v.raw_jpg() is small
    v.frame = plain(); v.seq = 2
    assert v.full_jpg() is not first


def test_no_frame_yet_is_none_at_full_size_too():
    assert fake_vision(None).full_jpg() is None


def call_frame(query):
    req = types.SimpleNamespace(query=query)
    return asyncio.run(sv.frame(req))


def test_the_endpoint_serves_raw_on_request_and_the_overlay_otherwise():
    frame = plain(); annot = frame.copy(); annot[:] = (0, 255, 0)
    old = sv.V
    try:
        sv.V = fake_vision(frame, annot)
        raw = call_frame({"raw": "1"})
        assert raw.status == 200 and raw.body == sv.V.raw_jpg()
        assert call_frame({}).body == sv.V.jpg                      # unchanged without raw
        sv.V = fake_vision(None)
        assert call_frame({"raw": "1"}).status == 503
    finally:
        sv.V = old


def test_the_endpoint_serves_the_full_size_plain_frame_on_request():
    frame = plain(); annot = frame.copy(); annot[:] = (0, 255, 0)
    old = sv.V
    try:
        sv.V = fake_vision(frame, annot)
        full = call_frame({"raw": "1", "full": "1"})
        assert full.status == 200 and full.body == sv.V.full_jpg()
        assert full.content_type == "image/jpeg" and full.headers["Cache-Control"] == "no-store"
        img = cv2.imdecode(np.frombuffer(full.body, np.uint8), cv2.IMREAD_COLOR)
        assert img.shape == frame.shape, img.shape
        assert call_frame({"raw": "1"}).body == sv.V.raw_jpg()      # still 640 without full
        assert call_frame({"full": "1"}).body == sv.V.jpg           # full alone changes nothing
        sv.V = fake_vision(None)
        none = call_frame({"raw": "1", "full": "1"})
        assert none.status == 503 and none.text == "no frame"
        sv.V = None
        assert call_frame({"raw": "1", "full": "1"}).status == 503
    finally:
        sv.V = old


def main():
    tests = [(n, f) for n, f in globals().items() if n.startswith("test_") and callable(f)]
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
