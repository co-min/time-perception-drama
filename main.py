import argparse
import random
from datetime import datetime

from psychopy import core
from psychopy.hardware import keyboard as kb_module

from function.audio.device_check import DeviceCheckError, preflight_from_settings
from function.config.window_factory import create_window
from function.config import settings as cfg
from function.io.event_saver import save_event_log
from function.io.frame_logger import FrameRecorder, get_rows, make_frame_log
from function.io.frame_marker import init_marker
from function.io.frame_saver import save_frame_log
from function.io.path_builder import (
    build_anchor_frame_dir, build_session_dir, create_next_run_dir, get_session_dir,
)
from function.io.resume_state import (
    STIMULUS_ORDER_FILENAME, ResumeError, is_anchor_due, plan_resume, save_stimulus_order,
)
from function.io.timing_diagnostics import save_timing_diagnostics
from function.io.session_saver import save_session_info
from function.io.trial_saver import append_trial_row
from function.io.boundary_saver import append_boundary_events, summarize_boundary_presses
from function.phases.anchoring import run_anchor
from function.phases.data_loader import (
    get_stimulus_id, load_video_paths, validate_audio_paths, validate_stimulus_ids,
)
from function.phases.phase import run_trial
from function.phases.run_fixation import run_fixation
from function.phases.run_instruction import run_instruction
from function.phases.run_break import run_break
from function.phases.run_ending import run_ending
from function.phases.run_recall import RecallController, recall_settings_snapshot
from utils.apriltag_utils import create_neon_apriltags
from utils.labjack_trigger import (
    init_labjack, close_labjack, send_trigger,
    TRIG_EXP_START, TRIG_END,
)
from utils.neon_client import NeonEventClient, NullNeonClient, save_neon_event_log
from utils.screen_utils import get_subject_info


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Drama video time perception experiment")
    parser.add_argument(
        "--mode",
        choices=cfg.TASK_MODES,
        default=cfg.TASK_MODE,
        help=f"Task mode (default: {cfg.TASK_MODE})",
    )
    parser.add_argument(
        "--resume", action="store_true",
        help="Resume an interrupted session into a new run-N/ folder (requires --start-trial)",
    )
    parser.add_argument(
        "--start-trial", type=int, default=None,
        help="Trial number (original numbering) to resume from",
    )
    parser.add_argument(
        "--confirm-gap", action="store_true",
        help="Allow skipping trials between the last completed trial and --start-trial",
    )
    parser.add_argument(
        "--pending-recall", choices=("run", "skip"), default=None,
        help="Resume only: what to do with an unfinished recall whose block already ended "
             "(run = record it now as a delayed recall, skip = document it as skipped)",
    )
    args = parser.parse_args(argv)
    if args.resume and args.start_trial is None:
        parser.error("--resume requires --start-trial")
    if not args.resume and (args.start_trial is not None or args.confirm_gap
                            or args.pending_recall):
        parser.error("--start-trial / --confirm-gap / --pending-recall are only valid with --resume")
    return args


