# 小遥手机端（xiaoyao_mobile）

## 项目定位

`xiaoyao-companion` 陪伴机器人「小遥」的手机端 Flutter APP，用于**远程控制**（查看设备状态、触发唤醒/对话/提醒/播报）与**摄像头监控**。当前为第一阶段 MVP：UI 与交互已跑通，数据与服务层全部为可替换的 Mock 实现，不依赖真实 Jetson 设备与后端协议。

## 当前目录结构

Flutter 3.50.4 / Dart 3.14.4（`sdk: ^3.14.4`），由 `flutter create --project-name xiaoyao_mobile --org com.xiaoyao mobile` 生成：

```text
mobile/
├── CLAUDE.md                     # 本文件（手机端开发约定）
├── README.md                     # Flutter 默认说明
├── analysis_options.yaml         # 启用 package:flutter_lints/flutter.yaml
├── pubspec.yaml                  # 依赖与项目元信息（本阶段未新增第三方依赖）
├── pubspec.lock                  # 锁定版本（应用项目，需提交）
├── .gitignore                    # 构建产物与 IDE 配置忽略规则
├── .metadata                     # flutter create 元数据
├── lib/
│   ├── main.dart                 # 入口：装配 AppController（FileConfigStore + Mock 服务工厂）与 XiaoyaoApp
│   ├── models/
│   │   ├── jetson_config.dart    # 连接配置模型（host/port/streamPath/authToken），JSON 序列化与 streamEndpoint
│   │   ├── connection_status.dart# 连接状态枚举（离线/连接中/在线）与 ConnectionResult
│   │   ├── device_status.dart    # 设备状态快照与 DeviceMode（待机/监听中/对话中/提醒播报中）
│   │   ├── remote_command.dart   # 远程指令枚举（唤醒并开始对话/停止对话/播放提醒/播报测试）与 CommandResult
│   │   └── camera_stream_info.dart # 摄像头状态枚举与视频流信息占位（endpoint/protocol/authToken）
│   ├── config/
│   │   ├── config_validator.dart # 输入校验：host（IPv4/主机名）、端口 1-65535、视频流路径、令牌
│   │   └── config_store.dart     # 配置存储抽象 ConfigStore + InMemoryConfigStore + FileConfigStore
│   ├── services/
│   │   ├── remote_control_service.dart      # RemoteControlService 抽象、工厂类型与 RemoteServiceException
│   │   └── mock_remote_control_service.dart # Mock 实现与 MockSettings（延迟、偶发失败率、强制失败开关）
│   ├── state/
│   │   └── app_controller.dart   # AppController（ChangeNotifier）：配置/连接状态/设备状态/指令/摄像头入口
│   ├── theme/
│   │   └── app_theme.dart        # Material 3 主题（青绿色种子色）
│   ├── pages/
│   │   ├── home_page.dart        # 首页：连接状态卡片、设备状态卡片、远程控制面板、摄像头入口、Mock 调试
│   │   ├── connection_page.dart  # 连接配置页：表单校验、测试连接、保存配置
│   │   └── camera_page.dart      # 摄像头监控页：连接中/已连接/已断开、Mock 画面占位、视频流参数展示、退出
│   └── widgets/
│       ├── connection_summary_card.dart # 首页连接状态卡片
│       ├── connection_status_badge.dart # 在线/连接中/离线徽标
│       ├── device_status_card.dart      # 设备状态卡片（可刷新）
│       ├── remote_control_panel.dart    # 远程控制面板（加载/成功/失败反馈）
│       ├── camera_entry_card.dart       # 摄像头监控入口卡片
│       └── mock_debug_card.dart         # Mock 强制失败开关（仅 Mock 阶段显示）
├── test/
│   ├── test_helpers.dart              # 测试用确定性 Mock 装配与 pump 辅助
│   ├── config_validator_test.dart     # 配置校验单元测试
│   ├── config_store_test.dart         # 配置模型与本地存储（内存/文件）测试
│   ├── mock_remote_control_service_test.dart # Mock 服务行为测试（成功/失败/偶发失败开关）
│   ├── app_controller_test.dart       # 状态控制器单元测试
│   └── widget_test.dart               # 页面渲染、表单校验、按钮反馈、导航等 widget 测试
├── android/                  # Android 平台工程
├── ios/                      # iOS 平台工程
├── linux/                    # Linux 桌面平台工程
├── macos/                    # macOS 桌面平台工程
├── web/                      # Web 平台工程
└── windows/                  # Windows 桌面平台工程
```

