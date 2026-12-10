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
| 1 | Live pipeline and safe cursor |
| 2 | Filtering and gravity removal |
| 3 | Sensor fusion (orientation) |
| 4 | Personal calibration |
| 5 | Direction FSM |
| 6 | Cursor mapping: acceleration, gyroscope, hybrid |
| 7 | Fuzzy speed |
| 8 | Adaptive control |
| 9 | Integrated app and user study |

---

## Step 0 – Signal characterisation (2026-12-10)

To regenerate the numbers and plots:

```powershell
.\.venv\Scripts\python control\analysis\characterise.py
```

This writes `control/analysis/out/phase0_results.json` (git-ignored) and `docs/img/hybrid/*.png`. Run `characterise.py --selftest` to check the maths on synthetic signals.

**Data used.** Only real recordings with the physical watch were used:
- `P002/session_001`: 15-s blocks of each direction, REST and DOUBLE_TAP.
- `P004/session_001`: 5 FORWARD repetitions.

Simulated sessions are excluded.

### 0.1 Sampling

| | Value |
|---|---|
| Median sample interval (from watch timestamps) | **10.04 ms (99.6 Hz)** |
| 99th percentile interval | 30.2 ms |
| Gaps > 50 ms (Wi-Fi packet loss) | 51 in 15 739 samples |

The controller must use the real Δt from timestamps and handle gaps. It must not assume a fixed 10 ms.

### 0.2 Hand at rest (REST block)

| Quantity | x | y | z |
|---|---|---|---|
| Accelerometer mean = gravity in the watch frame (m/s²) | 2.60 | −3.40 | 8.85 |
| Accelerometer noise σ (m/s²) | 0.061 | 0.065 | 0.059 |
| Gyroscope bias (rad/s) | −0.0028 | −0.0005 | −0.0031 |
| Gyroscope noise σ (rad/s) | 0.017 | 0.012 | 0.017 |

**What this means:**
- **Gravity.** |g| = 9.83 m/s², spread over all three axes, because the watch is tilted about 26° from flat on the wrist. Gravity removal therefore has to know the orientation; subtracting 9.81 from z is not enough.
- **Thresholds.** Movement thresholds should be multiples of σ, for example 4σ_a ≈ 0.25 m/s² and 4σ_ω ≈ 0.07 rad/s. They will be personalised in Step 4.

### 0.3 Why direct acceleration → cursor fails

![drift](img/hybrid/phase0_drift.png)

**Integration drift.** The hand is still, so the true displacement is 0. Double-integrating the measured acceleration gives:

| Gravity removal | Error after 1 s | Error after 15 s |
|---|---|---|
| perfect (subtract the true mean) | 0.13 cm | 16 cm (noise alone) |
| 1° tilt error (leaks g·sin 1° ≈ 0.17 m/s²) | 8.8 cm | 18 m |
| none (subtract 9.81 from z) | 48 cm | 102 m |

The error grows as ½·b·t² for any residual bias b. Position must never be integrated over long times. Velocity is integrated only *inside* one detected movement and reset at rest (zero-velocity update).

**Gyroscope drift.** If the bias is not removed, the integrated angle drifts 9–10 °/min (x, z). The bias is estimated at rest and updated continuously.

![reach](img/hybrid/phase0_reach_profile.png)

**Constant velocity is invisible.** One smooth 30-cm reach (minimum-jerk profile) reaches 57 cm/s at mid-movement, where the acceleration is only 0.05 m/s², below the noise floor. Acceleration is a push (+1.75 m/s²) followed by a brake (−1.75 m/s²).

A direct mapping acceleration → cursor velocity would therefore:
1. stop the cursor at peak hand speed, and
2. move it backwards during the brake.

Steps 3, 5 and 6 address this with fusion, an FSM that suppresses the brake/return lobe, and in-movement velocity.

### 0.4 What each direction looks like

![directions](img/hybrid/phase0_directions.png)
![axes](img/hybrid/phase0_axis_response.png)

The tables are RMS of gravity-free acceleration and of the gyroscope per watch axis. Full numbers are in `phase0_results.json`.

**Findings:**
- **Gyroscope signal during translation.** Every direction produces clear gyroscope activity (0.1–0.36 rad/s RMS, 5–20× the noise). Natural forearm translations involve elbow and shoulder rotation, so the gyroscope is useful, not just the accelerometer.
- **Movement strength varies a lot.** The 95th-percentile linear acceleration per direction ranges from 0.9 m/s² (RIGHT) to 3.1 m/s² (BACKWARD). Fixed gains would not suit every direction, so sensitivity needs to be normalised (calibration, fuzzy speed).
- **Frequency content.** 95 % of the movement power lies below 5–13 Hz. A low-pass cut-off around **15 Hz** removes noise without distorting movements.
- **Axes in the watch frame are not consistent across directions.** For example, RIGHT and LEFT do not lie on opposite ends of one axis, and a single principal axis explains only 54–83 % of the variance.

  This is the central result of Step 0. With the watch tilted on the wrist and free arm posture, the raw watch axes do **not** correspond to forward/right. Direction must be computed in a **body frame**, obtained from sensor fusion (Step 3) and per-person calibration of the forward and right axes (Step 4).

  Caveat: P002 was recorded in the early 15-s block protocol with free, repeated movements. A short, controlled calibration recording is needed to measure the axes precisely (Step 4).

### 0.5 Parameters carried forward

| Parameter | Value from Step 0 |
|---|---|
| Sample interval | use watch timestamps; median 10.04 ms; handle gaps > 50 ms |
| Low-pass cut-off for movement | ~15 Hz |
| Gravity estimate (until fusion) | low-pass ~0.3 Hz; to be replaced by the orientation filter |
| Rest thresholds | ~4σ: ≈ 0.25 m/s² (acc), ≈ 0.07 rad/s (gyro), personalised later |
| Gyroscope bias | estimated at rest; ≈ 0.003 rad/s |
| Integration | only inside a detected movement, with a zero-velocity reset |
| Direction frame | body frame (fusion + calibration), not raw watch axes |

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
- **Limits:** speed is capped (`max_speed`, default 2500 px/s, direction kept) and so is the single step per update (`max_step`, 60 px).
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
