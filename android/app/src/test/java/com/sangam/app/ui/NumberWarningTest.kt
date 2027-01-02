package com.sangam.app.ui

import android.app.Application
import android.graphics.Bitmap
import android.graphics.Canvas
import androidx.activity.ComponentActivity
import androidx.compose.ui.test.junit4.createAndroidComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.test.core.app.ApplicationProvider
import androidx.test.ext.junit.runners.AndroidJUnit4
import com.sangam.app.ui.screens.DashboardScreen
import com.sangam.app.ui.theme.SangamTheme
import java.io.File
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(AndroidJUnit4::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(application = Application::class, qualifiers = "w360dp-h1400dp-xhdpi", sdk = [34])
class NumberWarningTest {
    @get:Rule
    val compose = createAndroidComposeRule<ComponentActivity>()
    private var opened = 0

    @Before
    fun backend() = FakeBackend.start(ApplicationProvider.getApplicationContext())

    @After
    fun reset() {
        FakeBackend.releaseOn = null
    }

    private fun show(releaseOn: String?) {
        FakeBackend.releaseOn = releaseOn
        compose.setContent { SangamTheme(darkTheme = false) { DashboardScreen(onNavigateToOnboarding = { opened++ }) } }
        repeat(15) {
            Thread.sleep(100)
            compose.waitForIdle()
        }
    }

    private fun warnings() =
        compose.onAllNodesWithText("You may lose your number", substring = true).fetchSemanticsNodes().size

    @Test
    fun `the home screen warns before the number goes`() {
        show("2027-02-01")
        val text = "Your plan has ended. You may lose your number +918041234567 from 1 Feb 2027. Choose a plan to keep it."
        compose.onNodeWithText(text, substring = true).performClick()
        assertEquals(1, opened)
        val view = compose.activity.window.decorView
        val bitmap = Bitmap.createBitmap(view.width, view.height, Bitmap.Config.ARGB_8888)
        view.draw(Canvas(bitmap))
        val out = File("build/screenshots/number_warning.png").apply { parentFile?.mkdirs() }
        out.outputStream().use { bitmap.compress(Bitmap.CompressFormat.PNG, 100, it) }
    }

    @Test
    fun `nothing is shown while the plan runs`() {
        show(null)
        assertEquals(0, warnings())
    }
}
