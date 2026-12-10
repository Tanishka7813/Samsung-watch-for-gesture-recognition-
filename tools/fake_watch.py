"""Simulated watch for testing the receiver/collector without hardware.

    .venv\\Scripts\\python tools\\fake_watch.py            # listen on UDP 5006 like the real watch
    then: .venv\\Scripts\\python tools\\collect.py --watch 127.0.0.1

Speaks the same protocol as UdpStreamer.kt: answers GWG_PING with GWG_PONG, then streams
"GWG1 <seq>" packets (acc + gyro at 100 Hz, 2 samples per sensor per 20 ms) to whoever pinged.
"""
import math, random, socket, threading, time

try:  # same high-resolution clock as the receiver (time.time_ns ticks in ~16 ms steps on Windows)
    from receiver import now_ns as _clock
except ImportError:
    _clock = time.time_ns

WATCH_OFFSET_NS = 987_654_321_000  # watch clock = laptop clock + this


def run(stop, sock, drop=lambda seq: False, paused=lambda: False, dup=lambda seq: False):
    """sock: bound UDP socket (the watch's port 5006). drop(seq) -> True skips that packet; paused() -> True sends
    nothing; dup(seq) -> True sends that packet twice (as UDP may)."""
    sock.settimeout(0.005)
    target, seq, t_next = None, 0, _clock()
    while not stop.is_set():
        try:
            msg, addr = sock.recvfrom(256)
            parts = msg.decode().split()
            if parts[0] == "GWG_PING":
                sock.sendto(f"GWG_PONG {parts[1]} {_clock() + WATCH_OFFSET_NS}".encode(), addr)
                target = addr
        except (socket.timeout, ConnectionResetError):
            pass
        now = _clock()
        while t_next <= now:
            if target and not paused():
                lines = []
                for k in (-1, 0):  # samples 10 ms apart, the newest at t_next
                    t = t_next + k * 10_000_000
                    ph = t / 1e9 * 2 * math.pi * 0.7  # slow wrist motion, peak ~2 rad/s
                    lines.append(f"acc,{t + WATCH_OFFSET_NS},{math.sin(ph):.4f},{random.gauss(0, .05):.4f},9.8")
                    lines.append(f"gyro,{t + WATCH_OFFSET_NS},{2 * math.cos(ph):.4f},{random.gauss(0, .02):.4f},0.0")
                if not drop(seq):
                    pkt = (f"GWG1 {seq}\n" + "\n".join(lines) + "\n").encode()
                    for _ in range(2 if dup(seq) else 1):
                        sock.sendto(pkt, target)
                seq += 1
            t_next += 20_000_000


if __name__ == "__main__":
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("0.0.0.0", 5006))
    print("fake watch on UDP 5006 (Ctrl+C to stop)")
    ev = threading.Event()
    try:
        run(ev, s)
    except KeyboardInterrupt:
        pass
