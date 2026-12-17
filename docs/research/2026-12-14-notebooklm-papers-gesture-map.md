# NotebookLM papers: gestures and actions for the EMG band + Galaxy Watch (2026-12-14)

Source: the NotebookLM notebook "Surface Electromyography and Gesture Recognition Interfaces" (21 sources) and "Techniques of EMG Signal Analysis" (1 source).

**Method**
- Each source's raw text was pulled with `nlm source content`.
- Every paper was read in full; NotebookLM's summaries were not used.
- The 5 sources NotebookLM failed to import were fetched from the web (Europe PMC, MDPI, IJCA).
- NotebookLM's own generated report was audited claim by claim against the papers.

**Hardware assumed:** a ~3-channel forearm sEMG band (NPG Lite class, ESP32-C6, LIS3DH) plus the Galaxy Watch IMU (accelerometer + gyroscope at ~100 Hz).
- The band's EMG sample rate is not recorded in this repo. Check it: several conclusions below need ≥1 kHz.

**Tags:** "(inference)" marks our own reasoning, not a finding of the paper. All accuracies are from the papers; most are offline, within-subject and on healthy people.

---

## 1. The short answer

### 1.1 Which sensor should detect what
The papers agree on a split (Zhang 2011, Zheng review, Kyranou 2018, Lu 2014 abstract):

| Detected by | Gestures | Evidence for few-channel feasibility |
|---|---|---|
| **Watch IMU** | Forearm motion (cursor, steering), FLICK up/down/left/right, CW/ACW rotation, DOUBLE_ROTATION, drawing circles in the air, forearm orientation (palm down / up / side; arm forward / up), air-drawn digits | Zhang 2011: the ACC carried trajectory and orientation. Kyranou and the Zheng review: rotation is better from the gyroscope than EMG on few channels. |
| **EMG band, strong** | REST, FIST_CLENCH (hand close), "intent" burst (any contraction above threshold), contraction strength (proportional) | HC 99.3% with 2 ch (Yu 2018). Dash/Llorens/Bhagat stroke studies use threshold and proportional control on 1–2 muscles. |
| **EMG band, moderate** | Wrist flexion, wrist extension, hand open, 2–3 force tiers per gesture, thumb-out vs little-finger-out vs fist | Yu 2018 (2 ch, 6 classes, 96–99%). Heerschop (2 ch). Zhang 2011 (3 ch, 3 postures). Xu 2022 (force tiers: levels 1 vs 3 97.65%). |
| **EMG band, weak or unproven at 3 ch** | Pinch types (tripod / key / precision), OK, V, point, individual fingers, fingerspelling | Needs ≥8 ch, HD-sEMG, flex gloves or cameras (Zheng Fig. 9; Amma 168 ch; Arduino glove). |

**Plan for about 4–6 EMG classes plus REST** (Parajuli 2019: 4 classes from 3 ch at 87.5 ± 13%; Xu 2022: the gain from extra channels is nearly flat beyond 3–4).
- Get extra commands by **combining** dimensions rather than adding hand shapes:
  - EMG hand state × force tier (Zhang 2022 compound decoding; Xu 2022).
  - EMG hand state × IMU motion (Zhang 2011's Rubik's cube: 3 postures × 6 circles = 18 commands with 3 EMG ch + ACC, 97.6% / 90.2% user-independent).

**Pinch.** No paper here shows thumb–index pinch from 3 forearm channels.
- Keep the project's current plan: pinch from the watch IMU with a 1D-CNN pre-trained on OpenWatch.
- Use EMG at most as a second vote (inference).

### 1.2 Gesture → action map per application

**(1) Cursor / PC control.** The current Studio set mostly stands; the papers add drag and a clutch.

