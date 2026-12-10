# Hybrid mathematical control (non-ML cursor control)

This is a separate approach from the ML data-collection pipeline. It lives in `control/` and only *reads* the watch stream (through `tools/receiver.py`, unchanged) and recorded data.

The following are not modified by this work:
- the watch app
- the receiver
- the Phase 3 collection apps
- the protocols and data formats

Roadmap:

| Step | Content |
|---|---|
| 0 | Characterise the signals *(done, below)* |
| 1 | Live pipeline and safe cursor *(done)* |
| 2 | Filtering and gravity removal *(done, live-checked, below)* |
| 3 | Sensor fusion (orientation) *(done, live-checked, below)* |
| 4 | Personal calibration |
| 5 | Direction FSM |
| 6 | Cursor mapping: acceleration, gyroscope, hybrid |
| 7 | Fuzzy speed |
| 8 | Adaptive control |
| 9 | Integrated app and user study |

---

## Step 0 – Signal characterisation (redone 2026-12-10 with hybrid-only data)

The hybrid approach uses **its own recordings**, not the ML collection's data.

**Recorder:** `control/record.py` makes a guided recording of about 2 minutes:
- REST for 15 s
- each of the 8 directions for 10 s, moving repeatedly
- a 3-s unlabelled pause between them

Recordings go to `data/control_runs/run_<time>/` (git-ignored), as `raw.csv`, `events.csv` and `info.json`.

**Analysis:** `control/analysis/characterise.py` reads **only** these recordings, real ones only (simulated runs are skipped). The older ML recordings are used only on request, with `--phase3`.

```powershell
.\.venv\Scripts\python -m control.record                      # record (watch must be streaming)
.\.venv\Scripts\python control\analysis\characterise.py       # analyse -> docs/img/hybrid/*.png + out/phase0_results.json
```

**Data used:** two physical-watch runs.
- `run_20261210_174044`: REST and the 8 directions.
- `run_20261210_175011`: REST, the 8 directions and **DOUBLE_TAP**; recorded with the start button, watch worn.

The analysis combines both runs. Tables 0.1–0.4 below show the first run's values. The combined-run numbers, the DOUBLE_TAP result and the updated cut-off advice are in section 0.6.

### 0.1 Sampling

| | Value |
|---|---|
| Median sample interval (from watch timestamps) | **10.04 ms (99.6 Hz)** |
| 99th percentile interval | 10.7 ms |
| Gaps > 50 ms | 2 in 9 290 samples (the watch and laptop were on the same network, with the screen kept awake) |

The controller still uses the real Δt and the gap flags from Step 1.

### 0.2 Hand at rest

The REST span (15 s) was not perfectly still: the gyroscope standard deviation over the whole span was up to 0.18 rad/s. **Sensor noise is therefore measured in the stillest 2 s window**:

| Quantity | x | y | z |
|---|---|---|---|
| Gravity in the watch frame (m/s²) | 1.13 | −1.13 | 9.69 |
| Accelerometer noise σ (m/s²) | 0.063 | 0.071 | 0.068 |
| Gyroscope bias (rad/s) | −0.0085 | 0.0061 | 0.0084 |
| Gyroscope noise σ (rad/s) | 0.019 | 0.012 | 0.014 |

**What this means:**
- **Gravity.** |g| = 9.83 m/s². The watch was tilted about 9° in this posture, compared with 26° in an earlier recording. Tilt changes with posture, so gravity removal must track orientation (Step 3) rather than assume a fixed axis.
- **Noise.** It matches the earlier measurement, about 0.06–0.07 m/s² and 0.012–0.019 rad/s. Thresholds of about 4σ are ≈ 0.27 m/s² and ≈ 0.07 rad/s, to be personalised in Step 4.
- **Gyroscope bias.** It is larger here, up to 0.0098 rad/s on y over the whole span, which would integrate to **about 30°/min**. The bias must be estimated and removed.

### 0.3 Why direct acceleration → cursor fails

![drift](img/hybrid/phase0_drift.png)

Double integration of the REST span (the true displacement is roughly 0):

| Gravity removal | Error after 1 s | Error after 15 s |
|---|---|---|
| subtract the true mean | 3.3 cm | 80 cm (noise and small hand motion) |
| 1° tilt error (+0.17 m/s²) | 5.4 cm | 13.9 m |
| none (subtract 9.81) | 6.8 cm | 6.7 m |

