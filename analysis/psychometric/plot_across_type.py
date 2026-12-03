# python analysis/psychometric/plot_across_type.py --sub 1020 1023 1024 1116 1201 1202

# 0. Import (fit/metric 함수는 plot_wichmann_single.py 재사용)
# 1. load data - 참가자별 trial을 하나로 합침
# 2. type별 fit: 참가자 개별 fit + 전체(pooled) fit
# 3. type별 observed P(Long) - 참가자 평균 ± SEM
# 4. plot psychometric - type1, type2 panel을 나눠 그림
# 5. plot PSE / slope - 참가자별 type1 vs type2 비교
# 6. main


## Step 1. Import Libraries
import argparse
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

from plot_wichmann_single import (
    DURATION_BINS,
    OUTFILE_ROOT,
    calculate_metrics,
    calculate_observed_probabilities,
    fit_model,
    load_data,
    psychometric_function,
)

TYPE_COLORS = {
    "type1": "#1d4ed8",
    "type2": "#d97706",
}
POOLED_KEY = "pooled"


## Load Data
def load_all_subjects(subject_ids):
    frames = []
    for subject_id in subject_ids:
        df = load_data(subject_id)
        df["subject"] = subject_id
        frames.append(df[["subject", "type", "duration", "is_long"]])
    return pd.concat(frames, ignore_index=True)


## Fit per Type
def fit_one(durations, responses):
    fit = fit_model(durations, responses)
    return {
        "durations": durations,
        "responses": responses,
        "fit": fit,
        "metrics": calculate_metrics(fit["beta0"], fit["beta1"], durations),
        "observed": calculate_observed_probabilities(durations, responses),
    }


def fit_across_subjects(df):
    """
    results[type][subject] : 참가자 개별 fit
    results[type][POOLED_KEY] : 모든 참가자 trial을 합쳐서 한 번에 fit
    """
    results = {}
    for video_type in sorted(df["type"].unique()):
        type_df = df[df["type"] == video_type]
        results[video_type] = {
            subject_id: fit_one(sub_df["duration"].to_numpy(), sub_df["is_long"].to_numpy())
            for subject_id, sub_df in type_df.groupby("subject", sort=False)
        }
        results[video_type][POOLED_KEY] = fit_one(
            type_df["duration"].to_numpy(), type_df["is_long"].to_numpy()
        )
    return results


## Observed P(Long) across subjects
def summarize_observed(type_results):
    """Mean ± SEM of the per-subject observed P(Long) in each duration bin."""
    per_subject = pd.concat(
        [
            result["observed"].assign(subject=subject_id)
            for subject_id, result in type_results.items()
            if subject_id != POOLED_KEY
        ],
        ignore_index=True,
    )
    summary = per_subject.groupby("bin", sort=False).agg(
        mean_duration=("mean_duration", "mean"),
        mean_p_long=("observed_p_long", "mean"),
        sem_p_long=("observed_p_long", "sem"),  # 참가자 1명이면 NaN
        n_subjects=("observed_p_long", "count"),
    )
    return summary.reset_index()


