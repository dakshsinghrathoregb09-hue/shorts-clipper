"""Cut one clip with ffmpeg: 9:16 vertical, blurred background, burned-in captions."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from . import captions, config
from .transcribe import Word


class RenderError(RuntimeError):
    pass


def _rel(path: Path | str) -> str:
    """Path relative to the project folder, with forward slashes, for ffmpeg."""
    return os.path.relpath(str(path), str(config.ROOT)).replace("\\", "/")


def build_filter(ass_rel: str, fonts_rel: str) -> str:
    w, h, fps = config.WIDTH, config.HEIGHT, config.FPS
    # Blur a small copy (1/4 size) and enlarge it afterwards. It looks the same
    # and uses much less CPU than blurring the full 1080x1920 frame.
    bw, bh = w // 4, h // 4
    sigma = 6
    return (
        "[0:v]split=2[bgsrc][fgsrc];"
        f"[bgsrc]scale={bw}:{bh}:force_original_aspect_ratio=increase,crop={bw}:{bh},"
        f"gblur=sigma={sigma},eq=brightness=-0.10:saturation=1.15,"
        f"scale={w}:{h}:flags=bilinear[bg];"
        f"[fgsrc]scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2[fg];"
        f"[bg][fg]overlay=(W-w)/2:(H-h)/2:shortest=1,setsar=1,fps={fps},"
        f"ass={ass_rel}:fontsdir={fonts_rel}[v]"
    )


def build_command(
    source_path: Path,
    clip_start: float,
    clip_duration: float,
    ass_path: Path,
    out_path: Path,
) -> list[str]:
    """Build the ffmpeg command for one clip. Threads are limited for the 0.1 CPU free plan."""
    threads = str(config.FFMPEG_THREADS)
    return [
        config.FFMPEG,
        "-y",
        "-hide_banner",
        "-loglevel", "error",
        "-nostats",
        "-progress", "pipe:1",
        "-ss", f"{clip_start:.3f}",
        "-i", _rel(source_path),
        "-t", f"{clip_duration:.3f}",
        "-filter_complex_threads", threads,
        "-filter_complex", build_filter(_rel(ass_path), _rel(config.FONTS_DIR)),
        "-map", "[v]",
        "-map", "0:a:0?",
        "-c:v", "libx264",
        # superfast with one thread: about 310 MB peak and faster than veryfast on weak CPUs.
        "-preset", "superfast",
        "-crf", "20",
        "-pix_fmt", "yuv420p",
        "-threads:v", threads,
        "-c:a", "aac",
        "-b:a", "160k",
        "-threads:a", "1",
        "-movflags", "+faststart",
        _rel(out_path),
    ]


def render_clip(
    source_path: Path,
    clip_start: float,
    clip_duration: float,
    words: list[Word],
    out_path: Path,
    on_progress=None,
) -> list[dict]:
    """Render one vertical clip with captions. Returns the caption chunks."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    clip_end = clip_start + clip_duration

    chunks = captions.build_chunks(words, clip_start, clip_end)
    if not chunks:
        chunks = [{"text": " ", "start": 0.0, "end": clip_duration}]
    ass_path = out_path.with_suffix(".ass")
    captions.write_ass(chunks, ass_path, clip_duration)

    cmd = build_command(source_path, clip_start, clip_duration, ass_path, out_path)

    process = subprocess.Popen(
        cmd,
        cwd=str(config.ROOT),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        for line in process.stdout:
            line = line.strip()
            if not line.startswith(("out_time_us=", "out_time_ms=")):
                continue
            try:
                micros = int(line.split("=", 1)[1])
            except ValueError:
                continue
            if micros > 0 and on_progress:
                on_progress(min(micros / 1_000_000 / clip_duration, 0.99))
        stderr = process.stderr.read()
        code = process.wait()
    finally:
        if process.poll() is None:
            process.kill()

    if code != 0:
        raise RenderError(stderr.strip()[-1200:] or "ffmpeg could not render the clip.")
    if not out_path.exists() or out_path.stat().st_size == 0:
        raise RenderError("ffmpeg finished but the clip file is missing.")
    if on_progress:
        on_progress(1.0)
    return chunks