The error grows as ½·b·t². Position must never be integrated over long times. Velocity is integrated only **inside one movement** and reset at rest.

![reach](img/hybrid/phase0_reach_profile.png)

A smooth reach has about **0 acceleration at peak speed** (0.05 m/s² at 57 cm/s), and the motion is a push followed by a brake (±1.75 m/s²). A direct mapping would stop the cursor mid-movement, then move it backwards.

### 0.4 What each direction looks like

![directions](img/hybrid/phase0_directions.png)
![axes](img/hybrid/phase0_axis_response.png)

| Direction | acc RMS x/y/z (m/s²) | gyro RMS x/y/z (rad/s) | acc p95 (m/s²) |
|---|---|---|---|
| FORWARD | 0.44 / 0.54 / 0.46 | 0.21 / 0.12 / 0.31 | 1.88 |
| BACKWARD | 0.60 / 0.53 / 0.29 | 0.22 / 0.15 / 0.41 | 1.89 |
| RIGHT | 0.22 / 0.23 / 0.14 | 0.09 / 0.06 / 0.06 | 0.83 |
| LEFT | 0.46 / 0.54 / 0.40 | 0.28 / 0.15 / 0.50 | 1.63 |
| FORWARD + RIGHT | 0.53 / 0.57 / 0.36 | 0.18 / 0.19 / 0.50 | 1.72 |
| FORWARD + LEFT | 0.43 / 0.51 / 0.50 | 0.44 / 0.24 / 0.50 | 1.47 |
| BACKWARD + RIGHT | 0.35 / 0.50 / 0.40 | 0.30 / 0.26 / 0.24 | 1.37 |
| BACKWARD + LEFT | 0.51 / 0.92 / 0.52 | 0.46 / 0.29 / 0.19 | 1.89 |

**Findings:**
- **Gyroscope activity is strong for every direction:** 0.06–0.50 rad/s RMS, which is 5–40× the noise. Forearm translations rotate the elbow and shoulder, so the gyroscope carries direction information.
- **Strength varies by direction.** RIGHT was the weakest (0.83 m/s² p95) and BACKWARD + LEFT among the strongest (1.89 m/s²). This argues for normalisation (calibration, fuzzy speed).
- **No single watch axis separates the directions.** A single principal axis explains only 48–70 % of the accelerometer variance, and opposite directions (e.g. RIGHT vs LEFT) do not fall on opposite ends of one axis. **The direction must be computed in a body frame** (Step 3 fusion and Step 4 calibration), not from raw watch axes. This confirms the earlier result with independent data.
- **Frequency.** 95 % of the movement power lies below about 7–15 Hz for the strong movements. For weak ones (RIGHT) the noise dominates the spectrum, so a **~15 Hz low-pass** still fits.

### 0.6 Combined runs and DOUBLE_TAP

**Combined runs:**
- **Sampling:** 19 743 samples, 2 gaps.
- **Noise** (stillest 2 s of REST): σ_acc ≈ 0.04–0.06 m/s², σ_gyro ≈ 0.005–0.011 rad/s.
- **Gravity tilt:** 21° in the second run.

**DOUBLE_TAP is a different kind of signal from the arm movements:**
- **Sharp:** the 95th-percentile acceleration is **3.7 m/s²**, about 2× the arm movements.
- **High-frequency:** 95 % of its power lies below **~42 Hz**, against 7–15 Hz for arm movements.
- **Little gyroscope response:** the arm barely rotates.

**Consequence:** the ~15 Hz low-pass used for movements would smear the taps. **Taps need their own detector,** on unfiltered or high-pass acceleration (short impulse pairs), separate from the direction FSM.

### 0.5 Parameters carried forward

| Parameter | Value from Step 0 |
|---|---|
| Sample interval | watch timestamps; median 10.04 ms; gap flag > 50 ms |
| Low-pass cut-off | ~15 Hz |
| Gravity | track orientation (fusion); a fixed axis is wrong (tilt 9°–26° depending on posture) |
| Rest thresholds | ~4σ: ≈ 0.27 m/s² (acc), ≈ 0.07 rad/s (gyro), personalised in Step 4 |
| Gyroscope bias | estimate at rest and remove; up to ~0.01 rad/s (≈ 30°/min if not removed) |
| Integration | only inside a detected movement, with a zero-velocity reset |
| Direction frame | body frame from fusion + calibration |
| DOUBLE_TAP | separate impulse detector on unfiltered / high-pass acceleration (power up to ~40 Hz) |

