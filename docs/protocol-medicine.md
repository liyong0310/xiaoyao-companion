# 药盒联动局域网 MQTT 协议 v1.0（药盒 ESP32 ↔ Jetson 小药）

| 项目 | 内容 |
|---|---|
| 文档编号 | XY-MEDICINE-MQTT-001 |
| 版本 | v1.0（定稿） + v1.x 演进（13.10~13.16；13.16 为 Q-25 演进节，已实现，默认关闭） |
| 日期 | 2027-01-02 |
| 状态 | 定稿：关键决策已确认，本文档为 v1 协议契约；第 1~12 节 v1.0 基线不变，第 13 节分层记录演进：已确认演进原则（13.1）、待细化工程细节（13.9）、阶段 1/2 规格与实现（13.10~13.15）及 **Q-25 演进节（13.16：companion 独立提醒与「分身」在场切换，已确认 Q-25、默认关闭、已实现）**；并含 missed 事件与 tie-breaker 顺序对齐修订（见文末变更记录） |
| 演进设计 | **v1.x 演进设计（阶段 1 规格 + 阶段 2 实现）**：见第 13.10~13.15 节（本地存储模型、同步协议与状态机、离线补传接收侧、故障转移配合、模块/环境变量、待确认汇总）与 **第 13.16 节 Q-25 演进节**（BLE 滚动认证标识帧格式、在场状态机与参数、双端确定性 `reminderId`、`skipped(reason="box_present")` 扩展、本地接管提醒与计划副本同步）；不改变 v1.0 基线与 C-1~C-9 |
| 范围 | 独立药盒设备（ESP32 主控）↔ Jetson `companion/` 的**局域网 MQTT** 业务协议、传输安全、主题/载荷、companion 行为、环境变量、部署与隐私边界 |
| 关联 | `docs/protocol.md` v1.3（Jetson ↔ 手机 HTTP，独立协议，不受本文档影响）、`firmware/docs/interfaces.md` v0.1（底盘/云台/ESP32 远程开机）、根 `CLAUDE.md` |

> 注：本协议为**药盒与 companion 之间的 MQTT 协议**，不涉及手机端 HTTP 接口（见 `docs/protocol.md` v1.3）。本 PR 仅新增本文档并在 `docs/protocol.md` 增加一行交叉引用，不改动代码、依赖与测试；`paho-mqtt >= 2.0` 的依赖新增在后续实现 PR 中写入 `requirements.txt`。
>
> 第 13 节「双模式与同步（演进：已确认原则 + 待细化）」按三个层次组织：
> 1. **第 1~12 节为 v1.0 已定稿基线（不变）**：字段、主题、QoS/retained、回执语义、安全基线与 v1 默认行为不因第 13 节改动；v1 启用与预留边界仍以第 1~12 节为准。
> 2. **第 13.1 节为已确认演进原则（2027-01-02 主人已确认）**：双向同步 + 药盒为数据源 + 冲突按最新 `ts` 取胜并记脱敏冲突日志、连续 3 次失败或 10~30s 超时可配的自动故障转移、恢复联网后自动回切阿里云主端点、断云期间 companion 替代云端、药盒离线缓存 ≥7 天/FIFO/`msgId` 幂等/连上即增量补传、本地云端为 companion 内模块（与 `companion/medicine` 集成）、数据模型对齐 `iot-smart-medicine-box`、主/备端点、手机端 v1 暂不改。上述原则不再作为「待确认」项。
> 3. **第 13.9 节为待细化的工程细节**：具体的接口/字段/容量/安全/参数默认值等仍需细化确认；后续以 v1.x 兼容扩展、v2 新版本或独立扩展文档（如 `docs/protocol-medicine-sync.md`）落地，并由后续 PR 实现。
> 4. **第 13.10~13.15 节为阶段 1 设计与协议对齐规格草案（2027-01-02，待审核/待确认）**：在 13.1~13.9 基础上把已确认原则细化为可实施的本地存储模型、同步协议与状态机、离线补传接收侧、自动故障转移配合、模块/环境变量规格，并汇总待确认项（13.15）；仍不改变第 1~12 节 v1.0 基线与 C-1~C-9，不涉及实现代码。
> 5. **第 13.16 节为 Q-25 演进节（2027-01-02，已确认 Q-25，已实现、默认关闭）**：定义 companion 独立到点提醒 + 「药盒在场/不在场」切换（BLE 滚动认证标识、RSSI 阈值/滞回/防抖、状态机与超时 T、双端确定性 `reminderId`、计划副本镜像依赖、`reminder/result` 的 `skipped(reason="box_present")` 扩展）。只在显式启用 Q-25 时生效；未启用时第 1~12 节 v1.0 行为完全不变。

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
| `detail` | object | 否 | 事件附加信息；**除 `slot` 外的事件特有字段统一放入 `detail` 对象**（如 `detail.action`、`detail.batteryPercent`、`detail.code`、`detail.message`、`detail.summary`、`detail.planVersion`、`detail.skewSec`、`detail.reminderId`、`detail.scheduleId`、`detail.scheduledTs`、`detail.source`） |
| `seq` | int | 否 | 递增序号 |

事件枚举（均为药盒能力相关，不支持的事件不会发送；详见 1.2 与第 11 节）：

| `event` | 含义 | 关键字段 | 说明 |
|---|---|---|---|
| `lid_opened` / `lid_closed` | 盒盖开/合 | — | 需盒盖传感器 |
| `slot_opened` / `slot_closed` | 药仓开/合 | `slot` | 需药仓检测 |
| `pill_taken` | 取药/服药确认 | `slot`、可选 `detail.reminderId` | 需称重/红外/按键等确认手段 |
| `button_pressed` | 按键（如「已服药/知道了」） | `slot`、`detail.action` | 需按键 |
| `missed` | 漏服（药盒本地计划超时未确认，本地扩展事件） | `slot`（可选）、`detail.reminderId`、`detail.scheduleId`、`detail.scheduledTs`、`detail.source` | **本地扩展事件，v1.x 起纳入 `event` 枚举**（实时 `event` 与 `sync/batch` 补传均接受，映射云端 `events.type="missed"`）；detail 字段规范见下表；生成规则（确认时限等）联调确定（E-12/Q-17） |
| `refill` | 补药/加药 | `slot`（可选） | 本地扩展事件，映射云端 `events.type="refill"` |
| `low_battery` / `battery_recovered` | 低电量告警/恢复 | `detail.batteryPercent` | 阈值待药盒硬件定型 |
| `error` | 错误/自检异常 | `detail.code`、`detail.message` | 如传感器故障、电机/锁扣卡滞 |
| `self_test` | 自检结果 | `detail.summary` | 上电/周期自检 |
| `plan_applied` | 计划版本生效 | `detail.planVersion` | 配合二期 `plan/set` |
| `time_skew` | 时间偏差告警 | `detail.skewSec` | 无 RTC 或长时间未同步时提示；companion 收到后按需补发 `time/sync`（见 5.7 节） |

**`missed` 事件 `detail` 字段规范**（与药盒开发对齐；companion 对这些字段做类型/格式校验，非法时实时消息丢弃、补传项 `rejected(invalid_business_fields)`）：

| 字段 | 类型 | 必填 | 取值/格式 | 说明 |
|---|---|---|---|---|
| `detail.reminderId` | string | 建议必填（有对应提醒时） | 1~64 字符，`^[A-Za-z0-9._:-]{1,64}$`，无控制字符 | 对应提醒的幂等键（与 `reminder/triggered.reminderId` 一致） |
| `detail.scheduleId` | string | 建议必填（有对应计划条目时） | 1~32 字符，无控制字符 | 计划条目 ID |
| `detail.scheduledTs` | string | 建议必填（有对应计划时刻时） | ISO-8601 UTC（如 `2027-01-02T08:00:00Z`），≤40 字符 | 原计划提醒时刻 |
| `detail.source` | string | 否 | 1~32 字符，无控制字符；建议取值 `local_plan`（药盒本地计划漏服）等 | 来源标识；companion 不据此拒收，仅校验格式 |

> `event` 顶层同样可携带 `reminderId`/`scheduleId`/`scheduledTs`（可选，现有通用字段校验）。`detail` 中以上字段出现时即校验，缺省不报错；`KNOWN_EVENTS` 已包含 `missed`/`refill`，未知事件实时忽略并计数、补传按 `unknown_event` 拒绝并告警。
>
> v1 对 `event` 仅做校验、转发与脱敏日志，**不落盘**；启用本地存储（13.10）后按事件表落盘；服药记录/统计为二期。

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
| `reminderId` | string | 是 | **提醒幂等键**，≤64 字符；同一 `(scheduleId, 计划时刻)` 在 QoS1 重投/重连重发时必须保持不变，建议格式 `{boxId}-{YYYYMMDD}-{HHMM}-{scheduleId}` 或稳定 UUID。**v1.x Q-25 演进（启用分身模式时）**：两端必须采用双端确定性格式 `{boxId}-{YYYYMMDD}-{HHMM}-{scheduleId}`（按计划时区，超 64 字符按 §13.16.4 确定性截断+哈希，不再使用随机 UUID），以实现切换瞬间双端去重；未启用 Q-25 时 v1.0 兼容语义（≤64 稳定值）不变 |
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

> **v1.x Q-25 演进扩展（仅启用 Q-25 分身模式时；默认关闭）**：`skipped.reason` 新增 `box_present`（药盒在场、companion 完全静默，不播报、不独立提醒；`message` 固定为「药盒在场，已静默」，不含药名/剂量）。药盒按 Q-19 视为预期跳过、继续本地声光/蜂鸣兜底且不判 companion 故障。**v1.0 既有 `reason` 枚举与语义不变**，未启用 Q-25 时不产生 `box_present`；详见 §13.16.7。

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
| 双模式与故障转移、companion 本地云端角色、与阿里云双向同步、药盒离线缓存补传 | **演进（第 13 节）** | 详见第 13 节「双模式与同步（演进：已确认原则 + 待细化）」：已确认演进原则与待细化工程细节；阶段 1 设计与协议对齐规格草案见 13.10~13.15（待审核/待确认）；v1 仍按本表与第 1~12 节执行 |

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
| C-1 | **双向同步与冲突裁决** | 陪伴机器人本地与阿里云采用**双向同步**；以事件原始时间戳/版本为准，**药盒为数据源**；同步冲突按**最新 `ts` 取胜（Last-Write-Wins）**并记录**脱敏冲突日志**（仅 ID/双方 `ts`/胜出方/版本等元数据，不打印药名原文）；依赖 NTP/`time/sync` 保证时间一致；`ts` 相等时的 tie-breaker 已由主人 Q-08 拍板为 `source_priority → version → seq → content_hash`（见 13.11.2），日志保留期等待细化（见 13.9） |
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
| 服药/提醒事件（`reminded`、`taken`、`missed`、`refill`、设备事件等） | **双向同步**：companion 本地与阿里云互相同步；药盒为数据源（事件以原始时间戳/版本为准）；陪伴模式下药盒 → companion → 阿里云；独立模式下药盒直传阿里云，companion 经阿里云双向同步/增量镜像 | 连接恢复/事件驱动近实时/周期兜底/手动；断点续传按游标 | 按 **`msgId` 幂等去重**（并保留稳定 `eventId` 作为跨端业务幂等键，`(device_id/boxId, msgId/eventId)` 唯一约束，重复上报幂等不重复入库/不重复提醒）；同业务键内容冲突按**最新 `ts` 取胜**，并记录**脱敏冲突日志**（仅 ID/双方 `ts`/胜出方/版本等元数据，不打印药名原文）；`ts` 相等时按 Q-08 顺序 `source_priority → version → seq → content_hash`（见 13.11.2） |
| 用药计划（`drafts` / `plan`） | **双向同步**：已生效计划/数据的变更在 companion 本地与阿里云互相同步（药盒为数据源；计划变更以原始时间戳/版本为准）；阿里云确认计划经 companion 缓存/备用并可经 `plan/set` 下发药盒（启用后） | 云端确认（人工确认闸门）后推送/轮询；重连后双向同步 | 保留云端 `pending → confirmed` 人工确认闸门：`pending` 草稿不生效、不作为计划下发；**已生效计划/数据的冲突按最新 `ts` 取胜**并记录脱敏冲突日志；`planVersion`/`baseVersion` 可作为版本辅助字段；`plan/state` 反馈实际生效版本；`ts` 相等时按 Q-08 顺序 `source_priority → version → seq → content_hash`（见 13.11.2） |
| OCR 草稿/说明书 | 药盒/手机 → 阿里云 `/med/upload`（现有）；companion 是否缓存草稿/代理上传待细化 | 云端可达时上传；断网时药盒缓存待传（原图配额待细化） | 保留云端 `pending → confirmed` 人工确认闸门；`pending` 草稿不得作为计划下发；默认不建议 companion 存原图 |
| 药品知识库 | 建议不同步（云端只读参考）；是否向 companion 开放查询待细化 | — | 云端 `knowledge.db` 为准 |
| 设备状态/电量 | 药盒 → 各端点；可选同步云端供网页状态 | 连接/状态变化/心跳 | 以最新状态为准；离线以 LWT/心跳判断 |

- **冲突裁决（已确认，C-1）**：companion 本地与阿里云双向同步时，数据冲突统一**按最新 `ts`（UTC 时间戳）取胜（Last-Write-Wins）**，并记录**脱敏冲突日志**；冲突日志字段建议仅含 `boxId`/`msgId`/`eventId`/双方 `ts`/胜出方/版本等元数据，不打印药名/剂量/原文，日志保留期与存储位置待细化（见 13.9）。该规则依赖 NTP 与 `time/sync` 保证各端时间一致；`ts` 相等时的 tie-breaker 按 Q-08 已确认顺序 `source_priority → version → seq → content_hash` 执行（见 13.11.2）。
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
| `event.pill_taken` / `button_pressed` | `events.type` 的 `taken` | 服药确认映射；`missed`（已纳入 §5.3 event 枚举，映射 `type="missed"`，`detail` 规范见 §5.3）生成规则（时间窗/由谁生成）待业务确认（E-12/Q-17）；`refill`、盒盖/药仓/低电量/错误/自检等事件建议映射到扩展 `type` 或 `detail` 结构化字段，不得静默丢弃 |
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
| E-01 | 双向同步的 tie-breaker 与冲突日志细节：`ts` 相等时的裁决规则、脱敏冲突日志的字段/保留期/存储位置、双向同步接口与游标细节 | 已确认：双向同步、药盒为数据源、冲突按最新 `ts` 取胜并记录脱敏冲突日志（C-1）；tie-breaker 已按主人 Q-08 拍板为 `ts → source_priority → version → seq → content_hash`（13.11.2，已实现）；仅剩冲突日志保留期/位置、未校时事件等细节 |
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

> 阶段 1 已按以上原则把演进内容细化为可实施规格草案（见 13.10~13.15）：本地存储模型（SQLite）、companion ↔ 阿里云同步协议与状态机、药盒离线补传接收侧、自动故障转移配合、模块结构与环境变量；仍未确认项统一汇总于 13.15。E-01~E-13 继续有效，确认结果后续回填。

---

### 13.10 本地存储模型（companion 侧 SQLite，阶段 1 规格草案）

> **状态**：v1.x 演进设计（阶段 1：设计与协议对齐规格，**待审核/待确认**）。本节及 13.11~13.15 为实现前规格草案，**不涉及实现代码**；未启用新开关时行为与第 1~12 节 v1.0 及 `companion/medicine.py` v1.0 基线一致。v1.0「默认不落盘」原则在本节演进为「**默认关闭、显式启用后落盘**」。

#### 13.10.1 定位、开关与开关矩阵

- **存储引擎**：Python 标准库 `sqlite3`（单文件本地数据库，零新增第三方依赖）；阶段 2 不引入 ORM、不引入 `cryptography`/SQLCipher 等额外依赖（加密策略见 13.10.5，待确认）。
- **开关与默认关闭**：新增 `XIAOYAO_MEDICINE_STORE_ENABLE`（默认空/关闭，仅 `1` 启用）；未启用时**不创建数据库文件、不启动存储/同步线程、不订阅 `sync/*` 主题**，去重表仍为内存 LRU，保持 v1.0 行为。
- **开关矩阵**（`MQTT_ENABLE` = `XIAOYAO_MEDICINE_MQTT_ENABLE`；`STORE_ENABLE` = `XIAOYAO_MEDICINE_STORE_ENABLE`；`SYNC_ENABLE` = `XIAOYAO_MEDICINE_SYNC_ENABLE`）：

| `MQTT_ENABLE` | `STORE_ENABLE` | `SYNC_ENABLE` | 运行行为 |
|---|---|---|---|
| 非 `1` | 任意 | 任意 | v1 不启动药盒服务（同 6.1；`STORE_ENABLE`/`SYNC_ENABLE` 单独置 `1` 时仅记告警并忽略） |
| `1` | 非 `1` | 任意 | v1 纯转发/播报/回执（不落盘；`SYNC_ENABLE=1` 告警并保持同步关闭；不订阅 `sync/*`） |
| `1` | `1` | 非 `1` | 陪伴模式本地云端：落盘、接收补传（`sync/*`）、本地查询/统计；不连接阿里云 |
| `1` | `1` | `1` | 本地落盘 + 补传接收 + companion ↔ 阿里云双向同步（需 13.11/13.14 云配置齐全，否则告警并保持同步关闭或降级） |

> **Q-25 分身模式依赖（v1.x 演进，默认关闭）**：`XIAOYAO_MEDICINE_Q25_ENABLE=1` 时还需 `MQTT_ENABLE=1`、`STORE_ENABLE=1`、`SYNC_ENABLE=1` 且云同步配置/配对密钥有效；任一不满足仅脱敏告警并降级回退 v1.0 基线（不启动 Q-25 在场切换/独立调度），不影响主程序与 v1 提醒链路；详见 §13.16.1 与 §13.16.8。

#### 13.10.2 文件位置、权限、SQLite 参数与迁移

| 项 | 规格（阶段 1 草案） |
|---|---|
| 数据库路径 | 环境变量 `XIAOYAO_MEDICINE_DB_PATH`；默认 `~/.local/share/xiaoyao/medicine/medicine.db`（`os.path.expanduser` 展开）；为空或非法回落默认；禁止放在仓库目录内 |
| 目录/文件权限 | 数据目录自动创建且权限 **`0700`**；数据库文件 **`0600`**；WAL/SHM 与主库同目录，由 `0700` 目录保护；启动时检查并收紧（过宽则 `chmod` 并记脱敏告警） |
| SQLite 参数 | `journal_mode=WAL`；`synchronous=NORMAL`（WAL 下掉电不损坏数据库；如要求最近事务不丢可改 `FULL`，待确认）；`foreign_keys=ON`；`busy_timeout=5000`ms；单写者模型（后台 worker 线程串行写，读连接只读），定期 `PRAGMA wal_checkpoint(TRUNCATE)` |
| schema 版本号 | `meta` 表 `key='schema_version'`（初始 `'1'`），并同步 `PRAGMA user_version=1`；本节表结构为实现 `schema_version=1` 草案 |
| 迁移策略 | 启动时比较 `schema_version` 与程序内置版本；按版本号顺序在**单事务**内执行迁移；迁移前用 SQLite 在线备份 API 生成 `medicine.db.pre-v<N>.bak`（`0600`，是否保留最近 1 份待确认）；迁移失败回滚并降级为「无持久化 v1 行为」，不破坏原文件；数据库版本**高于**程序支持版本时拒绝写入、记错误日志并降级（不删除文件） |
| 失败降级 | 路径不可写、磁盘满、数据库损坏/打开失败 → 记录脱敏错误日志，存储停用并降级为 v1（不落盘、不 ack 补传批次），**不阻塞主程序与关机** |
| 凭据与隐私 | 数据库**不存**任何密钥/明文凭据：MQTT 用户名/密码、CA 私钥、云端 token、`XIAOYAO_REMOTE_TOKEN`、配对码；不存原始 MQTT payload 原文；日志脱敏默认沿用 `LOG_REDACT=1`（冲突日志始终脱敏，见 13.10.3(9)） |

#### 13.10.3 表结构与字段（`schema_version = 1`）

> 下列 DDL 为**字段/类型/主键/唯一键/索引规格**（SQLite 方言），阶段 2 实现须保证等价约束；时间字段统一为 ISO-8601 UTC 字符串（如 `2027-01-02T08:00:00Z`），SQLite 无布尔类型用 `0/1`。

**（1）元数据与时间同步表**

```sql
CREATE TABLE meta (
  key        TEXT PRIMARY KEY,           -- 如 schema_version / created_at / app_version / store_scope
  value      TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE time_sync (
  box_id          TEXT PRIMARY KEY REFERENCES boxes(box_id),
  last_sent_at    TEXT,                  -- 最近一次发送 time/sync 的本地时间 UTC
  last_ack_at     TEXT,                  -- 最近收到 ack(cmd=time.sync) 的本地时间 UTC
  last_result     TEXT,                  -- ok / accepted / expired / rejected / failed 等
  last_ts_source  TEXT,                  -- synced / unsynced（来自 status/heartbeat）
  last_skew_sec   INTEGER,               -- 最近 time_skew 告警的 detail.skewSec（如有）
  last_sync_ts    TEXT,                  -- 最近 time/sync 载荷的 ts（UTC 基准）
  unsynced_since  TEXT,                  -- 连续 unsynced 起始时间（本地接收时间）
  updated_at      TEXT NOT NULL
);
```

