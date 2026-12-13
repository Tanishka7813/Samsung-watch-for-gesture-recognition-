"""Collection Studio plan builders: pure functions that turn a protocol into BlockSession plan items.

Every item has label, kind, gesture, rep, duration_s. Prompted items add prompt_at_s (seconds from item start);
dot items add from_xy, to_xy, speed_px_s (px from the canvas centre, y < 0 is up = forearm FORWARD); an
oscillating dot item moves from_xy -> to_xy -> from_xy ... for its whole duration. An item with "banner" gets a
speed instruction on screen before it starts (not recorded).
"""
import itertools, math, os, re, sys, json

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from block_session import load_protocol, plan_blocks  # noqa: E402

MODES = ("REPS", "DOT", "FREE")  # the order of the screen and of a standard session
POSTURES = ("SITTING", "STANDING", "WALKING")
LABEL = re.compile(r"[A-Z0-9_]+")
DIRECTIONS = {"FORWARD", "BACKWARD", "RIGHT", "LEFT", "FORWARD_RIGHT", "FORWARD_LEFT", "BACKWARD_RIGHT", "BACKWARD_LEFT"}


def allowed(mode, posture):
    return mode == "FREE" or posture != "WALKING"


def standard_session(posture):
    return {"SITTING": [("REPS", {}), ("DOT", {}), ("FREE", {})],
            "STANDING": [("REPS", {}), ("FREE", {})],
            "WALKING": [("FREE", {})]}[posture]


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
        for g in p["gestures"] + spares:  # every gesture says what to do (and, when given, its intended action)
            assert g in p.get("instructions", {}), f"{path}: no instruction for {g}"
        assert len(set(p["gestures"] + spares)) == len(p["gestures"] + spares), f"{path}: a gesture is listed twice"
        q = load_protocol(path)
        q.setdefault("spares", [])
        q.setdefault("actions", {})
        return q
    if "activities" in p:
        for k in ("speeds", "speed_s", "banner_s", "prompt_pre_s", "prompt_post_s"):
            assert k in p, f"{path}: missing '{k}'"
        assert set(p["activities"]) <= set(POSTURES) and p["activities"], f"{path}: bad postures"
        assert p["speeds"] and p["speed_s"] > 0 and p["banner_s"] >= 0, f"{path}: bad values"
        _labels(path, p["speeds"])
        for acts in p["activities"].values():
            assert acts, f"{path}: empty activity list"
            _labels(path, acts)
        return p
    for k in ("directions", "speeds", "speed_s", "banner_s", "return_px_s", "travel_frac", "hold_start_s", "hold_end_s"):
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
            i["intro"] = True  # written instruction before the gesture's first rep
    return plan


def _item(label, kind, gesture, dur, **kw):
    return {"label": label, "kind": kind, "gesture": gesture, "rep": "", "duration_s": dur, **kw}


def free_plan(proto, posture, gestures, minutes, rng):
    """Every activity at each speed in order (SLOW, NORMAL, FAST), speed_s each: FREE_<ACTIVITY>_<SPEED>; then one
    prompted gesture block (PROMPTED_<GESTURE>) before the next activity. `minutes` is no longer used: the length is
    activities x speeds x speed_s (kept in the signature for callers)."""
    assert gestures, "free_plan needs at least one ticked gesture"
    acts = list(proto["activities"][posture])
    rng.shuffle(acts)
    pool = gestures[:]
    rng.shuffle(pool)
    nxt = itertools.cycle(pool)
    pre, post = proto["prompt_pre_s"], proto["prompt_post_s"]
    plan = []
    for a in acts:
        for sp in proto["speeds"]:
            lab = f"FREE_{a}_{sp}"
            plan.append(_item(lab, "FREE", lab, proto["speed_s"], activity=a, speed=sp, banner=sp))
        g = next(nxt)  # its own block: the 10 s speed blocks stay whole and unmixed
        plan.append(_item("PROMPTED_" + g, "PROMPTED", g, pre + post, prompt_at_s=pre, activity=a))
    return plan


