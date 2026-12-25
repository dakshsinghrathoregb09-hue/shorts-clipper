"""Get transcript words with timings: from YouTube captions, or with Whisper."""

from __future__ import annotations

import gc
import html
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path

from . import config

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
CUE_TIME_RE = re.compile(
    r"(\d+):(\d+):(\d+[.,]\d+)\s*-->\s*(\d+):(\d+):(\d+[.,]\d+)"
)
TAG_RE = re.compile(r"<[^>]+>")

_model = None
_model_lock = threading.Lock()


@dataclass
class Word:
    text: str
    start: float
    end: float


# ---------------------------------------------------------------------------
# Caption track selection
# ---------------------------------------------------------------------------

def _rank_languages(languages) -> list[str]:
    langs = list(languages)
    preferred = ["en", "en-US", "en-GB", "en-orig"]
    ranked = [lang for lang in preferred if lang in langs]
    ranked += sorted(lang for lang in langs if lang.lower().startswith("en") and lang not in ranked)
    ranked += sorted(lang for lang in langs if lang not in ranked)
    return ranked


def pick_caption_track(info: dict):
    """Return (kind, language, format) for the best caption track, or None."""
    manual = info.get("subtitles") or {}
    auto = info.get("automatic_captions") or {}
    for kind, table in (("manual", manual), ("auto", auto)):
        for lang in _rank_languages(table.keys()):
            formats = table.get(lang) or []
            for want in ("json3", "vtt", "srv3", "ttml"):
                for fmt in formats:
                    if fmt.get("ext") == want and fmt.get("url"):
                        return kind, lang, fmt
    return None


# ---------------------------------------------------------------------------
# Caption parsers
# ---------------------------------------------------------------------------

def parse_json3(payload: str) -> list[Word]:
    """Parse YouTube json3 captions. Each segment carries its own time offset."""
    data = json.loads(payload)
    tokens: list[tuple[str, float, float | None]] = []

    for event in data.get("events") or []:
        segs = event.get("segs") or []
        if not segs:
            continue
        event_start = float(event.get("tStartMs") or 0) / 1000.0
        event_dur = float(event.get("dDurationMs") or 0) / 1000.0
        for seg in segs:
            text = (seg.get("utf8") or "").replace("\n", " ").strip()
            if not text:
                continue
            offset = float(seg.get("tOffsetMs") or 0) / 1000.0
            start = event_start + offset
            tokens.append((text, start, event_start + event_dur))

    tokens.sort(key=lambda t: t[1])
    words: list[Word] = []
    for i, (text, start, event_end) in enumerate(tokens):
        next_start = tokens[i + 1][1] if i + 1 < len(tokens) else None
        if next_start is not None and 0 < next_start - start <= 2.0:
            end = next_start
        elif event_end and event_end > start:
            end = min(event_end, start + 2.0)
        else:
            end = start + max(0.25, 0.12 * len(text))
        words.append(Word(text=text, start=round(start, 3), end=round(max(end, start + 0.05), 3)))
    return _dedupe(words)


def _vtt_seconds(h: str, m: str, s: str) -> float:
    return int(h) * 3600 + int(m) * 60 + float(s.replace(",", "."))


def parse_vtt(payload: str) -> list[Word]:
    """Parse WebVTT captions. Words inside a cue share the cue time evenly."""
    lines = payload.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cues: list[tuple[float, float, str]] = []
    i = 0
    while i < len(lines):
        match = CUE_TIME_RE.search(lines[i])
        if not match:
            i += 1
            continue
        start = _vtt_seconds(*match.group(1, 2, 3))
        end = _vtt_seconds(*match.group(4, 5, 6))
        i += 1
        text_lines = []
        while i < len(lines) and lines[i].strip():
            if not lines[i].startswith(("NOTE", "kind:", "language:")):
                text_lines.append(TAG_RE.sub("", lines[i]))
            i += 1
        text = " ".join(html.unescape(" ".join(text_lines)).split())
        if text and end > start:
            cues.append((start, end, text))

    words: list[Word] = []
    previous_text = ""
    for start, end, text in cues:
        if text == previous_text:
            continue
        previous_text = text
        parts = text.split()
        step = (end - start) / len(parts)
        for n, part in enumerate(parts):
            words.append(
                Word(
                    text=part,
                    start=round(start + n * step, 3),
                    end=round(start + (n + 1) * step, 3),
                )
            )
    return _dedupe(words)