---

## Step 1 – Live pipeline and safe cursor output (2026-12-10)

**Run it** (uses UDP port 5005, like the collection apps, so run one at a time):

```powershell
.\.venv\Scripts\python -m control.app                    # live watch (Watch IP: last used)
.\.venv\Scripts\python -m control.app --watch 192.168.1.8
.\.venv\Scripts\python -m control.app --replay data\participants\P002\session_001\raw\sensor_stream.csv
```

| File | Role |
|---|---|
| `control/stream.py` | **Frames** for the controller. Live: `LiveSource` wraps the existing `tools/receiver.Receiver` through its `on_sample` hook, with no changes to the receiver. Replay: `replay_frames()` reads recorded CSVs, de-duplicated and sorted by watch timestamp. |
| `control/cursor.py` | Windows `SendInput` (ctypes, no new dependency) with the safety rules below. |
| `control/app.py` | Status window: stream rate, gaps, end-to-end latency, latest acc/gyro values, live graphs, test pattern. |

**Frame model.** A frame is one accelerometer sample paired with the most recent gyroscope sample (zero-order hold). It holds:
- `t_ns`: watch sensor time
- `laptop_ns`: the same instant on the laptop clock, from the receiver's clock offset
- `acc` and `gyro`: (x, y, z)
- `dt`: Δtₖ = tₖ − tₖ₋₁, from the watch timestamps
- `gap`: set when Δt > 50 ms or the held gyro sample is older than 50 ms

Later steps reset their integrators when `gap` is set instead of integrating across missing data. Duplicate or out-of-order accelerometer samples are dropped.

**Latency.** End-to-end latency is `now_ns() − laptop_ns(sample)`: the time from the watch sample to processing on the laptop, both on the laptop clock. In replay it isn't measured, because the recording's clock is not live.

**Cursor safety:**
- **Enable:** nothing moves until the operator presses **F8**, which toggles control. **F9** is an emergency stop and always disables it.
- **Global hotkeys:** both keys are read with `GetAsyncKeyState`, so they work even when the control window is not focused.
- **Limits:** speed is capped (`max_speed`, default 600 px/s, direction kept; lowered from 2500 so nothing can ever exceed 600) and so is the single step per update (`max_step`, 60 px).
- **Sub-pixel accumulation:** fractional motion is carried over, so slow speeds still move smoothly.

  px_k = ⌊r_{k−1} + v·Δt⌋,  r_k = r_{k−1} + v·Δt − px_k

- **Tests:** `dry_run=True` records moves without touching the real cursor.

**Tests** (`tests/test_control.py`, simulated or synthetic data only; the real cursor is never moved):
- Frame pairing, duplicate removal and gap flagging.
- Replay ordering and de-duplication.
- Cursor safety: disabled means no motion, sub-pixel accumulation (100 × 0.5 px = 50 px), the speed cap and the step cap.
- **[SIMULATED]** live source: about 100 Hz frames from the simulated watch, every frame clock-synced, and an injected 0.2-s dropout flagged as a gap.

**Real recording replayed (P002):** 20 506 frames, median Δt 10.04 ms, 53 gaps. This matches Step 0.

**Physical-watch check (to do with the user):**
1. On the watch, tap Start in Gesture Capture, then run `python -m control.app`.
2. The window should show "streaming", about 100 frames/s and the live latency (median expected about 30 ms).
3. Press F8, then *Test pattern*: the cursor traces a square. Press F9 to stop.


### 1.x Live check with the physical watch (2026-12-10)

| Measure | Result |
|---|---|
| Duration | about 8.5 min, 51 684 frames |
| Frame rate | 100 fps |
| Gaps (> 50 ms) | 1 |
| Latency, watch → laptop | median 14 ms, p95 24 ms (about 25 / 100 ms in the first seconds, while the clock offset settled) |
| F8 on/off | works (logged 9 enable/stop cycles) |
| Test pattern | draws the square when control is ON; does nothing when control is OFF |

**Verdict:** the live pipeline and safe cursor output work with the real watch.

### 1.y Test-pattern fix after the live check (2026-12-10)

**Problems reported:**
- The test pattern moved the cursor by itself.
- It moved far too fast.

