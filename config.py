"""런타임 설정 (환경변수 / .env). 코드 수정 없이 키·백엔드 교체."""

import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")  # 있으면 로드 (없어도 무방)

# 전역 핫키 (pynput GlobalHotKeys 표기법)
CAPTURE_HOTKEY = os.environ.get("CAPTURE_HOTKEY", "<ctrl>+<shift>+j")
REVIEW_HOTKEY = os.environ.get("REVIEW_HOTKEY", "<ctrl>+<shift>+l")
QUIT_HOTKEY = os.environ.get("QUIT_HOTKEY", "<ctrl>+<shift>+q")

# LLM (Phase 2)
LLM_BACKEND = os.environ.get("LLM_BACKEND", "gemini")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
