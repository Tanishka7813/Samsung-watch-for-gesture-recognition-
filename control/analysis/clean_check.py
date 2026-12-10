"""Hybrid control - Step 2 check: run the Cleaner over the real hybrid recordings (data/control_runs, read-only).

    .venv\\Scripts\\python control\\analysis\\clean_check.py

Each run is cleaned as one continuous stream (as live), then every frame is given the label of the event span
its laptop time falls in. Per label: % of frames STILL, median/p95 strength, p95 of the tap path and of the
low-passed acceleration change (shows whether taps survive). Also the gyro bias learnt by the end of each run.
"""
import bisect, csv, glob, json, os, statistics, sys

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
from control.stream import replay_frames  # noqa: E402
from control.clean import Cleaner, _norm  # noqa: E402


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
        c, per = Cleaner(), {}
        for f in replay_frames(os.path.join(d, "raw.csv")):
            r = c.update(f)
            i = bisect.bisect_right(starts, f.laptop_ns) - 1
            if f.laptop_ns and i >= 0 and f.laptop_ns < int(ev[i]["end_laptop_ns"]):
                p = per.setdefault(ev[i]["label"], {"still": [], "s": [], "tap": [], "dlp": []})
                p["still"].append(r.still)
                p["s"].append(r.strength)
                p["tap"].append(r.tap)
                p["dlp"].append(abs(_norm(r.acc_lp) - _norm(c.g)))
        out[os.path.basename(d)] = {
            "gyro_bias": [round(b, 4) for b in c.bias],
            "labels": {k: {"still_pct": round(100 * sum(p["still"]) / len(p["still"]), 1),
                           "strength_median": round(statistics.median(p["s"]), 2),
                           "strength_p95": round(p95(p["s"]), 2),
                           "tap_p95": round(p95(p["tap"]), 2),
                           "lowpass_dev_p95": round(p95(p["dlp"]), 2)} for k, p in per.items()}}
    return out


if __name__ == "__main__":
    print(json.dumps(check(), indent=1))
