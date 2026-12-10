"""Time-based block sessions (e.g. 15 min of consecutive 15 s gesture blocks) with timestamp segmentation.

    .venv\\Scripts\\python tools\\block_session.py                         # GUI, protocols/reps_default.json (15 reps/gesture)
    .venv\\Scripts\\python tools\\block_session.py --protocol protocols\\block_default.json   # 15-min time blocks
    .venv\\Scripts\\python tools\\block_session.py --protocol protocols\\my.json
    .venv\\Scripts\\python tools\\block_session.py --resegment data\\participants\\P001\\session_001
    .venv\\Scripts\\python tools\\block_session.py --rebuild-combined
    .venv\\Scripts\\python tools\\block_session.py --selftest            # simulated watch, no hardware

Timing: a block starts at GO (laptop monotonic clock, receiver.now_ns) and ends exactly block_s later. Each
boundary is also stored in the watch's monotonic sensor-time domain using the receiver's clock offset at that
moment (offset = watch_ns - laptop_ns, from the lowest-RTT ping). After the session, the continuous raw stream
is de-duplicated, sorted by watch timestamp and cut at those boundaries, so labels come from timestamps, never
from row counts. Demo/countdown time is TRANSITION and breaks are BREAK: those samples stay in the raw file
only and are never part of a gesture segment.

Layout (never overwrites: session folders are numbered and created with exist_ok=False):
  data/participants/participants.csv, segment_manifest_all.csv, combined_labelled.csv (real sessions only)
  data/participants/P001/session_001/raw/{sensor_stream.csv, events.csv}
                                    segments/<LABEL>_block_<NNN>.csv
                                    metadata/{blocks.csv, segment_manifest.csv, session_metadata.json, quality_report.json}
"""
import argparse, bisect, collections, csv, glob, json, os, re, socket, subprocess, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from receiver import Receiver, now_ns, DATA_PORT, CTRL_PORT  # noqa: E402
from collect import register_participant  # noqa: E402
import hand_demo  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RATE_HZ = 100
BLOCK_FIELDS = ["block_id", "label", "kind", "gesture", "rep", "start_laptop_ns", "end_laptop_ns", "start_watch_ns",
                "end_watch_ns", "offset_start_ns", "offset_end_ns", "completed"]
# kind: BLOCK (time-based block), ACTIVE (one repetition of a gesture), RESET (return to start after a repetition;
# label RESET, `gesture`/`rep` say which repetition it followed)
MANIFEST_FIELDS = ["participant", "session", "block_id", "label", "kind", "gesture", "rep", "start_laptop_ns", "end_laptop_ns",
                   "start_watch_ns", "end_watch_ns", "duration_s", "actual_duration_s", "start_sample_index",
                   "end_sample_index", "n_acc", "n_gyro", "n_samples", "lost_packets", "duplicates", "max_gap_ms",
                   "quality", "notes", "file"]
SEGMENT_FIELDS = ["participant", "session", "block_id", "label", "kind", "rep", "sensor", "timestamp_ns", "laptop_ns", "t_rel_s",
                  "x", "y", "z", "seq", "raw_row"]


# --- protocol -----------------------------------------------------------------------------------------------
def load_protocol(path):
    p = json.load(open(path, encoding="utf-8"))
    p.setdefault("mode", "blocks")
    if p["mode"] == "timed":  # gesture-wise: each gesture gets gesture_s; GESTURE -> RELAX -> same gesture ...
        for k in ("gesture_s", "active_s", "relax_s", "min_reps", "sequence"):
            assert k in p, f"{path}: missing '{k}'"
        assert p["gesture_s"] > 0 and p["active_s"] > 0 and p["relax_s"] >= 0 and p["min_reps"] > 0, f"{path}: bad values"
        p.setdefault("rest_labels", ["REST"])
        p.setdefault("rest_active_s", p["active_s"])
        p.setdefault("rest_relax_s", 0)  # REST repetitions back to back: no RELAX, so REST and RELAX never mix
        p.setdefault("lead_in_s", 0.8)   # word shown before the active window opens (reaction time, not labelled)
        p.setdefault("show_demo", False)
        p.setdefault("beep", True)
        p.setdefault("relax_label", "RELAX")
    elif p["mode"] == "reps":  # gesture by gesture: `reps` repetitions, each followed by a RESET (not for rest labels)
        for k in ("reps", "rep_s", "reset_s", "sequence"):
            assert k in p, f"{path}: missing '{k}'"
        assert p["reps"] > 0 and p["rep_s"] > 0 and p["reset_s"] >= 0 and p["sequence"], f"{path}: bad values"
        p.setdefault("rest_labels", ["REST"])
        p.setdefault("rest_s", p["rep_s"])
        p.setdefault("completed_s", 2)
    else:
        for k in ("block_s", "total_min", "sequence"):
            assert k in p, f"{path}: missing '{k}'"
        assert p["block_s"] > 0 and p["total_min"] > 0 and p["sequence"], f"{path}: bad durations or empty sequence"
    for lab in p["sequence"]:
        assert re.fullmatch(r"[A-Z0-9_]+", lab), f"{path}: label '{lab}' must be UPPER_CASE (A-Z, 0-9, _)"
    p.setdefault("countdown_s", 3)
    p.setdefault("break_s", 0)
    p.setdefault("instructions", {})
    p.setdefault("display", {})
    p["source"] = os.path.relpath(path, REPO) if os.path.isabs(path) else path
    return p


def plan_blocks(p):
    """All recording intervals in order, as dicts: label, kind, gesture, rep, duration_s.
    blocks mode: the sequence repeated until total_min is filled. reps mode: each gesture `reps` times in a row,
    every non-rest repetition followed by a RESET interval, before the next gesture starts."""
    if p.get("mode") == "timed":
        return []  # decided while recording by TimedSchedule (number of repetitions depends on the time budget)
    if p.get("mode") == "reps":
        plan = []
        for g in p["sequence"]:
            rest = g in p["rest_labels"]
            for r in range(1, p["reps"] + 1):
                plan.append({"label": g, "kind": "ACTIVE", "gesture": g, "rep": r,
                             "duration_s": p["rest_s"] if rest else p["rep_s"]})
                if not rest and p["reset_s"] > 0:
                    plan.append({"label": "RESET", "kind": "RESET", "gesture": g, "rep": r, "duration_s": p["reset_s"]})
        return plan
    n = int(round(p["total_min"] * 60 / p["block_s"]))
    return [{"label": p["sequence"][i % len(p["sequence"])], "kind": "BLOCK", "gesture": p["sequence"][i % len(p["sequence"])],
             "rep": "", "duration_s": p["block_s"]} for i in range(n)]


class TimedSchedule:
    """Gesture-wise timed protocol. Each gesture gets gesture_s seconds (its clock pauses while the watch is
    disconnected). Inside it: ACTIVE repetition -> RELAX -> same gesture ..., as long as a full repetition still
    fits; only then the next gesture. Validity of each repetition is reported back with report()."""

    def __init__(self, p):
        self.p = p
        self.gi = 0
        self.g_start = None
        self.valid = collections.Counter()
        self.attempted = collections.Counter()
        self.pending = None
        self.used_s = {}

    def gesture(self):
        return self.p["sequence"][self.gi] if self.gi < len(self.p["sequence"]) else None

    def shift(self, seconds):
        """Watch was disconnected for `seconds`: do not charge it to the current gesture's allocation."""
        if self.g_start is not None:
            self.g_start += seconds

    def next_item(self, now):
        if self.pending:
            it, self.pending = self.pending, None
            return it
        p = self.p
        while self.gi < len(p["sequence"]):
            g = p["sequence"][self.gi]
            if self.g_start is None:
                self.g_start = now
            rest = g in p["rest_labels"]
            act = p["rest_active_s"] if rest else p["active_s"]
            relax = p["rest_relax_s"] if rest else p["relax_s"]
            lead = 0 if rest and self.attempted[g] else p["lead_in_s"]
            if now - self.g_start + lead + act + relax <= p["gesture_s"] + 1e-9:
                self.attempted[g] += 1
                r = self.attempted[g]
                if relax > 0:
                    self.pending = {"label": p["relax_label"], "kind": "RELAX", "gesture": g, "rep": r, "duration_s": relax}
                return {"label": g, "kind": "ACTIVE", "gesture": g, "rep": r, "duration_s": act, "lead_in_s": lead}
            self.used_s[g] = round(now - self.g_start, 3)
            self.gi += 1
            self.g_start = None
        return None

    def report(self, gesture, ok):
        if ok:
            self.valid[gesture] += 1


def new_session_dir(root, pid):
    base = os.path.join(root, pid)
    os.makedirs(base, exist_ok=True)
    nums = [int(m.group(1)) for d in os.listdir(base) if (m := re.fullmatch(r"session_(\d+)", d))]
    path = os.path.join(base, f"session_{max(nums, default=0) + 1:03d}")
    os.makedirs(path)  # exist_ok=False: never reuse/overwrite a session folder
    for sub in ("raw", "segments", "metadata"):
        os.makedirs(os.path.join(path, sub))
    return path


