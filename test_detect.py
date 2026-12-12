"""Offline detection tests - no camera, no model, no arm required.

Run with:  python test_detect.py        (or: pytest test_detect.py)

These check what vision.py does with the boxes YOLO-World returns.
"""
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
