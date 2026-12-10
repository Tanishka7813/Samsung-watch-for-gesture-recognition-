"""Animated hand demonstrations for the data collector (no external assets).

A small 3D hand model is drawn with PIL: forearm, the watch on the wrist, palm, four 3-joint fingers with
nails and a thumb. It is viewed from the participant's own point of view, looking at the back of their
raised hand, slightly from the thumb side, so the thumb-to-fingers contact of DOUBLE-TAP is visible.
Screen right/up = the participant's right/up.

    frames(label, hand="left"|"right") -> list of PIL images (played once by collect.py)
    .venv\\Scripts\\python tools\\hand_demo.py --preview docs/img     # GIF per gesture + contact sheet
    .venv\\Scripts\\python tools\\hand_demo.py --selftest              # motion/finger accuracy checks

If demos/<label>.gif exists (e.g. a real recorded clip), collect.py plays that instead.
"""
import math, os, sys

from PIL import Image, ImageDraw

W, H = 520, 430          # output size
SS = 2                   # supersampling for antialiasing
FPS = 25
YAW = math.radians(35)   # camera turned toward the thumb side
MOVE = 110               # model units the hand travels in a directional demo
SCALE = 0.64

SKIN = (226, 178, 142)
SKIN_DARK = (196, 146, 112)
OUTLINE = (128, 86, 62)
NAIL = (244, 214, 200)
GHOST = (236, 228, 222)
BG = (250, 250, 248)

# Right hand, dorsal view, fingers up, thumb on the left (x right, y up, z toward viewer).
FINGERS = {  # base (x, y), abduction (rad, + = toward little finger side), segment lengths, width
    "index": ((-50, 92), -0.10, (50, 30, 22), 30),
    "middle": ((-14, 100), -0.02, (55, 34, 24), 31),
    "ring": ((22, 96), 0.06, (51, 31, 22), 29),
    "little": ((54, 82), 0.16, (40, 24, 19), 25),
}
THUMB_BASE, THUMB_DIR, THUMB_LEN, THUMB_W = (-56, -40, 0), (-0.72, 0.69, 0.0), (46, 32, 26), 34
PALM = [(-66, -86), (-80, -40), (-84, 30), (-72, 90), (-30, 104), (20, 102), (66, 90), (80, 40), (78, -30), (62, -88)]
RELAXED = (0.18, 0.22, 0.12)       # finger joint flexion (rad), slightly curled like a resting hand
PINCH = (0.95, 0.95, 0.55)         # index+middle flexion at the moment of contact

DIRECTIONS = {"right": (1, 0), "left": (-1, 0), "up": (0, 1), "down": (0, -1),
              "up_right": (1, 1), "up_left": (-1, 1), "down_right": (1, -1), "down_left": (-1, -1)}
# Forward = away from the participant's body, backward = toward it (ux, uz with +z toward the viewer).
# Drawn as the hand moving away from / toward the camera: it shrinks / grows with perspective.
DEPTH = {"forward": (0, -1), "backward": (0, 1), "forward_right": (1, -1), "forward_left": (-1, -1),
         "backward_right": (1, 1), "backward_left": (-1, 1)}
FOCAL = 500  # perspective distance for depth motion (model units)
ALIASES = {"rest": "none"}


def demo_label(label):
    """Map a protocol label (e.g. 'FORWARD_RIGHT', 'REST') to a demo, or None if there is no demo for it."""
    k = ALIASES.get(label.lower(), label.lower())
    return k if k in DIRECTIONS or k in DEPTH or k in ("double_tap", "none") else None


