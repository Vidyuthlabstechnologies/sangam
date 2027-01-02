package com.sangam.app.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.*
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.semantics.heading
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.dp

internal val OwnerInk = Color(0xFF102F3A)
internal val OwnerGold = Color(0xFFFFBC58)

@Composable
internal fun OwnerPanel(label: String, title: String, content: @Composable ColumnScope.() -> Unit = {}) {
    Surface(shape = RoundedCornerShape(22.dp), color = OwnerInk, contentColor = Color.White) {
        Column(
            Modifier.fillMaxWidth()
                .background(Brush.linearGradient(listOf(Color(0xFF114451), Color(0xFF101F31))))
                .padding(18.dp),
            verticalArrangement = Arrangement.spacedBy(9.dp),
        ) {
            Text(label, color = OwnerGold, style = MaterialTheme.typography.labelLarge)
            Text(title, style = MaterialTheme.typography.headlineSmall, fontWeight = FontWeight.Bold,
                modifier = Modifier.semantics { heading() })
            content()
        }
    }
}

@Composable
internal fun OwnerMetric(label: String, value: String, modifier: Modifier = Modifier) {
    Surface(modifier = modifier.semantics(mergeDescendants = true) {},
        color = Color.White.copy(alpha = 0.09f), contentColor = Color.White,
        shape = RoundedCornerShape(14.dp)) {
        Column(Modifier.padding(12.dp)) {
            Text(value, style = MaterialTheme.typography.titleLarge, fontWeight = FontWeight.Bold)
            Text(label, style = MaterialTheme.typography.bodySmall)
        }
    }
}
