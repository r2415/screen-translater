# screen-translater

일본어 미연시(비주얼노벨)·만화·게임을 플레이할 때 **화면의 일본어를 캡처 → 한국어 번역 + 의미 단위(단어·구절) 분해 → 읽기·문맥 뜻·한자 풀이**를 즉시 보여주고, 모르는 단어는 카드형 단어장에 저장해 **SM-2 간격반복(SRS)**으로 복습하는 Windows 도구.

## 핵심 특징 & 동작 흐름
```text
Alt+C (영역 드래그) / Alt+R (직전 영역 재캡처) / 자동 감시(W)
  └─> [원샷 비전 LLM 스트리밍 1회 호출] (실패·미설정 시 manga-ocr + fugashi 오프라인 폴백)
        ├─ 상단: 일본어 원문(후리가나 토글 지원) + 한국어 번역 (스트리밍 조기 표시)
        ├─ 중단: 자동 줄바꿈(FlowLayout) 단어 칩 (저장된 단어는 ★ 표시, Shift+클릭으로 연어 병합)
        └─ 하단: 단어 선택 시 [한국어 한자 훈음·음독·훈독] + [문맥 뜻] 즉시 표시
              └─> '＋ 단어장 추가 (S)' → SQLite 단어장 저장 · 미정제 항목 AI 정제 · SM-2 복습
```

- **실시간 스트리밍 & 한국어 전용 출력**: 원샷 비전 호출로 원문·번역·단어 풀이를 1회 요청으로 수신하며, 영어 뜻·로마자·마크다운 기호를 제거하고 한국어/일본어 중심으로 표시합니다.
- **재캡처·자동 감시·히스토리**: 직전 영역을 바로 다시 캡처(`Alt+R`/`R`)하거나 1.2초 간격 dHash 비교로 대사 변화를 자동 감시(`W`)할 수 있으며, 최근 10건의 캡처 결과를 `[` / `]`로 오갈 수 있습니다.
- **오프라인 한자 풀이**: 내장 `dictionary/hanja_kr.json` 한국어 훈음 테이블과 `jamdict`(KANJIDIC2) 음독·훈독을 결합해 대기시간 없이 한자를 분해합니다.
- **카드형 단어장 & AI 정제**: JLPT 등급 필터, 키워드 검색, 구조화 설명(`[핵심]`/`[문맥]`/`[한자]`) 백그라운드 일괄 정제, CSV/Anki TSV 내보내기 및 AnkiConnect 동기화를 지원합니다.
- **3가지 SM-2 복습 모드**: `일→한`, `빈칸 채우기`, `한→일` 모드와 일본어 TTS 발음(`P`), 오답 당일 재확인, 누적 오답(Leech) 자동 `★` 표시를 제공합니다.

