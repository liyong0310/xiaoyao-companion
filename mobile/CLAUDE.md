# 小遥手机端（xiaoyao_mobile）

## 项目定位

`xiaoyao-companion` 陪伴机器人「小遥」的手机端 Flutter APP，用于**远程控制**（查看设备状态、触发唤醒/对话/提醒/播报）与**摄像头监控**。当前已按《Jetson ↔ 手机端 最小接口契约 v1.0（含 v1.1 澄清）》接入真实局域网 HTTP 服务 `HttpRemoteControlService`（基路径 `/api/v1`，由 Jetson 端 `companion/remote.py` 提供）；同时保留可切换的 `MockRemoteControlService` 用于离线调试与既有测试。

## 当前目录结构

Flutter 3.50.4 / Dart 3.14.4（`sdk: ^3.14.4`），由 `flutter create --project-name xiaoyao_mobile --org com.xiaoyao mobile` 生成：

> 注意：根目录 `.gitignore` 含 `models/`、`*secret*` 等规则（用于忽略本地 AI 权重与密钥文件），因此**手机端领域模型目录使用 `lib/domain/`**（不要改名为 `lib/models/`），令牌存储文件命名为 `lib/config/token_store.dart`（避免 `*secret*` 命中）；新增文件后请用 `git check-ignore -v <path>` 确认未被忽略。

