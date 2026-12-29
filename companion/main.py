"""小药主程序：硬件唤醒 → 聊天 → 待机 状态机（文字 / 语音）。"""
from __future__ import annotations

import logging
import os
import re
import time

from .asr import SpeechRecognizer
from .chat import ChatBrain
from .tts import Speaker
from .wake import WakeListener

logger = logging.getLogger(__name__)

GOODBYE_KEYWORDS = ["再见", "拜拜", "下次聊", "下次再聊"]
IDLE_GREET_SEC = 5 * 60   # 聊天中 5 分钟没互动就主动招呼
CHAT_TIMEOUT_SEC = 8 * 60  # 8 分钟没互动就自动回待机（防止卡在聊天循环）
MAX_HISTORY = 10

_PUNCT_RE = re.compile(r"[\s，。！？、；：,.!?;:~～\"'「」『』（）()]+")


def _normalize_text(text: str) -> str:
    return _PUNCT_RE.sub("", text.strip())


def _contains(text: str, keywords) -> bool:
    return any(k in text for k in keywords)


def _is_goodbye(text: str) -> bool:
    """判断用户是否在道别，避免长句闲聊中偶含关键词误触发。"""
    norm = _normalize_text(text)
    if not norm:
        return False
    for kw in GOODBYE_KEYWORDS:
        if norm == kw or norm.startswith(kw) or norm.endswith(kw):
            return True
        if len(norm) <= 8 and kw in norm:
            return True
    return False


def _is_quit(text: str) -> bool:
    return _normalize_text(text).lower() in ("q", "quit", "exit", "退出")


def _append_history(history: list, user_text: str, reply_text: str) -> None:
    """就地追加并截断历史，避免局部变量重绑定导致多轮唤醒状态脱节。"""
    history.append((user_text, reply_text))
    if len(history) > MAX_HISTORY:
        del history[:-MAX_HISTORY]


def _speak(speaker, text: str) -> None:
    print(f"小药：{text}")
    if speaker is not None and speaker.available():
        speaker.speak(text)


def _cleanup_wav(path: str | None) -> None:
    if path and os.path.exists(path):
        try:
            os.unlink(path)
        except OSError as exc:
            logger.debug("清理临时录音文件失败 (%s): %s", path, exc)


def _chat_loop(brain, speaker, recognizer, history,
               wake_mode: bool = True) -> str:
    """聊天状态：连续对话。返回 standby（说再见/超时）或 quit（退出）。"""
    last_active = time.monotonic()
    greeted = False
    while True:
        wav = recognizer.listen(max_wait_sec=10)
        if wav is None:
            idle = time.monotonic() - last_active
            if idle > CHAT_TIMEOUT_SEC:
                if wake_mode:
                    _speak(speaker, "你好像没在说话了，我先待机啦，想我了就说「小药小药」")
                    return "standby"
                # --mic 模式无硬件唤醒，超时重置继续监听，避免误导文案或意外退出
                last_active = time.monotonic()
                greeted = False
                continue
            if idle > IDLE_GREET_SEC and not greeted:
                _speak(speaker, "在吗？我们聊聊天吧，我在这儿呢")
                greeted = True
            continue

        try:
            text = recognizer.transcribe(wav)
        finally:
            _cleanup_wav(wav)

        if not text:
            continue
        print(f"你：{text}")
        last_active = time.monotonic()
        greeted = False

        if _is_quit(text):
            _speak(speaker, "再见～")
            return "quit"
        if _is_goodbye(text):
            if wake_mode:
                _speak(speaker, "好，我先待机啦，想我了就说「小药小药」")
                return "standby"
            _speak(speaker, "好，那我们下次再聊，再见～")
            return "quit"

        try:
            reply, backend = brain.reply(text, history)
        except Exception as exc:
            logger.error("对话引擎调用异常: %s", exc)
            reply, backend = "不好意思，我刚才有点走神，你再说一遍好吗？", "error"

        print(f"小药({backend})：{reply}")
        if speaker is not None and speaker.available():
            speaker.speak(reply)
        if backend != "error":
            _append_history(history, text, reply)


