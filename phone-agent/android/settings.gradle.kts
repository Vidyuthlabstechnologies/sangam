// Phone agent proof: a standalone test app, kept apart from the main Sangamitra app.
pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        maven("https://jitpack.io")   // usb-serial-for-android (call box cable)
    }
}

rootProject.name = "SangamPhoneAgent"
include(":core", ":app")