| Gesture | Action | Evidence |
|---|---|---|
| Forearm motion (watch) | Move cursor | Existing design. Parajuli 2019: an EMG+IMU mouse reached 88%. The Zheng review: gesture interfaces reach 1.5–2 bit/s vs 4–8 for a mouse, so don't promise mouse parity. |
| DOUBLE_PINCH | Left click | Keep (IMU-based). Lu & Zhou 2019: a short "bite" = click. |
| SINGLE_PINCH | Right click | Keep. |
| **FIST_CLENCH held > 1.5 s** | **Press and hold (drag); release ends the drag** | Lu & Zhou 2019 facial-EMG mouse: a bite over 1.5 s meant drag, 99.7% for that class. Zhang 2011: fist = "grasp" modifier. Fist is the most separable EMG class (Yu 2018). |
| FLICK_UP / DOWN | Scroll | Tran 2020 swipe up/down: 0.97 (camera). |
| FLICK_LEFT / RIGHT | Back / forward page | Tran 2020 swipe left/right: 0.99. |
| CW / ACW rotation | Zoom in / out | Tran 2020: zoom in/out was the **most-confused pair** (0.95 / 0.94). Require a bigger angle or sign-of-gyro check. |
| DOUBLE_ROTATION | Control on/off (clutch) | Tran 2020 arming gesture. Kyranou: prostheses use a "trigger" signal to switch mode. |
| Wrist extension (EMG, spare) | Esc / cancel (candidate) | The watch barely moves on wrist flex/extend, so it does not fight the cursor (Yu 2018 note, inference). |

**(2) Virtual game control**

| Gesture | Action | Evidence |
|---|---|---|
| Forearm tilt (watch) | Steer / aim (continuous) | Ruiz-Olaya (in Toledo-Peral 2022): EMG steering of a car left/right. |
| FIST_CLENCH, graded by EMG strength | Charge / power / attack strength | Muscleman game (Reaz 2006): EMG force for strength, accelerometer for punch type. Woodward (crossbow, proportional velocity). Dash 2019 (grip level → basketball). |
| Light vs hard clench | Two different buttons | Xu 2022: force levels 1 vs 3 separate at 97.65%. Levels 2 vs 3 are hardest (90.5%). |
| Quick FIST / hand open | Grab / release, jump / drop | Yu 2018 HC/HO 99%. Ma 2018: relax/open/close drove Flappy Bird and Hamster. |
| Wrist flexion / extension | Lane left/right, grabber | Heerschop (2 ch, 43 healthy): grabber, catching and following tasks. |
| Thumb-out + circle CW/CCW | Action A and its inverse | Zhang 2011 Rubik's cube: 3 EMG ch + ACC. |
| Little-finger-out + circle CW/CCW | Action B and its inverse | Same. |
| Fist + circle CW/CCW | Rotate camera / whole view | Same. 97.6% user-specific, 90.2% user-independent, ~16 commands/min. |
| FLICKs | Menu navigation / dodge | Tran 2020. |
| DOUBLE_ROTATION | Pause | Arming / clutch idea (Tran 2020). |

Design rule from Zhang 2011: give every command an **inverse gesture**, so a misrecognition can be undone.

**(3) Sign language**
- **Realistic:** a word-level vocabulary (about 10–20 words), not the alphabet.
  - Choose words whose signs differ in **trajectory** or **orientation** (watch) or in **coarse hand shape** (EMG: fist / open / thumb out / little finger out).
- **Pipeline:** Zhang 2011's decision tree.
  1. Static vs dynamic (ACC SD).
  2. Short vs long (EMG duration).
  3. Orientation (ACC mean).
  4. Multistream HMM, log P = w·log P(ACC) + (1−w)·log P(EMG).
  - This reached 95.3% / 96.3% on 72 Chinese Sign Language words with 5 EMG ch, and cut recognition time about 5×.
  - It is the same EMG-HMM + ACC-HMM fusion as `HMM_EMG_Project/`.
- **Minimal-pair tests (Zhang 2011):**
  - EMG separates signs with the same orientation but a different hand shape ("you" vs "good").
  - The ACC separates signs with the same hand shape but a different trajectory ("bull" / "also" / "go").
- **Continuous sentences** fall to 72.5% sentence accuracy without a grammar model, so plan a language model.
- **Not realistic:** fingerspelling. The Arduino translator used 5 flex sensors + contact rings + an accelerometer, and reported no accuracy. Three forearm EMG channels cannot replace per-finger bend sensing.
- **Warning from this project's own data:** `HMM_EMG_Project` two-stream fusion gives 95.4% for a seen user but **29.1% for an unseen user**. Per-user calibration is mandatory.

