"""双模式对话大脑：在线 DeepSeek + 离线 Ollama，网络失败自动切换。"""
from __future__ import annotations

import json
import os
import urllib.request

from .persona import SYSTEM_PROMPT

DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
OLLAMA_URL = "http://127.0.0.1:11434/api/chat"


class ChatBrain:
    def __init__(self, api_key: str = "", model: str = "deepseek-chat",
                 offline_model: str = "qwen2.5:7b"):
        self.api_key = api_key or os.environ.get("DEEPSEEK_API_KEY", "")
        self.model = model
        self.offline_model = offline_model

    def reply(self, user_text: str, history=None) -> tuple[str, str]:
        """返回 (回复文本, 用的后端 online/offline)。"""
        if self.api_key:
            try:
                return self._deepseek(user_text, history), "online"
            except Exception:
                pass  # 在线失败 → 回落到离线
        return self._ollama(user_text, history), "offline"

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
        return data["choices"][0]["message"]["content"].strip()

    def _ollama(self, user_text: str, history) -> str:
        body = {
            "model": self.offline_model,
            "messages": self._build_messages(user_text, history),
            "stream": False,
        }
        data = self._post(OLLAMA_URL, body, {"Content-Type": "application/json"}, timeout=120)
        return data["message"]["content"].strip()
