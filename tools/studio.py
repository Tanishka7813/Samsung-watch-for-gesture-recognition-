"""Collection Studio: record labelled Galaxy Watch IMU data from many participants (REPS / FREE / DOT sessions).

    .venv\\Scripts\\python tools\\studio.py --selftest      # simulated watch on localhost, no hardware
    .venv\\Scripts\\python tools\\studio.py --watch IP      # GUI (tools/studio_gui.py)
    .venv\\Scripts\\python tools\\studio.py --watch 127.0.0.1 --root %TEMP%\\studio --autostart DOT --scale 0.1
                                                         # dev: fill the panel, run one session, exit

StudioSession adds to BlockSession: the dot's target path (raw/target.csv), prompt events, and the live dot feed.
"""
import argparse, csv, json, os, random, socket, subprocess, sys, tempfile, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from block_session import BlockSession, REPO  # noqa: E402
from receiver import now_ns, DATA_PORT, CTRL_PORT  # noqa: E402
from studio_plan import MODES, POSTURES, allowed, load_studio, reps_plan, free_plan, dot_plan, target_state  # noqa: E402

STUDIO_VERSION = "studio-1"


class StudioSession(BlockSession):
    def __init__(self, root, pid, meta, mode, posture, plan, proto, watch_ip=None, port=DATA_PORT, ctrl_port=CTRL_PORT,
                 live=None, gestures_ticked=None):
        if not allowed(mode, posture):
            raise AssertionError(f"{mode} is not allowed while {posture}")
        self.live_dot, self.live_dot_error, self._shown = live, None, live is not None  # (BlockSession.live is its sample counter) set before the receiver thread starts
        self.demo_clips = []  # the GUI appends the demo clips it showed
        self.mode, self.posture = mode, posture
        try:
            git = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True, cwd=REPO).stdout.strip()
        except OSError:
            git = ""
        ticked = gestures_ticked if gestures_ticked is not None else list(
            dict.fromkeys(i["gesture"] for i in plan if i["kind"] == "ACTIVE" or "prompt_at_s" in i))
        meta = {**meta, "mode": mode, "posture": posture, "gestures_ticked": ticked,
                "studio_version": f"{git}+{STUDIO_VERSION}"}
        # BlockSession plans reps protocols itself; FREE/DOT protocols have no reps keys, so they go in as "timed" (no plan)
        super().__init__(root, pid, meta, proto if proto.get("mode") == "reps" else {**proto, "mode": "timed"},
                         watch_ip=watch_ip, port=port, ctrl_port=ctrl_port)
        self.proto, self.plan = proto, plan
        self._target = open(os.path.join(self.dir, "raw", "target.csv"), "w", newline="")
        self._target.write("laptop_ns,x,y,vx,vy,phase\n")
        self._write_metadata({"status": "recording", "mode": mode, "posture": posture})

    def _on_sample(self, recv_ns, seq, sensor, t, laptop_ns, x, y, z):
        super()._on_sample(recv_ns, seq, sensor, t, laptop_ns, x, y, z)
        dot = self.live_dot
        if dot and laptop_ns:
            try:
                dot.add(sensor, t, laptop_ns, x, y, z)
            except Exception as e:  # an exception here would kill the receiver thread and stop the raw recording
                self.live_dot, self.live_dot_error = None, repr(e)

    def log_target(self, laptop_ns, x, y, vx, vy, phase):
        if self._target.closed:
            return
        self._target.write(f"{laptop_ns},{x:.2f},{y:.2f},{vx:.2f},{vy:.2f},{phase}\n")

    def prompt(self, block):
        self.mark("prompt", "prompt", block["block_id"], block["gesture"])

    def close(self, ended_early=False, extra=None):
        self._target.close()
        return super().close(ended_early, {"mode": self.mode, "posture": self.posture,
                                           "live_dot_shown": self._shown,
                                           "live_dot_error": self.live_dot_error,
                                           "demo_clips": self.demo_clips, "plan": self.plan, **(extra or {})})


