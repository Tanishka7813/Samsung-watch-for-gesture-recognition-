"""Collection Studio tests. Run: set OPENBLAS_NUM_THREADS=1, then .venv\\Scripts\\python -m unittest tests.test_studio -v"""
import json, math, os, random, sys, tempfile, unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "tools"))
import studio_plan as sp  # noqa: E402

P = lambda n: os.path.join(REPO, "protocols", n)  # noqa: E731


class StudioPlanTests(unittest.TestCase):
    def test_walking_only_free(self):
        self.assertTrue(sp.allowed("FREE", "WALKING"))
        self.assertFalse(sp.allowed("REPS", "WALKING"))
        self.assertFalse(sp.allowed("DOT", "WALKING"))
        for m in sp.MODES:
            self.assertTrue(sp.allowed(m, "SITTING"))
        self.assertEqual(sp.MODES, ("REPS", "DOT", "FREE"))  # Gesture Repetition, Dot Activity, Free Activity
        self.assertEqual(sp.standard_session("WALKING"), [("FREE", {})])
        self.assertEqual([m for m, _ in sp.standard_session("SITTING")], ["REPS", "DOT", "FREE"])
        self.assertEqual([m for m, _ in sp.standard_session("STANDING")], ["REPS", "FREE"])

    def test_reps_plan(self):
        proto = sp.load_studio(P("studio_gestures.json"))
        plan = sp.reps_plan(proto, ["DOUBLE_PINCH", "REST"])
        pinch = [i for i in plan if i["gesture"] == "DOUBLE_PINCH"]
        rest = [i for i in plan if i["gesture"] == "REST"]
        self.assertEqual([sum(i["kind"] == k for i in pinch) for k in ("ACTIVE", "RESET")], [15, 15])
        self.assertEqual(len(rest), 15)
        self.assertTrue(all(i["duration_s"] == 3.0 for i in rest))
        self.assertTrue(all(i["duration_s"] == (2.5 if i["kind"] == "ACTIVE" else 2.0) for i in pinch))
        self.assertEqual([(i["gesture"], i["rep"]) for i in plan if i.get("intro")], [("DOUBLE_PINCH", 1), ("REST", 1)])

    def test_free_plan_speeds(self):
        """Every activity at SLOW, NORMAL, FAST in that order, exactly 10 s each, labelled FREE_<ACT>_<SPEED>."""
        proto = sp.load_studio(P("studio_free.json"))
        gs = ["DOUBLE_PINCH", "FLICK_UP"]
        for posture in ("SITTING", "STANDING", "WALKING"):
            for seed in range(10):
                plan = sp.free_plan(proto, posture, gs, None, random.Random(seed))
                acts = proto["activities"][posture]
                self.assertEqual(len(plan), 4 * len(acts))
                for k in range(0, len(plan), 4):
                    *speeds, pr = plan[k:k + 4]
                    a = speeds[0]["activity"]
                    self.assertIn(a, acts)
                    self.assertEqual([(i["label"], i["kind"], i["duration_s"], i["speed"], i["banner"]) for i in speeds],
                                     [(f"FREE_{a}_{sp_}", "FREE", 10, sp_, sp_) for sp_ in ("SLOW", "NORMAL", "FAST")])
                    self.assertEqual((pr["kind"], pr["duration_s"], pr["prompt_at_s"]), ("PROMPTED", 4.0, 0.5))
                    self.assertIn(pr["gesture"], gs)
                    self.assertEqual(pr["label"], "PROMPTED_" + pr["gesture"])
                self.assertEqual(sorted(i["activity"] for i in plan[::4]), sorted(acts))  # each activity once

    def test_free_plan_needs_gestures(self):
        proto = sp.load_studio(P("studio_free.json"))
        with self.assertRaises(AssertionError):
            sp.free_plan(proto, "SITTING", [], 5, random.Random(1))

    def test_dot_plan(self):
        """Per direction: centre hold, then SLOW / NORMAL / FAST for exactly 10 s each; 4 directions add a gesture trial."""
        proto = sp.load_studio(P("studio_dot.json"))
        gs = ["DOUBLE_PINCH", "FLICK_UP"]
        for seed in range(20):
            plan = sp.dot_plan(proto, gs, random.Random(seed))
            starts = [n for n, i in enumerate(plan) if i["label"] == "DOT_HOLD"]
            self.assertEqual(len(starts), 8)
            gesture_trials = 0
            for n0, n1 in zip(starts, starts[1:] + [len(plan)]):
                h0, *speeds = plan[n0:n0 + 4]
                extra = plan[n0 + 4:n1]
                self.assertEqual((h0["kind"], h0["duration_s"]), ("DOT_HOLD", 2.0))
                d = speeds[0]["label"][len("DOT_"):-len("_SLOW")]
                self.assertEqual([(i["label"], i["kind"], i["duration_s"], i["speed_px_s"], i["banner"]) for i in speeds],
                                 [(f"DOT_{d}_{k}", "DOT", 10, v, k) for k, v in (("SLOW", 80), ("NORMAL", 150), ("FAST", 250))])
                self.assertTrue(all(i["oscillate"] for i in speeds))
                if extra:
                    gesture_trials += 1
                    g = extra[0]
                    self.assertIn(g["gesture"], gs)
                    self.assertGreaterEqual(g["duration_s"] - g["prompt_at_s"], 2.5)
                    self.assertIn(g["label"], ("DOT_HOLD_" + g["gesture"], f"DOT_MOVE_{d}_{g['gesture']}"))
                    if g["label"].startswith("DOT_MOVE_"):
                        self.assertEqual((g["speed_px_s"], extra[1]["kind"]), (80, "DOT_RETURN"))
            self.assertEqual(gesture_trials, 4)
        fwd = next(i for i in plan if i["label"] == "DOT_FORWARD_SLOW")
        right = next(i for i in plan if i["label"] == "DOT_RIGHT_FAST")
        self.assertLess(fwd["to_xy"][1], 0)  # FORWARD is up on screen
        self.assertGreater(right["to_xy"][0], 0)

    def test_target_state(self):
        """An oscillating dot goes out and back at constant speed; a hold stays put."""
        proto = {**sp.load_studio(P("studio_dot.json")), "gesture_share": 0}
        plan = sp.dot_plan(proto, ["DOUBLE_PINCH"], random.Random(1))
        mv = next(i for i in plan if i["label"] == "DOT_RIGHT_SLOW")  # 240 px at 80 px/s: out 3 s, back 3 s
        self.assertEqual(sp.target_state(mv, 0), (0.0, 0.0, 80.0, 0.0))
        self.assertEqual(sp.target_state(mv, 1.5), (120.0, 0.0, 80.0, 0.0))
        self.assertEqual(sp.target_state(mv, 3.0)[:2], (240.0, 0.0))
        self.assertEqual(sp.target_state(mv, 4.5), (120.0, 0.0, -80.0, 0.0))
        self.assertEqual(sp.target_state(mv, 6.0)[:2], (0.0, 0.0))
        self.assertTrue(all(0 <= sp.target_state(mv, t / 10)[0] <= 240 for t in range(101)))
        self.assertEqual(sp.target_state(plan[0], 1.0)[2:], (0, 0))

    def test_full_gesture_list(self):
        """Original gestures kept, movements under the older protocol's label names, 6 new labels, each with an
        intended action and step-by-step instruction; no duplicates."""
        p = sp.load_studio(P("studio_gestures.json"))
        allg = p["gestures"] + p["spares"]
        self.assertEqual(len(allg), len(set(allg)))
        original = ["DOUBLE_PINCH", "FLICK_UP", "FLICK_DOWN", "DOUBLE_ROTATION", "REST", "SINGLE_PINCH", "FIST_CLENCH",
                    "FLICK_LEFT", "FLICK_RIGHT", "DOUBLE_TAP"]
        self.assertEqual(allg[:10], original)
        old = json.load(open(P("reps_default.json"), encoding="utf-8"))["sequence"]
        moves = ["FORWARD", "BACKWARD", "FORWARD_RIGHT", "FORWARD_LEFT", "BACKWARD_RIGHT", "BACKWARD_LEFT"]
        self.assertTrue(set(moves) <= set(allg) and set(moves) <= set(old))  # same names as the existing recordings
        new = ["FIST_CLENCH_HOLD", "RELEASE_FIST", "TRIPLE_PINCH", "LONG_PINCH", "CLOCKWISE_ROTATION", "ANTICLOCKWISE_ROTATION"]
        self.assertTrue(set(new) <= set(allg))
        self.assertEqual(p["gestures"], ["DOUBLE_PINCH", "FLICK_UP", "FLICK_DOWN", "DOUBLE_ROTATION", "REST"])  # ticked by default
        actions = {"FORWARD": "Cursor up", "BACKWARD": "Cursor down", "FIST_CLENCH_HOLD": "Drag an object (hold)",
                   "RELEASE_FIST": "Drop / release the object", "SINGLE_PINCH": "Right click", "DOUBLE_PINCH": "Left click",
                   "DOUBLE_TAP": "Double click", "FLICK_UP": "Scroll up", "FLICK_DOWN": "Scroll down",
                   "FLICK_LEFT": "Previous page", "FLICK_RIGHT": "Next page", "CLOCKWISE_ROTATION": "Zoom in",
                   "ANTICLOCKWISE_ROTATION": "Zoom out", "DOUBLE_ROTATION": "Toggle control mode ON/OFF",
                   "TRIPLE_PINCH": "Copy", "LONG_PINCH": "Paste"}
        for g, act in actions.items():
            self.assertEqual(p["actions"][g], act, g)
        for g in ("FORWARD_RIGHT", "FORWARD_LEFT", "BACKWARD_RIGHT", "BACKWARD_LEFT"):
            self.assertTrue(p["actions"][g].startswith("Diagonal cursor movement"), g)
        for g in allg:  # numbered steps for a first-timer
            self.assertTrue(p["instructions"][g].startswith("1. ") and "\n2. " in p["instructions"][g], g)
            self.assertIn(g, p["actions"])
        plan = sp.reps_plan(p, new + moves)  # every new label is collected like the others: 15 reps (+ RESET)
        for g in new + moves:
            self.assertEqual(sum(1 for i in plan if i["gesture"] == g and i["kind"] == "ACTIVE"), 15, g)

    def test_bad_label_rejected(self):
        with open(P("studio_gestures.json"), encoding="utf-8") as f:
            d = json.load(f)
        d["gestures"] = ["pinch"]
        d["sequence"] = ["pinch"]
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "bad.json")
            with open(p, "w") as f:
                json.dump(d, f)
            with self.assertRaises(AssertionError):
                sp.load_studio(p)