```text
mobile/
├── CLAUDE.md                     # 本文件（手机端开发约定）
├── README.md                     # Flutter 默认说明
├── analysis_options.yaml         # 启用 package:flutter_lints/flutter.yaml
├── pubspec.yaml                  # 依赖与项目元信息（HTTP 实现仅用 dart:io，未新增第三方依赖）
├── pubspec.lock                  # 锁定版本（应用项目，需提交）
├── .gitignore                    # 构建产物与 IDE 配置忽略规则
├── .metadata                     # flutter create 元数据
├── lib/
│   ├── main.dart                 # 入口：装配 AppController（FileConfigStore + 服务工厂按编译开关选真实/Mock + SimulationControls）与 XiaoyaoApp（前后台生命周期暂停/恢复轮询）
│   ├── domain/
│   │   ├── jetson_config.dart    # 连接配置模型（host/port/streamPath/authToken/useTls），JSON 序列化与 streamEndpoint
│   │   ├── connection_status.dart# 连接状态枚举（离线/连接中/在线/令牌错误）与 ConnectionResult
│   │   ├── device_status.dart    # 设备状态快照与 DeviceMode（待机/监听中/对话中/提醒播报中）
│   │   ├── remote_command.dart   # 远程指令枚举（唤醒并开始对话/停止对话/播放提醒/播报测试）与 CommandResult
│   │   └── camera_stream_info.dart # 摄像头状态枚举（连接中/已连接/已断开/摄像头不可用）与视频流信息占位
│   ├── config/
│   │   ├── config_validator.dart # 输入校验：host（IPv4/主机名）、端口 1-65535、视频流路径、令牌
│   │   ├── token_store.dart     # 敏感信息存储抽象 SecretStore + InMemorySecretStore + SecureSecretStore（flutter_secure_storage，macOS 用传统 Keychain）
│   │   └── config_store.dart     # 配置存储抽象 ConfigStore + InMemoryConfigStore + FileConfigStore
│   ├── services/
│   │   ├── remote_control_service.dart      # RemoteControlService 抽象（含状态流/参数/释放接口）、工厂类型与 RemoteServiceException（可选 code）
│   │   ├── http_remote_control_service.dart # 真实局域网 HTTP 实现（/api/v1 health/status/commands/camera/stream、5 秒轮询、总截止超时、错误文案截断、前后台暂停）
│   │   ├── simulation_controls.dart         # 调试模拟开关抽象（AppController 不直接依赖 MockSettings）
│   │   └── mock_remote_control_service.dart # Mock 实现与 MockSettings（延迟、偶发失败率、强制失败开关）
│   ├── state/
│   │   └── app_controller.dart   # AppController（ChangeNotifier）：配置/连接状态/设备状态/指令/摄像头/状态流订阅/并发隔离
│   ├── theme/
│   │   └── app_theme.dart        # Material 3 主题（青绿色种子色）
│   ├── pages/
│   │   ├── home_page.dart        # 首页：连接状态卡片、设备状态卡片、远程控制面板、摄像头入口、Mock 调试
│   │   ├── connection_page.dart  # 连接配置页：表单校验、测试连接、保存配置、HTTPS/TLS 开关、令牌显隐
│   │   └── camera_page.dart      # 摄像头监控页：连接中/已连接/已断开/摄像头不可用、Mock 画面占位、视频流参数展示、退出
│   └── widgets/
│       ├── app_snackbar.dart            # 统一 SnackBar 提示（清队列、成功/失败样式、mounted 检查）
│       ├── connection_summary_card.dart # 首页连接状态卡片
│       ├── connection_status_badge.dart # 在线/连接中/离线/令牌错误徽标
│       ├── device_status_card.dart      # 设备状态卡片（可刷新）
│       ├── remote_control_panel.dart    # 远程控制面板（播放提醒文本弹窗 + 本地校验、加载/成功/失败反馈）
│       ├── camera_entry_card.dart       # 摄像头监控入口卡片
│       └── mock_debug_card.dart         # Mock 强制失败开关（仅注入 SimulationControls 时显示）
├── test/
│   ├── test_helpers.dart              # 测试用确定性 Mock 装配与 pump 辅助
│   ├── config_validator_test.dart     # 配置校验单元测试（含 IPv4/IPv6、路径穿越、令牌字符边界）
│   ├── config_store_test.dart         # 配置模型与本地存储（令牌不落盘、原子写、清空）测试
│   ├── mock_remote_control_service_test.dart # Mock 服务行为测试（成功/失败/偶发失败/参数/状态流）
│   ├── http_remote_control_service_test.dart # 真实 HTTP 服务测试（本地假 HttpServer/假 HttpClient：health/status/commands/摄像头/超时脱敏/令牌/轮询暂停释放/M1 错误分类回归）
│   ├── http_remote_control_ui_test.dart      # 摄像头 503「摄像头不可用」页面状态、播放提醒弹窗校验、令牌错误徽标与前后台生命周期 widget 测试
│   ├── app_controller_test.dart       # 状态控制器单元测试（并发过期、异常脱敏、状态流、保存失败等）
│   └── widget_test.dart               # 页面渲染、表单校验、按钮反馈、导航、保存失败、A/B 配置隔离等 widget 测试
├── android/                  # Android 平台工程（main 清单含 INTERNET 权限；仅 debug 源集放行明文 HTTP）
├── ios/                      # iOS 平台工程（Info.plist 含 NSAllowsLocalNetworking 与 NSLocalNetworkUsageDescription）
├── linux/                    # Linux 桌面平台工程
├── macos/                    # macOS 桌面平台工程
├── web/                      # Web 平台工程（当前配置存储与 HTTP 服务依赖 dart:io，Web 未支持）
└── windows/                  # Windows 桌面平台工程
```

## 功能清单

1. **连接/首页**：配置 Jetson 地址（IPv4 或主机名）、端口（1-65535，默认 8080）、视频流路径（可留空，默认 `/api/v1/camera/stream`）、访问令牌（可选，仅走安全存储）与 HTTPS/TLS 开关，本地保存；首页显示在线/连接中/离线状态，支持「测试连接」。测试未保存的候选配置不会覆盖已保存配置或污染其在线状态。
2. **远程控制面板**：唤醒并开始对话、停止对话、播放提醒、播报测试四个按钮，点击后显示按钮加载态、执行中提示与 SnackBar 成功/失败反馈；「播放提醒」会先弹出文本输入（trim 后 1~200 字符，本地校验空/超长）再提交。
3. **摄像头监控页**：从首页进入/退出（退出时调用 `disconnectCamera`）；显示连接中/已连接/已断开/摄像头不可用（服务端 503 `unavailable`）；展示由本地配置拼接的视频流地址，鉴权令牌仅显示「已配置（已隐藏）」，不展示明文。
4. **设备状态卡片**：在线状态、当前模式、麦克风/摄像头/扬声器、固件版本、更新时间；真实服务下由 5 秒轮询与手动刷新/下拉刷新驱动。
5. **Mock 调试**（启用 Mock 编译开关时）：首页底部开关可强制连接、指令、摄像头与状态刷新失败；`MockSettings.failureRate` 默认 0.15 模拟偶发失败。
6. **中文 Material 3 界面**，手机竖屏友好；页面/组件/服务/领域模型/配置分层清晰。

