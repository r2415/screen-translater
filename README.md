# screen-translater

일본어 미연시(비주얼노벨)를 할 때 **화면에 뜬 글자를 인식 → 의미 단위(형태소)로 쪼개 → 각 성분의 읽기·뜻·풀이**를 보여주는 개인용 Windows 도구.

키보드로 못 치는 어려운 한자도 화면째 인식해 바로 찾는다.

## 동작
```
핫키 → 화면 영역 드래그 → OCR → 형태소 분해 → 각 형태소 [읽기·기본형·품사·한국어 뜻]
   → 어려운 단어 클릭 → 한국어 문맥 설명(LLM)
   → 한자어 클릭 → 글자별 뜻·음(한국어 음 포함)
```

## 기술 스택
| 레이어 | 선택 |
|---|---|
| OCR | [manga-ocr](https://github.com/kha-white/manga-ocr) (미연시/만화 폰트·세로쓰기·후리가나 특화) |
| 형태소 분석 | fugashi + unidic-lite |
| 사전 | JMdict + KANJIDIC2 → SQLite |
| 화면 캡처 | DXcam (폴백 mss) |
| 전역 핫키 | pynput |
| GUI | PySide6 (반투명 오버레이) |
| LLM(문맥 설명) | Gemini 3.1 Flash-Lite (백업 3.5 Flash / Claude Haiku) |

## 요구사항
- **Windows 10/11**
- **Python 3.11** (python.org 64bit — Microsoft Store 빌드는 PyTorch DLL 로드 실패)

## 설치 (Phase 0 스파이크)
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-phase0.txt
python spike.py <이미지경로>
```

## 환경변수
| 변수 | 설명 |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio 무료 키 |
| `GEMINI_MODEL` | (선택) 기본 `gemini-3.1-flash-lite`, 백업 `gemini-3.5-flash` |
| `LLM_BACKEND` | (선택) `gemini`(기본) / `claude` |

> ⚠️ Gemini 무료 티어는 입력이 학습에 쓰일 수 있음. 개인정보 입력 금지(미연시 대사는 저위험).

## 라이선스 / 출처
- 코드: **MIT** (see [LICENSE](LICENSE))
- 사전 데이터 **JMdict / KANJIDIC2**: © [Electronic Dictionary Research and Development Group (EDRDG)](https://www.edrdg.org/), **CC BY-SA 4.0**. 빌드 스크립트로 받아 쓰며 레포에 데이터 동봉하지 않음.
- 상용 게임 스크린샷·텍스트는 저작권 → 레포에 포함하지 않음.
