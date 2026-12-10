"""Phase 3: labelled gesture data collection (laptop side). Reuses receiver.py for the watch stream.

    .venv\\Scripts\\python tools\\collect.py                 # GUI, finds the watch by broadcast
    .venv\\Scripts\\python tools\\collect.py --watch 127.0.0.1   # e.g. with tools\\fake_watch.py
    .venv\\Scripts\\python tools\\collect.py --selftest      # headless test against a simulated watch

Output (no names are ever stored; participants are P001, P002, ...):
  data/dataset/participants.csv                 id, created, wrist, handedness, age_band
  data/dataset/manifest.csv                     one row per rep, all participants (appended at session end)
  data/dataset/<P>/<S...>/session.json          participant, metadata, settings, times, totals
  data/dataset/<P>/<S...>/stream_*.csv          whole session, raw (receiver.py format)
  data/dataset/<P>/<S...>/events.csv            laptop_ns,event,gesture,rep,trial (start/end/redo/skip markers)
  data/dataset/<P>/<S...>/reps.csv              this session's rep table (rewritten after every rep)
  data/dataset/<P>/<S...>/reps/<trial>_<gesture>_r<rep>.csv   samples of one rep, labelled
  data/dataset/<P>/<S...>/quality_report.txt
"""
import argparse, collections, csv, json, os, random, socket, subprocess, sys, threading, time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from receiver import Receiver, now_ns, DATA_PORT, CTRL_PORT  # noqa: E402
import hand_demo  # noqa: E402

# (label, prompt, instruction). Edit instructions here if the protocol changes.
GESTURES = [
    # Directional gestures = whole forearm + hand move together, wrist kept straight (decided 2026-12-10).
    ("right", "RIGHT", "Move your whole forearm and hand to the RIGHT, wrist straight, then stop"),
    ("left", "LEFT", "Move your whole forearm and hand to the LEFT, wrist straight, then stop"),
    ("up", "UP", "Move your whole forearm and hand UP, wrist straight, then stop"),
    ("down", "DOWN", "Move your whole forearm and hand DOWN, wrist straight, then stop"),
    ("up_right", "UP-RIGHT", "Move your whole forearm and hand diagonally UP and RIGHT, then stop"),
    ("up_left", "UP-LEFT", "Move your whole forearm and hand diagonally UP and LEFT, then stop"),
    ("down_right", "DOWN-RIGHT", "Move your whole forearm and hand diagonally DOWN and RIGHT, then stop"),
    ("down_left", "DOWN-LEFT", "Move your whole forearm and hand diagonally DOWN and LEFT, then stop"),
    ("double_tap", "DOUBLE-TAP", "Tap thumb against index + middle fingers twice, quickly"),
    ("none", "NONE (no gesture)", "Keep your hand relaxed and still - no gesture"),
]
LABELS = [g[0] for g in GESTURES]
RATE_HZ = 100
REP_FIELDS = ["participant", "session", "trial", "gesture", "rep", "status", "notes", "file", "go_ns", "end_ns",
              "duration_s", "n_acc", "n_gyro", "rate_acc", "rate_gyro", "lost_packets", "max_gap_ms", "gyro_peak"]


