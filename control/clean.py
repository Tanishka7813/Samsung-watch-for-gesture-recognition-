"""Hybrid control - Step 2: signal cleaning. One Cleaner per stream; feed it Frames in time order.

Per frame it gives (see docs/HYBRID_CONTROL.md, Step 2, for the maths):
    acc_lp, gyro    acceleration and bias-free rotation rate, 15 Hz low-pass (arm movements live below ~15 Hz)
    tap             |raw acc - acc_lp|: the >15 Hz part, which keeps DOUBLE_TAP impulses the low-pass would smear
    lin             movement acceleration acc_lp - g (g frozen while moving; Step 3 fusion will track tilt)
    still           STILL / MOVING with hysteresis
    strength        0 when still, else 0..1 relative to strong recorded movements (p95)
Nothing here moves the cursor.
"""
import math
from collections import namedtuple

FS = 100.0         # nominal rate (Step 0: median 99.6 Hz); shortcut: fixed filter coefficients, recompute if the rate changes
FC = 15.0          # low-pass cut-off, Hz (Step 0: 95 % of movement power below 7-15 Hz)
ACC_MOVE = 0.3     # m/s², ~4-5x accelerometer noise sigma (Step 0)
GYRO_MOVE = 0.1    # rad/s, ~4x the gyro noise vector norm (Step 0)
STILL_HOLD = 0.15  # s below both thresholds before STILL (no flicker)
BIAS_TAU = 2.0     # s, gyro-bias running average while still
GRAV_TAU = 0.3     # s, gravity running average while still
G = 9.81           # m/s², standard gravity (this watch reads 9.83 at rest); not learnt from the first sample, which may be mid-movement
# strength scale: p95 while MOVING in the hybrid recordings, of ||a|-|g|| (m/s²) and |gyro| (rad/s)
ACC_STRONG, GYRO_STRONG = 1.0, 1.2

Clean = namedtuple("Clean", "acc_lp gyro tap lin still strength")


def _norm(v):
    return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])


class Biquad:
    """2nd-order Butterworth low-pass (bilinear transform), direct form II transposed, 3 axes."""

    def __init__(self, fc=FC, fs=FS):
        k = math.tan(math.pi * fc / fs)
        n = 1 / (1 + math.sqrt(2) * k + k * k)
        self.b0 = k * k * n
        self.b1, self.b2 = 2 * self.b0, self.b0
        self.a1, self.a2 = 2 * (k * k - 1) * n, (1 - math.sqrt(2) * k + k * k) * n
        self.z = None

    def reset(self, x):
        """Start in steady state at x (no start-up transient)."""
        z2 = [(self.b2 - self.a2) * v for v in x]
        self.z = [[(self.b1 - self.a1) * v + w for v, w in zip(x, z2)], z2]

    def __call__(self, x):
        if self.z is None:
            self.reset(x)
        z1, z2 = self.z
        y = [self.b0 * v + z for v, z in zip(x, z1)]
        self.z = [[self.b1 * v - self.a1 * o + z for v, o, z in zip(x, y, z2)],
                  [self.b2 * v - self.a2 * o for v, o in zip(x, y)]]
        return y


class Cleaner:
    def __init__(self):
        self.lp_acc, self.lp_gyro = Biquad(), Biquad()
        self.bias = [0.0, 0.0, 0.0]  # rad/s, learnt while still
        self.g = None                # gravity in the watch frame, m/s²
        self.still = False
        self.quiet = 0.0             # s spent below both thresholds

    def update(self, f):
        if f.gap:  # don't filter across missing data; g and bias are slow and stay
            self.lp_acc.reset(f.acc)
            self.lp_gyro.reset(f.gyro)
            self.still, self.quiet = False, 0.0
        a = self.lp_acc(f.acc)
        w = [v - b for v, b in zip(self.lp_gyro(f.gyro), self.bias)]
        if self.g is None:
            self.g = list(a)
        tap = _norm([r - v for r, v in zip(f.acc, a)])
        lin = [v - g for v, g in zip(a, self.g)]
        dev = abs(_norm(a) - G)  # tilt-independent: a still hand at any tilt reads |a| = g
        wn = _norm(w)

        if self.still:
            # start: any of |a|-|g|, a - g (catches pushes across gravity) or rotation above threshold
            if dev > ACC_MOVE or _norm(lin) > ACC_MOVE or wn > GYRO_MOVE:
                self.still, self.quiet = False, 0.0
        else:
            # stop: only tilt-independent checks, since g is stale after the hand turned during the movement
            self.quiet = self.quiet + f.dt if dev < ACC_MOVE and wn < GYRO_MOVE else 0.0
            if self.quiet >= STILL_HOLD:
                self.still = True
                self.g = list(a)  # re-learn gravity at the new resting tilt
                lin = [0.0, 0.0, 0.0]

        if self.still:
            kb, kg = min(1.0, f.dt / BIAS_TAU), min(1.0, f.dt / GRAV_TAU)
            gyro_lp = [v + b for v, b in zip(w, self.bias)]
            self.bias = [b + kb * (v - b) for b, v in zip(self.bias, gyro_lp)]
            self.g = [g + kg * (v - g) for g, v in zip(self.g, a)]
            strength = 0.0
        else:
            # not |lin|: with g frozen, turning the wrist 20° alone adds ~3.4 m/s² to it (fixed by Step 3 fusion)
            strength = min(1.0, max(dev / ACC_STRONG, wn / GYRO_STRONG))
        return Clean(tuple(a), tuple(w), tap, tuple(lin), self.still, strength)
