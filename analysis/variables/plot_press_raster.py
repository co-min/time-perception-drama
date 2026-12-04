# python analysis/variables/plot_press_raster.py --sub 1202
# python analysis/variables/plot_press_raster.py --sub 1202 --window 3

# 0. Import
# 1. load data - trials.csv, boundary_events.csv, event_log.csv, boundary metadata (json)
# 2. boundary matching (type2)
# 3. press timestamp validation
# 4. press classification (type2) - hit / additional / early FA / late FA (hit window = [boundary, boundary + W])
# 5. trial-level summary
# 6. plots - type2 boundary-aligned raster, type1 video-aligned raster
# 7. main


## Step 1. Import Libraries
import argparse
import json
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib.pyplot as plt
from matplotlib.lines import Line2D
from matplotlib.patches import Patch, Rectangle
from matplotlib.transforms import blended_transform_factory

CURRENT_FILE = Path(__file__)
ANALYSIS_ROOT = CURRENT_FILE.parent.parent

# Duration parsing is shared with the psychometric analysis so both read durations identically
sys.path.insert(0, str(ANALYSIS_ROOT / "psychometric"))
from plot_wichmann_single import DATA_ROOT, OUTFILE_ROOT, extract_duration  # noqa: E402

BOUNDARY_PATH = ANALYSIS_ROOT / "type2_narrative_boundaries.json"

DEFAULT_WINDOW = 3.0  # hit window W (s): hit = press in [boundary, boundary + W]
EDGE_TOLERANCE = 1e-9  # keeps 0 and W inside the window despite float rounding
TIMESTAMP_TOLERANCE = 0.001  # stored video_relative_time_s must match its recomputation within 1 ms
PLAYBACK_END_TOLERANCE = 0.05  # a press may be read up to a few frames after the last flip
DURATION_MATCH_TOLERANCE = 0.1  # filename duration vs metadata total duration (s)

# Press categories
HIT = "hit"
ADDITIONAL = "additional"  # later presses inside the hit window of a trial that already has a hit
EARLY_FA = "early_fa"
LATE_FA = "late_fa"
TYPE1_PRESS = "type1_press"  # no boundary exists; not a detection response

# Trial detection status (type2)
DETECTED = "hit"
MISS_OUTSIDE = "miss_press_outside_window"
MISS_NO_PRESS = "miss_no_press"

BOUNDARY_GROUPS = {
    "space_wildlife": "Space / wildlife (frame metadata)",
    "history": "History (nominal 0.1 s boundaries)",
}

# Validated categorical palette (CVD-safe across all pairs); early/late FA share a hue and differ by marker
PRESS_STYLES = {
    HIT: {"marker": "o", "color": "#2a78d6", "label": "Hit (first press in window)"},
    ADDITIONAL: {"marker": "D", "color": "#1baf7a", "label": "Additional press in window"},
    EARLY_FA: {"marker": "<", "color": "#eb6834", "label": "Early false alarm (before boundary)"},
    LATE_FA: {"marker": ">", "color": "#eb6834", "label": "Late false alarm (after window)"},
    TYPE1_PRESS: {"marker": "s", "color": "#6b7280", "label": "Key press (type 1, no boundary)"},
}
NEUTRAL_DARK = "#374151"
NEUTRAL_MID = "#9ca3af"
TRACK_COLOR = "#d1d5db"
WINDOW_COLOR = "#2a78d6"


## Step 2. Load Data
def load_trials(subject_id, data_root=DATA_ROOT):
    trials = pd.read_csv(data_root / f"sub-{subject_id}" / "ses-1" / "trials.csv")
    trials["duration_s"] = trials["video"].apply(extract_duration)
    trials["boundary_group"] = np.where(trials["theme"] == "history", "history", "space_wildlife")
    trials.loc[trials["type"] != "type2", "boundary_group"] = None
    return trials