**（2）药盒标识与映射表 `boxes`**

```sql
CREATE TABLE boxes (
  box_id            TEXT PRIMARY KEY,             -- v1 boxId：^[a-z0-9][a-z0-9_-]{0,31}$
  device_id         TEXT NOT NULL UNIQUE,         -- iot-smart-medicine-box device_id（分库/云同步键）
  alias             TEXT,                         -- 本地别名（不参与同步）
  mode              TEXT NOT NULL DEFAULT 'unknown'
                    CHECK (mode IN ('primary','secondary','unknown')), -- 最近观测端点模式，仅记录不控制药盒
  status            TEXT NOT NULL DEFAULT 'unknown'
                    CHECK (status IN ('online','offline','error','unknown')),
  last_seen_ts      TEXT,                         -- companion 本地接收时间 UTC
  fw_version        TEXT,
  protocol_version  TEXT,
  ts_source         TEXT,                         -- synced / unsynced
  capabilities_json TEXT,                         -- status.capabilities 原样 JSON（无敏感内容）
  created_at        TEXT NOT NULL,
  updated_at        TEXT NOT NULL
);
```

> `box_id ↔ device_id` 映射来源：配对配置/环境变量 `XIAOYAO_MEDICINE_BOX_DEVICE_MAP`（建议显式配置；未配置时是否允许 `boxId == deviceId` 兜底告警，见 13.15 / E-02 待确认）；当前按 1:1 唯一约束设计，若未来一盒多标识或多盒共用 `device_id` 需迁移调整（待确认）。

**（3）服药/提醒/设备事件表 `events`（对齐云端 `events_<device_id>.db` 的 `events` 并扩展）**

```sql
CREATE TABLE events (
  id                 INTEGER PRIMARY KEY AUTOINCREMENT, -- companion 本地自增
  event_id           TEXT,                  -- 跨端业务幂等键（药盒稳定 eventId；缺省为 NULL）
  msg_id             TEXT NOT NULL,         -- 传输/补传幂等键（C-5；云端历史记录无此值时按 cloud:{device_id}:{remote_id} 确定性合成并标注）
  msg_id_synth       INTEGER NOT NULL DEFAULT 0 CHECK (msg_id_synth IN (0,1)), -- 1=合成 msg_id（cloud:{device_id}:{remote_id}）；0=真实/常规 msg_id（用于 13.10.3(3)③ 标识补全与合并）
  box_id             TEXT NOT NULL REFERENCES boxes(box_id),
  device_id          TEXT NOT NULL,         -- 云端分库键（由 box_id 映射）
  type               TEXT NOT NULL,         -- 云端口径 events.type：reminded / taken / missed / refill / other ...
  raw_channel        TEXT NOT NULL,         -- 来源频道：event / reminder/triggered / sync.batch / cloud / local（Q-25 本地接管提醒）
  raw_event          TEXT,                  -- 原始事件名，如 pill_taken / button_pressed / missed / reminder.triggered / local.reminder
  ts                 TEXT NOT NULL,         -- 原始事件时间 UTC（药盒为数据源，不被接收时间覆盖）
  ts_source          TEXT NOT NULL DEFAULT 'unsynced'
                     CHECK (ts_source IN ('synced','unsynced')),
  compartment        INTEGER,               -- 对应 v1 slot（1~99；缺省 NULL）
  medicine           TEXT,                  -- 药名（敏感；日志不打印；不进冲突日志）
  detail_json        TEXT NOT NULL DEFAULT '{}', -- 结构化 JSON：doseText/reminderId/scheduleId/scheduledTs/source/localAlert/rawEvent/rawType/schemaVersion/tsSource 等（missed 的 detail 规范见 §5.3；Q-25 本地提醒 source="local_companion" 见 §13.16.4）
  reminder_id        TEXT,
  schedule_id        TEXT,
  seq                INTEGER,               -- 药盒侧递增序号（辅助排序/丢包观察）
  source             TEXT NOT NULL DEFAULT 'box_mqtt'
                     CHECK (source IN ('box_mqtt','box_catchup','cloud_sync','local')), -- 来源优先级映射见 13.11.2：box_mqtt/box_catchup=box > local > cloud_sync=cloud
  content_hash       TEXT NOT NULL,         -- 规范化内容 SHA-256（冲突判定，不记录原文）
  version            INTEGER NOT NULL DEFAULT 1, -- 数据版本（药盒/云端提供时保留；LWW tie-breaker 候选）
  received_at        TEXT NOT NULL,         -- companion 接收时间 UTC（审计/排序辅助，不覆盖 ts）
  remote_id          TEXT,                  -- 云端 events.id
  remote_received_at TEXT,                  -- 云端 received_at（拉取/推送回执）
  sync_state         TEXT NOT NULL DEFAULT 'pending'
                     CHECK (sync_state IN ('pending','syncing','synced','conflict','error')),
  sync_attempts      INTEGER NOT NULL DEFAULT 0,
  next_retry_at      TEXT,
  last_error         TEXT,                  -- 脱敏错误码/短文本（不含药名/剂量/原始 payload）
  synced_at          TEXT,                  -- 云端确认时间 UTC
  created_at         TEXT NOT NULL,
  updated_at         TEXT NOT NULL,
  UNIQUE (box_id, msg_id)                   -- 幂等键（C-5）
);
CREATE UNIQUE INDEX ux_events_box_event_id ON events(box_id, event_id) WHERE event_id IS NOT NULL;
CREATE INDEX ix_events_box_ts        ON events(box_id, ts);
CREATE INDEX ix_events_type_ts       ON events(type, ts);
CREATE INDEX ix_events_sync_queue    ON events(sync_state, next_retry_at);
CREATE INDEX ix_events_box_seq       ON events(box_id, seq);
```

> 说明：① `UNIQUE (box_id, msg_id)` 覆盖实时、补传、云端拉取、QoS1 重投全部路径的幂等（C-5）；`ux_events_box_event_id` 作为跨端业务幂等键的补充唯一约束。② 同键不同内容不覆盖原始幂等键，按 13.11.2 冲突裁决留痕（写入 `conflicts`）。`missed` 等本地扩展事件的 `detail_json` 字段规范（`reminderId`/`scheduleId`/`scheduledTs`/`source`，见 §5.3）由 `companion/medicine.py` 校验（实时非法丢弃、补传非法 `rejected(invalid_business_fields)`），落库 `type="missed"`、`raw_event="missed"`；Q-25 本地接管提醒事件 `source="local"`、`type="reminded"`、`raw_channel="local"`、`raw_event="local.reminder"`（§13.16.4/§13.16.6）。③ **双唯一键（`msg_id` 与 `event_id`）入库/合并规则（避免 IntegrityError 或误报冲突）**：
>
> - **单事务双键查找与分流（不以 `msg_id` 未命中为前提）**：入库前在单事务（`BEGIN IMMEDIATE`）内**同时**查询两个键：按 `(box_id, msg_id)` 查行 M；**只要 `event_id` 非空（新来记录或既有行）就同时按 `(box_id, event_id)` 查行 E**，无论行 M 是否命中（若既有行 `event_id IS NULL` 且本次将补齐 `event_id`，同样必须先查 E 确认无占用，避免回填撞 `ux_events_box_event_id`）。根据 (M, E) 命中情况分流：① 双未命中 → 插入新行（真实 `msgId` 置 `msg_id_synth=0`，合成键置 1）；② 仅 M 命中（E 未命中）→ 同内容 `duplicate`，内容不同按 13.11.2 冲突裁决；若既有行 `event_id IS NULL` 且新来 `event_id` 非空且已确认 E 无占用，补齐 `event_id` 并更新 `updated_at`（不另记冲突）；③ 仅 E 命中（M 未命中，`msg_id` 不同）→ 按下方四类组合处理；④ M 与 E 命中同一行 → 按「仅 M 命中」处理，并在合成/真实键组合时按下方组合规则对齐 `msg_id`/`msg_id_synth`；⑤ M、E 命中不同行（行 A=行 M、行 B=行 E）→ 跨行合并（见下）。禁止裸 `INSERT` 触发双唯一约束异常。
> - **仅 E 命中（同 `event_id`、不同 `msg_id`）四类到达组合（一律复用既有行、不新增行）**：
>   - **既有合成（`msg_id_synth=1`） + 新来真实（`0`）**：保留新来真实 `msg_id`、`msg_id_synth=0`。内容一致（`content_hash` 相同）→ **标识补全**：将既有行 `msg_id` 替换为真实值、`msg_id_synth=0`，保留既有 `remote_id`/`remote_received_at`/`synced_at` 并更新 `source`/`updated_at`，**不记冲突**；内容不同 → 按 13.11.2 LWW+tie-breaker 裁决胜出内容后更新同一行，`msg_id` 替换为新来真实值、`msg_id_synth=0`，写 `conflicts`（`entity='event'`、`business_key=event_id`）。
>   - **既有真实（`0`） + 新来合成（`1`）**（对称反向到达，如药盒真实事件先入库、随后云端增量拉取到同 `event_id` 的合成 `cloud:{device_id}:{remote_id}` 记录）：**始终保留既有真实 `msg_id`、`msg_id_synth=0`**（不采用新来合成键）。内容一致 → 仅补齐 `remote_id`/`remote_received_at`/`synced_at`（保留非空值）与（如适用）`sync_state='synced'`、更新 `updated_at`，不改 `msg_id`、**不记冲突**；内容不同 → 按 13.11.2 裁决胜出内容后更新既有行，**仍保留既有真实 `msg_id` 与 `msg_id_synth=0`**（即使胜出内容来自新来合成记录），写 `conflicts`（`business_key=event_id`）。
>   - **双方均为真实（`0`）且 `msg_id` 不同**：内容相同 → 保留既有 `msg_id` 不改，按 `duplicate` 幂等处理（补齐非空远端元数据）；内容不同 → 按 13.11.2 裁决，胜出内容保留在该行，`msg_id` 采用胜出记录的值（`msg_id_synth=0`，若是更新 `msg_id` 须先确认目标值无占用），败者不新增行，写 `conflicts`（`business_key=event_id`）。
>   - **双方均为合成（`1`）且 `msg_id` 不同**：复用既有行并保留既有 `msg_id`（`msg_id_synth=1`），不新增行；内容相同 → `duplicate`（补齐非空远端元数据）；内容不同 → 按 13.11.2 裁决更新既有行内容，保留既有 `msg_id`，写 `conflicts`（`business_key=event_id`）。
> - **跨行合并（M、E 命中不同行：行 A=按 `msg_id` 命中，行 B=按 `event_id` 命中，A≠B）**：按同一业务事件合并为一行。① 按 13.11.2 对 A/B 内容（`content_hash`/`ts`/版本等）裁决胜出内容；② 决定最终 `msg_id`/`msg_id_synth`：**真实 `msg_id` 优先于合成 `msg_id`**（一方真实一方合成时采用真实 `msg_id` 且 `msg_id_synth=0`）；同为真实或同为合成时，采用胜出内容所在行的 `msg_id`/`msg_id_synth`，内容一致时优先保留行 B（`event_id` 命中行）的 `msg_id`；③ 合并元数据：`event_id` 取非空值，`remote_id`/`remote_received_at`/`synced_at` 取双方非空值，`sync_state` 按最终内容是否本地胜出/与云端一致置为 `synced` 或 `pending`；④ 写脱敏 `conflicts`（仅内容不同时）/合并计数日志（`entity='event'`、`business_key=event_id` 或最终 `msg_id`、`winner`/`tie_break`）；⑤ 全过程单事务完成。
> - **跨行合并事务内顺序（避免唯一约束 `IntegrityError`）**：必须**先 `DELETE` 被合并行（释放其 `msg_id`/`event_id` 唯一键占用），再 `UPDATE` 保留行的 `msg_id`/`event_id` 及合并字段**（不能先更新保留行的唯一键列再删被合并行）；`msg_id`/`event_id` 更新前已由双键查找确认无第三方占用；任一步失败整体回滚。
> - 上述合并/补全仅记录 ID/哈希/时间/裁决元数据，`conflicts` 不含药名/剂量/原文。④ `sync_state` 语义与迁移见 13.11.4。

跨行合并事务顺序伪代码（占位绑定参数，非可执行实现代码）：

```text
-- 事务内伪代码（:box_id / :msg_id / :event_id / :incoming_* 为绑定参数；event_id 为空时跳过 E 查询）
BEGIN IMMEDIATE;
SELECT * FROM events WHERE box_id = :box_id AND msg_id = :msg_id;          -- 行 M（0/1 行）
SELECT * FROM events WHERE box_id = :box_id AND event_id = :event_id;      -- 行 E（event_id 非空时同时查；0/1 行）
-- 按 ①~⑤ 分流；仅跨行合并（M 与 E 命中不同行，A=M、B=E）时执行以下步骤：
--   1) 按 13.11.2 裁决胜出内容，决定 final_msg_id / final_msg_id_synth / keep_id / drop_id
DELETE FROM events WHERE id = :drop_id;                                    -- 先删被合并行，释放唯一键占用
UPDATE events
   SET msg_id             = :final_msg_id,
       msg_id_synth       = :final_msg_id_synth,
       event_id           = COALESCE(event_id, :event_id),
       content_hash       = :win_hash,
       detail_json        = :win_detail_json,
       -- 其余胜出内容字段（ts/type/medicine/version/seq 等）与合并元数据
       remote_id          = COALESCE(remote_id, :remote_id),
       remote_received_at = COALESCE(remote_received_at, :remote_received_at),
       synced_at          = COALESCE(synced_at, :synced_at),
       sync_state         = :final_sync_state,
       updated_at         = :now
 WHERE id = :keep_id;                                                      -- 再更新保留行
--   2) 如内容不同写 conflicts（脱敏）；内容一致仅记合并计数日志
COMMIT;
```

**（4）提醒闭环表 `reminders`（本地派生视图，不单独上传云端）**

```sql
CREATE TABLE reminders (
  reminder_id   TEXT PRIMARY KEY,           -- reminder/triggered.reminderId（v1 提醒幂等键）
  box_id        TEXT NOT NULL REFERENCES boxes(box_id),
  msg_id        TEXT NOT NULL,              -- 触发消息 msgId
  schedule_id   TEXT,
  slot          INTEGER,
  med_name      TEXT,                       -- 敏感；日志不打印
  dose_text     TEXT,                       -- 敏感；日志不打印
  scheduled_ts  TEXT,
  triggered_ts  TEXT,                       -- reminder/triggered.ts
  late_sec      INTEGER,
  source        TEXT,                       -- local_plan 等
  local_alert   INTEGER,                    -- 0/1
  result        TEXT,                       -- 最近终态：accepted / played / skipped / failed
  reason        TEXT,                       -- skipped.reason（busy_timeout / listening_mode / no_speaker / shutting_down / rejected / duplicate；v1.x Q-25 演进扩展 box_present，仅启用 Q-25 时）
  result_msg_id TEXT,                       -- 最近一次 reminder/result.msgId
  accepted_at   TEXT,
  played_at     TEXT,
  finished_at   TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);
CREATE INDEX ix_reminders_box_ts ON reminders(box_id, triggered_ts);
```

> `reminders` 由 companion 收到实时 `reminder/triggered` 与自身发布的 `reminder/result` 派生维护，用于本地查询/统计/闭环回溯；云端统计以 `events` 中 `reminded`/`taken`/`missed` 为准（见 13.10.4 映射）。补传的历史 `reminder/triggered` 也写入 `reminders`（`result` 留空并标注历史/不重播，见 13.12.3）。**Q-25 演进**：接管态 companion 本地到点提醒同样以确定性 `reminderId` 写入本表（`source="local_companion"`，主键去重，双端同 `reminderId` 不重复）；`BOX_PRESENT` 收到药盒触发时记录 `result="skipped"`、`reason="box_present"`；说明见 §13.16。

**（5）计划表 `plans` 与版本历史 `plan_versions`**

```sql
CREATE TABLE plans (
  box_id        TEXT PRIMARY KEY REFERENCES boxes(box_id), -- 每盒当前视角一份计划快照
  plan_version  INTEGER NOT NULL,           -- 计划版本号（非负整数；乐观并发/辅助排序；缺省由同步层生成，待确认）
  base_version  INTEGER,                    -- 下发/变更基线版本（plan/set 预留）
  timezone      TEXT NOT NULL DEFAULT 'Asia/Shanghai',
  source        TEXT NOT NULL DEFAULT 'cloud_confirmed'
                CHECK (source IN ('cloud_confirmed','local_box','local_companion')),
  payload_json  TEXT NOT NULL,              -- 规范化 schedules 数组（scheduleId/slot/time/daysOfWeek/medName/doseText/instructions/enabled）
  schedule_count INTEGER NOT NULL,
  sha256        TEXT NOT NULL,              -- payload_json 规范化哈希
  confirmed_by  TEXT,                       -- 人工确认人（保留云端 confirmed_by）
  confirmed_at  TEXT,                       -- 人工确认时间（保留云端原值）
  updated_ts    TEXT NOT NULL,              -- 计划原始更新时间 UTC（LWW 比较依据；不因接收而改写）
  applied_ts    TEXT,                       -- 药盒 plan/state 回报的生效时间（plan/set 启用后）
  apply_state   TEXT NOT NULL DEFAULT 'synced'
                CHECK (apply_state IN ('pending','synced','conflict','error')),
  sync_state    TEXT NOT NULL DEFAULT 'synced'
                CHECK (sync_state IN ('pending','syncing','synced','conflict','error')),
  remote_id     TEXT,
  last_error    TEXT,
  created_at    TEXT NOT NULL,
  updated_at    TEXT NOT NULL
);

CREATE TABLE plan_versions (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  box_id       TEXT NOT NULL REFERENCES boxes(box_id),
  plan_version INTEGER NOT NULL,
  payload_json TEXT NOT NULL,
  sha256       TEXT NOT NULL,
  source       TEXT NOT NULL,
  updated_ts   TEXT NOT NULL,
  confirmed_by TEXT,
  confirmed_at TEXT,
  received_at  TEXT NOT NULL,              -- 本地收到/生成时间 UTC
  UNIQUE (box_id, plan_version, sha256)
);
CREATE INDEX ix_plan_versions_box_updated ON plan_versions(box_id, updated_ts);
```

> 人工确认闸门不变：只有云端 `drafts.status='confirmed'`（或已生效计划）可进入 `plans`/`plan_versions`；`pending` 草稿绝不作为计划生效或下发。`plan/set`/`plan/state` 在 v1 仍预留，是否在阶段 2 启用及版本规则见 13.15 / E-03。

**（6）草稿/OCR 表 `drafts`（对齐云端 `med_<device_id>.db` 的 `drafts`）**

```sql
CREATE TABLE drafts (
  id                 INTEGER PRIMARY KEY AUTOINCREMENT, -- companion 本地自增
  box_id             TEXT NOT NULL REFERENCES boxes(box_id),
  device_id          TEXT NOT NULL,
  cloud_draft_id     INTEGER,               -- 云端 drafts.id（同步映射；无则 NULL）
  drug_name          TEXT,                  -- 敏感；日志不打印
  raw_ocr            TEXT,                  -- 可选：默认不存原图；OCR 文本是否缓存/截断上限待确认（E-04）
  orders             TEXT,
  method             TEXT,
  times_json         TEXT,                  -- JSON 数组，规范化 "HH:MM"
  frequency          TEXT,
  dose               TEXT,
  contraindications  TEXT,
  disclaimer         TEXT,
  status             TEXT NOT NULL DEFAULT 'pending'
                     CHECK (status IN ('pending','confirmed')),
  confirmed_by       TEXT,
  created_at         TEXT,                  -- 云端原始创建时间（保留）
  confirmed_at       TEXT,
  kb_ref             TEXT,                  -- 知识库命中引用（JSON/摘要字符串）
  updated_ts         TEXT NOT NULL,         -- 云端原始更新时间 UTC（缺省回填 confirmed_at/created_at）
  content_hash       TEXT NOT NULL,
  sync_state         TEXT NOT NULL DEFAULT 'synced'
                     CHECK (sync_state IN ('pending','syncing','synced','conflict','error')),
  remote_received_at TEXT,
  last_error         TEXT,
  synced_at          TEXT,
  local_updated_at   TEXT NOT NULL,
  UNIQUE (box_id, cloud_draft_id)
);
CREATE INDEX ix_drafts_box_status ON drafts(box_id, status, updated_ts);
```

> OCR 原图（说明书照片）**不写入 SQLite**，默认只保留在药盒/云端 `/med/upload` 链路；companion 是否缓存 `raw_ocr` 文本或原图待主人确认（E-04 / D-04）。

**（7）药品知识库表 `drugs`（可选只读缓存，默认不启用/不同步）**

