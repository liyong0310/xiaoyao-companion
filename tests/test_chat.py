"""chat.py 离线单元测试：DeepSeek 在线成功、失败回退 Ollama、熔断冷却与双端兜底。"""
from __future__ import annotations

from companion import chat


def test_online_deepseek_success(monkeypatch):
    brain = chat.ChatBrain(api_key="sk-test")
    calls = []

    def fake_post(url, body, headers, timeout):
        calls.append((url, body, headers, timeout))
        return {"choices": [{"message": {"content": "  今天天气真不错呀！ "}}]}

    monkeypatch.setattr(brain, "_post", fake_post)
    reply, backend = brain.reply("你好", history=[("早上好", "早呀")])

    assert reply == "今天天气真不错呀！"
    assert backend == "online"
    assert len(calls) == 1
    assert calls[0][0] == chat.DEEPSEEK_URL
    assert calls[0][1]["messages"][-1] == {"role": "user", "content": "你好"}


def test_fallback_to_ollama_and_cooldown(monkeypatch):
    brain = chat.ChatBrain(api_key="sk-test", online_cooldown_sec=60.0)
    urls_called = []

    def fake_post(url, body, headers, timeout):
        urls_called.append((url, body))
        if url == chat.DEEPSEEK_URL:
            raise TimeoutError("network unreachable")
        return {"message": {"content": "离线回复正常"}}

    monkeypatch.setattr(brain, "_post", fake_post)

    # 第一次：先尝试 DeepSeek 失败，再回退 Ollama
    r1, b1 = brain.reply("第一句")
    assert (r1, b1) == ("离线回复正常", "offline")
    assert [u for u, _ in urls_called] == [chat.DEEPSEEK_URL, chat.OLLAMA_URL]
    assert urls_called[1][1]["options"]["num_predict"] == 500

    # 冷却期内第二次：直接走离线 Ollama，不再白等 DeepSeek 20s
    urls_called.clear()
    r2, b2 = brain.reply("第二句")
    assert (r2, b2) == ("离线回复正常", "offline")
    assert [u for u, _ in urls_called] == [chat.OLLAMA_URL]


def test_both_online_and_offline_fail_returns_safe_fallback(monkeypatch):
    brain = chat.ChatBrain(api_key="sk-test")

    def always_fail(url, body, headers, timeout):
        raise RuntimeError("service down")

    monkeypatch.setattr(brain, "_post", always_fail)
    reply, backend = brain.reply("吃了吗")

    assert backend == "error"
    assert reply == chat.FALLBACK_REPLY


def test_empty_deepseek_and_ollama_error_handled(monkeypatch):
    brain = chat.ChatBrain(api_key="sk-test", online_cooldown_sec=0)

    def malformed_post(url, body, headers, timeout):
        if url == chat.DEEPSEEK_URL:
            return {"choices": [{"message": {"content": None}}]}
        return {"error": "model qwen2.5:7b not found"}

    monkeypatch.setattr(brain, "_post", malformed_post)
    reply, backend = brain.reply("测试")

    assert backend == "error"
    assert reply == chat.FALLBACK_REPLY
