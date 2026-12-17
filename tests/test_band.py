"""EMG band tool (tools/band, copied from the Predict band repo): a synthetic stream writes EMG + IMU CSVs."""
import csv, os, subprocess, sys, tempfile, unittest

CLI = os.path.join(os.path.dirname(__file__), "..", "tools", "band", "band_cli.py")


class BandCliTests(unittest.TestCase):
    def test_synthetic_stream_writes_csvs(self):
        with tempfile.TemporaryDirectory() as d:
            prefix = os.path.join(d, "sim")
            r = subprocess.run([sys.executable, CLI, "stream", "--synthetic", "--seconds", "2", "--csv", prefix],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            with open(prefix + "_emg.csv", newline="") as f:
                rows = list(csv.reader(f))
            self.assertEqual(rows[0][:2], ["emg_index", "t_s"])
            self.assertGreater(len(rows) - 1, 900)  # 500 Hz for 2 s
            self.assertTrue(os.path.exists(prefix + "_imu.csv"))
            self.assertIn("missing=0", r.stdout)


if __name__ == "__main__":
    unittest.main()
