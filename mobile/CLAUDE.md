# 小遥手机端（xiaoyao_mobile）

## 项目定位

`xiaoyao-companion` 陪伴机器人「小遥」的手机端 Flutter APP，用于**远程控制**（查看设备状态、触发唤醒/对话/提醒/播报、关闭 Jetson 终端）与**摄像头监控**。当前已按《Jetson ↔ 手机端 最小接口契约 v1.0（含 v1.1 澄清 + v1.2 二期摄像头 MJPEG 增补 + v1.3 远程关机命令 `shutdown_device`）》接入真实局域网 HTTP 服务 `HttpRemoteControlService`（基路径 `/api/v1`，由 Jetson 端 `companion/remote.py` 提供）；摄像头页已支持真实 MJPEG 实时画面（`dart:io` 自解析 multipart + `Image.memory` 渲染，未新增第三方依赖）。同时保留可切换的 `MockRemoteControlService` 用于离线调试与既有测试。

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
│   │   ├── remote_command.dart   # 远程指令枚举（唤醒并开始对话/停止对话/播放提醒/播报测试/关闭 Jetson 终端）与 CommandResult
│   │   └── camera_stream_info.dart # 摄像头状态枚举（连接中/已连接/已断开/摄像头不可用/摄像头正被占用/令牌错误）与 CameraStreamInfo（含可选 frameStream 帧流）
│   ├── config/
│   │   ├── config_validator.dart # 输入校验：host（IPv4/主机名）、端口 1-65535、视频流路径、令牌
│   │   ├── token_store.dart     # 敏感信息存储抽象 SecretStore + InMemorySecretStore + SecureSecretStore（flutter_secure_storage，macOS 用传统 Keychain）
│   │   └── config_store.dart     # 配置存储抽象 ConfigStore + InMemoryConfigStore + FileConfigStore
│   ├── services/
│   │   ├── remote_control_service.dart      # RemoteControlService 抽象（含状态流/参数/释放接口）、工厂类型与 RemoteServiceException（可选 code）
│   │   ├── http_remote_control_service.dart # 真实局域网 HTTP 实现（/api/v1 health/status/commands/camera/stream、MJPEG 长连接与首帧超时、5 秒轮询、总截止超时、错误文案截断、前后台暂停）
│   │   ├── mjpeg_stream_parser.dart         # 增量式 MJPEG multipart 解析器（按 boundary + Content-Length/边界切帧、跨 chunk 拼接、二进制安全、单帧 4MB 上限、JPEG SOI/EOI 校验）
│   │   ├── simulation_controls.dart         # 调试模拟开关抽象（AppController 不直接依赖 MockSettings）
│   │   └── mock_remote_control_service.dart # Mock 实现与 MockSettings（延迟、偶发失败率、强制失败开关）
│   ├── state/
│   │   └── app_controller.dart   # AppController（ChangeNotifier）：配置/连接状态/设备状态/指令/摄像头/状态流订阅/并发隔离
│   ├── theme/
│   │   └── app_theme.dart        # Material 3 主题（青绿色种子色）
│   ├── pages/
│   │   ├── home_page.dart        # 首页：连接状态卡片、设备状态卡片、远程控制面板、摄像头入口、Mock 调试
│   │   ├── connection_page.dart  # 连接配置页：表单校验、测试连接、保存配置、HTTPS/TLS 开关、令牌显隐
│   │   └── camera_page.dart      # 摄像头监控页：连接中/已连接（Image.memory 渲染最新 JPEG 帧，gaplessPlayback）/已断开可重试/摄像头不可用(503)/摄像头正被占用(409)/令牌错误(401)、Mock 占位画面、断开与退出释放流
│   └── widgets/
│       ├── app_snackbar.dart            # 统一 SnackBar 提示（清队列、成功/失败样式、mounted 检查）
│       ├── connection_summary_card.dart # 首页连接状态卡片
│       ├── connection_status_badge.dart # 在线/连接中/离线/令牌错误徽标
│       ├── device_status_card.dart      # 设备状态卡片（可刷新）
│       ├── remote_control_panel.dart    # 远程控制面板（播放提醒文本弹窗 + 本地校验、危险关机二次确认弹窗与发送中禁用、加载/成功/失败反馈）
│       ├── camera_entry_card.dart       # 摄像头监控入口卡片
│       └── mock_debug_card.dart         # Mock 强制失败开关（仅注入 SimulationControls 时显示）
├── test/
│   ├── test_helpers.dart              # 测试用确定性 Mock 装配与 pump 辅助
│   ├── config_validator_test.dart     # 配置校验单元测试（含 IPv4/IPv6、路径穿越、令牌字符边界）
│   ├── config_store_test.dart         # 配置模型与本地存储（令牌不落盘、原子写、清空）测试
│   ├── mock_remote_control_service_test.dart # Mock 服务行为测试（成功/失败/偶发失败/参数/状态流）
│   ├── http_remote_control_service_test.dart # 真实 HTTP 服务测试（本地假 HttpServer/假 HttpClient：health/status/commands/摄像头/超时脱敏/令牌/轮询暂停释放/M1 错误分类回归）
│   ├── http_remote_control_ui_test.dart      # 摄像头 503「摄像头不可用」页面状态、播放提醒弹窗校验、令牌错误徽标与前后台生命周期 widget 测试
│   ├── remote_shutdown_ui_test.dart          # 「关闭 Jetson 终端」危险操作 widget 测试（二次确认/取消、发送中禁用防连点、成功提示、403/409/401/503/超时错误展示、Mock 路径）
│   ├── mjpeg_stream_parser_test.dart  # MJPEG 解析器单元测试（多帧/跨 chunk/二进制安全/无 Content-Length 回退/4MB 上限/非法 JPEG）
│   ├── camera_mjpeg_service_test.dart # 真实 HTTP 服务 MJPEG 集成测试（本地假服务：多帧、Authorization、503/409/401、首帧超时、EOF、非法帧、disconnect/dispose 关闭连接）
│   ├── camera_mjpeg_ui_test.dart      # 摄像头页 MJPEG widget 测试（Image.memory 刷新、各错误状态、EOF 重试、断开/退出/连接中退出、本地假 MJPEG 服务端到端）
│   ├── mjpeg_test_helpers.dart        # 测试用最小合法 JPEG 常量、multipart 构造与本地假摄像头服务（HttpServer 错误响应 + 原生 TCP 流式服务）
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
2. **远程控制面板**：唤醒并开始对话、停止对话、播放提醒、播报测试四个普通按钮，点击后显示按钮加载态、执行中提示与 SnackBar 成功/失败反馈；「播放提醒」会先弹出文本输入（trim 后 1~200 字符，本地校验空/超长）再提交。面板底部以独立危险分组（错误色警示文案 + 红色全宽按钮）提供「关闭 Jetson 终端」（契约 v1.3 `shutdown_device`）：点击先弹二次确认对话框（说明将关闭 Jetson 机器人主机、关机后需人工重新上电、无法远程开机、确认后约 2 秒设备离线），「取消」不发任何请求，点「确认关机」才调用 `executeCommand(shutdownDevice)`；发送中确认按钮显示加载并禁用、取消按钮禁用、返回键被拦截，面板按钮同步禁用，防止连点重复发送；成功提示「已发送关机指令，设备将在约 2 秒后离线」，随后由现有 5 秒轮询/状态刷新自然显示离线（不伪造离线状态）；失败按错误类型展示服务端 `error.message` 或通用脱敏提示，不自动重试。Mock 服务同样支持该指令（模拟成功并返回「设备将在 2 秒后关机」，不改变设备模式），可在 Mock 调试下演示确认→成功。
3. **摄像头监控页（二期 MJPEG）**：从首页进入，自动连接 `GET /api/v1/camera/stream`；真实服务在收到 200 与首帧后进入「已连接」，用 `Image.memory(..., gaplessPlayback: true)` 按帧刷新最新 JPEG 画面（约 5~10fps，只保留最新帧并淘汰旧图片缓存）；显示连接中/已连接/已断开（EOF 或网络断开，可重试）/摄像头不可用（503）/摄像头正被占用（409）/令牌错误（401）；支持 AppBar 断开按钮、重试与退出（退出/断开/dispose 均取消帧订阅并调用 `disconnectCamera` 关闭流请求与连接）；Mock 服务仍显示占位画面；展示由本地配置拼接的视频流地址，鉴权令牌仅显示「已配置（已隐藏）」，不展示明文。
4. **设备状态卡片**：在线状态、当前模式、麦克风/摄像头/扬声器、固件版本、更新时间；真实服务下由 5 秒轮询与手动刷新/下拉刷新驱动。
5. **Mock 调试**（启用 Mock 编译开关时）：首页底部开关可强制连接、指令、摄像头与状态刷新失败；`MockSettings.failureRate` 默认 0.15 模拟偶发失败。
6. **中文 Material 3 界面**，手机竖屏友好；页面/组件/服务/领域模型/配置分层清晰。
7. **应用自动更新**（Android）：启动/回前台自动检查 GitHub Releases 的 `latest.json`，发现新版本弹窗展示说明，下载并校验 SHA-256 后通过系统安装器安装；设置页可管理开关与更新源地址。详见下文「应用自动更新（GitHub Releases）与正式签名发布」。

