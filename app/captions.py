"""Turn timed words into short caption chunks and write an ASS subtitle file."""

from __future__ import annotations

import re
from pathlib import Path

from .config import FONTS_DIR, HEIGHT, WIDTH
from .transcribe import Word

MIN_WORDS = 3
MAX_WORDS = 6
MAX_CHARS = 34
PAUSE_BREAK = 0.55
TERMINAL_MARKS = (".", "!", "?", "…")
SOFT_MARKS = (",", ";", ":", "—", "-")
STRIP_CHARS = "\"'\"'”’)]}»"

FONT_NAME = "Montserrat ExtraBold"
FONT_SIZE = 84
MARGIN_V = 430  # distance from the bottom; keeps captions clear of the Shorts UI
MARGIN_H = 90
OUTLINE = 7
SHADOW = 3


def _ends(text: str, marks: tuple[str, ...]) -> bool:
    return text.rstrip(STRIP_CHARS).endswith(marks)


def _ass_time(seconds: float) -> str:
    centis = max(0, int(round(seconds * 100)))
    hours, rem = divmod(centis, 360000)
    minutes, rem = divmod(rem, 6000)
    secs, centis = divmod(rem, 100)
    return f"{hours}:{minutes:02d}:{secs:02d}.{centis:02d}"


def _clean_text(text: str) -> str:
    text = text.replace("{", "(").replace("}", ")").replace("\\", "/")
    return " ".join(text.split()).upper()


def build_chunks(words: list[Word], clip_start: float, clip_end: float) -> list[dict]:
    """Group clip words into chunks of 3 to 6 words with start/end times."""
    clip_len = max(0.1, clip_end - clip_start)
    items: list[tuple[str, float, float]] = []
    for word in words:
        text = word.text.strip()
        if not text:
            continue
        if word.end <= clip_start + 0.001:
            continue
        start = max(0.0, word.start - clip_start)
        end = max(start, min(clip_len, word.end - clip_start))
        if start >= clip_len:
            continue
        items.append((text, start, end))

    groups: list[list[tuple[str, float, float]]] = []
    current: list[tuple[str, float, float]] = []
    for i, item in enumerate(items):
        current.append(item)
        text, _, end = item
        nxt = items[i + 1] if i + 1 < len(items) else None
        if nxt is None:
            break
        gap = nxt[1] - end
        joined = " ".join(x[0] for x in current)
        would_overflow = len(joined) + 1 + len(nxt[0]) > MAX_CHARS
        if (
            _ends(text, TERMINAL_MARKS)
            or gap > PAUSE_BREAK
            or len(current) >= MAX_WORDS
            or (len(current) >= MIN_WORDS and (_ends(text, SOFT_MARKS) or would_overflow))
            or (len(current) >= 2 and gap > 0.3 and would_overflow)
        ):
            groups.append(current)
            current = []
    if current:
        groups.append(current)

    # Merge a tiny chunk (1 or 2 words) into the chunk before it when it still fits
    # inside the 6-word limit. Never create a chunk longer than MAX_WORDS.
    merged: list[list[tuple[str, float, float]]] = []
    for group in groups:
        if merged and len(group) < MIN_WORDS and len(merged[-1]) + len(group) <= MAX_WORDS:
            merged[-1] = merged[-1] + group
        else:
            merged.append(group)
    groups = merged

    chunks: list[dict] = []
    for i, group in enumerate(groups):
        start = max(0.0, group[0][1] - 0.04) if i > 0 else max(0.0, group[0][1] - 0.08)
        end = groups[i + 1][0][1] - 0.04 if i + 1 < len(groups) else clip_len
        start = min(start, clip_len - 0.1)
        end = max(end, start + 0.25)
        end = min(end, clip_len)
        chunks.append(
            {
                "text": _clean_text(" ".join(x[0] for x in group)),
                "start": round(start, 3),
                "end": round(end, 3),
            }
        )
    # Keep chunks in order and without overlaps.
    for i in range(len(chunks) - 1):
        if chunks[i]["end"] > chunks[i + 1]["start"]:
            chunks[i]["end"] = max(chunks[i]["start"] + 0.05, chunks[i + 1]["start"])
    return chunks


def ass_header() -> str:
    return "\n".join(
        [
            "[Script Info]",
            "ScriptType: v4.00+",
            f"PlayResX: {WIDTH}",
            f"PlayResY: {HEIGHT}",
            "WrapStyle: 0",
            "ScaledBorderAndShadow: yes",
            "YCbCr Matrix: TV.709",
            "",
            "[V4+ Styles]",
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
            "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
            f"Style: Shorts,{FONT_NAME},{FONT_SIZE},&H00FFFFFF,&H00FFFFFF,&H00000000,&H99000000,"
            f"0,0,0,0,100,100,1,0,1,{OUTLINE},{SHADOW},2,{MARGIN_H},{MARGIN_H},{MARGIN_V},1",
            "",
            "[Events]",
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
        ]
    )


def write_ass(chunks: list[dict], path: Path, clip_len: float) -> None:
    lines = [ass_header()]
    for chunk in chunks:
        text = _clean_text(chunk.get("text", ""))
        if not text:
            continue
        start = _ass_time(chunk["start"])
        end = _ass_time(min(chunk["end"], clip_len))
        lines.append(f"Dialogue: 0,{start},{end},Shorts,,0,0,0,,{{\\fad(70,50)}}{text}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
