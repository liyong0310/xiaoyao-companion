# 小遥手机端（xiaoyao_mobile）

## 项目定位

`xiaoyao-companion` 陪伴机器人「小遥」的手机端 Flutter APP，用于**远程控制**（如查看状态、触发功能）与**摄像头监控**。当前仅为 Flutter 标准骨架 + 占位首页，功能尚未实现。

## 当前目录结构

由 `flutter create --project-name xiaoyao_mobile --org com.xiaoyao mobile` 生成（Flutter 3.50.4 / Dart 3.14.4），已整理 `lib/main.dart` 为占位首页：

```text
mobile/
├── CLAUDE.md                 # 本文件（手机端开发约定）
├── README.md                 # Flutter 默认说明
├── analysis_options.yaml     # 启用 package:flutter_lints/flutter.yaml
├── pubspec.yaml              # 依赖与项目元信息
├── pubspec.lock              # 锁定版本（应用项目，需提交）
├── .gitignore                # 构建产物与 IDE 配置忽略规则
├── .metadata                 # flutter create 元数据
├── lib/
│   └── main.dart             # 入口：XiaoyaoApp + HomePage 占位首页
├── test/
│   └── widget_test.dart      # 占位首页 widget 测试
├── android/                  # Android 平台工程
├── ios/                      # iOS 平台工程
├── linux/                    # Linux 桌面平台工程
├── macos/                    # macOS 桌面平台工程
├── web/                      # Web 平台工程
└── windows/                  # Windows 桌面平台工程
```

## 技术栈

- **框架**：Flutter 3.50.4（stable）/ Dart 3.14.4，pubspec 环境约束 `sdk: ^3.14.4`。
- **依赖**：仅模板默认项 —— `flutter` SDK、`material_ui`（当前模板的 Material 组件包）、`cupertino_icons`；开发依赖 `flutter_test`、`flutter_lints: ^6.0.0`。**未引入**第三方状态管理库（如 provider/riverpod/bloc），默认使用 Flutter 内置 `StatefulWidget` / `setState`，后续按需引入。
- **Lint**：`analysis_options.yaml` 中 `include: package:flutter_lints/flutter.yaml`，并排除各平台目录。
- **网络/协议对接**：尚未实现；Jetson 端的通信协议以仓库根目录 `companion/` 下现有代码为准（只读参考，勿修改）。

## 运行方式

需先安装 Flutter SDK（本机已验证可用，路径 `C:\Users\ASUS\dev\flutter`）：

```bash
cd mobile
flutter pub get           # 拉取依赖
flutter run               # 运行到连接的设备/模拟器
flutter test              # 运行单元/widget 测试
flutter analyze           # 静态检查
flutter build apk         # 构建 Android APK（release 需签名配置）
```

> 与 Jetson 端联调：手机端预计通过局域网访问 Jetson 上的服务（远程控制 / 摄像头流），具体地址、端口与鉴权方式待与 Jetson 端协议确定后在此补充，禁止在代码中硬编码生产 IP 与密钥。

## 归属与约定

- 本目录归「手机端开发」负责，**仅允许修改 `mobile/` 下的文件**；根目录 `CLAUDE.md`、`README.md`、`.gitignore`、`companion/`、`tests/`、`requirements.txt` 等不改动。
- Jetson 端 `companion/` 等代码只读，用于协议对接参考。
- 所有改动走独立分支 + PR，由主人合并；不要直接 push `main`，不要 force push。
- 密钥与生产 IP 不入库，统一通过本地配置/环境变量注入。
