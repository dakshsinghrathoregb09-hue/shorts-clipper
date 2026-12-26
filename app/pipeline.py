"""Run one clipping job from start to finish and report progress."""

from __future__ import annotations

import logging
import shutil
import traceback
from pathlib import Path

from . import captions, config, download, highlights, render, transcribe
from .jobs import JobStore

log = logging.getLogger("shorts")

# Overall progress share for each stage: (start percent, size percent).
STAGE_SPAN = {
    "download": (0, 22),
    "transcribe": (22, 22),
    "pick": (44, 6),
    "render": (50, 50),
}


def _stage(store: JobStore, job_id: str, stage: str, fraction: float, message: str) -> None:
    start, size = STAGE_SPAN[stage]
    fraction = max(0.0, min(1.0, fraction))
    progress = int(start + size * fraction)
    store.update(job_id, stage=stage, progress=min(progress, 99), message=message)


def _render_progress(store: JobStore, job_id: str, clip_index: int, clip_count: int, fraction: float, message: str) -> None:
    start, size = STAGE_SPAN["render"]
    overall = (clip_index + max(0.0, min(1.0, fraction))) / max(1, clip_count)
    store.update(job_id, stage="render", progress=min(int(start + size * overall), 99), message=message)


def _folder_bytes(folder: Path) -> int:
    total = 0
    if not folder.exists():
        return 0
    for path in folder.rglob("*"):
        try:
            if path.is_file():
                total += path.stat().st_size
        except OSError:
            continue
    return total


def _check_folder_size(job_dir: Path) -> None:
    """Stop the job if its temporary files grow past the free-plan limit."""
    if _folder_bytes(job_dir) > config.MAX_JOB_FOLDER_BYTES:
        raise ValueError(config.folder_too_big_message())


def _cleanup_temp_files(job_dir: Path) -> None:
    """Delete the source video, subtitles and other temp files. Keep only the rendered clips."""
    if not job_dir.exists():
        return
    for path in sorted(job_dir.rglob("*"), reverse=True):
        try:
            if path.is_file():
                is_clip = path.suffix.lower() == ".mp4" and path.parent.name.startswith("clip")
                if not is_clip:
                    path.unlink(missing_ok=True)
            elif path.is_dir():
                path.rmdir()  # only removes the folder when it is empty
        except OSError:
            continue


def _get_transcript(info: dict, media_path: Path, duration: float, store: JobStore, job_id: str):
    _stage(store, job_id, "transcribe", 0.02, "Checking for captions...")
    words = None
    label = None
    try:
        words, label = transcribe.get_caption_words(info)
    except Exception as exc:  # caption download can fail; Whisper is the fallback
        log.warning("Caption fetch failed: %s", exc)

    if words and transcribe.is_usable(words, duration):
        _stage(store, job_id, "transcribe", 1.0, f"Using {label}")
        return words, label

    model_name = config.WHISPER_MODEL
    _stage(
        store, job_id, "transcribe", 0.05,
        f"No usable captions. Loading Whisper ({model_name}). This can take a while on the free plan...",
    )

    def on_whisper_progress(fraction: float) -> None:
        _stage(
            store, job_id, "transcribe", 0.05 + 0.95 * fraction,
            f"Transcribing speech with Whisper ({model_name})... {int(fraction * 100)}%",
        )

    try:
        # The worker runs in a child process, so its memory goes back to the system when it exits.
        words = transcribe.transcribe_whisper_worker(
            media_path, duration, on_whisper_progress, work_dir=media_path.parent
        )
    except transcribe.NoAudioError as exc:
        raise ValueError("This video has no audio track, so no captions can be made.") from exc
    except Exception as exc:
        raise RuntimeError(
            "Whisper could not transcribe this video. Check your internet connection "
            "(the model downloads once) and try again. Details: " + str(exc)[:300]
        ) from exc

    if not words:
        raise ValueError("No speech was found in this video, so no captions can be made.")
    _stage(store, job_id, "transcribe", 1.0, "Transcription finished")
    return words, transcribe._whisper_label()