# --- recording -------------------------------------------------------------------------------------------------
class BlockSession:
    def __init__(self, root, pid, meta, protocol, watch_ip=None, port=DATA_PORT, ctrl_port=CTRL_PORT):
        self.root, self.pid, self.meta, self.proto = root, pid, meta, protocol
        os.makedirs(root, exist_ok=True)
        register_participant(root, pid, meta)
        self.dir = new_session_dir(root, pid)
        self.session = os.path.basename(self.dir)
        self.plan = plan_blocks(protocol)
        self.blocks = []
        self.cur = None
        self.live = collections.Counter()
        self.buf = collections.deque(maxlen=RATE_HZ * 2 * 10)
        self.t0 = now_ns()
        self.rx = Receiver(watch_ip, out_dir=os.path.join(self.dir, "raw"), port=port, ctrl_port=ctrl_port,
                           on_sample=self._on_sample, path=os.path.join(self.dir, "raw", "sensor_stream.csv"))
        self.stop_ev = threading.Event()
        threading.Thread(target=self.rx.run, args=(self.stop_ev,), daemon=True).start()
        self.events = open(os.path.join(self.dir, "raw", "events.csv"), "w", newline="")
        self.events.write("laptop_ns,event,phase,block_id,label\n")
        self._blocks_csv = open(os.path.join(self.dir, "metadata", "blocks.csv"), "w", newline="")
        self._blocks_w = csv.DictWriter(self._blocks_csv, BLOCK_FIELDS)
        self._blocks_w.writeheader()
        self.started = time.strftime("%Y-%m-%dT%H:%M:%S")
        self._write_metadata({"status": "recording"})

    def _on_sample(self, recv_ns, seq, sensor, t, laptop_ns, x, y, z):  # receiver thread, under rx.lock
        if laptop_ns:
            self.buf.append((laptop_ns, sensor, x, y, z))
            c = self.cur
            if c and c["start_laptop_ns"] <= laptop_ns < c["end_laptop_ns"]:
                self.live[sensor] += 1

    def watch_status(self):
        age = (now_ns() - self.rx.last_packet_ns) / 1e9 if self.rx.last_packet_ns else None
        return self.rx.offset is not None and age is not None and age < 0.5, self.rx.stats()

    def recent(self, seconds=5):
        cut = now_ns() - int(seconds * 1e9)
        with self.rx.lock:
            return [r for r in self.buf if r[0] >= cut]

    def mark(self, event, phase, block_id="", label="", t=None):
        self.events.write(f"{t or now_ns()},{event},{phase},{block_id},{label}\n")
        self.events.flush()

    def next_item(self):
        return self.plan[len(self.blocks)] if len(self.blocks) < len(self.plan) else None

    def next_label(self):
        it = self.next_item()
        return it["label"] if it else None

    def needs_retry(self, b):
        """True if an ACTIVE repetition got under 80 % of the expected watch samples (live count)."""
        expected = (b["end_laptop_ns"] - b["start_laptop_ns"]) / 1e9 * RATE_HZ
        return b["kind"] == "ACTIVE" and min(self.live["acc"], self.live["gyro"]) < 0.8 * expected

    def retry_last_rep(self):
        """The ACTIVE repetition just recorded had too little watch data: do the same repetition again (after its
        RESET), so the gesture still ends with `reps` usable repetitions. The failed attempt stays in the data."""
        last = self.blocks[-1]
        assert last["kind"] == "ACTIVE"
        i = len(self.blocks)
        if i < len(self.plan) and self.plan[i]["kind"] == "RESET":
            i += 1
        again = [it for it in self.plan[i - 2:i] if it["rep"] == last["rep"] and it["gesture"] == last["gesture"]]
        self.plan[i:i] = [dict(it) for it in again]

    def begin_block(self):
        """Call at GO. Boundaries are fixed here: end = start + the interval's duration exactly."""
        assert self.rx.offset is not None, "no clock sync yet - watch not streaming"
        start = now_ns()
        it = self.next_item()
        b = {"block_id": len(self.blocks) + 1, "label": it["label"], "kind": it["kind"], "gesture": it["gesture"],
             "rep": it["rep"], "start_laptop_ns": start,
             "end_laptop_ns": start + int(it["duration_s"] * 1e9), "offset_start_ns": self.rx.offset}
        b["start_watch_ns"] = b["start_laptop_ns"] + b["offset_start_ns"]
        with self.rx.lock:
            self.live.clear()
            self.cur = b
        self.mark("start", "block", b["block_id"], b["label"], start)
        return b

    def end_block(self, b, completed=True):
        """Call at/after b['end_laptop_ns'] (or earlier with completed=False when the session is ended early)."""
        b["offset_end_ns"] = self.rx.offset
        if not completed:
            b["end_laptop_ns"] = min(b["end_laptop_ns"], now_ns())
        b["end_watch_ns"] = b["end_laptop_ns"] + b["offset_end_ns"]
        b["completed"] = int(completed)
        with self.rx.lock:
            self.cur = None
        self.blocks.append(b)
        self._blocks_w.writerow({k: b[k] for k in BLOCK_FIELDS})
        self._blocks_csv.flush()  # survives a crash: --resegment can rebuild everything from raw + blocks.csv
        self.mark("end", "block", b["block_id"], b["label"], b["end_laptop_ns"])

    def _write_metadata(self, extra):
        try:
            version = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                                     cwd=REPO).stdout.strip()
        except OSError:
            version = ""
        info = {"participant": self.pid, "session": self.session, "metadata": self.meta, "protocol": self.proto,
                "blocks_planned": len(self.plan), "started": self.started,  # (retried reps add to the plan) "sample_rate_hz_nominal": RATE_HZ,
                "watch_ip": self.rx.watch, "simulated": bool(self.rx.watch and self.rx.watch.startswith("127.")),
                "clock": "boundaries on laptop monotonic clock (receiver.now_ns) and watch sensor time "
                         "(SensorEvent.timestamp, elapsedRealtimeNanos) via offset = watch_ns - laptop_ns",
                "app_version": version, **extra}
        with open(os.path.join(self.dir, "metadata", "session_metadata.json"), "w") as f:
            json.dump(info, f, indent=2)

    def close(self, ended_early=False, extra=None):
        time.sleep(1.5)  # keep receiving: Wi-Fi power saving can delay the last block's packets by ~1 s
        self.stop_ev.set()
        time.sleep(0.4)  # receiver exits within its 0.2 s timeout and closes the raw file
        self.events.close()
        self._blocks_csv.close()
        self._write_metadata({"status": "ended_early" if ended_early else "complete", "blocks_planned": len(self.plan),
                              "ended": time.strftime("%Y-%m-%dT%H:%M:%S"), "blocks_recorded": len(self.blocks),
                              "stream_stats": self.rx.stats(), **(extra or {})})
        report = segment_session(self.dir)
        rebuild_combined(self.root)
        return report


# --- segmentation (post-session, re-runnable) ----------------------------------------------------------------
def _quality(n_acc, n_gyro, expected, max_gap_ms, lost, dups, completed):
    status, notes = "OK", []
    if not completed:
        status = "FAIL"
        notes.append("incomplete block (session ended early)")
    for s, n in (("acc", n_acc), ("gyro", n_gyro)):
        if n == 0:
            status = "FAIL"
            notes.append(f"no {s} samples")
        elif n < 0.8 * expected:
            status = "FAIL"
            notes.append(f"{s} {n}/{expected:.0f} samples")
        elif n < 0.95 * expected:
            status = "WARN" if status == "OK" else status
            notes.append(f"{s} {n}/{expected:.0f} samples")
    if max_gap_ms > 1000:
        status = "FAIL"
        notes.append(f"{max_gap_ms:.0f} ms gap (disconnect)")
    elif max_gap_ms > 100:
        status = "WARN" if status == "OK" else status
        notes.append(f"{max_gap_ms:.0f} ms gap")
    if lost:
        status = "WARN" if status == "OK" else status
        notes.append(f"{lost} packet(s) lost")
    if dups:
        status = "WARN" if status == "OK" else status
        notes.append(f"{dups} duplicate sample(s) removed")
    return status, "; ".join(notes)


