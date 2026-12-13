package com.predict.watchgesture

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Intent
import android.content.pm.ServiceInfo
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.os.Handler
import android.os.HandlerThread
import android.os.PowerManager
import android.os.SystemClock
import android.util.Log
import kotlinx.coroutines.flow.MutableStateFlow
import java.io.BufferedWriter
import java.io.File
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale

data class Reading(val x: Float = 0f, val y: Float = 0f, val z: Float = 0f, val hz: Double = 0.0, val count: Long = 0)
data class LiveState(
    val recording: Boolean = false,
    val acc: Reading = Reading(),
    val gyro: Reading = Reading(),
    val file: String? = null,
    val error: String? = null,
    val stream: String = "",
)

/**
 * Foreground service that streams accelerometer + gyroscope at SENSOR_DELAY_FASTEST to CSV.
 * CSV: sensor,timestamp_ns,wall_time_ns,x,y,z
 *  timestamp_ns = SensorEvent.timestamp (SystemClock.elapsedRealtimeNanos base, monotonic)
 *  wall_time_ns = timestamp_ns + (wall clock - elapsedRealtime) offset taken at start
 */
class SensorRecorderService : Service(), SensorEventListener {

    companion object {
        const val TAG = "GestureCapture"
        const val HEADER = "sensor,timestamp_ns,wall_time_ns,x,y,z\n"
        val live = MutableStateFlow(LiveState())
    }

    private lateinit var sm: SensorManager
    private lateinit var thread: HandlerThread
    private var writer: BufferedWriter? = null
    private var wakeLock: PowerManager.WakeLock? = null
    private var streamer: UdpStreamer? = null
    private var wallOffsetNs = 0L
    private val accRate = RateMeter()
    private val gyroRate = RateMeter()
    private var accN = 0L
    private var gyroN = 0L
    private var lastAccUiNs = 0L
    private var lastGyroUiNs = 0L

    override fun onBind(intent: Intent?) = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        if (writer != null) return START_NOT_STICKY
        startForeground(1, notification(), ServiceInfo.FOREGROUND_SERVICE_TYPE_HEALTH)

        sm = getSystemService(SENSOR_SERVICE) as SensorManager
        val acc = sm.getDefaultSensor(Sensor.TYPE_ACCELEROMETER)
        val gyro = sm.getDefaultSensor(Sensor.TYPE_GYROSCOPE)
        if (acc == null || gyro == null) {
            live.value = LiveState(error = "Missing sensor: acc=${acc != null} gyro=${gyro != null}")
            stopSelf(); return START_NOT_STICKY
        }

        val file = newFile()
        writer = file.bufferedWriter().apply { write(HEADER) }
        wallOffsetNs = System.currentTimeMillis() * 1_000_000L - SystemClock.elapsedRealtimeNanos()

        wakeLock = (getSystemService(POWER_SERVICE) as PowerManager)
            .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "$TAG:rec").apply { acquire(4 * 60 * 60 * 1000L) }

        thread = HandlerThread("imu").apply { start() }
        val h = Handler(thread.looper)
        streamer = UdpStreamer(this) { id, done -> h.post { refresh(id); done() } }.apply { start() }
        sm.registerListener(this, acc, SensorManager.SENSOR_DELAY_FASTEST, 0, h)
        sm.registerListener(this, gyro, SensorManager.SENSOR_DELAY_FASTEST, 0, h)

        live.value = LiveState(recording = true, file = file.absolutePath)
        Log.i(TAG, "Recording to ${file.absolutePath} acc=${acc.name} (min ${acc.minDelay}us) gyro=${gyro.name} (min ${gyro.minDelay}us)")
        return START_NOT_STICKY
    }

    // Runs on the "imu" HandlerThread.
    override fun onSensorChanged(e: SensorEvent) {
        val w = writer ?: return
        val isAcc = e.sensor.type == Sensor.TYPE_ACCELEROMETER
        val t = e.timestamp
        w.write(if (isAcc) "acc," else "gyro,")
        w.write("$t,${t + wallOffsetNs},${e.values[0]},${e.values[1]},${e.values[2]}\n")
        streamer?.add(if (isAcc) "acc" else "gyro", t, e.values[0], e.values[1], e.values[2])

        val newRate = if (isAcc) { accN++; accRate.onEvent(t) } else { gyroN++; gyroRate.onEvent(t) }
        if (newRate) Log.i(TAG, "rate acc=%.1fHz gyro=%.1fHz n=%d/%d".format(accRate.hz, gyroRate.hz, accN, gyroN))

        // UI at ~10 Hz per sensor (separate clocks, or acc always wins the shared slot); file gets every sample
        val lastUi = if (isAcc) lastAccUiNs else lastGyroUiNs
        if (t - lastUi > 100_000_000L) {
            if (isAcc) lastAccUiNs = t else lastGyroUiNs = t
            val s = live.value
            val r = Reading(e.values[0], e.values[1], e.values[2], if (isAcc) accRate.hz else gyroRate.hz, if (isAcc) accN else gyroN)
            val st = streamer?.status ?: ""
            live.value = if (isAcc) s.copy(acc = r, stream = st) else s.copy(gyro = r, stream = st)
        }
    }

    override fun onAccuracyChanged(sensor: Sensor?, accuracy: Int) {}

    private fun newFile(): File {
        val stamp = SimpleDateFormat("yyyyMMdd_HHmmss", Locale.US).format(Date())
        return File(getExternalFilesDir(null) ?: filesDir, "imu_$stamp.csv")
    }

    /** On the "imu" thread (no sample is written meanwhile): the laptop confirmed it saved the session, so this
     *  recording's backup and every earlier backup (idle tails left between OK and Stop, older recordings) are
     *  deleted and a fresh file started; counters reset. Sensors and streaming keep running. */
    private fun refresh(id: String) {
        val old = live.value.file?.let(::File)
        writer?.close()
        val file = newFile().let { if (it == old) File(it.parentFile, it.nameWithoutExtension + "_b.csv") else it }
        writer = file.bufferedWriter().apply { write(HEADER) }
        val stale = Backups.stale(file.parentFile?.listFiles()?.toList() ?: emptyList(), keep = file)
        stale.forEach { it.delete() }
        accN = 0; gyroN = 0; lastAccUiNs = 0; lastGyroUiNs = 0
        accRate.reset(); gyroRate.reset()
        live.value = live.value.copy(file = file.absolutePath, acc = Reading(), gyro = Reading())
        Log.i(TAG, "Session $id saved on the laptop: deleted ${stale.size} backup(s) incl. ${old?.name}, recording to ${file.name}")
    }

    override fun onDestroy() {
        if (::sm.isInitialized) sm.unregisterListener(this)
        if (::thread.isInitialized) {
            // Close on the sensor thread so no write races the close; quitSafely drains queued events first.
            Handler(thread.looper).post { writer?.close(); writer = null }
            thread.quitSafely()
            thread.join(2000)
        }
        streamer?.stop(); streamer = null
        wakeLock?.let { if (it.isHeld) it.release() }
        live.value = live.value.copy(recording = false)
        Log.i(TAG, "Stopped. samples acc=$accN gyro=$gyroN")
        super.onDestroy()
    }

    private fun notification(): Notification {
        val nm = getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel("rec", "Recording", NotificationManager.IMPORTANCE_LOW))
        return Notification.Builder(this, "rec")
            .setContentTitle("Recording IMU")
            .setSmallIcon(android.R.drawable.ic_media_play)
            .setOngoing(true)
            .build()
    }
}
