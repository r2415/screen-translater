"""런타임 설정 (환경변수 / .env). 코드 수정 없이 키·백엔드·모델 교체."""

from __future__ import annotations

import os
import sys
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
    except Exception:
        pass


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
CAPTURE_HOTKEY = os.environ.get("CAPTURE_HOTKEY", "<alt>+c")
RECAPTURE_HOTKEY = os.environ.get("RECAPTURE_HOTKEY", "<alt>+r")
REVIEW_HOTKEY = os.environ.get("REVIEW_HOTKEY", "<alt>+v")
QUIT_HOTKEY = os.environ.get("QUIT_HOTKEY", "<alt>+x")


def _env_bool(name: str, default: bool = True) -> bool:
    val = os.environ.get(name)
    if val is None or not val.strip():
        return default
    return val.strip().lower() not in ("0", "false", "no", "off")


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
LLM_BACKEND = os.environ.get("LLM_BACKEND", "auto").strip().lower()

# Google Gemini (캡처/일반: 3.5-flash-lite, 단어장 일괄 정제: 4-hydrogen)
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
DEFAULT_GEMINI_REFINE_MODEL = "gemini-4-hydrogen"
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", DEFAULT_GEMINI_MODEL).strip() or DEFAULT_GEMINI_MODEL
GEMINI_VISION_MODEL = (
    os.environ.get("GEMINI_VISION_MODEL", "").strip() or GEMINI_MODEL
)
GEMINI_REFINE_MODEL = (
    os.environ.get("GEMINI_REFINE_MODEL", "").strip() or DEFAULT_GEMINI_REFINE_MODEL
)
GEMINI_TIMEOUT_MS = _env_int("GEMINI_VISION_TIMEOUT_MS", 30000)

# 무료키 실패(429 등) 시 유료키로 전환 후 다시 무료키를 시도하기까지의 쿨다운(초)
FREE_KEY_COOLDOWN_SEC = _env_float("FREE_KEY_COOLDOWN_SEC", 60.0)

# OpenAI 호환 API (OpenAI gpt-5.4-nano, Groq qwen/qwen3.8-27b, DeepSeek, Ollama 등)
OPENAI_API_KEY = os.environ.get("OPENAI_API_KEY", "").strip()
OPENAI_BASE_URL = (
    os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
)
DEFAULT_OPENAI_MODEL = "gpt-5.4-nano"
OPENAI_MODEL = os.environ.get("OPENAI_MODEL", DEFAULT_OPENAI_MODEL).strip() or DEFAULT_OPENAI_MODEL
OPENAI_REFINE_MODEL = (
    os.environ.get("OPENAI_REFINE_MODEL", "").strip() or OPENAI_MODEL
)

# 원샷(One-Shot) 모드: 캡처 1회 호출로 [원문 OCR + 한국어 번역 + 핵심 단어 풀이] 동시 추출
ONE_SHOT_MODE = _env_bool("ONE_SHOT_MODE", True)

# 비전 LLM 전송 이미지 최적화 설정 (긴 변 최대 픽셀, WebP 품질)
VISION_MAX_DIM = _env_int("VISION_MAX_DIM", 1080)
VISION_WEBP_QUALITY = _env_int("VISION_WEBP_QUALITY", 80)

VALID_VISION_MEDIA_RESOLUTIONS = ("low", "medium", "high")


def _env_media_resolution(
    name: str = "VISION_MEDIA_RESOLUTION",
    default: str = "medium",
) -> str:
    val = os.environ.get(name, default).strip().lower()
    if val in VALID_VISION_MEDIA_RESOLUTIONS:
        return val
    return default


# Gemini 비전 파트 media_resolution (허용값: low / medium / high, 기본 medium)
VISION_MEDIA_RESOLUTION = _env_media_resolution()
