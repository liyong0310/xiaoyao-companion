# 小药机器人固件工程（firmware）

> 归属：**硬件嵌入式 bot**（嵌入式固件 / 动作控制 / 系统启停）
> 状态：**契约冻结 v0.2**（已按主人确认 A6、B1~B14 冻结接口契约；MCU 最终型号待确认；平台无关 C 核心与宿主机单元测试已实现）
> 最后更新：2027-01-02

本目录定义陪伴机器人「小药」嵌入式侧（底盘 MCU、云台舵机、ESP32 继电器远程开机）的接口契约、平台无关 C 核心与宿主机测试，供后续选型、实现、真机验证与跨 bot 联调使用。

## 1. 定位与负责范围

**负责（本目录）**

- 底盘 MCU 固件：运动控制闭环、限速、单次动作上限（3s/50cm）、通信看门狗、堵转/过流保护、急停锁存与本地恢复、电池监测、避障接入（含防跌落）、版本上报与 OTA（设计）。
- 云台二自由度舵机控制：角度/限位/速度/归零/失联（保持不卸力）/急停/受阻。
- ESP32 继电器远程开机：MQTT 订阅命令、光耦隔离继电器电源键脉冲、状态回报、防抖与安全默认态、版本上报与 OTA（设计）。
- 嵌入式侧接口契约、协议帧定义、MCU 候选对比、真机验证清单与待主人确认项。
- 平台无关 C 核心（`firmware/core/`）与宿主机单元测试（`firmware/tests/`），不依赖真实硬件与 MCU。

**不负责（协作边界）**

| 目录 / 文档 | 归属 | 说明 |
|---|---|---|
| `companion/`、`tests/`、`requirements.txt` | 终端开发 bot | Jetson 端 Python（语音、对话、远程 HTTP 接口等）；药盒联动协议亦由终端开发主导（见契约第 11 节） |
| `mobile/` | 手机端开发 bot | Flutter 手机 APP |
| `hardware/`、`docs/design/`、`docs/ip/` | 外观与版权 bot | 外观/结构、BOM、接线文档、3D 模型、版权合规 |
| 根 `docs/protocol.md` | 终端开发 bot | Jetson ↔ 手机端 HTTP 协议（当前 v1.3，含 `shutdown_device`） |
| 根 `CLAUDE.md`、`README.md`、`.gitignore` 等共享文件 | 主人 / 对应维护方 | 本目录任务不修改任何根目录文件 |

**本阶段不做**

- 不选定或采购硬件型号（MCU 候选见 `docs/mcu_candidates.md`，最终由主人确认；电机/驱动、舵机、电池、传感器、ESP32 模组、继电器等仍待确认）。
- 不编写具体接线步骤或高压/动力电路操作步骤（接线归 `hardware/wiring.md`，由外观与版权 bot 负责）。
- 不实现真实 MCU/ESP32 固件工程与驱动，不引入第三方依赖，不提交二进制、编译产物或任何密钥。
- OTA 本期只冻结接口与流程设计（契约第 10 节），真实 Flash/bootloader/ESP32 分区实现待 MCU 与网络方案确认。

## 2. 目录规划

