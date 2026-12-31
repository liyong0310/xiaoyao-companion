# 跨端通信协议 v1.1（Jetson ↔ 手机端）

> 本文档定义陪伴机器人「小药」Jetson 端远程控制服务与手机端 App 之间的最小通信契约。
> **契约先行，实现见 `companion/remote.py`**。
> 当前文档版本：**v1.1**（吸收 PR #5 审核意见的澄清修订，不改变已确认的忙碌矩阵）；API 基路径：`/api/v1`。

## 1. 总体

- **通信方式**：局域网内 HTTP REST，请求与响应均为 UTF-8 JSON；不经云端中转。
- **服务端**：Jetson 端 `companion/remote.py`，随主程序常驻，仅使用标准库，不引入新依赖。
- **基路径**：`/api/v1`。
- **默认端口**：`8080`（可通过 `XIAOYAO_REMOTE_PORT` 覆盖）。
- **默认监听地址**：`0.0.0.0`（可通过 `XIAOYAO_REMOTE_HOST` 覆盖）。
- **启动约束**：端口绑定失败或 token 未配置时，远程服务不启动，机器人主程序照常运行（记录清晰日志，不打印 token）。
- **状态推送**：一期采用轮询方式，客户端在线时约每 5 秒请求一次 `GET /api/v1/status`。响应带 `Cache-Control: no-store`。
- **状态快照**：`/status` 必须为纯内存快照，每次请求不得启动子进程（例如不得执行 `arecord -l` 等探测命令）。
- **命令消费**：命令由 HTTP 层鉴权/校验后交给主程序消费；命令队列容量为 1（`maxsize=1`），`stop_conversation` 走独立停止信号旁路（详见 4.3 节）。
- **编码与时间**：响应 `Content-Type: application/json; charset=utf-8`；时间一律使用 ISO-8601 UTC 格式（如 `2026-12-31T09:00:00Z`）；响应显式设置 `Content-Length`。
- **版本说明**：API 版本为 `/api/v1`；`version` 为服务版本号；一期 `firmwareVersion` 与 `/health` 返回的 `version` 同源。
- **后续规划**：WebSocket / MQTT 等推送方式留待二期评估与实现。

## 2. 鉴权

- 全部 `/api/v1/*` 接口（**包含 `/health`**）均要求请求头 `Authorization: Bearer <token>`。
- **先鉴权再路由**：未携带或错误的 token 一律返回 `401`，即使访问的是不存在的路径或方法（不暴露路由存在性）。
- Token 由 Jetson 端环境变量 `XIAOYAO_REMOTE_TOKEN` 提供（不入库、不写入文档）；为空或纯空白时远程服务不启动。
- 两端统一处理：手机端保存前 trim 首尾空白，Jetson 读取后同样 trim；按原样区分大小写比较，并使用常量时间比较（`hmac.compare_digest`）。建议 token 长度 ≥ 16 字符（过短仅告警，不阻止启动）。
- 未携带或错误 → 返回 `401`（响应带 `WWW-Authenticate: Bearer`，不回显 token 细节）。建议对连续 401 做简单的限流或告警日志（非强制）。
- Token 不写入日志、不放入 URL、不进入错误消息；MJPEG 等流式接口同样只从请求头读取，禁止通过查询参数传递 token。访问日志仅记录方法 + 路径（不含 query）+ 状态码 + 耗时。
- **不加 CORS 头**（禁止 `Access-Control-Allow-Origin: *`）。
- **手机端明文放行说明**：
  - Android：`network_security_config.xml` 不支持按 IP/CIDR 段做白名单，只能按域名白名单或全局允许明文放行（`cleartextTrafficPermitted`），本地调试可使用受限配置或全局放行。
  - iOS：ATS 的 `NSAllowsLocalNetworking` 可放行局域网内明文 HTTP。
  - 以上明文放行仅用于可信局域网调试；**生产环境需使用 TLS**。
- Jetson 端启动日志提示「明文 HTTP，仅限可信局域网」。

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

### 3.1 错误码与约定响应头

| HTTP 状态码 | `error.code` | 含义 |
|---|---|---|
| 401 | `unauthorized` | 缺少或错误的鉴权 token；响应带 `WWW-Authenticate: Bearer` |
| 400 | `invalid_request` | 请求非法（`Content-Type` 非 `application/json`、缺少/非法 `Content-Length`、JSON 解析失败、`command` 缺失、`params` 非对象、参数校验失败等） |
| 404 | `not_found` | 路径不存在 |
| 405 | `method_not_allowed` | 请求方法不支持；响应带 `Allow` 头 |
| 409 | `busy` | 当前状态不允许或队列已有在途命令 |
| 413 | `payload_too_large` | 请求体超过上限 |
| 503 | `unavailable` | 能力不可用（如无可用 speaker、摄像头未接入） |
| 500 | `internal` | 服务端内部错误 |

