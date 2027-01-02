# 跨端通信协议 v1.3（Jetson ↔ 手机端）

> 本文档定义陪伴机器人「小药」Jetson 端远程控制服务与手机端 App 之间的最小通信契约。
> **契约先行，实现见 `companion/remote.py`**。
> 当前文档版本：**v1.3**（新增 `shutdown_device` 远程关机命令与 `403 forbidden` 错误码；v1.2 及之前端点、字段、错误码、鉴权、忙碌矩阵与摄像头行为保持不变）；API 基路径：`/api/v1`。

## 1. 总体

- **通信方式**：局域网内 HTTP REST，请求与响应均为 UTF-8 JSON；不经云端中转。
- **服务端**：Jetson 端 `companion/remote.py`，随主程序常驻，仅使用标准库，不引入新依赖。
- **基路径**：`/api/v1`。
- **默认端口**：`8080`（可通过 `XIAOYAO_REMOTE_PORT` 覆盖）。
- **默认监听地址**：`0.0.0.0`（可通过 `XIAOYAO_REMOTE_HOST` 覆盖）。
- **启动约束**：端口绑定失败或 token 未配置时，远程服务不启动，机器人主程序照常运行（记录清晰日志，不打印 token）。
- **状态推送**：一期采用轮询方式，客户端在线时约每 5 秒请求一次 `GET /api/v1/status`。响应带 `Cache-Control: no-store`。
- **状态快照**：`/status` 必须为纯内存快照，每次请求不得启动子进程（例如不得执行 `arecord -l` 等探测命令）。
- **命令消费**：命令由 HTTP 层鉴权/校验后交给主程序消费；命令队列容量为 1（`maxsize=1`），`stop_conversation` 走独立停止信号旁路，`shutdown_device` 走独立关机状态位 + 定时调度旁路（两者均不进入命令队列，详见 4.3 节）。
- **编码与时间**：响应 `Content-Type: application/json; charset=utf-8`；时间一律使用 ISO-8601 UTC 格式（如 `2026-12-31T09:00:00Z`）；响应显式设置 `Content-Length`。
- **版本说明**：API 版本为 `/api/v1`；`version` 为服务版本号；一期 `firmwareVersion` 与 `/health` 返回的 `version` 同源。
- **后续规划**：WebSocket / MQTT 等推送方式留待二期评估与实现。
- **药盒协议**：药盒 ESP32 ↔ Jetson 的局域网 MQTT 协议见 `docs/protocol-medicine.md`（独立命名空间 `xiaoyao/medicine/<boxId>/...`，不属于本 HTTP 契约）。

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
| 403 | `forbidden` | 能力未启用（如远程关机未开启 `XIAOYAO_ALLOW_REMOTE_SHUTDOWN`） |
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
| `cameraReady` | boolean | 摄像头能力是否就绪：已配置 `XIAOYAO_CAMERA_DEVICE`、设备节点存在且当前进程可读写、启动时已探测到可用采集后端；与当前是否有人观看流无关。未配置设备时固定为 `false`（一期行为）。详见 4.4.3 节 |
| `speakerReady` | boolean | 语音播报能力是否可用 |
| `firmwareVersion` | string | 固件/服务版本，一期与 `/health` 的 `version` 同源 |
| `updatedAt` | string | 请求时刻的 UTC 时间（ISO-8601） |
| `uptimeSeconds` | number | 基于 monotonic 时钟的启动时长 |

- 响应带 `Cache-Control: no-store`。
- v1.3 不新增字段；`shutdown_device` 受理后的约 2 秒关机中窗口内，`/status` 仍可返回 `200` 且 `online` 为 `true`（属正常现象）；设备真正关机后轮询连接失败即视为离线。`/status` 仅做纯内存快照，不启动子进程。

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
| `shutdown_device` | 关闭 Jetson 主机（poweroff）。无参数（`params` 省略或 `{}`，非空 `params` 返回 400 `invalid_request`）；需服务端启用 `XIAOYAO_ALLOW_REMOTE_SHUTDOWN=1`，未启用返回 403 `forbidden`「远程关机未启用」；任何 mode 均允许（200）；先停止当前对话/播报，先响应 200 再延迟 2 秒执行关机。详见 4.3.1 节 |