## 技术栈与依赖

- **框架**：Flutter 3.50.4（stable）/ Dart 3.14.4。
- **依赖**：
  - 模板既有：`flutter` SDK、`material_ui`（当前 Flutter 模板的 Material 组件包，统一从 `package:material_ui/material_ui.dart` 导入）、`cupertino_icons`。
  - 本阶段新增（M1 安全存储需要）：
    - `path_provider: ^2.1.7`：通过 `getApplicationSupportDirectory()` 获取应用私有支持目录，不再把配置写入 `Directory.systemTemp` 公共临时/缓存目录。
    - `flutter_secure_storage: ^11.2.0`：将访问令牌存入 Android Keystore / iOS Keychain，避免明文落盘。
  - 开发依赖：`flutter_test`、`flutter_lints: ^6.0.0`。
  - **HTTP 接入未新增依赖**：`pubspec.yaml` 原本不含 `http` 包，`HttpRemoteControlService` 直接使用 `dart:io` 的 `HttpClient` / `HttpServer`（测试用本地假服务）。
- **状态管理**：Flutter 内置 `ChangeNotifier`（`AppController`）+ `ListenableBuilder`，未引入 provider/riverpod/bloc。
- **Lint**：`analysis_options.yaml` 中 `include: package:flutter_lints/flutter.yaml`，排除各平台目录；要求 `flutter analyze` 0 issue。

## 运行方式

需先安装 Flutter SDK（将 `<flutter-sdk>/bin` 加入 PATH，或直接调用 `<flutter-sdk>/bin/flutter` / Windows 下 `flutter.bat`）：

```bash
cd mobile
flutter pub get           # 拉取依赖
flutter run               # 运行到连接的设备/模拟器（默认使用真实 HttpRemoteControlService）
flutter run --dart-define=XIAOYAO_USE_MOCK_SERVICE=true   # 使用 MockRemoteControlService + 首页 Mock 调试开关
flutter test              # 运行全部单元/widget 测试
flutter analyze           # 静态检查
flutter build apk         # 构建 Android APK（release 需签名配置）
```

## 真实 HTTP 服务实现说明（`HttpRemoteControlService`）

### 1. 契约与请求约定（接口契约 v1.0 + v1.1 澄清）