```sql
CREATE TABLE drugs (
  id                INTEGER PRIMARY KEY,    -- 云端 knowledge.db drugs.id
  drug_name         TEXT NOT NULL,
  generic_name      TEXT,
  indication        TEXT,
  method            TEXT,
  frequency         TEXT,
  dose              TEXT,
  times_hint        TEXT,
  contraindications TEXT,
  precautions       TEXT,
  storage           TEXT,
  source            TEXT,
  confirmed         INTEGER,
  created_at        TEXT,
  updated_at        TEXT,
  synced_at         TEXT
);
```

> 默认不向 companion 同步知识库（E-04 建议）；本表仅按 `knowledge.db.drugs` 字段对齐预留，是否开放只读查询与开关待确认。

**（8）同步游标/状态表 `sync_state`**

```sql
CREATE TABLE sync_state (
  peer          TEXT NOT NULL,              -- 'cloud' | 'box:<boxId>'
  stream        TEXT NOT NULL,              -- events_push / events_pull / plans_pull / plans_push / drafts_pull / box_catchup
  cursor        TEXT,                       -- 云端增量游标（不透明字符串；pull 用，事务提交后才推进）
  last_acked_seq INTEGER,                   -- 补传已确认水位（box_catchup 用；对应药盒 cacheSeq）
  last_push_at  TEXT,
  last_pull_at  TEXT,
  last_sync_at  TEXT,
  last_error    TEXT,                       -- 脱敏错误码/短文本
  fail_count    INTEGER NOT NULL DEFAULT 0,
  next_retry_at TEXT,
  pending_count INTEGER NOT NULL DEFAULT 0, -- 待同步条数（观测/告警）
  updated_at    TEXT NOT NULL,
  PRIMARY KEY (peer, stream)
);
```

**（9）脱敏冲突日志表 `conflicts`**

```sql
CREATE TABLE conflicts (
  id              INTEGER PRIMARY KEY AUTOINCREMENT,
  box_id          TEXT NOT NULL,
  device_id       TEXT,
  entity          TEXT NOT NULL CHECK (entity IN ('event','plan','draft')),
  business_key    TEXT NOT NULL,            -- 仅幂等/标识键（msg_id / event_id / draft_id / plan_version），不含药名
  local_ts        TEXT,                     -- 本地记录原始 ts（或 updated_ts）
  remote_ts       TEXT,                     -- 远端记录原始 ts（或 updated_ts）
  local_version   INTEGER,
  remote_version  INTEGER,
  local_seq       INTEGER,
  remote_seq      INTEGER,
  local_hash      TEXT,                     -- 规范化内容哈希（SHA-256；不存原文）
  remote_hash     TEXT,
  winner          TEXT NOT NULL CHECK (winner IN ('local','remote','manual')),
  tie_break       TEXT,                     -- source / version / seq / hash（Q-08 顺序：ts → source → version → seq → hash）；按 ts 直接分胜负时为 NULL
  created_at      TEXT NOT NULL,
  retention_until TEXT                      -- 保留截止 UTC（按保留期计算，到期清理）
);
CREATE INDEX ix_conflicts_box_created ON conflicts(box_id, created_at);
CREATE INDEX ix_conflicts_retention   ON conflicts(retention_until);
```

- **明确脱敏**：`conflicts` 表与对应应用日志**不含** `medicine`/`med_name`/`dose_text`/`doseText`/`raw_ocr`/`detail_json` 等药名、剂量、原文与任何凭据；仅含 ID/业务键、双方时间戳/版本/序号、内容哈希、胜出方与裁决依据（与 C-1 一致）。
- **保留期**：建议默认 **90 天**（`XIAOYAO_MEDICINE_CONFLICT_RETENTION_DAYS`，1~3650；默认值与是否与明细保留期一致**待确认**，E-01/D-05）；由存储层清理任务按 `retention_until` 删除并记脱敏计数日志。

#### 13.10.4 与 `iot-smart-medicine-box` 字段映射（存储视角）

| companion 表/字段 | `iot-smart-medicine-box` 对应（只读核对 main `6d6d080`） | 映射/说明 |
|---|---|---|
| `boxes.box_id` ↔ `boxes.device_id` | `device_id`（云端分库键、`medbox/<device_id>/...` 主题） | 配对时绑定 1:1；命名规则与是否允许兜底待确认（E-02） |
| `events.type` / `ts` / `compartment` / `medicine` / `detail_json` | `events_<device_id>.db`.`events`：`id/type/ts/compartment/medicine/detail/received_at` | 云端口径 `type` 映射：`reminder/triggered`→`reminded`；`pill_taken`/`button_pressed`→`taken`；`missed`（药盒本地扩展事件）→`missed`；`refill`→`refill`；其他映射到扩展 `type` 或 `other` + `detail_json.rawEvent`；`missed` 的 `detail_json` 约定含 `reminderId`/`scheduleId`/`scheduledTs`/`source`（字段规范见 §5.3，Q-17 漏服检测联调确定）；未识别事件不丢，保留 `raw_event`。`detail_json` 同步时序列化为 JSON 字符串写入云端 `detail TEXT`（兼容既有列），建议云端扩展独立列 |
| `events.msg_id` / `event_id` / `version` / `seq` | 云端 `events` 无对应列 | 需云端扩展 `msg_id`/`event_id`（唯一索引 `device_id + msg_id` 等）与 `detail` 结构化字段；`version`/`seq` 可存 `detail` 或扩展列（E-06） |
| `events.received_at` / `remote_received_at` | 云端 `received_at` | 本地接收时间仅审计/排序；`ts` 保留药盒原始时间（C-1 药盒为数据源） |
| `reminders` | 云端无独立表 | 本地闭环视图；`reminded`/`taken`/`missed` 通过 `events` 同步；提醒回执 `reminder/result` 默认仅本地记录（是否需要上云待确认） |
| `plans` / `plan_versions` | `/api/med/confirmed` 输出 `name/dosage/instructions/times`；`drafts.status='confirmed'` | 映射：`drug_name`↔`medName`、`dose`↔`doseText`、`method`↔`instructions`、`times`↔`schedules[].time`（默认 `daysOfWeek=[1..7]`）；`draft_id` 生成稳定 `scheduleId`（候选 `s-<draft_id>`，待确认）；`slot`/`compartment`、`planVersion`、`updatedAt` 需云端扩展（E-02/E-03） |
| `drafts.*` | `med_<device_id>.db`.`drafts`（`id/device_id/drug_name/raw_ocr/orders/method/times/frequency/dose/contraindications/disclaimer/status/confirmed_by/created_at/confirmed_at/kb_ref`） | 字段对齐；`status='pending'` 仅草稿、不得作为计划生效；人工确认闸门保留在云端 `/med/<id>/confirm`；`raw_ocr` 是否缓存待确认 |
| `drugs.*` | `knowledge.db`.`drugs` | 只读参考；默认不同步（E-04） |
| OCR 原图/说明书图片 | `POST /med/upload` multipart | companion 不代理原图；云端可达时由药盒/手机直传；离线缓存策略待确认（E-04/E-09） |

#### 13.10.5 保留期、备份、加密与清除（基础已定 + 待细化）

| 项 | 阶段 1 基础规格（已定） | 待细化/待确认（见 13.15） |
|---|---|---|
| 权限 | 目录 `0700`、DB/备份/导出文件 `0600`；WAL/SHM 受目录保护 | 属主/运行用户核对部署步骤 |
| 保留期 | 按 `XIAOYAO_MEDICINE_RETENTION_DAYS`（建议默认 **90 天**明细）按 `ts`/`updated_at` 清理过期明细；**云同步启用时 `sync_state` 非 `synced` 的行（`pending/syncing/error/conflict`）不自动清理**，积压达阈值记告警；云同步关闭时可清理超保留期的已闭环明细；冲突日志按独立保留期清理 | 默认天数、是否保留长期聚合统计、积压告警阈值（D-05/E-05） |
| 加密 | 一期：依赖操作系统磁盘加密 + 目录/文件权限 + 数据最小化（不存原图/凭据/原始 payload）；日志脱敏 | 是否启用应用层字段加密（如 `cryptography`，需新增依赖与密钥管理）或 SQLCipher（E-05/D-05） |
| 备份 | 支持 SQLite 在线备份 API（`sqlite3.Connection.backup`）生成一致性备份到同目录/指定备份路径（`0600`）；备份不含任何凭据（数据库本身不存）；恢复后执行 `PRAGMA integrity_check`（运维） | 备份周期/保留份数/是否纳入 Jetson 既有备份策略（D-05） |
| 清除/导出 | 提供本地函数/后续运维命令按 `boxId`/日期导出 JSONL（`0600`）与按 `boxId`/全部清除（需显式操作）；**不通过 `/api/v1` 暴露**（C-9） | 是否提供本地 HTTP 接口与鉴权（后续阶段，E-11） |
| 故障安全 | 写满/磁盘满：拒绝新写、不 ack 补传、不删除未同步数据、告警并降级；WAL 定期 checkpoint；损坏时降级不崩溃 | 配额与告警方式（E-05） |

---

### 13.11 同步协议与状态机（companion 本地 ↔ 阿里云双向同步）

> **状态**：v1.x 演进设计（阶段 1 规格草案，**待审核/待确认**）。同步引擎作为 companion 内模块运行（C-6），默认关闭（`XIAOYAO_MEDICINE_SYNC_ENABLE`），依赖本地存储启用。

#### 13.11.1 角色、原则与同步对象

- **角色**：阿里云 `iot-smart-medicine-box` 后端为长期汇聚库；companion 本地为离线副本/本地云端与待同步队列；**药盒为数据源**（C-1）——事件以药盒原始 `ts`/版本为准，接收时间不覆盖原始时间。
- **方向**：companion 本地 ↔ 阿里云**双向同步**（C-1）；正常独立模式下药盒直连阿里云，companion 经增量拉取镜像；故障转移期间药盒→companion 本地存储，恢复后由 companion 推送云端；恢复回切后再次以幂等键汇聚去重。

| 数据类 | 方向（双向已确认） | 本地表 | 云端对象 | 触发 | 幂等键 |
|---|---|---|---|---|---|
| 服药/提醒/设备事件 | 本地 → 云（推送待同步）；云 → 本地（增量拉取镜像） | `events` | `events_<device_id>.db`.`events`（扩展 `msg_id`/`event_id`/`updated_at` 等） | 事件驱动（入库后异步唤醒）+ 周期兜底 + 启动/恢复联网立即 + 手动 | `(device_id, msg_id)` 主幂等 + `(device_id, event_id)` 补充（C-5） |
| 已确认计划 | 云 → 本地为主（镜像 `drafts.status='confirmed'` 生成 `plans`）；本地 → 云仅在允许本地计划变更时（待确认 E-03） | `plans` / `plan_versions` | `drafts` + `/api/med/confirmed`（扩展 `slot`/`compartment`/`planVersion`/`updatedAt`/`scheduleId`） | 人工确认后拉取（周期/事件）+ 变更上行 | `(box_id, plan_version)` / `draft_id` + `content_hash` |
| OCR 草稿 | 云 → 本地镜像（可选，默认仅结构化字段，不缓存原图/`raw_ocr` 待确认）；本地 → 云默认不启用（companion 不代传原图） | `drafts` | `med_<device_id>.db`.`drafts`、`POST /med/upload`、`POST /med/<id>/confirm` | 周期增量拉取；人工确认闸门不变 | `(box_id, cloud_draft_id)` |
| 药品知识库 | 默认不同步（只读参考，待确认 E-04） | `drugs`（预留） | `knowledge.db`.`drugs` | — | `drugs.id` |
| 设备状态/电量 | 可选（以各端点实时状态为准；非阶段 2 重点） | `boxes`（最新快照） | 云端状态（现有 MQTT bridge 内存态） | 状态变化/心跳 | 最新状态覆盖（非事件幂等） |
| 脱敏冲突日志 | 仅本地（是否上报云端审计待确认） | `conflicts` | — | 冲突发生时 | 本地自增 |

#### 13.11.2 冲突裁决（最新 `ts` 取胜 + tie-breaker 建议 + 脱敏日志）

- **主规则（已确认 C-1）**：同一业务键（`msg_id`/`event_id`；计划为 `plan_version`/`draft_id`）出现内容不同（`content_hash` 不同）的双方记录时，**按最新 `ts` 取胜（Last-Write-Wins）**：将双方原始 `ts` 解析为 UTC 毫秒时间比较，较大者胜；`ts` 相等进入 tie-breaker。依赖 NTP / `time/sync` 保持时间一致。
- **`ts` 相等 tie-breaker（主人 Q-08 已拍板，2027-01-02 确认）**：按以下顺序取第一个可判定项（**`ts → source_priority → version → seq → content_hash`**），保证两端独立裁决结果一致、避免同步后反复翻转：
  1. **来源优先级 `source_priority`**：`box`（药盒原始上报/补传） > `local`（companion 本地产生，如 Q-25 接管提醒） > `cloud`（云端补录/历史迁移）（体现药盒为数据源）；与 `events.source` 枚举对齐：`box` = `events.source IN ('box_mqtt','box_catchup')`（二者**同属 `box` 优先级、平级处理**，不再细分先后），`local` = `local`，`cloud` = `cloud_sync`；云端接口视角的远端记录按 `cloud_sync` 参与比较；
  2. `version`：数据版本（整型）大者胜（双方均提供时比较；缺省按 `1`）；
  3. `seq`：药盒/来源递增序号大者胜；
  4. 规范化 `content_hash`（SHA-256 十六进制）字典序大者胜（确定性保底）；
  5. 以上全部相同视为内容一致（幂等重复，不记冲突）。
- **实现一致性**：`companion/medicine_store.py` 的 `decide_lww()` 与 `companion/medicine_sync.py` 推送冲突复核均按上述顺序执行；离线单测覆盖来源优先于 `version`/`seq` 的情形。
- **`tsSource="unsynced"` 注意**：保留原始 `ts` 与 `ts_source`；未校时事件时间可能回跳，LWW 比较仍先按 C-1 规则，但建议 `ts_source='unsynced'` 时 tie-breaker 优先 `seq` 并以接收时间辅助判定；是否改为未校时事件以 `seq`/`received_at` 参与 LWW 裁决**待确认**（E-01/E-12）。
- **冲突落盘与日志（脱敏）**：每次内容冲突在 `conflicts` 表记录一行（字段见 13.10.3(9)：仅 `box_id`/`business_key`/双方 `ts`/`version`/`seq`/`hash`/`winner`/`tie_break`/时间），并输出一条脱敏应用日志（不含药名/剂量/`detail`/OCR 原文/凭据）；胜出方内容被保留，败方不静默覆盖。保留期默认 90 天（待确认）。
- **跨键合并/标识补全**：`msg_id` 不同但 `(box_id, event_id)` 命中（含云端历史合成 `msg_id`）时按 13.10.3(3)③ 的双唯一键规则补全/合并/裁决，不触发唯一约束异常、不误报冲突。
- **计划冲突**：`updated_ts` 比较按同一 LWW+tie-breaker 规则；仍保留人工确认闸门（`pending` 不生效）；已生效计划冲突除脱敏日志外记告警，不静默覆盖（E-03）。
- **事件类（append-only）**：正常同键同内容按幂等成功（`duplicate`），不重复入库/不重复提醒；同键不同内容才进入冲突裁决并留痕。

#### 13.11.3 幂等、游标与断点续传

- **推送幂等**：每条事件携带 `msg_id`/`event_id`；云端按 `(device_id, msg_id)`（及 `(device_id, event_id)`）唯一约束幂等；重复返回 `status="duplicate"` + 既有 `remoteId`，companion 标记 `synced`。批次外层带稳定 `batchId`（重试保持同一 `batchId`）作请求级幂等。
- **拉取游标**：云端按**云端写入/更新时间**（`updated_at` + `id`）提供稳定全序增量分页（`cursor`/`next_cursor`/`has_more`），**不用原始 `ts` 作游标**——补传/迟到的旧时间戳事件在云端有新的 `received_at`/`updated_at`，必须能被增量拉到；companion 在本地事务提交后才推进 `sync_state.cursor`，进程崩溃后从上次已提交游标续传。
- **本地推送状态游标**：`sync_state(peer='cloud', stream='events_push')` 记录 `last_push_at`/`pending_count`/`fail_count`/`next_retry_at`；待推送集合由 `events.sync_state='pending'` 且 `next_retry_at <= now` 按 `id` 升序分批选出；本地序号/水位仅辅助观测，不替代云端口径。
- **批量上限**：推送/拉取单批默认 ≤100 条（可配 `XIAOYAO_MEDICINE_SYNC_BATCH_SIZE`，1~200）且请求体建议 ≤256 KB（待确认）；单条按 4.2 校验。
- **失败重试/退避**：网络错误/超时/5xx/429 → 指数退避（1/2/4/8/16/32/60…封顶 `XIAOYAO_MEDICINE_SYNC_BACKOFF_MAX_SEC`，默认 300s，加抖动），行保持 `pending`（`sync_attempts++`、`next_retry_at` 记录）；401/403 → 进入 `degraded`，限频告警（如每 60s 至多 1 条），退避重试，不刷屏；4xx 业务校验失败（如 400/422）→ 单条 `error`（`last_error` 脱敏错误码），不无限重试，待配置/数据修复后手动重置为 `pending`；409 冲突 → 按 13.11.2 裁决。
- **离线暂存**：云端不可达时 companion 本地照常接收/存储/播报，事件保持 `pending` 排队；恢复联网后立即触发补同步，从游标/待推送队列续传，不丢不重。

#### 13.11.4 状态机

**（1）本地事件行 `events.sync_state`**

| 当前状态 | 触发 | 下一状态 | 说明 |
|---|---|---|---|
| `pending` | 同步 worker 选中并发出批次 | `syncing` | 标记 `syncing`；启动恢复时超过租约（如 120s）的 `syncing` 回退 `pending` 重发（幂等） |
| `syncing` | 云端逐条返回 `accepted`/`duplicate` | `synced` | 写入 `remote_id`/`remote_received_at`/`synced_at`，清 `last_error` |
| `syncing` | 网络超时/5xx/429 | `pending` | `sync_attempts++`、`next_retry_at` 退避；数据保留本地 |
| `syncing` | 云端返回同键内容冲突 | `conflict` → 裁决后 `synced` 或 `pending` | 按 13.11.2 LWW+tie-breaker 写 `conflicts`；远端胜则更新本地内容并 `synced`；本地胜则保持本地并回 `pending` 待推（或直接以胜出内容重推） |
| `syncing` | 4xx 业务校验失败（非冲突/非鉴权） | `error` | 记脱敏 `last_error`；不自动无限重试；人工/修复后重置 `pending` |
| `error` | 人工重置或周期性对账重置 | `pending` | 需日志告警可查 |
| `conflict` | 裁决完成 | `synced` / `pending` / `error` | 裁决结果落库并留脱敏日志 |
| （新记录） | 云端增量拉取插入 | `synced` | `source='cloud_sync'`，写 `remote_id` |
| （新记录） | 药盒实时/补传入库 | `pending` | 云同步启用时待推送；云同步关闭时保持 `pending` 但仅本地使用（不重试） |

**（2）同步引擎/对端状态（`cloud` 对端）**

| 状态 | 含义 | 进入/退出 |
|---|---|---|
| `disabled` | `SYNC_ENABLE≠1` 或前置配置缺失 | 启动时判定；配置齐全需重启/重载 |
| `idle` | 已启用，等待下次触发 | 一轮同步完成且无待处理 → `idle` |
| `syncing` | 正在执行一轮 push/pull（单实例互斥，不并发多轮） | 由触发进入；结束按结果转 `idle`/`backoff` |
| `backoff` | 上轮失败/限流，等待 `next_retry_at` | 退避到期触发下一轮 |
| `degraded` | 云端不可用/不支持扩展接口（404）/鉴权失败/本地存储不可用；继续本地工作并限频告警 | 恢复成功后回 `idle`/`syncing` |
| `stopped` | 服务停止/关机 | 停止线程并 checkpoint/关闭数据库 |

**触发方式**：① 启动（存储打开且配置有效）→ 立即一轮（若网络不可达进入 `backoff`/`degraded`）；② 本地新事件入库 → 唤醒 worker（异步、非阻塞 MQTT 回调，可加短防抖如 ≤1s，不阻塞播报/回执）；③ 定时兜底 `XIAOYAO_MEDICINE_SYNC_INTERVAL_SEC`（默认 300s，30~3600 可配，待确认）；④ 恢复联网/云端恢复 → 退避重试成功或下一轮立即补同步；⑤ 手动/运维触发（本地函数或运维命令，不新增 HTTP 接口，C-9）。

#### 13.11.5 与阿里云后端接口映射草案（现有 vs 扩展）

> 现状基于只读核对 `liyong0310/iot-smart-medicine-box` main `6d6d080` 的 `server/app.py` 等。**不记录任何生产地址与凭据**；与云端联调以双方确认版本为准。分类图例：**现有可复用** / **需云端扩展** / **需药盒端配合** / **待主人确认**。

