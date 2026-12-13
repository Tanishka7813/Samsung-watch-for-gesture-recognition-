"""Collection Studio: record labelled Galaxy Watch IMU data from many participants (REPS / FREE / DOT sessions).

    .venv\\Scripts\\python tools\\studio.py --selftest      # simulated watch on localhost, no hardware
    .venv\\Scripts\\python tools\\studio.py --watch IP      # GUI (tools/studio_gui.py)
    .venv\\Scripts\\python tools\\studio.py --watch 127.0.0.1 --root %TEMP%\\studio --autostart DOT --scale 0.1
                                                         # dev: fill the panel, run one session, exit

StudioSession adds to BlockSession: the dot's target path (raw/target.csv), prompt events, and the live dot feed.
"""
import argparse, collections, csv, json, os, random, re, socket, subprocess, sys, tempfile, threading, time
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import block_session  # noqa: E402
from block_session import BlockSession, REPO  # noqa: E402
from receiver import now_ns, DATA_PORT, CTRL_PORT  # noqa: E402
from studio_plan import MODES, POSTURES, allowed, load_studio, reps_plan, free_plan, dot_plan, target_state  # noqa: E402

STUDIO_VERSION = "studio-1"
JUDGE_WAIT_S = 8.0  # a rep is judged once its watch data has arrived, or after this long (then missing = missing)
STALL_S = 3.0  # the watch's Wi-Fi delivers in bursts up to seconds apart; only this long with no packet means "no data"
PID_RE = r"P\d+"                                # stable participant ID: P1, P2, ... (older P001 style also accepted)
NAME_RE = r"[A-Za-z][A-Za-z0-9 .'-]{0,39}"      # participant name, as typed by the operator


def participant_folder(pid, name):
    """Storage folder of a participant: <ID>_<Name>, e.g. P1_Tanishka (spaces become _)."""
    if not re.fullmatch(PID_RE, pid):
        raise ValueError(f"participant ID '{pid}' must look like P1")
    if not re.fullmatch(NAME_RE, name.strip()):
        raise ValueError(f"participant name '{name}' must start with a letter (letters, digits, space . ' - only)")
    return f"{pid}_{'_'.join(name.split())}"


def name_conflict(root, pid, name):
    """The other name this ID is already stored under, if any (one ID belongs to one person)."""
    want = participant_folder(pid, name)
    for d in (os.listdir(root) if os.path.isdir(root) else []):
        if d.startswith(pid + "_") and d.lower() != want.lower() and os.path.isdir(os.path.join(root, d)):
            return d[len(pid) + 1:].replace("_", " ")
    return None


def next_session_number(root, folder):
    base = os.path.join(root, folder)
    nums = [int(m.group(1)) for d in (os.listdir(base) if os.path.isdir(base) else [])
            if (m := re.fullmatch(r"Session_(\d+)", d))]
    return max(nums, default=0) + 1


def session_exists(root, folder, num):
    return os.path.exists(os.path.join(root, folder, f"Session_{num}"))


def new_named_session_dir(root, folder, num=None):
    """root/<ID>_<Name>/Session_<N>/{raw,segments,metadata}; never reuses a folder."""
    path = os.path.join(root, folder, f"Session_{num or next_session_number(root, folder)}")
    os.makedirs(path)  # exist_ok=False
    for sub in ("raw", "segments", "metadata"):
        os.makedirs(os.path.join(path, sub))
    return path


def confirm_saved(watch_ip, session, port=CTRL_PORT, tries=5, wait_s=0.6):
    """Tell the watch the laptop saved `session` so it can clear its backup of it. True once the watch confirms
    (it answers GWG_SAVED_OK <session>); a repeated message is harmless on the watch."""
    msg = f"GWG_SAVED {session}".encode()
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(wait_s)
        for _ in range(tries):
            try:
                sock.sendto(msg, (watch_ip, port))
                while True:
                    data, _ = sock.recvfrom(256)
                    if data.decode(errors="replace").split() == ["GWG_SAVED_OK", session]:
                        return True
            except (socket.timeout, ConnectionResetError, OSError):
                continue
    return False


def split_review(root):
    """The default training file keeps the final attempt of each repetition: rows of SUPERSEDED (redone) attempts move
    from combined_labelled.csv to review_redone_attempts.csv. Both are rebuilt from all sessions every time."""
    src = os.path.join(root, "combined_labelled.csv")
    if not os.path.exists(src):
        return
    tmp_c, tmp_r = src + ".tmp", os.path.join(root, ".review.tmp")
    with open(src, newline="") as f, open(tmp_c, "w", newline="") as fc, open(tmp_r, "w", newline="") as fr:
        rd = csv.DictReader(f)
        wc, wr = csv.DictWriter(fc, rd.fieldnames), csv.DictWriter(fr, rd.fieldnames)
        wc.writeheader()
        wr.writeheader()
        for row in rd:
            (wr if row.get("kind") == "SUPERSEDED" else wc).writerow(row)
    os.replace(tmp_c, src)
    os.replace(tmp_r, os.path.join(root, "review_redone_attempts.csv"))


