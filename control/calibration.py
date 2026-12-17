"""Hybrid control - Step 4: personal calibration (about 1 minute per participant). Nothing here moves the cursor.

    .venv\\Scripts\\python -m control.calibration --participant P001                 # calibrate (live, Watch IP: last used)
    .venv\\Scripts\\python -m control.calibration --participant P001 --watch 192.168.0.108
    .venv\\Scripts\\python -m control.calibration --participant P001 --verify        # check directions with the saved profile
    .venv\\Scripts\\python -m control.calibration --compare P001                     # current vs previous profile (axis angles)
    .venv\\Scripts\\python -m control.calibration --add-directions P001_20261211_112557 --participant P002
                                                                    # record only LEFT x3 + BACKWARD x3 (35 s) and merge them
                                                                    # with that older RIGHT/FORWARD/SLOW/FAST session -> new profile P002
    .venv\\Scripts\\python -m control.calibration --replay-session data\\calibration\\sessions\\P001_...  # recompute, no save
    .venv\\Scripts\\python -m control.calibration --replay-run data\\control_runs\\run_...   # Step 0 run: neutral + axes only

Session (cues in a small window, timed by the watch clock):
    NEUTRAL 5 s still     -> g0, gyro bias, noise sigma, thresholds T = k*sigma
    RIGHT, LEFT, FORWARD, BACKWARD x3 -> PCA axis of movement acceleration per pair (RIGHT/LEFT, FORWARD/BACKWARD), its
                          sign from the outward pushes (LEFT and BACKWARD must push the opposite way) -> r, f ->
                          Gram-Schmidt -> up = r x f -> C (watch -> body); per direction the outward peak speed
                          (cursor: RIGHT/LEFT = right/left, FORWARD = UP, BACKWARD = DOWN)
    SLOW x3, FAST x3      -> peak speed per movement -> P20, P80 (personal speed scale)
Uses the Step 1-3 pipeline unchanged (LiveSource / replay_frames, Cleaner, Fusion). Profiles: data/calibration/P00x.json
(git-ignored, older ones in history/), raw sessions in data/calibration/sessions/. Maths: docs/HYBRID_CONTROL.md, Step 4.
Uses UDP port 5005 like the other apps, so run one at a time.
"""
import argparse, csv, json, math, os, re, sys, threading, time
from collections import namedtuple

import numpy as np

from control.clean import Cleaner, Biquad, G
from control.fusion import Fusion, rotate
from control.stream import REPO, replay_frames
from control.velocity import Velocity

CAL_DIR = os.path.join(REPO, "data", "calibration")
VERSION = 2  # 2: four directions (version 1 profiles must be recalibrated)
PID_RE = re.compile(r"^P\d{3}$")

K_SIGMA = 4.0                            # T = k*sigma (Step 0: ~4 sigma)
ACC_T_RANGE, GYRO_T_RANGE = (0.15, 0.6), (0.05, 0.2)  # m/s², rad/s: safe limits for the personal thresholds
NEUTRAL_MIN_S = 4.0                      # of the 5 s hold-still
NEUTRAL_WIN_S = 3.0                      # statistics from its stillest 3 s (the hand often settles in the first second)
STILL_MAX_ACC, STILL_MAX_GYRO = 0.3, 0.1  # |sigma| of the filtered signals above this during NEUTRAL = the hand moved
GRAVITY_TOL = 0.5                        # m/s², | |g0| - 9.81 | allowed
MIN_MOVING = 20                          # MOVING frames (0.2 s) for a repetition to count
MIN_REPS = 2                             # of 3 per direction
FIRST_PUSH_S = 1.0                       # the outward push is looked for in the first second of a movement
LINEARITY_MIN = 2.0                      # lambda1 / lambda2: the movement must follow one clear line
REP_SPREAD_MAX = 25.0                    # deg, each repetition's axis vs the combined axis
RF_ANGLE = (60.0, 120.0)                 # deg, raw angle between r and f
UP_GRAVITY_MAX = 45.0                    # deg, up = r x f vs measured gravity
PEAK_RANGE = (0.05, 3.0)                 # m/s, plausible peak forearm speed
MIN_PEAKS = 4                            # of 6 (SLOW + FAST)
FAST_SLOW_RATIO = 1.5                    # P80 >= 1.5 * P20

STILL_NEEDED_S = 0.5                     # a rest step ends only after the hand has been STILL this long...
WAIT_MAX_S = 5.0                         # ...or this long past its nominal time
NEUTRAL_EXTRA_S = 10.0                   # hold-still runs on (max this long) until its last 3 s were STILL
DIRS = {"RIGHT": 0.0, "FORWARD": 90.0, "LEFT": 180.0, "BACKWARD": -90.0}  # expected body heading, deg from body-right
CURSOR = {"RIGHT": "RIGHT", "LEFT": "LEFT", "FORWARD": "UP", "BACKWARD": "DOWN"}  # confirmed by the person 2026-12-11
AXIS = {"RIGHT": (0, 1), "LEFT": (0, -1), "FORWARD": (1, 1), "BACKWARD": (1, -1)}  # (body axis, sign): 0 right, 1 forward