## 技术栈与依赖

- **框架**：Flutter 3.50.4（stable）/ Dart 3.14.4。
- **依赖**：
  - 模板既有：`flutter` SDK、`material_ui`（当前 Flutter 模板的 Material 组件包，统一从 `package:material_ui/material_ui.dart` 导入）、`cupertino_icons`。
  - 本阶段新增（M1 安全存储需要）：
    - `path_provider: ^2.1.7`：通过 `getApplicationSupportDirectory()` 获取应用私有支持目录，不再把配置写入 `Directory.systemTemp` 公共临时/缓存目录。
    - `flutter_secure_storage: ^11.2.0`：将访问令牌存入 Android Keystore / iOS Keychain，避免明文落盘。
  - 应用自动更新阶段新增（最小化）：
    - `crypto: ^3.0.8`：仅用于更新包流式 SHA-256 校验（纯 Dart 官方实现，原本已是 `flutter_secure_storage` 的传递依赖，本次提升为直接依赖）；不引入 `package_info_plus` / `shared_preferences` / `http`（版本读取走原生 MethodChannel，设置写入应用支持目录 JSON，网络使用 `dart:io HttpClient`）。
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
- **统一错误处理**：4xx/5xx 解析响应体 `error.message`（没有时回退 `message`）作为 `RemoteServiceException.message`，并保留 `error.code` 到 `RemoteServiceException.code`；响应体未提供 `code` 时按 HTTP 状态兜底映射（401→`unauthorized`、403→`forbidden`、400→`invalid_request`、404→`not_found`、405→`method_not_allowed`、409→`busy`、413→`payload_too_large`、503→`unavailable`、500→`internal`）；非 JSON 错误体按错误码/HTTP 状态映射为通用脱敏提示（403 默认「没有权限执行该指令」）。服务端错误文案统一截断到 200 字符以内（含省略号，超出部分丢弃）。连接失败、超时、格式异常、响应过大均映射为固定中文通用提示，**不暴露 `$error`、原始响应体、完整 URL 或令牌**。客户端不跟随重定向（`followRedirects = false`），避免令牌被带到其他主机。
- **超时与重试**：健康检查默认 3 秒（`defaultHealthTimeout`），单条指令/状态/摄像头握手默认 5 秒（`defaultCommandTimeout` / `defaultCameraTimeout` 等）；均不自动重试。响应体读取用 `Future.timeout` 施加**总截止时间**（不是 `Stream.timeout` 的事件间隔超时），超时/异常时取消响应订阅并 `abort` 底层请求。`dispose` 会强制关闭 `HttpClient`。**摄像头 MJPEG（v1.2）**：`cameraTimeout` 只覆盖「建立连接 + 等待首帧 JPEG」，收到 200 与首帧后不再套整条流的超时；首帧超时按连接失败处理（提示「请求超时，请检查设备连接」）并关闭请求。
- **错误分类（M1）**：`RemoteServiceException` 分为两类——无 `code` 的通信级异常（网络失败/超时/格式异常/未知异常）与 `code == unauthorized`（401）会由 `AppController` 降级为离线并清空设备状态；带业务错误码的异常（`busy`、`forbidden`（403，如「远程关机未启用」）、`invalid_request`（含本地校验失败）、`unavailable`、`internal` 等）表示已收到设备应答或未发出请求，`AppController` 保持原连接状态与现有 `DeviceStatus`，只展示错误消息。`connectCamera` 收到 503 `unavailable`（一期正常态）不把设备判离线；`refreshDeviceStatus` 遇业务错误保留状态，401 则离线/清空并提示令牌错误。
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
  - 映射：`wakeConversation→wake_conversation`、`stopConversation→stop_conversation`、`playReminder→play_reminder`、`testAnnouncement→test_announcement`、`shutdownDevice→shutdown_device`。
  - `wake/stop/test_announcement/shutdown_device` 不发送 `params`（`test_announcement` 忽略未知参数；`shutdown_device` 请求体仅 `{"command":"shutdown_device"}`，契约要求无参数、传非空 `params` 服务端返回 400，客户端即使收到 params 也不会发送）；`play_reminder` 发送 `params.text`（trim 后 1~200 字符，本地提交前校验空/超长，不满足直接抛 `RemoteServiceException` 且不发请求）与可选 `params.reminderId`（trim 后 ≤64 字符，空白则省略）。
  - 2xx 解析 `success`/`message`；409 `busy` 等非 2xx 直接把服务端 `error.message`（如「设备正在对话中」「设备正在监听中」）作为 `RemoteServiceException.message` 展示；不自动重试。
  - **v1.1 语义**：`200 {"success":true,"message":"已开始"}` 仅表示**已受理入队**（`stop_conversation` 为已请求停止），不代表播报完成；手机端**不会**因 200 自行把 `DeviceMode` 改成「已完成」类状态，模式始终以后续 `GET /api/v1/status` 为准（`AppController` 在指令成功后立即拉取一次 status，服务端可能短暂仍返回旧 mode，随后由 5 秒轮询更新）。`stop_conversation` 走服务端独立 `stop_event` 旁路，手机端无需特殊处理，正常展示 message；`listening` 下 `play_reminder`/`test_announcement` 的 409 busy 是一期确认行为，照常展示服务端 `error.message`。
  - **v1.3 远程关机 `shutdown_device` 语义**：无参数；Jetson 端默认关闭该能力，需设置环境变量 `XIAOYAO_ALLOW_REMOTE_SHUTDOWN=1` 才启用（可选 `XIAOYAO_SHUTDOWN_METHOD` 选择 `auto|polkit|sudo_systemctl|sudo_shutdown` 执行方式，均由 Jetson 端管理，手机端不感知）。未启用返回 403 `forbidden`「远程关机未启用」；任何模式（idle/listening/chatting/reminder）均允许，服务端先停止当前对话/播报，再返回 200 `{"success":true,"message":"设备将在 2 秒后关机"}`（**仅表示已受理，不代表已执行**），随后约 2 秒执行关机并离线属预期，**无远程开机**，需人工重新上电。200 发出后到关机完成前的关机窗口内，再发任何命令（含再次 `shutdown_device`）返回 409 `busy`「设备正在关机」；手机端不自动重试。若服务端执行关机命令失败，设备保持在线，App 轮询会看到设备仍在线（客户端无法区分，不额外提示）。手机端成功提示固定为「已发送关机指令，设备将在约 2 秒后离线」，不改写连接状态为离线，由现有轮询自然转离线；403/409 展示服务端 `error.message`（如「远程关机未启用」「设备正在关机」），401 展示令牌错误，503/超时/网络错误展示通用脱敏提示。
