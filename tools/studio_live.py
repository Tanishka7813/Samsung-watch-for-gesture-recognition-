"""Collection Studio live dot: the calibrated hybrid pipeline as a display-only dot velocity. Never moves the OS cursor."""
import math, os, sys, threading

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
from control import calibration  # noqa: E402
from control.clean import Cleaner  # noqa: E402
from control.fusion import Fusion  # noqa: E402
from control.stream import FrameBuilder  # noqa: E402
from control.velocity import Velocity  # noqa: E402

V_MIN, V_MAX = 80.0, 250.0  # px/s


class LiveDot:
    def __init__(self, profile):
        self.profile = profile
        self.cleaner, self.fusion = Cleaner(), Fusion()
        self.vel = Velocity(profile["axes"]["C"])
        self.builder = FrameBuilder(self._on_frame)
        self.lock = threading.Lock()
        self.v = (0.0, 0.0)

    @classmethod
    def for_participant(cls, pid, root=calibration.CAL_DIR):
        try:
            return cls(calibration.load_profile(pid, root))
        except (calibration.CalibrationError, OSError, ValueError):
            return None

    def add(self, sensor, t_ns, laptop_ns, x, y, z):  # receiver thread
        with self.lock:
            self.builder.add(sensor, t_ns, laptop_ns, x, y, z)

    def _on_frame(self, f):
        c = self.cleaner.update(f)
        u = self.fusion.update(f, c)
        right, fwd, _ = self.vel.update(f.dt, f.gap, c.still, u.lin, self.fusion.q, f.gyro)
        speed = math.hypot(right, fwd)
        if c.still or speed == 0.0:
            self.v = (0.0, 0.0)
            return
        n = calibration.normalised_speed(speed, self.profile) if self.profile["sensitivity"] else 0.0
        mag = V_MIN + n * (V_MAX - V_MIN)
        self.v = (mag * right / speed, mag * -fwd / speed)  # screen y grows down, forward = up

    def screen_velocity(self):  # Tk thread
        with self.lock:
            return self.v
