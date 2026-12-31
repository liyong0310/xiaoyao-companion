# 小遥手机端（xiaoyao_mobile）

## 项目定位

`xiaoyao-companion` 陪伴机器人「小遥」的手机端 Flutter APP，用于**远程控制**（查看设备状态、触发唤醒/对话/提醒/播报）与**摄像头监控**。当前为第一阶段 MVP：UI 与交互已跑通，数据与服务层全部为可替换的 Mock 实现，不依赖真实 Jetson 设备与后端协议。

## 当前目录结构

Flutter 3.50.4 / Dart 3.14.4（`sdk: ^3.14.4`），由 `flutter create --project-name xiaoyao_mobile --org com.xiaoyao mobile` 生成：

> 注意：根目录 `.gitignore` 含 `models/`、`*secret*` 等规则（用于忽略本地 AI 权重与密钥文件），因此**手机端领域模型目录使用 `lib/domain/`**（不要改名为 `lib/models/`），令牌存储文件命名为 `lib/config/token_store.dart`（避免 `*secret*` 命中）；新增文件后请用 `git check-ignore -v <path>` 确认未被忽略。

```text
mobile/
├── CLAUDE.md                     # 本文件（手机端开发约定）
├── README.md                     # Flutter 默认说明
├── analysis_options.yaml         # 启用 package:flutter_lints/flutter.yaml
├── pubspec.yaml                  # 依赖与项目元信息
├── pubspec.lock                  # 锁定版本（应用项目，需提交）
├── .gitignore                    # 构建产物与 IDE 配置忽略规则
├── .metadata                     # flutter create 元数据
├── lib/
│   ├── main.dart                 # 入口：装配 AppController（FileConfigStore + Mock 服务工厂 + SimulationControls）与 XiaoyaoApp
│   ├── domain/
│   │   ├── jetson_config.dart    # 连接配置模型（host/port/streamPath/authToken/useTls），JSON 序列化与 streamEndpoint
│   │   ├── connection_status.dart# 连接状态枚举（离线/连接中/在线）与 ConnectionResult
│   │   ├── device_status.dart    # 设备状态快照与 DeviceMode（待机/监听中/对话中/提醒播报中）
│   │   ├── remote_command.dart   # 远程指令枚举（唤醒并开始对话/停止对话/播放提醒/播报测试）与 CommandResult
│   │   └── camera_stream_info.dart # 摄像头状态枚举与视频流信息占位（endpoint/protocol/authToken）
│   ├── config/
│   │   ├── config_validator.dart # 输入校验：host（IPv4/主机名）、端口 1-65535、视频流路径、令牌
│   │   ├── token_store.dart     # 敏感信息存储抽象 SecretStore + InMemorySecretStore + SecureSecretStore（flutter_secure_storage，macOS 用传统 Keychain）
│   │   └── config_store.dart     # 配置存储抽象 ConfigStore + InMemoryConfigStore + FileConfigStore
│   ├── services/
│   │   ├── remote_control_service.dart      # RemoteControlService 抽象（含状态流/参数/释放接口）、工厂类型与 RemoteServiceException
│   │   ├── simulation_controls.dart         # 调试模拟开关抽象（AppController 不直接依赖 MockSettings）
│   │   └── mock_remote_control_service.dart # Mock 实现与 MockSettings（延迟、偶发失败率、强制失败开关）
│   ├── state/
│   │   └── app_controller.dart   # AppController（ChangeNotifier）：配置/连接状态/设备状态/指令/摄像头/状态流订阅/并发隔离
│   ├── theme/
│   │   └── app_theme.dart        # Material 3 主题（青绿色种子色）
│   ├── pages/
│   │   ├── home_page.dart        # 首页：连接状态卡片、设备状态卡片、远程控制面板、摄像头入口、Mock 调试
│   │   ├── connection_page.dart  # 连接配置页：表单校验、测试连接、保存配置、HTTPS/TLS 开关、令牌显隐
│   │   └── camera_page.dart      # 摄像头监控页：连接中/已连接/已断开、Mock 画面占位、视频流参数展示、退出
│   └── widgets/
│       ├── app_snackbar.dart            # 统一 SnackBar 提示（清队列、成功/失败样式、mounted 检查）
│       ├── connection_summary_card.dart # 首页连接状态卡片
│       ├── connection_status_badge.dart # 在线/连接中/离线徽标
│       ├── device_status_card.dart      # 设备状态卡片（可刷新）
│       ├── remote_control_panel.dart    # 远程控制面板（加载/成功/失败反馈）
│       ├── camera_entry_card.dart       # 摄像头监控入口卡片
│       └── mock_debug_card.dart         # Mock 强制失败开关（仅注入 SimulationControls 时显示）
├── test/
│   ├── test_helpers.dart              # 测试用确定性 Mock 装配与 pump 辅助
│   ├── config_validator_test.dart     # 配置校验单元测试（含 IPv4/IPv6、路径穿越、令牌字符边界）
│   ├── config_store_test.dart         # 配置模型与本地存储（令牌不落盘、原子写、清空）测试
│   ├── mock_remote_control_service_test.dart # Mock 服务行为测试（成功/失败/偶发失败/参数/状态流）
│   ├── app_controller_test.dart       # 状态控制器单元测试（并发过期、异常脱敏、状态流、保存失败等）
│   └── widget_test.dart               # 页面渲染、表单校验、按钮反馈、导航、保存失败、A/B 配置隔离等 widget 测试
├── android/                  # Android 平台工程
├── ios/                      # iOS 平台工程
├── linux/                    # Linux 桌面平台工程
├── macos/                    # macOS 桌面平台工程
├── web/                      # Web 平台工程（当前配置存储依赖 dart:io，Web 未支持）
└── windows/                  # Windows 桌面平台工程
```