class LiveDotTests(unittest.TestCase):
    _prof = None

    @classmethod
    def _profile(cls):
        """A valid version-2 profile from a synthetic session with the watch axes equal to the body axes."""
        if cls._prof is None:
            sys.path.insert(0, REPO)
            from control import calibration as cal
            from tests.test_control import Step4CalibrationTests as T
            t = T("test_restrap_needs_recalibration_and_direction_check")
            cls._prof = cal.calibrate(t._session((1.0, 0.0, 0.0, 0.0)).samples, "P001")
        return cls._prof

    def _dot(self):
        from control import calibration as cal
        import studio_live
        root = tempfile.mkdtemp()
        cal.save_profile(self._profile(), root)
        return studio_live.LiveDot.for_participant("P001", root)

    @staticmethod
    def _feed(dot, seconds, acc, t0=0):
        n = int(seconds * 100)
        for k in range(n):
            t = t0 + k * 10_000_000
            a = acc(k / 100)
            dot.add("gyro", t, 0, 0.0, 0.0, 0.0)
            dot.add("acc", t, 0, *a)
        return t0 + n * 10_000_000

    def test_livedot_requires_profile(self):
        sys.path.insert(0, REPO)
        import studio_live
        self.assertIsNone(studio_live.LiveDot.for_participant("P999", tempfile.mkdtemp()))

    def test_livedot_still_is_zero(self):
        dot = self._dot()
        self._feed(dot, 3.0, lambda t: (1.13, -1.13, 9.69))
        self.assertEqual(dot.screen_velocity(), (0.0, 0.0))

    def test_livedot_right_push(self):
        import numpy as np
        dot = self._dot()
        t = self._feed(dot, 3.0, lambda t: (0.0, 0.0, 9.80665))
        right = np.array(self._profile()["axes"]["right"])
        self.assertGreater(right[0], 0.99)                                  # identity mount
        seen = []                                                           # a smooth 0.5 s push (half sine), read each frame
        for k in range(50):
            tt = t + k * 10_000_000
            dot.add("gyro", tt, 0, 0.0, 0.0, 0.0)
            dot.add("acc", tt, 0, *(right * 2.0 * math.sin(math.pi * k / 50) + (0.0, 0.0, 9.80665)))
            seen.append(dot.screen_velocity())
        vx, vy = max(seen, key=lambda v: v[0])                              # the peak frame of the pulse
        self.assertGreater(vx, 0)
        self.assertLess(abs(vy), vx / 3)


