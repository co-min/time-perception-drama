"""
device_check.py
---------------
Microphone selection and the pre-experiment preflight check.

resolve_input_device()  settings (RECALL_DEVICE / RECALL_HOST_API) -> device index
run_preflight()         short test recording, run while a (silent) PsychoPy sound
                        is played, to confirm that the microphone delivers audio and
                        can be open at the same time as the video audio output.

Preflight runs before the window opens; any failure raises DeviceCheckError
and main.py stops with the message (the experiment is never started with a
broken microphone).
"""

import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from function.audio.recorder import (
    AudioRecorder, RecorderError, audio_libs_available, dtype_for_subtype, sd, sf,
)


LOW_LEVEL_PEAK = 0.001  # full scale = 1.0


class DeviceCheckError(RuntimeError):
    """The configured microphone is unusable; the message says why."""


def list_input_devices() -> List[Dict]:
    if sd is None:
        raise DeviceCheckError(audio_libs_available())
    hostapis = sd.query_hostapis()
    rows = []
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] <= 0:
            continue
        api = hostapis[d["hostapi"]]
        rows.append({
            "index": i,
            "name": d["name"],
            "host_api": api["name"],
            "max_input_channels": d["max_input_channels"],
            "default_samplerate": d["default_samplerate"],
            "is_host_api_default": api["default_input_device"] == i,
        })
    return rows


def _find_host_api(name: str) -> Tuple[int, Dict]:
    apis = sd.query_hostapis()
    for i, api in enumerate(apis):
        if api["name"].lower() == name.lower():
            return i, api
    matches = [(i, a) for i, a in enumerate(apis) if name.lower() in a["name"].lower()]
    if len(matches) == 1:
        return matches[0]
    raise DeviceCheckError(
        f"Host API {name!r} not found. Available: {[a['name'] for a in apis]}"
    )


def resolve_input_device(device=None, host_api: Optional[str] = None) -> int:
    """Return the PortAudio index of the input device described by the settings.

    device None -> the host API's default input (or the system default when
    host_api is None); int -> that index; str -> unique case-insensitive
    substring of an input device name on host_api.
    """
    if sd is None:
        raise DeviceCheckError(audio_libs_available())
    api_index, api = _find_host_api(host_api) if host_api else (None, None)
    devices = sd.query_devices()

    if device is None:
        index = api["default_input_device"] if api else sd.default.device[0]
        if index is None or index < 0:
            raise DeviceCheckError(
                f"No default input device for {host_api or 'the system'}. "
                f"Connect a microphone or set RECALL_DEVICE."
            )
    elif isinstance(device, int):
        index = device
        if not 0 <= index < len(devices):
            raise DeviceCheckError(f"RECALL_DEVICE={index} does not exist.")
    else:
        candidates = [
            i for i, d in enumerate(devices)
            if d["max_input_channels"] > 0 and str(device).lower() in d["name"].lower()
            and (api_index is None or d["hostapi"] == api_index)
        ]
        if len(candidates) != 1:
            names = [f"{i}: {devices[i]['name']}" for i in candidates]
            raise DeviceCheckError(
                f"RECALL_DEVICE={device!r} matched {len(candidates)} input devices "
                f"on {host_api or 'any host API'} {names}; it must match exactly one."
            )
        index = candidates[0]

    d = devices[index]
    if d["max_input_channels"] <= 0:
        raise DeviceCheckError(f"Device {index} ({d['name']}) has no input channels.")
    if api_index is not None and d["hostapi"] != api_index:
        raise DeviceCheckError(
            f"Device {index} ({d['name']}) is not a {host_api} device. "
            f"Pick a {host_api} index from list_audio_devices."
        )
    return index


def device_info(index: int) -> Dict:
    d = sd.query_devices(index)
    return {
        "device_index": index,
        "device_name": d["name"],
        "host_api": sd.query_hostapis(d["hostapi"])["name"],
        "max_input_channels": d["max_input_channels"],
        "default_samplerate": d["default_samplerate"],
        "default_low_input_latency": d["default_low_input_latency"],
        "default_high_input_latency": d["default_high_input_latency"],
    }


def extra_settings_for(index: int, wasapi_auto_convert: bool = False):
    if not wasapi_auto_convert or sd is None:
        return None
    if "WASAPI" in sd.query_hostapis(sd.query_devices(index)["hostapi"])["name"]:
        return sd.WasapiSettings(auto_convert=True)
    return None


def check_settings(index: int, samplerate: int, channels: int, subtype: str,
                   extra_settings=None) -> None:
    info = device_info(index)
    if channels > info["max_input_channels"]:
        raise DeviceCheckError(
            f"{info['device_name']} has {info['max_input_channels']} input channel(s); "
            f"RECALL_CHANNELS={channels}."
        )
    if sf is not None and not sf.check_format("WAV", subtype):
        raise DeviceCheckError(f"RECALL_SUBTYPE={subtype!r} is not a valid WAV subtype.")
    try:
        sd.check_input_settings(device=index, channels=channels, samplerate=samplerate,
                                dtype=dtype_for_subtype(subtype), extra_settings=extra_settings)
    except Exception as e:
        hint = ""
        if "WASAPI" in info["host_api"] and samplerate != info["default_samplerate"]:
            hint = (f" The device runs at {info['default_samplerate']:.0f} Hz in Windows; "
                    f"set RECALL_SAMPLE_RATE to that value, change the device format in "
                    f"Windows sound settings, or set RECALL_WASAPI_AUTO_CONVERT = True.")
        raise DeviceCheckError(
            f"{info['device_name']} ({info['host_api']}) rejects {samplerate} Hz / "
            f"{channels} ch: {e}.{hint}"
        ) from e