- **摄像头（二期 MJPEG，契约 v1.2）**
  - `connectCamera` → `GET /api/v1/camera/stream`（`Authorization: Bearer <token>` 仅请求头，无查询参数；`config.streamPath` 留空时使用默认路径 `/api/v1/camera/stream`，非空时使用本地配置路径）。
  - **握手阶段错误**（未返回 200 前统一 JSON）：503 或 `error.code == unavailable` → 抛出 `RemoteServiceException('摄像头不可用：<detail>', code: 'unavailable')`（非 JSON 无 detail 时「摄像头不可用」）；409 或 `error.code == busy` → `code: 'busy'`，展示服务端 `error.message`（缺省「摄像头正被占用」）；401 或 `code == unauthorized` → `code: 'unauthorized'`，展示服务端 message（缺省「访问令牌错误，请检查访问令牌配置」）；其他 4xx/5xx 用现有脱敏 message/默认提示。所有错误文案不包含令牌、完整 URL 或原始响应体。
  - **200 响应校验**：`Content-Type` 必须为 `multipart/x-mixed-replace`（boundary 取 `boundary` 参数，缺省 `frame`），否则按格式异常处理并释放响应流；随后在 `cameraTimeout` 剩余时间内等待首帧。
  - **流解析**：`MjpegFrameParser` 增量解析 `--<boundary>\r\nContent-Type: image/jpeg\r\nContent-Length: N\r\n\r\n<N 字节 JPEG>\r\n`，支持任意跨 chunk 拆分与二进制安全（帧体内出现 `\r\n--frame` 也按 `Content-Length` 精确切分）；缺失 `Content-Length` 时按下一个 boundary 回退切分；单帧上限 4MB；校验完整 JPEG（`FF D8`…`FF D9`），非法帧视为采集异常并关闭流。
  - **首帧后**：`connectCamera` 返回 `CameraStreamInfo(endpoint, protocol: 'MJPEG', authToken, frameStream: controller.stream)`（单订阅流；首帧在返回前已写入流缓冲，页面监听后立即渲染）。后续每帧以完整 JPEG `Uint8List` 推送；服务端 EOF/网络错误/解析错误时关闭帧流（页面据此显示「已断开」并允许重试）。
  - **释放**：`disconnectCamera()`（以及服务 `dispose`）取消响应订阅、`abort` 流请求、关闭帧流；退出页面/点击断开/重试前/页面 `dispose`/切换配置释放旧服务时都会调用，确保底层 TCP 连接关闭、不再渲染。连接尚未收到首帧时调用 `disconnectCamera` 会中止请求并以 `code: 'cancelled'` 结束 `connectCamera`（`AppController` 不将其视为离线）。
  - **一期兼容**：服务端未配置摄像头仍返回 503 `unavailable` → 页面「摄像头不可用」；Mock 服务 `connectCamera` 仍返回占位 `CameraStreamInfo`（`frameStream == null`），页面显示 Mock 占位画面。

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

