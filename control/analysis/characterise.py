"""Hybrid control - Step 0: characterise the real watch signals (analysis only, read-only on data/).

    .venv\\Scripts\\python control\\analysis\\characterise.py              # hybrid recordings (control/record.py)
    .venv\\Scripts\\python control\\analysis\\characterise.py --phase3     # (old) ML collection recordings
    .venv\\Scripts\\python control\\analysis\\characterise.py --selftest   # checks of the maths on synthetic data

Default source: the hybrid approach's own recordings in data/control_runs/ (made with control/record.py), so the
hybrid approach does not depend on the ML data collection. --phase3 reads the ML collection's segment files instead
(read-only). Only REAL (non-simulated) recordings are used. Outputs:
    control/analysis/out/phase0_results.json   all numbers
    docs/img/hybrid/*.png                      plots used by docs/HYBRID_CONTROL.md

Uses numpy + matplotlib, which are already in the project environment (matplotlib depends on numpy).
"""
import csv, glob, json, os, sys

import numpy as np

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATA = os.path.join(REPO, "data", "participants")
RUNS = os.path.join(REPO, "data", "control_runs")
OUT = os.path.join(REPO, "control", "analysis", "out")
IMG = os.path.join(REPO, "docs", "img", "hybrid")
G = 9.80665
DIRS = ["FORWARD", "BACKWARD", "RIGHT", "LEFT", "FORWARD_RIGHT", "FORWARD_LEFT", "BACKWARD_RIGHT", "BACKWARD_LEFT",
        "DOUBLE_TAP"]  # every recorded gesture except REST (REST is analysed separately)


# --- loading ---------------------------------------------------------------------------------------------------
def real_sessions():
    for d in sorted(glob.glob(os.path.join(DATA, "P*", "session_*"))):
        try:
            info = json.load(open(os.path.join(d, "metadata", "session_metadata.json")))
            man = list(csv.DictReader(open(os.path.join(d, "metadata", "segment_manifest.csv"))))
        except (OSError, ValueError):
            continue
        if not info.get("simulated") and man:
            yield d, info, man


def control_runs(root=RUNS, include_simulated=False):
    """Segments from hybrid recordings: yields (run_name, label, t, acc, gyro) per labelled time span."""
    for d in sorted(glob.glob(os.path.join(root, "run_*"))):
        try:
            info = json.load(open(os.path.join(d, "info.json")))
            events = list(csv.DictReader(open(os.path.join(d, "events.csv"))))
        except (OSError, ValueError):
            continue
        if (info.get("simulated") and not include_simulated) or not events:
            continue
        rows = {}
        for r in csv.DictReader(open(os.path.join(d, "raw.csv"))):
            if r["laptop_ns"] != "0":  # before clock sync there is no laptop time to place the sample
                rows.setdefault((r["sensor"], int(r["timestamp_ns"])), (int(r["laptop_ns"]), r["x"], r["y"], r["z"]))
        for ev in events:
            s0, s1 = int(ev["start_laptop_ns"]), int(ev["end_laptop_ns"])
            acc, gyr = [], []
            for (sensor, t), (ln, x, y, z) in rows.items():
                if s0 <= ln < s1:
                    (acc if sensor == "acc" else gyr).append((t, float(x), float(y), float(z)))
            seg = _align(sorted(acc), sorted(gyr))
            if seg:
                yield os.path.basename(d), ev["label"], *seg


def _align(acc, gyr):
    if len(acc) < 10 or len(gyr) < 10:
        return None
    acc, gyr = np.array(acc), np.array(gyr)
    t0 = acc[0, 0]
    ta, tg = (acc[:, 0] - t0) / 1e9, (gyr[:, 0] - t0) / 1e9
    return ta, acc[:, 1:], np.column_stack([np.interp(ta, tg, gyr[:, k]) for k in (1, 2, 3)])


def load_segment(path):
    """-> t (s, from watch timestamps), acc (N,3), gyro (N,3) aligned on acc timestamps (gyro nearest)."""
    acc, gyr = [], []
    for r in csv.DictReader(open(path)):
        row = (int(r["timestamp_ns"]), float(r["x"]), float(r["y"]), float(r["z"]))
        (acc if r["sensor"] == "acc" else gyr).append(row)
    if len(acc) < 10 or len(gyr) < 10:
        return None
    acc, gyr = np.array(acc), np.array(gyr)
    t0 = acc[0, 0]
    ta, tg = (acc[:, 0] - t0) / 1e9, (gyr[:, 0] - t0) / 1e9
    g_on_a = np.column_stack([np.interp(ta, tg, gyr[:, k]) for k in (1, 2, 3)])
    return ta, acc[:, 1:], g_on_a


