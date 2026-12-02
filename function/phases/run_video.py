import time

from psychopy import visual, sound, event, core
from function.config.settings import FRAME_RATE, VIDEO_SIZE, PAUSE_KEY
from function.io.boundary_saver import make_boundary_event_row
from function.io.event_logger import log_event
from function.io.frame_marker import get_shared_marker
from function.io.timing_diagnostics import record_video_diagnostics
from function.phases.run_pause import run_pause
from utils.labjack_trigger import send_trigger, TRIG_VIDEO_ONSET, TRIG_VIDEO_OFFSET
from utils.neon_client import section_start_events, section_end_events
from function.phases.data_loader import get_audio_path



def play_video(win, video_path, rec, *, lj_handle=None, neon=None, trial_i=0,
                event_log=None, boundary_key=None, stimulus_id=""):
    """Play one video; return boundary press rows.

    boundary_key=None (time_only) -> returns None (not measured).
    Otherwise returns a list (possibly empty) of boundary_saver rows.
    Presses before VIDEO_ONSET or during a pause are discarded.
    """
    creation_start = time.perf_counter()
    audio = sound.Sound(str(get_audio_path(video_path)))
    movie = visual.MovieStim(
        win,
        filename=str(video_path),
        size=VIDEO_SIZE,
        loop=False,
        noAudio=True,
    )
    movie_creation_time_s = time.perf_counter() - creation_start
    marker = get_shared_marker()

    win.frameIntervals = []
    win.recordFrameIntervals = True

    first_flip = True
    flip_time = None
    decoder_eof_error = False

    presses = [] if boundary_key else None
    key_list = [PAUSE_KEY] + ([boundary_key] if boundary_key else [])
    onset_time = None
    accumulated_pause = 0.0

    # ITI/trial_number/anchor only drain escape/p from the event buffer, so
    # boundary keys pressed there would otherwise leak into this video.
    event.clearEvents()
    while not movie.isFinished:
        if first_flip:
            win.callOnFlip(send_trigger, lj_handle, TRIG_VIDEO_ONSET)
            win.callOnFlip(audio.play)
            if neon is not None:
                neon.call_on_flip(
                    win,
                    section_start_events(trial_i, "VIDEO", first=True),
                    phase="video",
                    trial_index=trial_i,
                )
            if marker is not None:
                marker.trigger()
        try:
            movie.draw()
        except RuntimeError as exc:
            decoder_eof_error = True
            break
        if marker is not None:
            marker.draw()
        flip_time = rec.flip_and_log(win)
        if first_flip:
            onset_time = flip_time
            log_event(event_log, trial_i, "VIDEO_ONSET", rec.global_clock, flip_time=flip_time)
            first_flip = False

        # Key timestamps and flip_time are both on core.getTime(), so
        # t - onset_time is a same-clock difference.
        for name, t in event.getKeys(keyList=key_list, timeStamped=True):
            if name == PAUSE_KEY:
                audio.pause()
                movie.pause()
                accumulated_pause += run_pause(win, event_log=event_log, trial_i=trial_i,
                                               global_clock=rec.global_clock)
                movie.play()
                audio.play()
                break  # keys after p in this batch were pressed during the pause
            if name == boundary_key and t >= onset_time:
                presses.append(make_boundary_event_row(
                    trial=trial_i,
                    stimulus_id=stimulus_id,
                    press_index=len(presses) + 1,
                    press_key=name,
                    raw_key_time_s=t,
                    video_onset_time_s=onset_time,
                    experiment_time_s=rec.global_clock.getTime() - (core.getTime() - t),
                    accumulated_pause_s=accumulated_pause,
                ))
    win.recordFrameIntervals = False
    record_video_diagnostics(win, trial_i, video_path.name, movie_creation_time_s, FRAME_RATE)
    audio.stop()

    send_trigger(lj_handle, TRIG_VIDEO_OFFSET)
    if neon is not None:
        neon.enqueue_events(
            section_end_events(trial_i, "VIDEO_END"),
            metadata={"phase": "video", "trial_index": trial_i},
        )
    log_event(event_log, trial_i, "VIDEO_OFFSET", rec.global_clock, flip_time=flip_time)

    if decoder_eof_error:
        try:
            movie.stop()
        except Exception as cleanup_exc:
            print(
                f"[play_video] WARNING: movie.stop() cleanup failed after "
                f"decoder EOF error (trial_id={trial_i}): {cleanup_exc}"
            )

    return presses