def load_presses(subject_id, data_root=DATA_ROOT):
    path = data_root / f"sub-{subject_id}" / "ses-1" / "boundary_events.csv"
    columns = ["trial", "stimulus_id", "press_index", "raw_key_time_s", "video_onset_time_s",
               "accumulated_pause_s", "video_relative_time_s"]
    if not path.exists():
        return pd.DataFrame(columns=columns)

    presses = pd.read_csv(path)
    for column in columns[3:]:
        presses[column] = pd.to_numeric(presses[column], errors="coerce")
    return presses


def load_playback(subject_id, data_root=DATA_ROOT):
    """Video content duration per trial: offset flip - onset flip - pauses during the video."""
    log = pd.read_csv(data_root / f"sub-{subject_id}" / "ses-1" / "event_log.csv")
    log["global_time"] = pd.to_numeric(log["global_time"], errors="coerce")
    log["flip_time"] = pd.to_numeric(log["flip_time"], errors="coerce")

    rows = []
    for trial_id, events in log.groupby("trial_id"):
        def first(name, column):
            values = events.loc[events["event"] == name, column]
            return values.iloc[0] if len(values) else np.nan

        onset_global, offset_global = first("VIDEO_ONSET", "global_time"), first("VIDEO_OFFSET", "global_time")
        in_video = events["global_time"].between(onset_global, offset_global)
        pause_on = np.sort(events.loc[in_video & (events["event"] == "PAUSE_ONSET"), "global_time"].to_numpy())
        pause_off = np.sort(events.loc[in_video & (events["event"] == "PAUSE_OFFSET"), "global_time"].to_numpy())
        # An unpaired pause event leaves the content duration unknown
        pause_total = float(np.sum(pause_off - pause_on)) if len(pause_on) == len(pause_off) else np.nan

        onset_flip, offset_flip = first("VIDEO_ONSET", "flip_time"), first("VIDEO_OFFSET", "flip_time")
        rows.append({
            "trial": int(trial_id),
            "video_onset_flip_s": onset_flip,
            "playback_s": offset_flip - onset_flip - pause_total,
        })
    return pd.DataFrame(rows)


def load_boundaries(path=BOUNDARY_PATH):
    with open(path, encoding="utf-8") as f:
        return json.load(f)["stimuli"]


## Step 3. Boundary matching (type2)
def match_boundary(theme, video_name, duration_s, entries):
    """
    Return the boundary (s) or None.

    Filenames repeat across themes (e.g. history and space both have 37.04s_type2_s5_02.mp4),
    so the theme is always part of the key. History entries carry no filename and fall back
    to (theme, section, candidate), confirmed by total duration.
    """
    for entry in entries:
        if entry.get("theme") == theme and entry.get("filename") == video_name:
            return entry.get("boundary_sec")

    match = re.search(r"_(s\d+)_(\d+)\.mp4$", video_name)
    if not match:
        return None
    section, candidate = match.group(1), int(match.group(2))
    for entry in entries:
        if (entry.get("theme"), entry.get("section"), entry.get("candidate")) == (theme, section, candidate):
            total = entry.get("total_duration_sec")
            if total is not None and abs(total - duration_s) > DURATION_MATCH_TOLERANCE:
                return None
            return entry.get("boundary_sec")
    return None


def attach_boundaries(trials, entries):
    trials = trials.copy()
    boundaries = [match_boundary(t["theme"], t["video"], t["duration_s"], entries) if t["type"] == "type2" else None
                  for _, t in trials.iterrows()]
    trials["boundary_s"] = [np.nan if b is None else float(b) for b in boundaries]
    return trials


