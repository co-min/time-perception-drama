"""
run_recall.py
-------------
Free-recall sessions (settings.RECALL_ENABLED). main.py creates one
RecallController per run and calls

    resolve_pending(resume_plan)   once, before the first trial of a resumed run
    after_trial(trial_num)         after each trial's data are saved

Screen sequence of one recall (participant-facing text in settings.py)
-----------------------------------------------------------------------
instruction  --SPACE-->  (blank until the first audio block arrives)
recording screen: static red dot + text, no timer / level meter / cues
--SPACE (new press, >= RECALL_MIN_DURATION after onset) or RECALL_MAX_DURATION-->
blank  ->  WAV finalized + metadata row  ->  (break screen, back in main.py)

Stop-key handling: the stop key is read with waitRelease=True and only a
press whose key-down (KeyPress.rt, on keyboard.clock) came at least
RECALL_MIN_DURATION after the recording
screen onset counts. A key held over from the instruction screen, auto-
repeat while held, and early presses are ignored; the participant has to
release and press again. PAUSE_KEY is not polled here and both key buffers
are cleared afterwards, so a 'p' pressed during recall cannot pause a later
phase. QUIT_KEY still quits; the partial recording is closed and kept.

Event log (event_log.csv, trial_id empty for recall rows)
---------------------------------------------------------
RECALL_START         instruction screen onset (flip_time)     LabJack 60*
RECALL_RETRY         instruction onset of a retry attempt (flip_time)
RECORDING_CMD_START  recorder.start() called
AUDIO_CAPTURE_START  estimated first audio sample (converted from host time)
RECORDING_START      recording screen onset (flip_time)       LabJack 61*
RECORDING_END        recording screen offset (flip_time)      LabJack 62*
RECORDING_CMD_STOP   recorder.stop() called
AUDIO_CAPTURE_END    estimated end of the last audio sample
RECALL_END           blank screen after saving (flip_time)    LabJack 63*
RECALL_SKIPPED       pending recall skipped on resume
* only when settings.RECALL_TRIGGER_ENABLED

global_time is the run's experiment clock (resets in each resumed run); the
*_unix columns of recall_metadata.csv are the cross-run reference.
"""

import json
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from psychopy import core, event, visual

from function.audio.device_check import extra_settings_for, resolve_input_device
from function.audio.recorder import AudioRecorder, sf
from function.config import settings as cfg
from function.io.event_logger import log_event
from function.io.path_builder import build_recall_dir
from function.io.recall_saver import (
    METADATA_FALLBACK_SUFFIX, STATUS_ABORTED, STATUS_COMPLETED, STATUS_FAILED,
    STATUS_INTERRUPTED, STATUS_RECOVERED, STATUS_SKIPPED, RecallSaveError, final_wav_name,
    finalize_wav, parse_wav_name, partial_wav_name, recall_stem, save_attempt_row,
    save_clock_reference,
)
from function.io.resume_state import (
    last_activity_unix, load_completed_trials, load_video_offsets_unix, next_recall_attempt,
    run_label,
)
from function.phases.recall_schedule import RecallBlock, recall_blocks, recall_due_after
from utils.labjack_trigger import (
    TRIG_RECALL_END, TRIG_RECALL_START, TRIG_RECORDING_END, TRIG_RECORDING_START, send_trigger,
)


class RecallAbort(Exception):
    """QUIT_KEY pressed on a recall screen."""


def recall_settings_snapshot() -> Dict:
    """Every RECALL_* setting, for session_info.json."""
    return {k: getattr(cfg, k) for k in sorted(dir(cfg)) if k.startswith("RECALL_")}


class RecallScreens:
    def __init__(self, win):
        def text(s, pos=(0, 0)):
            return visual.TextStim(win=win, text=s, font=cfg.FONT, pos=pos,
                                   color=cfg.TEXT_COLOR, height=cfg.RESPONSE_TEXT_HEIGHT,
                                   wrapWidth=cfg.INSTRUCTION_WRAP_WIDTH)

        self.instruction = text("")
        self.error = text("")
        self.title = text(cfg.RECALL_RECORDING_TITLE, cfg.RECALL_TITLE_POS)
        self.body = text(cfg.RECALL_RECORDING_TEXT, cfg.RECALL_BODY_POS)
        self.indicator = visual.Circle(win, radius=cfg.RECALL_INDICATOR_RADIUS,
                                       pos=cfg.RECALL_INDICATOR_POS,
                                       fillColor=cfg.RECALL_INDICATOR_COLOR,
                                       lineColor=cfg.RECALL_INDICATOR_COLOR)

    def draw_recording(self):
        self.indicator.draw()
        self.title.draw()
        self.body.draw()