# --- maths (each checked in selftest) ----------------------------------------------------------------------------
def lowpass(x, dt, fc):
    """1st-order IIR low-pass y_k = a*y_(k-1) + (1-a)*x_k with a = exp(-2*pi*fc*dt), per column."""
    a = np.exp(-2 * np.pi * fc * dt)
    y = np.empty_like(x)
    y[0] = x[0]
    for k in range(1, len(x)):
        y[k] = a * y[k - 1] + (1 - a) * x[k]
    return y


def principal_axis(v):
    """Unit eigenvector of the largest eigenvalue of the covariance of v (N,3) and its share of variance."""
    c = np.cov((v - v.mean(0)).T)
    w, e = np.linalg.eigh(c)
    return e[:, -1] * np.sign(e[np.argmax(np.abs(e[:, -1])), -1]), w[-1] / w.sum()


def f95(x, dt):
    """Frequency below which 95 % of the (mean-removed) signal power lies."""
    p = np.abs(np.fft.rfft(x - x.mean())) ** 2
    f = np.fft.rfftfreq(len(x), dt)
    c = np.cumsum(p) / p.sum()
    return float(f[np.searchsorted(c, 0.95)])


def double_integrate(a, dt):
    v = np.cumsum(a * dt)
    return np.cumsum(v * dt)