### 5. 摄像头视频流接入点（二期 MJPEG，已实现）

- **数据流**：`RemoteControlService.connectCamera()` 返回 `CameraStreamInfo`，其中 `frameStream` 为每帧完整 JPEG 字节的 `Stream<Uint8List>`；`MockRemoteControlService` 不提供帧流（`null`），页面据此显示占位画面。
- **`CameraPage` 状态与错误处理**：`CameraConnectionStatus` 含 `connecting`（连接中）、`connected`（已连接）、`disconnected`（已断开，含 EOF/网络断开/超时/连接失败）、`unavailable`（503 摄像头不可用）、`busy`（409 摄像头正被占用）、`unauthorized`（401 令牌错误）。重试按钮重新调用 `connectCamera`（先 `disconnectCamera` 关闭旧流）；AppBar 断开按钮、退出按钮与 `dispose` 均取消帧订阅并调用 `disconnectCamera`。
- **渲染与内存**：只保留最新一帧（`Uint8List? _frame`），用 `Image.memory(frame, key: Key('camera-frame'), gaplessPlayback: true, fit: BoxFit.contain)` 渲染；换帧时用 `PaintingBinding.instance.imageCache.evict(previous)` 淘汰旧 `MemoryImage`，避免按帧堆积解码缓存；`errorBuilder` 兜底解码失败（等待下一帧）。单帧 4MB 上限由解析器保证。
- **并发与生命周期**：页面维护 `_connectGeneration` 请求代际与 `mounted` 检查，所有异步结果/帧/流结束回调都会校验代际，避免 `setState after dispose`、旧连接结果覆盖新连接、退出后仍更新 UI。连接中退出页面时，晚到的连接结果会被丢弃并立即调用 `disconnectCamera()` 关闭刚建立的流，防止连接泄漏。
- **鉴权**：令牌仍只通过 `Authorization` 请求头发送，不进入 URL/查询参数、日志或界面明文；视频流地址参数卡片继续展示由本地配置拼接的地址与「鉴权参数：已配置（已隐藏）」。
- **测试**：`mjpeg_stream_parser_test.dart`（解析器单测）、`camera_mjpeg_service_test.dart`（本地假摄像头服务：多帧/跨 chunk/鉴权头/503/409/401/首帧超时/EOF/非法帧/disconnect/dispose 关闭连接）、`camera_mjpeg_ui_test.dart`（页面各状态、帧刷新、EOF 重试、断开/退出/连接中退出无异常、以及注入真实 `HttpClient` 的本地假 MJPEG 服务端到端测试）。


