"""Drain the text-to-speech queue.

Each pending job is fetched, read aloud by ``q3-tts`` and transcoded to MP3.
Voice samples are discovered, not hardcoded: any ``.wav`` in the voices
directory is offered as a voice, and ``tts_voice`` in settings picks one.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

from core import settings, tts
from core.conn import PROJECT_ROOT
import extract

VOICES_DIR_SETTING = "tts_voices_dir"
DEFAULT_VOICES_DIR = "data/voices"
DEFAULT_OUTPUT_DIR = "data/tts_audio"
SECONDS_PER_WORD = 3  # generation budget, used to size the subprocess timeout


def _resolve(path_str: str) -> Path:
    path = Path(path_str).expanduser()
    return path if path.is_absolute() else PROJECT_ROOT / path


def voices() -> dict[str, str]:
    """Available voice samples, keyed by display name."""
    directory = _resolve(settings.get(VOICES_DIR_SETTING, DEFAULT_VOICES_DIR))
    if not directory.is_dir():
        return {}
    return {p.stem: str(p) for p in sorted(directory.glob("*.wav"))}


def _selected_voice() -> str | None:
    available = voices()
    if not available:
        return None
    chosen = settings.get("tts_voice", "")
    return available.get(chosen) or next(iter(available.values()))


def _safe_filename(title: str) -> str:
    name = re.sub(r"[^\w\s-]", "", title).strip()
    name = re.sub(r"\s+", "_", name)
    return name[:120] or "untitled"


def _synthesize(text: str, wav_path: str, voice_path: str | None) -> subprocess.CompletedProcess:
    cmd = ["q3-tts", "-o", wav_path, "-v"]
    if voice_path:
        cmd += ["-r", voice_path]
    timeout = max(600, len(text.split()) * SECONDS_PER_WORD)
    return subprocess.run(cmd, input=text, capture_output=True, text=True, timeout=timeout)


def _to_mp3(wav_path: str, mp3_path: str) -> bool:
    result = subprocess.run(
        ["ffmpeg", "-y", "-i", wav_path, "-codec:a", "libmp3lame", "-qscale:a", "2", mp3_path],
        capture_output=True, text=True, timeout=120,
    )
    return result.returncode == 0


def run() -> dict:
    output_dir = _resolve(settings.get("tts_output_dir", DEFAULT_OUTPUT_DIR))
    output_dir.mkdir(parents=True, exist_ok=True)
    voice_path = _selected_voice()

    done = failed = 0
    for job in tts.pending():
        tts.set_status(job.id, tts.PROCESSING)
        try:
            text = extract.text(job.article_link)
            if not text:
                tts.set_status(job.id, tts.FAILED,
                               error_message="Could not extract article text")
                failed += 1
                continue

            stem = f"{_safe_filename(job.article_title)}_{job.id}"
            wav_path = str(output_dir / f"{stem}.wav")
            mp3_path = str(output_dir / f"{stem}.mp3")

            result = _synthesize(text, wav_path, voice_path)
            if result.returncode != 0:
                tts.set_status(job.id, tts.FAILED,
                               error_message=f"q3-tts: {result.stderr[-2000:]}")
                failed += 1
                continue

            if _to_mp3(wav_path, mp3_path):
                # the wav was only an intermediate
                try:
                    os.remove(wav_path)
                except OSError:
                    pass
                tts.set_status(job.id, tts.DONE, output_path=mp3_path)
            else:
                # transcoding is optional; a playable wav still counts as done
                tts.set_status(job.id, tts.DONE, output_path=wav_path)
            done += 1

        except subprocess.TimeoutExpired:
            tts.set_status(job.id, tts.FAILED, error_message="TTS generation timed out")
            failed += 1
        except Exception as e:
            tts.set_status(job.id, tts.FAILED, error_message=str(e)[:500])
            failed += 1

    return {"done": done, "failed": failed}