def _unit(direction):
    x = ("RIGHT" in direction) - ("LEFT" in direction)
    y = ("BACKWARD" in direction) - ("FORWARD" in direction)  # screen y grows downward, FORWARD is up
    n = math.hypot(x, y)
    return x / n, y / n


def dot_plan(proto, gestures, rng, canvas_px=600):
    """Per direction: a centre hold, then speed_s of the dot moving out and back at each speed in order
    (DOT_<DIR>_SLOW, _NORMAL, _FAST). A share of the directions add a gesture trial: a hold-type (DOT_HOLD_<G> at the
    centre) or a move-type one (one SLOW outward move with the gesture asked early, DOT_MOVE_<DIR>_<G>, then a return)."""
    dist = proto["travel_frac"] * canvas_px
    dirs = [d for _ in range(proto["repeats"]) for d in proto["directions"]]
    rng.shuffle(dirs)
    n_g = round(len(dirs) * len(proto["speeds"]) * proto["gesture_share"] / 1.5) if gestures else 0  # 4 of 8 directions
    picked = rng.sample(range(len(dirs)), min(n_g, len(dirs)))
    moves, holds = set(picked[:len(picked) // 2]), set(picked[len(picked) // 2:])
    pool = gestures[:]
    rng.shuffle(pool)
    nxt = itertools.cycle(pool)
    O = (0.0, 0.0)
    slowest = min(proto["speeds"].values())
    plan = []
    for n, d in enumerate(dirs):
        ux, uy = _unit(d)
        end = (ux * dist, uy * dist)
        plan.append(_item("DOT_HOLD", "DOT_HOLD", "DOT_HOLD", proto["hold_start_s"], from_xy=O, to_xy=O, speed_px_s=0))
        for sp, v in proto["speeds"].items():
            lab = f"DOT_{d}_{sp}"
            plan.append(_item(lab, "DOT", lab, proto["speed_s"], from_xy=O, to_xy=end, speed_px_s=v, oscillate=True,
                              speed=sp, banner=sp))
        if n in holds:  # gesture asked while the hand is still
            g = next(nxt)
            plan.append(_item("DOT_HOLD_" + g, "DOT_HOLD", g, proto["hold_end_s"] + 2.0, from_xy=O, to_xy=O,
                              speed_px_s=0, prompt_at_s=0.2))
        elif n in moves:  # gesture asked early in a slow move
            g, dur = next(nxt), dist / slowest
            plan += [_item(f"DOT_MOVE_{d}_{g}", "DOT", g, dur, from_xy=O, to_xy=end, speed_px_s=slowest,
                           prompt_at_s=min(0.3, dur / 4)),
                     _item("DOT_RETURN", "DOT_RETURN", "DOT_RETURN", dist / proto["return_px_s"], from_xy=end, to_xy=O,
                           speed_px_s=proto["return_px_s"])]
    return plan


def target_state(item, t):
    """(x, y, vx, vy) of the dot t seconds into the item, clamped to the item's span."""
    (x0, y0), (x1, y1), dur = item["from_xy"], item["to_xy"], item["duration_s"]
    if item["speed_px_s"] == 0 or dur <= 0:
        return (x0, y0, 0, 0)
    if item.get("oscillate"):  # out and back at constant speed, starting at from_xy
        dist = math.hypot(x1 - x0, y1 - y0)
        ux, uy = (x1 - x0) / dist, (y1 - y0) / dist
        p = (min(max(t, 0.0), dur) * item["speed_px_s"]) % (2 * dist)
        out = p <= dist
        r = p if out else 2 * dist - p
        v = item["speed_px_s"] * (1 if out else -1)
        return (x0 + ux * r, y0 + uy * r, ux * v, uy * v)
    f = min(max(t / dur, 0.0), 1.0)
    return (x0 + (x1 - x0) * f, y0 + (y1 - y0) * f, (x1 - x0) / dur, (y1 - y0) / dur)
