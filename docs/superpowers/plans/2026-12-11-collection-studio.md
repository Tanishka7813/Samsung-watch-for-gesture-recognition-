# Collection Studio (phase A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** One new Windows window, `tools/studio.py`, that records labelled multi-person watch data in three modes (gesture reps, free activity, dot following) and three postures, into the existing dataset layout.

**Architecture:**
- Pure plan builders (`tools/studio_plan.py`) turn protocol JSON into a list of timed, labelled intervals.
- `StudioSession` subclasses the existing `BlockSession` without changing it. It replaces `.plan` and adds a target log and a live-dot feed.
- A Tk GUI walks the plan. Segmentation, manifests and `combined_labelled.csv` come from the existing `segment_session` / `rebuild_combined`, unchanged.

**Tech Stack:**
- Python 3.12 with Tk + PIL (already used) and numpy.
- `imageio` + `imageio-ffmpeg` (new) for video → GIF only.
- `unittest`.

**Spec:** `docs/superpowers/specs/2026-12-11-gesture-studio-design.md`

## Global Constraints

- Do NOT edit `tools/block_session.py`, `tools/collect.py`, `tools/hand_demo.py`, `tools/receiver.py`, `tools/fake_watch.py` or anything under `app/`. Import them only.
- No names stored. Participants are `P\d{3}`, registered through `collect.register_participant(root, pid, meta)`.
- Labels are UPPER_CASE `[A-Z0-9_]+`.
- Never move the OS cursor.
- Sessions are never overwritten (`new_session_dir` already guarantees this).
- Gesture labels: `DOUBLE_PINCH`, `FLICK_UP`, `FLICK_DOWN`, `DOUBLE_ROTATION`, `REST`.
- Spare labels, unticked by default: `SINGLE_PINCH`, `FIST_CLENCH`, `FLICK_LEFT`, `FLICK_RIGHT`, `DOUBLE_TAP`.
- Reps: 15 per gesture, `rep_s` 2.5, `reset_s` 2.0, `rest_s` 3.0, countdown 3. A rep is redone if it got under 80% of the expected samples (the existing `needs_retry` / `retry_last_rep`).
- Free activity: 5 min default, range 2–15 min. Activities last 30–60 s. A prompt comes about once per 60 s, never within 10 s of an activity's start or end. The PROMPTED block runs from 0.5 s before the prompt to 3.5 s after it (4.0 s in total). The prompt is shown for 3 s with a beep.
- Dot following:
  - 8 directions × SLOW 80 px/s / FAST 250 px/s.
  - Centre hold 2.0 s, end hold 1.5 s, slow return.
  - 1 trial in 4 is a gesture trial, and it replaces a normal trial.
  - Labels: `DOT_HOLD`, `DOT_<DIR>_<SLOW|FAST>`, `DOT_RETURN`, `DOT_HOLD_<G>`, `DOT_MOVE_<DIR>_<G>`. `<DIR>` is FORWARD, BACKWARD, RIGHT, LEFT, FORWARD_RIGHT, FORWARD_LEFT, BACKWARD_RIGHT or BACKWARD_LEFT. FORWARD is up on screen.
- Kinds: ACTIVE, RESET, FREE, PROMPTED, DOT, DOT_HOLD, DOT_RETURN.
- Postures: SITTING, STANDING, WALKING. WALKING allows the FREE mode only.
- Standard session presets:
  - SITTING: reps → free → dot.
  - STANDING: reps → free.
  - WALKING: free for 3 min.
- Every prompt is written with `mark("prompt", "prompt", block_id, label)`.
- Metadata extras: `studio_version`, `mode`, `posture`, `gestures_ticked`, `live_dot_shown`, `demo_clips`. They are passed through BlockSession's `meta` and `close(extra=...)`.
- Tests run with: `set OPENBLAS_NUM_THREADS=1` then `.venv\Scripts\python -m unittest tests.test_studio -v`.
- Commit as `Tanishka7813 <tjaiswal028@gmail.com>`. Never push. Never commit `data/`.