## 功能清单（第一阶段 MVP）

1. **连接/首页**：配置 Jetson 地址（IPv4 或主机名）、端口（1-65535）、视频流路径（可留空）、访问令牌（可选）与 HTTPS/TLS 预留开关，本地保存；首页显示在线/连接中/离线状态，支持「测试连接」。测试未保存的候选配置不会覆盖已保存配置或污染其在线状态。
2. **远程控制面板**：唤醒并开始对话、停止对话、播放提醒、播报测试四个占位按钮，点击后显示按钮加载态、执行中提示与 SnackBar 成功/失败反馈（失败降级为离线）。
3. **摄像头监控页**：从首页进入/退出（退出时调用 `disconnectCamera`）；显示连接中/已连接/已断开与 Mock 画面占位；展示由本地配置拼接的视频流地址，鉴权令牌仅显示「已配置（已隐藏）」，不展示明文。
4. **设备状态卡片**：在线状态、当前模式、麦克风/摄像头/扬声器、固件版本、更新时间（Mock 数据，可刷新或下拉刷新）。
5. **Mock 调试**：首页底部开关可强制连接、指令、摄像头与状态刷新失败；`MockSettings.failureRate` 默认 0.15 模拟偶发失败。
6. **中文 Material 3 界面**，手机竖屏友好；页面/组件/服务/领域模型/配置分层清晰。

## 技术栈与依赖

- **框架**：Flutter 3.50.4（stable）/ Dart 3.14.4。
- **依赖**：
  - 模板既有：`flutter` SDK、`material_ui`（当前 Flutter 模板的 Material 组件包，统一从 `package:material_ui/material_ui.dart` 导入）、`cupertino_icons`。
  - 本阶段新增（M1 安全存储需要）：
    - `path_provider: ^2.1.7`：通过 `getApplicationSupportDirectory()` 获取应用私有支持目录，不再把配置写入 `Directory.systemTemp` 公共临时/缓存目录。
    - `flutter_secure_storage: ^11.2.0`：将访问令牌存入 Android Keystore / iOS Keychain，避免明文落盘。
  - 开发依赖：`flutter_test`、`flutter_lints: ^6.0.0`。
- **状态管理**：Flutter 内置 `ChangeNotifier`（`AppController`）+ `ListenableBuilder`，未引入 provider/riverpod/bloc。
- **Lint**：`analysis_options.yaml` 中 `include: package:flutter_lints/flutter.yaml`，排除各平台目录；要求 `flutter analyze` 0 issue。

## 运行方式

