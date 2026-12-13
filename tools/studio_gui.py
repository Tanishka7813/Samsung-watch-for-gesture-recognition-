"""Collection Studio GUI (Tk): setup panel, a REPS / FREE / DOT main area and live plots. Started by tools/studio.py.

The dot is display only: nothing here moves the OS cursor. The participant ID (P1, ...) is the key in every file;
the name only names the storage folder (<ID>_<Name>/Session_<N>) and the session metadata.
"""
import csv, json, os, random, re, sys, threading, time
import tkinter as tk
from tkinter import ttk, messagebox

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from block_session import REPO  # noqa: E402
from receiver import now_ns  # noqa: E402
from studio import JUDGE_WAIT_S, STALL_S, confirm_saved, StudioSession, PID_RE, participant_folder, name_conflict, session_exists  # noqa: E402
from studio_live import LiveDot, calibration  # noqa: E402
from studio_plan import (MODES, POSTURES, allowed, standard_session, load_studio, reps_plan, free_plan,  # noqa: E402
                         dot_plan, target_state)

PROTOS = {"REPS": "studio_gestures.json", "FREE": "studio_free.json", "DOT": "studio_dot.json"}
MODE_NAMES = {"REPS": "Gesture reps", "FREE": "Free activity", "DOT": "Dot following"}
CANVAS = 600
INSTRUCTION_S = 5.0  # seconds to read a gesture's written instruction before its first rep
PROMPT_S = 3.0  # the FREE prompt stays on screen this long
MIN_S = 0.3     # --scale keeps every block at least this long so the watch still delivers samples
DOT_R, LIVE_R = 14, 10
BG = "#fafaf8"


def plot_window(pts, now):
    """The last 5 s of data that has arrived, ending at the newest sample (not at 'now': late Wi-Fi bursts would push
    everything off the plot). Returns (points, newest laptop_ns, delay s); ([], None, None) when nothing arrived."""
    if not pts:
        return [], None, None
    ref = max(p[0] for p in pts)
    return [p for p in pts if p[0] >= ref - 5 * 10**9], ref, (now - ref) / 1e9


MIN_SPAN = {"gyro": 1.0}  # rad/s shown at least (±0.5): at rest the gyro's ±0.006 rad/s noise filled the plot


def plot_range(vals, sensor):
    """(lo, hi) of the plot's y axis: the data's range, widened around its middle to MIN_SPAN for that sensor."""
    lo, hi = min(vals), max(vals)
    need = MIN_SPAN.get(sensor, 0.0)
    if hi - lo < need:
        mid = (hi + lo) / 2
        lo, hi = mid - need / 2, mid + need / 2
    return lo, hi


def mmss(sec):
    sec = max(0, int(sec))
    return f"{sec // 60:02d}:{sec % 60:02d}"