**Causes found:**
1. **Too fast:**
   - The cursor was moved with *relative* `SendInput` mouse events. Windows applies "Enhance pointer precision" (mouse acceleration) to these; it is on on this laptop (`MouseSpeed=1`). So each event was enlarged beyond the requested pixels, and the larger the event, the larger the enlargement.
   - The nominal speed was also high: 300 px/s, a full side in 1 s.
   - Irregular UI ticks (graph redraws) made some steps bigger, and so more accelerated.
2. **Moved "regardless of the hand":**
   - The test pattern is an automated driver test that never uses the watch. This was not labelled clearly.
   - Pressing it while control was OFF still started its timer, so turning F8 on within the next few seconds made the cursor move "by itself".
   - F8-off did not cancel it, so F8-on resumed it mid-square.

**Fixes (`control/cursor.py`, `control/app.py`):**
- **Exact cursor moves:** the cursor is moved by exact pixels (`GetCursorPos` + `SetCursorPos`), so Windows pointer speed and acceleration no longer apply.
- **Clear label:** the pattern sits in a box labelled "Automated cursor-driver test – NOT hand control (the watch is not used)".
- **Slower and adjustable:** the default speed is **80 px/s** (200 px square, 2.5 s per side). A slider sets 20–400 px/s, never above the speed cap (now 600 px/s). A UI stall advances at most 50 ms, so no jumps.
- **Safe start and stop:**
  - The pattern **refuses to start while control is OFF**.
  - **F8 off, F9 or "Stop test pattern" cancels it at once and for good;** it never resumes, and a new start is needed.
  - Any movement while control is OFF is still blocked in the cursor driver itself.
- **Tests:** 6 new tests cover the slow default and clamped slider, refusal while OFF, F9 stop without resume, F8-off stop, the stop button, square closure, and the stall cap.

---

## Step 2 – Signal cleaning (2026-12-10)

`control/clean.py`: one `Cleaner` per stream, fed Frames in time order. It only produces cleaned signals; **nothing in this step moves the cursor**. The control app shows them live.

**1. Movement low-pass (15 Hz).** 2nd-order Butterworth, bilinear transform at the nominal 100 Hz, applied to acceleration and gyroscope:

  K = tan(π·f_c/f_s),  b₀ = K²/(1+√2K+K²), b₁ = 2b₀, b₂ = b₀,  a₁ = 2(K²−1)/(…), a₂ = (1−√2K+K²)/(…)
  y_k = b₀x_k + b₁x_{k−1} + b₂x_{k−2} − a₁y_{k−1} − a₂y_{k−2}

Unity gain at DC, −3 dB at 15 Hz, a 5 Hz movement passes (> 0.9) and 40 Hz is cut (< 0.2). Delay ≈ 15 ms. The filter starts in steady state and **restarts at every gap**, so it never smooths across missing data.

**2. Tap path.** tap = |a_raw − a_lp|, the part above ~15 Hz. DOUBLE_TAP lives up to ~42 Hz (Step 0), so the movement filter would smear it; this second path keeps it for the later tap detector.

**3. STILL / MOVING detector** (hysteresis, thresholds ≈ 4σ of the Step 0 noise):
- d = | |a_lp| − 9.81 |, the tilt-independent acceleration change (standard gravity; this watch reads 9.83 at rest), and ω = |gyro − bias|.
- STILL → MOVING at once when d > 0.3 m/s², |a_lp − g| > 0.3 m/s² (a push across gravity barely changes |a|) or ω > 0.1 rad/s.
- MOVING → STILL only after **150 ms** with d < 0.3 and ω < 0.1. Only tilt-independent checks are used here, because the hand usually ends a movement at a new tilt and g is then out of date.

**4. Gyro bias.** While STILL, a running average b ← b + (Δt/2 s)(ω_lp − b); the output is ω_lp − b. This removes the ≈ 0.01 rad/s offset (≈ 30°/min if integrated).

**5. First gravity estimate.** While STILL, g ← g + (Δt/0.3 s)(a_lp − g); on entering STILL, g is reset to the current a_lp (the new resting tilt). Movement acceleration a_lin = a_lp − g, with g frozen while moving. **Limitation:** turning the wrist by 20° during a movement alone adds ≈ 3.4 m/s² to a_lin; Step 3 (fusion) tracks gravity through the movement.

**6. Movement strength** (0 when STILL): s = min(1, max(d / 1.0 m/s², ω / 1.2 rad/s)). The scales are the 95th percentiles while MOVING in the hybrid recordings. a_lin is deliberately *not* used, because of the tilt limitation above. This is a first value for the later fuzzy speed (Step 7).

