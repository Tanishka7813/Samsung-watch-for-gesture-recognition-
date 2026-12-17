# Designing the collection dashboard for multifunctional use (cursor, prosthetics, and more)

Date: 2026-12-16. Sources: the papers in the NotebookLM notebook, re-read from their full text. They are listed in `2026-12-14-notebooklm-papers-gesture-map.md` §3. Each point here names the paper it comes from. Points marked **(practice)** are common good practice and are not in these papers.

**Hardware:**
- **Galaxy Watch:** accelerometer + gyroscope at about 100 Hz, over Wi-Fi.
- **EMG band:** NPG Lite, 3 EMG channels at 500 Hz plus a 200 Hz accelerometer, over Bluetooth.

**Today's Studio:**
- **Modes:** REPS, DOT and FREE.
- **Postures:** sitting, standing and walking.
- **Records:** the watch only.

---

## 1. The core idea: record movements, not applications

Use one dataset for all six applications, not one per application.

| Principle | Why |
|---|---|
| **Name each label after what the body did** (`HAND_CLOSE`, `WRIST_FLEXION`), never after what it means (`LEFT_CLICK`, `POWER_GRIP`). | The same fist is a click for the cursor, a power grip for a prosthesis, and a "grab" in a game. Store the meaning for each application in a separate map, the way `actions` in `protocols/studio_gestures.json` does today. That map then holds one column per application. |
| **Collect a shared core of movements once, then add small modules for each application.** | Every application needs rest, hand close/open, wrist flexion/extension and forearm rotation. Only the extras differ: drawn shapes for the cursor, force tiers for prostheses, signs for ISL. |
| **Record EMG and motion together, with the same labels and the same clock.** | The papers split the work between the sensors. The accelerometer and gyroscope carry orientation and trajectory; EMG carries hand shape and force (Zhang 2011). Fusion only works if both streams are labelled on one timeline. |

## 2. What the papers say about collecting data

| Finding | Source | What the dashboard must do |
|---|---|---|
| Subjects followed an **on-screen prompt and a beeper**. | Zhang 2022 (compound motion: 4 gestures × 5 wrist angles × 3 strength levels = 60 trials) | Show a visual cue with a countdown **and** a sound at GO (the Studio already beeps at GO). |
| 10–15 repetitions per gesture is the norm. | Zhang 2011 (12 per word); EMG+IMU framework (15 × 50 people); others 10 | Keep 15 reps (the current Studio). |
| **Arm position changes EMG.** Train in **at least 3 arm positions**. Without this, adding the accelerometer can make results worse. | Kyranou (Khushaba: 5 positions, 3 are enough; Fougner; Geng; Radmand) | Repeat the core gestures in 3 arm positions within one session. |
| **Wrist angle × gesture × strength** can be decoded together. | Zhang 2022 | For prostheses, record each hand state at 3 strength levels (and, later, at different wrist angles). |
| Grip **force levels**: a slow triangle force profile tracked on screen worked best. Levels 1 and 3 separate at 97.65 %. | Xu 2022 | A live force bar with a target line (e.g. 20 / 50 / 80 % of MVC). |
| **Fatigue** raises amplitude and lowers the median frequency. Studies avoid it by **keeping trials short and resting enough between them**. | Kyranou | Short reps, rest between blocks, and a fatigue watch (median frequency per block). |
| **Accuracy drops across days** (about −4 %/day) and when the band is re-worn (about −6 to −30 %). | Kyranou (Hargrove; Liu, 5 days) | Several sessions on different days, taking the band off and putting it back on between them. Record exactly where the band sits. |
| **Each new session needs calibration:** 1 repetition per class (Khushaba), plus an MVC check. | Kyranou | A 2-minute calibration block at the start of every session. |
| Without calibration, a new user can drop to about 52 % (Castellini); 29.1 % in our own HMM data. | Kyranou; `HMM_EMG_Project` | Always store the participant ID and the session, so results can be split by user. |
| A separate **"no gesture"** class (everyday movements) is needed, apart from REST. | Tran 2020; Zheng review | Keep the FREE mode, and use it for every application. |
| Report accuracy **within a session, after re-wearing the band, and on new users** separately. | Zheng review §4 | The data layout must make these three splits easy (participant / day / wear number). |
| Muscle strength for rehabilitation: 10 reps per person, MVC-normalised. | Wang 2024 (15 people × 10 shoulder flexions) | A rehab module with MVC-normalised effort and range of motion. |
| EMG should be sampled at **≥ 1 kHz**; below about 500 Hz accuracy falls. | Zheng review §3 | **Our band runs at 500 Hz.** Note it in the metadata, and check later whether the firmware can go higher. |

