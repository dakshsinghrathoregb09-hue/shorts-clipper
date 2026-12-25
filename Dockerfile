# Shorts Clipper: web app in a container (ffmpeg + yt-dlp + faster-whisper).
# Built for Render's free web service: 0.1 CPU, 512 MB RAM.
#
# yt-dlp needs Node.js 22 or newer to solve YouTube's JavaScript challenges.
# Debian's nodejs package is older, so copy the official Node 22 binary.
FROM node:22-bookworm-slim AS nodejs

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    MALLOC_ARENA_MAX=2

# ffmpeg (with libx264 and libass) cuts the clips and burns in captions.
# libstdc++6 lets the Node 22 binary run on this image.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg ca-certificates libstdc++6 \
    && rm -rf /var/lib/apt/lists/*

COPY --from=nodejs /usr/local/bin/node /usr/local/bin/node

# Fail the build if Node is missing or too old for yt-dlp (needs 22.0.0 or newer).
RUN node --version \
    && node -e "const [a,b]=process.versions.node.split('.').map(Number); if (a < 22) { process.exit(1) }"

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
