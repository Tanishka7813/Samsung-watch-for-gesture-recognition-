"""Re-check a collected dataset: python tools/check_dataset.py [data/dataset]

For every session: was it closed properly, which gestures are short of target. For every kept rep:
re-runs the collector's quality check on the saved file (samples, gaps, movement) and reports mismatches.
Prints a per-participant x gesture table of usable reps. Exit code 1 if any problem was found.
"""
import collections, csv, glob, json, os, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from collect import LABELS, assess  # noqa: E402


def main(root):
    problems, usable = [], collections.Counter()
    sessions = sorted(glob.glob(os.path.join(root, "P*", "S*")))
    if not sessions:
        print("no sessions under", root)
        return 1
    for d in sessions:
        name = os.path.relpath(d, root)
        try:
            info = json.load(open(os.path.join(d, "session.json")))
        except (OSError, ValueError):
            problems.append(f"{name}: session.json missing/unreadable")
            continue
        if info.get("simulated"):
            problems.append(f"{name}: SIMULATED watch data - exclude from training")
        if "ended" not in info:
            problems.append(f"{name}: session not closed (app crashed or still running?) - reps.csv is used as-is")
        reps_path = os.path.join(d, "reps.csv")
        if not os.path.exists(reps_path):
            problems.append(f"{name}: no reps.csv")
            continue
        kept = collections.Counter()
        for r in csv.DictReader(open(reps_path)):
            if r["status"] not in ("ok", "warn"):
                continue
            f = os.path.join(d, r["file"])
            if not os.path.exists(f):
                problems.append(f"{name} t{r['trial']}: file missing {r['file']}")
                continue
            rows = [(int(x["laptop_ns"]), x["sensor"], float(x["x"]), float(x["y"]), float(x["z"]))
                    for x in csv.DictReader(open(f))]
            labels = {x["label"] for x in csv.DictReader(open(f))}
            if labels - {r["gesture"]}:
                problems.append(f"{name} t{r['trial']}: label mismatch {labels} vs {r['gesture']}")
            status, notes, _ = assess(rows, float(r["duration_s"]), int(r["lost_packets"]), r["gesture"])
            if status == "fail":
                problems.append(f"{name} t{r['trial']} {r['gesture']}: now fails - {notes}")
                continue
            kept[r["gesture"]] += 1
            usable[info["participant"], r["gesture"]] += 1
        short = [f"{g} {kept[g]}/{info['reps_per_gesture']}" for g in info.get("gestures", LABELS)
                 if kept[g] < info["reps_per_gesture"]]
        if short:
            problems.append(f"{name}: incomplete - " + ", ".join(short))

    parts = sorted({p for p, _ in usable})
    print("usable reps per participant x gesture")
    print("participant " + " ".join(f"{g[:10]:>10s}" for g in LABELS))
    for p in parts:
        print(f"{p:11s} " + " ".join(f"{usable[p, g]:10d}" for g in LABELS))
    print(f"\n{len(sessions)} session(s), {len(parts)} participant(s), {sum(usable.values())} usable reps")
    if problems:
        print("\nproblems:")
        print("\n".join("  " + p for p in problems))
    else:
        print("no problems found")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "data/dataset"))