# --- self-test (simulated watch, time-compressed) -------------------------------------------------------------
def selftest():
    import fake_watch

    K = 0.05  # time compression; each block keeps at least MIN_S so the watch still delivers samples
    MIN_S = 0.3

    def squeeze(plan):
        return [{**i, "duration_s": max(i["duration_s"] * K, MIN_S),
                 **({"prompt_at_s": i["prompt_at_s"] * K} if "prompt_at_s" in i else {})} for i in plan]

    def run(root, mode, posture, plan, proto, pause_first_free=False, end_at=None, live=None):
        wsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        wsock.bind(("127.0.0.1", 0))
        fx = {"pause": False}
        stop = threading.Event()
        threading.Thread(target=fake_watch.run, daemon=True,
                         args=(stop, wsock, lambda q: False, lambda: fx["pause"], lambda q: False)).start()
        s = StudioSession(root, "P001", {"wrist": "left"}, mode, posture, plan, proto, watch_ip="127.0.0.1", port=0,
                          ctrl_port=wsock.getsockname()[1], live=live)
        t0 = time.time()
        while not s.watch_status()[0]:
            assert time.time() - t0 < 5, "fake watch never connected"
            time.sleep(0.05)
        first_free = next((n for n, i in enumerate(plan) if i["kind"] == "FREE"), None)
        early = False
        for n, it in enumerate(plan):
            b = s.begin_block()
            prompted = "prompt_at_s" not in it
            while now_ns() < b["end_laptop_ns"]:
                rel = (now_ns() - b["start_laptop_ns"]) / 1e9
                if not prompted and rel >= it["prompt_at_s"]:
                    s.prompt(b)
                    prompted = True
                if "from_xy" in it:
                    s.log_target(now_ns(), *target_state(it, rel), it["kind"])
                fx["pause"] = bool(pause_first_free and n == first_free and 0.1 <= rel < 0.3)
                if n == end_at and rel >= it["duration_s"] / 2:
                    early = True
                    break
                time.sleep(1 / 60)
            fx["pause"] = False
            s.end_block(b, completed=not early)
            if early:
                break
        report = s.close(ended_early=early)
        stop.set()
        return s, report, first_free

    def check(s, plan, n_done, early=False):
        d = s.dir
        blocks = list(csv.DictReader(open(os.path.join(d, "metadata", "blocks.csv"))))
        assert [(b["label"], b["kind"]) for b in blocks] == [(i["label"], i["kind"]) for i in plan[:n_done]]  # 1
        man = list(csv.DictReader(open(os.path.join(d, "metadata", "segment_manifest.csv"))))
        for m in man:  # 2
            lo, hi = int(m["start_watch_ns"]), int(m["end_watch_ns"])
            rows = list(csv.DictReader(open(os.path.join(d, m["file"]))))
            assert rows and all(lo <= int(r["timestamp_ns"]) < hi for r in rows), m["file"]
        win = {b["block_id"]: (int(b["start_laptop_ns"]), int(b["end_laptop_ns"])) for b in blocks}
        events = list(csv.DictReader(open(os.path.join(d, "raw", "events.csv"))))
        prompts = [e for e in events if e["event"] == "prompt"]
        assert len(prompts) == sum("prompt_at_s" in i for i in plan[:n_done]) or early, prompts
        for e in prompts:  # 3
            assert win[e["block_id"]][0] <= int(e["laptop_ns"]) < win[e["block_id"]][1], e
        w = sorted(win.values())
        assert all(a[1] <= b[0] for a, b in zip(w, w[1:]))  # 4
        tg = list(csv.DictReader(open(os.path.join(d, "raw", "target.csv"))))
        ts = [int(r["laptop_ns"]) for r in tg]
        assert all(a < b for a, b in zip(ts, ts[1:]))  # 5
        for b in blocks:
            if b["kind"].startswith("DOT"):
                assert any(win[b["block_id"]][0] <= t < win[b["block_id"]][1] for t in ts), b
        meta = json.load(open(os.path.join(d, "metadata", "session_metadata.json")))
        assert meta["mode"] == s.mode and meta["posture"] == s.posture and meta["simulated"] is True  # 6
        assert meta["status"] == ("ended_early" if early else "complete"), meta["status"]  # 8
        assert len(meta["plan"]) >= len(plan), "the plan used is saved"
        return man, tg

    root = tempfile.mkdtemp()
    gest = load_studio(os.path.join(REPO, "protocols", "studio_gestures.json"))
    gest["reps"] = 2
    plan = squeeze(reps_plan(gest, ["DOUBLE_PINCH", "REST"]))
    s, rep, _ = run(root, "REPS", "SITTING", plan, gest)
    man, _ = check(s, plan, len(plan))
    assert s.session == "session_001" and rep["blocks_missing"] == 0, rep
    s2, _, _ = run(root, "REPS", "SITTING", plan, gest)  # 9
    assert s2.session == "session_002"
    print("[SIMULATED] REPS:", len(plan), "blocks, quality", sorted({m["quality"] for m in man}))

    free = load_studio(os.path.join(REPO, "protocols", "studio_free.json"))
    plan = squeeze(free_plan(free, "STANDING", ["DOUBLE_PINCH", "FLICK_UP"], 1, random.Random(1)))
    s, rep, ff = run(root, "FREE", "STANDING", plan, free, pause_first_free=True)
    man, _ = check(s, plan, len(plan))
    assert man[ff]["quality"] != "OK" and float(man[ff]["max_gap_ms"]) > 150, man[ff]  # 7
    s.log_target(now_ns(), 0, 0, 0, 0, "LATE")  # after close: a no-op, not an error
    # a real LiveDot is fed during recording; one that raises must not stop the raw recording
    sys.path.insert(0, REPO)
    from control import calibration as cal
    from tests.test_control import Step4CalibrationTests as T
    import studio_live
    cal_root = tempfile.mkdtemp()
    cal.save_profile(cal.calibrate(T("test_restrap_needs_recalibration_and_direction_check")._session((1.0, 0.0, 0.0, 0.0)).samples,
                                   "P001"), cal_root)
    dot = studio_live.LiveDot.for_participant("P001", cal_root)
    assert dot is not None
    sl, _, _ = run(root, "FREE", "STANDING", plan, free, live=dot)
    meta = json.load(open(os.path.join(sl.dir, "metadata", "session_metadata.json")))
    assert meta["live_dot_shown"] is True and meta["live_dot_error"] is None and sl.live_dot is dot, meta

    class Boom:
        def add(self, *a):
            raise RuntimeError("boom")
    sb, repb, _ = run(root, "FREE", "STANDING", plan, free, live=Boom())
    manb = list(csv.DictReader(open(os.path.join(sb.dir, "metadata", "segment_manifest.csv"))))
    metab = json.load(open(os.path.join(sb.dir, "metadata", "session_metadata.json")))
    assert [m["quality"] for m in manb] == ["OK"] * len(plan) and repb["blocks_missing"] == 0, manb
    assert metab["status"] == "complete" and "boom" in metab["live_dot_error"] and sb.live_dot is None, metab
    assert metab["live_dot_shown"] is True
    s_t = StudioSession(root, "P003", {}, "REPS", "SITTING", [], gest, gestures_ticked=["FLICK_UP"], watch_ip="127.0.0.1", port=0)
    assert s_t.meta["gestures_ticked"] == ["FLICK_UP"]
    s_t.close()
    print("[SIMULATED] FREE:", len(plan), "blocks, paused block:", man[ff]["quality"], man[ff]["notes"])

    dot = load_studio(os.path.join(REPO, "protocols", "studio_dot.json"))
    plan = squeeze(dot_plan(dot, ["DOUBLE_PINCH"], random.Random(1)))
    half = len(plan) // 2
    s, rep, _ = run(root, "DOT", "SITTING", plan, dot, end_at=half)
    man, tg = check(s, plan, half + 1, early=True)
    assert man[-1]["quality"] == "FAIL" and len(man) == half + 1 and tg
    print("[SIMULATED] DOT ended early after", half + 1, "of", len(plan), "blocks;", len(tg), "target rows")

    try:  # 10
        StudioSession(root, "P002", {}, "DOT", "WALKING", [], dot)
        raise SystemExit("DOT WALKING was not refused")
    except AssertionError:
        pass
    print("studio selftest OK ->", root)


