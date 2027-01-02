"""小药主程序：硬件唤醒 → 聊天 → 待机 状态机（文字 / 语音）。"""
from __future__ import annotations

import logging
import os
import re
import time

from . import medicine, remote
from .asr import SpeechRecognizer
from .chat import ChatBrain
from .tts import Speaker
from .wake import WakeListener

logger = logging.getLogger(__name__)

GOODBYE_KEYWORDS = ["再见", "拜拜", "下次聊", "下次再聊"]
IDLE_GREET_SEC = 5 * 60   # 聊天中 5 分钟没互动就主动招呼
CHAT_TIMEOUT_SEC = 8 * 60  # 8 分钟没互动就自动回待机（防止卡在聊天循环）
MAX_HISTORY = 10
TEST_ANNOUNCEMENT_TEXT = "这是一条测试播报，如果你听到这段话，说明小药的语音播报功能正常。"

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


def _speaker_speak(speaker, text: str, stop_event=None) -> bool:
    if speaker is not None and speaker.available():
        if stop_event is None:
            return bool(speaker.speak(text))
        return bool(speaker.speak(text, stop_event=stop_event))
    return False


def _speak(speaker, text: str, stop_event=None) -> bool:
    print(f"小药：{text}")
    return _speaker_speak(speaker, text, stop_event)


def _cleanup_wav(path: str | None) -> None:
    if path and os.path.exists(path):
        try:
            os.unlink(path)
        except OSError as exc:
            logger.debug("清理临时录音文件失败 (%s): %s", path, exc)


def _chat_loop(brain, speaker, recognizer, history,
               wake_mode: bool = True, stop_event=None) -> str:
    """聊天状态：连续对话。返回 standby（说再见/超时）、quit（退出）或
    stopped（远程 stop_conversation 静默退出）。"""
    last_active = time.monotonic()
    greeted = False
    while True:
        if stop_event is not None and stop_event.is_set():
            return "stopped"
        if stop_event is None:
            wav = recognizer.listen(max_wait_sec=10)
        else:
            wav = recognizer.listen(max_wait_sec=10, stop_event=stop_event)
        if stop_event is not None and stop_event.is_set():
            _cleanup_wav(wav)
            return "stopped"
        if wav is None:
            idle = time.monotonic() - last_active
            if idle > CHAT_TIMEOUT_SEC:
                if wake_mode:
                    _speak(speaker, "你好像没在说话了，我先待机啦，想我了就说「小药小药」", stop_event)
                    return "standby"
                # --mic 模式无硬件唤醒，超时重置继续监听，避免误导文案或意外退出
                last_active = time.monotonic()
                greeted = False
                continue
            if idle > IDLE_GREET_SEC and not greeted:
                _speak(speaker, "在吗？我们聊聊天吧，我在这儿呢", stop_event)
                greeted = True
            continue

        try:
            text = recognizer.transcribe(wav)
        finally:
            _cleanup_wav(wav)
        if stop_event is not None and stop_event.is_set():
            return "stopped"

        if not text:
            continue
        print(f"你：{text}")
        last_active = time.monotonic()
        greeted = False

        if _is_quit(text):
            _speak(speaker, "再见～", stop_event)
            return "quit"
        if _is_goodbye(text):
            if wake_mode:
                _speak(speaker, "好，我先待机啦，想我了就说「小药小药」", stop_event)
                return "standby"
            _speak(speaker, "好，那我们下次再聊，再见～", stop_event)
            return "quit"

        try:
            reply, backend = brain.reply(text, history)
        except Exception as exc:
            logger.error("对话引擎调用异常: %s", exc)
            reply, backend = "不好意思，我刚才有点走神，你再说一遍好吗？", "error"

        if stop_event is not None and stop_event.is_set():
            return "stopped"
        print(f"小药({backend})：{reply}")
        _speaker_speak(speaker, reply, stop_event)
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


def _build_remote_controller(recognizer, speaker,
                             initial_mode: str) -> remote.RemoteController:
    def microphone_ready() -> bool:
        if recognizer is None or not recognizer.available():
            return False
        model_ready = getattr(recognizer, "model_ready", None)
        return bool(model_ready()) if callable(model_ready) else True

    def speaker_ready() -> bool:
        return speaker is not None and speaker.available()

    return remote.RemoteController(
        initial_mode=initial_mode,
        microphone_ready=microphone_ready,
        speaker_ready=speaker_ready,
    )


def _remote_wake_chat(brain, speaker, recognizer, history, controller) -> str:
    """远程/硬件唤醒后进入对话：清取消标志、丢弃残留 idle 命令，结束回 idle。"""
    stop_event = controller.begin_activity("chatting", discard_pending=True)
    try:
        _speak(speaker, "我在呢，想聊点什么？", stop_event)
        if stop_event.is_set():
            return "stopped"
        return _chat_loop(
            brain, speaker, recognizer, history,
            wake_mode=True, stop_event=stop_event,
        )
    finally:
        controller.end_activity("idle")


