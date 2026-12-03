# python analysis/psychometric/plot_wichmann_type.py --sub 1020
# python analysis/psychometric/plot_wichmann_type.py --sub 1020 1021 1022  (여러 명 한꺼번에)

# 0. Import (fit/metric 함수는 plot_wichmann_single.py 재사용)
# 1. load data
# 2. type별 MLE fit, PSE / slope 계산
# 3. type별 observed P(Long)
# 4. plot psychometric - type1, type2를 한 figure에 겹쳐 그림
# 5. main


## Step 1. Import Libraries
import argparse
import numpy as np
import pandas as pd
import matplotlib.pyplot as plt

from plot_wichmann_single import (
    DEFAULT_JITTER,
    JITTER_SEED,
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


## Fit per Type
def fit_by_type(df):
    """Fit Equation 1 separately to the trials of each type."""
    results = {}
    for video_type in sorted(df["type"].unique()):
        type_df = df[df["type"] == video_type]
        durations = type_df["duration"].to_numpy()
        responses = type_df["is_long"].to_numpy()

        fit = fit_model(durations, responses)
        results[video_type] = {
            "durations": durations,
            "responses": responses,
            "fit": fit,
            "metrics": calculate_metrics(fit["beta0"], fit["beta1"], durations),
            "observed": calculate_observed_probabilities(durations, responses),
        }
    return results


## Plot
def plot_psychometric_by_type(results, subject_id, out_path, jitter=DEFAULT_JITTER):
    fig, ax = plt.subplots(figsize=(6.5, 5.5))

    # Jitter only moves the drawn points; the fit never sees it
    rng = np.random.default_rng(JITTER_SEED)

    for video_type, result in results.items():
        color = TYPE_COLORS.get(video_type, "#6b7280")
        durations, responses = result["durations"], result["responses"]
        fit, metrics, observed = result["fit"], result["metrics"], result["observed"]

        drawn_responses = responses + rng.uniform(-jitter, jitter, size=len(responses))
        ax.scatter(
            durations, drawn_responses,
            s=25, alpha=0.35, color=color, linewidths=0,
            label=f"{video_type}: raw responses (n = {fit['n_trials']})",
        )

        if fit["status"] != "failed":
            duration_range = np.linspace(durations.min(), durations.max(), 300)
            ax.plot(
                duration_range,
                psychometric_function(duration_range, fit["beta0"], fit["beta1"]),
                color=color, linewidth=2, label=f"{video_type}: fitted logistic P(Long)",
            )

        # zorder keeps the observed points above the fitted curves
        ax.scatter(
            observed["mean_duration"], observed["observed_p_long"],
            s=70, color=color, edgecolors="black", linewidths=1, zorder=3,
            label=f"{video_type}: observed P(Long)",
        )

        pse, slope = metrics["pse"], metrics["slope"]
        if metrics["pse_in_range"]:
            ax.axvline(
                pse, color=color, linestyle="--", linewidth=1.2,
                label=f"{video_type}: PSE = {pse:.2f} s, slope = {slope:.3f} s$^{{-1}}$",
            )
        elif np.isfinite(pse):
            # An extrapolated PSE has no place on the axis, so it is reported in the legend only
            ax.plot(
                [], [], " ",
                label=(
                    f"{video_type}: PSE = {pse:.2f} s (extrapolated; not drawn), "
                    f"slope = {slope:.3f} s$^{{-1}}$"
                ),
            )

        if fit["message"]:
            ax.plot([], [], " ", label=f"{video_type}: {fit['message']}")

    ax.set_xlabel("Video Duration (s)")
    ax.set_ylabel("Response / P(Long)")
    ax.set_ylim(-0.08, 1.08)
    ax.set_yticks([0, 0.5, 1])
    ax.set_title(f"Psychometric function by type (sub-{subject_id})")
    ax.grid(True, axis="y", alpha=0.3)
    ax.spines[["top", "right"]].set_visible(False)

    # Legend sits under the axes so it never covers the raw responses at 0 and 1
    ax.legend(loc="upper center", bbox_to_anchor=(0.5, -0.13), frameon=False, fontsize=9)

    fig.savefig(out_path, dpi=300, bbox_inches="tight")
    plt.close(fig)


## Run one subject
def run_subject(subject_id, jitter):
    df = load_data(subject_id)
    results = fit_by_type(df)

    out_dir = OUTFILE_ROOT / f"sub-{subject_id}" / "psychometric"
    out_dir.mkdir(parents=True, exist_ok=True)

    figure_path = out_dir / f"sub-{subject_id}_wichmann_type.png"
    plot_psychometric_by_type(results, subject_id, figure_path, jitter=jitter)

    estimates = [
        {"subject": subject_id, "type": video_type, **result["fit"], **result["metrics"]}
        for video_type, result in results.items()
    ]
    estimates_path = out_dir / f"sub-{subject_id}_wichmann_type_estimates.csv"
    pd.DataFrame(estimates).to_csv(estimates_path, index=False)

    for video_type, result in results.items():
        fit, metrics = result["fit"], result["metrics"]
        print(f"sub-{subject_id} [{video_type}]: valid trials = {fit['n_trials']}, status = {fit['status']}")
        print(f"  beta0 = {fit['beta0']:.4f}, beta1 = {fit['beta1']:.4f}, LR p = {fit['lr_p_value']:.4f}")
        print(f"  PSE = {metrics['pse']:.3f} s, Slope = {metrics['slope']:.4f} s^-1")
        if np.isfinite(metrics["pse"]) and not metrics["pse_in_range"]:
            print("  WARNING: PSE is outside the stimulus range (extrapolated)")
        if fit["message"]:
            print(f"  WARNING: {fit['message']}")
        print("  Observed P(Long) by duration bin:")
        print(result["observed"].to_string(index=False, float_format="%.3f"))
    print(f"Saved figure to {figure_path}")
    print(f"Saved estimates to {estimates_path}")


## Main
def main():
    parser = argparse.ArgumentParser(
        description="Fit a logistic psychometric function to single trials by MLE, separately per video type"
    )
    parser.add_argument(
        "--sub",
        nargs="+",  # 여러 명 연달아 입력 가능
        required=True,  # 반드시 입력
        help="Subject ID(s)",
    )
    parser.add_argument(
        "--jitter",
        type=float,
        default=DEFAULT_JITTER,
        help="Max vertical jitter of raw points, display only (0 = off)",
    )
    args = parser.parse_args()

    for subject_id in args.sub:
        run_subject(subject_id, args.jitter)


if __name__ == "__main__":
    main()