CAL_STEPS = ([("PREP", 0, 2.5), ("NEUTRAL", 0, 5.0)]
             + [s for d in DIRS for r in range(3) for s in (("REST", r, 1.5), (d, r, 3.0))]
             + [s for r in range(3) for s in (("REST", r, 1.5), ("SLOW", r, 3.5))]
             + [s for r in range(3) for s in (("REST", r, 1.5), ("FAST", r, 2.0))])          # 87 s
ADD_STEPS = ([("PREP", 0, 2.5), ("NEUTRAL", 0, 5.0)]
             + [s for d in ("LEFT", "BACKWARD") for r in range(3) for s in (("REST", r, 1.5), (d, r, 3.0))])  # 35 s
STRAP_MAX_DEG = 10.0                     # deg, resting gravity in the watch frame: added session vs base session
VERIFY_STEPS = [("PREP", 0, 2.0)] + [s for d in DIRS for s in (("REST", 0, 1.5), (d, 0, 2.5))]

# one processed frame: step label, repetition, seconds since start, Frame dt/gap, Step 2 STILL, raw acc/gyro,
# Step 3 lin (watch frame, gravity removed) and orientation q (watch -> room)
Sample = namedtuple("Sample", "step rep t dt gap still acc gyro lin q")


class CalibrationError(Exception):
    pass


class Session:
    """Labels each frame with the protocol step it falls in, by watch time. GUI-free (live, replay and tests).

    PREP and REST steps last their nominal time and then wait (at most WAIT_MAX_S more) until the hand has been STILL
    for STILL_NEEDED_S, so every movement cue starts from rest and nobody is rushed into the next move. The hold-still
    runs on the same way until its last 3 s were STILL, so a fidget restarts the count instead of failing the session."""

    def __init__(self, steps=CAL_STEPS, starts=None):
        self.steps = steps
        self.starts = [0.0]        # when each step began (s since t0); replay passes the logged ones
        self.fixed = starts        # replay: reproduce the live step boundaries exactly
        self.cleaner, self.fusion = Cleaner(), Fusion()
        self.lock = threading.Lock()
        self.samples, self.i = [], 0
        self.armed = self.done = self.aborted = False
        self.t0 = None             # watch time of the first frame after arm()
        self.el = self.start = 0.0  # seconds since t0; start of the current step
        self.still = False         # Step 2 STILL / MOVING, for the window's light
        self.still_for = 0.0
        self.last_frame = None     # time.monotonic() of the last frame (stream-loss check)

    def arm(self):
        self.armed = True

    def abort(self):
        self.aborted = self.done = True

    def _step_over(self):
        if self.fixed is not None:
            return self.i + 1 < len(self.fixed) and self.el >= self.fixed[self.i + 1]
        name, _, dur = self.steps[self.i]
        t = self.el - self.start
        if name in ("PREP", "REST"):
            return t >= dur and (self.still_for >= STILL_NEEDED_S or t >= dur + WAIT_MAX_S)
        if name == "NEUTRAL":  # extended until the last 3 s were STILL (at most NEUTRAL_EXTRA_S more)
            return t >= dur and (self.still_for >= NEUTRAL_WIN_S or t >= dur + NEUTRAL_EXTRA_S)
        return t >= dur

    def waiting(self):
        """True while a rest / hold-still step is over but waits for the hand to be still."""
        return self.steps[self.i][0] in ("PREP", "REST", "NEUTRAL") and self.el - self.start >= self.steps[self.i][2]

    def on_frame(self, f):
        with self.lock:
            self.last_frame = time.monotonic()
            c = self.cleaner.update(f)  # always, so the filters and fusion are settled when the session starts
            u = self.fusion.update(f, c)
            self.still = c.still
            self.still_for = self.still_for + f.dt if c.still else 0.0
            if not self.armed or self.done:
                return
            if self.t0 is None:
                self.t0 = f.t_ns
            self.el = (f.t_ns - self.t0) / 1e9
            while self.i < len(self.steps) and self._step_over():
                self.i += 1
                self.start = self.el
                self.starts.append(self.el)
                if self.i >= len(self.steps):
                    self.done = True
                    return
            name, rep, _ = self.steps[self.i]
            self.samples.append(Sample(name, rep, self.el, f.dt, f.gap, c.still, f.acc, f.gyro, u.lin, self.fusion.q))

    def state(self):
        """(step index, name, rep, seconds into the step) or None before the start / after the end."""
        with self.lock:
            if self.t0 is None or self.done:
                return None
            name, rep, _ = self.steps[self.i]
            return self.i, name, rep, self.el - self.start


# ---------------------------------------------------------------- maths

def _unit(v):
    return v / (np.linalg.norm(v) or 1.0)


def _ang(a, b):
    return math.degrees(math.acos(float(np.clip(np.dot(_unit(a), _unit(b)), -1, 1))))


def _rt(q, v):
    return rotate((q[0], -q[1], -q[2], -q[3]), v)  # R(q)^T v: room -> watch


