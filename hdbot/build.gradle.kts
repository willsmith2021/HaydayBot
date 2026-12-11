plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
}

// HayDay Bot RT: the PC bot (Python + OpenCV, same hayday_bot.py) packed into an Android app
// that runs inside the rooted emulator. Developer: RT.
android {
    namespace = "com.rt.haydaybot"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.rt.haydaybot"
        minSdk = 24
        targetSdk = 28
        val build = System.getenv("GITHUB_RUN_NUMBER")?.toIntOrNull() ?: 0
        versionCode = 1000 + build
        versionName = "5.33 · build $build"
        ndk {
            abiFilters += listOf("x86", "x86_64")      // LDPlayer
        }
    }

    signingConfigs {
        getByName("debug") {
            storeFile = file("../app/farmbot-debug.keystore")
            storePassword = "android"
            keyAlias = "androiddebugkey"
            keyPassword = "android"
        }
    }

    buildTypes {
        debug {
            signingConfig = signingConfigs.getByName("debug")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
    lint {
        abortOnError = false
        checkReleaseBuilds = false
    }
}

chaquopy {
    defaultConfig {
        version = "3.10"
        pip {
            install("numpy")
            install("opencv-python")
        }
    }
}