def _playback_probe():
    """Open the PsychoPy audio output (the one play_video uses), silently."""
    from psychopy import sound
    snd = sound.Sound(value=440, secs=0.2, volume=0.0)
    snd.play()
    return snd


def run_preflight(*, device=None, host_api=None, samplerate=48000, channels=1,
                  subtype="PCM_16", duration=1.0, blocksize=0, latency="high",
                  wasapi_auto_convert=False, playback_test=True,
                  recorder_factory=AudioRecorder) -> Dict:
    """Record `duration` seconds to a temp WAV and check the result.

    Returns a report dict (saved to session_info.json). Raises DeviceCheckError.
    """
    missing = audio_libs_available()
    if missing:
        raise DeviceCheckError(missing)
    index = resolve_input_device(device, host_api)
    extra = extra_settings_for(index, wasapi_auto_convert)
    check_settings(index, samplerate, channels, subtype, extra)
    report = {**device_info(index), "requested_samplerate": samplerate,
              "requested_channels": channels, "subtype": subtype,
              "wasapi_auto_convert": wasapi_auto_convert}

    recorder = recorder_factory(device=index, samplerate=samplerate, channels=channels,
                                subtype=subtype, blocksize=blocksize, latency=latency,
                                extra_settings=extra)
    tmp_dir = Path(tempfile.mkdtemp(prefix="recall_preflight_"))
    path = tmp_dir / "preflight.wav"
    playback = "not_run"
    try:
        try:
            recorder.start(path)
        except RecorderError as e:
            raise DeviceCheckError(str(e)) from e
        try:
            t0 = time.perf_counter()
            if playback_test:
                try:
                    probe = _playback_probe()
                    playback = "ok"
                except Exception as e:
                    playback = f"failed: {type(e).__name__}: {e}"
            while time.perf_counter() - t0 < duration and not recorder.error:
                time.sleep(0.02)
            if playback_test and playback == "ok":
                probe.stop()
        finally:
            result = recorder.stop()

        report.update({
            "preflight_duration_s": result.duration_s,
            "preflight_host_elapsed_s": round(result.host_elapsed_s, 4),
            "preflight_overflows": result.n_overflows,
            "input_latency_s": result.input_latency_s,
            "timestamp_method": result.timestamp_method,
            "header_auto_update": result.header_auto_update,
            "playback_test": playback,
        })
        if result.error:
            raise DeviceCheckError(f"Test recording failed: {result.error}")
        if result.n_frames < 0.5 * samplerate * duration:
            raise DeviceCheckError(
                f"Only {result.n_frames} samples in {duration:.1f} s test recording "
                f"(expected ~{int(samplerate * duration)}); the device is not delivering audio."
            )
        data, _ = sf.read(str(path), dtype="float32", always_2d=True)
        peak = float(abs(data).max()) if data.size else 0.0
        rms = float((data ** 2).mean() ** 0.5) if data.size else 0.0
        report.update({"preflight_peak": round(peak, 6), "preflight_rms": round(rms, 6)})
        # Not fatal (a quiet room is legitimate), but ~1 LSB usually means muted / no gain.
        report["level_warning"] = (
            f"very low input level (peak {peak:.6f}); check that the microphone is unmuted, "
            f"its gain is up, and speak during the check" if peak < LOW_LEVEL_PEAK else None
        )
        if peak == 0.0:
            raise DeviceCheckError(
                "The microphone delivered pure digital silence. Check that it is not muted "
                "and that Windows privacy settings allow desktop apps to use the microphone."
            )
        if playback.startswith("failed"):
            raise DeviceCheckError(
                f"PsychoPy audio output could not be opened while the microphone was "
                f"recording ({playback}); video audio may fail during the experiment."
            )
        return report
    finally:
        try:
            path.unlink(missing_ok=True)
            tmp_dir.rmdir()
        except OSError:
            pass


def preflight_from_settings(cfg) -> Dict:
    return run_preflight(
        device=cfg.RECALL_DEVICE, host_api=cfg.RECALL_HOST_API,
        samplerate=cfg.RECALL_SAMPLE_RATE, channels=cfg.RECALL_CHANNELS,
        subtype=cfg.RECALL_SUBTYPE, duration=cfg.RECALL_PREFLIGHT_DURATION,
        blocksize=cfg.RECALL_BLOCKSIZE, latency=cfg.RECALL_LATENCY,
        wasapi_auto_convert=cfg.RECALL_WASAPI_AUTO_CONVERT,
        playback_test=cfg.RECALL_PREFLIGHT_PLAYBACK_TEST,
    )
