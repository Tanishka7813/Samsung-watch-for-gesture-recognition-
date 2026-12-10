"""Hybrid control app - Steps 1-3: live pipeline, safe cursor output, signal cleaning, sensor fusion (no gesture logic yet).

    .venv\\Scripts\\python -m control.app                       # live, Watch IP from data/participants/last_watch_ip.txt
    .venv\\Scripts\\python -m control.app --watch 192.168.1.8
    .venv\\Scripts\\python -m control.app --replay data\\participants\\P002\\session_001\\raw\\sensor_stream.csv

Shows stream rate, gaps, end-to-end latency (watch sample time -> cursor update on the laptop clock), the
latest acc/gyro values, live raw vs cleaned graphs (Step 2), the >15 Hz tap path, a STILL/MOVING
light, the movement strength, the tilt (Step 3) and the room-frame movement acceleration. None of it drives the
cursor yet. "Test pattern" is an AUTOMATED cursor-driver test (a slow square,
adjustable speed) - it does not use the watch or the hand. The cursor ONLY moves while control is enabled
with F8; F8 off or F9 (emergency stop) cancels the test pattern immediately and for good. Uses UDP port 5005 like the
data-collection apps, so run one at a time.
"""
import argparse, collections, os, statistics, threading, time

from control.stream import LiveSource, replay_frames, now_ns, REPO
from control.cursor import Cursor, TestPattern
from control.clean import Cleaner
from control.fusion import Fusion