def assess(rows, dur_s, lost, gesture):
    """Quality of one rep. rows: (laptop_ns, sensor, x, y, z). Returns (status, notes, metrics)."""
    status, notes = "ok", []
    m = {"lost_packets": lost}
    worst_gap = 0.0
    for s in ("acc", "gyro"):
        ts = sorted(r[0] for r in rows if r[1] == s)
        m[f"n_{s}"] = len(ts)
        m[f"rate_{s}"] = round((len(ts) - 1) / ((ts[-1] - ts[0]) / 1e9), 1) if len(ts) > 1 else 0.0
        expected = dur_s * RATE_HZ
        if len(ts) < 0.9 * expected:
            status = "fail"
            notes.append(f"{s}: {len(ts)}/{expected:.0f} samples" + (" - watch not streaming?" if not ts else ""))
        if ts:
            gaps = [(b - a) / 1e6 for a, b in zip(ts, ts[1:])]
            worst_gap = max([worst_gap] + gaps)
    m["max_gap_ms"] = round(worst_gap, 1)
    if worst_gap > 200:
        status = "fail"
        notes.append(f"{worst_gap:.0f} ms gap (disconnect?)")
    elif worst_gap > 50 and status == "ok":
        status = "warn"
        notes.append(f"{worst_gap:.0f} ms gap")
    if lost:
        if status == "ok":
            status = "warn"
        notes.append(f"{lost} packet(s) lost")
    peak = max((abs(r[2]) ** 2 + abs(r[3]) ** 2 + abs(r[4]) ** 2) ** 0.5 for r in rows if r[1] == "gyro") if m["n_gyro"] else 0.0
    m["gyro_peak"] = round(peak, 2)
    if gesture != "none" and m["n_gyro"] and peak < 0.5:
        status = "fail"
        notes.append(f"no movement detected (gyro peak {peak:.2f} rad/s)")
    return status, "; ".join(notes), m


def next_participant_id(root):
    path = os.path.join(root, "participants.csv")
    ids = [r["id"] for r in csv.DictReader(open(path))] if os.path.exists(path) else []
    return f"P{len(ids) + 1:03d}", ids


def register_participant(root, pid, meta):
    path = os.path.join(root, "participants.csv")
    new = not os.path.exists(path)
    known = [] if new else [r["id"] for r in csv.DictReader(open(path))]
    if pid in known:
        return
    with open(path, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["id", "created", "wrist", "handedness", "age_band"])
        w.writerow([pid, time.strftime("%Y-%m-%d %H:%M:%S"), meta.get("wrist", ""), meta.get("handedness", ""), meta.get("age_band", "")])


