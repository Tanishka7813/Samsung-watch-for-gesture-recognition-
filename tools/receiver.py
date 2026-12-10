"""Live receiver for the watch's UDP stream (see UdpStreamer.kt).

    .venv\\Scripts\\python tools\\receiver.py            # find the watch by broadcast, record, print stats
    .venv\\Scripts\\python tools\\receiver.py --plot     # same + live plot of the last 5 s
    .venv\\Scripts\\python tools\\receiver.py --watch <watch-ip>  # unicast pings if broadcast is blocked
    .venv\\Scripts\\python tools\\receiver.py --selftest # fake watch on localhost, checks parsing/loss/latency

Records data/stream/stream_<time>.csv: recv_ns,seq,sensor,timestamp_ns,laptop_ns,x,y,z
  timestamp_ns = watch SensorEvent.timestamp; laptop_ns = same instant on this PC's clock (time.time_ns),
  using the clock offset from the ping with the lowest round-trip time.
"""
import argparse, collections, os, socket, statistics, threading, time

DATA_PORT, CTRL_PORT = 5005, 5006
# time.time_ns() ticks in ~16 ms steps on Windows (Python 3.12), too coarse for RTT/latency;
# perf_counter_ns is sub-microsecond, anchored once to the wall clock.
_BASE = time.time_ns() - time.perf_counter_ns()


def now_ns():
    return _BASE + time.perf_counter_ns()


