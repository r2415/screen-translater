"""런타임 설정 (환경변수 / .env)."""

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


DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
HELIUM_MODEL = "gemini-helium"
HAIKU_MODEL = "claude-haiku-5-5"
LUNA_MODEL = "gpt-6-luna"
OPENAI_API_BASE_URL = "https://api.openai.com/v1"
DEFAULT_OPENAI_MODEL = "gpt-5.4-nano"
PAID_LLM_KEYS = {
    DEFAULT_GEMINI_MODEL: "GEMINI_API_KEY_PAID",
    HELIUM_MODEL: "GEMINI_API_KEY_PAID",
    HAIKU_MODEL: "ANTHROPIC_API_KEY",
    LUNA_MODEL: "OPENAI_API_KEY",
}


def get_gemini_models(model: str | None = None) -> tuple[str, str]:
    """유료 모델을 지정하지 않은 경우 기존 텍스트·비전 설정을 적용한다."""
    if model or os.environ.get("PAID_LLM_MODEL", "").strip():
        return model or DEFAULT_GEMINI_MODEL, model or DEFAULT_GEMINI_MODEL
    text = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_GEMINI_MODEL
    return text, os.environ.get("GEMINI_VISION_MODEL", "").strip() or text


def get_paid_llm(*, has_free_gemini: bool) -> tuple[str, str]:
    """선택한 유료 모델과 해당 공급자의 키를 반환한다."""
    explicit_model = os.environ.get("PAID_LLM_MODEL", "").strip().lower()
    model = explicit_model
    if not model:
        legacy_backend = os.environ.get("LLM_BACKEND", "").strip().lower()
        paid_gemini = os.environ.get("GEMINI_API_KEY_PAID", "").strip()
        if legacy_backend in ("gemini", "openai"):
            return DEFAULT_GEMINI_MODEL, paid_gemini
        fallback_key = os.environ.get("OPENAI_FALLBACK_API_KEY", "").strip()
        if has_free_gemini and fallback_key:
            return LUNA_MODEL, fallback_key
        if paid_gemini:
            return DEFAULT_GEMINI_MODEL, paid_gemini
        model = LUNA_MODEL
    key_name = PAID_LLM_KEYS.get(model)
    if key_name is None:
        print(f"PAID_LLM_MODEL은 다음 값 중 하나여야 합니다: {', '.join(PAID_LLM_KEYS)}", file=sys.stderr)
        return model, ""
    key = os.environ.get(key_name, "").strip()
    if model == LUNA_MODEL:
        # 이전 호환 서버용 키가 공식 OpenAI 엔드포인트에 전달되지 않도록 한다.
        old_base_url = os.environ.get("OPENAI_BASE_URL", "").strip().rstrip("/")
        if old_base_url and old_base_url != OPENAI_API_BASE_URL:
            key = ""
        if explicit_model:
            key = key or os.environ.get("OPENAI_FALLBACK_API_KEY", "").strip()
    return model, key


GEMINI_TIMEOUT_MS = _env_int("GEMINI_VISION_TIMEOUT_MS", 30000)

# 무료키 실패(429 등) 시 유료키로 전환 후 다시 무료키를 시도하기까지의 쿨다운(초)
FREE_KEY_COOLDOWN_SEC = _env_float("FREE_KEY_COOLDOWN_SEC", 60.0)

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
