"""pytest 공통 픽스처: 헤드리스(X11 없음) 환경에서 pynput 안전 스텁 설치."""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock


def _install_pynput_stub_if_needed() -> None:
    if "pynput" in sys.modules:
        return
    try:
        from pynput import keyboard as _kb  # noqa: F401
    except Exception:
        mod = types.ModuleType("pynput")
        kb = types.ModuleType("pynput.keyboard")
        kb.GlobalHotKeys = MagicMock()
        mod.keyboard = kb
        sys.modules["pynput"] = mod
        sys.modules["pynput.keyboard"] = kb


_install_pynput_stub_if_needed()
