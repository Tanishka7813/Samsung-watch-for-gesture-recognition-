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


if __name__ == "__main__":
    unittest.main()
