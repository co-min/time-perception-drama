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
    "방금 본 영상의 내용을 떠올려 주세요.\n\n"
    "[시간 판단]\n"
    "방금 본 영상의 길이가 기준 시간인 30초보다\n"
    "짧았는지 길었는지 판단해 주세요.\n"
    "← 또는 → 방향키로 응답을 선택한 후,\n"
    "스페이스바를 눌러 확정해 주세요.\n\n"
    "준비가 되었다면 S 키를 눌러 시작해 주세요."
)

# BOUNDARY_KEY를 바꾸면 아래 문구의 "↓"도 함께 수정할 것.
INSTRUCTION_TEXT_TIME_BOUNDARY = (
    "[사건 전환]\n"
    "영상을 보는 동안 장소, 시간, 중심 대상 또는 대상 간의 관계가 달라져\n"
    "새로운 사건이 시작되었다고 느낄 때마다 ↓ 방향키를 눌러 주세요.\n"
    "키를 누르는 횟수에는 제한이 없으며,\n"
    "사건의 전환을 느끼지 못한 경우에는 누르지 않아도 됩니다.\n\n"
    "[영상 회상]\n"
    "영상이 끝나면 화면에 + 표시가 나타납니다.\n"
    "방금 본 영상의 내용을 떠올려 주세요.\n\n"
    "[시간 판단]\n"
    "방금 본 영상의 길이가 기준 시간인 30초보다\n"
    "짧았는지 길었는지 판단해 주세요.\n"
    "← 또는 → 방향키로 응답을 선택한 후,\n"
    "스페이스바를 눌러 확정해 주세요.\n\n"
    "준비가 되었다면 S 키를 눌러 시작해 주세요."
)

INSTRUCTION_TEXTS = {
    "time_only":     INSTRUCTION_TEXT_TIME_ONLY,
    "time_boundary": INSTRUCTION_TEXT_TIME_BOUNDARY,
}

BREAK_TEXT = (
    "잠시 휴식을 취할 수 있습니다.\n\n"
    "준비가 되었다면 s를 눌러 계속 진행해 주세요"
)

# 휴식(break) 간격 = block 크기. RECALL_ENABLED일 때 회상도 이 간격으로 각 block 끝에 진행.
BREAK_INTERVAL = 10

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


# ─── Recall (자유 회상 음성 녹음) ──────────────────────────────────────────────
# True : 각 block(BREAK_INTERVAL trial) 끝, 휴식 직전에 자유 회상 녹음 진행.
#        시작 전 마이크 점검(preflight), recall/ 폴더에 WAV + recall_metadata.csv 저장.
# False: 기존 과제 그대로 (마이크 불필요, 회상 화면/트리거/파일 없음).
# 재개(--resume) 시 원래 session의 값과 다르면 재개가 차단됨.
RECALL_ENABLED = True

RECALL_MAX_DURATION = 180.0   # seconds; 도달 시 자동 종료
RECALL_MIN_DURATION = 2.0     # seconds; 녹음 시작 후 이 시간 전에 눌린 종료 키는 무시

# 장치: None = RECALL_HOST_API의 기본 입력 장치. 정수(장치 index) 또는 장치 이름 일부(str).
# 장치 목록 확인: python -m function.tests.list_audio_devices
RECALL_DEVICE      = None
RECALL_HOST_API    = "Windows WASAPI"
RECALL_SAMPLE_RATE = 48000
RECALL_CHANNELS    = 1
RECALL_SUBTYPE     = "PCM_16"      # soundfile subtype (PCM_16 / PCM_24 / FLOAT)
RECALL_FORMAT      = "WAV"
RECALL_BLOCKSIZE   = 0             # 0 = PortAudio가 최적 크기 선택
RECALL_LATENCY     = "high"        # 입력 latency 힌트; "high"가 overflow에 더 안전
# WASAPI shared mode는 장치의 Windows 설정 샘플레이트와 다르면 열리지 않음.
# True면 Windows가 RECALL_SAMPLE_RATE로 변환(resampling)해 줌.
RECALL_WASAPI_AUTO_CONVERT = False

RECALL_CAPTURE_START_TIMEOUT = 2.0   # seconds; 녹음 명령 후 첫 오디오가 이 안에 안 들어오면 오류
RECALL_STALL_TIMEOUT         = 2.0   # seconds; 녹음 중 오디오가 이만큼 끊기면 오류 (장치 분리 등)
RECALL_PREFLIGHT_DURATION    = 1.0   # seconds; 실험 시작 전 마이크 점검 녹음 길이
RECALL_PREFLIGHT_PLAYBACK_TEST = True  # 점검 중 PsychoPy 소리 재생을 동시에 열어 호환성 확인 (무음)

RECALL_START_KEY = "space"
RECALL_STOP_KEY  = "space"
RECALL_RETRY_KEY = "r"     # 녹음 오류 화면(실험자용)에서 재시도

# 회상 관련 LabJack 트리거. Natus annotation/분석 codebook과 충돌 여부 확인 전까지 False.
# False여도 event_log.csv의 소프트웨어 이벤트 기록은 항상 유지됨.
RECALL_TRIGGER_ENABLED = False

# {n_videos}: 해당 block에서 시청한 영상 수 (보통 BREAK_INTERVAL)
RECALL_INSTRUCTION_TEXT = (
    "방금 시청한 {n_videos}개의 영상에서 기억나는 내용을 자유롭게 말씀해 주세요.\n\n"
    "순서는 상관없으며, 기억나는 내용을 최대한 구체적으로 이야기해 주세요.\n\n"
    "준비되면 스페이스바를 눌러 녹음을 시작해 주세요."
)
RECALL_RECORDING_TITLE = "녹음 중"
RECALL_RECORDING_TEXT = (
    "기억나는 내용을 자유롭게 말씀해 주세요.\n\n"
    "회상이 끝나면 스페이스바를 눌러 녹음을 종료해 주세요."
)
RECALL_INDICATOR_COLOR  = "red"
RECALL_INDICATOR_RADIUS = 18          # px; 깜빡이지 않는 고정 표시
RECALL_INDICATOR_POS    = (0, 170)
RECALL_TITLE_POS        = (0, 100)
RECALL_BODY_POS         = (0, -40)

# 실험자용 오류 화면 ({error}: 오류 내용)
RECALL_ERROR_TEXT = (
    "[실험자 확인 필요] 녹음 오류\n\n"
    "{error}\n\n"
    "R: 다시 시도      ESC: 실험 종료"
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