def segment_session(d):
    info = json.load(open(os.path.join(d, "metadata", "session_metadata.json")))
    pid, session = info["participant"], info["session"]
    blocks = list(csv.DictReader(open(os.path.join(d, "metadata", "blocks.csv"))))
    # raw rows -> unique samples per (sensor, watch timestamp); remember duplicates and raw row numbers
    uniq, dup_ts = {}, collections.Counter()
    for i, r in enumerate(csv.DictReader(open(os.path.join(d, "raw", "sensor_stream.csv")))):
        key = (r["sensor"], int(r["timestamp_ns"]))
        if key in uniq:
            dup_ts[key] += 1
            continue
        uniq[key] = (i, int(r["seq"]), r["x"], r["y"], r["z"])
    by_sensor = {s: sorted((t, *v) for (ss, t), v in uniq.items() if ss == s) for s in ("acc", "gyro")}
    times = {s: [row[0] for row in rows] for s, rows in by_sensor.items()}
    assigned = 0
    manifest, per_block = [], []
    for b in blocks:
        bid, label = int(b["block_id"]), b["label"]
        kind, gesture, repn = b.get("kind") or "BLOCK", b.get("gesture") or label, b.get("rep", "")  # older sessions
        s_w, e_w = int(b["start_watch_ns"]), int(b["end_watch_ns"])
        off = int(b["offset_start_ns"])
        rows = []
        for s in ("acc", "gyro"):
            lo, hi = bisect.bisect_left(times[s], s_w), bisect.bisect_left(times[s], e_w)  # [start, end)
            rows += [(s, *by_sensor[s][k]) for k in range(lo, hi)]
        rows.sort(key=lambda r: (r[1], r[0]))
        assigned += len(rows)
        n = collections.Counter(r[0] for r in rows)
        dur = (e_w - s_w) / 1e9
        # gaps per sensor, including block start->first sample and last sample->block end
        max_gap = 0.0
        for s in ("acc", "gyro"):
            ts = [s_w] + [r[1] for r in rows if r[0] == s] + [e_w]
            max_gap = max([max_gap] + [(b2 - a) / 1e6 for a, b2 in zip(ts, ts[1:])])
        # lost packets: gaps in seq numbers within the block (a restart of the watch stream resets seq)
        seqs = sorted({r[3] for r in rows})
        lost = 0
        for a, b2 in zip(seqs, seqs[1:]):
            if 1 < b2 - a < 1000:
                lost += b2 - a - 1
        dups = sum(c for (s, t), c in dup_ts.items() if s_w <= t < e_w)
        expected = dur * RATE_HZ
        status, notes = _quality(n["acc"], n["gyro"], expected, max_gap, lost, dups, b["completed"] == "1")
        if kind == "ACTIVE":
            fname = f"segments/{label}_rep{int(repn):02d}_block_{bid:03d}.csv"
        elif kind in ("RESET", "RELAX"):
            fname = f"segments/{label}_after_{gesture}_rep{int(repn):02d}_block_{bid:03d}.csv"
        else:
            fname = f"segments/{label}_block_{bid:03d}.csv"
        with open(os.path.join(d, fname), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(SEGMENT_FIELDS)
            for s, t, raw_row, seq, x, y, z in rows:
                w.writerow([pid, session, bid, label, kind, repn, s, t, t - off, f"{(t - s_w) / 1e9:.6f}", x, y, z, seq, raw_row])
        raw_idx = [r[2] for r in rows]
        all_t = [r[1] for r in rows]
        m = {"participant": pid, "session": session, "block_id": bid, "label": label, "kind": kind,
             "gesture": gesture, "rep": repn,
             "start_laptop_ns": b["start_laptop_ns"], "end_laptop_ns": b["end_laptop_ns"],
             "start_watch_ns": s_w, "end_watch_ns": e_w, "duration_s": round(dur, 6),
             "actual_duration_s": round((max(all_t) - min(all_t)) / 1e9, 6) if all_t else 0,
             "start_sample_index": min(raw_idx) if raw_idx else "", "end_sample_index": max(raw_idx) if raw_idx else "",
             "n_acc": n["acc"], "n_gyro": n["gyro"], "n_samples": len(rows), "lost_packets": lost,
             "duplicates": dups, "max_gap_ms": round(max_gap, 1), "quality": status, "notes": notes, "file": fname}
        manifest.append(m)
        per_block.append({k: m[k] for k in ("block_id", "label", "kind", "rep", "quality", "notes", "n_acc", "n_gyro")})
    with open(os.path.join(d, "metadata", "segment_manifest.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, MANIFEST_FIELDS)
        w.writeheader()
        w.writerows(manifest)
    q = collections.Counter(m["quality"] for m in manifest)
    total = sum(len(v) for v in by_sensor.values())
    active = collections.Counter(m["gesture"] for m in manifest if m["kind"] == "ACTIVE" and m["quality"] != "FAIL")
    report = {"participant": pid, "session": session, "simulated": info.get("simulated", False),
              "usable_reps_per_gesture": dict(active),
              "reset_intervals": sum(1 for m in manifest if m["kind"] == "RESET"),
              "relax_intervals": sum(1 for m in manifest if m["kind"] == "RELAX"),
              "blocks_planned": info.get("blocks_planned"), "blocks_recorded": len(manifest),
              "blocks_ok": q["OK"], "blocks_warn": q["WARN"], "blocks_fail": q["FAIL"],
              "blocks_missing": max(0, (info.get("blocks_planned") or 0) - len(manifest)),
              "samples_unique": total, "samples_in_blocks": assigned,
              "samples_transition_or_break": total - assigned,
              "duplicate_samples_removed": sum(dup_ts.values()), "blocks": per_block}
    proto = info["protocol"]
    if proto.get("mode") == "timed":  # every gesture: valid / attempted repetitions, complete or INCOMPLETE
        attempted = collections.Counter(m["gesture"] for m in manifest if m["kind"] == "ACTIVE")
        used = info.get("gesture_time_used_s", {})
        report["gesture_completion"] = {
            g: {"valid_reps": active[g], "attempted_reps": attempted[g], "time_used_s": used.get(g),
                "status": "complete" if active[g] >= proto["min_reps"] else "INCOMPLETE"} for g in proto["sequence"]}
        report["incomplete_gestures"] = [g for g, v in report["gesture_completion"].items() if v["status"] != "complete"]
    with open(os.path.join(d, "metadata", "quality_report.json"), "w") as f:
        json.dump(report, f, indent=2)
    return report


def rebuild_combined(root, include_simulated=False):
    """Global manifest + one combined labelled CSV from every session's segments (real sessions only)."""
    rows_m = []
    sessions = sorted(glob.glob(os.path.join(root, "P*", "session_*")))
    for d in sessions:
        try:
            info = json.load(open(os.path.join(d, "metadata", "session_metadata.json")))
            man = list(csv.DictReader(open(os.path.join(d, "metadata", "segment_manifest.csv"))))
        except (OSError, ValueError):
            continue  # not segmented yet
        if info.get("simulated") and not include_simulated:
            continue
        for m in man:
            m["file"] = os.path.relpath(os.path.join(d, m["file"]), root).replace("\\", "/")
            rows_m.append(m)
    tmp_m, tmp_c = os.path.join(root, ".manifest.tmp"), os.path.join(root, ".combined.tmp")
    with open(tmp_m, "w", newline="") as f:
        w = csv.DictWriter(f, MANIFEST_FIELDS)
        w.writeheader()
        w.writerows(rows_m)
    with open(tmp_c, "w", newline="") as f:
        w = csv.DictWriter(f, SEGMENT_FIELDS + ["quality"], restval="", extrasaction="ignore")
        w.writeheader()
        for m in rows_m:
            with open(os.path.join(root, m["file"])) as seg:
                for row in csv.DictReader(seg):
                    row.setdefault("kind", m.get("kind") or "BLOCK")
                    w.writerow({**row, "quality": m["quality"]})
    os.replace(tmp_m, os.path.join(root, "segment_manifest_all.csv"))
    os.replace(tmp_c, os.path.join(root, "combined_labelled.csv"))
    return len(rows_m)


# --- GUI -------------------------------------------------------------------------------------------------------
def gui(args):
    import tkinter as tk
    from tkinter import ttk, messagebox
    from PIL import ImageTk
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    from matplotlib.figure import Figure
    from collect import next_participant_id

    proto = load_protocol(args.protocol)
    REPS = proto["mode"] == "reps"
    TIMED = proto["mode"] == "timed"
    sched = TimedSchedule(proto) if TIMED else None
    n_blocks = len(plan_blocks(proto))
    root_dir = args.out
    os.makedirs(root_dir, exist_ok=True)
    win = tk.Tk()
    win.title("Gesture collection" if TIMED else "Gesture repetition session" if REPS else "Gesture block session")
    win.geometry("1320x900")
    st = {"s": None, "phase": "setup", "t_phase": 0.0, "blk": None, "paused": False, "ticks": 0, "t_start": None}

    top = ttk.Frame(win, padding=6)
    top.pack(fill="x")
    pid_new, known = next_participant_id(root_dir)
    v_pid = tk.StringVar(value=pid_new)
    ttk.Label(top, text="Participant").pack(side="left")
    ttk.Combobox(top, textvariable=v_pid, values=[pid_new] + known, width=7).pack(side="left", padx=4)
    v_wrist, v_hand, v_age = tk.StringVar(value="left"), tk.StringVar(value="right"), tk.StringVar(value="")
    for lbl, var, vals in (("Wrist", v_wrist, ["left", "right"]), ("Dominant hand", v_hand, ["right", "left", "both"]),
                           ("Age band", v_age, ["", "<18", "18-29", "30-44", "45-59", "60+"])):
        ttk.Label(top, text=lbl).pack(side="left", padx=(10, 2))
        ttk.Combobox(top, textvariable=var, values=vals, width=7, state="readonly").pack(side="left")
    ip_file = os.path.join(root_dir, "last_watch_ip.txt")
    v_ip = tk.StringVar(value=args.watch or (open(ip_file).read().strip() if os.path.exists(ip_file) else ""))
    ttk.Label(top, text="Watch IP").pack(side="left", padx=(10, 2))
    ttk.Entry(top, textvariable=v_ip, width=14).pack(side="left")  # empty = broadcast discovery
    summary_txt = (f"{len(proto['sequence'])} gestures × {proto['gesture_s'] / 60:g} min, ≥{proto['min_reps']} reps each"
                   if TIMED else
                   f"{len(proto['sequence'])} gestures × {proto['reps']} reps, RESET {proto['reset_s']} s" if REPS else
                   f"{n_blocks} × {proto['block_s']} s = {proto['total_min']} min recorded")
    ttk.Label(top, text=f"   Protocol: {proto.get('name', proto['source'])}  ({summary_txt})").pack(side="left")

    btns = ttk.Frame(win, padding=(6, 0))
    btns.pack(fill="x")
    b_start = ttk.Button(btns, text="Start session")
    pause_txt = "Pause after this repetition" if REPS else "Pause after this block"
    b_pause = ttk.Button(btns, text=pause_txt, state="disabled")
    b_end = ttk.Button(btns, text="End session early", state="disabled")
    for b in (b_start, b_pause, b_end):
        b.pack(side="left", padx=3)
    v_status = tk.StringVar(value="Tap Start on the watch, then Start session here.")
    ttk.Label(btns, textvariable=v_status, foreground="gray").pack(side="left", padx=12)

    info = ttk.Frame(win, padding=(8, 2))
    info.pack(fill="x")
    v_info = tk.StringVar(value="Session: -" if REPS or TIMED else
                          f"Session: -    Block: 0 / {n_blocks}    Completed: 0    "
                          f"Recorded 00:00 / {int(proto['total_min'] * 60) // 60:02d}:{int(proto['total_min'] * 60) % 60:02d}    Elapsed 00:00")
    tk.Label(info, textvariable=v_info, font=("Segoe UI", 12)).pack(side="left")
    v_live = tk.StringVar(value="Live readings: -")
    live_row = ttk.Frame(win, padding=(8, 0))
    live_row.pack(fill="x", after=info)
    tk.Label(live_row, textvariable=v_live, font=("Consolas", 11), fg="#455a64").pack(side="left")
    v_rec = tk.StringVar(value="○ not recording")
    lbl_rec = tk.Label(info, textvariable=v_rec, font=("Segoe UI", 14, "bold"), fg="gray")
    lbl_rec.pack(side="right")

    stage = ttk.Frame(win, padding=(6, 4))
    stage.pack(fill="x")
    demo_lbl = tk.Label(stage, bg="#fafaf8")
    demo_lbl.pack(side="left")
    right = ttk.Frame(stage, padding=(16, 0))
    right.pack(side="left", fill="both", expand=True)
    v_prompt, v_big, v_instr, v_last = (tk.StringVar(value=s) for s in ("Ready", "", "", ""))
    tk.Label(right, textvariable=v_prompt, font=("Segoe UI", 30, "bold"), wraplength=640).pack(pady=(6, 0))
    v_repl, v_stat = tk.StringVar(value=""), tk.StringVar(value="")
    tk.Label(right, textvariable=v_repl, font=("Segoe UI", 22, "bold")).pack()
    lbl_stat = tk.Label(right, textvariable=v_stat, font=("Segoe UI", 18, "bold"), fg="#37474f", wraplength=640)
    lbl_stat.pack()
    lbl_big = tk.Label(right, textvariable=v_big, font=("Segoe UI", 64, "bold"), fg="#1565c0", wraplength=660)
    lbl_big.pack()
    tk.Label(right, textvariable=v_instr, font=("Segoe UI", 13), wraplength=620).pack()
    bar = ttk.Progressbar(right, length=480, maximum=1000)
    bar.pack(pady=6)
    tk.Label(right, textvariable=v_last, font=("Segoe UI", 10), wraplength=640).pack()

    fig = Figure(figsize=(10, 2.6), dpi=90)
    axes = [fig.add_subplot(2, 1, i + 1) for i in range(2)]
    lines = {}
    for ax, s, unit in zip(axes, ("acc", "gyro"), ("m/s²", "rad/s")):
        for k, c in zip("xyz", ("tab:red", "tab:green", "tab:blue")):
            lines[s, k], = ax.plot([], [], c, lw=1, label=k)
        ax.set_xlim(-5, 0)
        ax.set_ylabel(f"{s} {unit}")
        ax.grid(alpha=.3)
        ax.legend(loc="upper left", fontsize=8)
    canvas = FigureCanvasTkAgg(fig, master=win)
    canvas.get_tk_widget().pack(fill="both", expand=True, padx=6, pady=4)
    def word(text, color="#111"):  # the central gesture instruction on the dashboard (timed mode)
        v_big.set(text)
        lbl_big.config(fg=color)

    def show(img):
        st["photo"] = ImageTk.PhotoImage(img)
        demo_lbl.config(image=st["photo"])

    def demo_key(label):
        return hand_demo.demo_label(label)

    show(hand_demo.render("none", 0.0, v_wrist.get()))
    v_wrist.trace_add("write", lambda *_: st["phase"] == "setup" and show(hand_demo.render("none", 0.0, v_wrist.get())))
    v_instr.set("Tap Start on the watch, choose the wrist, then click Start session")

    def beep(freq):
        try:
            import winsound
            threading.Thread(target=winsound.Beep, args=(freq, 150), daemon=True).start()
        except ImportError:
            win.bell()

    def mmss(sec):
        sec = max(0, int(sec))
        return f"{sec // 60:02d}:{sec % 60:02d}"

    def set_phase(p):
        st["phase"], st["t_phase"] = p, time.monotonic()
        s = st["s"]
        print(f"PHASE {time.monotonic():.3f} {p} {s.next_label() if s else ''}", flush=True)

    def start():
        pid = v_pid.get().strip().upper()
        if not re.fullmatch(r"P\d+", pid):
            messagebox.showerror("Participant", "Use an anonymous ID like P001 (no names).")
            return
        try:
            st["s"] = BlockSession(root_dir, pid, {"wrist": v_wrist.get(), "handedness": v_hand.get(),
                                                   "age_band": v_age.get()}, proto, watch_ip=v_ip.get().strip() or None)
        except OSError as e:
            messagebox.showerror("Network", f"Could not open UDP port {DATA_PORT}: {e}\n"
                                            "Is receiver.py or another collector running?")
            return
        b_start.config(state="disabled")
        b_pause.config(state="normal")
        b_end.config(state="normal")
        if TIMED:
            word("PLEASE WAIT", "#9e9e9e")
            b_pause.config(state="disabled")  # timed mode runs on its clock; use End session early to stop
        set_phase("wait")

    def toggle_pause():
        st["paused"] = not st["paused"]
        b_pause.config(text="Resume" if st["paused"] else pause_txt)

    def finish(early):
        s = st["s"]
        if st["blk"]:
            s.end_block(st["blk"], completed=False)
            st["blk"] = None
        v_rec.set("○ saving…")
        win.update()
        report = s.close(ended_early=early, extra={"gesture_time_used_s": sched.used_s} if TIMED else None)
        st["s"], st["phase"], st["closed"] = None, "setup", True
        summary = (f"Saved to {s.dir}\n\nBlocks: {report['blocks_recorded']} recorded of {report['blocks_planned']} "
                   f"planned ({report['blocks_missing']} not recorded)\nOK {report['blocks_ok']}   "
                   f"WARN {report['blocks_warn']}   FAIL {report['blocks_fail']}\n"
                   f"Samples in blocks: {report['samples_in_blocks']}   transition/break: "
                   f"{report['samples_transition_or_break']}   duplicates removed: {report['duplicate_samples_removed']}"
                   + ("\n\nSIMULATED watch - not real data" if report["simulated"] else ""))
        if TIMED:
            summary += "\n\nPer gesture (valid / attempted repetitions):\n" + "\n".join(
                f"  {g}: {v['valid_reps']} / {v['attempted_reps']}  {v['status']}" for g, v in report["gesture_completion"].items())
        bad = [b for b in report["blocks"] if b["quality"] != "OK"]
        if bad:
            summary += "\n\nNot OK:\n" + "\n".join(f"  block {b['block_id']} {b['label']}: {b['quality']} - {b['notes']}"
                                                  for b in bad[:12])
        print("SESSION", s.dir, json.dumps({k: v for k, v in report.items() if k != "blocks"}), flush=True)
        if not args.autotest:
            messagebox.showinfo("Session summary", summary)
        win.destroy()

    def end_early():
        if st["s"] and (args.autotest or messagebox.askyesno("End session", "End now? Recorded blocks are kept; "
                                                                            "the current block is marked incomplete.")):
            finish(True)

    b_start.config(command=start)
    b_pause.config(command=toggle_pause)
    b_end.config(command=end_early)
    win.protocol("WM_DELETE_WINDOW", lambda: end_early() if st["s"] else win.destroy())

    # --- repetition mode: gesture by gesture, each repetition followed by RESET, next gesture only after n/n ---
    def disp(g):
        return proto["display"].get(g, g.replace("_", " + "))

    def r_show_header(g, r, done_mark=""):
        v_prompt.set(f"CURRENT GESTURE: {disp(g)}")
        v_repl.set(f"REPETITION: {r}/{proto['reps']}{done_mark}")

    def r_begin(s, it):
        st["blk"] = s.begin_block()
        if it["kind"] == "RESET":
            v_stat.set("STATUS: RESET – RETURN TO STARTING POSITION")
            lbl_stat.config(fg="#e65100")
            v_big.set("RESET")
            lbl_big.config(fg="#e65100")
            v_rec.set("● REC  RESET")
            set_phase("r_reset")
        else:
            rest = it["gesture"] in proto["rest_labels"]
            v_stat.set(f"STATUS: GO – {'STAY RELAXED AND STILL' if rest else 'PERFORM ' + disp(it['gesture'])}")
            lbl_stat.config(fg="#c62828")
            v_big.set("GO!")
            lbl_big.config(fg="#c62828")
            v_rec.set(f"● REC  {disp(it['gesture'])} {it['rep']}/{proto['reps']}")
            beep(1000)
            set_phase("r_active")
        lbl_rec.config(fg="red")

    def r_end(s):
        b = st["blk"]
        s.end_block(b)
        st["blk"] = None
        v_rec.set("○ not recording")
        lbl_rec.config(fg="gray")
        if b["kind"] == "ACTIVE":
            st["last_g"] = b["gesture"]
            expected = (b["end_laptop_ns"] - b["start_laptop_ns"]) / 1e9 * RATE_HZ
            got = min(s.live["acc"], s.live["gyro"])
            if s.needs_retry(b):  # watch data missing: repeat this repetition (attempt kept, marked by quality)
                s.retry_last_rep()
                st["retries"] = st.get("retries", 0) + 1
                v_last.set(f"{disp(b['gesture'])} repetition {b['rep']}: only {got}/{expected:.0f} samples from the watch "
                           "- this repetition will be repeated")
                lbl_stat.config(fg="#c62828")
            else:
                v_last.set(f"{disp(b['gesture'])} repetition {b['rep']}/{proto['reps']} saved (~{got} samples per sensor)")
        nxt = s.next_item()
        if nxt and nxt["kind"] == "RESET":  # RESET starts right away, no idle tick in between
            r_show_header(nxt["gesture"], nxt["rep"], "  ✓")
            r_begin(s, nxt)
            return
        set_phase("wait")

    def r_intro(s, it):
        g = it["gesture"]
        r_show_header(g, it["rep"])
        v_stat.set("STATUS: DEMONSTRATION")
        lbl_stat.config(fg="#1565c0")
        v_big.set("watch")
        lbl_big.config(fg="#1565c0")
        v_instr.set(proto["instructions"].get(g, f"Perform {disp(g)}."))
        s.mark("start", "transition", len(s.blocks) + 1, g)
        key = hand_demo.demo_label(g)
        clip = key and os.path.exists(hand_demo.clip_path(key))
        st["demo"] = {"key": key, "frames": hand_demo.frames(key, v_wrist.get()) if clip else None,
                      "dur": (hand_demo.duration(key) if key else 1.0)}
        if clip:
            st["demo"]["dur"] = len(st["demo"]["frames"]) / hand_demo.FPS
        set_phase("r_demo")

    def reps_step(s, ok, el, ph):
        it = s.next_item()
        n_g = len(proto["sequence"])
        if st["t_start"]:
            gi = proto["sequence"].index(it["gesture"]) + 1 if it else n_g
            done_reps = sum(1 for b in s.blocks if b["kind"] == "ACTIVE") - st.get("retries", 0)
            v_info.set(f"Session: {s.pid} / {s.session}    Gesture {gi} / {n_g}    "
                       f"Repetitions done {done_reps} / {n_g * proto['reps']}    Elapsed {mmss(time.monotonic() - st['t_start'])}")
        if ph == "wait":
            last = st.get("last_g")
            if last and (it is None or it["gesture"] != last) and st.get("announced") != last:
                r_show_header(last, proto["reps"], "  ✓")
                v_stat.set(f"STATUS: {disp(last)} COMPLETED – {proto['reps']}/{proto['reps']}")
                lbl_stat.config(fg="#2e7d32")
                v_big.set("✓")
                lbl_big.config(fg="#2e7d32")
                st["announced"] = last
                set_phase("r_completed")
                return
            if it is None:
                finish(False)
                return
            if not ok:
                v_stat.set("STATUS: WAITING FOR WATCH")
                v_big.set("")
                v_instr.set("Open Gesture Capture on the watch and tap Start. If it never connects, end the session, "
                            "enter the watch's IP (Settings > Connections > Wi-Fi) in 'Watch IP' and start again.")
                st["force_intro"] = True
                return
            st["t_start"] = st["t_start"] or time.monotonic()
            if it["kind"] == "RESET":
                r_show_header(it["gesture"], it["rep"], "  ✓")
                r_begin(s, it)
            elif st["paused"]:
                v_stat.set("STATUS: PAUSED – click Resume")
                v_big.set("")
                st["force_intro"] = True
            elif (it["gesture"] != st.get("last_g") or it["gesture"] in proto["rest_labels"]
                  or st.pop("force_intro", False)):
                r_intro(s, it)  # new gesture (or REST, or after a pause/dropout): demo + countdown first
            else:
                r_show_header(it["gesture"], it["rep"])
                r_begin(s, it)
        elif ph == "r_demo":
            dm = st["demo"]
            if el < dm["dur"]:
                if dm["key"]:
                    show(dm["frames"][min(int(el * hand_demo.FPS), len(dm["frames"]) - 1)] if dm["frames"]
                         else hand_demo.render(dm["key"], el, v_wrist.get()))
            elif el >= dm["dur"] + 0.5:  # countdown only after the demonstration has finished
                if dm["key"]:
                    show(hand_demo.render(dm["key"], 0.0, v_wrist.get(), ghost_start=False))
                st["count"] = int(proto["countdown_s"])
                v_stat.set("STATUS: COUNTDOWN 3, 2, 1")
                v_big.set(str(st["count"]))
                beep(600)
                set_phase("r_countdown")
        elif ph == "r_countdown" and el >= 1.0:
            st["count"] -= 1
            st["t_phase"] += 1.0
            if st["count"] > 0:
                v_big.set(str(st["count"]))
                beep(600)
            elif not ok:
                st["force_intro"] = True
                set_phase("wait")
            else:
                s.mark("end", "transition", len(s.blocks) + 1, it["gesture"])
                r_begin(s, it)
        elif ph in ("r_active", "r_reset"):
            b = st["blk"]
            dur = (b["end_laptop_ns"] - b["start_laptop_ns"]) / 1e9
            left = (b["end_laptop_ns"] - now_ns()) / 1e9
            bar["value"] = min(1000, (1 - left / dur) * 1000)
            if ph == "r_active" and left < dur - 0.6:
                v_big.set(f"{max(0.0, left):.1f} s")
            if left <= 0:
                r_end(s)
        elif ph == "r_completed" and el >= proto["completed_s"]:
            set_phase("wait")

    # --- timed mode: GESTURE -> RELAX -> same gesture ... for gesture_s each, on the full dashboard ---
    def tdisp(g):
        return proto["display"].get(g, g.replace("_", " + "))

    def t_header(s, it):
        g = it["gesture"]
        v_prompt.set(f"CURRENT GESTURE: {tdisp(g)}")
        v_repl.set(f"REPETITION {it['rep']}   ·   valid {sched.valid[g]} of min {proto['min_reps']}")
        v_instr.set(proto["instructions"].get(g, f"Perform {tdisp(g)}."))

    def t_gesture_image(g):
        key = hand_demo.demo_label(g)
        show(hand_demo.render(key, 0.0, v_wrist.get(), ghost_start=False) if key
             else hand_demo.render("none", 0.0, v_wrist.get()))

    def t_begin(s, it):
        st["blk"] = s.begin_block()
        t_header(s, it)
        if it["kind"] == "RELAX":
            word(proto["relax_label"], "#2e7d32")
            v_stat.set("STATUS: RELAX – short break, then the same gesture again")
            lbl_stat.config(fg="#2e7d32")
            v_rec.set(f"● REC  RELAX (after {tdisp(it['gesture'])} {it['rep']})")
            set_phase("t_relax")
        else:
            word(tdisp(it["gesture"]), "#c62828")
            v_stat.set(f"STATUS: RECORDING – PERFORM {tdisp(it['gesture'])}")
            lbl_stat.config(fg="#c62828")
            v_rec.set(f"● REC  {tdisp(it['gesture'])} {it['rep']}")
            if proto["beep"] and not (it["gesture"] in proto["rest_labels"] and it["rep"] > 1):
                beep(1000)  # REST repetitions run back to back: beep only when REST starts
            set_phase("t_active")
        lbl_rec.config(fg="red")

    def timed_step(s, ok, el, ph):
        now = time.monotonic()
        g = sched.gesture()
        if g and st["t_start"]:
            used = now - sched.g_start if sched.g_start is not None else 0
            v_info.set(f"Participant: {s.pid}    Session: {s.session}    Gesture {sched.gi + 1} / {len(proto['sequence'])}: "
                       f"{tdisp(g)}    Gesture time {mmss(used)} / {mmss(proto['gesture_s'])}    "
                       f"Session {mmss(now - st['t_start'])} / {mmss(proto['gesture_s'] * len(proto['sequence']))}")
            bar["value"] = min(1000, used / proto["gesture_s"] * 1000)
        if ph == "wait":
            if not ok:  # pause this gesture's clock while the watch is not streaming
                st.setdefault("dc_since", now)
                word("PLEASE WAIT", "#9e9e9e")
                v_stat.set("STATUS: WAITING FOR WATCH DATA (gesture clock paused)")
                lbl_stat.config(fg="#9e9e9e")
                return
            if "dc_since" in st:
                sched.shift(now - st.pop("dc_since"))
            it = sched.next_item(now)
            if it is None:
                finish(False)
                return
            s.plan.append(it)
            if it["kind"] == "RELAX":
                t_begin(s, it)
                return
            st["it"] = it
            st["t_start"] = st["t_start"] or now
            t_header(s, it)
            word(tdisp(it["gesture"]), "#1565c0")
            v_rec.set("○ not recording")
            lbl_rec.config(fg="gray")
            s.mark("start", "transition", len(s.blocks) + 1, it["gesture"])
            key = hand_demo.demo_label(it["gesture"])
            if proto["show_demo"] and it["rep"] == 1 and key:
                st["demo"] = {"key": key, "dur": hand_demo.duration(key)}
                v_stat.set("STATUS: DEMONSTRATION")
                lbl_stat.config(fg="#1565c0")
                set_phase("t_demo")
            else:
                t_gesture_image(it["gesture"])
                v_stat.set(f"STATUS: GET READY – {tdisp(it['gesture'])}")
                lbl_stat.config(fg="#1565c0")
                set_phase("t_lead")
        elif ph == "t_demo":
            dm = st["demo"]
            if el < dm["dur"]:
                show(hand_demo.render(dm["key"], el, v_wrist.get()))
            elif el >= dm["dur"] + 0.5:
                t_gesture_image(st["it"]["gesture"])
                set_phase("t_lead")
        elif ph == "t_lead" and el >= st["it"]["lead_in_s"]:
            s.mark("end", "transition", len(s.blocks) + 1, st["it"]["gesture"])
            t_begin(s, st["it"])
        elif ph in ("t_active", "t_relax") and st["blk"]:
            b = st["blk"]
            if now_ns() >= b["end_laptop_ns"]:
                s.end_block(b)
                st["blk"] = None
                if b["kind"] == "ACTIVE":
                    sched.report(b["gesture"], not s.needs_retry(b))
                set_phase("wait")

    def tick():
        if st.get("closed"):
            return
        try:
            _tick()
        finally:
            if not st.get("closed"):
                win.after(40, tick)

    def _tick():
        s = st["s"]
        if not s or st.get("closed"):
            return
        ok, stats = s.watch_status()
        if ok and s.rx.watch and not s.rx.watch.startswith("127.") and not st.get("ip_saved"):
            with open(ip_file, "w") as f:  # remembered for next time (broadcast discovery can be blocked by routers)
                f.write(s.rx.watch)
            st["ip_saved"] = True
        src = s.rx.watch or "?"
        src += "  (SIMULATED - not real data)" if src.startswith("127.") else ""
        v_status.set((f"● streaming from {src}   " if ok else "○ NO DATA - tap Start on the watch   ") + stats)
        el = time.monotonic() - st["t_phase"]
        ph = st["phase"]
        done = len(s.blocks)
        if TIMED:
            timed_step(s, ok, el, ph)
        elif REPS:
            reps_step(s, ok, el, ph)
        elif st["t_start"]:
            v_info.set(f"Session: {s.pid} / {s.session}    Block: {min(done + 1, n_blocks)} / {n_blocks}    "
                       f"Completed: {done}    Recorded {mmss(done * proto['block_s'])} / "
                       f"{mmss(proto['total_min'] * 60)}    Elapsed {mmss(time.monotonic() - st['t_start'])}")
        label = s.next_label()
        if REPS or TIMED:
            pass
        elif ph == "wait":
            if label is None:
                finish(False)
                return
            if st["paused"]:
                v_prompt.set("Paused")
                v_big.set("")
                v_instr.set("Click Resume to continue")
            elif not ok:
                v_prompt.set("Waiting for watch…")
                v_big.set("")
                v_instr.set("Open Gesture Capture on the watch and tap Start. If it never connects, end the session, "
                            "enter the watch's IP (Settings > Connections > Wi-Fi) in 'Watch IP' and start again.")
            else:
                st["t_start"] = st["t_start"] or time.monotonic()
                action = proto.get("cursor_action", {}).get(label)
                v_prompt.set(f"Next: {label.replace('_', '-')}" + (f"  (cursor {action})" if action else "")
                             + f"   block {done + 1} of {n_blocks}")
                v_big.set("watch")
                lbl_big.config(fg="#1565c0")
                v_instr.set(proto["instructions"].get(label, f"Perform {label} repeatedly until the block ends."))
                bar["value"] = 0
                s.mark("start", "transition", done + 1, label)
                key = demo_key(label)
                clip = key and os.path.exists(hand_demo.clip_path(key))
                st["demo"] = {"key": key, "frames": hand_demo.frames(key, v_wrist.get()) if clip else None,
                              "dur": hand_demo.duration(key) if key else 1.0}
                if clip:
                    st["demo"]["dur"] = len(st["demo"]["frames"]) / hand_demo.FPS
                set_phase("demo")
        elif ph == "demo":
            dm = st["demo"]
            if el < dm["dur"]:
                if dm["key"]:
                    show(dm["frames"][min(int(el * hand_demo.FPS), len(dm["frames"]) - 1)] if dm["frames"]
                         else hand_demo.render(dm["key"], el, v_wrist.get()))
            elif el >= dm["dur"] + 0.5:  # countdown only after the demonstration has finished
                if dm["key"]:
                    show(hand_demo.render(dm["key"], 0.0, v_wrist.get(), ghost_start=False))
                st["count"] = int(proto["countdown_s"])
                v_big.set(str(st["count"]))
                beep(600)
                set_phase("countdown")
        elif ph == "countdown" and el >= 1.0:
            st["count"] -= 1
            st["t_phase"] += 1.0
            if st["count"] > 0:
                v_big.set(str(st["count"]))
                beep(600)
            elif not ok:
                v_big.set("")
                set_phase("wait")  # watch dropped during the countdown: wait, then demo again
            else:
                s.mark("end", "transition", done + 1, label)
                st["blk"] = s.begin_block()
                beep(1000)
                v_rec.set(f"● REC  {label.replace('_', '-')}")
                lbl_rec.config(fg="red")
                set_phase("block")
        elif ph == "block":
            b = st["blk"]
            left = (b["end_laptop_ns"] - now_ns()) / 1e9
            bar["value"] = min(1000, (1 - left / proto["block_s"]) * 1000)
            v_big.set("GO!" if left > proto["block_s"] - 1 else f"{max(0.0, left):.0f} s")
            lbl_big.config(fg="#c62828")
            if left <= 0:
                s.end_block(b)
                st["blk"] = None
                v_rec.set("○ not recording")
                lbl_rec.config(fg="gray")
                v_last.set(f"Block {b['block_id']} {b['label']} saved: ~{s.live['acc']} acc / {s.live['gyro']} gyro samples "
                           "(final quality check runs at the end)")
                if proto["break_s"] > 0 and s.next_label():
                    s.mark("start", "break")
                    v_prompt.set("BREAK - relax (not recorded as a gesture)")
                    v_instr.set("")
                    set_phase("break")
                else:
                    set_phase("wait")
        elif ph == "break":
            v_big.set(f"{max(0.0, proto['break_s'] - el):.0f} s")
            lbl_big.config(fg="gray")
            if el >= proto["break_s"]:
                s.mark("end", "break")
                set_phase("wait")
        st["ticks"] += 1
        if st["ticks"] % 3:
            return
        pts = s.recent(5)
        tnow = now_ns()
        last = {p[1]: p for p in pts}  # latest sample per sensor
        if last:
            v_live.set("Live  " + "     ".join(f"{sn} x {last[sn][2]:+6.2f}  y {last[sn][3]:+6.2f}  z {last[sn][4]:+6.2f}"
                                   for sn in ("acc", "gyro") if sn in last))
        for sn, ax in zip(("acc", "gyro"), axes):
            sp = [p for p in pts if p[1] == sn]
            xs = [(p[0] - tnow) / 1e9 for p in sp]
            for i, k in enumerate("xyz"):
                lines[sn, k].set_data(xs, [p[2 + i] for p in sp])
            ax.relim()
            ax.autoscale_view(scalex=False)
        canvas.draw_idle()

    if args.autotest:
        v_pid.set("P900")
        win.after(500, start)
    tick()
    win.mainloop()


# --- self-test (simulated watch) -----------------------------------------------------------------------------
def selftest():
    import tempfile
    import fake_watch

    def run_session(root, proto, script, prep=0.15, retry=True):
        """script(block_index) -> dict(drop=n, dup=bool, pause=(from_s, to_s)) applied inside that block."""
        wsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        wsock.bind(("127.0.0.1", 0))
        fx = {"drop": set(), "dup": False, "pause": False}
        stop = threading.Event()
        threading.Thread(target=fake_watch.run, daemon=True,
                         args=(stop, wsock, lambda q: q in fx["drop"], lambda: fx["pause"], lambda q: fx["dup"])).start()
        s = BlockSession(root, "P001", {"wrist": "left"}, proto, watch_ip="127.0.0.1", port=0,
                         ctrl_port=wsock.getsockname()[1])
        t0 = time.time()
        while not s.watch_status()[0]:
            assert time.time() - t0 < 5, "fake watch never connected"
            time.sleep(0.05)
        while s.next_label():
            i = len(s.blocks)
            s.mark("start", "transition", i + 1, s.next_label())
            time.sleep(prep)  # stands in for demo + countdown
            s.mark("end", "transition", i + 1, s.next_label())
            sc = script(i)
            b = s.begin_block()
            if sc.get("drop"):
                fx["drop"] = set(range(s.rx.expected_seq + 5, s.rx.expected_seq + 5 + sc["drop"]))
            fx["dup"] = sc.get("dup", False)
            while now_ns() < b["end_laptop_ns"]:
                rel = (now_ns() - b["start_laptop_ns"]) / 1e9
                p = sc.get("pause")
                fx["pause"] = bool(p and p[0] <= rel < p[1])
                time.sleep(0.005)
            fx["pause"] = fx["dup"] = False
            fx["drop"] = set()
            s.end_block(b)
            if retry and s.needs_retry(b):
                s.retry_last_rep()
            time.sleep(0.05)  # late packets of this block arrive before the next one
        report = s.close()
        stop.set()
        return s, report

    root = tempfile.mkdtemp()
    proto = {"name": "selftest", "mode": "blocks", "block_s": 1.0, "total_min": 6 / 60, "countdown_s": 3, "break_s": 0,
             "sequence": ["FORWARD", "RIGHT", "REST"], "instructions": {}, "source": "selftest"}
    script = {1: {"drop": 3}, 2: {"dup": True}, 3: {"pause": (0.3, 0.45)}, 4: {"pause": (0.0, 1.01)}}
    s, rep = run_session(root, proto, lambda i: script.get(i, {}))
    man = list(csv.DictReader(open(os.path.join(s.dir, "metadata", "segment_manifest.csv"))))
    print("[SIMULATED] blocks:", [(m["block_id"], m["label"], m["quality"], m["n_acc"], m["notes"]) for m in man])
    assert [m["label"] for m in man] == ["FORWARD", "RIGHT", "REST", "FORWARD", "RIGHT", "REST"]
    q = [m["quality"] for m in man]
    assert q[0] == "OK" and q[5] == "OK", q
    assert q[1] == "WARN" and int(man[1]["lost_packets"]) == 3, man[1]
    assert q[2] == "WARN" and int(man[2]["duplicates"]) > 0 and abs(int(man[2]["n_acc"]) - 100) <= 3, man[2]
    assert q[3] == "WARN" and float(man[3]["max_gap_ms"]) > 100, man[3]
    assert q[4] == "FAIL", man[4]
    for m in man:  # every row lies inside its block, by watch timestamp; labels and IDs carried on every row
        s_w, e_w = int(m["start_watch_ns"]), int(m["end_watch_ns"])
        assert abs((e_w - s_w) / 1e9 - 1.0) < 0.01, m  # boundaries exactly block_s apart (offset drift only)
        for r in csv.DictReader(open(os.path.join(s.dir, m["file"]))):
            assert s_w <= int(r["timestamp_ns"]) < e_w and 0 <= float(r["t_rel_s"]) < (e_w - s_w) / 1e9  # offset drift can make it 1.00x s
            assert r["label"] == m["label"] and r["participant"] == "P001" and r["session"] == s.session
    # clock sync: per-block offset equals the simulator's watch-laptop offset
    for b in csv.DictReader(open(os.path.join(s.dir, "metadata", "blocks.csv"))):
        assert abs(int(b["offset_start_ns"]) - fake_watch.WATCH_OFFSET_NS) < 5_000_000, b
    assert rep["samples_transition_or_break"] > 0  # prep samples exist in raw but in no segment
    # simulated sessions stay out of the training files unless asked
    assert len(list(csv.DictReader(open(os.path.join(root, "combined_labelled.csv"))))) == 0
    assert rebuild_combined(root, include_simulated=True) == 6
    # never overwrite: a second session gets a new folder; an existing folder is refused
    s2, _ = run_session(root, {**proto, "total_min": 1 / 60}, lambda i: {})
    assert s2.session == "session_002" and os.path.exists(os.path.join(s.dir, "raw", "sensor_stream.csv"))
    try:
        os.makedirs(s.dir)
        raise AssertionError("existing session folder was not refused")
    except FileExistsError:
        pass
    # re-segmenting reproduces the same manifest
    before = open(os.path.join(s.dir, "metadata", "segment_manifest.csv")).read()
    segment_session(s.dir)
    assert open(os.path.join(s.dir, "metadata", "segment_manifest.csv")).read() == before
    # time-compressed full protocol: 60 blocks, sequence repeats
    full = load_protocol(os.path.join(REPO, "protocols", "block_default.json"))
    labels = [it["label"] for it in plan_blocks(full)]
    assert len(labels) == 60 and labels[10] == "FORWARD" and labels[59] == "DOUBLE_TAP"
    s3, rep3 = run_session(root, {**full, "block_s": 0.25, "total_min": 0.25}, lambda i: {})
    man3 = list(csv.DictReader(open(os.path.join(s3.dir, "metadata", "segment_manifest.csv"))))
    assert [m["label"] for m in man3] == labels, "labels must follow the repeated sequence"
    assert rep3["blocks_fail"] == 0, rep3
    print(f"[SIMULATED] 60-block compressed run: OK {rep3['blocks_ok']} WARN {rep3['blocks_warn']} FAIL {rep3['blocks_fail']}")
    # ---- repetition mode: full 9-gesture protocol x 15 reps, compressed in time ----
    rp = load_protocol(os.path.join(REPO, "protocols", "reps_default.json"))
    plan = plan_blocks(rp)
    assert len(plan) == 8 * 15 * 2 + 15, len(plan)
    # tiny windows: the live sample count is not meaningful at 0.12 s, so the retry rule is tested separately below
    s4, rep4 = run_session(root, {**rp, "rep_s": 0.12, "rest_s": 0.12, "reset_s": 0.08}, lambda i: {}, prep=0.0, retry=False)
    man4 = list(csv.DictReader(open(os.path.join(s4.dir, "metadata", "segment_manifest.csv"))))
    seq4 = [(m["kind"], m["gesture"], int(m["rep"])) for m in man4]
    assert seq4 == [(it["kind"], it["gesture"], it["rep"]) for it in plan], "recorded order must follow the plan"
    for g in rp["sequence"]:
        act = [int(m["rep"]) for m in man4 if m["kind"] == "ACTIVE" and m["gesture"] == g]
        assert act == list(range(1, 16)), (g, act)  # exactly 15, numbered 1..15, in order
        resets = [m for m in man4 if m["kind"] == "RESET" and m["gesture"] == g]
        assert len(resets) == (0 if g == "REST" else 15), (g, len(resets))  # REST has no RESET
    for a, b in zip(man4, man4[1:]):
        if a["kind"] == "ACTIVE" and a["gesture"] != "REST":
            assert b["kind"] == "RESET" and b["gesture"] == a["gesture"] and b["rep"] == a["rep"], (a, b)
        if a["kind"] == "RESET":
            nxt = (b["gesture"], int(b["rep"]))  # RESET never advances the gesture before 15/15
            assert nxt == ((a["gesture"], int(a["rep"]) + 1) if int(a["rep"]) < 15 else nxt) and b["kind"] == "ACTIVE", (a, b)
            if int(a["rep"]) < 15:
                assert b["gesture"] == a["gesture"], (a, b)
    gest_order = [g for i, g in enumerate(m["gesture"] for m in man4 if m["kind"] == "ACTIVE")
                  if i == 0 or g != [x["gesture"] for x in man4 if x["kind"] == "ACTIVE"][i - 1]]
    assert gest_order == rp["sequence"], gest_order  # each gesture appears once, in order: next only after 15/15
    for m in man4:
        rows = list(csv.DictReader(open(os.path.join(s4.dir, m["file"]))))
        assert all(r["label"] == m["label"] and r["kind"] == m["kind"] and r["rep"] == m["rep"] for r in rows)
        assert (m["label"] == "RESET") == (m["kind"] == "RESET"), m  # a return movement is never a direction label
        if m["kind"] == "RESET":
            assert m["file"].startswith(f"segments/RESET_after_{m['gesture']}_rep"), m
    assert sum(rep4["usable_reps_per_gesture"].values()) >= 9 * 15 - 3, rep4  # quality of 0.12 s windows may vary
    print(f"[SIMULATED] reps mode: {len(man4)} intervals, 15 ACTIVE per gesture, {rep4['reset_intervals']} RESET")
    # retry: a repetition with no watch data is repeated (same gesture, same rep number), then the sequence goes on
    small = {**rp, "sequence": ["FORWARD", "REST"], "reps": 3, "rep_s": 0.4, "rest_s": 0.4, "reset_s": 0.2}
    # plan: F1 R F2 R F3 R REST1 REST2 REST3 -> drop all data in F2 (index 2)
    s5, rep5 = run_session(root, small, lambda i: {"pause": (0.0, 0.5)} if i == 2 else {}, prep=0.05)
    man5 = list(csv.DictReader(open(os.path.join(s5.dir, "metadata", "segment_manifest.csv"))))
    seq5 = [(m["kind"][0], m["gesture"], m["rep"], m["quality"]) for m in man5]
    assert [x[:3] for x in seq5] == [("A", "FORWARD", "1"), ("R", "FORWARD", "1"), ("A", "FORWARD", "2"), ("R", "FORWARD", "2"),
                                     ("A", "FORWARD", "2"), ("R", "FORWARD", "2"), ("A", "FORWARD", "3"), ("R", "FORWARD", "3"),
                                     ("A", "REST", "1"), ("A", "REST", "2"), ("A", "REST", "3")], seq5
    assert seq5[2][3] == "FAIL" and rep5["usable_reps_per_gesture"] == {"FORWARD": 3, "REST": 3}, (seq5, rep5)
    print("[SIMULATED] retry: dropped repetition repeated in the same gesture ->", rep5["usable_reps_per_gesture"])
    # combined file: older (block) and new (rep) segment layouts merge by column name
    rebuild_combined(root, include_simulated=True)
    with open(os.path.join(root, "combined_labelled.csv")) as f:
        head = next(csv.reader(f))
    assert head == SEGMENT_FIELDS + ["quality"], head
    # ---- timed (gesture-wise) mode: 9 gestures, allocation per gesture, GESTURE -> RELAX -> same gesture ----
    def run_timed(root, proto, drop_for=()):
        wsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        wsock.bind(("127.0.0.1", 0))
        fx = {"g": None}
        stop = threading.Event()
        threading.Thread(target=fake_watch.run, daemon=True,  # drop every 2nd packet while a listed gesture runs
                         args=(stop, wsock, lambda q: fx["g"] in drop_for and q % 2 == 0)).start()
        s = BlockSession(root, "P001", {"wrist": "left"}, proto, watch_ip="127.0.0.1", port=0,
                         ctrl_port=wsock.getsockname()[1])
        while not s.watch_status()[0]:
            time.sleep(0.05)
        sched = TimedSchedule(proto)
        while (it := sched.next_item(time.monotonic())) is not None:  # same calls as the GUI's timed_step
            fx["g"] = it["gesture"]
            s.plan.append(it)
            if it["kind"] == "ACTIVE" and it["lead_in_s"]:
                s.mark("start", "transition", len(s.blocks) + 1, it["gesture"])
                time.sleep(it["lead_in_s"])
            b = s.begin_block()
            while now_ns() < b["end_laptop_ns"]:
                time.sleep(0.002)
            s.end_block(b)
            if b["kind"] == "ACTIVE":
                sched.report(b["gesture"], not s.needs_retry(b))
        report = s.close(extra={"gesture_time_used_s": sched.used_s})
        stop.set()
        return s, report, sched

    tp = load_protocol(os.path.join(REPO, "protocols", "gesture_timed.json"))
    assert tp["mode"] == "timed" and tp["gesture_s"] == 120 and len(tp["sequence"]) == 9 and tp["min_reps"] == 15
    assert tp["sequence"][-1] == "REST" and tp["relax_label"] == "RELAX"
    fast = {**tp, "gesture_s": 7.0, "active_s": 0.25, "relax_s": 0.1, "rest_active_s": 0.25, "lead_in_s": 0.03}
    s6, rep6, sch6 = run_timed(root, fast)
    man6 = list(csv.DictReader(open(os.path.join(s6.dir, "metadata", "segment_manifest.csv"))))
    comp = rep6["gesture_completion"]
    print("[SIMULATED] timed mode valid/attempted:", {g: f"{v['valid_reps']}/{v['attempted_reps']}" for g, v in comp.items()})
    assert all(v["status"] == "complete" and v["valid_reps"] >= 15 for v in comp.values()), comp
    assert rep6["incomplete_gestures"] == []
    # order: each gesture once, in sequence; RELAX always follows its repetition and returns to the same gesture
    seen = [m["gesture"] for i, m in enumerate(man6) if i == 0 or m["gesture"] != man6[i - 1]["gesture"]]
    assert seen == tp["sequence"], seen
    for a, b in zip(man6, man6[1:]):
        if a["kind"] == "ACTIVE" and a["gesture"] != "REST":
            assert b["kind"] == "RELAX" and b["label"] == "RELAX" and (b["gesture"], b["rep"]) == (a["gesture"], a["rep"]), (a, b)
        if a["kind"] == "RELAX" and b["gesture"] == a["gesture"]:
            assert b["kind"] == "ACTIVE" and int(b["rep"]) == int(a["rep"]) + 1, (a, b)
    assert not any(m["kind"] == "RELAX" and m["gesture"] == "REST" for m in man6)  # REST: no RELAX between reps
    assert {m["label"] for m in man6 if m["kind"] == "RELAX"} == {"RELAX"}
    assert {m["label"] for m in man6 if m["gesture"] == "REST"} == {"REST"}  # REST and RELAX never share a label
    # allocation: every gesture's intervals fit inside its gesture_s, and the time was used (no early move-on)
    for g in tp["sequence"]:
        iv = [m for m in man6 if m["gesture"] == g]
        span = (int(iv[-1]["end_laptop_ns"]) - int(iv[0]["start_laptop_ns"])) / 1e9
        assert fast["gesture_s"] - 0.6 <= span <= fast["gesture_s"] + 0.05, (g, span)
        reps = [int(m["rep"]) for m in iv if m["kind"] == "ACTIVE"]
        assert reps == list(range(1, len(reps) + 1)), (g, reps)
    for m in man6:
        rows = list(csv.DictReader(open(os.path.join(s6.dir, m["file"]))))
        assert rows and all(r["label"] == m["label"] and r["kind"] == m["kind"] and r["rep"] == m["rep"] for r in rows)
    meta6 = json.load(open(os.path.join(s6.dir, "metadata", "session_metadata.json")))
    assert set(meta6["gesture_time_used_s"]) == set(tp["sequence"]) and meta6["protocol"]["mode"] == "timed"
    # too few valid repetitions inside the allocation -> flagged INCOMPLETE, never silently accepted
    s7, rep7, _ = run_timed(root, {**fast, "sequence": ["FORWARD", "REST"], "gesture_s": 3.0, "min_reps": 6},
                            drop_for=("FORWARD",))
    c7 = rep7["gesture_completion"]
    print("[SIMULATED] timed dropout:", {g: (v["valid_reps"], v["status"]) for g, v in c7.items()})
    assert c7["FORWARD"]["status"] == "INCOMPLETE" and c7["REST"]["status"] == "complete", c7
    assert rep7["incomplete_gestures"] == ["FORWARD"]
    print("block_session selftest OK ->", root)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--protocol", default=os.path.join(REPO, "protocols", "gesture_timed.json"))
    ap.add_argument("--out", default="data/participants")
    ap.add_argument("--watch", help="watch IP (default: broadcast discovery)")
    ap.add_argument("--resegment", help="re-run segmentation for one session folder")
    ap.add_argument("--rebuild-combined", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--autotest", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    if a.selftest:
        selftest()
    elif a.resegment:
        print(json.dumps({k: v for k, v in segment_session(a.resegment).items() if k != "blocks"}, indent=2))
        rebuild_combined(os.path.dirname(os.path.dirname(os.path.abspath(a.resegment))))
    elif a.rebuild_combined:
        print("segments:", rebuild_combined(a.out))
    else:
        gui(a)
