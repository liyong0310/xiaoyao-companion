"""双模式对话大脑：在线 DeepSeek + 离线 Ollama，网络失败自动切换。"""
from __future__ import annotations

import json
import logging
import os
import time
import urllib.request

from .persona import SYSTEM_PROMPT

logger = logging.getLogger(__name__)

DEEPSEEK_URL = os.environ.get("DEEPSEEK_URL", "https://api.deepseek.com/chat/completions")
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434/api/chat")
FALLBACK_REPLY = "不好意思，我刚才有点走神，你再说一遍好吗？"


class ChatBrain:
    def __init__(self, api_key: str = "", model: str = "deepseek-chat",
                 offline_model: str = "qwen2.5:7b",
                 online_cooldown_sec: float = 60.0):
        self.api_key = api_key or os.environ.get("DEEPSEEK_API_KEY", "")
        self.model = model
        self.offline_model = offline_model
        self.online_cooldown_sec = online_cooldown_sec
        self._online_retry_after = 0.0

    def reply(self, user_text: str, history=None) -> tuple[str, str]:
        """返回 (回复文本, 用的后端 online/offline/error)。"""
        now = time.monotonic()
        if self.api_key and now >= self._online_retry_after:
            try:
                text = self._deepseek(user_text, history)
                self._online_retry_after = 0.0
                return text, "online"
            except Exception as exc:
                logger.warning("DeepSeek 在线调用失败，回落至离线 Ollama: %s", exc)
                if self.online_cooldown_sec > 0:
                    self._online_retry_after = time.monotonic() + self.online_cooldown_sec

        try:
            return self._ollama(user_text, history), "offline"
        except Exception as exc:
            logger.error("离线 Ollama 调用失败，返回兜底回复: %s", exc)
            return FALLBACK_REPLY, "error"

    def _build_messages(self, user_text: str, history):
        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        for u, a in (history or []):
            messages.append({"role": "user", "content": u})
            messages.append({"role": "assistant", "content": a})
        messages.append({"role": "user", "content": user_text})
        return messages

    def _post(self, url: str, body: dict, headers: dict, timeout: int):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=data, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))

    def _deepseek(self, user_text: str, history) -> str:
        body = {
            "model": self.model,
            "messages": self._build_messages(user_text, history),
            "temperature": 0.8,
            "max_tokens": 500,
        }
        data = self._post(DEEPSEEK_URL, body, {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }, timeout=20)
        choices = data.get("choices") if isinstance(data, dict) else None
        if not choices or not isinstance(choices, list):
            raise ValueError(f"DeepSeek 响应缺少 choices: {data}")
        msg = choices[0].get("message") if isinstance(choices[0], dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("DeepSeek 返回空回复内容")
        return content.strip()

    def _ollama(self, user_text: str, history) -> str:
        body = {
            "model": self.offline_model,
            "messages": self._build_messages(user_text, history),
            "stream": False,
            "options": {"num_predict": 500},
        }
        data = self._post(OLLAMA_URL, body, {"Content-Type": "application/json"}, timeout=120)
        if isinstance(data, dict) and data.get("error"):
            raise RuntimeError(f"Ollama 返回错误: {data['error']}")
        msg = data.get("message") if isinstance(data, dict) else None
        content = msg.get("content") if isinstance(msg, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise ValueError("Ollama 返回空回复内容")
        return content.strip()
