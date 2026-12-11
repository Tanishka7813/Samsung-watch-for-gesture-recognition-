"""Collection Studio plan builders: pure functions that turn a protocol into BlockSession plan items.

Every item has label, kind, gesture, rep, duration_s. Prompted items add prompt_at_s (seconds from item start);
dot items add from_xy, to_xy, speed_px_s (px from the canvas centre, y < 0 is up = forearm FORWARD).
"""
import itertools, math, os, re, sys, json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from block_session import load_protocol, plan_blocks  # noqa: E402

MODES = ("REPS", "FREE", "DOT")
POSTURES = ("SITTING", "STANDING", "WALKING")
LABEL = re.compile(r"[A-Z0-9_]+")
DIRECTIONS = {"FORWARD", "BACKWARD", "RIGHT", "LEFT", "FORWARD_RIGHT", "FORWARD_LEFT", "BACKWARD_RIGHT", "BACKWARD_LEFT"}


def allowed(mode, posture):
    return mode == "FREE" or posture != "WALKING"


def standard_session(posture):
    return {"SITTING": [("REPS", {}), ("FREE", {}), ("DOT", {})],
            "STANDING": [("REPS", {}), ("FREE", {})],
            "WALKING": [("FREE", {"minutes": 3})]}[posture]


def _labels(path, labels):
    for lab in labels:
        assert LABEL.fullmatch(lab), f"{path}: label '{lab}' must be UPPER_CASE (A-Z, 0-9, _)"


def load_studio(path):
    """Load and validate a studio protocol file (gestures / free / dot, told apart by their keys)."""
    with open(path, encoding="utf-8") as f:
        p = json.load(f)
    if "gestures" in p:  # reps file: load_protocol checks the reps keys and the sequence labels
        spares = p.get("spares", [])
        _labels(path, p["gestures"] + spares)
        assert all(g in p["gestures"] + spares for g in p.get("sequence", [])), f"{path}: sequence not in gestures/spares"
        q = load_protocol(path)
        q.setdefault("spares", [])
        return q
    if "activities" in p:
        for k in ("minutes", "activity_s", "prompt_every_s", "edge_s", "prompt_pre_s", "prompt_post_s"):
            assert k in p, f"{path}: missing '{k}'"
        assert set(p["activities"]) <= set(POSTURES) and p["activities"], f"{path}: bad postures"
        assert 0 < p["activity_s"][0] <= p["activity_s"][1] and p["minutes"] > 0, f"{path}: bad values"
        for acts in p["activities"].values():
            assert acts, f"{path}: empty activity list"
            _labels(path, acts)
        return p
    for k in ("directions", "speeds", "return_px_s", "travel_frac", "hold_start_s", "hold_end_s"):
        assert k in p, f"{path}: missing '{k}'"
    assert set(p["directions"]) <= DIRECTIONS and p["directions"], f"{path}: unknown direction"
    _labels(path, p["speeds"])
    assert p["return_px_s"] > 0 and all(v > 0 for v in p["speeds"].values()) and 0 < p["travel_frac"] <= 0.5, f"{path}: bad values"
    p.setdefault("repeats", 1)
    p.setdefault("gesture_share", 0.25)
    assert p["repeats"] > 0 and 0 <= p["gesture_share"] < 1, f"{path}: bad repeats or gesture_share"
    return p


def reps_plan(proto, gestures):
    plan = plan_blocks({**proto, "mode": "reps", "sequence": gestures})
    for i in plan:
        if i["kind"] == "ACTIVE" and i["rep"] == 1:
            i["demo"] = True
    return plan


def _item(label, kind, gesture, dur, **kw):
    return {"label": label, "kind": kind, "gesture": gesture, "rep": "", "duration_s": dur, **kw}


