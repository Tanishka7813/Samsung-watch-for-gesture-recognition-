# Setup

## Requirements

| Component | Version used |
|---|---|
| Android Studio | 2026.2.3 (bundled JBR) |
| JDK for Gradle | 17+ (Android Studio's `jbr` works) |
| Android SDK | platform `android-37.0`, build-tools 37.0.0, platform-tools |
| Wear OS emulator image (optional) | `system-images;android-36;android-wear-signed;x86_64` (Wear OS 6.0) |
| Gradle | 9.9.3 via the wrapper (checksum-verified) |
| Android Gradle Plugin | 9.5.3 (built-in Kotlin) |
| Kotlin / Compose compiler | 2.5.0 |
| Python (laptop tools) | 3.12 |

Kotlin is not installed globally: the Android Gradle Plugin compiles it.

## Build the watch app

```powershell
$env:JAVA_HOME = 'C:\Program Files\Android\Android Studio\jbr'
.\gradlew.bat assembleDebug testDebugUnitTest
```

The APK is written to `app\build\outputs\apk\debug\app-debug.apk`. Android Studio creates `local.properties` with your SDK path; it is not committed.

Optional emulator: create a Wear OS Large Round AVD on the Wear OS 6 image. The emulator's virtual sensors run at 100 Hz.

## Laptop tools

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m unittest discover tests      # self-tests, no watch needed
```

## Deploy to a Galaxy Watch (wireless debugging)

1. On the watch, open Settings > About watch > Software information and tap **Software version** 5 times. This enables Developer options.
2. In Settings > Developer options, turn on **ADB debugging** and **Wireless debugging**. The watch and the laptop must be on the same Wi-Fi network.
3. Open Wireless debugging > **Pair new device**, then pair once:
   ```powershell
   adb pair <ip>:<pairing-port>
   ```
   Type the 6-digit code when asked.
4. Connect using the IP:port shown on the main Wireless debugging screen:
   ```powershell
   adb connect <ip>:<port>
   ```
   This port is different from the pairing port, and it changes whenever wireless debugging restarts.
5. Install the app:
   ```powershell
   adb install -r app\build\outputs\apk\debug\app-debug.apk
   ```
   Alternatively, pick the watch in Android Studio's device menu and press Run.

### Troubleshooting

- **The watch drops off ADB.** It switches Wi-Fi off when the screen sleeps or a Bluetooth phone is near. Keep the Wireless debugging screen open, or briefly turn Bluetooth off on the watch.
- **The laptop and watch are on different subnets** (for example, a 2.4 GHz and a 5 GHz network). Automatic discovery won't work; put both on the same network.
- **Windows Firewall.** Python must be allowed to receive UDP on port 5005. Windows asks the first time it runs.
- **Watch not found by the laptop.** Some routers block the laptop's broadcast discovery. Enter the watch's IP (Settings > Connections > Wi-Fi > your network) in the block session's **Watch IP** box, or pass `--watch <ip>` to the tools. The last working IP is remembered.
- **Stream throughput.** Streaming itself does not need ADB. It only needs the watch app recording (Start tapped) on the same network as the laptop.

## Notes

- Sensor rate: the Galaxy Watch6 Classic exposes its accelerometer and gyroscope to apps at a maximum of 100 Hz, as measured. The app already holds `HIGH_SAMPLING_RATE_SENSORS`.
- If the project folder is inside OneDrive, `build/` and `.gradle/` sync as well. Exclude them if syncing is slow.

![Watch app on the emulator](img/emulator_recording.png)