class Collector:
    """Session logic, independent of the GUI so it can be tested headless."""

    def __init__(self, root, participant, meta, reps=5, dur=2.0, none_dur=3.0, watch_ip=None,
                 port=DATA_PORT, ctrl_port=CTRL_PORT, seed=None, gestures=LABELS):
        self.root, self.pid, self.meta = root, participant, meta
        self.reps, self.dur, self.none_dur = reps, dur, none_dur
        self.session = time.strftime("S%Y%m%d_%H%M%S")
        self.dir = os.path.join(root, participant, self.session)
        os.makedirs(os.path.join(self.dir, "reps"), exist_ok=True)
        register_participant(root, participant, meta)
        self.buf = collections.deque(maxlen=RATE_HZ * 2 * 120)  # last ~2 min of (laptop_ns, sensor, x, y, z, seq, t)
        self.rx = Receiver(watch_ip, out_dir=self.dir, port=port, ctrl_port=ctrl_port, on_sample=self._on_sample)
        self.stop_ev = threading.Event()
        threading.Thread(target=self.rx.run, args=(self.stop_ev,), daemon=True).start()
        rnd = random.Random(seed)
        self.queue = []  # (gesture, rep) - one shuffled round per rep so fatigue spreads over all gestures
        for r in range(1, reps + 1):
            rnd_round = list(gestures)
            rnd.shuffle(rnd_round)
            self.queue += [(g, r) for g in rnd_round]
        self.target = collections.Counter({g: reps for g in gestures})
        self.done = collections.Counter()
        self.rows = []  # rep table
        self.trial = 0
        self.started = time.strftime("%Y-%m-%d %H:%M:%S")
        self.events = open(os.path.join(self.dir, "events.csv"), "w", newline="")
        self.events.write("laptop_ns,event,gesture,rep,trial\n")
        self._write_session_json()

    # --- stream -------------------------------------------------------------------------------
    def _on_sample(self, recv_ns, seq, sensor, t, laptop_ns, x, y, z):  # receiver thread, under rx.lock
        if laptop_ns:
            self.buf.append((laptop_ns, sensor, x, y, z, seq, t))

    def watch_status(self):
        age = (now_ns() - self.rx.last_packet_ns) / 1e9 if self.rx.last_packet_ns else None
        streaming = self.rx.offset is not None and age is not None and age < 0.5
        return streaming, self.rx.stats()

    def recent(self, seconds=5):
        cut = now_ns() - int(seconds * 1e9)
        with self.rx.lock:
            return [r for r in self.buf if r[0] >= cut]

    # --- trials ----------------------------------------------------------------------------------
    def duration_for(self, gesture):
        return self.none_dur if gesture == "none" else self.dur

    def begin(self):
        """Start recording the rep at the front of the queue (call at GO). Returns the open trial."""
        gesture, rep = self.queue.pop(0)
        self.trial += 1
        go = now_ns()
        tr = {"gesture": gesture, "rep": rep, "trial": self.trial, "go_ns": go,
              "end_ns": go + int(self.duration_for(gesture) * 1e9), "lost0": self.rx.lost}
        self._event(go, "start", tr)
        return tr

    def finish(self, tr):
        """Call >= 0.3 s after tr['end_ns'] so late packets have arrived. Cuts, checks, saves the rep."""
        with self.rx.lock:
            win = [r for r in self.buf if tr["go_ns"] <= r[0] <= tr["end_ns"]]
            lost = self.rx.lost - tr["lost0"]
        self._event(tr["end_ns"], "end", tr)
        status, notes, m = assess([r[:5] for r in win], self.duration_for(tr["gesture"]), lost, tr["gesture"])
        fname = f"reps/t{tr['trial']:03d}_{tr['gesture']}_r{tr['rep']:02d}.csv"
        with open(os.path.join(self.dir, fname), "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["laptop_ns", "timestamp_ns", "sensor", "x", "y", "z", "seq", "label", "participant", "session", "rep"])
            for ln, s, x, y, z, seq, t in win:
                w.writerow([ln, t, s, x, y, z, seq, tr["gesture"], self.pid, self.session, tr["rep"]])
        row = {"participant": self.pid, "session": self.session, "trial": tr["trial"], "gesture": tr["gesture"],
               "rep": tr["rep"], "status": status, "notes": notes, "file": fname, "go_ns": tr["go_ns"],
               "end_ns": tr["end_ns"], "duration_s": self.duration_for(tr["gesture"]), **m}
        self.rows.append(row)
        if status == "fail":
            self.queue.insert(min(3, len(self.queue)), (tr["gesture"], tr["rep"]))  # retry soon, not immediately
        else:
            self.done[tr["gesture"]] += 1
        self._write_reps()
        return row

    def redo_last(self):
        """Discard the last kept rep and queue it again next."""
        for row in reversed(self.rows):
            if row["status"] in ("ok", "warn"):
                row["status"], row["notes"] = "discarded", (row["notes"] + "; " if row["notes"] else "") + "redo requested"
                self.done[row["gesture"]] -= 1
                self.queue.insert(0, (row["gesture"], row["rep"]))
                self._event(now_ns(), "redo", row)
                self._write_reps()
                return row
        return None

    def skip(self):
        if self.queue:
            g, r = self.queue.pop(0)
            self.trial += 1
            row = {"participant": self.pid, "session": self.session, "trial": self.trial, "gesture": g, "rep": r,
                   "status": "skipped", "notes": "skipped by operator", "file": ""}
            self.rows.append(row)
            self._event(now_ns(), "skip", row)
            self._write_reps()
            return row

    # --- files -------------------------------------------------------------------------------------
    def _event(self, t, ev, tr):
        self.events.write(f"{t},{ev},{tr['gesture']},{tr['rep']},{tr['trial']}\n")
        self.events.flush()

    def _write_reps(self):
        with open(os.path.join(self.dir, "reps.csv"), "w", newline="") as f:
            w = csv.DictWriter(f, REP_FIELDS, extrasaction="ignore")
            w.writeheader()
            w.writerows(self.rows)

    def _write_session_json(self, extra=None):
        try:
            version = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True, text=True,
                                     cwd=os.path.dirname(os.path.abspath(__file__))).stdout.strip()
        except OSError:
            version = ""
        info = {"participant": self.pid, "session": self.session, "metadata": self.meta, "started": self.started,
                "reps_per_gesture": self.reps, "gesture_window_s": self.dur, "none_window_s": self.none_dur,
                "gestures": {g: {"prompt": p, "instruction": i} for g, p, i in GESTURES if g in self.target},
                "raw_stream": os.path.basename(self.rx.path), "sample_rate_hz": RATE_HZ, "app_version": version,
                "watch_ip": self.rx.watch, "simulated": bool(self.rx.watch and self.rx.watch.startswith("127.")),
                **(extra or {})}
        with open(os.path.join(self.dir, "session.json"), "w") as f:
            json.dump(info, f, indent=2)

    def quality_report(self):
        c = collections.Counter(r["status"] for r in self.rows)
        lines = [f"Session {self.session}  participant {self.pid}",
                 f"reps: {len(self.rows)}  ok {c['ok']}  warn {c['warn']}  fail {c['fail']}  "
                 f"discarded {c['discarded']}  skipped {c['skipped']}",
                 f"stream: {self.rx.stats()}", "", "per gesture (kept/target):"]
        for g in self.target:
            lines.append(f"  {g:11s} {self.done[g]}/{self.target[g]}" + ("" if self.done[g] >= self.target[g] else "  INCOMPLETE"))
        bad = [r for r in self.rows if r["status"] in ("warn", "fail")]
        if bad:
            lines += ["", "problems:"] + [f"  t{r['trial']:03d} {r['gesture']} r{r['rep']}: {r['status']} - {r['notes']}" for r in bad]
        return "\n".join(lines)

    def close(self):
        self.stop_ev.set()
        time.sleep(0.4)  # receiver loop exits within its 0.2 s timeout and closes the raw file
        self.events.close()
        report = self.quality_report()
        with open(os.path.join(self.dir, "quality_report.txt"), "w") as f:
            f.write(report + "\n")
        kept = sum(1 for r in self.rows if r["status"] in ("ok", "warn"))
        self._write_session_json({"ended": time.strftime("%Y-%m-%d %H:%M:%S"), "reps_recorded": len(self.rows),
                                  "reps_kept": kept, "complete": all(self.done[g] >= self.target[g] for g in self.target)})
        man = os.path.join(self.root, "manifest.csv")
        new = not os.path.exists(man)
        with open(man, "a", newline="") as f:
            w = csv.DictWriter(f, REP_FIELDS, extrasaction="ignore")
            if new:
                w.writeheader()
            for r in self.rows:
                w.writerow({**r, "file": os.path.join(self.pid, self.session, r["file"]).replace("\\", "/") if r["file"] else ""})
        return report


