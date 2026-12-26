"""Download a YouTube video with yt-dlp and return the info dictionary."""

import base64
import binascii
import inspect
import logging
import os
import random
import re
import time
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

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

# YouTube bot-check retry: total attempts, YouTube player client per attempt, delay range in seconds.
# With cookies yt-dlp skips clients that do not support cookies, so use cookie-capable clients.
PLAYER_CLIENTS = (None, "android", "ios,tv")
# web_embedded now needs a PO Token for many accounts (HTTP 403 on the player API).
# The TV players accept cookies and do not need a PO Token for the video stream.
COOKIE_PLAYER_CLIENTS = (
    "tv_samsung",
    "tv_downgraded,tv",
    "web_safari,web_embedded,mweb",
)
MAX_DOWNLOAD_ATTEMPTS = 3
RETRY_DELAY_RANGE = (2.0, 5.0)
COOKIES_FILE_NAME = "cookies.txt"
# Node.js solves YouTube's JavaScript challenges when the container has it.
JS_RUNTIMES = {"node": {}}

BOT_CHECK_RE = re.compile(
    r"sign in to confirm|not a bot|bot check|http error 403|\b403\b|forbidden|"
    r"http error 429|\b429\b|too many requests|needs to be reloaded|unplayable|"
    r"requested format is not available|no video formats found|"
    r"failed to extract any player response|unable to download api page|unable to download webpage",
    re.I,
)
BOT_CHECK_MESSAGE = (
    "YouTube blocked the download and asked for a sign-in check. The app tried 3 times. "
    "Try again in a few minutes, or add cookies (YT_COOKIES_B64) so YouTube lets the server download."
)


log = logging.getLogger("shorts")


class DownloadError(RuntimeError):
    pass


class _YdlLogger:
    """Send yt-dlp warnings and errors to the app log. Never receives cookie data."""

    def debug(self, message):
        log.debug("yt-dlp: %s", message)

    def info(self, message):
        log.info("yt-dlp: %s", message)

    def warning(self, message):
        log.warning("yt-dlp: %s", message)

    def error(self, message):
        log.error("yt-dlp: %s", message)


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
    if "sign in" in lower or "bot" in lower or "cookies" in lower or _is_bot_check(message):
        return BOT_CHECK_MESSAGE
    if "unavailable" in lower or "not available" in lower:
        return "This video is not available. Check the link and try again."
    if "age" in lower and "confirm" in lower:
        return "YouTube blocked this video with an age check."
    if "live" in lower and "stream" in lower:
        return "Live streams cannot be clipped yet. Try again after the stream ends."
    return "Could not download this video. Check the link, then try again. Details: " + message[:300]


def _is_bot_check(message: str) -> bool:
    return bool(BOT_CHECK_RE.search(message or ""))


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _supports_js_runtimes() -> bool:
    """Older yt-dlp versions do not know the js_runtimes option."""
    try:
        from yt_dlp import options as yt_options

        return "--js-runtimes" in inspect.getsource(yt_options)
    except Exception:
        return False


def _decode_cookies_b64(value: str | None) -> bytes | None:
    """Decode YT_COOKIES_B64. Return None when the value is empty or not valid base64."""
    raw = "".join((value or "").split())
    if not raw:
        return None
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None
    return data or None


def _write_cookie_file(out_dir: Path) -> Path | None:
    """Write the optional cookies to a temp file in the job folder. Never log its content."""
    data = _decode_cookies_b64(os.environ.get("YT_COOKIES_B64"))
    if not data:
        return None
    path = out_dir / COOKIES_FILE_NAME
    path.write_bytes(data)
    return path


def _get_proxy() -> str | None:
    """Return the optional proxy URL for yt-dlp from env vars. Never log the value."""
    url = (os.environ.get("YT_PROXY") or "").strip()
    if url:
        return url
    host = (os.environ.get("PROXY_HOST") or "").strip()
    port = (os.environ.get("PROXY_PORT") or "").strip()
    if not host or not port:
        return None
    scheme = (os.environ.get("PROXY_SCHEME") or "http").strip() or "http"
    user = (os.environ.get("PROXY_USER") or "").strip()
    password = (os.environ.get("PROXY_PASSWORD") or "").strip()
    if user:
        return f"{scheme}://{quote(user, safe='')}:{quote(password, safe='')}@{host}:{port}"
    return f"{scheme}://{host}:{port}"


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

    proxy = _get_proxy()

    def build_options(client: str | None, cookie_path: Path | None) -> dict:
        options = {
            "format": FORMAT_SELECTOR,
            "merge_output_format": "mp4",
            "outtmpl": str(out_dir / "source.%(ext)s"),
            "noplaylist": True,
            "quiet": True,
            "no_warnings": False,
            "logger": _YdlLogger(),
            "noprogress": True,
            "retries": 3,
            "fragment_retries": 3,
            "socket_timeout": 30,
            "extractor_retries": 2,
            "progress_hooks": [hook],
        }
        if client:
            options["extractor_args"] = {"youtube": {"player_client": client.split(",")}}
        if _supports_js_runtimes():
            # A new dict each time: yt-dlp can edit the value it gets.
            options["js_runtimes"] = dict(JS_RUNTIMES)
        if cookie_path is not None:
            options["cookiefile"] = str(cookie_path)
        if proxy:
            options["proxy"] = proxy
        return options

    # Optional cookies from YT_COOKIES_B64, written only inside this job folder and
    # removed when this function ends, whatever the result.
    cookie_path = _write_cookie_file(out_dir)
    if proxy:
        log.info("Download proxy: enabled")
    clients = COOKIE_PLAYER_CLIENTS if cookie_path is not None else PLAYER_CLIENTS
    attempts = clients[:MAX_DOWNLOAD_ATTEMPTS]
    info = None
    try:
        for attempt, client in enumerate(attempts):
            started = time.monotonic()
            log.info(
                "Download attempt %d/%d (player client: %s)",
                attempt + 1, len(attempts), client or "default",
            )
            try:
                with yt_dlp.YoutubeDL(build_options(client, cookie_path)) as ydl:
                    # Step 1: read the video info only, then refuse long or large videos
                    # before any bytes are downloaded.
                    info = ydl.extract_info(url, download=False)
                    log.info("Attempt %d: video info read (%.1fs)", attempt + 1, time.monotonic() - started)
                    _check_video_limits(info)
                    # Step 2: download the chosen formats.
                    info = ydl.process_ie_result(info, download=True)
                log.info("Attempt %d: download finished (%.1fs)", attempt + 1, time.monotonic() - started)
                break
            except DownloadError:
                raise
            except Exception as exc:  # yt-dlp errors, network errors and similar
                message = str(exc)
                log.warning("Attempt %d failed after %.1fs: %s", attempt + 1, time.monotonic() - started, message)
                if _is_bot_check(message) and attempt + 1 < len(attempts):
                    # Bot check is often per video and per player client: wait, then try another client.
                    _sleep(random.uniform(*RETRY_DELAY_RANGE))
                    continue
                raise DownloadError(_friendly_error(message)) from exc
    finally:
        if cookie_path is not None:
            cookie_path.unlink(missing_ok=True)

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
