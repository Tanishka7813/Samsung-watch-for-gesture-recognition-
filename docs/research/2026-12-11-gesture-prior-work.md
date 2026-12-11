# Prior work: watch-IMU air mouse + gestures (research, 2026-12-11)

Gathered from web searches and page summaries. Full papers and repos were mostly not opened; items marked unverified are secondhand.

## Closest systems
- **ginkage/wearmouse**, https://github.com/ginkage/wearmouse. Wear OS air mouse over Bluetooth HID. It maps orientation to the cursor and has no gesture ML.
- **terraswarm/GestureUDP**, https://github.com/terraswarm/GestureUDP. Watch IMU over UDP to Python, the same shape as our pipeline.
- **Edge Impulse Galaxy Watch gestures**, https://edgeimpulse.com/blog/gesture-controlled-smart-lights-with-a-galaxy-watch-and-edge-impulse/ (repos edgeimpulse/smartwatch_data_collector and smartwatch_gesture_control).
  - Setup: 50 Hz, 2 s windows, a small network, about 30 samples per class, 92% accuracy.
  - It has an idle class, and a motion-variance gate drops walking and typing.
- **Doublepoint WowMouse:** orientation pointer plus pinch click, closed source.
- **Apple Double Tap and Pixel Watch double pinch:** both use IMU + PPG with ML. The Pixel PPG claim is unverified.
- **Samsung:** 100 Hz is supported, ±8 g. https://developer.samsung.com/sdp/blog/en/2025/04/10/understanding-and-converting-galaxy-watch-accelerometer-data

## Papers and datasets
- **Apple CHI'22**, https://arxiv.org/abs/2203.15239. Over 500 users, IMU at 100 Hz, pinch, double pinch, clench and a negative class.
  - Results: 95.7% cross-user accuracy at **0.6 false positives per hour**.
  - Few-shot accuracy for a new gesture: 83% with 3 examples, 87% with 5.
- **OpenWatch 2026**, https://arxiv.org/html/2605.04791, data at https://huggingface.co/datasets/pietrobonazzi/openwatch.
  - Data: 50 users, 100 Hz IMU + PPG, 59 classes including double pinch and an everyday-negative class.
  - Model: 1 s windows, best macro-F1 0.90.
  - Most errors are negative vs pinch.
  - It is reusable for pre-training.
- **TapID:** cross-user F1 was 0.87, and 0.91 after 10 calibration taps.
- **SurfaceXR:** a stock smartwatch IMU reached only F1 0.81, which the authors blame on the sample rate.
- **ViBand:** micro-vibrations need about 4 kHz, so pinch will be the weakest signal at 100 Hz.
- **Float CHI'17:** wrist tilt drives the cursor and an air tap clicks; IMU + PPG gave 97.9% recall.
- **WristWhirl:** a pinch toggles control on and off, a precedent for using a gesture as a clutch.
- **Flick and wrist rotation:** no peer-reviewed numbers were found. Patents use gyroscope phase sequences (threshold → peak → opposite-sign return within a timeout).

## Cursor vs gesture conflict
- **"Heisenberg effect":** the click motion moves the pointer. In one study it caused 47–81% of selection errors.
- **Rollback:** on a confirmed click, restore the cursor position from before the click (USPTO 9372557).
- **1€ filter**, https://github.com/casiez/OneEuroFilter. Start with mincutoff ≈ 1 Hz and beta = 0, then tune.
- **Two stages:** a cheap trigger (gyroscope energy or jerk) freezes the cursor at once, then a classifier confirms or releases.

## Data collection
- **Negatives:** record long continuous streams of everyday activity (typing, using a mouse, drinking, walking, twisting the wrist) and report false positives per hour.
- **Evaluation:** leave one subject out. Expect a 5–10 point drop on new users, and more after a strap change.
- **Augmentation** (Um et al. 2017, https://arxiv.org/abs/1706.00527): rotation, time-warp, magnitude scaling, mirroring left/right wrist, overlaying walking.

## Notebooks (not opened; check the licences)
- https://github.com/Prashanth0205/Gesture-Recognition-using-TF-Lite
- https://github.com/AyishaR/iot_gesture
- https://github.com/jaredmaks/tinyml-on-the-edge
- https://codelabs.developers.google.com/magicwand

## Third-party Claude skills (review before installing)
- **aeon** time-series skill, https://www.skills.sh/davila7/claude-code-templates/aeon
- https://skills.sh/vasilyu1983/ai-agents-public/ai-ml-timeseries
- https://github.com/balintdecsi/skills
