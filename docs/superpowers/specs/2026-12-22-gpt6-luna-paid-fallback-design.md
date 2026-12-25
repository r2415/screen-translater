# GPT-6 Luna 유료 폴백 설계

2026-12-22 · `feat/gpt6-luna-paid-fallback` · 기준 커밋 `1cd39e6`

## 동작

Gemini 무료 키를 주 백엔드로 사용한다. `LLM_BACKEND=auto`에서 무료 Gemini를 구성할 수 있고 `OPENAI_FALLBACK_API_KEY`가 설정되어 있으면 유료 폴백으로 GPT-6 Luna를 선택한다. 원샷 이미지 분석, OCR 후 텍스트 분석, 단독 비전 OCR, 번역과 단어 설명은 같은 공급자 전환 상태를 사용한다.

| 구성 | 백엔드 선택 |
| --- | --- |
| `auto` + 무료 Gemini + `OPENAI_FALLBACK_API_KEY` | 무료 Gemini → GPT-6 Luna. 두 유료 키가 있어도 Luna를 선택한다. |
| `auto` + 폴백 키 미설정 또는 무료 Gemini 구성 불가 | 현재 자동 선택 규칙을 사용한다. 유료 Gemini와 일반 OpenAI 호환 키는 기존 용도로 사용된다. |
| `LLM_BACKEND=gemini` / `openai` | 현재 명시 모드의 선택 규칙을 적용한다. |

도입 시 `.env`에서 `LLM_BACKEND=auto`와 `GEMINI_API_KEY`를 확인하고 공식 OpenAI API 키를 `OPENAI_FALLBACK_API_KEY`에 추가한 뒤 앱을 재시작한다. 기존 폴백으로 돌아갈 때는 전용 키 설정을 비우고 재시작한다.

## 전환과 실패 처리

| 무료 Gemini 결과 | Luna 전환 |
| --- | --- |
| 정상 응답 또는 캐시 적중 | 받은 결과를 사용한다. |
| 429·할당량 초과, 일시적인 5xx 또는 연결·타임아웃 오류 | 현재 작업을 Luna로 한 번 넘긴다. `FREE_KEY_COOLDOWN_SEC` 동안 두 경로가 Luna를 사용하고, 만료 후 무료 Gemini를 다시 시도한다. |
| 401·403 또는 Gemini의 명시적인 키 인증 오류 | 현재 프로세스에서 Luna를 사용한다. 다음 앱 실행에서 무료 Gemini를 다시 확인한다. |
| 취소, 기타 4xx, 로컬 처리 오류, 빈 응답 | 새 Luna 전환 없이 해당 경로의 취소 또는 결과·오류 처리를 따른다. 빈 비전 결과는 기존 OCR 경로로 진행할 수 있다. |

- 전환 가능한 오류는 Gemini SDK의 상태 코드·오류 사유와 전송 예외로 판별한다. 단어장 배치 정제는 기존 규칙에 따라 무료 Gemini의 네트워크·타임아웃 오류에서 즉시 유료 재호출을 생략한다. 설명 프리페치는 현재 활성 백엔드를 사용하며 실패하면 빈 결과를 반환하는 동작을 따른다.
- 요청 취소 여부를 공급자 선택 전, 폴백 상태 변경 전후, HTTP 요청 직전과 스트림 처리 중에 확인한다. 취소된 응답은 표시·캐시 저장에서 제외한다. 기존 `req_id`와 `Bridge`를 통해 GUI에 결과를 전달한다. 이미 전송된 요청은 서버에서 처리될 수 있다.
- Luna 요청은 작업별로 한 번 전송한다. 일반 OpenAI 호환 모드에서 사용하는 HTTP 400·빈 스트림 재전송은 Luna 경로에서 생략한다. 원샷 분석 실패 시 현재 단계별 경로인 단독 OCR, `manga-ocr`, 텍스트 분석 또는 로컬 형태소 분석을 이용한다. Luna 구성에서는 두 번째 유료 공급자를 연결하지 않는다.