def smooth(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


# --- animation timelines: pose at time t -------------------------------------------------------
def duration(label):
    return {"double_tap": 2.2, "none": 2.0}.get(label, 2.2)


def pose(label, t):
    """offset (dx, dy) in model units, index/middle flexion 0..1 toward PINCH, thumb pinch 0..1."""
    p = {"dx": 0.0, "dy": 0.0, "dz": 0.0, "pinch": 0.0}
    if label in DEPTH:
        ux, uz = DEPTH[label]
        n = math.hypot(ux, uz)
        k = smooth((t - 0.5) / 1.0) * MOVE
        p["dx"], p["dz"] = ux / n * k, uz / n * k
    elif label in DIRECTIONS:
        ux, uy = DIRECTIONS[label]
        n = math.hypot(ux, uy)
        k = smooth((t - 0.5) / 1.0) * MOVE  # 0.5 s still, 1.0 s glide, then hold
        p["dx"], p["dy"] = ux / n * k, uy / n * k
    elif label == "double_tap":
        for start in (0.5, 1.05):  # two taps: 0.22 s close, 0.25 s open
            if start <= t < start + 0.22:
                p["pinch"] = smooth((t - start) / 0.22)
            elif start + 0.22 <= t < start + 0.47:
                p["pinch"] = 1 - smooth((t - start - 0.22) / 0.25)
    return p


# --- 3D model -----------------------------------------------------------------------------------
def finger_chain(base, abd, lens, flex):
    pts = [(base[0], base[1], 0.0)]
    phi = 0.0
    for L, f in zip(lens, flex):
        phi += f
        x, y, z = pts[-1]
        pts.append((x + L * math.sin(abd) * math.cos(phi), y + L * math.cos(abd) * math.cos(phi), z - L * math.sin(phi)))
    return pts


def model(p):
    """Returns parts in model space: dict name -> list of 3D points."""
    parts = {}
    for name, (base, abd, lens, _) in FINGERS.items():
        if name in ("index", "middle"):
            flex = tuple(r + (q - r) * p["pinch"] for r, q in zip(RELAXED, PINCH))
        else:
            flex = RELAXED
        parts[name] = finger_chain(base, abd, lens, flex)
    # thumb: relaxed chain, bent toward the index/middle tip midpoint by `pinch`
    b = THUMB_BASE
    relaxed = [b]
    for L, bend in zip(THUMB_LEN, (0.0, 0.15, 0.15)):
        x, y, z = relaxed[-1]
        a = math.atan2(THUMB_DIR[1], THUMB_DIR[0]) - bend * len(relaxed)
        relaxed.append((x + L * math.cos(a), y + L * math.sin(a), z - L * 0.25))
    ti, tm = parts["index"][-1], parts["middle"][-1]
    target = ((ti[0] + tm[0]) / 2 - 8, (ti[1] + tm[1]) / 2 - 6, (ti[2] + tm[2]) / 2 + 4)
    tip = tuple(r + (g - r) * p["pinch"] for r, g in zip(relaxed[-1], target))
    ctrl = tuple(b[i] + (relaxed[1][i] - b[i]) * 1.6 for i in range(3))  # keep the thumb's natural arc
    chain = []
    for rel, s in zip(relaxed, (0.0, 0.38, 0.7, 1.0)):
        bez = tuple((1 - s) ** 2 * b[i] + 2 * (1 - s) * s * ctrl[i] + s * s * tip[i] for i in range(3))
        chain.append(tuple(rel[i] + (bez[i] - rel[i]) * p["pinch"] for i in range(3)))
    parts["thumb"] = chain
    parts["palm"] = [(x, y, 0.0) for x, y in PALM]
    return parts


def project(pt, p, mirror):
    """Camera yaw toward the thumb side, then translate; returns (sx, sy, depth) in output pixels."""
    x, y, z = pt
    xr = x * math.cos(YAW) + z * math.sin(YAW)
    zr = -x * math.sin(YAW) + z * math.cos(YAW)
    if mirror:  # left hand = mirror image of the right hand; the movement itself is not mirrored
        xr = -xr
    xr += p["dx"]
    yr = y + p["dy"]
    k = FOCAL / (FOCAL - p.get("dz", 0.0))  # perspective: nearer (toward the participant) = larger
    return (W / 2 + xr * SCALE * k, H * 0.52 - yr * SCALE * k, zr + p.get("dz", 0.0))


def shade(c, depth):
    k = max(0.78, min(1.0, 1.0 + depth / 400))
    return tuple(int(v * k) for v in c)


# --- drawing ------------------------------------------------------------------------------------------
def draw_hand(img, p, hand, ghost=False):
    d = ImageDraw.Draw(img)
    mirror = hand == "left"
    s = SS * SCALE
    pr = lambda q: project(q, p, mirror)
    S = lambda xy: (xy[0] * SS, xy[1] * SS)
    col = (lambda c, z: GHOST) if ghost else shade
    out = None if ghost else OUTLINE
    items = []  # (depth, draw fn)

    # forearm + watch (z = 0 plane, behind the palm)
    arm = [pr((x, y, 0)) for x, y in ((-64, -84), (-76, -600), (76, -600), (60, -86))]
    items.append((-60, lambda: d.polygon([S(a[:2]) for a in arm], fill=col(SKIN_DARK, -20), outline=out)))
    band = [pr((x, y, 4)) for x, y in ((-70, -112), (-72, -176), (72, -176), (68, -112))]
    face = pr((0, -144, 14))
    def watch():
        d.polygon([S(a[:2]) for a in band], fill=GHOST if ghost else (40, 42, 46))
        r = 52 * s
        cx, cy = S(face[:2])
        d.ellipse([cx - r, cy - r * 1.0, cx + r, cy + r], fill=GHOST if ghost else (120, 122, 128), outline=out)  # bezel
        r2 = 42 * s
        d.ellipse([cx - r2, cy - r2, cx + r2, cy + r2], fill=GHOST if ghost else (18, 20, 24))
        if not ghost:
            d.ellipse([cx - 4 * s, cy - 4 * s, cx + 4 * s, cy + 4 * s], fill=(90, 180, 255))
    items.append((-30, watch))

    parts = model(p)
    palm = [pr(q) for q in parts["palm"]]
    items.append((0, lambda: d.polygon([S(a[:2]) for a in palm], fill=col(SKIN, 0), outline=out, width=2 * SS)))

    widths = {k: v[3] for k, v in FINGERS.items()}
    widths["thumb"] = THUMB_W
    for name in ("index", "middle", "ring", "little", "thumb"):
        chain = [pr(q) for q in parts[name]]
        for i in range(len(chain) - 1):
            a, b = chain[i], chain[i + 1]
            w = widths[name] * (1 - 0.09 * i) * s
            z = (a[2] + b[2]) / 2 + (0.5 if name == "thumb" else 0) + i * 0.01
            def seg(a=a, b=b, w=w, z=z, last=(i == len(chain) - 2), chain=chain):
                ax, ay = S(a[:2]); bx, by = S(b[:2])
                if out:
                    d.line([ax, ay, bx, by], fill=out, width=int(w + 4 * SS))
                    for cx, cy in ((ax, ay), (bx, by)):
                        r = (w + 4 * SS) / 2
                        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=out)
                c = col(SKIN, z)
                d.line([ax, ay, bx, by], fill=c, width=int(w))
                for cx, cy in ((ax, ay), (bx, by)):
                    d.ellipse([cx - w / 2, cy - w / 2, cx + w / 2, cy + w / 2], fill=c)
                if last and not ghost:  # nail on the back of the last segment, foreshortened when curled
                    seg_len = math.hypot(bx - ax, by - ay)
                    if seg_len > 8 * SS:
                        ux, uy = (bx - ax) / seg_len, (by - ay) / seg_len
                        nx, ny = bx - ux * w * 0.35, by - uy * w * 0.35
                        rw, rh = w * 0.3, min(w * 0.42, seg_len * 0.45)
                        d.ellipse([nx - rw, ny - rh, nx + rw, ny + rh], fill=NAIL, outline=shade(OUTLINE, 60))
            items.append((z + 1, seg))

    for _, fn in sorted(items, key=lambda it: it[0]):
        fn()


