"""main.py 离线单元测试：历史窗口就地截断、道别/退出匹配、超时状态机与 CLI 互斥校验。"""
from __future__ import annotations

import pytest

from companion import main


class DummyBrain:
    def __init__(self, backend: str = "online"):
        self.backend = backend
        self.seen_history_lengths: list[int] = []

    def reply(self, user_text: str, history=None):
        self.seen_history_lengths.append(len(history or []))
        return f"回复:{user_text}", self.backend


class DummySpeaker:
    def __init__(self):
        self.spoken: list[str] = []

    def available(self) -> bool:
        return True

    def speak(self, text: str) -> bool:
        self.spoken.append(text)
        return True


class DummyRecognizer:
    def __init__(self, wavs, texts):
        self._wavs = list(wavs)
        self._texts = list(texts)

    def listen(self, max_wait_sec=10):
        return self._wavs.pop(0) if self._wavs else None

    def transcribe(self, wav):
        return self._texts.pop(0) if self._texts else ""


def test_history_truncates_in_place_across_multiple_wake_sessions(tmp_path):
    history: list[tuple[str, str]] = []
    brain = DummyBrain()
    speaker = DummySpeaker()

    # 第一轮唤醒：聊 12 句 + 说“再见”
    wavs_1 = []
    texts_1 = []
    for i in range(12):
        f = tmp_path / f"turn_{i}.wav"
        f.write_bytes(b"RIFF")
        wavs_1.append(str(f))
        texts_1.append(f"第{i}句")
    wavs_1.append(str(tmp_path / "bye.wav"))
    (tmp_path / "bye.wav").write_bytes(b"RIFF")
    texts_1.append("再见。")

    rec1 = DummyRecognizer(wavs_1, texts_1)
    res1 = main._chat_loop(brain, speaker, rec1, history, wake_mode=True)
    assert res1 == "standby"
    # 关键：外部 history 原地截断为最新 10 条（第 2~11 句），不失忆也不无限增长
    assert len(history) == 10
    assert history[0][0] == "第2句"
    assert history[-1][0] == "第11句"
    # 临时 wav 均已在转写后被清理
    assert not any(p.exists() for p in tmp_path.glob("*.wav"))

    # 第二轮唤醒：再聊 2 句 + 退出
    rec2 = DummyRecognizer(["w1", "w2", "w3"], ["新对话A", "新对话B", "退出。"])
    res2 = main._chat_loop(brain, speaker, rec2, history, wake_mode=True)
    assert res2 == "quit"
    assert len(history) == 10
    assert history[-2][0] == "新对话A"
    assert history[-1][0] == "新对话B"


def test_goodbye_and_quit_matching():
    assert main._is_quit("退出。")
    assert main._is_quit(" Quit! ")
    assert not main._is_quit("我不想退出")

    assert main._is_goodbye("再见。")
    assert main._is_goodbye("好啦拜拜呀")
    assert main._is_goodbye("今天先聊到这里，再见！")
    # 长句叙述中偶含“再见/拜拜”不误触发待机
    assert not main._is_goodbye("我儿子昨天走的时候跟我说再见了")
    assert not main._is_goodbye("我明天想去庙里拜拜菩萨求个平安")


def test_chat_loop_idle_greet_and_timeout_uses_monotonic(monkeypatch):
    # 模拟单调时钟推进：0s -> 310s(触发5分钟招呼) -> 500s(触发8分钟待机)
    times = iter([0.0, 310.0, 500.0])
    monkeypatch.setattr(main.time, "monotonic", lambda: next(times))

    brain = DummyBrain()
    speaker = DummySpeaker()
    rec = DummyRecognizer([None, None], [])

    result = main._chat_loop(brain, speaker, rec, [], wake_mode=True)
    assert result == "standby"
    assert len(speaker.spoken) == 2
    assert "在吗" in speaker.spoken[0]
    assert "小药小药" in speaker.spoken[1]


def test_mic_mode_goodbye_exits_without_wakeword_prompt():
    brain = DummyBrain()
    speaker = DummySpeaker()
    rec = DummyRecognizer(["w1"], ["再见"])
    res = main._chat_loop(brain, speaker, rec, [], wake_mode=False)
    assert res == "quit"
    assert "小药小药" not in speaker.spoken[-1]


def test_error_backend_not_saved_to_history():
    history: list[tuple[str, str]] = []
    brain = DummyBrain(backend="error")
    speaker = DummySpeaker()
    rec = DummyRecognizer(["w1", "w2"], ["你好", "退出"])

    res = main._chat_loop(brain, speaker, rec, history, wake_mode=True)
    assert res == "quit"
    assert history == []


def test_cli_mic_and_wake_are_mutually_exclusive():
    parser = main._build_parser()
    args = parser.parse_args(["--wake", "--no-voice"])
    assert args.wake is True and args.mic is False and args.no_voice is True

    with pytest.raises(SystemExit):
        parser.parse_args(["--mic", "--wake"])