**(4) Robot control (arm / gripper / mobile robot)**

| Gesture | Action | Evidence |
|---|---|---|
| Forearm tilt or FLICKs (watch) | Drive direction / jog | The Zheng review: a drone flown with 4 coarse gestures; a toy car with 1 electrode pair. |
| FIST_CLENCH | Gripper close; force ∝ EMG RMS | Xu 2022: grasp + force R² 0.84–0.91. Zhang 2022: fist = power-grasp "enable". |
| Hand open | Gripper open / **safety stop / reset** | Zhang 2022: "palm" = reset the hand. |
| Light vs hard clench | Hold vs firm grip (egg vs crush) | Zhang 2022 strength dimension: 99.35% (8 ch). Xu 2022: 3 levels at 89.23%. |
| CW / ACW rotation (watch gyroscope) | Wrist roll | Xu 2022 "twist" grasp. Kyranou: rotation from IMU, not EMG. |
| Wrist flexion / extension | Arm joint up / down | Yu 2018. |
| Thumb vs little finger + circle direction | Pick a joint, then turn it either way | Zhang 2011 (inference for robots). |
| DOUBLE_ROTATION | Switch mode (joint ↔ gripper) | Kyranou: commercial "trigger to switch grip". |
| Sequence of contraction events | State-machine commands (wheelchair / mobile robot) | Reaz 2006. |

Safety: majority vote over windows, an explicit stop gesture, and inverse commands (Zheng review §4.2; Zhang 2011).

**(5) Prosthetics.** These are tested on healthy users or a virtual hand first. A transradial amputee cannot wear the watch on the missing hand, so the band's LIS3DH must supply the IMU role (inference).

| Gesture | Prosthesis function | Evidence |
|---|---|---|
| REST | No motion | Every PR study. Its own trained class (Zheng review). |
| FIST_CLENCH (hand close) | Power grip; force ∝ EMG | Yu 2018 HC 99.3%. Xu 2022 palmar grip. |
| Hand open | Open / release | Yu 2018 HO 99.4%. |
| Wrist flexion / extension | Wrist flex/extend, or grip selection | Yu 2018, Woodward. |
| Pronation / supination | Wrist rotate | Co-located sEMG-pFMG dataset (Zhang S. 2026). Commercial Coapt (open / close / rotate). |
| Light vs hard | Grip force tier | Zhang 2022, Xu 2022. |
| DOUBLE_ROTATION or co-contraction | Change grip type | Kyranou §1. |
| Pinch / tripod / key | Precision grips | Only if EMG proves separable at 3 ch. Unproven here. |

Evaluation tasks with existing VR versions: virtual Box and Block Test, Target Achievement Control test (Toledo-Peral 2022).

**(6) Post-stroke rehabilitation.** Use threshold, intent and proportional control, not fine classification (Toledo-Peral 2022).

| Exercise / gesture | Game action or feedback | Evidence |
|---|---|---|
| Graded grip squeeze (FIST, EMG level) | Raise / throw an object (e.g. a basketball shot) | Dash 2019 (6 stroke). Dash 2020 (12 stroke): grip ability at least doubled. |
| Any "try to move" burst (RMS > x% MVC) | Completes the on-screen action (pick the apple, start the reach) | Llorens 2021 (29), Bhagat 2020 (10 chronic stroke), Lydakis 2017. |
| Relax / open / close | Moves the game character | Ma 2018: 90% on the hemiplegic side of 2 patients (4 dry channels). |
| Wrist extension | Training target. Often weaker than opening the hand in spastic patients | Inference from the reviewer. |
| Pronation / supination (watch) | Steering game + range-of-motion measure | Watch roll. Woodward includes pronation/supination. |
| Shoulder flexion (arm raise), band on deltoid + watch | Strength grade 0–5 estimate (SVR) + range of motion from watch pitch | Wang 2024: R² 0.80, MAE 0.22 with **3 sEMG channels + 1 wrist IMU**. Healthy people only. |
| Force-target tracking (slow triangle at 20/50/80% MVC) | Biofeedback game | Xu 2022: triangle profile was best. |
| Falling median frequency over repetitions | Lower difficulty / rest | Wang 2017, Montoya-Vega 2019. Kyranou: MDF can drop >50%. |