## 应用自动更新（GitHub Releases）与正式签名发布

### 1. 架构与文件

| 文件 | 作用 |
|---|---|
| `lib/update/update_manifest.dart` | 更新清单模型 `UpdateManifest` 与字段校验（versionName/versionCode/apkUrl/sha256/size/releaseNotes/publishedAt） |
| `lib/update/update_url_policy.dart` | 链接策略：默认只允许 `https`；仅测试通过 `allowInsecureLoopback` 放行 `127.0.0.1/localhost/::1` 的 http 假更新源 |
| `lib/update/update_exceptions.dart` | 更新流程统一异常（格式/网络/下载/校验/取消/平台） |
| `lib/update/update_settings.dart` | 设置模型（自动检查、仅 Wi-Fi 下载、清单地址、lastCheckedAtMs）+ `InMemoryUpdateSettingsStore` / `FileUpdateSettingsStore`（应用支持目录 `update_settings.json`，原子写） |
| `lib/update/update_http_client.dart` | 拉取清单：`dart:io HttpClient`，8 秒总超时，手动跟随重定向（每一跳校验 https，最多 5 次），响应体上限 512KB，结束强制关闭客户端 |
| `lib/update/apk_downloader.dart` | 下载更新包：流式写 `.part` 并同步计算 SHA-256，校验一致后原子重命名；连接超时 15 秒 + 读取空闲超时 30 秒（响应头/重定向/响应流停顿即超时失败）；支持取消令牌（立即 `close(force: true)` 中止连接）；失败/取消/校验不一致/超时都会删除临时文件；`cleanupOldApks` 清理旧包；`buildUniqueApkFileName` 生成含 versionCode 的唯一文件名 |
| `lib/update/update_platform.dart` | 平台能力抽象 `AppUpdatePlatform` 与 Android MethodChannel 实现（通道名 `com.xiaoyao.xiaoyao_mobile/app_update`）；`ApkInstallSpec` 构造 FileProvider content uri / MIME / flags |
| `lib/update/app_update_controller.dart` | `AppUpdateController`（ChangeNotifier）：检查节流、下载状态机、校验失败处理、安装权限引导、待安装重试、启动清理旧包、设置持久化 |
| `lib/widgets/update_prompt_host.dart` | 全局 `UpdatePromptHost`（监听提示与新版本弹窗）+ `UpdateDialog`（新版本信息/移动网络确认/下载进度/取消/失败重试）+ 安装权限引导弹窗 |
| `lib/pages/update_page.dart` | 「应用更新」设置页：当前版本、检查更新按钮、自动检查/仅 Wi-Fi 开关、更新源地址编辑与恢复默认；非 Android 显示「当前平台不支持应用内更新」 |
| `lib/main.dart` / `lib/pages/home_page.dart` | 装配 `AppUpdateController`（MethodChannel 平台、文件设置、真实 HTTP/下载器、临时目录）并接入前后台生命周期；首页 AppBar 增加「应用更新」入口（`open-update-page`） |
| `android/app/src/main/kotlin/.../MainActivity.kt` | 原生方法：`getAppVersion`、`isOnWifi`、`canRequestPackageInstalls`、`openInstallPermissionSettings`、`installApk`（FileProvider + ACTION_VIEW 系统安装器） |
| `android/app/src/main/AndroidManifest.xml` | `REQUEST_INSTALL_PACKAGES`、`ACCESS_NETWORK_STATE` 权限与 `androidx.core.content.FileProvider`（authorities `${applicationId}.fileprovider`） |
| `android/app/src/main/res/xml/file_paths.xml` | 仅暴露 `<cache-path name="update_apks" path="update_apks/"/>` |
| `android/app/build.gradle.kts` | 从 `android/key.properties` 读取 `signingConfigs.release`；文件缺失时回退 debug 签名并警告；文件存在但缺字段或 keystore 不存在则构建失败 |
| `android/key.properties.example` | 占位符示例（不含真实值，不被 `.gitignore` 忽略） |
| `scripts/build_release_apk.sh` | 本地发布构建脚本：先检查 `android/key.properties`，缺失时默认中止（不构建、不生成 latest.json/Release 命令）；`--allow-debug` 仅本地调试构建 debug 签名 APK 且不生成 latest.json/Release 命令；正式签名齐全时 `flutter build apk --release --build-name/--build-number` → 计算 sha256/size → 写 `dist/xiaoyao-mobile-v<v>.apk` 与 `dist/latest.json` → 以单引号安全转义打印 `gh release create` 命令；**不执行 git push / gh release / 任何上传** |
| `test/update_*_test.dart` | 清单解析/设置存储/本地假更新源 HTTP 集成/控制器/UI 测试（使用本地 `HttpServer`、可注入平台与下载器） |

