# 陪伴机器人「小药」

## 项目概述

陪伴独居老人的智能机器人：M260C 硬件唤醒词「小药小药」+ 语音对话（在线 DeepSeek / 离线 Ollama 自动切换），并复用「物联网智能药盒」的用药提醒能力。

## 代码结构

| 文件 | 作用 |
|---|---|
| `main.py` | 唤醒/聊天状态机（`--wake` 硬件唤醒 / `--mic` 一直听） |
| `wake.py` | M260C 串口唤醒（ttyACM0，握手 0x01→0xFF ACK，唤醒事件 0x04） |
| `asr.py` | faster-whisper 语音识别（VAD 自动起停） |
| `chat.py` | 对话大脑（在线 DeepSeek + 离线 Ollama 自动切换） |
| `persona.py` | 人设系统提示词 |
| `tts.py` | 本地离线 VITS 语音合成（sherpa-onnx） |

## 运行

```bash
source ~/.bashrc                      # 加载 DEEPSEEK_API_KEY
python3 -m companion.main --wake      # 硬件唤醒模式（推荐）
python3 -m companion.main --mic       # 一直听模式（无唤醒词）
```

## 依赖

- **硬件**：M260C 麦克风阵列（串口 ttyACM0 + XFM 音频）、USB 喇叭。
- **Python 包**：pyserial、faster-whisper、sherpa-onnx、soundfile、paho-mqtt。
- **本地模型**（`~/models/`，不上传 Git）：faster-whisper-small、vits-zh-aishell3。
- **在线**：`DEEPSEEK_API_KEY`；**离线**：Ollama + `qwen2.5:7b`。
- **云端**：阿里云后端 `47.100.15.167:8000`（与药盒共用，见 iot-smart-medicine-box 仓库）。

## 密钥（不上传 Git）

- `DEEPSEEK_API_KEY` → `~/.bashrc`。
- VL 密钥（`Q问_VL_Key.txt`）等单独拷贝。

## 已知坑

- M260C USB 反复掉线（-71）：直插板子 USB 口 + 好线；串口掉线可软件重置（authorized 切换）救回。
- **唤醒串口读取必须是后台常驻线程**，聊天期间也要持续 ACK 握手，否则唤醒会失灵。
- 用户服务 `Linger=no`，板子重启后需登录才自动启动；要无人值守需开 Linger。
- OCR 图片需缩到约 640 宽才稳定出文字（若复用药盒的 OCR 能力）。