def neutral(samples):
    s = [x for x in samples if x.step == "NEUTRAL"]
    if not s or s[-1].t - s[0].t < NEUTRAL_MIN_S:
        raise CalibrationError(f"hold-still: only {s[-1].t - s[0].t if s else 0:.1f} s of data (need {NEUTRAL_MIN_S:.0f} s)")
    if any(x.gap for x in s[1:]):
        raise CalibrationError("hold-still: data dropped out (Wi-Fi gap) - please repeat")
    acc, gyr = np.array([x.acc for x in s]), np.array([x.gyro for x in s])
    la, lg = Biquad(), Biquad()  # the Step 2 movement filter: thresholds apply to filtered signals
    acc_lp, gyr_lp = np.array([la(v) for v in acc]), np.array([lg(v) for v in gyr])
    w = int(NEUTRAL_WIN_S * 100)
    k = min(range(0, len(s) - w + 1, 10), key=lambda k: np.linalg.norm(gyr_lp[k:k + w].std(0)))
    acc, gyr, acc_lp, gyr_lp = acc[k:k + w], gyr[k:k + w], acc_lp[k:k + w], gyr_lp[k:k + w]
    g0, bias = acc.mean(0), gyr.mean(0)
    sa, sg = acc_lp.std(0), gyr_lp.std(0)
    if np.linalg.norm(sg) > STILL_MAX_GYRO or np.linalg.norm(sa) > STILL_MAX_ACC:
        raise CalibrationError("hold-still: the hand moved - keep forearm and watch completely still and repeat")
    if abs(np.linalg.norm(g0) - G) > GRAVITY_TOL:
        raise CalibrationError(f"hold-still: |g| = {np.linalg.norm(g0):.2f} m/s², expected about {G} - check the watch")
    return {"g0": g0.tolist(), "gyro_bias": bias.tolist(), "sigma_acc": sa.tolist(), "sigma_gyro": sg.tolist(),
            "k": K_SIGMA, "acc_move": float(np.clip(K_SIGMA * np.linalg.norm(sa), *ACC_T_RANGE)),
            "gyro_move": float(np.clip(K_SIGMA * np.linalg.norm(sg), *GYRO_T_RANGE)), "duration_s": s[-1].t - s[0].t, "window_start_s": s[k].t - s[0].t}


def _reps(samples, name):
    """{rep: (q at rest just before it, [its samples])}"""
    out, q_rest = {}, None
    for x in samples:
        if x.step == name:
            out.setdefault(x.rep, (q_rest or x.q, []))[1].append(x)
        else:
            q_rest = x.q
    return out


def _movement(xs, q_rest):
    """((acceleration in the rest-pose watch frame, dt), note) from the movement onset to the last MOVING frame,
    or (None, reason). note is set when the hand was already moving at the cue: then its start (sign) is unknown.
    Expressed in the watch orientation at rest before the movement, so wrist turns during it don't smear the direction."""
    idx = [i for i, x in enumerate(xs) if not x.still]
    if len(idx) < MIN_MOVING:
        return None, "no movement detected"
    note, first = None, idx[0]
    if first == 0:  # still moving from before the cue: start at the first rest -> move onset, if there is one
        onset = next((i for i in range(1, len(xs)) if xs[i - 1].still and not xs[i].still), None)
        if onset is not None and idx[-1] + 1 - onset >= MIN_MOVING:
            first = onset
        else:
            note = "already moving at the cue (no clear start)"
    seg = xs[first: idx[-1] + 1]
    if any(x.gap for x in seg[1:]):
        return None, "data dropped out"
    return (np.array([_rt(q_rest, rotate(x.q, x.lin)) for x in seg]), np.array([x.dt for x in seg])), note


def _velocity(a, dt):
    """Velocity through one out-and-back movement, de-drifted linearly so it ends at rest (zero-velocity reset).
    This also removes a constant acceleration offset (e.g. a small tilt error), which would otherwise dominate."""
    v = np.cumsum(a * dt[:, None], 0)
    T = np.cumsum(dt)
    return v - np.outer(T / T[-1], v[-1])


def _first_push(a, dt):
    """Unit direction of the outward push: velocity where it first reaches half its peak in the first second."""
    v = _velocity(a, dt)[:max(2, int(np.searchsorted(np.cumsum(dt), FIRST_PUSH_S)))]
    m = np.linalg.norm(v, axis=1)
    return _unit(v[int(np.argmax(m >= 0.5 * m.max()))])


def _peak_speed(a, dt):
    return float(np.linalg.norm(_velocity(a, dt), axis=1).max())


def _pca(a):
    w, e = np.linalg.eigh(np.cov(a.T))  # ascending eigenvalues
    return e[:, -1], float(w[-1] / max(w[-2], 1e-12))


