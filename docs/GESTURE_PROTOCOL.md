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

## Block protocol (15-minute sessions)

The default protocol is defined in `protocols/block_default.json`. It runs 60 blocks of 15 s, with this sequence repeating:

FORWARD, BACKWARD, RIGHT, LEFT, FORWARD_RIGHT, FORWARD_LEFT, BACKWARD_RIGHT, BACKWARD_LEFT, REST, DOUBLE_TAP.
The ten gestures × 6 cycles = 60 blocks.

**Gesture → cursor action** (confirmed 2026-12-10; stored as `cursor_action` in the protocol file):

| Gesture label | Movement | Cursor action |
|---|---|---|
| FORWARD | whole forearm + hand forward, away from the body | UP |
| BACKWARD | toward the body | DOWN |
| RIGHT / LEFT | to the right / left | RIGHT / LEFT |
| FORWARD_RIGHT / FORWARD_LEFT | diagonally forward and right / left | UP-RIGHT / UP-LEFT |
| BACKWARD_RIGHT / BACKWARD_LEFT | diagonally backward and right / left | DOWN-RIGHT / DOWN-LEFT |
| REST | relaxed, still hand | STOP |
| DOUBLE_TAP | thumb against index + middle fingers, tapped twice | START (cursor control on) |

This works like a mouse on a desk: pushing forward moves the cursor up.

**Inside each block,** the participant repeats the gesture naturally. The number of repetitions is free.

**Per block:**
1. Name.
2. Demonstration, played once.
3. 3-2-1 countdown.
4. GO, then 15 s of recording.
5. Optional break.

**REST vs breaks:**
- **REST** is a labelled block: a relaxed, still hand.
- **Breaks** and the demo/countdown preparation are **not** gestures and are never segmented.

**FORWARD / BACKWARD** (confirmed): the whole forearm and hand move away from the body (forward) or toward it (backward). The demonstration shows the hand moving away from or toward the viewer, so it gets smaller or larger. The diagonals combine this with right or left.

**Labels without a demo.** A label that has no demonstration (any new UPPER_CASE label) is shown with its instruction text only.

![All demonstrations](img/demo_sheet.png)
![Block session window (simulated watch)](img/block_session.png)

## Repetition protocol: 15 repetitions per gesture (default since 2026-12-10)

The protocol is defined in `protocols/reps_default.json`, and `tools/block_session.py` opens it by default.

The gestures run in this order, **15 repetitions each**:

1. FORWARD
2. BACKWARD
3. RIGHT
4. LEFT
5. FORWARD + RIGHT
6. FORWARD + LEFT
7. BACKWARD + RIGHT
8. BACKWARD + LEFT
9. REST / RELAX

Diagonals are **one smooth diagonal movement**, not two moves. DOUBLE_TAP is not in this protocol, but it can be added to `sequence`.

| Step | Screen | Recorded as |
|---|---|---|
| first repetition of a gesture | CURRENT GESTURE · REPETITION 1/15 · STATUS: DEMONSTRATION (hand demo once) → COUNTDOWN 3, 2, 1 | TRANSITION (not a gesture) |
| every repetition | STATUS: GO – PERFORM X, for 2.5 s | **ACTIVE**, label X, rep n |
| after every movement repetition | STATUS: RESET – RETURN TO STARTING POSITION, for 2 s | **RESET** (its own label; `gesture`/`rep` say which repetition it followed) |
| repetitions 2–15 | the same gesture stays on screen → GO | ACTIVE |
| after 15/15 | X COMPLETED – 15/15 (2 s), then the next gesture with its demo | — |
| REST / RELAX (×15) | each repetition: relaxed-hand demo → 3, 2, 1 → GO, hold still for 3 s; **no RESET** | ACTIVE, label REST |

**Rules:**
- RESET never advances to the next gesture.
- The next gesture appears only after 15/15.
- REST is a still hand; RESET is the return movement between directional repetitions.
- The return movement is never labelled as the opposite direction.