## 3. Session flow (the order of the screens)

```
1 Setup  →  2 Signal check  →  3 Calibration  →  4 Core blocks  →  5 Application modules  →  6 Negatives  →  7 Wrap-up
```

1. **Setup** (about 2 min)
   - **Participant:** ID, name, age, sex, dominant hand, and **limb status** (healthy / amputee level / stroke side). Prosthetics and rehab need the last one.
   - **Band:** which arm, and its distance from the elbow crease in cm. Draw a pen mark on the skin at the band's edge and record it. Also record the firmware and the battery level.
   - **Watch:** which wrist, and its IP address.
   - **Posture:** sitting / standing / walking.
   - **Day number and wear number:** 1st, 2nd … time the band was put on.
2. **Signal check** (30 s)
   - Live EMG for the 3 channels, with each channel's RMS level.
   - Watch status, packet loss and the band battery.
   - A green / red light per channel. Red means a flat signal, clipping, or strong 50 Hz hum.
   - Recording cannot start while a channel is red **(practice)**.
3. **Calibration** (about 2 min)
   - Rest baseline: 5 s.
   - **MVC:** 3 s of maximum effort for close, open, flexion and extension, with 3 s rest between each.
   - **One repetition of each core gesture** (Khushaba).
   - The MVC values set the targets on the force bar and the threshold of the onset gate.
4. **Core blocks** (shared by every application)
   - Rest, hand close, hand open, wrist flexion, wrist extension, pronation, supination, co-contraction. 15 reps each.
   - The core is repeated in **3 arm positions**:
     - **P1:** arm hanging by your side.
     - **P2:** elbow at 90°, forearm forward.
     - **P3:** arm raised forward.
5. **Application modules** (tick the ones this person needs)

   | Module | Content |
   |---|---|
   | Cursor | DOT following (continuous movement); flicks, double pinch, double rotation, drag (fist hold) |
   | Prosthetics | Close at light / medium / hard (force bar); hold-open and hold-close over 1.5 s; double close / double open triggers; grip choice by orientation (close with palm down / thumb up / palm up / arm hanging) |
   | Game | Fast repeated reps (reaction time); short holds |
   | Sign language | The `ISL_*` signs |
   | Robot | Same as prosthetics, plus forearm tilt directions |
   | Rehab | MVC-normalised slow force tracking (triangle profile); range of motion with the watch; reps until the median frequency drops (fatigue) |

6. **Negatives**: FREE mode (typing, mouse, drinking, phone, talking, walking). Every application needs them.
7. **Wrap-up**:
   - The participant rates **fatigue (0–10)** and **comfort**.
   - The band is checked for slipping: is it still on the pen mark?
   - The dashboard shows a per-block quality summary and lists the reps to redo.

**Length:** keep one session to **at most about 30–40 min**. Spread modules over days rather than making one long session (Kyranou, fatigue). A practical split:
- **Day 1:** core + cursor.
- **Day 2:** core + prosthetics.
- **Day 3:** core + rehab / signs.

Repeating the core every day gives the across-days test for free.

## 4. Screen layout

