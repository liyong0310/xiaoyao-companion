# 药盒联动局域网 MQTT 协议 v1.0（药盒 ESP32 ↔ Jetson 小药）

| 项目 | 内容 |
|---|---|
| 文档编号 | XY-MEDICINE-MQTT-001 |
| 版本 | v1.0（定稿，待合并） |
| 日期 | 2027-01-02 |
| 状态 | 定稿：关键决策已确认，本文档为 v1 协议契约；第 13 节分层记录后续演进：已确认演进原则（13.1）与待细化工程细节（13.9），不改变 v1.0 基线 |
| 范围 | 独立药盒设备（ESP32 主控）↔ Jetson `companion/` 的**局域网 MQTT** 业务协议、传输安全、主题/载荷、companion 行为、环境变量、部署与隐私边界 |
| 关联 | `docs/protocol.md` v1.3（Jetson ↔ 手机 HTTP，独立协议，不受本文档影响）、`firmware/docs/interfaces.md` v0.1（底盘/云台/ESP32 远程开机）、根 `CLAUDE.md` |

> 注：本协议为**药盒与 companion 之间的 MQTT 协议**，不涉及手机端 HTTP 接口（见 `docs/protocol.md` v1.3）。本 PR 仅新增本文档并在 `docs/protocol.md` 增加一行交叉引用，不改动代码、依赖与测试；`paho-mqtt >= 2.0` 的依赖新增在后续实现 PR 中写入 `requirements.txt`。
>
> 第 13 节「双模式与同步（演进：已确认原则 + 待细化）」按三个层次组织：
> 1. **第 1~12 节为 v1.0 已定稿基线（不变）**：字段、主题、QoS/retained、回执语义、安全基线与 v1 默认行为不因第 13 节改动；v1 启用与预留边界仍以第 1~12 节为准。
> 2. **第 13.1 节为已确认演进原则（2027-01-02 主人已确认）**：双向同步 + 药盒为数据源 + 冲突按最新 `ts` 取胜并记脱敏冲突日志、连续 3 次失败或 10~30s 超时可配的自动故障转移、恢复联网后自动回切阿里云主端点、断云期间 companion 替代云端、药盒离线缓存 ≥7 天/FIFO/`msgId` 幂等/连上即增量补传、本地云端为 companion 内模块（与 `companion/medicine` 集成）、数据模型对齐 `iot-smart-medicine-box`、主/备端点、手机端 v1 暂不改。上述原则不再作为「待确认」项。
> 3. **第 13.9 节为待细化的工程细节**：具体的接口/字段/容量/安全/参数默认值等仍需细化确认；后续以 v1.x 兼容扩展、v2 新版本或独立扩展文档（如 `docs/protocol-medicine-sync.md`）落地，并由后续 PR 实现。

---

## 1. 概述与范围

### 1.1 架构与边界

药盒是**独立设备**（主控 ESP32 开发板，不属于陪伴机器人整机内部），通过局域网 MQTT 与 Jetson 上的 companion 联动；机器人电池侧仅预留电源位与安装位，**药盒链路不经过底盘 MCU / 云台**，不复用 `xiaoyao/power` / `xiaoyao/power/#` 主题，也不修改 ESP32 远程开机固件协议。

```
┌──────────────┐   HTTP /api/v1（Bearer，v1.3）   ┌──────────────────────────────┐
│  手机 APP     │ ◀──────────────────────────────▶ │ Jetson companion/            │
└──────────────┘                                   │  main.py / remote.py /       │
                                                   │  tts.py / medicine.py（后续） │
┌──────────────┐   MQTT 局域网（TLS + 鉴权 + ACL）  │                              │
│ 药盒 ESP32    │ ◀──────────────────────────────▶ │  本地 mosquitto 系统服务      │
└──────────────┘   xiaoyao/medicine/<boxId>/...    └──────────────────────────────┘
                                                         │（互不经过）
┌──────────────┐   MQTT xiaoyao/power/#（ESP32 既有）       ▼
│ ESP32 继电器  │ ◀── 独立 broker（不在 Jetson）     底盘/云台 MCU（CAN/UART，现有契约）
└──────────────┘
```

- **命名空间隔离**：药盒使用 `xiaoyao/medicine/<boxId>/...`，与 ESP32 远程开机的 `xiaoyao/power`、`xiaoyao/power/status` 及预留的 `xiaoyao/ota/esp32` 无交集；即使未来部署在同一 broker 上，也通过主题前缀 + 按账号 ACL 彻底隔离。
- **交互归属**：用药提醒的语音播报、对话与屏幕交互归 companion 现有能力；药盒本地声光/屏幕提醒由药盒自身完成（能力允许时）。手机端不展示药盒状态（v1 不改 HTTP 协议）。
- **broker 生命周期**：broker 为 Jetson 本地 mosquitto **系统服务**（systemd），随 Jetson 开关机；Jetson 关机期间药盒本地提醒仍独立工作，事件与联动在恢复后继续。

### 1.2 v1 范围

**v1 启用**：

- 传输与安全：Jetson 本地 mosquitto 系统服务；自签 CA + 单向 TLS(8883) + 用户名密码 + 按 `boxId` 最小权限 ACL；联调期可临时明文 1883（仅可信局域网、启动显著告警，上线前切回 TLS）。
- 主题（v1 启用）：`status`、`heartbeat`、`event`、`reminder/triggered`、`reminder/result`、`ack`、`time/sync`。
- 提醒判定与计划来源：**药盒本地计划为主**触发 `reminder/triggered`；companion 只负责语音播报与回执；**v1 计划在药盒本地配置，companion 不存计划**。`plan/set`、`plan/state`、`reminder/play`、`reminder/cancel` 仅预留主题与字段，**v1 不启用**（APP 统一管理计划作为二期）。
- companion 行为：订阅药盒事件与状态，将 `reminder/triggered` 转成现有 `play_reminder` 语音播报链路并回 `reminder/result`；默认关闭开关、默认不落盘、日志默认脱敏。
- 多药盒：协议按 `boxId` 天生支持多盒；v1 先验证单盒 `box01`。
- 环境变量与部署运维说明（见第 8、10 节）。

**v1 不做（明确边界）**：

- **不改动手机端 HTTP 契约**：`docs/protocol.md` v1.3 的端点、字段、错误码、忙碌矩阵、`/api/v1/status` 字段全部保持不变；手机不展示药盒状态。
- **不落盘**：默认不保存用药计划、提醒内容、服药事件/统计；去重表仅在内存（仅转发事件与播报；服药记录/统计为二期）。
- **不含药盒端固件与硬件实现**：药盒仍在搭建中，主控为 ESP32 开发板，具体型号、固件、能力（Wi-Fi、RTC、本地计划、蜂鸣器/LED/屏幕、传感器等）待药盒成型后补充；本期不做药盒端固件。
- **不含 APP 管理计划**：不实现 `plan/set`/`plan/state` 与对应 HTTP/手机端改动。
- **不含云端联动**：不走云端 broker/后端，健康与用药数据不出局域网。
- **不含远程开机/关机与药盒的联动**：关机中窗口对提醒只做丢弃并回执，不阻塞关机流程。
- **不改变 `--mic`（一直听）一期已确认行为**：`--mic` 模式不支持提醒播报，收到触发立即回 `skipped(listening_mode)`。

### 1.3 文档约定

- “药盒”指独立药盒 ESP32 设备；“companion”指 Jetson 上的 `companion/` 程序（后续新增的 `companion/medicine.py` 为 MQTT 客户端模块）。
- 示例中的药名、剂量、时间、`msgId`、`cmdId`、`reminderId`、主题账号名均为**演示占位**，不代表真实用药信息或真实凭据。
- 标注「预留 / 二期」的主题与字段在 v1 中不启用，保留定义供后续演进。

---

## 2. 传输与安全

### 2.1 MQTT Broker

| 项 | 定稿 |
|---|---|
| Broker | **Jetson 本地 `mosquitto` 系统服务**（`mosquitto.service`，systemd 系统单元，独立于 `companion` 进程） |
| 部署原因 | 局域网隐私最佳、离线可用、不新增常开主机；系统服务开机自启，不受用户服务 `Linger=no` 影响；与 ESP32 远程开机 broker（不在 Jetson）互不冲突 |
| 监听端口 | **8883（TLS，默认/生产）**；1883（明文）**仅限一期联调**且仅可信局域网 |
| 匿名访问 | 禁止（`allow_anonymous false`），所有客户端必须用户名密码认证 |
| 账号模型 | 每客户端独立账号：`xiaoyao-companion`（Jetson）+ 每药盒 `box-<boxId>`（如 `box-box01`）；不复用现有 `XIAOYAO_REMOTE_TOKEN` |
| 权限模型 | `acl_file` 按账号与主题最小权限；药盒账号只能读写自己 `boxId` 下的主题，禁止 `#` 通配订阅；所有药盒/companion 账号均不得读写 `xiaoyao/power` 与 `xiaoyao/power/#` |

Jetson 关机/重启期间 broker 不可用：药盒本地提醒仍应正常触发（声光/屏幕），`status` 等 retained 状态在重连后恢复一致；companion 启动后重连并读取 retained `status`。

### 2.2 连接参数

| 项 | 值 | 说明 |
|---|---|---|
| MQTT 版本 | MQTT 3.1.1 | 兼容性基线；`paho-mqtt` 2.x 使用 `ProtocolVersion.V311`；不依赖 MQTT 5 特性（session expiry、will delay 等） |
| keepalive | 30s（建议 30~60s） | 链路存活与 LWT 触发（约 1.5×keepalive 判定）；药盒另发业务心跳 `heartbeat` |
| clean session | `true`（药盒与 companion 均 true） | 离线期间 broker 不缓存 QoS1 命令，避免重连后补发过时提醒/命令；最新状态通过 retained `status`（及二期 `plan/state`）获取 |
| clientId | 药盒：`xiaoyao-box-<boxId>`；companion 默认 `xiaoyao-companion`（可用 `XIAOYAO_MEDICINE_MQTT_CLIENT_ID` 覆盖） | 必须全局唯一；同一 clientId 重连会踢掉旧连接。companion 只允许单实例运行；若 broker 严格限制 23 字符（MQTT 3.1.1）可压缩命名，但需两侧一致。前缀不同避免药盒与 companion 冲突 |
| 重连退避 | 首次 1s，指数退避 2/4/8/16/32/60s 封顶，加少量随机抖动（paho `reconnect_delay_set(1, 60)`） | 断线不阻塞主循环；重连成功后重新订阅并读取 retained 状态；认证失败记录错误并退避，最多每 60s 一条日志，不刷屏 |

### 2.3 TLS 与证书

- **定稿方案**：**自签 CA + 单向 TLS（8883，服务器认证）+ 用户名密码 + 按 `boxId` 最小权限 ACL**。
- **ACL 与鉴权始终生效**：即使联调期临时关闭 TLS，用户名密码与 ACL 仍必须开启。
- **一期联调临时降级**：药盒侧 TLS 栈未就绪时，可临时使用明文 1883 + 强随机密码 + ACL，**仅限可信局域网**，companion 启动日志必须给出显著告警（`XIAOYAO_MEDICINE_MQTT_TLS=0`）；**上线前必须切回 TLS 8883**。
- **mTLS（客户端证书）**：可选二期增强（`XIAOYAO_MEDICINE_MQTT_CLIENT_CERT` / `_CLIENT_KEY` 已预留），v1 默认不启用。
- **证书要点（占位，不写真实 IP/私钥/凭据）**：
  - 离线生成自签 CA：**CA 私钥与证书保存在独立的 root 仅可读目录（如 `/root/xiaoyao-ca/`，`root:root 0700`），不放入 broker 读取的证书目录**；仅将 CA **证书**（公钥部分）分发给 broker 与各客户端（companion、每个药盒）。
  - 服务器证书须包含 Jetson 局域网 IP/主机名 **SAN**，并带完整 X.509 v3 扩展（`basicConstraints`、`keyUsage`、`extendedKeyUsage=serverAuth`，CA 带 `basicConstraints=critical,CA:TRUE`、`keyUsage=critical,keyCertSign,cRLSign`）；`mosquitto` 配置 `cafile`、`certfile`、`keyfile`，设置 `tls_version tlsv1.2`（禁用旧协议）。
  - 药盒与 companion 使用 CA 证书校验服务器证书与主机名（`tls_insecure_set(False)`，禁止跳过校验）。
  - 证书与私钥不入库、不写文档、不打印日志；轮换时在维护窗口更新并重启 broker/重连客户端。

### 2.4 账号与 ACL

示例账号名（实际账号与密码由部署者在本地创建，不入库）：

| 账号 | 允许发布（write） | 允许订阅（read） | 明确拒绝 |
|---|---|---|---|
| `xiaoyao-companion` | `xiaoyao/medicine/+/reminder/result`、`xiaoyao/medicine/+/time/sync`；二期预留：`+/reminder/play`、`+/reminder/cancel`、`+/plan/set` | `xiaoyao/medicine/+/status`、`+/heartbeat`、`+/event`、`+/reminder/triggered`、`+/ack`；二期预留：`+/plan/state` | `xiaoyao/power/#`、其他前缀 |
| `box-<boxId>`（以 `box01` 为例） | `xiaoyao/medicine/box01/status`（含 LWT）、`.../heartbeat`、`.../event`、`.../reminder/triggered`、`.../ack`；二期预留：`.../plan/state` | `xiaoyao/medicine/box01/reminder/result`、`.../time/sync`；二期预留：`.../reminder/play`、`.../reminder/cancel`、`.../plan/set` | 其他 `boxId` 的任何主题、`xiaoyao/power/#`、`#` 通配 |
| `esp32-power`（既有，不在本协议范围） | `xiaoyao/power/status` | `xiaoyao/power` | `xiaoyao/medicine/#` |

> LWT 遗嘱发布到 `status` 主题，因此药盒账号必须拥有自己 `status` 主题的写权限（由 broker 代发遗嘱）。具体 ACL 语法见第 10 节部署示例。

### 2.5 凭据管理

