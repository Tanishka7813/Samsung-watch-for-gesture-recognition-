package com.predict.watchgesture

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.wifi.WifiManager
import android.os.SystemClock
import android.util.Log
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.InetSocketAddress
import kotlin.concurrent.thread

/**
 * Streams samples to the laptop receiver (tools/receiver.py) over Wi-Fi UDP.
 *
 * Discovery: the laptop sends "GWG_PING <laptop_ns>" (broadcast or unicast) to watch port 5006 once a second.
 * The watch answers "GWG_PONG <laptop_ns> <watch_elapsed_ns>" (for RTT + clock offset) and from then on sends
 * data packets to the laptop's port 5005: "GWG1 <seq>\n" followed by lines "sensor,timestamp_ns,x,y,z".
 * Wear OS routes traffic over the phone's Bluetooth proxy by default, so the socket is bound to an
 * explicitly requested Wi-Fi network.
 */
class UdpStreamer(ctx: Context, private val onSaved: (id: String, done: () -> Unit) -> Unit = { _, done -> done() }) {
    companion object {
        const val CTRL_PORT = 5006
        const val FLUSH_NS = 20_000_000L // one packet per 20 ms (~4 samples)
    }

    private val cm = ctx.getSystemService(ConnectivityManager::class.java)
    private val wifi = ctx.applicationContext.getSystemService(WifiManager::class.java)
    private val mcLock = wifi.createMulticastLock("gwg").apply { setReferenceCounted(false) } // lets broadcast pings through
    // Without it Wi-Fi power save queued packets and delivered them in bursts 2-6 s late (studio session P002/2).
    // Low-latency mode applies while the app is in front with the screen on, which MainActivity keeps while streaming.
    private val latencyLock = wifi.createWifiLock(WifiManager.WIFI_MODE_FULL_LOW_LATENCY, "gwg:stream")
        .apply { setReferenceCounted(false) }
    @Volatile private var socket: DatagramSocket? = null
    @Volatile private var target: InetSocketAddress? = null
    @Volatile var status = "requesting Wi-Fi"
        private set
    @Volatile private var lastSaved: String? = null
    private val buf = StringBuilder()
    private var seq = 0L
    private var lastFlushNs = 0L

    private val cb = object : ConnectivityManager.NetworkCallback() {
        override fun onAvailable(network: Network) {
            try {
                val s = DatagramSocket(null).apply { reuseAddress = true; bind(InetSocketAddress(CTRL_PORT)) }
                network.bindSocket(s)
                socket = s
                status = "Wi-Fi up, waiting for laptop"
                thread(name = "udp-ctrl", isDaemon = true) { listen(s) }
            } catch (e: Exception) {
                status = "socket error: ${e.message}"; Log.e(SensorRecorderService.TAG, "udp", e)
            }
        }

        override fun onLost(network: Network) {
            socket?.close(); socket = null; target = null; status = "Wi-Fi lost"
        }
    }

    fun start() {
        mcLock.acquire()
        latencyLock.acquire()
        cm.requestNetwork(NetworkRequest.Builder().addTransportType(NetworkCapabilities.TRANSPORT_WIFI).build(), cb)
    }

    fun stop() {
        runCatching { cm.unregisterNetworkCallback(cb) } // releases the Wi-Fi request (battery)
        socket?.close(); socket = null; target = null
        if (mcLock.isHeld) mcLock.release()
        if (latencyLock.isHeld) latencyLock.release()
    }

    private fun listen(s: DatagramSocket) {
        val pkt = DatagramPacket(ByteArray(256), 256)
        while (!s.isClosed) {
            try {
                s.receive(pkt)
                val parts = String(pkt.data, 0, pkt.length).trim().split(' ')
                if (parts.size == 2 && parts[0] == "GWG_SAVED") {
                    // The laptop saved a session: clear the backup of it. Only the laptop this watch streams to may
                    // ask, and a repeated request (the laptop retries until it hears back) clears nothing new.
                    val from = pkt.socketAddress
                    if (target?.address == pkt.address) {
                        val ok = "GWG_SAVED_OK ${parts[1]}".toByteArray()
                        val reply = { s.send(DatagramPacket(ok, ok.size, from)) }
                        if (parts[1] == lastSaved) reply() else onSaved(parts[1]) { lastSaved = parts[1]; runCatching { reply() } }
                    }
                } else if (parts.size == 2 && parts[0] == "GWG_PING") {
                    val reply = "GWG_PONG ${parts[1]} ${SystemClock.elapsedRealtimeNanos()}".toByteArray()
                    s.send(DatagramPacket(reply, reply.size, pkt.socketAddress))
                    if (target?.address != pkt.address) Log.i(SensorRecorderService.TAG, "Streaming to ${pkt.address}:${pkt.port}")
                    target = InetSocketAddress(pkt.address, pkt.port)
                    status = "streaming to ${pkt.address.hostAddress}"
                }
            } catch (e: Exception) {
                if (!s.isClosed) Log.w(SensorRecorderService.TAG, "udp rx: ${e.message}")
            }
        }
    }

    /** Called on the sensor thread for every sample. */
    fun add(sensor: String, tNs: Long, x: Float, y: Float, z: Float) {
        val dst = target ?: return
        buf.append(sensor).append(',').append(tNs).append(',').append(x).append(',').append(y).append(',').append(z).append('\n')
        if (tNs - lastFlushNs < FLUSH_NS) return
        lastFlushNs = tNs
        val bytes = "GWG1 ${seq++}\n$buf".toByteArray()
        buf.setLength(0)
        try {
            socket?.send(DatagramPacket(bytes, bytes.size, dst))
        } catch (e: Exception) {
            status = "send error: ${e.message}" // seq still advanced, so the receiver counts it as lost
        }
    }
}
