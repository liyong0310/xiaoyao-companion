"""语音播报：本地离线 VITS (sherpa-onnx)，不联网，快、稳定。"""
from __future__ import annotations

import os
import subprocess
import threading

MODEL_DIR = os.path.expanduser("~/models/vits-zh-aishell3")
TMP_WAV = "/tmp/xiaoyao_tts.wav"


class Speaker:
    def __init__(self):
        self._engine = None
        self._sid = 0  # 女声
        self._lock = threading.Lock()
        self._sf = None
        self._load()

    def _load(self):
        try:
            import sherpa_onnx
            import soundfile as sf
            self._sf = sf
            self._engine = sherpa_onnx.OfflineTts(
                sherpa_onnx.OfflineTtsConfig(
                    model=sherpa_onnx.OfflineTtsModelConfig(
                        vits=sherpa_onnx.OfflineTtsVitsModelConfig(
                            model=f"{MODEL_DIR}/vits-aishell3.int8.onnx",
                            lexicon=f"{MODEL_DIR}/lexicon.txt",
                            tokens=f"{MODEL_DIR}/tokens.txt",
                            data_dir=MODEL_DIR,
                        ),
                        num_threads=2,
                    ),
                    rule_fsts=(
                        f"{MODEL_DIR}/phone.fst,"
                        f"{MODEL_DIR}/date.fst,"
                        f"{MODEL_DIR}/number.fst"
                    ),
                )
            )
        except Exception:
            self._engine = None

    def available(self) -> bool:
        return self._engine is not None

    def speak(self, text: str) -> bool:
        if self._engine is None or not text:
            return False
        with self._lock:
            try:
                audio = self._engine.generate(text, sid=self._sid, speed=1.0)
                self._sf.write(TMP_WAV, audio.samples, audio.sample_rate)
                self._play(TMP_WAV)
                return True
            except Exception:
                return False

    @staticmethod
    def _play(wav: str) -> None:
        for cmd in (["paplay", wav], ["aplay", "-q", wav]):
            try:
                subprocess.run(cmd, check=True, timeout=30)
                return
            except Exception:
                continue
