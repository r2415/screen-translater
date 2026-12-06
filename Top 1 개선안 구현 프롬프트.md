`screen-translater` 프로젝트에 대해 아래 개선 작업(원샷 JSON 2단계 디커플링, `media_resolution` 최적화, 세로쓰기 지침·반복 루프 방어, Gemini 3.5 API 규격 교정)을 구현해줘.

## 0. 작업 전 필수 확인
코드를 수정하기 전에 다음 파일을 먼저 읽고 현재 구조와 인터페이스를 정확히 파악해:
- `ARCHITECTURE.md`, `config.py`, `main.py`
- `llm/backend.py`
- `ocr/vision.py`, `ocr/preprocess.py`, `ocr/fallback.py`
- `morph/tokenizer.py`, `dictionary/lookup.py`
- `ui/overlay.py` 및 기존 테스트 파일

또한 현재 가상환경에 설치된 `google-genai`(또는 사용 중인 Gemini SDK)의 버전과 실제 타입 정의를 코드/패키지에서 직접 확인해서 `media_resolution`, `thinking_level`, `system_instruction`, Structured Outputs 필드명이 설치된 SDK와 100% 일치하게 작성해.

---

## 1. 구현 범위 및 세부 요구사항

### A. `llm/backend.py`: 원샷 출력 스키마 경량화 & 세로쓰기·반복 루프 방어
1. **출력 스키마 축소**:
   - `ONE_SHOT_VISION_PROMPT`에서 `words` 배열 생성 지침을 완전히 제거하고, **원문 전사(`sentence`)와 한국어 번역(`translation`) 2개 필드만** 출력하도록 경량화해. (기존 코드에서 키 이름을 축약형/전체형 중 무엇으로 쓰는지 확인해 `extract_partial_scene` 및 내부 모델과 일관되게 맞춰줘.)
   - `analyze_image_stream()`의 부분 파서(`extract_partial_scene`)가 스트리밍 도중 `sentence` 필드가 닫힌 시점(`sentence_done` 등)을 즉시 감지할 수 있도록 개선해.
2. **세로쓰기 지침 및 멀티모달 파트 순서**:
   - `ONE_SHOT_VISION_PROMPT` 상단에 세로쓰기 규칙을 명시해: *"세로쓰기 일본어는 가장 오른쪽 열부터 왼쪽 열 순서로, 각 열은 위에서 아래로 전사하며 작은 후리가나(루비)는 본문 전사에서 제외한다."*
   - 단일 이미지 비전 요청 구성 시 **텍스트 프롬프트를 이미지 파트보다 앞 순서**에 배치해.
3. **반복 루프(Repetition Loop) 후처리 가드**:
   - VLM이 세로쓰기나 노이즈 이미지에서 동일 구절을 무한 반복하는 현상을 막기 위해, 전사/번역 후처리 함수에 정규식 가드를 추가해.
   - 동일 패턴(2자 이상 구절이 4회 이상 연속 반복되거나, 동일 문자가 비정상적으로 과다 반복되는 경우)을 탐지해 절단하되, 일본어 의성어·의태어(`わくわく`, `どんどん`, `あああ` 등 2~3회 정상 반복)는 훼손하지 않도록 주의해.
4. **캐시 호환성**:
   - `llm_cache.db`의 기존 캐시 포맷(`words` 포함 JSON)과 충돌하지 않도록 캐시 키 버전을 분리하거나 기존 레코드를 안전하게 처리해.

### B. `llm/backend.py`, `config.py`: Gemini 3.5 Flash-Lite API 규격 교정 & `media_resolution`
1. **폐기 파라미터 제거**:
   - Gemini 3.5+ 호출 경로에서 폐기된 `temperature`, `top_p`, `top_k`, `candidate_count`와 숫자형 `thinking_budget`, 그리고 마지막 `role: "model"` 프리필(prefill) 턴이 있다면 모두 제거해.
   - `thinking_level="minimal"`을 유지하고, 출력 형식 제어는 `system_instruction`과 공식 Structured Outputs(JSON 스키마)를 사용해.
   - OpenAI 호환 API 백엔드 경로가 별도로 있다면 해당 경로의 호환성은 깨뜨리지 마.
