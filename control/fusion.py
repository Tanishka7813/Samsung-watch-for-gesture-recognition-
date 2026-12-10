"""Hybrid control - Step 3: sensor fusion (orientation). Feed it each Frame with its Step 2 Clean output.

Mahony-style complementary filter on a unit quaternion q (watch frame -> room frame, room z = up):
    gyro step        q <- q * exp(0.5 * (w + Kp*k*e) * dt)      w = drift-free gyro from Step 2
    accel correction e = a_hat x v,  v = R(q)^T (0,0,1)         "up" seen in the watch frame
    trust            k = max(0, 1 - ||a| - G| / ACC_TRUST), x0.1 while MOVING (Step 2): a push across gravity
                     barely changes |a| but would tilt "up"; during movements the gyro carries orientation
Outputs per frame (see docs/HYBRID_CONTROL.md, Step 3):
    lin        movement acceleration in the watch frame, acc_lp - G*v (tracks wrist turns, unlike Step 2)
    lin_room   the same in a room frame: z up, x = the watch x-axis heading at the last STILL moment
    roll, pitch tilt in degrees
No compass in the stream, so heading (yaw) is only relative: it is re-referenced each time the hand comes to rest.
Nothing here moves the cursor.
"""
import math
from collections import namedtuple

from control.clean import G

KP = 1.0         # 1/s, accelerometer pull on "up" (time constant ~1 s)
ACC_TRUST = 1.0  # m/s², | |a| - G | at which the accelerometer is no longer trusted
MOVING_TRUST = 0.1  # accelerometer weight while MOVING (time constant ~10 s instead of ~1 s)

Fused = namedtuple("Fused", "lin lin_room roll pitch")


def qmul(a, b):
    aw, ax, ay, az = a
    bw, bx, by, bz = b
    return (aw * bw - ax * bx - ay * by - az * bz, aw * bx + ax * bw + ay * bz - az * by,
            aw * by - ax * bz + ay * bw + az * bx, aw * bz + ax * by - ay * bx + az * bw)


def rotate(q, v):
    """R(q) v: watch frame -> room frame."""
    w, x, y, z = qmul(qmul(q, (0.0, *v)), (q[0], -q[1], -q[2], -q[3]))
    return (x, y, z)


def _cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def _from_acc(a):
    """Shortest rotation taking the measured 'up' (a, watch frame) to room z: no yaw."""
    n = math.sqrt(sum(v * v for v in a)) or 1.0
    ux, uy, uz = (v / n for v in a)
    # axis = u x z = (uy, -ux, 0), angle = acos(uz)
    s = math.sqrt(max(0.0, (1 + uz) / 2))
    if s < 1e-6:  # upside down
        return (0.0, 1.0, 0.0, 0.0)
    return (s, uy / (2 * s), -ux / (2 * s), 0.0)


def _norm_q(q):
    n = math.sqrt(sum(v * v for v in q))
    return tuple(v / n for v in q)


class Fusion:
    def __init__(self):
        self.q = None
        self.yaw_ref = 0.0
        self.was_still = False

    def yaw(self):
        x = rotate(self.q, (1.0, 0.0, 0.0))  # watch x-axis in the room
        return math.atan2(x[1], x[0])

    def update(self, f, c):
        a = c.acc_lp
        if self.q is None or f.gap:  # (re)start from gravity alone
            self.q, self.was_still = _from_acc(a), False
        else:
            v = rotate((self.q[0], -self.q[1], -self.q[2], -self.q[3]), (0.0, 0.0, 1.0))
            an = math.sqrt(sum(x * x for x in a)) or 1.0
            e = _cross([x / an for x in a], v)
            k = KP * max(0.0, 1 - abs(an - G) / ACC_TRUST) * (1.0 if c.still else MOVING_TRUST)
            w = [g + k * ei for g, ei in zip(c.gyro, e)]
            th = math.sqrt(sum(x * x for x in w)) * f.dt
            if th > 0:
                s = math.sin(th / 2) / (th / f.dt)
                self.q = _norm_q(qmul(self.q, (math.cos(th / 2), w[0] * s, w[1] * s, w[2] * s)))
        if c.still and not self.was_still:
            self.yaw_ref = self.yaw()  # heading reference = how the arm rests before the next movement
        self.was_still = c.still

        v = rotate((self.q[0], -self.q[1], -self.q[2], -self.q[3]), (0.0, 0.0, 1.0))
        lin = tuple(x - G * u for x, u in zip(a, v))
        rx, ry, rz = rotate(self.q, lin)
        cy, sy = math.cos(self.yaw_ref), math.sin(self.yaw_ref)
        roll = math.degrees(math.atan2(v[1], v[2]))
        pitch = math.degrees(math.atan2(-v[0], math.hypot(v[1], v[2])))
        return Fused(lin, (cy * rx + sy * ry, -sy * rx + cy * ry, rz), roll, pitch)