class StudioSessionTests(unittest.TestCase):
    def test_selftest_passes(self):
        import subprocess
        r = subprocess.run([sys.executable, os.path.join(REPO, "tools", "studio.py"), "--selftest"],
                           capture_output=True, text=True, timeout=300, cwd=REPO)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("studio selftest OK", r.stdout)


class StudioGuiTests(unittest.TestCase):
    """The setup-panel guards and End early, on a withdrawn Tk window. P001 has a calibration profile, P002 has none."""

    def setUp(self):
        import tkinter as tk
        try:
            self.win = tk.Tk()
        except tk.TclError as e:
            self.skipTest(f"no display: {e}")
        self.win.withdraw()
        self.root, self.cal = tempfile.mkdtemp(), tempfile.mkdtemp()
        with open(os.path.join(self.root, "participants.csv"), "w") as f:
            f.write("id,created,wrist,handedness,age_band\nP001,x,left,right,\nP002,x,right,right,\n")
        prof = LiveDotTests._profile()  # (puts the repo on sys.path)
        from control import calibration as cal
        cal.save_profile(prof, self.cal)

    def tearDown(self):
        self.win.destroy()

    def _app(self, *extra):
        import studio, studio_gui
        app = studio_gui.App(self.win, studio.parser().parse_args(
            ["--root", self.root, "--cal-root", self.cal, "--watch", "127.0.0.1", *extra]))
        app.quiet = True  # no dialogs or beeps
        return app

    def test_walking_greys_out_reps_and_dot(self):
        app = self._app()
        app.v_mode.set("DOT")
        app.v_posture.set("WALKING")
        self.assertEqual({m: rb.instate(["disabled"]) for m, rb in app.rb_mode.items()},
                         {"REPS": True, "FREE": False, "DOT": True})
        self.assertEqual(app.v_mode.get(), "FREE")
        app.v_posture.set("SITTING")
        self.assertFalse(any(rb.instate(["disabled"]) for rb in app.rb_mode.values()))

    def test_show_my_dot_needs_a_profile(self):
        app = self._app()
        for pid, enabled in (("P002", False), ("P001", True), ("P9", False)):
            app.v_pid.set(pid)
            self.assertEqual(app.cb_live.instate(["!disabled"]), enabled, pid)
            self.assertEqual(app.v_live_note.get(), "" if enabled else "Calibrate this participant first", pid)

    def _start(self, mode, until, *extra, setup=None):
        """Start a session against an in-process fake watch; pump the Tk loop until until(app) holds."""
        import socket, threading, time
        import fake_watch
        wsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        wsock.bind(("127.0.0.1", 0))
        stop = threading.Event()
        threading.Thread(target=fake_watch.run, args=(stop, wsock), daemon=True).start()
        self.addCleanup(lambda: (stop.set(), time.sleep(0.05), wsock.close()))
        app = self._app("--port", "0", "--ctrl-port", str(wsock.getsockname()[1]), *extra)
        app.v_pid.set("P001")
        app.v_name.set("Tanishka")
        app.v_mode.set(mode)
        app.v_live.set(mode == "DOT")
        if setup:
            setup(app)
        if not app.v_sess.get():
            app.v_sess.set("1")
        app.start()
        self._pump(app, until, mode)
        return app, app.s

    def _pump(self, app, until, what=""):
        import time
        t0 = time.time()
        while not until(app):
            self.assertLess(time.time() - t0, 30, f"{what} never reached the wanted state")
            self.win.update()
            time.sleep(0.005)

    def _end_early_twice(self, app, s):
        """End early twice; while the session closes, also click End early again and let due ticks run."""
        closes, orig = [], s.close

        def close(*a, **kw):  # (runs on the save thread)
            closes.append(1)
            return orig(*a, **kw)
        s.close = close
        app.end_early()
        app.end_early()
        import time
        t0 = time.time()
        while not app.b_start.instate(["!disabled"]):  # saving: the window stays responsive; clicks find no session
            app.end_early()
            app.on_close()  # refused while saving: the window stays open
            self.win.update()
            self.assertLess(time.time() - t0, 30, "save never finished")
            time.sleep(0.01)
        self.assertEqual(len(closes), 1)
        self.assertIsNone(app.s)

        def read(*p):
            with open(os.path.join(s.dir, *p)) as f:
                return f.read()
        import csv
        ev = list(csv.DictReader(read("raw", "events.csv").splitlines()))
        starts = [e["block_id"] for e in ev if e["phase"] == "block" and e["event"] == "start"]
        ends = [e["block_id"] for e in ev if e["phase"] == "block" and e["event"] == "end"]
        self.assertEqual(starts, ends)
        blocks = list(csv.DictReader(read("metadata", "blocks.csv").splitlines()))
        self.assertEqual([b["block_id"] for b in blocks], starts)
        return json.loads(read("metadata", "session_metadata.json")), blocks, read

    def test_end_early_mid_dot_writes_ended_early(self):
        app, s = self._start("DOT", lambda app: app.s.blocks and app.blk)  # inside the first move, mid-trial
        meta, blocks, read = self._end_early_twice(app, s)
        self.assertEqual((meta["status"], meta["mode"], meta["simulated"], meta["live_dot_shown"]),
                         ("ended_early", "DOT", True, True))
        self.assertEqual([(b["kind"], b["completed"]) for b in blocks], [("DOT_HOLD", "1"), ("DOT", "0")])
        self.assertGreater(len(read("raw", "target.csv").splitlines()), 10)

    def test_participant_information_fields(self):
        """ID, name, typed session number and description: separate fields, shown during the session, saved."""
        def setup(app):
            self.assertEqual(app.suggest_pid(), "P3")  # after P001, P002
            app.v_pid.set("P1")
            app.v_name.set("Tanishka")
            self.assertEqual(app.v_sess.get(), "")  # never generated: the operator types it
            app.v_sess.set("4")
            app.t_desc.insert("1.0", "Baseline, sitting\nquiet room")
            self.assertTrue(app.nf.winfo_manager())  # P1 is new: hand / age fields shown
        app, s = self._start("DOT", lambda a: a.s.blocks and a.ticks > 12, setup=setup)
        self.assertIn("P1 · Tanishka · Session 4", app.v_prog.get())
        self.assertEqual(os.path.relpath(s.dir, self.root), os.path.join("P1_Tanishka", "Session_4"))
        self.assertEqual((app.v_pid.get(), app.v_name.get(), app.v_sess.get()), ("P1", "Tanishka", "4"))
        app.t_desc.insert("end", " - edited while recording")  # the description stays editable
        meta, _, _ = self._end_early_twice(app, s)
        self.assertEqual((meta["session_number"], meta["session_description"]),
                         (4, "Baseline, sitting\nquiet room - edited while recording"))
        self.assertEqual(app.v_sess.get(), "4")  # not advanced automatically
        errors = []
        app.error = lambda title, msg: errors.append(msg)
        app.start()  # Session 4 of P1 exists now: refused, nothing recorded
        self.assertTrue(errors and "Session 4 already exists" in errors[-1])
        self.assertIsNone(app.s)
        for bad in ("", "0", "two"):
            app.v_sess.set(bad)
            app.start()
            self.assertIn("Enter the session number", errors[-1])
        app.v_pid.set("P2")
        app.v_name.set("Kashish")
        app.v_sess.set("4")  # the same number for another participant is fine
        app.v_pid.set("P1")
        self.assertEqual(app.v_name.get(), "Tanishka")  # a stored ID fills in its name

    def test_exactly_15_reps_with_late_and_lost_data(self):
        """1.5 s late delivery and one rep with no data: every gesture still ends with exactly 15 accepted reps."""
        import time
        relay = LateRelay(1.5)
        self.addCleanup(relay.close)
        app = self._app("--port", "0", "--ctrl-port", str(relay.port), "--scale", "0.2")
        app.v_pid.set("P1")
        app.v_name.set("Tanishka")
        app.v_sess.set("1")
        app.v_mode.set("REPS")
        for g, v in app.g_vars.items():
            v.set(g in ("DOUBLE_PINCH", "REST"))
        app.start()
        s, t0, lost = app.s, time.time(), None
        while app.s is s:
            blk = app.blk
            if lost is None and blk and blk["kind"] == "ACTIVE" and blk["gesture"] == "DOUBLE_PINCH" and blk["rep"] == 3:
                lost = blk["block_id"]  # only this first attempt at rep 3 loses its data
            relay.drop = bool(blk and blk["block_id"] == lost)
            self.assertLess(time.time() - t0, 300, "session never finished")
            self.win.update()
            time.sleep(0.005)
        while app.saving:  # saved off the Tk thread
            self.win.update()
            time.sleep(0.01)
        meta = json.load(open(os.path.join(s.dir, "metadata", "session_metadata.json")))
        q = json.load(open(os.path.join(s.dir, "metadata", "quality_report.json")))
        self.assertEqual(meta["status"], "complete")
        self.assertEqual(q["usable_reps_per_gesture"], {"DOUBLE_PINCH": 15, "REST": 15})
        import csv
        blocks = list(csv.DictReader(open(os.path.join(s.dir, "metadata", "blocks.csv"))))
        active = [(b["gesture"], b["rep"]) for b in blocks if b["kind"] == "ACTIVE"]
        self.assertEqual(sorted(active), sorted({(g, str(r)) for g in ("DOUBLE_PINCH", "REST") for r in range(1, 16)}))
        self.assertGreaterEqual(sum(b["kind"] == "SUPERSEDED" for b in blocks), 1)  # the data-less rep 3, repeated
        self.assertEqual(meta["superseded_blocks"], [int(b["block_id"]) for b in blocks if b["kind"] == "SUPERSEDED"])

    def test_lost_watch_pauses_instead_of_looping(self):
        """Reps keep losing their data: after 3 in a row the session pauses with an instruction (no silent loop)."""
        import time
        relay = LateRelay(0.0)
        self.addCleanup(relay.close)
        app = self._app("--port", "0", "--ctrl-port", str(relay.port), "--scale", "0.2")
        app.v_pid.set("P1")
        app.v_name.set("T")
        app.v_sess.set("1")
        app.v_mode.set("REPS")
        app.start()
        self._pump(app, lambda a: a.s.blocks, "first rep")
        t0 = time.time()
        while not app.paused:  # connected, but every GO window loses its data
            relay.drop = bool(app.blk and app.blk["kind"] == "ACTIVE")
            self.assertLess(time.time() - t0, 60, "never paused")
            self.win.update()
            time.sleep(0.005)
        relay.drop = False
        self.assertEqual(app.fails, 3)
        self.assertIn("3 reps in a row lost watch data", app.v["instr"].get())
        relay.drop = True  # and with no data at all the screen says so (it does not freeze silently)
        t0 = time.time()
        while app.s.watch_status()[0]:
            self.assertLess(time.time() - t0, 10)
            self.win.update()
            time.sleep(0.005)
        app.toggle_pause()  # Resume
        for _ in range(30):
            self.win.update()
            time.sleep(0.01)
        self.assertEqual(app.v["stat"].get(), "WAITING FOR WATCH")
        self.assertIn("NO DATA", app.v_stream.get())
        self._end_early_twice(app, app.s)

    def test_wrist_is_chosen_per_session(self):
        with open(os.path.join(self.root, "participants.csv")) as f:
            before = f.read()

        def setup(app):
            for pid, wrist in (("P002", "right"), ("P001", "left")):
                app.v_pid.set(pid)
                self.assertEqual(app.v_wrist.get(), wrist, pid)  # defaults to the registered wrist
            self.assertTrue(app.cb_pid.winfo_manager() and app.nf.winfo_manager() == "")  # known ID: no new-person fields
            app.v_wrist.set("right")
        app, s = self._start("DOT", lambda app: app.s.blocks, setup=setup)
        self.assertEqual((s.meta["wrist"], app.wrist), ("right", "right"))
        meta, _, _ = self._end_early_twice(app, s)
        self.assertEqual(meta["metadata"]["wrist"], "right")
        self.assertIn("plan", meta)
        with open(os.path.join(self.root, "participants.csv")) as f:
            self.assertEqual(f.read(), before)  # the registered wrist is unchanged

    def test_free_speeds_with_banners(self):
        """FREE: SLOW, NORMAL, FAST blocks of the same activity, each after its speed banner (banner time not recorded)."""
        app, s = self._start("FREE", lambda a: a.phase == "banner", "--scale", "0.2")
        self.assertEqual(app.prompt.cget("text").split("\n")[0], "SLOW")  # the first banner names the speed
        self._pump(app, lambda a: len(a.s.blocks) >= 4, "four blocks")
        meta, blocks, _ = self._end_early_twice(app, s)
        act = s.plan[0]["activity"]
        self.assertEqual([b["label"] for b in blocks[:4]],
                         [f"FREE_{act}_SLOW", f"FREE_{act}_NORMAL", f"FREE_{act}_FAST", s.plan[3]["label"]])
        self.assertTrue(blocks[3]["label"].startswith("PROMPTED_"))
        gaps = [(int(b2["start_laptop_ns"]) - int(b1["end_laptop_ns"])) / 1e9 for b1, b2 in zip(blocks[:3], blocks[1:3])]
        self.assertTrue(all(g >= 3 * 0.2 * 0.9 for g in gaps), gaps)  # the 3 s banner (x0.2) sits between, unrecorded
        self.assertEqual([i["label"] for i in meta["plan"]], [i["label"] for i in s.plan])
        self.assertNotIn("minutes", meta)

    def test_redo_unlimited_keeps_every_attempt(self):
        """Sidebar Redo any number of times (during or after a rep): every attempt kept, only the final one trains."""
        import csv, time
        from unittest import mock
        import studio_gui
        orig = studio_gui.reps_plan
        with mock.patch.object(studio_gui, "reps_plan", lambda proto, g: orig({**proto, "reps": 3}, ["DOUBLE_PINCH"])):
            app, s = self._start("REPS", lambda a: a.phase == "active", "--scale", "0.2")
        for _ in range(2):  # twice during the rep: each time that attempt is repeated once it ends
            self.assertTrue(app.b_redo.instate(["!disabled"]))
            first = app.blk["block_id"]
            app.redo()
            self._pump(app, lambda a: a.phase == "active" and a.blk["block_id"] != first, "the redo attempt")
        self._pump(app, lambda a: a.phase == "reset", "the reset after attempt 3")
        app.redo()  # and once after it, during its RESET
        t0 = time.time()
        while app.s is s:
            self.assertLess(time.time() - t0, 60)
            self.win.update()
            time.sleep(0.005)
        while app.saving:
            self.win.update()
            time.sleep(0.01)
        meta = json.load(open(os.path.join(s.dir, "metadata", "session_metadata.json")))
        rep1 = [(a["attempt"], a["status"]) for a in meta["attempts"] if a["rep"] == 1]
        self.assertEqual(rep1, [(1, "redone"), (2, "redone"), (3, "redone"), (4, "final")])
        self.assertEqual(sorted((a["rep"], a["status"]) for a in meta["attempts"] if a["status"] == "final"),
                         [(1, "final"), (2, "final"), (3, "final")])  # still exactly 3 final reps
        q = json.load(open(os.path.join(s.dir, "metadata", "quality_report.json")))
        self.assertEqual(q["usable_reps_per_gesture"], {"DOUBLE_PINCH": 3})
        segs = os.listdir(os.path.join(s.dir, "segments"))
        ids = {a["block_id"] for a in meta["attempts"]}
        self.assertEqual(len([f for f in segs if f.startswith("DOUBLE_PINCH_")]), len(ids))  # one file per attempt
        redone = {a["block_id"] for a in meta["attempts"] if a["status"] != "final"}
        import block_session, studio
        block_session.rebuild_combined(self.root, include_simulated=True)  # (simulated sessions are left out by default)
        studio.split_review(self.root)
        train = list(csv.DictReader(open(os.path.join(self.root, "combined_labelled.csv"))))
        review = list(csv.DictReader(open(os.path.join(self.root, "review_redone_attempts.csv"))))
        self.assertFalse({int(r["block_id"]) for r in train if r["kind"] in ("ACTIVE", "SUPERSEDED")} & redone)
        self.assertEqual({int(r["block_id"]) for r in review}, redone)

    def test_free_waits_and_redoes_a_block_when_watch_data_stops(self):
        """FREE / DOT: data stops mid-block (Stop pressed, Wi-Fi lost): the screen waits, that block is recorded again
        once data is back, and no block without data counts."""
        import csv, time
        relay = LateRelay(0.0)
        self.addCleanup(relay.close)
        app = self._app("--port", "0", "--ctrl-port", str(relay.port), "--scale", "0.2")
        app.v_pid.set("P1")
        app.v_name.set("T")
        app.v_sess.set("1")
        app.v_mode.set("FREE")
        app.start()
        s = app.s
        self._pump(app, lambda a: a.phase == "block" and a.it["kind"] == "FREE" and len(a.s.blocks) == 1, "block 2")
        cut = app.blk["block_id"]
        relay.drop = True  # the watch goes silent for 5 s
        t0 = time.time()
        while time.time() - t0 < 5:
            self.win.update()
            time.sleep(0.005)
        self.assertEqual((app.phase, app.blk), ("wait", None))  # waiting, not recording empty blocks
        self.assertIn("WAITING FOR WATCH", app.v["stat"].get())
        relay.drop = False
        self._pump(app, lambda a: len(a.s.blocks) >= cut + 2, "the redo of the cut block")
        meta, blocks, _ = self._end_early_twice(app, s)
        cut_label = next(b["label"] for b in blocks if int(b["block_id"]) == cut)
        self.assertIn(cut, meta["superseded_blocks"])
        kept_after = [b["label"] for b in blocks if int(b["block_id"]) > cut and int(b["block_id"]) not in meta["superseded_blocks"]]
        self.assertEqual(kept_after[0], cut_label)  # the cut block is the next one recorded for keeps
        q = json.load(open(os.path.join(s.dir, "metadata", "quality_report.json")))
        counted = [b for b in q["blocks"] if b["block_id"] not in meta["superseded_blocks"] and b["block_id"] != len(blocks)]
        self.assertTrue(all(b["n_acc"] > 0 for b in counted), counted)

    def test_written_instruction_before_each_gesture(self):
        """No demonstration: each gesture's written instruction shows before its first rep only, then 3-2-1;
        the instruction stays on screen during the reps."""
        from unittest import mock
        import studio_gui
        orig = studio_gui.reps_plan
        with mock.patch.object(studio_gui, "reps_plan", lambda proto, g: orig({**proto, "reps": 2}, ["DOUBLE_PINCH", "FLICK_UP"])):
            app, s = self._start("REPS", lambda a: a.phase == "intro", "--scale", "0.2")
        instr = s.proto["instructions"]
        seen = []  # (gesture, rep) of every intro shown, with what it said
        last = None
        while len(s.blocks) < 8:
            if app.phase == "intro" and (app.it["gesture"], app.it["rep"]) != last:
                last = (app.it["gesture"], app.it["rep"])
                seen.append((*last, app.v["stat"].get(), app.v["big"].get(), app.v["instr"].get()))
            if app.phase == "active":
                self.assertEqual(app.v["instr"].get(), app.how_to(app.it["gesture"]))  # still visible while recording
            self.win.update()
        self.assertEqual(seen, [("DOUBLE_PINCH", 1, "HOW TO DO IT", "DOUBLE PINCH", app.how_to("DOUBLE_PINCH")),
                                ("FLICK_UP", 1, "HOW TO DO IT", "FLICK UP", app.how_to("FLICK_UP"))])
        self.assertIn("Left click", app.how_to("DOUBLE_PINCH"))
        self.assertTrue(app.how_to("FLICK_UP").endswith(instr["FLICK_UP"]))
        self.assertFalse(hasattr(app, "demo"))  # no demonstration widget any more
        self._end_early_twice(app, s)

    def test_guide_and_new_gestures_are_collected(self):
        """Before a session the guide lists every gesture with its action; new labels record and save like the others."""
        import csv
        from unittest import mock
        import studio_gui
        orig = studio_gui.reps_plan
        new = ["FIST_CLENCH_HOLD", "RELEASE_FIST", "TRIPLE_PINCH", "LONG_PINCH", "CLOCKWISE_ROTATION",
               "ANTICLOCKWISE_ROTATION", "FORWARD", "BACKWARD_LEFT"]
        app = self._app()
        self.assertTrue(app.f_guide.winfo_manager())  # shown before a session
        text = app.guide.get("1.0", "end")
        for g in app.gp["gestures"] + app.gp["spares"]:
            self.assertIn(app.disp(g), text)
            self.assertIn("Intended action: " + app.gp["actions"][g], text)
        self.assertIn("nothing is done on this laptop now", text)
        with mock.patch.object(studio_gui, "reps_plan", lambda proto, g: orig({**proto, "reps": 1}, new)):
            app, s = self._start("REPS", lambda a: a.phase == "intro", "--scale", "0.2")
        self.assertEqual(app.f_guide.winfo_manager(), "")  # hidden during a session
        self._pump(app, lambda a: len(a.s.blocks) >= 2 * len(new) - 1, "all new gestures", )
        meta, blocks, read = self._end_early_twice(app, s)
        self.assertEqual([b["label"] for b in blocks if b["kind"] == "ACTIVE"], new)
        segs = os.listdir(os.path.join(s.dir, "segments"))
        for g in new:
            self.assertTrue(any(f.startswith(g + "_rep01_") for f in segs), g)
        self.assertTrue(app.f_guide.winfo_manager())  # back after the session

    def test_redo_first_rest_rep_requeues_it(self):
        """REST-only session: Redo on block 1 really re-queues REST rep 1 (block_session alone can't for block 1)."""
        from unittest import mock
        import studio_gui
        orig = studio_gui.reps_plan
        with mock.patch.object(studio_gui, "reps_plan", lambda proto, g: orig({**proto, "reps": 2}, ["REST"])):
            app, s = self._start("REPS", lambda app: len(app.s.blocks) == 1 and app.phase != "active", "--scale", "0.2")
        app.redo()
        self.assertEqual(len(s.plan), 3)
        self.assertEqual((s.next_item()["gesture"], s.next_item()["rep"]), ("REST", 1))
        self._end_early_twice(app, s)

    def test_redo_rest_during_next_instruction_replays_rest_intro(self):
        """Redo while the next gesture's instruction shows: the redone REST gets its own intro, not the other gesture's GO."""
        from unittest import mock
        import studio_gui
        orig = studio_gui.reps_plan
        with mock.patch.object(studio_gui, "reps_plan", lambda proto, g: orig({**proto, "reps": 2}, ["REST", "FLICK_UP"])):
            app, s = self._start("REPS", lambda app: app.phase == "intro" and app.it["gesture"] == "FLICK_UP",
                                 "--scale", "0.2")
        self.assertTrue(app.b_redo.instate(["!disabled"]))
        app.redo()
        self.assertEqual((app.phase, s.next_item()["gesture"], s.next_item()["rep"]), ("wait", "REST", 2))
        self._pump(app, lambda app: app.phase in ("intro", "active"), "redo")
        self.assertEqual((app.phase, app.it["gesture"]), ("intro", "REST"))
        self._end_early_twice(app, s)

    def test_end_early_during_reps_countdown(self):
        app, s = self._start("REPS", lambda app: app.phase == "count", "--scale", "0.2")
        meta, blocks, _ = self._end_early_twice(app, s)
        self.assertEqual((meta["status"], meta["mode"], blocks), ("ended_early", "REPS", []))


