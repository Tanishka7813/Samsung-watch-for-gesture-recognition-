# Project status

Last updated: 2026-12-10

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

**Tested (automated, simulated watch):**
- labelling and file layout
- a lost packet is marked warn
- a disconnect is marked fail and re-queued
- redo
- the simulated flag

**Tested (manual):** the GUI opens and streams from the simulator. A matplotlib 3.11 bug in the recording shade was found and fixed.

**Pending:**
- An end-to-end session with the physical watch, to confirm data comes from the watch, not the simulator.
- Then data collection: the author plus 10–20 participants.

## Phase 4: model training (planned)

Windowing, features, a classifier, and evaluation per participant (leave-one-participant-out).

## Phase 5: live recognition and cursor control (planned)

The gyroscope drives the cursor in 2D, so diagonals work. The classifier gates intent, so only deliberate gestures move the cursor. Double-tap toggles control on and off.

## Known limitations

- The sensor rate is capped at 100 Hz by the watch platform.
- Wireless ADB drops when the watch screen sleeps. Streaming does not need ADB.
- The first ~1 s of each recording is not streamed, because the watch is still waiting for the laptop's ping.