def render(label, t, hand="left", ghost_start=True):
    img = Image.new("RGB", (W * SS, H * SS), BG)
    p = pose(label, t)
    if ghost_start and (label in DIRECTIONS or label in DEPTH) and (p["dx"] or p["dy"] or p["dz"]):
        draw_hand(img, pose(label, 0.0), hand, ghost=True)
    draw_hand(img, p, hand)
    return img.resize((W, H), Image.LANCZOS)


def clip_path(label):
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "demos", f"{label}.gif")


def frames(label, hand="left"):
    """All frames of the demonstration, played once. Uses demos/<label>.gif if present."""
    path = clip_path(label)
    if os.path.exists(path):
        from PIL import ImageSequence
        clip = Image.open(path)
        return [f.convert("RGB").resize((W, H)) for f in ImageSequence.Iterator(clip)]
    n = int(duration(label) * FPS)
    return [render(label, i / FPS, hand) for i in range(n + 1)]


# --- checks + preview -------------------------------------------------------------------------------
def selftest():
    from collect import LABELS  # the demo must cover every label the collector records
    missing = [l for l in LABELS if l not in DIRECTIONS and l not in ("double_tap", "none")]
    assert not missing, missing
    for hand in ("left", "right"):
        for label, (ux, uy) in DIRECTIONS.items():
            p0, p1 = pose(label, 0), pose(label, duration(label))
            dx, dy = p1["dx"] - p0["dx"], p1["dy"] - p0["dy"]
            assert (dx > 0) == (ux > 0) and (dx < 0) == (ux < 0) and (dy > 0) == (uy > 0) and (dy < 0) == (uy < 0), label
            assert abs(math.hypot(dx, dy) - MOVE) < 1e-6, label
            # wrist-only gesture: fingers must not move relative to the hand
            for t in (0.3, 0.9, 1.6):
                assert model(pose(label, t)) == model(pose(label, 0)), f"{label}: fingers moved"
            # on screen the drawn hand really goes that way (mirroring for the left hand keeps screen direction)
            a = project((0, 0, 0), p0, hand == "left"); b = project((0, 0, 0), p1, hand == "left")
            sx, sy = b[0] - a[0], -(b[1] - a[1])
            assert (sx > 0) == (ux > 0) and (sx < 0) == (ux < 0) and (sy > 0) == (uy > 0) and (sy < 0) == (uy < 0), (label, hand)
    # depth gestures: forward shrinks (away), backward grows (toward), sideways part goes the right way
    for hand in ("left", "right"):
        for label, (ux, uz) in DEPTH.items():
            p0, p1 = pose(label, 0), pose(label, duration(label))
            a, b = project((0, 100, 0), p0, hand == "left"), project((0, 100, 0), p1, hand == "left")
            size0 = abs(project((0, 100, 0), p0, False)[1] - project((0, -80, 0), p0, False)[1])
            size1 = abs(project((0, 100, 0), p1, False)[1] - project((0, -80, 0), p1, False)[1])
            assert (size1 < size0) == (uz < 0) and (size1 > size0) == (uz > 0), (label, size0, size1)
            mid = (project((0, 0, 0), p1, hand == "left")[0] - project((0, 0, 0), p0, hand == "left")[0])
            assert (mid > 0) == (ux > 0) and (mid < 0) == (ux < 0), (label, hand, mid)
            assert model(pose(label, 1.0)) == model(pose(label, 0)), f"{label}: fingers moved"
    assert demo_label("FORWARD_RIGHT") == "forward_right" and demo_label("REST") == "none"
    assert demo_label("DOUBLE_TAP") == "double_tap" and demo_label("JUMP") is None
    # double tap: thumb tip meets index+middle tips exactly twice, no translation
    contacts, touching = 0, False
    for i in range(int(duration("double_tap") * 200) + 1):
        t = i / 200
        p = pose("double_tap", t)
        assert p["dx"] == p["dy"] == 0
        m = model(p)
        mid = [(m["index"][-1][k] + m["middle"][-1][k]) / 2 for k in range(3)]
        dist = math.dist(m["thumb"][-1], mid)
        now = dist < 12
        contacts += now and not touching
        touching = now
    assert contacts == 2, contacts
    assert math.dist(model(pose("double_tap", 0))["thumb"][-1], mid) > 40  # clearly open at rest
    # none: nothing moves
    assert all(pose("none", t) == pose("none", 0) for t in (0.5, 1.0, 1.9))
    for label in list(DIRECTIONS) + list(DEPTH) + ["double_tap", "none"]:
        render(label, duration(label) / 2, "right")
    print("hand_demo selftest OK")


