package com.sangam.phoneagent.device

import android.app.ActivityManager
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.os.BatteryManager
import android.os.Build
import android.os.Debug
import android.os.PowerManager
import java.io.File

/** Memory, heat and battery readings, sampled while the agent works. */
class DeviceMonitor(private val ctx: Context) {
    data class Sample(
        val atMs: Long,
        val appMemoryMb: Int,       // proportional set size of this app (includes model pages in use)
        val nativeHeapMb: Int,
        val freeRamMb: Int,
        val totalRamMb: Int,
        val batteryTempC: Double,
        val batteryPct: Int,
        val charging: Boolean,
        val thermalStatus: Int,     // 0 none .. 6 shutdown (PowerManager.THERMAL_STATUS_*)
        val thermalHeadroom: Float, // 1.0 = about to throttle, NaN if the phone does not say
        val cpuTempC: Double?,      // hottest readable thermal zone, often hidden by the phone
    )

    private val am = ctx.getSystemService(ActivityManager::class.java)
    private val pm = ctx.getSystemService(PowerManager::class.java)

    fun sample(): Sample {
        val mi = ActivityManager.MemoryInfo().also { am.getMemoryInfo(it) }
        val battery = ctx.registerReceiver(null, IntentFilter(Intent.ACTION_BATTERY_CHANGED))
        val temp = (battery?.getIntExtra(BatteryManager.EXTRA_TEMPERATURE, 0) ?: 0) / 10.0
        val level = battery?.getIntExtra(BatteryManager.EXTRA_LEVEL, -1) ?: -1
        val scale = battery?.getIntExtra(BatteryManager.EXTRA_SCALE, 100) ?: 100
        val plugged = (battery?.getIntExtra(BatteryManager.EXTRA_PLUGGED, 0) ?: 0) != 0
        val headroom = if (Build.VERSION.SDK_INT >= 30) try { pm.getThermalHeadroom(10) } catch (e: Exception) { Float.NaN } else Float.NaN
        return Sample(
            atMs = System.currentTimeMillis(),
            appMemoryMb = (Debug.getPss() / 1024).toInt(),
            nativeHeapMb = (Debug.getNativeHeapAllocatedSize() / (1024 * 1024)).toInt(),
            freeRamMb = (mi.availMem / (1024 * 1024)).toInt(),
            totalRamMb = (mi.totalMem / (1024 * 1024)).toInt(),
            batteryTempC = temp,
            batteryPct = if (level >= 0) level * 100 / scale else -1,
            charging = plugged,
            thermalStatus = pm.currentThermalStatus,
            thermalHeadroom = headroom,
            cpuTempC = cpuTemp(),
        )
    }

    private fun cpuTemp(): Double? {
        val zones = File("/sys/class/thermal").listFiles { f -> f.name.startsWith("thermal_zone") } ?: return null
        var best: Double? = null
        for (z in zones) {
            val type = try { File(z, "type").readText().trim().lowercase() } catch (e: Exception) { continue }
            if (!(type.contains("cpu") || type.contains("soc") || type.contains("tsens") || type.contains("mtktscpu"))) continue
            val v = try { File(z, "temp").readText().trim().toDouble() } catch (e: Exception) { continue }
            val c = if (v > 1000) v / 1000 else v
            if (c in 10.0..130.0) best = maxOf(best ?: c, c)
        }
        return best
    }

    companion object {
        fun thermalName(s: Int) = when (s) {
            0 -> "none"; 1 -> "light"; 2 -> "moderate"; 3 -> "severe"; 4 -> "critical"; 5 -> "emergency"; 6 -> "shutdown"; else -> "?"
        }

        fun phone(): String {
            val soc = if (Build.VERSION.SDK_INT >= 31) "${Build.SOC_MANUFACTURER} ${Build.SOC_MODEL}" else Build.HARDWARE
            return "${Build.MANUFACTURER} ${Build.MODEL} ($soc), Android ${Build.VERSION.RELEASE}, ${Runtime.getRuntime().availableProcessors()} cores"
        }
    }
}