def axis(samples, pos, neg=None):
    """Unit direction of `pos` (opposite of `neg`) in the rest-pose watch frame + quality info.
    neg=None: `pos` alone (older recordings without LEFT / BACKWARD)."""
    moves, notes, voters, names = [], [], [], []
    pair = (pos, neg) if neg else (pos,)
    for name in pair:
        for r, (q0, xs) in sorted(_reps(samples, name).items()):
            m, why = _movement(xs, q0)
            if why:
                notes.append(f"{name} {r + 1}: {why}")
            if m is not None:
                moves.append(m)
                voters.append(why is None)
                names.append(name)
    for name in pair:
        if names.count(name) < MIN_REPS:
            raise CalibrationError(f"{name}: only {names.count(name)} usable repetition(s), need {MIN_REPS}"
                                   + (f" ({'; '.join(notes)})" if notes else ""))
    e, lin = _pca(np.vstack([a for a, _ in moves]))
    use = [ok or not any(v for v, n in zip(voters, names) if n == nm) for ok, nm in zip(voters, names)]
    push = {nm: [float(np.sign(e @ _first_push(a, dt))) for (a, dt), n, u in zip(moves, names, use) if n == nm and u]
            for nm in pair}
    major = {nm: np.sign(sum(v)) for nm, v in push.items()}
    for nm in pair:
        if major[nm] == 0:
            raise CalibrationError(f"{nm}: repetitions started in opposite directions - start each move outward, from rest")
    if neg and major[pos] == major[neg]:
        raise CalibrationError(f"{neg} moved the same way as {pos} - move {neg.lower()} (the opposite way), from rest")
    e = e * major[pos]
    spread = max(_ang(e, (lambda v: v * np.sign(v @ e))(_pca(a)[0])) for a, _ in moves)
    info = {"linearity": lin, "reps_used": len(moves), "notes": notes, "rep_spread_deg": spread,
            "sign_votes": {nm: f"{sum(v == major[nm] for v in push[nm])}/{len(push[nm])}" for nm in pair}}
    if lin < LINEARITY_MIN:
        raise CalibrationError(f"{'/'.join(pair)}: movement not along one clear line (λ1/λ2 = {lin:.1f}, need {LINEARITY_MIN})")
    if spread > REP_SPREAD_MAX:
        raise CalibrationError(f"{'/'.join(pair)}: repetitions disagree by {spread:.0f}° (max {REP_SPREAD_MAX:.0f}°)")
    return e, info


def intensity(samples, C):
    """Per direction: median outward peak speed (m/s) of the live velocity estimate (control/velocity.py, the signal the
    controller will use) and of the offline de-drifted velocity, over its repetitions."""
    est = Velocity(C)
    v = np.array([est.update(x.dt, x.gap, x.still, x.lin, x.q, x.gyro) for x in samples])
    out = {}
    for name, (k, sgn) in AXIS.items():
        live, off = [], []
        for r, (q0, xs) in sorted(_reps(samples, name).items()):
            idx = [i for i, x in enumerate(samples) if x.step == name and x.rep == r]
            live.append(float(max(0.0, (sgn * v[idx, k]).max())))
            m, _ = _movement(xs, q0)
            if m is not None:
                off.append(_peak_speed(*m))
        out[name] = {"cursor": CURSOR[name], "peak_speed": float(np.median(live)) if live else 0.0,
                     "peak_speed_offline": float(np.median(off)) if off else 0.0, "reps": len(off)}
    return out


def body_frame(r, f):
    """Gram-Schmidt: keep r, remove r from f, up = r x f. C rows = (right, forward, up): v_body = C v_watch."""
    r = _unit(np.asarray(r, float))
    f = _unit(np.asarray(f, float) - (np.dot(f, r)) * r)
    return np.vstack([r, f, np.cross(r, f)])


def sensitivity(samples):
    peaks = {}
    for name in ("SLOW", "FAST"):
        for r, (q0, xs) in sorted(_reps(samples, name).items()):
            m, _ = _movement(xs, q0)
            if m is not None:
                p = _peak_speed(*m)
                if PEAK_RANGE[0] <= p <= PEAK_RANGE[1]:
                    peaks.setdefault(name, []).append(p)
    allp = peaks.get("SLOW", []) + peaks.get("FAST", [])
    if len(allp) < MIN_PEAKS:
        raise CalibrationError(f"speed: only {len(allp)} usable SLOW/FAST movement(s), need {MIN_PEAKS}")
    p20, p80 = (float(v) for v in np.percentile(allp, [20, 80]))
    if p80 < FAST_SLOW_RATIO * p20 or (peaks.get("FAST") and peaks.get("SLOW")
                                       and np.median(peaks["FAST"]) <= np.median(peaks["SLOW"])):
        raise CalibrationError(f"speed: FAST ({p80:.2f} m/s) not clearly faster than SLOW ({p20:.2f} m/s)")
    return {"p20": p20, "p80": p80, "peaks_slow": peaks.get("SLOW", []), "peaks_fast": peaks.get("FAST", [])}


def normalised_speed(v, profile):
    """0 at the participant's P20 (slow), 1 at P80 (fast). Saved for later steps; not used to move anything here."""
    s = profile["sensitivity"]
    return float(np.clip((v - s["p20"]) / (s["p80"] - s["p20"]), 0.0, 1.0))