## 功能清单（第一阶段 MVP）

1. **连接/首页**：配置 Jetson 地址（IPv4 或主机名）、端口（1-65535）、视频流路径、访问令牌（可选），本地保存；首页显示在线/连接中/离线状态，支持「测试连接」。
2. **远程控制面板**：唤醒并开始对话、停止对话、播放提醒、播报测试四个占位按钮，点击后显示按钮加载态、执行中提示与 SnackBar 成功/失败反馈。
3. **摄像头监控页**：从首页进入/退出；显示连接中/已连接/已断开与 Mock 画面占位；展示由本地配置拼接的视频流地址，鉴权令牌仅显示「已配置（已隐藏）」，不展示明文。
4. **设备状态卡片**：在线状态、当前模式、麦克风/摄像头/扬声器、固件版本、更新时间（Mock 数据，可刷新或下拉刷新）。
5. **Mock 调试**：首页底部开关可强制连接、指令、摄像头与状态刷新失败；`MockSettings.failureRate` 默认 0.15 模拟偶发失败。
6. **中文 Material 3 界面**，手机竖屏友好；页面/组件/服务/模型/配置分层清晰。

## 技术栈与依赖

- **框架**：Flutter 3.50.4（stable）/ Dart 3.14.4。
- **依赖**：未新增第三方依赖——`flutter` SDK、`material_ui`（当前 Flutter 模板的 Material 组件包，统一从 `package:material_ui/material_ui.dart` 导入）、`cupertino_icons`；开发依赖 `flutter_test`、`flutter_lints: ^6.0.0`。
- **状态管理**：Flutter 内置 `ChangeNotifier`（`AppController`）+ `ListenableBuilder`，未引入 provider/riverpod/bloc。
- **Lint**：`analysis_options.yaml` 中 `include: package:flutter_lints/flutter.yaml`，排除各平台目录；要求 `flutter analyze` 0 issue。

## 运行方式

需先安装 Flutter SDK（本机已验证可用，路径 `C:\Users\ASUS\dev\flutter`，可把其 `bin` 加入 PATH 或直接用 `flutter.bat`）：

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
  - `testConnection(JetsonConfig config)` → `ConnectionResult`
  - `executeCommand(RemoteCommand command)` → `CommandResult`
  - `fetchDeviceStatus()` → `DeviceStatus`
  - `connectCamera()` → `CameraStreamInfo`
  - `dispose()`
- 工厂类型：`typedef RemoteControlServiceFactory = RemoteControlService Function(JetsonConfig config);`
- 装配位置：`lib/main.dart` 中创建 `AppController` 时注入工厂：
  ```dart
  final controller = AppController(
    configStore: FileConfigStore(),
    serviceFactory: (config) =>
        MockRemoteControlService(config: config, settings: mockSettings),
    mockSettings: mockSettings,
  );
  ```
- **接入真实实现**：新增 `lib/services/http_remote_control_service.dart`（或 `mqtt_...`）实现 `RemoteControlService`，在 `main.dart` 中把 `serviceFactory` 换成新实现即可，路径/鉴权等从传入的 `JetsonConfig` 读取；`AppController`、页面与组件无需修改。真实实现阶段可将 `mockSettings` 传 `null`，首页会自动隐藏「Mock 调试」开关。
- 测试中通过 `test/test_helpers.dart` 的 `buildController` 注入确定性 `MockSettings(latency: Duration.zero, failureRate: 0)`，避免偶发失败导致测试不稳定。