## Step 4. Press timestamp validation
def valid_press_mask(presses, trials, playback):
    """Invalid presses (mismatched trial/stimulus, inconsistent or out-of-range time) are not plotted."""
    stimulus = trials.set_index("trial")["stimulus_id"]
    playback_info = playback.set_index("trial")
    valid = []
    for _, press in presses.iterrows():
        trial, t = press["trial"], press["video_relative_time_s"]
        recomputed = press["raw_key_time_s"] - press["video_onset_time_s"] - press["accumulated_pause_s"]
        ok = (
            trial in stimulus.index
            and press["stimulus_id"] == stimulus[trial]
            and np.isfinite(t) and t >= 0
            and np.isfinite(recomputed) and abs(recomputed - t) <= TIMESTAMP_TOLERANCE
        )
        if ok and trial in playback_info.index:
            playback_s = playback_info.at[trial, "playback_s"]
            onset_flip = playback_info.at[trial, "video_onset_flip_s"]
            ok = not (np.isfinite(playback_s) and t > playback_s + PLAYBACK_END_TOLERANCE)
            ok = ok and not (np.isfinite(onset_flip)
                             and abs(onset_flip - press["video_onset_time_s"]) > TIMESTAMP_TOLERANCE)
        valid.append(bool(ok))
    return np.array(valid, dtype=bool)


## Step 5. Press classification (type2)
def classify_press_times(press_times, boundary_s, window_s):
    """
    Presses are sorted chronologically first; the earliest press in [boundary, boundary + W]
    (both edges included) is the hit and later in-window presses are `additional`.
    """
    categories = []
    hit_found = False
    for t in sorted(press_times):
        lag = t - boundary_s
        if lag < -EDGE_TOLERANCE:
            categories.append(EARLY_FA)
        elif lag <= window_s + EDGE_TOLERANCE:
            categories.append(ADDITIONAL if hit_found else HIT)
            hit_found = True
        else:
            categories.append(LATE_FA)
    return categories


def classify_presses(presses, trials, window_s):
    """Type1 presses get TYPE1_PRESS; lag_s is NaN for them since there is no boundary."""
    trial_info = trials.set_index("trial")
    rows = []
    for trial_id, trial_presses in presses.groupby("trial", sort=True):
        trial_presses = trial_presses.sort_values(["video_relative_time_s", "press_index"])
        boundary = trial_info.at[trial_id, "boundary_s"]
        if trial_info.at[trial_id, "type"] == "type2":
            categories = classify_press_times(trial_presses["video_relative_time_s"], boundary, window_s)
        else:
            categories = [TYPE1_PRESS] * len(trial_presses)
        for (_, press), category in zip(trial_presses.iterrows(), categories):
            rows.append({
                "trial": trial_id,
                "video_relative_time_s": press["video_relative_time_s"],
                "lag_s": press["video_relative_time_s"] - boundary,
                "category": category,
            })
    return pd.DataFrame(rows, columns=["trial", "video_relative_time_s", "lag_s", "category"])


## Step 6. Trial-level summary
def summarize_trials(trials, playback, press_df, window_s):
    trials = trials.merge(playback, on="trial", how="left")
    rows = []
    for _, trial in trials.iterrows():
        trial_presses = press_df[press_df["trial"] == trial["trial"]]
        hits = trial_presses[trial_presses["category"] == HIT]
        content_end = trial["playback_s"] if np.isfinite(trial["playback_s"]) else trial["duration_s"]
        if trial["type"] != "type2":
            detection = None  # no boundary, detection does not apply
        elif len(hits):
            detection = DETECTED
        elif len(trial_presses):
            detection = MISS_OUTSIDE
        else:
            detection = MISS_NO_PRESS
        rows.append({
            "trial": trial["trial"],
            "type": trial["type"],
            "theme": trial["theme"],
            "boundary_group": trial["boundary_group"],
            "duration_s": trial["duration_s"],
            "boundary_s": trial["boundary_s"],
            "content_end_s": content_end,
            "n_presses": len(trial_presses),
            "detection": detection,
            "hit_latency_s": hits["lag_s"].iloc[0] if len(hits) else np.nan,
            # The window runs past the last shown frame, so a miss there may be a truncation artifact
            "window_truncated": bool(trial["boundary_s"] + window_s > content_end + EDGE_TOLERANCE),
        })
    return pd.DataFrame(rows)