def free_plan(proto, posture, gestures, minutes, rng):
    assert gestures, "free_plan needs at least one ticked gesture"
    total = minutes * 60.0
    lo, hi = proto["activity_s"]
    acts = list(proto["activities"][posture])
    order, spans, t = [], [], 0.0  # spans: (activity, start, length)
    while total - t > 1e-9:
        if not order:
            order = acts[:]
            rng.shuffle(order)
            if spans and len(acts) > 1 and order[0] == spans[-1][0]:
                order.append(order.pop(0))  # no same activity twice in a row (spans would merge)
        L = min(rng.uniform(lo, hi), total - t)
        if total - t - L < lo - 1e-9:  # remainder too short to be an activity: absorb it (this span may exceed hi)
            L = total - t
        spans.append((order.pop(0), t, L))
        t += L
    edge, pre, post = proto["edge_s"], proto["prompt_pre_s"], proto["prompt_post_s"]
    block = pre + post
    prompts, due = {}, proto["prompt_every_s"] / 2  # span index -> prompt time within span
    for k, (_, s, L) in enumerate(spans):
        first, last = edge + pre, L - edge - post  # prompt time range keeping the block clear of both edges
        if last < first:
            continue
        target = due + rng.uniform(-10, 10)
        if s + last >= target:  # the prompt that is due fits in this span
            p = min(max(target - s, first), last)
            prompts[k] = p
            due = s + p + proto["prompt_every_s"]
    if not prompts:
        k = max(range(len(spans)), key=lambda i: spans[i][2])
        L = spans[k][2]
        assert L >= 2 * edge + block, "session too short for a prompt"
        prompts[k] = L / 2
    pool = gestures[:]
    rng.shuffle(pool)
    nxt = itertools.cycle(pool)
    plan = []
    for k, (a, s, L) in enumerate(spans):
        lab = "FREE_" + a
        if k not in prompts:
            plan.append(_item(lab, "FREE", lab, L))
            continue
        g, p = next(nxt), prompts[k]
        for item in (_item(lab, "FREE", lab, p - pre),
                     _item("PROMPTED_" + g, "PROMPTED", g, block, prompt_at_s=pre),
                     _item(lab, "FREE", lab, L - p - post)):
            if item["duration_s"] > 1e-9:
                plan.append(item)
    return plan


def _unit(direction):
    x = ("RIGHT" in direction) - ("LEFT" in direction)
    y = ("BACKWARD" in direction) - ("FORWARD" in direction)  # screen y grows downward, FORWARD is up
    n = math.hypot(x, y)
    return x / n, y / n


def dot_plan(proto, gestures, rng, canvas_px=600):
    dist = proto["travel_frac"] * canvas_px
    trials = [(d, s) for _ in range(proto["repeats"]) for d in proto["directions"] for s in proto["speeds"]]
    rng.shuffle(trials)
    n_g = round(len(trials) * proto["gesture_share"]) if gestures else 0
    slowest = min(proto["speeds"].values())
    slow = [n for n, (_, s) in enumerate(trials) if proto["speeds"][s] == slowest]
    moves = rng.sample(slow, min(n_g // 2, len(slow)))  # move-type only on slow moves: a FAST move ends before the gesture
    holds = rng.sample([n for n in range(len(trials)) if n not in moves], n_g - len(moves))
    pool = gestures[:]
    rng.shuffle(pool)
    nxt = itertools.cycle(pool)
    O = (0.0, 0.0)
    plan = []
    for n, (d, s) in enumerate(trials):
        ux, uy = _unit(d)
        end = (ux * dist, uy * dist)
        speed = proto["speeds"][s]
        dur = dist / speed
        h0 = _item("DOT_HOLD", "DOT_HOLD", "DOT_HOLD", proto["hold_start_s"], from_xy=O, to_xy=O, speed_px_s=0)
        mv = _item(f"DOT_{d}_{s}", "DOT", f"DOT_{d}_{s}", dur, from_xy=O, to_xy=end, speed_px_s=speed)
        h1 = _item("DOT_HOLD", "DOT_HOLD", "DOT_HOLD", proto["hold_end_s"], from_xy=end, to_xy=end, speed_px_s=0)
        ret = _item("DOT_RETURN", "DOT_RETURN", "DOT_RETURN", dist / proto["return_px_s"], from_xy=end, to_xy=O,
                    speed_px_s=proto["return_px_s"])
        if n in holds:  # hold-type: gesture asked during the end hold, which gets 2 s more so the gesture fits
            g = next(nxt)
            h1.update(label="DOT_HOLD_" + g, gesture=g, prompt_at_s=0.2, duration_s=proto["hold_end_s"] + 2.0)
        elif n in moves:  # move-type: gesture asked early in the move
            g = next(nxt)
            mv.update(label=f"DOT_MOVE_{d}_{g}", gesture=g, prompt_at_s=min(0.3, dur / 4))
        plan += [h0, mv, h1, ret]
    return plan


def target_state(item, t):
    """(x, y, vx, vy) of the dot t seconds into the item, clamped to the item's span."""
    (x0, y0), (x1, y1), dur = item["from_xy"], item["to_xy"], item["duration_s"]
    if item["speed_px_s"] == 0 or dur <= 0:
        return (x0, y0, 0, 0)
    f = min(max(t / dur, 0.0), 1.0)
    return (x0 + (x1 - x0) * f, y0 + (y1 - y0) * f, (x1 - x0) / dur, (y1 - y0) / dur)
