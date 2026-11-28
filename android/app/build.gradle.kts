plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("org.jetbrains.kotlin.plugin.compose")
}

android {
    namespace = "org.enclave.collector"
    compileSdk = 36
    defaultConfig {
        applicationId = "org.enclave.collector"
        minSdk = 28
        targetSdk = 36
        versionCode = 5
        versionName = "0.5"
    }
    buildFeatures { compose = true }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}

dependencies {
    implementation("androidx.health.connect:connect-client:1.1.0")
    implementation("androidx.activity:activity-compose:1.10.1")
    implementation(platform("androidx.compose:compose-bom:2025.06.00"))
    implementation("androidx.compose.material3:material3")
    // QR scanning without a camera permission: Google's scanner UI from Play services (task 49b).
    implementation("com.google.android.gms:play-services-code-scanner:16.1.0")
    // Garmin's Connect IQ Mobile SDK: receives the Enclave watch widget's days from the Garmin
    // Connect app over Bluetooth (task 25c). No internet permission, no other dependencies.
    implementation("com.garmin.connectiq:ciq-companion-app-sdk:2.4.0@aar")
    testImplementation("junit:junit:4.13.2")
}
