"""Run the laptop tools' self-tests:  .venv\Scripts\python -m unittest discover tests
(they use a simulated watch on localhost, so no hardware is needed)."""
import os, subprocess, sys, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def run(script):
    r = subprocess.run([sys.executable, os.path.join(ROOT, "tools", script), "--selftest"],
                       capture_output=True, text=True, timeout=300, cwd=ROOT)
    return r.returncode, r.stdout + r.stderr


class ToolSelfTests(unittest.TestCase):
    def test_receiver(self):
        rc, out = run("receiver.py")
        self.assertEqual(rc, 0, out)
        self.assertIn("selftest OK", out)

    def test_hand_demo(self):
        rc, out = run("hand_demo.py")
        self.assertEqual(rc, 0, out)
        self.assertIn("hand_demo selftest OK", out)

    def test_block_session(self):
        rc, out = run("block_session.py")
        self.assertEqual(rc, 0, out)
        self.assertIn("block_session selftest OK", out)

    def test_collector(self):
        rc, out = run("collect.py")
        self.assertEqual(rc, 0, out)
        self.assertIn("selftest OK", out)


if __name__ == "__main__":
    unittest.main()
