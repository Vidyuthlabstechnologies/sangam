package com.sangam.app.util

import org.junit.Assert.assertEquals
import org.junit.Test
import java.time.ZoneId

class UtilTest {
    private val ist = ZoneId.of("Asia/Kolkata")

    @Test
    fun naiveServerTimeIsUtc() {
        assertEquals("6 Dec, 1:04 am", ServerTime.label("2026-12-05T19:34:10.470449", ist, java.util.Locale.ENGLISH))
    }

    @Test
    fun offsetServerTimeIsRespected() {
        assertEquals("6 Dec, 1:04 am", ServerTime.label("2026-12-05T19:34:10Z", ist, java.util.Locale.ENGLISH))
        assertEquals("", ServerTime.label(null, ist, java.util.Locale.ENGLISH))
    }

    @Test
    fun csvCellsCannotRunFormulas() {
        assertEquals("\"'=HYPERLINK(\"\"x\"\")\"", csvCell("=HYPERLINK(\"x\")"))
        assertEquals("\"'+91 98765\"", csvCell("+91 98765"))
        assertEquals("\"Ravi \"\"RK\"\" Kumar\"", csvCell("Ravi \"RK\" Kumar"))
        assertEquals("\"a b\"", csvCell("a\nb"))
    }
}
