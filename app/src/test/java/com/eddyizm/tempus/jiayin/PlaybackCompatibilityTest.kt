package com.eddyizm.tempus.jiayin

import com.eddyizm.tempus.jiayin.core.*
import org.junit.Assert.*
import org.junit.Test

class PlaybackCompatibilityTest {
    private val flac = Track("1", "Example", format = "flac")
    @Test fun routingAndBitrate() {
        val p = PlaybackCompatibility
        for (t in listOf(flac.copy(path = "music/a.APE", format = null), flac.copy(format = "WmA"), flac.copy(format = "asf"))) {
            assertEquals("mp3" to "256", p.stream(t, "raw", "0", false))
            assertEquals("mp3" to "128", p.stream(t, "mp3", "128", false))
        }
        assertEquals("raw" to "0", p.stream(flac, "raw", "0", false))
        assertEquals("mp3" to "256", p.stream(flac, "raw", "0", true))
    }
    @Test fun tailIsBoundedAndNeedsRealPlayback() {
        val p = PlaybackCompatibility
        assertTrue(p.nearEnd(200000,194400,40000))
        assertFalse(p.nearEnd(200000,194400,0))
        assertFalse(p.nearEnd(200000,190000,40000))
        assertFalse(p.nearEnd(0,0,10000))
        assertFalse(p.nearEnd(8000,5000,4000))
    }
    @Test fun historyIsBoundedAndNewestFirst() {
        val h = (1..100).fold(IncidentHistory()) { a, n ->
            a.add(PlaybackIncident("$n", 0, "song", 0, "decode", "raw", "stop"))
        }
        assertEquals(50, h.items.size)
        assertEquals("100", h.items.first().id)
        assertEquals("51", h.items.last().id)
    }
}