- **目标**：Jetson 端 `companion/remote.py` 常驻服务，局域网 HTTP REST（JSON UTF-8），基路径 `/api/v1`，默认端口 `8080`。手机端从现有 `JetsonConfig` 读取 `useTls`（`http`/`https`）、`host`、`port`、`authToken`、`streamPath`，不硬编码 IP/密钥。
- **鉴权**：所有 `/api/v1/*` 请求（含 `/health` 与 `/camera/stream`）携带 `Authorization: Bearer <token>`；令牌在保存前与发送前均 `trim()`，仅出现在该请求头中，不进入 URL/查询参数、日志或错误消息。未配置令牌时不发该请求头。
- **统一错误处理**：4xx/5xx 解析响应体 `error.message`（没有时回退 `message`）作为 `RemoteServiceException.message`，并保留 `error.code` 到 `RemoteServiceException.code`；响应体未提供 `code` 时按 HTTP 状态兜底映射（401→`unauthorized`、400→`invalid_request`、404→`not_found`、405→`method_not_allowed`、409→`busy`、413→`payload_too_large`、503→`unavailable`、500→`internal`）；非 JSON 错误体按错误码/HTTP 状态映射为通用脱敏提示。服务端错误文案统一截断到 200 字符以内（含省略号，超出部分丢弃）。连接失败、超时、格式异常、响应过大均映射为固定中文通用提示，**不暴露 `$error`、原始响应体、完整 URL 或令牌**。客户端不跟随重定向（`followRedirects = false`），避免令牌被带到其他主机。
- **超时与重试**：健康检查默认 3 秒（`defaultHealthTimeout`），单条指令/状态/摄像头请求默认 5 秒（`defaultCommandTimeout` 等）；均不自动重试。响应体读取用 `Future.timeout` 施加**总截止时间**（不是 `Stream.timeout` 的事件间隔超时），超时/异常时取消响应订阅并 `abort` 底层请求。`dispose` 会强制关闭 `HttpClient`。
- **错误分类（M1）**：`RemoteServiceException` 分为两类——无 `code` 的通信级异常（网络失败/超时/格式异常/未知异常）与 `code == unauthorized`（401）会由 `AppController` 降级为离线并清空设备状态；带业务错误码的异常（`busy`、`invalid_request`（含本地校验失败）、`unavailable`、`internal` 等）表示已收到设备应答或未发出请求，`AppController` 保持原连接状态与现有 `DeviceStatus`，只展示错误消息。`connectCamera` 收到 503 `unavailable`（一期正常态）不把设备判离线；`refreshDeviceStatus` 遇业务错误保留状态，401 则离线/清空并提示令牌错误。
- **状态流与轮询（最小改动方案）**：选择「由服务内轮询驱动现有状态流」——构造 `HttpRemoteControlService` 时启动约 5 秒周期（`defaultPollInterval`，测试可注入更短间隔）的 `GET /api/v1/status`：
  - 成功 → `deviceStatusStream` 推送 `DeviceStatus`，`connectionStatusStream` 推送 `online`；
  - 失败 → `connectionStatusStream` 推送 `offline`（`AppController` 收到离线会清空旧设备状态）；
  - **401 轮询** → `connectionStatusStream` 推送 `ConnectionStatus.unauthorized`（「令牌错误」），`AppController` 将徽标切到「令牌错误」并设置 `lastError = 访问令牌错误，请检查访问令牌配置`，恢复在线后自动清除该错误提示；
  - **生命周期暂停（L3）**：`HttpRemoteControlService` 实现可选接口 `PollingControl`（`pausePolling`/`resumePolling`）；`XiaoyaoApp` 通过 `WidgetsBindingObserver` 在应用进入后台/非 `resumed` 状态时暂停轮询、回到前台恢复；`AppController.setPollingPaused` 转发给当前服务，并在暂停期间切换配置时对新服务立即保持暂停。暂停期间在途轮询结果会被忽略，不推送状态；
  - `AppController` 原有订阅逻辑直接消费，无需改动刷新入口；Mock 仍保持空流与手动/下拉刷新。
  - 退出或切换配置时 `AppController` 会 `dispose()` 旧服务，停止定时器、关闭状态流并强制关闭 HTTP 客户端，防止泄漏；继续发起的请求会返回「服务已关闭，请重新连接」。

### 2. 接口映射

- **`testConnection` → `GET /api/v1/health`（3 秒超时）**
  - 2xx：在线，成功提示尽量带 `version`（响应体不是 JSON 也按 2xx 判在线）。
  - 401：返回失败并明确提示「设备在线，但访问令牌错误，请检查访问令牌配置」（`ConnectionResult.success=false`，`AppController` 将连接状态置为离线并展示该提示；后台轮询的 401 则显示「令牌错误」徽标）。
  - 其余状态 / 超时 / 网络错误 / 格式异常：离线（失败结果或通用脱敏提示）。
- **`fetchDeviceStatus` → `GET /api/v1/status`（5 秒超时）**
  - 字段映射：`online`、`microphoneReady`、`cameraReady`、`speakerReady`、`firmwareVersion` 直接映射；`updatedAt` 按 ISO-8601 解析并转 UTC；`mode` 映射 `idle|listening|chatting|reminder` → `DeviceMode`。
  - 未知或缺失 `mode` 安全兜底为 `DeviceMode.idle`，并通过 `dart:developer` 记录（不输出令牌）；字段缺失/类型不符/时间非法/畸形 JSON 统一抛出「设备返回的数据格式异常，请稍后重试」。
