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
}