| 路径 | 当前状态 | 说明 |
|---|---|---|
| `firmware/README.md` | 已建立 | 本文件：定位、目录规划、构建/测试说明、协作边界、安全红线摘要 |
| `firmware/docs/interfaces.md` | **v0.2 冻结** | **权威接口契约**：底盘 CAN/UART 双映射、遥测/事件/配置/版本/OTA 帧、云台接口、ESP32 MQTT 开机、安全看门狗、避障、职责边界、OTA 与版本上报设计、药盒联动预留、验证清单、待确认项、变更记录 |
| `firmware/docs/mcu_candidates.md` | **新增/已选定** | 底盘 MCU 候选对比与选型结论（B2/Q23）：**STM32G431RBT6 已选定**（主人 2027-01-02）；云台采用独立控制器（不用单 MCU 兼顾）；GD32F303RCT6 / CH32V307RCT6 未采用（保留为备选记录）；不采购、不下单 |
| `firmware/core/` | **已实现（平台无关 C99）** | 协议帧编解码与消息载荷（`protocol.c/.h`）、CRC-16/CRC-32（`crc16.c/.h`）、底盘安全状态机（`safety.c/.h`）、云台状态机（`gimbal.c/.h`）、OTA 协议状态机（`ota.c/.h`） |
| `firmware/tests/` | **已实现（宿主机运行）** | 单元测试（`test_protocol.c`、`test_safety.c`、`test_gimbal_ota.c`、`test_runner.c`、`test_framework.h`）、`Makefile`、`run_tests.py`（自动选择原生编译器或 wasm+Node）、`run_wasm_tests.mjs`、`verify_vectors.py`（独立校验契约示例帧与 CRC） |
| `firmware/.gitignore` | 已建立 | 本目录局部忽略规则：构建产物/二进制（含 `build/`、`*.wasm`、`*.exe` 等）、本地配置文件与本地证书 |
| `firmware/chassis/` | 占位（仅 README） | 底盘 MCU 固件工程，规划说明见 `chassis/README.md` |
| `firmware/gimbal/` | 占位（仅 README） | 云台二自由度舵机控制工程，规划说明见 `gimbal/README.md` |
| `firmware/esp32_power/` | 占位（README + 配置模板） | ESP32 继电器远程开机工程；`config.example.h` 为本地配置空占位模板 |
| `firmware/docs/` | 已建立 | 契约文档目录；后续协议表、选型后补充的构建/烧写说明、真机验证记录放于此 |

> 规划原则：每个子工程自包含（源码、构建配置、测试、子工程 README）；跨工程共享的协议与安全核心统一放在 `firmware/core/`（平台无关 C99），子工程只提供硬件适配层（CAN/UART/GPIO/PWM/Flash 驱动与 RTOS/裸机调度）并链接 `core/`。新增目录前先更新本文件与 `docs/interfaces.md`。

## 3. 构建 / 测试（宿主机，不依赖硬件）

> 平台无关 C 核心位于 `firmware/core/`（标准 C99，不引第三方库、不调用 libc），当前仅用宿主机编译器验证逻辑；真实 MCU 工具链与 SDK 待选型后在子工程 README 中补充。

### 3.1 运行单元测试

```bash
# 自动选择：有 gcc/cc/clang 时原生编译运行；否则回退 clang(wasm32) + Node.js（本机无 gcc 时已用此方式验证）
python firmware/tests/run_tests.py

# 指定方式
python firmware/tests/run_tests.py --native   # 仅宿主机 C 编译器
python firmware/tests/run_tests.py --wasm     # 仅 clang --target=wasm32 + Node.js

# 有 make 的宿主机（gcc/clang）
make -C firmware/tests test    # 产物在 firmware/tests/build/（已被 .gitignore 忽略）
make -C firmware/tests clean
```

- 本机若只有 Android NDK 自带的 `clang`（无 Windows 头文件/CRT），`run_tests.py` 会自动定位 NDK 的 `clang.exe`，以 `--target=wasm32 -ffreestanding -nostdlib` 编译同一套 C 测试，并用 Node.js 运行 `tests/run_wasm_tests.mjs`；测试代码通过 `test_framework.h` 记录断言，不依赖 `stdio`。
- 测试覆盖：CRC-16/CRC-32 标准向量；36 条 UART 示例帧（含 12 条 LEN=0..3 短帧）与 CAN 示例帧编解码往返；重同步/坏 CRC 单字节重同步（假帧头不吞内嵌 ESTOP）/已知命令 LEN 不符立即 BAD_LEN/坏 VER/超长 LEN/CAN 错误 ID 与 DLC/空指针错误码；全部消息载荷结构体往返与补码边界；底盘状态机全路径（上电 SAFE、ARM、急停锁存、物理复位后本地/远程 CLEAR_ESTOP、BRAKING、断联、故障锁存与清除）；限速与配置读写/只读常量/`xf_u16_sentinel`；单次动作 3s/50cm 自动停与锁存解除（越界/非法帧/防御性刹车不能绕过锁存；INVALID_CMD 干净窗口清除前不恢复运动）；300ms 看门狗边界与跨 uint32 回绕；事件队列与降速区实时钳位；非法指令与干净窗口清除；避障停走/降速/防跌落/传感器故障/任一路无效（含 `0xFFFF` 哨兵）/边界值；云台状态机/1ms tick 余数累积/换向与归零余数清零/BLOCKED 与 LIMIT 独立清除/失联保持不卸力/急停/受阻/归零失败/事件队列/300ms 边界/HOMING 失联/跨回绕；OTA 全流程（默认 fail-closed、112 字节清单尾部、SHA-256/签名钩子覆盖 trailer/CRC/防回滚/offset 溢出/超时跨回绕/中止进度重置/回滚/断电重上电、急停与故障立即中止 OTA、`xf_ota_tick` 驱动超时）。
- 测试当前规模：**2690 项断言全部通过**（2027-01-02 本机以 clang(wasm32)+Node 运行；`verify_vectors.py` 实算 36 条 UART 向量与 33 条 CAN 示例）。

