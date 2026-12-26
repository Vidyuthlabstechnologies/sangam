import java.net.URI
import java.security.MessageDigest
import java.util.zip.ZipFile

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

// espeak-ng 1.52 (GPL-3.0-or-later), the Telugu and Hindi pronunciation engine
// for owner voices, built from Debian's source package, pinned by checksum.
val espeakTarUrl = "https://deb.debian.org/debian/pool/main/e/espeak-ng/espeak-ng_1.52.0+dfsg.orig.tar.gz"
val espeakTarSha256 = "d2a886bae3547a15c52801cb37e415230834a7ee7f9a57352b98d60454d97cea"
val espeakDir = layout.buildDirectory.dir("espeak-src").get().asFile
val espeakSrc = File(espeakDir, "espeak-ng-1.52.0+dfsg")

// Its compiled pronunciation data comes from the piper-tts 1.9.2 wheel, the
// exact data the owner voices are trained with. Only Telugu, Hindi and English
// (for English words inside Indian sentences) are kept: about 1 MB.
val piperWheelUrl = "https://files.pythonhosted.org/packages/3d/45/fc821cfc3d380a754f7056aebbaf89d3b836130466842d29870e347c8dd3/piper_tts-1.9.2-cp39-abi3-manylinux_2_17_x86_64.manylinux2014_x86_64.manylinux_2_28_x86_64.whl"
val piperWheelSha256 = "d6a62533362dc536efba5a71723a53c12676466904bea0ffe0d9e731b2e212a5"
val espeakAssets = layout.buildDirectory.dir("generated/espeak-assets").get().asFile
val espeakDataFiles = listOf(
    "phontab", "phonindex", "phondata", "intonations",
    "te_dict", "hi_dict", "en_dict", "lang/dra/te", "lang/inc/hi", "lang/gmw/en",
)

fun download(url: String, sha256: String, to: File) {
    to.parentFile.mkdirs()
    URI(url).toURL().openStream().use { input -> to.outputStream().use { input.copyTo(it) } }
    val sha = MessageDigest.getInstance("SHA-256").digest(to.readBytes()).joinToString("") { "%02x".format(it) }
    check(sha == sha256) { "Checksum mismatch for $url: $sha" }
}

val fetchEspeak by tasks.registering {
    outputs.dir(espeakDir)
    onlyIf { !File(espeakSrc, "src/libespeak-ng/translate.c").exists() }
    doLast {
        val tgz = File(espeakDir, "espeak.tar.gz")
        download(espeakTarUrl, espeakTarSha256, tgz)
        providers.exec { commandLine("tar", "xzf", tgz.absolutePath, "-C", espeakDir.absolutePath) }.result.get()
        tgz.delete()
    }
}

val fetchEspeakData by tasks.registering {
    outputs.dir(espeakAssets)
    onlyIf { !File(espeakAssets, "espeak-ng-data/te_dict").exists() }
    doLast {
        val whl = File(temporaryDir, "piper.whl")
        download(piperWheelUrl, piperWheelSha256, whl)
        ZipFile(whl).use { zip ->
            for (name in espeakDataFiles) {
                val entry = zip.getEntry("piper_tts/espeak-ng-data/$name") ?: error("Missing $name in piper wheel")
                val out = File(espeakAssets, "espeak-ng-data/$name").apply { parentFile.mkdirs() }
                zip.getInputStream(entry).use { input -> out.outputStream().use { input.copyTo(it) } }
            }
        }
        whl.delete()
    }
}
tasks.named("preBuild") { dependsOn(fetchLlamaCpp, fetchEspeak, fetchEspeakData) }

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
                    "-DESPEAK_SRC=${espeakSrc.absolutePath}",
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
    sourceSets["main"].assets.srcDir(espeakAssets)
    // Keep the espeak data uncompressed so it can be copied out quickly.
    androidResources { noCompress += listOf("dict", "phontab", "phonindex", "phondata", "intonations") }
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