def calibrate(samples, participant, speed=True):
    """Profile dict from a session's samples, or CalibrationError listing every problem found."""
    errors, out = [], {}
    n = neutral(samples)  # nothing else is meaningful if the rest pose failed
    for name, neg in (("RIGHT", "LEFT"), ("FORWARD", "BACKWARD")):
        try:
            out[name] = axis(samples, name, neg)
        except CalibrationError as e:
            errors.append(str(e))
    if not errors:
        (r, ri), (f, fi) = out["RIGHT"], out["FORWARD"]
        rf = _ang(r, f)
        C = body_frame(r, f)
        up_g = _ang(C[2], n["g0"])
        if not RF_ANGLE[0] <= rf <= RF_ANGLE[1]:
            errors.append(f"RIGHT and FORWARD are {rf:.0f}° apart (need {RF_ANGLE[0]:.0f}–{RF_ANGLE[1]:.0f}°)")
        elif up_g > UP_GRAVITY_MAX:
            errors.append(f"up = right × forward is {up_g:.0f}° from gravity (max {UP_GRAVITY_MAX:.0f}°): "
                          "keep the movements horizontal")
        ortho = float(np.abs(C @ C.T - np.eye(3)).max())
        det = float(np.linalg.det(C))
        if ortho > 1e-9 or abs(det - 1) > 1e-9:
            errors.append(f"rotation matrix not orthonormal (error {ortho:.1e}, det {det:.6f})")
    try:
        sens = sensitivity(samples) if speed else None
    except CalibrationError as e:
        errors.append(str(e))
    if errors:
        raise CalibrationError("\n".join(errors))
    return {"version": VERSION, "participant": participant, "created": time.strftime("%Y%m%d_%H%M%S"),
            "neutral": n,
            "axes": {"right": C[0].tolist(), "forward": C[1].tolist(), "up": C[2].tolist(), "C": C.tolist(),
                     "right_raw": r.tolist(), "forward_raw": f.tolist(), "angle_rf_raw_deg": rf,
                     "up_vs_gravity_deg": up_g, "det": det, "orthonormal_error": ortho,
                     "right_quality": ri, "forward_quality": fi},
            "directions": intensity(samples, C),
            "sensitivity": sens}


def load_base(name):
    """(participant, samples) of a saved calibration session in data/calibration/sessions/<name> (read-only)."""
    d = os.path.join(CAL_DIR, "sessions", name)
    if not os.path.isfile(os.path.join(d, "session.json")):
        raise CalibrationError(f"no calibration session {d}")
    info = json.load(open(os.path.join(d, "session.json")))
    res = info.get("result")
    if info.get("mode") != "calibrate":
        raise CalibrationError(f"{name} is a {info.get('mode')} session, need a calibration session")
    if info.get("start_t_ns") is None or (isinstance(res, str) and res.startswith("interrupted")):
        raise CalibrationError(f"{name} was interrupted ({res}) - its recording is incomplete")
    return info["participant"], replay_session(d)[1]


def merge_added(base, added, pid, base_pid=None, base_name=None):
    """New profile for `pid` from an old session (`base`: neutral, RIGHT, FORWARD, SLOW, FAST) plus a new short session
    (`added`, ADD_STEPS: hold-still, LEFT x3, BACKWARD x3). Both must have been recorded with the watch strapped the same
    way: the resting gravity direction in the watch frame must agree within STRAP_MAX_DEG, and then the usual checks run on
    the merged data (LEFT opposite RIGHT, one clear line per pair, repetitions agree), which catch a strap turned about
    gravity, where gravity alone would not show it. Nothing is saved here."""
    if pid == base_pid:
        raise CalibrationError(f"new profile {pid} would replace the base session's own profile - use another ID")
    if any(x.step in ("LEFT", "BACKWARD") for x in base):
        raise CalibrationError("the base session already contains LEFT / BACKWARD - nothing to add")
    for need in ("RIGHT", "FORWARD"):
        if not any(x.step == need for x in base):
            raise CalibrationError(f"the base session has no {need} movements")
    ang = _ang(neutral(base)["g0"], neutral(added)["g0"])
    if ang > STRAP_MAX_DEG:
        raise CalibrationError(
            f"strap position differs: at rest, gravity points {ang:.0f}° differently in the watch frame between the old "
            f"session and the new one (max {STRAP_MAX_DEG:.0f}°). The watch has been moved or re-strapped, or the forearm "
            "rests at another tilt, so LEFT / BACKWARD would not share RIGHT / FORWARD's coordinate frame. "
            "Strap it as before and rest the forearm the same way, or record the full calibration instead.")
    merged = list(base) + [x._replace(step="NEUTRAL_ADD") if x.step == "NEUTRAL" else x for x in added]
    prof = calibrate(merged, pid)
    prof["merged_from"] = {"base_session": base_name, "base_participant": base_pid, "gravity_angle_deg": ang}
    return prof


def directions(samples, C):
    """Per verification movement: heading of the first push in the body frame (deg from body-right) and its error."""
    out = []
    for name, want in DIRS.items():
        for r, (q0, xs) in sorted(_reps(samples, name).items()):
            m, why = _movement(xs, q0)
            if m is None:
                out.append((name, None, None, why))
                continue
            b = np.asarray(C) @ _first_push(*m)
            h = math.degrees(math.atan2(b[1], b[0]))
            out.append((name, h, (h - want + 180) % 360 - 180, None))
    return out


