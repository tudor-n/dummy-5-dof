"""Offline tests for saving vision.json - no camera or arm needed.

Run with:  python test_vision_store.py        (or: pytest test_vision_store.py)
"""
import json, os, tempfile, threading
from pathlib import Path

import vision
from vision import Vision

CARTESIAN = {"note": "hand-measured", "datum_mm": 33.2, "along_mm": {"0": 101.0}}


def fresh(d):
    return Vision(d, 0, lambda *a, **k: None)


def write(d, data):
    (Path(d) / "vision.json").write_text(json.dumps(data))


def read(d):
    return json.loads((Path(d) / "vision.json").read_text())


def test_save_keeps_a_section_it_does_not_know():
    with tempfile.TemporaryDirectory() as d:
        write(d, {"markers": {"0": [1, 2, 3]}, "settings": {"hover": 120.0}, "cartesian": CARTESIAN})
        v = fresh(d); v.set_setting("hover", 100.0)
        out = read(d)
        assert out["cartesian"] == CARTESIAN, out.keys()
        assert out["settings"]["hover"] == 100.0


def test_save_keeps_a_setting_it_does_not_know():
    with tempfile.TemporaryDirectory() as d:
        write(d, {"settings": {"hover": 120.0, "some_future_setting": 7}})
        fresh(d).save()
        assert read(d)["settings"]["some_future_setting"] == 7


def test_known_sections_are_still_rewritten():
    with tempfile.TemporaryDirectory() as d:
        write(d, {"markers": {"0": [1, 2, 3]}, "measured": False})
        v = fresh(d); v.measured = True; v.save()
        assert read(d)["measured"] is True


def test_save_leaves_no_temporary_file():
    with tempfile.TemporaryDirectory() as d:
        write(d, {})
        fresh(d).save()
        assert sorted(p.name for p in Path(d).iterdir()) == ["vision.json"]


def test_no_file_saves_without_extras():
    with tempfile.TemporaryDirectory() as d:
        fresh(d).save()
        assert set(read(d)) == set(Vision.KNOWN)


def test_two_threads_saving_at_once_both_succeed():
    """The auto-exposure thread and the server may save at the same moment. Here a second thread
    saves between the first one's write and its rename: with one shared temporary name, that
    rename found the file already gone (FileNotFoundError)."""
    with tempfile.TemporaryDirectory() as d:
        write(d, {"settings": {"hover": 120.0}})
        a, b = fresh(d), fresh(d)
        real, errs = os.replace, []
        def other():
            try: b.set_setting("hover", 90.0)
            except Exception as e: errs.append(e)
        def replace(src, dst):
            if not errs and threading.current_thread() is threading.main_thread() and not getattr(replace, "done", False):
                replace.done = True
                t = threading.Thread(target=other); t.start(); t.join()
            return real(src, dst)
        vision.os.replace = replace
        try: a.set_setting("hover", 100.0)
        finally: vision.os.replace = real
        assert not errs, errs
        assert read(d)["settings"]["hover"] == 100.0           # the last rename wins, whole
        assert sorted(p.name for p in Path(d).iterdir()) == ["vision.json"]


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