class App:
    def __init__(self, win, a):
        self.win, self.a, self.k = win, a, a.scale
        self.quiet = bool(a.autostart)  # no dialogs or beeps (dev runs and tests)
        self.cal_root = a.cal_root or calibration.CAL_DIR
        os.makedirs(a.root, exist_ok=True)
        self.ip_file = os.path.join(a.root, "last_watch_ip.txt")
        self.gp = load_studio(os.path.join(REPO, "protocols", PROTOS["REPS"]))  # names and instructions of gestures
        self.s, self.mode, self.phase, self.queue, self.ticks, self.shot_done = None, None, "setup", [], 0, False
        self.saving = None  # the save thread of the session that just ended
        self.acks, self.acks_lock = [], threading.Lock()  # (watch IP, session) saved but not yet confirmed to the watch
        win.title("Collection Studio")
        win.geometry("1360x1000")  # +40 px: room for Session Description
        win.columnconfigure(1, weight=1)
        win.rowconfigure(0, weight=1)
        self._left()
        self._main()
        self._bottom()
        win.protocol("WM_DELETE_WINDOW", self.on_close)
        self.on_pid()
        self.refresh_modes()
        if a.autostart:
            self.v_posture.set(a.posture)
            self.v_mode.set(a.autostart)
            if a.pid:
                self.v_pid.set(a.pid)
            if not self.v_name.get():
                self.v_name.set(a.name or "Test")
            if not self.v_sess.get():
                self.v_sess.set("1")  # dev runs only; the operator always types the session number
            win.after(300, self.start)
            if a.end_early:
                win.after(int(a.end_early * 1000), self.end_early)
        self.tick()

    # --- layout ------------------------------------------------------------------------------------------
    def _left(self):
        L = ttk.Frame(self.win, padding=10)
        L.grid(row=0, column=0, rowspan=2, sticky="ns")
        self.setup = []  # widgets locked while a session runs

        def head(t):
            ttk.Label(L, text=t, font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(10, 1))

        def lock(w):
            self.setup.append(w)
            return w

        head("Participant Information")
        self.parts = self._participants()
        self.pf = pf = ttk.Frame(L)
        pf.pack(anchor="w")
        self.v_pid, self.v_name, self.v_sess = tk.StringVar(value=self.suggest_pid()), tk.StringVar(), tk.StringVar()
        ttk.Label(pf, text="Participant ID").grid(row=0, column=0, sticky="w", padx=(0, 6))
        self.cb_pid = lock(ttk.Combobox(pf, textvariable=self.v_pid, values=list(self.parts), width=14))
        self.cb_pid.grid(row=0, column=1, sticky="w")
        ttk.Label(pf, text="Participant Name").grid(row=1, column=0, sticky="w", padx=(0, 6))
        lock(ttk.Entry(pf, textvariable=self.v_name, width=17)).grid(row=1, column=1, sticky="w")
        ttk.Label(pf, text="Session").grid(row=2, column=0, sticky="w", padx=(0, 6))
        lock(ttk.Entry(pf, textvariable=self.v_sess, width=17)).grid(row=2, column=1, sticky="w")  # typed, not generated
        ttk.Label(pf, text="Session\nDescription").grid(row=3, column=0, sticky="nw", padx=(0, 6))
        self.t_desc = tk.Text(pf, width=19, height=2, wrap="word", font=("Segoe UI", 9))  # stays editable while recording
        self.t_desc.grid(row=3, column=1, sticky="w", pady=(2, 0))
        self.v_wrist, self.v_hand, self.v_age = tk.StringVar(value="left"), tk.StringVar(value="right"), tk.StringVar()
        wf = ttk.Frame(L)  # the wrist can change from session to session: always shown, defaults to the registered one
        wf.pack(anchor="w")
        ttk.Label(wf, text="Wrist (this session)").pack(side="left", padx=(0, 6))
        lock(ttk.Combobox(wf, textvariable=self.v_wrist, values=["left", "right"], width=7, state="readonly")).pack(side="left")
        self.nf = nf = ttk.Frame(L)  # shown only for a new participant
        ttk.Label(nf, text="New participant").grid(row=0, column=0, columnspan=2, sticky="w")
        for r, (lbl, var, vals) in enumerate((("Dominant hand", self.v_hand, ["right", "left", "both"]),
                                              ("Age band", self.v_age, ["", "<18", "18-29", "30-44", "45-59", "60+"])), 1):
            ttk.Label(nf, text=lbl).grid(row=r, column=0, sticky="w", padx=(0, 6))
            cb = lock(ttk.Combobox(nf, textvariable=var, values=vals, width=7, state="readonly"))
            cb.grid(row=r, column=1, sticky="w")
        self.v_pid.trace_add("write", lambda *_: self.on_pid())

        head("Watch IP")
        row = ttk.Frame(L)
        row.pack(anchor="w")
        ip = ""
        if os.path.exists(self.ip_file):
            with open(self.ip_file) as f:
                ip = f.read().strip()
        self.v_ip = tk.StringVar(value=self.a.watch or ip)
        lock(ttk.Entry(row, textvariable=self.v_ip, width=16)).pack(side="left")  # empty = broadcast discovery
        self.light = tk.Canvas(row, width=18, height=18, highlightthickness=0)
        self.light.pack(side="left", padx=6)
        self.light_dot = self.light.create_oval(3, 3, 15, 15, fill="#9e9e9e", outline="")

        head("Posture")
        self.v_posture = tk.StringVar(value="SITTING")
        for p in POSTURES:
            lock(ttk.Radiobutton(L, text=p.capitalize(), value=p, variable=self.v_posture)).pack(anchor="w")
        self.v_posture.trace_add("write", lambda *_: self.refresh_modes())

        head("Mode")
        self.v_mode = tk.StringVar(value="REPS")
        self.rb_mode = {}
        for m in MODES:
            self.rb_mode[m] = lock(ttk.Radiobutton(L, text=MODE_NAMES[m], value=m, variable=self.v_mode))
            self.rb_mode[m].pack(anchor="w")
        self.v_mode.trace_add("write", lambda *_: self.phase == "setup" and self.show_mode(self.v_mode.get()))

        head("Gestures")
        self.g_vars = {}
        gf = ttk.Frame(L)  # two columns: 22 gestures fit without pushing the buttons off the window
        gf.pack(anchor="w")
        for n, g in enumerate(self.gp["gestures"] + self.gp["spares"]):
            self.g_vars[g] = tk.BooleanVar(value=g in self.gp["gestures"])
            lock(ttk.Checkbutton(gf, text=self.disp(g), variable=self.g_vars[g])).grid(
                row=n // 2, column=n % 2, sticky="w", padx=(0, 6))

        self.v_std = tk.BooleanVar(value=False)
        lock(ttk.Checkbutton(L, text="Standard session (all modes for this posture)", variable=self.v_std)).pack(
            anchor="w", pady=(8, 0))
        self.v_live = tk.BooleanVar(value=False)
        self.cb_live = lock(ttk.Checkbutton(L, text="Show my dot", variable=self.v_live))
        self.cb_live.pack(anchor="w", pady=(4, 0))
        self.v_live_note = tk.StringVar()
        ttk.Label(L, textvariable=self.v_live_note, foreground="#c62828").pack(anchor="w")

        bf = ttk.Frame(L)
        bf.pack(anchor="w", pady=(14, 0), fill="x")
        self.b_start = lock(ttk.Button(bf, text="Start", command=self.start))
        self.b_pause = ttk.Button(bf, text="Pause", command=self.toggle_pause, state="disabled")
        self.b_end = ttk.Button(bf, text="End early", command=self.end_early, state="disabled")
        self.b_redo = ttk.Button(bf, text="Redo rep", command=self.redo, state="disabled")
        for b in (self.b_start, self.b_pause, self.b_end, self.b_redo):
            b.pack(fill="x", pady=2)

    def _main(self):
        M = tk.Frame(self.win, bg=BG)
        M.grid(row=0, column=1, sticky="nsew")
        self.M = M
        self.f_text = tk.Frame(M, bg=BG)
        col = tk.Frame(self.f_text, bg=BG)
        col.pack(side="left", fill="both", expand=True, pady=20)
        self.v, self.lbl = {}, {}
        for k, size, bold in (("title", 26, 1), ("rep", 22, 1), ("stat", 18, 1), ("big", 64, 1), ("bar", 0, 0),
                              ("instr", 14, 0), ("last", 10, 0)):
            if k == "bar":
                self.bar = ttk.Progressbar(col, length=480, maximum=1000)
                self.bar.pack(pady=6)
                continue
            self.v[k] = tk.StringVar()
            self.lbl[k] = tk.Label(col, textvariable=self.v[k], font=("Segoe UI", size, "bold" if bold else "normal"),
                                   bg=BG, fg="#222", wraplength=720, justify="left" if k == "instr" else "center")
            self.lbl[k].pack(pady=2)
        # before a session: every gesture with its intended (future) action and how to do it
        self.f_guide = tk.Frame(col, bg=BG)
        self.guide = tk.Text(self.f_guide, wrap="word", font=("Segoe UI", 11), bg=BG, relief="flat", height=30, width=100)
        sb = ttk.Scrollbar(self.f_guide, command=self.guide.yview)
        self.guide.config(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.guide.pack(side="left", fill="both", expand=True)
        self.guide.tag_config("h", font=("Segoe UI", 13, "bold"))
        self.guide.tag_config("a", font=("Segoe UI", 11, "italic"), foreground="#1565c0")
        self.guide.insert("end", "GESTURES, INTENDED COMPUTER ACTIONS AND HOW TO DO THEM\n", "h")
        self.guide.insert("end", "The actions are for later reference only: nothing is done on this laptop now.\n\n", "a")
        for g in self.gp["gestures"] + self.gp["spares"]:
            self.guide.insert("end", self.disp(g) + "\n", "h")
            self.guide.insert("end", "Intended action: " + self.gp["actions"][g] + "\n", "a")
            self.guide.insert("end", self.gp["instructions"][g] + "\n\n")
        self.guide.config(state="disabled")
        self.f_dot = tk.Frame(M, bg=BG)
        self.cv = tk.Canvas(self.f_dot, width=CANVAS, height=CANVAS, bg="white", highlightthickness=1,
                            highlightbackground="#bbb")
        self.cv.pack(pady=12)
        c = CANVAS / 2
        self.cv.create_line(c - 10, c, c + 10, c, fill="#ccc")
        self.cv.create_line(c, c - 10, c, c + 10, fill="#ccc")
        self.o_live = self.cv.create_oval(0, 0, 0, 0, outline="#1565c0", width=3, state="hidden")
        self.o_target = self.cv.create_oval(c - DOT_R, c - DOT_R, c + DOT_R, c + DOT_R, fill="#c62828", outline="")
        self.t_gest = self.cv.create_text(0, 0, text="", font=("Segoe UI", 22, "bold"), fill="#c62828")
        self.t_dot = self.cv.create_text(c, 22, text="", font=("Segoe UI", 13), fill="#455a64", width=CANVAS - 20)
        self.prompt = tk.Label(M, text="", font=("Segoe UI", 56, "bold"), fg="white", bg="#c62828", pady=30)
        self.show_mode(self.v_mode.get())

    def _bottom(self):
        B = ttk.Frame(self.win, padding=(8, 4))
        B.grid(row=1, column=1, sticky="ew")
        self.plots = {}
        for sn in ("acc", "gyro"):
            cv = tk.Canvas(B, width=380, height=150, bg="white", highlightthickness=1, highlightbackground="#bbb")
            cv.pack(side="left", padx=4)
            lines = [cv.create_line(0, 0, 0, 0, fill=col) for col in ("#d32f2f", "#388e3c", "#1976d2")]
            cv.create_text(6, 4, anchor="nw", text=f"{sn}  x y z  (last 5 s)", fill="#555")
            self.plots[sn] = (cv, lines, cv.create_text(374, 4, anchor="ne", text="", fill="#555"))
        info = ttk.Frame(B)
        info.pack(side="left", fill="both", expand=True, padx=8)
        self.v_stream, self.v_prog = tk.StringVar(value="○ no session"), tk.StringVar()
        ttk.Label(info, textvariable=self.v_stream, wraplength=250).pack(anchor="w")
        ttk.Label(info, textvariable=self.v_prog, font=("Segoe UI", 12, "bold"), wraplength=250).pack(anchor="w", pady=6)

    # --- setup panel -------------------------------------------------------------------------------------
    def _participants(self):
        p = os.path.join(self.a.root, "participants.csv")
        if not os.path.exists(p):
            return {}
        with open(p, newline="") as f:
            return {r["id"]: r for r in csv.DictReader(f)}

    def disp(self, g):
        return self.gp["display"].get(g, g.replace("_", " "))

    def suggest_pid(self):  # the next free P<n> (P1, P2, ...), counting every ID used so far
        nums = [int(m.group(1)) for i in self.parts if (m := re.fullmatch(r"P(\d+)", i))]
        return f"P{max(nums, default=0) + 1}"

    def stored_name(self, pid):  # the name an ID is already stored under (its <ID>_<Name> folder), if any
        for d in (sorted(os.listdir(self.a.root)) if os.path.isdir(self.a.root) else []):
            if d.startswith(pid + "_") and os.path.isdir(os.path.join(self.a.root, d)):
                return d[len(pid) + 1:].replace("_", " ")
        return ""

    def description(self):
        return self.t_desc.get("1.0", "end").strip()

    def on_pid(self):
        pid = self.v_pid.get().strip().upper()
        new = pid not in self.parts
        if new:
            self.nf.pack(anchor="w", pady=2, after=self.pf)
        else:
            self.nf.pack_forget()
            self.v_wrist.set(self.parts.get(pid, {}).get("wrist") or "left")
        known = self.stored_name(pid)
        if known:
            self.v_name.set(known)
        ok = not new and LiveDot.for_participant(pid, self.cal_root) is not None
        self.cb_live.state(["!disabled"] if ok else ["disabled"])
        if not ok:
            self.v_live.set(False)
        self.v_live_note.set("" if ok else "Calibrate this participant first")

    def refresh_modes(self):
        p = self.v_posture.get()
        for m, rb in self.rb_mode.items():
            rb.state(["!disabled"] if allowed(m, p) else ["disabled"])
        if not allowed(self.v_mode.get(), p):
            self.v_mode.set("FREE")

    def lock(self, on):
        for w in self.setup:
            w.state(["disabled"] if on else ["!disabled"])
        for b in (self.b_pause, self.b_end):
            b.state(["!disabled"] if on else ["disabled"])
        self.b_redo.state(["disabled"])
        if not on:
            self.on_pid()
            self.refresh_modes()

    def show_mode(self, mode):
        self.f_text.pack_forget()
        self.f_dot.pack_forget()
        (self.f_dot if mode == "DOT" else self.f_text).pack(fill="both", expand=True)
        if self.phase == "setup":
            self.text(title=MODE_NAMES[mode], rep="", stat="Tap Start on the watch, then Start here.", big="",
                      instr="", last="")
            if mode == "REPS":
                self.f_guide.pack(fill="both", expand=True, padx=20)
            else:
                self.f_guide.pack_forget()
            self.cv.itemconfig(self.t_dot, text="Tap Start on the watch, then Start here.")

    # --- small helpers -------------------------------------------------------------------------------------
    def text(self, **kw):
        for k, val in kw.items():
            if isinstance(val, tuple):
                val, fg = val
                self.lbl[k].config(fg=fg)
            self.v[k].set(val)

    def note(self, t):  # status line, in whichever main area is showing
        self.text(stat=t)
        self.cv.itemconfig(self.t_dot, text=t)

    def beep(self, freq):
        if self.quiet:
            return
        try:
            import winsound
            threading.Thread(target=winsound.Beep, args=(freq, 150), daemon=True).start()
        except ImportError:
            self.win.bell()

    def set_phase(self, p):
        self.phase, self.t_phase = p, time.monotonic()

    def start(self):
        pid, name = self.v_pid.get().strip().upper(), " ".join(self.v_name.get().split())
        new = pid not in self.parts
        if not re.fullmatch(PID_RE, pid):
            return self.error("Participant ID", "Use an ID like P1 (P followed by digits).")
        try:
            folder = participant_folder(pid, name)
        except ValueError:
            return self.error("Participant Name", "Enter the participant's name (it must start with a letter).")
        other = name_conflict(self.a.root, pid, name)
        if other:
            return self.error("Participant", f"{pid} is already stored as {other}. Use that name, or another ID.")
        meta = ({"handedness": self.v_hand.get(), "age_band": self.v_age.get()} if new else
                {k: self.parts[pid].get(k, "") for k in ("handedness", "age_band")})
        meta["wrist"] = self.v_wrist.get()  # participants.csv keeps the registered wrist; the session records this one
        ticked = [g for g, v in self.g_vars.items() if v.get()]
        prompts = [g for g in ticked if g not in self.gp["rest_labels"]]  # FREE / DOT never ask for REST
        posture = self.v_posture.get()
        runs = standard_session(posture) if self.v_std.get() else [(self.v_mode.get(), {})]
        if not ticked or (not prompts and any(m == "FREE" for m, _ in runs)):
            return self.error("Gestures", "Tick at least one gesture (Free activity needs one that is not REST).")
        try:
            first = int(self.v_sess.get().strip())
            assert first >= 1
        except (ValueError, AssertionError):
            return self.error("Session Number", "Enter the session number (a whole number, 1 or more).")
        nums = list(range(first, first + len(runs)))  # a standard session records one session per mode
        taken = [n for n in nums if session_exists(self.a.root, folder, n)]
        if taken:
            return self.error("Session Number", f"Session {taken[0]} already exists for {pid} · {name}. "
                                                f"Enter another session number.")
        if not self.quiet and not messagebox.askyesno(
                "Participant", f"Record as {pid} · {name} · Session {', '.join(map(str, nums))}?"):
            return
        self.job = {"pid": pid, "name": name, "sess": nums, "meta": meta, "ticked": ticked, "prompts": prompts, "posture": posture,
                    "live": self.v_live.get()}
        self.wrist = meta.get("wrist") or "left"
        self.queue = list(runs)
        self.lock(True)
        self.next_session()

    def error(self, title, msg):
        print("ERROR", title, msg, flush=True)
        if self.quiet:
            self.win.after(0, self.win.destroy)
        else:
            messagebox.showerror(title, msg)

    def next_session(self):
        mode, over = self.queue.pop(0)
        j, k = self.job, self.k
        proto = load_studio(os.path.join(REPO, "protocols", PROTOS[mode]))
        rng = random.Random()
        plan = (reps_plan(proto, j["ticked"]) if mode == "REPS" else
                free_plan(proto, j["posture"], j["prompts"], None, rng) if mode == "FREE" else
                dot_plan(proto, j["prompts"], rng, CANVAS))
        if k != 1:
            plan = [{**i, "duration_s": max(i["duration_s"] * k, MIN_S),
                     **({"prompt_at_s": i["prompt_at_s"] * k} if "prompt_at_s" in i else {})} for i in plan]
        live = LiveDot.for_participant(j["pid"], self.cal_root) if mode == "DOT" and j["live"] else None
        try:
            self.s = StudioSession(self.a.root, j["pid"], j["meta"], mode, j["posture"], plan, proto,
                                   watch_ip=self.v_ip.get().strip() or None, port=self.a.port, ctrl_port=self.a.ctrl_port,
                                   live=live, gestures_ticked=j["ticked"], name=j["name"],
                                   session_number=j["sess"].pop(0), description=self.description())
        except OSError as e:
            self.queue = []
            self.lock(False)
            return self.error("Network", f"Could not open the UDP port: {e}\nIs receiver.py or another collector running?")
        self.mode, self.blk, self.it, self.paused = mode, None, None, False
        self.last_g = self.announced = self.redone = self.act = None
        self.pending, self.fails, self.redo_now, self.last_end = None, 0, None, None
        self.retries, self.force_intro, self.prompted, self.span_end, self.prompt_until = 0, False, False, 0.0, 0.0
        self.live_xy, self.live_t, self.t_start = [0.0, 0.0], time.monotonic(), time.monotonic()
        self.b_pause.config(text="Pause")
        self.show_mode(mode)
        self.f_guide.pack_forget()
        self.text(title=MODE_NAMES[mode], rep="", stat="", big="", instr="", last="")
        print("STUDIO", mode, self.s.dir, flush=True)
        if mode == "FREE" and j["posture"] == "WALKING":
            self.instr_q = list(j["prompts"])
            self.next_instruction()
        else:
            self.set_phase("wait")

    def toggle_pause(self):
        self.paused = not self.paused
        self.b_pause.config(text="Resume" if self.paused else "Pause")

    def redo(self):
        """Sidebar Redo, any number of times: during a rep it repeats that rep once it ends; otherwise the last rep.
        Every attempt keeps its own segment file; the earlier one is marked redone."""
        s = self.s
        if self.phase == "active":
            self.redo_now = self.blk["block_id"]
            return self.text(last=f"{self.disp(self.blk['gesture'])} rep {self.blk['rep']} will be redone after this attempt")
        b = s.blocks[-1]
        s.requeue(b, "redone")  # b is superseded: its repetition is recorded again, so the gesture still gets exactly `reps`
        if self.pending is b:
            self.pending = None
        self.redone = b["block_id"]
        self.text(last=f"{self.disp(b['gesture'])} rep {b['rep']} will be redone")
        if self.phase in ("intro", "count"):  # the next gesture's instruction or countdown is on: show the redone rep's instead
            self.force_intro = True
            self.set_phase("wait")

    def finish(self, early):
        s, self.s = self.s, None  # detach first: ticks and clicks seen from here on find no session (no re-entry)
        if s is None:
            return
        self.phase = "setup"
        if self.blk:
            s.end_block(self.blk, completed=False)
            self.blk = None
        self.prompt.place_forget()
        self.note("Saving…")
        s.description = self.description()  # the description as edited until now
        extra = {**({"time_scale": self.k} if self.k != 1 else {})}
        out, t0 = {}, time.monotonic()

        def save():  # off the Tk thread: close waits for late data, segments and rebuilds the dataset (seconds)
            try:
                out["report"] = s.close(ended_early=early, extra=extra)
            except Exception as e:  # shown, never swallowed; the raw files are already on disk
                out["error"] = e
        th = threading.Thread(target=save, name="studio-save")  # not a daemon: closing the app waits for the save
        th.start()
        self.saving = th

        def done():
            if th.is_alive():
                self.note(f"Saving… {time.monotonic() - t0:.0f} s")
                return self.win.after(100, done)
            self.saving = None
            self.saved(s, early, out)
        self.win.after(100, done)

    def saved(self, s, early, out):
        if "error" in out:
            self.queue = []
            self.lock(False)
            return self.error("Saving", f"The session's raw data is in {s.dir}, but processing failed:\n{out['error']!r}\n"
                                        f"Re-run it with: block_session.py --resegment \"{s.dir}\"")
        report = out["report"]
        print("SESSION", s.dir, json.dumps({k: v for k, v in report.items() if k != "blocks"}), flush=True)
        if not self.quiet:
            bad = [b for b in report["blocks"] if b["quality"] != "OK"]
            messagebox.showinfo("Session summary", (
                f"Session {s.session_number}" + (f": {s.description}" if s.description else "") +
                f"\nSaved to {s.dir}\n\nBlocks: {report['blocks_recorded']} recorded of {report['blocks_planned']} planned\n"
                f"OK {report['blocks_ok']}   WARN {report['blocks_warn']}   FAIL {report['blocks_fail']}"
                + ("\n\nSIMULATED watch - not real data" if report["simulated"] else "")
                + ("\n\nNot OK:\n" + "\n".join(f"  block {b['block_id']} {b['label']}: {b['quality']} - {b['notes']}"
                                               for b in bad[:12]) if bad else "")))
        # OK clicked (the session is saved): the watch may now clear its backup of it, in the background
        if s.rx.watch:
            self.acks.append((s.rx.watch, os.path.relpath(s.dir, self.a.root).replace(os.sep, "/")))
            threading.Thread(target=self.send_acks, name="studio-ack", daemon=True).start()
        if early:
            self.queue = []
        if self.queue:
            return self.next_session()
        self.parts = self._participants()
        self.cb_pid.config(values=list(self.parts))
        self.v_pid.set(self.job["pid"])
        self.lock(False)
        self.show_mode(self.v_mode.get())
        if self.a.autostart:
            self.win.destroy()

    def send_acks(self):
        """Tell the watch every saved session it has not confirmed yet; unconfirmed ones are kept and sent again after
        the next session (watch asleep, stopped or out of range: its backup simply stays)."""
        with self.acks_lock:
            for ack in list(self.acks):
                if confirm_saved(*ack, port=self.a.ctrl_port):
                    self.acks.remove(ack)
                    print("WATCH CLEARED", ack[1], flush=True)
                else:
                    print("WATCH NOT CONFIRMED (kept, retried later)", ack[1], flush=True)

    def end_early(self):
        if self.s and (self.quiet or messagebox.askyesno("End session", "End now? Recorded blocks are kept; "
                                                                         "the current block is marked incomplete.")):
            self.finish(True)

    def on_close(self):
        if getattr(self, "saving", None):
            return self.note("Saving… - the window closes after the session is saved")
        if self.s:
            self.end_early()
        else:
            self.win.destroy()

    # --- the loop (about 60 Hz) ----------------------------------------------------------------------------
    def tick(self):
        try:
            self._tick()
        finally:
            try:
                self.win.after(16, self.tick)
            except tk.TclError:  # window destroyed
                pass

    def _tick(self):
        s = self.s
        if not s:
            self.light.itemconfig(self.light_dot, fill="#9e9e9e")
            return
        ok, stats = s.watch_status()
        self.light.itemconfig(self.light_dot, fill="#2e7d32" if ok else "#c62828")
        if ok and s.rx.watch and not s.rx.watch.startswith("127.") and not getattr(self, "ip_saved", False):
            with open(self.ip_file, "w") as f:  # remembered for next time (broadcast discovery can be blocked by routers)
                f.write(s.rx.watch)
            self.ip_saved = True
        el = (time.monotonic() - self.t_phase) / self.k  # screen timings (instructions, countdown) follow --scale
        getattr(self, "step_" + self.mode.lower())(s, ok, el)
        if self.s is not s:  # the session finished in this step
            return
        if self.mode == "REPS":
            last = s.blocks[-1] if s.blocks else None
            cur = self.blk if self.phase == "active" else None
            can = ((cur and cur["kind"] == "ACTIVE" and self.redo_now != cur["block_id"]) or
                   (not cur and last and last["kind"] == "ACTIVE" and self.redone != last["block_id"]))
            self.b_redo.state(["!disabled"] if can else ["disabled"])
        self.ticks += 1
        if self.ticks % 6 == 0:
            hz = self.draw_plots(s)
            src = (s.rx.watch or "?") + ("  (SIMULATED - not real data)" if (s.rx.watch or "").startswith("127.") else "")
            self.v_stream.set(f"{'● streaming from' if ok else '○ NO DATA from'} {src}\n"
                              f"acc {hz['acc']} Hz   gyro {hz['gyro']} Hz\n{stats}")
            self.v_prog.set(f"{s.pid} · {s.name} · Session {s.session_number}  {MODE_NAMES[self.mode]}  {self.job['posture'].lower()}\n"
                            + self.progress(s) + f"   elapsed {mmss(time.monotonic() - self.t_start)}")
        self.maybe_shot()

    def draw_plots(self, s):
        pts, t, delay = plot_window(s.recent(15), now_ns())  # recent(15): the whole 10 s buffer, even when late
        for sn, (cv, lines, rng) in self.plots.items():
            sp = [p for p in pts if p[1] == sn]
            if len(sp) < 2:  # nothing to draw: say so instead of leaving an old trace that looks live
                for ln in lines:
                    cv.coords(ln, 0, 0, 0, 0)
                cv.itemconfig(rng, text="NO DATA", fill="#c62828")
                continue
            W, H = int(cv["width"]), int(cv["height"])
            lo, hi = plot_range([v for p in sp for v in p[2:5]], sn)
            span = (hi - lo) or 1.0
            for i, ln in enumerate(lines):
                cv.coords(ln, *[c for p in sp for c in ((p[0] - t) / 5e9 * W + W, H - 6 - (p[2 + i] - lo) / span * (H - 28))])
            late = delay > 1.0  # shown, not hidden: the trace is real data that arrived late
            cv.itemconfig(rng, text=f"{lo:+.1f} … {hi:+.1f}" + (f"   ({delay:.1f} s behind)" if late else ""),
                          fill="#e65100" if late else "#555")
        # samples per sensor in the newest second of data (the sensor rate, even when the delivery is late)
        return {sn: 0 if t is None else sum(1 for p in pts if p[1] == sn and p[0] >= t - 1e9) for sn in ("acc", "gyro")}

    def progress(self, s):
        if self.mode == "REPS":
            done = sum(s.accepted_reps().values()) - (1 if self.pending else 0)
            return f"reps {done} / {len(self.job['ticked']) * s.proto['reps']}"
        if self.mode == "FREE":
            return f"recorded {mmss(sum(b['end_laptop_ns'] - b['start_laptop_ns'] for b in s.blocks) / 1e9)} / " \
                   f"{mmss(sum(i['duration_s'] for i in s.plan))}"
        return f"block {min(len(s.blocks) + 1, len(s.plan))} / {len(s.plan)}"

    def shot_ready(self):  # --shot: the moment worth a screenshot in each mode
        return self.s and ((self.mode == "REPS" and self.phase == "active" and self.it["rep"] >= 2)
                           or (self.mode == "FREE" and time.monotonic() < self.prompt_until)
                           or (self.mode == "DOT" and self.cv.itemcget(self.t_gest, "text")))

    def maybe_shot(self):
        if self.a.shot and not self.shot_done and self.shot_ready():
            self.shot_done = True
            self.win.state("normal")  # a process started without a console can open minimized; PrintWindow needs it shown
            self.win.after(150, self.grab)

    def grab(self):
        """Window-only capture (Win32 PrintWindow): never picks up whatever else is on the screen."""
        if not self.shot_ready():  # the moment passed while the window was being restored: wait for the next one
            self.shot_done = False
            return
        import ctypes
        from ctypes import wintypes
        from PIL import Image
        u, g = ctypes.windll.user32, ctypes.windll.gdi32
        hwnd = int(self.win.wm_frame(), 16)
        r = wintypes.RECT()
        u.GetWindowRect(hwnd, ctypes.byref(r))
        W, H = r.right - r.left, r.bottom - r.top
        hdc = u.GetWindowDC(hwnd)
        mdc, bmp = g.CreateCompatibleDC(hdc), g.CreateCompatibleBitmap(hdc, W, H)
        g.SelectObject(mdc, bmp)
        u.PrintWindow(hwnd, mdc, 2)  # PW_RENDERFULLCONTENT
        hdr = (ctypes.c_uint32 * 10)(40, W, -H, 1 | 32 << 16, 0, 0, 0, 0, 0, 0)  # BITMAPINFOHEADER, top-down, 32 bpp
        buf = ctypes.create_string_buffer(W * H * 4)
        g.GetDIBits(mdc, bmp, 0, H, buf, hdr, 0)
        for h in (bmp, mdc):
            g.DeleteObject(h)
        u.ReleaseDC(hwnd, hdc)
        Image.frombuffer("RGB", (W, H), buf, "raw", "BGRX", 0, 1).save(self.a.shot)
        print("SHOT", self.a.shot, flush=True)

    # --- REPS: name -> written instruction (first rep) -> 3-2-1 -> GO -> RESET ---------------------
    def how_to(self, g):
        """Shown before a gesture's first rep and kept on screen during its reps."""
        act = self.gp["actions"].get(g)
        steps = self.gp["instructions"].get(g, f"Perform {self.disp(g)}.")
        return (f"Intended action (later, not active now): {act}\n\n" if act else "") + steps

    def header(self, g, r, mark=""):
        self.text(title=f"CURRENT GESTURE: {self.disp(g)}", rep=f"rep {r}/{self.s.proto['reps']}{mark}")

    def r_intro(self, s, it):
        """Before a gesture's first rep: its written instruction, INSTRUCTION_S to read, then 3-2-1. Later REST reps
        (and a rep after a pause or redo) only get a short GET READY; the instruction stays on screen during reps."""
        g = it["gesture"]
        self.it = it
        self.header(g, it["rep"])
        first = bool(it.get("intro"))
        self.intro_s = INSTRUCTION_S if first else 0.5
        self.text(stat=("HOW TO DO IT" if first else "GET READY", "#1565c0"), big=(self.disp(g) if first else "", "#1565c0"),
                  instr=self.how_to(g))
        s.mark("start", "transition", len(s.blocks) + 1, g)
        self.set_phase("intro")

    def r_begin(self, s, it):
        self.it, self.blk = it, s.begin_block()
        if it["kind"] == "RESET":
            self.text(stat=("RESET – RETURN TO STARTING POSITION", "#e65100"), big=("RESET", "#e65100"))
            self.set_phase("reset")
        else:
            rest = it["gesture"] in s.proto["rest_labels"]
            self.text(stat=(f"GO – {'STAY RELAXED AND STILL' if rest else 'PERFORM ' + self.disp(it['gesture'])}", "#c62828"),
                      big=("GO!", "#c62828"))
            self.beep(1000)
            self.set_phase("active")

    def r_end(self, s):
        b = self.blk
        s.end_block(b)
        self.blk = None
        if b["kind"] == "ACTIVE":  # judged later, once its watch data has arrived (see resolve_pending)
            self.last_g = b["gesture"]
            self.pending, self.t_pending = b, time.monotonic()
        nxt = s.next_item()
        if nxt and nxt["kind"] == "RESET":  # RESET starts right away
            self.header(nxt["gesture"], nxt["rep"], "  ✓")
            self.r_begin(s, nxt)
        else:
            self.set_phase("wait")
        if self.redo_now == b["block_id"]:  # Redo was clicked during this attempt (after its RESET began: order kept)
            self.redo_now = None
            self.redo()

    def resolve_pending(self, s):
        """Judge the last ACTIVE rep by segment_session's rule once its data is in; repeat it if it FAILed.
        Returns False while still waiting for its data."""
        b = self.pending
        status = s.judge(b, force=time.monotonic() - self.t_pending > JUDGE_WAIT_S * self.k)
        if status is None:
            self.text(stat=("RECEIVING WATCH DATA…", "#9e9e9e"), big="")
            return False
        self.pending = None
        g, r, P = self.disp(b["gesture"]), b["rep"], s.proto
        if status == "FAIL":
            s.requeue(b, "no_data")
            self.fails += 1
            self.redone = b["block_id"]
            self.text(last=f"{g} rep {r}: too little watch data - this rep will be repeated")
            if self.fails >= 3:  # don't loop silently on a bad connection
                self.paused = True
                self.b_pause.config(text="Resume")
                self.text(instr="3 reps in a row lost watch data. Check the watch (Gesture Capture on screen, "
                                "Wi-Fi on, close to the router), then click Resume.")
        else:
            self.fails = 0
            self.text(last=f"{g} rep {r}/{P['reps']} saved")
        return True

    def step_reps(self, s, ok, el):
        ph, it, P = self.phase, s.next_item(), s.proto
        if ph == "wait" and self.pending and not self.resolve_pending(s):
            return
        if ph == "wait":
            it = s.next_item()  # (a failed rep was just queued again)
            last = self.last_g
            if last and (it is None or it["gesture"] != last) and self.announced != last:
                self.header(last, P["reps"], "  ✓")
                self.text(stat=(f"{self.disp(last)} COMPLETED – {P['reps']}/{P['reps']}", "#2e7d32"), big=("✓", "#2e7d32"))
                self.announced = last
                return self.set_phase("completed")
            if it is None:
                return self.finish(False)
            if not ok:
                self.text(stat=("WAITING FOR WATCH", "#9e9e9e"), big="",
                          instr="Open Gesture Capture on the watch and tap Start. If it never connects, end the session, "
                                "enter the watch's IP (Settings > Connections > Wi-Fi) and start again.")
                self.force_intro = True
            elif it["kind"] == "RESET":
                self.header(it["gesture"], it["rep"], "  ✓")
                self.r_begin(s, it)
            elif self.paused:
                self.text(stat=("PAUSED – click Resume", "#9e9e9e"), big="")
                self.force_intro = True
            elif it.get("intro") or it["gesture"] in P["rest_labels"] or self.force_intro:
                self.force_intro = False
                self.r_intro(s, it)
            else:
                self.header(it["gesture"], it["rep"])
                self.r_begin(s, it)
        elif ph == "intro" and el >= self.intro_s:
            self.count = int(P["countdown_s"])
            self.text(stat=("COUNTDOWN 3, 2, 1", "#1565c0"), big=(str(self.count), "#1565c0"))
            self.beep(600)
            self.set_phase("count")
        elif ph == "count" and el >= 1.0:
            self.count -= 1
            self.t_phase += self.k
            if self.count > 0:
                self.text(big=str(self.count))
                self.beep(600)
            elif not ok:
                self.force_intro = True
                self.set_phase("wait")
            else:
                s.mark("end", "transition", len(s.blocks) + 1, it["gesture"])
                self.header(it["gesture"], it["rep"])
                self.r_begin(s, it)
        elif ph in ("active", "reset"):
            b = self.blk
            dur = (b["end_laptop_ns"] - b["start_laptop_ns"]) / 1e9
            left = (b["end_laptop_ns"] - now_ns()) / 1e9
            self.bar["value"] = min(1000, (1 - left / dur) * 1000)
            if ph == "active" and left < dur - 0.6 * self.k:
                self.text(big=f"{max(0.0, left):.1f} s")
            if left <= 0:
                self.r_end(s)
        elif ph == "completed" and el >= P["completed_s"]:
            self.set_phase("wait")

    # --- FREE and DOT: blocks back to back on their own clock ---------------------------------------------------
    def pause_point(self, it):  # FREE pauses between any two blocks, DOT only before a trial (centre hold)
        return self.mode == "FREE" or (it["kind"] == "DOT_HOLD" and not any(it["from_xy"]))

    def wait_or_begin(self, s, ok):
        it = s.next_item()
        if it is None:
            return self.finish(False)
        if not ok:
            self.note("WAITING FOR WATCH – tap Start on the watch")
        elif self.paused:
            self.note("PAUSED – click Resume")
        else:
            self.start_item(s, it)

    def stall(self, s):
        """FREE / DOT: the watch's data stopped (Stop pressed, Wi-Fi lost). The running block, and one that ended
        within STALL_S (its end is missing), are marked superseded and recorded again once data is back; meanwhile the
        screen waits. Empty blocks were recorded back to back before."""
        redo = []
        if self.blk:
            s.end_block(self.blk, completed=False)
            redo.append(self.blk)
            self.blk = None
        if self.last_end and time.monotonic() - self.last_end[1] < STALL_S and self.last_end[0] not in redo:
            redo.append(self.last_end[0])
        for b in sorted(redo, key=lambda b: -b["block_id"]):  # newest first: each goes in front of the one after it
            s.requeue(b, "no_data")
        self.last_end = None
        self.prompt.place_forget()
        self.prompt.config(bg="#c62828")
        self.set_phase("wait")

    def advance(self, s):
        s.end_block(self.blk)
        self.last_end = (self.blk, time.monotonic())
        self.blk = None
        nxt = s.next_item()
        if nxt and not (self.paused and self.pause_point(nxt)):
            self.start_item(s, nxt)  # no gap (or only the speed banner): nothing in between is recorded
        else:
            self.set_phase("wait")

    def start_item(self, s, it):
        """A speed block first shows its speed for banner_s (not recorded), then begins."""
        if not it.get("banner"):
            return self.begin(s, it)
        self.it, self.banner_it = it, it
        what = it["activity"].replace("_", " ") if self.mode == "FREE" else "FOLLOW THE DOT"
        self.prompt.config(text=f"{it['banner']}\n{what}", bg="#1565c0")
        self.prompt.place(relx=0, rely=0.3, relwidth=1)
        self.text(rep=f"next: {s.proto['speed_s']:.0f} s at {it['banner']} speed")
        if self.mode == "DOT":
            self.cv.coords(self.o_target, *(CANVAS / 2 + v for v in (-DOT_R, -DOT_R, DOT_R, DOT_R)))
        self.set_phase("banner")

    def banner_step(self, s, el, ok=True):
        if not ok:
            return self.stall(s)
        if el >= s.proto["banner_s"]:
            self.prompt.place_forget()
            self.prompt.config(bg="#c62828")
            self.begin(s, self.banner_it)

    def begin(self, s, it):
        i = len(s.blocks)
        self.it, self.blk, self.prompted = it, s.begin_block(), False
        if self.mode == "FREE":
            dur = it["duration_s"]
            self.span_end, self.span_len = time.monotonic() + dur, dur
            if it["kind"] == "FREE":
                self.text(title="FREE ACTIVITY", big=(f"{it['activity'].replace('_', ' ')} – {it['speed']}", "#1565c0"),
                          stat="", instr=f"Do this at {it['speed'].lower()} speed until the time is up.")
            else:
                self.text(title="FREE ACTIVITY", big=("", "#1565c0"), stat="",
                          instr="When the prompt appears, do that gesture once.")
        if self.mode == "DOT" and it["kind"] == "DOT_HOLD":
            self.live_xy = list(it["from_xy"])  # the live dot recentres on the target at every hold
        self.set_phase("block")

    def next_instruction(self):  # walking FREE: how to do each gesture that may be prompted, before recording starts
        if not self.instr_q:
            return self.set_phase("wait")
        g = self.instr_q.pop(0)
        self.text(title="BEFORE WE START: THE GESTURES YOU MAY BE ASKED FOR", big=(self.disp(g), "#1565c0"),
                  instr=self.how_to(g), stat="")
        self.set_phase("instructions")

    def step_free(self, s, ok, el):
        if self.phase == "banner":
            return self.banner_step(s, el, ok)
        if self.phase == "block" and not ok:
            return self.stall(s)
        if self.phase == "instructions":
            if el >= INSTRUCTION_S:
                self.next_instruction()
            return
        if self.phase == "wait":
            return self.wait_or_begin(s, ok)
        b, it = self.blk, self.it
        rel = (now_ns() - b["start_laptop_ns"]) / 1e9
        if "prompt_at_s" in it and not self.prompted and rel >= it["prompt_at_s"]:
            s.prompt(b)
            self.beep(1000)
            self.prompted = True
            self.prompt_until = time.monotonic() + PROMPT_S * self.k
            self.prompt.config(text=f"DO {self.disp(it['gesture'])} NOW")
            self.prompt.place(relx=0, rely=0.48, relwidth=1)
        if time.monotonic() >= self.prompt_until:
            self.prompt.place_forget()
        left = self.span_end - time.monotonic()
        self.text(rep=f"{mmss(left + 0.999)} left")
        self.bar["value"] = min(1000, (1 - left / self.span_len) * 1000)
        if now_ns() >= b["end_laptop_ns"]:
            self.advance(s)

    def step_dot(self, s, ok, el):
        if self.phase == "banner":
            return self.banner_step(s, el, ok)
        if self.phase == "block" and not ok:
            return self.stall(s)
        if self.phase == "wait":
            return self.wait_or_begin(s, ok)
        b, it, t = self.blk, self.it, now_ns()
        rel = (t - b["start_laptop_ns"]) / 1e9
        x, y, vx, vy = target_state(it, rel)
        s.log_target(t, x, y, vx, vy, it["kind"])
        c = CANVAS / 2
        self.cv.coords(self.o_target, c + x - DOT_R, c + y - DOT_R, c + x + DOT_R, c + y + DOT_R)
        ask = "prompt_at_s" in it and rel >= it["prompt_at_s"]
        if ask and not self.prompted:
            s.prompt(b)
            self.beep(1000)
            self.prompted = True
        side = 1 if x <= 0 else -1  # name on the side of the dot facing the centre, so it never leaves the canvas
        self.cv.itemconfig(self.t_gest, text=self.disp(it["gesture"]) if ask else "", anchor="w" if side > 0 else "e")
        self.cv.coords(self.t_gest, c + x + side * (DOT_R + 10), c + y)
        tip = {"DOT_HOLD": "HOLD – keep your hand still", "DOT": "MOVE – follow the red dot with your forearm",
               "DOT_RETURN": "RETURN – back to the centre, slowly"}[it["kind"]]
        if it.get("speed"):
            tip = f"{it['speed']} – follow the red dot out and back with your forearm"
        if self.job["live"] and s.live_dot is None:
            tip += "   (your dot stopped: see live_dot_error)"
        self.cv.itemconfig(self.t_dot, text=tip + ("   – PAUSING after this trial" if self.paused else ""))
        dot = s.live_dot if self.job["live"] else None
        now = time.monotonic()
        dt, self.live_t = min(now - self.live_t, 0.1), now
        if dot is None:
            self.cv.itemconfig(self.o_live, state="hidden")
        else:
            lvx, lvy = dot.screen_velocity()
            lim = c - LIVE_R
            self.live_xy = [min(max(self.live_xy[0] + lvx * dt, -lim), lim), min(max(self.live_xy[1] + lvy * dt, -lim), lim)]
            lx, ly = c + self.live_xy[0], c + self.live_xy[1]
            self.cv.coords(self.o_live, lx - LIVE_R, ly - LIVE_R, lx + LIVE_R, ly + LIVE_R)
            self.cv.itemconfig(self.o_live, state="normal")
        if t >= b["end_laptop_ns"]:
            self.advance(s)


def gui(a):
    try:  # 1 ms timer resolution, so after(16) really runs at ~60 Hz (Windows default is 15.6 ms steps: ~40 Hz)
        import ctypes
        winmm = ctypes.windll.winmm
        winmm.timeBeginPeriod(1)
    except (AttributeError, OSError):
        winmm = None
    try:
        win = tk.Tk()
        App(win, a)
        win.mainloop()
    finally:
        if winmm:
            winmm.timeEndPeriod(1)
