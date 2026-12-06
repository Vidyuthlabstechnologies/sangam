package com.sangam.app

import android.Manifest
import android.content.pm.PackageManager
import android.os.Build
import android.os.Bundle
import androidx.activity.result.contract.ActivityResultContracts
import androidx.core.content.ContextCompat
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.Surface
import androidx.compose.ui.Modifier
import androidx.navigation.compose.rememberNavController
import com.sangam.app.network.TokenManager
import com.sangam.app.ui.navigation.Routes
import com.sangam.app.ui.navigation.SangamNavHost
import com.sangam.app.ui.theme.SangamTheme

class MainActivity : ComponentActivity() {
    // Applies the in-app language on Android 12 and older; 13+ handles it natively.
    override fun attachBaseContext(newBase: android.content.Context) {
        super.attachBaseContext(com.sangam.app.ui.components.AppLanguage.wrap(newBase))
    }
    // Android 13+ shows no notifications until the user allows them, so call
    // outcomes, callback requests and approvals never appeared on most new phones.
    private val notificationPermission =
        registerForActivityResult(ActivityResultContracts.RequestPermission()) { }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU &&
            TokenManager.isLoggedIn() &&
            ContextCompat.checkSelfPermission(this, Manifest.permission.POST_NOTIFICATIONS) !=
            PackageManager.PERMISSION_GRANTED
        ) {
            notificationPermission.launch(Manifest.permission.POST_NOTIFICATIONS)
        }
        setContent {
            SangamTheme {
                Surface(modifier = Modifier.fillMaxSize()) {
                    val navController = rememberNavController()
                    val startDest = if (TokenManager.isLoggedIn()) Routes.DASHBOARD else Routes.LOGIN
                    SangamNavHost(navController = navController, startDestination = startDest)
                }
            }
        }
    }
}