## Step 7. Plots
def row_label(trial):
    return f"t{int(trial['trial']):02d} {trial['theme'][:4]} {trial['duration_s']:g}s"


def type2_status_text(trial):
    text = {DETECTED: f"hit +{trial['hit_latency_s']:.2f}s", MISS_OUTSIDE: "miss", MISS_NO_PRESS: "no press"}
    return text[trial["detection"]] + (" †" if trial["window_truncated"] else "")


def type1_status_text(trial):
    n = trial["n_presses"]
    return "no press" if n == 0 else f"{n} press" + ("es" if n > 1 else "")


def draw_raster_panel(ax, panel_trials, press_df, title, status, x_column, shift_column=None, window_s=None):
    """One row per trial. With shift_column the row is re-zeroed at that time (boundary alignment)."""
    status_transform = blended_transform_factory(ax.transAxes, ax.transData)
    for y, (_, trial) in enumerate(panel_trials.iterrows()):
        shift = trial[shift_column] if shift_column else 0.0
        ax.plot([-shift, trial["content_end_s"] - shift], [y, y], color=TRACK_COLOR, linewidth=1.5,
                zorder=1, solid_capstyle="butt")
        if window_s is not None:
            ax.add_patch(Rectangle((0, y - 0.38), window_s, 0.76, color=WINDOW_COLOR, alpha=0.12, linewidth=0,
                                   zorder=0))

        trial_presses = press_df[press_df["trial"] == trial["trial"]]
        for category, group in trial_presses.groupby("category"):
            style = PRESS_STYLES[category]
            ax.scatter(group[x_column], [y] * len(group), marker=style["marker"], s=42, color=style["color"],
                       edgecolors="white", linewidths=0.8, zorder=3)
        if trial["n_presses"] == 0:
            ax.scatter([1.0], [y], marker="x", s=22, color=NEUTRAL_MID, transform=status_transform,
                       zorder=3, clip_on=False)
        ax.text(1.025, y, status(trial), transform=status_transform, va="center", fontsize=6.5,
                color=NEUTRAL_DARK)

    ax.set_yticks(range(len(panel_trials)))
    ax.set_yticklabels([row_label(t) for _, t in panel_trials.iterrows()], fontsize=6.5)
    ax.set_ylim(len(panel_trials) - 0.5, -0.5)
    ax.set_title(title, fontsize=9, loc="left")
    ax.grid(True, axis="x", alpha=0.25)
    ax.spines[["top", "right"]].set_visible(False)


def common_legend_handles():
    return [
        Line2D([], [], linestyle="", marker="x", color=NEUTRAL_MID, label="Trial without any press"),
        Line2D([], [], color=TRACK_COLOR, linewidth=1.5, label="Video content shown (event log)"),
    ]


def raster_figure(panels):
    return plt.subplots(
        len(panels), 1, figsize=(8.5, 0.19 * sum(len(p) for p, _ in panels) + 0.8 * len(panels) + 2.0),
        sharex=True, gridspec_kw={"height_ratios": [len(p) for p, _ in panels]}, squeeze=False,
        layout="constrained",
    )


def plot_type2_raster(trial_df, press_df, window_s, subject_id, out_path):
    panels = []
    for group, title in BOUNDARY_GROUPS.items():
        panel = trial_df[trial_df["boundary_group"] == group]
        if len(panel):
            panels.append((panel, f"Type 2 - {title} (n = {len(panel)} trials)"))

    fig, axes = raster_figure(panels)
    for ax, (panel, title) in zip(axes[:, 0], panels):
        draw_raster_panel(ax, panel, press_df, title, type2_status_text, x_column="lag_s",
                          shift_column="boundary_s", window_s=window_s)
        ax.axvline(0, color=NEUTRAL_DARK, linewidth=1.0, zorder=2)

    axes[-1, 0].set_xlabel("Time from narrative boundary (s)")
    fig.suptitle(f"Boundary key presses, boundary-aligned (sub-{subject_id}, hit window W = {window_s:g} s)\n"
                 "Right margin: trial status and hit latency; † = hit window extends past the last shown frame",
                 fontsize=10, x=0.02, ha="left")
    handles = [Line2D([], [], linestyle="", marker=PRESS_STYLES[c]["marker"], color=PRESS_STYLES[c]["color"],
                      markersize=7, label=PRESS_STYLES[c]["label"]) for c in [HIT, ADDITIONAL, EARLY_FA, LATE_FA]]
    handles += [Patch(color=WINDOW_COLOR, alpha=0.12, label=f"Hit window [boundary, boundary + {window_s:g} s]")]
    fig.legend(handles=handles + common_legend_handles(), loc="outside lower center", ncol=2, frameon=False,
               fontsize=8)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


