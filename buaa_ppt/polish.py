"""离线轻量整理：把语音转写原文做基础排版，生成可读性更好的讲稿初稿。

只做确定性处理（不使用任何联网/大模型能力）：
- 合并相邻重复条目（如点名、口头重复）
- 按时间间隔聚合成段，每段标注起止时间
- 为段落补充简单标点结尾

深度润色与总结请使用 ZCode 的 lecture-summary 技能（LLM）。
"""

from __future__ import annotations

import re
from pathlib import Path

# 相邻条目间隔超过该秒数时开始新段落
PARA_GAP_SECONDS = 45
# 相邻条目时间相同或间隔极短时合并进同一条
MERGE_GAP_SECONDS = 2

TIME_LINE = re.compile(
    r"^-\s*\[(\d{1,2}):(\d{2})(?::(\d{2}))?"
    r"(?:\s*[–—-]\s*(\d{1,2}):(\d{2})(?::(\d{2}))?)?\]\s?(.*)$"
)


def _to_seconds(time: str) -> int:
    parts = [int(x) for x in time.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    h, m, s = parts
    return h * 3600 + m * 60 + s


def _format_seconds(sec: int) -> str:
    if sec >= 3600:
        return f"{sec // 3600}:{sec % 3600 // 60:02d}:{sec % 60:02d}"
    return f"{sec // 60:02d}:{sec % 60:02d}"


def _parse(path: Path) -> list[tuple[int, str]]:
    items: list[tuple[int, str]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        m = TIME_LINE.match(line)
        if not m:
            continue
        if m.group(3) is not None:
            # 三段格式 [时:分:秒]
            h = int(m.group(1))
            minute = int(m.group(2))
            second = int(m.group(3))
        else:
            # 两段格式 [分:秒]
            h = 0
            minute = int(m.group(1))
            second = int(m.group(2))
        sec = h * 3600 + minute * 60 + second
        text = m.group(7).strip()
        if text:
            items.append((sec, text))
    return items


def _merge_duplicates(items: list[tuple[int, str]]) -> list[tuple[int, str]]:
    out: list[tuple[int, str]] = []
    for sec, text in items:
        if out and out[-1][1] == text and sec - out[-1][0] <= MERGE_GAP_SECONDS:
            continue
        out.append((sec, text))
    return out


def _build_paragraphs(items: list[tuple[int, str]]) -> list[tuple[int, int, str]]:
    """按时间间隔聚合成段，返回 (起始秒, 结束秒, 段落文本)。"""
    paragraphs: list[tuple[int, int, str]] = []
    texts: list[str] = []
    para_start = None
    para_end = None
    for sec, text in items:
        if para_start is not None and sec - para_end > PARA_GAP_SECONDS:
            paragraphs.append((para_start, para_end, " ".join(texts)))
            texts = []
            para_start = sec
        if para_start is None:
            para_start = sec
        para_end = sec
        texts.append(text)
    if texts:
        paragraphs.append((para_start, para_end, " ".join(texts)))
    return paragraphs


def polish_transcript(md_path: Path) -> Path:
    """读取 transcript.md，生成同目录下的 讲稿_本地整理.md。"""
    items = _merge_duplicates(_parse(md_path))
    if not items:
        raise RuntimeError("转写文件为空或格式不正确。")
    paragraphs = _build_paragraphs(items)

    lines = [
        "# 讲稿（本地轻量整理）",
        "",
        "> 由语音识别转写离线排版生成：已合并重复、按讲解间隔分段并标注时间范围。",
        "> 此为初稿；如需修正识别错误、润色成顺畅讲稿并总结要点，",
        "> 可使用 ZCode 的 lecture-summary 技能。",
        "",
    ]
    for start, end, text in paragraphs:
        lines.append(f"**[{_format_seconds(start)} – {_format_seconds(end)}]**")
        lines.append("")
        body = text.strip()
        # 简单标点结尾：疑问语气补问号，其余补句号
        if body and body[-1] not in "。！？!?；;，,":
            body += "？" if re.search(r"(吗|吧|么|咋|怎么)$", body[-3:]) else "。"
        lines.append(body)
        lines.append("")

    out_path = md_path.parent / "讲稿_本地整理.md"
    out_path.write_text("\n".join(lines), encoding="utf-8")
    return out_path
