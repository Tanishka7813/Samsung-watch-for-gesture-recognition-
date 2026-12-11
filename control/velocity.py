"""Hybrid control - forearm velocity estimate: the movement signal for the controller. Nothing here moves the cursor.

This is the PHYSICAL forearm velocity (m/s, body frame from calibration), not the cursor velocity (px/s): the later
controller (dead zone, FSM, fuzzy, sigmoid) turns it into a cursor command. Position is never integrated.

Per frame, with Step 2 STILL and gyro ω, Step 3 lin and orientation q, and the calibration matrix C (watch -> body):
    a_b = C · R(q_rest)ᵀ · R(q) · lin        body-frame acceleration (right, forward, up), m/s²; q_rest = q at the
                                             last STILL frame, the same reference the calibration used
    v  <- e^(-dt/τ) · v + a_b · dt           leaky integration: a constant acceleration error b (e.g. 1° tilt error
                                             = 0.17 m/s²) gives at most b·τ instead of growing as b·t
    τ  = TAU_MOVE  while |ω| >= W_QUIET      the forearm turns about elbow/shoulder whenever it moves (Step 0), so
    τ  = TAU_QUIET otherwise                 low |ω| means the hand has (nearly) stopped: decay fast there. One fixed
                                             leak would instead keep a false velocity after the hand has stopped
    v  = 0  while STILL, after a gap, or on non-finite input   (zero-velocity update: every rest re-zeroes)
    |v| <= V_PHYS                            physically plausible forearm speed (Step 4: peaks 0.05-3 m/s)
Tried and rejected (velocity_check.py): subtracting the acceleration residual seen at rest - it does not carry over
into the movement and halved the real signal.
Maths and the drift check: docs/HYBRID_CONTROL.md, "Forearm velocity estimate"; control/analysis/velocity_check.py.
"""
import math

from control.fusion import rotate

TAU_MOVE = 2.0    # s, leak while the forearm is turning (chosen with velocity_check.py on real recordings)
TAU_QUIET = 0.1   # s, leak once it has (nearly) stopped turning
W_QUIET = 0.15    # rad/s, |ω| below this = not turning (noise ~0.01, movements 0.06-0.5 RMS, Step 0)
V_PHYS = 3.0      # m/s


def _conj(q):
    return (q[0], -q[1], -q[2], -q[3])


class Velocity:
    def __init__(self, C, tau_move=TAU_MOVE, tau_quiet=TAU_QUIET, w_quiet=W_QUIET, zupt=True):
        self.C = [list(map(float, row)) for row in C]
        # tau_* = None (no leak), w_quiet = 0 (one fixed leak) and zupt=False exist for the drift comparison
        self.tau_move, self.tau_quiet, self.w_quiet, self.zupt = tau_move, tau_quiet, w_quiet, zupt
        self.v = [0.0, 0.0, 0.0]
        self.q_rest = None

    def reset(self):
        self.v = [0.0, 0.0, 0.0]

    def update(self, dt, gap, still, lin, q, gyro):
        """lin m/s², q unit quaternion, gyro rad/s (bias-free, Step 2). Returns v = (right, forward, up) in m/s."""
        if self.q_rest is None or (still and self.zupt):
            self.q_rest = q
        if gap or not all(map(math.isfinite, (*lin, *q, *gyro, dt))):
            self.reset()
            self.q_rest = q
            return tuple(self.v)
        if still and self.zupt:
            self.reset()
            return tuple(self.v)
        a = rotate(_conj(self.q_rest), rotate(q, lin))       # in the rest-pose watch frame
        ab = [sum(c * x for c, x in zip(row, a)) for row in self.C]
        tau = self.tau_move if math.sqrt(sum(w * w for w in gyro)) >= self.w_quiet else self.tau_quiet
        k = math.exp(-dt / tau) if tau else 1.0
        self.v = [k * v + x * dt for v, x in zip(self.v, ab)]
        n = math.sqrt(sum(x * x for x in self.v))
        if n > V_PHYS:
            self.v = [x * V_PHYS / n for x in self.v]
        return tuple(self.v)