### 2. 配置存储位置（`ConfigStore`）

- 抽象接口：`lib/config/config_store.dart`。
- 当前实现：`FileConfigStore`（基于 `dart:io`，不引入额外插件），默认写入 `${Directory.systemTemp.path}/xiaoyao_mobile/config.json`。在 Android 上 `Directory.systemTemp` 通常是应用缓存目录，系统清理缓存后配置可能丢失；若需更可靠的持久化，可替换为 `shared_preferences` / 应用文档目录 / 安全存储（实现 `ConfigStore` 即可，测试继续使用 `InMemoryConfigStore`）。
- 仅保存用户输入的 host、port、streamPath、authToken；代码中不硬编码生产 IP 或密钥。配置页的默认端口 `8080`、默认路径 `/stream` 仅为表单占位值，待与 Jetson 端确认。

### 3. 摄像头视频流接入点

- `CameraPage`（`lib/pages/camera_page.dart`）已拆分连接中/已连接/已断开三态与占位画面；视频流地址与鉴权参数来自 `RemoteControlService.connectCamera()` 返回的 `CameraStreamInfo(endpoint, protocol, authToken)`（Mock 中由 `JetsonConfig.streamEndpoint` 与 `authToken` 构造）。
- 后续接入真实播放器（如 `video_player` / `media_kit` / `flutter_webrtc`，按 Jetson 端协议选型）时，在 `connected` 分支渲染播放器组件替换占位容器；鉴权令牌通过请求头或短时票据传递，注意不要明文展示或写入日志。

## 待对接协议清单（与 Jetson 端待确认）

- [ ] 通信方式：HTTP REST / WebSocket / MQTT？是否需要云端中转？基路径、TLS 与自签名证书处理？
- [ ] 连通性接口：`testConnection` 对应的 health/ping 路径、方法、响应格式、超时时间、鉴权要求。
- [ ] 控制指令：`唤醒并开始对话 / 停止对话 / 播放提醒 / 播报测试` 各自对应的 endpoint / topic、请求体字段、同步返回还是异步 ACK、超时与重试语义、错误码定义。
- [ ] 设备状态：`在线状态 / 当前模式 / 麦克风 / 摄像头 / 扬声器 / 固件版本 / 更新时间` 的字段名与枚举取值（当前 `DeviceMode` 为占位），主动推送还是轮询（建议刷新间隔）。
- [ ] 摄像头视频流：协议（MJPEG / WebRTC / HLS / RTSP 转封装）、URL 路径（当前默认 `/stream` 仅占位）、画质/分辨率/帧率、鉴权方式（Bearer Header / 查询参数 token / 短时票据）与令牌获取/刷新流程。
- [ ] 鉴权与配对：手机端如何获取访问令牌（配网/扫码/固定密钥？）、令牌有效期与撤销、是否需要 HTTPS 证书校验或固定指纹。
- [ ] 网络发现：是否支持局域网自动发现 Jetson 地址，还是仅手动输入宿主 IP/主机名？
- [ ] 用药提醒（后续规划）：提醒指令参数、提醒列表/状态查询接口、与 `iot-smart-medicine-box` 的联动边界。
- [ ] 协议字段确认后，同步更新 `lib/models/` 模型（`jetson_config.dart` / `device_status.dart` / `camera_stream_info.dart`）与 `mobile/CLAUDE.md`。

## 归属与约定

- 本目录归「手机端开发」负责，**仅允许修改 `mobile/` 下的文件**；根目录 `CLAUDE.md`、`README.md`、`.gitignore`、`companion/`、`tests/`、`requirements.txt` 等不改动。
- Jetson 端 `companion/` 等代码只读，用于协议对接参考。
- 所有改动走独立分支 + PR，由主人合并；不要直接 push `main`，不要 force push。
- 密钥与生产 IP 不入库，统一通过本地配置/环境变量注入。
- 不提交构建产物，遵守 `mobile/.gitignore`。
