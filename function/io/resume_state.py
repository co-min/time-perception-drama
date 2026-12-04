"""
resume_state.py
---------------
Read-only inspection of an interrupted session and planning of a manual
resume run. Nothing here writes to disk except save_stimulus_order(); the
caller creates the run-N/ directory only after plan_resume() succeeds.

Run layout (see path_builder.py)
--------------------------------
The session root holds the original run (run 1). Each resumed run writes its
own files into ses-{id}/run-{N}/ with the original trial numbers, so existing
data is never modified or appended to.

Stimulus order validation
-------------------------
"complete" : the session root has stimulus_order.csv (sessions started after
             this feature) and it matches the current order trial for trial.
"partial"  : legacy session without stimulus_order.csv. Only n_trials and the
             already-completed trials can be checked against the current order;
             the trials not yet presented cannot be verified.
Either way every completed trial row must match the current order.
"""

import csv
import json
from pathlib import Path
from typing import Dict, List, Optional

from function.io.path_builder import list_run_dirs
from function.io.session_saver import SESSION_INFO_FILENAME
from function.io.trial_saver import TRIALS_FILENAME

STIMULUS_ORDER_FILENAME = "stimulus_order.csv"
STIMULUS_ORDER_FIELDNAMES = ["trial", "stimulus_id", "video"]


class ResumeError(ValueError):
    """Resume is blocked; the message says why and what to do."""


# ─── Stimulus order file ─────────────────────────────────────────────────────

def save_stimulus_order(stimulus_ids: List[str], out_dir: Path) -> Path:
    """Write the full presentation order (1-based trial numbers) to out_dir."""
    out_path = out_dir / STIMULUS_ORDER_FILENAME
    with open(out_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=STIMULUS_ORDER_FIELDNAMES)
        writer.writeheader()
        for trial, sid in enumerate(stimulus_ids, start=1):
            writer.writerow({"trial": trial, "stimulus_id": sid,
                             "video": sid.rsplit("/", 1)[-1] + ".mp4"})
    return out_path


def load_stimulus_order(path: Path) -> List[str]:
    with open(path, newline="", encoding="utf-8") as f:
        rows = sorted(csv.DictReader(f), key=lambda r: int(r["trial"]))
    return [r["stimulus_id"] for r in rows]


# ─── Reading previous runs ───────────────────────────────────────────────────

def run_output_dirs(session_dir: Path) -> List[Path]:
    """Session root (run 1) followed by run-N/ dirs in numeric order."""
    return [session_dir] + [p for _, p in list_run_dirs(session_dir)]


def row_stimulus_id(row: Dict[str, str]) -> Optional[str]:
    """stimulus_id of a trials.csv row; rebuilt from type/theme/video for legacy rows.

    Very old sessions used 'category' instead of 'theme'. Returns None when the
    row lacks the columns to identify the stimulus.
    """
    if row.get("stimulus_id"):
        return row["stimulus_id"]
    theme = row.get("theme") or row.get("category")
    if row.get("type") and theme and row.get("video"):
        return f"{row['type']}/{theme}/{Path(row['video']).stem}"
    return None