**Repeated repetitions.** If a repetition receives under 80 % of the expected watch samples (e.g. a Wi-Fi dropout), the same repetition is done again, after its RESET. The failed attempt stays in the data and is marked FAIL, so each gesture still ends with 15 usable repetitions.

**Configuration.** These values are set in the protocol file: `reps`, `rep_s`, `rest_s`, `reset_s`, `countdown_s`, `completed_s`, `sequence`, `rest_labels`, `display` and `instructions`.

**Files.** The session layout is the same as for block sessions:
- active repetitions: `segments/FORWARD_rep01_block_001.csv`
- resets: `segments/RESET_after_FORWARD_rep01_block_002.csv`

The manifest and segment rows include `kind` (ACTIVE, RESET or BLOCK), `gesture` and `rep`. `quality_report.json` adds `usable_reps_per_gesture`.

![Repetition session (simulated watch)](img/reps_session.png)

## Gesture-wise timed protocol: 2 minutes per gesture (default since 2026-12-10)

The protocol is defined in `protocols/gesture_timed.json`, and `tools/block_session.py` opens it by default. The repetition protocol (`reps_default.json`) and the 15-minute block protocol (`block_default.json`) remain available through `--protocol`.

**Schedule:**
- **Gestures:** 9, each with a **2-minute allocation**, for 18 minutes per participant.
- **Movement gestures:** **GESTURE (3 s) → RELAX (3 s) → the same gesture …**, repeated for the whole allocation. Each repetition is preceded by a 0.8 s lead-in, about 17 repetitions in total.
- **Next gesture:** starts only when the allocation ends.
- **Validity:** a repetition is *valid* if it received ≥ 80 % of the expected watch samples.
- **Incomplete gestures:** a gesture with fewer than **15 valid** repetitions at the end of its 2 minutes is flagged **INCOMPLETE**. The flag appears in `quality_report.json` (`gesture_completion`, `incomplete_gestures`) and in the end-of-session summary.
- **Watch disconnects:** the gesture's clock pauses while the watch is disconnected.

**Screen.** The timed mode uses the full collection dashboard; this was restored on 2026-12-10 after a short-lived text-only view. It shows:
- **Session information:** participant ID, session, gesture *k*/9, gesture and session time.
- **Live readings:** the stream status, the latest acc and gyro x/y/z, and live acc and gyro graphs.
- **Demonstration area:** the hand demonstration, showing the gesture being collected.
- **Collection state:** the progress bar, the ● REC indicator, CURRENT GESTURE, REPETITION *n* (valid *v* of min 15), the STATUS line and the instruction text.

Only the **central instruction** changes with the workflow: **FORWARD** (red while recording), **RELAX** (green), FORWARD again, then BACKWARD, and so on. A short beep marks each repetition.

**Hand demonstration.** It is **on** (`"show_demo": true`). It plays **once, before the first repetition of each gesture**; the gesture's hand image then stays visible in the demonstration area. Set `"show_demo": false` to skip the animation.

**REST vs RELAX:**
- **REST** is a gesture class. Its 3-s repetitions run back to back for 2 minutes with no RELAX between them, about 40 repetitions.
- **RELAX** is the short break after each movement repetition. It has its own label.
- The lead-in before each repetition is recorded as TRANSITION and is not labelled.

| Interval | `label` | `kind` | File |
|---|---|---|---|
| movement repetition | FORWARD … BACKWARD_LEFT | ACTIVE | `FORWARD_rep07_block_013.csv` |
| break after it | RELAX | RELAX | `RELAX_after_FORWARD_rep07_block_014.csv` |
| REST repetition | REST | ACTIVE | `REST_rep12_block_311.csv` |

**Configuration.** These values are set in the protocol file: `gesture_s`, `active_s`, `relax_s`, `min_reps`, `rest_active_s`, `rest_relax_s`, `lead_in_s`, `show_demo`, `beep` and `sequence`.