Progress metrics: RMS per repetition, range of motion per session, predicted strength grade. No study here validated these over weeks in stroke patients.

---

## 2. Design rules the papers agree on

1. **Explicit NON_GESTURE class, separate from REST.**
   - Tran 2020 trained a "meaningless motion" class (0.99 recall). The Zheng review warns that the rest class inflates accuracy, so report balanced accuracy.
   - The Studio FREE mode already collects these negatives.
2. **EMG onset gate before classifying.**
   - Zhang 2011: average the channels, square, moving average over 60 ms. Onset = 2% of the MVC envelope; offset = 75% of onset; drop segments < 100 ms.
   - Lu & Zhou 2019: MAV > 3× resting MAV.
   - Double thresholds beat single ones (Reaz 2006, Table 1).
3. **Windows and smoothing.**
   - Use 150–250 ms windows with 50–125 ms steps and majority vote (Parajuli 2019 tables; Lu & Zhou 2019 used 200/100 ms).
   - Ignore detections under 0.22 s (Kyranou).
   - Reject low-confidence windows; Kyranou cites entropy < 0.14 ↔ > 90%.
4. **Train across arm postures.**
   - Train in at least 3 arm positions, and while the arm moves.
   - Without this, adding the accelerometer can make things *worse* (Radmand, in Kyranou).
   - The sEMG-pFMG dataset: accuracy ≈90% at one posture vs ≈80% across three (confounded).
   - This matters because the cursor keeps the forearm moving.
5. **Calibrate each session.**
   - Every session: a short MVC check plus 1 repetition per class (Khushaba, in Kyranou).
   - Expect about a 1 cm band shift each time it is worn, costing 6–9 points (Hargrove).
   - Cross-user accuracy without calibration can collapse (about 52% vs >95% in Castellini; 29.1% in our HMM tutorial).
6. **Electrodes and features.**
   - Widely spaced electrodes, along the muscle fibres (Kyranou).
   - Time-domain features: MAV, RMS, WL, ZC, SSC, AR4. TD beat frequency and wavelet features in Reaz Table 2.
   - Forearm sites over FCR / palmaris, extensor digitorum, and brachioradialis / ECR carry most of the information (Xu 2022).
7. **Sample rate.**
   - Sample EMG at ≥1 kHz. Accuracy degrades below 200–600 Hz, and the Myo's 200 Hz fell short (Zheng review §3).
   - Check the band.
8. **Latency budget:** about 230–300 ms from motion to action (Lu & Zhou 2019 < 230 ms; Lu 2014: 300 ms on a phone).
9. **Avoid sustained holds as commands.** Fatigue shifts EMG (Kyranou). Use short bursts, except FIST-hold for drag.
10. **Report three numbers separately:** within one session, after re-wearing the band, and on new users (Zheng review §4).

---

## 3. Every source, one by one

Quality key:
- **F** = full text read
- **A** = abstract only
- **X** = not a paper
- **NB** = NotebookLM import failed, fetched by us

