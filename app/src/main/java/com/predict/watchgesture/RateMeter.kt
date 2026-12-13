package com.predict.watchgesture

/** Counts events and reports events/second once each window (event timestamps, ns) has elapsed. */
class RateMeter(private val windowNs: Long = 1_000_000_000L) {
    private var start = -1L
    private var count = 0
    var hz = 0.0
        private set

    /** Starts over (a new session's recording). */
    fun reset() { start = -1L; count = 0; hz = 0.0 }

    /** Returns true when a new rate was computed. */
    fun onEvent(tNs: Long): Boolean {
        if (start < 0) { start = tNs; count = 0; return false }
        count++
        val dt = tNs - start
        if (dt < windowNs) return false
        hz = count * 1e9 / dt
        start = tNs; count = 0
        return true
    }
}