#### 200 响应语义

- 成功 `200`：

```json
{"success": true, "message": "已开始"}
```

- **`200` 表示「已受理」**：即命令已被服务端接受（需要执行的命令已入队，`stop_conversation` 为已请求停止，`shutdown_device` 为已受理并已调度关机），**不代表播报/对话或关机已经完成**。
- 设备状态以后续 `GET /api/v1/status` 为准；由于状态轮询间隔约 5 秒，指令后短时间内 `/status` 可能仍显示旧的 `mode`，属于正常现象。
- 手机端单条指令超时 5 秒只约束 **HTTP 受理** 的等待时间，与播报/对话时长无关。
- 失败：使用第 3 节统一错误体。

#### 客户端约定

- 手机端单条指令超时 5 秒。
- 两端都不自动重试。

#### 忙碌矩阵

| 当前 mode | `wake_conversation` | `stop_conversation` | `play_reminder` | `test_announcement` | `shutdown_device` |
|---|---|---|---|---|---|
| `idle`（`--wake` 待机） | 入队触发对话，200 | 200 幂等 | 入队播放，200 | 入队播放，200 | 延迟关机，200 |
| `listening`（`--mic`） | 200 幂等（已在监听） | 200 幂等 | 409 `busy` | 409 `busy` | 延迟关机，200 |
| `chatting` | 200 幂等（不重置会话） | 请求停止，200 | 409 `busy` | 409 `busy` | 先停止对话，延迟关机，200 |
| `reminder`（播报中） | 409 `busy`（先 stop 再唤醒） | 停止当前播报，200 | 409 `busy` | 409 `busy` | 先停止播报，延迟关机，200 |

- **关机中窗口规则**：`shutdown_device` 受理后，从「关机中」标记置位（受理并写出 200 响应）到 2 秒延迟结束（或执行返回失败）为止，处于关机中窗口；窗口内到达的**任何**命令（含再次 `shutdown_device`、`stop_conversation` 等）一律返回 `409 busy`，`error.message` 为「设备正在关机」。执行失败后窗口结束，服务恢复可服务状态。详见 4.3.1 节。

#### 命令队列与 `stop_conversation` 旁路

- 命令队列容量为 `maxsize=1`：当队列中存在尚未被消费的在途命令时，新的**入队类命令**（`wake_conversation`、`play_reminder`、`test_announcement`）返回 `409 busy`。
- **`stop_conversation` 不走命令队列**：它通过独立的 `stop_event` 旁路直接通知主循环停止，不占用队列槽位，也不受 `maxsize=1` 限制。因此在 `chatting` / `reminder` 模式下即使队列已有在途命令，`stop_conversation` 仍按忙碌矩阵返回 200。
- 上述矩阵同时决定各 mode 的允许/拒绝结果；即使队列空闲，`listening`、`chatting`、`reminder` 下的 `play_reminder` / `test_announcement` 等仍按矩阵返回 `409 busy`。
- **`shutdown_device` 同样不走命令队列**：它通过独立的关机状态位 + 定时调度旁路执行，不占用队列槽位，也不受 `maxsize=1` 限制；任何 mode 下均允许（200）。关机中窗口内所有命令（含 `stop_conversation`）均优先返回 `409 busy`「设备正在关机」，覆盖上述矩阵与旁路规则；窗口结束（执行失败恢复服务）后各命令恢复按原矩阵/旁路规则处理。

#### `--mic`（`listening`）模式限制

- **一期 `--mic` 模式不支持提醒/测试播报**：`play_reminder` 与 `test_announcement` 在 `listening` 模式下一律返回 `409 busy`（见忙碌矩阵）。
- 这是已确认的一期行为，不会在后续以修改矩阵的方式放开；后续是否支持（例如打断监听、播报后恢复监听）留待后续版本另行确定。

#### 4.3.1 `shutdown_device` 远程关机

**请求与开关**

- 请求体：`{"command":"shutdown_device"}`，无参数；`params` 省略或 `{}` 均合法，传入非空 `params` 返回 `400 invalid_request`。
- 开关：环境变量 `XIAOYAO_ALLOW_REMOTE_SHUTDOWN`，默认未设置或值不为 `1` 即关闭。关闭时返回 `403 forbidden`，统一错误体：