def parser():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--watch", help="watch IP (default: broadcast discovery)")
    ap.add_argument("--root", help="participants folder (default data/participants; with --autostart or a 127.x watch "
                                   "a new temp folder)")
    ap.add_argument("--autostart", choices=MODES, help="dev: start one session of this mode, exit when it finishes")
    ap.add_argument("--posture", choices=POSTURES, default="SITTING", help="with --autostart")
    ap.add_argument("--pid", help="with --autostart (default: a new participant)")
    ap.add_argument("--scale", type=float, default=1.0, help="with --autostart: multiply all durations, e.g. 0.1")
    ap.add_argument("--end-early", type=float, help=argparse.SUPPRESS)  # with --autostart: click End early after this many s
    ap.add_argument("--shot", help=argparse.SUPPRESS)  # with --autostart: screenshot of the window mid-session
    ap.add_argument("--cal-root", help=argparse.SUPPRESS)  # calibration profiles folder (tests)
    ap.add_argument("--port", type=int, default=DATA_PORT, help=argparse.SUPPRESS)
    ap.add_argument("--ctrl-port", type=int, default=CTRL_PORT, help=argparse.SUPPRESS)
    return ap


if __name__ == "__main__":
    ap = parser()
    a = ap.parse_args()
    if a.autostart and not allowed(a.autostart, a.posture):
        ap.error(f"{a.autostart} is not allowed while {a.posture}")
    if a.root is None:  # dev runs and practice with the simulated watch (127.x) never write into data/participants
        sim = a.autostart or (a.watch or "").startswith("127.")
        a.root = tempfile.mkdtemp(prefix="studio_") if sim else os.path.join(REPO, "data", "participants")
        if sim:
            print("simulated watch: sessions go to the temp folder", a.root, flush=True)
    if a.selftest:
        selftest()
    else:
        import studio_gui
        studio_gui.gui(a)