def _join(pairs) -> str:
    return ";".join(f"{k}:{v}" for k, v in pairs)


class RecallController:
    def __init__(self, *, win, keyboard, out_dir: Path, session_dir: Path, subject_id: str,
                 session_id: str, stimulus_ids: List[str], lj_handle, event_log: list,
                 exp_clock, first_trial: int = 1, is_resume: bool = False,
                 device_report: Optional[Dict] = None, recorder_factory=None):
        self.win, self.keyboard, self.lj = win, keyboard, lj_handle
        self.event_log, self.exp_clock = event_log, exp_clock
        self.session_dir, self.out_dir = session_dir, out_dir
        self.recall_dir = build_recall_dir(out_dir)
        self.subject_id, self.session_id = subject_id, session_id
        self.run_id = run_label(out_dir, session_dir)
        self.stimulus_ids = stimulus_ids
        self.n_trials = len(stimulus_ids)
        self.interval = cfg.BREAK_INTERVAL
        self.blocks = recall_blocks(self.n_trials, self.interval)
        self.first_trial, self.is_resume = first_trial, is_resume
        self.device = device_report or {}
        self.trigger_enabled = cfg.RECALL_TRIGGER_ENABLED
        self._recorder_factory = recorder_factory or self._default_recorder
        self._recorder = None
        self.screens = RecallScreens(win)

        self._sync_clocks()
        self.exp_clock_zero_unix = self._exp_to_unix
        save_clock_reference(
            self.recall_dir,
            exp_clock_zero_unix=self.exp_clock_zero_unix,
            exp_clock_zero_iso=datetime.fromtimestamp(self.exp_clock_zero_unix).isoformat(),
            perf_counter_to_exp_clock_offset_s=self._perf_to_exp,
            note="unix = global_time + exp_clock_zero_unix (event_log.csv of this run)",
        )
        self.prior_offsets_unix: Dict[int, float] = {}
        self.interruption_s: Optional[float] = None
        if is_resume:
            self.prior_offsets_unix = load_video_offsets_unix(session_dir, exclude_dir=out_dir)
            prior = last_activity_unix(session_dir, exclude_dir=out_dir)
            if prior is not None:
                self.interruption_s = self.exp_clock_zero_unix - prior

    # ─── called from main.py ────────────────────────────────────────────────

    def resolve_pending(self, resume_plan: Optional[Dict]) -> None:
        if not resume_plan:
            return
        for rels in resume_plan.get("recall_metadata_missing", {}).values():
            for rel in rels:
                self._recover_metadata(rel)
        action = resume_plan.get("pending_recall_action")
        for rid in resume_plan.get("pending_recalls") or []:
            block = self.blocks[rid - 1]
            if action == "run":
                self.run_recall(block, delayed=True)
            elif action == "skip":
                self._write_skip(block)

    def after_trial(self, trial_num: int) -> None:
        block = recall_due_after(trial_num, self.n_trials, self.interval)
        if block is not None:
            self.run_recall(block)

    # ─── one recall session ─────────────────────────────────────────────────

    def run_recall(self, block: RecallBlock, delayed: bool = False) -> None:
        ctx = self._block_context(block, delayed)
        text = cfg.RECALL_INSTRUCTION_TEXT.format(
            n_videos=len(ctx["completed"]) or len(block.trials))
        print(f"[recall] recall {block.recall_id} (trials {block.first_trial}-"
              f"{block.last_trial}){' DELAYED' if delayed else ''}")
        try:
            first = True
            while True:
                attempt = next_recall_attempt(self.session_dir, block.recall_id)
                error = self._attempt(block, attempt, ctx, text, first)
                first = False
                if error is None:
                    break
                print(f"[recall] recall {block.recall_id} attempt {attempt} FAILED: {error}")
                if self._error_screen(error) == "quit":
                    raise RecallAbort()
        except RecallAbort:
            self.win.close()
            core.quit()
        event.clearEvents()
        self.keyboard.clearEvents()

    def _attempt(self, block, attempt, ctx, text, first) -> Optional[str]:
        """Run one attempt; return None on success or the error message.

        Every attempt writes exactly one metadata row. Escape / exceptions write
        an interrupted (or aborted) row, keep the partial WAV and re-raise.
        """
        stem = recall_stem(self.subject_id, self.session_id, block.recall_id)
        partial = self.recall_dir / partial_wav_name(stem, attempt)
        final = self.recall_dir / final_wav_name(stem, attempt)
        self._sync_clocks()
        row = self._base_row(block, attempt, ctx)
        row["wall_clock_start"] = datetime.now().isoformat()
        recorder, result, onset = None, None, None
        try:
            self.screens.instruction.text = text
            onset, onset_flip = self._flip(
                self.screens.instruction.draw, "RECALL_START" if first else "RECALL_RETRY",
                TRIG_RECALL_START if first else None)
            row.update(recall_screen_onset=onset, recall_screen_onset_flip=onset_flip,
                       recall_screen_onset_unix=onset + self._exp_to_unix)
            self._wait_for_key(cfg.RECALL_START_KEY, self.screens.instruction.draw)

            self.keyboard.clearEvents()
            row["partial_file"] = self._rel(partial)
            self._log("RECORDING_CMD_START")
            try:
                recorder = self._get_recorder()
                recorder.start(partial)
            except Exception as e:
                recorder = None
                return self._fail(row, f"{type(e).__name__}: {e}", None, ctx)

            t0 = time.perf_counter()
            while not recorder.is_capturing:
                if recorder.error or time.perf_counter() - t0 > cfg.RECALL_CAPTURE_START_TIMEOUT:
                    err = recorder.error or (f"no audio from the microphone within "
                                             f"{cfg.RECALL_CAPTURE_START_TIMEOUT:.1f} s")
                    result, recorder = recorder.stop(), None
                    return self._fail(row, err, result, ctx)
                self._check_quit()
                self.win.flip()
            cap_perf, _ = recorder.capture_start_estimate()
            self._log("AUDIO_CAPTURE_START", global_time=cap_perf + self._perf_to_exp)

            rec_on, rec_on_flip = self._flip(self.screens.draw_recording, "RECORDING_START",
                                             TRIG_RECORDING_START)
            row.update(recording_screen_onset=rec_on, recording_screen_onset_flip=rec_on_flip,
                       recording_screen_onset_unix=rec_on + self._exp_to_unix)
            reason, error, ignored = self._record_loop(recorder)

            rec_off, _ = self._flip(None, "RECORDING_END", TRIG_RECORDING_END)
            self._log("RECORDING_CMD_STOP")
            result, recorder = recorder.stop(), None
            if result.capture_end_perf is not None:
                self._log("AUDIO_CAPTURE_END", global_time=result.capture_end_perf + self._perf_to_exp)
            row.update(recording_screen_offset=rec_off,
                       recording_screen_offset_unix=rec_off + self._exp_to_unix,
                       termination_reason=reason, n_ignored_stop_presses=ignored)
            if result.n_overflows:
                print(f"[recall] WARNING: {result.n_overflows} audio input overflow(s) "
                      f"in recall {block.recall_id} attempt {attempt}")
            if error or result.error:
                return self._fail(row, error or result.error, result, ctx)
            try:
                finalize_wav(partial, final)
            except RecallSaveError as e:
                return self._fail(row, str(e), result, ctx)
        except BaseException as exc:
            if recorder is not None and recorder.active:
                result = recorder.stop()
            quit_ = isinstance(exc, (RecallAbort, SystemExit, KeyboardInterrupt))
            row.update(
                recording_status=STATUS_INTERRUPTED if result is not None else STATUS_ABORTED,
                termination_reason="experimenter_quit" if quit_ else "exception",
                error_message="" if quit_ else f"{type(exc).__name__}: {exc}",
            )
            self._finish_row(row, result, ctx)
            try:
                save_attempt_row(row, self.recall_dir)
            except RecallSaveError as e:
                print(f"[recall] ERROR: could not save interrupted-attempt metadata: {e}")
            raise

        end, _ = self._flip(None, "RECALL_END", TRIG_RECALL_END)
        row.update(recording_status=STATUS_COMPLETED, audio_file=self._rel(final),
                   partial_file="", recall_screen_offset=end,
                   recall_screen_offset_unix=end + self._exp_to_unix)
        self._finish_row(row, result, ctx)
        self._save_completed_row(row, final)
        print(f"[recall] saved {final.name}: {result.duration_s:.1f} s, "
              f"{result.n_frames} samples, end={row['termination_reason']}")
        return None

    def _record_loop(self, recorder):
        """Recording screen until stop key / max duration / error.

        Returns (termination_reason, error_message_or_None, n_ignored_presses).
        """
        # KeyPress.rt (key-down time) is on keyboard.clock; presses before onset_kb are stale
        onset_kb = self.keyboard.clock.getTime()
        threshold = onset_kb + cfg.RECALL_MIN_DURATION
        max_frames = cfg.RECALL_MAX_DURATION * recorder.samplerate
        ignored = 0
        while True:
            self.screens.draw_recording()
            self.win.flip()
            if recorder.error:
                return "error", recorder.error, ignored
            if recorder.seconds_since_last_audio() > cfg.RECALL_STALL_TIMEOUT:
                return "error", (f"audio stopped arriving for more than "
                                 f"{cfg.RECALL_STALL_TIMEOUT:.1f} s (device disconnected?)"), ignored
            self._check_quit()
            for key in self.keyboard.getKeys(keyList=[cfg.RECALL_STOP_KEY, cfg.QUIT_KEY],
                                             waitRelease=True):
                if key.name == cfg.QUIT_KEY:
                    raise RecallAbort()
                if key.rt >= threshold:
                    return "participant_key", None, ignored
                if key.rt >= onset_kb:
                    ignored += 1
            if recorder.frames_captured >= max_frames:
                return "max_duration", None, ignored

    # ─── rows ───────────────────────────────────────────────────────────────

    def _block_context(self, block: RecallBlock, delayed: bool) -> Dict:
        completed = load_completed_trials(self.session_dir)
        done = [t for t in block.trials if t in completed]
        runs = {t: run_label(Path(completed[t]["_run_dir"]), self.session_dir) for t in done}
        split = len(set(runs.values())) > 1 or (
            self.is_resume and block.first_trial < self.first_trial <= block.last_trial)
        interrupted = split or delayed
        return {
            "completed": done,
            "runs": runs,
            "delayed": delayed,
            "is_resumed_block": split,
            "interruption_duration_s": (self.interruption_s if interrupted else 0.0),
            "trials_presented_this_run": sum(1 for t in done if runs[t] == self.run_id),
        }

    def _base_row(self, block, attempt, ctx) -> Dict:
        return {
            "subject_id": self.subject_id, "session_id": self.session_id,
            "run_id": self.run_id, "recall_id": block.recall_id, "attempt": attempt,
            "associated_trials": f"{block.first_trial}-{block.last_trial}",
            "block_first_trial": block.first_trial, "block_last_trial": block.last_trial,
            "completed_trials_in_block": ";".join(map(str, ctx["completed"])),
            "associated_stimulus_ids": ";".join(self.stimulus_ids[t - 1] for t in block.trials),
            "associated_trial_runs": _join(ctx["runs"].items()),
            "is_delayed_recall": ctx["delayed"],
            "is_resumed_block": ctx["is_resumed_block"],
            "interruption_duration_s": ctx["interruption_duration_s"],
            "trials_presented_this_run": ctx["trials_presented_this_run"],
            "sample_rate": cfg.RECALL_SAMPLE_RATE, "n_channels": cfg.RECALL_CHANNELS,
            "audio_format": cfg.RECALL_FORMAT, "audio_subtype": cfg.RECALL_SUBTYPE,
            "device_index": self.device.get("device_index"),
            "device_name": self.device.get("device_name"),
            "host_api": self.device.get("host_api", cfg.RECALL_HOST_API),
            "hardware_triggers_enabled": self.trigger_enabled,
        }

    def _finish_row(self, row, result, ctx) -> None:
        row["wall_clock_end"] = datetime.now().isoformat()
        if row.get("recall_screen_offset") is None:
            now = self.exp_clock.getTime()
            row.update(recall_screen_offset=now, recall_screen_offset_unix=now + self._exp_to_unix)
        onset_unix = row.get("recall_screen_onset_unix")
        if onset_unix is not None:
            offsets = self._video_offsets_unix(ctx["completed"])
            row["video_offsets_unix"] = _join((t, f"{u:.3f}") for t, u in offsets.items())
            row["retention_intervals_s"] = _join(
                (t, f"{onset_unix - u:.3f}") for t, u in offsets.items())
        if result is None:
            return
        p2e, p2u = self._perf_to_exp, self._perf_to_unix
        cs, ce = result.capture_start_perf, result.capture_end_perf
        row.update(
            recording_cmd_start=result.cmd_start_perf + p2e,
            recording_cmd_stop=result.cmd_stop_perf + p2e,
            audio_capture_start=None if cs is None else cs + p2e,
            audio_capture_end=None if ce is None else ce + p2e,
            audio_capture_start_unix=None if cs is None else cs + p2u,
            audio_capture_end_unix=None if ce is None else ce + p2u,
            timestamp_method=result.timestamp_method,
            recording_duration_s=result.duration_s,
            host_elapsed_s=result.host_elapsed_s,
            n_samples=result.n_frames, sample_rate=result.sample_rate,
            n_channels=result.channels, audio_subtype=result.subtype,
            input_latency_s=result.input_latency_s,
            n_overflows=result.n_overflows, n_callbacks=result.n_callbacks,
            header_auto_update=result.header_auto_update,
        )
        if row.get("device_index") is None and self._recorder is not None:
            row["device_index"] = self._recorder.device

    def _fail(self, row, error, result, ctx) -> str:
        reason = row.get("termination_reason")
        if reason and reason != "error":
            row["notes"] = f"stop requested by {reason}, then failed"
        row.update(recording_status=STATUS_FAILED, termination_reason="error",
                   error_message=error)
        self._finish_row(row, result, ctx)
        self._recorder = None  # a retry opens a fresh stream (e.g. after reconnecting)
        try:
            save_attempt_row(row, self.recall_dir)
        except RecallSaveError as e:
            error = f"{error}; metadata also not saved: {e}"
        return error

    def _save_completed_row(self, row, final: Path) -> None:
        """The WAV is final; retry the metadata until saved or the experimenter quits."""
        while True:
            try:
                where = save_attempt_row(row, self.recall_dir, wav_path=final)
                if where != "csv":
                    print(f"[recall] WARNING: metadata for {final.name} saved as sidecar JSON")
                return
            except RecallSaveError as e:
                msg = f"{e}\n(recording {final.name} is saved; only its metadata is missing)"
                if self._error_screen(msg) == "quit":
                    raise RecallAbort()

    def _write_skip(self, block: RecallBlock) -> None:
        ctx = self._block_context(block, delayed=False)
        row = self._base_row(block, "", ctx)
        now = datetime.now().isoformat()
        row.update(recording_status=STATUS_SKIPPED,
                   termination_reason="experimenter_skip_on_resume",
                   is_delayed_recall="", wall_clock_start=now, wall_clock_end=now,
                   notes="pending recall skipped via --pending-recall skip; not recorded")
        self._log("RECALL_SKIPPED")
        save_attempt_row(row, self.recall_dir)
        print(f"[recall] recall {block.recall_id} documented as SKIPPED")

    def _recover_metadata(self, rel: str) -> None:
        """Write a row for a finalized WAV that has none (see recall_saver.py)."""
        wav = self.session_dir / rel
        parsed = parse_wav_name(wav.name)
        if parsed is None or not wav.exists():
            return
        rid, attempt, _ = parsed
        sidecar = wav.with_name(wav.name + METADATA_FALLBACK_SUFFIX)
        row, source = {}, "wav header"
        if sidecar.exists():
            try:
                row = json.loads(sidecar.read_text(encoding="utf-8"))
                source = sidecar.name
            except (OSError, ValueError):
                pass
        info = sf.info(str(wav))
        wav_run = rel.split("/")[0].replace("run-", "") if rel.startswith("run-") else "1"
        row.update(
            subject_id=self.subject_id, session_id=self.session_id,
            run_id=row.get("run_id") or wav_run,
            recall_id=rid, attempt=attempt, recording_status=STATUS_RECOVERED,
            n_samples=info.frames, sample_rate=info.samplerate, n_channels=info.channels,
            audio_subtype=info.subtype, recording_duration_s=info.frames / info.samplerate,
            audio_file=rel,
            notes=f"metadata recovered in run {self.run_id} from {source}",
        )
        save_attempt_row(row, self.recall_dir)
        print(f"[recall] recovered metadata for {rel} ({source})")

    # ─── helpers ────────────────────────────────────────────────────────────

    def _default_recorder(self):
        index = self.device.get("device_index")
        if index is None:
            index = resolve_input_device(cfg.RECALL_DEVICE, cfg.RECALL_HOST_API)
        return AudioRecorder(
            device=index, samplerate=cfg.RECALL_SAMPLE_RATE, channels=cfg.RECALL_CHANNELS,
            subtype=cfg.RECALL_SUBTYPE, blocksize=cfg.RECALL_BLOCKSIZE,
            latency=cfg.RECALL_LATENCY,
            extra_settings=extra_settings_for(index, cfg.RECALL_WASAPI_AUTO_CONVERT),
        )

    def _get_recorder(self):
        if self._recorder is None:
            self._recorder = self._recorder_factory()
        return self._recorder

    def _sync_clocks(self) -> None:
        """Offsets host perf_counter -> experiment clock / wall clock."""
        p0 = time.perf_counter()
        exp_t = self.exp_clock.getTime()
        unix_t = time.time()
        p = (p0 + time.perf_counter()) / 2
        self._perf_to_exp = exp_t - p
        self._perf_to_unix = unix_t - p
        self._exp_to_unix = unix_t - exp_t

    def _video_offsets_unix(self, trials) -> Dict[int, float]:
        offsets = {t: u for t, u in self.prior_offsets_unix.items() if t in trials}
        for r in self.event_log:
            if r.get("event") == "VIDEO_OFFSET" and r.get("trial_id") in trials:
                offsets[r["trial_id"]] = r["global_time"] + self.exp_clock_zero_unix
        return dict(sorted(offsets.items()))

    def _rel(self, path: Path) -> str:
        return path.relative_to(self.session_dir).as_posix()

    def _log(self, name, global_time=None, flip_time=None) -> float:
        if global_time is None:
            log_event(self.event_log, None, name, self.exp_clock, flip_time=flip_time)
            return self.event_log[-1]["global_time"]
        self.event_log.append({"trial_id": None, "event": name,
                               "global_time": round(global_time, 6), "flip_time": None})
        return global_time

    def _flip(self, draw, event_name, trigger):
        if draw is not None:
            draw()
        if trigger is not None and self.trigger_enabled:
            self.win.callOnFlip(send_trigger, self.lj, trigger)
        flip_time = self.win.flip()
        return self._log(event_name, flip_time=flip_time), flip_time

    def _check_quit(self) -> None:
        if self.keyboard.getKeys(keyList=[cfg.QUIT_KEY], waitRelease=False):
            raise RecallAbort()

    def _wait_for_key(self, key, draw) -> None:
        self.keyboard.clearEvents()
        while True:
            draw()
            self.win.flip()
            names = {k.name for k in self.keyboard.getKeys(keyList=[key, cfg.QUIT_KEY],
                                                           waitRelease=False)}
            if cfg.QUIT_KEY in names:
                raise RecallAbort()
            if key in names:
                return

    def _error_screen(self, message) -> str:
        """Experimenter-facing: RECALL_RETRY_KEY -> "retry", QUIT_KEY -> "quit"."""
        self.screens.error.text = cfg.RECALL_ERROR_TEXT.format(error=message)
        self.keyboard.clearEvents()
        while True:
            self.screens.error.draw()
            self.win.flip()
            names = {k.name for k in self.keyboard.getKeys(
                keyList=[cfg.RECALL_RETRY_KEY, cfg.QUIT_KEY], waitRelease=False)}
            if cfg.QUIT_KEY in names:
                return "quit"
            if cfg.RECALL_RETRY_KEY in names:
                self._log("RECALL_RETRY_REQUESTED")
                return "retry"
