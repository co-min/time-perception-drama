"""
trial_saver.py
--------------
Writes one completed video trial to trials.csv immediately, appending
row by row rather than waiting until the end of the experiment.

New columns are appended after the original six so existing analysis
scripts (which select columns by name) keep working unchanged.

boundary_count / boundary_reported
-----------------------------------
None is written as an empty cell (read back as NaN by pandas) and means
"not measured" — always the case in time_only mode. 0 means "measured,
no press". See boundary_saver.summarize_boundary_presses.
"""

import csv
from pathlib import Path
from typing import Dict

TRIALS_FILENAME = "trials.csv"
FIELDNAMES = [
    "trial", "video", "type", "theme", "response", "rt",
    "stimulus_id", "task_mode", "boundary_count", "boundary_reported",
]


def append_trial_row(row: Dict, session_dir: Path) -> Path:
    out_path = session_dir / TRIALS_FILENAME
    write_header = not out_path.exists()
    with open(out_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        writer.writerow(row)
    return out_path