def _wake_conversation_with_waker(brain, speaker, recognizer, history,
                                  waker, controller) -> str:
    """唤醒事件与对话的显式清理：wait_for_wake 使用 clear_first=False，
    因此进入前（远程唤醒时可能挂起硬件唤醒）与退出后（对话期间到来的唤醒）
    都必须 clear_wake()，避免丢失轮询间的唤醒或退出后立刻二次唤醒。"""
    waker.clear_wake()
    try:
        return _remote_wake_chat(
            brain, speaker, recognizer, history, controller
        )
    finally:
        waker.clear_wake()


def _play_remote_announcement(item: dict, speaker, controller) -> None:
    """执行 play_reminder / test_announcement：播报期间 mode=reminder，结束后回落。"""
    command = item.get("command")
    params = item.get("params") or {}
    if command == remote.COMMAND_PLAY_REMINDER:
        text = params.get("text", "")
        reminder_id = params.get("reminderId")
    else:
        text = TEST_ANNOUNCEMENT_TEXT
        reminder_id = None
    announcement_token = item.get("_announcementToken")
    if not isinstance(announcement_token, str) or not announcement_token:
        announcement_token = None
    if not isinstance(text, str) or not text:
        logger.warning("忽略空播报内容 (command=%s)", command)
        return
    previous_mode = controller.mode
    stop_event = controller.begin_activity("reminder", discard_pending=True)
    spoken_ok = False
    try:
        logger.info(
            "远程播报开始 (command=%s, reminderId=%s)",
            command,
            reminder_id if reminder_id is not None else "-",
        )
        spoken_ok = _speak(speaker, text, stop_event)
    finally:
        # 先通知完成（仍处于 reminder 模式），再恢复 mode：
        # 药盒 MQTT 联动据此回 played/failed；HTTP 侧语义不变
        try:
            controller.note_announcement_finished(
                reminder_id, spoken_ok, token=announcement_token
            )
        finally:
            controller.end_activity(previous_mode)


def _shutdown_remote(service) -> None:
    if service is None:
        return
    try:
        service.shutdown()
    except Exception:
        logger.exception("关闭远程控制服务失败")
    try:
        service.server_close()
    except Exception:
        logger.exception("关闭远程控制服务监听套接字失败")


def _start_medicine(controller):
    """启动药盒 MQTT 服务（默认关闭；任何失败只记日志，不影响主程序）。"""
    try:
        return medicine.start_medicine_service(controller)
    except Exception as exc:
        logger.error("启动药盒 MQTT 服务异常: %s；机器人主程序继续运行", exc)
        return None


def _shutdown_medicine(service) -> None:
    if service is None:
        return
    try:
        service.stop()
    except Exception:
        logger.exception("关闭药盒 MQTT 服务失败")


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
        controller = _build_remote_controller(recognizer, speaker, "idle")
        waker.open()
        remote_service = None
        medicine_service = None
        try:
            remote_service = remote.start_remote_service(controller)
            medicine_service = _start_medicine(controller)
            while True:
                try:
                    # 0.2s 超时轮询：兼顾硬件唤醒事件与远程命令队列。
                    # clear_first=False 保留两次轮询之间到来的硬件唤醒事件，
                    # 由 _wake_conversation_with_waker 在进入/退出对话时显式清理。
                    if waker.wait_for_wake(timeout=0.2, clear_first=False) is not None:
                        print("🔔 已唤醒！")
                        result = _wake_conversation_with_waker(
                            brain, speaker, recognizer, history, waker, controller
                        )
                        if result == "quit":
                            break
                        continue
                    item = controller.poll_command()
                    if item is None:
                        continue
                    command = item.get("command")
                    if command == remote.COMMAND_WAKE:
                        # 进入前显式 clear_wake()，避免挂起的硬件唤醒/退出后立刻再唤醒
                        print("🔔 已唤醒（远程指令）！")
                        result = _wake_conversation_with_waker(
                            brain, speaker, recognizer, history, waker, controller
                        )
                        if result == "quit":
                            break
                    elif command in (
                        remote.COMMAND_PLAY_REMINDER,
                        remote.COMMAND_TEST_ANNOUNCEMENT,
                    ):
                        _play_remote_announcement(item, speaker, controller)
                    else:
                        logger.warning("忽略未知远程指令: %r", command)
                except KeyboardInterrupt:
                    raise
                except Exception as exc:
                    logger.exception("硬件唤醒主循环发生异常，返回待机继续运行: %s", exc)
                    if controller.mode != "idle":
                        controller.end_activity("idle")
                    time.sleep(1.0)
        except KeyboardInterrupt:
            print("\n小药已安全退出。")
        finally:
            try:
                _shutdown_medicine(medicine_service)
            finally:
                try:
                    _shutdown_remote(remote_service)
                finally:
                    waker.close()
        return

    if mic and recognizer is not None:
        if not _check_voice_prereqs(recognizer):
            return
        print("=== 小药已上线（语音对话模式）===")
        controller = _build_remote_controller(recognizer, speaker, "listening")
        remote_service = None
        medicine_service = None
        try:
            remote_service = remote.start_remote_service(controller)
            medicine_service = _start_medicine(controller)
            _chat_loop(brain, speaker, recognizer, history, wake_mode=False)
        except KeyboardInterrupt:
            print("\n小药已安全退出。")
        finally:
            try:
                _shutdown_medicine(medicine_service)
            finally:
                _shutdown_remote(remote_service)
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