- **`executeCommand` → `POST /api/v1/commands`（`Content-Type: application/json`，5 秒超时）**
  - 映射：`wakeConversation→wake_conversation`、`stopConversation→stop_conversation`、`playReminder→play_reminder`、`testAnnouncement→test_announcement`。
  - `wake/stop/test_announcement` 不发送 `params`（`test_announcement` 忽略未知参数）；`play_reminder` 发送 `params.text`（trim 后 1~200 字符，本地提交前校验空/超长，不满足直接抛 `RemoteServiceException` 且不发请求）与可选 `params.reminderId`（trim 后 ≤64 字符，空白则省略）。
  - 2xx 解析 `success`/`message`；409 `busy` 等非 2xx 直接把服务端 `error.message`（如「设备正在对话中」「设备正在监听中」）作为 `RemoteServiceException.message` 展示；不自动重试。
  - **v1.1 语义**：`200 {"success":true,"message":"已开始"}` 仅表示**已受理入队**（`stop_conversation` 为已请求停止），不代表播报完成；手机端**不会**因 200 自行把 `DeviceMode` 改成「已完成」类状态，模式始终以后续 `GET /api/v1/status` 为准（`AppController` 在指令成功后立即拉取一次 status，服务端可能短暂仍返回旧 mode，随后由 5 秒轮询更新）。`stop_conversation` 走服务端独立 `stop_event` 旁路，手机端无需特殊处理，正常展示 message；`listening` 下 `play_reminder`/`test_announcement` 的 409 busy 是一期确认行为，照常展示服务端 `error.message`。
- **摄像头（一期无摄像头模式）**
  - `connectCamera` → `GET /api/v1/camera/stream`（需 Bearer）；`config.streamPath` 留空时使用默认路径 `/api/v1/camera/stream`，非空时使用本地配置路径。
  - 收到 503（`error.code == unavailable`，服务端 message 如「摄像头未接入」）→ 抛出 `RemoteServiceException('摄像头不可用：摄像头未接入', code: 'unavailable')`；`CameraPage` 据此进入 `CameraConnectionStatus.unavailable` 状态，显示「摄像头不可用」与详情，不崩溃、不卡在连接中。
  - 一期不挂空流、不实现播放器、不新增播放器依赖；若未来返回 2xx，只记录 `CameraStreamInfo`（协议占位 MJPEG）并立即释放响应流。`disconnectCamera` 一期为空操作。

### 3. Mock / 真实实现切换方案

- 抽象接口：`lib/services/remote_control_service.dart`
  - `testConnection()` → `ConnectionResult`（使用服务实例自身绑定的配置，不再重复传参）
  - `executeCommand(RemoteCommand command, {Map<String, Object?>? params})` → `CommandResult`
  - `fetchDeviceStatus()` → `DeviceStatus`
  - `connectionStatusStream` / `deviceStatusStream` → `Stream<ConnectionStatus>` / `Stream<DeviceStatus>`
  - `connectCamera()` → `CameraStreamInfo`；`disconnectCamera()` → `Future<void>`
  - `dispose()`；`RemoteServiceException(message, {code})`
  - 可选能力接口 `PollingControl`（`pausePolling()` / `resumePolling()`）：由 `HttpRemoteControlService` 实现；`XiaoyaoApp` 以 `WidgetsBindingObserver` 驱动 `AppController.setPollingPaused`，Mock 等非轮询服务无需实现。
- **切换方式**：`lib/main.dart` 中通过编译期 `bool.fromEnvironment('XIAOYAO_USE_MOCK_SERVICE', defaultValue: false)` 选择服务工厂：
  - 默认（不传参）：`HttpRemoteControlService(config: config)`，`simulationControls: null`，首页自动隐藏「Mock 调试」开关；
  - `--dart-define=XIAOYAO_USE_MOCK_SERVICE=true`：`MockRemoteControlService(config: config, settings: mockSettings)` 并注入 `simulationControls: mockSettings`，保留完整 Mock 调试能力。
  - 现有测试（`test/test_helpers.dart` 的 `buildController`）继续直接注入 `MockRemoteControlService`，不受开关影响；新增 HTTP 测试用本地假 `HttpServer` 注入真实的 `HttpRemoteControlService`，不依赖真实 Jetson。
- **错误脱敏约定**：`AppController` 仅向 UI 展示 `RemoteServiceException.message`；其他底层异常统一映射为通用提示，禁止直接拼接 `$error` 到界面。
- **并发与过期结果**：`AppController` 维护配置代际号与请求序号；`saveConfig` 替换服务/销毁旧服务后，旧请求完成会被丢弃，旧服务轮询已停止；`dispose` 后不再写状态或调用 `notifyListeners`。`testConnection` 使用临时 service 并在测试后立即 `dispose`，不修改已保存的 `_config` / `_service`。

