# Shorts Clipper: web app in a container (ffmpeg + yt-dlp + faster-whisper).
# Built for Render's free web service: 0.1 CPU, 512 MB RAM.
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    MALLOC_ARENA_MAX=2

# ffmpeg (with libx264 and libass) cuts the clips and burns in captions.
# curl and unzip are only needed to install Deno below.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates curl unzip \
    && rm -rf /var/lib/apt/lists/*

# Deno lets yt-dlp solve the JavaScript challenges YouTube sends. yt-dlp enables
# Deno by itself and needs version 2.3 or newer.
RUN curl -fsSL -o /tmp/deno.zip \
        https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip \
    && unzip -o /tmp/deno.zip -d /usr/local/bin \
    && rm /tmp/deno.zip \
    && deno --version

WORKDIR /app

COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt

# Whisper model for videos without captions: "tiny" fits 512 MB RAM.
# Set the build argument WHISPER_MODEL to preload another model (for example "base").
ARG WHISPER_MODEL=tiny
ENV WHISPER_MODEL=${WHISPER_MODEL}
RUN python -c "import os; from faster_whisper import WhisperModel; WhisperModel(os.environ['WHISPER_MODEL'], device='cpu', compute_type='int8', cpu_threads=1)"

# Caption font (Montserrat ExtraBold, open licence). Fetched at build time,
# so the GitHub repository does not need to hold a binary file.
RUN mkdir -p assets/fonts \
    && python -c "import urllib.request; urllib.request.urlretrieve('https://raw.githubusercontent.com/JulietaUla/Montserrat/master/fonts/ttf/Montserrat-ExtraBold.ttf', 'assets/fonts/Montserrat-ExtraBold.ttf')"

COPY app ./app
COPY static ./static

# The app reads APP_PASSWORD and SESSION_SECRET from the environment.
# It listens on $PORT (hosts such as Render set this; the default is 8000).
# One worker process only: the free instance has 512 MB RAM and 0.1 CPU.
EXPOSE 8000
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips=*"]