需先安装 Flutter SDK（将 `<flutter-sdk>/bin` 加入 PATH，或直接调用 `<flutter-sdk>/bin/flutter` / Windows 下 `flutter.bat`）：

```bash
cd mobile
flutter pub get           # 拉取依赖
flutter run               # 运行到连接的设备/模拟器
flutter test              # 运行全部单元/widget 测试
flutter analyze           # 静态检查
flutter build apk         # 构建 Android APK（release 需签名配置）
```

## Mock 与真实接口替换说明

### 1. 服务层注入点（`RemoteControlService`）

- 抽象接口：`lib/services/remote_control_service.dart`
  - `testConnection()` → `ConnectionResult`（使用服务实例自身绑定的配置，不再重复传参）
  - `executeCommand(RemoteCommand command, {Map<String, Object?>? params})` → `CommandResult`（`params` 预留提醒文本/ID 等载荷）
  - `fetchDeviceStatus()` → `DeviceStatus`
  - `connectionStatusStream` / `deviceStatusStream` → `Stream<ConnectionStatus>` / `Stream<DeviceStatus>`（预留 MQTT/WebSocket 推送，Mock 为空流；`AppController` 已按配置代际订阅，旧服务事件会被忽略）
  - `connectCamera()` → `CameraStreamInfo`；`disconnectCamera()` → `Future<void>`
  - `dispose()`
- 工厂类型：`typedef RemoteControlServiceFactory = RemoteControlService Function(JetsonConfig config);`
- 装配位置：`lib/main.dart` 中创建 `AppController` 时注入工厂：
  ```dart
  final mockSettings = MockSettings();
  final controller = AppController(
    configStore: FileConfigStore(
      directoryProvider: getApplicationSupportDirectory,
    ),
    serviceFactory: (config) =>
        MockRemoteControlService(config: config, settings: mockSettings),
    simulationControls: mockSettings,
  );
  ```
- **接入真实实现**：新增 `lib/services/http_remote_control_service.dart`（或 `mqtt_...`）实现 `RemoteControlService`，在 `main.dart` 中把 `serviceFactory` 换成新实现即可，路径/鉴权/TLS 等从传入的 `JetsonConfig` 读取；`AppController`、页面与组件无需修改。真实实现阶段将 `simulationControls` 传 `null`，首页会自动隐藏「Mock 调试」开关。
- **错误脱敏约定**：`AppController` 仅向 UI 展示 `RemoteServiceException.message`；其他底层异常（可能包含内部 URL/令牌/堆栈）统一映射为通用提示（如「连接异常，请检查网络与设备状态」），禁止直接拼接 `$error` 到界面。
- **并发与过期结果**：`AppController` 维护配置代际号与请求序号；`saveConfig` 替换服务/销毁旧服务后，旧请求完成会被丢弃；`dispose` 后不再写状态或调用 `notifyListeners`。`testConnection` 使用临时 service 并在测试后立即 `dispose`，不修改已保存的 `_config` / `_service`。
- 测试中通过 `test/test_helpers.dart` 的 `buildController` 注入确定性 `MockSettings(latency: Duration.zero, failureRate: 0)`，避免偶发失败导致测试不稳定。

### 2. 配置存储位置（`ConfigStore` / `SecretStore`）

- 抽象接口：`lib/config/config_store.dart`、`lib/config/token_store.dart`。
- 当前实现：
  - 非敏感配置（host、port、streamPath、useTls）由 `FileConfigStore` 写入 `getApplicationSupportDirectory()` 下的 `config.json`，采用「临时文件（唯一后缀）+ rename」原子替换；`JetsonConfig.toJson()` 默认**不包含** `authToken`（仅显式 `includeAuthToken: true` 时输出，供内存往返测试等场景使用），`load()` 会先剥离磁盘 JSON 中可能残留的明文 `authToken` 再叠加安全存储结果。
  - `save()` 先写安全存储再替换配置文件：安全存储写入失败时普通配置文件保持不变；配置文件写入失败时清理临时文件并尽量回滚令牌（仅在成功读取过旧令牌时回滚，避免读取异常时误删旧令牌），避免出现「新配置 + 旧令牌」的半更新状态；同一 `FileConfigStore` 实例上的 `save()`/`clear()` 通过 Future 链串行执行，调用方无需额外加锁。
  - 访问令牌由 `SecureSecretStore`（`flutter_secure_storage`，Android Keystore / iOS Keychain / macOS 传统 Keychain）单独保存，key 为 `FileConfigStore.authTokenKey`；不写普通文件、不写 `Directory.systemTemp`。
  - 测试使用 `InMemoryConfigStore` / `InMemorySecretStore`；`FileConfigStore` 的目录与 `SecretStore` 均可注入。
