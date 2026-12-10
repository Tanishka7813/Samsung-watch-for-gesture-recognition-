"""Hybrid control app - Step 1: live pipeline + safe cursor output (no gesture logic yet).

    .venv\\Scripts\\python -m control.app                       # live, Watch IP from data/participants/last_watch_ip.txt
    .venv\\Scripts\\python -m control.app --watch 192.168.1.8
    .venv\\Scripts\\python -m control.app --replay data\\participants\\P002\\session_001\\raw\\sensor_stream.csv

Shows stream rate, gaps, end-to-end latency (watch sample time -> cursor update on the laptop clock), the
latest acc/gyro values and live graphs. "Test pattern" moves the cursor in a square to verify output;
the cursor ONLY moves while control is enabled with F8 (F9 = emergency stop). Uses UDP port 5005 like the
data-collection apps, so run one at a time.
"""
import argparse, collections, os, statistics, threading, time

from control.stream import LiveSource, replay_frames, now_ns, REPO
from control.cursor import Cursor, test_pattern_velocity


class Pipeline:
    """Collects frames and timing statistics. Later steps plug their processing into on_frame."""

    def __init__(self):
        self.lock = threading.Lock()
        self.recent = collections.deque(maxlen=500)  # last ~5 s of frames
        self.latency_ms = collections.deque(maxlen=1000)
        self.count = self.gaps = 0
        self.t_rate = (time.monotonic(), 0)
        self.rate = 0.0

    def on_frame(self, f):
        with self.lock:
            self.recent.append(f)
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
    src = None
    if a.replay:
        frames = replay_frames(a.replay)
        state = {"i": 0, "t0": None}
    else:
        ip_file = os.path.join(REPO, "data", "participants", "last_watch_ip.txt")
        ip = a.watch or (open(ip_file).read().strip() if os.path.exists(ip_file) else None)
        src = LiveSource(pipe.on_frame, watch_ip=ip)

    win = tk.Tk()
    win.title("Hybrid control – Step 1 (live pipeline)")
    win.geometry("1100x700")
    v_src = tk.StringVar(value=f"Source: replay {os.path.basename(a.replay)}" if a.replay else "Source: live watch")
    v_stream, v_live = tk.StringVar(value=""), tk.StringVar(value="")
    v_ctrl = tk.StringVar(value="CONTROL OFF  (F8 = on/off, F9 = emergency stop)")
    for v, font in ((v_src, ("Segoe UI", 11)), (v_stream, ("Segoe UI", 11)), (v_live, ("Consolas", 11))):
        tk.Label(win, textvariable=v, font=font, anchor="w").pack(fill="x", padx=8)
    lbl_ctrl = tk.Label(win, textvariable=v_ctrl, font=("Segoe UI", 16, "bold"), fg="gray")
    lbl_ctrl.pack(pady=4)
    pattern = {"t0": None}
    ttk.Button(win, text="Test pattern (cursor square, needs control ON)",
               command=lambda: (pattern.update(t0=time.monotonic()), print("LOG test pattern pressed, control",
                                "ON" if cursor.enabled else "OFF", flush=True))).pack()

    fig = Figure(figsize=(10, 4.5), dpi=90)
    axes = [fig.add_subplot(2, 1, i + 1) for i in range(2)]
    lines = {}
    for ax, name, unit in zip(axes, ("acc", "gyro"), ("m/s²", "rad/s")):
        for k, c in enumerate(("tab:red", "tab:green", "tab:blue")):
            lines[name, k], = ax.plot([], [], c, lw=1, label="xyz"[k])
        ax.set_ylabel(f"{name} {unit}")
        ax.grid(alpha=.3)
        ax.legend(loc="upper left", fontsize=8)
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
            if ev == "stopped":
                pattern["t0"] = None
        if pattern["t0"] is not None:
            vx, vy = test_pattern_velocity(now - pattern["t0"])
            cursor.move_velocity(vx, vy, dt)
            if (vx, vy) == (0.0, 0.0):
                pattern["t0"] = None
                print("LOG test pattern finished", flush=True)
        tick["n"] += 1
        if tick["n"] % 200 == 0:  # console log every ~2 s (for test reports)
            f = pipe.recent[-1] if pipe.recent else None
            print(f"LOG {pipe.rate:.1f} fps frames={pipe.count} gaps={pipe.gaps} {pipe.stats()} control="
                  f"{'ON' if cursor.enabled else 'OFF'}" + (f" acc={tuple(round(v, 2) for v in f.acc)} "
                  f"gyro={tuple(round(v, 2) for v in f.gyro)}" if f else ""), flush=True)
        if tick["n"] % 5 == 0:
            with pipe.lock:
                fr = list(pipe.recent)
            ok = a.replay or (src and src.connected())
            v_stream.set(("● streaming" if ok else "○ no data - tap Start in Gesture Capture on the watch")
                         + f"   {pipe.rate:.1f} frames/s   frames {pipe.count}   gaps {pipe.gaps}   {pipe.stats()}")
            if fr:
                f = fr[-1]
                v_live.set("acc " + " ".join(f"{v:+6.2f}" for v in f.acc) + "   gyro " + " ".join(f"{v:+6.2f}" for v in f.gyro))
                t_last = fr[-1].t_ns
                xs = [(x.t_ns - t_last) / 1e9 for x in fr]
                for k in range(3):
                    lines["acc", k].set_data(xs, [x.acc[k] for x in fr])
                    lines["gyro", k].set_data(xs, [x.gyro[k] for x in fr])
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