**Check on the real hybrid recordings** (`control/analysis/clean_check.py`, each run cleaned as one continuous stream):

| Label | % STILL, run 175011 | % STILL, run 174044 | Strength median (175011) | Tap path p95 (175011) |
|---|---|---|---|---|
| REST | **93.6** | 25.7 | 0.00 | 0.17 m/s² |
| FORWARD | 9.2 | 24.0 | 0.30 | 0.47 |
| BACKWARD | 7.3 | 23.9 | 0.37 | 0.42 |
| RIGHT | 5.9 | 40.8 | 0.64 | 0.41 |
| LEFT | 0.1 | 8.0 | 0.72 | 0.61 |
| FORWARD + RIGHT | 2.6 | 50.5 | 0.56 | 0.42 |
| FORWARD + LEFT | 8.5 | 8.2 | 0.38 | 0.53 |
| BACKWARD + RIGHT | 5.3 | 17.2 | 0.40 | 0.50 |
| BACKWARD + LEFT | 16.8 | 1.8 | 0.51 | 0.46 |
| DOUBLE_TAP | 6.3 | – | 0.36 | **4.20** |

- **REST:** 93.6 % STILL in the run where the hand was really still. In run 174044 the REST span was not still (Step 0 already found gyro σ up to 0.18 rad/s there), and the detector correctly reports movement.
- **Movements** read MOVING 83–100 % of the time in run 175011 (50–98 % in run 174044); the STILL frames are the pauses between repetitions.
- **Taps survive:** in the tap path DOUBLE_TAP reaches 4.2 m/s² (p95), about 8× the arm movements (0.4–0.6).
- **Gyro bias** learnt by the end of the runs: (−0.006, 0.007, 0.003) and (−0.015, 0.005, 0.010) rad/s, the same size as in Step 0.

**Dashboard** (`python -m control.app`, live or `--replay data\control_runs\run_…\raw.csv`): raw (faint) vs cleaned acceleration and gyroscope, the tap path, a **STILL / MOVING** light and a movement-strength bar. The console log every ~2 s adds STILL/MOVING, strength and the current bias.

**Tests** (`tests/test_control.py`, `Step2CleanTests`, synthetic 100 Hz frames): 5 Hz passes and 40 Hz is cut; the bias is learnt and removed; still → push → still at a **new tilt** with no flicker, gravity re-learnt; a tap impulse survives in the tap path; a gap restarts the filters and the still detection.

**Live check (to do with the user):** run `python -m control.app` with the watch streaming. Expected: STILL with the hand resting, MOVING during each movement and back to STILL within ~0.2 s after, the strength bar following the movement size, and clear spikes in the tap path for DOUBLE_TAP.

### 2.x Live check with the physical watch (2026-12-10)

Run with Control OFF and the test pattern off the whole time (confirmed in the log). Sequence: rest, forearm forward/back ×5, rest, DOUBLE_TAP ×3, rest.

| Measure | Result |
|---|---|
| Duration | 142 s, 14 134 frames, 100 fps, 0 gaps |
| Latency | median 14 ms, p95 ≈ 23 ms |
| Resting | STILL, strength 0.00 |
| Forearm movements | MOVING (strength 0.2–1.0), back to STILL ≈ 0.2 s after stopping |
| DOUBLE_TAP | clear paired spikes of 5–7.5 m/s² in the tap path vs ≈ 0.5–1 m/s² for arm movement |

**Bug found and fixed:** |g| was taken from the first sample. When the stream starts mid-movement (here |a| = 9.47), d never drops below 0.3 and STILL never appears; replaying this recording from its first sample gave MOVING for all 142 s. The detector now compares |a_lp| with standard gravity (9.81 m/s²). Regression test: `test_still_found_when_stream_starts_mid_movement`. The recording checks above changed by under 3 points.

**Note for Step 4:** while resting, small hand motions above 0.1 rad/s give brief MOVING blips; personal calibration will tune the thresholds.

---

## Step 3 – Sensor fusion (2026-12-10)

`control/fusion.py`: `Fusion.update(frame, clean)` takes each frame with its Step 2 output. **It does not move the cursor.**

**Why.** Step 2 froze gravity during a movement, so a 20° wrist turn alone left ≈ 3.4 m/s² of fake movement acceleration. Fusion tracks the watch's orientation through the movement.

