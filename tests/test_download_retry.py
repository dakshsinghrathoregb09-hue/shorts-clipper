"""Tests for the YouTube bot-check retry and optional cookies in app/download.py."""

from __future__ import annotations

import base64
import logging
from pathlib import Path

import pytest
import yt_dlp

from app import download

URL = "https://www.youtube.com/watch?v=aqz-KE-bpKQ"
GOOD_INFO = {"duration": 120, "title": "Good", "id": "abc", "formats": []}
BOT_ERROR = "ERROR: [youtube] x: Sign in to confirm you're not a bot. Use --cookies for the authentication."


def _fake_ytdlp(monkeypatch, outcomes):
    """Replace yt_dlp.YoutubeDL. Each outcome is an Exception to raise or None for success."""
    created = []
    outcomes = list(outcomes)

    class FakeYDL:
        def __init__(self, options):
            self.options = options
            self.index = len(created)
            created.append(self)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            outcome = outcomes[self.index] if self.index < len(outcomes) else None
            if outcome is not None:
                raise outcome
            return dict(GOOD_INFO)

        def process_ie_result(self, info_arg, download=False):
            out_dir = Path(self.options["outtmpl"]).parent
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "source.mp4").write_bytes(b"tiny video")
            return dict(info_arg)

    monkeypatch.setattr(download.yt_dlp, "YoutubeDL", FakeYDL)
    return created


def _no_sleep(monkeypatch):
    sleeps = []
    monkeypatch.setattr(download, "_sleep", lambda seconds: sleeps.append(seconds))
    return sleeps


def test_retries_with_different_player_clients_after_bot_check(monkeypatch, tmp_path):
    sleeps = _no_sleep(monkeypatch)
    err = yt_dlp.utils.DownloadError(BOT_ERROR)
    created = _fake_ytdlp(monkeypatch, [err, err, err])

    with pytest.raises(download.DownloadError):
        download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 3
    # First attempt: default client (no extractor_args).
    assert "extractor_args" not in created[0].options
    # Next attempts: different YouTube player clients.
    assert created[1].options["extractor_args"] == {"youtube": {"player_client": ["android"]}}
    assert created[2].options["extractor_args"] == {"youtube": {"player_client": ["ios", "tv"]}}
    # A delay of 2 to 5 seconds between attempts.
    assert len(sleeps) == 2
    assert all(2.0 <= seconds <= 5.0 for seconds in sleeps)
    # A socket timeout is always set.
    assert all(options.options["socket_timeout"] == 30 for options in created)
    # Without cookies, no cookiefile is passed.
    assert all("cookiefile" not in options.options for options in created)


def test_success_on_second_attempt_with_another_client(monkeypatch, tmp_path):
    sleeps = _no_sleep(monkeypatch)
    err = yt_dlp.utils.DownloadError("ERROR: Unable to download webpage: HTTP Error 403: Forbidden")
    created = _fake_ytdlp(monkeypatch, [err, None])

    result = download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 2
    assert created[1].options["extractor_args"] == {"youtube": {"player_client": ["android"]}}
    assert len(sleeps) == 1
    assert result["path"] == tmp_path / "job" / "source.mp4"
    assert result["duration"] == 120.0


