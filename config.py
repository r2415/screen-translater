"""런타임 설정 (환경변수 / .env)."""

from __future__ import annotations

import os
import sys
from collections.abc import Mapping
from dataclasses import dataclass, field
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


HAIKU_MODEL = "claude-haiku-5-5"
LUNA_MODEL = "gpt-6-luna"
OPENAI_API_BASE_URL = "https://api.openai.com/v1"
LLM_TIMEOUT_MS = _env_int("LLM_TIMEOUT_MS", 30000)
_MODEL_KEYS = {LUNA_MODEL: "OPENAI_API_KEY", HAIKU_MODEL: "ANTHROPIC_API_KEY"}
_LEGACY_OPTIONS = {
    "LLM_BACKEND", "OPENAI_MODEL", "OPENAI_BASE_URL", "OPENAI_FALLBACK_API_KEY",
    "FREE_GEMINI_MODEL", "FREE_KEY_COOLDOWN_SEC",
}


@dataclass(frozen=True)
class ModelSelection:
    model: str
    status: str
    notice: str
    key: str = field(default="", repr=False)

    @property
    def cache_path(self) -> Path:
        return APP_DIR / f"llm_cache_{self.model}.db"

    @property
    def summary(self) -> str:
        return f"{self.model} | {self.status} | {self.notice}"


def select_model() -> ModelSelection:
    env = os.environ
    explicit = env.get("PAID_LLM_MODEL", "").strip().lower()
    model = explicit or LUNA_MODEL
    if model not in _MODEL_KEYS:
        return ModelSelection("미선택", "설정 오류", f"PAID_LLM_MODEL에 {LUNA_MODEL} 또는 {HAIKU_MODEL}을 지정하세요.")
    if not explicit and any(k in _LEGACY_OPTIONS or k.startswith("GEMINI_") for k in env):
        return ModelSelection("미선택", "설정 오류", "이전 설정이 있습니다. PAID_LLM_MODEL을 명시하세요.")
    if model == LUNA_MODEL and env.get("OPENAI_BASE_URL", OPENAI_API_BASE_URL).strip() not in (
        OPENAI_API_BASE_URL, OPENAI_API_BASE_URL + "/",
    ):
        return ModelSelection(model, "설정 오류", "OPENAI_BASE_URL을 제거하고 공식 키를 확인하세요.")
    name = _MODEL_KEYS[model]
    key = env.get(name, "").strip()
    if not key:
        return ModelSelection(model, "키 없음", f"{name}을 설정하세요. 로컬 OCR만 사용합니다.")
    if not all("!" <= char <= "~" for char in key):
        return ModelSelection(model, "설정 오류", f"{name} 형식을 확인하세요. 공백과 줄바꿈 없이 한 줄로 입력하세요.")
    notice = "선택한 모델만 사용합니다."
    if any(env.get(k, "").strip() for k in ("GEMINI_API_KEY", "GEMINI_API_KEY_PAID")):
        notice = "무료 티어가 종료되어 첫 요청부터 과금될 수 있습니다. 기존 Gemini 키를 제거하세요."
    return ModelSelection(model, "원격 활성", notice, key)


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
