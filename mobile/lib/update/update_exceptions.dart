/// 应用更新流程中的统一异常类型。
///
/// 所有异常都携带可直接展示给用户的中文提示（不含敏感信息），
/// 由 [AppUpdateController] 决定自动检查时静默、手动检查时展示原因。
sealed class UpdateException implements Exception {
  const UpdateException(this.message);

  final String message;

  @override
  String toString() => message;
}

/// 更新清单格式错误（JSON 非法、字段缺失或字段取值不合法）。
class UpdateFormatException extends UpdateException {
  const UpdateFormatException(super.message);
}

/// 检查更新时的网络/服务器错误（超时、无法连接、非 200 状态码等）。
class UpdateNetworkException extends UpdateException {
  const UpdateNetworkException(super.message);
}

/// 下载更新包时的错误（网络中断、状态码异常、文件不完整等）。
class UpdateDownloadException extends UpdateException {
  const UpdateDownloadException(super.message);
}

/// 更新包 SHA-256 与清单不一致。此时已下载的文件必须删除。
class UpdateChecksumException extends UpdateException {
  const UpdateChecksumException() : super('更新包校验失败');
}

/// 用户主动取消下载。已下载的部分文件会被清理。
class UpdateCancelledException extends UpdateException {
  const UpdateCancelledException() : super('已取消下载');
}

/// 与系统/原生通道交互失败（读取版本、查询网络、拉起安装器等）。
class UpdatePlatformException extends UpdateException {
  const UpdatePlatformException(super.message);
}
