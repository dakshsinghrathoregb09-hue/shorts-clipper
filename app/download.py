"""Download a YouTube video with yt-dlp and return the info dictionary."""

import re
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yt_dlp

from . import config

# At most 720p: 1280x720 landscape or 720x1280 vertical (width and height <= 1280).
FORMAT_SELECTOR = (
    "bv*[width<=1280][height<=1280][ext=mp4]+ba[ext=m4a]/"
    "bv*[width<=1280][height<=1280]+ba/"
    "b[width<=1280][height<=1280]/"
    "b[height<=720]/b"
)

YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
    "youtube-nocookie.com",
    "www.youtube-nocookie.com",
}
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
MEDIA_SUFFIXES = {".mp4", ".mkv", ".webm", ".mov", ".m4v"}


class DownloadError(RuntimeError):
    pass


def normalize_url(url: str) -> str:
    """Check that the text is a YouTube video link and return a clean watch URL."""
    url = (url or "").strip()
    if not url:
        raise ValueError("Paste a YouTube link first.")
    if not re.match(r"^https?://", url, re.I):
        url = "https://" + url
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host not in YOUTUBE_HOSTS:
        raise ValueError("That is not a YouTube link. Paste a link like https://www.youtube.com/watch?v=...")

    video_id = None
    if host.endswith("youtu.be"):
        parts = parsed.path.strip("/").split("/")
        video_id = parts[0] if parts else None
    elif parsed.path.startswith("/watch"):
        video_id = (parse_qs(parsed.query).get("v") or [None])[0]
    elif parsed.path.startswith(("/shorts/", "/live/", "/embed/")):
        parts = parsed.path.strip("/").split("/")
        video_id = parts[1] if len(parts) > 1 else None

    if not video_id or not VIDEO_ID_RE.fullmatch(video_id):
        raise ValueError("Could not find a video in that link. Use a normal YouTube video link.")
    return f"https://www.youtube.com/watch?v={video_id}"


def _friendly_error(message: str) -> str:
    lower = message.lower()
    if "private video" in lower:
        return "This video is private. Only public or unlisted videos can be downloaded."
    if "sign in" in lower or "bot" in lower or "cookies" in lower:
        return (
            "YouTube asked for a sign-in check for this video. Wait a few minutes and try again. "
            "If it keeps happening, try another video or run the app from your own computer."
        )
    if "unavailable" in lower or "not available" in lower:
        return "This video is not available. Check the link and try again."
    if "age" in lower and "confirm" in lower:
        return "YouTube blocked this video with an age check."
    if "live" in lower and "stream" in lower:
        return "Live streams cannot be clipped yet. Try again after the stream ends."
    return "Could not download this video. Check the link, then try again. Details: " + message[:300]


def _check_video_limits(info: dict) -> None:
    """Refuse videos that are too long or too large for the free plan, before downloading."""
    duration = float(info.get("duration") or 0.0)
    if duration > config.MAX_VIDEO_SECONDS:
        raise DownloadError(config.too_long_message())
    size = info.get("filesize_approx") or info.get("filesize") or 0
    if not size:
        size = sum(
            (entry.get("filesize") or entry.get("filesize_approx") or 0)
            for entry in (info.get("requested_downloads") or [])
        )
    if size and size > config.MAX_SOURCE_BYTES:
        raise DownloadError(config.too_big_message())


def download_video(url: str, out_dir: Path, on_progress) -> dict:
    """Download the best MP4 up to 720p. Returns path, info, duration and title."""
    out_dir.mkdir(parents=True, exist_ok=True)
    last_update = {"time": 0.0}

    def hook(status: dict) -> None:
        now = time.monotonic()
        if status.get("status") == "downloading":
            if now - last_update["time"] < 0.3:
                return
            last_update["time"] = now
            total = status.get("total_bytes") or status.get("total_bytes_estimate") or 0
            done = status.get("downloaded_bytes") or 0
            frac = (done / total) if total else 0.0
            on_progress(min(frac, 0.94), f"Downloading video... {int(frac * 100)}%")
        elif status.get("status") == "finished":
            last_update["time"] = 0.0
            on_progress(0.96, "Download complete. Merging video and audio...")

    options = {
        "format": FORMAT_SELECTOR,
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "source.%(ext)s"),
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "retries": 3,
        "fragment_retries": 3,
        "socket_timeout": 30,
        "extractor_retries": 2,
        "progress_hooks": [hook],
    }

    try:
        with yt_dlp.YoutubeDL(options) as ydl:
            # Step 1: read the video info only, then refuse long or large videos
            # before any bytes are downloaded.
            info = ydl.extract_info(url, download=False)
            _check_video_limits(info)
            # Step 2: download the chosen formats.
            info = ydl.process_ie_result(info, download=True)
    except DownloadError:
        raise
    except yt_dlp.utils.DownloadError as exc:
        raise DownloadError(_friendly_error(str(exc))) from exc
    except Exception as exc:  # network errors and similar
        raise DownloadError(_friendly_error(str(exc))) from exc

    candidates = [p for p in out_dir.glob("source.*") if p.suffix.lower() in MEDIA_SUFFIXES]
    if not candidates:
        raise DownloadError("The download finished but no video file was found.")
    media_path = max(candidates, key=lambda p: p.stat().st_size)
    if media_path.stat().st_size > config.MAX_SOURCE_BYTES:
        raise DownloadError(config.too_big_message())

    duration = float(info.get("duration") or 0.0)
    if duration <= 0:
        raise DownloadError("The video length could not be read.")

    return {
        "path": media_path,
        "info": info,
        "duration": duration,
        "title": info.get("title") or "",
        "video_id": info.get("id") or "",
    }