def _dedupe(words: list[Word]) -> list[Word]:
    cleaned: list[Word] = []
    for word in words:
        if not word.text.strip():
            continue
        if cleaned and cleaned[-1].text == word.text and abs(cleaned[-1].start - word.start) < 0.05:
            continue
        if cleaned and word.start < cleaned[-1].start:
            continue
        cleaned.append(word)
    return cleaned


# ---------------------------------------------------------------------------
# Fetch captions from YouTube
# ---------------------------------------------------------------------------

def get_caption_words(info: dict, timeout: float = 30.0) -> tuple[list[Word] | None, str | None]:
    """Download and parse captions. Returns (words, label) or (None, None)."""
    track = pick_caption_track(info)
    if not track:
        return None, None
    kind, lang, fmt = track
    request = urllib.request.Request(fmt["url"], headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        body = response.read().decode("utf-8", errors="ignore")
    if fmt.get("ext") == "json3" or body.lstrip().startswith("{"):
        words = parse_json3(body)
    else:
        words = parse_vtt(body)
    if not words:
        return None, None
    label = "manual" if kind == "manual" else "auto"
    return words, f"{label} captions ({lang})"


def is_usable(words: list[Word] | None, duration: float) -> bool:
    """Captions count as usable when they cover enough of the video."""
    if not words or len(words) < 20:
        return False
    span = words[-1].end - words[0].start
    if duration <= 0:
        return span > 10
    return span >= 0.25 * duration and len(words) >= 0.02 * duration


# ---------------------------------------------------------------------------
# Whisper fallback (faster-whisper, tiny model by default for 512 MB RAM)
# ---------------------------------------------------------------------------

SAMPLE_RATE = 16000
# Audio is decoded once to a 16 kHz WAV on disk and then read in small pieces.
# Small pieces keep memory low (60 s of audio is about 3.8 MB).
WHISPER_CHUNK_SECONDS = 60


class NoAudioError(RuntimeError):
    """Raised when the video has no audio track."""


def _load_model():
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel

            _model = WhisperModel(
                config.WHISPER_MODEL,
                device="cpu",
                compute_type="int8",
                cpu_threads=config.WHISPER_THREADS,
            )
        return _model


def unload_model() -> None:
    """Free the Whisper model and return its memory to the operating system."""
    global _model
    with _model_lock:
        if _model is None:
            return
        _model = None
    gc.collect()
    try:  # Linux only: ask the C library to release free memory pages
        import ctypes

        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass


def _decode_wav(media_path, wav_path: Path, sample_rate: int = SAMPLE_RATE) -> None:
    """Decode the audio track with ffmpeg to a 16 kHz mono WAV file (no PyAV needed)."""
    cmd = [
        config.FFMPEG, "-v", "error", "-y", "-i", str(media_path), "-vn",
        "-ac", "1", "-ar", str(sample_rate), "-c:a", "pcm_s16le", "-f", "wav", str(wav_path),
    ]
    result = subprocess.run(cmd, capture_output=True)
    detail = result.stderr.decode("utf-8", errors="ignore").strip()
    if result.returncode != 0 or not wav_path.exists() or wav_path.stat().st_size <= 44:
        wav_path.unlink(missing_ok=True)
        if "does not contain any stream" in detail or "matches no streams" in detail:
            raise NoAudioError("This video has no audio track.")
        raise RuntimeError("Could not read the audio track. " + detail[-300:])


def _iter_audio_chunks(wav_path: Path, chunk_seconds: float = WHISPER_CHUNK_SECONDS):
    """Yield (offset_seconds, float32 mono samples) for each piece of the WAV file."""
    import numpy as np

    with wave.open(str(wav_path), "rb") as wav:
        rate = wav.getframerate() or SAMPLE_RATE
        total = wav.getnframes()
        frames_per_chunk = max(1, int(chunk_seconds * rate))
        position = 0
        while position < total:
            wav.setpos(position)
            raw = wav.readframes(frames_per_chunk)
            samples = np.frombuffer(raw, dtype=np.int16)
            if samples.size == 0:
                break
            yield position / float(rate), samples.astype(np.float32) / 32768.0
            position += int(samples.size)


def _whisper_label() -> str:
    return f"Whisper ({config.WHISPER_MODEL})"


def transcribe_whisper(
    media_path,
    duration: float,
    on_progress=None,
    work_dir=None,
    chunk_seconds: float = WHISPER_CHUNK_SECONDS,
    vad_filter: bool | None = None,
) -> list[Word]:
    """Transcribe a video with faster-whisper inside this process and return word timings.

    The model is cached while this process lives. Web jobs call
    transcribe_whisper_worker() instead, which runs this code in a child process
    so all the model memory returns to the system when the job ends.
    """
    target_dir = Path(work_dir) if work_dir else Path(tempfile.gettempdir())
    target_dir.mkdir(parents=True, exist_ok=True)
    wav_path = target_dir / f"whisper-{uuid.uuid4().hex}.wav"
    use_vad = config.WHISPER_VAD if vad_filter is None else bool(vad_filter)
    try:
        _decode_wav(media_path, wav_path)
        model = _load_model()

        with wave.open(str(wav_path), "rb") as wav:
            wav_seconds = wav.getnframes() / float(wav.getframerate() or SAMPLE_RATE)
        total = wav_seconds if wav_seconds > 0 else (duration or 1.0)

        words: list[Word] = []
        for offset, audio in _iter_audio_chunks(wav_path, chunk_seconds):
            segments, _info = model.transcribe(
                audio,
                word_timestamps=True,
                vad_filter=use_vad,
                beam_size=1,
                condition_on_previous_text=False,
            )
            for segment in segments:
                for item in segment.words or []:
                    text = (item.word or "").strip()
                    if not text:
                        continue
                    start = offset + float(item.start)
                    end = offset + float(item.end)
                    if end <= start:
                        end = start + 0.08 * len(text)
                    words.append(Word(text=text, start=round(start, 3), end=round(end, 3)))
                if on_progress:
                    on_progress(min(max((offset + segment.end) / total, 0.0), 0.99))
        if on_progress:
            on_progress(1.0)
        return _dedupe(words)
    finally:
        wav_path.unlink(missing_ok=True)


def transcribe_whisper_worker(
    media_path,
    duration: float,
    on_progress=None,
    work_dir=None,
) -> list[Word]:
    """Run Whisper in a short-lived child process and return word timings.

    The child process exits when it is done, so the operating system takes back
    all of its memory. This keeps a 512 MB free instance alive: the web process
    stays small and idle memory stays low after each job.
    """
    target_dir = Path(work_dir) if work_dir else Path(tempfile.gettempdir())
    cmd = [sys.executable, "-m", "app.whisper_worker", str(media_path), str(target_dir)]
    env = os.environ.copy()
    env["WHISPER_MODEL"] = config.WHISPER_MODEL
    env["WHISPER_VAD"] = "1" if config.WHISPER_VAD else "0"
    env["WHISPER_THREADS"] = str(config.WHISPER_THREADS)
    env.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

    process = subprocess.Popen(
        cmd,
        cwd=str(config.ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
    )
    words = None
    error = None
    stderr = ""
    try:
        for line in process.stdout:
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if "progress" in message:
                if on_progress:
                    on_progress(float(message["progress"]))
            elif "words" in message:
                words = [
                    Word(text=str(text), start=round(float(start), 3), end=round(float(end), 3))
                    for text, start, end in message["words"]
                ]
            elif "error" in message:
                error = message
        stderr = process.stderr.read()
        code = process.wait()
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()

    if error:
        if error.get("error") == "no_audio":
            raise NoAudioError(error.get("message") or "This video has no audio track.")
        raise RuntimeError(error.get("message") or "Whisper failed.")
    if code != 0 or words is None:
        detail = stderr.strip()[-300:] or "the worker stopped without a result"
        raise RuntimeError(f"Whisper failed: {detail}")
    if on_progress:
        on_progress(1.0)
    return words