def main(task_mode=cfg.TASK_MODE, resume=False, start_trial=None, confirm_gap=False,
         pending_recall=None):
    print(f"[main] TASK_MODE={task_mode}, TEST_MODE={cfg.TEST_MODE}, RESUME={resume}, "
          f"RECALL_ENABLED={cfg.RECALL_ENABLED}")

    subject_info = get_subject_info()
    SUBJECT_ID   = subject_info["subject_id"]
    SESSION_ID   = subject_info["session"]

    video_path    = load_video_paths()


    # # video_path[:2] slicing
    video_paths = video_path

    # # 영상 순서 랜덤화 (고정 seed: 모든 participant가 동일한 순서로 시청)
    random.Random(cfg.VIDEO_ORDER_SEED).shuffle(video_paths)


    # 전체 영상 중 랜덤하게 선택
    # video_paths = random.sample(video_path, k=1)


    validate_audio_paths(video_paths)
    validate_stimulus_ids(video_paths)
    n_videos       = len(video_paths)
    stimulus_ids   = [get_stimulus_id(v) for v in video_paths]
    results = []

    # Resolve the output directory before opening the window so a blocked
    # resume fails without touching the display or hardware.
    # New session: session root (unchanged layout). Resume: a fresh run-N/.
    session_dir = build_session_dir(SUBJECT_ID, SESSION_ID)
    resume_plan = None
    if resume:
        try:
            resume_plan = plan_resume(
                session_dir, stimulus_ids,
                start_trial=start_trial, task_mode=task_mode,
                confirm_gap=confirm_gap, resume_anchor=cfg.RESUME_ANCHOR,
                recall_enabled=cfg.RECALL_ENABLED, pending_recall=pending_recall,
                break_interval=cfg.BREAK_INTERVAL,
            )
        except ResumeError as e:
            raise SystemExit(f"[resume] BLOCKED: {e}")

    # Microphone check before any output folder is created.
    recall_device = None
    if cfg.RECALL_ENABLED:
        try:
            recall_device = preflight_from_settings(cfg)
        except DeviceCheckError as e:
            raise SystemExit(f"[recall] microphone preflight FAILED: {e}")
        print(f"[recall] microphone OK: [{recall_device['device_index']}] "
              f"{recall_device['device_name']} ({recall_device['host_api']}), "
              f"peak={recall_device['preflight_peak']}, rms={recall_device['preflight_rms']}")
        if recall_device.get("level_warning"):
            print(f"[recall] WARNING: {recall_device['level_warning']}")

    if resume:
        out_dir = create_next_run_dir(session_dir)
        print(f"[resume] run dir: {out_dir}")
        for k, v in resume_plan.items():
            print(f"[resume]   {k}: {v}")
        if resume_plan["stimulus_order_validation"] == "partial":
            print("[resume] WARNING: legacy session without stimulus_order.csv — only "
                  "completed trials and n_trials were checked against the current order.")
        for t, status in resume_plan["prior_exposure"].items():
            if status != "none":
                print(f"[resume] WARNING: trial {t} prior exposure = {status} "
                      f"({resume_plan['prior_exposure_evidence'][t]})")
    else:
        session_dir = get_session_dir(SUBJECT_ID, SESSION_ID)
        existing_outputs = [
            p for p in ("trials.csv", "session_info.json", "event_log.csv", "neon_event_log.csv",
                        "boundary_events.csv", STIMULUS_ORDER_FILENAME, "recall")
            if (session_dir / p).exists()
        ]
        if existing_outputs:
            raise FileExistsError(
                f"Session directory already contains experimental output {existing_outputs}: "
                f"{session_dir}. Choose a new Session ID rather than overwriting a completed "
                f"session, or use --resume --start-trial N to continue it."
            )
        out_dir = session_dir
    first_trial = start_trial if resume else 1

    win      = create_window()
    tags     = create_neon_apriltags(win)  # created once, stays on AutoDraw for entire experiment
    init_marker(win)  # shared photodiode sync marker, used in run_video/run_response
    keyboard = kb_module.Keyboard()
    lj       = init_labjack()
    event_log  = []

    # Resumed runs tag SESSION_START/SESSION_END with "run-N"; run 1 keeps the original names.
    neon = (
        NeonEventClient(subject_id=SUBJECT_ID, session_id=SESSION_ID,
                        run_label=out_dir.name if resume else None)
        if cfg.USE_NEON else NullNeonClient()
    )

    save_session_info(
        out_dir,
        subject_id=SUBJECT_ID,
        session_id=SESSION_ID,
        experiment_start_datetime=datetime.now().isoformat(),
        n_trials=n_videos,
        fixation_duration=cfg.FIXATION_DURATION,
        iti_duration=cfg.ITI_DURATION,
        max_response_time=cfg.MAX_RESPONSE_TIME,
        use_neon=cfg.USE_NEON,
        task_mode=task_mode,
        boundary_response_key=cfg.BOUNDARY_KEY if task_mode == "time_boundary" else None,
        break_interval=cfg.BREAK_INTERVAL,
        recall_enabled=cfg.RECALL_ENABLED,
        **({"recall_config": recall_settings_snapshot(), "recall_device": recall_device}
           if cfg.RECALL_ENABLED else {}),
        **({"run": int(out_dir.name.split("-")[1]), "resume": True, **resume_plan}
           if resume else {}),
    )
    save_stimulus_order(stimulus_ids, out_dir)

    try:
        run_instruction(win, keyboard, text=cfg.INSTRUCTION_TEXTS[task_mode])

        exp_clock = core.Clock()
        recall = (
            RecallController(
                win=win, keyboard=keyboard, out_dir=out_dir, session_dir=session_dir,
                subject_id=SUBJECT_ID, session_id=SESSION_ID, stimulus_ids=stimulus_ids,
                lj_handle=lj, event_log=event_log, exp_clock=exp_clock,
                first_trial=first_trial, is_resume=resume, device_report=recall_device,
            )
            if cfg.RECALL_ENABLED else None
        )

        neon.start_session()
        send_trigger(lj, TRIG_EXP_START)

        if recall is not None:
            recall.resolve_pending(resume_plan)  # resumed runs: pending recalls first

        anchor_enabled = resume_plan["run_anchor"] if resume else True
        if anchor_enabled:
            run_instruction(win, keyboard,
                            text = cfg.ANCHOR_INSTRCTION
                            )

        # anchor: 첫 trial을 포함해 (n_videos // 10) trial마다 한 번씩, 총 10회 제시
        ANCHOR_INTERVAL = max(1, n_videos // 10)
        MAX_ANCHORS = 1
        anchor_count = 0

        for trial_num, video_path in enumerate(
            video_paths, start=1,
        ):
            # Resume: trials before start_trial were completed (or explicitly
            # skipped) in an earlier run; original trial numbers are kept.
            if trial_num < first_trial:
                continue

            if is_anchor_due(trial_num, anchor_enabled=anchor_enabled,
                             anchor_count=anchor_count, max_anchors=MAX_ANCHORS,
                             interval=ANCHOR_INTERVAL, is_resume=resume,
                             first_trial=first_trial):
                anchor_count += 1
                anchor_rec = FrameRecorder(
                    make_frame_log(phase="anchor", trial_id=trial_num, stim_pair_id=""),
                    exp_clock,
                )
                run_anchor(win, anchor_rec, trial_i=trial_num, event_log=event_log)
                if out_dir is not None:
                    anchor_dir = build_anchor_frame_dir(out_dir, anchor_count)
                    save_frame_log(get_rows(anchor_rec.frame_log), anchor_dir)

            stimulus_id = get_stimulus_id(video_path)
            response, rt, boundary_presses = run_trial(
                win=win,
                keyboard=keyboard,
                video_path=video_path,
                lj_handle=lj,
                neon=neon,
                trial_i=trial_num,
                event_log=event_log,
                exp_clock=exp_clock,
                session_dir=out_dir,
                boundary_key=cfg.BOUNDARY_KEY if task_mode == "time_boundary" else None,
                stimulus_id=stimulus_id,
            )

            # None = not measured (time_only); [] = measured, no presses.
            boundary_count, boundary_reported = summarize_boundary_presses(boundary_presses)

            rel_parts = video_path.relative_to(cfg.STIMULUS_DIR).parts
            trial_row = {
                "trial":             trial_num,
                "video":             video_path.name,
                "type":              rel_parts[0],
                "theme":             rel_parts[1],
                "response":          response,
                "rt":                rt,
                "stimulus_id":       stimulus_id,
                "task_mode":         task_mode,
                "boundary_count":    boundary_count,
                "boundary_reported": boundary_reported,
            }
            results.append(trial_row)
            append_trial_row(trial_row, out_dir)
            if task_mode == "time_boundary" and boundary_presses is not None:
                append_boundary_events(boundary_presses, out_dir)
            print(f"  → response: {response}, rt: {rt}")

            # Block end: recall (after the trial data above are saved), then the break.
            if recall is not None:
                recall.after_trial(trial_num)

            if trial_num < n_videos:
                if trial_num % cfg.BREAK_INTERVAL == 0:
                    run_break(win, keyboard)

        send_trigger(lj, TRIG_END)

        print("\n=== Results ===")
        for r in results:
            print(r)

        run_ending(win, keyboard)

    finally:
        neon.close()
        close_labjack(lj)
        save_neon_event_log(out_dir, neon.event_log)
        save_event_log(event_log, out_dir)
        save_timing_diagnostics(out_dir)
        win.close()
        core.quit()


if __name__ == "__main__":
    args = parse_args()
    main(task_mode=args.mode, resume=args.resume,
         start_trial=args.start_trial, confirm_gap=args.confirm_gap,
         pending_recall=args.pending_recall)