def compare(p1, p2):
    """Angles (deg) between the right / forward / up axes of two profiles."""
    return {k: _ang(p1["axes"][k], p2["axes"][k]) for k in ("right", "forward", "up")}


# ---------------------------------------------------------------- profiles (data/calibration, git-ignored)

def _check_pid(pid):
    if not PID_RE.match(pid or ""):
        raise CalibrationError(f"participant ID must look like P001, got {pid!r}")


def profile_path(pid, root=CAL_DIR):
    _check_pid(pid)
    return os.path.join(root, f"{pid}.json")


def save_profile(prof, root=CAL_DIR):
    """Writes root/P00x.json atomically; an existing profile is moved to root/history/ first."""
    _validate(prof)
    p = profile_path(prof["participant"], root)
    os.makedirs(root, exist_ok=True)
    if os.path.exists(p):
        hist = os.path.join(root, "history")
        os.makedirs(hist, exist_ok=True)
        try:
            with open(p) as fh:
                stamp = json.load(fh).get("created", "old")
        except ValueError:
            stamp = "unreadable"
        os.replace(p, os.path.join(hist, f"{prof['participant']}_{stamp}_{int(time.time() * 1000) % 1000:03d}.json"))
    with open(p + ".tmp", "w") as fh:
        json.dump(prof, fh, indent=2)
    os.replace(p + ".tmp", p)
    return p


def _validate(prof):
    try:
        if prof["version"] != VERSION:
            raise CalibrationError(f"profile version {prof['version']}, expected {VERSION}")
        _check_pid(prof["participant"])
        C = np.array(prof["axes"]["C"], float)
        if C.shape != (3, 3) or np.abs(C @ C.T - np.eye(3)).max() > 1e-6 or np.linalg.det(C) < 0.999:
            raise CalibrationError("profile rotation matrix is not a proper rotation")
        n = prof["neutral"]
        if not (n["acc_move"] > 0 and n["gyro_move"] > 0 and len(n["g0"]) == 3 and len(n["gyro_bias"]) == 3):
            raise CalibrationError("profile thresholds / gravity invalid")
        s = prof["sensitivity"]
        if set(prof["directions"]) != set(DIRS):
            raise CalibrationError("profile directions incomplete")
        if s is not None and not 0 < s["p20"] < s["p80"]:
            raise CalibrationError("profile speed scale invalid (need 0 < P20 < P80)")
    except (KeyError, TypeError, ValueError) as e:
        raise CalibrationError(f"profile incomplete or damaged ({e!r})")


def load_profile(pid, root=CAL_DIR, path=None):
    path = path or profile_path(pid, root)
    if not os.path.exists(path):
        raise CalibrationError(f"no calibration profile at {path} - calibrate first")
    try:
        with open(path) as fh:
            prof = json.load(fh)
    except ValueError as e:
        raise CalibrationError(f"profile {path} is not valid JSON ({e})")
    _validate(prof)
    return prof


def previous_profile(pid, root=CAL_DIR):
    hist = os.path.join(root, "history")
    files = sorted(f for f in os.listdir(hist) if f.startswith(pid + "_")) if os.path.isdir(hist) else []
    if not files:
        raise CalibrationError(f"no earlier profile of {pid} in {hist}")
    return load_profile(pid, path=os.path.join(hist, files[-1]))


# ---------------------------------------------------------------- replay

def replay_session(d):
    """Re-run a saved session (raw.csv + session.json) through the same Session; returns (info, samples)."""
    info = json.load(open(os.path.join(d, "session.json")))
    s = Session([tuple(x) for x in info["steps"]], info.get("step_starts"))
    for f in replay_frames(os.path.join(d, "raw.csv")):
        if f.t_ns >= info["start_t_ns"]:
            s.arm()
        s.on_frame(f)
    return info, s.samples


def label_run(d):
    """Samples of a Step 0 recording (control/record.py): stillest 5 s of REST as NEUTRAL, direction spans in thirds."""
    spans = [(r["label"], int(r["start_laptop_ns"]), int(r["end_laptop_ns"])) for r in csv.DictReader(open(os.path.join(d, "events.csv")))]
    c, u, out = Cleaner(), Fusion(), []
    for f in replay_frames(os.path.join(d, "raw.csv")):
        cl = c.update(f)
        fu = u.update(f, cl)
        n, a, b = next((sp for sp in spans if sp[1] <= f.laptop_ns < sp[2]), ("REST", 0, 1))
        lab = {"REST": "NEUTRAL"}.get(n, n) if n == "REST" or n in DIRS else "OTHER"
        rep = min(2, int(3 * (f.laptop_ns - a) / (b - a)))  # repetitions ran into each other: 3 equal thirds
        out.append(Sample(lab, rep, f.t_ns / 1e9, f.dt, f.gap, cl.still, f.acc, f.gyro, fu.lin, u.q))
    # the 15 s REST spans were not fully still (Step 0), so as there the stillest 5 s of the first one is the neutral pose
    first = next(i for i, x in enumerate(out) if x.step == "NEUTRAL")
    end = next((i for i in range(first, len(out)) if out[i].step != "NEUTRAL"), len(out))
    w = 500
    g = np.array([x.gyro for x in out[first:end]])
    best = first + min(range(0, max(1, end - first - w), 10), key=lambda k: g[k:k + w].std(0).sum())
    return [x._replace(step="PAUSE") if x.step == "NEUTRAL" and not best <= i < best + w else x for i, x in enumerate(out)]