### 4. 配置存储位置（`ConfigStore` / `SecretStore`）

- 抽象接口：`lib/config/config_store.dart`、`lib/config/token_store.dart`。
- 当前实现：
  - 非敏感配置（host、port、streamPath、useTls）由 `FileConfigStore` 写入 `getApplicationSupportDirectory()` 下的 `config.json`，采用「临时文件（唯一后缀）+ rename」原子替换；`JetsonConfig.toJson()` 默认**不包含** `authToken`（仅显式 `includeAuthToken: true` 时输出，供内存往返测试等场景使用），`load()` 会先剥离磁盘 JSON 中可能残留的明文 `authToken` 再叠加安全存储结果。
  - `save()` 先写安全存储再替换配置文件：安全存储写入失败时普通配置文件保持不变；配置文件写入失败时清理临时文件并尽量回滚令牌（仅在成功读取过旧令牌时回滚，避免读取异常时误删旧令牌），避免出现「新配置 + 旧令牌」的半更新状态；同一 `FileConfigStore` 实例上的 `save()`/`clear()` 通过 Future 链串行执行，调用方无需额外加锁。
  - 访问令牌由 `SecureSecretStore`（`flutter_secure_storage`，Android Keystore / iOS Keychain / macOS 传统 Keychain）单独保存，key 为 `FileConfigStore.authTokenKey`；不写普通文件、不写 `Directory.systemTemp`。
  - 测试使用 `InMemoryConfigStore` / `InMemorySecretStore`；`FileConfigStore` 的目录与 `SecretStore` 均可注入。
- **安全警示**：严禁将 `authToken` 写回普通文件、缓存目录（如 `Directory.systemTemp`）或日志；不要在 `toString()` / 异常信息中输出令牌（`JetsonConfig.toString()` 与 `CameraStreamInfo.toString()` 均只输出 `hasAuthToken`）。若后续替换 `ConfigStore` / `SecretStore`，必须保持「令牌仅存平台安全存储」的约定。旧版本曾将含令牌的明文 `config.json` 写入 `systemTemp/xiaoyao_mobile/`，正式接入真实鉴权前请确认设备上无旧文件残留。
- 若安全存储暂不可用，`load()` 会降级返回不含令牌的基础配置；`save()` 失败时控制器返回 `false` 并显示脱敏提示「保存配置失败，请检查存储权限后重试」。
- **平台限制**：当前 `FileConfigStore` 与 `HttpRemoteControlService` 依赖 `dart:io`，且 `path_provider` / `flutter_secure_storage` 面向移动/桌面端，**Web 平台暂不支持**；目标平台为 Android/iOS（桌面端用于开发调试）。
- **平台网络配置（明文 HTTP，需实机验证）**：
  - Android（M2）：`android/app/src/main/AndroidManifest.xml` 仅保留 `INTERNET` 权限与备份规则，**不再放行明文**；明文放行配置仅存在于 debug 构建源集——`android/app/src/debug/AndroidManifest.xml` 引用 `android/app/src/debug/res/xml/network_security_config.xml`（`cleartextTrafficPermitted="true"`，因为 Android `domain-config` 只能配置域名、无法枚举用户输入的局域网 IP）。release 构建不合并该配置，默认禁止明文 HTTP：发布版连接一期 Jetson 明文服务会被系统拦截，需等待/启用 Jetson 端 TLS（`useTls: true`）；若发布版确需明文，应在用户显式确认风险后另行配置，不得默认放开。debug 构建也仅应配置可信局域网内的 Jetson 地址。
  - iOS：`ios/Runner/Info.plist` 添加 `NSAppTransportSecurity → NSAllowsLocalNetworking = true`（仅放行局域网明文，不使用 `NSAllowsArbitraryLoads`），并按 L4 补充 `NSLocalNetworkUsageDescription` 系统授权弹窗说明文案（「需要访问局域网以连接家中的小遥设备，查看设备状态并发送远程控制指令。」）。
  - 以上平台配置**尚未在真机/签名构建上验证**；接入发版前需在 Android 真机（release 禁止明文行为、debug 访问局域网 Jetson、自动备份/换机恢复）与 iOS 真机（ATS 局域网访问、本地网络授权弹窗、Keychain 令牌持久化）上实测。