![Timed mode during FORWARD (simulated watch)](img/timed_dashboard_forward.png)
![Timed mode during RELAX (simulated watch)](img/timed_dashboard_relax.png)

## Collection Studio (2026-12-11)

`tools/studio.py` is the data collection app for many participants. It is a separate tool; `block_session.py` and its protocols are unchanged. The protocol files are `protocols/studio_gestures.json`, `studio_free.json` and `studio_dot.json`.

**Labels.** All labels are UPPER_CASE.

| Label | Intended computer action (later; nothing is done now) | Ticked by default |
|---|---|---|
| `DOUBLE_PINCH` | Left click | yes |
| `FLICK_UP` | Scroll up | yes |
| `FLICK_DOWN` | Scroll down | yes |
| `DOUBLE_ROTATION` | Toggle control mode ON/OFF | yes |
| `REST` | No action (hand at rest) | yes |
| `SINGLE_PINCH` | Right click | no |
| `FIST_CLENCH` | No action yet (quick clench, for comparison) | no |
| `FLICK_LEFT` | Previous page | no |
| `FLICK_RIGHT` | Next page | no |
| `CLOCKWISE_ROTATION` | Zoom in | no |
| `ANTICLOCKWISE_ROTATION` | Zoom out | no |
| `FIST_CLENCH_HOLD` | Drag (fist held over 1.5 s = button down; open hand = drop) | no |
| `ISL_GOOD` | Indian Sign Language word "Good" | no |
| `ISL_COME` | Indian Sign Language word "Come" | no |
| `ISL_GO` | Indian Sign Language word "Go" | no |
| `ISL_EAT` | Indian Sign Language word "Eat / Food" | no |
| `ISL_WATER` | Indian Sign Language word "Water" | no |
| `ISL_SORRY` | Indian Sign Language word "Sorry" | no |
| `ISL_TOILET` | Indian Sign Language word "Toilet" | no |
| `ISL_UNDERSTAND` | Indian Sign Language word "Understand" | no |
| `ISL_WHERE` | Indian Sign Language word "Where" | no |

All 21 labels are collected the same way (15 reps, 2.5 s GO, 2 s RESET; REST 3 s without RESET). Each has one short instruction in `instructions` of `protocols/studio_gestures.json`. The screen shows only the current gesture: its name, the 3-2-1 countdown, and its short instruction directly below the countdown, which stays on screen during that gesture's reps. The intended actions are stored in `actions` as a reference for later work; the Studio neither shows nor performs them.

**Added 2026-12-13:** `CLOCKWISE_ROTATION` and `ANTICLOCKWISE_ROTATION` (a quarter turn of the hand, seen along the forearm toward the fingers, then back). `FIST_CLENCH` keeps its quick clench-and-open. **Removed 2026-12-14:** fist clench + hold, triple pinch, long pinch, double tap and release fist; the forearm movements are recorded in Dot activity only. **Re-added 2026-12-14:** `FIST_CLENCH_HOLD` = drag (same label as the earlier recordings, which keep it). The fist is kept closed while the forearm moves a little, as when dragging. A hold over 1.5 s as press-and-hold comes from Lu & Zhou 2019; see `docs/research/2026-12-14-notebooklm-papers-gesture-map.md`. **Added 2026-12-15:** nine one-handed Indian Sign Language (ISL) word signs (`ISL_*`), so sign-language data is collected with the same band + watch on one arm. Each was checked against the Talking Hands ISL dictionary videos (talkinghands.co.in/dictionary/<word>). They differ mainly by hand location, path and coarse hand shape (thumb out: Water; little finger out: Toilet; index out: Go, Understand, Where; fist: Sorry; bunched fingers: Eat). `ISL_GOOD` differs only in a thumb-index circle, which 3 EMG channels may not separate. Two-handed signs (Help, Sleep, Doctor, Medicine) and ISL fingerspelling (two-handed) are left out. ISL varies by region, so have a signer check the signs and calibrate per user.