## Plot psychometric
def plot_psychometric_across(results, subject_ids, out_path):
    video_types = list(results)
    fig, axes = plt.subplots(
        1, len(video_types), figsize=(6 * len(video_types), 5.5), sharey=True, squeeze=False
    )
    x_min = DURATION_BINS[0][1]
    x_max = DURATION_BINS[-1][2]

    for ax, video_type in zip(axes[0], video_types):
        color = TYPE_COLORS.get(video_type, "#6b7280")
        type_results = results[video_type]

        # 참가자 개별 curve: 얇고 흐리게
        drew_individual = False
        for subject_id, result in type_results.items():
            if subject_id == POOLED_KEY or result["fit"]["status"] == "failed":
                continue
            durations = result["durations"]
            duration_range = np.linspace(durations.min(), durations.max(), 300)
            ax.plot(
                duration_range,
                psychometric_function(duration_range, result["fit"]["beta0"], result["fit"]["beta1"]),
                color=color, linewidth=1, alpha=0.3,
                label=None if drew_individual else "Individual fits",
            )
            drew_individual = True

        pooled = type_results[POOLED_KEY]
        fit, metrics = pooled["fit"], pooled["metrics"]
        if fit["status"] != "failed":
            duration_range = np.linspace(pooled["durations"].min(), pooled["durations"].max(), 300)
            ax.plot(
                duration_range,
                psychometric_function(duration_range, fit["beta0"], fit["beta1"]),
                color=color, linewidth=2.8,
                label=f"Pooled fit (n = {fit['n_trials']} trials)",
            )

        # zorder keeps the observed points above the fitted curves
        observed = summarize_observed(type_results)
        ax.errorbar(
            observed["mean_duration"], observed["mean_p_long"], yerr=observed["sem_p_long"],
            fmt="o", markersize=8, color=color, markeredgecolor="black", ecolor="black",
            elinewidth=1, capsize=3, zorder=3,
            label="Observed P(Long), mean ± SEM across subjects",
        )

        pse, slope = metrics["pse"], metrics["slope"]
        if metrics["pse_in_range"]:
            ax.axvline(
                pse, color="#111827", linestyle="--", linewidth=1.2,
                label=f"Pooled PSE = {pse:.2f} s, slope = {slope:.3f} s$^{{-1}}$",
            )
        elif np.isfinite(pse):
            # An extrapolated PSE has no place on the axis, so it is reported in the legend only
            ax.plot(
                [], [], " ",
                label=(
                    f"Pooled PSE = {pse:.2f} s (extrapolated; not drawn), "
                    f"slope = {slope:.3f} s$^{{-1}}$"
                ),
            )

        if fit["message"]:
            ax.plot([], [], " ", label=f"Pooled: {fit['message']}")

        ax.set_xlim(x_min - 0.5, x_max + 0.5)
        ax.set_ylim(-0.03, 1.03)
        ax.set_yticks([0, 0.5, 1])
        ax.set_xlabel("Video Duration (s)")
        ax.set_title(video_type)
        ax.grid(True, axis="y", alpha=0.3)
        ax.spines[["top", "right"]].set_visible(False)

        # Legend sits under the axes so it never covers the curves
        ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.13), frameon=False, fontsize=9)

    axes[0][0].set_ylabel("P(Long)")
    fig.suptitle(f"Psychometric function across subjects (N = {len(subject_ids)})")

    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