# --- analysis ------------------------------------------------------------------------------------------------------
def analyse(source="control_runs"):
    os.makedirs(OUT, exist_ok=True)
    os.makedirs(IMG, exist_ok=True)
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    res = {"sessions": [], "rest": {}, "timing": {}, "directions": {}, "drift": {}, "spectrum": {}}
    segs = []  # (participant, session, label, kind, rep, quality, t, acc, gyro)
    if source == "control_runs":
        for run, label, t, a, g in control_runs():
            if run not in res["sessions"]:
                res["sessions"].append(run)
            segs.append(("-", run, label, "RUN", "", "OK", t, a, g))
    for d, info, man in (real_sessions() if source == "phase3" else ()):
        res["sessions"].append(f"{info['participant']}/{info['session']} ({info['protocol'].get('mode', 'blocks')})")
        for m in man:
            if m.get("kind", "BLOCK") in ("RESET", "RELAX"):
                continue
            s = load_segment(os.path.join(d, m["file"]))
            if s:
                segs.append((info["participant"], info["session"], m["label"], m.get("kind", "BLOCK"), m.get("rep", ""),
                             m["quality"], *s))
    assert segs, ("no real hybrid recordings in data/control_runs - record one with: python -m control.record"
                  if source == "control_runs" else "no real recordings found under data/participants")
    res["source"] = source

    # timing: sample interval from watch timestamps
    dts = np.concatenate([np.diff(s[6]) for s in segs])
    res["timing"] = {"median_dt_ms": round(float(np.median(dts)) * 1e3, 3), "rate_hz": round(1 / float(np.median(dts)), 2),
                     "p99_dt_ms": round(float(np.percentile(dts, 99)) * 1e3, 2),
                     "gaps_over_50ms": int((dts > 0.05).sum()), "samples": int(len(dts) + len(segs))}
    dt = float(np.median(dts))

    # rest: gravity, noise, gyro bias (REST segments)
    rest = [s for s in segs if s[2] == "REST"]
    if rest:
        acc = np.concatenate([s[7] for s in rest])
        gyr = np.concatenate([s[8] for s in rest])
        whole_gyro_sd = gyr.std(0)
        # sensor noise = the stillest 2 s inside REST (people rarely stay perfectly still for the whole span)
        w = min(len(acc), int(2 / dt))
        k = min(range(0, len(acc) - w + 1, max(1, w // 10)), key=lambda i: np.linalg.norm(gyr[i:i + w].std(0)))
        acc, gyr = acc[k:k + w], gyr[k:k + w]
        g = acc.mean(0)
        res["rest"] = {"segments": len(rest), "stillest_window_s": round(w * dt, 2),
                       "gyro_sd_whole_rest_span": np.round(whole_gyro_sd, 4).tolist(), "gravity_vector": np.round(g, 3).tolist(),
                       "gravity_norm": round(float(np.linalg.norm(g)), 3),
                       "watch_tilt_deg_from_flat": round(float(np.degrees(np.arccos(abs(g[2]) / np.linalg.norm(g)))), 1),
                       "acc_noise_sd": np.round(acc.std(0), 4).tolist(), "gyro_bias": np.round(gyr.mean(0), 4).tolist(),
                       "gyro_noise_sd": np.round(gyr.std(0), 4).tolist()}

    # per direction: gravity removed with a slow low-pass (0.3 Hz), then axis response and pulse size
    fig, axes = plt.subplots(len(DIRS), 2, figsize=(12, 2.0 * len(DIRS)), sharex=True)
    for i, lab in enumerate(DIRS):
        ss = [s for s in segs if s[2] == lab]
        if not ss:
            continue
        lin_all, gyr_all, peaks = [], [], []
        for s in ss:
            t, a, w = s[6], s[7], s[8]
            lin = a - lowpass(a, dt, 0.3)
            lin_all.append(lin)
            gyr_all.append(w)
            peaks.append(float(np.percentile(np.linalg.norm(lin, axis=1), 95)))
        lin, gyr = np.concatenate(lin_all), np.concatenate(gyr_all)
        ax_a, share_a = principal_axis(lin)
        ax_g, share_g = principal_axis(gyr)
        res["directions"][lab] = {
            "segments": len(ss), "seconds": round(len(lin) * dt, 1),
            "acc_rms_xyz": np.round(np.sqrt((lin ** 2).mean(0)), 3).tolist(),
            "gyro_rms_xyz": np.round(np.sqrt((gyr ** 2).mean(0)), 3).tolist(),
            "acc_principal_axis": np.round(ax_a, 3).tolist(), "acc_axis_variance_share": round(float(share_a), 2),
            "gyro_principal_axis": np.round(ax_g, 3).tolist(), "gyro_axis_variance_share": round(float(share_g), 2),
            "acc_p95_magnitude": round(float(np.median(peaks)), 2),
            "acc_f95_hz": round(float(np.median([f95(lin_all[0][:, k], dt) for k in range(3)])), 2)}
        t0, a0, w0 = ss[0][6], lin_all[0], gyr_all[0]
        n = min(len(t0), int(6 / dt))
        for k, c in enumerate("rgb"):
            axes[i, 0].plot(t0[:n], a0[:n, k], c, lw=0.8, label="xyz"[k])
            axes[i, 1].plot(t0[:n], w0[:n, k], c, lw=0.8, label="xyz"[k])
        axes[i, 0].set_ylabel(lab.replace("_", "+"), fontsize=8)
        axes[i, 0].grid(alpha=.3)
        axes[i, 1].grid(alpha=.3)
    axes[0, 0].set_title("linear acceleration (gravity removed, m/s²)")
    axes[0, 1].set_title("gyroscope (rad/s)")
    axes[0, 0].legend(fontsize=7, loc="upper right")
    axes[-1, 0].set_xlabel("s")
    axes[-1, 1].set_xlabel("s")
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "phase0_directions.png"), dpi=90)
    plt.close(fig)

    # axis-response heat map (which watch axis responds to which direction)
    labs = [l for l in DIRS if l in res["directions"]]
    if labs:
        m_acc = np.array([res["directions"][l]["acc_rms_xyz"] for l in labs])
        m_gyr = np.array([res["directions"][l]["gyro_rms_xyz"] for l in labs])
        fig, ax = plt.subplots(1, 2, figsize=(9, 4))
        for a_, mat, title in ((ax[0], m_acc, "acc RMS (m/s²)"), (ax[1], m_gyr, "gyro RMS (rad/s)")):
            im = a_.imshow(mat, cmap="viridis", aspect="auto")
            a_.set_xticks(range(3), ["x", "y", "z"])
            a_.set_yticks(range(len(labs)), [l.replace("_", "+") for l in labs], fontsize=8)
            a_.set_title(title)
            for (r, c), v in np.ndenumerate(mat):
                a_.text(c, r, f"{v:.2f}", ha="center", va="center", color="w", fontsize=7)
            fig.colorbar(im, ax=a_, fraction=0.046)
        fig.tight_layout()
        fig.savefig(os.path.join(IMG, "phase0_axis_response.png"), dpi=90)
        plt.close(fig)

    # drift: naive double integration of a REST segment (the hand is still, true position change = 0)
    if rest:
        t, a = rest[0][6], rest[0][7]
        z = a[:, 2]
        cases = {"perfect gravity removal (mean)": z - z.mean(),
                 "gravity removed with 1° tilt error": z - z.mean() + G * np.sin(np.radians(1)),
                 "gravity = 9.81 (no calibration)": z - G}
        fig, ax = plt.subplots(figsize=(7, 4))
        for name, az in cases.items():
            p = double_integrate(az, dt)
            ax.plot(t, p * 100, label=name)
            res["drift"][name] = {"position_error_cm_after_1s": round(float(abs(p[min(len(p) - 1, int(1 / dt))]) * 100), 2),
                                  f"position_error_cm_after_{t[-1]:.0f}s": round(float(abs(p[-1]) * 100), 1)}
        ax.set_xlabel("time (s)")
        ax.set_ylabel("integrated position error (cm)")
        ax.set_title("Hand at rest: double-integrated acceleration drifts")
        ax.grid(alpha=.3)
        ax.legend(fontsize=8)
        fig.tight_layout()
        fig.savefig(os.path.join(IMG, "phase0_drift.png"), dpi=90)
        plt.close(fig)
        # gyro angle drift if the bias is not removed
        w = rest[0][8]
        ang = np.degrees(np.cumsum(w * dt, axis=0))
        res["drift"]["gyro_angle_drift_deg_per_min_if_bias_not_removed"] = np.round(np.abs(ang[-1]) / t[-1] * 60, 2).tolist()

    # constant-velocity limitation, shown on a synthetic smooth reach (min-jerk profile, 30 cm in 1 s)
    tt = np.arange(0, 1.0, dt)
    s_ = tt / tt[-1]
    pos = 0.30 * (10 * s_ ** 3 - 15 * s_ ** 4 + 6 * s_ ** 5)
    vel = np.gradient(pos, dt)
    acc_ = np.gradient(vel, dt)
    fig, ax = plt.subplots(3, 1, figsize=(6, 5), sharex=True)
    for a_, y, lab in zip(ax, (pos * 100, vel * 100, acc_), ("position (cm)", "velocity (cm/s)", "acceleration (m/s²)")):
        a_.plot(tt, y)
        a_.set_ylabel(lab, fontsize=8)
        a_.grid(alpha=.3)
    ax[2].axhline(0, color="k", lw=0.6)
    ax[0].set_title("One smooth reach: acceleration is a push then a brake, ~0 at peak speed")
    ax[2].set_xlabel("s")
    fig.tight_layout()
    fig.savefig(os.path.join(IMG, "phase0_reach_profile.png"), dpi=90)
    plt.close(fig)
    res["reach_example"] = {"peak_velocity_cm_s": round(float(vel.max() * 100), 1),
                            "acc_at_peak_velocity_m_s2": round(float(abs(acc_[np.argmax(vel)])), 3),
                            "peak_acc_m_s2": round(float(abs(acc_).max()), 2)}

    with open(os.path.join(OUT, "phase0_results.json"), "w") as f:
        json.dump(res, f, indent=2)
    return res


# --- self-test -----------------------------------------------------------------------------------------------------
def selftest():
    dt = 0.01
    t = np.arange(0, 20, dt)
    # low-pass: a 0.05 Hz component passes, a 10 Hz component is strongly attenuated
    x = np.column_stack([np.sin(2 * np.pi * 0.05 * t), np.sin(2 * np.pi * 10 * t), np.ones_like(t)])
    y = lowpass(x, dt, 0.3)
    assert np.abs(y[1000:, 0] - x[1000:, 0]).max() < 0.2 and np.abs(y[1000:, 1]).max() < 0.05 and abs(y[-1, 2] - 1) < 1e-6
    # principal axis: data spread along (1,1,0)/sqrt2 is found
    rng = np.random.default_rng(0)
    v = np.outer(rng.normal(size=500), [1, 1, 0]) / np.sqrt(2) + rng.normal(scale=0.01, size=(500, 3))
    ax, share = principal_axis(v)
    assert abs(abs(ax @ np.array([1, 1, 0]) / np.sqrt(2)) - 1) < 1e-3 and share > 0.99
    # f95 of a 3 Hz sine is ~3 Hz
    assert abs(f95(np.sin(2 * np.pi * 3 * t), dt) - 3) < 0.1
    # double integration of a constant bias b gives b*t^2/2
    p = double_integrate(np.full(100, 0.17), dt)
    assert abs(p[-1] - 0.17 * 1.0 ** 2 / 2) < 0.01
    print("characterise selftest OK")


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        selftest()
    else:
        print(json.dumps(analyse("phase3" if "--phase3" in sys.argv else "control_runs"), indent=2))
