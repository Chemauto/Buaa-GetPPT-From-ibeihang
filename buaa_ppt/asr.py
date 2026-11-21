"""离线语音识别（faster-whisper）：本地转写音频，无需联网服务。

首次使用会自动从国内镜像下载识别模型（small，约 250MB），之后走本地缓存。
"""

from __future__ import annotations

import os
from pathlib import Path

# 模型从国内镜像下载，避免 HuggingFace 直连失败
os.environ.setdefault("HF_ENDPOINT", "https://hf-mirror.com")

_model = None


def _get_model():
    global _model
    if _model is None:
        from faster_whisper import WhisperModel

        _model = WhisperModel("small", device="cpu", compute_type="int8")
    return _model


def transcribe_wav(
    wav_path: Path,
    total_seconds: float | None = None,
    progress=None,
) -> list[tuple[float, float, str]]:
    """转写 wav 音频，返回 [(开始秒, 结束秒, 文本), ...]，按时间顺序。"""
    model = _get_model()
    segments, info = model.transcribe(
        str(wav_path),
        language="zh",
        vad_filter=True,
        initial_prompt="以下是大学课堂的普通话讲解。",
    )
    duration = total_seconds or info.duration or 0
    rows: list[tuple[float, float, str]] = []
    for seg in segments:
        text = seg.text.strip()
        if not text:
            continue
        rows.append((seg.start, seg.end, text))
        if progress and duration:
            progress(min(100, int(seg.end / duration * 100)))
    return rows
