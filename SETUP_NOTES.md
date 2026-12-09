# Galaxy Watch6 Classic gesture capture: setup notes (2026-12-09)

## What was already on this laptop (left untouched)
| Component | Version / path |
|---|---|
| Android SDK | `%LOCALAPPDATA%\Android\Sdk` |
| cmdline-tools | 19.0 (`cmdline-tools\latest`) |
| platform-tools (adb) | 37.0.1 |
| build-tools | 34.0.0, 35.0.0 |
| platform | android-35 |
| emulator | 37.2.12 |
| system image | android-35 google_apis x86_64 (phone) |
| AVD | `LegRun_Pixel6_API35` (phone) |
| JDK 17 | `C:\Users\shima\PredictLegRun\jdk\jdk-17.0.20.1+1`, which `~/.gradle/gradle.properties` already sets as `org.gradle.java.home`, so every Gradle build uses it |
| Git | `C:\Program Files\Git` |

## What I installed
| Component | Version / path |
|---|---|
| Android Studio | 2026.2.3 (build 262.10968.63), `C:\Program Files\Android\Android Studio`, via winget. Its bundled JBR is JDK 25 |
| SDK platform | `platforms;android-37.0` |
| Build tools | `build-tools;37.0.0` |
| Wear OS image | `system-images;android-36;android-wear-signed;x86_64` (Wear OS 6.0, the version on a current Watch6 Classic) |
| AVD | `Wear_Large_Round_API36` (Wear OS Large Round, 454×454) |
| User env | `ANDROID_HOME=%LOCALAPPDATA%\Android\Sdk`; `...\Sdk\platform-tools` appended to the user PATH (open a new terminal to pick them up) |

I did not install Kotlin globally: the Android Gradle Plugin compiles Kotlin itself. I did not set `JAVA_HOME`.

## The project
- Gradle 9.9.3 wrapper (checksum-verified), AGP 9.5.3 (built-in Kotlin), Kotlin/Compose compiler 2.5.0, version catalog in `gradle/libs.versions.toml`.
- `compileSdk`/`targetSdk` 37, `minSdk` 30.
- Manifest: `android.hardware.type.watch`, standalone meta-data, `HIGH_SAMPLING_RATE_SENSORS` (sampling above 200 Hz), `WAKE_LOCK`, `FOREGROUND_SERVICE` + `FOREGROUND_SERVICE_HEALTH`.
- `SensorRecorderService`: a foreground service that registers `TYPE_ACCELEROMETER` and `TYPE_GYROSCOPE` at `SENSOR_DELAY_FASTEST` on a background thread. It holds a partial wake lock so recording continues with the screen off.
- CSV goes to `/sdcard/Android/data/com.predict.watchgesture/files/imu_<date>_<time>.csv`. Columns: `sensor,timestamp_ns,wall_time_ns,x,y,z`.
  - `timestamp_ns` is `SensorEvent.timestamp`: monotonic, on the `elapsedRealtimeNanos` clock.
  - `wall_time_ns` adds the wall-clock offset taken when recording starts.
- UI (Compose for Wear OS, Material 3): a Start/Stop button, live x/y/z, the measured rate per sensor and the sample count.

Pull the recordings to the PC:
```powershell
adb pull /sdcard/Android/data/com.predict.watchgesture/files/ .\recordings
```

## Build and test results
- `gradlew assembleDebug testDebugUnitTest` passed. The APK is at `app\build\outputs\apk\debug\app-debug.apk`.
- On the Wear OS 6 emulator, both sensors delivered callbacks: 833 acc + 833 gyro rows in 8.3 s.
  - The emulator's virtual sensors run at 100 Hz. The real watch's IMU should run much faster; check the Hz shown on screen.
  - Screenshot: `emulator_recording.png`.

Command-line build (the global Gradle config already supplies the JDK, but the `gradlew` launcher itself needs a java):
```powershell
$env:JAVA_HOME='C:\Program Files\Android\Android Studio\jbr'; .\gradlew.bat assembleDebug
```

## Deploy to the Galaxy Watch6 Classic (Wireless debugging)
1. On the watch: Settings > About watch > Software information, then tap **Software version** 5 times to enable Developer options.
2. Settings > Developer options: turn on **ADB debugging** and **Wireless debugging**. The watch and the laptop must be on the same Wi-Fi.
3. Wireless debugging > **Pair new device**. Note the pairing IP:port and the 6-digit code, then run:
   ```powershell
   adb pair <ip>:<pair-port>
   ```
4. Back on the Wireless debugging screen, note the IP:port shown there (this is a different port from the pairing one), then run:
   ```powershell
   adb connect <ip>:<port>
   ```
5. Install and launch:
   ```powershell
   adb -s <ip>:<port> install -r app\build\outputs\apk\debug\app-debug.apk
   ```
   Alternatively, pick the watch in Android Studio's device menu and press Run.

## Notes
- The project folder is inside OneDrive, so `build/` and `.gradle/` may sync to the cloud. I did not change any OneDrive settings. If syncing gets slow, move the project out of OneDrive or exclude those folders.
- Android Studio's first launch runs a setup wizard. Choose **Custom** and point it at the existing SDK (`%LOCALAPPDATA%\Android\Sdk`) so it does not download a second copy.
