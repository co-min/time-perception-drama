"""
Tests for the free-recall feature (function/audio, recall_saver, run_recall,
recall parts of resume_state, main.py integration).

No microphone or display is used: FakeStream stands in for
sounddevice.InputStream (a thread delivers sine-wave blocks in real time to
the real AudioRecorder, writer thread and soundfile), FakeWin / FakeKeyboard
replace the PsychoPy window and keyboard, and Participant presses keys from
the flip hook. Everything is written to temp dirs; data/ is fingerprinted
before and after the module and must be unchanged.

Usage:
    python -m unittest function.tests.test_recall -v
"""

import csv
import functools
import json
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np
import soundfile as sf
from psychopy import core

from function.audio import device_check
from function.audio.device_check import DeviceCheckError, resolve_input_device, run_preflight
from function.audio.recorder import TS_METHOD_ADC, TS_METHOD_CALLBACK, AudioRecorder, RecorderError
from function.config import settings as cfg
from function.io import recall_saver
from function.io.event_logger import log_event
from function.io.recall_saver import (
    FIELDNAMES, RecallSaveError, append_recall_row, final_wav_name, finalize_wav,
    parse_wav_name, partial_wav_name, read_recall_rows, recall_stem, save_attempt_row,
)
from function.io.resume_state import (
    ResumeError, next_recall_attempt, plan_resume, save_stimulus_order, scan_recall_state,
)
from function.io.session_saver import save_session_info
from function.io.trial_saver import FIELDNAMES as TRIAL_FIELDNAMES, append_trial_row
from function.phases import run_recall
from function.phases.data_loader import load_video_paths
from function.phases.recall_schedule import is_break_due, recall_blocks, recall_due_after

SR = 16000
BLOCK = 160  # 10 ms


def fingerprint(root: Path) -> dict:
    return {str(p.relative_to(root)): (p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*")) if p.is_file()}


def setUpModule():
    global DATA_BEFORE
    DATA_BEFORE = fingerprint(cfg.DATA_DIR) if cfg.DATA_DIR.exists() else {}


def tearDownModule():
    after = fingerprint(cfg.DATA_DIR) if cfg.DATA_DIR.exists() else {}
    assert after == DATA_BEFORE, "data/ was modified by the recall tests!"
    print("\n[test_recall] data/ unchanged")


def sine(start, n, channels=1):
    idx = np.arange(start, start + n)
    x = (0.3 * 32767 * np.sin(2 * np.pi * 440 * idx / SR)).astype(np.int16)
    return np.repeat(x[:, None], channels, axis=1)


# ─── fakes ───────────────────────────────────────────────────────────────────

class FakeStream:
    """sounddevice.InputStream stand-in. behaviour keys:
    fail_open, silent (no callbacks), zeros, stall_after (blocks), overflow_every,
    no_adc."""

    def __init__(self, *, samplerate, channels, blocksize, callback, behaviour=None, **kw):
        self.b = behaviour or {}
        if self.b.get("fail_open"):
            raise RuntimeError("PortAudio: Device unavailable")
        self.sr, self.ch, self.cb = samplerate, channels, callback
        self.block = blocksize or BLOCK
        self.latency = 0.012
        self._stop = threading.Event()
        self._thread = None

    def start(self):
        self._t0 = time.perf_counter()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        n = 0
        while not self._stop.is_set():
            if self.b.get("silent") or n >= self.b.get("stall_after", 1 << 30):
                time.sleep(0.005)
                continue
            delay = self._t0 + (n + 1) * self.block / self.sr - time.perf_counter()
            if delay > 0:
                time.sleep(delay)
            if self._stop.is_set():
                break
            data = sine(n * self.block, self.block, self.ch)
            if self.b.get("zeros"):
                data = np.zeros_like(data)
            adc = 0.0 if self.b.get("no_adc") else self._t0 + n * self.block / self.sr
            every = self.b.get("overflow_every")
            self.cb(data, self.block,
                    SimpleNamespace(currentTime=time.perf_counter(), inputBufferAdcTime=adc),
                    SimpleNamespace(input_overflow=bool(every) and (n + 1) % every == 0))
            n += 1

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join()

    def close(self):
        pass


def stream_factory(**behaviour):
    return lambda **kw: FakeStream(behaviour=behaviour, **kw)


def make_recorder(**behaviour):
    return AudioRecorder(device=0, samplerate=SR, channels=1, subtype="PCM_16",
                         blocksize=BLOCK, stream_factory=stream_factory(**behaviour))


class FakeWin:
    def __init__(self):
        self._calls, self.on_flip, self.closed, self.n_flips = [], None, False, 0

    def callOnFlip(self, fn, *a, **k):
        self._calls.append((fn, a, k))

    def flip(self):
        t = time.perf_counter()
        calls, self._calls = self._calls, []
        for fn, a, k in calls:
            fn(*a, **k)
        self.n_flips += 1
        if self.n_flips > 20000:  # a stuck screen loop fails the test instead of hanging
            raise RuntimeError("FakeWin: too many flips")
        if self.on_flip:
            self.on_flip()
        time.sleep(0.002)
        return t

    def close(self):
        self.closed = True


class FakeKey:
    def __init__(self, name, rt, released):
        self.name, self.rt, self.released = name, rt, released
        self.duration = 0.05 if released else None


class FakeKeyboard:
    """Mirrors KeyboardDevice.getKeys: waitRelease=True returns only released
    presses, waitRelease=False only presses still held."""

    def __init__(self):
        self.clock = core.Clock()
        self.pending = []

    def press(self, name, released=True, rt=None):
        self.pending.append(FakeKey(name, self.clock.getTime() if rt is None else rt, released))

    def getKeys(self, keyList=None, waitRelease=True, clear=True, ignoreKeys=None):
        out = [k for k in self.pending
               if (not keyList or k.name in keyList) and k.released == waitRelease]
        if clear:
            self.pending = [k for k in self.pending if all(k is not o for o in out)]
        return out

    def clearEvents(self, eventType=None):
        self.pending = []


class CapturingScreens(run_recall.RecallScreens):
    last = None

    def __init__(self, win):
        super().__init__(win)
        CapturingScreens.last = self


class Participant:
    """Scripted participant + experimenter, driven from FakeWin.flip.

    Screen is detected from which (mocked) stimulus was drawn this frame.
    stop_after     : seconds into the recording screen to press+release SPACE
    early_press_at : also press+release SPACE this early (should be ignored)
    stale_release  : inject a released SPACE whose key-down predates the screen
    quit_recording : {recall_start_count} -> press ESC on that recording screen
    error_actions  : keys pressed on successive error screens ("r" / "escape")
    hold_never_release : press SPACE on the recording screen but never release
    """

    def __init__(self, kb, event_log, stop_after=0.12, early_press_at=None,
                 stale_release=False, quit_recording=(), error_actions=(),
                 hold_never_release=False):
        self.kb, self.log = kb, event_log
        self.stop_after, self.early_press_at = stop_after, early_press_at
        self.stale_release, self.quit_recording = stale_release, set(quit_recording)
        self.error_actions = list(error_actions)
        self.hold_never_release = hold_never_release
        self.screen, self.frames, self.t_enter, self.done = None, 0, 0.0, set()
        self.counts = {}

    def _current_screen(self):
        s = CapturingScreens.last
        if s is None:
            return None
        now = {"instruction": s.instruction.draw.call_count,
               "recording": s.indicator.draw.call_count,
               "error": s.error.draw.call_count}
        changed = [k for k, v in now.items() if v != self.counts.get(k, 0)]
        self.counts = now
        return changed[0] if changed else "blank"

    def __call__(self):
        screen = self._current_screen()
        if screen != self.screen:
            self.screen, self.frames, self.t_enter, self.done = screen, 0, time.perf_counter(), set()
        self.frames += 1
        elapsed = time.perf_counter() - self.t_enter
        n_recall = sum(1 for r in self.log if r["event"] == "RECALL_START")
        if screen == "instruction" and self.frames == 2:
            self.kb.press(cfg.RECALL_START_KEY, released=False)
        elif screen == "recording":
            if self.stale_release and "stale" not in self.done:
                self.kb.press(cfg.RECALL_STOP_KEY, released=True, rt=self.kb.clock.getTime() - 1.0)
                self.done.add("stale")
            if n_recall in self.quit_recording and elapsed > 0.05 and "quit" not in self.done:
                self.kb.press(cfg.QUIT_KEY, released=False)
                self.done.add("quit")
            if self.early_press_at is not None and elapsed >= self.early_press_at \
                    and "early" not in self.done:
                self.kb.press(cfg.RECALL_STOP_KEY, released=True)
                self.done.add("early")
            if self.stop_after is not None and elapsed >= self.stop_after \
                    and "stop" not in self.done:
                self.kb.press(cfg.RECALL_STOP_KEY, released=not self.hold_never_release)
                self.done.add("stop")
        elif screen == "error" and self.frames == 2 and self.error_actions:
            key = self.error_actions.pop(0)
            self.kb.press(cfg.QUIT_KEY if key == "escape" else key, released=False)


RECALL_TEST_SETTINGS = dict(
    RECALL_ENABLED=True, RECALL_MIN_DURATION=0.05, RECALL_MAX_DURATION=5.0,
    RECALL_SAMPLE_RATE=SR, RECALL_BLOCKSIZE=BLOCK, RECALL_CAPTURE_START_TIMEOUT=0.4,
    RECALL_STALL_TIMEOUT=0.3, RECALL_TRIGGER_ENABLED=False, BREAK_INTERVAL=10,
    RECALL_WASAPI_AUTO_CONVERT=False,
)


def fake_quit():
    raise SystemExit("core.quit")


class RecallEnvMixin:
    """Patches settings, PsychoPy visual/core/event and LabJack in run_recall."""

    settings = RECALL_TEST_SETTINGS

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="recall_test_"))
        self.triggers = []
        fake_visual = mock.MagicMock()
        fake_visual.TextStim.side_effect = lambda *a, **k: mock.MagicMock()
        fake_visual.Circle.side_effect = lambda *a, **k: mock.MagicMock()
        self.fake_event = mock.MagicMock()
        self._patches = [mock.patch.object(cfg, k, v) for k, v in self.settings.items()] + [
            mock.patch.object(run_recall, "visual", fake_visual),
            mock.patch.object(run_recall, "core", mock.MagicMock(quit=fake_quit)),
            mock.patch.object(run_recall, "event", self.fake_event),
            mock.patch.object(run_recall, "RecallScreens", CapturingScreens),
            mock.patch.object(run_recall, "send_trigger",
                              side_effect=lambda h, code: self.triggers.append(code)),
        ]
        for p in self._patches:
            p.start()
        CapturingScreens.last = None

    def tearDown(self):
        for p in reversed(self._patches):
            p.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)