# ----------------------------------------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------------------------------------
def gui(args):
    import tkinter as tk
    from tkinter import ttk, messagebox
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    from matplotlib.figure import Figure

    root_dir = args.out
    os.makedirs(root_dir, exist_ok=True)
    win = tk.Tk()
    win.title("Gesture data collection")
    win.geometry("1320x880")
    st = {"col": None, "phase": "setup", "tr": None, "paused": False, "t_phase": 0.0, "count": 0, "ticks": 0}

    # --- setup bar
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
    v_reps, v_dur = tk.IntVar(value=args.reps), tk.DoubleVar(value=args.dur)
    ttk.Label(top, text="Reps/gesture").pack(side="left", padx=(10, 2))
    ttk.Spinbox(top, from_=1, to=50, textvariable=v_reps, width=4).pack(side="left")
    ttk.Label(top, text="Window s").pack(side="left", padx=(10, 2))
    ttk.Spinbox(top, from_=1.0, to=5.0, increment=0.5, textvariable=v_dur, width=4).pack(side="left")

    btns = ttk.Frame(win, padding=(6, 0))
    btns.pack(fill="x")
    b_start = ttk.Button(btns, text="Start session")
    b_pause = ttk.Button(btns, text="Pause", state="disabled")
    b_redo = ttk.Button(btns, text="Redo last", state="disabled")
    b_skip = ttk.Button(btns, text="Skip", state="disabled")
    b_end = ttk.Button(btns, text="End session", state="disabled")
    for b in (b_start, b_pause, b_redo, b_skip, b_end):
        b.pack(side="left", padx=3)
    v_status = tk.StringVar(value="Not connected. Tap Start on the watch, then Start session here.")
    ttk.Label(btns, textvariable=v_status, foreground="gray").pack(side="left", padx=12)

    # --- demonstration (left) + prompt (right)
    from PIL import ImageTk
    stage = ttk.Frame(win, padding=(6, 4))
    stage.pack(fill="x")
    demo_lbl = tk.Label(stage, bg="#fafaf8")  # no width/height here: without an image Tk reads them as characters
    demo_lbl.pack(side="left")
    right = ttk.Frame(stage, padding=(16, 0))
    right.pack(side="left", fill="both", expand=True)
    v_prompt, v_sub, v_instr, v_last = (tk.StringVar(value=s) for s in ("Ready", "", "", ""))
    tk.Label(right, textvariable=v_prompt, font=("Segoe UI", 34, "bold"), wraplength=640).pack(pady=(10, 0))
    tk.Label(right, textvariable=v_sub, font=("Segoe UI", 60, "bold"), fg="#1565c0").pack()
    tk.Label(right, textvariable=v_instr, font=("Segoe UI", 14), wraplength=600).pack()
    bar = ttk.Progressbar(right, length=480, maximum=1000)
    bar.pack(pady=6)
    lbl_last = tk.Label(right, textvariable=v_last, font=("Segoe UI", 10), wraplength=640)
    lbl_last.pack()

    def show(img):
        st["photo"] = ImageTk.PhotoImage(img)  # keep a reference or Tk drops the image
        demo_lbl.config(image=st["photo"], width=img.width, height=img.height)

    def hand():
        return v_wrist.get()  # the watch hand performs the gestures

    show(hand_demo.render("none", 0.0, hand()))  # idle hand from launch, so the layout has its real size
    v_wrist.trace_add("write", lambda *_: st["phase"] == "setup" and show(hand_demo.render("none", 0.0, hand())))
    v_instr.set("Tap Start on the watch, choose the wrist, then click Start session")

    mid = ttk.Frame(win, padding=6)
    mid.pack(fill="both", expand=True)
    tree = ttk.Treeview(mid, columns=("done", "redo"), height=10)
    tree.heading("#0", text="Gesture")
    tree.heading("done", text="Kept / target")
    tree.heading("redo", text="Failed")
    tree.column("#0", width=130)
    tree.column("done", width=90, anchor="center")
    tree.column("redo", width=60, anchor="center")
    tree.pack(side="left", fill="y")
    for g, p, _ in GESTURES:
        tree.insert("", "end", iid=g, text=p, values=("-", "-"))

    fig = Figure(figsize=(8, 2.8), dpi=90)
    axes = [fig.add_subplot(2, 1, i + 1) for i in range(2)]
    lines = {}
    for ax, s, unit in zip(axes, ("acc", "gyro"), ("m/s²", "rad/s")):
        for k, c in zip("xyz", ("tab:red", "tab:green", "tab:blue")):
            lines[s, k], = ax.plot([], [], c, lw=1, label=k)
        ax.set_xlim(-5, 0)
        ax.set_ylabel(f"{s} {unit}")
        ax.grid(alpha=.3)
        ax.legend(loc="upper left", fontsize=8)
    axes[1].set_xlabel("seconds")
    shades = [ax.axvspan(0, 0, color="orange", alpha=.25) for ax in axes]
    canvas = FigureCanvasTkAgg(fig, master=mid)
    canvas.get_tk_widget().pack(side="left", fill="both", expand=True)

    def beep(freq=880):
        try:
            import winsound
            threading.Thread(target=winsound.Beep, args=(freq, 150), daemon=True).start()
        except ImportError:
            win.bell()

    def refresh_table():
        col = st["col"]
        fails = collections.Counter(r["gesture"] for r in col.rows if r["status"] == "fail")
        for g in col.target:
            tree.item(g, values=(f"{col.done[g]}/{col.target[g]}", fails[g] or ""))

    def start():
        pid = v_pid.get().strip().upper()
        if not (len(pid) >= 2 and pid[0] == "P" and pid[1:].isdigit()):
            messagebox.showerror("Participant", "Use an anonymous ID like P001 (no names).")
            return
        try:
            st["col"] = Collector(root_dir, pid, {"wrist": v_wrist.get(), "handedness": v_hand.get(), "age_band": v_age.get()},
                                  reps=int(v_reps.get()), dur=float(v_dur.get()), none_dur=max(3.0, float(v_dur.get())),
                                  watch_ip=args.watch)
        except OSError as e:
            messagebox.showerror("Network", f"Could not open UDP port {DATA_PORT}: {e}\nIs receiver.py or another collector running?")
            return
        b_start.config(state="disabled")
        for b in (b_pause, b_redo, b_skip, b_end):
            b.config(state="normal")
        refresh_table()
        set_phase("wait")

    def set_phase(p):
        st["phase"], st["t_phase"] = p, time.monotonic()
        col = st["col"]
        if p in ("demo", "countdown") and col and col.queue:
            print(f"PHASE {time.monotonic():.3f} {p} {col.queue[0][0]}", flush=True)
        elif p in ("recording", "finishing", "done"):
            print(f"PHASE {time.monotonic():.3f} {p} {st['tr']['gesture'] if st['tr'] and p != 'done' else ''}", flush=True)

    def toggle_pause():
        st["paused"] = not st["paused"]
        b_pause.config(text="Resume" if st["paused"] else "Pause")

    def redo():
        if st["phase"] in ("countdown", "recording", "finishing"):
            return  # finish the current rep first
        row = st["col"].redo_last()
        v_last.set(f"Redo: {row['gesture']} rep {row['rep']} queued next" if row else "Nothing to redo")
        refresh_table()
        if st["phase"] in ("done", "demo"):
            set_phase("wait")  # restart with the redo gesture and its demonstration

    def skip():
        if st["phase"] in ("wait", "demo", "done"):
            row = st["col"].skip()
            if row:
                v_last.set(f"Skipped {row['gesture']} rep {row['rep']}")
            set_phase("wait")

    def end():
        col = st["col"]
        if col and (args.autotest or messagebox.askyesno("End session", "End this session and save?")):
            report = col.close()
            st["col"], st["phase"] = None, "setup"
            print("SESSION", col.dir, flush=True)
            if not args.autotest:
                messagebox.showinfo("Session saved", f"Saved to {col.dir}\n\n{report}")
            win.destroy()

    b_start.config(command=start)
    b_pause.config(command=toggle_pause)
    b_redo.config(command=redo)
    b_skip.config(command=skip)
    b_end.config(command=end)
    win.protocol("WM_DELETE_WINDOW", lambda: end() if st["col"] else win.destroy())

    def tick():
        try:
            _tick()
        finally:  # an error in one frame must not stop the session clock
            win.after(40, tick)

    def _tick():
        col = st["col"]
        if col:
            ok, stats = col.watch_status()
            src = col.rx.watch or "?"
            src += "  (SIMULATED - not real data)" if src.startswith("127.") else ""
            v_status.set((f"● streaming from {src}   " if ok else "○ NO DATA - tap Start on the watch   ") + stats)
            el = time.monotonic() - st["t_phase"]
            ph = st["phase"]
            if ph == "wait":
                if not col.queue:
                    v_prompt.set("All reps done!")
                    v_sub.set("Click End session to save")
                    v_instr.set("")
                    set_phase("done")
                elif st["paused"]:
                    v_prompt.set("Paused")
                    v_sub.set("")
                elif not ok:
                    v_prompt.set("Waiting for watch…")
                    v_sub.set("")
                    v_instr.set("Open Gesture Capture on the watch and tap Start")
                else:
                    g = col.queue[0][0]
                    _, p, i = next(x for x in GESTURES if x[0] == g)
                    v_prompt.set(f"{p}   (rep {col.done[g] + 1} of {col.target[g]})")
                    v_sub.set("watch")
                    v_instr.set(i)
                    bar["value"] = 0
                    clip = os.path.exists(hand_demo.clip_path(g))
                    st["demo"] = {"g": g, "frames": hand_demo.frames(g, hand()) if clip else None,
                                  "dur": hand_demo.duration(g)}
                    if clip:
                        st["demo"]["dur"] = len(st["demo"]["frames"]) / hand_demo.FPS
                    set_phase("demo")
            elif ph == "demo":
                dm = st["demo"]
                i = int(el * hand_demo.FPS)
                if el < dm["dur"]:
                    show(dm["frames"][min(i, len(dm["frames"]) - 1)] if dm["frames"] else hand_demo.render(dm["g"], el, hand()))
                elif el >= dm["dur"] + 0.5:  # hold the last frame briefly, then the countdown (never during the demo)
                    show(hand_demo.render(dm["g"], 0.0, hand(), ghost_start=False) if not dm["frames"] else dm["frames"][0])
                    st["count"] = 3
                    v_sub.set("3")
                    beep(600)
                    set_phase("countdown")
            elif ph == "countdown" and el >= 1.0:
                st["count"] -= 1
                st["t_phase"] += 1.0
                if st["count"] > 0:
                    v_sub.set(str(st["count"]))
                    beep(600)
                else:
                    st["tr"] = col.begin()
                    v_sub.set("GO!")
                    beep(1000)
                    set_phase("recording")
            elif ph == "recording":
                tr = st["tr"]
                frac = (now_ns() - tr["go_ns"]) / (tr["end_ns"] - tr["go_ns"])
                bar["value"] = min(1000, frac * 1000)
                if frac >= 1:
                    v_sub.set("stop")
                    set_phase("finishing")
            elif ph == "finishing" and el >= 0.35:
                row = col.finish(st["tr"])
                color = {"ok": "green", "warn": "orange", "fail": "red"}[row["status"]]
                v_last.set(f"Last: {row['gesture']} rep {row['rep']} — {row['status'].upper()}  "
                           f"acc {row['n_acc']} gyro {row['n_gyro']} samples, lost {row['lost_packets']}"
                           + (f"  ({row['notes']})" if row["notes"] else "") + ("  → will be repeated" if row["status"] == "fail" else ""))
                lbl_last.config(fg=color)
                refresh_table()
                set_phase("wait")
            # live plot (10 Hz is enough; leaves time for the demo frames)
            st["ticks"] += 1
            if st["ticks"] % 3:
                return
            pts = col.recent(5)
            tnow = now_ns()
            for s, ax in zip(("acc", "gyro"), axes):
                sp = [p for p in pts if p[1] == s]
                xs = [(p[0] - tnow) / 1e9 for p in sp]
                for i, k in enumerate("xyz"):
                    lines[s, k].set_data(xs, [p[2 + i] for p in sp])
                ax.relim()
                ax.autoscale_view(scalex=False)
            tr = st["tr"] if st["phase"] in ("recording", "finishing") else None
            for sh in shades:
                x0, x1 = ((tr["go_ns"] - tnow) / 1e9, (min(tnow, tr["end_ns"]) - tnow) / 1e9) if tr else (0, 0)
                sh.set_x(x0)
                sh.set_width(x1 - x0)
            canvas.draw_idle()

    if args.autotest:  # unattended GUI run against tools/fake_watch.py (test only)
        v_pid.set("P900")
        win.after(500, start)

        def auto_end():
            if st["phase"] == "done":
                end()
            else:
                win.after(300, auto_end)
        win.after(1000, auto_end)
    tick()
    win.mainloop()