def summary(prof):
    n, a, s = prof["neutral"], prof["axes"], prof["sensitivity"]
    f3 = lambda v: "(" + ", ".join(f"{x:+.3f}" for x in v) + ")"
    lines = [f"gravity g0 {f3(n['g0'])} m/s²   gyro bias {f3(n['gyro_bias'])} rad/s",
             f"noise σ acc {f3(n['sigma_acc'])}   gyro {f3(n['sigma_gyro'])}",
             f"thresholds  acc {n['acc_move']:.3f} m/s²   gyro {n['gyro_move']:.3f} rad/s   (k = {n['k']:g})",
             f"right {f3(a['right'])}   forward {f3(a['forward'])}   up {f3(a['up'])}",
             f"raw right–forward {a['angle_rf_raw_deg']:.0f}°   up vs gravity {a['up_vs_gravity_deg']:.0f}°   det {a['det']:.6f}",
             f"linearity R {a['right_quality']['linearity']:.1f} F {a['forward_quality']['linearity']:.1f}   "
             f"rep spread R {a['right_quality']['rep_spread_deg']:.0f}° F {a['forward_quality']['rep_spread_deg']:.0f}°",
             "outward peak (live estimate / offline) m/s   " + "   ".join(
                 f"{n} (cursor {d['cursor']}) {d['peak_speed']:.2f}/{d['peak_speed_offline']:.2f}"
                 for n, d in prof["directions"].items())]
    if prof.get("merged_from"):
        m = prof["merged_from"]
        lines.append(f"merged: RIGHT / FORWARD / SLOW / FAST / neutral from session {m['base_session']} ({m['base_participant']}), "
                     f"LEFT / BACKWARD new; resting gravity differs by {m['gravity_angle_deg']:.1f}°")
    if s:
        lines.append(f"speed P20 {s['p20']:.2f} m/s  P80 {s['p80']:.2f} m/s   (slow {[round(p, 2) for p in s['peaks_slow']]},"
                     f" fast {[round(p, 2) for p in s['peaks_fast']]})")
    return "\n".join(lines)


# ---------------------------------------------------------------- window

CUES = {"PREP": ("Get ready", "hand off the mouse - rest your forearm on the desk"),
        "NEUTRAL": ("HOLD STILL", "forearm resting on the desk, completely still"),
        "REST": ("rest", "hold still"),
        "SLOW": ("SLOW", "move RIGHT and back, slowly and comfortably"),
        "FAST": ("FAST", "move RIGHT and back, quickly but comfortably")}


def cue(name, rep, verify=False):
    """(big, small) window text for a step. Safe for every step name of every protocol (tests/test_control.py)."""
    if name in CUES:
        big, small = CUES[name]
    else:  # a movement direction: show the cursor action it controls
        big = name if verify else f"{name} (cursor {CURSOR[name]})  {rep + 1}/3"
        small = f"one smooth move {name.lower()} (about 20 cm) and back"
    return (f"{big}  {rep + 1}/3" if name in ("SLOW", "FAST") else big), small