- **安全警示**：严禁将 `authToken` 写回普通文件、缓存目录（如 `Directory.systemTemp`）或日志；不要在 `toString()` / 异常信息中输出令牌（`JetsonConfig.toString()` 与 `CameraStreamInfo.toString()` 均只输出 `hasAuthToken`）。若后续替换 `ConfigStore` / `SecretStore`，必须保持「令牌仅存平台安全存储」的约定。旧版本曾将含令牌的明文 `config.json` 写入 `systemTemp/xiaoyao_mobile/`，正式接入真实鉴权前请确认设备上无旧文件残留。
- 若安全存储暂不可用，`load()` 会降级返回不含令牌的基础配置；`save()` 失败时控制器返回 `false` 并显示脱敏提示「保存配置失败，请检查存储权限后重试」。
- **平台限制**：当前 `FileConfigStore` 依赖 `dart:io`，且 `path_provider` / `flutter_secure_storage` 面向移动/桌面端，**Web 平台暂不支持**；目标平台为 Android/iOS（桌面端用于开发调试）。
- **发布前平台配置（需实机验证）**：
  - Android：`android/app/src/main/AndroidManifest.xml` 已设置 `android:allowBackup="false"`（Android 11 及以下关闭 Auto Backup），并引用 `android/app/src/main/res/xml/data_extraction_rules.xml`，在 Android 12+ 的 `cloud-backup` 与 `device-transfer`（换机传输不受 `allowBackup=false` 限制）中均排除 `flutter_secure_storage` 的 `FlutterSecureStorage.xml` / `FlutterSecureKeyStorage.xml`，避免只备份密文而丢失 Keystore 密钥，导致跨设备恢复/重装后令牌解密失败。
  - macOS：`SecureSecretStore` 对 macOS 配置 `MacOsOptions(usesDataProtectionKeychain: false)`，使用传统 macOS Keychain；两份 `.entitlements` **不添加** `keychain-access-groups` 受限权限，因此默认 ad-hoc 签名（`CODE_SIGN_IDENTITY = "-"`、无 Team）即可本地 `flutter run/build -d macos`，无需 Provisioning Profile。若未来改为 Data Protection Keychain 或 Mac App Store 分发，需在 Xcode 配置 Apple Developer Team 与 Provisioning Profile，并在两份 entitlements 中重新加入 `keychain-access-groups`。
  - 以上平台配置**尚未在真机/签名构建上验证**；接入真实鉴权发版前，需分别在 Android 真机（自动备份/换机恢复行为、dataExtractionRules 生效）与 macOS 构建（沙盒下传统 Keychain 读写、Token 持久化、ad-hoc 签名可启动）上实机验证后再发布。
- 仅保存用户输入的配置；代码中不硬编码生产 IP 或密钥。配置页的默认端口 `8080`、视频流路径提示 `/stream` 仅为表单占位值（路径可留空），待与 Jetson 端确认。

### 3. 摄像头视频流接入点

- `CameraPage`（`lib/pages/camera_page.dart`）已拆分连接中/已连接/已断开三态与占位画面，并带重入保护与请求序号（旧连接响应不会覆盖新结果）；退出页面时调用 `AppController.disconnectCamera()`。
- 视频流地址与鉴权参数来自 `RemoteControlService.connectCamera()` 返回的 `CameraStreamInfo(endpoint, protocol, authToken)`；`endpoint` 由 `JetsonConfig.streamEndpoint` 按 `useTls` 拼接（`http`/`https`），`authToken` 仅用于后续对接，界面不展示明文。
- 后续接入真实播放器（如 `video_player` / `media_kit` / `flutter_webrtc`，按 Jetson 端协议选型）时，在 `connected` 分支渲染播放器组件替换占位容器；鉴权令牌通过请求头或短时票据传递，注意不要明文展示或写入日志。

