"""Quality check for watch IMU CSVs: python tools/check_csv.py data/raw/*.csv"""
import csv, statistics, sys


def check(path):
    rows = {}
    with open(path, newline="") as f:
        for r in csv.DictReader(f):
            rows.setdefault(r["sensor"], []).append(r)
    print(f"\n{path}")
    for s, rs in rows.items():
        t = [int(r["timestamp_ns"]) for r in rs]
        d = [(b - a) / 1e6 for a, b in zip(t, t[1:])]  # ms
        if not d:
            print(f"  {s}: {len(rs)} rows"); continue
        dur = (t[-1] - t[0]) / 1e9
        nonmono = sum(x <= 0 for x in d)
        gaps = sum(x > 2 * statistics.median(d) for x in d)
        xyz = [[float(r[k]) for r in rs] for k in "xyz"]
        rng = "  ".join(f"{k}[{min(v):.2f},{max(v):.2f}]" for k, v in zip("xyz", xyz))
        print(f"  {s}: {len(rs)} rows, {dur:.2f}s, {(len(rs)-1)/dur:.2f} Hz | dt ms median {statistics.median(d):.3f} "
              f"sd {statistics.pstdev(d):.3f} min {min(d):.3f} max {max(d):.3f} | non-monotonic {nonmono}, gaps>2x {gaps}")
        print(f"     {rng}")
        wall = [int(r["wall_time_ns"]) - int(r["timestamp_ns"]) for r in rs]
        assert len(set(wall)) == 1, "wall-clock offset should be constant within a file"


if __name__ == "__main__":
    for p in sys.argv[1:]:
        check(p)
