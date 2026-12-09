plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.compose) // AGP 9 compiles Kotlin itself; this adds the Compose compiler
}

android {
    namespace = "com.predict.watchgesture"
    compileSdk = 37

    defaultConfig {
        applicationId = "com.predict.watchgesture"
        minSdk = 30 // Wear OS 3+; Galaxy Watch6 Classic ships Wear OS 4 and now runs Wear OS 5/6
        targetSdk = 37
        versionCode = 1
        versionName = "0.1"
    }
    buildFeatures { compose = true }
}

dependencies {
    implementation(libs.androidx.activity.compose)
    implementation(libs.wear.compose.material3)
    implementation(libs.wear.compose.foundation)
    testImplementation(libs.junit)
}
