import java.net.URI
import java.security.MessageDigest

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

// llama.cpp, the on-phone thinking engine, built from source. Taken from the
// llama-cpp-python 0.3.38 source package on PyPI (it vendors llama.cpp from
// November 2026, with Gemma 4 support), pinned by checksum.
val llamaSdistUrl = "https://files.pythonhosted.org/packages/6c/50/e3eba8a25c3927659da15d80bdc3f5ce8692f4f7cda16eeabde5185e1164/llama_cpp_python-0.3.38.tar.gz"
val llamaSdistSha256 = "0570c9736b5e2a239b651da18687238eeba7fc2369dcdfd8cbb009dc1321e23f"
val llamaDir = layout.buildDirectory.dir("llama-src").get().asFile
val llamaSrc = File(llamaDir, "llama_cpp_python-0.3.38/vendor/llama.cpp")

val fetchLlamaCpp by tasks.registering {
    outputs.dir(llamaDir)
    onlyIf { !File(llamaSrc, "CMakeLists.txt").exists() }
    doLast {
        llamaDir.mkdirs()
        val tgz = File(llamaDir, "llama.tar.gz")
        URI(llamaSdistUrl).toURL().openStream().use { input -> tgz.outputStream().use { input.copyTo(it) } }
        val sha = MessageDigest.getInstance("SHA-256").digest(tgz.readBytes()).joinToString("") { "%02x".format(it) }
        check(sha == llamaSdistSha256) { "llama.cpp source checksum mismatch: $sha" }
        providers.exec { commandLine("tar", "xzf", tgz.absolutePath, "-C", llamaDir.absolutePath) }.result.get()
        tgz.delete()
    }
}
tasks.named("preBuild") { dependsOn(fetchLlamaCpp) }

android {
    namespace = "com.sangam.phoneagent"
    compileSdk = 35
    ndkVersion = "28.2.13676358"

    defaultConfig {
        // Separate from the main app, so both can be installed side by side.
        applicationId = "com.mldynamic.sangamitra.phoneagent"
        minSdk = 29
        targetSdk = 35
        versionCode = (project.findProperty("VERSION_CODE") as String?)?.toInt() ?: 1
        versionName = (project.findProperty("VERSION_NAME") as String?) ?: "0.1.0"
        // Phones are arm64. -PwithX86 adds x86_64 for a smoke test on a computer emulator.
        ndk { abiFilters += listOf("arm64-v8a") + if (project.hasProperty("withX86")) listOf("x86_64") else emptyList() }
        externalNativeBuild {
            cmake {
                arguments += listOf(
                    "-DLLAMA_SRC=${llamaSrc.absolutePath}",
                    "-DCMAKE_BUILD_TYPE=Release",
                    "-DANDROID_STL=c++_shared",
                )
            }
        }
    }

    buildTypes {
        // A test build, signed with the debug key so anyone can sideload it,
        // but with optimised native code (a debug llama.cpp is ~10x slower).
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    externalNativeBuild {
        cmake {
            path = file("src/main/cpp/CMakeLists.txt")
            version = "3.22.1"
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
    buildFeatures {
        compose = true
        buildConfig = true
    }
    packaging { jniLibs { useLegacyPackaging = true } }
}

dependencies {
    implementation(project(":core"))
    implementation("com.microsoft.onnxruntime:onnxruntime-android:1.32.0")
    implementation("com.github.mik3y:usb-serial-for-android:3.9.0")

    implementation("androidx.core:core-ktx:1.13.1")
    implementation("androidx.activity:activity-compose:1.9.3")
    implementation("androidx.lifecycle:lifecycle-viewmodel-compose:2.8.7")
    implementation("androidx.lifecycle:lifecycle-runtime-compose:2.8.7")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.9.0")
    val composeBom = platform("androidx.compose:compose-bom:2024.11.00")
    implementation(composeBom)
    implementation("androidx.compose.material3:material3")
    implementation("androidx.compose.ui:ui")
    implementation("androidx.compose.material:material-icons-core")
}
