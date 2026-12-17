"""Self-tests of the hybrid-control maths (control/). Separate from tests/test_tools.py (data collection)."""
import os, subprocess, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ControlSelfTests(unittest.TestCase):
    def test_phase0_maths(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "control", "analysis", "characterise.py"), "--selftest"],
                           capture_output=True, text=True, timeout=120, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("characterise selftest OK", r.stdout)



class Step1PipelineTests(unittest.TestCase):
    """Live frames (simulated watch), replay and cursor safety. The real cursor is never moved (dry_run)."""

    def setUp(self):
        sys.path.insert(0, ROOT)

    def test_frame_builder_pairs_dedupes_and_flags_gaps(self):
        from control.stream import FrameBuilder
        out = []
        b = FrameBuilder(out.append)
        b.add("acc", 1_000_000, 0, 0, 0, 9.8)            # no gyro yet -> no frame
        b.add("gyro", 1_000_000, 0, .1, 0, 0)
        for k in range(1, 4):
            b.add("acc", 1_000_000 + k * 10_000_000, 0, 0, 0, 9.8)
            b.add("gyro", 1_000_000 + k * 10_000_000, 0, .1, 0, 0)
        b.add("acc", 31_000_000, 0, 0, 0, 9.8)            # duplicate -> ignored
        b.add("gyro", 101_000_000, 0, .2, 0, 0)
        b.add("acc", 101_000_000, 0, 0, 0, 9.8)           # 70 ms after the last frame -> gap
        self.assertEqual(len(out), 4)
        self.assertAlmostEqual(out[1].dt, 0.01)
        self.assertEqual([f.gap for f in out], [False, False, False, True])
        self.assertEqual(out[-1].gyro, (.2, 0, 0))

    def test_replay_orders_and_dedupes(self):
        import csv, tempfile
        from control.stream import replay_frames
        path = os.path.join(tempfile.mkdtemp(), "s.csv")
        with open(path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["recv_ns", "seq", "sensor", "timestamp_ns", "laptop_ns", "x", "y", "z"])
            for t in (30, 10, 20, 20, 40):  # out of order + duplicate
                for s in ("acc", "gyro"):
                    w.writerow([0, 0, s, t * 1_000_000, 0, 1, 2, 3])
        fr = replay_frames(path)
        self.assertEqual([f.t_ns // 1_000_000 for f in fr], [10, 20, 30, 40])

    def test_cursor_safety(self):
        from control.cursor import Cursor, test_pattern_velocity
        c = Cursor(max_speed=1000, max_step=20, dry_run=True)
        self.assertEqual(c.move_velocity(500, 0, 0.1), (0, 0))      # disabled -> nothing moves
        c.enabled = True
        moved = [c.move_velocity(50, 0, 0.01) for _ in range(100)]  # 0.5 px per step: sub-pixel accumulates
        self.assertEqual(sum(dx for dx, _ in moved), 50)
        self.assertEqual(c.move_velocity(10000, 0, 0.01)[0], 10)    # speed capped at 1000 px/s
        self.assertEqual(c.move_velocity(1000, 0, 1.0)[0], 20)      # single step capped
        c.stop()
        self.assertFalse(c.enabled)
        self.assertEqual(test_pattern_velocity(0.5), (300.0, 0.0))
        self.assertEqual(test_pattern_velocity(4.5), (0.0, 0.0))

    def test_default_cap_is_600(self):
        from control.cursor import Cursor
        c = Cursor(dry_run=True)
        self.assertEqual(c.max_speed, 600)
        c.enabled = True
        steps = [c.move_velocity(5000, 5000, 0.01) for _ in range(100)]  # 1 s asking for ~7000 px/s
        dist = (sum(dx for dx, _ in steps) ** 2 + sum(dy for _, dy in steps) ** 2) ** 0.5
        self.assertLessEqual(dist, 601)                            # at most 600 px in 1 s, whatever is asked

    def _pattern(self):
        from control.cursor import Cursor, TestPattern
        c = Cursor(dry_run=True)
        return c, TestPattern(c)

    def test_pattern_default_speed_is_slow_and_adjustable(self):
        from control.cursor import Cursor, TestPattern, VK_F8
        c, p = self._pattern()
        self.assertLessEqual(p.speed, 100)                       # slow default
        c.press(VK_F8)
        self.assertTrue(p.start())
        for _ in range(100):                                      # 1 s at 100 Hz
            p.step(0.01)
        self.assertAlmostEqual(sum(abs(dx) + abs(dy) for dx, dy in c.moves), p.speed, delta=2)  # moved ~speed px in 1 s
        p.set_speed(10_000)
        self.assertEqual(p.speed, TestPattern.MAX_SPEED)          # slider clamped
        self.assertLessEqual(TestPattern.MAX_SPEED, c.max_speed)  # never above the 600 px/s cap
        p.set_speed(1)
        self.assertEqual(p.speed, TestPattern.MIN_SPEED)
        c2 = Cursor(max_speed=50, dry_run=True)
        self.assertEqual(TestPattern(c2, 300).speed, 50)          # a lower cursor cap wins

    def test_pattern_refuses_to_start_while_control_off(self):
        c, p = self._pattern()
        self.assertFalse(p.start())
        self.assertIsNone(p.step(0.01))
        self.assertEqual(c.moves, [])

    def test_f9_stops_active_pattern_for_good(self):
        from control.cursor import VK_F8, VK_F9
        c, p = self._pattern()
        c.press(VK_F8)
        p.start()
        for _ in range(50):
            p.step(0.01)
        n = len(c.moves)
        self.assertEqual(c.press(VK_F9), "stopped")
        self.assertEqual(p.step(0.01), "cancelled")
        c.press(VK_F8)                                            # control back ON ...
        for _ in range(100):
            self.assertIsNone(p.step(0.01))                       # ... the cancelled pattern does not resume
        self.assertEqual(len(c.moves), n)

    def test_f8_off_stops_pattern_and_all_movement(self):
        from control.cursor import VK_F8
        c, p = self._pattern()
        c.press(VK_F8)
        p.start()
        p.step(0.05)
        n = len(c.moves)
        self.assertEqual(c.press(VK_F8), "disabled")
        self.assertEqual(c.move_velocity(500, 500, 0.1), (0, 0))  # no movement of any kind while OFF
        self.assertEqual(p.step(0.01), "cancelled")
        self.assertFalse(p.running)
        self.assertEqual(len(c.moves), n)

    def test_pattern_stop_button_and_finish(self):
        from control.cursor import VK_F8
        c, p = self._pattern()
        c.press(VK_F8)
        p.start()
        p.step(0.01)
        p.cancel()
        n = len(c.moves)
        for _ in range(50):
            self.assertIsNone(p.step(0.01))
        self.assertEqual(len(c.moves), n)
        p.set_speed(400)
        p.start()
        states = [p.step(0.05) for _ in range(100)]               # 4 sides x 0.5 s = 2 s
        self.assertIn("finished", states)
        self.assertEqual(states[-1], None)                        # idle after finishing
        self.assertEqual(sum(dx for dx, _ in c.moves[n:]), 0)     # closed square: back to start
        self.assertEqual(sum(dy for _, dy in c.moves[n:]), 0)

    def test_pattern_stall_does_not_jump(self):
        from control.cursor import VK_F8
        c, p = self._pattern()
        c.press(VK_F8)
        p.start()
        p.step(2.0)                                               # UI froze for 2 s
        self.assertLessEqual(max(abs(dx) + abs(dy) for dx, dy in c.moves), p.speed * p.MAX_DT + 1)

    def test_live_source_with_simulated_watch(self):
        import socket, tempfile, threading, time
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        import fake_watch
        from control.stream import LiveSource
        wsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        wsock.bind(("127.0.0.1", 0))
        drop = {"on": False}
        stop = threading.Event()
        threading.Thread(target=fake_watch.run, args=(stop, wsock, lambda q: drop["on"]), daemon=True).start()
        frames = []
        src = LiveSource(frames.append, watch_ip="127.0.0.1", port=0, ctrl_port=wsock.getsockname()[1],
                         out_dir=tempfile.mkdtemp())
        try:
            t0 = time.time()
            while not src.connected() and time.time() - t0 < 5:
                time.sleep(0.05)
            time.sleep(1.0)
            drop["on"] = True   # [SIMULATED] Wi-Fi dropout for 0.2 s
            time.sleep(0.2)
            drop["on"] = False
            time.sleep(0.5)
        finally:
            src.close()
            stop.set()
        self.assertGreater(len(frames), 120)
        dts = sorted(f.dt for f in frames[1:])
        self.assertAlmostEqual(dts[len(dts) // 2], 0.01, delta=0.002)  # ~100 Hz from watch timestamps
        self.assertGreaterEqual(sum(f.gap for f in frames), 1)          # the dropout is flagged
        lat = sorted((f.laptop_ns and 1) for f in frames)
        self.assertTrue(all(lat))                                        # every frame is clock-synced


class HybridRecordingTests(unittest.TestCase):
    """control/record.py + Step 0 loader, with the [SIMULATED] watch."""

    def test_record_and_load_segments(self):
        import socket, tempfile, threading, time
        sys.path.insert(0, ROOT)
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        sys.path.insert(0, os.path.join(ROOT, "control", "analysis"))
        import fake_watch
        from control.record import Recorder
        import characterise
        wsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        wsock.bind(("127.0.0.1", 0))
        stop = threading.Event()
        threading.Thread(target=fake_watch.run, args=(stop, wsock), daemon=True).start()
        root = tempfile.mkdtemp()
        rec = Recorder("127.0.0.1", root=root, port=0, ctrl_port=wsock.getsockname()[1])
        t0 = time.time()
        while not rec.src.connected() and time.time() - t0 < 5:
            time.sleep(0.05)
        for lab in ("REST", "FORWARD"):
            rec.begin(lab)
            time.sleep(1.0)
            rec.end()
            time.sleep(0.3)
        d = rec.close()
        stop.set()
        self.assertTrue(os.path.exists(os.path.join(d, "raw.csv")))
        self.assertEqual(list(characterise.control_runs(root)), [])  # simulated runs are excluded by default
        segs = list(characterise.control_runs(root, include_simulated=True))
        self.assertEqual([s[1] for s in segs], ["REST", "FORWARD"])
        for _, _, t, acc, gyr in segs:
            self.assertAlmostEqual(len(t), 100, delta=10)  # ~1 s at 100 Hz, assigned by laptop time
            self.assertEqual(acc.shape[1], 3)


class Step2CleanTests(unittest.TestCase):
    """Signal cleaning on synthetic 100 Hz frames (no watch, no cursor)."""

    G = (1.13, -1.13, 9.69)  # Step 0 resting gravity

    def setUp(self):
        sys.path.insert(0, ROOT)

    def _run(self, acc_fn, gyro_fn=lambda t: (0.0, 0.0, 0.0), seconds=5.0, c=None, gap_at=None):
        from control.clean import Cleaner
        from control.stream import Frame
        c = c or Cleaner()
        out = []
        for k in range(int(seconds * 100)):
            t = k / 100
            out.append(c.update(Frame(k, 0, acc_fn(t), gyro_fn(t), 0.0 if k == 0 else 0.01, k == gap_at)))
        return c, out

    def test_lowpass_keeps_movement_cuts_40hz(self):
        import math
        for hz, lo, hi in ((5, 0.9, 1.1), (40, 0.0, 0.2)):
            _, out = self._run(lambda t: (math.sin(2 * math.pi * hz * t), 0.0, 9.8), seconds=2)
            amp = max(abs(r.acc_lp[0]) for r in out[100:])
            self.assertTrue(lo <= amp <= hi, (hz, amp))

    def test_gyro_bias_learnt_and_removed_while_still(self):
        c, out = self._run(lambda t: self.G, lambda t: (0.01, -0.008, 0.012), seconds=10)
        self.assertTrue(out[-1].still)
        for b, true in zip(c.bias, (0.01, -0.008, 0.012)):
            self.assertAlmostEqual(b, true, delta=0.001)
        self.assertLess(max(abs(v) for v in out[-1].gyro), 0.001)

    def test_still_moving_with_hysteresis_and_new_tilt(self):
        import math, random
        rnd = random.Random(1)
        tilted = (3.35, -1.13, 9.16)  # same |g|, about 20° turned

        def acc(t):
            if 2 <= t < 2.5:  # a 0.5 s push, ±1.5 m/s²
                return (self.G[0] + 1.5 * math.sin(2 * math.pi * 2 * (t - 2)), self.G[1], self.G[2])
            base = self.G if t < 2 else tilted
            return tuple(v + rnd.gauss(0, 0.06) for v in base)  # Step 0 accelerometer noise
        gyro = lambda t: (0.8, 0.0, 0.0) if 2 <= t < 2.5 else tuple(rnd.gauss(0, 0.015) for _ in range(3))
        c, out = self._run(acc, gyro, seconds=4)
        st = [r.still for r in out]
        self.assertTrue(all(st[50:200]))                   # still before the push, noise does not trigger
        self.assertFalse(any(st[201:250]))                 # MOVING during the push
        self.assertTrue(all(st[290:]))                     # STILL again at the NEW tilt (|a| = |g|)
        self.assertEqual(sum(a != b for a, b in zip(st, st[1:])), 3)  # no flicker: still, moving, still
        self.assertTrue(all(r.strength == 0 for r in out if r.still))
        self.assertTrue(max(r.strength for r in out) > 0.5)
        self.assertAlmostEqual(c.g[0], tilted[0], delta=0.1)  # gravity re-learnt at the new tilt

    def test_still_found_when_stream_starts_mid_movement(self):
        # live bug 2026-12-10: the first sample was taken mid-movement (|a| = 9.47), so STILL never appeared
        _, out = self._run(lambda t: (3.92, -0.58, 8.59) if t < 0.3 else self.G, seconds=2)
        self.assertTrue(out[-1].still)

    def test_tap_path_keeps_impulse(self):
        _, out = self._run(lambda t: (self.G[0] + (3.0 if round(t * 100) == 300 else 0.0), *self.G[1:]), seconds=4)
        self.assertGreater(out[300].tap, 2.0)                                      # spike survives in the tap path
        self.assertLess(max(abs(r.acc_lp[0] - self.G[0]) for r in out), 1.5)    # the low-pass alone halves it

    def test_gap_resets_filters(self):
        _, out = self._run(lambda t: self.G if t < 1 else (0.0, 0.0, 9.8), seconds=2, gap_at=100)
        for v, want in zip(out[100].acc_lp, (0.0, 0.0, 9.8)):
            self.assertAlmostEqual(v, want)                   # no filter transient across the gap
        self.assertFalse(out[100].still)                      # stillness must be re-established after a gap


class Step3FusionTests(unittest.TestCase):
    """Orientation filter on synthetic motion: a known true orientation, its gyro rates and accelerometer readings."""

    def setUp(self):
        sys.path.insert(0, ROOT)

    def _sim(self, rate_fn, room_acc_fn=lambda t: (0.0, 0.0, 0.0), seconds=2.0, start_tilt_deg=0.0, still_fn=None,
             fusion_q=None):
        """True orientation starts tilted about x; rate_fn(t) = body rates (rad/s). Returns (truth, outputs)."""
        import math
        from control.clean import Clean, G
        from control.fusion import Fusion, qmul, rotate
        from control.stream import Frame
        h = math.radians(start_tilt_deg) / 2
        q = (math.cos(h), math.sin(h), 0.0, 0.0)
        fu, out, truth = Fusion(), [], []
        if fusion_q:
            fu.q = fusion_q
        for k in range(int(seconds * 100)):
            t = k / 100
            w = rate_fn(t)
            qi = (q[0], -q[1], -q[2], -q[3])
            acc = rotate(qi, tuple(g + a for g, a in zip((0.0, 0.0, G), room_acc_fn(t))))  # specific force, watch frame
            still = still_fn(t) if still_fn else False
            out.append(fu.update(Frame(k, 0, acc, w, 0.01 if k else 0.0, False),
                                 Clean(acc, w, 0.0, (0.0, 0.0, 0.0), still, 0.0)))
            truth.append((q, rotate(qi, room_acc_fn(t))))
            th = math.sqrt(sum(x * x for x in w)) * 0.01
            if th:
                s = math.sin(th / 2) / (th / 0.01)
                q = qmul(q, (math.cos(th / 2), w[0] * s, w[1] * s, w[2] * s))
        return truth, out

    def test_follows_rotation_without_fake_acceleration(self):
        _, out = self._sim(lambda t: (0.5, 0.0, 0.0) if t < 1 else (0.0, 0.0, 0.0))
        self.assertAlmostEqual(out[-1].roll, 28.6, delta=1.5)              # 0.5 rad/s for 1 s
        self.assertLess(max(sum(v * v for v in o.lin) ** .5 for o in out), 0.15)

    def test_wrist_turn_during_strong_movement(self):
        # 20° turn while the arm accelerates hard (accelerometer untrusted): Step 2's frozen g would leave ~3.4 m/s²
        import math
        turn = math.radians(20) / 0.5
        push = lambda t: (3.0 * math.sin(2 * math.pi * t / 0.5), 0.0, 0.0) if t < 0.5 else (0.0, 0.0, 0.0)
        truth, out = self._sim(lambda t: (turn, 0.0, 0.0) if t < 0.5 else (0.0, 0.0, 0.0), push, seconds=0.8)
        err = max(sum((a - b) ** 2 for a, b in zip(o.lin, tr[1])) ** .5 for o, tr in zip(out, truth))
        self.assertLess(err, 0.4)                                           # vs ~3.4 m/s² with gravity frozen
        self.assertAlmostEqual(out[-1].roll, 20, delta=2)

    def test_wrong_start_tilt_corrected_by_gravity(self):
        import math
        h = math.radians(25) / 2
        _, out = self._sim(lambda t: (0.0, 0.0, 0.0), seconds=6, start_tilt_deg=0, still_fn=lambda t: True,
                           fusion_q=(math.cos(h), math.sin(h), 0.0, 0.0))  # filter believes 25°, truth is 0°
        self.assertGreater(abs(out[0].roll), 20)
        self.assertLess(abs(out[-1].roll), 1.0)

    def test_room_frame_push_after_rest(self):
        # arm rests tilted 30°, then pushes along room x: lin_room shows +x, nothing sideways or vertical
        import math
        push = lambda t: (2.0 * math.sin(math.pi * (t - 1) / 0.4), 0.0, 0.0) if 1 <= t < 1.4 else (0.0, 0.0, 0.0)
        _, out = self._sim(lambda t: (0.0, 0.0, 0.0), push, seconds=1.5, start_tilt_deg=30, still_fn=lambda t: t < 1)
        peak = out[120]                                                    # t = 1.2 s, push at its maximum
        self.assertAlmostEqual(peak.lin_room[0], 2.0, delta=0.2)
        self.assertLess(abs(peak.lin_room[1]) + abs(peak.lin_room[2]), 0.3)


class Step4CalibrationTests(unittest.TestCase):
    """Personal calibration on a synthetic watch strapped on at a known angle (no watch, no cursor)."""

    def setUp(self):
        sys.path.insert(0, ROOT)

    @staticmethod
    def _q(axis, deg):
        import math
        h = math.radians(deg) / 2
        return (math.cos(h),) + tuple(math.sin(h) * a for a in axis)

    def _mount(self, restrap_deg=0.0):
        """watch -> body rotation: tilted 20° about body x, turned 30° about up, then rotated about the forearm."""
        from control.fusion import qmul
        q = qmul(self._q((0, 0, 1), 30), self._q((1, 0, 0), 20))
        return qmul(q, self._q((0, 1, 0), restrap_deg))

    def _session(self, mount, steps=None, move=None, gap_at=None, neutral_shake=0.0, stop_at=None, seed=1):
        """Feed a whole protocol through a Session. move(name) -> body direction of that step's out-and-back, or None."""
        import math, random
        from control import calibration as cal
        from control.clean import G
        from control.fusion import rotate
        from control.stream import Frame
        steps = steps or cal.CAL_STEPS
        rnd = random.Random(seed)
        dirs = {"RIGHT": (1, 0, 0), "FORWARD": (0, 1, 0), "LEFT": (-1, 0, 0), "BACKWARD": (0, -1, 0),
                "SLOW": (1, 0, 0), "FAST": (1, 0, 0)}
        move = move or (lambda name: dirs.get(name))
        shape = {"SLOW": (0.3, 2.5), "FAST": (0.3, 1.0)}         # amplitude m, duration s
        s = cal.Session(steps)
        s.frames = []
        qi = (mount[0], -mount[1], -mount[2], -mount[3])
        bias = (0.008, -0.006, 0.005)
        warm, total = 1.0, sum(x[2] for x in steps) + 0.5
        for k in range(int((warm + total) * 100)):
            t = k / 100
            if stop_at is not None and t - warm > stop_at:
                break
            if k == int(warm * 100):
                s.arm()
            a_body, el = [0.0, 0.0, 0.0], t - warm
            st = s.state()
            if el >= 0 and st:
                i, name, _, into = st
                tau = into - 0.3                                  # movement starts 0.3 s into its window
                A, T = shape.get(name, (0.2, 1.5))
                d = move(name)
                if d and 0 <= tau < T:                            # x(t) = A sin²(πt/T): out and back
                    acc = A * 2 * math.pi ** 2 / T ** 2 * math.cos(2 * math.pi * tau / T)
                    a_body = [acc * v for v in d]
                if name == "NEUTRAL" and neutral_shake:
                    a_body = [neutral_shake * math.sin(2 * math.pi * 3 * el), 0.0, 0.0]
            acc = rotate(qi, (a_body[0], a_body[1], a_body[2] + G))   # specific force in the watch frame
            acc = tuple(v + rnd.gauss(0, 0.05) for v in acc)
            gyro = tuple(b + rnd.gauss(0, 0.01) for b in bias)
            gap = gap_at is not None and abs(el - gap_at) < 0.005
            f = Frame(k * 10_000_000, 0, acc, gyro, 0.0 if k == 0 else 0.01, gap)
            s.frames.append((f, s.armed))
            s.on_frame(f)
        return s

    @staticmethod
    def _R(q):
        import numpy as np
        from control.fusion import rotate
        return np.array([rotate(q, e) for e in np.eye(3)]).T            # columns = watch axes in the body frame

    def _angles(self, C, R):
        import math, numpy as np
        return [math.degrees(math.acos(min(1.0, float(np.dot(C[i], R[i]))))) for i in range(3)]

    def test_recovers_mounting_and_restrap(self):
        import numpy as np
        from control import calibration as cal
        for restrap in (0.0, 40.0):
            m = self._mount(restrap)
            p = cal.calibrate(self._session(m).samples, "P001")
            C = np.array(p["axes"]["C"])
            self.assertLess(max(self._angles(C, self._R(m))), 3.0, restrap)   # C = true watch -> body rotation
            self.assertAlmostEqual(np.linalg.det(C), 1.0, places=9)           # right-handed
            self.assertLess(np.abs(C @ C.T - np.eye(3)).max(), 1e-9)
            self.assertLess(p["axes"]["up_vs_gravity_deg"], 3.0)
            n = p["neutral"]
            self.assertLess(np.abs(np.array(n["gyro_bias"]) - (0.008, -0.006, 0.005)).max(), 0.003)
            self.assertAlmostEqual(np.linalg.norm(n["g0"]), 9.81, delta=0.05)
            self.assertAlmostEqual(n["acc_move"], np.clip(4 * np.linalg.norm(n["sigma_acc"]), .15, .6), places=9)
            s = p["sensitivity"]
            self.assertAlmostEqual(s["p20"], 0.377, delta=0.1)                 # slow: 0.3 m·π/2.5 s (reads ~0.45 after
                                                                               # the longer 4-direction protocol)
            self.assertAlmostEqual(s["p80"], 0.942, delta=0.15)                # fast: 0.3 m·π/1.0 s
            self.assertEqual(cal.normalised_speed(0.0, p), 0.0)
            self.assertEqual(cal.normalised_speed(5.0, p), 1.0)

    def test_four_directions_signs_and_intensity(self):
        from control import calibration as cal
        dirs = {"RIGHT": (1, 0, 0), "LEFT": (-2, 0, 0), "FORWARD": (0, 1, 0), "BACKWARD": (0, -0.5, 0),
                "SLOW": (1, 0, 0), "FAST": (1, 0, 0)}                           # LEFT twice as far, BACKWARD half
        p = cal.calibrate(self._session(self._mount(0), move=lambda n: dirs.get(n)).samples, "P001")
        d = p["directions"]
        self.assertEqual({n: x["cursor"] for n, x in d.items()},
                         {"RIGHT": "RIGHT", "LEFT": "LEFT", "FORWARD": "UP", "BACKWARD": "DOWN"})
        true = 0.2 * 3.14159 / 1.5                                          # 20 cm out and back in 1.5 s: 0.42 m/s
        for n, f in (("RIGHT", 1), ("LEFT", 2), ("FORWARD", 1), ("BACKWARD", 0.5)):
            self.assertAlmostEqual(d[n]["peak_speed_offline"], f * true, delta=0.2 * f * true, msg=n)
            self.assertEqual(d[n]["reps"], 3)
        # live estimate: this synthetic arm translates without turning, so the quiet-forearm leak (tau 0.1 s) shrinks
        # it; only its order is checked here (real forearms turn: velocity_check.py)
        live = {n: x["peak_speed"] for n, x in d.items()}
        self.assertGreater(live["LEFT"], live["RIGHT"])
        self.assertGreater(live["FORWARD"], live["BACKWARD"])
        self.assertGreater(min(live.values()), 0.0)
        for k in ("right_quality", "forward_quality"):
            self.assertEqual(set(p["axes"][k]["sign_votes"].values()), {"3/3"})

    # ---- add-directions: an older RIGHT/FORWARD/SLOW/FAST session + a new LEFT/BACKWARD session -> a new profile

    def _legacy(self, mount, **kw):
        """An old-protocol session: neutral, RIGHT, FORWARD, SLOW, FAST only (like data/calibration/sessions/..._112557)."""
        from control import calibration as cal
        steps = [x for x in cal.CAL_STEPS if x[0] not in ("LEFT", "BACKWARD")]
        return self._session(mount, steps=steps, **kw).samples

    def _added(self, mount, **kw):
        from control import calibration as cal
        return self._session(mount, steps=cal.ADD_STEPS, **kw).samples

    def test_add_directions_merges_into_a_new_profile(self):
        import numpy as np
        from control import calibration as cal
        m = self._mount(0)
        base = self._legacy(m)
        dirs = {"RIGHT": (1, 0, 0), "LEFT": (-2, 0, 0), "FORWARD": (0, 1, 0), "BACKWARD": (0, -0.5, 0),
                "SLOW": (1, 0, 0), "FAST": (1, 0, 0)}
        added = self._added(m, seed=5, move=lambda n: dirs.get(n))
        p = cal.merge_added(base, added, "P002", "P001", "P001_old")
        self.assertEqual(p["participant"], "P002")
        self.assertEqual(p["merged_from"]["base_session"], "P001_old")
        self.assertLess(p["merged_from"]["gravity_angle_deg"], 2.0)
        C = np.array(p["axes"]["C"])
        self.assertLess(max(self._angles(C, self._R(m))), 3.0)                 # same frame as a full calibration
        d = p["directions"]
        self.assertEqual({n: x["cursor"] for n, x in d.items()}, {"RIGHT": "RIGHT", "LEFT": "LEFT", "FORWARD": "UP", "BACKWARD": "DOWN"})
        self.assertEqual([d[n]["reps"] for n in ("RIGHT", "LEFT", "FORWARD", "BACKWARD")], [3, 3, 3, 3])
        self.assertAlmostEqual(d["LEFT"]["peak_speed_offline"] / d["RIGHT"]["peak_speed_offline"], 2.0, delta=0.4)
        self.assertIsNotNone(p["sensitivity"])                                 # SLOW / FAST came from the old session
        import tempfile
        cal.save_profile(p, tempfile.mkdtemp())                                # a valid, loadable version-2 profile

    def test_add_directions_rejects_missing_repetitions_and_bad_input(self):
        from control import calibration as cal
        m = self._mount(0)
        base = self._legacy(m)
        for what, kw, msg in (
                ("only 1 LEFT", dict(move=lambda n: None if n == "LEFT" else {"BACKWARD": (0, -1, 0)}.get(n)), "LEFT: only 0"),
                ("no BACKWARD", dict(move=lambda n: {"LEFT": (-1, 0, 0)}.get(n)), "BACKWARD: only 0"),
                ("stopped early", dict(stop_at=20.0), "BACKWARD")):
            with self.assertRaises(cal.CalibrationError, msg=what) as cm:
                cal.merge_added(base, self._added(m, seed=6, **kw), "P002", "P001")
            self.assertIn(msg, str(cm.exception), what)
        good = self._added(m, seed=7)
        with self.assertRaises(cal.CalibrationError) as cm:                     # never replace the base profile
            cal.merge_added(base, good, "P001", "P001")
        self.assertIn("another ID", str(cm.exception))
        with self.assertRaises(cal.CalibrationError) as cm:                     # base already has all four
            cal.merge_added(self._session(m).samples, good, "P002", "P001")
        self.assertIn("nothing to add", str(cm.exception))
        with self.assertRaises(cal.CalibrationError) as cm:                     # base without RIGHT
            cal.merge_added([x for x in base if x.step != "RIGHT"], good, "P002", "P001")
        self.assertIn("RIGHT", str(cm.exception))

    def test_window_cues_exist_for_every_step_of_every_protocol(self):
        # regression: the live window crashed with KeyError('PREP') on the first step (cue text was built eagerly)
        from control import calibration as cal
        for steps, verify in ((cal.CAL_STEPS, False), (cal.ADD_STEPS, False), (cal.VERIFY_STEPS, True)):
            for name, rep, _ in steps:
                big, small = cal.cue(name, rep, verify)
                self.assertTrue(big and small, (name, verify))
        self.assertIn("UP", cal.cue("FORWARD", 0)[0])
        self.assertIn("DOWN", cal.cue("BACKWARD", 1)[0])
        self.assertIn("LEFT", cal.cue("LEFT", 2)[0])
        self.assertTrue(cal.cue("SLOW", 1)[0].endswith("2/3"))

    def test_add_directions_base_session_must_be_a_finished_calibration(self):
        import json, tempfile
        from control import calibration as cal
        root = tempfile.mkdtemp()
        old, cal.CAL_DIR = cal.CAL_DIR, root
        try:
            for name, info in (("verify", dict(mode="verify", start_t_ns=5, result={})),
                               ("stopped", dict(mode="calibrate", start_t_ns=5, result="interrupted: stream lost")),
                               ("unstarted", dict(mode="calibrate", start_t_ns=None, result="interrupted: window closed"))):
                os.makedirs(os.path.join(root, "sessions", name))
                json.dump(info, open(os.path.join(root, "sessions", name, "session.json"), "w"))
                with self.assertRaises(cal.CalibrationError, msg=name):
                    cal.load_base(name)
            with self.assertRaises(cal.CalibrationError):
                cal.load_base("missing")
        finally:
            cal.CAL_DIR = old

    def test_add_directions_rejects_a_different_strap_position(self):
        from control import calibration as cal
        base = self._legacy(self._mount(0))
        with self.assertRaises(cal.CalibrationError) as cm:                     # re-strapped 40° about the forearm
            cal.merge_added(base, self._added(self._mount(40), seed=8), "P002", "P001")
        txt = str(cm.exception)
        self.assertIn("strap position differs", txt)
        self.assertIn("° differently", txt)
        # same gravity direction, but the strap turned 60° about gravity: gravity alone cannot see it, the merged
        # LEFT / BACKWARD then disagree with RIGHT / FORWARD
        from control.fusion import qmul
        twisted = qmul(self._q((0, 0, 1), 60), self._mount(0))
        with self.assertRaises(cal.CalibrationError) as cm:
            cal.merge_added(base, self._added(twisted, seed=9), "P002", "P001")
        self.assertNotIn("strap position differs", str(cm.exception))
        self.assertTrue(any(w in str(cm.exception) for w in ("apart", "disagree", "clear line", "opposite")), str(cm.exception))
        # the old session's profile and recordings are never touched by a failed merge
        self.assertEqual(len(base), len(self._legacy(self._mount(0))))

    def test_restrap_needs_recalibration_and_direction_check(self):
        import numpy as np
        from control import calibration as cal
        old = cal.calibrate(self._session(self._mount(0)).samples, "P001")
        new = cal.calibrate(self._session(self._mount(40), seed=2).samples, "P001")
        same = cal.calibrate(self._session(self._mount(0), seed=3).samples, "P001")
        self.assertLess(max(cal.compare(old, same).values()), 10.0)          # calibrated twice: agree within 10°
        self.assertGreater(max(cal.compare(old, new).values()), 30.0)        # re-strapped 40°: clearly different
        check = self._session(self._mount(40), steps=cal.VERIFY_STEPS, seed=4).samples
        good = cal.directions(check, new["axes"]["C"])
        self.assertEqual([r[0] for r in good], ["RIGHT", "FORWARD", "LEFT", "BACKWARD"])
        self.assertLess(max(abs(r[2]) for r in good), 10.0)                  # new profile: directions right
        stale = cal.directions(check, old["axes"]["C"])
        self.assertGreater(max(abs(r[2]) for r in stale), 15.0)              # old profile after re-strap: wrong

    def test_profile_save_load_history_and_damage(self):
        import json, tempfile
        from control import calibration as cal
        root = tempfile.mkdtemp()
        p = cal.calibrate(self._session(self._mount(0)).samples, "P001")
        path = cal.save_profile(p, root)
        self.assertTrue(path.endswith("P001.json"))
        self.assertEqual(cal.load_profile("P001", root), json.loads(json.dumps(p)))
        cal.save_profile(dict(p, created="later"), root)                     # second calibration
        self.assertEqual(cal.load_profile("P001", root)["created"], "later")
        self.assertEqual(cal.previous_profile("P001", root)["created"], p["created"])
        with self.assertRaises(cal.CalibrationError):
            cal.load_profile("P002", root)                                    # missing
        for bad in ("../x", "P1", ""):
            with self.assertRaises(cal.CalibrationError):
                cal.profile_path(bad, root)                                   # no path tricks
        broken = json.loads(json.dumps(p))
        broken["axes"]["C"][0] = [2, 0, 0]
        with open(path, "w") as fh:
            fh.write(json.dumps(broken))
        with self.assertRaises(cal.CalibrationError):
            cal.load_profile("P001", root)                                    # not a rotation
        with open(path, "w") as fh:
            fh.write("{not json")
        with self.assertRaises(cal.CalibrationError):
            cal.load_profile("P001", root)
        del broken["sensitivity"]
        with self.assertRaises(cal.CalibrationError):
            cal.save_profile(broken, root)                                    # incomplete profiles are never written

    def test_rest_waits_until_the_hand_is_still(self):
        from control import calibration as cal
        dirs = {"RIGHT": (1, 0, 0), "FORWARD": (0, 1, 0), "SLOW": (1, 0, 0), "FAST": (1, 0, 0)}
        calm = self._session(self._mount(0)).samples
        busy = self._session(self._mount(0), move=lambda n: (1, 0, 0) if n == "REST" else dirs.get(n)).samples
        first = lambda ss: next(x.t for x in ss if x.step == "RIGHT")
        self.assertAlmostEqual(first(calm), 9.0, delta=0.1)                 # nominal: PREP 2.5 + NEUTRAL 5 + REST 1.5
        self.assertGreater(first(busy), 9.0 + 0.4)                          # still moving at 1.5 s: the cue waits
        self.assertLess(first(busy), 9.0 + cal.WAIT_MAX_S)

    def test_replay_reproduces_live_step_boundaries(self):
        from control import calibration as cal
        dirs = {"RIGHT": (1, 0, 0), "FORWARD": (0, 1, 0), "SLOW": (1, 0, 0), "FAST": (1, 0, 0)}
        live = self._session(self._mount(0), move=lambda n: (1, 0, 0) if n == "REST" else dirs.get(n))
        r = cal.Session(live.steps, live.starts)
        for f, armed in live.frames[100:]:          # replay starts later: different filter warm-up, same labels
            if armed:
                r.arm()
            r.on_frame(f)
        self.assertEqual([(x.step, x.rep) for x in r.samples], [(x.step, x.rep) for x in live.samples])

    def test_invalid_sessions_are_rejected(self):
        from control import calibration as cal
        m = self._mount(0)
        moves = lambda n, d: None if n in ("PREP", "NEUTRAL", "REST") else d
        cases = {
            "no movement": (dict(move=lambda n: None), "RIGHT"),
            "same direction": (dict(move=lambda n: moves(n, (1, 0, 0))), "same way"),
            "FORWARD along RIGHT": (dict(move=lambda n: moves(n, {"FORWARD": (1, 0, 0), "BACKWARD": (-1, 0, 0)}.get(
                n, {"LEFT": (-1, 0, 0)}.get(n, (1, 0, 0))))), "apart"),
            "moved while holding still": (dict(neutral_shake=1.5), "hold-still"),
            "gap while holding still": (dict(gap_at=5.0), "dropped out"),
            "interrupted": (dict(stop_at=20.0), "FORWARD"),
            "too few speed movements": (dict(move=lambda n: None if n in ("FAST",) else
                                 {"RIGHT": (1, 0, 0), "FORWARD": (0, 1, 0), "SLOW": (1, 0, 0)}.get(n)), "speed"),
            "vertical moves": (dict(move=lambda n: moves(n, {"FORWARD": (0, 0, 1), "BACKWARD": (0, 0, -1),
                                                             "LEFT": (-1, 0, 0)}.get(n, (1, 0, 0)))), "gravity"),
            "no LEFT": (dict(move=lambda n: None if n == "LEFT" else moves(n, {"FORWARD": (0, 1, 0),
                                                                              "BACKWARD": (0, -1, 0)}.get(n, (1, 0, 0)))), "LEFT"),
        }
        for what, (kw, msg) in cases.items():
            with self.assertRaises(cal.CalibrationError, msg=what) as cm:
                cal.calibrate(self._session(m, **kw).samples, "P001")
            self.assertIn(msg, str(cm.exception), what)


class VelocityTests(unittest.TestCase):
    """Forearm velocity estimate (control/velocity.py) on synthetic body-frame accelerations (no watch, no cursor)."""

    def setUp(self):
        sys.path.insert(0, ROOT)

    I, Q0 = [[1, 0, 0], [0, 1, 0], [0, 0, 1]], (1.0, 0.0, 0.0, 0.0)
    TURNING, QUIET = (0.5, 0.0, 0.0), (0.0, 0.0, 0.0)  # rad/s

    def test_out_and_back_reach(self):
        import math
        from control.velocity import Velocity
        est, A, T = Velocity(self.I), 0.2, 1.5                       # 20 cm out and back in 1.5 s
        vs = []
        for k in range(150):
            t = k / 100
            a = A * 2 * math.pi ** 2 / T ** 2 * math.cos(2 * math.pi * t / T)  # x = A sin²(πt/T)
            vs.append(est.update(0.01, False, False, (a, 0.0, 0.0), self.Q0, self.TURNING))
        peak = max(v[0] for v in vs)
        self.assertAlmostEqual(peak, A * math.pi / T, delta=0.1 * A * math.pi / T)  # true peak 0.42 m/s, within 10 %
        self.assertGreater(vs[37][0], 0)                                  # outward first ...
        self.assertLess(vs[112][0], 0)                                    # ... then the return stroke
        self.assertLess(max(abs(v[1]) + abs(v[2]) for v in vs), 1e-9)     # nothing sideways or up

    def test_constant_error_stays_bounded(self):
        from control.velocity import Velocity, TAU_MOVE
        b = 0.17                                                          # 1° tilt error, m/s²
        leaky, plain = Velocity(self.I), Velocity(self.I, tau_move=None, tau_quiet=None)
        for _ in range(1000):                                             # 10 s, MOVING, forearm turning
            v1 = leaky.update(0.01, False, False, (b, 0, 0), self.Q0, self.TURNING)
            v2 = plain.update(0.01, False, False, (b, 0, 0), self.Q0, self.TURNING)
        self.assertLess(v1[0], b * TAU_MOVE * 1.01)                       # bounded by b·τ = 0.34 m/s
        self.assertAlmostEqual(v2[0], b * 10, delta=0.01)                 # plain integration: b·t = 1.7 m/s

    def test_stop_rest_gap_and_bad_data(self):
        from control.velocity import Velocity, V_PHYS
        est = Velocity(self.I)
        for _ in range(50):
            est.update(0.01, False, False, (2.0, 0, 0), self.Q0, self.TURNING)
        self.assertGreater(est.v[0], 0.85)                                # 2 m/s² for 0.5 s, slight leak
        for _ in range(30):                                               # stopped turning: decays within 0.3 s
            v = est.update(0.01, False, False, (0, 0, 0), self.Q0, self.QUIET)
        self.assertLess(v[0], 0.05)
        for flag, bad in (("still", None), ("gap", None), ("nan", float("nan"))):
            for _ in range(50):
                est.update(0.01, False, False, (2.0, 0, 0), self.Q0, self.TURNING)
            v = est.update(0.01, flag == "gap", flag == "still", (bad or 0.0, 0, 0), self.Q0, self.TURNING)
            self.assertEqual(v, (0.0, 0.0, 0.0), flag)
        for _ in range(500):
            v = est.update(0.01, False, False, (50.0, 0, 0), self.Q0, self.TURNING)
        self.assertAlmostEqual(v[0], V_PHYS, places=9)                    # never implausibly fast

    def test_body_frame_through_mounting_and_wrist_turn(self):
        import math
        from control.fusion import qmul, rotate
        from control.velocity import Velocity
        h = math.radians(30) / 2
        mount = (math.cos(h), 0.0, 0.0, math.sin(h))                      # watch turned 30° on the wrist
        C = [list(rotate(mount, e)) for e in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
        C = [[C[j][i] for j in range(3)] for i in range(3)]               # rows: body axes seen from the watch
        est = Velocity(C)
        est.update(0.01, False, True, (0, 0, 0), self.Q0, self.QUIET)     # rest pose
        h2 = math.radians(20) / 2
        q = qmul(self.Q0, (math.cos(h2), math.sin(h2), 0.0, 0.0))         # wrist turned 20° during the move
        mi = (mount[0], -mount[1], -mount[2], -mount[3])
        a_watch = rotate((q[0], -q[1], -q[2], -q[3]), rotate(mi, (1.0, 0.0, 0.0)))  # 1 m/s² body-right, seen now
        for _ in range(20):
            v = est.update(0.01, False, False, a_watch, q, self.TURNING)
        self.assertAlmostEqual(v[0], 0.2, delta=0.01)
        self.assertLess(abs(v[1]) + abs(v[2]), 1e-6)


if __name__ == "__main__":
    unittest.main()