class LateDataTests(unittest.TestCase):
    """The watch's Wi-Fi delivers in bursts, often seconds late. Neither may look like 'no watch' or an empty plot."""

    def test_short_delivery_gap_is_still_connected(self):
        import types, studio
        from receiver import now_ns
        s = studio.StudioSession.__new__(studio.StudioSession)
        for age_s, ok in ((0.2, True), (1.5, True), (2.9, True), (3.5, False)):
            s.rx = types.SimpleNamespace(offset=123, last_packet_ns=now_ns() - int(age_s * 1e9), stats=lambda: "")
            self.assertEqual(s.watch_status()[0], ok, age_s)
        s.rx = types.SimpleNamespace(offset=None, last_packet_ns=now_ns(), stats=lambda: "")
        self.assertFalse(s.watch_status()[0])  # never synced: not connected

    def test_gyro_plot_minimum_zoom(self):
        """Resting gyro noise (a few mrad/s) is not stretched over the whole plot; movement still fills it."""
        import studio_gui
        self.assertEqual(studio_gui.plot_range([0.002, -0.004, 0.006], "gyro"), (-0.499, 0.501))
        self.assertEqual(studio_gui.plot_range([-3.0, 4.5], "gyro"), (-3.0, 4.5))
        self.assertEqual(studio_gui.plot_range([9.7, 9.8], "acc"), (9.7, 9.8))  # the accelerometer plot is unchanged

    def test_plot_window_follows_the_newest_data(self):
        import studio_gui
        now = 100 * 10**9
        late = [(now - 6 * 10**9 - k * 10**7, "acc", 0.0, 0.0, 9.8) for k in range(800)]  # 8 s of data, 6 s late
        pts, ref, delay = studio_gui.plot_window(late, now)
        self.assertEqual(ref, now - 6 * 10**9)
        self.assertAlmostEqual(delay, 6.0)
        self.assertTrue(pts and all(ref - 5 * 10**9 <= p[0] <= ref for p in pts))  # last 5 s of what arrived
        self.assertEqual(len(pts), 501)
        self.assertEqual(studio_gui.plot_window([], now), ([], None, None))  # nothing: no fabricated signal


