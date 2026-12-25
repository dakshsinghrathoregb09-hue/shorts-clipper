"""In-memory job store. No database: jobs live only while the server runs."""

import copy
import threading
import uuid
from datetime import datetime, timezone


class JobStore:
    def __init__(self):
        self._jobs: dict[str, dict] = {}
        self._lock = threading.Lock()

    def create(self, url: str) -> str:
        job_id = uuid.uuid4().hex[:12]
        job = {
            "id": job_id,
            "url": url,
            "status": "queued",  # queued | running | done | error
            "stage": "queued",  # queued | download | transcribe | pick | render | done
            "progress": 0,
            "message": "Waiting to start",
            "error": None,
            "video_title": None,
            "transcript_source": None,
            "clips": [],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        with self._lock:
            self._jobs[job_id] = job
        return job_id

    def get(self, job_id: str) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return copy.deepcopy(job) if job else None

    def update(self, job_id: str, **fields) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job.update(fields)

    def set_clips(self, job_id: str, clips: list[dict]) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                job["clips"] = copy.deepcopy(clips)

    def update_clip(self, job_id: str, clip_id: str, **fields) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            for clip in job["clips"]:
                if clip["id"] == clip_id:
                    clip.update(fields)
                    return
