import java.security.AlgorithmParameters
import java.security.KeyFactory
import java.security.MessageDigest
import java.security.interfaces.ECPublicKey
import java.security.spec.ECGenParameterSpec
import java.security.spec.ECParameterSpec
import java.security.spec.X509EncodedKeySpec

plugins {
    id("com.android.application")
    id("kotlin-android")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

val bw16LoaderSource = providers.environmentVariable("CRABIT_BW16_LOADER")
val bw16LoaderAssets = layout.buildDirectory.dir("generated/bw16LoaderAssets")
val prepareBw16Loader by tasks.registering {
    inputs.property("loaderSource", bw16LoaderSource.orElse(""))
    bw16LoaderSource.orNull?.let { inputs.file(it) }
    outputs.dir(bw16LoaderAssets)
    doLast {
        val target = bw16LoaderAssets.get().file("bw16/ram_loader.bin").asFile
        val source = bw16LoaderSource.orNull
        if (source == null) {
            target.delete()
        } else {
            val bytes = file(source).readBytes()
            val digest = MessageDigest.getInstance("SHA-256")
                .digest(bytes).joinToString("") { "%02x".format(it.toInt() and 0xff) }
            check(bytes.size == 4688 &&
                digest == "9307121385cb390dfd2da64da2c6c515f17b5a9556b3d04021487c9b9f220b55") {
                "CRABIT_BW16_LOADER must be the approved 4688-byte Realtek RAM loader"
            }
            target.parentFile.mkdirs()
            target.writeBytes(bytes)
        }
    }
}

val publicFirmwareKey = providers.environmentVariable("CRABIT_PUBLIC_FIRMWARE_KEY")
val unsignedRelease = providers.environmentVariable("CRABIT_ANDROID_UNSIGNED_RELEASE").orNull
check(unsignedRelease == null || unsignedRelease == "1") {
    "CRABIT_ANDROID_UNSIGNED_RELEASE must be unset or 1"
}
if (unsignedRelease == "1") {
    check(!bw16LoaderSource.orNull.isNullOrBlank() && !publicFirmwareKey.orNull.isNullOrBlank()) {
        "Unsigned release requires CRABIT_BW16_LOADER and CRABIT_PUBLIC_FIRMWARE_KEY"
    }
}
val publicFirmwareAssets = layout.buildDirectory.dir("generated/publicFirmwareAssets")
val preparePublicFirmwareKey by tasks.registering {
    inputs.property("keySource", publicFirmwareKey.orElse(""))
    publicFirmwareKey.orNull?.let { inputs.file(it) }
    outputs.dir(publicFirmwareAssets)
    doLast {
        val target = publicFirmwareAssets.get().file("public-firmware/publisher.der").asFile
        val source = publicFirmwareKey.orNull
        if (source == null) {
            target.delete()
        } else {
            val keyFile = file(source)
            check(keyFile.length() in 1L..256L) { "Expected a DER public key" }
            val bytes = keyFile.readBytes()
            val key = KeyFactory.getInstance("EC")
                .generatePublic(X509EncodedKeySpec(bytes)) as ECPublicKey
            val p256 = AlgorithmParameters.getInstance("EC").run {
                init(ECGenParameterSpec("secp256r1"))
                getParameterSpec(ECParameterSpec::class.java)
            }
            check(key.params.curve == p256.curve && key.params.generator == p256.generator &&
                key.params.order == p256.order && key.params.cofactor == p256.cofactor) { "Expected a P-256 public key" }
            target.parentFile.mkdirs()
            target.writeBytes(bytes)
        }
    }
}

android {
    namespace = "com.example.crabit_watch_app"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = "28.2.13676358"
    sourceSets.getByName("main").assets.srcDir(bw16LoaderAssets)
    sourceSets.getByName("main").assets.srcDir(publicFirmwareAssets)

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_11
        targetCompatibility = JavaVersion.VERSION_11
    }

    kotlinOptions {
        jvmTarget = JavaVersion.VERSION_11.toString()
    }

    defaultConfig {
        // TODO: Specify your own unique Application ID (https://developer.android.com/studio/build/application-id.html).
        applicationId = "com.example.crabit_watch_app"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        versionCode = flutter.versionCode
        versionName = flutter.versionName

        externalNativeBuild {
            cmake {
                // Same headless NanoUI host the Windows build loads, so the
                // device page renders the watch UI locally on both platforms.
                arguments += listOf("-DANDROID_STL=c++_shared")
            }
        }
    }

    externalNativeBuild {
        cmake {
            path = file("../../native/nanoui_sim/CMakeLists.txt")
            version = "3.22.1"
        }
    }

    buildTypes {
        debug {
            externalNativeBuild {
                cmake {
                    arguments += "-DCRABIT_ANDROID_DFU_LAB=ON"
                }
            }
        }
        release {
            if (unsignedRelease != "1") {
                signingConfig = signingConfigs.getByName("debug")
            }
        }
    }
}

tasks.named("preBuild") {
    dependsOn(prepareBw16Loader, preparePublicFirmwareKey)
}

flutter {
    source = "../.."
}

dependencies {
    implementation("androidx.core:core-ktx:1.13.1")
    // Fake-transport tests for the fixed no-write DFU return sequence. These
    // never open USB and need no device.
    testImplementation("junit:junit:4.13.2")
    testImplementation("org.json:json:20240303")
}
