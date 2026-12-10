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


if __name__ == "__main__":
    unittest.main()
