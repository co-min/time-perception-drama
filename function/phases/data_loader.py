from pathlib import Path


from function.config.settings import STIMULUS_DIR, AUDIO_DIR



def load_video_paths():
    video_paths = sorted(STIMULUS_DIR.rglob("*.mp4"))
    return video_paths

def get_audio_path(video_path):
    return AUDIO_DIR / video_path.relative_to(STIMULUS_DIR).with_suffix(".wav")

def get_stimulus_id(video_path):
    # e.g. "type2/history/24.22s_type2_s1_02" — posix separators so the ID is OS-independent
    return video_path.relative_to(STIMULUS_DIR).with_suffix("").as_posix()

def validate_stimulus_ids(video_paths):
    ids = [get_stimulus_id(v) for v in video_paths]
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    if duplicates:
        raise ValueError(f"Duplicate stimulus_id for: {duplicates}")

def validate_audio_paths(video_paths):
    missing = [v.name for v in video_paths if not get_audio_path(v).exists()]
    if missing:
        raise FileNotFoundError(f"Missing matching .wav for: {missing}")