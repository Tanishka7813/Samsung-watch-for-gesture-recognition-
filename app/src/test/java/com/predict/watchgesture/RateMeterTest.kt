package com.predict.watchgesture

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class RateMeterTest {
    @Test fun reports100HzAfterOneSecond() {
        val m = RateMeter()
        var t = 5_000_000_000L
        assertFalse(m.onEvent(t))
        repeat(99) { t += 10_000_000L; assertFalse(m.onEvent(t)) }
        t += 10_000_000L
        assertTrue(m.onEvent(t))
        assertEquals(100.0, m.hz, 1e-9)
    }

    @Test fun resetStartsANewSession() {
        val m = RateMeter()
        var t = 0L
        repeat(101) { m.onEvent(t); t += 10_000_000L }
        assertEquals(100.0, m.hz, 1e-9)
        m.reset()
        assertEquals(0.0, m.hz, 1e-9)
        t += 60_000_000_000L  // a minute later: the old window must not count
        assertFalse(m.onEvent(t))
        repeat(49) { t += 20_000_000L; assertFalse(m.onEvent(t)) }  // 50 Hz: the 1 s window fills after 50 events
        t += 20_000_000L
        assertTrue(m.onEvent(t))
        assertEquals(50.0, m.hz, 1e-9)
    }
}