def load_completed_trials(session_dir: Path) -> Dict[int, Dict[str, str]]:
    """{trial: row} over all runs. A row in trials.csv means the trial finished."""
    completed: Dict[int, Dict[str, str]] = {}
    for d in run_output_dirs(session_dir):
        path = d / TRIALS_FILENAME
        if not path.exists():
            continue
        with open(path, newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                trial = int(row["trial"])
                if trial in completed:
                    raise ResumeError(
                        f"Trial {trial} appears in more than one trials.csv under "
                        f"{session_dir}. Inspect the data manually before resuming."
                    )
                completed[trial] = {**row, "_run_dir": str(d)}
    return completed


def load_session_info(session_dir: Path) -> Dict:
    path = session_dir / SESSION_INFO_FILENAME
    if not path.exists():
        raise ResumeError(f"No {SESSION_INFO_FILENAME} in {session_dir}; nothing to resume.")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def original_task_mode(session_info: Dict):
    """(task_mode, source). Sessions recorded before task modes existed were time_only."""
    if session_info.get("task_mode"):
        return session_info["task_mode"], "session_info"
    return "time_only", "inferred_legacy"


def is_anchor_completed(session_dir: Path, completed_trials: Dict[int, Dict]) -> bool:
    """True if any run finished an anchor.

    The anchor frame log is written right after run_anchor() returns; the
    ANCHOR_OFFSET event covers a crash after that point. Any completed trial
    also implies the anchor finished, since it is presented before trial 1.
    """
    if completed_trials:
        return True
    for d in run_output_dirs(session_dir):
        if any((p / "frame_log.csv").exists() for p in d.glob("anchor_*")):
            return True
        event_log = d / "event_log.csv"
        if event_log.exists() and "ANCHOR_OFFSET" in event_log.read_text(encoding="utf-8"):
            return True
    return False


def validate_stimulus_order(session_dir: Path, session_info: Dict, current_ids: List[str],
                            completed_trials: Dict[int, Dict]) -> str:
    """Return "complete" or "partial"; raise ResumeError on any mismatch."""
    n = len(current_ids)
    if session_info.get("n_trials") != n:
        raise ResumeError(
            f"Stimulus set mismatch: session has n_trials={session_info.get('n_trials')}, "
            f"current experiment has {n}. This session cannot be resumed with the "
            f"current stimuli."
        )

    mismatched = []
    for trial, row in sorted(completed_trials.items()):
        expected = current_ids[trial - 1] if 1 <= trial <= n else None
        if row_stimulus_id(row) != expected:
            mismatched.append((trial, row_stimulus_id(row) or row.get("video"), expected))
    if mismatched:
        detail = "; ".join(f"trial {t}: recorded={r!r} expected={e!r}"
                           for t, r, e in mismatched[:5])
        raise ResumeError(
            f"Stimulus order mismatch in {len(mismatched)} completed trial(s): {detail}"
        )

    # Every saved order file must agree, but only the root one (written when the
    # session started) proves the original full order.
    level = "partial"
    for d in run_output_dirs(session_dir):
        path = d / STIMULUS_ORDER_FILENAME
        if not path.exists():
            continue
        if load_stimulus_order(path) != current_ids:
            raise ResumeError(f"Saved stimulus order differs from current order: {path}")
        if d == session_dir:
            level = "complete"
    return level


# ─── Planning ────────────────────────────────────────────────────────────────

def plan_resume(session_dir: Path, current_ids: List[str], *, start_trial: int,
                task_mode: str, confirm_gap: bool = False,
                resume_anchor: bool = False) -> Dict:
    """Validate a resume request against the saved data and return the plan.

    Read-only. Raises ResumeError if the resume must be blocked.
    """
    if not session_dir.is_dir():
        raise ResumeError(f"Session directory does not exist: {session_dir}")

    session_info = load_session_info(session_dir)
    orig_mode, mode_source = original_task_mode(session_info)
    if task_mode != orig_mode:
        raise ResumeError(
            f"Task mode mismatch: session was run as {orig_mode!r} ({mode_source}), "
            f"resume requested {task_mode!r}. Pass --mode {orig_mode}."
        )

    completed = load_completed_trials(session_dir)
    order_validation = validate_stimulus_order(session_dir, session_info, current_ids, completed)

    n = len(current_ids)
    if not 1 <= start_trial <= n:
        raise ResumeError(f"start_trial must be between 1 and {n}, got {start_trial}.")

    last_completed = max(completed, default=0)
    if start_trial <= last_completed:
        raise ResumeError(
            f"Trial {last_completed} is already completed; start_trial {start_trial} "
            f"would repeat completed trials. Use --start-trial {last_completed + 1}."
        )
    if last_completed == n:
        raise ResumeError("All trials are already completed; nothing to resume.")

    skipped = list(range(last_completed + 1, start_trial))
    if skipped and not confirm_gap:
        raise ResumeError(
            f"Last completed trial is {last_completed}, so starting at {start_trial} "
            f"skips trials {skipped}. Re-run with --confirm-gap to skip them "
            f"(they will be recorded as skipped_trials)."
        )

    anchor_completed = is_anchor_completed(session_dir, completed)
    return {
        "start_trial": start_trial,
        "last_completed_trial": last_completed,
        "n_completed_trials": len(completed),
        "skipped_trials": skipped,
        "stimulus_order_validation": order_validation,
        "original_task_mode": orig_mode,
        "original_task_mode_source": mode_source,
        "original_experiment_start_datetime": session_info.get("experiment_start_datetime"),
        "anchor_completed_before_resume": anchor_completed,
        "resume_anchor_setting": resume_anchor,
        "run_anchor": resume_anchor or not anchor_completed,
    }


def is_anchor_due(trial_num: int, *, anchor_enabled: bool, anchor_count: int,
                  max_anchors: int, interval: int, is_resume: bool,
                  first_trial: int) -> bool:
    """Whether to present the anchor before trial_num.

    New session: the original schedule (every `interval` trials from trial 1,
    capped at max_anchors). Resumed run: at most once, before its first trial,
    and only when anchor_enabled; when anchoring was already completed and
    RESUME_ANCHOR is False, anchor_enabled is False and this never fires.
    """
    if not anchor_enabled or anchor_count >= max_anchors:
        return False
    if is_resume:
        return trial_num == first_trial
    return (trial_num - 1) % interval == 0
