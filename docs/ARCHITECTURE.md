# Architecture

```mermaid
flowchart LR
  subgraph Watch["Galaxy Watch6 Classic (Wear OS app)"]
    S[Accelerometer + Gyroscope<br/>SENSOR_DELAY_FASTEST ~100 Hz] --> R[SensorRecorderService<br/>foreground, wake lock]
    R --> CSV[(CSV on watch<br/>imu_*.csv)]
    R --> U[UdpStreamer<br/>20 ms packets]
  end
  U -- "Wi-Fi UDP :5005 (data)" --> RX
  RX -- "GWG_PING / GWG_PONG :5006<br/>discovery + clock sync" --> U
  subgraph Laptop["Laptop (Python tools/)"]
    RX[receiver.py<br/>loss, latency, raw CSV] --> PLOT[live plot]
    RX --> COL[collect.py<br/>prompts, labels, quality]
    COL --> DS[(data/dataset/)]
    DS --> CHK[check_dataset.py]
    DS -.-> ML[ml/ training — Phase 4]
    ML -.-> CUR[cursor control — Phase 5]
  end
```

## Watch app (`app/`)

| File | Role |
|---|---|
| `SensorRecorderService.kt` | Foreground service with type `health`. Registers `TYPE_ACCELEROMETER` and `TYPE_GYROSCOPE` at the fastest rate on a background thread. Writes CSV and feeds the streamer. |
| `UdpStreamer.kt` | Requests the Wi-Fi network explicitly, because Wear OS otherwise routes through the phone's Bluetooth proxy. Answers pings and sends data packets. |
| `RateMeter.kt` | Measures the sample rate per second. Has a unit test. |
| `MainActivity.kt` | Compose for Wear OS UI: Start/Stop, live values, rate, stream status. |

The watch CSV has these columns: `sensor,timestamp_ns,wall_time_ns,x,y,z`.
- `timestamp_ns` is `SensorEvent.timestamp`, on the monotonic `elapsedRealtimeNanos` clock.
- `wall_time_ns` is `timestamp_ns` plus the wall-clock offset taken when recording starts.

## Wire protocol (UDP)

1. **Ping.** About once a second, the laptop sends `GWG_PING <laptop_ns>` to watch port 5006. It broadcasts until the watch is found, then sends unicast.
2. **Pong.** The watch replies `GWG_PONG <laptop_ns> <watch_elapsed_ns>`. The laptop keeps the reply with the lowest round-trip time. From it, it derives `offset = watch_ns − laptop_ns`, which maps sensor timestamps onto the laptop clock.
3. **Data.** From then on, the watch sends a data packet to the address that pinged it, every 20 ms:
   ```
   GWG1 <seq>
   acc,<timestamp_ns>,x,y,z
   gyro,<timestamp_ns>,x,y,z
   ```
4. **Loss and restarts.** Gaps in `seq` are counted as lost packets. A large backwards jump in `seq` means the watch restarted its stream.

Measured on a real watch (2026-12-09):
- about 100 Hz per sensor
- 0–0.13 % packet loss
- latency: median 26 ms, p95 81 ms

## Dataset layout (`data/dataset/`, not committed)

```
participants.csv                  id, created, wrist, handedness, age_band   (no names)
manifest.csv                      one row per rep across all sessions
P001/S20261210_120000/
  session.json                    metadata, settings, app version, watch_ip, simulated flag
  stream_*.csv                    raw: recv_ns,seq,sensor,timestamp_ns,laptop_ns,x,y,z
  events.csv                      laptop_ns,event(start/end/redo/skip),gesture,rep,trial
  reps.csv                        per-rep status + quality metrics
  reps/t001_right_r01.csv         laptop_ns,timestamp_ns,sensor,x,y,z,seq,label,participant,session,rep
  quality_report.txt
```

**Labels.** The definitions and on-screen demonstrations are in [GESTURE_PROTOCOL.md](GESTURE_PROTOCOL.md). There are 10 labels:
- `right`, `left`, `up`, `down`
- `up_right`, `up_left`, `down_right`, `down_left`
- `double_tap`: thumb against index and middle fingers, twice
- `none`: relaxed, still hand

**Quality check per rep.** A rep **fails** and is re-queued if:
- either sensor has less than 90 % of the expected samples
- any gap between samples is longer than 200 ms
- there is no movement for a gesture: gyro peak below 0.5 rad/s

A rep gets a **warn** if a packet was lost or a gap is longer than 50 ms.

**Simulated data.** Sessions recorded from `tools/fake_watch.py` are flagged `simulated: true`, and `check_dataset.py` reports them for exclusion.
