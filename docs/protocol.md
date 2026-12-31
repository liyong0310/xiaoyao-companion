# 跨端通信协议 v1.0（Jetson ↔ 手机端）

> 本文档定义陪伴机器人「小药」Jetson 端远程控制服务与手机端 App 之间的最小通信契约。
> 当前版本：**v1.0**；API 基路径：`/api/v1`。

## 1. 总体

- **通信方式**：局域网内 HTTP REST，请求与响应均为 UTF-8 JSON；不经云端中转。
- **服务端**：Jetson 端 `companion/remote.py`（基于标准库 `ThreadingHTTPServer`），随主程序常驻。
- **基路径**：`/api/v1`。
- **默认端口**：`8080`（可通过 `XIAOYAO_REMOTE_PORT` 覆盖）。
- **默认监听地址**：`0.0.0.0`（可通过 `XIAOYAO_REMOTE_HOST` 覆盖）。
- **启动约束**：端口绑定失败或 token 未配置时，远程服务不启动，机器人主程序照常运行（记录清晰日志，不打印 token）。
- **状态推送**：一期采用轮询方式，客户端在线时约每 5 秒请求一次 `GET /api/v1/status`。响应带 `Cache-Control: no-store`。
- **状态快照**：`/status` 必须为纯内存快照，每次请求不得启动子进程（例如不得执行 `arecord -l` 等探测命令）。
- **线程模型**：HTTP 线程只负责鉴权、参数校验、命令入队与状态读取；主循环是唯一的命令消费者，使用 `queue.Queue(maxsize=1)`，通过 `wait_for_wake(timeout=0.2)` 轮询队列；`SpeechRecognizer.listen` 支持 `stop_event` 取消，`Speaker._play` 为可取消 `Popen`。HTTP 层不 import `wake.py` / `asr.py` / `tts.py`，只依赖注入接口，便于离线单测。
- **编码与时间**：响应 `Content-Type: application/json; charset=utf-8`；时间一律使用 ISO-8601 UTC 格式（如 `2026-12-31T09:00:00Z`）；响应显式设置 `Content-Length`，协议版本保持默认 HTTP/1.0。
- **版本说明**：API 版本为 `/api/v1`；`version` 为服务版本号；一期 `firmwareVersion` 与 `/health` 返回的 `version` 同源。
- **后续规划**：WebSocket / MQTT 等推送方式留待二期评估与实现。

## 2. 鉴权

- 全部 `/api/v1/*` 接口（**包含 `/health`**）均要求请求头 `Authorization: Bearer <token>`；服务端先鉴权再路由。
- Token 由 Jetson 端环境变量 `XIAOYAO_REMOTE_TOKEN` 提供（不入库、不写入文档）；为空或纯空白时远程服务不启动。
- 两端统一处理：手机端保存前 trim 首尾空白，Jetson 读取后同样 trim；按原样区分大小写比较，并使用常量时间比较（`hmac.compare_digest`）。建议 token 长度 ≥ 16 字符（过短仅告警）。
- 未携带或错误 → 返回 `401`（不回显 token 细节）。
- Token 不写入日志、不放入 URL、不进入错误消息；MJPEG 等流式接口同样只从请求头读取，禁止通过查询参数传递 token。`log_message` 自定义实现，仅记录方法 + 路径（不含 query）+ 状态码 + 耗时。
- **不加 CORS 头**（禁止 `Access-Control-Allow-Origin: *`）。
- 手机端明文 HTTP 放行仅限局域网目标（Android `network_security_config.xml` / iOS ATS `NSAllowsLocalNetworking`）；Jetson 端启动日志提示「明文 HTTP，仅限可信局域网」。

## 3. 统一响应与错误体

所有非 2xx 响应均返回统一 JSON（不使用 HTML 错误页）：

```json
{
  "success": false,
  "message": "<用户可读>",
  "error": {
    "code": "<code>",
    "message": "<用户可读>"
  }
}
```

### 3.1 错误码

| HTTP 状态码 | `error.code` | 含义 |
|---|---|---|
| 401 | `unauthorized` | 缺少或错误的鉴权 token |
| 400 | `invalid_request` | 请求体非法（JSON 解析失败、`command` 缺失、`params` 非对象、参数校验失败等） |
| 404 | `not_found` | 路径不存在 |
| 405 | `method_not_allowed` | 请求方法不支持 |
| 409 | `busy` | 当前状态不允许或队列已有在途命令 |
| 413 | `payload_too_large` | 请求体超过上限 |
| 503 | `unavailable` | 能力不可用（如无可用 speaker、摄像头未接入） |
| 500 | `internal` | 服务端内部错误 |

### 3.2 请求体限制与校验

- 请求体上限 **16KB**，超过返回 `413`（`payload_too_large`）。
- JSON 解析失败 / `command` 缺失 / `params` 非对象 → `400`（`invalid_request`）。

### 3.3 手机端约定

- 2xx 响应使用 `success` / `message` 字段。
- 4xx / 5xx 响应解析 `error.message` 作为 `RemoteServiceException.message`（不暴露底层 `$error`）。

## 4. 接口

### 4.1 `GET /api/v1/health`（需 Bearer）

用于连通性与令牌校验。

- 成功响应 `200`：

```json
{"status":"ok","version":"0.1.0","uptimeSeconds":123}
```

- 手机端约定：超时 3 秒；2xx 视为在线；`401` 视为「在线但令牌错误」；其余状态码或超时视为离线。
- 响应带 `Cache-Control: no-store`。

