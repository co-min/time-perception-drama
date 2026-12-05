"""
recall_saver.py
---------------
File naming, finalization and metadata for recall recordings.

Layout (inside each run's output dir, see path_builder.build_recall_dir)
------------------------------------------------------------------------
recall/
  sub-{sub}_ses-{ses}_recall-01.wav                 finalized, attempt 1
  sub-{sub}_ses-{ses}_recall-01_attempt-02.wav      finalized, later attempt
  sub-{sub}_ses-{ses}_recall-01_attempt-01.partial.wav
                                                    being recorded, or left by a
                                                    failed/interrupted attempt
  sub-{sub}_ses-{ses}_recall-01.wav.metadata.json   only if the CSV row could
                                                    not be written (fallback)
  recall_metadata.csv                               one row per attempt / skip
  clock_reference.json                              exp clock <-> wall clock

Attempt numbers are unique per recall across all runs of a session (the
caller scans earlier runs, resume_state.next_recall_attempt), so retries
never reuse a filename. Every write refuses to replace an existing file.

Save order for a successful attempt
-----------------------------------
1. the recorder closes <..>.partial.wav
2. finalize_wav(): rename partial -> final name (no overwrite)
3. append_recall_row(); if that fails, write_metadata_fallback()
A final WAV without a CSV row is therefore detectable on resume
("metadata_missing") and is never re-recorded or overwritten.
"""

import csv
import json
import os
import re
import time
from pathlib import Path
from typing import Dict, Optional, Tuple

RECALL_METADATA_FILENAME = "recall_metadata.csv"
CLOCK_REFERENCE_FILENAME = "clock_reference.json"
METADATA_FALLBACK_SUFFIX = ".metadata.json"

# recording_status
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_INTERRUPTED = "interrupted"
STATUS_ABORTED = "aborted_before_recording"
STATUS_SKIPPED = "skipped"
STATUS_RECOVERED = "recovered_metadata"
RESOLVED_STATUSES = (STATUS_COMPLETED, STATUS_RECOVERED, STATUS_SKIPPED)

FIELDNAMES = [
    # identity
    "subject_id", "session_id", "run_id", "recall_id", "attempt",
    "recording_status", "termination_reason",
    # block / stimulus association (original trial numbering)
    "associated_trials", "block_first_trial", "block_last_trial",
    "completed_trials_in_block", "associated_stimulus_ids", "associated_trial_runs",
    # interruption / retention
    "is_delayed_recall", "is_resumed_block", "interruption_duration_s",
    "trials_presented_this_run", "video_offsets_unix", "retention_intervals_s",
    # screen times: experiment clock (global_time, resets per run) + flip clock
    "recall_screen_onset", "recall_screen_onset_flip", "recall_screen_offset",
    "recording_screen_onset", "recording_screen_onset_flip", "recording_screen_offset",
    # recording commands / estimated audio capture, experiment clock
    "recording_cmd_start", "recording_cmd_stop",
    "audio_capture_start", "audio_capture_end", "timestamp_method",
    # the same on the wall clock (comparable across runs)
    "recall_screen_onset_unix", "recall_screen_offset_unix",
    "recording_screen_onset_unix", "recording_screen_offset_unix",
    "audio_capture_start_unix", "audio_capture_end_unix",
    "wall_clock_start", "wall_clock_end",
    # audio
    "recording_duration_s", "host_elapsed_s", "n_samples", "sample_rate",
    "n_channels", "audio_format", "audio_subtype",
    "device_index", "device_name", "host_api", "input_latency_s",
    "n_overflows", "n_callbacks", "header_auto_update",
    "n_ignored_stop_presses", "hardware_triggers_enabled",
    "audio_file", "partial_file", "error_message", "notes",
]

_WAV_NAME = re.compile(
    r"^sub-(?P<sub>.+?)_ses-(?P<ses>.+?)_recall-(?P<rid>\d+)"
    r"(?:_attempt-(?P<att>\d+))?(?P<partial>\.partial)?\.wav$"
)


class RecallSaveError(OSError):
    """A recall file could not be written without risking data loss."""


def recall_stem(subject_id: str, session_id: str, recall_id: int) -> str:
    return f"sub-{subject_id}_ses-{session_id}_recall-{recall_id:02d}"