### 3.2 独立校验契约示例帧 / CRC

```bash
python firmware/tests/verify_vectors.py
```

- 纯 Python 独立实现 CRC-16/CCITT-FALSE 与 CRC-32/ISO-HDLC；校验 `docs/interfaces.md` 中全部 UART 示例帧（最短 8 字节、含 12 条短帧，VER=`0x02`、LEN、CRC-16 高字节在前）、CAN 示例严格表格解析（33 条，ID/DLC/Data 与命令表一致），并交叉校验 `test_protocol.c` 向量与契约文档完全一致（36 条，最短 8 字节）。

### 3.3 工具链 / 烧写 / 调试（选型后补充）

- **MCU 选型（Q23 已确认）**：底盘 MCU = **STM32G431RBT6**；云台采用**独立控制器**（不用单 MCU 兼顾）；GD32F303RCT6 / CH32V307RCT6 未采用（见 `docs/mcu_candidates.md`）；预留 **SWD + UART 调试口**与 USB/线束（B2/B13）。
- **ESP32**：模组/框架（ESP-IDF 或 Arduino）待选型后补充；`config.example.h` 提供空占位模板，复制为 `config.local.h`（已忽略）或写入 NVS。
- **真机验证**：选型/打样后按 `docs/interfaces.md` 第 12 节清单逐项实测并归档到 `firmware/docs/`；HIL 验证涵盖 CAN/UART 物理层、编码器闭环、堵转/过流/欠压标定、避障阈值、ESP32 MQTT 与 OTA 断电/回滚。
- **产物管理**：不提交编译产物与二进制文件；`firmware/.gitignore` 已包含 `build/`、`*.o`、`*.elf`、`*.bin`、`*.hex`、`*.wasm`、`*.exe` 等规则；`git check-ignore -v <file>` 可用于确认新文件未被忽略。
- **配置与凭据**：WiFi、MQTT broker、用户名/密码、证书、签名私钥等仅放在本地被忽略的配置或设备 NVS/安全存储，**严禁提交到 Git、严禁写入文档或日志**。仓库只保留空占位模板 `config.example.h`。

## 4. 安全红线摘要（完整定义见 `docs/interfaces.md`）

以下红线为硬约束，任何实现、配置与后续变更都不得削弱：

