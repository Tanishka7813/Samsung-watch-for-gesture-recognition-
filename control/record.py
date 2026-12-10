"""Hybrid control - recordings for Step 0, separate from the ML data collection.

    .venv\\Scripts\\python -m control.record                    # Watch IP: last used (data/participants/last_watch_ip.txt)
    .venv\\Scripts\\python -m control.record --watch 192.168.1.8

A ~2.5-minute guided recording: REST (still) first, then each of the 8 directions and DOUBLE_TAP performed repeatedly,
with a short unlabelled pause between them. Saved to data/control_runs/run_<time>/ (git-ignored):
    raw.csv      the full stream from tools/receiver.Receiver (unchanged): recv_ns,seq,sensor,timestamp_ns,laptop_ns,x,y,z
    events.csv   label,start_laptop_ns,end_laptop_ns   (which time span was which movement)
    info.json    protocol, watch IP, simulated flag
Nothing from data/participants (the ML recordings) is read or written.
"""
import argparse, json, os, time

from control.stream import LiveSource, now_ns, REPO

RUNS = os.path.join(REPO, "data", "control_runs")
DIRS = ["FORWARD", "BACKWARD", "RIGHT", "LEFT", "FORWARD_RIGHT", "FORWARD_LEFT", "BACKWARD_RIGHT", "BACKWARD_LEFT"]
PROTOCOL = {"rest_s": 15, "move_s": 10, "pause_s": 3, "sequence": ["REST"] + DIRS + ["DOUBLE_TAP"]}


class Recorder:
    """Live source + labelled time spans. GUI-free so it can be tested with the simulated watch."""

    def __init__(self, watch_ip=None, root=RUNS, **source_kw):
        self.dir = os.path.join(root, time.strftime("run_%Y%m%d_%H%M%S"))
        os.makedirs(self.dir)  # never reuse a run folder
        self.src = LiveSource(lambda f: None, watch_ip=watch_ip, out_dir=self.dir,
                              path=os.path.join(self.dir, "raw.csv"), **source_kw)
        self.events = open(os.path.join(self.dir, "events.csv"), "w")
        self.events.write("label,start_laptop_ns,end_laptop_ns\n")
        self.cur = None

    def begin(self, label):
        self.cur = (label, now_ns())

    def end(self):
        label, t0 = self.cur
        self.events.write(f"{label},{t0},{now_ns()}\n")
        self.events.flush()
        self.cur = None

    def close(self):
        if self.cur:
            self.end()
        time.sleep(1.0)  # late packets
        self.src.close()
        time.sleep(0.4)
        self.events.close()
        ip = self.src.rx.watch
        with open(os.path.join(self.dir, "info.json"), "w") as f:
            json.dump({"protocol": PROTOCOL, "watch_ip": ip, "simulated": bool(ip and ip.startswith("127.")),
                       "stream_stats": self.src.rx.stats()}, f, indent=2)
        return self.dir


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch")
    a = ap.parse_args()
    import tkinter as tk
    ip_file = os.path.join(REPO, "data", "participants", "last_watch_ip.txt")
    ip = a.watch or (open(ip_file).read().strip() if os.path.exists(ip_file) else None)
    rec = Recorder(ip)
    steps = []
    for lab in PROTOCOL["sequence"]:
        steps += [("PAUSE", PROTOCOL["pause_s"]), (lab, PROTOCOL["rest_s"] if lab == "REST" else PROTOCOL["move_s"])]
    win = tk.Tk()
    win.title("Hybrid control – Step 0 recording")
    win.geometry("900x500")
    v_big, v_small, v_stat = tk.StringVar(value="Waiting for watch…"), tk.StringVar(value=""), tk.StringVar(value="")
    tk.Label(win, textvariable=v_big, font=("Segoe UI", 54, "bold")).pack(expand=True)
    tk.Label(win, textvariable=v_small, font=("Segoe UI", 16)).pack()
    tk.Label(win, textvariable=v_stat, font=("Segoe UI", 10), fg="gray").pack(pady=8)
    st = {"i": -1, "t": 0.0, "done": False, "go": False}
    tk.Button(win, text="Start recording (when the watch is on your wrist)", font=("Segoe UI", 14),
              command=lambda: st.update(go=True)).pack(pady=6)

    def text(lab):
        if lab == "PAUSE":
            return "get ready…", "next: " + (steps[st["i"] + 1][0].replace("_", " + ") if st["i"] + 1 < len(steps) else "")
        if lab == "REST":
            return "REST", "keep your hand and forearm completely still"
        if lab == "DOUBLE_TAP":
            return "DOUBLE-TAP", "tap thumb against index + middle fingers twice, pause, and again – repeatedly"
        return lab.replace("_", " + "), "move your whole forearm and hand this way, back, and again – repeatedly"

    def loop():
        if st["done"]:
            return
        ok = rec.src.connected()
        v_stat.set(("● streaming   " if ok else "○ no data – tap Start in Gesture Capture on the watch   ") + rec.src.rx.stats())
        now = time.monotonic()
        if st["i"] < 0:
            v_big.set("Ready" if ok else "Waiting for watch…")
            v_small.set("put the watch on, then click Start recording" if ok else "")
            if ok and st["go"]:
                st["i"], st["t"] = 0, now
        elif now - st["t"] >= steps[st["i"]][1]:
            if steps[st["i"]][0] != "PAUSE":
                rec.end()
            st["i"] += 1
            st["t"] = now
            if st["i"] >= len(steps):
                st["done"] = True
                v_big.set("Saving…")
                win.update()
                d = rec.close()
                v_big.set("Done ✓")
                v_small.set(f"saved to {os.path.relpath(d, REPO)}")
                print("RUN", d, flush=True)
                return
        if st["i"] >= 0:
            lab, dur = steps[st["i"]]
            if lab != "PAUSE" and rec.cur is None:
                rec.begin(lab)
            big, small = text(lab)
            v_big.set(big)
            v_small.set(f"{small}   ({max(0, dur - (now - st['t'])):.0f} s)")
        win.after(50, loop)

    def close():
        if not st["done"]:
            rec.close()
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", close)
    loop()
    win.mainloop()


if __name__ == "__main__":
    main()