### 4.2 `GET /api/v1/status`（需 Bearer）

获取设备状态快照。

- 成功响应 `200`：

```json
{
  "online": true,
  "mode": "idle",
  "microphoneReady": true,
  "cameraReady": false,
  "speakerReady": true,
  "firmwareVersion": "0.1.0",
  "updatedAt": "2026-12-31T09:00:00Z"
}
```

- 字段说明：

| 字段 | 类型 | 说明 |
|---|---|---|
| `online` | boolean | 服务进程存活且处于运行态即为 `true` |
| `mode` | string | 当前模式，枚举：`idle`（`--wake` 待机）、`listening`（`--mic` 常驻监听）、`chatting`（对话中，含等待用户说话）、`reminder`（`play_reminder` / `test_announcement` 播报期间，播报结束后回落到播放前状态） |
| `microphoneReady` | boolean | `recognizer.available()`（以及可用时 `model_ready()`） |
| `cameraReady` | boolean | 一期固定为 `false` |
| `speakerReady` | boolean | `speaker is not None and speaker.available()` |
| `firmwareVersion` | string | 固件/服务版本，一期与 `/health` 的 `version` 同源 |
| `updatedAt` | string | 请求时刻的 UTC 时间（ISO-8601） |
| `uptimeSeconds` | number | 基于 monotonic 时钟的启动时长 |

- 响应带 `Cache-Control: no-store`。

### 4.3 `POST /api/v1/commands`

向机器人下发控制命令。请求头需 `Content-Type: application/json`。

#### 请求体

```json
{"command": "<cmd>", "params": {...}}
```

`params` 可省略，默认为 `{}`。

#### 命令语义

| `command` | 语义 |
|---|---|
| `wake_conversation` | 等价一次唤醒：`--wake` 待机时进入对话（先清理唤醒事件）；`chatting` 时幂等返回 200「已在对话中」，不重置会话/历史；`--mic` 下返回 200「已在监听」 |
| `stop_conversation` | 停止当前对话/播报并回到 `idle`：`chatting` 时取消 `listen`/播放，目标延迟 ≤ 1 秒；静默退出不播报告别语；无对话/无播报时返回 200 幂等 |
| `play_reminder` | `params.text` 必填，trim 后 1~200 字符（空白或超限返回 400）；`params.reminderId` 可选，字符串且 ≤ 64 字符（透传/日志）；`--no-voice` 或无可用 speaker 时返回 503 `unavailable` |
| `test_announcement` | 播放固定测试话术，忽略未知参数；无可用 speaker 时返回 503 `unavailable` |

#### 响应

- 成功 `200`：

```json
{"success": true, "message": "已开始"}
```

- 失败：使用第 3 节统一错误体。

#### 客户端约定

- 手机端单条指令超时 5 秒。
- 两端都不自动重试。

#### 忙碌矩阵

| 当前 mode | `wake_conversation` | `stop_conversation` | `play_reminder` | `test_announcement` |
|---|---|---|---|---|
| `idle`（`--wake` 待机） | 入队触发对话，200 | 200 幂等 | 入队播放，200 | 入队播放，200 |
| `listening`（`--mic`） | 200 幂等（已在监听） | 200 幂等 | 409 `busy` | 409 `busy` |
| `chatting` | 200 幂等（不重置会话） | 请求停止，200 | 409 `busy` | 409 `busy` |
| `reminder`（播报中） | 409 `busy`（先 stop 再唤醒） | 停止当前播报，200 | 409 `busy` | 409 `busy` |

#### 命令队列

- 队列容量 `maxsize=1`：存在尚未被消费的在途命令时，新命令返回 `409 busy`。

### 4.4 摄像头

#### 一期：无摄像头模式

- `/status` 中 `cameraReady=false`。
- `GET /api/v1/camera/stream`（需 Bearer）直接返回 `503` JSON，不挂空流：

```json
{
  "success": false,
  "message": "摄像头未接入",
  "error": {
    "code": "unavailable",
    "message": "摄像头未接入"
  }
}
```

- 手机端 `connectCamera` 遇到 503 → 显示「摄像头不可用」；`streamPath` 默认值为 `/api/v1/camera/stream`（本地配置留空时使用该默认值）。

#### 二期：MJPEG 计划（待硬件实测后确定）

- 预留环境变量 `XIAOYAO_CAMERA_DEVICE` 供二期使用。
- 计划采用 MJPEG 流：`multipart/x-mixed-replace; boundary=frame`，单客户端，第二个连接返回 `409 busy`，分辨率 640×480，帧率 5~10fps。
- 依赖（如 `v4l2-ctl` / `ffmpeg` / `opencv` 等）待硬件实测确认后再定，确认前不写入 `requirements.txt`。

## 5. 环境变量

| 环境变量 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `XIAOYAO_REMOTE_TOKEN` | 是 | 无 | 远程服务 Bearer token；未配置（为空或纯空白）时远程服务不启动；不写入仓库或文档 |
| `XIAOYAO_REMOTE_PORT` | 否 | `8080` | 远程服务监听端口 |
| `XIAOYAO_REMOTE_HOST` | 否 | `0.0.0.0` | 远程服务监听地址 |
| `XIAOYAO_CAMERA_DEVICE` | 否 | 无 | 二期摄像头设备预留（一期不使用） |

## 6. 安全提示

- 本协议基于明文 HTTP，**仅限可信局域网内使用**；不要在公网暴露远程服务端口。
- 请使用足够随机的长 token（建议 ≥ 16 字符），并避免在 URL、日志、错误消息中出现 token。
