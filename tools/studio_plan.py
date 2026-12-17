"""Collection Studio plan builders: pure functions that turn a protocol into BlockSession plan items.

Every item has label, kind, gesture, rep, duration_s. Prompted items add prompt_at_s (seconds from item start);
dot items add to_xy, where the dot sits for the whole item (px from the canvas centre, y < 0 is up = forearm
FORWARD). An item with "banner" gets a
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
    for k in ("directions", "repeats", "hold_s", "move_s", "return_s", "travel_frac"):
        assert k in p, f"{path}: missing '{k}'"
    assert set(p["directions"]) <= DIRECTIONS and p["directions"], f"{path}: unknown direction"
    assert p["repeats"] > 0 and 0 < p["travel_frac"] <= 0.5, f"{path}: bad values"
    assert all(p[k] > 0 for k in ("hold_s", "move_s", "return_s")), f"{path}: bad durations"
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


def dot_plan(proto, rng, canvas_px=600):
    """`repeats` takes of every direction, shuffled. A take is: still at the centre, then the dot sits in the direction
    (DOT_<DIR>: the forearm moves there at any pace), then it sits at the centre again (the way back, labelled apart)."""
    dist = proto["travel_frac"] * canvas_px
    dirs = proto["directions"] * proto["repeats"]
    rng.shuffle(dirs)
    O = (0.0, 0.0)
    plan = []
    for d in dirs:
        ux, uy = _unit(d)
        plan += [_item("DOT_HOLD", "DOT_HOLD", "DOT_HOLD", proto["hold_s"], to_xy=O),
                 _item("DOT_" + d, "DOT", "DOT_" + d, proto["move_s"], to_xy=(ux * dist, uy * dist)),
                 _item("DOT_RETURN", "DOT_RETURN", "DOT_RETURN", proto["return_s"], to_xy=O)]
    return plan
