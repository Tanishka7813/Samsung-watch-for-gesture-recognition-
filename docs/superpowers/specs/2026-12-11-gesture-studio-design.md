# Gesture control end to end, and the Collection Studio (design)

Date: 2026-12-11. Status: draft with all questions answered, waiting for approval.
Research behind it: `docs/research/2026-12-11-gesture-prior-work.md`.

## 1. Intent

The Galaxy Watch should work as a mouse and remote across several situations:
- browsing on a laptop while sitting
- presenting while standing
- accessibility, for someone who can't use a normal mouse

The person decided what each input does:
- Forearm translation moves the cursor: RIGHT/LEFT go right and left, FORWARD (away from the body) goes up, BACKWARD goes down. Only the gravity-free x/y movement counts.
- A double wrist rotation turns control on and off.
- A double pinch (thumb against index finger, twice) clicks.
- A flick up scrolls up, and a flick down scrolls down.
- Other gestures will be decided later.

**The core problem.** Today the cursor moves while a gesture is being done. Small motion during a gesture must not move the cursor; only a deliberate, faster x/y movement may.

**First deliverable.** A Windows collection screen ("Studio") for recording a lot of data from many people. The person gathers the data, then Claude trains on it.

**What success looks like:**
- Few false clicks and false toggles: the target is under about 1 per hour of normal use (Apple's published bar is 0.6 per hour).
- It works for people who are not in the training data.
- The cursor stays still while a gesture is done.
- Movements are small and low-effort enough for accessibility.

## 2. Goals, non-goals, anti-goals

**Goals**
- The Studio records three kinds of data, chosen per session, in three postures, from many participants:
  - gesture reps
  - free-activity negatives
  - dot-following trials
- The data lands in the existing dataset layout, so old and new sessions train together.
- A recognition and cursor-gating design that the data feeds (phases B–D below).

**Non-goals for the Studio phase**
- No gesture recognition.
- No OS cursor movement.
- No changes to the watch app.
- The Studio phase doesn't touch PPG/heart-rate sensors. They come up again only if double pinch stays weak (see phase B).

**Anti-goals** (each counts as failure even if the code technically works):
- Data that can't be told apart afterwards: an unknown label, posture, mode or participant.
- A Studio that moves the real mouse.
- Any edit to the existing Phase 3 tools (`tools/block_session.py`, `tools/collect.py`, `tools/hand_demo.py`), to `tools/receiver.py` or to the watch app. This is the person's standing rule.
- Storing names. Participants stay anonymous as P001, P002 and so on.

## 3. Constraints

- **Hardware:** Galaxy Watch6 Classic at about 99.5 Hz, accelerometer and gyroscope, streamed over UDP Wi-Fi to the laptop. Packet loss is 2–6% on some networks. The Watch IP box is needed because the router blocks broadcast.
- **Platform:** Windows, Python with Tk (the existing apps use Tk and PIL). numpy is available.
- **Tests:** they use `unittest` and need `OPENBLAS_NUM_THREADS=1` on this laptop.
- **One app at a time:** UDP port 5005 is shared, so only one app can stream at once.
- **Process rules:**
  - Explain each step's plan and wait for a yes.
  - Commit as Tanishka7813, and never push without explicit approval.
  - Never commit data or secrets.

## 4. Approaches considered (the person chose the first one)

| Approach | Trade-off |
|---|---|
| **One new Studio app, `tools/studio.py`** (chosen) | One window to learn. It imports `BlockSession`, `segment_session`, `rebuild_combined`, `register_participant` and `Receiver` unchanged. More new code than the second option. |
| The old app for reps plus two small scripts | The least new code, but three windows and an inconsistent workflow for helpers running sessions. |
| Extending `block_session.py` | One window, but it breaks the "don't touch Phase 3 tools" rule. |

**Gesture demonstrations:** short real video clips, chosen over drawn animations and text-only. A drawn pinch or flick is too unclear.

**Recognition:** start hybrid and optimise later if it works. Rules handle flick and double rotation, and a trained model handles double pinch. The model is pre-trained on the public OpenWatch dataset, then fine-tuned on our data.

## 5. End-to-end roadmap

Each phase gets its own plan and a yes before it is built.

| Phase | What | Depends on |
|---|---|---|
| **A. Collection Studio** | This document, section 6 | — |
| B. Gesture recognition | Rules for FLICK_UP/DOWN and DOUBLE_ROTATION; a 1D-CNN for DOUBLE_PINCH (and later for all gestures); a training notebook | A's data |
| C. Cursor gating | Freeze the cursor at gesture onset, roll back on a confirmed click, plus the dead zone and REST/MOVING/STOP state machine already planned in `docs/HYBRID_CONTROL.md` Step 5 | A's dot-following data, B |
| D. Live actions | Toggle, click and scroll are sent to Windows, with F8/F9 safety kept | B, C |
| E. Evaluation | Leave-one-person-out accuracy, false clicks per hour on the free-activity data, cursor-freeze success | A–D |

### Phase B outline (detailed later)

**Windows.** 1 s windows at 100 Hz with a 100 ms stride, built on the existing cleaning and fusion code (`control/clean.py`, `control/fusion.py`).

**Rule detectors** use gravity-free gyroscope signals:
- *Flick:* a sharp peak in wrist pitch rate, then an opposite-sign return within about 300 ms.
- *Double rotation:* a roll-rate peak followed by the opposite sign, twice within about 1.2 s.
- The thresholds come from the collected reps.

**Model:**
- Pre-train a small 1D-CNN on OpenWatch (50 people, 100 Hz), checking its licence first.
- Fine-tune it on our reps plus the free-activity negatives.
- Augment with rotation, axis mirroring (left/right wrist), time-warp and magnitude scaling.

**Deliverables:**
- `notebooks/train_gestures.ipynb`, which reports leave-one-person-out results and false positives per hour.
- An exported model with a small runtime module (`control/gestures.py`) for the live app.

**PPG.** If double pinch is still weak after this, revisit the heart-rate optical sensor. That would mean changing the watch app, which needs its own yes.

### Phase C outline (detailed later)

**Onset trigger.** A cheap trigger (gyroscope energy or the change in acceleration above the person's calibrated threshold) freezes the cursor immediately. The classifier then confirms the gesture, or releases the freeze within about 300 ms if there was none.

**Rollback.** On a confirmed click, the cursor returns to its position about 200 ms before onset.

**Off state.** While control is OFF, only DOUBLE_ROTATION is listened for.

**Flick vs FORWARD/BACKWARD.** A flick up has to be told apart from a FORWARD cursor move. Flicks are a fast wrist rotation and return with little forearm translation; FORWARD is a translation. The dot-following trials with gestures mid-move are the data for checking this.

## 6. Phase A: the Collection Studio (`tools/studio.py`)

### 6.1 Screen

A single Tk window.

**Setup panel** (left):
- Participant: pick an existing one or register a new one. Registration uses the existing `participants.csv` fields (wrist, handedness, age band).
- Watch IP box (remembered, as today) and a connection light.
- Posture: Sitting / Standing / Walking.
- Mode: Gesture reps / Free activity / Dot following.
- For Gesture reps: a checklist of which gestures to record.
- Start, Pause, End early, and Redo last rep.

**Main area** (right): what the participant follows. Its content depends on the mode.

**Bottom strip:** live acc/gyro graphs, stream rate and lost packets, and a progress count.

### 6.2 Mode: Gesture reps

The flow is the same as today's rep protocol in `docs/GESTURE_PROTOCOL.md`, so participants and helpers already know it:
- name → clip → 3-2-1 → GO → 2.5 s ACTIVE → 2 s RESET
- 15 reps per gesture by default
- a rep is redone automatically if it got under 80% of the expected samples

**Labels**, each with a one-line instruction shown under the clip:

| Label | Movement |
|---|---|
| `DOUBLE_PINCH` | Thumb tip taps the index fingertip twice, quickly. The rest of the hand stays relaxed. |
| `FLICK_UP` | A quick upward flick of the hand at the wrist, then back. The forearm stays still. |
| `FLICK_DOWN` | The same, downward. |
| `DOUBLE_ROTATION` | Twist the forearm outward so the palm turns up, then back, twice, quickly (decided 2026-12-11). |
| `REST` | A relaxed, still hand for 3 s, with no RESET. |
| Spare candidates (unticked by default) | `SINGLE_PINCH`, `FIST_CLENCH`, `FLICK_LEFT`, `FLICK_RIGHT`, `DOUBLE_TAP` (the old thumb + index + middle tap, kept as its own class, separate from `DOUBLE_PINCH`; decided 2026-12-11). Recording them now keeps the options open for "decide later" gestures. |

**Configuration:**
- The gesture list, its order, the rep count and the timings live in a new protocol file, `protocols/studio_gestures.json`, in the same key style as `reps_default.json`.
- Any UPPER_CASE label can be added without code.
- The checklist on screen chooses a subset of that list for the session.

**Clips:**
- `demos/<LABEL>.gif` is played if it exists; otherwise the instruction text is shown.
- The person records about 2 s phone videos of each gesture.
- A small helper, `tools/make_demo_gif.py`, converts a video file to a looping GIF at about 320 px wide and 15 fps. It uses imageio, or ffmpeg if installed, whichever is available; the builder checks.

### 6.3 Mode: Free activity (negatives)

**Recording.** One continuous recording, 5 min by default and adjustable from 2 to 15. Its labelled stretches:
- The screen shows one everyday activity at a time, each for 30–60 s at random. Each stretch is labelled `FREE_<ACTIVITY>`.
- **Sitting:** typing, using a real mouse, drinking from a cup, talking with hand gestures, scratching your face or head, checking the watch, using a phone.
- **Standing:** talking with gestures, checking the watch, pointing at a screen, putting hands in pockets.
- **Walking:** walking normally, walking while checking the watch, carrying an object.

**Prompted gestures.** At random times, about once a minute and never in the first or last 10 s of an activity, a big prompt asks for one ticked gesture now. It shows for 3 s with a beep.
- The prompt time is written as a `PROMPT` event with the gesture label.
- *(Claude's call)* The prompt splits the FREE stretch into its own block, so no sample is ever labelled twice. The block is labelled `PROMPTED_<LABEL>` with kind PROMPTED, and runs from 0.5 s before the prompt to 3.5 s after it, which covers slow reactions. The FREE stretch continues as a new FREE block afterwards.
- The exact onset is found later, in training.
- These measure detection in real context. All other time counts as a negative for false positives per hour.

**Edits.** Activity lists and durations live in `protocols/studio_free.json`.

### 6.4 Mode: Dot following

**Purpose.** Labelled intended direction and speed, so the cursor threshold between "accidental small motion" and "deliberate move" can be tuned across people.

**Target dot.** The screen draws a target dot in a large canvas and moves it. Forward on the forearm maps to up on screen.

**One trial:**
- Hold at the centre for 2 s.
- Move along one of 8 directions (RIGHT, LEFT, UP=FORWARD, DOWN=BACKWARD, and the 4 diagonals) at a set speed: slow or fast.
- Hold for 1.5 s.
- Return to the centre slowly.
- Labelled `DOT_<DIR>_<SLOW|FAST>`. The return is labelled `DOT_RETURN`, never the opposite direction, matching the existing rule.
- *(Claude's call)* Each phase is its own block, so still data is never labelled as movement:
  - centre hold → `DOT_HOLD` (kind DOT_HOLD)
  - move → `DOT_<DIR>_<SPEED>` (kind DOT)
  - end hold → `DOT_HOLD` (kind DOT_HOLD)
  - return → `DOT_RETURN` (kind DOT_RETURN)

**Speeds.** Slow and fast are set in screen px/s to match the approved cursor speeds (about 80 and 250 px/s). The participant is told to move their forearm so their dot keeps up. The physical size of the movement is personal, and the per-person calibration (`control/calibration.py`) already handles that.

**Gesture-while-moving trials.** Shown about 1 in 4 of the time: "do DOUBLE_PINCH while holding" or "while moving". These are labelled `DOT_HOLD_<GESTURE>` or `DOT_MOVE_<DIR>_<GESTURE>`, and give the data for checking the cursor freeze. *(Claude's call)* The moment the gesture is asked for is logged as a `PROMPT` event, and gesture trials replace normal trials rather than adding to the count.

**Target log.** The target's position and velocity are logged every frame (about 60 Hz) to `raw/target.csv` on the laptop clock (`laptop_ns,x,y,vx,vy,phase`), so they can be matched sample by sample to the watch stream.

**Live dot toggle.** A second dot is driven by the existing pipeline: `Cleaner` → `Fusion` → `Velocity` → the person's calibration profile if one exists.
- It is display only and never moves the OS cursor.
- It is off by default during recording, so it doesn't bias the trials.
- It is used for practice and for checking the pipeline.

**Edits.** Directions, speeds, repeats and the gesture-trial share live in `protocols/studio_dot.json`.

### 6.5 Data layout

Everything uses the existing layout under `data/participants/<P>/session_<n>/`, through `BlockSession` and `segment_session` unchanged.

**Every interval is a "block"** with `label`, `kind`, `gesture` and `rep`:
- `kind` is ACTIVE, RESET, FREE, PROMPTED, DOT, DOT_HOLD or DOT_RETURN.
- The Studio builds the plan list itself rather than through `plan_blocks`, if `plan_blocks` can't express these modes.

**Metadata.** `session_metadata.json` gains these fields, added through the `meta` and `extra` dicts BlockSession already takes:
- `studio_version`
- `mode`
- `posture`
- `gestures_ticked`
- `protocol` (a copy of the protocol used)
- `live_dot_shown`
- `demo_clips` (which clips were real GIFs)

**Combined file.** `rebuild_combined` keeps producing `combined_labelled.csv`. Simulated sessions stay excluded.

### 6.6 Testing

**`studio.py --selftest`** runs headless against the simulated watch (`tools/fake_watch.py` / the receiver self-test simulator), one short session per mode, and checks:
- Labels and kinds appear in the right order.
- Every segment sample lies inside its block.
- `PROMPT` events fall inside their PROMPTED block (or their DOT trial), and no two blocks overlap.
- `target.csv` is monotonic and covers every DOT block.
- Metadata holds mode and posture.
- A second session never overwrites the first.

**Unit tests** go in `tests/` for:
- the plan builders (the three modes)
- the GIF helper's argument handling

**Live check with the physical watch:** one short session per mode, the person as participant, before the Studio is used on others.

### 6.7 Documentation

- `docs/GESTURE_PROTOCOL.md` gets a Studio section with the new labels and modes.
- README and PROJECT_STATUS are updated.

## 7. Calls Claude made (open to correction)

- 15 reps per gesture, a 2.5 s rep window, 5 min free activity, a 1 in 4 share of gesture-while-moving dot trials.
- The spare gesture candidates listed in 6.2.
- Prompted gestures are labelled with a ±1.5 s window, with exact onset found in training.
- The live dot is off by default during recording.
- Target participant count for the first model: **at least 12 people**, mixed wrist sizes and both wrists if possible. Pre-training on OpenWatch makes fewer people workable.

## 8. Decisions made by the person (2026-12-11)

1. **DOUBLE_ROTATION:** an outward twist (the palm turns up), and back, done twice. The rule detector looks for that roll-rate sign pattern.
2. **DOUBLE_PINCH and DOUBLE_TAP:** separate classes. The old DOUBLE_TAP data keeps its label, and training may merge the two later only if they turn out to look alike.
3. **Walking:** only Free activity is allowed. The gesture clips are shown once before the walk starts, and the setup panel blocks Walking + Gesture reps and Walking + Dot following.
4. **Session length:** about 30 minutes per participant. The Studio offers this as a "Standard session" preset that runs the modes in order, and single modes can still be picked:
   - **Sitting:** gesture reps, free activity and dot following.
   - **Standing:** gesture reps and free activity.
   - **Walking:** 3 minutes of free activity.