- 仅保存用户输入的配置；代码中不硬编码生产 IP 或密钥。端口默认占位 `8080` 与契约默认一致。

### 5. 摄像头视频流接入点

- `CameraPage`（`lib/pages/camera_page.dart`）已拆分连接中/已连接/已断开/摄像头不可用四态，并带重入保护与请求序号（旧连接响应不会覆盖新结果）；退出页面时调用 `AppController.disconnectCamera()`。
- 视频流地址与鉴权参数来自 `RemoteControlService.connectCamera()` 返回的 `CameraStreamInfo(endpoint, protocol, authToken)`；`endpoint` 由 `JetsonConfig.streamEndpoint` 按 `useTls` 拼接（`http`/`https`），`authToken` 仅用于后续对接，界面不展示明文。
- 二期接入真实 MJPEG 播放（如 `video_player` / `media_kit` / 自研 multipart 解析，按 Jetson 端实测选型）时，在 `connected` 分支渲染播放器组件替换占位容器；鉴权令牌须继续通过请求头传递，禁止查询参数或明文展示/日志。

## 已知限制与安全注意事项

- **摄像头一期无摄像头模式**：`/api/v1/camera/stream` 固定返回 503 `unavailable`，页面显示「摄像头不可用」；真实 MJPEG 流（`multipart/x-mixed-replace; boundary=frame`、单客户端、第二连接 409 busy、640×480、5~10fps）与播放器依赖待 Jetson 板子硬件实测后再定（二期），本次未实现播放器/未新增依赖。
- **状态推送一期为轮询**：约 5 秒 `GET /api/v1/status`（服务端带 `Cache-Control: no-store`）；WebSocket/MQTT 推送为二期。应用进入后台/非 `resumed` 状态时通过 `PollingControl` 暂停轮询，回到前台恢复。指令 200 后的模式变化可能延迟到下一次状态刷新才可见（v1.1 语义）。轮询遇 401 会显示「令牌错误」徽标与错误提示，但不会弹出系统通知；用户需进入连接配置修正访问令牌。
- **TLS / 明文（M2 风险与收紧计划）**：默认 `useTls: false` 为明文 HTTP，且 Android 仅 debug 构建放行明文、release 默认禁止明文；明文传输的 Bearer 令牌仅限可信局域网。未做证书固定/自签名证书处理；Jetson 端支持 HTTPS/TLS 后，发布版应默认/强制启用 `useTls: true`，并可进一步移除 debug 明文放行配置（收紧计划）；当前阶段 release 使用明文服务需要额外显式配置并自担风险，不默认放开。
- **IPv6 暂不支持**：`ConfigValidator.validateHost` 仅接受 IPv4 与主机名，包含 `:` 的地址（IPv6 字面量或带端口写法）会被拒绝；如后续需要 IPv6，需改为支持方括号格式并同步调整 `JetsonConfig` 与 `Uri` 拼接。
- **输入边界**：host 拒绝 `0.0.0.0`；视频流路径拒绝 `//`、`..`、反斜杠、`?`/`#`、空白与非可见 ASCII；访问令牌仅允许可见 ASCII（`\x21-\x7E`），避免非法 HTTP Header。
- **令牌明文风险**：当前已使用平台安全存储；在任何重构/降级实现中，都不得将令牌明文写入 `systemTemp`、普通 JSON、SharedPreferences 或日志。HTTP 实现中令牌只出现在 `Authorization` 请求头，错误消息只展示服务端 `error.message` 或固定脱敏提示。
- **401 语义**：`testConnection` 的 401 返回失败结果并给出明确文案「设备在线，但访问令牌错误」，`AppController` 将其视为离线展示；后台轮询的 401 推送 `ConnectionStatus.unauthorized`（「令牌错误」徽标）并写入 `lastError`；指令/刷新/摄像头请求的 401 降级离线并清空设备状态（带服务端 `error.message` 或默认令牌提示）。
- **请求大小限制**：服务端请求体上限 16KB（超过 413）；`play_reminder` 文本本地限制 200 字符，远低于该上限。