| 能力/接口 | 云端现状（只读核对） | 阶段 1 建议 | 分类 |
|---|---|---|---|
| `POST /events`（设备事件上报） | 明文 HTTP、无鉴权、无幂等键；body `device_id/type/ts/compartment/medicine/detail`；重复 POST 会重复插入 | **保留给旧客户端/药盒独立模式直报，不改语义**；companion 同步不用它直接写（缺幂等/鉴权），避免重复 | 现有可复用（兼容保留）；companion 不使用 |
| `GET /api/events?device=&date=` | 仅按日期或最近 100 条，无游标/分页/增量 | 保留；companion 增量同步不使用 | 现有可复用（兼容保留） |
| `GET /api/med`（全部草稿） | 返回全部草稿 JSON（含 `raw_ocr` 等），无增量游标 | 仅作云端未扩展时的只读降级来源（最小模式，需主人确认是否接受降级） | 现有可复用（降级备选）；待主人确认 |
| `GET /api/med/confirmed?device=` | 返回 `[{name,dosage,instructions,times}]`；无 `compartment/slot/planVersion/updatedAt/scheduleId` | 保留旧输出向后兼容；**扩展可选新字段**或由新同步端点返回完整计划映射 | 需云端扩展（向后兼容） |
| `POST /med/upload`、`GET /med/<id>`、`POST /med/<id>/confirm` | 说明书上传 OCR/DeepSeek → `pending` 草稿 → 网页人工确认 `confirmed` | 保留现有链路与人工确认闸门；companion 默认不代理原图上传 | 现有可复用 |
| **新增** `POST /api/sync/v1/events` | 无 | companion 批量推送事件：Bearer 鉴权、`batchId` 幂等、逐条结果（`accepted`/`duplicate`/`conflict`/`rejected`/`error`）、返回 `remoteId`/`remoteReceivedAt`；兼容旧客户端 | 需云端扩展 + 需药盒端配合（直报时也带 `msgId`/`eventId` 统一幂等）+ 待主人确认（跨仓归属/排期） |
| **新增** `GET /api/sync/v1/events?device_id=&cursor=&limit=` | 无 | companion 增量拉取：稳定序 `(updated_at, id)`，返回 `events`/`next_cursor`/`has_more`；含 `msgId`/`eventId`/`type`/`ts`/`tsSource`/`compartment`/`medicine`/`detail`/`version`/`receivedAt`/`updatedAt` | 需云端扩展 + 待主人确认 |
| **新增** `GET /api/sync/v1/plans?device_id=&cursor=&limit=`（或 `drafts` 增量端点） | 无 | 返回已确认计划/草稿增量（含 `draft_id`/`status`/`confirmed_by`/`confirmed_at`/`updated_at`、`drug_name`/`dose`/`method`/`times` 及扩展 `scheduleId`/`slot`/`compartment`/`planVersion`） | 需云端扩展 + 待主人确认 |
| **新增** `POST /api/sync/v1/plans`（可选） | 无 | 仅当允许 companion 本地修改计划时启用：`base_version`/`plan_version` 乐观并发 + LWW 冲突返回 409；保留人工确认闸门（`pending` 不可作计划上行） | 待主人确认（E-03；阶段 2 可先只读镜像不上行） |
| `GET /api/status?device=` 或新增 `GET /api/sync/v1/health` | `/api/status` 现有 | 用于连通性/鉴权探测（现有可探测可达性；新端点可校验 token 与同步能力）；可选 | 现有可复用 / 需云端扩展（可选） |
| 云 MQTT `medbox/<device_id>/{status,heartbeat,event}` | 现有 bridge 仅内存状态 + SSE + 通知，无持久化/无鉴权细节 | 阶段 2 companion 同步**优先 HTTP**（幂等/游标/批量/错误处理清晰）；云 MQTT 实时通知可选二期，不复用药盒设备账号 | 现有可复用（暂不接）；待主人确认（如需实时云侧推送） |
| 鉴权/TLS/限流/审计 | 现有 Flask 明文 HTTP、无鉴权中间件 | 云端增加 Bearer token（设备/同步账号分角色、最小权限）、HTTPS/TLS、限流与脱敏审计日志；兼容旧药盒客户端过渡期 | 需云端扩展 + 待主人确认（D-06/E-06） |

**请求/响应示例（草案，占位数据）**：

批量推送 `POST /api/sync/v1/events`（`Authorization: Bearer <token>`，`Idempotency-Key: <batchId>`）：

```json
{
  "batchId": "cmp-batch-20270102-0001",
  "deviceId": "medbox",
  "boxId": "box01",
  "client": {"name": "xiaoyao-companion", "version": "0.1.0"},
  "events": [
    {
      "msgId": "b01-rem-202701020800-s1",
      "eventId": "evt-20270102-0800-s1",
      "type": "reminded",
      "ts": "2027-01-02T08:00:02Z",
      "tsSource": "synced",
      "compartment": 1,
      "medicine": "演示药名A",
      "detail": "{\"doseText\":\"1片\",\"reminderId\":\"box01-20270102-0800-s1\",\"scheduleId\":\"s1\",\"source\":\"local_plan\",\"localAlert\":true,\"rawEvent\":\"reminder.triggered\",\"schemaVersion\":1}",
      "contentHash": "0000000000000000000000000000000000000000000000000000000000000000",
      "version": 1,
      "seq": 42
    }
  ]
}
```

> 注：`detail` 按云端现有 `events.detail TEXT` 兼容为 **JSON 字符串**（内容为结构化 JSON）；`contentHash` 示例为全 0 占位；真实内容哈希由规范化字段计算。药名/剂量为演示占位。

推送响应（逐条结果）：

```json
{
  "batchId": "cmp-batch-20270102-0001",
  "results": [
    {
      "msgId": "b01-rem-202701020800-s1",
      "status": "accepted",
      "remoteId": 1234,
      "remoteReceivedAt": "2027-01-02T08:00:05Z",
      "ts": "2027-01-02T08:00:02Z"
    }
  ],
  "serverTime": "2027-01-02T08:00:05Z"
}
```

冲突结果示例（同键内容冲突；云端返回裁决所需元数据，companion 按 13.11.2 复核并落 `conflicts`）：

```json
{
  "batchId": "cmp-batch-20270102-0002",
  "results": [
    {
      "msgId": "b01-evt-0042",
      "status": "conflict",
      "winner": "server",
      "serverTs": "2027-01-02T08:03:15Z",
      "serverVersion": 2,
      "serverSeq": 42,
      "serverHash": "1111111111111111111111111111111111111111111111111111111111111111",
      "remoteId": 1235
    }
  ],
  "serverTime": "2027-01-02T08:05:00Z"
}
```

> **接口视角到本地表的映射（L1）**：`POST /api/sync/v1/events` 响应示例中的 `winner` / 云端裁决字段采用**接口视角**——`"server"`（云端/远端胜）对应本地 `conflicts.winner='remote'`，`"client"`（companion 本地胜）对应本地 `conflicts.winner='local'`；`conflicts.winner='manual'` 仅保留给本地人工裁决（接口不回传）。companion 收到响应后按 13.11.2 本地复核并写入 `conflicts`（落库时统一转换为 `local`/`remote`）。同样，请求/响应中的 `serverTs`/`serverVersion`/`serverSeq`/`serverHash` 分别对应本地 `conflicts.remote_ts`/`remote_version`/`remote_seq`/`remote_hash`。

增量拉取 `GET /api/sync/v1/events?device_id=medbox&cursor=cursor-0001&limit=100` 响应：

```json
{
  "deviceId": "medbox",
  "events": [
    {
      "remoteId": 1234,
      "msgId": "b01-rem-202701020800-s1",
      "eventId": "evt-20270102-0800-s1",
      "type": "reminded",
      "ts": "2027-01-02T08:00:02Z",
      "tsSource": "synced",
      "compartment": 1,
      "medicine": "演示药名A",
      "detail": "{\"doseText\":\"1片\",\"reminderId\":\"box01-20270102-0800-s1\",\"scheduleId\":\"s1\",\"source\":\"local_plan\",\"localAlert\":true,\"rawEvent\":\"reminder.triggered\",\"schemaVersion\":1}",
      "version": 1,
      "receivedAt": "2027-01-02T08:00:05Z",
      "updatedAt": "2027-01-02T08:00:05Z"
    }
  ],
  "nextCursor": "cursor-0002",
  "hasMore": false
}
```

#### 13.11.6 鉴权、凭据与跨仓库边界

- **凭据来源**：云端同步 token 只从环境变量 `XIAOYAO_MEDICINE_CLOUD_TOKEN` 或 `0600` 本地文件（`XIAOYAO_MEDICINE_CLOUD_TOKEN_FILE`，建议默认 `~/.config/xiaoyao/medicine-cloud.token`，待确认）读取；**不硬编码、不写入数据库、不写入日志/错误消息/命令行**；文件权限过宽（如 group/other 可读）拒绝加载并记错误（待确认）。
- **传输**：`XIAOYAO_MEDICINE_CLOUD_BASE_URL` 默认要求 `https://` 并校验证书/主机名（使用系统 CA，不提供跳过校验开关）；仅显式 `XIAOYAO_MEDICINE_CLOUD_ALLOW_INSECURE=1` 且仅限本地联调/可信网络时可用于 `http://` 并在启动日志给出显著告警（待确认）；请求超时 `XIAOYAO_MEDICINE_SYNC_TIMEOUT_SEC`（默认 10s，1~60）。
- **角色最小权限**：companion 使用独立同步账号/token，权限限于同步所需读写（与药盒设备凭据、网页确认权限分离）；云端按 token 限流与审计；token 轮换由部署侧本地更新文件/环境变量并重启。
- **跨仓库边界**：云端 Flask/MQTT 后端位于 `iot-smart-medicine-box` 仓库；companion **仅调用约定 HTTP 接口**，不直接读写云端 SQLite/文件；云端扩展（鉴权/TLS/幂等/增量/批量/计划字段/冲突留痕）由该仓库配套 PR 实现，**修改归属与排期待主人确认**（E-06/D-06）；两仓协议口径变更需同步更新文档并双仓评审。
- **云端未扩展时的降级**：同步引擎检测到 404/不可用/鉴权失败时进入 `degraded`：本地存储/补传继续、待同步事件保留 `pending` 不丢；是否允许「仅拉取现有 `/api/med` + `/api/med/confirmed` 最小只读降级」或「仅本地 + 人工导出」待主人确认（13.15）；**不对旧 `/events` 做无幂等重试推送**，避免重复数据。

---

### 13.12 离线补传/增量同步（药盒 → companion 接收侧）

> **状态**：v1.x 演进设计（阶段 1 规格草案，**待审核/待确认**）。遵循 C-5：药盒离线缓存 ≥7 天事件、FIFO 顺序、按 `msgId` 幂等去重、连上陪伴机器人即增量补传、不丢数据。v1 既有主题与字段不变；本节新增 `sync/*` 子主题为兼容扩展（待确认）。

#### 13.12.1 主题扩展与 ACL

| 主题（`xiaoyao/medicine/<boxId>/...`） | 方向 | 用途 | QoS | Retained | 状态 |
|---|---|---|---|---|---|
| `sync/hello` | 药盒→companion | 补传握手：声明缓存范围/待补传数量/批次能力/时间源 | 1 | 否 | 演进新增（待确认） |
| `sync/batch` | 药盒→companion | 批量补传事件（FIFO，按 `cacheSeq` 升序） | 1 | 否 | 演进新增（待确认） |
| `sync/ack` | companion→药盒 | 批次确认、逐条结果与确认水位（`ackedSeq`） | 1 | 否 | 演进新增（待确认） |
| `sync/request` | companion→药盒 | 可选：请求从指定 `cacheSeq` 范围重传（本地库恢复/发现缺口时） | 1 | 否 | 演进新增（可选，待确认） |

- **版本与兼容**：沿用 `xiaoyao/medicine/<boxId>/...` 命名空间与 `schemaVersion: 1`；新主题为独立频道，**不修改 v1 既有主题的任何字段/语义**；旧 companion 不订阅 `sync/*` 不受影响。所有消息仍受 4.1 公共字段、4.2 校验、4.3 版本兼容与 2.6 载荷上限（单条 JSON ≤4096 字节）约束；`type` 取值 `sync.hello`、`sync.batch`、`sync.ack`、`sync.request`。**4096 字节上限内的紧凑策略（全文档一致）**：① `sync/batch` 单批 `count` 默认 ≤5、硬上限 ≤10（`XIAOYAO_MEDICINE_CATCHUP_MAX_ITEMS`），且药盒必须按**序列化后实际字节数 ≤4096** 动态分包（必要时单批仅 1 条）；单条 item 加批次封装后仍超 4096 字节时，药盒不得发布超限消息，须将其从 `sync/batch` 排除并改用对应 v1 实时主题单独发送（该事件本身仍须 ≤4096 字节，否则按 4.2 丢弃并告警）；② `sync/ack` 默认省略 `results[]`（仅 `accepted` 时），`results[]` **只列非 `accepted` 项**（`duplicate`/`conflict`/`rejected`/`error`），在 `count ≤10` 的最坏情况（全部 `rejected`/`error`）下仍 ≤4096 字节。若未来需改动既有主题语义，再升 `schemaVersion: 2` / 启用 `xiaoyao/medicine/v2/...` 双命名空间（13.8）。
- **订阅关系扩展**：当 `MQTT_ENABLE=1` 且 `STORE_ENABLE=1` 时，companion 额外订阅 `xiaoyao/medicine/+/sync/hello`、`+/sync/batch`，允许发布 `+/sync/ack`、`+/sync/request`；`STORE_ENABLE≠1` 不订阅上述主题（v1 行为）。
- **ACL 扩展（部署时更新，占位示例）**：

```text
# 在 10.3 节 ACL 基础上新增（仅启用本地云端/补传时）
# companion 账号：
topic read  xiaoyao/medicine/+/sync/hello
topic read  xiaoyao/medicine/+/sync/batch
topic write xiaoyao/medicine/+/sync/ack
topic write xiaoyao/medicine/+/sync/request
# 药盒 box01 账号：
topic write xiaoyao/medicine/box01/sync/hello
topic write xiaoyao/medicine/box01/sync/batch
topic read  xiaoyao/medicine/box01/sync/ack
topic read  xiaoyao/medicine/box01/sync/request
```

#### 13.12.2 `sync/hello`（药盒→companion，QoS1，不 retained）

