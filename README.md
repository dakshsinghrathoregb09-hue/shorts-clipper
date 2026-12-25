# Shorts Clipper

Turns one long YouTube video into 3 to 5 short vertical clips (1080x1920, 15 to 20 seconds each) with captions burned in, ready for YouTube Shorts.

Check the creator's clip rules before you use a clip.

The app is private: one password, one person. No database, no accounts, no payments.

## What it does

1. Log in and paste a YouTube link.
2. **Download**: `yt-dlp` gets the video (up to 720p, MP4) and its captions (manual first, then auto captions). Videos longer than 60 minutes or larger than 300 MB are refused with a clear message.
3. **Transcribe**: if the captions are missing or not usable, Whisper (`faster-whisper`, `tiny` model, int8) runs in a short-lived child process. When it exits, its memory goes back to the system.
4. **Pick highlights**: sentence-like units are scored (hook words, questions, numbers, speech energy, clean start and end). 3 to 5 non-overlapping moments of 15 to 20 seconds are picked, between words.
5. **Render**: `ffmpeg` cuts each clip one at a time with one thread: blurred, zoomed background, sharp video on top, bold white captions burned in.
6. Each clip shows as a preview card with a **Download MP4** button. When the job ends, the source video and temp files are deleted; on failure the whole job folder is deleted.

## Deploy on Render's free plan (iPhone steps)

See [DEPLOY.md](DEPLOY.md). Short version: put the files in a public GitHub repository, then in Render tap **New + → Blueprint**, connect the repository, type `APP_PASSWORD` (Render generates `SESSION_SECRET`), tap **Apply**, and open the `https://shorts-clipper-xxxx.onrender.com` link.

- Free plan: 512 MB RAM, 0.1 CPU, 750 hours a month, no disk, no card. Sleeps after 15 idle minutes.
- Login: `APP_PASSWORD` and `SESSION_SECRET` come from environment variables. Every page, API route and clip file needs the signed session cookie (30 days). If a setting is missing, nobody can log in.
- Nothing is kept on disk between restarts: after a sleep or restart you log in again (the cookie still works) and old jobs show "This job was not found. Start a new one."

### If YouTube asks for a sign-in check

The download step retries up to 3 times, each with a different YouTube player client, and waits 2 to 5 seconds between tries. If all 3 fail, the job shows a message that says so.

To add cookies (optional): export a Netscape `cookies.txt` from a browser signed in to YouTube with an extension such as **Get cookies.txt LOCALLY**, then make one base64 line: `base64 -w0 cookies.txt` (macOS: `base64 -i cookies.txt`; Windows PowerShell: `[Convert]::ToBase64String([IO.File]::ReadAllBytes("cookies.txt"))`). Set it as the `YT_COOKIES_B64` environment variable in Render. The app writes the cookies to a temp file inside the job folder for the download only and deletes it after; it does not log the content. Cookies are a secret: keep them out of the repository.

There is no deploy path without a GitHub repository: the Docker-image path needs a public image built and pushed to a registry, which needs a registry account first. Render's Blueprint reads `render.yaml` from the GitHub repo.

## Run on your computer

1. Install ffmpeg (Windows: `winget install Gyan.FFmpeg`, macOS: `brew install ffmpeg`, Ubuntu: `sudo apt install ffmpeg`).
2. `./setup.sh` (Windows PowerShell: `py -m venv .venv` then `.venv\Scripts\python -m pip install -r requirements.txt`).
3. Set the login settings:
   ```bash
   export APP_PASSWORD='choose-a-long-password'
   export SESSION_SECRET='paste-a-long-random-value'
   ```
   (PowerShell: `$env:APP_PASSWORD = "..."` and `$env:SESSION_SECRET = "..."`.)
4. `./run.sh` (Windows: `.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8000`).
5. Open <http://127.0.0.1:8000>, log in, paste a public YouTube link, press **Make clips**.

Make random values: `python3 -c "import secrets; print(secrets.token_urlsafe(24))"` and `python3 -c "import secrets; print(secrets.token_hex(32))"`.

## Settings (environment variables)

| Variable | Default | What it is |
| --- | --- | --- |
| `APP_PASSWORD` | (needed) | Password for the login page (8+ characters). |
| `SESSION_SECRET` | (needed) | Long random value that signs the login cookie. |
| `WHISPER_MODEL` | `tiny` | Speech-to-text model. `tiny` fits 512 MB RAM; `base` and `small` need more memory. |
| `WHISPER_VAD` | `0` | `1` skips silence with a voice filter, but needs about 35 MB more memory. |
| `WHISPER_THREADS` | `1` | Threads for Whisper. |
| `FFMPEG_THREADS` | `1` | Threads for ffmpeg. |
| `MAX_VIDEO_MINUTES` | `60` | Longest video the app accepts. |
| `MAX_SOURCE_MB` | `300` | Largest source file the app accepts. |
| `COOKIE_SECURE` | `auto` | `auto` marks the cookie secure when the site uses HTTPS. |
| `PORT` | `8000` | Port the app listens on (Render sets this). |
| `CLIPPER_DATA_DIR` | `data/jobs` | Folder for downloads and clips. |
| `FFMPEG_BIN` | `ffmpeg` | Path to ffmpeg if it is not on `PATH`. |
| `YT_COOKIES_B64` | (none) | Optional. Base64 of a Netscape `cookies.txt` from your browser. Lets a signed-in request pass YouTube's sign-in check. Never commit it. |

Changing `APP_PASSWORD` or `SESSION_SECRET` ends every old login.

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
```

The tests use local test media and fake YouTube data (no internet needed), plus ffmpeg.

## Files

```
app/        main.py, auth.py, config.py, jobs.py, download.py, transcribe.py,
            whisper_worker.py, highlights.py, captions.py, render.py, pipeline.py
static/     index.html, login.html, app.js, style.css
assets/     caption font (local run; the Docker build downloads the same font)
tests/      pytest tests
scripts/    check_deploy.py (checks a deployed site)
Dockerfile, .dockerignore, render.yaml   free-plan hosting files
DEPLOY.md   deploy steps for an iPhone
```