class Pipeline:
    """Collects frames and timing statistics. Later steps plug their processing into on_frame."""

    def __init__(self):
        self.lock = threading.Lock()
        self.recent = collections.deque(maxlen=500)  # last ~5 s of (frame, cleaned, fused)
        self.cleaner, self.fusion = Cleaner(), Fusion()
        self.latency_ms = collections.deque(maxlen=1000)
        self.count = self.gaps = 0
        self.t_rate = (time.monotonic(), 0)
        self.rate = 0.0

    def on_frame(self, f):
        with self.lock:
            r = self.cleaner.update(f)
            self.recent.append((f, r, self.fusion.update(f, r)))
            self.count += 1
            self.gaps += f.gap
            if f.laptop_ns:
                self.latency_ms.append((now_ns() - f.laptop_ns) / 1e6)
            t0, c0 = self.t_rate
            now = time.monotonic()
            if now - t0 >= 1.0:
                self.rate, self.t_rate = (self.count - c0) / (now - t0), (now, self.count)

    def stats(self):
        with self.lock:
            lat = sorted(self.latency_ms)
        if not lat:
            return "latency -"
        return f"latency median {statistics.median(lat):.0f} ms, p95 {lat[int(0.95 * (len(lat) - 1))]:.0f} ms"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", help="watch IP (default: last used, else broadcast discovery)")
    ap.add_argument("--replay", help="recorded sensor_stream.csv to play back instead of the live watch")
    a = ap.parse_args()

    import tkinter as tk
    from tkinter import ttk
    from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
    from matplotlib.figure import Figure

    pipe = Pipeline()
    cursor = Cursor()
    pattern = TestPattern(cursor)
    src = None
    if a.replay:
        frames = replay_frames(a.replay)
        state = {"i": 0, "t0": None}
    else:
        ip_file = os.path.join(REPO, "data", "participants", "last_watch_ip.txt")
        ip = a.watch or (open(ip_file).read().strip() if os.path.exists(ip_file) else None)
        src = LiveSource(pipe.on_frame, watch_ip=ip)

    win = tk.Tk()
    win.title("Hybrid control – Steps 2-3 (signal cleaning, sensor fusion)")
    win.geometry("1100x700")
    v_src = tk.StringVar(value=f"Source: replay {os.path.basename(a.replay)}" if a.replay else "Source: live watch")
    v_stream, v_live = tk.StringVar(value=""), tk.StringVar(value="")
    v_ctrl = tk.StringVar(value="CONTROL OFF  (F8 = on/off, F9 = emergency stop)")
    for v, font in ((v_src, ("Segoe UI", 11)), (v_stream, ("Segoe UI", 11)), (v_live, ("Consolas", 11))):
        tk.Label(win, textvariable=v, font=font, anchor="w").pack(fill="x", padx=8)
    lbl_ctrl = tk.Label(win, textvariable=v_ctrl, font=("Segoe UI", 16, "bold"), fg="gray")
    lbl_ctrl.pack(pady=4)
    box = tk.LabelFrame(win, text=" Automated cursor-driver test – NOT hand control (the watch is not used) ",
                        font=("Segoe UI", 10, "bold"), fg="#a05000")
    box.pack(pady=4)
    v_pat = tk.StringVar(value="idle")
    v_speed = tk.DoubleVar(value=TestPattern.DEFAULT_SPEED)

    def start_pattern():
        ok = pattern.start()
        v_pat.set("RUNNING – automated square" if ok else "not started: press F8 to turn control ON first")
        print(f"LOG test pattern start speed={pattern.speed:.0f} px/s ->", "running" if ok else "refused (control OFF)",
              flush=True)

    def stop_pattern():
        if pattern.running:
            pattern.cancel()
            v_pat.set("stopped")
            print("LOG test pattern stopped by button", flush=True)

    ttk.Button(box, text="Start test pattern", command=start_pattern).pack(side="left", padx=4, pady=4)
    ttk.Button(box, text="Stop test pattern", command=stop_pattern).pack(side="left", padx=4)
    tk.Label(box, text="speed px/s").pack(side="left", padx=(12, 0))
    tk.Scale(box, from_=TestPattern.MIN_SPEED, to=TestPattern.MAX_SPEED, resolution=10, orient="horizontal",
             length=200, variable=v_speed, command=lambda v: pattern.set_speed(float(v))).pack(side="left")
    tk.Label(box, textvariable=v_pat, width=42, anchor="w").pack(side="left", padx=8)

    row = tk.Frame(win)
    row.pack(pady=2)
    lbl_still = tk.Label(row, text="○ no data", font=("Segoe UI", 16, "bold"), fg="gray", width=12)
    lbl_still.pack(side="left", padx=8)
    tk.Label(row, text="movement strength").pack(side="left")
    bar = ttk.Progressbar(row, length=250, maximum=1.0)
    bar.pack(side="left", padx=6)
    v_strength = tk.StringVar(value="")
    tk.Label(row, textvariable=v_strength, width=6, anchor="w").pack(side="left")
    v_tilt = tk.StringVar(value="")
    tk.Label(row, textvariable=v_tilt, font=("Consolas", 12), width=36, anchor="w").pack(side="left", padx=12)

    fig = Figure(figsize=(10, 7), dpi=90)
    axes = [fig.add_subplot(4, 1, i + 1) for i in range(4)]
    lines = {}
    for ax, name, unit in zip(axes, ("acc", "gyro"), ("m/s²", "rad/s")):
        for k, c in enumerate(("tab:red", "tab:green", "tab:blue")):
            lines[name, k], = ax.plot([], [], c, lw=.8, alpha=.3)  # raw, faint
            lines[name + "_clean", k], = ax.plot([], [], c, lw=1.4, label="xyz"[k])
        ax.set_ylabel(f"{name} {unit}")
        ax.set_title(f"{name}: raw (faint) vs cleaned" + (" (15 Hz low-pass)" if name == "acc" else
                                                            " (15 Hz low-pass, bias removed)"), fontsize=8, loc="right")
    lines["tap"], = axes[2].plot([], [], "tab:purple", lw=1, label="tap path |raw − low-pass|")
    axes[2].set_ylabel("m/s²")
    for k, (c, name) in enumerate((("tab:red", "forward (heading at last rest)"), ("tab:green", "left"),
                                   ("tab:blue", "up"))):
        lines["room", k], = axes[3].plot([], [], c, lw=1.2, label=name)
    axes[3].set_ylabel("m/s²")
    axes[3].set_title("movement acceleration in the room frame (gravity removed by fusion)", fontsize=8, loc="right")
    for ax in axes:
        ax.grid(alpha=.3)
        ax.legend(loc="upper left", fontsize=8)
    fig.tight_layout()
    canvas = FigureCanvasTkAgg(fig, master=win)
    canvas.get_tk_widget().pack(fill="both", expand=True)
    tick = {"n": 0, "last": time.monotonic()}

    def loop():
        now = time.monotonic()
        dt, tick["last"] = now - tick["last"], now
        if a.replay:  # feed recorded frames at their real pace
            state["t0"] = state["t0"] or now
            t_play = (now - state["t0"]) * 1e9
            base = frames[0].t_ns
            while state["i"] < len(frames) and frames[state["i"]].t_ns - base <= t_play:
                pipe.on_frame(frames[state["i"]]._replace(laptop_ns=0))  # recorded clock: no live latency
                state["i"] += 1
        ev = cursor.poll_hotkeys()
        if ev:
            print(f"LOG hotkey -> {ev}", flush=True)
            on = cursor.enabled
            v_ctrl.set(("CONTROL ON" if on else "CONTROL OFF") + "  (F8 = on/off, F9 = emergency stop)")
            lbl_ctrl.config(fg="red" if on else "gray")
        st = pattern.step(dt)  # cancels itself at once if control went OFF (F8 off / F9)
        if st in ("finished", "cancelled"):
            v_pat.set("finished" if st == "finished" else "CANCELLED by F8/F9 – cursor stopped")
            print(f"LOG test pattern {st}", flush=True)
        tick["n"] += 1
        if tick["n"] % 200 == 0:  # console log every ~2 s (for test reports)
            f, r, u = pipe.recent[-1] if pipe.recent else (None, None, None)
            print(f"LOG {pipe.rate:.1f} fps frames={pipe.count} gaps={pipe.gaps} {pipe.stats()} control="
                  f"{'ON' if cursor.enabled else 'OFF'}" + (f" acc={tuple(round(v, 2) for v in f.acc)} "
                  f"gyro={tuple(round(v, 2) for v in f.gyro)} {'STILL' if r.still else 'MOVING'} "
                  f"strength={r.strength:.2f} bias={tuple(round(b, 4) for b in pipe.cleaner.bias)} "
                  f"roll={u.roll:.1f} pitch={u.pitch:.1f}" if f else ""),
                  flush=True)
        if tick["n"] % 5 == 0:
            with pipe.lock:
                fr = list(pipe.recent)
            ok = a.replay or (src and src.connected())
            v_stream.set(("● streaming" if ok else "○ no data - tap Start in Gesture Capture on the watch")
                         + f"   {pipe.rate:.1f} frames/s   frames {pipe.count}   gaps {pipe.gaps}   {pipe.stats()}")
            if fr:
                f, r, u = fr[-1]
                v_tilt.set(f"tilt  roll {u.roll:+6.1f}°  pitch {u.pitch:+6.1f}°")
                lbl_still.config(text="● STILL" if r.still else "● MOVING", fg="green" if r.still else "#d06000")
                bar["value"] = r.strength
                v_strength.set(f"{r.strength:.2f}")
                v_live.set("acc " + " ".join(f"{v:+6.2f}" for v in f.acc) + "   gyro " + " ".join(f"{v:+6.2f}" for v in f.gyro))
                xs = [(x.t_ns - f.t_ns) / 1e9 for x, *_ in fr]
                for k in range(3):
                    lines["acc", k].set_data(xs, [x.acc[k] for x, *_ in fr])
                    lines["gyro", k].set_data(xs, [x.gyro[k] for x, *_ in fr])
                    lines["acc_clean", k].set_data(xs, [c.acc_lp[k] for _, c, _ in fr])
                    lines["gyro_clean", k].set_data(xs, [c.gyro[k] for _, c, _ in fr])
                lines["tap"].set_data(xs, [c.tap for _, c, _ in fr])
                for k in range(3):
                    lines["room", k].set_data(xs, [u.lin_room[k] for *_, u in fr])
                for ax in axes:
                    ax.set_xlim(-5, 0)
                    ax.relim()
                    ax.autoscale_view(scalex=False)
                canvas.draw_idle()
        win.after(10, loop)

    def close():
        cursor.stop()
        if src:
            src.close()
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", close)
    loop()
    win.mainloop()


if __name__ == "__main__":
    main()
