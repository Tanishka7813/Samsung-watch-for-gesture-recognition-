"""Drift check of the forearm velocity estimate on the real calibration recordings (data/calibration/sessions, read-only).

    .venv\\Scripts\\python control\\analysis\\velocity_check.py

Each saved calibration session is replayed through Steps 1-3; its own RIGHT and FORWARD repetitions (recomputed,
nothing saved) give C, so sessions recorded before the four-direction protocol count too.
The estimate runs with each drift correction switched on/off. Per variant, on the horizontal speed |(v_right, v_forward)|:
    hold_max   max over the 5 s hold-still (NEUTRAL), m/s (true value 0)
    stop_med   on the last MOVING frame before each STILL, m/s: what is left when the hand has stopped (true ~0)
    sign_ok    RIGHT / FORWARD / SLOW / FAST repetitions whose outward push points the expected way (+right or
               +forward): v where |v| first reaches half its maximum in the first 1 s of the movement
    peak_med   median outward peak speed, m/s, against the calibration's offline de-drifted peak
    back/out   median ratio of the return-stroke peak to the outward peak along the expected axis, within the step
"""
import glob, json, os, statistics, sys

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
from control import calibration as cal  # noqa: E402
from control.velocity import Velocity  # noqa: E402

VARIANTS = {"plain integration": dict(tau_move=None, tau_quiet=None, zupt=False),
            "rest reset only": dict(tau_move=None, tau_quiet=None),
            "rest reset + fixed leak 1 s": dict(tau_move=1.0, tau_quiet=1.0),
            "rest reset + gyro-gated leak (chosen)": dict(),
            "gyro-gated leak, tau_move 1 s": dict(tau_move=1.0),
            "gyro-gated leak, w_quiet 0.1": dict(w_quiet=0.1),
            "gyro-gated leak, w_quiet 0.25": dict(w_quiet=0.25)}
EXPECT = {"RIGHT": 0, "SLOW": 0, "FAST": 0, "FORWARD": 1}


def run(samples, C, kw):
    est = Velocity(C, **kw)
    return np.array([est.update(x.dt, x.gap, x.still, x.lin, x.q, x.gyro) for x in samples])[:, :2]


def sessions(root):
    for d in sorted(glob.glob(os.path.join(root, "*"))):
        try:
            info, samples = cal.replay_session(d)
            if info.get("mode") == "calibrate":
                C = cal.body_frame(cal.axis(samples, "RIGHT")[0], cal.axis(samples, "FORWARD")[0])
                yield os.path.basename(d), samples, C.tolist()
        except (OSError, ValueError, KeyError, TypeError, cal.CalibrationError):  # TypeError: interrupted, never started
            continue


def score(samples, v):
    sp = np.linalg.norm(v, axis=1)
    r = {"rest": [s for s, x in zip(sp, samples) if x.step == "NEUTRAL"],
         "stop": [sp[i] for i in range(len(samples) - 1) if not samples[i].still and samples[i + 1].still],
         "sign": [], "peak": [], "ratio": []}
    for name, axis in EXPECT.items():
        for rep in sorted({x.rep for x in samples if x.step == name}):
            idx = [i for i, x in enumerate(samples) if x.step == name and x.rep == rep and not x.still]
            if len(idx) < cal.MIN_MOVING:
                continue
            w = [i for i in idx if samples[i].t - samples[idx[0]].t < 1.0]
            j = next(i for i in w if sp[i] >= 0.5 * max(sp[w]))
            r["sign"].append(bool(v[j, axis] > 0))
            out, back = max(v[idx, axis].max(), 1e-9), max(-v[idx, axis].min(), 0.0)
            r["peak"].append(out)
            r["ratio"].append(back / out)
    return r


def check(root=os.path.join(cal.CAL_DIR, "sessions")):
    res = {k: {"rest": [], "stop": [], "sign": [], "peak": [], "ratio": []} for k in VARIANTS}
    cal_peaks, used = [], []
    for name, samples, C in sessions(root):
        used.append(name)
        for n in EXPECT:
            for q0, xs in cal._reps(samples, n).values():
                m, _ = cal._movement(xs, q0)
                if m is not None:
                    cal_peaks.append(cal._peak_speed(*m))
        for k, kw in VARIANTS.items():
            for key, vals in score(samples, run(samples, C, kw)).items():
                res[k][key] += vals
    out = {"sessions": used, "calibration_peak_median_m_s": round(statistics.median(cal_peaks), 3)}
    for k, r in res.items():
        out[k] = {"hold_max": round(max(r["rest"]), 3), "stop_med": round(statistics.median(r["stop"]), 3),
                  "sign_ok": f"{sum(r['sign'])}/{len(r['sign'])}", "peak_med": round(statistics.median(r["peak"]), 3),
                  "back/out": round(statistics.median(r["ratio"]), 2)}
    return out


if __name__ == "__main__":
    print(json.dumps(check(), indent=1))