## Plot PSE / slope comparison
def plot_metric_comparison(estimates, out_path):
    """Per-subject PSE and slope, type1 vs type2, lines connecting the same subject."""
    individual = estimates[estimates["subject"] != POOLED_KEY]
    pooled = estimates[estimates["subject"] == POOLED_KEY].set_index("type")
    video_types = sorted(individual["type"].unique())
    x_positions = {video_type: i for i, video_type in enumerate(video_types)}

    fig, axes = plt.subplots(1, 2, figsize=(9, 4.8))
    panels = [("pse", "PSE (s)"), ("slope", "Slope at PSE (s$^{-1}$)")]

    # 외삽된 PSE가 축을 늘리지 않도록 PSE 축은 자극 범위 근처로 제한
    pse_limits = (DURATION_BINS[0][1] - 2, DURATION_BINS[-1][2] + 2)

    for ax, (metric, ylabel) in zip(axes, panels):
        for subject_id, sub_df in individual.groupby("subject", sort=False):
            sub_df = sub_df[np.isfinite(sub_df[metric])]
            if sub_df.empty:
                continue
            x = sub_df["type"].map(x_positions)
            values = sub_df[metric].to_numpy()
            if metric == "pse":
                values = np.clip(values, *pse_limits)
            ax.plot(x, values, color="#9ca3af", linewidth=1, zorder=1)

            for (_, row), value in zip(sub_df.iterrows(), values):
                # 속이 빈 점: status != ok 이거나 PSE가 자극 범위 밖 (신뢰도 낮음)
                reliable = row["status"] == "ok" and row["pse_in_range"]
                clipped = value != row[metric]
                color = TYPE_COLORS.get(row["type"], "#6b7280")
                ax.scatter(
                    x_positions[row["type"]], value, s=45, zorder=2,
                    marker=("^" if row[metric] > value else "v") if clipped else "o",  # 화살표: 축 밖 방향
                    color=color if reliable else "white", edgecolors=color, linewidths=1.5,
                )
                if clipped:
                    ax.annotate(
                        f"{row[metric]:.1f}", (x_positions[row["type"]], value),
                        xytext=(-6, 0), textcoords="offset points", fontsize=7,
                        ha="right", va="center", color=color,
                    )
            ax.annotate(
                subject_id, (x.iloc[-1], values[-1]),
                xytext=(6, 0), textcoords="offset points", fontsize=7, va="center", color="#6b7280",
            )

        if metric == "pse":
            ax.set_ylim(pse_limits[0] - 0.5, pse_limits[1] + 0.5)

        # pooled 값은 검은 가로선
        for video_type, x in x_positions.items():
            if video_type in pooled.index and np.isfinite(pooled.loc[video_type, metric]):
                ax.hlines(
                    pooled.loc[video_type, metric], x - 0.18, x + 0.18,
                    color="#111827", linewidth=2.5, zorder=3,
                )

        ax.set_xticks(list(x_positions.values()), list(x_positions))
        ax.set_xlim(-0.5, len(video_types) - 0.3)
        ax.set_ylabel(ylabel)
        ax.grid(True, axis="y", alpha=0.3)
        ax.spines[["top", "right"]].set_visible(False)

    axes[0].plot([], [], color="#111827", linewidth=2.5, label="Pooled fit")
    axes[0].scatter([], [], s=45, color="#6b7280", label="Subject (status ok, PSE in range)")
    axes[0].scatter(
        [], [], s=45, color="white", edgecolors="#6b7280", linewidths=1.5,
        label="Subject (weak / extrapolated)",
    )
    axes[0].scatter(
        [], [], s=45, marker="^", color="white", edgecolors="#6b7280", linewidths=1.5,
        label="PSE off axis (value shown)",
    )
    fig.legend(loc="upper center", bbox_to_anchor=(0.5, 0.02), ncol=4, frameon=False, fontsize=9)
    fig.suptitle("PSE and slope by type, per subject")
    fig.tight_layout()

    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


## Main
def main():
    parser = argparse.ArgumentParser(
        description="Compare psychometric fits across subjects, separately per video type"
    )
    parser.add_argument(
        "--sub",
        nargs="+",
        required=True,  # 반드시 입력
        help="Subject IDs",
    )
    args = parser.parse_args()
    subject_ids = args.sub

    df = load_all_subjects(subject_ids)
    results = fit_across_subjects(df)

    out_dir = OUTFILE_ROOT / "group" / "psychometric"
    out_dir.mkdir(parents=True, exist_ok=True)

    figure_path = out_dir / "group_wichmann_across_type.png"
    plot_psychometric_across(results, subject_ids, figure_path)

    estimates = pd.DataFrame([
        {"subject": subject_id, "type": video_type, **result["fit"], **result["metrics"]}
        for video_type, type_results in results.items()
        for subject_id, result in type_results.items()
    ])
    estimates_path = out_dir / "group_wichmann_across_type_estimates.csv"
    estimates.to_csv(estimates_path, index=False)

    metric_figure_path = out_dir / "group_wichmann_across_type_metrics.png"
    plot_metric_comparison(estimates, metric_figure_path)

    columns = ["subject", "type", "n_trials", "status", "pse", "slope", "pse_in_range", "lr_p_value"]
    print(estimates[columns].to_string(index=False, float_format="%.3f"))
    for video_type, type_results in results.items():
        print(f"[{video_type}] observed P(Long) across subjects:")
        print(summarize_observed(type_results).to_string(index=False, float_format="%.3f"))
    print(f"Saved figure to {figure_path}")
    print(f"Saved figure to {metric_figure_path}")
    print(f"Saved estimates to {estimates_path}")


if __name__ == "__main__":
    main()