**Filter (Mahony-style complementary filter, unit quaternion q: watch frame → room frame, room z up):**
- **Gyro step:** q ← q ⊗ exp(½ (ω + k·e) Δt), with ω the drift-free gyroscope from Step 2.
- **Accelerometer correction:** v = R(q)ᵀ(0, 0, 1) is "up" as the filter believes it, in the watch frame. â = a_lp/|a_lp| is up as measured. e = â × v rotates v towards â.
- **Trust:** k = K_p · max(0, 1 − | |a_lp| − 9.81 | / 1 m/s²) · (1 when STILL, 0.1 when MOVING), K_p = 1 s⁻¹ (time constant ≈ 1 s at rest, ≈ 10 s while moving). A push across gravity barely changes |a| but would tilt "up", so during movements the gyroscope carries the orientation. After Step 2 bias removal it drifts ≈ 0.3°/s, small over a 1–2 s movement.
- **Start / gaps:** q is set from gravity alone (shortest rotation of the measured up onto room z).

**Outputs:**
- lin = a_lp − 9.81·v: movement acceleration in the watch frame, correct while the wrist turns.
- lin_room = R_z(−ψ_ref)·R(q)·lin: the same in a room frame (z up, x = the heading the watch x-axis had at the last STILL moment).
- roll = atan2(v_y, v_z), pitch = atan2(−v_x, √(v_y² + v_z²)), in degrees.

**Limit: no compass.** The stream has no magnetometer, so heading (yaw) is relative only. It is re-referenced each time the hand comes to rest, so each movement is measured relative to how the arm rested just before it. Step 4 calibration maps this frame onto the user's forward/back/left/right. If the watch x-axis points nearly straight up at rest, that heading reference is poorly defined.

**Tests** (`Step3FusionTests`, synthetic motion from a known true orientation):
- a 0.5 rad/s turn for 1 s is followed (roll 28.6°) with < 0.15 m/s² fake acceleration;
- a 20° turn during a hard ±3 m/s² movement leaves < 0.4 m/s² error (Step 2 would leave ≈ 3.4);
- a wrong start tilt (25°) is corrected by gravity at rest;
- a push along room x after resting at 30° tilt appears as +x in lin_room, with nothing sideways or vertical.

**Check on the real hybrid recordings** (`control/analysis/fusion_check.py`): fake acceleration on the last MOVING frame before STILL, when the hand has stopped:

| Run | Movement ends | Step 2 median / p95 (m/s²) | Step 3 median / p95 (m/s²) |
|---|---|---|---|
| 174044 | 76 | 0.25 / **3.09** | 0.30 / **0.80** |
| 175011 | 90 | 0.32 / 2.25 | 0.37 / 1.28 |

- The large errors after wrist turns (p95) drop by 1.8–3.9×. The medians stay at ≈ 0.3 m/s², which is the STILL threshold itself (the detector declares STILL when the change falls below 0.3).
- **Direction preview (not direction detection):** the first-push direction per movement in the room frame was computed, but there are only 1–8 separate movements per direction (repetitions run into each other without a STILL pause), so it is inconclusive. Step 4's calibration recording, with a pause between repetitions, is needed for that.

**Dashboard:** tilt (roll, pitch) and a fourth graph: movement acceleration in the room frame (forward = heading at last rest, left, up). In a replay, a ≈ 90° wrist rotation (acc y swinging to −10 m/s²) shows as only ±3 m/s² in the room frame. The console log adds roll and pitch.

### 3.x Live check with the physical watch (2026-12-10)

Watch worn, Control OFF throughout. Sequence: rest, slow wrist turn of about 45° (and larger turns while repositioning), held, forearm forward/back, rest, DOUBLE_TAP.

| Measure | Result |
|---|---|
| Duration | 220 s, 21 868 frames, 100 fps, 0 gaps, latency median 14 ms |
| Tilt readout | followed the wrist: roll from about −130° to +50° |
| Fake acceleration during wrist turns (\|lin\| median per 5 s window) | **Step 2 (gravity frozen): 4–13 m/s²; Step 3 (fusion): 0.4–0.7 m/s²** |
| Held still at a new tilt (45°–90°) | STILL 85–100 %, \|lin\| ≈ 0.05–0.1 m/s² |
| DOUBLE_TAP | visible tap-path spikes of 3–4 m/s² |

**Verdict:** fusion removes gravity through wrist turns of up to ≈ 130°, where Step 2 left up to 18 m/s² of fake movement. Step 3 works with the real watch.
