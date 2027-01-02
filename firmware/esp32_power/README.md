# ESP32 继电器远程开机（占位）

> 状态：**契约 v0.2 已冻结（B9/B11）**；本目录固件工程尚未选型与初始化，不含可编译代码。
> 契约权威文档：[`../docs/interfaces.md`](../docs/interfaces.md)（第 5、6.7、9、10 节）。

## 职责

- 独立常电的 ESP32 通过 MQTT 接收 `xiaoyao/power` 命令，经光耦隔离继电器模拟按一下主板电源键（默认 0.8s 可配，500~1000ms），并向 `xiaoyao/power/status` 回报状态/结果（含 LWT 离线消息）。
- 防抖/防连按/去重/冷却（5s）；默认不自动重试；断线/复位保持继电器断开；忽略 retained 命令；不缓存离线命令。
- 版本上报（`power/status` 的 `fw_version`/`protocol_ver`）与 OTA（v0.2 仅设计 MQTT 主题/载荷/流程，见契约第 10.4 节；实现待模组与网络方案确认）。
- 与 Jetson 现有 `shutdown_device`（Jetson 软关机，`docs/protocol.md` 第 4.3.1 节）**互不替代**：本模块负责关机/休眠后再开机（按电源键），不负责系统安全关机，不直接调用 Jetson 接口。

## 目录规划

```text
esp32_power/
├── README.md
├── config.example.h   # 本地配置空占位模板（WiFi/MQTT/主题/脉冲参数；无真实凭据）
├── src/               # ESP32 固件源码（待选型后初始化）
├── include/           # MQTT 载荷解析、继电器控制、状态机、OTA 适配
└── docs/              # 构建/烧写/主板电源键接口与脉宽实测记录（选型后补充）
```

- 本地配置：复制 `config.example.h` 为 `config.local.h` 并填写真实参数（或烧录到设备 NVS）；`config.local.h` 已被 `../.gitignore` 忽略，**严禁提交任何真实凭据**。
- 构建、烧写与工具链说明待 ESP32 模组/框架确定后补充，不硬编码未确认的工具链版本。
- 不提交编译产物与二进制文件（见 `../.gitignore`）。

## 接口摘要（B9 冻结）

- 命令主题：`xiaoyao/power`（ESP32 订阅，QoS 1，不 retained；忽略 `retain=1` 消息）。
- 状态主题：`xiaoyao/power/status`（ESP32 发布，QoS 1，retained；LWT 报 `offline`，retained + QoS 1）。
- Broker：**不得部署在 Jetson 上**；MQTT over TLS + 鉴权（用户名/密码或客户端证书，待定）；最小权限 ACL。
- 命令载荷：`{"v":1,"action":"power_pulse","request_id":"...","duration_ms":800}`；`duration_ms` 范围 500~1000，越界拒绝。
- 状态载荷：`state`（`boot`/`idle`/`pulsing`/`cooldown`/`error`/`offline`）、`result`（`accepted`/`ok`/`duplicate`/`busy`/`rejected`/`failed`/`timeout`/`offline`）、`request_id`、`duration_ms`、`uptime_ms`、`protocol_ver`、`fw_version`（`"0.2.0"`）、可选 `ota` 摘要、`ts`。
- 最小脉冲间隔默认 5000ms（冷却期从脉冲结束时起算）；同一 `request_id` 去重窗口内不重复触发（占位 16 条/10 分钟）；重试默认 0 次（不自动重试；仅硬件支持故障回读时可配最多 1 次，待确认）。

## 安全要点

1. **仅切换电源键轻触信号**：继电器常开触点并联主板电源键（低电压、小电流，具体接口由硬件确认）；ESP32 常电 + **光耦隔离继电器**，不得直驱线圈或强电。
2. **失效默认断开**：上电/复位/断线/异常时继电器保持断开；不执行任何历史 retained 命令；不自动动作。
3. **不覆盖主电源通断**：B11 已确认不需要远程切断主电源；如未来需要须独立硬件方案与安全评估。
4. **防误触发**：冷却期、去重、忽略 retained、不因“目标设备未上线”自动重试、不在 Jetson 在线状态不明时盲目发脉冲。
5. **OTA（设计）**：仅 TLS+鉴权+ACL 授权升级端可发布 `xiaoyao/ota/esp32/cmd`；忽略 retained 命令；双 OTA 分区 + 启动确认回滚；升级期间不执行电源键脉冲；失败/断电不损坏当前固件。
6. 具体接线与装配由外观与版权 bot 在 `hardware/wiring.md` 负责（断电操作）；本目录不提供接线步骤。

## 待确认项（摘要）

ESP32 型号与常电来源、继电器模块与主板电源键接口/按压时长、MQTT broker 部署/地址/端口/TLS/鉴权/ACL、多设备前缀、是否启用 MQTT OTA 与授权端归属（Q24）。完整清单见 [`../docs/interfaces.md`](../docs/interfaces.md) 第 13 节。