## 구현 지점

1. `config.py`와 `.env.example`에 `OPENAI_FALLBACK_API_KEY`를 추가하고 `README.md`에 활성 조건과 되돌리는 방법을 적는다. 전용 키는 `https://api.openai.com/v1`의 `gpt-6-luna`에만 사용한다. `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL`은 일반 호환 모드 설정으로 사용한다.
2. `llm/backend.py`의 `build_explainer()`와 `ocr/vision.py`의 `build_vision_ocr()`가 같은 활성 조건을 사용하도록 한다. 해당 조건에선 `GeminiKeyFallback`에 무료 Gemini와 Luna를 직접 연결하고 `SHARED_GEMINI_KEY_STATE`로 쿨다운과 인증 실패를 공유한다. 세션 전환 로그에는 공급자, 상태 코드, 오류 분류와 쿨다운을 남긴다.
3. 두 Luna 클라이언트는 기존 `OpenAICompatExplainer`, `OpenAIVisionOcr`와 리다이렉트를 차단하는 HTTPS 전송을 재사용한다. Chat Completions 요청에는 `reasoning_effort="none"`을 지정하고 `temperature`는 모델 기본값을 사용한다. 원샷·텍스트 분석과 배치 정제에는 현재 JSON 모드와 파서를 사용하며 단독 OCR은 텍스트로 받는다. [Luna 모델 명세](https://developers.openai.com/api/docs/models/gpt-6-luna) · [Chat Completions 요청 명세](https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create)
4. 기존 WebP 인코딩, 프롬프트, SSE 파싱, 영속 캐시를 재사용한다. 공급자별로 스트림 버퍼를 따로 쓰고, 이미 Gemini 부분 결과가 표시된 상태에서 전환했다면 Luna의 원문과 번역이 모두 준비된 부분 결과부터 표시한다. 정상 종료한 결과에 대해 기존 파서를 적용한 뒤 결과를 캐시한다. [이미지 입력 명세](https://developers.openai.com/api/docs/guides/images-vision#image-input-requirements) · [JSON 모드 명세](https://developers.openai.com/api/docs/guides/structured-outputs#json-mode)

## 구현 후 검증

- 두 팩토리를 각각 호출해 설정 조합별로 위 표의 공급자가 선택되는지 확인한다. 전용 키와 이미지가 `OPENAI_BASE_URL`에 설정된 호환 서버나 리다이렉트 대상에 전달될 수 없는지 HTTP 목으로 검증한다.
- 무료 정상 응답·캐시 적중은 Luna 호출 0회, 429는 해당 작업에 대해 1회인지 확인한다. 설명기에서 발생한 429를 OCR이 공유하고 OCR에서 발생한 인증 실패를 설명기가 공유하는지 확인한다. 가짜 단조 시계로 쿨다운 만료 후 무료 Gemini 재시도를 검증한다.
- Esc 직후 Gemini가 429를 반환하는 경우, 이미 쿨다운 중인 경우, Luna 응답 중 취소하는 경우를 검증한다. 비전에서 텍스트까지 취소가 전파되는지, 서로 다른 공급자의 응답이 한 스트림으로 합쳐지지 않는지 확인한다.
- Luna 400·429·빈 스트림에서는 같은 요청을 재전송하지 않고 기존 오류 처리로 이어지는지 확인한다. 원샷 스트리밍과 비스트리밍, 단독 OCR, 텍스트 분석과 배치 정제의 요청·응답 계약을 검증한다.
- `.venv\Scripts\python.exe -m pytest -q`로 Windows 헤드리스 회귀 테스트를 실행한다. 실제 키로 테스트할 수 있는 환경에서는 일본어 테스트 이미지와 텍스트로 모델 접근 권한, JSON 모드, WebP, SSE, 번역·OCR 결과를 각각 확인한다. 이번 설계에서는 공식 명세를 확인했으며 실제 API 응답은 검증 전이다.