- MQTT 用户名/密码与 `XIAOYAO_REMOTE_TOKEN` **完全独立**（不同环境变量、不同验证主体、不同 ACL），不得复用。
- companion 凭据只从环境变量或 `0600` 本地配置文件（如 `~/.config/xiaoyao/medicine-mqtt.env`，属主本人可读）读取；**不写入仓库、不写入日志、不出现在命令行参数、不进入错误消息**。
- broker 侧密码使用 `mosquitto_passwd` 生成哈希（不存明文）；`password_file`/`acl_file` 由 `mosquitto` 服务用户可读（属主 `mosquitto:mosquitto`，权限 `0600`；或 `root:mosquitto` + `0640`），所在目录不得对其他用户开放写权限。
- 任何真实凭据、CA 私钥、Jetson 局域网 IP 均不入库、不写文档。
- 药盒侧凭据保存在设备本地（NVS/分区），不通过 MQTT 下发、不随日志输出；错误凭据应退避重连，不高频重试。

### 2.6 QoS / retained / LWT / 心跳 / 幂等

| 项 | 规则 | 说明 |
|---|---|---|
| QoS | 命令/状态/事件/回执 **QoS 1**；心跳 **QoS 0**；LWT **QoS 1** | 至少一次投递 + 应用层 `msgId`/业务键幂等去重 |
| retained | 仅 `status`（及二期预留 `plan/state`）**retained=true**；**所有命令主题与事件主题均不 retained**（`time/sync`、二期 `reminder/play`、`reminder/cancel`、`plan/set`、`reminder/triggered`、`event`、`reminder/result`、`ack`） | 重连的 companion 可立即拿到最新状态；命令绝不 retained，避免重连/重启后重复执行 |
| 命令防重放 | 药盒收到任何 `retain=1` 的**命令**消息必须丢弃并记日志；命令带 `cmdId` 与可选 `validUntil`，过期（`now > validUntil`）拒绝并在 `ack` 中回 `result: "expired"` | 双重防线：不 retained + clean session + 过期校验 + `cmdId` 去重 |
| LWT | 药盒连接时在 `status` 主题注册遗嘱：`{"schemaVersion":1,"msgId":"...","type":"status","boxId":"<boxId>","ts":"<连接时刻>","state":"offline","reason":"lwt"}`，QoS1、retained=true | 意外断开由 broker 代发并覆盖 retained；LWT 载荷在连接时固定，`ts` 是连接时间，**消费者应以本地接收时间判断离线时刻** |
| 心跳 | MQTT keepalive 30s + 业务心跳 `heartbeat` 每 30s 一次（QoS0） | companion 侧：超过 3 个心跳周期（约 90s）未收到 `heartbeat` 且 retained `status` 非 `offline` 时记录告警，**不自动判定离线**（离线以 LWT/`status` 为准） |
| 顺序 | 不依赖跨主题/跨发布者顺序；每条消息带 `ts`，可选递增 `seq` | 业务以幂等键与时间戳为准 |
| 幂等/去重 | 命令键 `cmdId`；事件/触发键 `msgId`，提醒以 `reminderId` 为业务幂等键 | 去重窗口：最近 64 条或 10 分钟（内存 LRU，不落盘；常量 `DEDUPE_CACHE_SIZE=64`、`DEDUPE_WINDOW_SEC=600`）。QoS1 重投或重连重发导致重复 `msgId`/`reminderId` 时静默丢弃不重复执行；命令重复回 `ack result="duplicate"`；提醒重复回 `reminder/result skipped(reason="duplicate")` |
| 载荷上限 | 单条 JSON ≤ **4096 字节**（UTF-8），超限丢弃并记日志（只记 `boxId`/`type`/长度，不记内容） | 远低于 broker 默认上限；`plan/set` 预留约束 `schedules` ≤ 64 条且整包 ≤ 4096 字节 |

---

## 3. 命名空间与主题

### 3.1 命名空间与标识

- 顶层命名空间：**`xiaoyao/medicine/`**（与 `xiaoyao/power` / `xiaoyao/power/#`、`xiaoyao/ota/esp32` 明确分离）。
- 主题结构：`xiaoyao/medicine/<boxId>/<channel>[/<subchannel>]`。
- `<boxId>` 规则：`^[a-z0-9][a-z0-9_-]{0,31}$`（1~32 字符，小写字母/数字/`_`/`-`），**必须与 payload 中的 `boxId` 完全一致**，否则丢弃并记告警。v1 验证单盒默认 `box01`；多药盒时每盒一个 `boxId`，companion 通配订阅 `xiaoyao/medicine/+/<channel>`，并用 `XIAOYAO_MEDICINE_BOX_IDS` 白名单过滤（空 = 接受任意合法 `boxId` 并启动告警；生产建议显式配置，如 `box01` 或 `box01,box02`）。
- **药仓/药格标识不放入主题层级**：统一放在 payload 的 `slot` 字段（1~99 整数；具体编号与药盒结构对应关系待药盒成型后补充），避免主题数随药格膨胀与 ACL 复杂化。二期如需按药格 retained 状态，再评估扩展子主题。
- **主题不带版本号**：版本由 payload 的 `schemaVersion` 表达；仅当主题语义本身需要重构时才启用 `xiaoyao/medicine/v2/...` 新命名空间并并行过渡。

### 3.2 主题总表

| 主题（`xiaoyao/medicine/<boxId>/...`） | 方向 | 用途 | QoS | Retained | v1 状态 |
|---|---|---|---|---|---|
| `status` | 药盒→Jetson（含 broker 代发 LWT） | 在线状态、固件/协议版本、能力声明、当前生效计划版本、电量概览 | 1 | **是** | **v1 启用** |
| `heartbeat` | 药盒→Jetson | 周期心跳：uptime、电量、RSSI、当前状态 | 0 | 否 | **v1 启用** |
| `event` | 药盒→Jetson | 传感器/业务事件（盒盖/药仓开合、取药检测、按键、低电量、错误/自检等） | 1 | 否 | **v1 启用** |
| `reminder/triggered` | 药盒→Jetson | 药盒本地计划到点触发提醒（v1 主链路） | 1 | 否 | **v1 启用** |
| `reminder/result` | Jetson→药盒 | companion 对 `reminder/triggered` 的回执（受理/播报完成/跳过/失败） | 1 | 否 | **v1 启用** |
| `ack` | 药盒→Jetson | 药盒对 Jetson 命令（v1：`time/sync`；二期：`reminder/play`、`reminder/cancel`、`plan/set`）的通用应答 | 1 | 否 | **v1 启用** |
| `time/sync` | Jetson→药盒 | 时间同步（UTC `ts` + `epochMs`） | 1 | 否 | **v1 启用** |
| `reminder/play` | Jetson→药盒 | 让药盒本地声光/屏幕播放提醒（companion 侧定时判定时使用） | 1 | 否 | 预留（二期） |
| `reminder/cancel` | Jetson→药盒 | 取消当前/指定提醒 | 1 | 否 | 预留（二期） |
| `plan/set` | Jetson→药盒 | 下发/更新用药计划（APP/companion 管理计划时使用） | 1 | 否 | 预留（二期） |
| `plan/state` | 药盒→Jetson | 当前已生效计划版本与摘要（不含完整药名列表） | 1 | **是** | 预留（二期） |

触发时机/频率约定：

- `status`：连接/重连成功即发 `online`；状态变化时更新；异常断开由 LWT 发 `offline`。
- `heartbeat`：每 30s 一次（建议 30~60s）。
- `event`：事件触发；同类事件限频（建议 ≤1 次/秒，抖动去抖 ≥200ms）；低电量等状态类事件仅在状态变化时发。
- `reminder/triggered`：每个 `(scheduleId, 日期, 时刻)` 仅触发一次；QoS1 重投/重连重发靠 `reminderId` 去重。
- `reminder/result`：收到 `triggered` 后立即回 `accepted` 或 `skipped`/`failed`；播报**正常完成**后（`PLAYED_RECEIPT=1`）回 `played`（异常/取消只回 `failed`，不发 `played`）。
- `time/sync`：companion 连接 broker 后对已识别 `boxId`（`XIAOYAO_MEDICINE_BOX_IDS` 白名单或合法 `status`/`heartbeat` 发现的 `boxId`）发送一次；检测到 `status`/`heartbeat` 中 `tsSource="unsynced"` 或收到 `event="time_skew"` 时按需补发（同一 `boxId` 短冷却，如 ≥60s 防抖）；之后按 `XIAOYAO_MEDICINE_TIME_SYNC_INTERVAL_SEC`（默认 6h）周期发送。

### 3.3 订阅关系

- **companion 显式订阅**（不订阅自己发布的主题，避免回环；若 broker 回显自身发布则按方向过滤丢弃）：
  - v1：`xiaoyao/medicine/+/status`、`+/heartbeat`、`+/event`、`+/reminder/triggered`、`+/ack`。
  - 二期预留：`+/plan/state`。
- **药盒订阅自己 `boxId` 下**：
  - v1：`xiaoyao/medicine/<boxId>/reminder/result`、`.../time/sync`。
  - 二期预留：`.../reminder/play`、`.../reminder/cancel`、`.../plan/set`。

---

## 4. 公共字段、校验与版本兼容

### 4.1 公共字段

所有主题的载荷均为 **UTF-8 JSON 对象**，公共字段如下：

| 字段 | 类型 | 必填 | 约束 | 说明 |
|---|---|---|---|---|
| `schemaVersion` | int | 是 | 当前 `1`；`>1` 或非正整数拒绝（记录告警） | 协议版本（载荷级） |
| `msgId` | string | 是 | 1~64 字符，`^[A-Za-z0-9._:-]+$`；每条发布唯一 | 消息唯一 ID，用于去重与日志追踪 |
| `type` | string | 是 | 如 `status`、`heartbeat`、`event`、`reminder.triggered`、`reminder.result`、`ack`、`time.sync`；二期：`reminder.play`、`reminder.cancel`、`plan.set`、`plan.state`；必须与主题频道匹配 | 消息类型（点号分隔，与主题斜杠对应） |
| `boxId` | string | 是 | 匹配 3.1 规则，且等于主题中的 `<boxId>` | 药盒标识 |
| `ts` | string | 是 | ISO-8601 UTC，如 `2027-01-02T08:00:00Z`（与 `docs/protocol.md` 时间格式一致） | 发送时刻 UTC；不用于绝对校时（校时走 `time/sync`） |
| `cmdId` | string | 命令类必填 | 1~64 字符，规则同 `msgId`；由 Jetson 生成，药盒在 `ack` 中原样回传 | 命令幂等/关联键（v1：`time/sync`；二期：`reminder/play`、`reminder/cancel`、`plan/set`） |
| `seq` | int | 否 | 递增序号（可选） | 辅助丢包/重复观察 |
| `validUntil` | string | 否（建议命令携带） | ISO-8601 UTC；过期命令丢弃并回 `expired` | 防止延迟投递的命令过期后执行 |

### 4.2 通用校验规则

companion 与药盒两侧都应实现：

1. **整条丢弃并告警**（日志不含敏感内容）：JSON 解析失败、非对象、载荷 > 4096 字节、缺必填字段、字段类型不符（如数字传成字符串）、`schemaVersion` 不支持、字符串超长、数值越界。命令类校验失败可在 `ack` 中回 `result: "rejected"`；`reminder/triggered` 按 5.5 节区分：外层/关键标识（`boxId`、`reminderId`）失败直接丢弃不回执，仅其余业务字段失败才回 `reminder/result(skipped, reason="rejected")`。
2. **未知字段忽略**（向前兼容）；**未知 `type` / 未知 `event` 忽略并计数**，不崩溃、不改变状态。
3. **`boxId` 校验**：与主题中的 `<boxId>` 不一致、不在白名单或格式非法 → 丢弃并记告警。
4. **字符串长度上限**：`medName` ≤ 40 字符、`doseText` ≤ 40 字符、`displayText` ≤ 200 字符、`scheduleId` ≤ 32 字符、`reminderId` ≤ 64 字符、`msgId`/`cmdId` 1~64 字符；超限拒绝（不静默截断，避免误导）。
5. **数值范围**：`slot` 1~99；`batteryPercent` 0~100；`durationSec` 1~300；`planVersion`/`baseVersion` 非负整数；`schedules` 条数 ≤ 64（二期 `plan/set`）。
6. **时间戳校验**：`ts` 必须可解析为 UTC；命令 `validUntil` 非空时 `now > validUntil` → 拒绝（`expired`）。药盒自身时钟未同步时用 `tsSource: "unsynced"` 标注（见第 7 节）。
7. **幂等去重**：按 2.6 节执行，去重表仅存内存。

### 4.3 版本兼容策略

1. **载荷版本**：`schemaVersion` 当前为 `1`。收到 `>1`：记录告警并丢弃（不猜测语义）；收到 `1` 但对新增可选字段不认识：忽略未知字段正常处理。
2. **主题兼容**：频道名稳定；新增能力优先在已有频道用 `type`/`event` 扩展（未知值忽略并计数）；新增独立频道不影响旧订阅者，companion 显式订阅需同步升级，旧字段保持兼容。
3. **能力协商**：`status.capabilities` 声明药盒实际能力；companion 按能力裁剪行为（如无 `buzzer` 不期望药盒声光反馈）。`capabilities` 缺失时按“不支持”保守降级。
4. **不兼容变更**：升级 `schemaVersion`；必要时启用 `xiaoyao/medicine/v2/...` 双命名空间并行过渡，旧版本保留一个发布周期；同步更新本文档版本与变更记录。
5. **协议版本上报**：药盒 `status.protocolVersion` 应为 `"1"`；不匹配时 companion 记告警但仍尝试按 v1 解析兼容字段。

---

## 5. 消息定义与示例

> 示例中的 `...` 表示省略的非关键字段；药名、剂量、时间为演示占位。`capabilities` 与 `event` 实际取值以药盒成型后的硬件能力为准，不支持的能力不强制发送。

### 5.1 `status`（药盒→Jetson，QoS1，retained=true，v1 启用）

连接/重连成功后立即发布 `state: "online"`，状态变化时更新；异常断开由 broker 代发 LWT `offline`。

