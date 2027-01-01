package com.xiaoyao.xiaoyao_mobile

import android.content.ClipData
import android.content.Intent
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.NetworkCapabilities
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.core.content.FileProvider
import io.flutter.embedding.android.FlutterActivity
import io.flutter.embedding.engine.FlutterEngine
import io.flutter.plugin.common.MethodChannel
import java.io.File

/**
 * 主 Activity：除 Flutter 页面外，通过 MethodChannel 提供应用自动更新所需的原生能力：
 * - getAppVersion：读取本机 versionName/versionCode；
 * - isOnWifi：判断当前网络是否为 Wi-Fi（用于「仅 Wi-Fi 下载」）；
 * - canRequestPackageInstalls / openInstallPermissionSettings：检查并引导「安装未知应用」权限；
 * - installApk：通过 FileProvider + 系统安装器安装已校验的 APK（需要用户确认，不能静默安装）。
 */
class MainActivity : FlutterActivity() {
    companion object {
        private const val UPDATE_CHANNEL = "com.xiaoyao.xiaoyao_mobile/app_update"
        private const val DEFAULT_APK_MIME_TYPE = "application/vnd.android.package-archive"
    }

    override fun configureFlutterEngine(flutterEngine: FlutterEngine) {
        super.configureFlutterEngine(flutterEngine)
        MethodChannel(flutterEngine.dartExecutor.binaryMessenger, UPDATE_CHANNEL)
            .setMethodCallHandler { call, result ->
                try {
                    when (call.method) {
                        "getAppVersion" -> result.success(getAppVersion())
                        "isOnWifi" -> result.success(isOnWifi())
                        "canRequestPackageInstalls" -> result.success(canRequestPackageInstalls())
                        "openInstallPermissionSettings" -> result.success(openInstallPermissionSettings())
                        "installApk" -> {
                            val path = call.argument<String>("path")
                            val authority = call.argument<String>("authority")
                            val mimeType = call.argument<String>("mimeType") ?: DEFAULT_APK_MIME_TYPE
                            val flags = call.argument<List<String>>("flags") ?: emptyList()
                            if (path.isNullOrBlank() || authority.isNullOrBlank()) {
                                result.success(false)
                            } else {
                                result.success(installApk(path, authority, mimeType, flags))
                            }
                        }
                        else -> result.notImplemented()
                    }
                } catch (e: Exception) {
                    result.error("UPDATE_PLATFORM_ERROR", e.message ?: "unknown error", null)
                }
            }
    }

    private fun getAppVersion(): Map<String, Any> {
        val info = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.TIRAMISU) {
            packageManager.getPackageInfo(packageName, PackageManager.PackageInfoFlags.of(0))
        } else {
            @Suppress("DEPRECATION")
            packageManager.getPackageInfo(packageName, 0)
        }
        val versionCode = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            info.longVersionCode
        } else {
            @Suppress("DEPRECATION")
            info.versionCode.toLong()
        }
        return mapOf(
            "versionName" to (info.versionName ?: ""),
            "versionCode" to versionCode,
        )
    }

    private fun isOnWifi(): Boolean {
        val connectivityManager = getSystemService(ConnectivityManager::class.java) ?: return false
        val network = connectivityManager.activeNetwork ?: return false
        val capabilities = connectivityManager.getNetworkCapabilities(network) ?: return false
        return capabilities.hasTransport(NetworkCapabilities.TRANSPORT_WIFI)
    }

    private fun canRequestPackageInstalls(): Boolean {
        return if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            packageManager.canRequestPackageInstalls()
        } else {
            // Android 8.0 以下安装未知来源应用由系统全局开关控制，无需单独授权。
            true
        }
    }

    private fun openInstallPermissionSettings(): Boolean {
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.O) return true
        return try {
            val intent = Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                Uri.parse("package:$packageName")
            ).apply {
                addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            }
            startActivity(intent)
            true
        } catch (e: Exception) {
            try {
                val fallback = Intent(
                    Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                    Uri.parse("package:$packageName")
                ).apply {
                    addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                }
                startActivity(fallback)
                true
            } catch (e2: Exception) {
                false
            }
        }
    }

    private fun installApk(
        path: String,
        authority: String,
        mimeType: String,
        flagNames: List<String>
    ): Boolean {
        val file = File(path)
        if (!file.exists() || !file.isFile) return false
        // 仅允许安装位于应用私有缓存目录内的 APK，避免被诱导安装任意路径文件。
        val cachePrefix = cacheDir.canonicalPath + File.separator
        if (!file.canonicalPath.startsWith(cachePrefix)) return false
        return try {
            val uri = FileProvider.getUriForFile(this, authority, file)
            val intent = Intent(Intent.ACTION_VIEW).apply {
                setDataAndType(uri, mimeType)
                var applied = false
                for (name in flagNames) {
                    when (name) {
                        "FLAG_GRANT_READ_URI_PERMISSION" -> {
                            addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
                            applied = true
                        }
                        "FLAG_ACTIVITY_NEW_TASK" -> {
                            addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
                            applied = true
                        }
                    }
                }
                if (!applied || flagNames.isEmpty()) {
                    addFlags(
                        Intent.FLAG_GRANT_READ_URI_PERMISSION or
                            Intent.FLAG_ACTIVITY_NEW_TASK
                    )
                }
                // 部分系统安装器仅认 ClipData 中的 uri 读权限。
                clipData = ClipData.newRawUri("apk", uri)
            }
            startActivity(intent)
            true
        } catch (e: Exception) {
            false
        }
    }
}