- **当前版本读取方案**：使用 Android 原生 `MethodChannel` 读取 `PackageManager.getPackageInfo` 的 `versionName` 与 `longVersionCode`（API < 28 回退 `versionCode`）。理由：安装引导本就需要原生通道，复用同一通道无需新增 `package_info_plus` 依赖，且在测试中可直接注入假平台。
- **依赖理由**：仅新增直接依赖 `crypto`（SHA-256 校验必需，lock 文件中已存在）；不引入 `http`（沿用 `dart:io HttpClient`）与 `shared_preferences`（复用已有 `path_provider` 写 JSON）。
- **安全**：不硬编码密钥/生产地址；默认更新源为公开 GitHub Releases 地址；`apkUrl` 与重定向仅允许 https；不自动重试；校验不一致/取消/失败都会删除临时文件；原生 `installApk` 额外校验 APK 必须位于应用私有缓存目录内。

### 2. 更新清单 schema 与检查逻辑

- 默认清单地址：`https://github.com/liyong0310/xiaoyao-companion/releases/latest/download/latest.json`（可在设置页修改并本地保存，支持「恢复默认」）。
- Release tag 形如 `v1.0.1`，资产为 `latest.json` 与 `xiaoyao-mobile-v1.0.1.apk`；Release 不能标为 prerelease，否则 `/releases/latest/...` 不会指向它。
- `latest.json` schema：

```json
{
  "versionName": "1.0.1",
  "versionCode": 2,
  "apkUrl": "https://github.com/liyong0310/xiaoyao-companion/releases/download/v1.0.1/xiaoyao-mobile-v1.0.1.apk",
  "sha256": "<64 位小写 hex>",
  "size": 12345678,
  "releaseNotes": "修复若干问题，优化连接稳定性",
  "publishedAt": "2027-01-02T00:00:00Z"
}
```

- 校验规则：`versionName` 非空字符串；`versionCode` 为正整数；`apkUrl` 非空且为 https；`sha256` 为 64 位小写十六进制；`size` 缺失按 0，存在时必须为非负整数；`releaseNotes`/`publishedAt` 缺失按空字符串；顶层必须为 JSON 对象。
- 比较逻辑：仅当清单 `versionCode` **严格大于**当前安装包 `versionCode` 时视为有新版本（相同/更旧提示已是最新，不弹更新框）。
- 检查请求：8 秒总超时；手动跟随重定向且每一跳校验仅 https（测试环境通过注入策略放行 loopback http）；网络失败/解析失败/格式错误在自动检查时静默，手动检查返回并展示失败原因（如「检查更新失败：无法连接更新服务器」）。
- 不自动重试任何失败，均由用户手动重试。
- 检查失败/超时**不更新** `lastCheckedAtMs`，短暂断网后回到前台会继续按自动检查开关重试；仅成功拿到清单并完成版本比较才记录检查时间。

### 3. 检查时机与设置项

- **启动**：`XiaoyaoApp.initState` 首帧后调用 `onAppStarted()`，若开启「自动检查更新」检查一次（仅 Android）。
- **回到前台**：`didChangeAppLifecycleState(resumed)` 调用 `onAppResumed()`；若开启自动检查且距上次检查（持久化的 `lastCheckedAtMs`）≥ 6 小时，再检查一次；同时用于安装权限授权返回后的待安装重试。
- **手动检查**：首页 AppBar 更新图标进入「应用更新」页，点击「检查更新」。
- 设置项（默认值）：`自动检查更新` 默认开；`仅 Wi-Fi 下载` 默认开；`更新源地址` 默认上述地址，仅接受 https，保存后写入应用支持目录 `update_settings.json`，「恢复默认」按钮重置。
- 发现新版本弹窗展示：新版本号、大小、更新说明（截断至 300 字符，超出加 `…`，空说明显示「暂无更新说明」）、按钮「稍后」「下载更新」。
- 设置页若在 `controller.initialize()` 完成前打开，会在加载完成后自动回填已保存的更新源地址（用户已手动编辑时不覆盖）。
- 下载前若开启「仅 Wi-Fi 下载」且当前网络非 Wi-Fi：弹窗提示并允许「取消」或「继续下载」（继续使用移动网络）。
- 下载过程：显示百分比与已下载/总字节、支持「取消」；下载/校验不阻塞 UI；完成后校验 SHA-256，一致才可安装；不一致删除文件并提示「更新包校验失败」，可手动重试；下载中断/网络错误提示失败并清理残留，可手动重试。
- 下载目录：`getTemporaryDirectory()/update_apks/`（Android 对应 `cacheDir/update_apks`，与 `file_paths.xml` 一致）；APK 文件名含 versionCode、时间戳与序号：`xiaoyao-mobile-v<versionCode>-<versionName>-<timestampMs>-<seq>.apk`。
- 旧包清理：每次启动初始化时清理 `update_apks/` 下所有 `*.apk` 与 `*.part`。

### 4. 安装引导（Android 原生）

1. 校验通过后调用 `installDownloaded()`：
   - 先 `canRequestPackageInstalls()`（Android 8.0+；更低版本返回 true）；未授权时返回 `needsPermission` 并弹「需要安装权限」引导弹窗，点「去设置」调用 `openInstallPermissionSettings()` 跳转 `Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES` + `package:<applicationId>`（失败回退应用详情页）。
   - 用户返回应用（`onAppResumed`）后自动重试：已授权则拉起安装器；仍未授权提示「尚未允许「安装未知应用」，请授权后再试」；权限弹窗点「取消」放弃待安装状态。
   - 仅 `needsPermission`（未授权安装未知应用）会记录待安装路径以便回前台重试；其他原因导致 `launchInstaller` 失败不会保留待安装路径，后续回前台不会反复重试或重复弹失败提示。