class StudioSession(BlockSession):
    def __init__(self, root, pid, meta, mode, posture, plan, proto, watch_ip=None, port=DATA_PORT, ctrl_port=CTRL_PORT,
                 live=None, gestures_ticked=None, name=None, session_number=None, description=""):
        if not allowed(mode, posture):
            raise AssertionError(f"{mode} is not allowed while {posture}")
        self.live_dot, self.live_dot_error, self._shown = live, None, live is not None  # (BlockSession.live is its sample counter) set before the receiver thread starts
        self.demo_clips = []  # the GUI appends the demo clips it showed
        # set before super().__init__: its receiver thread calls _on_sample at once
        self.superseded = set()  # block_ids of attempts that were repeated (auto-retry or Redo); kind SUPERSEDED on close
        self.redo_reason, self.attempt_of = {}, {}  # block_id -> "redone" | "no_data"; block_id -> attempt number
        self._seen, self.newest_t = {}, 0  # watch timestamps per ACTIVE block still to be judged; newest received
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
        proto_in = proto if proto.get("mode") == "reps" else {**proto, "mode": "timed"}
        self.name, self.description = name, description
        if name:  # named participant: root/<ID>_<Name>/Session_<N>; the ID stays the participant key in every file
            folder = participant_folder(pid, name)
            other = name_conflict(root, pid, name)
            if other:
                raise ValueError(f"{pid} is already stored as {other}: use that name or another ID")
            num = session_number or next_session_number(root, folder)
            if session_exists(root, folder, num):
                raise ValueError(f"Session {num} already exists for {folder}")
            meta = {**meta, "participant_name": name.strip(), "participant_folder": folder, "session_number": num}
            # shortcut: block_session (off-limits) has no folder parameter, so its folder maker is swapped while it runs
            with mock.patch.object(block_session, "new_session_dir", lambda r, p: new_named_session_dir(r, folder, num)):
                super().__init__(root, pid, meta, proto_in, watch_ip=watch_ip, port=port, ctrl_port=ctrl_port)
            self.session_number = num
        else:
            super().__init__(root, pid, meta, proto_in, watch_ip=watch_ip, port=port, ctrl_port=ctrl_port)
            self.session_number = int(self.session.split("_")[-1])
        self.proto, self.plan = proto, plan
        self._target = open(os.path.join(self.dir, "raw", "target.csv"), "w", newline="")
        self._target.write("laptop_ns,x,y,vx,vy,phase\n")
        self._write_metadata({"status": "recording", **self.who()})

    def watch_status(self):
        """(connected, stats). BlockSession allows 0.5 s between packets; real Wi-Fi bursts exceed that, which stalled
        countdowns and replayed demos (P002 session 2: 34 intros for 2 gestures)."""
        age = (now_ns() - self.rx.last_packet_ns) / 1e9 if self.rx.last_packet_ns else None
        return self.rx.offset is not None and age is not None and age < STALL_S, self.rx.stats()

    def who(self):
        """Top-level session_metadata.json fields: participant ID (stable key), name, session number, mode, posture."""
        return {"participant_id": self.pid, "participant_name": (self.name or "").strip() or None,
                "session_number": self.session_number, "session_description": self.description,
                "mode": self.mode, "posture": self.posture}

    def _on_sample(self, recv_ns, seq, sensor, t, laptop_ns, x, y, z):  # receiver thread, under rx.lock
        super()._on_sample(recv_ns, seq, sensor, t, laptop_ns, x, y, z)
        self.newest_t = max(self.newest_t, t)
        for seen in self._seen.values():
            seen[sensor].add(t)  # a set: duplicated packets count once, as in segment_session
        dot = self.live_dot
        if dot and laptop_ns:
            try:
                dot.add(sensor, t, laptop_ns, x, y, z)
            except Exception as e:  # an exception here would kill the receiver thread and stop the raw recording
                self.live_dot, self.live_dot_error = None, repr(e)

    def begin_block(self):
        b = super().begin_block()
        if b["kind"] == "ACTIVE":
            with self.rx.lock:
                self._seen[b["block_id"]] = {"acc": set(), "gyro": set()}
            self.attempt_of[b["block_id"]] = 1 + sum(1 for x in self.blocks if x["kind"] == "ACTIVE"
                                                     and (x["gesture"], x["rep"]) == (b["gesture"], b["rep"]))
        return b

    def attempts(self):
        """Every attempt of every repetition: final (used for training) or redone / no_data (kept for review)."""
        return [{"block_id": b["block_id"], "gesture": b["gesture"], "rep": b["rep"],
                 "attempt": self.attempt_of.get(b["block_id"], 1),
                 "status": self.redo_reason.get(b["block_id"], "final")}
                for b in self.blocks if b["kind"] == "ACTIVE"]

    def judge(self, b, force=False):
        """Quality of an ACTIVE block by the rule segment_session will apply (watch-time window, unique samples,
        the same FAIL thresholds). None while its data may still be on the way (late Wi-Fi), unless force.
        Judging at block end on the live count undercounted late data and repeated reps that were fine."""
        s_w, e_w = b["start_watch_ns"], b["end_watch_ns"]
        with self.rx.lock:
            if self.newest_t < e_w and not force:
                return None
            seen = self._seen.pop(b["block_id"], {"acc": set(), "gyro": set()})
        ts = {sn: sorted(t for t in seen[sn] if s_w <= t < e_w) for sn in ("acc", "gyro")}
        gap = max((y - x) / 1e6 for sn in ts for x, y in zip([s_w] + ts[sn], ts[sn] + [e_w]))
        return block_session._quality(len(ts["acc"]), len(ts["gyro"]), (e_w - s_w) / 1e9 * block_session.RATE_HZ,
                                      gap, 0, 0, True)[0]

    def requeue(self, b, reason="redone"):
        """Record b's repetition again, next: its ACTIVE item (and its RESET) are inserted after the blocks so far.
        b is marked superseded, so each planned repetition keeps exactly one accepted attempt."""
        i = b["block_id"] - 1  # plan and blocks line up: block n is plan[n-1]
        nxt = self.plan[i + 1] if i + 1 < len(self.plan) else None
        has_reset = nxt and nxt["kind"] == "RESET" and nxt["rep"] == b["rep"] and nxt["gesture"] == b["gesture"]
        again = [{k: v for k, v in self.plan[i].items() if k != "demo"}]  # the demo is shown once per gesture
        again += [dict(nxt)] if has_reset else []
        n = len(self.blocks) + (1 if self.cur and self.cur is not b else 0)  # after a RESET that is still running
        self.plan[n:n] = again
        self.superseded.add(b["block_id"])
        self.redo_reason[b["block_id"]] = reason
        with self.rx.lock:
            self._seen.pop(b["block_id"], None)

    def accepted_reps(self):
        return collections.Counter(b["gesture"] for b in self.blocks
                                   if b["kind"] == "ACTIVE" and b["block_id"] not in self.superseded)

    def log_target(self, laptop_ns, x, y, vx, vy, phase):
        if self._target.closed:
            return
        self._target.write(f"{laptop_ns},{x:.2f},{y:.2f},{vx:.2f},{vy:.2f},{phase}\n")

    def prompt(self, block):
        self.mark("prompt", "prompt", block["block_id"], block["gesture"])

    def close(self, ended_early=False, extra=None):
        self._target.close()
        if self.blocks:  # late Wi-Fi: wait (bounded) for the last block's data before the receiver stops
            end, t0 = self.blocks[-1]["end_watch_ns"], time.monotonic()
            while self.newest_t < end and time.monotonic() - t0 < JUDGE_WAIT_S:
                time.sleep(0.05)
        report = super().close(ended_early, {**self.who(),
                                             "live_dot_shown": self._shown,
                                             "live_dot_error": self.live_dot_error,
                                             "superseded_blocks": sorted(self.superseded),
                                             "attempts": self.attempts(),
                                             "demo_clips": self.demo_clips, "plan": self.plan, **(extra or {})})
        if self.superseded:  # repeated attempts keep their data but leave the gesture's count: kind SUPERSEDED
            path = os.path.join(self.dir, "metadata", "blocks.csv")
            with open(path, newline="") as f:
                rows = list(csv.DictReader(f))
            for r in rows:
                if int(r["block_id"]) in self.superseded:
                    r["kind"] = "SUPERSEDED"
            with open(path, "w", newline="") as f:
                w = csv.DictWriter(f, block_session.BLOCK_FIELDS)
                w.writeheader()
                w.writerows(rows)
            for fn in os.listdir(os.path.join(self.dir, "segments")):  # old names; segment_session writes them anew
                os.remove(os.path.join(self.dir, "segments", fn))
            report = block_session.segment_session(self.dir)
            block_session.rebuild_combined(self.root)
        split_review(self.root)
        return report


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
    ap.add_argument("--name", help="with --autostart: participant name (default Test)")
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