def preview(out_dir):
    os.makedirs(out_dir, exist_ok=True)
    labels = list(DIRECTIONS) + list(DEPTH) + ["double_tap", "none"]
    thumbs = []
    for label in labels:
        fr = frames(label, "left")
        fr[0].save(os.path.join(out_dir, f"demo_{label}.gif"), save_all=True, append_images=fr[1::2],
                   duration=int(2000 / FPS), loop=0)
        key = fr[int(len(fr) * (0.36 if label == "double_tap" else 0.99))]
        thumbs.append((label, key))
    sheet = Image.new("RGB", (W // 2 * 5, (H // 2 + 24) * ((len(thumbs) + 4) // 5)), (255, 255, 255))
    d = ImageDraw.Draw(sheet)
    for i, (label, im) in enumerate(thumbs):
        x, y = (i % 5) * W // 2, (i // 5) * (H // 2 + 24)
        sheet.paste(im.resize((W // 2, H // 2)), (x, y + 24))
        d.text((x + 8, y + 6), label.upper().replace("_", "-"), fill=(0, 0, 0))
    sheet.save(os.path.join(out_dir, "demo_sheet.png"))
    print("wrote", out_dir)


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    if "--selftest" in sys.argv:
        selftest()
    elif "--preview" in sys.argv:
        preview(sys.argv[sys.argv.index("--preview") + 1])