# ----------------------------------------------------------------------------------------------------
def selftest():
    """Headless: simulated watch, 3 gestures x 2 reps, one rep with packet loss, one with a disconnect."""
    import tempfile
    import fake_watch

    root = tempfile.mkdtemp()
    wsock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    wsock.bind(("127.0.0.1", 0))
    flags = {"drop": set(), "pause": False}
    stop = threading.Event()
    threading.Thread(target=fake_watch.run, args=(stop, wsock, lambda s: s in flags["drop"], lambda: flags["pause"]),
                     daemon=True).start()
    col = Collector(root, "P001", {"wrist": "left"}, reps=2, dur=0.6, none_dur=0.8, watch_ip="127.0.0.1",
                    port=0, ctrl_port=wsock.getsockname()[1], seed=1, gestures=["right", "up", "none"])
    t0 = time.time()
    while not col.watch_status()[0]:
        assert time.time() - t0 < 5, "fake watch never connected"
        time.sleep(0.05)
    results = []
    i = 0
    while col.queue:
        i += 1
        if i == 2:  # drop two packets inside this rep
            seq_now = col.rx.expected_seq
            flags["drop"] = {seq_now + 5, seq_now + 6}
        flags["pause"] = (i == 4)  # watch goes silent for the whole rep
        tr = col.begin()
        time.sleep((tr["end_ns"] - now_ns()) / 1e9 + 0.35)
        flags["pause"] = False
        results.append(col.finish(tr))
        assert i < 20, "queue never drained"
    statuses = [r["status"] for r in results]
    print("statuses:", statuses)
    assert results[1]["status"] == "warn" and results[1]["lost_packets"] == 2, results[1]
    assert results[3]["status"] == "fail", results[3]
    assert all(col.done[g] == 2 for g in col.target), col.done
    redone = col.redo_last()
    assert redone and col.queue[0][0] == redone["gesture"] and col.done[redone["gesture"]] == 1
    report = col.close()
    print(report)
    stop.set()
    # files
    d = col.dir
    assert os.path.exists(os.path.join(d, "session.json")) and os.path.exists(os.path.join(d, "quality_report.txt"))
    man = list(csv.DictReader(open(os.path.join(root, "manifest.csv"))))
    assert len(man) == len(results), (len(man), len(results))
    ok_row = next(r for r in man if r["status"] == "ok")
    rep_rows = list(csv.DictReader(open(os.path.join(root, ok_row["file"]))))
    assert rep_rows and all(r["label"] == ok_row["gesture"] and r["participant"] == "P001" for r in rep_rows)
    assert abs(int(ok_row["n_acc"]) - 60) <= 3, ok_row["n_acc"]  # 0.6 s at 100 Hz
    assert "INCOMPLETE" in report  # the redo left one gesture short
    print("selftest OK ->", d)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", help="watch IP (default: broadcast discovery)")
    ap.add_argument("--out", default="data/dataset")
    ap.add_argument("--reps", type=int, default=5)
    ap.add_argument("--dur", type=float, default=2.0)
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--autotest", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()
    selftest() if a.selftest else gui(a)
