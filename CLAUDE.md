# 陪伴机器人「小药」

## 项目概述

陪伴独居老人的智能机器人：M260C 硬件唤醒词「小药小药」+ 本地语音识别（`arecord` + VAD + `faster-whisper`）+ 语音对话（在线 DeepSeek / 离线 Ollama 自动切换）+ 本地离线 VITS 语音播报（`sherpa-onnx`）。

> 注：用药提醒与云端 MQTT/后端联动属于与 `iot-smart-medicine-box` 的后续集成规划，当前仓库代码暂未包含相关实现。
>
> 当前已规划移动底盘、云台摄像头自动跟踪、手机远程接管、ESP32 远程开机（继电器按电源键）等硬件阶段。

## 代码结构

| 文件 | 作用 |
|---|---|
| `companion/main.py` | 唤醒/聊天/文字状态机（`--wake` / `--mic` / 默认文字，`--no-voice`） |
| `companion/wake.py` | M260C 串口唤醒（`ttyACM0`，握手 `0x01→0xFF` ACK，帧校验与重同步，心跳/断线重连，唤醒事件 `0x04`） |
| `companion/asr.py` | `arecord` + VAD + `faster-whisper` 语音识别（兼容 Python 3.13+，无 `audioop` 依赖） |
| `companion/chat.py` | 对话大脑（在线 DeepSeek + 熔断冷却回退离线 Ollama + 双端兜底） |
| `companion/persona.py` | 人设系统提示词 |
| `companion/tts.py` | 本地离线 VITS 语音合成（`sherpa-onnx`），支持 `XIAOYAO_AUDIO_DEVICE` 指定输出设备 |
| `tests/` | 纯离线 `pytest` 单元测试（无硬件依赖） |
| `requirements.txt` / `README.md` | Python 依赖声明与使用文档 |
| mobile/ | 手机端 Flutter APP（远程控制 + 摄像头监控），归「手机端开发」bot 负责，仅该目录归其修改 |
| `firmware/` | 嵌入式固件与硬件接口文档（底盘 MCU、云台舵机、ESP32 继电器远程开机等），归「硬件嵌入式」bot 负责，仅该目录归其修改 |
| `hardware/`、`docs/design/`、`docs/ip/` | 外观与内部结构设计、硬件搭建/BOM/接线/3D 打印文档与版权合规，归「外观与版权」bot 负责，仅这些目录归其修改 |

## 运行

```bash
source ~/.bashrc                      # 加载 DEEPSEEK_API_KEY
python3 -m companion.main --wake      # 硬件唤醒模式（推荐）
python3 -m companion.main --mic       # 一直听模式（无唤醒词）
python3 -m companion.main --no-voice  # 文字对话模式（关闭语音播报）
python3 -m companion.wake             # 刷写 M260C 唤醒词
```

## 依赖

- **硬件**：M260C 麦克风阵列（串口 `/dev/ttyACM0` + XFM 音频）、USB 喇叭。
- **系统依赖**：`alsa-utils`（`arecord` / `aplay`）、`pulseaudio-utils`（`paplay`）、`libsndfile1`。
- **Python 包**（见 `requirements.txt`）：`pyserial`、`faster-whisper`、`sherpa-onnx`、`soundfile`（开发测试另需 `pytest`）。
- **本地模型**（`~/models/`，不上传 Git）：`faster-whisper-small`、`vits-zh-aishell3`。
- **在线**：`DEEPSEEK_API_KEY`；**离线**：Ollama + `qwen2.5:7b`。

## 密钥（不上传 Git）

- `DEEPSEEK_API_KEY` → `~/.bashrc` 或本地 `.env`（严禁硬编码或提交到 Git）。
- 云端后端地址与服务密钥均通过本地环境变量配置，不在文档或代码中记录生产 IP。

## 已知坑

- M260C USB 反复掉线（-71）：直插板子 USB 口 + 好线；串口掉线可软件重置（authorized 切换）救回，重连后 ALSA 卡号可能漂移，`asr.py` 会在设备失败时自动重新探测。
- **唤醒串口读取必须是后台常驻线程**，聊天期间也要持续 ACK 握手，否则唤醒会失灵。
- 用户服务 `Linger=no`，板子重启后需登录才自动启动；要无人值守需开 Linger，并通过 `XIAOYAO_AUDIO_DEVICE` 指定 USB 喇叭避免 `paplay` 不可用时回退到 HDMI 输出。
