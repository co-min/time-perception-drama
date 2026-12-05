"""
recorder.py
-----------
Non-blocking microphone recorder for the free-recall sessions.

    sounddevice InputStream callback  ->  queue  ->  writer thread  ->  WAV on disk

The PortAudio callback only copies the block and enqueues it, so the PsychoPy
draw/flip loop never waits on audio or disk I/O, and the recording is streamed
to disk instead of being held in memory. The file is opened with mode "x"
(never overwrites) and libsndfile's header auto-update is switched on when
available, so a partially written WAV stays readable after a hard crash.

Timestamps
----------
All *_perf values are host time.perf_counter() seconds; the caller converts
them to the experiment clock / wall clock (see run_recall.py).

cmd_start_perf / cmd_stop_perf
    When start()/stop() were called (recording *commands*).
capture_start_perf / capture_end_perf
    Estimated host time of the first / just after the last recorded sample.
    timestamp_method says how it was estimated:
      "portaudio_adc_time"  : callback host time minus (currentTime -
                              inputBufferAdcTime) reported by PortAudio
      "callback_minus_block": PortAudio gave no usable ADC time; callback host
                              time minus block duration minus stream latency
    Both are software estimates. Their accuracy against the sEEG clock has not
    been validated on the recording hardware.

duration_s is n_frames / sample_rate (authoritative). host_elapsed_s is the
command start->stop span measured on the host, saved separately.
Input overflows (dropped samples) are counted, not hidden: when n_overflows > 0
the sample-based duration is shorter than the real elapsed capture time.

A future hardware sync channel (e.g. a trigger copy on a second input
channel) only needs RECALL_CHANNELS and the analysis side; nothing here
assumes mono.
"""

import queue
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable, Optional

try:
    import sounddevice as sd
    _SD_IMPORT_ERROR = None
except Exception as e:  # OSError when the PortAudio DLL is missing
    sd = None
    _SD_IMPORT_ERROR = e

try:
    import soundfile as sf
    _SF_IMPORT_ERROR = None
except Exception as e:
    sf = None
    _SF_IMPORT_ERROR = e


TS_METHOD_ADC = "portaudio_adc_time"
TS_METHOD_CALLBACK = "callback_minus_block"

# libsndfile command: rewrite the WAV header after every write (sndfile.h)
_SFC_SET_UPDATE_HEADER_AUTO = 0x1061

_SUBTYPE_DTYPES = {"PCM_16": "int16", "PCM_24": "int32", "PCM_32": "int32"}


class RecorderError(RuntimeError):
    """The recording could not be started or failed while running."""


@dataclass
class RecordingResult:
    path: str
    n_frames: int
    sample_rate: int
    channels: int
    subtype: str
    duration_s: float
    host_elapsed_s: float
    cmd_start_perf: float
    cmd_stop_perf: float
    capture_start_perf: Optional[float]
    capture_end_perf: Optional[float]
    timestamp_method: str
    input_latency_s: Optional[float]
    n_overflows: int
    n_callbacks: int
    header_auto_update: bool
    error: Optional[str]

    def as_dict(self):
        return asdict(self)


def audio_libs_available() -> Optional[str]:
    """None if sounddevice and soundfile import; otherwise the reason."""
    if _SD_IMPORT_ERROR is not None:
        return f"sounddevice unavailable: {_SD_IMPORT_ERROR}"
    if _SF_IMPORT_ERROR is not None:
        return f"soundfile unavailable: {_SF_IMPORT_ERROR}"
    return None


def dtype_for_subtype(subtype: str) -> str:
    return _SUBTYPE_DTYPES.get(subtype, "float32")


def _enable_header_auto_update(sound_file) -> bool:
    try:
        return bool(sf._snd.sf_command(sound_file._file, _SFC_SET_UPDATE_HEADER_AUTO,
                                       sf._ffi.NULL, 1))
    except Exception:
        return False


