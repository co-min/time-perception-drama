"""
path_builder.py
---------------
Single source of truth for all result-directory paths.

Directory schema
----------------
data/
  sub-{subject_id}/
    ses-{session_id}/
      trials.csv
      session_info.json
      event_log.csv
      neon_event_log.csv
      boundary_events.csv   (time_boundary mode only)
      stimulus_order.csv    (sessions started after the resume feature)
      trial_{n}/
        frame_log.csv
      recall/               (RECALL_ENABLED sessions only; see recall_saver.py)
        sub-{id}_ses-{id}_recall-{nn}.wav
        recall_metadata.csv
        clock_reference.json
      run-{n}/              (resumed runs only, n >= 2; the session root is run 1)
        same files as above, trial numbers kept from the original order
"""

import re
from pathlib import Path
from function.config.settings import DATA_DIR


def get_subject_dir(subject_id: str) -> Path:
    """Return  data/sub-{subject_id}/"""
    return DATA_DIR / f"sub-{subject_id}"


def build_trial_frame_dir(session_dir: Path, trial_i: int) -> Path:
    """Return (but do not create) the frame-log directory for one video trial.

    save_frame_log() creates the directory itself when it writes the CSV.

    Returns
    -------
    Path  e.g. session_dir / "trial_3"
    """
    return session_dir / f"trial_{trial_i}"


def build_anchor_frame_dir(session_dir: Path, anchor_i: int) -> Path:
    """Return (but do not create) the frame-log directory for one anchor occurrence.

    save_frame_log() creates the directory itself when it writes the CSV.

    Returns
    -------
    Path  e.g. session_dir / "anchor_3"
    """
    return session_dir / f"anchor_{anchor_i}"


def build_recall_dir(out_dir: Path) -> Path:
    """Return (but do not create) the recall folder of one run, e.g. out_dir / "recall"."""
    return out_dir / "recall"


RUN_DIR_PATTERN = re.compile(r"^run-(\d+)$")


def build_session_dir(subject_id: str, session_id: str) -> Path:
    """Return (but do not create)  data/sub-{subject_id}/ses-{session_id}/"""
    return DATA_DIR / f"sub-{subject_id}" / f"ses-{session_id}"


def list_run_dirs(session_dir: Path):
    """Return [(run_number, path), ...] for run-N/ subfolders, sorted by number."""
    if not session_dir.is_dir():
        return []
    runs = []
    for p in session_dir.iterdir():
        m = RUN_DIR_PATTERN.match(p.name)
        if m and p.is_dir():
            runs.append((int(m.group(1)), p))
    return sorted(runs)


def create_next_run_dir(session_dir: Path) -> Path:
    """Create and return session_dir / run-{N} with N = highest existing run + 1.

    The session root counts as run 1, so the first resumed run is run-2.
    mkdir(exist_ok=False) guarantees an existing run directory is never reused,
    even if numbering has gaps or another process created one meanwhile.
    """
    highest = max([n for n, _ in list_run_dirs(session_dir)], default=1)
    run_dir = session_dir / f"run-{max(highest, 1) + 1}"
    run_dir.mkdir(exist_ok=False)
    return run_dir


def get_session_dir(subject_id: str, session_id: str) -> Path:
    """Single source of truth for the session save directory.

    Returns (and creates)  data/sub-{subject_id}/ses-{session_id}/
    """
    session_dir = build_session_dir(subject_id, session_id)
    session_dir.mkdir(parents=True, exist_ok=True)
    return session_dir
