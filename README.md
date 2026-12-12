# Samsung Galaxy Watch gesture recognition and cursor control

This project moves a PC cursor with wrist and hand gestures made while wearing a Samsung Galaxy Watch6 Classic (Wear OS).

It has two parts:
- **Watch app:** streams accelerometer and gyroscope data over Wi-Fi.
- **Laptop tools:** receive the stream, collect labelled gesture data from participants and, in later phases, train a recognizer and drive the cursor.

Gestures: Right, Left, Up, Down, the four diagonals, Double-tap, and None (no gesture).

## Repository layout

```
app/              Wear OS app (Kotlin, Jetpack Compose for Wear OS)
tools/            Laptop tools (Python)
  receiver.py       live stream receiver: discovery, clock sync, loss/latency, live plot
  collect.py        labelled data collection GUI, per repetition (Phase 3)
  block_session.py  data collection app (default: 2 min per gesture, GESTURE/RELAX loop; also 15-rep and 15-min block modes)
  studio.py         Collection Studio: gesture reps, free activity and dot following for many participants (+ studio_gui, studio_plan, studio_live)
  make_demo_gif.py  phone video -> demos/<LABEL>.gif clip for the Studio
  hand_demo.py      animated hand demonstrations shown before every rep
  check_dataset.py  dataset quality re-check
  check_csv.py      quality check for CSVs recorded on the watch
  fake_watch.py     protocol-accurate watch simulator (tests only)
control/          hybrid mathematical (non-ML) cursor control - separate approach, see docs/HYBRID_CONTROL.md
protocols/        block-session protocols (JSON: sequence, block length, total, breaks)
tests/            Python test runner (self-tests with the simulator)
docs/             SETUP.md, ARCHITECTURE.md, GESTURE_PROTOCOL.md
```

## Quick start

1. **Build and install the watch app.** See [docs/SETUP.md](docs/SETUP.md).
2. **Set up the laptop tools:**
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python -m pip install -r requirements.txt
   ```
3. **See the live stream:**
   1. On the watch, open **Gesture Capture** and tap **Start**.
   2. On the laptop, run:
      ```powershell
      .\.venv\Scripts\python tools\receiver.py --plot
      ```
4. **Collect labelled data:**
   ```powershell
   .\.venv\Scripts\python tools\collect.py
   .\.venv\Scripts\python tools\check_dataset.py
   ```
   Main data collection (2 minutes per gesture, GESTURE → RELAX → same gesture, ≥15 valid repetitions;
   output in `data\participants\`):
   ```powershell
   .\.venv\Scripts\python tools\block_session.py
   ```
   15 repetitions per gesture with RESET instead:
   ```powershell
   .\.venv\Scripts\python tools\block_session.py --protocol protocols\reps_default.json
   ```
   For 15-minute time-based blocks instead:
   ```powershell
   .\.venv\Scripts\python tools\block_session.py --protocol protocols\block_default.json
   ```
5. **Collection Studio** (gesture reps, free activity, dot following; output in `data\participants\`):
   ```powershell
   .\.venv\Scripts\python tools\studio.py --watch <watch IP>
   ```
   Without `--watch` it tries broadcast discovery. To practise without a watch, start the simulator in another terminal, then the Studio:
   ```powershell
   .\.venv\Scripts\python tools\fake_watch.py
   .\.venv\Scripts\python tools\studio.py --watch 127.0.0.1
   ```
   With a `127.x` watch IP and no `--root`, the Studio writes into a new temp folder (it prints the path), so practice sessions and test participants never reach `data\participants`. Sessions recorded from a `127.x` watch are marked `simulated` and are excluded from the combined training file. Self-test (about 25 s, no window): `tools\studio.py --selftest`. Gesture clips: `tools\make_demo_gif.py <video> <LABEL>`. Details: [docs/GESTURE_PROTOCOL.md](docs/GESTURE_PROTOCOL.md#collection-studio-2026-12-11).
6. **Run the tests:**
   ```powershell
   .\.venv\Scripts\python -m unittest discover tests
   .\gradlew.bat testDebugUnitTest
   ```

The watch and the laptop must be on the same Wi-Fi network. ADB is only needed to install the app.

## Roadmap

| Phase | Content | Status |
|---|---|---|
| 1 | Wear OS sensor capture app | done, tested on the watch |
| 2 | Live Wi-Fi streaming to the laptop | done, tested on the watch |
| 3 | Labelled data collection: 2 min per gesture with RELAX (default), 15 reps with RESET, 15-min blocks | built and tested with the simulated watch; real-watch test pending |
| 4 | Feature extraction and model training (ML) | planned |
| 5 | Live recognition and cursor control | planned |
| H | Hybrid mathematical control (non-ML): fusion, calibration, FSM, fuzzy, adaptive | Steps 0–1 done (live pipeline, safe cursor); Step 2 (signal cleaning) done and live-checked; Step 3 (sensor fusion) done and live-checked; see [docs/HYBRID_CONTROL.md](docs/HYBRID_CONTROL.md) |

The gesture definitions and demonstrations are described in [docs/GESTURE_PROTOCOL.md](docs/GESTURE_PROTOCOL.md).

![Gesture demonstrations](docs/img/demo_sheet.png)

See [PROJECT_STATUS.md](PROJECT_STATUS.md) for details, and [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the protocol and data formats.

## Data and privacy

Recordings and participant data (`data/`) are never committed. The Collection Studio stores each participant under `<ID>_<Name>` (e.g. `P1_Tanishka`). The ID stays the key inside every file. Earlier tools used anonymous IDs only (P001, …).