def _text_loop(brain, speaker, history) -> None:
    """文字输入聊天。"""
    while True:
        try:
            user = input("你：").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not user:
            continue
        if _is_quit(user):
            break
        try:
            reply, backend = brain.reply(user, history)
        except Exception as exc:
            logger.error("对话引擎调用异常: %s", exc)
            reply, backend = "不好意思，我刚才有点走神，你再说一遍好吗？", "error"
        print(f"小药({backend})：{reply}")
        if speaker is not None and speaker.available():
            speaker.speak(reply)
        if backend != "error":
            _append_history(history, user, reply)


def _check_voice_prereqs(recognizer: SpeechRecognizer) -> bool:
    if not recognizer.available():
        logger.error("未检测到 arecord，无法启动语音识别（请先安装 alsa-utils）")
        print("错误：未找到 arecord 命令，请先安装 alsa-utils 后重试。")
        return False
    if not recognizer.model_ready():
        logger.warning("未找到 faster-whisper 模型文件 (%s/model.bin)", recognizer.model_path)
        print(f"警告：未检测到本地识别模型 {recognizer.model_path}/model.bin，语音转文字将不可用。")
    return True


def run(voice: bool = True, mic: bool = False, wake: bool = False) -> None:
    brain = ChatBrain()
    speaker = Speaker() if voice else None
    recognizer = SpeechRecognizer() if (mic or wake) else None
    waker = WakeListener() if wake else None
    history: list[tuple[str, str]] = []

    if wake and waker is not None and recognizer is not None:
        if not _check_voice_prereqs(recognizer):
            return
        print("=== 小药已上线（硬件唤醒模式）===")
        print("待机中，说「小药小药」唤醒我；聊天中说「再见」返回待机")
        waker.open()
        try:
            while True:
                try:
                    waker.wait_for_wake()  # 阻塞等待硬件唤醒
                    print("🔔 已唤醒！")
                    _speak(speaker, "我在呢，想聊点什么？")
                    result = _chat_loop(brain, speaker, recognizer, history, wake_mode=True)
                    if result == "quit":
                        break
                    # result == "standby" → 回到待机
                except KeyboardInterrupt:
                    raise
                except Exception as exc:
                    logger.exception("硬件唤醒主循环发生异常，返回待机继续运行: %s", exc)
                    time.sleep(1.0)
        except KeyboardInterrupt:
            print("\n小药已安全退出。")
        finally:
            waker.close()
        return

    if mic and recognizer is not None:
        if not _check_voice_prereqs(recognizer):
            return
        print("=== 小药已上线（语音对话模式）===")
        try:
            _chat_loop(brain, speaker, recognizer, history, wake_mode=False)
        except KeyboardInterrupt:
            print("\n小药已安全退出。")
        return

    print("=== 小药已上线（文字模式）===")
    if not brain.api_key:
        print("提示：未设置 DEEPSEEK_API_KEY，将尝试离线 Ollama")
    _text_loop(brain, speaker, history)


def _build_parser():
    import argparse
    parser = argparse.ArgumentParser(description="小药陪伴机器人")
    parser.add_argument("--no-voice", action="store_true", help="关闭语音播报（只文字）")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--mic", action="store_true", help="语音对话（无唤醒，一直听）")
    mode.add_argument("--wake", action="store_true", help="硬件唤醒模式（说「小药小药」唤醒）")
    return parser


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(
        level=os.environ.get("XIAOYAO_LOG_LEVEL", "INFO"),
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    parser = _build_parser()
    args = parser.parse_args(argv)
    run(voice=not args.no_voice, mic=args.mic, wake=args.wake)


if __name__ == "__main__":
    main()