class LateRelay:
    """Between the Studio and a fake watch: pings and pongs pass at once, data packets arrive `delay` s late
    (like the watch's bursty Wi-Fi) and are dropped while `drop` is set."""

    def __init__(self, delay):
        import heapq, socket, threading, time, fake_watch
        self.delay, self.drop, self.stop = delay, False, threading.Event()
        self.w = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.w.bind(("127.0.0.1", 0))
        self.r = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.r.bind(("127.0.0.1", 0))
        self.r.settimeout(0.005)
        self.port = self.r.getsockname()[1]
        threading.Thread(target=fake_watch.run, args=(self.stop, self.w), daemon=True).start()
        q, studio_addr = [], [None]

        def loop():
            while not self.stop.is_set():
                try:
                    data, addr = self.r.recvfrom(65535)
                    if addr == self.w.getsockname():
                        if data.startswith(b"GWG_PONG"):
                            self.r.sendto(data, studio_addr[0])
                        elif not self.drop:
                            heapq.heappush(q, (time.monotonic() + self.delay, id(data), data))
                    else:
                        studio_addr[0] = addr
                        self.r.sendto(data, self.w.getsockname())
                except (socket.timeout, ConnectionResetError):
                    pass
                while q and q[0][0] <= time.monotonic() and studio_addr[0]:
                    self.r.sendto(heapq.heappop(q)[2], studio_addr[0])
        threading.Thread(target=loop, daemon=True).start()

    def close(self):
        import time
        self.stop.set()
        time.sleep(0.05)
        self.w.close()
        self.r.close()