```json
{
  "schemaVersion": 1,
  "msgId": "b01-20270102T080000-0001",
  "type": "status",
  "boxId": "box01",
  "ts": "2027-01-02T08:00:00Z",
  "state": "online",
  "fwVersion": "0.1.0",
  "protocolVersion": "1",
  "tsSource": "synced",
  "planVersion": 3,
  "batteryPercent": 86,
  "capabilities": {
    "lidSensor": true,
    "slotSensor": true,
    "weightSensor": false,
    "button": true,
    "screen": true,
    "buzzer": true,
    "led": true,
    "localPlan": true,
    "rtc": false
  }
}
```

LWT 遗嘱（连接时注册，retained、QoS1；`ts` 为连接时刻，消费者以本地接收时间判断离线）：

```json
{"schemaVersion":1,"msgId":"b01-will-0001","type":"status","boxId":"box01","ts":"2027-01-02T08:00:00Z","state":"offline","reason":"lwt"}
```

字段说明：

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `state` | string | 是 | `online` / `offline` / `error`；其他未知值按未知状态记录并忽略 |
| `reason` | string | 否 | 状态原因，如 LWT 为 `lwt` |
| `fwVersion` | string | 否 | 药盒固件版本，≤32 字符 |
| `protocolVersion` | string | 否 | 协议版本，v1 为 `"1"` |
| `tsSource` | string | 否 | `synced`（已校时）/ `unsynced`（未校时）；缺省按 `unsynced` 谨慎处理 |
| `planVersion` | int | 否 | 当前生效本地计划版本，非负整数 |
| `batteryPercent` | int | 否 | 0~100 |
| `capabilities` | object | 否 | 能力声明：`lidSensor`、`slotSensor`、`weightSensor`、`button`、`screen`、`buzzer`、`led`、`localPlan`、`rtc` 等布尔项；缺失按不支持处理 |

### 5.2 `heartbeat`（药盒→Jetson，QoS0，不 retained，v1 启用）

