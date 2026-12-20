# screen-translater

일본어 미연시(비주얼노벨)·만화·게임을 할 때 **화면에 뜬 일본어를 인식 → 한국어 번역 + 의미 단위(단어·구절) 분해 → 각 성분의 읽기·뜻·한자 풀이**를 즉시 보여주고, 모르는 단어는 단어장에 등록해 **간격반복(SRS)**으로 복습하는 Windows 도구.

## 핵심 특징 & 동작 흐름
```
Alt+C (영역 드래그)
  └─> [원샷 비전 LLM 1회 호출] (또는 오프라인 manga-ocr + fugashi 폴백)
        ├─ 상단: 일본어 원문 + 자연스러운 한국어 번역 (즉시 표시)
        ├─ 중단: 자동 줄바꿈(FlowLayout) 단어·구절 칩 (단어장 등록 단어는 ★ 표시)
        └─ 하단: 단어 클릭 시 대기시간 0초로 [문맥 뜻 + 한자 한국어 훈음/음독/훈독] 표시
              └─> '＋ 단어장 추가' (또는 S/Enter) → SQLite 단어장 저장 & SM-2 간격반복 복습
```

## 기술 스택
| 레이어 | 선택 |
|---|---|
| 원샷 비전 분석 / LLM | **Gemini 3.5 Flash-Lite (`gemini-3.5-flash-lite`)** 주력 (무료키 429 시 유료키 쿨다운 폴백) + **OpenAI 호환 API** (`gpt-5.4-nano`, Groq `qwen/qwen3.8-27b`, DeepSeek, Ollama) 지원 |
| 오프라인 폴백 OCR | [manga-ocr](https://github.com/kha-white/manga-ocr) (키 없음/오프라인/실패 시 지연 로드) |
| 오프라인 형태소 분석 | fugashi + unidic-lite (용언+조동사 활용형 자동 병합 토크나이저) |
| 오프라인 사전 | JMdict + KANJIDIC2 → SQLite (단어 뜻 + 한자 음·훈·한국어음·뜻) |
| 화면 캡처 / GUI | PySide6 (Spotlight 영역 선택 + 반투명 반응형 오버레이) |
| 전역 핫키 | pynput |

## 요구사항
- **Windows 10/11** (권장 및 공식 지원 대상)
- **Python 3.11** (python.org 64bit — Microsoft Store 빌드는 PyTorch DLL 로드 실패)

> ⚠️ **모바일 리눅스(Android / Termux) 환경 안내**:
> 본 도구는 데스크톱 GUI 환경(X11/Display, 전역 핫키 `pynput`, 화면 캡처 `mss`)에 특화되어 있어, Android/Termux 모바일 콘솔 환경에서는 다음 제약이 있습니다:
> - **화면 캡처 & 핫키 제한**: Android 샌드박스 정책상 다른 앱 화면 캡처 및 전역 핫키 가로채기 불가 (별도 MediaProjection 구현 필요).
> - **GUI 디스플레이 부재**: X11 서버(`Termux-X11` 또는 VNC) 없이 PySide6 그래픽 창 직접 렌더링 불가.
> - 모바일 리눅스에서는 단위 테스트(헤드리스 Mock 기반) 및 파서/API 백엔드 개발 목적으로만 동작합니다.

## 설치
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 사전 DB(JMdict+KANJIDIC2 ~325MB) 1회 설치 (jamdict-data 가 Windows 빌드 실패해서 별도 스크립트)
python tools\setup_jamdict_db.py

# LLM 설정 (.env 생성 후 GEMINI_API_KEY 또는 OPENAI_API_KEY 입력)
copy .env.example .env

# 실행
python main.py
```

## 환경변수 (`.env`)
| 변수 | 설명 |
|---|---|
| `GEMINI_API_KEY` | Google AI Studio 무료 키 (원샷 비전 OCR+번역+단어풀이 주력) |
| `GEMINI_API_KEY_PAID` | (선택) 무료키 429 할당량 초과 시 쿨다운(`FREE_KEY_COOLDOWN_SEC`, 기본 60초) 동안 전환할 유료 키 |
| `GEMINI_MODEL` | (선택) 기본 `gemini-3.5-flash-lite` (`gemini-3.8-flash`, `gemini-3.1-flash-lite` 등 지정 가능) |
| `GEMINI_VISION_MODEL` | (선택) 비전 분석만 다른 모델로 지정할 때 사용 |
| `GEMINI_REFINE_MODEL` | (선택) 단어장 일괄 정제 전용 모델 (기본 `gemini-4-hydrogen`) |
| `LLM_BACKEND` | (선택) `auto`(기본), `gemini`, `openai` |
| `OPENAI_API_KEY` | (선택) OpenAI / Groq / DeepSeek / OpenRouter API 키 |
| `OPENAI_BASE_URL` | (선택) 기본 `https://api.openai.com/v1` (Groq, DeepSeek, Ollama URL 지정 가능) |
| `OPENAI_MODEL` | (선택) 기본 `gpt-5.4-nano` (Groq: `qwen/qwen3.8-27b`, DeepSeek: `deepseek-chat` 등) |
| `OPENAI_REFINE_MODEL` | (선택) OpenAI 호환 백엔드 단어장 일괄 정제 전용 모델 (없으면 `OPENAI_MODEL` 사용) |
| `ONE_SHOT_MODE` | (선택) 기본 `true` (캡처 1회 호출로 번역+단어풀이 동시 수신) |
| `RECAPTURE_HOTKEY` | (선택) 직전 영역 재캡처 전역 핫키 (기본 `<alt>+r`) |

> ⚠️ Gemini 무료 티어는 입력이 학습에 쓰일 수 있음. 개인정보 입력 금지(미연시 대사는 저위험).

## 사용법 및 단축키
1. `python main.py` → 콘솔에 "준비 완료"
2. **Alt+C** (또는 오버레이 **✂ 새 영역 (C)**) → 글자 영역 드래그 (선택 영역이 밝게 하이라이트됨, Esc·우클릭 취소)
3. **Alt+R** (또는 오버레이 **R**) → 직전 캡처 영역 즉시 재캡처·재번역 (캐시 우회)
4. 캡처 즉시 **원문 + 한국어 번역 + 줄바꿈 단어 칩**이 오버레이에 표시됨
   - 오버레이 단축키: **1~9** / **←·→** 단어 선택, **Shift+클릭·드래그** 구절 병합, **F** 인라인 후리가나, **W** 고정 영역 자동 감시, **\[ / \]** 최근 히스토리 탐색, **T** 문장 전체 번역
5. 단어 칩 **클릭** → **한자 글자별(한국어 훈음·음독·훈독)** + **한국어 문맥 설명** 즉시 표시
6. **＋ 단어장 추가** 버튼 클릭 (또는 **S** / **Enter** 키) → 단어장에 기본형(`lemma`)으로 저장 (이미 저장된 단어는 칩에 ★ 표시)
7. **Alt+V** → 단어장 창 (카드 뷰):
   - 창 열림 시 미정제 단어를 백그라운드에서 20개씩 **AI 일괄 정제**(JLPT 등급·핵심 뜻·문맥·한자)
   - 검색 · JLPT 탭 · `★ 중요만` 필터 · 삭제 · **CSV / Anki TSV 내보내기** · **AnkiConnect 동기화**
   - 카드의 **수정(`✎`) 버튼 / 카드 더블클릭**으로 읽기·설명·예문 편집 가능
   - **복습 시작**: 간격반복(SM-2) 플래시카드 (**M** 일→한/빈칸 채우기/한→일 모드 전환, **P** 일본어 발음 재생, 채점 버튼에 다음 복습 간격 표시, '몰랐음' 선택 시 당일 세션 재복습)
8. **Esc** 오버레이/창 닫기, **Alt+X** 프로그램 종료

## 배포 (.exe 빌드)
Python 설치 없이 실행할 .exe 만들기:
```powershell
pip install pyinstaller
pyinstaller build.spec --noconfirm
# 결과: dist\screen-translater\screen-translater.exe
```
- 빌드 검증: `screen-translater.exe --selftest` → `SELFTEST OK` 출력.

## 라이선스 / 출처
- 코드: **MIT** (see [LICENSE](LICENSE))
- 사전 데이터 **JMdict / KANJIDIC2**: © [Electronic Dictionary Research and Development Group (EDRDG)](https://www.edrdg.org/), **CC BY-SA 4.0**. 빌드 스크립트로 받아 쓰며 레포에 데이터 동봉하지 않음.
- 로컬 번역 옵션: **Built with PLaMo** (`PLaMo 3 Translate 2B` ~1.8GB GGUF, `TRANSLATION_PROVIDER=local_plamo` 또는 `hybrid`).
  - Galaxy Book 4 Pro 16인치(Meteor Lake Intel Arc iGPU) 권장 실행: `llama-server -m plamo-3-translate-2b-Q4_K_M.gguf --ngl 99 -c 2048 --port 8080` (Vulkan iGPU 사용 시 CPU 대비 긴 프롬프트 TTFT ~5.5배 향상).