1. **急停最高优先级**：锁存式物理急停按钮或软件急停指令在**任何状态**均可触发；急停锁存后必须**人工物理复位 + 本地明确清除**（默认禁止远程清除，B8）才能解除，**不允许自动恢复运动**；恢复后回到 `SAFE`，需重新 `ARM` 并收到新指令才可运动。`CLEAR_ESTOP` 只解除 `ESTOP_LATCHED`/`FAULT_LATCHED`，不适用于 `BRAKING`。
2. **断联超时刹车**：控制链路失联 **300ms** 内自动刹车/停止运动（固定只读常量，由 MCU 固件本地保证，不依赖 Jetson）。
3. **限速与单次动作上限**：默认遥操作限速 **0.2 m/s**（可配置 200~500 mm/s），**硬上限 0.5 m/s，不得超速**；单次连续动作累计 **3 秒或 50cm**（先到先停）自动刹车并上报 `ACTION_LIMIT_STOP`；越界指令拒绝。
4. **堵转/过流保护**：电机堵转或过流时**立即停止并告警**，锁存故障，防止烧电机/电源；阈值选型后实机标定（B14）；故障锁存需人工清除。
5. **云台安全**：失联停止并**保持当前位置、不卸力**（防摄像头坠落）；急停锁存并保持位置（B5）；软件限位不得越过机械限位；归零受阻/超时锁存故障。
6. **避障**：前向 1~3 路（ToF/超声）+ 防跌落，阈值 30~50cm 起步（B6）；前向停车/降速、传感器故障禁止前进、防跌落全向停车；不得被手动强行越过。
7. **强弱电隔离与供电**：**严禁把高压（电池/动力电源）接入 Jetson/MCU/ESP32 的任何引脚/GPIO**；GPIO 只做信号/逻辑电平，电机/舵机/继电器由合适驱动板/隔离器件承担；ESP32 经光耦隔离继电器只切换电源键轻触信号，B11 不实现主电源通断；上电默认安全态。
8. **指令失效与 OTA 安全**：非法、越界、重放指令一律拒绝；运行时不得通过配置放宽安全上限（只读安全常量 `0x80~0x85`）；OTA 仅 `SAFE`/`IDLE_HOLD` 允许、仅局域网/授权通道、CRC-32 + SHA-256 + 签名校验、防降级、被动槽 + 启动确认回滚、断电不损坏当前固件；安全功能不得由 Jetson 关闭。

> 具体器件选型、额定参数、接线与装配必须由「外观与版权」bot 在 `hardware/` 文档中给出并经主人确认；本仓库固件文档不提供危险接线或高压操作步骤。

## 5. 协作边界与变更流程

- **只修改 `firmware/`**。需要改动 `companion/`、`mobile/`、`hardware/`、`docs/` 或根文件时，通过 Orca 邮件与对应 bot 协调或交主人处理。
- **与外观与版权对齐**：结构安装尺寸与接口、云台舵机安装与机械限位、急停按钮位置与形式、ESP32/继电器仓位、主板电源键接口、供电树/保险/接地拓扑、线束与连接器；药盒安装位/供电/扩展接口（契约第 11 节）。
- **与终端开发对齐**：Jetson ↔ MCU 的物理通道与设备节点（CAN/串口）、遥测/状态展示、上层控制接入、方向符号取反换算（4.3）、OTA 授权入口与版本查询；`companion/` 当前尚无底盘/云台控制代码，后续接入本契约时需另行评审。`shutdown_device`（Jetson 软关机）与 ESP32 远程开机的职责划分见 `docs/interfaces.md` 5.6 节。药盒联动协议由终端开发主导（契约第 11 节）。
- **与手机端对齐**：远程开机 MQTT 主题与载荷（若由手机或云端触发）；手机端不直接连接 MCU。
- **契约变更**：修改 `docs/interfaces.md` 需更新版本号与变更记录；涉及安全红线、帧格式不兼容、主题命名变更或 MCU/OTA 实现的，必须经主人确认。

## 6. 文档与代码索引

- [`docs/interfaces.md`](docs/interfaces.md)：接口契约 **v0.2 冻结**（底盘 CAN/UART、遥测/事件/配置/版本/OTA 帧、云台、ESP32 远程开机、安全看门狗、避障、职责边界、电源安全、OTA/版本上报设计、药盒联动预留、真机验证清单、待确认项、变更记录）。
- [`docs/mcu_candidates.md`](docs/mcu_candidates.md)：底盘 MCU 候选对比与选型结论（B2/Q23：STM32G431RBT6 已选定；云台独立控制器）。
- [`core/protocol.h`](core/protocol.h) / [`core/protocol.c`](core/protocol.c)：CAN/UART 帧编解码、命令表与消息载荷。
- [`core/crc16.h`](core/crc16.h) / [`core/crc16.c`](core/crc16.c)：CRC-16/CCITT-FALSE 与 CRC-32/ISO-HDLC。
- [`core/safety.h`](core/safety.h) / [`core/safety.c`](core/safety.c)：底盘安全监管状态机（急停/ARM/看门狗/限速/动作上限/故障/避障/配置/OTA 桥接）。
- [`core/gimbal.h`](core/gimbal.h) / [`core/gimbal.c`](core/gimbal.c)：云台状态机（限位/速度/归零/失联保持不卸力/急停/受阻）。
- [`core/ota.h`](core/ota.h) / [`core/ota.c`](core/ota.c)：OTA 协议状态机（校验/签名钩子/防回滚/回滚/超时/中止）。
- [`tests/`](tests/)：宿主机单元测试与向量校验（`run_tests.py`、`Makefile`、`verify_vectors.py`）。
- [`chassis/README.md`](chassis/README.md)：底盘 MCU 固件占位说明。
- [`gimbal/README.md`](gimbal/README.md)：云台二自由度舵机控制占位说明。
- [`esp32_power/README.md`](esp32_power/README.md)：ESP32 继电器远程开机占位说明。
- [`esp32_power/config.example.h`](esp32_power/config.example.h)：本地配置空占位模板（无真实凭据）。

