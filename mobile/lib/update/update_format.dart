// 更新功能中的纯展示格式化工具。

/// 将字节数格式化为易读文本（如 `12.3 MB`）。
String formatBytes(int bytes) {
  if (bytes <= 0) return '0 B';
  const units = <String>['B', 'KB', 'MB', 'GB'];
  var value = bytes.toDouble();
  var unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex++;
  }
  if (unitIndex == 0) return '$bytes B';
  final fixed = value >= 100
      ? value.toStringAsFixed(0)
      : value.toStringAsFixed(1);
  return '$fixed ${units[unitIndex]}';
}

/// 截断更新说明，避免弹窗内容过长。
String truncateReleaseNotes(String notes, {int maxLength = 300}) {
  final trimmed = notes.trim();
  if (trimmed.isEmpty) return '';
  if (trimmed.length <= maxLength) return trimmed;
  return '${trimmed.substring(0, maxLength)}…';
}

/// 下载进度百分比（0-100），总大小未知时返回 0。
int downloadPercent(int received, int total) {
  if (total <= 0) return 0;
  final percent = (received * 100 / total).floor();
  if (percent < 0) return 0;
  if (percent > 100) return 100;
  return percent;
}
