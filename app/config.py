"""Shared settings and paths for Shorts Clipper. Tuned to fit Render's free plan (512 MB RAM, 0.1 CPU)."""

import os
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("CLIPPER_DATA_DIR", ROOT / "data" / "jobs"))
STATIC_DIR = ROOT / "static"
FONTS_DIR = ROOT / "assets" / "fonts"

# Output format: vertical 1080x1920 at 30 frames per second.
WIDTH = 1080
HEIGHT = 1920
FPS = 30

# Clip length rules.
MIN_CLIP_SECONDS = 15.0
MAX_CLIP_SECONDS = 20.0
TARGET_CLIP_SECONDS = 17.5
MIN_CLIPS = 3
MAX_CLIPS = 5

# Speech-to-text model, used only when a video has no usable captions.
# "tiny" fits in 512 MB RAM; "base" or "small" need more memory. Set WHISPER_MODEL to change it.
DEFAULT_WHISPER_MODEL = "tiny"
WHISPER_MODEL = (os.environ.get("WHISPER_MODEL") or DEFAULT_WHISPER_MODEL).strip()
# Voice activity filter: skips silence but needs about 35 MB more memory.
WHISPER_VAD = os.environ.get("WHISPER_VAD", "0").strip().lower() in ("1", "true", "yes", "on")
WHISPER_THREADS = max(1, int(os.environ.get("WHISPER_THREADS", "1") or 1))

# ffmpeg limits: one thread keeps the 0.1 CPU free plan usable.
FFMPEG_THREADS = max(1, int(os.environ.get("FFMPEG_THREADS", "1") or 1))

# Free plan limits: one video at a time, short enough and small enough for 512 MB RAM.
MAX_VIDEO_MINUTES = max(1, int(os.environ.get("MAX_VIDEO_MINUTES", "60") or 60))
MAX_VIDEO_SECONDS = MAX_VIDEO_MINUTES * 60.0
MAX_SOURCE_MB = max(10, int(os.environ.get("MAX_SOURCE_MB", "300") or 300))
MAX_SOURCE_BYTES = MAX_SOURCE_MB * 1024 * 1024
MAX_JOB_FOLDER_MB = 450
MAX_JOB_FOLDER_BYTES = MAX_JOB_FOLDER_MB * 1024 * 1024

# Path or name of the ffmpeg program.
FFMPEG = os.environ.get("FFMPEG_BIN") or shutil.which("ffmpeg") or "ffmpeg"


def too_long_message() -> str:
    return (
        f"This video is longer than {MAX_VIDEO_MINUTES} minutes. "
        f"The free plan can handle videos up to {MAX_VIDEO_MINUTES} minutes. Try a shorter video."
    )


def too_big_message() -> str:
    return (
        f"This video file is larger than {MAX_SOURCE_MB} MB. "
        "The free plan cannot store it. Try a shorter video."
    )


def folder_too_big_message() -> str:
    return (
        f"This job needs more than {MAX_JOB_FOLDER_MB} MB of temporary space. "
        "The free plan cannot hold it. Try a shorter video."
    )


def missing_tools() -> list[str]:
    """Return a list of required external tools that are not on this machine."""
    missing = []
    if shutil.which(FFMPEG) is None:
        missing.append("ffmpeg")
    return missing
