"""
boundary_saver.py
-----------------
Event-level log of boundary key presses made during video playback
(time_boundary mode only). One row per press, so a trial with several
presses has several rows and a trial with none has no rows. Appended
trial by trial, like trials.csv, so a crash loses at most the current
trial.

Never called in time_only mode, so boundary_events.csv is not created
there. In time_boundary mode the file (header included) is created by
the first call, even when that trial's press list is empty.

Joining to trials.csv
---------------------
(trial, stimulus_id) is the key back to the matching trials.csv row.
boundary_count in trials.csv equals the number of rows here for that
trial.

Timestamp definitions (all seconds)
-----------------------------------
raw_key_time_s        : the key's down-time exactly as reported by the
                        keyboard backend, unconverted. Kept so any
                        derived value can be recomputed later.
video_onset_time_s    : VIDEO_ONSET flip time on the SAME clock as
                        raw_key_time_s. The caller is responsible for
                        putting both on one clock.
experiment_time_s     : the press on the session exp_clock timeline
                        (same axis as event_log.csv global_time).
accumulated_pause_s   : total pause duration within this trial's video
                        that ended before this press.
video_relative_time_s : position in the video content at the press:
                        raw_key_time_s - video_onset_time_s
                                       - accumulated_pause_s
"""

import csv
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

BOUNDARY_EVENTS_FILENAME = "boundary_events.csv"
FIELDNAMES = [
    "trial",
    "stimulus_id",
    "press_index",
    "press_key",
    "raw_key_time_s",
    "video_onset_time_s",
    "experiment_time_s",
    "accumulated_pause_s",
    "video_relative_time_s",
]


def make_boundary_event_row(
    trial: int,
    stimulus_id: str,
    press_index: int,
    press_key: str,
    raw_key_time_s: float,
    video_onset_time_s: float,
    experiment_time_s: float,
    accumulated_pause_s: float = 0.0,
) -> Dict[str, Any]:
    """Build one row; press_index is 1-based within the trial."""
    video_relative = raw_key_time_s - video_onset_time_s - accumulated_pause_s
    return {
        "trial":                 trial,
        "stimulus_id":           stimulus_id,
        "press_index":           press_index,
        "press_key":             press_key,
        "raw_key_time_s":        round(raw_key_time_s, 6),
        "video_onset_time_s":    round(video_onset_time_s, 6),
        "experiment_time_s":     round(experiment_time_s, 6),
        "accumulated_pause_s":   round(accumulated_pause_s, 6),
        "video_relative_time_s": round(video_relative, 6),
    }


def summarize_boundary_presses(
    presses: Optional[List[Dict[str, Any]]],
) -> Tuple[Optional[int], Optional[int]]:
    """Return (boundary_count, boundary_reported) for trials.csv.

    presses is None  -> not measured     -> (None, None)  (empty cells)
    presses == []    -> measured, none   -> (0, 0)
    presses non-empty                    -> (len, 1)
    """
    if presses is None:
        return None, None
    return len(presses), int(len(presses) > 0)


def append_boundary_events(rows: List[Dict], session_dir: Path) -> Path:
    out_path = session_dir / BOUNDARY_EVENTS_FILENAME
    write_header = not out_path.exists()
    with open(out_path, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        writer.writerows(rows)
    return out_path