## Review Focus

1. **The watch stops streaming mid-session (Wi-Fi drop).** Expected: reps re-queue as today. FREE and DOT blocks are recorded and marked WARN or FAIL by `segment_session`, and the session never crashes. Test: Task 4 selftest, pause the fake watch for 1 s inside a FREE block, and assert that the session completes and that block's quality is not OK.
2. **End early in the middle of a block.** Expected: the open block is closed with `completed=False`, the segmentation still runs, and the metadata shows `ended_early`. Test: Task 4 selftest, `end_early` halfway through the dot plan.
3. **Very short free sessions (2 min) or a single ticked gesture.** Expected: the plan is still valid, with at least one PROMPTED block and no overlap. Test: Task 1, `test_free_plan_minimum`.
4. **A participant with no calibration profile turns on the live dot.** Expected: the toggle is disabled and shows "Calibrate this participant first", with no exception. Test: Task 3, `test_livedot_requires_profile`.
5. **The walking guard is bypassed by the preset or the command line.** Expected: `allowed()` rejects it everywhere. Test: Task 1, `test_walking_only_free`.

---

### Task 1: Plan builders and protocol files

**Files:**
- Create: `tools/studio_plan.py`, `protocols/studio_gestures.json`, `protocols/studio_free.json`, `protocols/studio_dot.json`
- Test: `tests/test_studio.py`

**Interfaces:**
- Consumes: `block_session.load_protocol(path) -> dict` and `block_session.plan_blocks(p) -> list[dict]`, both unchanged.
- Produces:
  - `MODES = ("REPS", "FREE", "DOT")` and `POSTURES = ("SITTING", "STANDING", "WALKING")`.
  - `allowed(mode: str, posture: str) -> bool`
  - `standard_session(posture: str) -> list[tuple[str, dict]]`. Each tuple is `(mode, overrides)`, for example `("FREE", {"minutes": 3})` for WALKING.
  - `load_studio(path: str) -> dict`. Validates the keys, checks labels against `[A-Z0-9_]+` and fills defaults.
  - `reps_plan(proto: dict, gestures: list[str]) -> list[dict]`. Delegates to `plan_blocks({**proto, "mode": "reps", "sequence": gestures})`, then adds `"demo": True` to rep 1 of each gesture.
  - `free_plan(proto: dict, posture: str, gestures: list[str], minutes: float, rng: random.Random) -> list[dict]`
  - `dot_plan(proto: dict, gestures: list[str], rng: random.Random, canvas_px: int = 600) -> list[dict]`
  - `target_state(item: dict, t: float) -> tuple[float, float, float, float]`. Returns `(x, y, vx, vy)` in px, measured from the canvas centre.
  - Every plan item has the BlockSession keys `label, kind, gesture, rep, duration_s`. Prompted items add `prompt_at_s`. Dot items add `from_xy, to_xy, speed_px_s`.

