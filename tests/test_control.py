"""Self-tests of the hybrid-control maths (control/). Separate from tests/test_tools.py (data collection)."""
import os, subprocess, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class ControlSelfTests(unittest.TestCase):
    def test_phase0_maths(self):
        r = subprocess.run([sys.executable, os.path.join(ROOT, "control", "analysis", "characterise.py"), "--selftest"],
                           capture_output=True, text=True, timeout=120, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("characterise selftest OK", r.stdout)


if __name__ == "__main__":
    unittest.main()