class AudioRecorder:
    """One recording at a time: start(path) ... stop() -> RecordingResult.

    stream_factory defaults to sounddevice.InputStream; tests pass a fake with
    the same constructor keywords and start/stop/close/latency.
    """

    def __init__(self, *, device=None, samplerate: int = 48000, channels: int = 1,
                 subtype: str = "PCM_16", blocksize: int = 0, latency="high",
                 extra_settings=None, clock: Callable[[], float] = time.perf_counter,
                 stream_factory=None):
        self.device = device
        self.samplerate = int(samplerate)
        self.channels = int(channels)
        self.subtype = subtype
        self.blocksize = blocksize
        self.latency = latency
        self.extra_settings = extra_settings
        self._clock = clock
        self._stream_factory = stream_factory
        self._reset()

    def _reset(self):
        self._stream = None
        self._file = None
        self._writer = None
        self._q: "queue.Queue" = queue.Queue()
        self._path: Optional[Path] = None
        self._first_cb = None
        self._last_cb = None
        self._n_overflows = 0
        self._n_callbacks = 0
        self._frames_captured = 0
        self._frames_written = 0
        self._writer_error: Optional[str] = None
        self._callback_error: Optional[str] = None
        self._header_auto_update = False
        self._cmd_start = None
        self.input_latency_s: Optional[float] = None

    # ─── state queried from the PsychoPy loop ───────────────────────────────

    @property
    def active(self) -> bool:
        return self._stream is not None

    @property
    def is_capturing(self) -> bool:
        """True once the first audio block has arrived."""
        return self._first_cb is not None

    @property
    def frames_captured(self) -> int:
        return self._frames_captured

    @property
    def n_overflows(self) -> int:
        return self._n_overflows

    @property
    def error(self) -> Optional[str]:
        return self._callback_error or self._writer_error

    def seconds_since_last_audio(self) -> float:
        last = self._last_cb or self._first_cb
        ref = last[0] if last else self._cmd_start
        return self._clock() - ref if ref is not None else 0.0

    def capture_start_estimate(self):
        """(perf_time, method) of the first sample, or (None, "") before capture."""
        if self._first_cb is None:
            return None, ""
        return self._block_start(self._first_cb)

    # ─── control ────────────────────────────────────────────────────────────

    def start(self, path) -> None:
        if self._stream is not None:
            raise RecorderError("Recorder is already running.")
        missing = audio_libs_available()
        if missing and (self._stream_factory is None or sf is None):
            raise RecorderError(missing)
        self._reset()
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        try:
            # mode "x": fail instead of overwriting an existing recording
            self._file = sf.SoundFile(str(self._path), mode="x", samplerate=self.samplerate,
                                      channels=self.channels, subtype=self.subtype,
                                      format="WAV")
        except Exception as e:
            raise RecorderError(f"Cannot create {self._path.name}: {e}") from e
        self._header_auto_update = _enable_header_auto_update(self._file)
        self._writer = threading.Thread(target=self._write_loop, name="recall-wav-writer",
                                        daemon=True)
        self._writer.start()

        factory = self._stream_factory or sd.InputStream
        self._cmd_start = self._clock()
        try:
            self._stream = factory(
                device=self.device, samplerate=self.samplerate, channels=self.channels,
                dtype=dtype_for_subtype(self.subtype), blocksize=self.blocksize,
                latency=self.latency, extra_settings=self.extra_settings,
                callback=self._callback,
            )
            latency = getattr(self._stream, "latency", None)
            self.input_latency_s = float(latency) if latency is not None else None
            self._stream.start()
        except Exception as e:
            stream, self._stream = self._stream, None
            if stream is not None:
                try:
                    stream.close()
                except Exception:
                    pass
            self._finish_writer()
            self._file = None
            raise RecorderError(f"Cannot open microphone stream: {e}") from e

    def stop(self) -> RecordingResult:
        """Stop capture, flush and close the file. Safe to call after errors."""
        if self._file is None:
            raise RecorderError("Recorder was not started.")
        cmd_stop = self._clock()
        errors = []
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception as e:
                errors.append(f"stream.stop: {e}")
            try:
                stream.close()
            except Exception as e:
                errors.append(f"stream.close: {e}")
        errors.extend(self._finish_writer())

        if self.error:
            errors.insert(0, self.error)
        if self._frames_written != self._frames_captured and not errors:
            errors.append(f"wrote {self._frames_written} of {self._frames_captured} frames")

        capture_start, method = self.capture_start_estimate()
        capture_end = None
        if self._last_cb is not None:
            last_start, _ = self._block_start(self._last_cb)
            capture_end = last_start + self._last_cb[3] / self.samplerate

        result = RecordingResult(
            path=str(self._path),
            n_frames=self._frames_written,
            sample_rate=self.samplerate,
            channels=self.channels,
            subtype=self.subtype,
            duration_s=self._frames_written / self.samplerate,
            host_elapsed_s=cmd_stop - self._cmd_start,
            cmd_start_perf=self._cmd_start,
            cmd_stop_perf=cmd_stop,
            capture_start_perf=capture_start,
            capture_end_perf=capture_end,
            timestamp_method=method,
            input_latency_s=self.input_latency_s,
            n_overflows=self._n_overflows,
            n_callbacks=self._n_callbacks,
            header_auto_update=self._header_auto_update,
            error="; ".join(errors) or None,
        )
        self._file = None
        return result

    # ─── internals ──────────────────────────────────────────────────────────

    def _callback(self, indata, frames, time_info, status):
        # PortAudio thread: no blocking calls, no exceptions.
        try:
            now = self._clock()
            self._n_callbacks += 1
            if status and getattr(status, "input_overflow", False):
                self._n_overflows += 1
            cb = (now, getattr(time_info, "currentTime", 0.0) or 0.0,
                  getattr(time_info, "inputBufferAdcTime", 0.0) or 0.0, frames)
            if self._writer_error:
                return
            self._q.put(indata.copy())
            self._frames_captured += frames
            if self._first_cb is None:
                self._first_cb = cb
            self._last_cb = cb
        except Exception as e:
            self._callback_error = f"audio callback: {type(e).__name__}: {e}"

    def _block_start(self, cb):
        now, current, adc, frames = cb
        if adc > 0 and current > 0 and 0 <= current - adc < 1.0:
            return now - (current - adc), TS_METHOD_ADC
        return now - frames / self.samplerate - (self.input_latency_s or 0.0), TS_METHOD_CALLBACK

    def _write_loop(self):
        while True:
            block = self._q.get()
            if block is None:
                return
            if self._writer_error:
                continue  # keep draining so the callback never blocks
            try:
                self._file.write(block)
                self._frames_written += len(block)
            except Exception as e:
                self._writer_error = f"WAV write: {type(e).__name__}: {e}"

    def _finish_writer(self):
        errors = []
        if self._writer is not None:
            self._q.put(None)
            self._writer.join(timeout=30)
            if self._writer.is_alive():
                errors.append("WAV writer thread did not finish")
        if self._file is not None:
            try:
                self._file.close()
            except Exception as e:
                errors.append(f"WAV close: {e}")
        return errors
