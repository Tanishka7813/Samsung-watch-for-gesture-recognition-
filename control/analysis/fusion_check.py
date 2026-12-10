"""Hybrid control - Step 3 check on the real hybrid recordings (data/control_runs, read-only).

    .venv\\Scripts\\python control\\analysis\\fusion_check.py

1. Fake acceleration at the end of each movement: |lin| on the last MOVING frame before STILL (the hand has
   stopped, true movement acceleration ~0), Step 2 (gravity frozen) vs Step 3 (fusion).
2. Preview only (no direction detection): for each movement, the room-frame horizontal direction of the first
   push (largest horizontal |lin_room| in the first 0.4 s); per label the circular mean angle and its consistency
   R (1 = always the same direction, 0 = random).
"""
import bisect, csv, glob, json, math, os, statistics, sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
from control.stream import replay_frames  # noqa: E402
from control.clean import Cleaner, _norm  # noqa: E402
from control.fusion import Fusion  # noqa: E402


def p95(x):
    return sorted(x)[int(0.95 * (len(x) - 1))] if x else float("nan")


def check(root=os.path.join(REPO, "data", "control_runs")):
    out = {}
    for d in sorted(glob.glob(os.path.join(root, "run_*"))):
        try:
            info = json.load(open(os.path.join(d, "info.json")))
            ev = list(csv.DictReader(open(os.path.join(d, "events.csv"))))
        except (OSError, ValueError):
            continue
        if info.get("simulated") or not ev:
            continue
        starts = [int(e["start_laptop_ns"]) for e in ev]
        c, fu = Cleaner(), Fusion()
        end2, end3, pushes, prev, ep = [], [], {}, None, None
        for f in replay_frames(os.path.join(d, "raw.csv")):
            r = c.update(f)
            u = fu.update(f, r)
            i = bisect.bisect_right(starts, f.laptop_ns) - 1
            label = ev[i]["label"] if i >= 0 and f.laptop_ns < int(ev[i]["end_laptop_ns"]) else None
            if r.still and prev is not None and not prev[0].still:  # movement just ended
                end2.append(_norm(prev[0].lin))
                end3.append(_norm(prev[1].lin))
            if not r.still and (prev is None or prev[0].still):
                ep = {"label": label, "t0": f.t_ns, "best": (0.0, 0.0)}
            if ep and not r.still and f.t_ns - ep["t0"] < 0.4e9:
                h = math.hypot(u.lin_room[0], u.lin_room[1])
                if h > ep["best"][0]:
                    ep["best"] = (h, math.atan2(u.lin_room[1], u.lin_room[0]))
            if ep and r.still:
                if ep["label"] and ep["best"][0] > 0.5:
                    pushes.setdefault(ep["label"], []).append(ep["best"][1])
                ep = None
            prev = (r, u)
        dirs = {}
        for lab, angs in pushes.items():
            sx, sy = sum(math.cos(a) for a in angs), sum(math.sin(a) for a in angs)
            dirs[lab] = {"n": len(angs), "mean_deg": round(math.degrees(math.atan2(sy, sx))),
                         "consistency_R": round(math.hypot(sx, sy) / len(angs), 2)}
        out[os.path.basename(d)] = {
            "movement_end_fake_acc": {"n": len(end2),
                                      "step2_median": round(statistics.median(end2), 2), "step2_p95": round(p95(end2), 2),
                                      "step3_median": round(statistics.median(end3), 2), "step3_p95": round(p95(end3), 2)},
            "first_push_direction": dirs}
    return out


if __name__ == "__main__":
    print(json.dumps(check(), indent=1))