def gui(pid, ip, verify=False, base=None):
    import tkinter as tk
    from control.stream import LiveSource
    prof = load_profile(pid) if verify else None
    base_pid, base_samples = load_base(base) if base else (None, None)  # fails before anything is recorded
    if base and pid == base_pid:
        raise CalibrationError(f"--participant {pid} is the base session's own profile; give a new ID (e.g. P002)")
    steps = VERIFY_STEPS if verify else ADD_STEPS if base else CAL_STEPS
    sess_dir = os.path.join(CAL_DIR, "sessions", f"{pid}_{time.strftime('%Y%m%d_%H%M%S')}" + ("_verify" if verify else "_add" if base else ""))
    os.makedirs(sess_dir)
    sess = Session(steps)
    src = LiveSource(sess.on_frame, watch_ip=ip, out_dir=sess_dir, path=os.path.join(sess_dir, "raw.csv"))

    win = tk.Tk()
    win.title(f"Calibration - {pid}" + (" (direction check)" if verify else " (add LEFT / BACKWARD)" if base else ""))
    win.geometry("720x440")
    v_big, v_small, v_stat = tk.StringVar(value="Waiting for watch…"), tk.StringVar(), tk.StringVar()
    v_res = tk.StringVar(value="The cursor is never moved here.")
    tk.Label(win, textvariable=v_big, font=("Segoe UI", 40, "bold")).pack(pady=(20, 4))
    tk.Label(win, textvariable=v_small, font=("Segoe UI", 14)).pack()
    tk.Label(win, textvariable=v_stat, font=("Segoe UI", 9), fg="gray").pack(pady=6)
    lbl_still = tk.Label(win, text="", font=("Segoe UI", 14, "bold"))
    lbl_still.pack()
    btn = tk.Button(win, text="Start" + (" direction check" if verify else " LEFT / BACKWARD (35 s)" if base else " calibration (about 1.5 minutes)"),
                    font=("Segoe UI", 13), command=lambda: src.connected() and sess.arm())
    btn.pack(pady=4)
    tk.Label(win, textvariable=v_res, font=("Consolas", 9), justify="left", wraplength=690).pack(padx=10, pady=8)
    st = {"finished": False}

    def write_info(result):
        with open(os.path.join(sess_dir, "session.json"), "w") as fh:
            json.dump({"participant": pid, "mode": "verify" if verify else "add" if base else "calibrate", "base": base, "steps": steps,
                       "start_t_ns": sess.t0, "step_starts": sess.starts, "watch_ip": src.rx.watch, "result": result}, fh, indent=2)

    def finish():
        st["finished"] = True
        btn.config(state="disabled")
        if sess.aborted:
            v_big.set("Stopped"), v_res.set("Stream lost - nothing saved. Check the watch and run again.")
            write_info("interrupted: stream lost")
            return
        try:
            if verify:
                rows = directions(sess.samples, prof["axes"]["C"])
                v_big.set("Done")
                v_res.set("\n".join(f"{n:9s} " + (f"body heading {h:+6.0f}°   error {e:+5.0f}°" if h is not None else w)
                                    for n, h, e, w in rows))
                write_info({"directions": rows})
            else:
                p = merge_added(base_samples, sess.samples, pid, base_pid, base) if base else calibrate(sess.samples, pid)
                path = save_profile(p)
                v_big.set("Saved ✓")
                v_res.set(f"{os.path.relpath(path, REPO)}\n" + summary(p))
                write_info("saved")
        except CalibrationError as e:
            v_big.set("Not saved")
            v_res.set("Calibration failed - nothing saved, the previous profile is kept:\n" + str(e))
            write_info(f"failed: {e}")
        print("RESULT", v_res.get(), flush=True)

    def loop():
        ok = src.connected()
        v_stat.set(("● streaming   " if ok else "○ no data - tap Start in Gesture Capture on the watch   ") + src.rx.stats())
        lbl_still.config(text="● STILL" if sess.still else "● MOVING", fg="green" if sess.still else "#d06000")
        s = sess.state()
        if st["finished"]:
            pass
        elif sess.done:
            finish()
        elif sess.armed and sess.last_frame and time.monotonic() - sess.last_frame > 1.0:
            sess.abort()
            finish()
        elif s:
            i, name, rep, into = s
            left = max(0.0, steps[i][2] - into)
            big, small = cue(name, rep, verify)
            if name == "REST" and i + 1 < len(steps):
                small = "hold still - next: " + steps[i + 1][0]
            if sess.waiting():
                small = "keep still - waiting for your hand to rest"
            v_big.set(big)
            v_small.set(f"{small}   ({left:.0f} s)   step {i + 1}/{len(steps)}")
        else:
            v_big.set("Ready" if ok else "Waiting for watch…")
            v_small.set("put the watch on, then click Start" if ok else "")
        win.after(50, loop)

    def close():
        if not st["finished"]:
            sess.abort()
            write_info("interrupted: window closed")
        src.close()
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", close)
    loop()
    win.mainloop()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--participant", help="e.g. P001")
    ap.add_argument("--watch", help="watch IP (default: last used)")
    ap.add_argument("--verify", action="store_true", help="direction check with the saved profile")
    ap.add_argument("--compare", metavar="PID", help="compare the current profile with the previous one")
    ap.add_argument("--add-directions", metavar="SESSION", help="name of an older calibration session in data/calibration/sessions "
                    "(RIGHT/FORWARD/SLOW/FAST/neutral): record only LEFT + BACKWARD and merge; --participant = the NEW profile ID")
    ap.add_argument("--replay-session", metavar="DIR")
    ap.add_argument("--replay-run", metavar="DIR")
    a = ap.parse_args()
    sys.stdout.reconfigure(errors="replace")  # σ, λ, ° on a cp1252 console
    try:
        if a.compare:
            cur, old = load_profile(a.compare), previous_profile(a.compare)
            print(f"{a.compare}: {old['created']} -> {cur['created']}:",
                  "  ".join(f"{k} {v:.1f}°" for k, v in compare(old, cur).items()))
        elif a.replay_session:
            info, samples = replay_session(a.replay_session)
            if info["mode"] == "add":
                base_pid, base = load_base(info["base"])
                print(summary(merge_added(base, samples, info["participant"], base_pid, info["base"])))
            elif info["mode"] == "verify":
                prof = load_profile(info["participant"])
                for row in directions(samples, prof["axes"]["C"]):
                    print(row)
            else:
                print(summary(calibrate(samples, info["participant"])))
        elif a.replay_run:
            print(summary(calibrate(label_run(a.replay_run), "P000", speed=False)))
        else:
            _check_pid(a.participant)
            ip_file = os.path.join(REPO, "data", "participants", "last_watch_ip.txt")
            gui(a.participant, a.watch or (open(ip_file).read().strip() if os.path.exists(ip_file) else None), a.verify,
                a.add_directions)
    except CalibrationError as e:
        print("CALIBRATION ERROR:", e)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