def synthetic_ids(n=60):
    themes = ["history", "space", "wildlife"]
    return [f"type{1 + i % 2}/{themes[i % 3]}/vid_{i + 1:02d}" for i in range(n)]


def trial_row(trial, ids):
    typ, theme, stem = ids[trial - 1].split("/")
    return {"trial": trial, "video": stem + ".mp4", "type": typ, "theme": theme,
            "response": "short", "rt": 1.0, "stimulus_id": ids[trial - 1],
            "task_mode": "time_only"}


def make_recall_session(root, ids, n_completed, recall_enabled=True, interval=10):
    d = root / "sub-t" / "ses-1"
    d.mkdir(parents=True)
    info = dict(n_trials=len(ids), task_mode="time_only", break_interval=interval)
    if recall_enabled is not None:
        info["recall_enabled"] = recall_enabled
    save_session_info(d, **info)
    save_stimulus_order(ids, d)
    for t in range(1, n_completed + 1):
        append_trial_row(trial_row(t, ids), d)
    return d


def write_wav(path, seconds=0.2):
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(str(path), sine(0, int(SR * seconds)), SR, subtype="PCM_16")


def read_csv(path):
    with open(path, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


# ─── schedule ────────────────────────────────────────────────────────────────

def simulate_flow(n_trials, interval):
    """Order of trials (T), recalls (R) and breaks (B) as main.py runs them."""
    seq = []
    for t in range(1, n_trials + 1):
        seq.append(("T", t))
        block = recall_due_after(t, n_trials, interval)
        if block:
            seq.append(("R", block.recall_id))
        if is_break_due(t, n_trials, interval):
            seq.append(("B", t))
    return seq


class TestSchedule(unittest.TestCase):
    def test_sixty_trials(self):
        blocks = recall_blocks(60, 10)
        self.assertEqual([(b.first_trial, b.last_trial) for b in blocks],
                         [(1, 10), (11, 20), (21, 30), (31, 40), (41, 50), (51, 60)])
        seq = simulate_flow(60, 10)
        self.assertEqual(sum(1 for k, _ in seq if k == "R"), 6)
        self.assertEqual(sum(1 for k, _ in seq if k == "B"), 5)
        for i, (kind, val) in enumerate(seq):
            if kind == "R":
                self.assertEqual(seq[i - 1], ("T", val * 10))       # right after the block
                if val < 6:
                    self.assertEqual(seq[i + 1], ("B", val * 10))   # right before its break
        self.assertEqual(seq[-1], ("R", 6))                          # recall 6 -> ending

    def test_recall_after_trials(self):
        due = [t for t in range(1, 61) if recall_due_after(t, 60, 10)]
        self.assertEqual(due, [10, 20, 30, 40, 50, 60])

    def test_partial_final_block(self):
        blocks = recall_blocks(62, 10)
        self.assertEqual(len(blocks), 7)
        self.assertEqual((blocks[-1].first_trial, blocks[-1].last_trial), (61, 62))
        seq = simulate_flow(62, 10)
        self.assertEqual(sum(1 for k, _ in seq if k == "B"), 6)

    def test_breaks_unchanged(self):
        self.assertEqual([t for t in range(1, 61) if is_break_due(t, 60, 10)],
                         [10, 20, 30, 40, 50])


# ─── recorder ────────────────────────────────────────────────────────────────

class TestRecorder(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="recorder_test_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def record(self, seconds=0.3, **behaviour):
        rec = make_recorder(**behaviour)
        path = self.tmp / "a.partial.wav"
        rec.start(path)
        time.sleep(seconds)
        return rec, rec.stop(), path

    def test_wav_samples_and_duration(self):
        rec, res, path = self.record(0.3)
        self.assertIsNone(res.error)
        self.assertGreater(res.n_frames, 0)
        self.assertEqual(res.n_frames % BLOCK, 0)
        self.assertAlmostEqual(res.duration_s, res.n_frames / SR)
        self.assertGreater(res.host_elapsed_s, 0.25)
        info = sf.info(str(path))
        self.assertEqual((info.frames, info.samplerate, info.channels, info.subtype),
                         (res.n_frames, SR, 1, "PCM_16"))
        data, _ = sf.read(str(path), dtype="int16", always_2d=True)
        np.testing.assert_array_equal(data, sine(0, res.n_frames))

    def test_capture_timestamps(self):
        _, res, _ = self.record(0.2)
        self.assertEqual(res.timestamp_method, TS_METHOD_ADC)
        self.assertGreaterEqual(res.capture_start_perf, res.cmd_start_perf)
        self.assertLessEqual(res.capture_end_perf, res.cmd_stop_perf + 1e-3)
        self.assertAlmostEqual(res.capture_end_perf - res.capture_start_perf,
                               res.n_frames / SR, delta=0.02)

    def test_callback_timestamp_fallback(self):
        _, res, _ = self.record(0.1, no_adc=True)
        self.assertEqual(res.timestamp_method, TS_METHOD_CALLBACK)
        self.assertEqual(res.input_latency_s, 0.012)

    def test_overflows_counted(self):
        _, res, _ = self.record(0.3, overflow_every=5)
        self.assertGreaterEqual(res.n_overflows, 4)

    def test_never_overwrites(self):
        path = self.tmp / "exists.wav"
        write_wav(path)
        before = path.read_bytes()
        with self.assertRaises(RecorderError):
            make_recorder().start(path)
        self.assertEqual(path.read_bytes(), before)

    def test_open_failure(self):
        rec = make_recorder(fail_open=True)
        with self.assertRaisesRegex(RecorderError, "Device unavailable"):
            rec.start(self.tmp / "x.partial.wav")
        self.assertFalse(rec.active)

    def test_partial_file_readable_during_recording(self):
        """Header auto-update: a crash mid-recording still leaves a valid WAV."""
        rec = make_recorder()
        path = self.tmp / "crash.partial.wav"
        rec.start(path)
        time.sleep(0.25)
        try:
            info = sf.info(str(path))
            if rec._header_auto_update:
                self.assertGreater(info.frames, 0)
        finally:
            rec.stop()

    def test_callback_does_not_block_on_slow_disk(self):
        rec = make_recorder()
        path = self.tmp / "slow.partial.wav"
        rec.start(path)
        real_write = rec._file.write
        rec._file.write = lambda b: (time.sleep(0.05), real_write(b))
        time.sleep(0.2)
        self.assertGreaterEqual(rec.frames_captured, 0.15 * SR)  # capture kept pace
        res = rec.stop()
        self.assertEqual(res.n_frames, rec.frames_captured)


# ─── device check / preflight ────────────────────────────────────────────────

def fake_sd():
    apis = [{"name": "MME", "default_input_device": 0},
            {"name": "Windows WASAPI", "default_input_device": 2}]
    devs = [
        {"name": "Mic A (MME)", "hostapi": 0, "max_input_channels": 2},
        {"name": "Speakers", "hostapi": 1, "max_input_channels": 0},
        {"name": "Mic A (WASAPI)", "hostapi": 1, "max_input_channels": 2},
        {"name": "USB Mic B", "hostapi": 1, "max_input_channels": 1},
    ]
    return SimpleNamespace(
        query_hostapis=lambda i=None: apis if i is None else apis[i],
        query_devices=lambda i=None: devs if i is None else devs[i],
        default=SimpleNamespace(device=[0, 1]),
    )


class TestDeviceCheck(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(device_check, "sd", fake_sd())
        p.start()
        self.addCleanup(p.stop)

    def test_default_of_host_api(self):
        self.assertEqual(resolve_input_device(None, "Windows WASAPI"), 2)

    def test_name_substring(self):
        self.assertEqual(resolve_input_device("usb mic", "Windows WASAPI"), 3)

    def test_ambiguous_name(self):
        with self.assertRaisesRegex(DeviceCheckError, "matched 2"):
            resolve_input_device("mic", "Windows WASAPI")

    def test_index_on_wrong_host_api(self):
        with self.assertRaisesRegex(DeviceCheckError, "not a Windows WASAPI device"):
            resolve_input_device(0, "Windows WASAPI")

    def test_output_only_device(self):
        with self.assertRaisesRegex(DeviceCheckError, "no input channels"):
            resolve_input_device(1, "Windows WASAPI")

    def test_missing_host_api(self):
        with self.assertRaisesRegex(DeviceCheckError, "not found"):
            resolve_input_device(None, "ASIO")


class TestPreflight(unittest.TestCase):
    def run_pf(self, **behaviour):
        with mock.patch.object(device_check, "resolve_input_device", return_value=0), \
             mock.patch.object(device_check, "check_settings"), \
             mock.patch.object(device_check, "device_info",
                               return_value={"device_index": 0, "device_name": "Fake",
                                             "host_api": "Windows WASAPI"}):
            return run_preflight(
                samplerate=SR, duration=0.2, playback_test=False,
                recorder_factory=functools.partial(
                    AudioRecorder, stream_factory=stream_factory(**behaviour)))

    def test_ok(self):
        report = self.run_pf()
        self.assertGreater(report["preflight_peak"], 0.2)
        self.assertEqual(report["preflight_overflows"], 0)

    def test_digital_silence(self):
        with self.assertRaisesRegex(DeviceCheckError, "digital silence"):
            self.run_pf(zeros=True)

    def test_no_audio(self):
        with self.assertRaisesRegex(DeviceCheckError, "not delivering audio"):
            self.run_pf(silent=True)

    def test_open_failure(self):
        with self.assertRaisesRegex(DeviceCheckError, "Device unavailable"):
            self.run_pf(fail_open=True)


# ─── saver ───────────────────────────────────────────────────────────────────

class TestSaver(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="saver_test_"))

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_names(self):
        stem = recall_stem("001", "001", 1)
        self.assertEqual(final_wav_name(stem, 1), "sub-001_ses-001_recall-01.wav")
        self.assertEqual(final_wav_name(stem, 2), "sub-001_ses-001_recall-01_attempt-02.wav")
        self.assertEqual(partial_wav_name(stem, 3),
                         "sub-001_ses-001_recall-01_attempt-03.partial.wav")
        self.assertEqual(parse_wav_name("sub-001_ses-001_recall-01.wav"), (1, 1, False))
        self.assertEqual(parse_wav_name("sub-a_b_ses-1_recall-12_attempt-02.wav"), (12, 2, False))
        self.assertEqual(parse_wav_name("sub-1_ses-1_recall-03_attempt-01.partial.wav"),
                         (3, 1, True))
        self.assertIsNone(parse_wav_name("notes.wav"))

    def test_finalize_never_overwrites(self):
        partial, final = self.tmp / "p.partial.wav", self.tmp / "f.wav"
        write_wav(partial, 0.1)
        write_wav(final, 0.3)
        before = final.read_bytes()
        with self.assertRaises(RecallSaveError):
            finalize_wav(partial, final)
        self.assertEqual(final.read_bytes(), before)
        self.assertTrue(partial.exists())

    def test_finalize(self):
        partial, final = self.tmp / "p.partial.wav", self.tmp / "f.wav"
        write_wav(partial)
        finalize_wav(partial, final)
        self.assertFalse(partial.exists())
        self.assertTrue(final.exists())

    def test_rows_append(self):
        append_recall_row({"recall_id": 1, "attempt": 1, "is_delayed_recall": False}, self.tmp)
        append_recall_row({"recall_id": 2, "attempt": 1, "audio_file": None}, self.tmp)
        rows = read_recall_rows(self.tmp)
        self.assertEqual([r["recall_id"] for r in rows], ["1", "2"])
        self.assertEqual(list(rows[0]), FIELDNAMES)

    def test_metadata_fallback_json(self):
        wav = self.tmp / "sub-1_ses-1_recall-01.wav"
        write_wav(wav)
        with mock.patch.object(recall_saver, "append_recall_row", side_effect=OSError("disk")), \
             mock.patch.object(recall_saver.time, "sleep"):
            where = save_attempt_row({"recall_id": 1, "attempt": 1}, self.tmp, wav_path=wav)
        self.assertEqual(where, "fallback_json")
        self.assertTrue((self.tmp / (wav.name + ".metadata.json")).exists())

    def test_metadata_unsavable(self):
        with mock.patch.object(recall_saver, "append_recall_row", side_effect=OSError("disk")), \
             mock.patch.object(recall_saver.time, "sleep"):
            with self.assertRaises(RecallSaveError):
                save_attempt_row({"recall_id": 1}, self.tmp)


# ─── RecallController (screens + recording + saving) ─────────────────────────

class TestRecallController(RecallEnvMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.ids = synthetic_ids()
        self.session = make_recall_session(self.tmp, self.ids, n_completed=10)
        self.win, self.kb, self.event_log = FakeWin(), FakeKeyboard(), []
        self.exp_clock = core.Clock()
        for t in range(1, 11):  # what play_video logs
            log_event(self.event_log, t, "VIDEO_OFFSET", self.exp_clock)

    def controller(self, recorders=None, participant=None, **kw):
        recorders = list(recorders or [make_recorder()])
        ctrl = run_recall.RecallController(
            win=self.win, keyboard=self.kb, out_dir=kw.pop("out_dir", self.session),
            session_dir=self.session, subject_id="t", session_id="1",
            stimulus_ids=self.ids, lj_handle=None, event_log=self.event_log,
            exp_clock=self.exp_clock,
            device_report={"device_index": 0, "device_name": "Fake Mic",
                           "host_api": "Windows WASAPI"},
            recorder_factory=lambda: recorders.pop(0) if len(recorders) > 1 else recorders[0],
            **kw)
        self.participant = participant or Participant(self.kb, self.event_log)
        self.win.on_flip = self.participant
        return ctrl

    def rows(self, d=None):
        return read_csv((d or self.session) / "recall" / "recall_metadata.csv")

    def events(self):
        return [r["event"] for r in self.event_log if r["trial_id"] is None]

    def t(self, name):
        return next(r["global_time"] for r in self.event_log if r["event"] == name)

    def test_completed_recall(self):
        self.controller().after_trial(10)
        wav = self.session / "recall" / "sub-t_ses-1_recall-01.wav"
        self.assertTrue(wav.exists())
        self.assertEqual(list((self.session / "recall").glob("*.partial.wav")), [])
        (row,) = self.rows()
        info = sf.info(str(wav))
        self.assertEqual(row["recording_status"], "completed")
        self.assertEqual(row["termination_reason"], "participant_key")
        self.assertEqual(row["audio_file"], "recall/sub-t_ses-1_recall-01.wav")
        self.assertEqual(int(row["n_samples"]), info.frames)
        self.assertAlmostEqual(float(row["recording_duration_s"]), info.frames / SR, places=5)
        self.assertEqual(row["associated_trials"], "1-10")
        self.assertEqual(row["associated_stimulus_ids"].split(";"), self.ids[:10])
        self.assertEqual(row["completed_trials_in_block"], ";".join(map(str, range(1, 11))))
        self.assertEqual((row["is_delayed_recall"], row["is_resumed_block"]), ("False", "False"))
        self.assertEqual(row["trials_presented_this_run"], "10")
        self.assertEqual(row["device_name"], "Fake Mic")
        self.assertEqual(row["timestamp_method"], TS_METHOD_ADC)
        self.assertEqual(len(row["retention_intervals_s"].split(";")), 10)
        self.assertTrue(all(float(v.split(":")[1]) >= 0
                            for v in row["retention_intervals_s"].split(";")))
        self.assertEqual(self.triggers, [])  # RECALL_TRIGGER_ENABLED False
        self.assertTrue((self.session / "recall" / "clock_reference.json").exists())
        self.fake_event.clearEvents.assert_called()  # 'p' during recall cannot leak

    def test_event_order(self):
        self.controller().after_trial(10)
        self.assertEqual(self.events(), [
            "RECALL_START", "RECORDING_CMD_START", "AUDIO_CAPTURE_START", "RECORDING_START",
            "RECORDING_END", "RECORDING_CMD_STOP", "AUDIO_CAPTURE_END", "RECALL_END"])
        t = self.t
        self.assertLess(t("RECALL_START"), t("RECORDING_CMD_START"))
        self.assertLessEqual(t("RECORDING_CMD_START"), t("AUDIO_CAPTURE_START") + 1e-4)
        self.assertLess(t("AUDIO_CAPTURE_START"), t("RECORDING_START"))
        self.assertLess(t("RECORDING_START"), t("RECORDING_END"))
        self.assertLess(t("RECORDING_END"), t("RECORDING_CMD_STOP"))
        self.assertLessEqual(t("AUDIO_CAPTURE_END"), t("RECORDING_CMD_STOP") + 1e-3)
        self.assertLess(t("RECORDING_CMD_STOP"), t("RECALL_END"))
        (row,) = self.rows()
        self.assertAlmostEqual(float(row["recall_screen_onset"]), t("RECALL_START"), places=5)
        self.assertAlmostEqual(float(row["recording_screen_onset"]), t("RECORDING_START"), places=5)
        self.assertAlmostEqual(float(row["recall_screen_offset"]), t("RECALL_END"), places=5)
        flips = [r for r in self.event_log if r["event"] in
                 ("RECALL_START", "RECORDING_START", "RECORDING_END", "RECALL_END")]
        self.assertTrue(all(r["flip_time"] is not None for r in flips))

    def test_triggers_when_enabled(self):
        with mock.patch.object(cfg, "RECALL_TRIGGER_ENABLED", True):
            self.controller().after_trial(10)
        self.assertEqual(self.triggers, [60, 61, 62, 63])

    def test_no_recall_mid_block(self):
        ctrl = self.controller()
        for t in range(1, 10):
            ctrl.after_trial(t)
        self.assertEqual(self.events(), [])

    def test_min_duration_ignores_early_press(self):
        with mock.patch.object(cfg, "RECALL_MIN_DURATION", 0.3):
            self.controller(participant=Participant(self.kb, self.event_log, stop_after=0.4,
                                                    early_press_at=0.05)).after_trial(10)
        (row,) = self.rows()
        self.assertEqual(row["n_ignored_stop_presses"], "1")
        self.assertGreaterEqual(self.t("RECORDING_END") - self.t("RECORDING_START"), 0.3)

    def test_held_start_key_release_ignored(self):
        self.controller(participant=Participant(self.kb, self.event_log, stop_after=0.25,
                                                stale_release=True)).after_trial(10)
        (row,) = self.rows()
        self.assertEqual(row["n_ignored_stop_presses"], "0")
        self.assertGreaterEqual(self.t("RECORDING_END") - self.t("RECORDING_START"), 0.25)

    def test_held_stop_key_without_release_does_not_stop(self):
        with mock.patch.object(cfg, "RECALL_MAX_DURATION", 0.4):
            self.controller(participant=Participant(
                self.kb, self.event_log, stop_after=0.1, hold_never_release=True)).after_trial(10)
        self.assertEqual(self.rows()[0]["termination_reason"], "max_duration")

    def test_max_duration(self):
        with mock.patch.object(cfg, "RECALL_MAX_DURATION", 0.3):
            self.controller(participant=Participant(self.kb, self.event_log,
                                                    stop_after=None)).after_trial(10)
        (row,) = self.rows()
        self.assertEqual(row["termination_reason"], "max_duration")
        n = int(row["n_samples"])
        self.assertGreaterEqual(n, 0.3 * SR)
        self.assertLess(n, 0.3 * SR + 10 * BLOCK)

    def test_overflow_reported(self):
        self.controller(recorders=[make_recorder(overflow_every=3)]).after_trial(10)
        self.assertGreater(int(self.rows()[0]["n_overflows"]), 0)
        self.assertEqual(self.rows()[0]["recording_status"], "completed")

    def test_open_error_then_retry(self):
        self.controller(
            recorders=[make_recorder(fail_open=True), make_recorder()],
            participant=Participant(self.kb, self.event_log, error_actions=["r"]),
        ).after_trial(10)
        rows = self.rows()
        self.assertEqual([(r["attempt"], r["recording_status"]) for r in rows],
                         [("1", "failed"), ("2", "completed")])
        self.assertIn("Device unavailable", rows[0]["error_message"])
        self.assertEqual(rows[1]["audio_file"], "recall/sub-t_ses-1_recall-01_attempt-02.wav")
        self.assertEqual(self.events().count("RECALL_START"), 1)
        self.assertIn("RECALL_RETRY", self.events())

    def test_no_audio_then_quit(self):
        ctrl = self.controller(
            recorders=[make_recorder(silent=True)],
            participant=Participant(self.kb, self.event_log, error_actions=["escape"]))
        with self.assertRaises(SystemExit):
            ctrl.after_trial(10)
        (row,) = self.rows()
        self.assertEqual(row["recording_status"], "failed")
        self.assertIn("no audio from the microphone", row["error_message"])
        self.assertNotIn("RECORDING_START", self.events())  # indicator never shown
        self.assertTrue(self.win.closed)

    def test_stall_keeps_partial_and_retries(self):
        self.controller(
            recorders=[make_recorder(stall_after=10), make_recorder()],
            participant=Participant(self.kb, self.event_log, stop_after=1.5,
                                    error_actions=["r"]),
        ).after_trial(10)
        rows = self.rows()
        self.assertEqual([r["recording_status"] for r in rows], ["failed", "completed"])
        self.assertIn("audio stopped arriving", rows[0]["error_message"])
        partial = self.session / rows[0]["partial_file"]
        self.assertTrue(partial.exists())
        self.assertEqual(sf.info(str(partial)).frames, 10 * BLOCK)

    def test_quit_during_recording_keeps_partial(self):
        ctrl = self.controller(participant=Participant(self.kb, self.event_log, stop_after=None,
                                                       quit_recording={1}))
        with self.assertRaises(SystemExit):
            ctrl.after_trial(10)
        (row,) = self.rows()
        self.assertEqual((row["recording_status"], row["termination_reason"]),
                         ("interrupted", "experimenter_quit"))
        partial = self.session / row["partial_file"]
        self.assertGreater(sf.info(str(partial)).frames, 0)
        self.assertEqual(int(row["n_samples"]), sf.info(str(partial)).frames)

    def test_attempt_numbers_continue_across_runs(self):
        write_wav(self.session / "recall" / "sub-t_ses-1_recall-01_attempt-01.partial.wav")
        run2 = self.session / "run-2"
        run2.mkdir()
        self.controller(out_dir=run2, is_resume=True, first_trial=11).run_recall(
            recall_blocks(60, 10)[0], delayed=True)
        (row,) = self.rows(run2)
        self.assertEqual((row["attempt"], row["run_id"], row["is_delayed_recall"]),
                         ("2", "2", "True"))
        self.assertTrue((run2 / "recall" / "sub-t_ses-1_recall-01_attempt-02.wav").exists())
        self.assertEqual(row["trials_presented_this_run"], "0")

    def test_skip_pending(self):
        run2 = self.session / "run-2"
        run2.mkdir()
        self.controller(out_dir=run2, is_resume=True, first_trial=11).resolve_pending(
            {"pending_recalls": [1], "pending_recall_action": "skip"})
        (row,) = self.rows(run2)
        self.assertEqual((row["recording_status"], row["termination_reason"]),
                         ("skipped", "experimenter_skip_on_resume"))
        self.assertEqual(list((run2 / "recall").glob("*.wav")), [])
        self.assertEqual(scan_recall_state(self.session)[1]["status"], "skipped")
        self.assertIn("RECALL_SKIPPED", self.events())

    def test_metadata_recovery(self):
        wav = self.session / "recall" / "sub-t_ses-1_recall-01.wav"
        write_wav(wav, 0.5)
        self.assertEqual(scan_recall_state(self.session)[1]["status"], "metadata_missing")
        run2 = self.session / "run-2"
        run2.mkdir()
        self.controller(out_dir=run2, is_resume=True, first_trial=11).resolve_pending(
            {"recall_metadata_missing": {"1": ["recall/sub-t_ses-1_recall-01.wav"]},
             "pending_recalls": []})
        (row,) = self.rows(run2)
        self.assertEqual((row["recording_status"], row["run_id"], row["n_samples"]),
                         ("recovered_metadata", "1", str(int(0.5 * SR))))
        state = scan_recall_state(self.session)[1]
        self.assertEqual((state["status"], state["orphan_wavs"]), ("completed", []))


# ─── resume planning ─────────────────────────────────────────────────────────

class TestRecallResumePlan(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="recall_resume_"))
        self.ids = synthetic_ids()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def plan(self, d, start, pending=None, recall=True, interval=10):
        return plan_resume(d, self.ids, start_trial=start, task_mode="time_only",
                           recall_enabled=recall, pending_recall=pending,
                           break_interval=interval)

    def add_row(self, d, recall_id, status, attempt=1, audio_file=""):
        append_recall_row({"recall_id": recall_id, "attempt": attempt,
                           "recording_status": status, "audio_file": audio_file},
                          d / "recall")

    def test_legacy_session_requires_recall_disabled(self):
        d = make_recall_session(self.tmp, self.ids, 30, recall_enabled=None)
        with self.assertRaisesRegex(ResumeError, "Recall mode mismatch.*inferred_legacy"):
            self.plan(d, 31)
        plan = self.plan(d, 31, recall=False)
        self.assertEqual(plan["original_recall_enabled_source"], "inferred_legacy")
        self.assertNotIn("pending_recalls", plan)

    def test_recall_session_cannot_resume_disabled(self):
        d = make_recall_session(self.tmp, self.ids, 10)
        with self.assertRaisesRegex(ResumeError, "Recall mode mismatch"):
            self.plan(d, 11, recall=False)

    def test_legacy_callers_unaffected(self):
        d = make_recall_session(self.tmp, self.ids, 10)
        plan = plan_resume(d, self.ids, start_trial=11, task_mode="time_only")
        self.assertNotIn("pending_recalls", plan)

    def test_pending_requires_decision(self):
        d = make_recall_session(self.tmp, self.ids, 10)
        with self.assertRaisesRegex(ResumeError, r"recall 1 \(not_started\).*--pending-recall"):
            self.plan(d, 11)
        self.assertEqual(self.plan(d, 11, "run")["pending_recalls"], [1])
        plan = self.plan(d, 11, "skip")
        self.assertEqual((plan["pending_recalls"], plan["pending_recall_action"]), ([1], "skip"))

    def test_interrupted_recall_pending_with_partial(self):
        d = make_recall_session(self.tmp, self.ids, 20)
        self.add_row(d, 1, "completed", audio_file="recall/sub-t_ses-1_recall-01.wav")
        write_wav(d / "recall" / "sub-t_ses-1_recall-01.wav")
        write_wav(d / "recall" / "sub-t_ses-1_recall-02_attempt-01.partial.wav")
        self.add_row(d, 2, "interrupted")
        plan = self.plan(d, 21, "run")
        self.assertEqual(plan["pending_recalls"], [2])
        self.assertEqual(plan["recall_status_before_resume"], {"1": "completed", "2": "attempted"})
        self.assertEqual(plan["recall_partial_files"],
                         {"2": ["recall/sub-t_ses-1_recall-02_attempt-01.partial.wav"]})
        self.assertEqual(next_recall_attempt(d, 2), 2)

    def test_completed_recall_not_pending(self):
        d = make_recall_session(self.tmp, self.ids, 10)
        self.add_row(d, 1, "completed", audio_file="recall/sub-t_ses-1_recall-01.wav")
        write_wav(d / "recall" / "sub-t_ses-1_recall-01.wav")
        plan = self.plan(d, 11)
        self.assertEqual(plan["pending_recalls"], [])

    def test_skipped_recall_not_pending_again(self):
        d = make_recall_session(self.tmp, self.ids, 15)
        (d / "run-2").mkdir()
        save_session_info(d / "run-2", start_trial=11)
        self.add_row(d / "run-2", 1, "skipped", attempt="")
        self.assertEqual(self.plan(d, 16)["pending_recalls"], [])

    def test_orphan_wav_counts_as_done(self):
        d = make_recall_session(self.tmp, self.ids, 10)
        write_wav(d / "recall" / "sub-t_ses-1_recall-01.wav")
        plan = self.plan(d, 11)
        self.assertEqual(plan["pending_recalls"], [])
        self.assertEqual(plan["recall_metadata_missing"],
                         {"1": ["recall/sub-t_ses-1_recall-01.wav"]})

    def test_completed_row_with_missing_file_reported(self):
        d = make_recall_session(self.tmp, self.ids, 10)
        self.add_row(d, 1, "completed", audio_file="recall/sub-t_ses-1_recall-01.wav")
        plan = self.plan(d, 11)
        self.assertEqual(plan["recall_missing_files"], {"1": ["recall/sub-t_ses-1_recall-01.wav"]})

    def test_mid_block_resume_has_no_pending(self):
        d = make_recall_session(self.tmp, self.ids, 15)
        self.add_row(d, 1, "completed", audio_file="x.wav")
        self.assertEqual(self.plan(d, 16)["pending_recalls"], [])

    def test_final_recall_resume(self):
        d = make_recall_session(self.tmp, self.ids, 60)
        for r in range(1, 6):
            self.add_row(d, r, "completed", audio_file=f"r{r}.wav")
        with self.assertRaisesRegex(ResumeError, "--start-trial 61"):
            self.plan(d, 60)
        plan = self.plan(d, 61, "run")
        self.assertEqual(plan["pending_recalls"], [6])
        self.add_row(d, 6, "completed", audio_file="r6.wav")
        with self.assertRaisesRegex(ResumeError, "nothing to resume"):
            self.plan(d, 61, "run")

    def test_start_beyond_end_needs_recall(self):
        d = make_recall_session(self.tmp, self.ids, 60, recall_enabled=False)
        with self.assertRaisesRegex(ResumeError, "between 1 and 60"):
            self.plan(d, 61, recall=False)

    def test_pending_flag_rejected_without_recall(self):
        d = make_recall_session(self.tmp, self.ids, 10, recall_enabled=False)
        with self.assertRaisesRegex(ResumeError, "only valid"):
            self.plan(d, 11, "run", recall=False)

    def test_break_interval_mismatch(self):
        d = make_recall_session(self.tmp, self.ids, 10)
        with self.assertRaisesRegex(ResumeError, "BREAK_INTERVAL mismatch"):
            self.plan(d, 11, "run", interval=5)


# ─── main.py end to end ──────────────────────────────────────────────────────

class TestMainRecall(RecallEnvMixin, unittest.TestCase):
    """main.main() with real file I/O; window, keyboard, LabJack, trial presentation
    and the microphone are faked. Uses the first 60 real stimuli (stimulus folder is
    only read)."""

    MIC = {"device_index": 0, "device_name": "Fake Mic", "host_api": "Windows WASAPI",
           "preflight_peak": 0.3, "preflight_rms": 0.2}

    def setUp(self):
        super().setUp()
        import main as main_mod
        self.m = main_mod
        self.paths = load_video_paths()[:60]
        self.seq = []
        self.participant_kw = {}
        self.stream = {}
        self.abort_at = None

    def fake_run_trial(self, *, trial_i, event_log, exp_clock, **kw):
        self.seq.append(("T", trial_i))
        log_event(event_log, trial_i, "VIDEO_ONSET", exp_clock)
        if trial_i == self.abort_at:
            raise SystemExit("escape")  # what core.quit() does mid-video
        log_event(event_log, trial_i, "VIDEO_OFFSET", exp_clock)
        return "short", 1.0, None

    def run_main(self, preflight=None, **kwargs):
        session_dir = self.tmp / "sub-e2e" / "ses-1"
        m = self.m
        win, kb, event_logs = FakeWin(), FakeKeyboard(), []
        test = self
        orig_init = run_recall.RecallController.__init__
        orig_run = run_recall.RecallController.run_recall

        def init(ctrl, **kw):
            orig_init(ctrl, **kw)
            win.on_flip = Participant(kb, kw["event_log"], **test.participant_kw)
            event_logs.append(kw["event_log"])

        def run(ctrl, block, delayed=False):
            test.seq.append(("R", block.recall_id) + (("delayed",) if delayed else ()))
            return orig_run(ctrl, block, delayed)

        recorder = functools.partial(AudioRecorder, stream_factory=stream_factory(**self.stream))
        patches = [
            mock.patch.object(m, "get_subject_info",
                              return_value={"subject_id": "e2e", "session": "1"}),
            mock.patch.object(m, "build_session_dir", return_value=session_dir),
            mock.patch.object(m, "get_session_dir",
                              side_effect=lambda *a: session_dir.mkdir(parents=True,
                                                                       exist_ok=True) or session_dir),
            mock.patch.object(m, "load_video_paths", side_effect=lambda: list(self.paths)),
            mock.patch.object(m, "create_window", return_value=win),
            mock.patch.object(m, "create_neon_apriltags"),
            mock.patch.object(m, "init_marker"),
            mock.patch.object(m, "kb_module", mock.MagicMock(Keyboard=lambda: kb)),
            mock.patch.object(m, "init_labjack"),
            mock.patch.object(m, "close_labjack"),
            mock.patch.object(m, "send_trigger"),
            mock.patch.object(m, "save_timing_diagnostics"),
            mock.patch.object(m, "save_neon_event_log"),
            mock.patch.object(m, "core", mock.MagicMock(Clock=core.Clock)),
            mock.patch.object(m, "run_instruction"),
            mock.patch.object(m, "run_anchor"),
            mock.patch.object(m, "run_trial", side_effect=self.fake_run_trial),
            mock.patch.object(m, "run_break", side_effect=lambda *a: self.seq.append(("B",))),
            mock.patch.object(m, "run_ending", side_effect=lambda *a: self.seq.append(("END",))),
            mock.patch.object(m, "preflight_from_settings",
                              **(preflight or {"return_value": self.MIC})),
            mock.patch.object(run_recall, "AudioRecorder", recorder),
            mock.patch.object(run_recall.RecallController, "__init__", init),
            mock.patch.object(run_recall.RecallController, "run_recall", run),
        ]
        for p in patches:
            p.start()
        try:
            m.main(task_mode="time_only", **kwargs)
        finally:
            for p in reversed(patches):
                p.stop()
        return session_dir

    def expected_seq(self, first_trial=1, n=60):
        seq = []
        for t in range(first_trial, n + 1):
            seq.append(("T", t))
            if t % 10 == 0:
                seq.append(("R", t // 10))
                if t < n:
                    seq.append(("B",))
        return seq + [("END",)]

    def test_new_session_with_recall(self):
        d = self.run_main()
        self.assertEqual(self.seq, self.expected_seq())
        rows = read_csv(d / "recall" / "recall_metadata.csv")
        self.assertEqual([(r["recall_id"], r["recording_status"]) for r in rows],
                         [(str(i), "completed") for i in range(1, 7)])
        self.assertEqual(sorted(p.name for p in (d / "recall").glob("*.wav")),
                         [f"sub-e2e_ses-1_recall-0{i}.wav" for i in range(1, 7)])
        info = json.loads((d / "session_info.json").read_text(encoding="utf-8"))
        self.assertTrue(info["recall_enabled"])
        self.assertEqual(info["break_interval"], 10)
        self.assertEqual(info["recall_config"]["RECALL_MAX_DURATION"], 5.0)
        self.assertEqual(info["recall_device"]["device_name"], "Fake Mic")
        events = read_csv(d / "event_log.csv")
        self.assertEqual(sum(1 for e in events if e["event"] == "RECALL_START"), 6)
        # behavioural file format unchanged
        with open(d / "trials.csv", newline="", encoding="utf-8") as f:
            self.assertEqual(next(csv.reader(f)), TRIAL_FIELDNAMES)
        self.assertEqual(len(read_csv(d / "trials.csv")), 60)

    def test_recall_disabled_runs_without_microphone(self):
        with mock.patch.object(cfg, "RECALL_ENABLED", False), \
             mock.patch("function.audio.recorder.sd", None):
            d = self.run_main(preflight={"side_effect": AssertionError("preflight called")})
        self.assertEqual(self.seq, [s for s in self.expected_seq() if s[0] != "R"])
        self.assertFalse((d / "recall").exists())
        info = json.loads((d / "session_info.json").read_text(encoding="utf-8"))
        self.assertFalse(info["recall_enabled"])
        self.assertNotIn("recall_config", info)
        events = read_csv(d / "event_log.csv")
        self.assertFalse(any(e["event"].startswith(("RECALL", "RECORDING", "AUDIO_"))
                             for e in events))
        self.assertEqual(self.triggers, [])

    def test_preflight_failure_creates_nothing(self):
        with self.assertRaisesRegex(SystemExit, "preflight FAILED: no mic"):
            self.run_main(preflight={"side_effect": DeviceCheckError("no mic")})
        self.assertFalse((self.tmp / "sub-e2e").exists())

    def test_interrupted_recall_resumed(self):
        self.participant_kw = {"quit_recording": {2}}
        with self.assertRaises(SystemExit):
            self.run_main()
        d = self.tmp / "sub-e2e" / "ses-1"
        root_before = {k: v for k, v in fingerprint(d).items()}
        rows = read_csv(d / "recall" / "recall_metadata.csv")
        self.assertEqual([(r["recall_id"], r["recording_status"]) for r in rows],
                         [("1", "completed"), ("2", "interrupted")])
        partial = d / rows[1]["partial_file"]
        self.assertGreater(sf.info(str(partial)).frames, 0)

        # resume without a decision is blocked, and leaves no run dir behind
        self.participant_kw, self.seq = {}, []
        with self.assertRaisesRegex(SystemExit, "Pending recall.*recall 2"):
            self.run_main(resume=True, start_trial=21)
        self.assertFalse((d / "run-2").exists())

        self.run_main(resume=True, start_trial=21, pending_recall="run")
        self.assertEqual(self.seq, [("R", 2, "delayed")] + self.expected_seq(21))
        run2 = d / "run-2"
        rows2 = read_csv(run2 / "recall" / "recall_metadata.csv")
        self.assertEqual([(r["recall_id"], r["attempt"], r["recording_status"],
                           r["is_delayed_recall"]) for r in rows2],
                         [("2", "2", "completed", "True")] +
                         [(str(i), "1", "completed", "False") for i in range(3, 7)])
        delayed = rows2[0]
        self.assertEqual(delayed["audio_file"], "run-2/recall/sub-e2e_ses-1_recall-02_attempt-02.wav")
        self.assertEqual(delayed["trials_presented_this_run"], "0")
        self.assertGreater(float(delayed["interruption_duration_s"]), 0)
        self.assertEqual(len(delayed["retention_intervals_s"].split(";")), 10)  # from run 1 logs
        self.assertEqual(rows2[1]["interruption_duration_s"], "0.0")
        info = json.loads((run2 / "session_info.json").read_text(encoding="utf-8"))
        self.assertEqual((info["pending_recalls"], info["pending_recall_action"]), ([2], "run"))
        # earlier run untouched, partial attempt preserved
        self.assertEqual({k: v for k, v in fingerprint(d).items() if not k.startswith("run-2")},
                         root_before)
        state = scan_recall_state(d)
        self.assertEqual({r: s["status"] for r, s in state.items()},
                         {i: "completed" for i in range(1, 7)})

    def test_interrupted_recall_skipped(self):
        """Escape during recall 2's recording; the resume documents it as skipped."""
        self.participant_kw = {"quit_recording": {2}}
        with self.assertRaises(SystemExit):
            self.run_main()
        d = self.tmp / "sub-e2e" / "ses-1"
        self.participant_kw, self.seq = {}, []
        self.run_main(resume=True, start_trial=21, pending_recall="skip")
        self.assertEqual(self.seq, self.expected_seq(21))
        rows2 = read_csv(d / "run-2" / "recall" / "recall_metadata.csv")
        self.assertEqual((rows2[0]["recall_id"], rows2[0]["recording_status"]), ("2", "skipped"))
        self.assertEqual(scan_recall_state(d)[2]["status"], "skipped")

    def test_resumed_block_flags(self):
        """Run 1 stops inside block 3 (trial 25); run 2 finishes it."""
        self.abort_at = 26
        with self.assertRaises(SystemExit):
            self.run_main()
        d = self.tmp / "sub-e2e" / "ses-1"
        self.seq, self.abort_at = [], None
        self.run_main(resume=True, start_trial=26)
        row3 = read_csv(d / "run-2" / "recall" / "recall_metadata.csv")[0]
        self.assertEqual((row3["recall_id"], row3["is_resumed_block"],
                          row3["is_delayed_recall"], row3["trials_presented_this_run"]),
                         ("3", "True", "False", "5"))
        self.assertGreater(float(row3["interruption_duration_s"]), 0)
        self.assertEqual(row3["associated_trial_runs"],
                         ";".join(f"{t}:{1 if t <= 25 else 2}" for t in range(21, 31)))
        self.assertEqual(len(row3["retention_intervals_s"].split(";")), 10)


if __name__ == "__main__":
    unittest.main()
