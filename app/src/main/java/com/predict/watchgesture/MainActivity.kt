package com.predict.watchgesture

import android.content.Intent
import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.runtime.Composable
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.text.style.TextAlign
import androidx.wear.compose.foundation.lazy.ScalingLazyColumn
import androidx.wear.compose.material3.Button
import androidx.wear.compose.material3.MaterialTheme
import androidx.wear.compose.material3.Text

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContent { MaterialTheme { Screen() } }
    }

    @Composable
    private fun Screen() {
        val s by SensorRecorderService.live.collectAsState()
        val svc = Intent(this, SensorRecorderService::class.java)
        ScalingLazyColumn(Modifier.fillMaxWidth()) {
            item {
                Button(
                    onClick = { if (s.recording) stopService(svc) else startForegroundService(svc) },
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(if (s.recording) "Stop" else "Start") }
            }
            item { SensorText("Acc m/s²", s.acc) }
            item { SensorText("Gyro rad/s", s.gyro) }
            if (s.recording) item { Text(s.stream, style = MaterialTheme.typography.bodySmall, textAlign = TextAlign.Center) }
            s.error?.let { item { Text(it, color = MaterialTheme.colorScheme.error) } }
            s.file?.let { item { Text(it.substringAfterLast('/'), style = MaterialTheme.typography.bodySmall) } }
        }
    }

    @Composable
    private fun SensorText(label: String, r: Reading) = Text(
        "$label  %.1f Hz\n%.2f  %.2f  %.2f\nn=%d".format(r.hz, r.x, r.y, r.z, r.count),
        modifier = Modifier.fillMaxWidth(),
        textAlign = TextAlign.Center,
        style = MaterialTheme.typography.bodySmall,
    )
}
