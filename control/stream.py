"""IMU frames for the controller, from the live watch stream or from a recording (same output either way).

A Frame pairs one accelerometer sample with the most recent gyroscope sample (zero-order hold; the watch
delivers both at ~100 Hz but not at identical instants). dt comes from the watch timestamps, never assumed.
A gap (dt > GAP_S, e.g. lost Wi-Fi packets) is flagged so later stages can reset integrators instead of
integrating across it.

Live:    LiveSource(watch_ip, on_frame) wraps tools/receiver.Receiver through its on_sample hook (unchanged).
Replay:  replay_frames(path) reads a raw sensor_stream.csv (or segment CSV) recorded by the existing apps.
"""
import csv, os, sys, threading
from collections import namedtuple

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
from receiver import Receiver, now_ns, DATA_PORT, CTRL_PORT  # noqa: E402  (imported, not modified)

GAP_S = 0.05        # a sample interval above this is a gap (Phase 0: median 10 ms, p99 30 ms)
GYRO_STALE_S = 0.05  # the held gyro sample must be at most this old

# t_ns: watch sensor time; laptop_ns: same instant on the laptop clock (0 in replay without sync);
# acc, gyro: (x, y, z); dt: seconds since the previous frame (0 for the first); gap: dt > GAP_S or gyro stale
Frame = namedtuple("Frame", "t_ns laptop_ns acc gyro dt gap")


class FrameBuilder:
    """Turns a stream of (sensor, t_ns, laptop_ns, x, y, z) samples into Frames."""

    def __init__(self, on_frame):
        self.on_frame = on_frame
        self.gyro = None  # (t_ns, (x, y, z))
        self.last_t = None
        self.frames = self.gaps = 0

    def add(self, sensor, t_ns, laptop_ns, x, y, z):
        if sensor == "gyro":
            if self.gyro is None or t_ns > self.gyro[0]:
                self.gyro = (t_ns, (x, y, z))
            return
        if self.gyro is None or (self.last_t is not None and t_ns <= self.last_t):
            return  # no gyro yet, or a duplicate / out-of-order accelerometer sample
        dt = 0.0 if self.last_t is None else (t_ns - self.last_t) / 1e9
        stale = abs(t_ns - self.gyro[0]) / 1e9 > GYRO_STALE_S
        gap = dt > GAP_S or stale
        self.last_t = t_ns
        self.frames += 1
        self.gaps += gap
        self.on_frame(Frame(t_ns, laptop_ns, (x, y, z), self.gyro[1], dt, gap))


class LiveSource:
    """Frames from the watch in real time, via the existing receiver (no changes to it)."""

    def __init__(self, on_frame, watch_ip=None, port=DATA_PORT, ctrl_port=CTRL_PORT, out_dir=None, path=None):
        self.builder = FrameBuilder(on_frame)
        out_dir = out_dir or os.path.join(REPO, "data", "control_runs")
        self.rx = Receiver(watch_ip, out_dir=out_dir, port=port, ctrl_port=ctrl_port, on_sample=self._on_sample, path=path)
        self.stop_ev = threading.Event()
        threading.Thread(target=self.rx.run, args=(self.stop_ev,), daemon=True).start()

    def _on_sample(self, recv_ns, seq, sensor, t, laptop_ns, x, y, z):  # receiver thread
        if laptop_ns:  # only after clock sync, so latency can be measured
            self.builder.add(sensor, t, laptop_ns, x, y, z)

    def connected(self):
        age = (now_ns() - self.rx.last_packet_ns) / 1e9 if self.rx.last_packet_ns else None
        return self.rx.offset is not None and age is not None and age < 0.5

    def close(self):
        self.stop_ev.set()


def replay_frames(path):
    """All Frames of a recorded CSV (raw sensor_stream.csv or a segment file), de-duplicated and time-ordered."""
    rows = {}
    for r in csv.DictReader(open(path)):
        key = (r["sensor"], int(r["timestamp_ns"]))
        rows.setdefault(key, (int(r.get("laptop_ns") or 0), float(r["x"]), float(r["y"]), float(r["z"])))
    out = []
    b = FrameBuilder(out.append)
    for (sensor, t), (ln, x, y, z) in sorted(rows.items(), key=lambda kv: (kv[0][1], kv[0][0] != "gyro")):
        b.add(sensor, t, ln, x, y, z)
    return out