Old `DOUBLE_TAP` recordings keep their label and stay separate from `DOUBLE_PINCH`.

**Modes.**

| Mode | What the participant does | Segment labels (`kind`) |
|---|---|---|
| 1. Gesture reps (`REPS`) | Gesture name, 3-2-1 with the gesture's short instruction directly below (it stays on screen during the gesture's reps), GO (2.5 s), RESET (2 s); REST holds 3 s, no RESET. Exactly 15 final reps per ticked gesture (see "Exactly 15" and "Redo" below) | gesture name (`ACTIVE`), `RESET`, earlier attempts `SUPERSEDED` |
| 3. Free activity (`FREE`) | Every activity of the posture (sitting: typing, mouse, drinking, talking, scratching, check watch, phone; standing: talking, check watch, pointing, pockets; walking: walk, walk check watch, carry), in shuffled order, at each speed in order SLOW, NORMAL, FAST for exactly 10 s each, each after a 3 s speed banner (not recorded). After each activity, a 4 s block with a red "DO <GESTURE> NOW" | `FREE_<ACTIVITY>_<SPEED>` (`FREE`), e.g. `FREE_DRINKING_SLOW`; `PROMPTED_<GESTURE>` (`PROMPTED`) |
| 2. Dot activity (`DOT`) | Steers the cursor with the forearm towards a dot on a 600 px canvas. 8 directions, 10 takes each (80), shuffled, no speed levels. A take: 2 s hold at the centre, the dot then sits in the direction for 3 s (move there at your own pace and stay), then 2 s back at the centre. No gestures are asked | `DOT_<DIRECTION>` (`DOT`), `DOT_HOLD` (`DOT_HOLD`), `DOT_RETURN` (`DOT_RETURN`) |

The "Show my dot" option was removed on 2026-12-14.

**Participant Information (2026-12-12).** Three separate fields:
- **Participant ID**, e.g. `P1`: the stable key. It is the `participant` value in every segment, manifest and metadata file, and in `participants.csv`. The Studio suggests the next free `P<n>`; older `P001`-style IDs still work.
- **Participant Name**, e.g. `Tanishka`: names the storage folder and is saved as `participant_name` in the session metadata. One ID belongs to one name; a different name for a stored ID is refused.
- **Session**: the session number, typed by the operator (never generated). A number that already exists for that participant is refused. A standard session uses the typed number and the next ones, one per mode, and all of them must be free.
- **Session Description**: free text (several lines) on the purpose or activities of the session. It can be edited until the session ends, and is saved as `session_description` in `session_metadata.json` and shown in the end-of-session summary. To change it later, edit that file.

Sessions are stored as `data/participants/<ID>_<Name>/Session_<N>/`, for example `P1_Tanishka/Session_1`, then `Session_2`; a session folder is never reused. Recordings made before this change keep their old folders (`P001/session_001`). `segment_manifest_all.csv` and `combined_labelled.csv` include both layouts.