## 7. 当前状态与下一步

- 当前：**契约 v0.2 已冻结（含 PR #21 审核修订 r7；主人 2027-01-02 已确认 Q23~Q27）**；平台无关 C 核心与宿主机测试已实现并通过（`run_tests.py` 2690 项断言、`verify_vectors.py` 全部通过）；尚未采购硬件、未实现 MCU 硬件适配层与 ESP32 固件工程。
- 已确认选型（2027-01-02）：Q23 底盘 MCU **STM32G431RBT6** + 云台**独立控制器**；Q24 OTA **Ed25519**、最小化 bootloader 不参与 OTA + 被动 A/B 槽 + 最多 3 次失败回滚、仅局域网/本地授权、独立恢复模式（公钥/密钥管理与 ESP32 分区待网络方案）；Q25 本地清除急停 = **本地维护串口 + 板载服务按键**（物理复位后生效，默认禁止远程清除）；Q26 药盒 = **独立 ESP 主控设备 / 机器人电池供电 / 外置安装 / 不需 MCU 扩展接口**，支持**双模式**（独立模式：药盒 → 阿里云默认；陪伴模式：药盒 → Jetson 替代云端角色、最终本地数据接收/存储/查询/提醒、脱离阿里云运行；两模式可切换；协议由终端开发主导；v1 基线以 `docs/protocol-medicine.md`（PR #22 v1.0）为准——局域网 MQTT/Jetson 本地 mosquitto/TLS 8883+账号密码+ACL/本地计划触发+播报回执、默认不落盘不存计划；2027-01-02 最新要求（后续演进，待主人确认）：与阿里云服药数据同步、阿里云失联自动切换陪伴机器人、断网期间本地云端角色并在恢复后同步、离线缓存/补传、局域网 Wi-Fi 主端点阿里云 MQTT/HTTP + 备端点 Jetson 本地 broker/服务、数据模型对齐 `iot-smart-medicine-box`；完整本地存储/迁移/双模式切换为后续演进 Item #61；边界与待确认项见 `docs/interfaces.md` §11）；Q27 避障 = **ToF + 超声波组合、前向 3 路 + 防跌落、D_stop=300mm / D_slow=500mm 占位实机标定**。
- 下一步：
  1. 按已确认选型启动硬件工程：STM32G431RBT6 底盘 MCU 与独立云台控制器打样/初始化子工程，接入 `firmware/core/` 协议与安全核心；补齐硬件适配层（CAN/UART、编码器、串口/PWM 舵机、ADC/过流、GPIO 急停、本地维护串口与板载服务按键、Flash/NVS、最小 bootloader/A-B 槽/恢复模式）。
  2. 按 `docs/interfaces.md` 第 12 节真机验证清单逐项实测（含避障 D_stop/D_slow 标定、OTA 断电/回滚/恢复模式、ESP32 MQTT），并归档实测记录。
  3. 与终端开发/外观与版权对齐药盒联动（局域网 MQTT 协议由终端开发主导、机器人电池供电与外置安装，第 11 节 Q26）、连接器/线束/调试口（B13）与 companion 集成；ESP32 模组/分区与公钥/密钥管理随网络方案确认（Q24「待网络方案」）。