| # | Source | Q | What it is | Key numbers | Most useful for us |
|---|---|---|---|---|---|
| 1–2 | Zheng, Crouch, Eggleston. *sEMG as a Natural HMI: A Review*. IEEE Sensors J 2022 (01 = arXiv 2021 preprint, near-identical) | F | Narrative review + a meta-analysis of 88 papers (gestures vs channels) | Gesture count grows ~logarithmically with channels. IMU adds 2–5%. 150–200 ms windows. Myo 200 Hz falls short. Zhang 2011's 72 signs at 96% with 5 ch. | Channel and sample-rate limits; REST class; multi-posture training; drone/toy-car examples |
| 3 | Toledo-Peral et al. *VR/AR for Rehab using EMG as Control/Biofeedback*. Electronics 2022 | F | Systematic review, 40 studies (36 unique in tables) | 70% neuro rehab, 30% prosthesis training. Myo in 22.5%. Ma 2018: 90% stroke side. Wang 2017: 94.75% stroke. Dash 2020: grip ≥2×. | Game and rehab mappings; threshold / proportional / intent control for stroke |
| 4 | Zhang S., Zhou, Tchantchane, Alici. *Co-located sEMG-pFMG dataset, varying arm position*. Sensors 2026 | NB→F | Dataset, 17 healthy, 8 sEMG + 8 pFMG, 7–9 gestures × 3 postures | sEMG ≈79–89%, fusion ≈81–94% (chart-read ±2). Posture spread drops accuracy. | Posture robustness; open dataset to test a 3-channel subset |
| 5–6 | Zhang X., Chen, Li, Lantz, Wang, Yang. *Hand gesture recognition based on ACC and EMG*. IEEE TSMC-A 2011 | F | Experiment: 72 CSL words (2 subjects); Rubik's-cube game (10 subjects) | Game: 3 EMG ch + ACC, 18 gestures, 97.6% / 90.2% (user-independent). CSL words 95.3 / 96.3%. Sentences 72.5%. | **Closest match to our hardware**; posture × motion command design; decision tree + multistream HMM; onset thresholds |
| 7, 8, 18 | Lu Z., Chen, Li, Zhang, Zhou. *Wearable gesture-based interaction prototype for mobile devices*. IEEE THMS 2014 (07 = captcha page, 18 = first author's ORCID page) | A, X | Prototype: 4 sEMG + 3-axis ACC on the forearm, phone app | 19 gestures, 95.0% user-dependent / 89.6% user-independent, < 300 ms. **Gesture list and phone commands not available** (paywalled). | Benchmark for our system. The ORCID page lists an EMG-ACC rehab training system (TNSRE 2017) worth reading. |
| 9 | Chavan & Mhala. *A Review on Hand Gesture Recognition Framework*. IJCA ICQUEST 2015 | NB→F | 4-page survey | No original results | Little. Restates "EMG for small gestures, ACC for large". |
| 10 | Yu, Fan, Zhao, Guo. *Hand gesture recognition with 2-channel sEMG*. Technol Health Care 2018 | F | 5 healthy, 2 ch, 6 gestures, offline | 96.4–99.7% (hand close/open, wrist flex/extend, OK, V). Some statistics look implausible. | Proof that a few channels can separate coarse hand states; energy onset gate |
| 11 | Kyranou, Vijayakumar, Erden. *Causes of performance degradation in EMG pattern recognition*. Front Neurorobot 2018 | F | Review of degradation causes | Fatigue: MDF down > 50%. Shift: −6 to −30%. Drift: −4.1%/day. Cross-user ~52% vs > 95%. | Calibration, posture training, rejection, debounce 0.22 s |
| 12 | Zhang X. et al. *Compound motion decoding: gesture × wrist angle × strength*. Front Neurorobot 2022 | F | 12 healthy, 8 ch, 60 compound classes, offline | 98.42% overall; strength 99.35%, gesture 99.34%, angle 99.04%. Train and test from the same 60 s hold, so optimistic. | Force tiers as extra commands; posture-dependent EMG |
| 13 | Wang S. et al. *Upper-limb strength assessment from sEMG + joint motion*. Front Neurol 2024 | F | 15 healthy, 3 deltoid ch + wrist MPU6050, shoulder flexion | SVR R² 0.803 ± 0.005, MAE 0.217 (0–5 MMT scale) | Stroke-rehab strength tracking with exactly our sensor count |
| 14 | NotebookLM-generated "Multimodal… Implementation Blueprint" | X | AI report | See section 4: unreliable | Do not cite |
| 15 | Parajuli et al. *Real-time EMG pattern recognition for hand prostheses: review*. Sensors 2019 | F | Review with tables of real-time, embedded and VR systems | 4 classes / 3 ch: 87.5 ± 13%. EMG+IMU mouse: 88%. 128–256 ms windows. | Class budget for 3 ch; windowing; majority vote; artifact rejection |
| 16 | Tran et al. *Real-time gesture spotting, RGB-D + 3D-CNN*. Appl Sci 2020 | F | Camera, 50 users, 6 gestures + "meaningless" | Ensemble 97.12%; zoom in/out most confused | NON_GESTURE class, arming gesture, fixed-length resampling, ensembles |
| 17 | Manoj et al. *Sign language translator using Arduino*. IJERT 2023 | F | Flex-sensor glove prototype | No accuracy reported | Shows fingerspelling needs per-finger sensing |
| 19 | Kamavuako. *On the Applications of EMG Sensors and Signals*. Sensors 2022 editorial | NB→F | 2-page editorial (KCL PDF blocked; read on Europe PMC) | None | Pointers: electrode-shift training, embroidered electrodes, stroke Fugl-Meyer correlation |
| 20 | Lu Z. & Zhou P. *Hands-free HCI from facial myoelectric pattern recognition*. Front Neurol 2019 (PMC6503102) | NB→F | 10 healthy, 4 face EMG ch, online mouse | 96.8 ± 0.9%; bite > 1.5 s = drag; < 230 ms lag; pattern recognition beat channel thresholds (88.2%) | **Click/drag semantics, onset gate, latency budget** |
| 21 | Xu B. et al. *Grasp recognition and force estimation from EMG*. Front Neurosci 2022 (PMC9630650) | NB→F | 5 healthy, 8 ch, 4 grasps × 3 force levels | 4 grasps 97.33%; 12 classes 89.23%; force R² 0.84–0.91; channel gain flat after ~4 | Force tiers; best forearm sites; rehab force tracking |
| 22 | Reaz, Hussain, Mohd-Yasin. *Techniques of EMG signal analysis*. Biol Proced Online 2006 | F | Narrative review (all numbers second-hand) | TD features 78.3% vs 59.6–66.2% for frequency/wavelet; double threshold beats single | Onset detection, TD features, fatigue (MDF), Muscleman game |

Duplicates: 01 = 02, 05 = 06, 07 = 08. The notebook holds **15 distinct papers + 1 editorial**, not 21.

---

## 4. Audit of NotebookLM's own generated report (source 14)
**Verdict: low reliability for paper facts. Do not cite it.** Checked against the full Zhang 2011 PDF:

| Report says | Paper actually says |
|---|---|
| 3D Tetris game | Rubik's cube game ("Rubik" is on 13 lines of the PDF; "Tetris" never appears) |
| 4 channels (FCR / ED / FCU / ECR) | 5 channels for sign language; 3 channels (CH3–CH5) for the game |
| 84.2% / 87.6% / 95.6% | 97.6 / 90.2% (game), 95.3 / 96.3% (signs). None of the report's numbers appear in the paper. |
| < 150 ms latency | No real-time latency stated |

- **Lu 2014:** the report's "7 gestures, SVM/HMM, 80 ms" contradicts the abstract (19 gestures, Bayes linear + DTW, 300 ms).
- **Missing papers:** 3 of its 5 "analysed" papers are not in the notebook, and several citations point to unrelated sources.
- **Gesture→OS-command table and 8-channel blueprint:** its own invention. The table is internally inconsistent; wrist flexion is used for cursor, scroll and right-click at once.
- **Still sound:** the general background on fatigue, electrode shift and posture.

---

## 5. Gaps and next reads
- **Lu 2014 full text** (IEEE Xplore). Needed for the 19-gesture phone-command list. Also: Lu et al., *EMG-ACC-based upper-limb rehabilitation training system*, IEEE TNSRE 2017, doi 10.1109/tnsre.2016.2560906.
- **Zhang 2011 tables are images:** Table I (the 72 words) and Table VII (the 18 game gesture codes) were not readable as text.
- **sEMG-pFMG Kaggle dataset:** test what 3 of its 8 sEMG channels achieve on 7–9 gestures across postures.
- **No source measures false activations per hour in continuous use.** That number must come from our own FREE-mode recordings. Target: < 1 per hour.
- **Band EMG sample rate:** confirm it is ≥ 1 kHz.
