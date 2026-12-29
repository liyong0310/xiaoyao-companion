"""小药主程序：硬件唤醒 → 聊天 → 待机 状态机（文字 / 语音）。"""
from __future__ import annotations

import time

from .asr import SpeechRecognizer
from .chat import ChatBrain
from .tts import Speaker
from .wake import WakeListener

GOODBYE_KEYWORDS = ["再见", "拜拜", "下次聊", "下次再聊"]
IDLE_GREET_SEC = 5 * 60  # 聊天中 5 分钟没互动就主动招呼
CHAT_TIMEOUT_SEC = 8 * 60  # 8 分钟没互动就自动回待机（防止卡在聊天循环）


def _contains(text: str, keywords) -> bool:
    return any(k in text for k in keywords)


def _is_quit(text: str) -> bool:
    return text.strip().lower() in ("q", "quit", "exit", "退出")


def _speak(speaker, text: str) -> None:
    print(f"小药：{text}")
    if speaker is not None and speaker.available():
        speaker.speak(text)


def _chat_loop(brain, speaker, recognizer, history) -> str:
    """聊天状态：连续对话。返回 standby（说再见/超时）或 quit（退出）。"""
    last_active = time.time()
    greeted = False
    while True:
        wav = recognizer.listen(max_wait_sec=10)
        if wav is None:
            idle = time.time() - last_active
            if idle > CHAT_TIMEOUT_SEC:
                _speak(speaker, "你好像没在说话了，我先待机啦，想我了就说「小药小药」")
                return "standby"
            if idle > IDLE_GREET_SEC and not greeted:
                _speak(speaker, "在吗？我们聊聊天吧，我在这儿呢")
                greeted = True
            continue
        text = recognizer.transcribe(wav)
        if not text:
            continue
        print(f"你：{text}")
        last_active = time.time()
        greeted = False

        if _contains(text, GOODBYE_KEYWORDS):
            _speak(speaker, "好，我先待机啦，想我了就说「小药小药」")
            return "standby"
        if _is_quit(text):
            _speak(speaker, "再见～")
            return "quit"

        reply, backend = brain.reply(text, history)
        print(f"小药({backend})：{reply}")
        if speaker is not None and speaker.available():
            speaker.speak(reply)
        history.append((text, reply))
        history = history[-10:]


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
        reply, backend = brain.reply(user, history)
        print(f"小药({backend})：{reply}")
        if speaker is not None and speaker.available():
            speaker.speak(reply)
        history.append((user, reply))
        history = history[-10:]


def run(voice: bool = True, mic: bool = False, wake: bool = False) -> None:
    brain = ChatBrain()
    speaker = Speaker() if voice else None
    recognizer = SpeechRecognizer() if (mic or wake) else None
    waker = WakeListener() if wake else None
    history = []

    if wake and waker is not None and recognizer is not None:
        print("=== 小药已上线（硬件唤醒模式）===")
        print("待机中，说「小药小药」唤醒我；聊天中说「再见」返回待机")
        waker.open()
        try:
            while True:
                waker.wait_for_wake()  # 阻塞等待硬件唤醒
                print("🔔 已唤醒！")
                _speak(speaker, "我在呢，想聊点什么？")
                result = _chat_loop(brain, speaker, recognizer, history)
                if result == "quit":
                    break
                # result == "standby" → 回到待机
        finally:
            waker.close()
        return

    if mic and recognizer is not None:
        print("=== 小药已上线（语音对话模式）===")
        _chat_loop(brain, speaker, recognizer, history)
        return

    print("=== 小药已上线（文字模式）===")
    if not brain.api_key:
        print("提示：未设置 DEEPSEEK_API_KEY，将尝试离线 Ollama")
    _text_loop(brain, speaker, history)


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="小药陪伴机器人")
    parser.add_argument("--no-voice", action="store_true", help="关闭语音播报（只文字）")
    parser.add_argument("--mic", action="store_true", help="语音对话（无唤醒，一直听）")
    parser.add_argument("--wake", action="store_true", help="硬件唤醒模式（说「小药小药」唤醒）")
    args = parser.parse_args()
    run(voice=not args.no_voice, mic=args.mic, wake=args.wake)


if __name__ == "__main__":
    main()
