"""Turn a short phone video of a gesture into demos/<LABEL>.gif (played by hand_demo.frames).

  python tools/make_demo_gif.py my_clip.mp4 DOUBLE_PINCH [--width 320] [--fps 25] [--max-s 3]
"""
import argparse, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hand_demo import FPS  # noqa: E402  the Studio steps through GIF frames at this rate

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def make_gif(src, label, width=320, fps=FPS, max_s=3.0, out_dir=os.path.join(REPO, "demos")):
    if not re.fullmatch(r"[A-Z0-9_]+", label):
        raise ValueError(f"label must be UPPER_CASE [A-Z0-9_]+, got {label!r}")
    import imageio.v3 as iio
    from PIL import Image
    src_fps = iio.immeta(src).get("fps") or fps
    frames = iio.imread(src)  # shortcut: whole clip in memory, fine for ~2 s phone clips
    n = min(int(max_s * fps), int(len(frames) / src_fps * fps))
    picks = [frames[min(int(i * src_fps / fps), len(frames) - 1)] for i in range(max(n, 1))]
    imgs = []
    for f in picks:
        im = Image.fromarray(f)
        imgs.append(im.resize((width, round(im.height * width / im.width)), Image.LANCZOS))
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{label}.gif")
    imgs[0].save(out, save_all=True, append_images=imgs[1:], duration=round(1000 / fps), loop=0)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("video"), ap.add_argument("label")
    ap.add_argument("--width", type=int, default=320)
    ap.add_argument("--fps", type=int, default=FPS)
    ap.add_argument("--max-s", type=float, default=3.0)
    a = ap.parse_args()
    print(make_gif(a.video, a.label, a.width, a.fps, a.max_s))