def plot_type1_raster(trial_df, press_df, subject_id, out_path):
    panels = []
    for theme in sorted(trial_df["theme"].unique()):
        panel = trial_df[trial_df["theme"] == theme]
        n_pressed = int((panel["n_presses"] > 0).sum())
        panels.append((panel, f"Type 1 - {theme} ({n_pressed} of {len(panel)} trials with presses)"))

    fig, axes = raster_figure(panels)
    for ax, (panel, title) in zip(axes[:, 0], panels):
        draw_raster_panel(ax, panel, press_df, title, type1_status_text, x_column="video_relative_time_s")

    axes[-1, 0].set_xlabel("Time from video onset (s)")
    fig.suptitle(f"Key presses in type 1 videos (no boundary), video-aligned (sub-{subject_id})\n"
                 "Right margin: number of presses in the trial", fontsize=10, x=0.02, ha="left")
    style = PRESS_STYLES[TYPE1_PRESS]
    handles = [Line2D([], [], linestyle="", marker=style["marker"], color=style["color"], markersize=7,
                      label=style["label"])]
    fig.legend(handles=handles + common_legend_handles(), loc="outside lower center", ncol=3, frameon=False,
               fontsize=8)
    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


## Run one subject
def run_subject(subject_id, window_s):
    trials = attach_boundaries(load_trials(subject_id), load_boundaries())
    missing = trials.loc[(trials["type"] == "type2") & trials["boundary_s"].isna(), "trial"].tolist()
    if missing:
        print(f"sub-{subject_id}: no boundary metadata for type 2 trials {missing} (not plotted)")
        trials = trials[~trials["trial"].isin(missing)]

    playback = load_playback(subject_id)
    presses = load_presses(subject_id)
    presses = presses[presses["trial"].isin(trials["trial"])]
    presses = presses[valid_press_mask(presses, trials, playback)]

    press_df = classify_presses(presses, trials, window_s)
    trial_df = summarize_trials(trials, playback, press_df, window_s)

    out_dir = OUTFILE_ROOT / f"sub-{subject_id}" / "variables"
    out_dir.mkdir(parents=True, exist_ok=True)
    type2_path = out_dir / f"sub-{subject_id}_press_raster_type2_w{window_s:g}s.png"
    type1_path = out_dir / f"sub-{subject_id}_press_raster_type1.png"
    plot_type2_raster(trial_df[trial_df["type"] == "type2"], press_df, window_s, subject_id, type2_path)
    plot_type1_raster(trial_df[trial_df["type"] != "type2"], press_df, subject_id, type1_path)
    print(f"Saved: {type2_path}")
    print(f"Saved: {type1_path}")


## Main
def main():
    parser = argparse.ArgumentParser(description="Key press rasters: type 2 boundary-aligned, type 1 video-aligned")
    parser.add_argument("--sub", nargs="+", required=True, help="Subject ID(s)")
    parser.add_argument("--window", type=float, default=DEFAULT_WINDOW,
                        help="Type 2 hit window W in seconds: hit = press in [boundary, boundary + W]")
    args = parser.parse_args()

    for subject_id in args.sub:
        run_subject(subject_id, args.window)


if __name__ == "__main__":
    main()
