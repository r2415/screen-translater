"""런타임 설정 (환경변수 / .env). 코드 수정 없이 키·백엔드·모델 교체."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from pathlib import Path


def _fallback_load_dotenv(dotenv_path: Path | None = None) -> None:
    """python-dotenv 미설치 환경에서도 .env 파일을 안전하게 읽는 폴백 로더."""
    target = dotenv_path or Path(".env")
    if not target.is_file():
        return
    try:
        for line in target.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k = k.strip()
            v = v.strip().strip("'").strip('"')
            if k and k not in os.environ:
                os.environ[k] = v
    except (OSError, ValueError):
        return


try:
    from dotenv import load_dotenv
except ImportError:
    load_dotenv = _fallback_load_dotenv  # type: ignore[assignment]

# frozen exe 에선 exe 폴더 옆, 아니면 소스 폴더에서 .env 탐색
if getattr(sys, "frozen", False):
    ROOT = Path(sys.executable).resolve().parent
else:
    ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")  # 있으면 로드
load_dotenv()               # 추가로 현재 작업 폴더도 탐색 (없어도 무방)

# 앱 사용자 데이터 루트 (단어장 DB 등). 홈 아래 한 곳으로 통일.
APP_DIR = Path.home() / ".screen-translater"

# 전역 핫키 (pynput GlobalHotKeys 표기법)
# Ctrl 미사용 — 미연시 스킵이 보통 Ctrl 이라 겹침. Alt+Shift 도 회피(윈도우 언어전환).
DEFAULT_CAPTURE_HOTKEY = "<alt>+c"
DEFAULT_RECAPTURE_HOTKEY = "<alt>+r"
DEFAULT_REVIEW_HOTKEY = "<alt>+v"
DEFAULT_QUIT_HOTKEY = "<alt>+x"
CAPTURE_HOTKEY = os.environ.get("CAPTURE_HOTKEY", "").strip() or DEFAULT_CAPTURE_HOTKEY
RECAPTURE_HOTKEY = os.environ.get("RECAPTURE_HOTKEY", "").strip() or DEFAULT_RECAPTURE_HOTKEY
REVIEW_HOTKEY = os.environ.get("REVIEW_HOTKEY", "").strip() or DEFAULT_REVIEW_HOTKEY
QUIT_HOTKEY = os.environ.get("QUIT_HOTKEY", "").strip() or DEFAULT_QUIT_HOTKEY


_FALSE_ENV_VALUES = ("0", "false", "no", "off")


def _env_bool(
    name: str,
    default: bool = True,
    env: Mapping[str, str] | None = None,
) -> bool:
    source = os.environ if env is None else env
    val = source.get(name)
    if val is None or not str(val).strip():
        return default
    return str(val).strip().lower() not in _FALSE_ENV_VALUES


def _env_float(name: str, default: float) -> float:
    val = os.environ.get(name)
    if val is None or not val.strip():
        return default
    try:
        return float(val.strip())
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    val = os.environ.get(name)
    if val is None or not val.strip():
        return default
    try:
        return int(val.strip())
    except ValueError:
        return default


# LLM 백엔드 선택: "auto" (기본: 설정된 키 자동 감지), "gemini", "openai"
def get_llm_backend() -> str:
    preference = os.environ.get("LLM_BACKEND", "auto").strip().lower()
    return preference if preference in ("gemini", "openai") else "auto"


LLM_BACKEND = get_llm_backend()


def get_luna_fallback_key(backend_pref: str) -> str:
    """Luna is an opt-in fallback for automatic backend selection."""
    if backend_pref != "auto":
        return ""
    return os.environ.get("OPENAI_FALLBACK_API_KEY", "").strip()


# Google Gemini (최신 3.5 세대 Stable 초경량·최저가 멀티모달 모델)
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
GEMINI_VISION_MODEL = (
    os.environ.get("GEMINI_VISION_MODEL", "").strip() or GEMINI_MODEL
)
GEMINI_TIMEOUT_MS = _env_int("GEMINI_VISION_TIMEOUT_MS", 30000)

# 무료키 실패(429 등) 시 유료키로 전환 후 다시 무료키를 시도하기까지의 쿨다운(초)
FREE_KEY_COOLDOWN_SEC = _env_float("FREE_KEY_COOLDOWN_SEC", 60.0)

# OpenAI API (기본 모델: gpt-6-luna; OPENAI_BASE_URL은 세션 2까지 임시 유지)
OPENAI_API_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-6-luna"
DEFAULT_OPENAI_TIMEOUT_MS = 30000


def get_openai_api_key(env: Mapping[str, str] | None = None) -> str:
    """환경변수에서 OPENAI_API_KEY를 동적으로 조회한다."""
    source = os.environ if env is None else env
    return str(source.get("OPENAI_API_KEY") or "").strip()


def get_openai_model(env: Mapping[str, str] | None = None) -> str:
    """환경변수에서 OPENAI_MODEL을 동적으로 조회한다 (미설정·공백 시 기본값)."""
    source = os.environ if env is None else env
    return str(source.get("OPENAI_MODEL") or "").strip() or DEFAULT_OPENAI_MODEL


def get_openai_timeout_ms(env: Mapping[str, str] | None = None) -> int:
    """환경변수에서 OPENAI_TIMEOUT_MS를 양의 정수로 조회한다 (비정수·<=0 시 기본값)."""
    source = os.environ if env is None else env
    val = str(source.get("OPENAI_TIMEOUT_MS") or "").strip()
    if not val:
        return DEFAULT_OPENAI_TIMEOUT_MS
    try:
        parsed = int(val)
    except ValueError:
        return DEFAULT_OPENAI_TIMEOUT_MS
    return parsed if parsed > 0 else DEFAULT_OPENAI_TIMEOUT_MS


OPENAI_API_KEY = get_openai_api_key()
OPENAI_BASE_URL = (
    os.environ.get("OPENAI_BASE_URL", OPENAI_API_BASE_URL).strip().rstrip("/")
)
OPENAI_MODEL = get_openai_model()
OPENAI_TIMEOUT_MS = get_openai_timeout_ms()
LUNA_FALLBACK_MODEL = DEFAULT_OPENAI_MODEL

# 원샷(One-Shot) 모드: 캡처 1회 호출로 [원문 OCR + 한국어 번역 + 핵심 단어 풀이] 동시 추출
ONE_SHOT_MODE = _env_bool("ONE_SHOT_MODE", True)

# 비전 LLM 전송 이미지 최적화 설정 (긴 변 최대 픽셀, WebP 품질)
VISION_MAX_DIM = _env_int("VISION_MAX_DIM", 1080)
VISION_WEBP_QUALITY = _env_int("VISION_WEBP_QUALITY", 80)

# Supabase 양방향 단어장 동기화 설정 (4개 필수값 모두 채워지고 enabled=true 일 때 활성화)
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").strip().rstrip("/")
SUPABASE_ANON_KEY = os.environ.get("SUPABASE_ANON_KEY", "").strip()
SUPABASE_EMAIL = os.environ.get("SUPABASE_EMAIL", "").strip()
SUPABASE_PASSWORD = os.environ.get("SUPABASE_PASSWORD", "").strip()
SUPABASE_SYNC_ENABLED = _env_bool("SUPABASE_SYNC_ENABLED", True)
SUPABASE_SYNC_DEBOUNCE_SEC = _env_float("SUPABASE_SYNC_DEBOUNCE_SEC", 2.0)
SUPABASE_TIMEOUT_SEC = _env_float("SUPABASE_TIMEOUT_SEC", 15.0)


def is_supabase_configured(env: Mapping[str, str] | None = None) -> bool:
    """Supabase 동기화 활성화에 필요한 설정이 모두 유효한지 반환한다."""
    source = os.environ if env is None else env
    if not _env_bool("SUPABASE_SYNC_ENABLED", True, env=source):
        return False
    required = ("SUPABASE_URL", "SUPABASE_ANON_KEY", "SUPABASE_EMAIL", "SUPABASE_PASSWORD")
    return all(bool(str(source.get(k) or "").strip()) for k in required)
