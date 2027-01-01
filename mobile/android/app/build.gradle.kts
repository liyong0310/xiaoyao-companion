import java.io.FileInputStream
import java.util.Properties
import org.gradle.api.GradleException

plugins {
    id("com.android.application")
    // The Flutter Gradle Plugin must be applied after the Android and Kotlin Gradle plugins.
    id("dev.flutter.flutter-gradle-plugin")
}

// 正式发布签名配置：从 android/key.properties 读取（该文件已加入 .gitignore，严禁入库）。
// 文件不存在时 release 构建回退到 debug 签名并打印明确警告，方便本地调试；
// 正式发布必须提供完整 key.properties（字段：storeFile/storePassword/keyAlias/keyPassword）。
val keystorePropertiesFile = rootProject.file("key.properties")
val keystoreProperties = Properties()
val hasKeystorePropertiesFile = keystorePropertiesFile.exists()
val keystoreRequiredKeys = listOf("storeFile", "storePassword", "keyAlias", "keyPassword")
if (hasKeystorePropertiesFile) {
    FileInputStream(keystorePropertiesFile).use { keystoreProperties.load(it) }
}
val hasReleaseSigning = hasKeystorePropertiesFile &&
    keystoreRequiredKeys.all { !keystoreProperties.getProperty(it).isNullOrBlank() }
if (hasKeystorePropertiesFile && !hasReleaseSigning) {
    throw GradleException(
        "android/key.properties 存在但缺少必要字段（需要 ${keystoreRequiredKeys.joinToString("/")}），" +
            "请参考 key.properties.example 补全后再构建 release。"
    )
}

android {
    namespace = "com.xiaoyao.xiaoyao_mobile"
    compileSdk = flutter.compileSdkVersion
    ndkVersion = flutter.ndkVersion

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    defaultConfig {
        // TODO: Specify your own unique Application ID (https://developer.android.com/studio/build/application-id.html).
        applicationId = "com.xiaoyao.xiaoyao_mobile"
        // You can update the following values to match your application needs.
        // For more information, see: https://flutter.dev/to/review-gradle-config.
        minSdk = flutter.minSdkVersion
        targetSdk = flutter.targetSdkVersion
        // Uses the version code from pubspec.yaml. When using split APKs, 1000 * ABI_VERSION
        // is added automatically by Flutter. (https://developer.android.com/studio/build/configure-apk-splits#configure-APK-versions)
        // You can force using the value of versionCode by specifying the `-P force-version-code-ignoring-abi=true`
        // flag during build.
        versionCode = flutter.versionCode
        versionName = flutter.versionName
    }

    signingConfigs {
        if (hasReleaseSigning) {
            create("release") {
                keyAlias = keystoreProperties.getProperty("keyAlias")
                keyPassword = keystoreProperties.getProperty("keyPassword")
                storePassword = keystoreProperties.getProperty("storePassword")
                val storeFilePath = keystoreProperties.getProperty("storeFile")
                // 相对路径以 mobile/android/（rootProject）为基准解析；绝对路径原样使用。
                val resolvedStoreFile = File(storeFilePath).let {
                    if (it.isAbsolute) it else rootProject.file(storeFilePath)
                }
                if (!resolvedStoreFile.exists()) {
                    throw GradleException(
                        "android/key.properties 指定的 storeFile 不存在：$storeFilePath"
                    )
                }
                storeFile = resolvedStoreFile
            }
        }
    }

    buildTypes {
        release {
            if (hasReleaseSigning) {
                signingConfig = signingConfigs.getByName("release")
            } else {
                val warningMessage =
                    "WARNING: android/key.properties 不存在，release 构建回退为 DEBUG 签名。" +
                        "此 APK 仅可用于本地调试，严禁发布到 GitHub Releases；正式发布请先按文档提供 key.properties。"
                logger.warn(warningMessage)
                // flutter build 以 -q 调用 Gradle 时会隐藏 WARN 级别日志，直接写 stderr 保证警告可见。
                System.err.println(warningMessage)
                signingConfig = signingConfigs.getByName("debug")
            }
        }
    }
}

dependencies {
    // FileProvider（androidx.core.content.FileProvider）用于向系统安装器授权读取更新 APK。
    implementation("androidx.core:core-ktx:1.13.1")
}

kotlin {
    compilerOptions {
        jvmTarget = org.jetbrains.kotlin.gradle.dsl.JvmTarget.JVM_17
    }
}

flutter {
    source = "../.."
}