class Receiver:
    def __init__(self, watch_ip=None, out_dir="data/stream", port=DATA_PORT, ctrl_port=CTRL_PORT, on_sample=None, path=None):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.bind(("0.0.0.0", port))
        self.sock.settimeout(0.2)
        self.ping_to = (watch_ip or "255.255.255.255", ctrl_port)
        self.pongs = collections.deque(maxlen=20)  # (rtt_ns, offset_ns): offset = watch_ns - laptop_ns
        self.offset = None
        self.expected_seq = None
        self.packets = self.lost = 0
        self.latency_ms = collections.deque(maxlen=2000)
        self.recent = {"acc": collections.deque(maxlen=500), "gyro": collections.deque(maxlen=500)}
        self.counts = collections.Counter()
        self.watch = None
        self.on_sample = on_sample  # optional f(recv_ns, seq, sensor, t, laptop_ns, x, y, z), called under self.lock
        self.last_packet_ns = 0
        self.lock = threading.Lock()
        os.makedirs(out_dir, exist_ok=True)
        self.path = path or os.path.join(out_dir, time.strftime("stream_%Y%m%d_%H%M%S.csv"))
        self.out = open(self.path, "w", buffering=1 << 16)
        self.out.write("recv_ns,seq,sensor,timestamp_ns,laptop_ns,x,y,z\n")

    def ping(self):
        msg = f"GWG_PING {now_ns()}".encode()
        targets = [self.ping_to]
        if self.watch is None and self.ping_to[0] == "255.255.255.255":
            # Windows may send 255.255.255.255 out of a virtual adapter only; also try each LAN's own broadcast.
            # shortcut: assumes /24 home networks; pass --watch <ip> on other netmasks
            for ip in socket.gethostbyname_ex(socket.gethostname())[2]:
                if not ip.startswith("127."):
                    targets.append((ip.rsplit(".", 1)[0] + ".255", self.ping_to[1]))
        for t in targets:
            try:
                self.sock.sendto(msg, t)
            except OSError:
                pass  # an adapter without a route; the others still go out

    def handle(self, data, addr, recv_ns):
        text = data.decode(errors="replace")
        if text.startswith("GWG_PONG"):
            _, sent, watch_ns = text.split()
            rtt = recv_ns - int(sent)
            self.pongs.append((rtt, int(watch_ns) - (int(sent) + rtt // 2)))
            self.offset = min(self.pongs)[1]
            if self.watch != addr[0]:
                self.watch = addr[0]
                self.ping_to = (addr[0], self.ping_to[1])  # switch to unicast once found
                print(f"watch found at {addr[0]} (rtt {rtt / 1e6:.1f} ms)")
            return
        if not text.startswith("GWG1 "):
            return
        header, _, body = text.partition("\n")
        seq = int(header.split()[1])
        with self.lock:
            if self.expected_seq is not None and seq < self.expected_seq - 50:
                self.expected_seq = None  # watch tapped Stop/Start: its seq restarted at 0
            if self.expected_seq is not None and seq > self.expected_seq:
                self.lost += seq - self.expected_seq
            if self.expected_seq is None or seq >= self.expected_seq:
                self.expected_seq = seq + 1
            self.packets += 1
            self.last_packet_ns = recv_ns
            for line in body.splitlines():
                sensor, t, x, y, z = line.split(",")
                t = int(t)
                laptop_ns = t - self.offset if self.offset is not None else 0
                if self.offset is not None:
                    self.latency_ms.append((recv_ns - laptop_ns) / 1e6)
                self.counts[sensor] += 1
                self.recent[sensor].append((t, float(x), float(y), float(z)))
                self.out.write(f"{recv_ns},{seq},{sensor},{t},{laptop_ns},{x},{y},{z}\n")
                if self.on_sample:
                    self.on_sample(recv_ns, seq, sensor, t, laptop_ns, float(x), float(y), float(z))

    def run(self, stop):
        last_ping = 0
        while not stop.is_set():
            if time.monotonic() - last_ping >= 1.0:
                last_ping = time.monotonic()
                try:
                    self.ping()
                except OSError as e:
                    print("ping failed:", e)
            try:
                data, addr = self.sock.recvfrom(65535)
            except socket.timeout:
                continue
            except ConnectionResetError:  # Windows reports ICMP port-unreachable this way
                continue
            self.handle(data, addr, now_ns())
        self.out.close()
        self.sock.close()

    def stats(self):
        with self.lock:
            lat = sorted(self.latency_ms)
            total = self.packets + self.lost
            s = (f"packets {self.packets} lost {self.lost} ({100 * self.lost / total if total else 0:.2f}%) | "
                 f"acc {self.counts['acc']} gyro {self.counts['gyro']}")
            if lat:
                s += f" | latency ms median {statistics.median(lat):.1f} p95 {lat[int(0.95 * (len(lat) - 1))]:.1f}"
            if len(self.pongs):
                s += f" | best rtt {min(self.pongs)[0] / 1e6:.1f} ms"
            return s


def rate(prev, now, dt):
    return {k: (now[k] - prev.get(k, 0)) / dt for k in now}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--watch", help="watch IP (default: broadcast discovery)")
    ap.add_argument("--plot", action="store_true")
    ap.add_argument("--seconds", type=float, default=0, help="stop after N seconds (0 = until Ctrl+C)")
    ap.add_argument("--selftest", action="store_true")
    a = ap.parse_args()
    if a.selftest:
        return selftest()

    try:
        rx = Receiver(a.watch)
    except OSError as e:
        raise SystemExit(f"UDP port {DATA_PORT} busy ({e}). Is another receiver.py still running? Close it first.")
    stop = threading.Event()
    threading.Thread(target=rx.run, args=(stop,), daemon=True).start()
    print(f"listening on UDP {DATA_PORT}, pinging {rx.ping_to[0]}; recording to {rx.path}")
    print("On the watch: open Gesture Capture and tap Start.")
    t0 = time.monotonic()
    try:
        if a.plot:
            live_plot(rx, stop, a.seconds)
        else:
            prev, tp = collections.Counter(), time.monotonic()
            while not a.seconds or time.monotonic() - t0 < a.seconds:
                time.sleep(2)
                now = time.monotonic()
                r = rate(prev, rx.counts, now - tp)
                prev, tp = collections.Counter(rx.counts), now
                print(f"{rx.stats()} | Hz acc {r.get('acc', 0):.1f} gyro {r.get('gyro', 0):.1f}")
    except KeyboardInterrupt:
        pass
    stop.set()
    time.sleep(0.3)
    print("final:", rx.stats(), "\nsaved", rx.path)


def live_plot(rx, stop, seconds):
    import matplotlib.pyplot as plt
    from matplotlib.animation import FuncAnimation

    fig, axes = plt.subplots(2, 1, sharex=True, figsize=(10, 6))
    lines = {}
    for ax, (sensor, unit) in zip(axes, [("acc", "m/s²"), ("gyro", "rad/s")]):
        for axis, c in zip("xyz", ["tab:red", "tab:green", "tab:blue"]):
            lines[sensor, axis], = ax.plot([], [], c, lw=1, label=axis)
        ax.set_ylabel(f"{sensor} {unit}")
        ax.legend(loc="upper left")
        ax.grid(alpha=0.3)
    axes[1].set_xlabel("seconds (last 5 s)")
    title = fig.suptitle("waiting for watch…")
    t0 = time.monotonic()

    def update(_):
        if seconds and time.monotonic() - t0 > seconds:
            plt.close(fig)
        with rx.lock:
            snap = {k: list(v) for k, v in rx.recent.items()}
        for sensor, ax in zip(("acc", "gyro"), axes):
            pts = snap[sensor]
            if not pts:
                continue
            tl = pts[-1][0]
            ts = [(p[0] - tl) / 1e9 for p in pts]
            for i, axis in enumerate("xyz"):
                lines[sensor, axis].set_data(ts, [p[i + 1] for p in pts])
            ax.set_xlim(-5, 0)
            ax.relim()
            ax.autoscale_view(scalex=False)
        title.set_text(rx.stats())
        return list(lines.values())

    _anim = FuncAnimation(fig, update, interval=50, cache_frame_data=False)
    plt.show()


def selftest():
    """Fake watch on localhost: answers pings, sends 100 Hz acc+gyro in 20 ms packets, drops one packet."""
    import tempfile

    fake = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    fake.bind(("127.0.0.1", 0))
    fake.settimeout(0.05)
    rx = Receiver("127.0.0.1", out_dir=tempfile.mkdtemp(), port=0, ctrl_port=fake.getsockname()[1])
    port = rx.sock.getsockname()[1]
    stop = threading.Event()
    threading.Thread(target=rx.run, args=(stop,), daemon=True).start()
    watch_offset = 123_456_789_000  # watch clock = laptop clock + this
    seq, t_next, end = 0, now_ns(), time.monotonic() + 1.5
    while time.monotonic() < end:
        try:
            msg, addr = fake.recvfrom(256)
            sent = msg.decode().split()[1]
            fake.sendto(f"GWG_PONG {sent} {now_ns() + watch_offset}".encode(), addr)
        except socket.timeout:
            pass
        while t_next <= now_ns():  # two samples (acc, gyro) per 10 ms, one packet per 20 ms
            body = "".join(f"{s},{t_next + (k - 1) * 10_000_000 + watch_offset},0.1,0.2,9.8\n"
                           for k in range(2) for s in ("acc", "gyro"))
            if seq != 10:  # simulate one lost packet
                fake.sendto(f"GWG1 {seq}\n{body}".encode(), ("127.0.0.1", port))
            seq += 1
            t_next += 20_000_000
    time.sleep(0.3)
    stop.set()
    time.sleep(0.3)
    print("selftest:", rx.stats())
    assert rx.lost == 1, rx.lost
    assert rx.packets == seq - 1, (rx.packets, seq)
    assert rx.counts["acc"] == rx.counts["gyro"] == 2 * (seq - 1)
    lat = statistics.median(rx.latency_ms)
    assert -1 < lat < 50, f"latency should be near 0 on localhost, got {lat}"  # proves offset math
    print("selftest OK")


if __name__ == "__main__":
    main()