```json
{
  "schemaVersion": 1,
  "msgId": "b01-synchello-0001",
  "type": "sync.hello",
  "boxId": "box01",
  "ts": "2027-01-02T09:00:00Z",
  "deviceId": "medbox",
  "fwVersion": "0.1.0",
  "protocolVersion": "1",
  "tsSource": "synced",
  "cache": {
    "fromSeq": 1,
    "toSeq": 128,
    "pendingCount": 42,
    "oldestTs": "2026-12-26T08:00:00Z",
    "newestTs": "2027-01-02T08:00:00Z"
  },
  "maxBatchItems": 5,
  "maxPayloadBytes": 4096,
  "channels": ["event", "reminder/triggered"]
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `deviceId` | string | 是 | 云端 `device_id`（须与 `boxes` 映射一致；不一致丢弃并告警） |
| `fwVersion` / `protocolVersion` | string | 否 | 药盒固件/协议版本 |
| `tsSource` | string | 否 | `synced`/`unsynced` |
| `cache` | object | 是 | `fromSeq`/`toSeq`（药盒本地缓存序号范围）、`pendingCount`（未同步 companion 的条数）、`oldestTs`/`newestTs`（最早/最新事件原始 `ts`） |
| `maxBatchItems` | int | 否 | 药盒单批最大条数（默认建议 `5`，硬上限 `10`；须与 companion 的 `XIAOYAO_MEDICINE_CATCHUP_MAX_ITEMS` 一致或更小；实际分包仍以整包序列化后 ≤4096 字节为准） |
| `maxPayloadBytes` | int | 否 | 药盒单条消息载荷上限，默认 4096（沿用 v1） |
| `channels` | string[] | 否 | 补传包含的频道类型（`event`、`reminder/triggered`） |

- **语义**：药盒连接备端点并完成 `status online` 与 `time/sync` 校时后发布 `sync/hello`；companion 记录 `boxes` 最新状态/缓存范围并输出脱敏日志（仅 `boxId`/数量/范围/时间），**无需单独 hello 应答**，药盒发送后即可进入 `sync/batch` 发送；若 companion 本地有缺口（`sync_state(peer='box:<boxId>', stream='box_catchup').last_acked_seq` 与 `fromSeq` 不衔接），可发送 `sync/request` 指定补传范围（可选）。

#### 13.12.3 `sync/batch`（药盒→companion，QoS1，不 retained）

```json
{
  "schemaVersion": 1,
  "msgId": "b01-syncbatch-0001",
  "type": "sync.batch",
  "boxId": "box01",
  "ts": "2027-01-02T09:00:01Z",
  "batchId": "box01-20270102T090000-0001",
  "deviceId": "medbox",
  "fromSeq": 1,
  "toSeq": 2,
  "count": 2,
  "items": [
    {
      "cacheSeq": 1,
      "channel": "reminder/triggered",
      "payload": {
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
    },
    {
      "cacheSeq": 2,
      "channel": "event",
      "payload": {
        "schemaVersion": 1,
        "msgId": "b01-evt-0042",
        "type": "event",
        "boxId": "box01",
        "ts": "2027-01-02T08:03:15Z",
        "eventId": "evt-20270102-0042",
        "event": "pill_taken",
        "slot": 1,
        "detail": {
          "source": "sensor",
          "reminderId": "box01-20270102-0800-s1"
        },
        "seq": 42
      }
    }
  ]
}
```

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `batchId` | string | 是 | 批次幂等/关联键（1~64 字符，规则同 `msgId`）；**同一批次应用层重试保持 `batchId` 不变**，外层 `msgId` 可每次发布不同（QoS1 重投可相同） |
| `deviceId` | string | 是 | 云端 `device_id`，与 `boxes` 映射一致 |
| `fromSeq` / `toSeq` | int | 是 | 本批首/末条目的 `cacheSeq`：`fromSeq == items[0].cacheSeq`、`toSeq == items[-1].cacheSeq`（`fromSeq <= toSeq`）；**不要求 `cacheSeq` 连续无空洞**（药盒缓存可能跳过/淘汰个别条目导致序号稀疏） |
| `count` | int | 是 | `items` 条数，须等于 `len(items)`，范围 `1..XIAOYAO_MEDICINE_CATCHUP_MAX_ITEMS`（默认 ≤5，硬上限 ≤10）；**不要求等于 `toSeq - fromSeq + 1`**（允许稀疏）；药盒必须保证整包序列化后 ≤4096 字节（按实际字节动态分包，必要时单批 1 条） |
| `items[].cacheSeq` | int | 是 | 药盒本地缓存自增序号（FIFO 补传顺序依据，不受未校时 `ts` 回跳影响）；批内**严格递增**（`items[i].cacheSeq < items[i+1].cacheSeq`），不要求连续 |
| `items[].channel` | string | 是 | 原 v1 频道：`event` / `reminder/triggered` |
| `items[].payload` | object | 是 | **原 v1 频道消息载荷（原样）**，含自身 `msgId`/`eventId`/`reminderId`/`ts`/`tsSource`/`seq`/`slot`/`detail` 等；companion 对每个 item 复用与实时消息相同的校验/归一化/幂等路径，按 item `payload.msgId` 幂等去重（C-5） |

- **支持的事件与扩展事件**：items 的 `channel` 支持 `event` 与 `reminder/triggered`（见 `items[].channel`）；`event` 事件枚举与实时一致，包含 `missed`/`refill` 等本地扩展事件（见 §5.3）。`missed` 事件在 `sync/batch` 中与实时 `event` 使用同一业务字段校验：`detail.reminderId`（≤64，`^[A-Za-z0-9._:-]{1,64}$`）、`detail.scheduleId`（≤32）、`detail.scheduledTs`（ISO-8601 UTC）、`detail.source`（≤32，建议 `local_plan` 等）出现即校验，非法时该项 `rejected(reason="invalid_business_fields")`；映射云端 `events.type="missed"` 并随事件同步。示例 item：`{"cacheSeq":3,"channel":"event","payload":{"schemaVersion":1,"msgId":"b01-evt-0043","type":"event","boxId":"box01","ts":"2027-01-02T08:30:00Z","eventId":"evt-20270102-0043","event":"missed","slot":1,"detail":{"reminderId":"box01-20270102-0800-s1","scheduleId":"s1","scheduledTs":"2027-01-02T08:00:00Z","source":"local_plan"},"seq":43}}`。
- **FIFO 与顺序**：按药盒本地入队顺序 `cacheSeq` 升序补传（FIFO，C-5），**不以原始 `ts` 排序**（未校时可能回跳）；companion 存储保留原始 `ts`、`ts_source`、`seq` 与 `cacheSeq`（写入 `detail_json.cacheSeq` 或扩展列，待确认）；查询/展示按 `ts` 排序并保留来源时间语义。
- **补传与新事件并存**：补传期间药盒可同时在 v1 `event`/`reminder/triggered` 主题发布新事件（实时链路不中断）；两条路径都按 `msgId`/`eventId` 幂等去重，重复到达即 `duplicate`，不重复入库、不重复提醒；跨路径不依赖到达顺序。
- **接收处理语义**：
  1. **校验**：外层按 4.1/4.2 校验（`boxId` 主题一致+白名单、`type`/`schemaVersion`、`count == len(items)` 且 `1..XIAOYAO_MEDICINE_CATCHUP_MAX_ITEMS`、`items[].cacheSeq` 严格递增、`fromSeq == items[0].cacheSeq`、`toSeq == items[-1].cacheSeq`、整包 ≤4096 字节；**不要求 `cacheSeq` 连续无空洞**）；外层非法直接丢弃并脱敏告警，不推进游标；items 超上限/结构非法整批 `rejected`（药盒按错误修正后重发）。
  2. **逐项处理**：每个 item 按其 `channel` 走原 v1 校验（`event`/`reminder.triggered`）；`payload.boxId` 与主题不一致等外层/关键标识失败 → 该项 `rejected`；业务字段失败 → 该项 `rejected`（保留脱敏 `reason`，如 `invalid_business_fields`）；未知 `channel`/未知事件类型 → 不崩溃，按未知忽略/计 `rejected` 并告警（不静默丢弃）；跨键（`msgId` 不同但 `(box_id, eventId)` 命中，含云端历史合成 `msg_id`）按 13.10.3(3)③ 双唯一键规则补全/合并/裁决。
  3. **历史提醒不重播**：**补传的历史 `reminder/triggered` 默认只入库（`events` `type=reminded` 与 `reminders` 历史记录），不触发实时语音播报、不发布 `reminder/result`**，避免恢复后集中重播离线期间的旧提醒；是否对极近期（如 ≤N 分钟）未播报提醒补播待确认。实时 `reminder/triggered` 仍按 v1 播报/回执链路处理。
  4. **先落盘事务提交再 ack**：对每个 item 在单个事务内完成幂等入库（新记录 `pending`；同 `msgId` 同内容 `duplicate`；同 `msgId` 不同内容按 13.11.2 冲突裁决并写 `conflicts`，终态 `conflict` 并保留胜出内容；双唯一键命中按 13.10.3(3)③ 处理）→ 事务提交成功后才累计 `ackedSeq`；事务失败/磁盘满/存储不可用 → **不 ack**（或 `sync/ack` 返回 `status="error"` 且不推进 `ackedSeq`），药盒退避重发，不丢数据。
  5. **确认水位 `ackedSeq`**：本批按 `cacheSeq` 升序已到终态（`accepted`/`duplicate`/`conflict`/`rejected` 终态处理）的最大 `cacheSeq`（允许稀疏，不要求连续）；若某项为可重试 `error`（暂存失败等），`ackedSeq` 取该 `error` 项之前一条已终态条目的 `cacheSeq`（无则 0），不得越过 `error` 项；后续项结果仍可在 `results` 中报告但水位不越过，药盒从缺口重传（幂等）。
  6. **无数据丢失**：未收到成功 ack 的条目药盒必须保留在本地缓存；companion 未提交成功不得推进水位；重复批次幂等返回相同 `results`/水位；`sync_state(peer='box:<boxId>', stream='box_catchup').last_acked_seq` 随事务更新。
- **≥7 天缓存接收语义**：药盒离线缓存义务为至少 7 天事件（C-5）；companion 对补传事件**不按原始 `ts` 年龄拒绝**（即使 `ts` 早于 7 天仍接收并尽力入库，受本地磁盘/保留期策略约束）；超过保留期的历史事件仍会入库后按保留期规则处理（未同步云端前不自动清理，13.10.5）；若持续积压超阈值记告警/限流背压（不静默丢弃）。

#### 13.12.4 `sync/ack`（companion→药盒，QoS1，不 retained）

```json
{
  "schemaVersion": 1,
  "msgId": "cmp-syncack-0001",
  "type": "sync.ack",
  "boxId": "box01",
  "ts": "2027-01-02T09:00:02Z",
  "batchId": "box01-20270102T090000-0001",
  "ackedSeq": 2,
  "nextSeq": 3,
  "acceptedCount": 1,
  "duplicateCount": 1,
  "conflictCount": 0,
  "rejectedCount": 0,
  "errorCount": 0,
  "results": [
    {"cacheSeq": 2, "channel": "event", "msgId": "b01-evt-0042", "status": "duplicate"}
  ]
}
```

> 紧凑规则：`results[]` **只列非 `accepted` 项**（上例 `cacheSeq=1` 为 `accepted`，仅在 `acceptedCount=1` 中计数、不逐条列出）；`count ≤10` 时最坏情况（全部 `rejected`/`error`，含 `msgId` ≤64 字符与脱敏 `reason`）整包仍 ≤4096 字节。`results[]` 省略或为空表示除计数汇总外其余项均为 `accepted`。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `batchId` | string | 是 | 对应 `sync/batch.batchId`（幂等关联） |
| `ackedSeq` | int | 是 | 确认水位（0 表示无推进；按 `cacheSeq` 升序计，允许稀疏，不越过 `error` 项）；药盒据此标记本地缓存项已同步并推进发送游标 |
| `nextSeq` | int | 否 | 建议下次发送起点（`ackedSeq+1` 或首个 `error` 的 `cacheSeq`） |
| `acceptedCount` / `duplicateCount` / `conflictCount` / `rejectedCount` / `errorCount` | int | 是 | 汇总计数（脱敏观测）；`accepted` 项不逐条列入 `results[]` |
| `results[]` | object[] | 否 | **仅列非 `accepted` 项**（`duplicate`/`conflict`/`rejected`/`error`）；逐项含 `cacheSeq`、`channel`、`msgId`、`status`、可选 `reason`（脱敏错误码，不含药名/原文）；全部 `accepted` 时省略（或空数组），整包 ≤4096 字节 |
| `retryAfterMs` | int | 否 | `error` 时建议重试延迟（毫秒） |

- 药盒收到 `sync/ack` 后：按 `batchId` 对应批次与 `ackedSeq` 推进补传游标（`results[]` 未列出的项按 `accepted` 处理；`results[]` 省略时除非计数显示异常否则全部视为 `accepted`）、重发 `error` 或缺口部分；收到 `batchId` 重复 ack 幂等忽略；超时未收到 ack 按指数退避重发同一 `batchId`；`rejected` 项标记终态并本地告警（是否允许人工重传待确认），不无限重试；**本地缓存仅在收到 ack 且满足保留期策略后清理**（未同步项不删除，满时告警优先保留未同步数据，C-5/E-09）。
- `sync/request`（可选，companion→药盒，QoS1 不 retained）：外层带 `cmdId`、`fromSeq`、`toSeq`、可选 `validUntil`、`reason`（如 `gap_detected`/`db_restored`）；范围允许稀疏（药盒仅补传闭区间内实际存在的缓存条目）；药盒按命令规则（忽略 `retain=1`、`cmdId` 去重、过期拒绝）从指定 `cacheSeq` 起补传，无法满足时回 `ack`（`cmd: "sync.request"`、`result: "unsupported"` 等，沿用 5.6 通用 `ack`）。

#### 13.12.5 载体取舍（待确认，E-09/D-09）

- **阶段 1 建议**：轻量事件/提醒补传**优先沿用 MQTT `sync/*` 新主题**（复用现有 broker、TLS、ACL、鉴权与 paho 客户端，零新增服务端口）；单条仍受 4096 字节上限，`sync/batch` 默认单批 ≤5 条（硬上限 ≤10）并按实际序列化字节动态分包；`sync/ack` 采用紧凑结果（仅列非 `accepted` 项），确保请求/响应整包均 ≤4096 字节。
- **候选二**：companion 内模块提供**本地 HTTP 批量补传/查询接口**（适合大批次/OCR 图片/断点续传），需独立 Token/角色、TLS 或可信局域网限制、限流与请求体上限，且不改变 `/api/v1` 契约（C-9）；作为后续可选扩展（E-09/E-11），阶段 2 不默认启用。

---

### 13.13 自动故障转移配合（companion 作为备端点）

> **状态**：v1.x 演进设计（阶段 1 规格草案，**待审核/待确认**）。自动故障转移由**药盒端发起并执行**（C-2/C-3），companion 仅作为备端点提供数据面与配合，**不主动修改药盒模式**。

#### 13.13.1 companion 备端点就绪条件

| 序号 | 就绪条件 | 未满足时行为/状态 |
|---|---|---|
| R-1 | Jetson 本地 `mosquitto` 系统服务运行，监听 **TLS 8883**（对局域网可达，建议绑定局域网接口并配防火墙仅允许可信网段；联调明文 1883 仅可信局域网并显著告警） | 不可用：companion 无法承接备端点；本地告警，重连退避 |
| R-2 | `password_file` + `acl_file` 生效：`xiaoyao-companion` 与每盒 `box-<boxId>` 独立账号，含 13.12.1 `sync/*` 主题 ACL 扩展；禁止匿名与 `#` 通配 | ACL/账号缺失：药盒连接失败或无法发布补传，记录脱敏错误，限频告警 |
| R-3 | companion MQTT 客户端已连接本地 broker（`connected()==True`），已订阅 `xiaoyao/medicine/+/...` 及（启用时）`+/sync/hello`、`+/sync/batch`，并可发布 `time/sync`、`reminder/result`、`sync/ack`、`sync/request` | 未连接：记录 `not_ready`，不宣称备端点就绪；重连后重新订阅并读取 retained `status` |
| R-4 | `XIAOYAO_MEDICINE_MQTT_ENABLE=1` 且 `XIAOYAO_MEDICINE_STORE_ENABLE=1`（本地云端角色需要持久化承接补传/本地查询）；存储打开成功、磁盘可写、schema 校验通过 | 仅 MQTT 启用但存储关闭：为 `degraded`/v1-only（可播报/回执，但不承诺补传落盘/本地云端），启动日志告警；存储失败：降级 v1 并告警 |
| R-5 | 配对与映射已完成：`boxId ↔ device_id` 绑定（`boxes` 表/`XIAOYAO_MEDICINE_BOX_DEVICE_MAP`）、备端点地址/CA/账号已下发药盒（E-10 待细化） | 未配对/映射缺失：拒绝对应 `boxId` 的补传/同步（白名单校验），日志告警 |
| R-6 | 时间同步可用：`time/sync` 命令路径正常（v1 已有）；药盒未校时不发计划触发（v1 规则） | 时间同步失败：记录告警，按 v1 降级，不触发提醒播报误判 |
| R-7 | 可选：云端同步配置齐全且健康（不阻塞备端点就绪；仅影响「恢复后上云」速度） | 云端不可达：本地继续存储/播报，事件 `pending` 排队（C-4） |

> companion 可输出脱敏就绪状态日志（`ready` / `degraded` / `unavailable`，仅元数据，不写 `/api/v1/status`，C-9）。

#### 13.13.2 药盒侧故障转移参数（已完成确认 + 待细化）

| 参数 | 状态/值 | 说明 |
|---|---|---|
| 连续失败阈值 | **已确认（C-2）**：默认 `3` 次（可配） | 连续心跳/请求失败达到阈值判定主端点失联；单次抖动不切换 |
| 请求/心跳超时 | **已确认（C-2）**：约 **10~30 秒**范围（可配）；默认取值按联调确定（建议默认 15s，待确认 E-08） | 超时计数与失败次数共同判定 |
| 主端点探测方式 | 待细化（E-08）：MQTT 连接/keepalive/PINGRESP/重连结果 + HTTP 健康探测（如 `/api/status`）或业务请求失败；主 MQTT 可用但 HTTP 不可达时的判定待确认 | 由药盒执行；companion 不参与判定 |
| 切换冷却/防抖 | 待细化（E-08）：建议切换冷却 ≥30~60s、指数退避、避免主备频繁来回；Wi-Fi 断线先等网络恢复不盲目切换 | 由药盒执行 |
| 回切探测与滞回 | **已确认恢复后自动回切（C-3）**；细化项（E-08）：主端点恢复探测周期、连续成功阈值（建议 2~3 次）、回切冷却/滞回（建议 30~60s）、回切前待补传/游标确认策略 | 由药盒执行；companion 不争抢主端点 |
| 主备均不可达 | 继续本地缓存（≥7 天，C-5）与本地提醒；告警/指示；恢复任一可达端点后按游标补传/回切 | 药盒本地执行 |

#### 13.13.3 切换与回切流程中 companion 的职责

```text
[主端点失联（药盒连续 3 次失败/超时）]
  └─ 药盒自动切到备端点（Jetson 本地 broker）                 ◀── 药盒发起；companion 不主动改模式
       ├─ 连接 8883（TLS+账号+ACL）→ 注册 LWT → 发布 retained status online
       ├─ companion 读取 retained status，记录 boxes.mode=secondary/last_seen（仅记录）
       ├─ companion 按需发送 time/sync（v1：连接后一次 + unsynced/time_skew 按需 + 周期）
       ├─ 药盒完成校时 → 发布 sync/hello（缓存范围/数量）
       ├─ companion 记录缓存范围；若有缺口可选发送 sync/request（不阻塞等待）
       ├─ 药盒 FIFO 发送 sync/batch（可并行实时 event/reminder/triggered）
       ├─ companion 校验 → 幂等入库/冲突裁决 → 事务提交 → 发布 sync/ack（先落盘再 ack）
       ├─ 实时 reminder/triggered：按 v1 播报 + reminder/result（不阻塞 MQTT 回调）
       └─ 本地新事件入库后唤醒云同步 worker：云端可达则异步推送；不可达则 pending 排队（不阻塞接收/播报）
[主端点恢复（药盒探测连续成功达阈值）]
  └─ 药盒自动回切主端点（C-3）；companion 不阻止、不争抢
       ├─ 药盒断开备端点 → 本地 broker 出现 LWT/offline retained status
       ├─ companion 记录 boxes.status=offline（不推断已回切/不修改药盒配置）
       ├─ 药盒在独立模式直报云端的事件 → companion 经增量拉取（游标）获知并去重镜像
       ├─ companion 尚未推送的本地事件（故障期间产生）→ 恢复后继续推送云端（幂等）
       └─ 同一事件可能经「药盒直报云端 + companion 补传/推送」重复到达 → 按 msgId/eventId 幂等汇聚
```

- **companion 职责清单**：
  1. **就绪与承接**：满足 13.13.1 就绪条件；接收药盒备端点连接、status/heartbeat/event/reminder/ack 与 `sync/*` 补传；保留 v1 retained `status`/LWT/心跳/时间同步语义。
  2. **先落盘再 ack**：补传批次事务提交后回 `sync/ack`；存储不可用/磁盘满时不 ack 并告警，药盒保留缓存重试（不丢数据）。
  3. **不阻塞**：MQTT 回调只做校验/入队/异步提交；TTS 播报、SQLite 事务、云同步均在 worker/线程中限时执行，不阻塞药盒接收与 v1 回执。
  4. **不主动改药盒模式**：不发布切换/回切命令；不替代药盒健康判定；不改药盒主/备配置（配对/配置管理除外，E-10）。
  5. **恢复后继续云同步**：故障期间 companion 本地存储的事件保持 `pending`；云端恢复（或药盒回切后云端可达）时按 13.11 游标/队列继续推送；与药盒直报云端的事件经幂等键去重汇聚。
  6. **状态与日志**：记录 `boxes.mode/status/last_seen`（供本地查询/运维）、补传批次计数/水位/积压（脱敏）；不写 `/api/v1/status`（C-9）。
  7. **回切滞留数据**：回切瞬间未完成的 ack/补传由药盒重试或回切前完成待补传确认（药盒侧策略 E-08）；未确认数据药盒不清理；companion 侧数据保留并按需与云端对齐。

#### 13.13.4 局域网安全、配对与凭据（配合 13.7）

- **局域网明文限制**：备端点默认 v1 安全基线——自签 CA 单向 TLS 8883 + 用户名密码 + 按 `boxId` ACL；`XIAOYAO_MEDICINE_MQTT_TLS=0` 明文 1883 **仅限可信局域网临时联调**且启动显著告警，上线前必须恢复 TLS；禁止把 broker/本地服务暴露到公网或不可信网络；mTLS 可选二期（E-10）。
- **凭据/配对**：备端点账号 `box-<boxId>`、CA、地址、`boxId ↔ device_id` 映射通过配对流程下发（一次性配对码/QR + 物理按键/管理员确认，E-10 待细化）；与阿里云主端点凭据**完全独立**、各自轮换；不入库、不打印日志、不进命令行；支持解绑/吊销。
- **ACL 最小权限**：每药盒仅能读写自己 `boxId` 下 v1 主题与 `sync/*` 主题；companion 账号仅读写约定主题；均禁止 `xiaoyao/power`/`xiaoyao/power/#` 与 `#` 通配；详见 13.12.1 扩展。
- **本地 HTTP（若未来启用）**：独立 Token/角色、TLS 或仅可信网段、限流、请求体上限，不改变 `/api/v1` 契约（C-9/E-11）。

---

### 13.14 本地云端模块结构与环境变量

> **状态**：v1.x 演进设计（阶段 1 规格草案，**待审核/待确认**）。阶段 2 预计仅用 Python 标准库 `sqlite3` + 标准库 HTTP 客户端（`urllib.request`/`ssl`），**尽量不新增第三方依赖**；不改 `/api/v1` 与 `mobile/`（C-9）。

#### 13.14.1 模块划分（阶段 2 实施建议）

| 模块 | 状态 | 职责 | 依赖/约束 |
|---|---|---|---|
| `companion/medicine.py` | 现有入口（保持） | 药盒 MQTT 客户端与入口 `start_medicine_service`；保留 v1 校验/去重/播报/回执/time-sync；启用存储时额外订阅 `sync/hello`、`sync/batch`，发布 `sync/ack`/`sync/request`；调用存储层落盘与冲突处理；按开关启动/停止存储与同步模块 | 延续现有延迟导入 `paho-mqtt>=2.0`、默认关闭、失败降级、回调不阻塞 |
| `companion/medicine_store.py` | 新增（阶段 2） | SQLite 打开/迁移/建表/索引、CRUD（events/reminders/plans/plan_versions/drafts/boxes/sync_state/conflicts/time_sync/meta）、幂等去重、冲突日志写入、保留期清理、在线备份/导出/清除、权限与降级处理 | 仅标准库 `sqlite3`；不依赖 paho/网络；可离线单测；线程安全封装（单写 worker/锁） |
| `companion/medicine_sync.py` | 新增（阶段 2） | companion ↔ 阿里云同步引擎：待推送批次、增量拉取、游标、幂等、冲突裁决、退避重试、对端状态机、token 加载与 HTTPS 校验、脱敏日志 | 标准库 `urllib.request`/`ssl` + 存储层 API；后台线程默认关闭；可注入假时钟/fake HTTP 做离线单测 |
| `companion/medicine_presence.py` | 新增（Q-25，v1.x 演进） | 药盒在场检测：BLE 滚动认证标识帧编解码与校验（配对共享密钥派生、防伪造/重放/追踪）、可插拔扫描器接口、BlueZ 只读扫描实现（`bluetoothctl`）、RSSI 阈值/滞回/防抖状态机与广播丢失超时 T、BLE 异常 fail-safe | 仅标准库（`hmac`/`hashlib`/`subprocess`）；零新增第三方依赖；离线单测注入假扫描器/假时钟 |
| `companion/medicine_q25.py` | 新增（Q-25，v1.x 演进） | 「分身」运行时：基于本地已确认计划副本独立调度到点提醒、双端确定性 `reminderId`、在场/接管切换判定、本地 `reminded(source=local)` 事件与 `reminders` 去重 | 复用 `medicine_store` 计划/提醒/事件 API；随 `MedicineMqttService` 生命周期启停，不新增进程/端口；默认关闭 |
| `companion/main.py` / `companion/remote.py` / `companion/tts.py` | 现有（不改契约） | 仅沿用现有 `_start_medicine` 启动路径；不修改 `/api/v1`、`/status` 字段与 TTS 链路 | 不新增端口/常驻进程（C-6/C-9） |

- **生命周期**：沿用 6.1 启动模式（`--wake` / `--mic` 启动；文字模式不启动；`--no-voice` 可启动并落盘）；启动顺序：现有远程服务 → 药盒 MQTT（v1）→ 存储打开/迁移（若启用）→ 订阅 `sync/*`（若启用）→ 启动同步线程（若启用）。任一阶段失败仅记录脱敏错误并降级，**不影响主程序、唤醒/远程服务与关机流程**。
- **关闭**：先置停止事件并等待同步线程退出（有超时上限，如 ≤5s）→ 停止 MQTT/worker → SQLite `wal_checkpoint(TRUNCATE)` 并关闭连接；有界耗时，不阻塞关机窗口（关机中提醒仍按 v1 `skipped(shutting_down)` 处理）。
- **不新增本地监听端口**：阶段 2 不提供本地 HTTP 查询/补传接口（本地查询为内部函数/后续阶段扩展，E-11/C-9）；不新增独立常驻服务进程（C-6）。

#### 13.14.2 新增环境变量（建议名与默认值；全部默认关闭/最小暴露）

> 现有 v1.0 环境变量（第 8 节：`XIAOYAO_MEDICINE_MQTT_*`、`BOX_IDS`、`REMINDER_TTL_SEC`、`TTS_TEMPLATE`、`PLAYED_RECEIPT`、`LOG_REDACT`、`TIME_SYNC_INTERVAL_SEC`）语义**不变**。新增变量非法值一律告警并回落默认（或保持关闭），不崩溃主程序；凭据不写日志/错误消息/命令行。

| 环境变量 | 默认值 | 说明与非法值回落 |
|---|---|---|
| `XIAOYAO_MEDICINE_STORE_ENABLE` | 空（关闭） | 仅值 `1` 启用本地存储；其他非空值告警并保持关闭；需 `MQTT_ENABLE=1` 才实际启用 |
| `XIAOYAO_MEDICINE_DB_PATH` | `~/.local/share/xiaoyao/medicine/medicine.db` | SQLite 文件路径（展开 `~`）；目录自动创建 `0700`、文件 `0600`；为空回落默认；不可写/打开失败则存储停用并降级告警，主程序继续 |
| `XIAOYAO_MEDICINE_RETENTION_DAYS` | `90`（建议，待确认） | 本地明细保留天数，1~3650 整数；非法回落 `90` |
| `XIAOYAO_MEDICINE_CONFLICT_RETENTION_DAYS` | `90`（建议，待确认） | 脱敏冲突日志保留天数，1~3650 整数；非法回落 `90` |
| `XIAOYAO_MEDICINE_SYNC_ENABLE` | 空（关闭） | 仅值 `1` 启用云同步；需 `STORE_ENABLE=1` 且云配置齐全，否则告警并保持关闭/降级 |
| `XIAOYAO_MEDICINE_CLOUD_BASE_URL` | 空 | 阿里云后端基址（占位，不含真实 IP）；同步启用时必填，为空/非法（含 userinfo/query 等）则同步停用并告警；默认要求 `https://` |
| `XIAOYAO_MEDICINE_CLOUD_TOKEN` | 空 | 云同步 Bearer token（与 `_TOKEN_FILE` 二选一；同时配置时建议 `_TOKEN_FILE` 优先并告警，或直接报错，待确认）；**永不打印**；缺失则同步停用告警 |
| `XIAOYAO_MEDICINE_CLOUD_TOKEN_FILE` | 空（建议本地路径如 `~/.config/xiaoyao/medicine-cloud.token`，待确认） | token 文件路径（`0600`/`0400`，属主本人）；权限过宽/不可读则拒绝加载并记错误；不写日志 |
| `XIAOYAO_MEDICINE_CLOUD_ALLOW_INSECURE` | 空 | 仅值 `1` 允许 `http://` 联调（可信网络/本机，启动显著告警）；仅 `1` 生效，其他值告警并忽略（默认拒绝明文） |
| `XIAOYAO_MEDICINE_BOX_DEVICE_MAP` | 空 | `boxId:device_id` 逗号列表（如 `box01:medbox`，占位）；未配置时是否以 `boxId==device_id` 兜底告警待确认（E-02） |
| `XIAOYAO_MEDICINE_SYNC_INTERVAL_SEC` | `300`（建议，待确认） | 周期兜底同步间隔，30~3600 整数；非法回落 `300` |
| `XIAOYAO_MEDICINE_SYNC_BATCH_SIZE` | `100`（建议，待确认） | 单次推送/拉取最大条数，1~200 整数；非法回落 `100` |
| `XIAOYAO_MEDICINE_SYNC_TIMEOUT_SEC` | `10`（建议，待确认） | 云 HTTP 请求超时秒数，1~60 整数；非法回落 `10` |
| `XIAOYAO_MEDICINE_SYNC_BACKOFF_MAX_SEC` | `300`（建议，待确认） | 同步失败指数退避上限，10~3600 整数；非法回落 `300` |
| `XIAOYAO_MEDICINE_CATCHUP_MAX_ITEMS` | `5`（建议，待确认） | companion 接受的 `sync/batch` 单批最大 `items` 数，1~10 整数；超限整批 `rejected`；非法回落 `5`（药盒仍须保证整包序列化后 ≤4096 字节，按实际字节动态分包） |
| `XIAOYAO_MEDICINE_Q25_ENABLE` | 空（关闭） | **Q-25 分身模式总开关**（默认关闭，Q-20）；仅值 `1` 启用；需 `MQTT_ENABLE=1`+`STORE_ENABLE=1`+`SYNC_ENABLE=1` 且配对密钥/云配置有效，否则告警降级回退 v1.0 基线；非 `1` 告警保持关闭。详见 §13.16 |
| `XIAOYAO_MEDICINE_Q25_PAIRING_KEYS` | 空 | Q-11 配对共享主密钥列表：`boxId:64位十六进制`（32 字节）逗号/分号分隔，如 `box01:<占位演示值>`；**明文仅用于派生，永不写日志/库/文档**；缺失或非法项告警；无有效项时 Q-25 未启用（回退 v1）。详见 §13.16.3 |
| `XIAOYAO_MEDICINE_Q25_RSSI_NEAR_DBM` | `-60` | 近阈值（dBm，-127~20 整数）：`COMPANION_TAKEOVER → BOX_PRESENT` 需连续有效样本 `rssi >= 近阈值`；非法回落 `-60`；需大于远阈值（否则成对回落默认）。建议联调标定 |
| `XIAOYAO_MEDICINE_Q25_RSSI_FAR_DBM` | `-75` | 远阈值（dBm，-127~20 整数）：`BOX_PRESENT → COMPANION_TAKEOVER` 需连续有效样本 `rssi <= 远阈值`；非法回落 `-75`；与近阈值之间为滞回带（保持原状态）。建议联调标定 |
| `XIAOYAO_MEDICINE_Q25_DEBOUNCE_SAMPLES` | `3` | 连续有效认证样本数（1~30 整数）：进/出 `BOX_PRESENT` 均需达到该样本数；非法回落 `3` |
| `XIAOYAO_MEDICINE_Q25_ABSENCE_TIMEOUT_SEC` | `15` | 广播丢失超时 T（秒，2~300 整数）：`BOX_PRESENT` 下连续 T 秒无有效认证广播 → 自动 `COMPANION_TAKEOVER`；非法回落 `15` |
| `XIAOYAO_MEDICINE_Q25_ROTATE_SEC` | `5` | 认证标识轮换周期（秒，1~60 整数）：时间片 `counter = floor(unix秒 / rotate_sec)`，**须与药盒固件一致**；非法回落 `5` |
| `XIAOYAO_MEDICINE_Q25_REPLAY_WINDOW_SLICES` | `1` | 防重放窗口（时间片数，0~10 整数）：接受 `counter >= 当前时间片 - 该值`；非法回落 `1` |
| `XIAOYAO_MEDICINE_Q25_CLOCK_SKEW_SLICES` | `1` | 允许超前时间片数（0~10 整数）：接受 `counter <= 当前时间片 + 该值`（容忍两端的时钟偏差）；非法回落 `1` |
| `XIAOYAO_MEDICINE_Q25_DUE_WINDOW_SEC` | `120` | 到点触发补窗口（秒，0~3600 整数）：仅当 `计划时刻 <= now <= 计划时刻 + 窗口` 时触发本地提醒，避免长时间离线后集中补播；非法回落 `120` |

- 既有 `XIAOYAO_MEDICINE_LOG_REDACT` 默认 `1` 同样作用于存储/同步/补传模块；冲突日志始终脱敏（即使 `REDACT=0` 也不记录药名/剂量/原文进 `conflicts`）。`REDACT=0` 仅排障时临时用于应用日志。

#### 13.14.3 失败降级与主程序解耦

| 故障场景 | 行为 |
|---|---|
| 未安装 `paho-mqtt` / broker 不可达 | 与 v1 一致：清晰日志，主程序继续；存储/同步不启动 |
| 存储打开/迁移失败/磁盘满 | 存储停用并降级为 v1（不落盘、不订阅 `sync/*`、不 ack 补传）；同步停用；主程序/播报/回执不受影响 |
| 云同步配置缺失/token 无效/云端不可达/接口 404 | 本地存储与补传继续；同步进入 `disabled`/`degraded`/`backoff`，待同步事件 `pending` 排队不丢，限频脱敏告警 |
| 云端鉴权失败（401/403） | `degraded` 退避重试，限频告警（不刷屏），不打印 token |
| 本地数据库损坏 | 启动校验失败则降级 v1 并告警（不删除文件）；运行期 SQLite 异常捕获后降级，不 ack 未落盘补传 |
| Q-25 开关/依赖/计划副本缺失 | 未启用/缺配对密钥/缺 `STORE_ENABLE=1` 或 `SYNC_ENABLE=1`/无有效云端已确认计划副本：脱敏告警并降级回退 v1.0 基线（不进入在场静默与独立调度，不影响 v1 提醒播报/回执）；计划同步到达后自动恢复生效（§13.16） |
| Q-25 BLE 不可用/扫描异常 | fail-safe：**不静默**，强制 `COMPANION_TAKEOVER`（有有效计划副本则接管独立提醒，否则回退 v1 基线）；脱敏告警并定期重试扫描，BLE 恢复后重新评估在场（§13.16.5） |
| 关机/停止 | 有界超时停止同步线程、checkpoint/关闭数据库；关机窗口提醒仍按 v1 `skipped(shutting_down)` 立即回执不阻塞；Q-25 运行时随服务停止（待播本地提醒记录 `skipped(shutting_down)`，无 MQTT 回执） |

---

### 13.15 待细化/待确认项清单（阶段 1 汇总）

> 已确认原则 C-1~C-9 与 2027-01-02 已确认 5 项不再列为待确认；下表汇总阶段 1 草案中的建议默认值及仍需主人/联调确认的细节，关联评估清单 D-01~D-15（评估报告 `medicine-dual-mode-assessment.md`，仓库外只读）与本节 E-01~E-13。

#### 13.15.1 已确认（不再重复确认）

| 项 | 确认内容 | 对应 |
|---|---|---|
| 双向同步与冲突 | 陪伴机器人服药数据与阿里云双向同步；药盒为数据源；原始时间戳/版本为准；冲突按最新 `ts` 取胜并记录脱敏冲突日志；`ts` 相等 tie-breaker 与日志保留期待细化 | C-1、五项决策① |
| 自动回切 | 恢复联网后自动回切阿里云主端点 | C-3、五项决策② |
| 自动故障转移 | 连续 3 次心跳/请求失败或约 10~30 秒超时可配（药盒端发起） | C-2、五项决策③ |
| 离线缓存/补传 | 药盒至少 7 天事件、FIFO 顺序、按 `msgId` 幂等去重、连上陪伴机器人即增量补传、不丢数据 | C-5、五项决策④ |
| 本地云端形态 | companion 内模块（与 `companion/medicine` 集成），不新增独立常驻服务进程 | C-6、五项决策⑤ |
| 数据模型路线 | 优先复用/对齐 `iot-smart-medicine-box` Flask+MQTT（events/drugs/drafts/confirmed/OCR）；手机端 v1 暂不改（不改 `/api/v1` 与 `/status`）；主备端点=局域网 Wi-Fi（主阿里云 MQTT/HTTP，备 Jetson 本地） | C-7/C-8/C-9 |

#### 13.15.2 待细化/待主人确认项（阶段 1 建议 + 状态）

| 编号 | 待细化/待确认项 | 阶段 1 建议（草案） | 状态 | 关联 D/E |
|---|---|---|---|---|
| T-01 | `ts` 相等 tie-breaker | 主人 Q-08 已拍板：依次 `source_priority`（药盒源 `box_mqtt`/`box_catchup` 平级 > `local` > `cloud_sync`）→ `version` → `seq` → 规范化 `content_hash` 字典序；两端确定性一致；已实现并与文档对齐（13.11.2）；未校时事件是否改以 `seq`/`received_at` 优先仍待确认 | **已确认（Q-08）；实现已对齐** | E-01 / D-01 |
| T-02 | 冲突日志保留期与位置 | 本地 SQLite `conflicts` 表 + 脱敏应用日志；建议默认 90 天（`XIAOYAO_MEDICINE_CONFLICT_RETENTION_DAYS`）；是否上报云端审计 | **待确认** | E-01 / D-05、C-1 |
| T-03 | 本地保留期/加密/备份/清除 | 建议默认 90 天明细（`XIAOYAO_MEDICINE_RETENTION_DAYS`）；未同步不清理；OS 磁盘加密 + `0700/0600` 一期，应用层加密（需依赖/密钥管理）待定；SQLite 在线备份与周期待定；本地导出/清除需显式操作 | **待细化/待确认** | E-05 / D-05 |
| T-04 | 云端 API 扩展与跨仓库归属 | 新增 `/api/sync/v1/events`（推/拉）、`/api/sync/v1/plans`（拉/可选推）、健康探测；保留旧 `/events`、`/api/events`、`/api/med*` 兼容；`iot-smart-medicine-box` 仓库 `server/` 改造归属与排期 | **待主人确认** | E-06 / D-06 |
| T-05 | 云同步鉴权与 token 管理 | Bearer token 独立同步账号/最小权限；token 仅环境变量或 `0600` 文件；强制 HTTPS（`ALLOW_INSECURE` 仅联调）；轮换/吊销/限流/审计；`_TOKEN` 与 `_TOKEN_FILE` 优先级 | **待细化/待确认** | E-06 / D-06 |
| T-06 | 回切滞回/参数默认值 | 已确认阈值 3 次/10~30s 可配；建议超时默认 15s、回切连续成功 2~3 次、冷却/滞回 30~60s、探测周期；主 MQTT 与 HTTP 单通判定；回切前待补传确认策略 | **待联调确认** | E-08 / D-08 |
| T-07 | OCR 原图/草稿文本是否上云或缓存 | companion 默认不存原图、不代理 `/med/upload`；`raw_ocr` 文本/草稿缓存范围；离线期间药盒 OCR 队列与配额 | **待主人确认** | E-04 / D-04 |
| T-08 | 漏服 `missed` 判定与 `taken` 映射 | `missed` 生成方（药盒/companion/云端）、提醒后确认时限；`taken` 映射传感器/按键/称重；`refill`/其他扩展 `type` | **待主人/业务确认** | E-12 / D-12 |
| T-09 | `boxId ↔ device_id`、`slot ↔ compartment` 映射与命名 | 配对时绑定 1:1 显式映射（`XIAOYAO_MEDICINE_BOX_DEVICE_MAP`）；未配置是否允许 `boxId==device_id` 兜底；云端扩展 `compartment`/虚拟药格规则 | **待确认** | E-02 / D-02 |
| T-10 | `plan/set`/`plan/state` 启用与计划权威/版本 | 保留云端人工确认闸门与 LWW；`planVersion/baseVersion` 辅助；companion 阶段 2 默认只读镜像计划，是否允许本地改计划上行 `POST /api/sync/v1/plans`；`scheduleId` 生成规则（候选 `s-<draft_id>`） | **待主人确认** | E-03 / D-03 |
| T-11 | 补传载体与批次细节 | 阶段 2 默认 MQTT `sync/*` 新主题（整包 ≤4096 字节按实际字节动态分包，默认 ≤5 条/批、硬上限 ≤10；`sync/ack` 紧凑结果仅列非 `accepted` 项）；本地 HTTP 批量接口作为后续可选；`sync/hello` 是否需应答、`sync/request` 是否启用；`rejected` 项终态处理与人工重传 | **待细化/待确认** | E-09 / D-09 |
| T-12 | 补传历史提醒是否补播 | 默认补传历史 `reminder/triggered` 仅入库不重播；是否对极近期（如 ≤N 分钟）未播报提醒补播 | **待确认** | E-09 / C-5 |
| T-13 | 云端未扩展时的降级模式 | 仅本地存储 + 待同步排队；是否允许只读拉取现有 `/api/med`、`/api/med/confirmed` 最小镜像；禁止向旧 `/events` 无幂等推送 | **待主人确认** | E-06 / D-06 |
| T-14 | 配对/端点下发/是否 mTLS/解绑吊销/凭据轮换 | 一次性配对码/QR + 物理或管理员确认；备端点账号独立；mTLS 可选二期；ACL 扩展部署流程 | **待细化/待确认** | E-10 / D-10 |
| T-15 | 药盒硬件/缓存容量/固件归属 | 药盒端缓存介质（≥7 天基线外上限）、TLS/RTC/闪存能力、补传固件归属与排期 | **待药盒成型确认** | E-07 / D-07 |
| T-16 | 时间口径与时区 | 统一 UTC 存储/传输、展示按 `Asia/Shanghai`；未校时事件 LWW 处理；跨时区/多家庭是否涉及 | **待细化** | E-12 / D-13 |
| T-17 | 本地查询接口与手机端后续 | 阶段 2 仅内部查询函数、不新增端口/不改 `/api/v1` 与 `mobile/`；后续 `API v2/medicine` 或独立端口 + 独立 token 另开协议与 PR | **v1 暂不做（已确认 C-9）**；后续待细化 | E-11 / D-11 |
| T-18 | 验收标准 | 断网/断云/断 Jetson 场景不丢不重、提醒准时、恢复后一致、切换耗时上限、补传积压/冲突日志核对；阶段 2 离线单测覆盖存储/同步/补传幂等与降级 | **待细化（联调前补充）** | E-13 / D-15 |
| T-19 | Q-25 分身模式参数与跨端对齐 | 已确认 Q-25（2027-01-02）：BLE 认证广播 + RSSI 在场检测、在场静默/离场接管、确定性 `reminderId`、`skipped(box_present)`、计划副本云镜像、默认关闭；已实现（§13.16）并以离线单测覆盖；BLE 广播帧/company ID、轮换周期、RSSI 近/远阈值、防抖样本、超时 T、广播间隔/功率、BlueZ 实测输出格式与 `bluetoothctl` 版本适配、`missed` 生成规则等需**联调标定/确认** | **已确认（Q-25）+ 联调参数待校准** | Q-25 / E-13 |

#### 13.15.3 阶段 2 实现边界（本阶段不做）

- 本阶段（PR）**仅修改 `docs/protocol-medicine.md`**，不修改任何代码、测试、`requirements.txt`、`docs/protocol.md`、`mobile/` 或其他文件。
- 阶段 2 预计实现范围（另开 PR，待本规格审核确认后）：`companion/medicine_store.py`、`companion/medicine_sync.py`、`companion/medicine.py` 扩展（补传接收/存储/同步启动集成）、对应离线 `pytest` 测试；仅用标准库 `sqlite3` + 标准库 HTTP 客户端；不改 `/api/v1`、`/status` 与手机端。
- 云端扩展（`iot-smart-medicine-box` 仓库 `server/`）与药盒双端点/离线缓存固件属跨仓库后续 PR，归属与排期待主人确认（T-04/T-15）。

---

### 13.16 Q-25 演进节：companion 独立提醒与「分身」在场切换（v1.x 演进，已实现，默认关闭）

> **状态与依据**：主人 2027-01-02 已确认 **Q-25**（药盒为其「用药提醒分身」：companion 本地缓存已确认计划副本 + 独立到点提醒；在场检测 = 药盒 BLE 广播 + Jetson RSSI 测距；药盒在场时 companion 完全静默，不在场时 companion 接管独立提醒；药盒自身始终独立提醒）；本节目径与药盒仓库 `docs/design/esp32_architecture.md` v0.3 r3 §1.9 / `esp32_requirements.md` Q-25（只读参考）及 §13.10~13.15 对齐，**不改变 v1.0 基线（第 1~12 节）与 13.10~13.15 既有规格**。Q-25 为 **演进能力、默认关闭、手动启用（Q-20）**；未启用或依赖缺失时告警降级、回退 v1.0 基线，不拖垮主程序。
>
> **标注约定**：**[已确认]** = 主人 Q-25 / Q-11 / Q-15 / Q-20 / Q-23 / Q-08 / Q-14 已拍板；**[已实现]** = 本仓库 `companion/` 已有实现与离线测试；**[联调待校准]** = 需药盒样机/真实居家环境联调标定或与药盒端最终确认（不阻塞默认关闭的合入）。

#### 13.16.1 定位、开关依赖与生命周期（默认关闭）

- **[已确认 Q-20] 默认关闭**：`XIAOYAO_MEDICINE_Q25_ENABLE` 为空/非 `1` 时不加载 Q-25 配置、不启动 BLE 扫描、不做在场切换、不触发独立调度；v1.0 行为（含全部 v1 提醒播报/回执规则）完全不变。
- **[已确认 Q-25 / 设计 v0.3 r3 §1.9.1] 依赖**：Q-25 需同时满足：
  1. `XIAOYAO_MEDICINE_MQTT_ENABLE=1`（药盒 MQTT 服务运行）；
  2. `XIAOYAO_MEDICINE_STORE_ENABLE=1`（本地 SQLite 存储与计划镜像副本，13.10）；
  3. `XIAOYAO_MEDICINE_SYNC_ENABLE=1` 且云同步配置完整可用（云端已确认计划接口镜像，13.11/13.14）；
  4. `XIAOYAO_MEDICINE_Q25_PAIRING_KEYS` 至少一条合法配对共享密钥（§13.16.3）。
  任一不满足：仅**脱敏告警**并降级回退 v1.0 基线（不订阅新主题、不改 `/api/v1` 与 `/status`、不改手机端 v1、不影响主程序/唤醒/远程服务/关机流程）。
- **[已确认 Q-25 / 设计 §1.9.1] 计划副本缺失降级**：运行时每个轮询检查 `plans` 中该盒的**云端已确认**计划副本；缺失、来源非 `cloud_confirmed` 或无有效条目时**脱敏告警并降级回退 v1.0 基线**（不进入 `BOX_PRESENT` 静默、不独立调度；药盒 `reminder/triggered` 仍按 v1 播报/回执）；云同步拉取到有效计划副本后自动恢复 Q-25 生效（无需重启）。
- **模块与生命周期 [已实现]**：
  - `companion/medicine_presence.py`：BLE 认证标识帧编解码/校验、可插拔扫描器接口、`BlueZScanner`、在场状态机与 `PresenceMonitor`（fail-safe/重试）。
  - `companion/medicine_q25.py`：`Q25Runtime`（计划副本解析、到点调度、确定性 `reminderId`、状态判定）。
  - `companion/medicine.py`：`MedicineMqttService` 集成（随 `--wake` / `--mic` 启动/停止；在既有后台 worker tick 中轮询；**不新增独立常驻进程/监听端口**；`--no-voice` 文字模式不启动药盒服务）；`start_medicine_service()` 按开关构建并挂接运行时。
  - `companion/medicine_store.py`：`decide_lww()` 按 Q-08 tie-breaker 顺序实现（13.11.2）；计划/提醒/事件/冲突表沿用 13.10.3。
  - `tests/test_medicine_q25.py`：离线单测（fake 扫描器/时钟/假 CloudClient/MQTT 替身，无真实 BLE/硬件/网络）。
- **日志脱敏 [已确认 Q-23]**：Q-25 日志仅含 `boxId`/`reminderId`/`scheduleId`/状态/计数/错误类型；**不打印**药名、剂量、播报文本、配对密钥、帧/标签原文、蓝牙 MAC、云端 token；配对密钥字段不在配置 `repr` 中出现。

#### 13.16.2 职责模型（药盒 = 本体，companion = 分身）

| 角色/状态 | 说明 | 依据 |
|---|---|---|
| 药盒（本体） | 药盒本地计划与本地声光/蜂鸣/屏幕提醒**始终独立工作**，不依赖 companion、不因 Q-25 开关或切换而停止；事件继续按 v1/13.12 上报与补传 | Q-25、Q-18、Q-19 |
| BOX_PRESENT | 药盒在场：提醒由药盒执行；companion **完全静默**（不独立提醒、不播报药盒 `reminder/triggered`、不主动播报任何用药提醒）；仅做数据存储/同步；对合法 `reminder/triggered` 回 `skipped(reason="box_present")` | Q-25、设计 §1.9.3 |
| COMPANION_TAKEOVER | 药盒不在场：companion 接管独立提醒（本地已确认计划副本到点 → 复用 `play_reminder` TTS 链路播报），写入本地 `reminded(source=local)` 事件与 `reminders` 记录参与云同步；**不产生 MQTT `reminder/result` 回执**（药盒不在场、无来文） | Q-25、设计 §1.9.3 |
| 计划副本 | companion 只读缓存**云端已确认计划**（`plans.source='cloud_confirmed'`，云 → companion 镜像，13.11 / Q-14）；`pending` 草稿绝不生效；**纯本地修改不同步**（`plan/set`/`plan/state` v1 未启用，companion 不推送计划到云端/药盒）；断云时使用最近一次已缓存的有效副本继续调度 | Q-25、Q-18、设计 §1.9.1 |
| 未启用 Q-25 | 按 v1.0 / Q-02/Q-19 基线：companion 播报药盒 `reminder/triggered`，药盒本地声光兜底、收到 `played` 再降级 | Q-02、Q-19、Q-20 |

#### 13.16.3 BLE 滚动/轮换认证标识（防伪造/重放/地址追踪）

> 对齐药盒仓库设计 v0.3 r3 §1.9.2/Q-25 与 Q-11/Q-23：广播仅含**最少标识**，不得携带药名/剂量/日期/健康等敏感字段；**禁止仅凭明文静态 `boxId` 触发 companion 静默**。

**广播载荷（Manufacturer Specific Data）**：

- AD 结构：`company_id`（2 字节小端；**原型占位 `0xFFFF`**，最终 company ID 与药盒固件联调确认，companion 侧 `Q25Config.manufacturer_id` 可配）+ 认证帧（14 字节）。
- 认证帧（固定 **14 字节**，小端）：

```text
offset  size  field
0       1     version(高4位=0x1) | flags(低4位，保留=0)
1       1     keyEpoch (uint8, 0..255；密钥纪元)
2       4     counter  (uint32 小端；时间片序号 = floor(unix_epoch_sec / rotate_sec))
6       8     tag      (HMAC-SHA256 截断前 8 字节)
```

- `rotate_sec` 默认 **5 秒**（`XIAOYAO_MEDICINE_Q25_ROTATE_SEC`，1~60，须药盒/companion 两端一致）；`counter` 为 UTC 时间片序号；同一时间片内可重复广播相同帧（用于 RSSI 采样，companion 接受同 `counter` 重复帧）。广播间隔/发射功率由药盒固件确定（建议 500ms~1000ms，联调确定；受 Q-01 无 PSRAM 的 Wi-Fi+TLS+BLE 共存 RAM/功耗约束，必要时低占空比）。
- **密钥派生（Q-11 配对共享主密钥）**：

```text
master_key  = 32 字节配对共享密钥（XIAOYAO_MEDICINE_Q25_PAIRING_KEYS 下发到 companion；
              药盒存 NVS/受保护分区；不入库/不入日志/不写入文档）
k_epoch     = HMAC-SHA256(master_key, "xiaoyao-q25-key-v1|" || boxId_ascii || "|" || keyEpoch_u8)
tag         = HMAC-SHA256(k_epoch, "xiaoyao-q25-auth-v1|" || boxId_ascii || "|" || keyEpoch_u8 || counter_le32)[0:8]
```

- **密钥纪元/轮换**：`keyEpoch` 随重新配对/密钥轮换递增（0~255 循环；每次轮换同步更新两端主密钥或纪元），旧纪元广播在轮换后校验失败即被忽略；**轮换周期**默认由时间片 5s 控制标识变化（同纪元内 `counter` 每次 +1 帧即变），`keyEpoch` 轮换周期在配对/运维流程确定。
- **防重放/防伪造校验（companion 侧）**：
  1. manufacturer ID 必须等于约定值（其它厂商数据静默忽略不计告警）；
  2. 长度 14、`version=1`、`flags=0`、RSSI 为合法整数（-127~20）；
  3. 对白名单内每个已配对 `boxId` 尝试上述 `tag`（`hmac.compare_digest`）；`boxId` 不在白名单/配对列表视为非法；
  4. **时间窗**：`current_slice = floor(unix秒 / rotate_sec)`；要求 `current_slice - replay_window_slices <= counter <= current_slice + clock_skew_slices`（默认 `replay_window_slices=1`、`clock_skew_slices=1`）；过期/超前帧忽略并计数；
  5. **计数器单调**：每盒记录最近接受的 `counter`；`counter < last_counter` 判为重放并忽略（同 `counter` 重复帧允许；`counter > last_counter` 更新）；
  6. **无效/伪造帧处置**：一律忽略并计数（脱敏限频告警），**不改变在场状态**；伪造高 RSSI 帧不能让 companion 进入 `BOX_PRESENT`，持续按安全默认/接管处理，确保药盒不在场时提醒不被抑制。
- **地址随机化与追踪隐私**：药盒应使用 BLE 地址随机化/轮换（RPA 或周期性轮换静态地址），广播中不携带固定设备名/明文 `boxId`；companion **不依赖、不持久化、不打印**蓝牙 MAC/地址，仅用帧内 HMAC 认证结果与 RSSI。配对白名单通过 `XIAOYAO_MEDICINE_Q25_PAIRING_KEYS` + `XIAOYAO_MEDICINE_BOX_IDS`（如配置）双重校验。
- **示例（演示占位密钥，非真实凭据）**：`boxId="box01"`、`master_key=000102...1f`、`keyEpoch=0`、UTC 时刻 `2027-01-02T08:00:00Z` → `counter = 359775360`（`floor(1798876800/5)`）：

```text
k_epoch = 3ce5c4a6302667cf40306afae486ba0a9855fe9b1fbdbe01c5be95dc436257be
tag     = b0817357090c9a13
frame   = 100080bc7115b0817357090c9a13   (version=1, keyEpoch=0, counter=0x1571bc00 小端)
```

- **联调待校准 [联调待校准]**：最终 company ID、BLE 广播间隔/功率/PHY、地址随机化实现、`keyEpoch` 轮换策略、防重放窗口/时钟偏差容限、以及 BlueZ 版本下 `bluetoothctl` 是否输出 ManufacturerData（见 13.16.5）。

#### 13.16.4 双端确定性 `reminderId` 与去重（双端一致规则）

> **[已确认 Q-25 / 设计 §1.9.3]** 两端统一采用**确定性** `reminderId`，不得使用随机 UUID；同一 `(boxId, scheduleId, 计划时刻)` 在药盒与 companion 必须派生完全相同值，切换瞬间按同一 `reminderId` 幂等收敛，不重复播报/不重复生成事件。

- **算法（与 `companion/medicine_q25.py:compute_reminder_id` 一致）**：
  1. 输入：
     - `boxId`：符合 v1 `^[a-z0-9][a-z0-9_-]{0,31}$`；
     - `scheduleId`：计划条目 ID，`^[A-Za-z0-9._-]{1,32}$`（ASCII 安全字符；同步层由云端确认计划生成的默认值 `s-<draft_id>` / `s-<draft_id>-<序号>` 满足）；
     - 计划时刻：按**计划时区**（计划 `timezone` 字段，缺省 `Asia/Shanghai`；统一时区口径 Q-06）的**本地日期/时刻**（非 UTC 表示）`YYYYMMDD` / `HHMM`（24 小时制）。
  2. 规范串：`canonical = "{boxId}-{YYYYMMDD}-{HHMM}-{scheduleId}"`（ASCII，UTF-8）。
  3. 若 `len(canonical) <= 64`：`reminderId = canonical`。
  4. 若 `len(canonical) > 64`：`digest = SHA-256(canonical 的 UTF-8 字节) 的小写十六进制`；`reminderId = canonical[0:47] + "-" + digest[0:16]`（共 64 字符；截断可能以 `-` 结尾导致连续 `--`，属确定性结果，两端照此实现）。
  5. 非法输入（非法 boxId/scheduleId 或非带时区时刻）拒绝，不得回退随机值。
- **示例**：
  - 常规：`box01`、`s1`、`2027-01-02 08:00 Asia/Shanghai` → `box01-20270102-0800-s1`（与 §5.4 示例一致）。
  - 跨日/时区口径：`2027-01-02 01:00 Asia/Shanghai` 对应 UTC `2027-01-01T17:00:00Z`，`reminderId = box01-20270102-0100-s1`（使用计划时区本地日期/时刻，而非 UTC 日期 `20270101-1700`）。
  - 超 64 字符：`boxId="box"+"a"*29`（32 字符）、`scheduleId="s"+"b"*31`（32 字符）、`2027-01-02 08:00 Asia/Shanghai` → `canonical = boxaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-20270102-0800-sbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb`（79 字符）→ `SHA-256(canonical)[:16] = e0b7784a74cfe363` → `reminderId = boxaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-20270102-0800--e0b7784a74cfe363`（64 字符）。
- **本地接管提醒的确定性事件键 [已实现]**：对 `reminderId` 再派生 `digest2 = SHA-256("xiaoyao-q25-local:" + reminderId) 十六进制`：
  - `msgId = "cmpq25-" + digest2[0:32]`（39 字符）；
  - `eventId = "cmpq25-evt-" + digest2[0:32]`（43 字符）；
  - 例：`box01-20270102-0800-s1` → `msgId="cmpq25-be9209b5a13c623e22e031e6a5e0747f"`、`eventId="cmpq25-evt-be9209b5a13c623e22e031e6a5e0747f"`。重复触发/重启/补传按双唯一键幂等，不重复入库。
- **去重口径（本地 `reminders` + `events`）**：
  - companion `reminders.reminder_id` 为主键：药盒实时 `reminder/triggered`（无论在场静默还是接管播报）、补传历史提醒、companion 本地接管提醒均写入同一表；已存在即视为已处理，不重复播报/不重复生成本地事件。
  - `BOX_PRESENT` 收到药盒触发时记录该 `reminderId`（`result="skipped"`、`reason="box_present"`）；随后即使药盒离场，companion 也不会对同一 `reminderId` 再次独立提醒（反之药盒离线前已触发/本地先播报后药盒补传到达同样按 `reminderId` 收敛）。
  - 接管态药盒仍可能到达的 `reminder/triggered` 按 v1 处理：若同 `msgId` → `duplicate`；若同 `reminderId` 已由 companion 本地播报/记录 → `duplicate`（不重复播报）；先到者胜出内容冲突按 13.11.2 LWW + Q-08 tie-breaker。
  - `events` 以 `(box_id, msg_id)` 与 `(box_id, event_id)` 双唯一键幂等（`msg_id_synth=0`）；本地事件 `source="local"` 参与双向同步，`detail_json` 含 `reminderId`/`scheduleId`/`scheduledTs`/`source="local_companion"`/`rawEvent="local.reminder"`/`tsSource="synced"`/`lateSec`/可选 `doseText`。
  - 内存 LRU 去重（64 条/10 分钟，§2.6）仅作加速；**启用 Q-15 本地存储后以 SQLite `reminders` 持久化去重为准，重启后仍生效**。

#### 13.16.5 在场检测：扫描器、RSSI 阈值/滞回/防抖与状态机

**Jetson 扫描实现评估（结论：不新增第三方依赖）**：

- 采用**可插拔 `BleScanner` 接口**（`start()`/`poll()`/`stop()`，返回 `ScanObservation(rssi, manufacturer_id, data)`），离线测试注入 fake 扫描器。
- 默认实现 `BlueZScanner` 以只读方式调用系统 `bluetoothctl`（`bluetoothctl --timeout <n> scan on`）并解析设备行 `Device <addr> RSSI: <n>` 与 `ManufacturerData Key/Value`；启动前检查 `bluetoothctl` 与 `/sys/class/bluetooth` 下 `hci*` 适配器，缺失即抛 `ScannerUnavailable`。
- 零新增 Python 第三方依赖（不使用 `bleak` 等）；不改 `requirements.txt`、不安装新包。若后续联调发现目标 BlueZ 版本的 `bluetoothctl` 不输出 ManufacturerData，优先评估系统已有的只读工具/BlueZ D-Bus（经 `busctl` 等系统工具）或其他可插拔实现；如确需引入 `bleak` 等第三方依赖，另行在 PR 说明理由并**经主人批准后**再加入依赖。
- **BLE 异常 fail-safe [已确认 Q-25 口径]**：无蓝牙适配器/BlueZ 不可用/扫描进程或轮询异常时：**脱敏限频告警**（如每 60s 至多 1 条 + 启动时一条）、**不静默**、强制全部药盒进入 `COMPANION_TAKEOVER`（有有效计划副本则接管独立提醒，否则回退 v1 基线），并每 30s 重试启动扫描；BLE 恢复后重新评估在场。**严禁静默锁死 `BOX_PRESENT`**。

**状态机（每药盒独立；初始态安全默认）**：

| 状态 | 进入条件 | companion 行为 |
|---|---|---|
| `COMPANION_TAKEOVER`（初始/未知/安全默认） | 启动初始态（未收到有效认证广播前）；或 `BOX_PRESENT` 下满足离场判据；或 BLE 异常 fail-safe | 有有效计划副本时按本地计划到点触发独立提醒；否则告警降级 v1 基线；收到药盒 `reminder/triggered` 仍按 v1 播报/回执 |
| `BOX_PRESENT` | 连续 `debounce_samples` 个**有效认证**帧且 `rssi >= rssi_near_dbm`（仅 Q-25 启用且计划副本有效时对提醒生效；`should_be_silent` 还需计划有效） | 完全静默：不独立提醒、不播报药盒提醒；收到合法 `reminder/triggered` 回 `skipped(reason="box_present")`；仅存储/同步 |

- **切换判据**：
  - `COMPANION_TAKEOVER → BOX_PRESENT`：连续 `debounce_samples`（默认 3）个有效样本 `rssi >= rssi_near_dbm`（默认 -60 dBm）。样本低于近阈值即清零近计数；无效/伪造帧不计数也不清零有效连续样本。
  - `BOX_PRESENT → COMPANION_TAKEOVER`：(a) 连续 `debounce_samples` 个有效样本 `rssi <= rssi_far_dbm`（默认 -75 dBm）；或 (b) **广播丢失超时 T**：连续 `absence_timeout_sec`（默认 15s，可配 2~300s）未收到任何有效认证广播；或 (c) BLE 异常 fail-safe。
  - **滞回**：`rssi_far_dbm < rssi < rssi_near_dbm` 为滞回带，保持当前状态并清零反向计数；每盒近/远计数独立。
  - 任何有效认证帧刷新该盒“最近有效时间”（即使 RSSI 未达阈值）；`counter` 过期/重放/伪造帧不刷新。
- **初始态 [已确认 Q-25]**：companion 启动/启用 Q-25 后未收到有效认证广播前默认 `COMPANION_TAKEOVER`，不得默认进入 `BOX_PRESENT`。
- **参数（环境变量）**：同 §13.14.2 表；关键项汇总如下（全部非法值告警并回落默认）：

| 环境变量 | 默认 | 范围 | 说明 |
|---|---|---|---|
| `XIAOYAO_MEDICINE_Q25_RSSI_NEAR_DBM` | `-60` | -127~20 整数 | 近阈值（dBm）；须大于远阈值，否则成对回落默认 |
| `XIAOYAO_MEDICINE_Q25_RSSI_FAR_DBM` | `-75` | -127~20 整数 | 远阈值（dBm） |
| `XIAOYAO_MEDICINE_Q25_DEBOUNCE_SAMPLES` | `3` | 1~30 整数 | 连续有效样本数（进/出均用） |
| `XIAOYAO_MEDICINE_Q25_ABSENCE_TIMEOUT_SEC` | `15` | 2~300 整数（秒） | 广播丢失超时 T |
| `XIAOYAO_MEDICINE_Q25_ROTATE_SEC` | `5` | 1~60 整数（秒） | 标识轮换周期，须与药盒一致 |
| `XIAOYAO_MEDICINE_Q25_REPLAY_WINDOW_SLICES` | `1` | 0~10 整数 | 防重放时间片窗口 |
| `XIAOYAO_MEDICINE_Q25_CLOCK_SKEW_SLICES` | `1` | 0~10 整数 | 允许超前时间片数（时钟偏差） |
| `XIAOYAO_MEDICINE_Q25_DUE_WINDOW_SEC` | `120` | 0~3600 整数（秒） | 到点触发补窗口（仅在此窗口内触发） |
| `XIAOYAO_MEDICINE_Q25_ENABLE` | 空（关闭） | 仅 `1` 启用 | Q-25 总开关（Q-20 默认关闭） |
| `XIAOYAO_MEDICINE_Q25_PAIRING_KEYS` | 空 | `boxId:64hex` 列表 | 配对共享主密钥；缺失/非法则 Q-25 未启用 |

- **[联调待校准]**：近/远阈值与滞回/防抖/超时 T 的默认值为工程建议值，需在真实居家环境（遮挡/多径/人体/墙体）标定；广播丢失超时 T 默认 15s（药盒广播间隔/省电策略与之匹配）；状态切换冷却时长如需额外配置后续按联调补充（当前以滞回带 + 连续样本数防抖覆盖）。

#### 13.16.6 行为矩阵：静默、接管独立提醒与回执

| 场景 | 行为 |
|---|---|
| 启用 Q-25 且 `BOX_PRESENT`（计划副本有效）收到药盒 `reminder/triggered` | 不播报、不独立提醒；写入本地存储（如启用）并回 `reminder/result`：`result="skipped"`、`reason="box_present"`、`message="药盒在场，已静默"`；同一 `msgId` 重投仍按 v1 回 `duplicate` |
| 启用 Q-25 且 `COMPANION_TAKEOVER`（计划副本有效）到点 | 按本地计划副本独立触发：复用 `render_reminder_text` + `submit_medicine_reminder`（`play_reminder`）链路；生成确定性 `reminderId`、本地 `reminded(source=local)` 事件与 `reminders` 行；不产生 MQTT `reminder/result` 回执 |
| 接管态本地提醒遇到忙碌/不可播报 | 沿用 v1 优先级与规则：`shutting_down` > `listening_mode`（`--mic`） > `no_speaker` > 忙碌有限重试（TTL `XIAOYAO_MEDICINE_REMINDER_TTL_SEC`，默认 60s）；终态写本地 `reminders.result/reason`（`accepted`/`played`/`skipped`/`failed`/`rejected`；`busy_timeout`/`listening_mode`/`no_speaker`/`shutting_down`），**不发布 MQTT 回执** |
| 接管态本地提醒播报完成 | 正常完成记 `played`；异常/取消记 `failed`（绝不记 `played`）；关机中取消记 `skipped(shutting_down)`；无 MQTT 回执 |
| 药盒回场（`→ BOX_PRESENT`） | 立即恢复静默；取消该盒尚未播报/重试中的本地接管提醒（`reminders` 记 `skipped(reason="box_present")`，无 MQTT 回执）；回场防抖防“门口反复进出”抖动 |
| 接管态收到药盒 `reminder/triggered`（药盒仍能发布） | 按 v1 播报/回执（含 `accepted`/`played`/`skipped`/`failed`/`duplicate`）；若同 `reminderId` 已由本地接管提醒记录则回 `duplicate` 不重播 |
| 计划副本缺失/非云端已确认/来源非法 | 告警降级回退 v1 基线：不静默（即使收到在场广播）、不独立调度；药盒触发按 v1 播报/回执 |
| Q-25 未启用 | 完全 v1.0 行为，无任何 Q-25 监听/线程/日志副作用 |
| 关机窗口 | 既有 v1 提醒回 `skipped(shutting_down)` 不阻塞；Q-25 运行时随服务停止，在途本地提醒记 `skipped(shutting_down)`（无 MQTT 回执） |

- **独立调度的到点判定 [已实现]**：每盒计划 `schedules[]` 的 `time="HH:MM"`、`daysOfWeek`（ISO 1=周一 … 7=周日；缺省全周）、`enabled`（缺省 true）、计划 `timezone`（缺省 `Asia/Shanghai`，IANA；不可用时告警回落固定 UTC+8）；本地时刻直转 UTC 得到 `due_utc`；当 `due_utc <= now_utc <= due_utc + due_window_sec` 且状态为 `COMPANION_TAKEOVER`、`reminders` 中无该确定性 `reminderId` 时触发一次。触发时 `reminders.triggered_ts` 与本地事件 `ts` 取实际触发时刻 UTC（`ts_source="synced"`，本地系统时钟按 NTP），`scheduled_ts`/`detail.scheduledTs` 为原计划时刻，`late_sec` 为延迟秒数；`source="local_companion"`，`medName`/`doseText` 来自计划条目并按 v1 模板渲染（日志不输出原文）。
- **事件与云同步 [已实现]**：本地提示事件 `type="reminded"`、`raw_channel="local"`、`raw_event="local.reminder"`、`source="local"`、`sync_state="pending"`，写入后唤醒同步引擎（`notify`）；云同步按 13.11 推送并在云端确认后置 `synced`；离线时保持 `pending` 排队补传。本地 `reminders` 不单独上传（云端统计以 `events` 为准，13.10.4）。
- **本地计划修改边界**：`plans` 仅由云同步拉取（`/api/sync/v1/plans` 或云端已确认计划接口）镜像；companion 不推送计划、不支持本地修改上行（`plan/set` 仍为二期预留）；`source != 'cloud_confirmed'` 的快照（如未来 `local_box`/`local_companion`）不用于 Q-25 调度并告警降级。

#### 13.16.7 `reminder/result` 演进扩展：`skipped(reason="box_present")`

- **扩展枚举**：`result="skipped"`、`reason="box_present"`（仅当 Q-25 启用、计划副本有效且该盒 `BOX_PRESENT` 时由 companion 发出；不播报、不独立提醒）。
- **固定文案**：`message="药盒在场，已静默"`（≤100 字符，不含药名/剂量/密钥）。
- **示例**：

```json
{
  "schemaVersion": 1,
  "msgId": "cmp-res-20270102080000-1",
  "type": "reminder.result",
  "boxId": "box01",
  "ts": "2027-01-02T08:00:02Z",
  "reminderId": "box01-20270102-0800-s1",
  "result": "skipped",
  "reason": "box_present",
  "message": "药盒在场，已静默"
}
```

- **兼容性**：v1.0 §5.5 既有 `result`/`skipped.reason` 枚举与语义**完全不变**；未启用 Q-25 时 companion 绝不发送 `box_present`。药盒侧（Q-19 口径）收到 `skipped(box_present)` 视为**预期跳过**，继续本地声光/蜂鸣兜底，**不判 companion 故障**、不重试、不降级为 `failed`。本扩展随本节合入后生效；联调前若药盒固件尚未消费该 reason，应确认其兜底行为不会因未知 reason 误判故障。
- **判定顺序**：沿用 v1 校验顺序（外层非法丢弃不回执 → 业务字段非法回 `rejected` → `duplicate`）；`box_present` 静默判定位于外层/业务校验之后、播报链路之前；同 `msgId` 重投由消息级去重先回 `duplicate`。

#### 13.16.8 与 13.10~13.15 的关系、开关矩阵与失败降级汇总

- **与 13.10（本地存储）**：复用 `boxes`/`plans`/`plan_versions`/`reminders`/`events`/`sync_state`/`conflicts`（`schema_version=1` 不变，无新表/无 schema 变更）；Q-25 要求 `STORE_ENABLE=1`，依赖 `reminders` 主键与 `events` 双唯一键持久化去重。
- **与 13.11/13.12（同步与补传）**：计划副本经云同步只读镜像（人工确认闸门不变：`pending` 不入 `plans`）；本地接管事件 `source="local"` 按 13.11 推送云端（LWW + Q-08 tie-breaker：`ts → source_priority → version → seq → content_hash`，其中 `box (box_mqtt/box_catchup) > local > cloud_sync`）；区域补传链路不变。
- **与 13.13（备端点/故障转移）**：Q-25 不改变药盒主/备端点切换与回切规则；药盒离线补传/双端提醒按 `reminderId`/`msgId` 幂等收敛。
- **与 13.14（模块/环境变量）**：13.14.1 新增 `medicine_presence.py`/`medicine_q25.py`；13.14.2 新增 `XIAOYAO_MEDICINE_Q25_*` 变量；生命周期随 `MedicineMqttService`，不新增端口/进程。
- **与 13.15（待确认清单）**：T-01 已按 Q-08 更新；新增 T-19（Q-25 参数联调校准）。13.15.3“阶段 2 实现边界”为历史记录，本 Q-25 PR 按任务另增实现与测试。
- **降级矩阵**：

| 条件 | 结果 |
|---|---|
| Q-25 未启用/非 `1` | v1.0 基线；无 Q-25 副作用 |
| 缺 `STORE_ENABLE=1` 或 `SYNC_ENABLE=1`/云同步未就绪 | 告警降级 v1；不启动 Q-25 运行时 |
| 缺合法配对密钥 | 告警降级 v1；Q-25 不启用 |
| 无有效云端已确认计划副本 | 运行时告警降级 v1（不静默、不独立调度）；计划到达后自动生效 |
| BLE 缺失/BlueZ 异常/扫描失败 | fail-safe 强制接管（不静默）；有有效计划则独立调度，否则 v1；每 30s 重试，恢复后重新评估 |
| 扫描到伪造/重放/过期帧 | 忽略并计数/脱敏限频告警；不改变状态、不触发静默 |
| 本地存储写入失败 | 记录脱敏告警/限频（不影响播报链路）；本地提醒仍尽力播报 |

#### 13.16.9 双端对齐要点与待确认/联调项

**与药盒端对齐点（需药盒开发同步实现）**：

1. **BLE 认证帧格式与算法**（§13.16.3）：14 字节帧布局、`manufacturer_id` 占位 `0xFFFF`、`rotate_sec=5`、KDF/tag 的 HMAC-SHA256 域分隔字符串、`keyEpoch`/`counter` 语义、`counter` 小端 uint32、时间片基于 UTC Unix 秒、时间窗与计数器单调、地址随机化、不携带敏感字段与静态 `boxId`。若药盒固件对文本域分隔符/字节序/company ID 有不同约定，需在联调前同步修订本节与两仓实现/向量。
2. **双端确定性 `reminderId`**（§13.16.4）：`{boxId}-{YYYYMMDD}-{HHMM}-{scheduleId}`（计划时区本地时刻）、非法字符约束、>64 字符截断+哈希公式与示例；药盒本地触发 `reminder/triggered`、companion 接管本地调度与补传一律使用该规则；药盒侧同样以本地持久化记录 + `reminderId` 去重。
3. **`reminder/result` 扩展 `skipped(reason="box_present")`**（§13.16.7）：药盒收到后按 Q-19 继续本地声光/蜂鸣兜底、不判故障；未启用 Q-25 时不产生。
4. **`event="missed"`**（§5.3）：已纳入事件枚举与 `sync/batch` 补传校验；`detail.reminderId/scheduleId/scheduledTs/source` 字段规范与 companion 校验一致。
5. **tie-breaker 顺序**（§13.11.2，Q-08）：`ts → source_priority → version → seq → content_hash`（`box_mqtt`/`box_catchup` 平级 > `local` > `cloud_sync`），companion 已按此实现。

**待确认/联调校准 [联调待校准]**：

- 最终 `company ID`、BLE 广播间隔/发射功率/PHY/地址随机化实现、`keyEpoch` 轮换策略与配对流程（Q-11 一次性配对码 + 物理确认后如何下发 `master_key`，与端点/CA 下发流程整合，E-10）。
- `rotate_sec`、防重放窗口、`clock_skew_slices`、RSSI 近/远阈值、防抖样本数、广播丢失超时 T、到点窗口默认值的实测标定；BLE 与 Wi-Fi+TLS 共存 RAM/功耗（Q-01/Q-04）。
- BlueZ/`bluetoothctl` 版本与 ManufacturerData 输出兼容性（若不满足，优先系统只读工具/BlueZ D-Bus 包装；引入第三方依赖须主人批准）。
- `missed` 生成规则（确认时限/由谁生成，Q-17/E-12）与 `refill` 等本地扩展事件的完整映射；多药盒场景下每盒独立状态与提醒职责切换的验收细化。
- 真实耳机/喇叭播报并发与切换瞬间双端提醒去重的端到端验收（E2E-16 / §4.4 阶段 3 验收项）。

---

## 14. 变更记录

| 版本 | 日期 | 变更 |
|---|---|---|
| v1.0 | 2027-01-02 | 定稿：基于已确认决策整理。确认 broker 为 Jetson 本地 mosquitto 系统服务；允许新增 `paho-mqtt >= 2.0`（实现 PR 写入）；提醒以药盒本地计划为主、companion 只负责语音播报与回执，v1 plan 由药盒本地配置、`plan/set`/`plan/state` 仅预留（APP 统一管理为二期）；传输安全为自签 CA + 单向 TLS 8883 + 用户名密码 + 按 boxId ACL，一期联调可临时明文 1883，mTLS 可选二期；药盒为独立 ESP32 设备、能力待成型后补充、本期不做药盒固件；v1 不落盘、支持多盒先验证 `box01`、忙碌有限重试 TTL 60s、`--mic` 回 `skipped(listening_mode)`、播报完成回 `played`、默认模板与日志脱敏、无 RTC 先 `time/sync` 未校时不上报触发、不改 HTTP 协议、命名空间 `xiaoyao/medicine/<boxId>/...`、独立文档 `docs/protocol-medicine.md`。 |
| v1.0（审核修订） | 2027-01-02 | 自洽性与部署修订：修正 `time/sync` 示例 `epochMs` 与 `ts` 一致；明确 `played` 仅在播报正常完成后发送、异常/取消回 `failed` 不发 `played`；区分外层/关键标识校验失败直接丢弃不回执与业务字段失败回 `skipped(rejected)`；`heartbeat` 补 `tsSource` 并明确校时后回 `ack` + 新 `status` 更新 `tsSource`；部署脚本将 CA 私钥移至独立 root 目录、修正 broker 读取文件属主/权限并补 X.509 v3 扩展；收敛 `PORT` 默认值、`USERNAME`/`PASSWORD` 必填校验、忙碌判定优先级、`event` 特有字段入 `detail`、通配符 `#` 与 `per_listener_settings` 说明。 |
| v1.0（演进说明） | 2027-01-02 | 新增第 13 节「双模式与同步（演进 / 待确认）」：记录阿里云↔陪伴机器人服药数据同步、药盒主/备端点与失联自动故障转移、companion 替代云端角色与云同步桥接、药盒离线缓存/补传/增量同步、数据模型对齐 `iot-smart-medicine-box` 现有 Flask+MQTT 后端的映射草案与待确认设计点（E-01~E-13）。**该节为演进草案，不改变 v1.0 已定稿字段/主题/语义**；v1.0 基线内容保持不变。 |
| v1.0（演进决策对齐） | 2027-01-02 | 按主人 2027-01-02 确认决策修订第 13 节并分层标注「v1.0 基线 / 已确认演进原则（C-1~C-9）/ 待细化工程细节（13.9）」：写入双向同步（药盒为数据源、冲突按最新 `ts` 取胜并记录脱敏冲突日志）、自动故障转移（连续 3 次心跳/请求失败或约 10~30 秒超时可配）、恢复联网后自动回切阿里云主端点、药盒离线缓存至少 7 天事件/FIFO/按 `msgId` 幂等去重/连上陪伴机器人即增量补传、本地云端为 companion 内模块（与 `companion/medicine` 集成）、数据模型对齐 `iot-smart-medicine-box`、手机端 v1 暂不改；收窄 E-01/E-03/E-08/E-09/E-11 为待细化项；第 11 节补第 13 节交叉引用；第 1~12 节 v1.0 基线不变。 |
| v1.x 演进设计·阶段 1（待审核/待确认） | 2027-01-02 | 新增 13.10~13.15「阶段 1 设计与协议对齐规格草案」：13.10 companion 侧 SQLite 本地存储模型（schema_version=1、表/字段/索引、boxId↔device_id 与 events/drugs/drafts/confirmed/OCR 映射、权限/保留期/备份/加密/脱敏冲突日志表）；13.11 companion ↔ 阿里云双向同步协议与状态机（LWW + tie-breaker 建议、游标/幂等/退避、云端现有接口复用与 `/api/sync/v1/*` 扩展映射、鉴权/跨仓库边界）；13.12 药盒→companion 离线补传与增量同步接收侧（`sync/hello`、`sync/batch`、`sync/ack`、可选 `sync/request`、`cacheSeq` FIFO、`msgId` 幂等、先落盘再 ack、历史提醒不重播）；13.13 companion 备端点就绪条件与故障转移/自动回切配合；13.14 模块划分（`medicine_store.py`/`medicine_sync.py` 建议）与环境变量/失败降级；13.15 已确认项与待确认项汇总（T-01~T-18，关联 D/E 清单）及阶段 2 边界。**仅文档设计规格，不改实现代码；第 1~12 节 v1.0 基线与 C-1~C-9 不变**。 |
| v1.x 演进设计·阶段 1（审核修订 M1-M3/L1-L3） | 2027-01-02 | 按 PR #24 审核结论修订 13.10~13.14：**M1** 明确 `sync/*` 在 4096 字节上限内的紧凑策略——`sync/batch` 单批默认 ≤5 条/硬上限 ≤10 且按实际序列化字节动态分包（`XIAOYAO_MEDICINE_CATCHUP_MAX_ITEMS` 默认 5、范围 1~10），`sync/ack` 仅列非 `accepted` 项、默认省略 `results[]`，并同步示例/校验表/环境变量/T-11；**M2** `sync/batch` 校验改为 `count == len(items)`、`items[].cacheSeq` 严格递增、`fromSeq == items[0].cacheSeq`、`toSeq == items[-1].cacheSeq`，允许序号稀疏（不要求连续、不要求 `count == toSeq - fromSeq + 1`），同步 `ackedSeq`/`sync/request` 稀疏语义；**M3** `events` 新增 `msg_id_synth` 标记并补充双唯一键（`msg_id` 与 `event_id`）入库/标识补全/合并/冲突规则，避免云端合成 `msg_id` 与药盒真实 `msg_id` 命中 `ux_events_box_event_id` 时 `IntegrityError` 或误报冲突；**L1** 13.11.5 注明接口 `winner: server/client` 与本地 `conflicts.winner: remote/local` 映射；**L2** 13.11.2 明确来源优先级 `box` = `box_mqtt`/`box_catchup`（平级）、`local` = `local`、`cloud` = `cloud_sync`；**L3** 修正 `XIAOYAO_MEDICINE_CLOUD_TOKEN` 说明语句并为 `plan_versions.box_id` 补 `REFERENCES boxes(box_id)`。**仅文档修订，不改变 v1.0 基线与 C-1~C-9**。 |
| v1.x 演进设计·阶段 1（第二轮复审修订 M-1/L-1/L-2） | 2027-01-02 | 按 PR #24 第二轮复审结论修订：**M-1** 重写 13.10.3(3)③ 双唯一键规则——改为单事务内**同时**查询 `(box_id, msg_id)` 与 `(box_id, event_id)`（只要 `event_id` 非空即查，不以 `msg_id` 未命中为前提），按 (M,E) 五种分流精确处理（含既有行回填 `event_id` 前确认无占用）；补全同 `event_id` 不同 `msg_id` 四类到达组合（合成+真实、**真实+合成反向到达**、真实+真实、合成+合成）的裁决与 `msg_id`/`msg_id_synth` 保留规则；明确跨行合并事务内顺序为**先 `DELETE` 被合并行、再 `UPDATE` 保留行**并给出占位 SQL 伪代码示例，避免 SQLite 唯一约束 `IntegrityError`；**L-1** `events.msg_id_synth` 注释交叉引用 `13.10.3(3)④` 更正为 `13.10.3(3)③` 并补 `CHECK (msg_id_synth IN (0,1))`；**L-2** 13.12.4 `ackedSeq` 说明「连续确认水位」统一为「确认水位（0 表示无推进；按 `cacheSeq` 升序计，允许稀疏，不越过 `error` 项）」。**仅文档修订，不改变 v1.0 基线与 C-1~C-9**。 |
| v1.x 对齐修订（missed 事件 / tie-breaker 顺序，已实现） | 2027-01-03 | 按药盒开发对齐要求修订：① `event="missed"`（药盒本地扩展事件）正式纳入 §5.3 事件枚举表、§13.10.3(4)/§13.10.4 事件映射与 §13.12.3 补传校验，明确 `detail.reminderId`（≤64，`^[A-Za-z0-9._:-]{1,64}$`）/`detail.scheduleId`（≤32）/`detail.scheduledTs`（ISO-8601 UTC）/`detail.source`（≤32，建议 `local_plan` 等）的类型/必填建议/取值规范；`companion/medicine.py` 的 `KNOWN_EVENTS`/事件校验/`sync/batch` 与之对齐（实时非法 detail 丢弃；补传非法 detail `rejected(invalid_business_fields)`）。② 全文档统一 Q-08 已拍板 tie-breaker 顺序为 **`ts → source_priority → version → seq → content_hash`**（`box_mqtt`/`box_catchup` 平级 > `local` > `cloud_sync`），修订 §13.11.2、§13.10.3(9) `tie_break` 注释、§13.1/13.4/13.9/13.15.2 T-01；`companion/medicine_store.py:decide_lww()` 与 `tests/test_medicine_store.py` 同步按新顺序实现/补测。③ 第 1~12 节 v1.0 基线与 13.10~13.15 其余内容不变（仅新增/对齐上述内容）。 |
| v1.x 演进·Q-25（已确认并实现，默认关闭） | 2027-01-03 | 新增 §13.16「Q-25 演进节：companion 独立提醒与『分身』在场切换」并落地实现：BLE 滚动/轮换认证标识帧格式（14 字节：version/flags/keyEpoch/counter/tag，HMAC-SHA256 派生，Manufacturer `0xFFFF` 占位）、轮换周期（默认 5s）与防重放窗口/计数器单调、地址随机化与隐私边界；可插拔扫描器接口与只读 BlueZ `bluetoothctl` 实现（零新增第三方依赖）、BLE 异常 fail-safe 接管；RSSI 近/远阈值 + 滞回 + 连续样本防抖 + 广播丢失超时 T（默认 15s）+ 初始态 `COMPANION_TAKEOVER`；双端确定性 `reminderId={boxId}-{YYYYMMDD}-{HHMM}-{scheduleId}`（计划时区本地时刻；>64 字符截断+哈希；含示例）与本地 `reminders`/`events` 持久化去重；`BOX_PRESENT` 完全静默与 `reminder/result` 扩展 `skipped(reason="box_present")`（v1.0 枚举不变）；`COMPANION_TAKEOVER` 本地计划副本独立调度、复用 `play_reminder`/忙碌重试/`--mic`/关机中 skipped 规则、生成 `reminded(source=local)` 事件参与云同步；计划副本经云端已确认计划只读镜像（`STORE_ENABLE=1`+`SYNC_ENABLE=1` 依赖；缺副本/缺配置告警降级 v1）；新增 `XIAOYAO_MEDICINE_Q25_*` 环境变量与 §13.14.1 模块（`medicine_presence.py`/`medicine_q25.py`）；新增离线测试 `tests/test_medicine_q25.py`。未启用时第 1~12 节 v1.0 行为不变。 |