```json
{"success":false,"message":"远程关机未启用","error":{"code":"forbidden","message":"远程关机未启用"}}
```

- 能力开关判断优先于模式/忙碌判断：未启用时即使在对话/播报中也返回 `403`（而非 `200`/`409`）。

**语义**

- 关闭 Jetson 主机（poweroff）；任何 mode（`idle` / `listening` / `chatting` / `reminder`）均允许，返回 `200`。
- 受理流程（原子性）：先在锁内**原子检查并置位「关机中」标记**（抢占成功），再走 `stop_conversation` 旁路停止当前对话/播报（如有）→ **先写出并 flush 200 响应** `{"success":true,"message":"设备将在 2 秒后关机"}` → 延迟固定 **2 秒**（实现常量，非环境变量）后执行关机命令。并发到达的另一 `shutdown_device` 或其他命令在锁内看到该标记已置位即返回 `409 busy`，避免竞态（不会重复调度或重复执行关机）。
- **关机中窗口**：从「关机中」标记置位（受理并写出 200 响应）到 2 秒延迟结束（或执行返回失败）期间，到达的任何命令（含再次 `shutdown_device`、`stop_conversation`、`wake_conversation`、`play_reminder`、`test_announcement`）一律返回 `409 busy`，`error.message` 为「设备正在关机」。
- 不自动重试；`/status` 不新增字段（字段与 v1.2 一致）；关机流程中服务不进入 `503 unavailable` 状态。
- **200 语义**：表示已受理并已调度关机，**不代表已执行完成**。
  - 执行失败（命令非 0 退出 / 命令不存在 / 超时）：服务端记录日志（含退出码/stderr 摘要，不含 token），清除关机中标记并恢复可服务状态，设备保持在线（App 轮询会看到仍在线）。
  - 执行成功：主机随后关机、连接断开，设备离线属预期；**无远程开机**，需人工重新上电。

**执行机制**

环境变量 `XIAOYAO_SHUTDOWN_METHOD`（可选，默认 `auto`），取值：

| 取值 | 执行命令 | 说明 |
|---|---|---|
| `polkit` | `systemctl --no-ask-password poweroff` | 非 root 经系统级 systemd/logind D-Bus 发起 PowerOff（**不带 `--user`**），受 polkit 策略约束。仅当机器人进程属于本地、当前活动且唯一的 logind 登录会话且 `org.freedesktop.login1.power-off` 的 `allow_active=yes` 时可能免密成功；SSH 会话、systemd 系统/用户服务、无登录会话或多会话下通常需要认证而失败（无 TTY 子进程中不会弹出认证框，超时/报错后按执行失败处理）。**须主人在板端实测确认**；不可用时按批准策略改用 sudoers 单条 NOPASSWD 的 `sudo_systemctl` 方式 |
| `sudo_systemctl` | `sudo -n /usr/bin/systemctl poweroff` | 需要 sudoers drop-in `/etc/sudoers.d/99-xiaoyao-poweroff` 中单条 NOPASSWD 规则（如 `liyong ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff`）；绝对路径以板端 `readlink -f "$(command -v systemctl)"` 为准；最小权限 |
| `sudo_shutdown` | `sudo -n /usr/sbin/shutdown -h now` | 备选 sudoers 方案，仅放行单条 `shutdown -h now` 命令；路径以板端 `readlink -f` 为准 |
| `auto`（默认） | 自动选择 | 检测到用户级 systemd 会话可用（`XDG_SESSION_ID` 非空且 `/run/user/<uid>/bus` 存在）时优先 `polkit`，否则使用 `sudo_systemctl`；日志打印所选方法。`auto` 仅按会话环境选择方法，不保证 polkit 授权成功，所选方法执行失败时按执行失败处理（记录日志并恢复可服务状态），不自动重试 |

