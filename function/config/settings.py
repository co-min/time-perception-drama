import platform
from pathlib import Path
from psychopy import prefs



# ─── Paths ───────────────────────────────────────────────────────────────────
ROOT_DIR     = Path(__file__).resolve().parents[2]
TEST_MODE    = False  # True: stimuli/test_video, stimuli/test_audio 사용
STIMULUS_DIR = ROOT_DIR / "stimuli" / ("test_video" if TEST_MODE else "video")
AUDIO_DIR    = ROOT_DIR / "stimuli" / ("test_audio" if TEST_MODE else "audio")
DATA_DIR     = ROOT_DIR / "data"

# ─── Task Mode ───────────────────────────────────────────────────────────────
# TEST_MODE(자극 폴더 선택)와 독립적. 실행 시 `python main.py --mode ...`로 override.
#   time_only     : 기존 시간 지각 과제 (Short/Long 응답만)
#   time_boundary : 시간 지각 과제 + 영상 시청 중 이야기 전환(boundary) 키 응답
TASK_MODES = ("time_only", "time_boundary")
TASK_MODE  = "time_boundary"  # default

# ─── Window ──────────────────────────────────────────────────────────────────
WINDOW_SIZE      = (1920, 1080)   # TODO: adjust to your display
WINDOW_UNITS     = "pix"
WINDOW_FULLSCR   = True  # Set True for actual experiment
BACKGROUND_COLOR = "black"      
MONITOR_NAME     = "testMonitor"  # TODO: calibrate your monitor
SCREEN_NUMBER = 0

# ─── Trial Order ───────────────────────────────────────────────────────────────
VIDEO_ORDER_SEED = 42  # fixed seed so every participant sees videos in the same order

# ─── Resume ──────────────────────────────────────────────────────────────────
# `python main.py --resume --start-trial N` 로 중단된 session을 이어서 진행.
# False: 이전 run에서 anchoring을 마쳤다면 재개 run에서 anchor 지시문/anchor를 생략.
# True : 재개 run의 첫 trial 전에 anchor를 한 번 다시 제시.
RESUME_ANCHOR = False

# ─── Timing ──────────────────────────────────────────────────────────────────
MAX_RESPONSE_TIME = 30.0          # seconds; None = unlimited
ITI_DURATION      = 0.5          # inter-trial interval (seconds)
FRAME_RATE        = 60           # Hz – used for frame log sanity checks
VIDEO_SIZE        = (1500, 800)
FIXATION_DURATION = 10         # replay seconds; fixation cross duration between video and response

ANCHOR_TOTAL_DURATION = 30
ANCHOR_IMG_DURATION_SD = 0.8

# ─── Trial Number Screen ──────────────────────────────────────────────────────
TRIAL_NUMBER_DURATION      = 0.75         # seconds; how long the "Trial N" screen is shown
TRIAL_NUMBER_TEXT_HEIGHT   = 40           # px; matches RESPONSE_TEXT_HEIGHT convention
TRIAL_NUMBER_TEXT_TEMPLATE = "Trial {n}"  # no total shown, by design

# ─── Text ────────────────────────────────────────────────────────────────────
FONT = "AppleGothic" if platform.system() == "Darwin" else "Malgun Gothic"
TEXT_COLOR       = "white"

# ─── Response ────────────────────────────────────────────────────────────────────

SHORT_KEY = "left"
LONG_KEY = "right"
CONFIRM_KEY = "space"
QUIT_KEY = "escape"
PAUSE_KEY = "p"
# time_boundary 모드에서 영상 시청 중 이야기 전환(boundary)을 보고하는 키.
# CONFIRM_KEY(space)와 분리하여 영상 중 누른 키가 응답 확정으로 이어질 여지를 없앰.
BOUNDARY_KEY = "down"

RESPONSE_QUESTION = "이 영상의 길이는 30초와 비교했을 때 어땠나요?"
RESPONSE_TEXT_HEIGHT = 40

SHORT_TEXT = "짧았다"
LONG_TEXT = "길었다"

BUTTON_SIZE = (350, 180)
SHORT_POSITION = (-300, 0)
LONG_POSITION = (300, 0)
QUESTION_POSITION = (0, 380)

SELECTED_BUTTON_COLOR = "purple"
BUTTON_COLOR = "gray"

# ─── Instruction / Break ──────────────────────────────────────────────────────

START_KEY = "s"

INSTRUCTION_WRAP_WIDTH = 1200  # px; keeps long lines from wrapping against the window edge

INSTRUCTION_TEXT_TIME_ONLY = (
    "[영상 회상]\n"
    "영상이 끝나면 화면에 + 표시가 나타납니다.\n"
    "+ 표시를 바라보며 영상의 내용을 떠올려 주세요.\n\n"
    "[시간 판단]\n"
    "영상의 길이가 30초와 비교해 짧았는지 길었는지\n"
    "← 와 → 방향키로 선택하고, 스페이스바로 확정해 주세요.\n\n"
    "준비가 되었다면 s를 눌러 시작해 주세요."
)

# BOUNDARY_KEY를 바꾸면 아래 문구의 "↓"도 함께 수정할 것.
INSTRUCTION_TEXT_TIME_BOUNDARY = (
    "[사건 분절]\n"
    "영상을 보는 동안 장소, 시간, 중심 대상, 대상 간 관계 등이\n"
    "바뀌어 새로운 사건이 시작되었다고 느낄 때마다\n"
    "↓ 방향키를 눌러 주세요. 누르는 횟수에 제한은 없으며,\n"
    "사건의 전환을 느끼지 못했다면 누르지 않아도 됩니다.\n\n"
    "[영상 회상]\n"
    "영상이 끝나면 화면에 + 표시가 나타납니다.\n"
    "+ 표시를 바라보며 영상의 내용을 떠올려 주세요.\n\n"
    "[시간 판단]\n"
    "영상의 길이가 30초와 비교해 짧았는지 길었는지\n"
    "← 와 → 방향키로 선택하고, 스페이스바로 확정해 주세요.\n\n"
    "준비가 되었다면 s를 눌러 시작해 주세요."
)

INSTRUCTION_TEXTS = {
    "time_only":     INSTRUCTION_TEXT_TIME_ONLY,
    "time_boundary": INSTRUCTION_TEXT_TIME_BOUNDARY,
}

BREAK_TEXT = (
    "잠시 휴식을 취할 수 있습니다.\n\n"
    "준비가 되었다면 s를 눌러 계속 진행해 주세요"
)

PAUSE_TEXT = (
    "일시정지 중입니다.\n\n"
    "계속하려면 s를 눌러주세요."
)

ENDING_TEXT = (
    "모두 종료되었습니다.\n\n"
    "참여해 주셔서 감사합니다.\n\n"
    "종료하려면 ESC 키를 눌러주세요."
)

ANCHOR_INSTRCTION = (
    "다음 화면은 30초 동안 제시됩니다.\n"
    "이 시간의 길이를 기준으로 기억해 주세요."
)


# ─── Neon (Pupil Labs Companion) ───────────────────────────────────────────────
USE_NEON = False   # True: Neon Companion 연결, False: no-op

# ─── AprilTag (Pupil Labs Neon) ────────────────────────────────────────────────
# Provisional — must be tested on the actual monitor and adjusted if necessary.
APRILTAG_SIZE = 0.09

APRILTAG_POSITIONS = (
    (-0.70, -0.44),
    (0.70, -0.44),
    (-0.70, 0.44),
    (0.70, 0.44),
)