2. **이미지 해상도(`media_resolution`) 설정**:
   - VLM 이미지 파트에 기본값으로 `media_resolution="medium"`(560 토큰)을 적용해.
   - `.env` / `config.py`에 설정 항목(예: `VISION_MEDIA_RESOLUTION=medium`, 허용값 `low`/`medium`/`high`)을 추가해 필요 시 사용자가 `high`로 전환할 수 있게 해.
3. **기존 안정성 유지**:
   - `GeminiKeyFallback`(무료→유료 키 쿨다운 폴백) 동작은 그대로 유지해.

### C. `ocr/preprocess.py`, `main.py`: VLM 경로 2× 업스케일 비활성화
- VLM 경로(원샷 비전 분석 및 `GeminiVisionOcr`/`OpenAIVisionOcr`)로 이미지를 보낼 때는 `ocr/preprocess.py`의 2× 업스케일(`enhance`)을 적용하지 말고 크롭된 원본 이미지를 전달해.
- 2× 업스케일과 대비 보정은 로컬 오프라인 OCR 폴백(`manga-ocr`) 경로에서만 실행되도록 분기해.

### D. `main.py`, `ui/overlay.py`: 2단계 비동기 스트리밍 & 로컬 단어 칩 즉시 렌더링
1. **2단계 스트리밍 파이프라인**:
   - `_analyze_capture()`에서 `analyze_image_stream()`을 수신하다가 `sentence`가 완성되는 즉시(아직 `translation`이 스트리밍 중이더라도) 워커 스레드에서 `morph/tokenizer.py`(`fugashi` + `unidic-lite`, 기존 `_should_merge_with_prev` 활용형 병합 및 `format_inline_furigana` 유지)와 `dictionary/lookup.py`(`jamdict` JMdict/KANJIDIC2 + `hanja_kr.json`)를 실행해 단어 칩 데이터를 생성하고 Qt Signal Bridge로 `ui/overlay.py`에 먼저 표시해.
   - `translation`은 별도 시그널로 끊김 없이 계속 스트리밍 갱신해.
   - 단어 칩 클릭 시 상세 풀이(`explain_detail`)는 기존처럼 온디맨드 LLM 호출로만 동작하게 유지해.
2. **동시성·폴백 안전성**:
   - 기존 `req_id` 세대 가드를 모든 중간 시그널(원문, 칩, 스트리밍 번역, 완료)에 일관 적용해 이전 요청 결과가 최신 캡처를 덮어쓰지 않도록 보장해.
   - 원샷 실패 시 오프라인 폴백 경로(`ocr.ocr()` → `analyze_text()` / `fugashi`)도 변경된 데이터 구조와 충돌 없이 정상 동작하게 맞춰줘.

---

## 2. 범위 제한 (이번 작업에서 하지 말 것)
- 오버레이 UI 디자인 전면 개편, Win32 `WS_EX_NOACTIVATE`/클릭 스루 변경(별도 작업 예정)
- 이전 대사 슬라이딩 윈도우 문맥 주입 및 용어집 추가(별도 작업 예정)
- 로컬 OCR 엔진 교체(`OneOCR`/`VOCR6`) 및 FSRS-6 교체(별도 작업 예정)

---

## 3. 테스트 및 검증
작업 완료 후 `pytest`로 기존 테스트와 함께 아래 항목을 검증하는 단위 테스트를 추가·실행하고 결과를 보고해줘:
1. 스트리밍 부분 파서가 `translation` 완료 전에 `sentence` 완성을 정확히 감지하는지 검증
2. 로컬 `morph` + `dictionary` 파이프라인이 일본어 문장(활용형 병합 + 한자 훈음/음독/훈독 포함)을 오버레이 칩 스키마로 정상 변환하는지 검증
3. 반복 루프 가드가 4회 이상 비정상 반복 문자열을 절단하면서도 `わくわく`, `どんどん`, `あああ` 같은 정상 표현은 유지하는지 검증
4. Gemini VLM 요청 빌더가 (a) 텍스트 파트를 이미지 앞에 배치하는지, (b) `media_resolution="medium"`을 설정하는지, (c) 폐기 파라미터(`temperature`, `top_p`, `top_k`, `candidate_count`, `thinking_budget`, model prefill)를 포함하지 않는지, (d) VLM 경로에서 2× 업스케일을 건너뛰는지 검증

마지막에 변경된 파일 목록, 확인한 SDK 버전/필드명, 테스트 실행 결과를 간결하게 정리해줘.