```
┌──────────────────────┬─────────────────────────────────────────────┬────────────────────────┐
│ SESSION              │  CUE                                        │ LIVE SIGNALS           │
│ P3_Asha · Day 2      │                                             │ EMG ch0 ▁▂▇▅▂▁  ● ok   │
│ Wear 2 · Sitting     │        HAND CLOSE  (light)                  │ EMG ch1 ▁▁▆▄▁▁  ● ok   │
│ Arm pos: P2 elbow 90°│        rep 7 / 15                           │ EMG ch2 ▁▂▅▃▂▁  ● ok   │
│                      │             3 · 2 · 1 · GO ♪                │ Watch acc/gyro  ● 99 Hz │
│ BLOCKS               │   [ force bar ▓▓▓▓░░░░ target ─ 20 % MVC ]  │ Band acc        ● 199 Hz│
│ ✓ Setup              │   "Close your hand gently, as if holding    │ Battery 78 %  Loss 1 %  │
│ ✓ Signal check       │    an egg, then relax."                     │ Fatigue (MDF) ▬▬▬▬▬▬▬▬▬ │
│ ✓ Calibration        │                                             │                        │
│ ▶ Core · P2          │                                             │ Rep quality: ✓✓✓✓✓✗✓   │
│ ○ Core · P3          │                                             │ (✗ = no EMG onset)     │
│ ○ Prosthetics        │                                             │                        │
│ ○ Negatives          │                                             │                        │
├──────────────────────┴─────────────────────────────────────────────┴────────────────────────┤
│ [Pause] [Redo rep] [Skip block] [End early]            Application map: cursor=Left click,    │
│                                                         prosthesis=Power grip, game=Grab      │
└────────────────────────────────────────────────────────────────────────────────────────────────┘
```

What each part is for:

| Part | Contents | Why it is there |
|---|---|---|
| Left | Session facts and a **block checklist** with progress | One session covers several modules, so the operator needs to see where they are |
| Centre | One gesture at a time: name, rep count, countdown **plus a beep**, a one-line instruction, and the **force bar** when force matters | Zhang 2022: prompt and beeper. Xu 2022: force tracking. |
| Right | **Live signals and quality** for both devices: per-channel EMG, watch and band rates, battery, packet loss, a fatigue trend, and a tick or cross per rep | Bad reps are caught while the person is still there. Kyranou: fatigue and drift. |
| Bottom | Controls, plus the **application map** for the current gesture (what it will mean in each application) | Shows that one label serves every application, without changing the label |

## 5. What to store, so one dataset serves every application

```
data/P3_Asha/Session_4/
  raw/watch.csv            (t, ax, ay, az, gx, gy, gz)
  raw/band_emg.csv         (emg_index, t_s, ch0..ch2)      ← from tools/band
  raw/band_imu.csv
  metadata/session_metadata.json   participant, limb status, arm, band position cm, wear #, day #,
                                   posture, firmware, sample rates, MVC per gesture, battery, fatigue score
  metadata/blocks.csv      one row per rep: label, module, arm_position, force_level, start/end (one clock),
                           quality flags (onset found, clipped, packet loss), redo
  metadata/sync.csv        clock offset between watch and band
protocols/application_maps.json    label → action for cursor / prosthesis / game / robot / rehab / ISL
```

**Synchronising the two devices:**
- **Markers:** the band's firmware lists `MARK` and `SYNC` commands (`band_cli.py info`, HELP line). The Studio can send `MARK` at every GO, so each rep boundary is written into the band's own stream.
- **Tap check:** add a **sharp wrist tap** at the start and the end of each session **(practice)**. It shows as a spike in both accelerometers, which checks the alignment.

## 6. What this means for the current Studio

| Already there | Missing |
|---|---|
| REPS with countdown, instruction, a beep at GO, 15 reps, redo, pause | **Band recording inside the Studio** (EMG + band acc, with markers) |
| FREE (negatives), DOT (continuous) | **Signal-check** and **calibration (MVC)** screens |
| Postures: sitting / standing / walking | **Arm positions P1–P3** for the core gestures |
| `actions` field (one meaning per gesture) | **One map per application** (cursor, prosthesis, game, …) |
| Participant / session folders | Limb status, band position, **day and wear number** |
| Data-loss pause for the watch | Live EMG quality panel, **force bar**, fatigue trend |

Suggested build order:
1. Band inside the Studio, with markers. Nothing else works without it.
2. Signal check and calibration.
3. Arm positions and day/wear metadata.
4. Force bar and the prosthetics module.
5. Application maps.
6. Fatigue trend and rehab module.
