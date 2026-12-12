# Project status

Last updated: 2026-12-11 (Phase A: Collection Studio built and tested with the simulated watch; physical-watch check pending)

## Phase 1: watch sensor capture (done)

- Wear OS app records the accelerometer and gyroscope at `SENSOR_DELAY_FASTEST` into a CSV with timestamps, from a foreground service.
- **Tested on the emulator:** 100 Hz.
- **Tested on the Galaxy Watch6 Classic (SM-R955F, Wear OS 6):**
  - 99.5 Hz on both sensors, which is the platform maximum for apps
  - 0 timestamp reversals, 0 dropped samples
  - sample-interval jitter 0.026 ms
- Unit test: `RateMeterTest`.

## Phase 2: live streaming to the laptop (done)

- **Watch side:** a UDP streamer bound to an explicitly requested Wi-Fi network.
- **Laptop side:** `tools/receiver.py`, with discovery, clock sync, loss and latency stats, a live plot, and raw CSV output.
- **Tested on the real watch:**
  - about 100 Hz live
  - packet loss 0–0.13 %
  - latency: median 26 ms, p95 81 ms
- Self-test with the simulator: `receiver.py --selftest`.

## Phase 3: labelled data collection (built; real-watch test pending)

**Built: `tools/collect.py`**
- Participant setup with anonymous IDs.
- Gesture rounds shuffled per repetition.
- 3-2-1 countdown with beeps and auto-labelled reps.
- Pause, Redo last and Skip controls.
- Progress table and live graphs.
- Quality check after every rep; failed reps are re-queued automatically.
- Organised CSV output, a manifest and session metadata.

**Built: `tools/check_dataset.py`**, which re-validates the whole dataset.

**Built: gesture demonstrations (`tools/hand_demo.py`)**
- An animated, drawn hand (forearm, watch, palm, jointed fingers) plays once before every rep, followed by 3-2-1, then GO.
- There are demonstrations for all 10 gestures.
- Directional gestures are defined as whole forearm + hand movement (decided 2026-12-10). See `docs/GESTURE_PROTOCOL.md`.

**Tested (automated, simulated watch):**
- labelling and file layout
- a lost packet is marked warn
- a disconnect is marked fail and re-queued
- redo
- the simulated flag

**Tested (manual):** the GUI opens and streams from the simulator. A matplotlib 3.11 bug in the recording shade was found and fixed.

**Tested (unattended GUI run, simulated watch, 2 reps x 10 gestures = 20 reps):**
- Every rep ran name → demo → countdown → GO in that order.
- The demo took 2.5–2.8 s, and the countdown started only after it ended. The countdown took 3.0 s; the first one took 5.3 s while I was capturing screenshots.
- All 20 reps were OK and correctly labelled. Every saved sample lies inside its GO window, so nothing was recorded during the demo or countdown.
- 0 packets were lost.
- The demo accuracy checks pass (`hand_demo.py --selftest`).

**Fixed after the first real-watch attempt:** before the first demonstration, the window's lower half (demo, progress table and graphs) was blank. Tk was sizing the empty image area in characters instead of pixels. The idle hand is now shown from launch; checked at normal and maximised window sizes.

**Not yet exercised in the GUI:** Redo and Skip while a demo is playing. The Collector logic for them is unit-tested.

**Built: block sessions (`tools/block_session.py`, `protocols/block_default.json`)**
- Consecutive labelled blocks, by default 60 × 15 s = 15 min. The configurable sequence repeats until the total is reached.
- Each block runs name → demo → 3-2-1 → GO → 15 s, with an optional break between blocks.
- Block boundaries are recorded on the laptop monotonic clock and on watch sensor time, using a per-block clock offset.
- After the session, the stream is de-duplicated, sorted and cut by timestamp.
- Output: segments, a per-session manifest and quality report, a global manifest, and `combined_labelled.csv` (real sessions only).
- Session folders are numbered and never overwritten.
- New demos for FORWARD, BACKWARD and their diagonals: the hand moves away from or toward the viewer.

**Tested, [SIMULATED] (`block_session.py --selftest`):**
- 6 × 1 s blocks with injected faults. Results:

