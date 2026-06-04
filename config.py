"""런타임 설정 (환경변수 / .env). 코드 수정 없이 키·백엔드 교체."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv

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
REPEAT_HOTKEY = os.environ.get("REPEAT_HOTKEY", "<alt>+r")  # 마지막 영역 드래그 없이 재캡처
REVIEW_HOTKEY = os.environ.get("REVIEW_HOTKEY", "<alt>+v")
QUIT_HOTKEY = os.environ.get("QUIT_HOTKEY", "<alt>+x")

# LLM (Phase 2)
LLM_BACKEND = os.environ.get("LLM_BACKEND", "gemini")
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.1-flash-lite")
