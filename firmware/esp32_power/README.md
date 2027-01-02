# ESP32 继电器远程开机（占位）

> 状态：**v0.1 占位**，尚未选型与初始化工程，不含可编译代码。
> 契约权威文档：[`../docs/interfaces.md`](../docs/interfaces.md)（第 5、6.7、9 节）。

## 职责

- 独立常电的 ESP32 通过 MQTT 接收 `xiaoyao/power` 命令，驱动继电器模拟按一下主板电源键（脉冲 0.5~1s，默认 800ms 可配置），并向 `xiaoyao/power/status` 回报状态/结果（含 LWT 离线消息）。
- 防抖/防连按/去重/冷却；默认不自动重试；断线/复位保持继电器断开；忽略 retained 命令；不缓存离线命令。
- 与 Jetson 现有 `shutdown_device`（Jetson 软关机，`docs/protocol.md` 第 4.3.1 节）**互不替代**：本模块负责关机/休眠后再开机（按电源键），不负责系统安全关机，不直接调用 Jetson 接口。

## 目录规划

```text
esp32_power/
├── README.md
├── config.example.h   # 本地配置空占位模板（WiFi/MQTT/主题/脉冲参数；无真实凭据）
├── src/               # ESP32 固件源码（待选型后初始化）
├── include/           # MQTT 载荷解析、继电器控制、状态机
└── docs/              # 构建/烧写/主板电源键接口与脉宽实测记录（选型后补充）
```

- 本地配置：复制 `config.example.h` 为 `config.local.h` 并填写真实参数（或烧录到设备 NVS）；`config.local.h` 已被 `../.gitignore` 忽略，**严禁提交任何真实凭据**。
- 构建、烧写与工具链说明待 ESP32 模组/框架确定后补充，不硬编码未确认的工具链版本。
- 不提交编译产物与二进制文件（见 `../.gitignore`）。

## 接口摘要

- 命令主题：`xiaoyao/power`（ESP32 订阅，QoS 1，不 retained；忽略 `retain=1` 消息）。
- 状态主题：`xiaoyao/power/status`（ESP32 发布，QoS 1，建议 retained；LWT 报 `offline`）。主题命名待主人确认（多设备前缀等）。
- 命令载荷：`{"v":1,"action":"power_pulse","request_id":"...","duration_ms":800}`；`duration_ms` 范围 500~1000，越界拒绝。
- 状态载荷：`state`（`boot`/`idle`/`pulsing`/`cooldown`/`error`/`offline`）、`result`（`accepted`/`ok`/`duplicate`/`busy`/`rejected`/`failed`/`timeout`/`offline`）、`request_id`、`duration_ms`、`uptime_ms`、`fw_version`、`ts`。
- 最小脉冲间隔默认 5000ms（待确认，冷却期从脉冲结束时起算）；同一 `request_id` 去重窗口内不重复触发；重试默认 0 次（硬件支持故障回读时可配最多 1 次，待确认）。
- 鉴权：MQTT broker 用户名/密码或客户端证书（待确认），凭据仅存本地配置或 NVS；broker 建议部署在不依赖 Jetson 的位置（Jetson 关机后仍可用）。

## 安全要点

1. **仅切换电源键轻触信号**：继电器常开触点并联主板电源键（低电压、小电流，具体接口由硬件确认）；ESP32 GPIO 经光耦隔离/驱动模块控制，不得直驱线圈或强电。
2. **失效默认断开**：上电/复位/断线/异常时继电器保持断开；不执行任何历史 retained 命令；不自动动作。
3. **不覆盖主电源通断**：v0.1 不实现电池/主电源回路切换（高风险，需独立硬件方案与安全评估，待主人确认）。
4. **防误触发**：冷却期、去重、忽略 retained、不因“目标设备未上线”自动重试、不在 Jetson 在线状态不明时盲目发脉冲。
5. 具体接线与装配由外观与版权 bot 在 `hardware/wiring.md` 负责（断电操作）；本目录不提供接线步骤。

## 待确认项（摘要）

ESP32 型号与供电（常电来源）、继电器模块与主板电源键接口/按压时长、MQTT broker 部署/地址/端口/TLS/鉴权/ACL、主题命名与 retained/多设备前缀、重试次数与冷却时间、是否需要主电源通断能力。完整清单见 [`../docs/interfaces.md`](../docs/interfaces.md) 第 11 节。