```json
{
  "schemaVersion": 1,
  "msgId": "b01-hb-0001",
  "type": "heartbeat",
  "boxId": "box01",
  "ts": "2027-01-02T08:00:30Z",
  "uptimeSec": 123456,
  "batteryPercent": 85,
  "rssiDbm": -58,
  "state": "idle",
  "tsSource": "synced"
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `uptimeSec` | int | 否 | 开机秒数，非负整数 |
| `batteryPercent` | int | 否 | 0~100 |
| `rssiDbm` | int | 否 | Wi-Fi 信号强度，典型 -100~0 |
| `state` | string | 否 | 药盒当前业务状态（如 `idle` / `alerting` / `error`） |
| `tsSource` | string | 否 | 与 `status.tsSource` 一致：`synced`（已校时）/ `unsynced`（未校时），缺省按 `unsynced` 谨慎处理；随心跳周期上报，便于 companion 及时发现时钟失步 |

### 5.3 `event`（药盒→Jetson，QoS1，不 retained，v1 启用）

```json
{
  "schemaVersion": 1,
  "msgId": "b01-evt-0042",
  "type": "event",
  "boxId": "box01",
  "ts": "2027-01-02T08:03:15Z",
  "eventId": "evt-20270102-0042",
  "event": "slot_opened",
  "slot": 1,
  "detail": {"source": "sensor"},
  "seq": 42
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `event` | string | 是 | 事件名（见下表）；未知事件忽略并计数 |
| `eventId` | string | 否 | 事件唯一 ID，≤64 字符，用于去重/追踪 |
| `slot` | int | 事件相关 | 1~99 |
| `detail` | object | 否 | 事件附加信息；**除 `slot` 外的事件特有字段统一放入 `detail` 对象**（如 `detail.action`、`detail.batteryPercent`、`detail.code`、`detail.message`、`detail.summary`、`detail.planVersion`、`detail.skewSec`、`detail.reminderId`） |
| `seq` | int | 否 | 递增序号 |

事件枚举（均为药盒能力相关，不支持的事件不会发送；详见 1.2 与第 11 节）：

| `event` | 含义 | 关键字段 | 说明 |
|---|---|---|---|
| `lid_opened` / `lid_closed` | 盒盖开/合 | — | 需盒盖传感器 |
| `slot_opened` / `slot_closed` | 药仓开/合 | `slot` | 需药仓检测 |
| `pill_taken` | 取药/服药确认 | `slot`、可选 `detail.reminderId` | 需称重/红外/按键等确认手段 |
| `button_pressed` | 按键（如「已服药/知道了」） | `slot`、`detail.action` | 需按键 |
| `low_battery` / `battery_recovered` | 低电量告警/恢复 | `detail.batteryPercent` | 阈值待药盒硬件定型 |
| `error` | 错误/自检异常 | `detail.code`、`detail.message` | 如传感器故障、电机/锁扣卡滞 |
| `self_test` | 自检结果 | `detail.summary` | 上电/周期自检 |
| `plan_applied` | 计划版本生效 | `detail.planVersion` | 配合二期 `plan/set` |
| `time_skew` | 时间偏差告警 | `detail.skewSec` | 无 RTC 或长时间未同步时提示；companion 收到后按需补发 `time/sync`（见 5.7 节） |

> v1 对 `event` 仅做校验、转发与脱敏日志，**不落盘**；服药记录/统计为二期。

### 5.4 `reminder/triggered`（药盒→Jetson，QoS1，不 retained，v1 启用）

药盒本地计划到点触发的主链路消息。

```json
{
  "schemaVersion": 1,
  "msgId": "b01-rem-202701020800-s1",
  "type": "reminder.triggered",
  "boxId": "box01",
  "ts": "2027-01-02T08:00:02Z",
  "reminderId": "box01-20270102-0800-s1",
  "scheduleId": "s1",
  "slot": 1,
  "medName": "演示药名A",
  "doseText": "1片",
  "scheduledTs": "2027-01-02T08:00:00Z",
  "lateSec": 2,
  "source": "local_plan",
  "localAlert": true
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `reminderId` | string | 是 | **提醒幂等键**，≤64 字符；同一 `(scheduleId, 计划时刻)` 在 QoS1 重投/重连重发时必须保持不变，建议格式 `{boxId}-{YYYYMMDD}-{HHMM}-{scheduleId}` 或稳定 UUID |
| `scheduleId` | string | 是 | 计划条目 ID，≤32 字符 |
| `slot` | int | 否 | 药格编号，1~99 |
| `medName` | string | 否 | 药名，≤40 字符；缺省时使用通用播报话术 |
| `doseText` | string | 否 | 剂量文本，≤40 字符；缺省同上 |
| `scheduledTs` | string | 否 | 计划提醒时刻，ISO-8601 UTC |
| `lateSec` | int | 否 | 相对计划时刻的延迟秒数，≥0 |
| `source` | string | 否 | 触发来源，v1 为 `local_plan` |
| `localAlert` | bool | 否 | 药盒本地是否已同时进行声光/屏幕提醒 |

### 5.5 `reminder/result`（Jetson→药盒，QoS1，不 retained，v1 启用）

companion 对 `reminder/triggered` 的回执。`result` 枚举：`accepted`（已受理，待播报）、`played`（播报完成）、`skipped`（未播报/忽略，`reason` 说明原因）、`failed`（播报执行失败，如 TTS/音频设备异常）。`reason` 枚举仅用于 `skipped`：`busy_timeout`、`listening_mode`、`no_speaker`、`shutting_down`、`rejected`、`duplicate`。

```json
{
  "schemaVersion": 1,
  "msgId": "cmp-remres-0001",
  "type": "reminder.result",
  "boxId": "box01",
  "ts": "2027-01-02T08:00:02Z",
  "reminderId": "box01-20270102-0800-s1",
  "result": "accepted",
  "message": "已受理"
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `reminderId` | string | 是 | 对应 `reminder/triggered` 的 `reminderId` |
| `result` | string | 是 | `accepted` / `played` / `skipped` / `failed` |
| `reason` | string | `skipped` 时必填 | `busy_timeout` / `listening_mode` / `no_speaker` / `shutting_down` / `rejected` / `duplicate` |
| `message` | string | 否 | 简短状态文本，**不含药名/剂量**，≤100 字符；如「已受理」「当前模式暂不支持播报」 |

`reason` 语义：

| `reason` | 触发条件 |
|---|---|
| `busy_timeout` | 忙碌（chatting/reminder/队列满）且有限重试至 TTL（默认 60s）仍未播报；或入队后在途超时未播报且重试窗口耗尽 |
| `listening_mode` | companion 处于 `--mic`（一直听/listening）模式，一期不支持提醒播报 |
| `no_speaker` | `--no-voice` 或音频输出设备不可用 |
| `shutting_down` | 关机中窗口（`shutdown_device` 受理后的延迟窗口），不阻塞关机、清除待播提醒 |
| `rejected` | `boxId` 与 `reminderId` 均合法，但其余业务字段校验失败（如 `scheduleId` 缺失/超长、`medName`/`doseText` 超长、`slot` 越界、渲染后播报文本非法等） |
| `duplicate` | 重复 `msgId`/`reminderId`（QoS1 重投或药盒重发），不重复播报 |

**校验与回执判定顺序**：

1. **外层/关键标识失败（直接丢弃，不回执）**：JSON 解析失败、超 4096 字节、非对象、`type` 与主题不匹配、`boxId` 非法/与主题不一致/不在白名单、`reminderId` 缺失/非法/超 64 字符 → 按 4.2 节丢弃、计数并脱敏告警，**不发布 `reminder/result`**（既无法填写合法 `reminderId`，也不应向非法或未授权的 `boxId` 回执）。
2. **`boxId` 与 `reminderId` 合法，其余业务字段失败**（如 `scheduleId` 缺失/超长、`medName`/`doseText` 超长、`slot` 越界、`scheduledTs` 非法等）→ 携带该 `reminderId` 回复 `reminder/result(result="skipped", reason="rejected")`。
3. **重复 `msgId`/`reminderId`** → 不重复播报，回复 `reminder/result(result="skipped", reason="duplicate")`。
4. **状态与播报** → 按 6.3 节优先级处理（`shutting_down` > `listening_mode` > `no_speaker` > 忙碌有限重试 > `idle` 入队）。

### 5.6 `ack`（药盒→Jetson，QoS1，不 retained，v1 启用）

药盒对 Jetson 命令的通用应答（v1 对应 `time/sync`；二期扩展至 `reminder/play`、`reminder/cancel`、`plan/set`）。

```json
{
  "schemaVersion": 1,
  "msgId": "b01-ack-0001",
  "type": "ack",
  "boxId": "box01",
  "ts": "2027-01-02T08:00:01Z",
  "cmdId": "cmd-time-0001",
  "cmd": "time.sync",
  "result": "accepted",
  "detail": {}
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `cmdId` | string | 是 | 原样回传命令的 `cmdId` |
| `cmd` | string | 是 | 对应命令的 `type`：`time.sync`（二期：`reminder.play`、`reminder.cancel`、`plan.set`） |
| `result` | string | 是 | `accepted`（已受理执行中）/ `ok`（执行完成）/ `duplicate`（重复 `cmdId`，未重复执行）/ `busy`（暂时无法执行）/ `expired`（`validUntil` 已过）/ `rejected`（载荷非法/越界）/ `unsupported`（未知命令或该能力未启用）/ `failed`（本地执行失败）；二期 `plan/set` 可扩展 `conflict`（版本冲突） |
| `detail` | object | 否 | 附加信息（如错误码、当前状态），不含敏感信息 |

### 5.7 `time/sync`（Jetson→药盒，QoS1，不 retained，v1 启用）

用于无 RTC 或时钟漂移的药盒校时。companion 在连接 broker 后对已识别 `boxId`（`XIAOYAO_MEDICINE_BOX_IDS` 白名单或合法 `status`/`heartbeat` 发现的 `boxId`）立即发送一次；检测到 `status`/`heartbeat` 中 `tsSource="unsynced"` 或收到 `event="time_skew"` 时按需补发（同一 `boxId` 短冷却，如 ≥60s 防抖）；之后按 `XIAOYAO_MEDICINE_TIME_SYNC_INTERVAL_SEC`（默认 21600s，6h）周期发送。

```json
{
  "schemaVersion": 1,
  "msgId": "cmp-time-0001",
  "type": "time.sync",
  "boxId": "box01",
  "ts": "2027-01-02T08:00:00Z",
  "epochMs": 1798876800000,
  "cmdId": "cmd-time-0001",
  "validUntil": "2027-01-02T08:05:00Z"
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `cmdId` | string | 是 | 命令幂等键 |
| `epochMs` | int | 是 | 与 `ts` 对应的 UTC Unix 毫秒时间戳（实现时由发送方按 `ts` 换算；`2027-01-02T08:00:00Z` 对应 `1798876800000`；供无 ISO 解析器的药盒固件使用） |
| `validUntil` | string | 建议 | 命令有效期，过期丢弃并回 `ack result="expired"` |

药盒收到后以 `ts` 为准校时（`epochMs` 可作备用），回 `ack`（`cmd: "time.sync"`、`result: "ok"`），**随后发布新的 retained `status` 将 `tsSource` 更新为 `"synced"`**（后续 `heartbeat.tsSource` 同步为 `"synced"`）。`tsSource` 仅在 `status` 与 `heartbeat` 中定义（二者均含可选字段 `tsSource`）；`ack` 不携带 `tsSource`。

### 5.8 `reminder/play`（Jetson→药盒，QoS1，不 retained，**预留 / 二期**）

> v1 不启用。仅在二期采用 companion 侧定时判定或需要 companion 主动触发药盒本地声光/屏幕时使用。

```json
{
  "schemaVersion": 1,
  "msgId": "cmp-play-0001",
  "type": "reminder.play",
  "boxId": "box01",
  "ts": "2027-01-02T08:00:00Z",
  "cmdId": "cmd-20270102-0800-s1",
  "reminderId": "box01-20270102-0800-s1",
  "scheduleId": "s1",
  "slot": 1,
  "displayText": "该吃药了：演示药名A 1片",
  "alert": {"sound": true, "light": true, "durationSec": 30},
  "validUntil": "2027-01-02T08:02:00Z"
}
```

字段：`cmdId`、`reminderId`、`scheduleId`、`slot`、`displayText`（≤200 字符）、`alert`（`sound`/`light`/`durationSec` 1~300）、`validUntil`。药盒须忽略 `retain=1` 命令，按 `cmdId` 去重，回 `ack`（`cmd: "reminder.play"`）。

### 5.9 `reminder/cancel`（Jetson→药盒，QoS1，不 retained，**预留 / 二期**）

> v1 不启用。用于取消当前/指定提醒（如超时或用户中止）。

```json
{
  "schemaVersion": 1,
  "msgId": "cmp-cancel-0001",
  "type": "reminder.cancel",
  "boxId": "box01",
  "ts": "2027-01-02T08:01:00Z",
  "cmdId": "cmd-cancel-0001",
  "reminderId": "box01-20270102-0800-s1",
  "validUntil": "2027-01-02T08:03:00Z"
}
```

字段：`cmdId`、`reminderId`（可选，缺省取消当前提醒）、`validUntil`。药盒回 `ack`（`cmd: "reminder.cancel"`）。

### 5.10 `plan/set`（Jetson→药盒，QoS1，不 retained，**预留 / 二期**）

> v1 不启用：v1 计划在药盒本地配置，companion 不存计划；二期由 APP 统一管理计划时经 companion 下发。

```json
{
  "schemaVersion": 1,
  "msgId": "cmp-plan-0004",
  "type": "plan.set",
  "boxId": "box01",
  "ts": "2027-01-02T07:00:00Z",
  "cmdId": "cmd-plan-0004",
  "planVersion": 4,
  "baseVersion": 3,
  "timezone": "Asia/Shanghai",
  "schedules": [
    {
      "scheduleId": "s1",
      "slot": 1,
      "time": "08:00",
      "daysOfWeek": [1, 2, 3, 4, 5, 6, 7],
      "medName": "演示药名A",
      "doseText": "1片",
      "enabled": true
    }
  ],
  "validUntil": "2027-01-02T07:05:00Z"
}
```

- 乐观并发：`baseVersion` 必须等于药盒当前 `planVersion`，否则 `ack result="conflict"` 或 `rejected` + `detail.code="version_conflict"`（实现定稿时二选一，推荐前者）。
- `schedules` 数量上限 64、整包 ≤ 4096 字节；`timezone` 为 IANA 时区名；`daysOfWeek` 1=周一…7=周日（ISO-8601）。

### 5.11 `plan/state`（药盒→Jetson，QoS1，retained=true，**预留 / 二期**）

> v1 不启用。

```json
{
  "schemaVersion": 1,
  "msgId": "b01-planstate-0004",
  "type": "plan.state",
  "boxId": "box01",
  "ts": "2027-01-02T07:00:01Z",
  "planVersion": 4,
  "appliedTs": "2027-01-02T07:00:01Z",
  "scheduleCount": 1,
  "timezone": "Asia/Shanghai",
  "sha256": "<计划内容哈希，可选>"
}
```

字段：`planVersion`、`appliedTs`、`scheduleCount`、`timezone`、可选 `sha256`；不包含完整药名列表，减少泄露。

---

## 6. companion 行为

> 本节定义后续实现 PR（`companion/medicine.py` 及对 `remote.py`/`main.py` 的小改）应遵循的行为契约；本 PR 不改代码。

### 6.1 客户端实现与依赖

- **依赖**：允许新增 **`paho-mqtt >= 2.0`**（Eclipse Paho，纯 Python，支持 MQTT 3.1.1、TLS、LWT、自动重连与后台线程；许可 EPL-2.0 / EDL-1.0，实现 PR 写入 `requirements.txt` 并按需登记第三方许可）。
- **延迟导入**：在使用 paho 的启动函数内部导入；功能默认关闭或未安装依赖时，主程序、HTTP 服务与离线 `pytest` 不受影响。启用但缺依赖 → 清晰错误日志并保持主程序运行。
- **模块与生命周期**：后续新增 `companion/medicine.py`；使用 paho 后台线程；回调线程只做解析/校验/去重 → 调用 controller 内部提交方法（非阻塞入队或快速失败）→ 发布回执；**绝不在回调中做 TTS/阻塞等待/睡眠**。有限重试由独立轻量定时机制执行，受 TTL 与关闭事件控制。断线重连退避 `reconnect_delay_set(1, 60)`；broker 不可达不阻塞主程序启动。停止时先清理重试/待播任务，再 `disconnect()`、`loop_stop()`（有超时上限），不影响远程服务与唤醒服务清理。
- **启动模式**：`--wake` 与 `--mic` 模式下在远程服务启动后按环境变量启动药盒 MQTT 服务；文字模式不启动（无语音播报链路）。`--no-voice` 时服务仍可启动并接收事件/日志，但播报提交返回 `no_speaker` 并回 `skipped(no_speaker)`。
- **默认关闭**：`XIAOYAO_MEDICINE_MQTT_ENABLE` 默认空；未启用时不连接 broker、不订阅任何主题、不新增端口/线程；`/status` 不新增字段。

### 6.2 提醒链路

```
药盒本地时钟/计划到点
  ├─ 药盒本地声光/屏幕提醒（能力允许时；可配置触发后静音/仅灯闪）
  └─ 发布 reminder/triggered（QoS1）──▶ broker ──▶ companion MQTT 线程
                                                     │ 校验/去重（msgId/reminderId）
                                                     │ 渲染播报文本（模板）
                                                     │ 提交播报（复用 play_reminder 语义与忙碌矩阵）
                                                     ├─▶ reminder/result(accepted / skipped(reason) / failed)
                                                     └─▶ 播报正常完成后 reminder/result(played)（PLAYED_RECEIPT=1）
```

- **药盒本地计划为主**：companion 不保存计划、不判定提醒时刻，只负责语音播报与回执。
- **复用 `play_reminder` 语义**：文本 trim 后 1~200 字符；`reminderId` ≤64 字符仅透传/日志；命令队列 `maxsize=1`；在途命令 TTL 5 秒；仅 `idle` 可入队；`listening`（`--mic`）/`chatting`/`reminder` 按忙碌矩阵处理；`--no-voice` 或无可用 speaker 为 `no_speaker`；关机中窗口为 `shutting_down`。HTTP `play_reminder` 路径行为与 200 语义完全不变。
- **内部提交接口**：后续实现可在 `RemoteController` 增加内部提交方法（与 `dispatch_command("play_reminder", ...)` 共享校验与入队路径），不经过 HTTP、不改 HTTP 契约与 `/status` 字段。

### 6.3 忙碌、重试与回执

**判定顺序**（收到 `reminder/triggered` 后）：

1. **外层与关键标识校验**：JSON 解析失败、超 4096 字节、非对象、`type` 不匹配、`boxId` 非法/不匹配/不在白名单、`reminderId` 缺失/非法/超长 → 直接丢弃、计数、脱敏告警，**不发布 `reminder/result`**（见 5.5 节）。
2. **去重**：重复 `msgId`/`reminderId` → 不重复播报，回 `skipped(reason="duplicate")`。
3. **其余业务字段校验失败**（`boxId` 与 `reminderId` 已合法）→ 回 `skipped(reason="rejected")`。
4. **状态判定优先级**：`shutting_down` > `listening_mode` > `no_speaker` > 忙碌（`chatting`/`reminder`/队列满）有限重试 > `idle` 入队。例如：聊天中且 `--no-voice` 时应立即回 `no_speaker`，不进入忙碌重试；关机中即使处于 `--mic` 或忙碌也只回 `shutting_down`。

| companion 状态 | 行为 | 回执 |
|---|---|---|
| `idle` 且 speaker 可用 | 入队播报（等价 `play_reminder` 已受理） | 立即 `accepted`；播报正常完成后 `played`（若 `PLAYED_RECEIPT=1`） |
| `chatting` / `reminder`（正在播报）/ 队列已满 | **有限重试**：约每 0.5s 重试，直至 `XIAOYAO_MEDICINE_REMINDER_TTL_SEC`（默认 60s）；期间变为 `idle` 则入队播报；TTL=0 表示不重试 | 入队时 `accepted`；TTL 耗尽仍未播报 → `skipped(reason="busy_timeout")` |
| `listening`（`--mic` 模式） | 一期不支持播报，**不重试、不打断监听** | 立即 `skipped(reason="listening_mode")` |
| `--no-voice` 或 speaker 不可用 | 不重试 | 立即 `skipped(reason="no_speaker")` |
| 关机中窗口（`shutdown_device` 受理后的延迟窗口） | 立即终止该提醒与待重试任务，**不阻塞关机倒计时**；关机开始/退出时清空本地待播提醒与重试任务 | 立即 `skipped(reason="shutting_down")` |
| 重复 `msgId`/`reminderId` | 不重复播报 | `skipped(reason="duplicate")` |
| `boxId` 与 `reminderId` 合法但其余业务字段校验失败 | 丢弃该提醒、计数、脱敏告警 | `skipped(reason="rejected")` |
| 外层/关键标识校验失败（解析失败、超长、`boxId` 非法、`reminderId` 缺失/非法） | 直接丢弃、计数、脱敏告警 | **不回执** |
| 已受理后播报异常或被取消（TTS/音频设备失败、`stop_conversation`/`shutdown_device` 取消等） | 记录脱敏日志 | `failed`（**不发 `played`**） |

- **`played` 回执**：`XIAOYAO_MEDICINE_PLAYED_RECEIPT` 默认 `1`。仅当播报**正常完成**（未发生异常且未被取消）时发布 `reminder/result(result="played")`，让药盒屏幕/灯可显示「小药已播报」；播报异常或被取消时只发布 `failed`，**不发 `played`**；`finally` 仅负责恢复 controller 状态（如回落播放前 mode / `end_activity`），不在此发回执。`PLAYED_RECEIPT=0` 时仅回 `accepted`。
- **入队后超时**：在途命令 5s TTL 内未被主循环消费导致丢弃时，MQTT 层在剩余重试窗口内可重新提交；窗口耗尽则回 `skipped(reason="busy_timeout")`。
- 所有回执发布到 `xiaoyao/medicine/<boxId>/reminder/result`，QoS1，不 retained；`message` 不含药名。

### 6.4 播报文本模板

- 环境变量 `XIAOYAO_MEDICINE_TTS_TEMPLATE`，默认模板：`该吃药了：{name}，{dose}` → 例：「该吃药了：演示药名A，1片」。
- 缺省回落：
  - 仅缺 `name`：使用 `该吃药了：{dose}`（如「该吃药了：1片」）；
  - 仅缺 `dose`：使用 `该吃药了：{name}`（如「该吃药了：演示药名A」）；
  - `name` 与 `dose` 均缺省：固定通用话术 **「该吃药了，请按时服药哦」**（不含药名）。
- 渲染后 trim、去除换行/控制字符、校验 1~200 字符（超 200 截断到 200 内并告警；仍非法则回 `skipped(reason="rejected")`）。
- 模板占位符仅支持 `{name}`、`{dose}`；未知占位符按字面保留并告警；模板本身为空时回落通用话术。
- 播报完全复用 `companion/tts.py` 的 `Speaker`（本地离线 VITS，经 `paplay`/`aplay`，`XIAOYAO_AUDIO_DEVICE` 生效），并沿用 `tts.py` 的文本清理，不新增音频栈。

### 6.5 状态、心跳、时间同步与命令

- **retained `status`**：启动/重连订阅后解析 retained 状态（`online`/`offline`/`error`，未知值忽略）；仅用于日志/告警与时间同步判断，不写入 `/status`。
- **心跳**：超过约 3 个心跳周期（90s）未收到且 retained `status` 非 `offline` 时记告警；不自动判离线。
- **已识别 `boxId`**：指 `XIAOYAO_MEDICINE_BOX_IDS` 白名单中的 `boxId`，以及从合法 `status`/`heartbeat`（`type`、主题与载荷 `boxId` 一致且通过白名单）发现的 `boxId`。
- **时间同步**：连接 broker 后对每个已识别 `boxId` 发送 `time/sync`（QoS1，不 retained，带 `cmdId`、`validUntil`）；收到 `status`/`heartbeat` 中 `tsSource="unsynced"` 或 `event="time_skew"` 时按需补发（同一 `boxId` 短冷却，如 ≥60s 防抖）；之后按 `XIAOYAO_MEDICINE_TIME_SYNC_INTERVAL_SEC` 周期发送。收到 `ack`（`cmd: "time.sync"`）记录结果（`ok`/`accepted`/`expired`/`unsupported` 等），重复 `cmdId` 忽略；药盒校时成功后发布新的 `status` 将 `tsSource` 更新为 `"synced"`（后续 `heartbeat.tsSource` 随之为 `"synced"`）。
- **`ack`**：解析 `cmdId`/`cmd`/`result`，仅做日志与超时统计；未知 `cmd`/`result` 忽略。

### 6.6 不落盘与日志脱敏

- **默认不落盘**：不保存用药计划、提醒内容、服药事件、去重表或统计；去重表仅内存 LRU；v1 仅转发事件与播报，服药记录/统计为二期。
- **默认脱敏**：`XIAOYAO_MEDICINE_LOG_REDACT=1` 时日志仅含 `boxId`、`type`、`msgId`、`reminderId`、`event` 名、`result`、耗时/长度等元数据，**不打印药名/剂量/`displayText` 原文**；解析失败日志最多打印类型/长度，不打印原始 payload；MQTT 用户名/密码、TLS 私钥、`XIAOYAO_REMOTE_TOKEN` 永不打印。`REDACT=0` 仅排障时临时使用。

---

## 7. ESP32 药盒侧期望行为

> 药盒固件本期不实现；以下为后续药盒端固件应满足的行为契约（具体型号/能力待药盒成型后补充）。

1. **连接与认证**：使用 `xiaoyao-box-<boxId>` clientId、MQTT 3.1.1、keepalive 30s、clean session true；从设备本地读取账号密码/CA 证书（不入日志）；TLS 8883 并校验服务器证书与主机名（联调期明文 1883 仅限可信局域网，上线前必须切 TLS）；认证失败/断网指数退避重连（1s→60s 封顶，带抖动），不刷屏。
2. **连接后动作**：注册 LWT 到 `status`（`state:"offline", reason:"lwt"`, retained, QoS1）；发布 retained `status`（`state:"online"`，含 `tsSource`、`capabilities`、`planVersion`、`protocolVersion:"1"`）；订阅自己 `boxId` 下的 `time/sync`、`reminder/result`（二期再订阅 `reminder/play`、`reminder/cancel`、`plan/set`）。
3. **心跳**：每 30s 发布 `heartbeat`（QoS0，不 retained），携带 `uptimeSec`、`batteryPercent`、`rssiDbm`、`state`、`tsSource`（能力允许时；`tsSource` 与 `status` 一致）。
4. **时间同步**：无 RTC 时连接后等待 `time/sync`；收到后以 `ts` 为准校时（`epochMs` 可作备用），回 `ack`（`cmd: "time.sync"`、`result: "ok"`），**并发布新的 retained `status` 将 `tsSource` 更新为 `"synced"`**（后续 `heartbeat.tsSource` 同步为 `"synced"`）；**未校时（`tsSource="unsynced"`）不得上报计划触发的 `reminder/triggered`**；长时间未同步可发 `time_skew` 事件（`detail.skewSec`）提示，companion 据此按需补发 `time/sync`。
5. **本地计划与提醒触发**：v1 计划保存在药盒本地并由药盒配置；到点先按能力执行本地声光/屏幕提醒（可配置 companion 播报后静音/仅灯闪，或由 `reminder/result(played)` 控制停止本地提示——具体联动待药盒能力定型），同时发布 `reminder/triggered`（QoS1，不 retained），并保持 `reminderId` 对同一 `(scheduleId, 计划时刻)` 稳定不变。
6. **命令处理**：收到任何 `retain=1` 的命令消息（`time/sync` 及二期命令）**必须丢弃并记日志**；按 `cmdId` 去重（重复回 `ack result="duplicate"`，不重复执行）；`validUntil` 过期回 `ack result="expired"`；校验失败回 `rejected`；未知命令或未启用能力回 `unsupported`；执行结果回 `ack`（`cmd` 用对应 `type`，如 `time.sync`）。
7. **retained 与 QoS1 去重**：`status` 使用 retained；其余主题不 retained；对 QoS1 重投按 `msgId`/业务键（`reminderId`、`eventId`）去重；不依赖跨主题顺序。
8. **离线期间**：Jetson/broker 不可用时本地计划与本地提醒继续工作；重连后重新发布 `status`/`heartbeat`，不补发过时的命令；未校时或恢复后按 `time/sync` 校时，避免按错误时间误触发。
9. **事件上报**：按实际传感器/能力发布 `event`（盒盖、药仓、取药确认、按键、低电量、错误/自检等），同类事件限频与去抖；不支持的能力不发送。
10. **回执消费**：订阅 `reminder/result`，可据 `accepted`/`played`/`skipped`/`failed` 更新本地灯/屏状态（如显示「小药已播报」或停止声光）；未知 `result`/`reason` 忽略。

---

## 8. 环境变量表

companion 侧配置（全部默认关闭/最小暴露；非法值告警并回落默认；凭据不写日志）：

| 环境变量 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `XIAOYAO_MEDICINE_MQTT_ENABLE` | 否 | 空（关闭） | 仅值为 `1` 时启用；其他非空值告警并保持关闭（与 `XIAOYAO_ALLOW_REMOTE_SHUTDOWN` 风格一致） |
| `XIAOYAO_MEDICINE_MQTT_HOST` | 启用时必填 | 空 | broker 主机名/IP（本地 broker 可 `127.0.0.1`）；空则不启动并记日志 |
| `XIAOYAO_MEDICINE_MQTT_PORT` | 否 | `TLS=1` 时 `8883`；`TLS=0` 时 `1883` | 1~65535；未显式设置时按 `TLS` 取默认（`TLS=1` → 8883，`TLS=0` → 1883）；非法值告警并回落对应默认 |
| `XIAOYAO_MEDICINE_MQTT_TLS` | 否 | `1`（启用） | `1` 启用 TLS 并校验证书/主机名；`0` 仅限可信局域网临时联调（启动日志显著告警），上线前必须恢复 `1` |
| `XIAOYAO_MEDICINE_MQTT_CA_CERT` | TLS 启用时必填 | 空 | CA 证书文件路径（本地文件，不入库）；缺失/不可读则 TLS 启动失败并记日志 |
| `XIAOYAO_MEDICINE_MQTT_CLIENT_CERT` / `XIAOYAO_MEDICINE_MQTT_CLIENT_KEY` | 否 | 空 | 可选 mTLS 客户端证书/私钥路径（二期可选增强，v1 默认不启用）；仅配置其一告警并忽略 |
| `XIAOYAO_MEDICINE_MQTT_USERNAME` | 启用时必填 | 空 | MQTT 用户名（与 `XIAOYAO_REMOTE_TOKEN` 独立）；启用时缺失则记错误日志并拒绝启动 MQTT 服务（主程序继续运行） |
| `XIAOYAO_MEDICINE_MQTT_PASSWORD` | 启用时必填 | 空 | MQTT 密码；**不写日志/不写错误消息**；从环境变量或 `0600` 本地文件加载；启用时缺失（或仅配置用户名/密码其一）则记错误日志并拒绝启动 MQTT 服务（主程序继续运行） |
| `XIAOYAO_MEDICINE_MQTT_CLIENT_ID` | 否 | `xiaoyao-companion` | 唯一 clientId；重复实例会被 broker 踢下线并记告警 |
| `XIAOYAO_MEDICINE_BOX_IDS` | 否 | 空（接受任意合法 `boxId`，启动告警） | 逗号分隔白名单（如 `box01` 或 `box01,box02`）；非法 `boxId` 告警并忽略；生产建议显式配置 |
| `XIAOYAO_MEDICINE_REMINDER_TTL_SEC` | 否 | `60` | 忙碌时提醒重试/排队总时长（建议 0~300；`0` = 不重试立即 `skipped(busy_timeout)`）；非法值告警并回落默认 |
| `XIAOYAO_MEDICINE_TTS_TEMPLATE` | 否 | `该吃药了：{name}，{dose}` | 播报模板，占位符仅 `{name}`、`{dose}`；渲染后 1~200 字符；空则回落通用话术 |
| `XIAOYAO_MEDICINE_PLAYED_RECEIPT` | 否 | `1` | 是否在播报结束后回 `reminder/result(played)`；`0` 仅回 `accepted` |
| `XIAOYAO_MEDICINE_LOG_REDACT` | 否 | `1` | 脱敏日志：不打印 `medName`/`doseText`/`displayText` 原文，仅打印 `boxId`/`type`/`msgId`/`reminderId`/结果；`0` 才输出原文（排障用，不建议长期开） |
| `XIAOYAO_MEDICINE_TIME_SYNC_INTERVAL_SEC` | 否 | `21600`（6h） | 连接后立即同步一次，之后按间隔；非法值告警并回落默认 |

常量（非环境变量）：

| 常量 | 值 | 说明 |
|---|---|---|
| 主题前缀 | `xiaoyao/medicine` | 固定，与 `xiaoyao/power` / `xiaoyao/power/#` 分离 |
| `KEEPALIVE_SEC` | `30` | MQTT keepalive |
| `QOS` | `1` | 命令/状态/事件/回执默认 QoS（心跳 QoS0） |
| `MAX_PAYLOAD_BYTES` | `4096` | 单条 JSON 上限（UTF-8） |
| `DEDUPE_CACHE_SIZE` | `64` | 内存去重表条数 |
| `DEDUPE_WINDOW_SEC` | `600` | 去重窗口（10 分钟） |
| `CLIENT_ID_RESERVED` | `xiaoyao-companion` | companion 默认 clientId；药盒为 `xiaoyao-box-<boxId>` |

---

## 9. 隐私与安全边界

1. **健康/用药数据属敏感信息**：仅限局域网内 Jetson 与药盒之间的 MQTT（本地 broker + TLS），不经云端、不出局域网。
2. **默认关闭**：`XIAOYAO_MEDICINE_MQTT_ENABLE` 默认空；未启用时不连接 broker、不订阅、不新增端口/线程。
3. **默认不落盘**：不保存用药计划/提醒内容/服药事件；去重表仅内存；`/status` 不新增字段；记录/统计与保留期待二期另行设计（本地最小化、`0600`、保留期可配、可清除）。
4. **日志脱敏**（默认 `LOG_REDACT=1`）：仅元数据，不打印药名/剂量/`displayText` 原文；MQTT 用户名/密码、TLS 私钥、`XIAOYAO_REMOTE_TOKEN` 永不打印；原始 payload 不打印。
5. **凭据分离**：MQTT 用户名/密码与 `XIAOYAO_REMOTE_TOKEN` 独立；mosquitto 密码哈希存储、属主 `mosquitto:mosquitto`、权限 `0600`；CA 私钥/证书不入库、不写文档；真实 IP/凭据只在本地配置。
6. **输入不可信**：所有 MQTT 载荷按 4.2 校验（大小、类型、白名单、长度、时间戳），不信任药盒上报内容；`medName`/`doseText` 仅作为文本渲染进 TTS（经 `tts.py` 清理），不得用作文件路径/环境变量/命令/日志注入。
7. **命令防重放**：命令主题不 retained；药盒忽略 `retain=1` 命令；`cmdId` 去重 + `validUntil` 过期拒绝 + clean session 不补发。
8. **ACL 最小权限**：药盒账号仅能读写自己 `boxId` 的主题，不能读写 `xiaoyao/power` / `xiaoyao/power/#`、不能订阅 `#`；companion 账号不触碰 `xiaoyao/power` / `xiaoyao/power/#`。
9. **与远程关机解耦**：药盒事件不能触发关机/开机；关机中窗口立即跳过提醒且不阻塞关机；药盒无法通过 MQTT 修改 companion 的 token/配置。
10. **传输安全底线**：仅限可信局域网；默认 TLS 8883 + 单向证书校验 + 用户名密码 + ACL；一期联调明文 1883 仅临时使用并在上线前切 TLS；密码随机且不入库。

---

## 10. 部署与运维要点（占位示例，不含真实凭据/IP）

> 以下命令与配置为部署步骤占位，实际值（`<...>`）由部署者在本地填写；任何真实密码、私钥、证书、IP 不入库、不写文档。

### 10.1 安装与 systemd 系统服务

```bash
sudo apt update && sudo apt install -y mosquitto mosquitto-clients
# mosquitto 以系统服务运行：开机自启，独立于用户会话/Linger
sudo systemctl enable --now mosquitto
```

### 10.2 生成自签 CA 与服务器证书（占位）

CA 私钥保存在独立的 root 仅可读目录（`/root/xiaoyao-ca/`），**不放入 broker 读取的证书目录**；`/etc/mosquitto/certs` 等 broker 读取的目录/文件属主为 `mosquitto:mosquitto`，确保 `mosquitto.service` 启动与重载时可读取。

```bash
# 目录与属主：CA 目录仅 root 可读（0700）；broker 证书目录 mosquitto 可读（0750）
sudo install -d -o root -g root -m 0700 /root/xiaoyao-ca
sudo install -d -o mosquitto -g mosquitto -m 0750 /etc/mosquitto/certs

# 1) 自签 CA（离线/本地生成；CA 私钥仅签发使用，不入库、不放在 broker 目录）
#    X.509 v3 扩展：basicConstraints=critical,CA:TRUE 与 keyUsage=critical,keyCertSign,cRLSign
sudo openssl req -x509 -newkey rsa:4096 -nodes -days 3650 \
  -keyout /root/xiaoyao-ca/<CA_KEY> -out /root/xiaoyao-ca/<CA_CERT> \
  -subj "/CN=xiaoyao-medicine-ca" \
  -addext "basicConstraints=critical,CA:TRUE" \
  -addext "keyUsage=critical,keyCertSign,cRLSign"

# 2) 服务器私钥与证书请求（SAN 填 Jetson 局域网 IP/主机名；CSR 放 CA 目录）
sudo openssl genrsa -out /etc/mosquitto/certs/<SERVER_KEY> 2048
sudo openssl req -new -key /etc/mosquitto/certs/<SERVER_KEY> \
  -out /root/xiaoyao-ca/<SERVER_CSR> -subj "/CN=<JETSON_HOST>"

# 3) 用 CA 签发服务器证书（X.509 v3 扩展：CA:FALSE / keyUsage / EKU=serverAuth / SAN）
sudo openssl x509 -req -in /root/xiaoyao-ca/<SERVER_CSR> \
  -CA /root/xiaoyao-ca/<CA_CERT> -CAkey /root/xiaoyao-ca/<CA_KEY> \
  -CAcreateserial -out /etc/mosquitto/certs/<SERVER_CERT> -days 825 \
  -extfile <(printf "basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=IP:<JETSON_LAN_IP>,DNS:<JETSON_HOST>\n")

# 4) 仅将 CA 证书（公钥部分，非私钥）复制到 broker 目录；CA 证书同时分发给 companion 与药盒
sudo install -o mosquitto -g mosquitto -m 0640 /root/xiaoyao-ca/<CA_CERT> /etc/mosquitto/certs/<CA_CERT>

# 5) 属主/权限核对与收紧：证书/私钥归 mosquitto；CA 私钥仅留在 /root/xiaoyao-ca/
sudo chown -R mosquitto:mosquitto /etc/mosquitto/certs
sudo chmod 0750 /etc/mosquitto/certs
sudo chmod 0600 /etc/mosquitto/certs/<SERVER_KEY> /root/xiaoyao-ca/<CA_KEY>
sudo chmod 0640 /etc/mosquitto/certs/<SERVER_CERT> /etc/mosquitto/certs/<CA_CERT>
```

> 证书含完整 X.509 v3 扩展（CA 的 `basicConstraints`/`keyUsage`，服务器证书的 `basicConstraints`/`keyUsage`/`extendedKeyUsage=serverAuth`/`subjectAltName`），以兼容 Python 3.13+ 默认严格证书校验（`ssl.VERIFY_X509_STRICT`）与 ESP32 mbedTLS 校验证书链。

### 10.3 账号与 ACL（占位）

```bash
# 密码哈希存储（不存明文）；属主调整为 mosquitto 服务用户、权限 0600，否则 broker 无法读取
sudo touch /etc/mosquitto/passwd
sudo mosquitto_passwd -b /etc/mosquitto/passwd xiaoyao-companion '<STRONG_PASSWORD_1>'
sudo mosquitto_passwd -b /etc/mosquitto/passwd box-box01 '<STRONG_PASSWORD_2>'
# 新增药盒：sudo mosquitto_passwd -b /etc/mosquitto/passwd box-<boxId> '<STRONG_PASSWORD>'
sudo chown mosquitto:mosquitto /etc/mosquitto/passwd
sudo chmod 0600 /etc/mosquitto/passwd
```

`/etc/mosquitto/aclfile`（属主 `mosquitto:mosquitto`，权限 `0600`，示例）：

```text
# companion：读药盒状态/事件/触发/ack，写回执/时间同步（二期再开放 play/cancel/plan）
user xiaoyao-companion
topic read  xiaoyao/medicine/+/status
topic read  xiaoyao/medicine/+/heartbeat
topic read  xiaoyao/medicine/+/event
topic read  xiaoyao/medicine/+/reminder/triggered
topic read  xiaoyao/medicine/+/ack
topic write xiaoyao/medicine/+/reminder/result
topic write xiaoyao/medicine/+/time/sync
# 二期预留（v1 注释）：
# topic write xiaoyao/medicine/+/reminder/play
# topic write xiaoyao/medicine/+/reminder/cancel
# topic write xiaoyao/medicine/+/plan/set
# topic read  xiaoyao/medicine/+/plan/state

# 药盒 box01：仅能读写自己 boxId 下的主题
user box-box01
topic write xiaoyao/medicine/box01/status
topic write xiaoyao/medicine/box01/heartbeat
topic write xiaoyao/medicine/box01/event
topic write xiaoyao/medicine/box01/reminder/triggered
topic write xiaoyao/medicine/box01/ack
topic read  xiaoyao/medicine/box01/reminder/result
topic read  xiaoyao/medicine/box01/time/sync
# 二期预留（v1 注释）：
# topic read  xiaoyao/medicine/box01/reminder/play
# topic read  xiaoyao/medicine/box01/reminder/cancel
# topic read  xiaoyao/medicine/box01/plan/set
# topic write xiaoyao/medicine/box01/plan/state

# 既有 ESP32 远程开机账号（示例，不在本协议范围；禁止访问 xiaoyao/medicine/#）
# user esp32-power
# topic write xiaoyao/power/status
# topic read  xiaoyao/power
```

```bash
# ACL 文件属主/权限（与密码文件一致，broker 服务用户可读）
sudo chown mosquitto:mosquitto /etc/mosquitto/aclfile
sudo chmod 0600 /etc/mosquitto/aclfile
```

**所有权/权限核对命令**（部署或重载配置前执行，确保 broker 用户可读、CA 私钥不可读）：

```bash
sudo ls -ld /root/xiaoyao-ca /etc/mosquitto/certs
sudo ls -l /etc/mosquitto/certs /etc/mosquitto/passwd /etc/mosquitto/aclfile
sudo namei -l /etc/mosquitto/certs/<SERVER_KEY>
sudo -u mosquitto head -c1 /etc/mosquitto/certs/<SERVER_KEY> >/dev/null && echo "OK: server key readable by mosquitto"
sudo -u mosquitto head -c1 /etc/mosquitto/certs/<SERVER_CERT> >/dev/null && echo "OK: server cert readable by mosquitto"
sudo -u mosquitto head -c1 /etc/mosquitto/certs/<CA_CERT> >/dev/null && echo "OK: ca cert readable by mosquitto"
sudo -u mosquitto head -c1 /etc/mosquitto/passwd >/dev/null && echo "OK: passwd readable by mosquitto"
sudo -u mosquitto head -c1 /etc/mosquitto/aclfile >/dev/null && echo "OK: aclfile readable by mosquitto"
sudo -u mosquitto head -c1 /root/xiaoyao-ca/<CA_KEY> >/dev/null 2>&1 && echo "ERROR: CA key readable by mosquitto" || echo "OK: CA key not readable by mosquitto"
```

### 10.4 mosquitto 配置（占位，`/etc/mosquitto/conf.d/medicine.conf`）

确认 `/etc/mosquitto/mosquitto.conf` 包含 `include_dir /etc/mosquitto/conf.d`（Debian/Ubuntu 默认包含；若被修改需显式 include 或把配置并入主配置）。

```conf
# 默认 per_listener_settings false：allow_anonymous / password_file / acl_file 为全局设置，对所有 listener 生效。
# 若改为 per_listener_settings true，须为每个 listener 分别配置认证与 ACL。

# 生产：TLS 8883（可仅绑定局域网地址并配合防火墙）
listener 8883
allow_anonymous false
password_file /etc/mosquitto/passwd
acl_file /etc/mosquitto/aclfile
cafile   /etc/mosquitto/certs/<CA_CERT>
certfile /etc/mosquitto/certs/<SERVER_CERT>
keyfile  /etc/mosquitto/certs/<SERVER_KEY>
tls_version tlsv1.2
# 日志记录连接/认证失败（不含密码）
log_type error
log_type warning
log_type notice

# 一期联调临时明文（仅可信局域网；上线前禁用/删除本段并切回 TLS）
# 默认 per_listener_settings false 时 allow_anonymous/password_file/acl_file 全局生效，此 listener 自动沿用
# listener 1883 0.0.0.0
```

修改后重启并检查状态：`sudo systemctl restart mosquitto && sudo systemctl status mosquitto`。

### 10.5 联调与验证清单

- [ ] 账号与 ACL 正/负向验证（使用 `mosquitto_sub`/`mosquitto_pub` + `--cafile` + 用户名密码）：companion 账号可订阅药盒频道并发布 `time/sync`；`box-box01` 只能读写 `box01` 主题；**负向**：`box-box01` 写 `xiaoyao/power` 被拒、`box01` 读写 `box02` 被拒、匿名被拒、无/错误证书被拒、明文连 TLS 端口被拒。
- [ ] 模拟药盒：发布 retained `status online`、周期 `heartbeat`、`event`、`reminder/triggered`；观察 companion 脱敏日志、喇叭播报文本、`reminder/result(accepted/played/skipped)` 正确。
- [ ] `--wake` + `XIAOYAO_MEDICINE_MQTT_ENABLE=1`：连接日志不含密码；`/api/v1/status` 与 v1.3 一致无回归；`--mic` 下触发回 `skipped(listening_mode)`；聊天中触发在对话结束后补播（或 TTL 超时 `busy_timeout`）；关机中触发回 `skipped(shutting_down)` 且关机延迟不受影响。
- [ ] 断网/重连：停止 broker 或断 Wi-Fi 后 companion 退避重连不阻塞主循环；恢复后自动重连并收到 retained `status`；药盒断开后 LWT 在 `status` 上出现 `offline` retained，重连后恢复 `online`；重启 Jetson 后 companion 启动即读到 retained `status`。
- [ ] 时间同步：无 RTC 药盒连接后收到 `time/sync` 并回 `ack`（`result: "ok"`），随后发布新 `status`，`tsSource` 由 `unsynced` 变为 `synced`（`heartbeat.tsSource` 同步）；未校时不上报计划触发。
- [ ] 安全自查：进程/日志/仓库无明文密码与私钥；环境变量或 `0600` 文件权限正确；`XIAOYAO_MEDICINE_MQTT_TLS=0` 时启动日志有显著告警。
- [ ] 权限与服务：按 10.3 节命令核对 `/etc/mosquitto/certs`、`passwd`、`aclfile` 属主为 `mosquitto:mosquitto` 且 broker 用户可读、`/root/xiaoyao-ca/<CA_KEY>` 对 broker 用户不可读；`sudo systemctl restart mosquitto` 与 `SIGHUP` 重载均成功。
- [ ] 资源：mosquitto + companion 在数连接下内存/CPU 低且稳定。

### 10.6 运维注意

- 用户服务 `Linger=no` 的已知问题只影响用户级服务；mosquitto 以系统服务运行，开机自启不受影响。companion 本身的开机自启（如需）由部署侧另行配置。
- 证书轮换、密码更换在维护窗口进行，更新后重启 broker 并重连客户端；CA 私钥始终留在 `/root/xiaoyao-ca/`（`root:root 0700`），不复制到 broker 证书目录。
- broker 日志关注认证失败/连接异常；不记录密码；异常高频重试通常意味着凭据或证书不一致。
- 多药盒时每盒独立账号（`box-<boxId>`）与 ACL 条目，clientId 与 `boxId` 一一对应。

---

## 11. 二期与待药盒成型事项

| 项 | 状态 | 说明 |
|---|---|---|
| 药盒型号/固件/硬件能力（Wi-Fi、RTC、本地计划、蜂鸣器/LED/屏幕、传感器） | **待药盒成型后补充** | 药盒仍在搭建中（ESP32 开发板，独立设备）；`status.capabilities` 与 `event` 实际取值待定；本期不做药盒端固件 |
| `plan/set`、`plan/state`、APP 统一管理计划 | **二期预留** | 需新增配套 HTTP 接口与手机端改动；实现前 plan 在药盒本地配置 |
| `reminder/play`、`reminder/cancel` | **二期预留** | 仅在 companion 侧定时判定或需要主动触发/取消药盒本地提醒时启用 |
| 服药记录/漏服统计与存储 | **二期** | v1 不落盘；二期确定保留期、存储位置、加密与清除方式 |
| mTLS 客户端证书 | **可选二期** | 已预留 `XIAOYAO_MEDICINE_MQTT_CLIENT_CERT` / `_CLIENT_KEY` |
| 手机 APP 展示药盒状态 | **二期** | v1 不改 `/api/v1/status` 等 HTTP 契约，手机不展示药盒状态 |
| 多药盒联调 | **硬件到位后** | 协议与 ACL 天生支持多盒；v1 先验证单盒 `box01` |
| 药盒触发后的本地声光联动细化（静音/灯闪、由 `reminder/result(played)` 控制） | **待药盒成型** | 协议已支持回执，具体行为按药盒能力与体验确认 |
| `paho-mqtt >= 2.0` 写入 `requirements.txt` 与第三方许可登记 | **实现 PR** | 已获准新增该依赖；本 PR 不改依赖 |
| 双模式与故障转移、companion 本地云端角色、与阿里云双向同步、药盒离线缓存补传 | **演进（第 13 节）** | 详见第 13 节「双模式与同步（演进：已确认原则 + 待细化）」：已确认演进原则与待细化工程细节；v1 仍按本表与第 1~12 节执行 |

---

## 12. 与 HTTP 协议的关系

- 本文档与 `docs/protocol.md` v1.3（Jetson ↔ 手机 HTTP REST `/api/v1`）是**两份独立协议**：传输、受众、错误模型与版本节奏均不同。
- 药盒 MQTT 协议**不修改** `/api/v1` 的任何端点、字段、错误码、忙碌矩阵与 `GET /api/v1/status` 响应；HTTP 的 `play_reminder` 外部行为（200 仅表示已受理、409/503 语义等）完全不变。
- companion 内部仅将 `reminder/triggered` 复用到现有 `play_reminder` 的播报与忙碌语义上；这是内部实现协作，不新增也不改变 HTTP 契约。
- `docs/protocol.md` 仅在文档中增加一行指向本文档的交叉引用；手机端无需任何改动。

---

## 13. 双模式与同步（演进：已确认原则 + 待细化）

> **分层状态说明**：
> - **第 1~12 节**：v1.0 已定稿基线（不变），不因本节改动。
> - **本节（第 13 节）**：主人 2027-01-02 已确认的演进原则（见 13.1，**已拍板，不再标待确认**）及按此原则展开的方案；具体接口、字段、容量、参数默认值与安全细项待第 13.9 节细化。
> - 新主题、新字段、新接口与新开关均为演进/候选，待细化确认后以 v1.x 兼容扩展、v2 新版本或独立扩展文档（如 `docs/protocol-medicine-sync.md`）落地，并由后续 PR 实现；**先不写实现代码**。

### 13.1 演进目标与已确认原则

在保持 v1.0 局域网 MQTT 基线可用的前提下，主人 2027-01-02 已确认以下演进原则：

| 编号 | 已确认原则 | 说明 |
|---|---|---|
| C-1 | **双向同步与冲突裁决** | 陪伴机器人本地与阿里云采用**双向同步**；以事件原始时间戳/版本为准，**药盒为数据源**；同步冲突按**最新 `ts` 取胜（Last-Write-Wins）**并记录**脱敏冲突日志**（仅 ID/双方 `ts`/胜出方/版本等元数据，不打印药名原文）；依赖 NTP/`time/sync` 保证时间一致；`ts` 相等时的 tie-breaker、日志保留期等待细化（见 13.9） |
| C-2 | **自动故障转移** | 药盒检测到与阿里云失联时自动切换备端点（陪伴机器人）：**连续 3 次心跳/请求失败或约 10~30 秒超时即切换**（失败次数与超时参数可配，默认超时在 10~30 秒范围内按联调确定） |
| C-3 | **恢复后自动回切** | 主端点恢复联网/探测可达后，**自动回切到阿里云主端点**（回切触发判定、滞回/冷却参数待细化） |
| C-4 | **断云期间 companion 替代云端** | 与阿里云断开期间，companion 接收药盒数据并本地存储/查询/语音播报提醒；恢复联网后与阿里云同步（companion 作为本地云端 + 云同步桥接） |
| C-5 | **离线缓存与增量补传** | 药盒可脱离陪伴机器人独立工作；独立期间本地缓存**至少 7 天事件**，按 **FIFO 顺序**补传，按 **`msgId` 幂等去重**，**连上陪伴机器人即增量补传**，不丢数据 |
| C-6 | **本地云端服务形态** | companion 侧「本地云端」功能作为 **companion 内模块**实现（与 `companion/medicine` 集成），不新增独立常驻服务进程 |
| C-7 | **数据模型对齐** | 优先复用/对齐 `iot-smart-medicine-box` 现有 Flask+MQTT 后端协议与数据模型（事件/计划/服药记录/OCR 等），在其上扩展陪伴机器人本地化 |
| C-8 | **主/备端点** | 局域网 Wi-Fi；主端点 = 阿里云 MQTT/HTTP，备端点 = Jetson 本地 broker/服务；药盒可配置主/备端点，失联自动切换、恢复自动回切 |
| C-9 | **手机端** | **v1 暂不改手机端**（仅本地存储/查询/语音播报；不改 `/api/v1` 与 `mobile/`），手机端查看/管理后续再扩展 |

> 注：C-1~C-9 为已确认原则；其对应的接口字段、默认参数、容量上限与安全细项见 13.9，不再将已确认原则列为待确认或提供与原则冲突的备选。

### 13.2 双模式运行模型

| 模式 | 药盒连接端点 | 数据流向 | companion 角色 | 说明 |
|---|---|---|---|---|
| **独立模式（主端点，正常默认）** | 阿里云 MQTT broker + Flask HTTP | 药盒 → 阿里云（事件/状态/OCR 上传，药盒为数据源）；阿里云 → 药盒（已确认计划）；阿里云 ⇄ companion（双向同步） | 经阿里云与本地互相同步事件/计划（见 13.4）；若同局域网且云端可达，药盒默认不切换 | 药盒可脱离陪伴机器人独立工作；本地提醒不依赖网络 |
| **陪伴模式（备端点，故障转移）** | Jetson 本地 mosquitto + companion 内本地服务 | 药盒 → companion（事件/状态/增量补传）；companion → 药盒（时间同步/回执/可选计划/命令）；companion ⇄ 阿里云（联网时双向同步） | **替代云端角色**：接收、校验、本地存储、本地查询、语音提醒与回执；联网时作为与阿里云双向同步的桥接 | 在云端失联时自动进入；恢复联网后自动回切阿里云主端点 |

- 药盒**本地计划与本地声光/屏幕提醒在两种模式下均独立工作**；连接端点只影响数据同步与 companion 语音播报/回执。
- 正常默认仍是「独立模式走阿里云」；陪伴模式是**失联自动故障转移**的结果；恢复联网后**自动回切阿里云主端点**（C-2/C-3，细节见 13.3）。
- 陪伴模式下 companion 从 v1 的「默认不落盘、不存计划、只播报」演进为「**本地存储/查询/语音播报 + 计划与事件同步**」，由 companion 内模块实现（C-6）；具体落盘范围、默认开关与保留期见 13.9 待细化。

### 13.3 主/备端点配置与自动故障转移

**端点配置（药盒侧；凭据/配对细节待细化，见 13.7、13.9）**：

| 端点 | 协议/入口 | 凭据与安全 | 说明 |
|---|---|---|---|
| 主端点（阿里云） | MQTT（现有 `medbox/<device_id>/...`）或扩展的云同步 MQTT/HTTP；HTTP Flask 接口（现有 `/events`、`/api/med/confirmed`、`/med/upload`，后续可扩展 HTTPS/鉴权/批量同步接口） | 设备级云端凭据/证书（与备端点独立；不入库、不打印日志）；公网/跨网段需 TLS/HTTPS 或可信网络通道 | 与 `iot-smart-medicine-box` 现有 CloudUploader/MqttClient 对齐 |
| 备端点（Jetson 本地） | v1 局域网 MQTT `xiaoyao/medicine/<boxId>/...`（TLS 8883 + 用户名密码 + 按 `boxId` ACL）；可选本地 HTTP 批量补传/查询服务 | 每药盒独立 `box-<boxId>` 账号、自签 CA；配对时下发/配置；与云端凭据完全分离 | 沿用 v1.0 安全基线；本地 broker 需对局域网接口可达并配防火墙 |

**药盒侧自动故障转移（主/备切换由药盒发起）**：

1. **端点配置**：药盒本地可配置主端点与备端点（地址、端口、TLS/CA、独立凭据、`boxId`/`device_id`）、优先级、探测超时/失败阈值/回切参数；默认 `primary_preferred`（主可用时优先主，主失联自动切备，恢复后自动回切主；参数可配）。
2. **失联判定（已确认，C-2）**：主端点检测结合 MQTT 连接状态/keepalive/心跳/重连结果与 HTTP 心跳/请求结果；**连续 3 次心跳/请求失败或约 10~30 秒超时即判定主端点失联并切换备端点**。失败次数（默认 3 次）与超时（默认在 10~30 秒范围内，具体默认值按联调确定）均支持配置；单次抖动不切换；Wi-Fi 断线时先等待网络恢复，不盲目切换。
3. **切换**：主失联 → 连接备端点（本地 broker/HTTP）→ 发布 retained `status online`（按 v1 格式）、完成 `time/sync` 校时、触发离线补传握手（13.5）与可选计划同步；药盒本地提醒不中断。
4. **回切（已确认，C-3）**：**恢复联网后自动回切到阿里云主端点**。主端点恢复探测（周期 + 退避/抖动）连续成功达阈值后自动回切；回切前尽量完成待补传/游标确认，重复数据按 `msgId`/稳定 `eventId` 幂等去重；需滞回与冷却避免主备抖动（回切探测周期、成功阈值、滞回/冷却参数待细化，见 13.9）。
5. **防抖与失败处理**：切换冷却、指数退避、最大重试、本地状态指示与日志（脱敏）；主备均不可达时继续本地缓存（13.5）。

**companion 侧配合**：

- 本地 mosquitto 与必要的本地服务对局域网可达（TLS/ACL/防火墙），能接收药盒在备端点上的状态、事件、回执与补传；保留 v1 retained `status`/LWT/心跳/时间同步语义。
- 支持配对与端点配置管理（见 13.7）：将备端点地址、CA、账号/ACL、`boxId`/`device_id` 绑定关系下发给药盒；记录药盒当前端点模式/在线状态（可用于本地查询与运维）。
- companion 自身记录与阿里云的连通状态：云端不可达时只本地工作并排队待同步；云端恢复后按 13.4 双向同步（与药盒自动回切主端点相互独立）。
- companion 不主动争抢主端点；切换与回切由药盒发起的规则不变，companion 仅承接备端点连接与数据面。
- 本地云端职责由 **companion 内模块（与 `companion/medicine` 集成）** 承担（C-6），不新增独立常驻服务进程。

### 13.4 companion 作为本地云端 + 与阿里云同步桥接

**陪伴模式下的本地云端职责**：接收并校验药盒事件/提醒/状态与补传批次；本地持久化（事件、提醒结果、计划、可选 OCR 草稿/元数据、同步状态）；提供本地存储与查询（内部统计/查询接口）；提醒链路沿用 v1（复用到现有 `play_reminder` 播报与 `reminder/result` 回执）；与阿里云双向同步桥接（联网时）。**该「本地云端」服务作为 companion 内模块实现（与 `companion/medicine` 集成），不新增独立常驻服务进程（C-6）**。

**同步内容与方向（已确认双向同步 C-1；接口字段细节见 13.9）**：

| 数据类 | 方向（已确认双向） | 触发 | 冲突/去重（已确认按最新 `ts` 取胜 + 脱敏冲突日志） |
|---|---|---|---|
| 服药/提醒事件（`reminded`、`taken`、`missed`、`refill`、设备事件等） | **双向同步**：companion 本地与阿里云互相同步；药盒为数据源（事件以原始时间戳/版本为准）；陪伴模式下药盒 → companion → 阿里云；独立模式下药盒直传阿里云，companion 经阿里云双向同步/增量镜像 | 连接恢复/事件驱动近实时/周期兜底/手动；断点续传按游标 | 按 **`msgId` 幂等去重**（并保留稳定 `eventId` 作为跨端业务幂等键，`(device_id/boxId, msgId/eventId)` 唯一约束，重复上报幂等不重复入库/不重复提醒）；同业务键内容冲突按**最新 `ts` 取胜**，并记录**脱敏冲突日志**（仅 ID/双方 `ts`/胜出方/版本等元数据，不打印药名原文）；`ts` 相等时 tie-breaker 待细化 |
| 用药计划（`drafts` / `plan`） | **双向同步**：已生效计划/数据的变更在 companion 本地与阿里云互相同步（药盒为数据源；计划变更以原始时间戳/版本为准）；阿里云确认计划经 companion 缓存/备用并可经 `plan/set` 下发药盒（启用后） | 云端确认（人工确认闸门）后推送/轮询；重连后双向同步 | 保留云端 `pending → confirmed` 人工确认闸门：`pending` 草稿不生效、不作为计划下发；**已生效计划/数据的冲突按最新 `ts` 取胜**并记录脱敏冲突日志；`planVersion`/`baseVersion` 可作为版本辅助字段；`plan/state` 反馈实际生效版本；`ts` 相等时 tie-breaker 待细化 |
| OCR 草稿/说明书 | 药盒/手机 → 阿里云 `/med/upload`（现有）；companion 是否缓存草稿/代理上传待细化 | 云端可达时上传；断网时药盒缓存待传（原图配额待细化） | 保留云端 `pending → confirmed` 人工确认闸门；`pending` 草稿不得作为计划下发；默认不建议 companion 存原图 |
| 药品知识库 | 建议不同步（云端只读参考）；是否向 companion 开放查询待细化 | — | 云端 `knowledge.db` 为准 |
| 设备状态/电量 | 药盒 → 各端点；可选同步云端供网页状态 | 连接/状态变化/心跳 | 以最新状态为准；离线以 LWT/心跳判断 |

- **冲突裁决（已确认，C-1）**：companion 本地与阿里云双向同步时，数据冲突统一**按最新 `ts`（UTC 时间戳）取胜（Last-Write-Wins）**，并记录**脱敏冲突日志**；冲突日志字段建议仅含 `boxId`/`msgId`/`eventId`/双方 `ts`/胜出方/版本等元数据，不打印药名/剂量/原文，日志保留期与存储位置待细化（见 13.9）。该规则依赖 NTP 与 `time/sync` 保证各端时间一致；`ts` 相等时的 tie-breaker 待细化。
- **药盒为数据源（C-1）**：事件以药盒产生的原始时间戳/版本为准，companion 与阿里云作为同步对端，不以接收时间覆盖原始时间；接收时间仅作审计/排序辅助。
- **触发与断点续传**：连接/启动/恢复联网时立即同步 + 事件驱动 + 周期兜底 + 手动/运维触发；为事件与计划分别维护增量游标（`cursor`/`last_sync_at`）与重试退避；批量上传/拉取有上限（条数/字节数待细化）；同步状态与失败原因可查（脱敏）。现有云端 `/api/events` 仅按日期/最近 100 条且无幂等键，需云端扩展增量/批量/幂等接口（见 13.6 待补项）。
- **跨仓库边界**：阿里云 Flask+MQTT 后端位于 `iot-smart-medicine-box` 仓库；companion 只通过双方约定的 HTTP/MQTT 接口同步，不直接读写云端 SQLite/文件；云端接口与字段扩展需该仓库配套 PR，凭据与安全策略待细化确认。

### 13.5 离线缓存、补传与增量同步（药盒 → companion）

- **药盒离线缓存（已确认，C-5）**：独立工作期间（云端/companion 均不可达或已切换到备端点但待补传）在药盒本地持久化缓存服药/提醒/事件/待上传 OCR 等；**至少保留 7 天事件**；每条事件带 `msgId`（补传幂等键）与稳定的 `eventId`（跨端业务幂等键，同一事件重发/补传/多端同步保持不变），并记录同步状态（是否已同步云端/companion）、本地序号与时间源（`tsSource`）。超过 7 天的容量上限、存储介质、满时策略（不静默丢弃未同步数据、满时告警并优先保留未同步记录）等待细化（见 13.9）。
- **补传触发（已确认，C-5）**：**连上陪伴机器人即增量补传**——药盒与 companion 建立备端点连接（CONNACK 成功、状态交换、时间同步）后立即发起补传握手；之后实时事件推送 + 周期对账；重连/恢复/companion 重启后按游标续传；companion 可请求从指定游标/时间范围重传。
- **批次与顺序（已确认 FIFO + 细节待细化，C-5）**：按 **FIFO（先入先出）顺序**补传（按事件入队顺序/原始时间戳升序；批次大小、批次字段 `batchId`/序号/游标范围/摘要与状态/诊断/OCR 的穿插顺序待细化）；companion **先落盘事务提交再回 ack**（含已确认游标/`msgId` 列表），药盒收到 ack 后推进本地同步游标并标记；支持断点续传与重复批次幂等 ack；未校时事件保留原始 `ts`/`tsSource` 与序号并先 `time/sync` 校时；补传期间新事件可并行实时推送。
- **载体候选（待细化）**：① 新增 MQTT 补传主题（如 `xiaoyao/medicine/<boxId>/sync/...`，v1.x 兼容新增或 v2，需注意 4KB 载荷上限可分包）；② companion 内模块提供的本地 HTTP 批量补传/查询接口（适合较大批次/图片，需独立鉴权与 TLS/局域网限制）；建议实时轻量事件走 MQTT、历史批量补传可评估本地 HTTP。
- **幂等与一致（已确认按 `msgId` 幂等去重，C-5）**：补传与同步链路按 **`msgId` 幂等去重**（同时保留稳定 `eventId` 作为跨端业务幂等键）；同一事件既被云端收到又被补传到 companion 时，companion/同步桥接按 `msgId`/`eventId` 去重；药盒本地缓存清理须在收到 companion ack（及保留期策略允许）后进行，避免丢数据。

### 13.6 数据模型对齐草案（`iot-smart-medicine-box`）

> 本节基于对 `liyong0310/iot-smart-medicine-box` 仓库（只读查看，main HEAD `6d6d08024ab9b9369df55346db014c50839c56ae`）现有 Phase 1 MVP 代码的核对：`server/app.py`、`server/mqtt_bridge.py`、`server/med.py`、`server/ocr.py`、`server/knowledge.py`、`medicine_box/*`。该仓库持续演进，联调以双方确认版本为准；本文档不记录其生产地址与凭据。

**现有云端口径摘要**：
- 设备分库：`events_<device_id>.db`（`events(id, type, ts, compartment, medicine, detail, received_at)`，`type` 现有示例 `reminded/taken/missed/refill`）、`med_<device_id>.db`（`drafts(id, device_id, drug_name, raw_ocr, orders, method, times, frequency, dose, contraindications, disclaimer, status(pending/confirmed), confirmed_by, created_at, confirmed_at, kb_ref)`）、`knowledge.db`（`drugs` 药品知识库）。
- HTTP：`POST /events`（body 含 `device_id`）、`GET /api/events?device=&date=`、`POST /med/upload`（说明书 multipart OCR/结构化）、`GET /api/med/confirmed?device=`（已确认计划 `[{name, dosage, instructions, times}]`）、`/med/<id>/confirm` 人工确认、`/api/stream`、`/api/status`。
- MQTT：`medbox/<device_id>/status`（retained+LWT）、`.../heartbeat`、`.../event`、`.../cmd`（`stream_start|stream_stop|capture`）。

**字段映射草案**：

| v1 / companion | `iot-smart-medicine-box` 现有字段 | 映射/差异说明 |
|---|---|---|
| `boxId`（`^[a-z0-9][a-z0-9_-]{0,31}$`） | `device_id`（如 `medbox`，也用于云端分库与 `medbox/<device_id>/...` 主题） | 需建立 `boxId ↔ device_id` 映射或统一命名规则（待细化，见 13.9 E-02） |
| `slot`（1~99） | `compartment` | 直接对应；现有 `/api/med/confirmed` 无药格字段（药盒端以 `100+i` 虚拟药格暂代），需云端扩展或明确映射（待细化） |
| `reminder/triggered` | `events.type` 的 `reminded`（及 `Medicine/Compartment` 计划） | 到点提醒事件映射；`medName`↔`medicine`、`doseText`↔`detail`/`dose`、`slot`↔`compartment`、`ts`↔`ts` |
| `event.pill_taken` / `button_pressed` | `events.type` 的 `taken` | 服药确认映射；`missed` 生成规则（时间窗/由谁生成）待细化；`refill`、盒盖/药仓/低电量/错误/自检等事件建议映射到扩展 `type` 或 `detail` 结构化字段，不得静默丢弃 |
| `event.eventId` / `msgId` / `reminderId` / `scheduleId` | 现有 `events` 表无对应列 | 建议云端扩展 `msg_id`/`event_id`（幂等唯一键）与 `detail` 结构化 JSON（保存 `msgId/reminderId/scheduleId/source/schemaVersion` 等）；`msgId` 幂等去重为已确认原则（C-5） |
| `plan/set`（预留） | 已确认 `drafts`：`drug_name`↔`medName`、`dose`↔`doseText`、`method`↔`instructions`、`times`↔`schedules[].time`、`confirmed_by/confirmed_at`↔确认信息 | 现有确认计划无 `scheduleId/slot/daysOfWeek/planVersion/updatedAt`；需扩展或由同步层生成默认（每天、稳定 `scheduleId`）并保持人工确认闸门；已生效计划冲突按最新 `ts` 取胜 + 脱敏冲突日志 |
| `plan/state`（预留） | 云端尚无生效版本回执 | 需云端/药盒扩展 `planVersion`、`appliedTs`、`scheduleCount` 等 |
| OCR 草稿/说明书 | `drafts`（含 `raw_ocr/orders/disclaimer/kb_ref`、`pending/confirmed`）；`POST /med/upload`；`GET /api/med` | v1 MQTT 暂无 OCR 主题；是否同步草稿/原图待细化；默认保留云端 OCR 与人工确认链路（`pending` 不生效） |
| 药品知识库 | `knowledge.db` 的 `drugs(drug_name, generic_name, indication, methods, frequency, dose, times_hint, contraindications, precautions, storage, source, confirmed, ...)` | 建议不同步到药盒/companion（云端参考信息），是否只读开放待细化 |

**云端侧待扩展项（跨仓库边界与排期待细化）**：鉴权与 TLS/HTTPS；事件幂等键（`msg_id`/`event_id`）与批量/增量游标接口（不破坏现有 `/events` 与既有药盒客户端）；`drafts`/已确认计划的 `compartment`、`planVersion`、`updatedAt`、`scheduleId`、`instructions` 等字段；同步冲突日志与限流；计划确认后的通知/推送机制。若云端暂不具备这些能力，companion 桥接需降级为「仅本地存储 + 后续人工导出」或仅同步现有字段的最小方案。

### 13.7 凭据、配对与局域网安全

- **主/备凭据独立**：阿里云设备凭据与 Jetson 备端点（`box-<boxId>`、CA、ACL）完全分离、各自轮换；均不写入仓库/文档/日志/命令行；云端同步账号（companion 侧）与药盒云端凭据分开，最小权限。
- **配对与端点配置（细则待细化）**：药盒加入陪伴模式前需完成配对（候选：一次性配对码/QR + 物理按键或管理员确认等），绑定 `boxId ↔ device_id` 与归属，下发备端点地址/CA/账号/ACL 并设定有效期；支持解绑/吊销；防止陌生药盒接入或陌生 companion 接管。
- **局域网安全**：备端点沿用 v1.0 安全基线（自签 CA 单向 TLS 8883 + 用户名密码 + 按 boxId ACL；mTLS 可选二期；联调期明文 1883 仅限可信局域网且上线前切 TLS）；本地 HTTP 服务（若启用）需独立 Token/角色鉴权、限流、绑定可信网段、不改变既有 `/api/v1` 契约。
- **云端安全**：主端点若跨公网需 HTTPS/TLS、鉴权、限流与审计；现有云端 Flask 目前无鉴权/明文部署属待细化改造项，companion 直连前需确认改造或可信网络/VPN 路径。
- **隐私**：按已确认方向落实本地存储/同步范围，具体字段范围、保留期与加密方式待细化（见 13.9）；本地目录/文件最小权限（`0700/0600`）、备份保护、保留期与一键清除、默认日志脱敏（不含药名/剂量/原文/凭据）；默认不上传 OCR 原图（待细化）。

### 13.8 版本演进与实施边界

- **v1.0 基线不变**：第 1~12 节内容继续作为 v1 契约；`plan/set`、`plan/state` 在 v1 仍预留不启用；v1 主题/字段/回执语义不因本节改动。
- **演进路径（待细化）**：优先以 **v1.x 兼容扩展**（新增可选字段/新主题 `sync/*`/新本地接口，不破坏旧客户端）评估；涉及计划启用、落盘与本地云角色、主备双模式的语义变化建议发布 **v2**（或先独立 `docs/protocol-medicine-sync.md` 设计评审后并入 v2），过渡期双版本共存一个周期。
- **手机端（已确认，C-9）**：**v1 暂不改手机端**（仅本地存储/查询/语音播报，不改 `/api/v1` 与 `mobile/`）；后续如需手机查看/管理药盒数据再扩展（届时另开本地 HTTP 扩展如独立 `/api/v2/medicine/...` 或独立服务/端口，不混改 `/api/v1` 既有契约，并另开手机端 PR）。
- **实施拆分建议（后续 PR，按主人安排）**：① 扩展协议设计文档与细化确认；② companion 内本地存储/本地云端模块（与 `companion/medicine` 集成）；③ companion ↔ 阿里云双向同步桥接 + 云端 API 扩展（双仓库）；④ 药盒双端点/故障转移/离线缓存补传固件；⑤ companion 备端点配对/本地补传与查询接口；⑥ 手机端查看/管理（后续可选，v1 不做）；⑦ 文档 v2 与部署说明同步。

### 13.9 待细化的工程细节

> 已确认演进原则（C-1~C-9）不再列为待确认；下表仅列实现前仍需细化的接口、字段、容量、参数默认值与安全细项。

| 编号 | 待细化项 | 说明 / 候选（未定） |
|---|---|---|
| E-01 | 双向同步的 tie-breaker 与冲突日志细节：`ts` 相等时的裁决规则、脱敏冲突日志的字段/保留期/存储位置、双向同步接口与游标细节 | 已确认：双向同步、药盒为数据源、冲突按最新 `ts` 取胜并记录脱敏冲突日志（C-1）；仅细化相等时规则与日志保留期等 |
| E-02 | `boxId` ↔ `device_id`、`slot` ↔ `compartment` 映射与命名规则 | 配对时绑定映射；云端扩展 compartment 或明确虚拟药格规则 |
| E-03 | 计划同步细节：`plan/set`/`plan/state` 启用版本与字段、版本号辅助规则、离线修改合并细节、本地草稿/OCR 同步范围 | 已确认保留人工确认闸门、已生效数据冲突按最新 `ts` 取胜 + 脱敏冲突日志；`planVersion`/`baseVersion` 作版本辅助；手机端 v1 暂不改 |
| E-04 | 云同步字段范围：事件字段映射、OCR 草稿是否缓存/是否上传原图、知识库是否只读开放、设备状态同步粒度 | 已确认对齐 `iot-smart-medicine-box` 数据模型；原图默认不驻留 companion；知识库建议不同步 |
| E-05 | companion 本地落盘细节：存储介质、默认开关、容量/保留期、是否应用层加密、备份与清除 | 建议 SQLite、可配置保留期（如 90 天明细）、`0700/0600`、支持清除/导出；加密方式待定 |
| E-06 | 阿里云后端扩展与跨仓库边界：由谁修改 `iot-smart-medicine-box`、鉴权/TLS/幂等/增量批量/计划版本接口细节、companion 到云端的网络与凭据 | 云端新增兼容旧客户端的同步接口；companion 仅调用约定接口；具体改造与排期待细化 |
| E-07 | 药盒最终硬件/固件形态：主控存储与缓存容量（≥7 天基线之外）、TLS 能力、RTC、固件归属 | 待药盒成型后确认；按 ESP32 开发板与现有 Linux 参考实现双口径预留 |
| E-08 | 故障转移参数与判定细节：默认超时在 10~30 秒内的取值、失败/超时计数窗口、探测方式、冷却/滞回与回切失败阈值、主 MQTT 与 HTTP 单通判定 | 已确认：连续 3 次心跳/请求失败或约 10~30 秒超时切换（可配）、恢复后自动回切阿里云主端点（C-2/C-3）；仅细化参数默认值/范围与边界判定 |
| E-09 | 离线缓存与补传细节：超过 7 天的容量上限、满时淘汰策略、补传载体（MQTT 新主题 vs 本地 HTTP 批量）、批次大小/字段、ack 与清理时机、状态/OCR 穿插顺序 | 已确认：至少 7 天事件、FIFO 顺序、按 `msgId` 幂等去重、连上陪伴机器人即增量补传（C-5）；未同步记录优先保留不丢 |
| E-10 | 配对/端点下发方式、是否启用 mTLS、解绑吊销与权限模型、凭据轮换细节 | 一次性配对码/QR + 物理或管理员确认；mTLS 可选二期 |
| E-11 | 手机端后续扩展（v1 暂不做）：届时查看/管理范围与数据来源、是否允许配置计划/端点 | 已确认 v1 暂不改手机端（C-9）；后续只读查询先行、独立接口与 token、不改 `/api/v1`；写操作需二次确认 |
| E-12 | 漏服 `missed` 生成规则、`taken` 事件映射（按键/取药检测/称重）、提醒后确认时限；同步时间口径与时区 | 统一 UTC 存储/展示按 `Asia/Shanghai`；规则待业务/药盒能力细化 |
| E-13 | 新能力默认开关与回退、验收标准（断云/断网/断 Jetson 场景不丢不重、提醒准时、恢复后一致、切换耗时上限） | 新能力默认关闭、独立配置启用；验收项覆盖已确认原则 C-1~C-9；扩展设计文档列出联调验收清单 |

---

## 14. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0 | 2027-01-02 | 定稿：基于已确认决策整理。确认 broker 为 Jetson 本地 mosquitto 系统服务；允许新增 `paho-mqtt >= 2.0`（实现 PR 写入）；提醒以药盒本地计划为主、companion 只负责语音播报与回执，v1 plan 由药盒本地配置、`plan/set`/`plan/state` 仅预留（APP 统一管理为二期）；传输安全为自签 CA + 单向 TLS 8883 + 用户名密码 + 按 boxId ACL，一期联调可临时明文 1883，mTLS 可选二期；药盒为独立 ESP32 设备、能力待成型后补充、本期不做药盒固件；v1 不落盘、支持多盒先验证 `box01`、忙碌有限重试 TTL 60s、`--mic` 回 `skipped(listening_mode)`、播报完成回 `played`、默认模板与日志脱敏、无 RTC 先 `time/sync` 未校时不上报触发、不改 HTTP 协议、命名空间 `xiaoyao/medicine/<boxId>/...`、独立文档 `docs/protocol-medicine.md`。 |
| v1.0（审核修订） | 2027-01-02 | 自洽性与部署修订：修正 `time/sync` 示例 `epochMs` 与 `ts` 一致；明确 `played` 仅在播报正常完成后发送、异常/取消回 `failed` 不发 `played`；区分外层/关键标识校验失败直接丢弃不回执与业务字段失败回 `skipped(rejected)`；`heartbeat` 补 `tsSource` 并明确校时后回 `ack` + 新 `status` 更新 `tsSource`；部署脚本将 CA 私钥移至独立 root 目录、修正 broker 读取文件属主/权限并补 X.509 v3 扩展；收敛 `PORT` 默认值、`USERNAME`/`PASSWORD` 必填校验、忙碌判定优先级、`event` 特有字段入 `detail`、通配符 `#` 与 `per_listener_settings` 说明。 |
| v1.0（演进说明） | 2027-01-02 | 新增第 13 节「双模式与同步（演进 / 待确认）」：记录阿里云↔陪伴机器人服药数据同步、药盒主/备端点与失联自动故障转移、companion 替代云端角色与云同步桥接、药盒离线缓存/补传/增量同步、数据模型对齐 `iot-smart-medicine-box` 现有 Flask+MQTT 后端的映射草案与待确认设计点（E-01~E-13）。**该节为演进草案，不改变 v1.0 已定稿字段/主题/语义**；v1.0 基线内容保持不变。 |
| v1.0（演进决策对齐） | 2027-01-02 | 按主人 2027-01-02 确认决策修订第 13 节并分层标注「v1.0 基线 / 已确认演进原则（C-1~C-9）/ 待细化工程细节（13.9）」：写入双向同步（药盒为数据源、冲突按最新 `ts` 取胜并记录脱敏冲突日志）、自动故障转移（连续 3 次心跳/请求失败或约 10~30 秒超时可配）、恢复联网后自动回切阿里云主端点、药盒离线缓存至少 7 天事件/FIFO/按 `msgId` 幂等去重/连上陪伴机器人即增量补传、本地云端为 companion 内模块（与 `companion/medicine` 集成）、数据模型对齐 `iot-smart-medicine-box`、手机端 v1 暂不改；收窄 E-01/E-03/E-08/E-09/E-11 为待细化项；第 11 节补第 13 节交叉引用；第 1~12 节 v1.0 基线不变。 |
