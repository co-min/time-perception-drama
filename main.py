import argparse
import random
from datetime import datetime

from psychopy import core
from psychopy.hardware import keyboard as kb_module

from function.config.window_factory import create_window
from function.config import settings as cfg
from function.io.event_saver import save_event_log
from function.io.frame_logger import FrameRecorder, get_rows, make_frame_log
from function.io.frame_marker import init_marker
from function.io.frame_saver import save_frame_log
from function.io.path_builder import build_anchor_frame_dir, get_session_dir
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
    return parser.parse_args(argv)


def main(task_mode=cfg.TASK_MODE):
    print(f"[main] TASK_MODE={task_mode}, TEST_MODE={cfg.TEST_MODE}")

    subject_info = get_subject_info()
    SUBJECT_ID   = subject_info["subject_id"]
    SESSION_ID   = subject_info["session"]

    session_dir = get_session_dir(SUBJECT_ID, SESSION_ID)
    existing_outputs = [
        p for p in ("trials.csv", "session_info.json", "event_log.csv", "neon_event_log.csv",
                    "boundary_events.csv")
        if (session_dir / p).exists()
    ]
    if existing_outputs:
        raise FileExistsError(
            f"Session directory already contains experimental output {existing_outputs}: "
            f"{session_dir}. Choose a new Session ID rather than overwriting a completed session."
        )

    win      = create_window()
    tags     = create_neon_apriltags(win)  # created once, stays on AutoDraw for entire experiment
    init_marker(win)  # shared photodiode sync marker, used in run_video/run_response
    keyboard = kb_module.Keyboard()
    lj       = init_labjack()
    event_log  = []

    neon = (
        NeonEventClient(subject_id=SUBJECT_ID, session_id=SESSION_ID)
        if cfg.USE_NEON else NullNeonClient()
    )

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
    results = []

    save_session_info(
        session_dir,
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
    )

    try:
        run_instruction(win, keyboard, text=cfg.INSTRUCTION_TEXTS[task_mode])

        exp_clock = core.Clock()

        neon.start_session()
        send_trigger(lj, TRIG_EXP_START)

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
            if (trial_num - 1) % ANCHOR_INTERVAL == 0 and anchor_count < MAX_ANCHORS:
                anchor_count += 1
                anchor_rec = FrameRecorder(
                    make_frame_log(phase="anchor", trial_id=trial_num, stim_pair_id=""),
                    exp_clock,
                )
                run_anchor(win, anchor_rec, trial_i=trial_num, event_log=event_log)
                if session_dir is not None:
                    anchor_dir = build_anchor_frame_dir(session_dir, anchor_count)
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
                session_dir=session_dir,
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
            append_trial_row(trial_row, session_dir)
            if task_mode == "time_boundary" and boundary_presses is not None:
                append_boundary_events(boundary_presses, session_dir)
            print(f"  → response: {response}, rt: {rt}")

            if trial_num < n_videos:
                if trial_num % 10 == 0:
                    run_break(win, keyboard)

        send_trigger(lj, TRIG_END)

        print("\n=== Results ===")
        for r in results:
            print(r)

        run_ending(win, keyboard)

    finally:
        neon.close()
        close_labjack(lj)
        save_neon_event_log(session_dir, neon.event_log)
        save_event_log(event_log, session_dir)
        save_timing_diagnostics(session_dir)
        win.close()
        core.quit()


if __name__ == "__main__":
    args = parse_args()
    main(task_mode=args.mode)