**Exactly 15 (REPS).** A rep is judged only after its watch data has arrived (the watch's Wi-Fi can deliver seconds late), by the same rule segmentation uses later: under 80 % of the expected samples, or a gap over 1 s, is FAIL. A FAIL rep is recorded again straight away. Redo also records the last rep again. The earlier attempt keeps its data with `kind` `SUPERSEDED`, and its block IDs are in `superseded_blocks` in the session metadata. Each gesture therefore ends with exactly 15 `ACTIVE` reps, and `usable_reps_per_gesture` counts only those. Training should use `kind == ACTIVE` for gesture reps. If 3 reps in a row lose their data, the session pauses and asks to check the watch.

**Redo (sidebar, 2026-12-13).** The operator can click **Redo rep** any number of times. Clicked during a rep, that rep is repeated as soon as it ends; clicked after it, the last rep is repeated. Nothing else restarts. Every attempt keeps its own segment file (block number in the name, nothing overwritten). The session metadata lists all attempts under `attempts`, each with `gesture`, `rep`, `attempt` (1, 2, …) and `status`: `final`, `redone` (operator) or `no_data` (repeated automatically after lost watch data). Only `final` attempts are `ACTIVE`; the others are `SUPERSEDED`.

**Default training file.** `combined_labelled.csv` holds only final attempts. Rows of redone attempts are moved to `review_redone_attempts.csv` next to it. Both are rebuilt from all sessions after each Studio session.

**Speeds (10 s each).** At 100 Hz a 10 s block holds 1000 samples per sensor, plenty for 1 s training windows (about 90 per block). The limit is variety: a SLOW repetitive activity (drinking, scratching) fits only one or two movement cycles in 10 s, so each person contributes few cycles per speed. More participants, or more time per speed, would add variety. The 10 s is not changed without the person's say.

**Watch refresh after a session.** When the operator clicks OK on the session summary, the laptop sends `GWG_SAVED <participant folder>/<session>` to the watch (UDP port 5006) and waits for `GWG_SAVED_OK`, retrying 5 times. The watch accepts it only from the laptop it streams to. Without stopping the sensors or the stream, it then closes its backup CSV, starts a fresh one, deletes every other backup CSV (`imu_*.csv`: the confirmed session's and any idle tail left between OK and Stop or from earlier recordings) and resets its counters; the app stays open. The file being recorded is never deleted, and nothing is deleted before a confirmation. If the watch does not answer (asleep, stopped, out of range), the laptop keeps the confirmation and sends it again after the next session, and the watch keeps its backup until then.

**Postures.** SITTING, STANDING or WALKING, stored in the metadata. WALKING allows FREE only (the REPS and DOT buttons are greyed out). Before a walking session the written instruction of each gesture that may be prompted is shown once.

**Standard session (about 30 minutes).** A checkbox runs the modes back to back as separate sessions.

| Posture | Sessions |
|---|---|
| SITTING | REPS, DOT (about 5 min), FREE (about 4.5 min) |
| STANDING | REPS, FREE (about 2.5 min) |
| WALKING | FREE (about 2 min) |

Single modes can still be picked. "End early" stops the queue.

**No demonstrations (2026-12-13).** The Studio shows no video, GIF or animation, only the current gesture's short written instruction below the countdown. The older collection tools (`collect.py`, `block_session.py`) still use `hand_demo.py`.

**Output.** The session layout is the same as for block sessions (`segments/`, `raw/`, manifest, `quality_report.json`, `session_metadata.json`), plus:
- `raw/target.csv` (DOT only, about 60 rows per second): `laptop_ns,x,y,vx,vy,phase`, the dot's position and velocity in px, relative to the canvas centre (y < 0 is up, which is forearm FORWARD).
- New metadata fields: `participant_id`, `participant_name`, `session_number`, `session_description`, `superseded_blocks`, `mode`, `posture`, `gestures_ticked`, `studio_version`, `live_dot_shown`, `live_dot_error`, `minutes` (FREE), `plan` (the block plan used), and `time_scale` for time-compressed test runs.
- Posture and mode are not in the segment files: join on participant + session with `session_metadata.json`. There `mode` and `posture` are top-level (and also under `metadata`); `gestures_ticked`, `studio_version` and the wrist used are under `metadata`.
- Prompt events (`prompt`) in the session events, one per prompted FREE or DOT block.
- `usable_reps_per_gesture` in `quality_report.json` for REPS sessions.

![Studio: gesture reps (simulated watch)](img/studio_reps.png)
![Studio: free activity with a prompt (simulated watch)](img/studio_free.png)
![Studio: dot following (simulated watch; older layout)](img/studio_dot.png)