def run_job(store: JobStore, job_id: str, url: str) -> None:
    """Background entry point for one job. Never raises: errors go into the job."""
    job_dir = config.DATA_DIR / job_id
    try:
        missing = config.missing_tools()
        if missing:
            raise RuntimeError(f"{', '.join(missing)} was not found. Install it, then restart the app.")

        job_dir.mkdir(parents=True, exist_ok=True)
        store.update(job_id, status="running", stage="download", message="Downloading video...")

        # 1. Download ---------------------------------------------------------
        _stage(store, job_id, "download", 0.0, "Downloading video...")
        source = download.download_video(
            url,
            job_dir,
            lambda fraction, message: _stage(store, job_id, "download", fraction, message),
        )
        duration = source["duration"]
        media_path: Path = source["path"]
        store.update(job_id, video_title=source["title"])
        # The downloader checks these too; check again here so every path is safe.
        if duration > config.MAX_VIDEO_SECONDS:
            raise ValueError(config.too_long_message())
        if media_path.exists() and media_path.stat().st_size > config.MAX_SOURCE_BYTES:
            raise ValueError(config.too_big_message())
        _check_folder_size(job_dir)
        _stage(store, job_id, "download", 1.0, "Video downloaded")
        log.info("Job %s: download done (%s, %.0fs)", job_id, media_path.name, duration)

        # 2. Transcribe -------------------------------------------------------
        words, label = _get_transcript(source["info"], media_path, duration, store, job_id)
        store.update(job_id, transcript_source=label)
        _check_folder_size(job_dir)
        log.info("Job %s: transcript ready from %s (%d words)", job_id, label, len(words))

        # 3. Pick highlights --------------------------------------------------
        _stage(store, job_id, "pick", 0.2, "Finding the best moments...")
        picked = highlights.pick_highlights(words, duration)
        if not picked:
            raise ValueError(
                "No 15-second highlights were found. The video may be too short or have too little speech."
            )

        clips: list[dict] = []
        for number, moment in enumerate(picked, 1):
            clip_words = words[moment.first_idx : moment.last_idx + 1]
            chunks = captions.build_chunks(clip_words, moment.start, moment.end)
            first_line = chunks[0]["text"] if chunks else moment.text[:60]
            clips.append(
                {
                    "id": f"clip{number}",
                    "index": number,
                    "start": moment.start,
                    "end": moment.end,
                    "duration": round(moment.end - moment.start, 2),
                    "first_line": first_line,
                    "score": moment.score,
                    "status": "queued",
                    "error": None,
                    "video_url": f"/api/jobs/{job_id}/clips/clip{number}/video",
                    "download_url": f"/api/jobs/{job_id}/clips/clip{number}/download",
                }
            )
        store.set_clips(job_id, clips)
        _stage(store, job_id, "pick", 1.0, f"Found {len(clips)} highlights")
        log.info("Job %s: %d highlights found", job_id, len(clips))

        # 4. Render -----------------------------------------------------------
        # Clips are rendered one at a time (not in parallel), so the 0.1 CPU
        # free instance stays responsive and ffmpeg stays inside 512 MB RAM.
        clip_count = len(clips)
        for position, (moment, clip) in enumerate(zip(picked, clips)):
            base_message = f"Rendering clip {clip['index']} of {clip_count}..."
            _render_progress(store, job_id, position, clip_count, 0.0, base_message)
            store.update_clip(job_id, clip["id"], status="rendering")
            clip_words = words[moment.first_idx : moment.last_idx + 1]
            out_path = job_dir / clip["id"] / f"short_{clip['index']:02d}.mp4"
            try:
                render.render_clip(
                    media_path,
                    moment.start,
                    clip["duration"],
                    clip_words,
                    out_path,
                    lambda fraction, pos=position: _render_progress(
                        store, job_id, pos, clip_count, fraction,
                        f"Rendering clip {pos + 1} of {clip_count}... {int(fraction * 100)}%",
                    ),
                )
            except render.RenderError as exc:
                store.update_clip(job_id, clip["id"], status="error", error=str(exc))
                raise RuntimeError(f"Clip {clip['index']} could not be rendered. {str(exc)[:300]}") from exc
            store.update_clip(job_id, clip["id"], status="done")
            _check_folder_size(job_dir)
            _render_progress(store, job_id, position + 1, clip_count, 0.0, f"Clip {clip['index']} of {clip_count} is ready")

        # 5. Clean up ---------------------------------------------------------
        # Keep only the finished clips; delete the source video and temp files.
        _cleanup_temp_files(job_dir)

        store.update(
            job_id,
            status="done",
            stage="done",
            progress=100,
            message=f"{clip_count} clips are ready to download",
            transcript_source=label,
        )
        log.info("Job %s: %d clips ready", job_id, clip_count)

    except Exception as exc:
        log.error("Job %s failed: %s\n%s", job_id, exc, traceback.format_exc())
        message = str(exc) or "Something went wrong."
        # Free the files of a failed job. Keep the job record so the page can show the error.
        shutil.rmtree(job_dir, ignore_errors=True)
        store.update(job_id, status="error", error=message, message="Could not finish this video.", clips=[])
    finally:
        transcribe.unload_model()
