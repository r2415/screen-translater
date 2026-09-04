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
| OCR | **Gemini 비전 주력** (여러 줄·세로쓰기·여러 말풍선까지 모든 문장 인식) → 키 없음/오프라인/실패 시 [manga-ocr](https://github.com/kha-white/manga-ocr) 폴백 |
| 형태소 분석 | fugashi + unidic-lite |
| 사전 | JMdict + KANJIDIC2 → SQLite |
| 화면 캡처 | DXcam (폴백 mss) |
| 전역 핫키 | pynput |
| GUI | PySide6 (반투명 오버레이) |
| LLM(문맥 설명) | Gemini 3.5 Flash-Lite (무료키 실패 시 유료키로 전환) |

## 요구사항
- **Windows 10/11**
- **Python 3.11** (python.org 64bit — Microsoft Store 빌드는 PyTorch DLL 로드 실패)

## 설치
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 사전 DB(JMdict+KANJIDIC2 ~325MB) 1회 설치 (jamdict-data 가 Windows 빌드 실패해서 별도 스크립트)
python tools\setup_jamdict_db.py

# LLM 한국어 설명 쓰려면 키 설정
copy .env.example .env   # 그리고 .env 의 GEMINI_API_KEY 채우기

# 실행
python main.py
```

## 환경변수 (`.env`)
| 변수 | 설명 |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio 무료 키 (OCR=비전 주력 + LLM 설명. 없으면 OCR 은 manga-ocr 로, 설명은 생략) |
| `GEMINI_API_KEY_PAID` | (선택) 무료키 실패 시 자동 전환할 유료 키 |
| `GEMINI_MODEL` | (선택) 기본 `gemini-3.5-flash-lite` (설명·번역·비전OCR 공용) |
| `GEMINI_VISION_MODEL` | (선택) 비전 OCR 만 다른 모델로 |

> ⚠️ Gemini 무료 티어는 입력이 학습에 쓰일 수 있음. 개인정보 입력 금지(미연시 대사는 저위험).

## 사용
1. `python main.py` → 콘솔에 "준비 완료" (사전:O LLM:O/X)
2. **Alt+C** → 글자 영역 드래그 (Ctrl 미사용 — 미연시 스킵과 안 겹침)
3. **Alt+R** → 드래그 없이 **마지막 영역 재캡처** (대사창은 위치 고정 → 다음 줄도 Alt+R 한 번. 저장된 영역 없으면 드래그로 폴백)
4. 형태소 칩(읽기+표면형)에 마우스 올리면 기본형·품사 툴팁
5. 칩 **클릭** → 한자 글자별(음/훈·한국어 음) + **LLM 한국어 설명** 표시
6. 원하는 단어만 **＋ 단어장 추가** 버튼으로 직접 저장 (클릭만으론 저장 안 됨)
7. **Alt+V** → 단어장 창: 검색 · ★ · 삭제 · **CSV 내보내기**(Excel/Anki 호환)
8. **Esc** 오버레이/창 닫기, **Alt+X** 종료

> 핫키는 `.env` 에서 변경 가능 (`CAPTURE_HOTKEY` / `REPEAT_HOTKEY` / `REVIEW_HOTKEY` / `QUIT_HOTKEY`).

## 배포 (.exe 빌드)
Python 설치 없이 실행할 .exe 만들기:
```powershell
pip install pyinstaller
pyinstaller build.spec --noconfirm
# 결과: dist\screen-translater\screen-translater.exe
```
- onedir 빌드(폴더 통째 배포). torch 포함이라 폴더 수백 MB.
- **모델/사전은 미포함**: manga-ocr 모델(~400MB, 폴백용)은 폴백이 처음 작동할 때 `~/.cache/huggingface` 로(비전 키 있으면 평소엔 안 받음), 사전은 `python tools\setup_jamdict_db.py` 로 `~/.jamdict` 에 받아야 함.
- `.env`(API 키)는 exe 폴더에 같이 두면 됨.
- 빌드 검증: `screen-translater.exe --selftest` → `SELFTEST OK` 출력.

## 라이선스 / 출처
- 코드: **MIT** (see [LICENSE](LICENSE))
- 사전 데이터 **JMdict / KANJIDIC2**: © [Electronic Dictionary Research and Development Group (EDRDG)](https://www.edrdg.org/), **CC BY-SA 4.0**. 빌드 스크립트로 받아 쓰며 레포에 데이터 동봉하지 않음.
- 상용 게임 스크린샷·텍스트는 저작권 → 레포에 포함하지 않음.