def final_wav_name(stem: str, attempt: int) -> str:
    return f"{stem}.wav" if attempt == 1 else f"{stem}_attempt-{attempt:02d}.wav"


def partial_wav_name(stem: str, attempt: int) -> str:
    return f"{stem}_attempt-{attempt:02d}.partial.wav"


def parse_wav_name(name: str) -> Optional[Tuple[int, int, bool]]:
    """(recall_id, attempt, is_partial) for a recall WAV filename, else None."""
    m = _WAV_NAME.match(name)
    if not m:
        return None
    is_partial = bool(m.group("partial"))
    attempt = int(m.group("att")) if m.group("att") else 1
    if is_partial and not m.group("att"):
        return None
    return int(m.group("rid")), attempt, is_partial


def _rename_no_overwrite(src: Path, dst: Path) -> None:
    if os.name == "nt":
        os.rename(src, dst)  # raises FileExistsError if dst exists
    else:
        os.link(src, dst)    # raises FileExistsError if dst exists
        os.unlink(src)


def finalize_wav(partial: Path, final: Path, retries: int = 5, delay_s: float = 0.2) -> Path:
    """Rename the closed partial WAV to its final name; never overwrites.

    Retries transient PermissionError (antivirus / OneDrive sync briefly
    holding the file). The partial file is left in place on failure.
    """
    if final.exists():
        raise RecallSaveError(f"Refusing to overwrite existing recording: {final}")
    for i in range(retries):
        try:
            _rename_no_overwrite(partial, final)
            return final
        except FileExistsError as e:
            raise RecallSaveError(f"Refusing to overwrite existing recording: {final}") from e
        except PermissionError as e:
            if i == retries - 1:
                raise RecallSaveError(f"Cannot finalize {partial.name}: {e}") from e
            time.sleep(delay_s)
    return final


def _cell(v):
    if isinstance(v, float):
        return round(v, 6)
    if isinstance(v, bool):
        return v
    return "" if v is None else v


def append_recall_row(row: Dict, recall_dir: Path) -> Path:
    recall_dir.mkdir(parents=True, exist_ok=True)
    out_path = recall_dir / RECALL_METADATA_FILENAME
    write_header = not out_path.exists()
    with open(out_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        writer.writerow({k: _cell(row.get(k)) for k in FIELDNAMES})
        f.flush()
        os.fsync(f.fileno())
    return out_path


def write_metadata_fallback(row: Dict, wav_path: Path) -> Path:
    """Sidecar JSON next to a WAV whose CSV row could not be written."""
    out = wav_path.with_name(wav_path.name + METADATA_FALLBACK_SUFFIX)
    with open(out, "x", encoding="utf-8") as f:
        json.dump({k: row.get(k) for k in FIELDNAMES}, f, ensure_ascii=False, indent=2)
    return out


def save_attempt_row(row: Dict, recall_dir: Path, wav_path: Optional[Path] = None,
                     retries: int = 3) -> str:
    """Append the row (with retries); fall back to a sidecar JSON for a final WAV.

    Returns "csv" or "fallback_json". Raises RecallSaveError if neither worked.
    """
    last = None
    for i in range(retries):
        try:
            append_recall_row(row, recall_dir)
            return "csv"
        except OSError as e:
            last = e
            time.sleep(0.2 * (i + 1))
    if wav_path is not None:
        try:
            write_metadata_fallback(row, wav_path)
            return "fallback_json"
        except OSError as e:
            last = e
    raise RecallSaveError(f"Could not save recall metadata to {recall_dir}: {last}")


def read_recall_rows(recall_dir: Path):
    path = recall_dir / RECALL_METADATA_FILENAME
    if not path.exists():
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def save_clock_reference(recall_dir: Path, **fields) -> Path:
    recall_dir.mkdir(parents=True, exist_ok=True)
    out = recall_dir / CLOCK_REFERENCE_FILENAME
    with open(out, "x", encoding="utf-8") as f:
        json.dump(fields, f, ensure_ascii=False, indent=2)
    return out


def load_clock_reference(recall_dir: Path) -> Optional[Dict]:
    path = recall_dir / CLOCK_REFERENCE_FILENAME
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return None