| Fault | Result |
|---|---|
| none | OK |
| 3 lost packets | WARN (lost=3) |
| duplicated packets | WARN (198 duplicates removed, 100 samples kept) |
| 150 ms dropout | WARN |
| full dropout | FAIL |
| none | OK |

- Every segment row lies inside its block by watch timestamp.
- The per-block offset matches the simulator's offset (within 5 ms).
- Simulated sessions are excluded from `combined_labelled.csv`.
- A second session became `session_002`, and an existing folder is refused.
- Re-segmenting reproduces the same manifest.
- A time-compressed 60-block run of the default protocol came out with labels in the repeated order: 60/60 OK.

**Tested, [SIMULATED] (GUI, unattended):** 10 × 3 s blocks with 1 s breaks. All 10 were OK, with 300 acc + 300 gyro samples each. Transition and break samples stayed out of the segments.

**Confirmed by the user (2026-12-10):**
- FORWARD/BACKWARD = away from / toward the body, mapped to cursor UP/DOWN.
- REST = STOP.
- DOUBLE_TAP (thumb + index + middle, twice) = START, and is now in the default sequence (10 gestures × 6 = 60 blocks).

**Tested, PHYSICAL WATCH (2026-12-10):** quick protocol, 10 × 15 s, participant P002 (the author), left wrist, watch at 192.168.1.44.

The session ran end to end:
- **Blocks:** all 10 were recorded, segmented and labelled.
- **Samples:** 1,358–1,464 per sensor per block, against ~1,490 expected.
- **Boundaries:** 15.00 s each on both clocks.
- **Quality:** 9 blocks WARN and 1 FAIL:
  - The WARNs come from Wi-Fi packet loss of 14–47 packets per block (about 2–6 %), plus a few gaps of 110–150 ms.
  - The FAIL is the last block (DOUBLE_TAP), which is missing its final ~1.07 s. The session closed before those packets arrived.

**Fixes after this test:**
- The receiver now waits 1.5 s before closing.
- Discovery could not find the watch because the router blocks broadcasts. There is now a **Watch IP** box (remembered between sessions), and discovery also tries each LAN's subnet broadcast.

**Next candidate:** reduce Wi-Fi packet loss on the watch, e.g. with a low-latency `WifiLock` while streaming.

**Built: repetition workflow (default), `protocols/reps_default.json`**
- 9 gestures in order, **15 repetitions each**.
- Repetition 1 of a gesture: demo → 3-2-1 → GO.
- Repetitions 2–15: GO.
- Every movement repetition is followed by a **2 s RESET**, recorded with its own label, RESET.
- After 15/15: "X COMPLETED – 15/15", then the next gesture.
- REST ×15, each with demo + countdown and no RESET.
- A repetition with under 80 % of the expected watch data is repeated within the same gesture.
- Screen shows CURRENT GESTURE, REPETITION n/15 and STATUS.

**Tested, [SIMULATED] (`--selftest`):**
- **Full default protocol, time-compressed:** 255 intervals, recorded in exactly the planned order.
  - Every gesture has exactly 15 ACTIVE repetitions, numbered 1–15.
  - Every movement repetition is immediately followed by the RESET of the same gesture and repetition.
  - A RESET is always followed by the same gesture until 15/15; gestures appear once each, in order.
  - REST has 15 repetitions and no RESET.
  - Labels, `kind` and `rep` are correct on every segment row; RESET files are named `RESET_after_<gesture>_repNN`.
- **Dropout:** a repetition with no data (FORWARD 2) is marked FAIL and repeated as FORWARD 2, and the sequence continues. Usable: FORWARD 3/3, REST 3/3.
- **Combined training file:** older block files and new repetition files merge by column name.

**Tested, [SIMULATED] (GUI, unattended):** 3 gestures × 3 repetitions. The phases came out in the right order:
- demo/countdown only for repetition 1 (REST: every repetition)
- RESET after each movement repetition
- "COMPLETED" message between gestures
- 15 intervals OK

