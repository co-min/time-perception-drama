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

Prior stimulus exposure
-----------------------
For each trial the resumed run is about to present or skip (last completed + 1
.. start_trial), classify what earlier runs already showed of its video:
"full"    : VIDEO_OFFSET in an event log, or the trial's frame_log.csv exists
"partial" : VIDEO_ONSET without VIDEO_OFFSET
"none"    : no VIDEO_ONSET, and every earlier run that could have reached the
            trial left a readable event_log.csv
"unknown" : no VIDEO_ONSET found, but some run that could have reached the trial
            has a missing/unreadable event_log.csv (e.g. hard crash: the event
            log is only written in main.py's finally block)
Absence of evidence is only "none" when the evidence is known to be complete.
A run-N/ dir without session_info.json presented nothing (it is written
before the first instruction screen) and is ignored.

Recall (RECALL_ENABLED sessions)
--------------------------------
The recall mode must match the original session (sessions recorded before
the recall feature count as recall_enabled=False). Per recall, the state
across all runs' recall/ folders is:
"completed"        : a "completed" or "recovered_metadata" metadata row
"metadata_missing" : a finalized WAV no metadata row refers to (crash or
                     write failure between finalizing and the CSV row);
                     treated as done, recovered into the new run's CSV
"skipped"          : an explicit skip row (--pending-recall skip)
"attempted"        : failed/interrupted/aborted rows or .partial.wav only
"not_started"      : nothing
A recall whose block ended before start_trial and that is not completed,
metadata_missing or skipped is pending, and the resume is blocked until
--pending-recall run|skip says what to do with it.
"""

import csv
import json
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from function.io.event_saver import EVENT_LOG_FILENAME
from function.io.frame_saver import FRAME_LOG_FILENAME
from function.io.path_builder import build_recall_dir, build_trial_frame_dir, list_run_dirs
from function.io.recall_saver import (
    STATUS_COMPLETED, STATUS_RECOVERED, STATUS_SKIPPED, load_clock_reference,
    parse_wav_name, read_recall_rows,
)
from function.io.session_saver import SESSION_INFO_FILENAME
from function.io.trial_saver import TRIALS_FILENAME
from function.phases.recall_schedule import recall_blocks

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


# ─── Prior stimulus exposure ─────────────────────────────────────────────────

EXPOSURE_NONE, EXPOSURE_PARTIAL, EXPOSURE_FULL, EXPOSURE_UNKNOWN = (
    "none", "partial", "full", "unknown",
)


def read_video_events(event_log_path: Path) -> Optional[Dict[int, set]]:
    """{trial: {"VIDEO_ONSET", "VIDEO_OFFSET", ...}} or None if the log is unusable."""
    if not event_log_path.exists():
        return None
    try:
        with open(event_log_path, newline="", encoding="utf-8") as f:
            reader = csv.DictReader(f)
            if not {"trial_id", "event"} <= set(reader.fieldnames or ()):
                return None
            events: Dict[int, set] = {}
            for row in reader:
                if row["event"] in ("VIDEO_ONSET", "VIDEO_OFFSET") and row["trial_id"]:
                    events.setdefault(int(float(row["trial_id"])), set()).add(row["event"])
            return events
    except (OSError, ValueError, csv.Error, KeyError, TypeError):
        return None


def run_first_trial(run_dir: Path, session_dir: Path) -> Optional[int]:
    """First trial a run could have presented; None if the run presented nothing."""
    if run_dir == session_dir:
        return 1
    info_path = run_dir / SESSION_INFO_FILENAME
    if not info_path.exists():
        return None
    try:
        with open(info_path, encoding="utf-8") as f:
            return int(json.load(f).get("start_trial", 1))
    except (OSError, ValueError, TypeError):
        return 1  # unreadable: assume it could have reached any trial


def classify_prior_exposure(session_dir: Path, trials: List[int],
                            completed_trials: Dict[int, Dict]) -> Dict[int, Tuple[str, str]]:
    """{trial: (status, evidence)} for each trial in *trials*. Read-only."""
    runs = []
    for d in run_output_dirs(session_dir):
        first = run_first_trial(d, session_dir)
        if first is not None:
            runs.append((d, first, read_video_events(d / EVENT_LOG_FILENAME)))

    result: Dict[int, Tuple[str, str]] = {}
    for t in trials:
        if t in completed_trials:
            result[t] = (EXPOSURE_FULL, f"trials.csv in {completed_trials[t]['_run_dir']}")
            continue
        seen, frame_log_dir, unverifiable = set(), None, []
        for d, first, events in runs:
            if (build_trial_frame_dir(d, t) / FRAME_LOG_FILENAME).exists():
                frame_log_dir = d
            if events is not None:
                seen |= events.get(t, set())
            elif first <= t:
                unverifiable.append(d)
        if "VIDEO_OFFSET" in seen or frame_log_dir is not None:
            src = f"frame log in {frame_log_dir}" if frame_log_dir else "VIDEO_OFFSET in event log"
            result[t] = (EXPOSURE_FULL, src)
        elif "VIDEO_ONSET" in seen:
            result[t] = (EXPOSURE_PARTIAL, "VIDEO_ONSET without VIDEO_OFFSET in event log")
        elif unverifiable:
            result[t] = (EXPOSURE_UNKNOWN, "missing or unreadable event_log.csv in "
                         + ", ".join(str(d) for d in unverifiable))
        else:
            result[t] = (EXPOSURE_NONE, "no VIDEO_ONSET in any run's event log")
    return result


# ─── Planning ────────────────────────────────────────────────────────────────

# ─── Recall state ────────────────────────────────────────────────────────────

RECALL_COMPLETED, RECALL_METADATA_MISSING, RECALL_SKIPPED, RECALL_ATTEMPTED, RECALL_NOT_STARTED = (
    "completed", "metadata_missing", "skipped", "attempted", "not_started",
)
RECALL_DONE_STATES = (RECALL_COMPLETED, RECALL_METADATA_MISSING, RECALL_SKIPPED)


def original_recall_enabled(session_info: Dict):
    """(recall_enabled, source). Sessions recorded before the recall feature had none."""
    if "recall_enabled" in session_info:
        return bool(session_info["recall_enabled"]), "session_info"
    return False, "inferred_legacy"


def run_label(run_dir: Path, session_dir: Path) -> str:
    """"1" for the session root, "N" for run-N/."""
    return "1" if run_dir == session_dir else run_dir.name.split("-")[1]


def scan_recall_state(session_dir: Path) -> Dict[int, Dict]:
    """{recall_id: {"status", "max_attempt", "rows", "orphan_wavs", "partial_files",
    "missing_files"}} over every run's recall/ folder. Read-only.

    Paths are relative to session_dir (posix), as written in audio_file /
    partial_file, so a recovery row in a later run resolves an earlier orphan.
    """
    state: Dict[int, Dict] = {}

    def entry(rid):
        return state.setdefault(rid, {"status": RECALL_NOT_STARTED, "max_attempt": 0,
                                      "rows": [], "orphan_wavs": [], "partial_files": [],
                                      "missing_files": []})

    referenced, wavs = set(), []
    for d in run_output_dirs(session_dir):
        rdir = build_recall_dir(d)
        if not rdir.is_dir():
            continue
        try:
            rows = read_recall_rows(rdir)
        except (OSError, csv.Error) as e:
            raise ResumeError(f"Unreadable recall metadata in {rdir}: {e}")
        for row in rows:
            try:
                rid, attempt = int(row["recall_id"]), int(row.get("attempt") or 0)
            except (KeyError, ValueError):
                raise ResumeError(f"Malformed row in {rdir / 'recall_metadata.csv'}: {row}")
            e = entry(rid)
            e["max_attempt"] = max(e["max_attempt"], attempt)
            e["rows"].append({"status": row.get("recording_status", ""),
                              "attempt": attempt, "run": run_label(d, session_dir),
                              "audio_file": row.get("audio_file", "")})
            for key in ("audio_file", "partial_file"):
                if row.get(key):
                    referenced.add(row[key])
        for wav in sorted(rdir.glob("*.wav")):
            parsed = parse_wav_name(wav.name)
            if parsed:
                wavs.append((wav, parsed))

    for wav, (rid, attempt, is_partial) in wavs:
        e = entry(rid)
        e["max_attempt"] = max(e["max_attempt"], attempt)
        rel = wav.relative_to(session_dir).as_posix()
        if is_partial:
            e["partial_files"].append(rel)
        elif rel not in referenced:
            e["orphan_wavs"].append(rel)

    for rid, e in state.items():
        statuses = {r["status"] for r in e["rows"]}
        for r in e["rows"]:
            if r["status"] in (STATUS_COMPLETED, STATUS_RECOVERED) and r["audio_file"] \
                    and not (session_dir / r["audio_file"]).exists():
                e["missing_files"].append(r["audio_file"])
        if statuses & {STATUS_COMPLETED, STATUS_RECOVERED}:
            e["status"] = RECALL_COMPLETED
        elif e["orphan_wavs"]:
            e["status"] = RECALL_METADATA_MISSING
        elif STATUS_SKIPPED in statuses:
            e["status"] = RECALL_SKIPPED
        elif e["rows"] or e["partial_files"]:
            e["status"] = RECALL_ATTEMPTED
    return state


def next_recall_attempt(session_dir: Path, recall_id: int) -> int:
    """1 + the highest attempt number used for this recall in any run."""
    return scan_recall_state(session_dir).get(recall_id, {}).get("max_attempt", 0) + 1


def check_recall_mode(session_info: Dict, recall_enabled: bool) -> str:
    """Block a resume whose RECALL_ENABLED differs from the original session's."""
    orig, source = original_recall_enabled(session_info)
    if recall_enabled != orig:
        raise ResumeError(
            f"Recall mode mismatch: session was run with RECALL_ENABLED={orig} ({source}), "
            f"settings.py now has RECALL_ENABLED={recall_enabled}. Set RECALL_ENABLED = "
            f"{orig} in function/config/settings.py to resume this session."
        )
    return source


def plan_recall_resume(session_dir: Path, session_info: Dict, *, n_trials: int,
                       break_interval: int, start_trial: int, recall_enabled: bool,
                       pending_recall: Optional[str]) -> Dict:
    source = check_recall_mode(session_info, recall_enabled)
    # no "recall_enabled" key: main.py writes that to session_info.json itself
    plan = {"original_recall_enabled_source": source}
    if not recall_enabled:
        if pending_recall:
            raise ResumeError("--pending-recall is only valid for sessions recorded "
                              "with RECALL_ENABLED = True.")
        return plan

    orig_interval = session_info.get("break_interval", break_interval)
    if orig_interval != break_interval:
        raise ResumeError(
            f"BREAK_INTERVAL mismatch: session used {orig_interval}, settings.py has "
            f"{break_interval}. Recall blocks would no longer line up."
        )

    state = scan_recall_state(session_dir)
    pending = [
        b.recall_id for b in recall_blocks(n_trials, break_interval)
        if b.last_trial < start_trial
        and state.get(b.recall_id, {}).get("status", RECALL_NOT_STARTED) not in RECALL_DONE_STATES
    ]
    if pending and pending_recall is None:
        detail = ", ".join(
            f"recall {r} ({state.get(r, {}).get('status', RECALL_NOT_STARTED)})" for r in pending
        )
        raise ResumeError(
            f"Pending recall session(s) before trial {start_trial}: {detail}. Decide with "
            f"--pending-recall run (record it now, marked as delayed) or "
            f"--pending-recall skip (document it as skipped)."
        )
    plan.update({
        "pending_recalls": pending,
        "pending_recall_action": pending_recall if pending else None,
        "recall_status_before_resume": {str(r): e["status"] for r, e in sorted(state.items())},
        "recall_metadata_missing": {str(r): e["orphan_wavs"] for r, e in sorted(state.items())
                                    if e["orphan_wavs"]},
        "recall_partial_files": {str(r): e["partial_files"] for r, e in sorted(state.items())
                                 if e["partial_files"]},
        "recall_missing_files": {str(r): e["missing_files"] for r, e in sorted(state.items())
                                 if e["missing_files"]},
    })
    return plan


# ─── Cross-run timing (recall retention) ─────────────────────────────────────

def _event_times(event_log_path: Path):
    try:
        with open(event_log_path, newline="", encoding="utf-8") as f:
            return [(row.get("trial_id"), row.get("event"), float(row["global_time"]))
                    for row in csv.DictReader(f) if row.get("global_time")]
    except (OSError, ValueError, csv.Error, KeyError):
        return []


def load_video_offsets_unix(session_dir: Path, exclude_dir: Optional[Path] = None
                            ) -> Dict[int, float]:
    """{trial: latest VIDEO_OFFSET wall-clock time} from earlier runs' event logs.

    Only runs with recall/clock_reference.json can be converted (every run of
    a recall-enabled session writes one when its experiment clock starts).
    """
    offsets: Dict[int, float] = {}
    for d in run_output_dirs(session_dir):
        ref = load_clock_reference(build_recall_dir(d)) if d != exclude_dir else None
        if not ref:
            continue
        for trial_id, event, t in _event_times(d / EVENT_LOG_FILENAME):
            if event == "VIDEO_OFFSET" and trial_id:
                trial = int(float(trial_id))
                offsets[trial] = max(offsets.get(trial, 0.0), ref["exp_clock_zero_unix"] + t)
    return offsets


def last_activity_unix(session_dir: Path, exclude_dir: Optional[Path] = None) -> Optional[float]:
    """Wall-clock time of the last logged event in any earlier run, or None."""
    latest = None
    for d in run_output_dirs(session_dir):
        if d == exclude_dir:
            continue
        rdir = build_recall_dir(d)
        ref = load_clock_reference(rdir)
        times = []
        if ref:
            times += [ref["exp_clock_zero_unix"] + t
                      for _, _, t in _event_times(d / EVENT_LOG_FILENAME)]
        for row in read_recall_rows(rdir) if rdir.is_dir() else []:
            for key in ("recall_screen_offset_unix", "audio_capture_end_unix"):
                try:
                    times.append(float(row[key]))
                except (KeyError, ValueError, TypeError):
                    pass
        if times:
            latest = max(times) if latest is None else max(latest, max(times))
    return latest


# ─── Planning ────────────────────────────────────────────────────────────────

def plan_resume(session_dir: Path, current_ids: List[str], *, start_trial: int,
                task_mode: str, confirm_gap: bool = False,
                resume_anchor: bool = False, recall_enabled: Optional[bool] = None,
                pending_recall: Optional[str] = None, break_interval: int = 10) -> Dict:
    """Validate a resume request against the saved data and return the plan.

    Read-only. Raises ResumeError if the resume must be blocked.
    recall_enabled=None skips the recall checks (callers that predate recall).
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
    if recall_enabled is not None:
        check_recall_mode(session_info, recall_enabled)

    completed = load_completed_trials(session_dir)
    order_validation = validate_stimulus_order(session_dir, session_info, current_ids, completed)

    n = len(current_ids)
    # start_trial n+1 = no trials left; only valid to resolve a pending final recall
    recall_only = bool(recall_enabled) and start_trial == n + 1
    if not 1 <= start_trial <= n and not recall_only:
        raise ResumeError(f"start_trial must be between 1 and {n}, got {start_trial}.")

    last_completed = max(completed, default=0)
    if start_trial <= last_completed:
        raise ResumeError(
            f"Trial {last_completed} is already completed; start_trial {start_trial} "
            f"would repeat completed trials. Use --start-trial {last_completed + 1}."
        )
    if last_completed == n and not recall_only:
        hint = (f" If the final recall is unfinished, use --start-trial {n + 1}."
                if recall_enabled else "")
        raise ResumeError(f"All trials are already completed; nothing to resume.{hint}")

    skipped = list(range(last_completed + 1, start_trial))
    if skipped and not confirm_gap:
        raise ResumeError(
            f"Last completed trial is {last_completed}, so starting at {start_trial} "
            f"skips trials {skipped}. Re-run with --confirm-gap to skip them "
            f"(they will be recorded as skipped_trials)."
        )

    anchor_completed = is_anchor_completed(session_dir, completed)
    exposure = classify_prior_exposure(
        session_dir, skipped + ([start_trial] if start_trial <= n else []), completed)
    recall_plan = {} if recall_enabled is None else plan_recall_resume(
        session_dir, session_info, n_trials=n, break_interval=break_interval,
        start_trial=start_trial, recall_enabled=recall_enabled, pending_recall=pending_recall,
    )
    if recall_only and not recall_plan.get("pending_recalls"):
        raise ResumeError("All trials and recalls are already completed; nothing to resume.")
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
        # str keys: written as-is to session_info.json
        "prior_exposure": {str(t): s for t, (s, _) in exposure.items()},
        "prior_exposure_evidence": {str(t): e for t, (_, e) in exposure.items()},
        **recall_plan,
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