- `polkit` 方式依赖本地活动登录会话与板端 polkit 策略，无法在代码侧可靠预判，**须主人在板端实测确认**；若不可用，按批准策略配置 sudoers 单条 NOPASSWD 规则（`/etc/sudoers.d/99-xiaoyao-poweroff`，如 `liyong ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff`）并改用 `sudo_systemctl`（可显式设置 `XIAOYAO_SHUTDOWN_METHOD=sudo_systemctl`）。
- 非法 `XIAOYAO_SHUTDOWN_METHOD` 值告警并回落 `auto`。
- 执行使用绝对路径参数列表，不进行 shell 拼接，不硬编码密码，并设置超时（失败时按上述规则记录日志并恢复服务）。

### 4.4 摄像头（二期：MJPEG 流式查看）

摄像头为**可选能力**：未配置 `XIAOYAO_CAMERA_DEVICE` 时保持一期无摄像头模式（见 4.4.6 节）；配置后通过 `GET /api/v1/camera/stream` 以 MJPEG 流实时查看。

#### 4.4.1 开启条件与配置

服务端按以下环境变量加载摄像头配置（详见第 5 节）：

| 环境变量 | 默认值 | 取值与说明 |
|---|---|---|
| `XIAOYAO_CAMERA_DEVICE` | 空（不启用摄像头，保持一期行为） | 采集设备节点，建议 `/dev/video0`（以板端实际设备为准） |
| `XIAOYAO_CAMERA_WIDTH` | `640` | 采集宽度，范围 160~1920 且须为偶数 |
| `XIAOYAO_CAMERA_HEIGHT` | `480` | 采集高度，范围 120~1080 且须为偶数 |
| `XIAOYAO_CAMERA_FPS` | `10` | 帧率，范围 1~15 |
| `XIAOYAO_CAMERA_BACKEND` | `auto` | 采集后端：`auto` / `gstreamer` / `v4l2ctl` / `ffmpeg` |

- 以上数值/枚举类配置遇到非法值时**告警并回落到默认值**，不阻止服务启动。
- 后端探测顺序：`auto` 按 `gstreamer` → `v4l2ctl` → `ffmpeg` 依次自动探测系统可用工具；也可显式指定 `gstreamer` / `v4l2ctl` / `ffmpeg` 用于排障。三个后端均不可用时视为采集后端不可用（`cameraReady=false`，`/camera/stream` 返回 503）。
- 开启摄像头需同时满足：已配置设备节点、节点存在且当前进程可读写、启动时探测到可用后端。

#### 4.4.2 `GET /api/v1/camera/stream`（需 Bearer）

**鉴权与路由**

- 与其他接口一致：**先鉴权再路由**；token 仅从 `Authorization: Bearer <token>` 请求头读取，**禁止通过查询参数传递 token**；流式接口同样不记录 token。
- 请求方法仅支持 `GET`，其余方法按 3.1 节返回 `405 method_not_allowed`。

**单客户端策略**

- 同一时刻只允许一个客户端观看：
  - 已有客户端在观看时，第二个连接立即返回 `409 busy` JSON（`message` 例：「摄像头正被占用」）；
  - 抢占失败时**不启动采集子进程**（服务器级锁原子抢占）。
- 不共享、不复用、不做多客户端分发；如未来需要多人同时观看，另行在后续版本评估。

**握手阶段（发送 200 响应头之前）**

1. 抢占单客户端锁并启动采集，**先等待首帧完整 JPEG**（超时 **8 秒**，包含子进程启动与 UVC 启动流时间）后再发送 200 响应头。
2. 若首帧失败，此时尚未发送 200，仍返回统一 JSON 错误体（见下方错误表），手机端可正确显示「摄像头不可用」而非收到空流。

握手阶段错误（均为第 3 节统一 JSON 错误体）：

| HTTP 状态码 | `error.code` | `message` 示例 | 触发场景 |
|---|---|---|---|
| 401 | `unauthorized` | — | 缺少或错误 token（沿用现有，响应带 `WWW-Authenticate: Bearer`） |
| 409 | `busy` | 摄像头正被占用 | 已有客户端正在观看；不启动采集子进程 |
| 503 | `unavailable` | 摄像头未接入 | 未配置 `XIAOYAO_CAMERA_DEVICE`（一期行为）、设备节点不存在或采集后端不可用 |
| 503 | `unavailable` | 无权限访问摄像头 | 设备节点存在但当前进程不可读写 |
| 503 | `unavailable` | 摄像头采集失败 | 等待首帧超时（8 秒）或采集进程提前退出 |