## 已知限制与安全注意事项

- **IPv6 暂不支持**：`ConfigValidator.validateHost` 仅接受 IPv4 与主机名，包含 `:` 的地址（IPv6 字面量或带端口写法）会被拒绝；如后续需要 IPv6，需改为支持方括号格式并同步调整 `JetsonConfig` 与 `Uri` 拼接。
- **输入边界**：host 拒绝 `0.0.0.0`；视频流路径拒绝 `//`、`..`、反斜杠、`?`/`#`、空白与非可见 ASCII；访问令牌仅允许可见 ASCII（`\x21-\x7E`），避免非法 HTTP Header。
- **明文 HTTP（cleartext）风险**：`JetsonConfig.useTls` 已预留，默认 `false`（Mock 阶段不发真实网络请求）。接入真实服务并访问局域网 Jetson 时：
  - Android 需处理 cleartext 策略（`android:usesCleartextTraffic="true"` 或 `network_security_config.xml` 仅放行局域网目标），或优先启用 HTTPS。
  - iOS 需处理 ATS（`Info.plist` 的 `NSAppTransportSecurity`，如 `NSAllowsLocalNetworking`），或优先启用 HTTPS。
  - 携带 `authToken` 的控制接口与视频流在非受信任网络中禁止明文传输；协议确认后应默认启用 `useTls: true`。
- **令牌明文风险**：当前已使用平台安全存储；在任何重构/降级实现中，都不得将令牌明文写入 `systemTemp`、普通 JSON、SharedPreferences 或日志。

## 待对接协议清单（与 Jetson 端待确认）

- [ ] 通信方式：HTTP REST / WebSocket / MQTT？是否需要云端中转？基路径、TLS 与自签名证书处理？
- [ ] 连通性接口：`testConnection` 对应的 health/ping 路径、方法、响应格式、超时时间、鉴权要求。
- [ ] 控制指令：`唤醒并开始对话 / 停止对话 / 播放提醒 / 播报测试` 各自对应的 endpoint / topic、请求体字段、`params` 载荷（提醒文本/ID 等）、同步返回还是异步 ACK、超时与重试语义、错误码定义。
- [ ] 设备状态：`在线状态 / 当前模式 / 麦克风 / 摄像头 / 扬声器 / 固件版本 / 更新时间` 的字段名与枚举取值（当前 `DeviceMode` 为占位），主动推送（`deviceStatusStream`）还是轮询（建议刷新间隔）。
- [ ] 摄像头视频流：协议（MJPEG / WebRTC / HLS / RTSP 转封装）、URL 路径（当前留空表示未配置，`/stream` 仅占位）、画质/分辨率/帧率、鉴权方式（Bearer Header / 查询参数 token / 短时票据）与令牌获取/刷新流程、`disconnectCamera` 语义。
- [ ] 鉴权与配对：手机端如何获取访问令牌（配网/扫码/固定密钥？）、令牌有效期与撤销、是否需要 HTTPS 证书校验或固定指纹。
- [ ] 网络发现：是否支持局域网自动发现 Jetson 地址，还是仅手动输入宿主 IP/主机名？
- [ ] 用药提醒（后续规划）：提醒指令参数、提醒列表/状态查询接口、与 `iot-smart-medicine-box` 的联动边界。
- [ ] 协议字段确认后，同步更新 `lib/domain/` 模型（`jetson_config.dart` / `device_status.dart` / `camera_stream_info.dart`）与 `mobile/CLAUDE.md`。

## 归属与约定

- 本目录归「手机端开发」负责，**仅允许修改 `mobile/` 下的文件**；根目录 `CLAUDE.md`、`README.md`、`.gitignore`、`companion/`、`tests/`、`requirements.txt` 等不改动。根 `.gitignore` 的 `models/` 规则不可修改，手机端模型目录固定使用 `lib/domain/`。
- Jetson 端 `companion/` 等代码只读，用于协议对接参考。
- 所有改动走独立分支 + PR，由主人合并；不要直接 push `main`，不要 force push。
- 密钥与生产 IP 不入库，统一通过本地配置/环境变量注入。
- 不提交构建产物，遵守 `mobile/.gitignore`。