2. 拉起系统安装器：Dart 构造 `ApkInstallSpec`：
   - uri：`content://com.xiaoyao.xiaoyao_mobile.fileprovider/update_apks/<filename>`
   - authority：`com.xiaoyao.xiaoyao_mobile.fileprovider`（manifest `${applicationId}.fileprovider`）
   - mimeType：`application/vnd.android.package-archive`
   - flags：`FLAG_GRANT_READ_URI_PERMISSION`、`FLAG_ACTIVITY_NEW_TASK`
   - 原生用 `FileProvider.getUriForFile` + `Intent(ACTION_VIEW)` 设置 data/type、flags 与 ClipData 后 `startActivity`，由用户在系统界面点「安装」确认（Android 普通 APP 不能静默安装）。
3. 非 Android 平台：`platform.isSupported == false`，启动/自动检查跳过；设置页显示「当前平台不支持应用内更新」且检查按钮禁用，不崩溃；iOS/Web 不提供自更新。

### 5. 正式签名迁移（仅配置，不生成/保管 keystore）

> 主人当前安装的是 debug 签名 APK。迁移为正式签名后，签名不一致无法覆盖安装，需要**卸载旧版后重装一次**；之后只要保持同 applicationId（`com.xiaoyao.xiaoyao_mobile`）、同签名且 versionCode 递增，即可在 App 内检查更新并覆盖安装。

1. 由主人本机生成 keystore（**不要把 keystore、密码提交到 Git**，示例命令，路径/密码自行保管）：

```bash
cd mobile/android
keytool -genkeypair -v -keystore upload-keystore.jks -keyalg RSA -keysize 2048 -validity 10000 -alias upload
```

2. 复制示例并填写真实值：

```bash
cp android/key.properties.example android/key.properties
# 编辑 android/key.properties（字段均为占位符示例，见文件内注释）：
#   storeFile=upload-keystore.jks      # 相对路径以 mobile/android/ 为基准；也可写绝对路径
#   storePassword=CHANGE_ME_STORE_PASSWORD
#   keyAlias=CHANGE_ME_KEY_ALIAS
#   keyPassword=CHANGE_ME_KEY_PASSWORD
```

3. 确认密钥文件被忽略：

```bash
git check-ignore -v mobile/android/key.properties mobile/android/upload-keystore.jks
```

4. 行为说明：`android/key.properties` 不存在时 release 构建回退到 debug 签名并打印警告（仅本地调试，严禁发布）；文件存在但缺少字段或 `storeFile` 不存在时构建直接失败；`key.properties.example` 只含占位符，可入库。正式发布**必须**提供完整 `key.properties`。

### 6. 发布步骤（本地手动）

1. 确定版本：`versionName`（x.y.z）与 `versionCode`（正整数且严格大于线上版本；`pubspec.yaml` 默认 `1.0.0+1`，脚本参数可覆盖构建版本号）。
2. 配置正式签名 `mobile/android/key.properties`。
3. 本地构建并生成发布产物（仅本地执行，脚本不会 push/建 Release/上传）：

```bash
cd mobile
bash scripts/build_release_apk.sh 1.0.1 2 "修复若干问题，优化连接稳定性"
# 仅本地调试（缺少 key.properties 时）：
# bash scripts/build_release_apk.sh --allow-debug 1.0.1 2 "本地调试"
```

   产物：`mobile/dist/xiaoyao-mobile-v1.0.1.apk` 与 `mobile/dist/latest.json`（`dist/` 已加入 `mobile/.gitignore`，不入库）；脚本会打印 SHA-256、大小以及下一步 `gh release create` 命令（`--notes` 用单引号安全转义 `$`、反引号、反斜杠与单引号；缺少 `key.properties` 时默认中止，不会生成 latest.json 或 Release 命令）。
4. 主人确认后，在 `mobile/` 目录手动执行打印出的命令（示例）：

```bash
gh release create v1.0.1 dist/xiaoyao-mobile-v1.0.1.apk dist/latest.json \
  --repo liyong0310/xiaoyao-companion --title "v1.0.1" --notes "修复若干问题，优化连接稳定性"
```

   Release tag 必须形如 `v1.0.1` 且不要勾选 prerelease；`latest.json` 的 `apkUrl` 必须与 Release tag/资产文件名一致。
5. 验证默认清单地址可访问并指向最新版本：`https://github.com/liyong0310/xiaoyao-companion/releases/latest/download/latest.json`。

### 7. 已知限制

