# Gesture protocol

The watch is worn on the wrist chosen at session setup, and that hand performs the gestures. Labels are assigned automatically by `tools/collect.py`.

| Label | Prompt | Definition shown to participants |
|---|---|---|
| `right` | RIGHT | Move your whole forearm and hand to the right, wrist straight, then stop |
| `left` | LEFT | same, to the left |
| `up` | UP | same, upward |
| `down` | DOWN | same, downward |
| `up_right` / `up_left` / `down_right` / `down_left` | UP-RIGHT … | same, diagonally |
| `double_tap` | DOUBLE-TAP | Tap the thumb against the index and middle fingers twice, quickly |
| `none` | NONE | Keep your hand relaxed and still: no gesture |

## Decision: directional gestures move the whole forearm (2026-12-10)

For the directional gestures, the **whole forearm and hand move together with the wrist kept straight**. This is a translation, not a wrist bend.

The watch sits on the forearm, so this movement gives it a strong, clean signal.

The demonstrations show exactly this:
- the forearm, watch and hand glide together
- the fingers do not move

## Sequence for every repetition

1. **Gesture name** and rep number.
2. **Demonstration**, played once and about 2.2 s long. Only the hand animation is shown, with no arrows or symbols.
3. **3, 2, 1** countdown with beeps. It starts only after the demonstration has finished.
4. **GO!**, followed by the recording window: 2 s by default, and 3 s for `none`. Only the samples inside this window are labelled.
5. **Quality check** on the rep. If it fails, the rep is re-queued.
6. **Next repetition.** Each round shuffles the gestures.

These steps also apply to redone and re-queued reps.

## Demonstrations (`tools/hand_demo.py`)

The demonstration is a drawn 3D hand model rendered with PIL. It uses no external images. It includes:
- the forearm, with the watch on the wrist (round face and bezel)
- the palm
- four fingers with 3 joints and nails each
- the thumb

**Camera.** The camera is the participant's own view of the back of their raised hand, turned slightly toward the thumb side so the thumb contact in DOUBLE-TAP is visible. It is the same for every gesture. Screen right and up match the participant's right and up.

**Hand shown.** The hand matches the wrist chosen at setup; the left hand is a mirror image of the right.

| Gesture | Animation |
|---|---|
| directional (8) | Hold 0.5 s, glide 1.0 s, hold. A pale "ghost" hand stays at the start position. Fingers are static. |
| `double_tap` | The hand stays in place. The index and middle fingers curl and the thumb meets their tips, twice. |
| `none` | A relaxed, motionless hand. |

**Automated checks.** `hand_demo.py --selftest` checks that:
- every directional demo moves in its labelled screen direction, for both hands
- the fingers never move in a directional demo
- the thumb touches the index and middle fingertips exactly twice in DOUBLE-TAP
- `none` never moves

**Real clips.** You can replace any animation with a real clip: put `demos/<label>.gif` in the repository root, and the collector plays it instead.

![All demonstrations (final frame)](img/demo_sheet.png)
![The collector during a demonstration](img/collector_demo.png)
