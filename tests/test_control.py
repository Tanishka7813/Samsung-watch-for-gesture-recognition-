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