class WatchRefreshTests(unittest.TestCase):
    """After OK on the session summary the laptop tells the watch the session is saved; the watch then clears its
    backup of it. Unconfirmed sessions are kept and sent again later."""

    def _watch(self, answer_from=1, session_reply=None):
        import socket, threading
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        sock.settimeout(0.05)
        got, stop = [], threading.Event()

        def run():
            while not stop.is_set():
                try:
                    data, addr = sock.recvfrom(256)
                except (socket.timeout, OSError):
                    continue
                got.append(data.decode())
                if len(got) >= answer_from:  # a watch that answers from its n-th message on
                    sid = session_reply or data.decode().split()[1]
                    sock.sendto(f"GWG_SAVED_OK {sid}".encode(), addr)
        threading.Thread(target=run, daemon=True).start()
        self.addCleanup(lambda: (stop.set(), sock.close()))
        return sock.getsockname()[1], got

    def test_confirm_saved_retries_until_the_watch_answers(self):
        import studio
        port, got = self._watch(answer_from=2)  # the first message is lost
        self.assertTrue(studio.confirm_saved("127.0.0.1", "P1_Tanishka/Session_3", port=port, wait_s=0.2))
        self.assertEqual(got[:2], ["GWG_SAVED P1_Tanishka/Session_3"] * 2)

    def test_no_answer_or_wrong_session_is_not_confirmed(self):
        import studio
        port, _ = self._watch(answer_from=99)  # watch asleep / stopped: never answers
        self.assertFalse(studio.confirm_saved("127.0.0.1", "P1_T/Session_1", port=port, tries=2, wait_s=0.1))
        port, _ = self._watch(session_reply="P1_T/Session_9")  # an answer about another session does not count
        self.assertFalse(studio.confirm_saved("127.0.0.1", "P1_T/Session_1", port=port, tries=2, wait_s=0.1))

    def test_unconfirmed_sessions_are_kept_and_sent_again(self):
        import threading, types
        from unittest import mock
        import studio_gui
        app = types.SimpleNamespace(acks=[("w", "P1_T/Session_1")], acks_lock=threading.Lock(),
                                    a=types.SimpleNamespace(ctrl_port=5006))
        with mock.patch.object(studio_gui, "confirm_saved", lambda ip, sid, port: False):
            studio_gui.App.send_acks(app)
        self.assertEqual(app.acks, [("w", "P1_T/Session_1")])  # kept: the watch keeps its backup too
        app.acks.append(("w", "P1_T/Session_2"))
        sent = []
        with mock.patch.object(studio_gui, "confirm_saved", lambda ip, sid, port: sent.append(sid) or True):
            studio_gui.App.send_acks(app)
        self.assertEqual((sent, app.acks), (["P1_T/Session_1", "P1_T/Session_2"], []))