**成功响应（握手成功后）**

```http
HTTP/1.0 200 OK
Content-Type: multipart/x-mixed-replace; boundary=frame
Cache-Control: no-store
Connection: close
```

- 响应行固定为 `HTTP/1.0 200 OK`；**不设置 `Content-Length`、不使用 chunked**，以连接关闭结束流。
- 响应体每帧严格为：

```
--frame\r\n
Content-Type: image/jpeg\r\n
Content-Length: N\r\n
\r\n
<N 字节 JPEG 数据>\r\n
```

  - 即每帧字节序列为 `--frame\r\nContent-Type: image/jpeg\r\nContent-Length: N\r\n\r\n<jpeg 字节>\r\n`（`\r\n` 为 CRLF）。
  - 每帧为完整 JPEG（以 SOI `FF D8` 开头、EOI `FF D9` 结尾），`N` 为该 JPEG 字节数。
  - 单帧大小上限 **4MB**，超限视为采集异常并终止采集。
  - 帧间由下一个 `--frame` 分隔，最后一帧结束于 `\r\n`。

**流开始后出错**

- 200 响应头发出后无法再更改状态码：采集进程退出、设备拔出、写超时等错误 → **直接关闭连接**。
- 手机端读到 EOF 视为「已断开」，可提示用户重连。

**断连检测与资源释放**

- 每帧 `write` + `flush`，写操作超时 **5 秒**。
- 捕获 `BrokenPipeError` / `ConnectionResetError` / `TimeoutError` / `OSError` 即判定客户端断开，立即终止采集子进程（关闭 stdout → `terminate` → 1.5 秒后 `kill`）释放摄像头设备。
- 释放逻辑在 `finally` 中保证可重复调用（幂等）。

**服务关闭**

- 关闭顺序：`camera.shutdown()`（终止活跃采集）→ `server.shutdown()` → `server_close()`；服务退出后不得残留采集子进程，设备节点须被释放。

**手机端约定**

- `streamPath` 默认值为 `/api/v1/camera/stream`（本地配置留空时使用该默认值）。
- `connectCamera` 遇到 503 → 显示「摄像头不可用」（使用 `error.message`）；遇到 409 → 显示「摄像头正被占用」；401 → 令牌错误；读到 EOF/网络断开 → 已断开并可重试。
- `connectCamera` 的超时只用于连接与首帧等待，不套用于整条流；退出页面/切换配置/释放时关闭连接。

#### 4.4.3 `/status` 的 `cameraReady` 语义

- `cameraReady` 表示**能力就绪**：已配置 `XIAOYAO_CAMERA_DEVICE`、设备节点存在且当前进程可读写、启动时已探测到可用采集后端。**与当前是否有人观看流无关**。
- 判定只做 `os.path.exists` / `os.access` 检查，并使用启动时缓存的工具探测结果；**不启动子进程、不打开设备节点**（不触发 V4L2 探测、不占用设备），满足「`/status` 纯内存快照」约束。
- 边界：未配置 `XIAOYAO_CAMERA_DEVICE` → `false`（与一期一致）；设备拔出或权限不足 → `false`；设备存在但被其他进程占用时仍可能为 `true`（仅状态指示，真正冲突在 `/camera/stream` 以 503/409 体现）。
- 采集期间 `mode` 保持不变（`idle`/`listening`/`chatting`/`reminder` 照旧），采集不进入状态机，不影响忙碌矩阵。
- `/status` 轮询及其他 JSON 接口**绝不触发采集**或启动子进程。

#### 4.4.4 隐私

- 仅在有已鉴权客户端连接观看时才启动采集；无客户端时**不采集、不预录**。
- 不保存截图/录像，**不落盘**。
- 日志不打印 token、不打印帧内容；记录开始/结束（客户端 IP、持续时长、帧数可选）。

#### 4.4.5 对主循环与并发的影响

- 采集在独立子进程 + 流连接处理线程中进行，不阻塞主循环（`--wake` 唤醒等待 / `--mic` 监听）与命令队列消费。
- 流连接占用 1 个并发槽位（并发上限 32）；流为长连接，**不适用**整体 10 秒 handler 超时，但写操作超时（5 秒）用于检测死连接。

