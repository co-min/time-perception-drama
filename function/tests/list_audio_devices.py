"""
Experimenter tool: list microphones, test the configured one, monitor its level.

Usage:
    python -m function.tests.list_audio_devices              # list input devices
    python -m function.tests.list_audio_devices --test       # run the preflight check
    python -m function.tests.list_audio_devices --monitor    # live level meter (Ctrl+C)

The device marked "<- RECALL_DEVICE" is what the experiment will use with the
current settings (RECALL_DEVICE / RECALL_HOST_API in function/config/settings.py).
The level meter is console-only; participants never see an input-level display.
"""

import argparse
import json
import time

import numpy as np

from function.audio.device_check import (
    DeviceCheckError, list_input_devices, preflight_from_settings, resolve_input_device,
)
from function.audio.recorder import sd
from function.config import settings as cfg


def show_devices():
    try:
        selected = resolve_input_device(cfg.RECALL_DEVICE, cfg.RECALL_HOST_API)
    except DeviceCheckError as e:
        selected = None
        print(f"!! configured device not usable: {e}\n")
    print(f"{'idx':>4}  {'host API':<20} {'ch':>3} {'rate':>7}  name")
    for d in list_input_devices():
        mark = "  <- RECALL_DEVICE" if d["index"] == selected else ""
        default = " (default)" if d["is_host_api_default"] else ""
        print(f"{d['index']:>4}  {d['host_api']:<20} {d['max_input_channels']:>3} "
              f"{d['default_samplerate']:>7.0f}  {d['name']}{default}{mark}")


def monitor():
    index = resolve_input_device(cfg.RECALL_DEVICE, cfg.RECALL_HOST_API)
    level = {"peak": 0.0, "overflows": 0}

    def callback(indata, frames, time_info, status):
        if status.input_overflow:
            level["overflows"] += 1
        level["peak"] = max(level["peak"], float(np.abs(indata).max()))

    print(f"Monitoring [{index}] {sd.query_devices(index)['name']} - Ctrl+C to stop")
    with sd.InputStream(device=index, samplerate=cfg.RECALL_SAMPLE_RATE,
                        channels=cfg.RECALL_CHANNELS, dtype="float32", callback=callback):
        try:
            while True:
                time.sleep(0.1)
                peak, level["peak"] = level["peak"], 0.0
                db = 20 * np.log10(max(peak, 1e-6))
                bar = "#" * int(max(0.0, db + 60) / 60 * 50)
                print(f"\r{db:6.1f} dBFS |{bar:<50}| overflows={level['overflows']}",
                      end="", flush=True)
        except KeyboardInterrupt:
            print()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--test", action="store_true", help="run the preflight check")
    parser.add_argument("--monitor", action="store_true", help="live input level meter")
    args = parser.parse_args()
    show_devices()
    if args.test:
        print("\nPreflight (speak now) ...")
        try:
            print(json.dumps(preflight_from_settings(cfg), ensure_ascii=False, indent=2))
        except DeviceCheckError as e:
            raise SystemExit(f"FAILED: {e}")
    if args.monitor:
        monitor()
