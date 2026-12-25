"""Child process that runs Whisper for one job.

When this process exits, the operating system takes back all of its memory.
The parent process stays small, so the app fits in a 512 MB free instance.
Output is JSON Lines on stdout: {"progress": 0.5}, then {"words": [...]} or {"error": "..."}.
"""

from __future__ import annotations

import json
import sys
import types


def _skip_unused_pyav() -> None:
    """Stop faster-whisper from loading PyAV (about 80 MB), which this worker never uses.

    faster-whisper imports PyAV only to decode audio itself. This worker decodes
    audio with ffmpeg and passes numpy samples, so an empty stand-in module is
    enough and saves memory inside the 512 MB container.
    """
    if "av" not in sys.modules:
        sys.modules["av"] = types.ModuleType("av")


def _emit(payload: dict) -> None:
    print(json.dumps(payload), flush=True)


def main() -> int:
    if len(sys.argv) < 3:
        _emit({"error": "failed", "message": "Missing media path."})
        return 2
    media_path, work_dir = sys.argv[1], sys.argv[2]
    _skip_unused_pyav()
    from . import transcribe

    try:
        words = transcribe.transcribe_whisper(
            media_path,
            0.0,
            on_progress=lambda fraction: _emit({"progress": fraction}),
            work_dir=work_dir,
        )
        _emit({"words": [[word.text, word.start, word.end] for word in words]})
        return 0
    except transcribe.NoAudioError as exc:
        _emit({"error": "no_audio", "message": str(exc)})
        return 1
    except Exception as exc:  # report the error to the parent process
        _emit({"error": "failed", "message": str(exc)[:400] or "Whisper failed."})
        return 1
    finally:
        transcribe.unload_model()


if __name__ == "__main__":
    sys.exit(main())
