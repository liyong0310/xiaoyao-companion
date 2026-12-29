# 陪伴机器人「小药」（xiaoyao-companion）

面向独居老人的 Jetson Orin 本地智能语音陪伴机器人：M260C 硬件唤醒词「小药小药」 + 本地 VAD/faster-whisper 语音识别 + 在线 DeepSeek / 离线 Ollama 自动切换对话 + 本地离线 sherpa-onnx VITS 语音播报。

## 目录结构

| 路径 | 作用 |
|---|---|
| `companion/main.py` | 唤醒 / 聊天 / 文字状态机与 CLI 入口 |
| `companion/wake.py` | M260C 串口唤醒监听（握手 ACK、帧校验重同步、心跳与断线重连、刷写唤醒词） |
| `companion/asr.py` | `arecord` 录音 + 本地 VAD 自动起停 + `faster-whisper` 语音转文字 |
| `companion/chat.py` | 对话大脑（在线 DeepSeek + 熔断冷却回退离线 Ollama + 双端兜底） |
| `companion/tts.py` | 本地离线 VITS（`sherpa-onnx`）语音合成与播报 |
| `companion/persona.py` | 「小药」人设系统提示词 |
| `tests/` | 纯离线单元测试（无需硬件或外网） |

## 环境与依赖

- **Python**：3.10+（不依赖已移除的 `audioop`，兼容 Python 3.13+）
- **硬件（语音/唤醒模式）**：M260C 麦克风阵列（串口 `/dev/ttyACM0` + XFM ALSA 音频）、USB 喇叭
- **系统音频依赖（Linux / Jetson）**：
  ```bash
  sudo apt-get update
  sudo apt-get install -y alsa-utils pulseaudio-utils libsndfile1
  ```
- **Python 依赖**：
  ```bash
  pip install -r requirements.txt
  ```
- **本地模型**（默认放在 `~/models/`，不入 Git）：
  - `~/models/faster-whisper-small`（含 `model.bin`）
  - `~/models/vits-zh-aishell3`（含 `vits-aishell3.int8.onnx`、`lexicon.txt`、`tokens.txt`、`phone.fst`、`date.fst`、`number.fst`）
- **对话后端**：
  - 在线：环境变量 `DEEPSEEK_API_KEY`（可选覆盖 `DEEPSEEK_URL`）
  - 离线：本地 Ollama + `qwen2.5:7b`（可选覆盖 `OLLAMA_URL`）

## 运行方式

```bash
# 加载密钥（可选；未设置时自动尝试离线 Ollama）
export DEEPSEEK_API_KEY="your-api-key"

# 1. 硬件唤醒模式（推荐，需 M260C 串口 + 麦克风）
python3 -m companion.main --wake

# 2. 语音一直听模式（无硬件唤醒）
python3 -m companion.main --mic

# 3. 纯文字交互模式（无需麦克风/串口；可加 --no-voice 关闭 TTS）
python3 -m companion.main --no-voice

# 刷写 M260C 唤醒词（默认「小药小药」，设备收到后自动重启生效）
python3 -m companion.wake
```

> 注意：`--mic` 与 `--wake` 为互斥模式参数。

## 常用环境变量

| 环境变量 | 说明 | 默认值 |
|---|---|---|
| `DEEPSEEK_API_KEY` | DeepSeek API 密钥 | 空（直接走离线 Ollama） |
| `DEEPSEEK_URL` | DeepSeek Chat Completions 接口地址 | `https://api.deepseek.com/chat/completions` |
| `OLLAMA_URL` | 本地 Ollama `/api/chat` 接口地址 | `http://127.0.0.1:11434/api/chat` |
| `XIAOYAO_TTS_MODEL_DIR` | VITS 离线模型目录 | `~/models/vits-zh-aishell3` |
| `XIAOYAO_AUDIO_DEVICE` | 指定 `aplay -D` 输出设备（无人值守 USB 喇叭推荐设置） | 未设置（先 `paplay` 后默认 `aplay`） |
| `XIAOYAO_LOG_LEVEL` | 日志级别 | `INFO` |

## 离线测试

无需连接 M260C 硬件或外部网络，直接运行：

```bash
pytest
python3 -m compileall companion tests
```