- Android 普通应用无法静默安装：只能自动检查 + 下载 + SHA-256 校验 + 拉起系统安装器，由用户点击「安装」；部分厂商系统可能额外要求确认。
- 覆盖安装要求：同签名、同 applicationId、新 versionCode 严格更大；从 debug APK 迁移到正式签名需要卸载重装一次。
- 首次安装/更新需用户在系统设置中允许「安装未知应用」（`REQUEST_INSTALL_PACKAGES` 权限与 `ACTION_MANAGE_UNKNOWN_APP_SOURCES` 授权引导）。
- 仅 Android 支持应用内更新；iOS/Web/桌面端显示「当前平台不支持应用内更新」。
- 不支持断点续传/后台下载/自动重试；下载失败需手动重试；下载期间需保持应用在前台；下载器设有连接超时 15 秒与读取空闲超时 30 秒，服务端发一半数据后卡死会超时失败并清理 `.part`。
- 更新源依赖 GitHub Releases 可达性；`releases/latest` 只指向非 prerelease 的最新 Release；清单/下载链接仅允许 https（GitHub Release 资产的 https 重定向可用）。
- 不校验 APK 签名证书本身（由 Android 系统在安装时校验签名一致性与 versionCode）；`sha256` 来自 GitHub Release 的 `latest.json`，依赖仓库/Release 发布权限安全。
- 原生 `MainActivity` 的安装器/权限跳转与 Android 真机 release 签名安装流程需在真机上验收；自动化测试覆盖 Dart 逻辑、Intent 参数构造与 UI 流程（原生 Kotlin 仅做静态/构建验证）。

## 已知限制与安全注意事项

- **远程关机已知限制（契约 v1.3）**：`shutdown_device` 默认在 Jetson 端关闭，需设置 `XIAOYAO_ALLOW_REMOTE_SHUTDOWN=1` 并重启服务后生效；未启用时返回 403「远程关机未启用」。200 仅表示已受理，随后约 2 秒设备关机离线属预期，**无法远程开机**，需人工重新上电（当前 companion 自启依赖 `~/.bashrc`/手动）。关机窗口内重复发送会得到 409「设备正在关机」，不自动重试；若 Jetson 执行关机命令失败（如 polkit/sudoers 未配置），设备会保持在线且无额外失败回报，手机端只看到设备仍在线。手机端不伪造离线状态，离线以 5 秒轮询/手动刷新为准（最长约 5 秒延迟），Android release 明文 HTTP 限制依旧适用。
- **摄像头 MJPEG 已知限制**：手机端自解析 `multipart/x-mixed-replace; boundary=frame` 并用 `Image.memory` 逐帧解码渲染，未新增第三方播放器/流媒体依赖；画面性能受 JPEG 解码与 UI 帧率影响，Jetson 默认 640×480、约 5~10fps，无音频（无录音/回放），单客户端（第二连接 409「摄像头正被占用」）。流开始后若服务端进程退出/设备拔出/连接断开，手机端只表现为「已断开」并需手动重试，不自动重连。**Web 平台不支持**（`dart:io HttpClient` / `Socket` 与现有配置存储均依赖移动/桌面端）；局域网明文 HTTP 传输（含 Bearer 令牌与视频帧）仅限可信局域网，release 构建的明文访问限制同前（需 TLS 或显式放开）。MJPEG 断线后不缓存/不录像，退出页面即停止接收并释放连接。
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
- [x] 控制指令：`POST /api/v1/commands`（`Content-Type: application/json`，Bearer），`{"command","params"}`；五条指令映射（含 v1.3 `shutdown_device`）、`play_reminder` 参数（`text` trim 后 1~200、`reminderId` ≤64）、`test_announcement` 忽略未知参数、`shutdown_device` 不传 params、单条 5 秒超时、不自动重试、`error.code` 与 `error.message` 解析（含 403 `forbidden`）、409 busy 展示服务端 message；忙碌矩阵由 Jetson 端执行。v1.1：200 仅表示已受理，模式以 `GET /api/v1/status` 为准；`stop_conversation` 无需特殊处理；`listening` 下播报指令 409 照常展示。v1.3：远程关机默认关闭（Jetson 端 `XIAOYAO_ALLOW_REMOTE_SHUTDOWN=1` 启用），200 已受理后约 2 秒离线、无远程开机、403 未启用、关机窗口 409 busy，手机端确认弹窗 + 发送中禁用 + 不自动重试。
- [x] 设备状态：`GET /api/v1/status`（Bearer），字段 `online/mode/microphoneReady/cameraReady/speakerReady/firmwareVersion/updatedAt`（ISO-8601 UTC）已映射；`mode` 枚举 `idle|listening|chatting|reminder` 与 `DeviceMode` 对齐，未知值兜底 `idle` 并记录；一期每约 5 秒轮询并由服务推送 `deviceStatusStream`/`connectionStatusStream`；主动推送（WebSocket/MQTT）二期。
- [x] 摄像头视频流（一期）：`GET /api/v1/camera/stream`（Bearer）返回 503 `unavailable`（「摄像头未接入」）→ 页面「摄像头不可用」；`streamPath` 留空默认 `/api/v1/camera/stream`；`disconnectCamera` 一期空操作；不挂空流。
- [x] 摄像头视频流（二期 MJPEG，契约 v1.2）：手机端按 `GET /api/v1/camera/stream`（Bearer 仅请求头、无查询参数）自解析 `multipart/x-mixed-replace; boundary=frame`（HTTP/1.0、无 Content-Length 总长/chunked、每帧 `--frame` + Content-Length + 完整 JPEG、单帧 4MB 上限、连接关闭结束）；503 unavailable→「摄像头不可用」、409 busy→「摄像头正被占用」、401→「令牌错误」；`connectCamera` 超时仅覆盖连接+首帧，首帧后不套整条流超时；EOF/网络断开→「已断开」可重试；退出/断开/切配置/dispose→`disconnectCamera` 关闭请求与连接；未新增第三方依赖（Jetson 端采集后端依赖由终端开发另行记录）。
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