class ParticipantStorageTests(unittest.TestCase):
    """ID + name + session: root/<ID>_<Name>/Session_<N>; the ID stays the participant key; old recordings untouched."""

    def _session(self, root, pid, name, blocks=1):
        import socket, threading, time, fake_watch, studio
        from receiver import now_ns
        w = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        w.bind(("127.0.0.1", 0))
        stop = threading.Event()
        threading.Thread(target=fake_watch.run, args=(stop, w), daemon=True).start()
        proto = sp.load_studio(os.path.join(REPO, "protocols", "studio_gestures.json"))
        plan = sp.reps_plan({**proto, "reps": 1, "rep_s": 0.5, "reset_s": 0.3}, ["DOUBLE_PINCH"])[:blocks]
        s = studio.StudioSession(root, pid, {"wrist": "left"}, "REPS", "SITTING", plan, proto, watch_ip="127.0.0.1",
                                 port=0, ctrl_port=w.getsockname()[1], name=name)
        t0 = time.time()
        while not s.watch_status()[0]:
            self.assertLess(time.time() - t0, 5)
            time.sleep(0.05)
        for _ in plan:
            b = s.begin_block()
            while now_ns() < b["end_laptop_ns"]:
                time.sleep(0.02)
            s.end_block(b)
        s.close()
        stop.set()
        time.sleep(0.05)  # the fake watch thread leaves its socket loop before the socket closes
        w.close()
        return s

    def test_folders_sessions_and_metadata(self):
        import csv, hashlib, studio, block_session
        root = tempfile.mkdtemp()
        old = os.path.join(root, "P001", "session_001", "raw")  # an existing recording in the old layout
        os.makedirs(old)
        with open(os.path.join(old, "sensor_stream.csv"), "w") as f:
            f.write("old data\n")
        digest = hashlib.md5(open(os.path.join(old, "sensor_stream.csv"), "rb").read()).hexdigest()

        self.assertEqual(studio.participant_folder("P1", "Tanishka"), "P1_Tanishka")
        self.assertEqual(studio.participant_folder("P3", " Ana  Maria "), "P3_Ana_Maria")
        for pid, name in (("1", "Tanishka"), ("P1", ""), ("P1", "../x")):
            with self.assertRaises(ValueError):
                studio.participant_folder(pid, name)

        s1 = self._session(root, "P1", "Tanishka")
        s2 = self._session(root, "P1", "Tanishka")
        s3 = self._session(root, "P2", "Kashish")
        self.assertEqual(os.path.relpath(s1.dir, root), os.path.join("P1_Tanishka", "Session_1"))
        self.assertEqual(os.path.relpath(s2.dir, root), os.path.join("P1_Tanishka", "Session_2"))
        self.assertEqual(os.path.relpath(s3.dir, root), os.path.join("P2_Kashish", "Session_1"))
        m = json.load(open(os.path.join(s2.dir, "metadata", "session_metadata.json")))
        self.assertEqual((m["participant"], m["participant_id"], m["participant_name"], m["session_number"]),
                         ("P1", "P1", "Tanishka", 2))  # the ID (not P1_Tanishka) stays the participant key
        self.assertEqual(m["metadata"]["participant_folder"], "P1_Tanishka")
        seg = next(f for f in os.listdir(os.path.join(s1.dir, "segments")))
        rows = list(csv.DictReader(open(os.path.join(s1.dir, "segments", seg))))
        self.assertTrue(rows and {r["participant"] for r in rows} == {"P1"})
        with self.assertRaises(ValueError):  # P1 is Tanishka: another name for the same ID is refused
            self._session(root, "P1", "Rahul")
        self.assertFalse(os.path.exists(os.path.join(root, "P1_Rahul")))

        # the existing dataset loader still finds every session (old and new layout); old files untouched
        block_session.rebuild_combined(root, include_simulated=True)
        man = list(csv.DictReader(open(os.path.join(root, "segment_manifest_all.csv"))))
        self.assertEqual({(r["participant"], r["session"]) for r in man},
                         {("P1", "Session_1"), ("P1", "Session_2"), ("P2", "Session_1")})
        self.assertEqual(hashlib.md5(open(os.path.join(old, "sensor_stream.csv"), "rb").read()).hexdigest(), digest)
        with open(os.path.join(root, "participants.csv")) as f:
            self.assertNotIn("Tanishka", f.read())  # participants.csv keeps IDs only, as before


if __name__ == "__main__":
    unittest.main()
