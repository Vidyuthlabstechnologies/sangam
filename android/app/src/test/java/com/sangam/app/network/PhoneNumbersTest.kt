package com.sangam.app.network

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class PhoneNumbersTest {
    @Test
    fun indianFormsFoldToOneNumber() {
        val want = "+919876543210"
        listOf(
            "9876543210", "98765 43210", "098765 43210", "919876543210", "+919876543210",
            "+91 98765-43210", "+9109876543210", "+91919876543210", "0091 98765 43210",
        ).forEach { assertEquals(it, want, PhoneNumbers.toE164(it)) }
    }

    @Test
    fun landlineWithStdCode() {
        assertEquals("+918045671234", PhoneNumbers.toE164("080 4567 1234"))
    }

    @Test
    fun foreignNumbersKeptAsTyped() {
        assertEquals("+14155552671", PhoneNumbers.toE164("+1 415 555 2671"))
    }

    @Test
    fun rejectsIncompleteOrInvalid() {
        assertNull(PhoneNumbers.toE164("+91"))
        assertNull(PhoneNumbers.toE164(""))
        assertNull(PhoneNumbers.toE164("98765"))
        assertNull(PhoneNumbers.toE164("1234567890")) // Indian numbers never start with 0 or 1
        assertNull(PhoneNumbers.toE164("98765432101"))
    }
}