Protocol files:
- `studio_gestures.json`: the reps keys as in `reps_default.json`, plus `"gestures"`, `"spares"`, `"instructions"` (one line each, copied from the spec's §6.2 table) and `"display"`.
- `studio_free.json`: `{"minutes": 5, "activity_s": [30, 60], "prompt_every_s": 60, "edge_s": 10, "prompt_pre_s": 0.5, "prompt_post_s": 3.5, "activities": {"SITTING": [...], "STANDING": [...], "WALKING": [...]}}`. The activity names are UPPER_CASE versions of the spec §6.3 lists, for example `TYPING`, `MOUSE`, `DRINKING`, `TALKING`, `SCRATCHING`, `CHECK_WATCH`, `PHONE`, `POINTING`, `POCKETS`, `WALK`, `WALK_CHECK_WATCH`, `CARRY`.
- `studio_dot.json`: `{"directions": [8 names], "speeds": {"SLOW": 80, "FAST": 250}, "return_px_s": 80, "travel_frac": 0.4, "hold_start_s": 2.0, "hold_end_s": 1.5, "repeats": 1, "gesture_share": 0.25}`.

- [ ] **Step 1: Write the failing tests** in `tests/test_studio.py`, class `StudioPlanTests`. Use `rng = random.Random(1)` throughout.
  - `test_walking_only_free`:
    - `allowed("FREE","WALKING")` is True.
    - `allowed("REPS","WALKING")` and `allowed("DOT","WALKING")` are False.
    - Every mode is allowed for SITTING.
    - The WALKING preset is `[("FREE", {"minutes": 3})]`.
  - `test_reps_plan`: with gestures `["DOUBLE_PINCH","REST"]`:
    - The plan has 15 ACTIVE + 15 RESET items for DOUBLE_PINCH and 15 ACTIVE items for REST.
    - REST has `duration_s` 3.0. The others have 2.5 / 2.0.
    - Only rep 1 of each gesture has `demo` True.
  - `test_free_plan_no_overlap_and_prompts`: 5 min, SITTING, 4 gestures.
    - `sum(duration_s) == 300 ± 0.01`.
    - Kinds are only FREE or PROMPTED. Every PROMPTED item has `duration_s == 4.0` and `prompt_at_s == 0.5`, and its label is `PROMPTED_<G>` with G among the ticked gestures.
    - FREE labels start with `FREE_`, and the activity part is in the SITTING list.
    - There are between 3 and 6 PROMPTED items.
    - No PROMPTED item starts within 10 s of its activity's start or end. Check this by rebuilding the activity spans from consecutive same-label FREE items plus the PROMPTED items between them.
  - `test_free_plan_minimum`: 2 min with 1 gesture gives at least 1 PROMPTED item, and the total is 120 s.
  - `test_dot_plan`: 8 directions × 2 speeds = 16 trials.
    - Each trial is the sequence DOT_HOLD (2.0) → move → DOT_HOLD (1.5) → DOT_RETURN.
    - A move's `duration_s == distance / speed_px_s` to within 1e-6.
    - About a quarter of trials are gesture trials: 4 here, given the fixed rng.
    - A gesture trial's hold or move label ends with `_<G>`, has `gesture == G` and has `prompt_at_s` set.
    - FORWARD's `to_xy` has y < 0 (up), and RIGHT's has x > 0.
  - `test_target_state`:
    - For a RIGHT_SLOW move, `target_state(item, 0) == from_xy` and `target_state(item, duration_s)` equals `to_xy`, with vx == 80 and vy == 0.
    - For a hold, the velocity is 0.
  - `test_bad_label_rejected`: `load_studio` on a temporary file with the gesture `"pinch"` raises `AssertionError`.

- [ ] **Step 2: Run the tests and verify they fail.** Run `.venv\Scripts\python -m unittest tests.test_studio -v`. Expected: `ModuleNotFoundError: studio_plan`.

- [ ] **Step 3: Implement `tools/studio_plan.py` and the three JSON files.**
  - `free_plan` algorithm:
    1. Draw activity spans of `rng.uniform(30, 60)` s, cycling through a shuffled activity list, until the total minutes are filled. The last span is truncated, so the total is exact.
    2. Inside each span long enough (≥ 2·edge + 4 s), place prompts at `edge + k·prompt_every_s` with jitter of ±10 s, clamped to `[edge, span − edge − 4]`.
    3. Cut the span into FREE / PROMPTED / FREE items.
    4. Pick gestures round-robin from a shuffled ticked list.
    5. If no prompt was placed at all (a very short session), put one in the middle of the longest span.
  - `dot_plan` moves go from `(0,0)` to `travel_frac·canvas_px` along the unit direction. Diagonals are normalised.

- [ ] **Step 4: Run the tests and verify they pass.** Run the same command. Expected: all `StudioPlanTests` pass.

- [ ] **Step 5: Commit** `tools/studio_plan.py`, `protocols/studio_*.json` and `tests/test_studio.py`, with the message "Studio: plan builders and protocol files".

### Task 2: Video → GIF demo helper

**Files:**
- Create: `tools/make_demo_gif.py`
- Modify: `requirements.txt`, adding `imageio==<the current version>` and `imageio-ffmpeg==<the current version>`. Pin whatever `pip install` resolves.
- Test: `tests/test_studio.py`, class `DemoGifTests`

**Interfaces:**
- Produces:
  - `make_gif(src: str, label: str, width: int = 320, fps: int = 15, max_s: float = 3.0, out_dir: str = <repo>/demos) -> str`, which returns the output path `demos/<LABEL>.gif`.
  - The CLI `make_demo_gif.py <video> <LABEL>`.
- The output path matches `hand_demo.clip_path(label)`, so the existing `hand_demo.frames(label)` plays it with no code change.

- [ ] **Step 1: Write the failing tests.**
  - `test_label_validated`: `make_gif("x.mp4", "pinch")` raises `ValueError`.
  - `test_roundtrip`:
    - Write a 1 s, 10-frame test video with `imageio.v3.imwrite(tmp/"t.mp4", frames, fps=10)`.
    - `make_gif(..., "TEST_CLIP", out_dir=tmp)` produces a file that PIL opens with `n_frames >= 10`.
    - Its width is 320, and the loop flag is set.
- [ ] **Step 2: Run the tests and verify they fail** (`ModuleNotFoundError` / `ImportError`).
- [ ] **Step 3: Implement.**
  - Install the two packages into `.venv` first.
  - Read with `imageio.v3.imread(src, plugin="pyav")` if available, else the `imageio-ffmpeg` reader.
  - Resample to `fps`, cut at `max_s`, resize with PIL LANCZOS, and save with `save_all=True, loop=0`.
- [ ] **Step 4: Run the tests and verify they pass.**
- [ ] **Step 5: Commit** with the message "Studio: video to demo GIF helper".

### Task 3: Live dot (display-only pipeline feed)

**Files:**
- Create: `tools/studio_live.py`
- Test: `tests/test_studio.py`, class `LiveDotTests`

**Interfaces:**
- Consumes:
  - `control.stream.FrameBuilder(on_frame)` with `.add(sensor, t_ns, laptop_ns, x, y, z)`
  - `control.clean.Cleaner().update(f)`
  - `control.fusion.Fusion().update(f, cleaned)`, which yields `dt, gap, still, lin, q, gyro`. Use them exactly as `control/calibration.py:288` does.
  - `control.velocity.Velocity(C).update(...) -> (right, forward, up)` in m/s
  - `control.calibration.load_profile(pid)` and `normalised_speed(v, profile)`
  - Take `C` from the profile exactly as `calibration.replay_session` does.
- Produces:
  - `class LiveDot`
  - `LiveDot.for_participant(pid: str) -> LiveDot | None`. Returns None if there is no valid profile. Catch `CalibrationError` / `OSError` / `ValueError`.
  - `.add(sensor, t_ns, laptop_ns, x, y, z) -> None`. Thread-safe.
  - `.screen_velocity() -> tuple[float, float]` in px/s:
    - 0 when the latest fused frame is still.
    - Otherwise the direction of `(right, -forward)`, at a speed of `80 + normalised_speed·(250−80)`.

- [ ] **Step 1: Write the failing tests.**
  - `test_livedot_requires_profile`: `LiveDot.for_participant("P999")` with an empty temporary `CAL_DIR` returns None. Patch `calibration.CAL_DIR` or pass `root`.
  - `test_livedot_still_is_zero`: feed 3 s of the fake-still samples that `tests/test_control.py` already uses for STILL; the velocity is `(0, 0)`.
  - `test_livedot_right_push`: with an identity-axes test profile (build it the same way `tests/test_control.py` builds calibration profiles), feed a 0.5 s push of +2 m/s² along the profile's right axis. Expect `vx > 0` and `|vy| < vx/3`.
- [ ] **Step 2: Run the tests and verify they fail.**
- [ ] **Step 3: Implement `tools/studio_live.py`.** Add `REPO` to `sys.path` so `control` imports.
- [ ] **Step 4: Run the tests and verify they pass.** Also run `tests.test_control` to confirm nothing else changed.
- [ ] **Step 5: Commit** with the message "Studio: live dot from the calibrated pipeline (display only)".

### Task 4: StudioSession recorder and headless selftest

**Files:**
- Create: `tools/studio.py`. This task adds the session class, `--selftest` and the CLI; the GUI comes in Task 5.
- Test: `tests/test_studio.py`, class `StudioSessionTests`, which runs `studio.py --selftest` as a subprocess, as `tests/test_tools.py` does for the block session.

**Interfaces:**
- Consumes: Task 1 (plans), Task 3 (`LiveDot`), and `block_session.BlockSession`, `segment_session` and `rebuild_combined`.
- Produces:
  - `class StudioSession(BlockSession)`
  - `__init__(root, pid, meta, mode, posture, plan, proto, watch_ip=None, port=..., ctrl_port=..., live=None)`:
    - Calls `super().__init__` with `proto`, then sets `self.plan = plan`.
    - Asserts `allowed(mode, posture)`.
    - Writes `meta` with `mode`, `posture`, `gestures_ticked` and `studio_version`. `studio_version` is the git short hash, as `_write_metadata` already does, plus `"studio-1"`.
  - `_on_sample(...)`: calls `super()`, then feeds `self.live.add(sensor, t, laptop_ns, x, y, z)` if `self.live` is set.
  - `log_target(laptop_ns, x, y, vx, vy, phase)`: writes the row to `raw/target.csv`, with header `laptop_ns,x,y,vx,vy,phase`.
  - `prompt(block)`: calls `mark("prompt", "prompt", block["block_id"], block["gesture"])`.
  - `close(ended_early=False, extra=None)`: closes `target.csv`, then calls `super().close(...)` with `live_dot_shown` and `demo_clips` in `extra`.
  - CLI: `studio.py` (GUI), `studio.py --selftest` and `studio.py --watch IP`.

- [ ] **Step 1: Write the failing test** `test_selftest_passes`. It asserts the return code is 0 and that `"studio selftest OK"` appears in stdout.
- [ ] **Step 2: Run the test and verify it fails.**
- [ ] **Step 3: Implement `StudioSession` and `selftest()`.**
  - Reuse the fake-watch harness pattern from `block_session.selftest` (`fake_watch.run` on a localhost socket), with time compression: scale every `duration_s` by 0.05, keeping each at least 0.3 s.
  - Use a temporary root. Run one session each:
    - REPS SITTING with `["DOUBLE_PINCH","REST"]` and 2 reps
    - FREE STANDING for 1 min, with a 1 s fake-watch pause inside the first FREE block
    - DOT SITTING, ended early halfway
  - Simulate the timed walk: `begin_block`, then log the target at 60 Hz with `target_state` for DOT items and call `prompt` at `prompt_at_s`, then `end_block`.
  - Assert after each session:
    1. The `blocks.csv` labels and kinds equal the plan, in order.
    2. Every segment row's `timestamp_ns` lies in `[start_watch_ns, end_watch_ns)`.
    3. Every `prompt` event in `events.csv` lies inside its own block's laptop window.
    4. No two blocks overlap.
    5. `target.csv` laptop_ns is strictly increasing and covers every DOT, DOT_HOLD and DOT_RETURN block.
    6. `session_metadata.json` has `mode`, `posture` and `simulated: true`.
    7. The paused FREE block's quality is not OK.
    8. The ended-early DOT session has status `ended_early`.
    9. A second REPS session for the same participant becomes `session_002`.
    10. `allowed()` blocks DOT WALKING: constructing it raises `AssertionError`.
  - Print `studio selftest OK`.
- [ ] **Step 4: Run the tests and verify they pass.** Run the whole `tests.test_studio` module and `tests.test_tools`; the existing tools are unaffected.
- [ ] **Step 5: Commit** with the message "Studio: session recorder and selftest".

### Task 5: Studio GUI

**Files:**
- Modify: `tools/studio.py`, adding `gui(args)`.

**Interfaces:**
- Consumes: everything above, plus `hand_demo.frames(label, hand)` and the `last_watch_ip.txt` handling, copied from `block_session.gui`'s pattern.

**Layout and behaviour** (spec §6.1–6.4):
- **Left panel:**
  - Participant combobox (existing IDs + "New…", which takes wrist, handedness and age band)
  - Watch IP and a connection light
  - Posture radio buttons
  - Mode radio buttons; disallowed ones are greyed out live via `allowed()`
  - Gesture checklist, with spares unticked
  - Free minutes spinbox (2–15)
  - "Standard session" checkbox, which runs `standard_session(posture)` modes back to back as separate sessions
  - Start, Pause, End early, Redo last rep
- **Main area for REPS:** the same order as today (name → clip on `demo` items → 3-2-1 with beeps → GO → RESET), with the counter showing "rep n/15".
- **Main area for FREE:**
  - The current activity in large text and a countdown.
  - At `prompt_at_s` inside a PROMPTED block: a full-width prompt "DO <GESTURE> NOW" for 3 s, a beep and `session.prompt(block)`.
- **Main area for DOT:**
  - A canvas of `canvas_px`.
  - The target dot is drawn each frame from `target_state`, and `log_target` is called each frame (about 60 Hz, via `after(16)`).
  - Gesture trials show the gesture name beside the dot from `prompt_at_s` on.
  - "Show my dot" toggle: disabled when `LiveDot.for_participant` returns None, with the label "Calibrate this participant first". When on, a second dot integrates `screen_velocity()`, is clamped to the canvas, and recentres at every DOT_HOLD start.
- **Walking FREE:** before Start, play every ticked gesture's clip once in turn.
- **Bottom strip:** the last 5 s of acc/gyro as Tk line plots from `session.recent(5)`, the stream rate, lost packets and progress.

- [ ] **Step 1: Run the GUI against `tools\fake_watch.py`** (`.venv\Scripts\python tools\fake_watch.py`, then `.venv\Scripts\python tools\studio.py --watch 127.0.0.1`). Do one short session in each mode. Expected:
  - Each completes.
  - `data/participants/<P>/session_<n>/` has segments named with the Studio labels.
  - The session metadata says `simulated: true`.
- [ ] **Step 2: Check the guards by hand.**
  - WALKING greys out REPS and DOT.
  - "Show my dot" is disabled for a participant with no profile.
  - End early mid-dot writes `ended_early`.
- [ ] **Step 3: Take a screenshot of each mode into `docs/img/studio_{reps,free,dot}.png`.**
- [ ] **Step 4: Commit** with the message "Studio: GUI".

### Task 6: Documentation and live check with the physical watch

**Files:**
- Modify: `docs/GESTURE_PROTOCOL.md` (a new "Collection Studio" section: the labels table, the three modes, postures, the standard session and the clip workflow with `make_demo_gif.py`), `README.md` (how to run the Studio) and `PROJECT_STATUS.md` (a Phase A entry with what was tested, simulated vs physical).

- [ ] **Step 1: Write the docs.** Use the screenshots from Task 5.
- [ ] **Step 2: Do the live check with the person.**
  - Use the physical watch (Watch IP from `data/participants/last_watch_ip.txt`, or ask for it).
  - The person is the participant: one REPS session with all 4 main gestures × 3 reps, 2 min of FREE, and a DOT session ended after 4 trials.
  - Record the rates, packet loss and quality per mode in `PROJECT_STATUS.md`.
- [ ] **Step 3: Run the full tests.** `set OPENBLAS_NUM_THREADS=1`, then `.venv\Scripts\python -m unittest discover tests -v`. Expected: all pass.
- [ ] **Step 4: Commit** with the message "Studio: docs and physical-watch check". Do not push: ask the person first.