## 기술 스택
| 레이어 | 선택 |
|---|---|
| 원샷 비전 / LLM | Gemini Helium, Gemini 3.5 Flash-Lite, Claude Haiku 5.5, GPT-6 Luna(유료 기본값) |
| 오프라인 폴백 OCR | [manga-ocr](https://github.com/kha-white/manga-ocr) (키 없음/오프라인/실패 시 지연 로드, 업스케일·대비 보정·세로/가로 줄 분할 전처리 포함) |
| 오프라인 형태소 분석 | `fugashi` + `unidic-lite` (용언+조동사·보조동사·접미사·`名詞+する` 활용형 자동 병합) |
| 오프라인 사전 & 한자 | `jamdict` (JMdict + KANJIDIC2 SQLite) + 내장 한국어 한자 훈음 테이블 (`dictionary/hanja_kr.json`) |
| 화면 캡처 / GUI | `PySide6` (DPI 보정 Spotlight 영역 선택, 반투명·리사이즈 가능 오버레이, 카드형 단어장) |
| 전역 핫키 / 트레이 | `pynput` 전역 단축키, 시스템 트레이 아이콘, 단일 인스턴스 뮤텍스 |
| 저장소 / 복습 | `SQLite` (WAL 모드) + SM-2 간격반복(SRS) + AnkiConnect(v6) |

## 요구사항
- **Windows 10/11** (권장 및 공식 지원 대상)
- **Python 3.11** (python.org 64bit — Microsoft Store 빌드는 PyTorch DLL 로드 실패)

## 설치 및 실행
```powershell
py -3.11 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

# 오프라인 사전 DB(JMdict+KANJIDIC2 ~325MB) 1회 설치 (jamdict-data Windows 빌드 실패 우회)
python tools\setup_jamdict_db.py

# LLM 설정 (.env를 만든 뒤 사용할 API 키 입력)
copy .env.example .env

# 실행 (또는 run.bat 실행)
python main.py
```

- **단일 인스턴스**: 이미 실행 중이면 중복 실행을 차단합니다(Windows `Local\ScreenTranslaterSingleInstance` 뮤텍스).
- **시스템 트레이 메뉴**: 백그라운드로 상주하며 `영역 캡처 (Alt+C)`, `직전 영역 재캡처 (Alt+R)`, `최근 번역 다시 보기`, `단어장 / 복습 (Alt+V)`, `종료 (Alt+X)` 메뉴를 제공합니다.

## 환경변수 (`.env`)

### 유료 모델과 API 키

`.env`의 `PAID_LLM_MODEL`에 아래 모델 ID를 입력하고 해당 키를 채운 뒤 앱을 다시 실행합니다. 값을 비워 두면 기존 설정을 따릅니다. 기존 `LLM_BACKEND=gemini` 설정은 무료 Gemini와 설정된 유료 Gemini 키를 사용합니다. 기존 `LLM_BACKEND=openai` 설정은 `OPENAI_BASE_URL`과 `OPENAI_MODEL`의 OpenAI 호환 서버와 모델을 우선 사용합니다. 세 키를 모두 저장해 두고 모델 ID만 바꿀 수 있습니다.

| 모델 | `PAID_LLM_MODEL` | API 키 |
|---|---|---|
| GPT-6 Luna (기본) | `gpt-6-luna` | `OPENAI_API_KEY` |
| Gemini Helium | `gemini-helium` | `GEMINI_API_KEY_PAID` |
| Gemini 3.5 Flash-Lite | `gemini-3.5-flash-lite` | `GEMINI_API_KEY_PAID` |
| Claude Haiku 5.5 | `claude-haiku-5-5` | `ANTHROPIC_API_KEY` |

네 모델 모두 원샷 OCR·번역·단어 풀이, 단독 OCR, 단어장 AI 정제에 사용할 수 있습니다. `GEMINI_API_KEY`를 설정하면 무료 Gemini를 먼저 사용합니다. 무료 할당량 초과나 일시 오류가 발생하면 원샷과 단독 OCR이 전환 상태를 공유하며 선택한 유료 모델을 사용합니다. 쿨다운이 지나면 무료 Gemini를 다시 시도합니다. 인증 오류가 발생한 경우에는 앱을 재시작할 때 무료 키를 다시 시도합니다.

무료 키는 기본적으로 Gemini 3.5 Flash-Lite를 사용합니다. 무료·유료 모두 [Gemini Helium](https://aistudio.google.com/docs/models/gemini-helium)을 사용하려면 `.env`에 다음 두 줄을 설정합니다. 무료 키에서 Flash-Lite를 유지하려면 첫 줄을 `FREE_GEMINI_MODEL=gemini-3.5-flash-lite`로 바꿉니다.

```dotenv
FREE_GEMINI_MODEL=gemini-helium
PAID_LLM_MODEL=gemini-helium
```

기존 설정에서 `PAID_LLM_MODEL`과 `FREE_GEMINI_MODEL`을 비워 두면 `GEMINI_MODEL`과 `GEMINI_VISION_MODEL`로 텍스트와 이미지 모델을 따로 지정할 수 있습니다.

유료 모델을 처음부터 사용하려면 `GEMINI_API_KEY`를 비웁니다. 선택한 유료 모델의 키가 비어 있을 때는 설정된 무료 Gemini 또는 로컬 OCR·형태소 분석을 사용합니다.

기존 `OPENAI_FALLBACK_API_KEY`만 설정한 경우 `PAID_LLM_MODEL=gpt-6-luna`를 지정하면 Luna를 사용할 수 있습니다. 유료 모델을 비운 자동 선택에서는 무료 Gemini를 구성할 수 있을 때 이 키를 폴백에 사용합니다. `OPENAI_API_KEY`로 옮길 때는 공식 OpenAI 키를 사용하고, 이전 호환 서버에 쓰던 `OPENAI_BASE_URL` 설정을 지웁니다. 자동 선택에서는 무료 Gemini와 Luna 전용 키가 함께 있으면 전용 키로 폴백합니다. 그 외에는 유료 Gemini 키가 일반 OpenAI 키보다 우선합니다. Gemini 키 없이 로컬 호환 서버를 사용하면 기존 서버 주소와 모델을 유지합니다.

### 파이프라인과 단축키

| 변수 | 기본값 | 설명 |
|---|---|---|
| `FREE_KEY_COOLDOWN_SEC` | `60.0` | 무료키 실패 후 유료키 유지 및 무료키 재시도까지의 쿨다운(초) |
| `GEMINI_VISION_TIMEOUT_MS` | `30000` | 네 모델의 네트워크 요청 타임아웃(ms) |
| `ONE_SHOT_MODE` | `true` | 캡처 1회 호출로 원문+번역+단어풀이를 동시 수신 (`0`/`false`/`no`/`off`로 비활성화) |
| `VISION_MAX_DIM` | `1080` | 비전 LLM 전송 이미지 긴 변 최대 픽셀(리사이즈) |
| `VISION_WEBP_QUALITY` | `80` | 비전 LLM 전송 WebP 압축 품질 (작은 캡처 `max(w, h) < 400`은 샤프닝 및 최소 품질 `92` 적용) |
| `CAPTURE_HOTKEY` | `<alt>+c` | 영역 캡처 전역 단축키 (`pynput` 표기) |
| `RECAPTURE_HOTKEY` | `<alt>+r` | 직전 영역 재캡처 전역 단축키 |
| `REVIEW_HOTKEY` | `<alt>+v` | 단어장 / 복습 창 열기 전역 단축키 |
| `QUIT_HOTKEY` | `<alt>+x` | 프로그램 종료 전역 단축키 |

> **참고**: 기본 단축키는 게임 스킵 키(`Ctrl`)와 Windows 입력기 전환(`Alt+Shift`)을 피하도록 구성되어 있습니다.
>
> ⚠️ Gemini 무료 티어는 입력이 학습에 쓰일 수 있습니다. 개인정보 입력을 피하세요(미연시·만화 대사는 저위험).

### Supabase 단어장 양방향 동기화 (선택)

1. Supabase 프로젝트의 SQL Editor에서 [supabase/schema.sql](supabase/schema.sql)을 실행합니다. 기존 프로젝트를 업그레이드할 때는 모든 기기의 동기화를 잠시 끄고 같은 스크립트를 다시 실행합니다. 모든 기기의 앱을 업데이트한 뒤 동기화를 다시 켭니다. 변경 번호를 사용하지 않던 버전에서 업그레이드하면 첫 동기화에서 원격 단어장을 다시 읽습니다.
2. Authentication에서 이메일·비밀번호 계정을 만듭니다. 이메일 확인이 활성화된 프로젝트에서는 계정 확인을 마친 뒤 진행합니다.
3. 앱 실행 폴더의 `.env`에 다음 설정을 추가하고 앱을 다시 실행합니다.

| 변수 | 값 |
|---|---|
| `SUPABASE_URL` | 프로젝트 HTTPS URL (로컬 개발은 `localhost`, `127.0.0.1`, `[::1]`의 HTTP도 허용) |
| `SUPABASE_ANON_KEY` | 프로젝트의 publishable 키 또는 기존 anon 키 |
| `SUPABASE_EMAIL` / `SUPABASE_PASSWORD` | Authentication에 등록한 계정 이메일과 비밀번호 |
| `SUPABASE_SYNC_ENABLED` | 기본값 `true`. `false`로 설정하면 로컬 단어장만 사용 |
| `SUPABASE_SYNC_DEBOUNCE_SEC` | 로컬 변경 후 동기화까지 대기하는 시간 (기본 2초) |
| `SUPABASE_TIMEOUT_SEC` | HTTP 요청 제한 시간 (기본 15초) |

앱 시작, 단어장 열기, 로컬 변경 후에 자동으로 동기화합니다. 단어장의 **Supabase 동기화** 버튼으로 즉시 실행할 수도 있습니다. 연결이 끊겨도 로컬에서 단어장과 복습 기능을 계속 사용할 수 있습니다. 미전송 변경은 다음 동기화에 포함됩니다. 여러 기기에서 같은 프로젝트와 계정을 사용하세요. 처음 연결한 계정과 프로젝트는 로컬 단어장에 기록됩니다.

같은 단어의 수동 설명과 **이 설명의 AI 정제 허용**이 충돌하면 사용자 선택을 저장한 시각을 비교합니다. 별표와 복습 기록은 설명과 별도로 병합합니다.

다른 기기의 편집과 업로드가 겹치면 서버가 해당 배치를 거부합니다. 다음 동기화에서 원격 변경을 불러와 보관된 로컬 변경과 병합합니다.

예문, 설명, 별표, 복습 기록, 삭제 상태가 Supabase에 저장됩니다. `.env`와 세션 캐시 파일은 다른 사람과 공유하지 마세요.

## 사용법 및 단축키

### 전역 단축키
| 단축키 | 동작 |
|---|---|
| `Alt+C` | 글자 영역 드래그 캡처 (선택 영역 하이라이트, 우클릭/Esc 취소) |
| `Alt+R` | 직전 캡처 영역 즉시 재캡처 (이전 영역이 없으면 드래그 캡처 실행) |
| `Alt+V` | 단어장 창 열기/포커스 (캡처·분석 진행 중에는 무시) |
| `Alt+X` | 프로그램 종료 |
| `Esc` | 진행 중인 영역 선택 취소, 또는 오버레이 닫기/로딩 취소 |

### 오버레이 조작 & 단축키
- **이동 / 크기 조절**: 상단 드래그 바(`⋮⋮ 드래그하여 이동`)나 빈 영역을 끌어 이동, 창 가장자리 또는 우하단 핸들(`◢`)을 끌어 크기 조절(핸들 **더블클릭** 시 자동 폭 복원).
- **텍스트 복사**: 상단 일본어 원문 및 번역 텍스트는 마우스 드래그로 선택·복사 가능.
- **단어 조회 & 연어 병합**: 단어 칩 클릭으로 한자 풀이(훈음·음독·훈독)와 한국어 문맥 설명 확인. `Shift+클릭`으로 인접 단어 칩을 하나의 연어(`連語`)로 병합해 조회·저장 가능.
- **저장 시 자동 정제**: 단어장에 추가/갱신할 때 구조화 설명(`[핵심]`/`[문맥]`/`[한자]`)이나 JLPT 등급이 비어 있으면 백그라운드에서 AI 정제를 수행해 자동 갱신합니다.

| 키 | 동작 |
|---|---|
| `1`–`9` | 1~9번째 단어 칩 선택 |
| `←` / `→` | 이전 / 다음 단어 칩 이동 |
| `S` / `Enter` | 현재 선택 단어(또는 병합 연어) 단어장 추가 / 갱신 |
| `F` | 상단 원문 인라인 후리가나 토글 |
| `T` | 문장 전체 번역 요청 (번역이 없을 때 표시) |
| `R` | 직전 영역 재캡처 |
| `W` | 자동 감시 토글 (1.2초 간격 dHash 변화 감지 시 자동 재번역) |
| `[` / `]` | 최근 캡처 히스토리 이전 / 다음 이동 (최대 10건) |
| `Esc` | 오버레이 닫기 및 진행 중인 로딩 취소 |

### 단어장 (`Alt+V`, 카드 뷰)
- **검색 & 필터**: 단어/읽기/한국어 설명/예문 실시간 검색(150ms 디바운스), `★ 중요만` 토글, `JLPT 등급` 탭(`전체`, `N1`~`N5`, `기타`), 50개 단위 `더 보기`.
- **카드 편집 / 관리**: 카드의 `✎` 버튼 또는 **카드 더블클릭**으로 `단어 정보 수정` 다이얼로그(읽기, 한국어 설명, 예문) 열기, `★`/`☆` 중요 표시, `✕` 삭제.
- **AI 일괄 정제 (`✨ AI 일괄 정제`)**: JLPT 등급이 비어 있는 단어를 10개 단위 배치로 백그라운드 정제(단어장 창을 열 때 미정제 항목이 있으면 자동 시작되며, 실행 중 버튼으로 중지 가능).
- **내보내기 & Anki 동기화**:
  - `CSV 내보내기`: Excel 호환 UTF-8 BOM(`vocab.csv`, 12개 컬럼).
  - `Anki TSV 내보내기`: HTML/태그 포함 TSV(`vocab_anki.tsv`, `screen-translater`, `JLPT::N*`, 품사 태그).
  - `AnkiConnect 동기화`: 로컬 AnkiConnect(`http://127.0.0.1:8765`, `ScreenTranslater` 덱, `Basic` 모델)로 신규 추가 및 중복 카드 안전 갱신(누적 오답 4회 이상은 `leech` 태그 부여).

### 간격반복 복습 (`복습 시작`)
- **3가지 학습 모드 (`M` 키 전환)**: `일→한`, `빈칸 채우기`(예문 속 대상 단어 마스킹), `한→일`.
- **세션 규칙**: 1회 최대 20장, 채점 버튼에 SM-2 다음 복습 간격 미리보기, `몰랐음` 선택 시 당일 세션 재확인(최대 2회, DB 간격 갱신은 최초 채점 1회만 반영).
- **Leech 자동 표시**: 누적 오답(`srs_lapses`)이 4회 이상이 되면 자동으로 `★` 중요 표시됩니다.

| 키 | 동작 |
|---|---|
| `M` | 학습 모드 순환 (`일→한` → `빈칸 채우기` → `한→일`) |
| `P` | 일본어 TTS 발음 재생 (`🔊 발음 (P)`) |
| `Space` / `Enter` | 정답 보기 (앞면일 때) |
| `1` / `2` / `3` | 채점: `몰랐음` / `애매함` / `알았음` (뒷면일 때) |
| `Esc` | 복습 창 닫기 |

## 데이터 및 캐시 저장 위치
| 경로 | 설명 |
|---|---|
| `~/.screen-translater/userdata.db` | 단어장·복습 기록 SQLite DB (WAL 모드) |
| `~/.screen-translater/supabase_session.json` | 선택적 Supabase 인증 세션 캐시 |
| `~/.jamdict/data/jamdict.db` | 오프라인 JMdict / KANJIDIC2 사전 DB (`tools\setup_jamdict_db.py` 설치) |
| `dictionary/hanja_kr.json` | 내장 한국어 한자 훈음 테이블 (`tools\build_hanja_kr.py`로 재생성 가능) |
| `~/.cache/huggingface` | `manga-ocr` 오프라인 모델 캐시 (비전 폴백/오프라인 모드 최초 사용 시 ~400MB 자동 다운로드) |

## 개발·테스트 및 배포 (`.exe` 빌드)
```powershell
# 개발 도구 설치 (pytest, ruff, pyinstaller)
pip install -r requirements-dev.txt

# 런타임 통합 자체검증 (PyTorch / PySide6 / 토크나이저 / 사전 DB / 단어장 DB / LLM 설정)
.venv\Scripts\python.exe main.py --selftest

# 단위 테스트 (헤드리스)
$env:QT_QPA_PLATFORM='offscreen'
.venv\Scripts\python.exe -m unittest discover -s tests -v

# 린트 확인
.venv\Scripts\ruff.exe check .

# PyInstaller onedir 빌드 및 검증
.venv\Scripts\pyinstaller.exe build.spec --noconfirm
dist\screen-translater\screen-translater.exe --selftest
```
- **참고 유틸리티**: `tools/make_test_image.py`는 저작권 걱정 없는 테스트용 일본어 이미지(`docs/sample.png`)를 생성합니다.
- **빌드 제외 항목**: `manga-ocr` 모델(~400MB)과 `jamdict.db`(~325MB)는 실행 파일 번들에 포함되지 않으며 사용자 홈 경로를 참조합니다. `dictionary/hanja_kr.json`은 번들에 포함됩니다.

## 라이선스 / 출처
- 코드: **MIT** (see [LICENSE](LICENSE))
- 사전 데이터 **JMdict / KANJIDIC2**: © [Electronic Dictionary Research and Development Group (EDRDG)](https://www.edrdg.org/), **CC BY-SA 4.0**. `tools/setup_jamdict_db.py`로 내려받아 사용하며 저장소에 동봉하지 않습니다.
- 오프라인 한국어 한자 훈음 테이블(`dictionary/hanja_kr.json`): `tools/build_hanja_kr.py`로 `libhangul`(`hanja.txt`), `NeoMindStd/HanjaDB`, `dahlia/shinjitai-table` 데이터를 조합해 생성합니다.
