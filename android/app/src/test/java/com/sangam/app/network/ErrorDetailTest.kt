package com.sangam.app.network

import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import retrofit2.HttpException
import retrofit2.Response

@RunWith(RobolectricTestRunner::class)
@Config(application = android.app.Application::class, sdk = [34])
class ErrorDetailTest {
    private fun refusal(code: Int, detail: String) = HttpException(
        Response.error<Unit>(code, """{"detail":"$detail"}""".toResponseBody("application/json".toMediaType()))
    )

    @Test
    fun `a missing plan is told apart from other refusals`() {
        val plan = "Your plan is not approved yet. Calls, numbers and AI features start once it is."
        assertTrue(refusal(403, plan).needsPlan())
        assertFalse(refusal(403, "Admins only").needsPlan())
        assertFalse(refusal(409, plan).needsPlan())
    }

    @Test
    fun `the detail can be read more than once`() {
        val error = refusal(409, "That number was just taken")
        assertEquals("That number was just taken", error.serverDetail())
        assertEquals("That number was just taken", error.serverDetail())
    }
}