**Built: gesture-wise timed mode (default), `protocols/gesture_timed.json`**
- 9 gestures × 2 min = 18 min per participant.
- Each movement repetition runs GESTURE (3 s) → RELAX (3 s) → the same gesture, for the whole allocation, about 17 repetitions.
- The next gesture starts only after the allocation ends.
- At least 15 valid repetitions are required (≥ 80 % watch data); otherwise the gesture is flagged **INCOMPLETE**.
- REST: 3-s repetitions back to back, with no RELAX in between.
- Runs on the full dashboard (restored on the user's request): participant info, live readings and graphs, demonstration area, status, and the central instruction FORWARD / RELAX.
- The hand demonstration is on and plays once per gesture; it can be switched off with `show_demo`.
- The gesture's clock pauses while the watch is disconnected.

**Tested, [SIMULATED] (`--selftest`):** all 9 gestures with the allocation compressed to 7 s.
- 18/18 valid repetitions per movement gesture and 27/27 for REST; all marked complete.
- Every gesture appears once, in order, and each gesture's intervals fit inside its allocation.
- RELAX always follows its repetition and returns to the same gesture with the next repetition number.
- REST has no RELAX, and the labels REST and RELAX are distinct.
- Labels, `kind` and `rep` are correct on every row; the metadata records the time used per gesture.
- **Dropout:** with every second packet lost during FORWARD, FORWARD was flagged **INCOMPLETE** (0 valid) and REST was complete.

**Tested, [SIMULATED] (GUI, unattended), after restoring the dashboard:**
- Frames captured during FORWARD and during RELAX showed every dashboard part: participant info, live readings, graphs, demonstration and status.
- The timed run completed: 3 gestures complete, 2 RELAX intervals.
- A block-mode run completed: 4/4 blocks OK.
- A session closed mid-repetition no longer raises an error.

**Pending:**
- Timed mode with the physical watch
- Repetition workflow with the physical watch
- Full sessions with participants, to confirm data comes from the watch, not the simulator.
- Then data collection: the author plus 10–20 participants.

## Phase A: Collection Studio (built 2026-12-11; physical-watch check pending)

**Built:** `tools/studio.py` (session, `--selftest`, CLI), `tools/studio_gui.py` (Tk GUI), `tools/studio_plan.py` (plans for the three modes), `tools/studio_live.py` (the optional "Show my dot" ring), `tools/make_demo_gif.py` (video to `demos/<LABEL>.gif`), `protocols/studio_{gestures,free,dot}.json`. `block_session.py` and its protocols are unchanged.
- **Modes:** gesture reps (15 per gesture, RESET after movements), free activity with prompted gestures, dot following with 8 directions at 2 speeds and gesture trials.
- **Postures:** SITTING, STANDING, WALKING; WALKING allows free activity only.
- **Standard session (about 30 min):** SITTING REPS + FREE + DOT; STANDING REPS + FREE; WALKING FREE 3 min.
- **Labels:** DOUBLE_PINCH, FLICK_UP, FLICK_DOWN, DOUBLE_ROTATION, REST; spares SINGLE_PINCH, FIST_CLENCH, FLICK_LEFT, FLICK_RIGHT, DOUBLE_TAP. Details in `docs/GESTURE_PROTOCOL.md`.

**Tested, [SIMULATED] (`tools/studio.py --selftest`, simulated watch on localhost, time-compressed):**
- Every segment lies inside its block by timestamp; blocks are in the planned order; block windows do not overlap and timestamps are strictly increasing.
- Prompt events fall inside their block and match the plan; `mode`, `posture` and `simulated` are in the metadata; status is `complete`, or `ended_early` when ended early.
- A second session becomes `session_002`.
- A paused FREE block is marked WARN with a gap over 150 ms (not OK).
- A live dot that raises an error is switched off, the error is recorded in `live_dot_error`, and all blocks still come out OK.
- `gestures_ticked` is recorded; DOT while WALKING is refused.
- DOT ended early: the last block FAIL, and `target.csv` has rows.

**Tested, [SIMULATED] (unit tests, `tests/test_studio.py`):** plan builders, GIF helper, live dot and session self-test; see the counts below.

**Tested, [SIMULATED] (GUI, unattended, `--autostart` against `tools/fake_watch.py`, durations x0.1):** one session per mode, all with `simulated: true` and status `complete`:
- DOT: 64/64 blocks OK. The target log ran at 59.9 Hz (it was 42 Hz until `timeBeginPeriod(1)` was added on Windows).
- REPS: 135/135 blocks OK, 15 usable reps for each of the 5 gestures, 60 reset intervals.
- FREE sitting: 15/15 blocks OK, prompts logged for the PROMPTED blocks.
- FREE walking (clips shown first): 15/15 blocks OK.
- A standard session (REPS then FREE as two sessions), Redo last rep and Pause/Resume also ran correctly.

**Tested, [SIMULATED] (GUI guard tests, `StudioGuiTests`):**
- WALKING greys out REPS and DOT, and a selected mode switches to FREE.
- "Show my dot" is disabled for a participant without a calibration profile.
- End early mid-DOT writes `ended_early` with the target log; a second test covers End early during the REPS countdown.

**Unit and suite results:** `unittest tests.test_studio`: 24 tests (plan 8+2, GIF 3, live dot 3, session self-test 1, GUI 7); with `tests.test_tools`: Ran 28 tests in 259 s, OK (after the final-review fixes). Full suite before those fixes: `OPENBLAS_NUM_THREADS=1 python -m unittest discover tests`: Ran 61 tests in 232.599s, OK.

**Tested, PHYSICAL WATCH (2026-12-12):** participant P001 (the author), Galaxy Watch6 Classic at 192.168.1.34. The sessions were saved to a scratch root, not to data/.

**Watch screen allowed to sleep** (sessions 1–3):

| Session | Packet loss | OK / WARN / FAIL blocks |
|---|---|---|
| REPS, sitting | 12.4 % | 99 / 219 / 18 of 336 |
| DOT, sitting | 46.0 % | 23 / 17 / 24 of 64 |
| FREE, sitting | 28.7 % | 3 / 2 / 11 of 16 |

The stream dropped whenever the watch screen slept, because Wear OS turned the Wi-Fi down.

**Screen kept on** (`adb shell svc power stayon true`, sessions 4–7):

| Session | Packet loss | OK / WARN / FAIL blocks |
|---|---|---|
| REPS, standing | 1.1 % | 201 / 88 / 0 of 289 |
| DOT, standing | 4.7 % | 13 / 51 / 0 of 64 |
| FREE, standing | 1.9 % | 0 / 10 / 0 of 10 |
| FREE, walking | 1.4 % | 2 / 8 / 0 of 10 |

With the screen on, no block failed. A WARN here only means at least one packet was lost in the block, and FREE blocks last 30–60 s, so almost all of them get one. These blocks remain usable.

**Other results:**
- Median latency was 24–42 ms.
- In the real DOT session, the target was logged at 57.3 Hz.
- Every REPS session reached at least 15 usable reps per gesture.
- The Studio blocks Walking + Gesture reps and Walking + Dot following, as designed.

**Watch app: screen kept awake while streaming** (done 2026-12-12, approved by the person):
- The Gesture Capture screen sets Android's keep-screen-on window flag whenever the app is recording, and clears it when recording stops (`MainActivity.kt`).
- It needs no adb and no Always-On Display setting.
- Because it is a window flag, not a wake lock, the system clears it if the screen closes or the process dies.
- The flag works only while the Gesture Capture screen is in front.
- There is no time limit. The 4 h cap that already existed applies only to the service's CPU wake lock.

**Tested, PHYSICAL WATCH:**
- The adb stay-on setting was turned off for this test (`stay_on_while_plugged_in` = 0), and the watch's screen timeout was 15 s.
- The flag was present (1) while streaming and absent (0) after Stop.
- Over 13 min of streaming with nobody touching the watch, the screen was Awake at every 1-min check.
- Stream: 98.8 Hz on both sensors, 0.74 % packet loss, 3 gaps > 110 ms, longest gap 211 ms.
- Before this fix, with the screen sleeping, packet loss was 12–46 %.
- The Start/Stop label now matches the recording state. The earlier "Start while streaming" label was not reproduced after the reinstall.

### Studio fixes (2026-12-12)

**Participant Information.**
- Separate Participant ID, Participant Name and Session fields, visible during the session.
- Sessions are stored in `data/participants/<ID>_<Name>/Session_<N>/`.
- The ID stays the participant key in every file. One ID maps to one name.
- Old `P001/session_001` recordings are untouched, and the dataset loader reads both layouts.

**Root causes found** (from the P002 session 2 recording and the code):

| Symptom | Cause | Fix |
|---|---|---|
| Freezes, the demo replaying | The watch's Wi-Fi delivered in bursts 2–6 s late. A gap over 0.5 s between packets counted as "no watch", which aborted countdowns and replayed demos: 34 intros for 2 gestures. Saving also blocked the window for several seconds, more as the dataset grows. | Only 3 s with no packet counts as "no data". Saving runs on a background thread. |
| Signals disappearing | The plots showed the last 5 s by the clock. When data arrived late, the trace slid off the plot or was not updated. | The plots show the last 5 s of the data that has arrived, marked "x s behind". When nothing arrives they show "NO DATA". |
| 14–21 reps instead of 15 | Each rep was judged when its block ended, but late data was still arriving. Good reps were repeated, and the earlier attempt still counted. | A rep is judged once its data has arrived, using the same rule segmentation applies. Repeated attempts (auto-retry or Redo) get `kind` `SUPERSEDED`. After 3 failed reps in a row the session pauses with an instruction. |
| Late Wi-Fi itself | Wi-Fi power save on the watch. | The watch app holds a low-latency Wi-Fi lock while streaming (`UdpStreamer.kt`). |
| Last blocks lost at session end | The recorder waited only 1.5 s for late packets. | It now waits, up to 8 s, for the last block's data. |

**Tested:**
- `tests/test_studio.py`: storage, late data, plots, exactly 15 with packets 1.5 s late plus one rep with no data, pause on lost data, and saving with the window responsive.
- **PHYSICAL WATCH:** REPS with all 5 gestures, 0.4× time, run through the Studio window.
  - Exactly 15 accepted reps per gesture.
  - 135/135 blocks, 0 FAIL.
  - 99.2 Hz, 0.29 % loss, no gap over 1 s.
  - Latency median 48 ms, p95 251 ms.
- The fixes were not tested on the real watch at full-length 1× timing.

## Phase 4: model training (planned)

Windowing, features, a classifier, and evaluation per participant (leave-one-participant-out).

## Phase 5: live recognition and cursor control (planned)

The gyroscope drives the cursor in 2D, so diagonals work. The classifier gates intent, so only deliberate gestures move the cursor. Double-tap toggles control on and off.

## Known limitations

- The sensor rate is capped at 100 Hz by the watch platform.
- Wireless ADB drops when the watch screen sleeps. Streaming does not need ADB.
- The first ~1 s of each recording is not streamed, because the watch is still waiting for the laptop's ping.

## Hybrid mathematical control (non-ML approach, separate from data collection)

The roadmap is in `docs/HYBRID_CONTROL.md`, with steps 0–9. The code lives in `control/`. The watch app, `tools/`, `protocols/` and the Phase 3 apps are not modified.

**Step 0, signal characterisation (redone 2026-12-10 with hybrid-only data):**
- **Recording:** the user asked that the hybrid approach not depend on the ML recordings. `control/record.py` makes its own ~2-min guided recording (REST plus 8 directions) in `data/control_runs/`, and `characterise.py` reads only those, real runs only.
- **Data:** `run_20261210_174044`, physical watch.
- **Sampling:** 99.6 Hz, 2 gaps in 9 290 samples.
- **Noise** (stillest 2 s of REST): σ_acc ≈ 0.07 m/s², σ_gyro ≈ 0.015 rad/s.
- **Gyroscope bias:** up to 0.01 rad/s, about 30°/min if not removed.
- **Gravity tilt:** 9° here vs 26° in an earlier posture.
- **Drift:** 14 m in 15 s with a 1° gravity error.
- **Movements:** every direction shows strong gyroscope activity, but no single watch axis separates the directions. This confirms that a body frame (fusion + calibration) is needed.
- **Tests:** a [SIMULATED] recorder + loader test was added.

**Step 1, live pipeline and safe cursor output (built 2026-12-10):**
- **Files:** `control/stream.py` (live frames through the unchanged receiver, and replay), `control/cursor.py` (SendInput with F8 on/off, F9 emergency stop, speed and step caps, sub-pixel accumulation) and `control/app.py` (status, latency, graphs, test pattern).
- **Tested:** unit tests and a **[SIMULATED]** live-source test (about 100 Hz, gaps flagged). A real P002 replay gave 20 506 frames at a median 10.04 ms with 53 gaps. The app was smoke-tested with that replay.
- **Physical-watch live check (2026-12-10, done):** about 8.5 min, 51 684 frames at 100 fps, 1 gap, latency median 14 ms / p95 24 ms. F8 toggled control and the test pattern drew its square; with control off, the test pattern did nothing. **Step 1 works.** A follow-up fix made the test pattern a clearly labelled automated driver test:
  - **Speed:** exact-pixel moves (no Windows mouse acceleration), 80 px/s by default with a 20–400 px/s slider.
  - **Safety:** it refuses to start while control is OFF, and F8 off, F9 or Stop cancels it for good.
  - **Tests:** 6 new safety tests.
- **Speed cap:** lowered from 2 500 to 600 px/s, with a test (approved by the user).

**Step 2, signal cleaning (built 2026-12-10):**
- **File:** `control/clean.py`. 15 Hz Butterworth low-pass on acc and gyro, a separate >15 Hz tap path for DOUBLE_TAP, gyro bias learnt while still, a first gravity estimate, a STILL/MOVING detector with 150 ms hysteresis (tilt-independent stop test) and a 0–1 movement strength. It does not move the cursor.
- **Dashboard:** raw vs cleaned graphs, tap path, STILL/MOVING light and strength bar in `control/app.py`.
- **Checked on the real hybrid recordings** (`control/analysis/clean_check.py`): REST 93.6 % STILL in the still run; movements 83–100 % MOVING in that run; DOUBLE_TAP 4.2 m/s² in the tap path vs 0.4–0.6 for arm movements; learnt bias ~0.01 rad/s as in Step 0.
- **Tested:** 5 new synthetic tests (filter response, bias, hysteresis at a new tilt, tap impulse, gap reset); all 22 tests pass.
- **Known limit:** with gravity frozen during a movement, wrist rotation pollutes the movement acceleration; Step 3 fusion fixes this.
- **Live check with the watch (2026-12-10, done):** 142 s, 100 fps, 0 gaps, latency median 14 ms. STILL at rest, MOVING during forearm movements and back to STILL within ~0.2 s, DOUBLE_TAP gives clear 5–7.5 m/s² spikes in the tap path. Control stayed OFF.
- **Bug fixed after the live check:** gravity size was taken from the first sample, so a stream starting mid-movement never showed STILL; now compared with standard gravity 9.81 m/s², with a regression test.

**Step 3, sensor fusion (built 2026-12-10):**
- **File:** `control/fusion.py`, a Mahony-style complementary filter (quaternion; gyro step, accelerometer pull on "up" trusted at rest and down-weighted 10× while moving). Outputs movement acceleration with gravity removed through wrist turns, room-frame acceleration (heading re-referenced at each rest, no compass) and roll/pitch.
- **Tested:** 4 synthetic tests (rotation following, 20° turn during a hard movement, wrong start tilt, room-frame push); all 27 tests pass.
- **Real recordings** (`control/analysis/fusion_check.py`): fake acceleration when a movement ends, p95 3.09 → 0.80 and 2.25 → 1.28 m/s² vs Step 2. The direction preview is inconclusive (too few separated movements).
- **Dashboard:** tilt readout and a room-frame acceleration graph.
- **Live check with the watch (2026-12-10, done):** 220 s at 100 fps, 0 gaps. Tilt followed the wrist (roll −130° to +50°). During wrist turns the fake movement acceleration was 4–13 m/s² with Step 2's frozen gravity and 0.4–0.7 m/s² with fusion. Held still at a new tilt: STILL 85–100 %, |lin| ≈ 0.05–0.1 m/s². **Step 3 works.**
- **Next:** Step 4, personal calibration (plan to be approved first).