### 3.2 请求校验约定

- 请求体上限 **16KB**，超过返回 `413`（`payload_too_large`）。
- 对 `POST /api/v1/commands`：`Content-Type` 不是 `application/json`（如 `text/plain`、缺失等）→ 统一返回 `400 invalid_request`（**不使用 415**）。
- 缺少 `Content-Length` 或其值非法 → `400 invalid_request`。
- JSON 解析失败 / `command` 缺失 / `params` 非对象 → `400 invalid_request`。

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
  "updatedAt": "2026-12-31T09:00:00Z",
  "uptimeSeconds": 123
}
```

- 字段说明：

| 字段 | 类型 | 说明 |
|---|---|---|
| `online` | boolean | 服务进程存活且处于运行态即为 `true` |
| `mode` | string | 当前模式，枚举：`idle`（`--wake` 待机）、`listening`（`--mic` 常驻监听）、`chatting`（对话中，含等待用户说话）、`reminder`（`play_reminder` / `test_announcement` 播报期间，播报结束后回落到播放前状态） |
| `microphoneReady` | boolean | 麦克风识别能力是否可用 |
| `cameraReady` | boolean | 一期固定为 `false` |
| `speakerReady` | boolean | 语音播报能力是否可用 |
| `firmwareVersion` | string | 固件/服务版本，一期与 `/health` 的 `version` 同源 |
| `updatedAt` | string | 请求时刻的 UTC 时间（ISO-8601） |
| `uptimeSeconds` | number | 基于 monotonic 时钟的启动时长 |

- 响应带 `Cache-Control: no-store`。

### 4.3 `POST /api/v1/commands`

向机器人下发控制命令。请求头需 `Content-Type: application/json`（否则 400，见 3.2 节）。

#### 请求体

```json
{"command": "<cmd>", "params": {...}}
```

`params` 可省略，默认为 `{}`。

#### 命令语义

| `command` | 语义 |
|---|---|
| `wake_conversation` | 等价一次唤醒：`--wake` 待机时进入对话（先清理唤醒事件）；`chatting` 时幂等返回 200「已在对话中」，不重置会话/历史；`--mic` 下返回 200「已在监听」 |
| `stop_conversation` | 停止当前对话/播报并回到 `idle`：`chatting` 时取消监听/播放，目标延迟 ≤ 1 秒；静默退出不播报告别语；无对话/无播报时返回 200 幂等 |
| `play_reminder` | `params.text` 必填，trim 后 1~200 字符（空白或超限返回 400）；`params.reminderId` 可选，字符串且 ≤ 64 字符（透传/日志）；`--no-voice` 或无可用 speaker 时返回 503 `unavailable` |
| `test_announcement` | 播放固定测试话术，忽略未知参数；无可用 speaker 时返回 503 `unavailable` |

#### 200 响应语义

- 成功 `200`：

```json
{"success": true, "message": "已开始"}
```

- **`200` 表示「已受理」**：即命令已被服务端接受（需要执行的命令已入队，`stop_conversation` 为已请求停止），**不代表播报/对话已经完成**。
- 设备状态以后续 `GET /api/v1/status` 为准；由于状态轮询间隔约 5 秒，指令后短时间内 `/status` 可能仍显示旧的 `mode`，属于正常现象。
- 手机端单条指令超时 5 秒只约束 **HTTP 受理** 的等待时间，与播报/对话时长无关。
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

#### 命令队列与 `stop_conversation` 旁路

- 命令队列容量为 `maxsize=1`：当队列中存在尚未被消费的在途命令时，新的**入队类命令**（`wake_conversation`、`play_reminder`、`test_announcement`）返回 `409 busy`。
- **`stop_conversation` 不走命令队列**：它通过独立的 `stop_event` 旁路直接通知主循环停止，不占用队列槽位，也不受 `maxsize=1` 限制。因此在 `chatting` / `reminder` 模式下即使队列已有在途命令，`stop_conversation` 仍按忙碌矩阵返回 200。
- 上述矩阵同时决定各 mode 的允许/拒绝结果；即使队列空闲，`listening`、`chatting`、`reminder` 下的 `play_reminder` / `test_announcement` 等仍按矩阵返回 `409 busy`。

#### `--mic`（`listening`）模式限制

- **一期 `--mic` 模式不支持提醒/测试播报**：`play_reminder` 与 `test_announcement` 在 `listening` 模式下一律返回 `409 busy`（见忙碌矩阵）。
- 这是已确认的一期行为，不会在后续以修改矩阵的方式放开；后续是否支持（例如打断监听、播报后恢复监听）留待后续版本另行确定。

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