## 待对接协议清单（接口契约 v1.0 / v1.1）

- [x] 通信方式：一期局域网 HTTP REST + 轮询 + 固定 Bearer token，基路径 `/api/v1`、默认端口 `8080`；不经云端中转。WebSocket / MQTT 推送列入二期。
- [x] 连通性接口：`GET /api/v1/health`（Bearer），200 `{status, version, uptimeSeconds}`；手机端 3 秒超时，2xx 在线、401 视为「在线但令牌错误」明确提示、其余/超时/网络错误离线。
- [x] 控制指令：`POST /api/v1/commands`（`Content-Type: application/json`，Bearer），`{"command","params"}`；四条指令映射、`play_reminder` 参数（`text` trim 后 1~200、`reminderId` ≤64）、`test_announcement` 忽略未知参数、单条 5 秒超时、不自动重试、`error.code` 与 `error.message` 解析、409 busy 展示服务端 message；忙碌矩阵由 Jetson 端执行。v1.1：200 仅表示已受理，模式以 `GET /api/v1/status` 为准；`stop_conversation` 无需特殊处理；`listening` 下播报指令 409 照常展示。
- [x] 设备状态：`GET /api/v1/status`（Bearer），字段 `online/mode/microphoneReady/cameraReady/speakerReady/firmwareVersion/updatedAt`（ISO-8601 UTC）已映射；`mode` 枚举 `idle|listening|chatting|reminder` 与 `DeviceMode` 对齐，未知值兜底 `idle` 并记录；一期每约 5 秒轮询并由服务推送 `deviceStatusStream`/`connectionStatusStream`；主动推送（WebSocket/MQTT）二期。
- [x] 摄像头视频流（一期）：`GET /api/v1/camera/stream`（Bearer）返回 503 `unavailable`（「摄像头未接入」）→ 页面「摄像头不可用」；`streamPath` 留空默认 `/api/v1/camera/stream`；`disconnectCamera` 一期空操作；不挂空流。
- [ ] 摄像头视频流（二期 MJPEG）：协议细节（`multipart/x-mixed-replace; boundary=frame`、单客户端、第二连接 409 busy、640×480、5~10fps）、播放器选型、Jetson 硬件实测结果与依赖（v4l2-ctl/ffmpeg/opencv 等）待确认；确认前不写入 `requirements.txt`、不新增手机端播放器依赖。
- [x] 鉴权与令牌：全部 `/api/v1/*` 需 `Authorization: Bearer <token>`，手机端保存/发送前 trim，按原样区分大小写比较（服务端常量时间比较）；令牌仅走安全存储与请求头，不进 URL/查询参数/日志/错误消息；服务端不加 CORS 头。令牌获取/配对方式仍为手动输入（暂未规划扫码/配网），有效期与撤销机制待后续确认。
- [ ] 网络发现：当前仅手动输入 Jetson IP/主机名，不支持局域网自动发现（待后续需求确认）。
- [ ] 用药提醒（后续规划）：提醒列表/状态查询接口、提醒参数扩展、与 `iot-smart-medicine-box` 的联动边界待定；当前 `play_reminder` 仅支持单条 `text`（+可选 `reminderId`）。
- [x] 协议字段确认后已同步 `lib/domain/` 模型与 `mobile/CLAUDE.md`（`DeviceMode` 沿用既有中文标签；`CameraConnectionStatus` 新增 `unavailable`；`ConnectionStatus` 新增 `unauthorized('令牌错误')`；`RemoteServiceException` 新增可选 `code`）。

## 归属与约定

- 本目录归「手机端开发」负责，**仅允许修改 `mobile/` 下的文件**；根目录 `CLAUDE.md`、`README.md`、`.gitignore`、`companion/`、`tests/`、`requirements.txt` 等不改动。根 `.gitignore` 的 `models/` 规则不可修改，手机端模型目录固定使用 `lib/domain/`。
- Jetson 端 `companion/` 等代码只读，用于协议对接参考。
- 所有改动走独立分支 + PR，由主人合并；不要直接 push `main`，不要 force push。
- 密钥与生产 IP 不入库，统一通过本地配置/环境变量注入。
- 不提交构建产物，遵守 `mobile/.gitignore`。
