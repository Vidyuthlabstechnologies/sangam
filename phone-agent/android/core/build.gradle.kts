// Plain Kotlin logic shared by the app and testable on a computer: speech
// features, CTC decoding, prompt formats, the call box protocol, resampling.
plugins {
    id("org.jetbrains.kotlin.jvm")
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

kotlin { compilerOptions { jvmTarget.set(org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17) } }

dependencies {
    // Same Java API as onnxruntime-android, which the app ships. The desktop
    // build is only used to run the real speech model in tests.
    compileOnly("com.microsoft.onnxruntime:onnxruntime:1.32.0")
    testImplementation("com.microsoft.onnxruntime:onnxruntime:1.32.0")
    testImplementation("junit:junit:4.13.2")
}

tasks.test {
    // Point at a folder holding te/ and hi/ speech packs to run the model test.
    System.getenv("PHONE_AGENT_MODELS")?.let { systemProperty("phoneagent.models", it) }
    System.getenv("PHONE_AGENT_SAMPLE")?.let { systemProperty("phoneagent.sample", it) }
    testLogging { events("passed", "skipped", "failed"); showStandardStreams = true }
}