#### 4.4.6 兼容一期

- 未配置 `XIAOYAO_CAMERA_DEVICE`，或设备不存在/不可读写/采集后端不可用时：`/status` 中 `cameraReady=false`，`GET /api/v1/camera/stream` 返回 `503 unavailable`「摄像头未接入」，不挂空流——与一期行为完全一致：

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

- 手机端 `connectCamera` 遇到 503 → 显示「摄像头不可用」；`streamPath` 默认值为 `/api/v1/camera/stream`。
- API 基路径仍为 `/api/v1`，既有字段、错误码与既有接口行为不变。

## 5. 环境变量

| 环境变量 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `XIAOYAO_REMOTE_TOKEN` | 是 | 无 | 远程服务 Bearer token；未配置（为空或纯空白）时远程服务不启动；不写入仓库或文档 |
| `XIAOYAO_REMOTE_PORT` | 否 | `8080` | 远程服务监听端口 |
| `XIAOYAO_REMOTE_HOST` | 否 | `0.0.0.0` | 远程服务监听地址 |
| `XIAOYAO_CAMERA_DEVICE` | 否 | 空（不启用摄像头，保持一期行为） | 摄像头设备节点，设置后开启二期 MJPEG 摄像头模式；建议 `/dev/video0`（以板端实际设备为准） |
| `XIAOYAO_CAMERA_WIDTH` | 否 | `640` | 采集宽度，范围 160~1920 且为偶数；非法值告警并回落默认值 |
| `XIAOYAO_CAMERA_HEIGHT` | 否 | `480` | 采集高度，范围 120~1080 且为偶数；非法值告警并回落默认值 |
| `XIAOYAO_CAMERA_FPS` | 否 | `10` | 采集帧率，范围 1~15；非法值告警并回落默认值 |
| `XIAOYAO_CAMERA_BACKEND` | 否 | `auto` | 采集后端：`auto` / `gstreamer` / `v4l2ctl` / `ffmpeg`；`auto` 按 `gstreamer` → `v4l2ctl` → `ffmpeg` 顺序自动探测，也可显式指定用于排障；非法值告警并回落 `auto` |
| `XIAOYAO_ALLOW_REMOTE_SHUTDOWN` | 否 | 空（关闭） | 仅值为 `1` 时启用远程关机命令 `shutdown_device`；未启用时该命令返回 403 `forbidden`「远程关机未启用」 |
| `XIAOYAO_SHUTDOWN_METHOD` | 否 | `auto` | 远程关机执行方式：`auto` / `polkit` / `sudo_systemctl` / `sudo_shutdown`，见 4.3.1 节；`polkit` 方式须板端实测确认，不可用时改用 sudoers 单条 NOPASSWD 的 `sudo_systemctl`；非法值告警并回落 `auto` |

## 6. 安全提示

- 本协议基于明文 HTTP，**仅限可信局域网内使用**；不要在公网暴露远程服务端口。
- 请使用足够随机的长 token（建议 ≥ 16 字符），并避免在 URL、日志、错误消息中出现 token。
- **远程关机风险**：token 泄露可被他人反复触发 `shutdown_device` 导致设备被关闭（拒绝服务）。远程关机默认关闭（仅 `XIAOYAO_ALLOW_REMOTE_SHUTDOWN=1` 时启用），请保持仅局域网访问并妥善保管 token。
- **最小权限**：采用 sudoers 方案时，仅放行单条关机命令（`/etc/sudoers.d/99-xiaoyao-poweroff`，权限 `0440` root:root，如 `liyong ALL=(root) NOPASSWD: /usr/bin/systemctl poweroff`），不要放行通配符、shell 或整个 `systemctl`。
- **无远程开机**：远程关机成功后设备离线属预期，无法远程开机，需人工重新上电；上电后小药是否自动启动取决于部署配置。
- **防误触与不重试**：手机端关机按钮须有二次确认（提示关机后需人工重新上电）；服务端与客户端均不自动重试关机命令，关机中窗口内重复请求返回 `409 busy`。