def test_429_also_retries(monkeypatch, tmp_path):
    _no_sleep(monkeypatch)
    err = yt_dlp.utils.DownloadError("ERROR: HTTP Error 429: Too Many Requests")
    created = _fake_ytdlp(monkeypatch, [err, None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 2


def test_all_attempts_fail_gives_new_message(monkeypatch, tmp_path):
    _no_sleep(monkeypatch)
    err = yt_dlp.utils.DownloadError(BOT_ERROR)
    created = _fake_ytdlp(monkeypatch, [err, err, err])

    with pytest.raises(download.DownloadError) as excinfo:
        download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 3
    assert str(excinfo.value) == download.BOT_CHECK_MESSAGE
    assert "YouTube blocked the download and asked for a sign-in check" in str(excinfo.value)
    assert "The app tried 3 times" in str(excinfo.value)
    assert "YT_COOKIES_B64" in str(excinfo.value)
    assert "run the app from your own computer" not in str(excinfo.value)


def test_non_bot_error_is_not_retried(monkeypatch, tmp_path):
    sleeps = _no_sleep(monkeypatch)
    err = yt_dlp.utils.DownloadError("ERROR: [youtube] x: Private video. Sign in if you've been granted access")
    created = _fake_ytdlp(monkeypatch, [err, None])

    with pytest.raises(download.DownloadError) as excinfo:
        download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 1
    assert sleeps == []
    assert "private" in str(excinfo.value).lower()


def test_valid_cookies_written_passed_and_deleted(monkeypatch, tmp_path):
    monkeypatch.setenv("YT_COOKIES_B64", base64.b64encode(b"# Netscape HTTP Cookie File\nsecret\tcookie\n").decode())
    seen = {}
    created_ref = []

    class FakeYDL:
        def __init__(self, options):
            self.options = options
            created_ref.append(self)
            cookie_path = Path(options["cookiefile"])
            seen["path"] = cookie_path
            seen["exists_during"] = cookie_path.is_file()
            seen["content"] = cookie_path.read_bytes()

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def extract_info(self, url, download=False):
            return dict(GOOD_INFO)

        def process_ie_result(self, info_arg, download=False):
            out_dir = Path(self.options["outtmpl"]).parent
            (out_dir / "source.mp4").write_bytes(b"tiny video")
            return dict(info_arg)

    monkeypatch.setattr(download.yt_dlp, "YoutubeDL", FakeYDL)
    job_dir = tmp_path / "job"
    download.download_video(URL, job_dir, lambda *a: None)

    assert seen["exists_during"] is True
    assert seen["content"] == b"# Netscape HTTP Cookie File\nsecret\tcookie\n"
    # The cookies file lives inside the job folder and is gone after the download.
    assert seen["path"] == job_dir / "cookies.txt"
    assert not seen["path"].exists()


def test_cookies_file_deleted_when_download_fails(monkeypatch, tmp_path):
    _no_sleep(monkeypatch)
    monkeypatch.setenv("YT_COOKIES_B64", base64.b64encode(b"# Netscape HTTP Cookie File\n").decode())
    created = _fake_ytdlp(monkeypatch, [yt_dlp.utils.DownloadError(BOT_ERROR)] * 3)

    with pytest.raises(download.DownloadError):
        download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 3
    assert all("cookiefile" in item.options for item in created)
    assert not (tmp_path / "job" / "cookies.txt").exists()


def test_cookie_mode_uses_cookie_compatible_clients(monkeypatch, tmp_path):
    sleeps = _no_sleep(monkeypatch)
    monkeypatch.setenv("YT_COOKIES_B64", base64.b64encode(b"# Netscape HTTP Cookie File\n").decode())
    err = yt_dlp.utils.DownloadError("ERROR: [youtube] vHJ2T7Olzx8: The page needs to be reloaded.")
    created = _fake_ytdlp(monkeypatch, [err, err, None])

    result = download.download_video(URL, tmp_path / "job", lambda *a: None)

    # All 3 attempts are made in cookie mode too.
    assert len(created) == 3
    # First attempt: tv_samsung accepts cookies and needs no PO Token.
    assert created[0].options["extractor_args"] == {
        "youtube": {"player_client": ["tv_samsung"]}
    }
    # Second attempt: the other TV players that accept cookies.
    assert created[1].options["extractor_args"] == {
        "youtube": {"player_client": ["tv_downgraded", "tv"]}
    }
    # Third attempt: the web players that support cookies.
    assert created[2].options["extractor_args"] == {
        "youtube": {"player_client": ["web_safari", "web_embedded", "mweb"]}
    }
    # Cookie-incompatible clients (android, ios) are not used when cookies are present.
    for item in created:
        clients = item.options.get("extractor_args", {}).get("youtube", {}).get("player_client", [])
        assert "android" not in clients
        assert "ios" not in clients
    assert len(sleeps) == 2
    assert result["path"] == tmp_path / "job" / "source.mp4"


def test_requested_format_not_available_retries_in_cookie_mode(monkeypatch, tmp_path):
    sleeps = _no_sleep(monkeypatch)
    monkeypatch.setenv("YT_COOKIES_B64", base64.b64encode(b"# Netscape HTTP Cookie File\n").decode())
    err = yt_dlp.utils.DownloadError(
        "ERROR: [youtube] lPjdzOs8Evk: Requested format is not available. Use --list-formats for a list of available formats"
    )
    created = _fake_ytdlp(monkeypatch, [err, err, None])

    result = download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 3
    assert len(sleeps) == 2
    assert result["path"] == tmp_path / "job" / "source.mp4"


def test_no_formats_error_friendly_message_uses_bot_check_text():
    message = download._friendly_error(
        "ERROR: [youtube] lPjdzOs8Evk: Requested format is not available. Use --list-formats for a list of available formats"
    )
    assert message == download.BOT_CHECK_MESSAGE


def test_failed_player_response_is_retried(monkeypatch, tmp_path):
    sleeps = _no_sleep(monkeypatch)
    monkeypatch.setenv("YT_COOKIES_B64", base64.b64encode(b"# Netscape HTTP Cookie File\n").decode())
    err = yt_dlp.utils.DownloadError(
        "ERROR: [youtube] lPjdzOs8Evk: Failed to extract any player response; please report this issue on "
        "https://github.com/yt-dlp/yt-dlp/issues?q="
    )
    created = _fake_ytdlp(monkeypatch, [err, err, None])

    result = download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 3
    assert len(sleeps) == 2
    assert result["path"] == tmp_path / "job" / "source.mp4"


def test_cookie_mode_all_attempts_fail_gives_bot_message(monkeypatch, tmp_path):
    _no_sleep(monkeypatch)
    monkeypatch.setenv("YT_COOKIES_B64", base64.b64encode(b"# Netscape HTTP Cookie File\n").decode())
    err = yt_dlp.utils.DownloadError("ERROR: [youtube] vHJ2T7Olzx8: The page needs to be reloaded.")
    created = _fake_ytdlp(monkeypatch, [err, err, err])

    with pytest.raises(download.DownloadError) as excinfo:
        download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 3
    assert str(excinfo.value) == download.BOT_CHECK_MESSAGE


def test_page_needs_to_be_reloaded_retries_without_cookies(monkeypatch, tmp_path):
    _no_sleep(monkeypatch)
    monkeypatch.delenv("YT_COOKIES_B64", raising=False)
    err = yt_dlp.utils.DownloadError(
        "ERROR: [youtube] vHJ2T7Olzx8: The page needs to be reloaded. Watch on the latest version of YouTube."
    )
    created = _fake_ytdlp(monkeypatch, [err, None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 2
    assert created[1].options["extractor_args"] == {"youtube": {"player_client": ["android"]}}


def test_unplayable_is_retried(monkeypatch, tmp_path):
    _no_sleep(monkeypatch)
    err = yt_dlp.utils.DownloadError("ERROR: [youtube] vHJ2T7Olzx8: UNPLAYABLE: Video unavailable in your country")
    created = _fake_ytdlp(monkeypatch, [err, None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 2


def test_reload_error_friendly_message_uses_bot_check_text():
    message = download._friendly_error("ERROR: [youtube] vHJ2T7Olzx8: The page needs to be reloaded.")
    assert message == download.BOT_CHECK_MESSAGE


def test_js_runtimes_option_is_passed(monkeypatch, tmp_path):
    monkeypatch.setattr(download, "_supports_js_runtimes", lambda: True)
    created = _fake_ytdlp(monkeypatch, [None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    # yt-dlp expects a config dict for each runtime ("node": {} works, None does not).
    assert created[0].options["js_runtimes"] == {"node": {}}


def test_js_runtimes_option_is_omitted_on_old_yt_dlp(monkeypatch, tmp_path):
    monkeypatch.setattr(download, "_supports_js_runtimes", lambda: False)
    created = _fake_ytdlp(monkeypatch, [None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert "js_runtimes" not in created[0].options
    assert created[0].options["socket_timeout"] == 30


def test_js_runtimes_support_detected_in_current_yt_dlp():
    assert download._supports_js_runtimes() is True


@pytest.mark.parametrize("value", ["", "   ", "not base64 at all!!", "abc"])
def test_no_cookies_file_when_env_is_empty_or_invalid(monkeypatch, tmp_path, value):
    monkeypatch.setenv("YT_COOKIES_B64", value)
    created = _fake_ytdlp(monkeypatch, [None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert "cookiefile" not in created[0].options
    assert not (tmp_path / "job" / "cookies.txt").exists()


def test_cookies_file_not_created_when_env_is_unset(monkeypatch, tmp_path):
    monkeypatch.delenv("YT_COOKIES_B64", raising=False)
    created = _fake_ytdlp(monkeypatch, [None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert "cookiefile" not in created[0].options
    assert not (tmp_path / "job" / "cookies.txt").exists()


def test_proxy_url_is_passed_when_yt_proxy_is_set(monkeypatch, tmp_path):
    monkeypatch.delenv("PROXY_HOST", raising=False)
    monkeypatch.setenv("YT_PROXY", "http://user:pass@proxy.example:8080")
    created = _fake_ytdlp(monkeypatch, [None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert created[0].options["proxy"] == "http://user:pass@proxy.example:8080"


def test_proxy_url_is_built_from_parts_and_escaped(monkeypatch, tmp_path):
    monkeypatch.delenv("YT_PROXY", raising=False)
    monkeypatch.setenv("PROXY_HOST", "proxy.example")
    monkeypatch.setenv("PROXY_PORT", "8080")
    monkeypatch.setenv("PROXY_USER", "my user")
    monkeypatch.setenv("PROXY_PASSWORD", "p@ss:word")
    created = _fake_ytdlp(monkeypatch, [None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert created[0].options["proxy"] == "http://my%20user:p%40ss%3Aword@proxy.example:8080"


def test_no_proxy_option_when_env_is_unset(monkeypatch, tmp_path):
    for name in ("YT_PROXY", "PROXY_HOST", "PROXY_PORT", "PROXY_USER", "PROXY_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    created = _fake_ytdlp(monkeypatch, [None])

    download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert "proxy" not in created[0].options


def test_proxy_credentials_are_not_logged(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("YT_PROXY", "http://user:super-secret-proxy-pass@proxy.example:8080")
    created = _fake_ytdlp(monkeypatch, [None])

    with caplog.at_level(logging.DEBUG):
        download.download_video(URL, tmp_path / "job", lambda *a: None)

    assert len(created) == 1
    combined = "\n".join(record.getMessage() for record in caplog.records)
    assert "super-secret-proxy-pass" not in combined


def test_cookie_content_is_not_logged(monkeypatch, tmp_path, caplog):
    secret_cookie = b"# Netscape HTTP Cookie File\n.youtube.com\tTRUE\t/\tTRUE\t0\tSID\tsuper-secret-cookie-value-12345\n"
    monkeypatch.setenv("YT_COOKIES_B64", base64.b64encode(secret_cookie).decode())
    _no_sleep(monkeypatch)
    _fake_ytdlp(monkeypatch, [yt_dlp.utils.DownloadError(BOT_ERROR)] * 3)

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(download.DownloadError) as excinfo:
            download.download_video(URL, tmp_path / "job", lambda *a: None)

    combined = "\n".join(record.getMessage() for record in caplog.records)
    assert "super-secret-cookie-value-12345" not in combined
    assert "secret-cookie-value" not in str(excinfo.value)
