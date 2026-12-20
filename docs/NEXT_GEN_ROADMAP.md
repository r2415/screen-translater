# screen-translater 차세대 로드맵 (Galaxy Book 4 Pro 16인치 기준)

타깃 하드웨어 프로파일:
- **Galaxy Book 4 Pro 16인치** (Intel Core Ultra 1세대 Meteor Lake, Intel Arc 내장 GPU, 공유 LPDDR5/X RAM, 지속 전력 PL1 ~28W, 2880×1800 120Hz OLED·HDR·HiDPI 175~200%)
- **명확한 제외 제약**:
  - Copilot+ PC 전용 NPU API(`Phi Silica`, NPU 전용 `TextRecognizer`) 미사용 (1세대 AI Boost ~11 TOPS).
  - 일본어 세로쓰기 OCR에 `DeepSeek-OCR` 계열 도입 금지 (CER 붕괴).
  - 게임 프로세스 DLL 인젝션 / DirectX·Vulkan `Present()` 후킹 절대 금지 (비침투 외부 오버레이 유지).
  - 16GB RAM 환경에서 `PLaMo 3 Translate 8B`, `Index-Translate 9B`, `Sarashina2.2-OCR (3B)` 및 실시간 ASR+TTS 동시 상주는 기본 비활성.

---

## Phase 1 (완료 — 워킹 트리 반영)
- **서사 메모리**: `memory/narrative.py` (SQLite FTS5 + Bi-Temporal 상태 추적, 쓰기 API 비용 0).
- **경량 하이브리드 번역**: `Gemini 3.5 Flash-Lite` 기본 + `PLaMo 3 Translate 2B`(Vulkan iGPU 권장) 어댑터 + `Index-Translate` 격리 슬롯 + `HeuristicQualityGate`.
- **초경량 CPU WSD & 의미 분산**: `cl-nagoya/ruri-v3-30m` ONNX 지연 로드(`intra_op_num_threads <= 4`) + `apply_semantic_burying`.
- **차세대 SRS 로깅 & 추상화**: `review_logs` (`answer_time_ms` 앞면→공개 정밀 계측, `grade_time_ms`, 당일 누적 카운트, `sibling_group_id`) + `BaseScheduler` / `SM2Scheduler`.
- **OLED HDR · HiDPI · UI 분리 · OCR 벤치**: 조건부 Reinhard 톤매핑(`HDR_TONEMAP_MODE=auto`), 비정수 HiDPI 실제 비율 보정, `AUTO_WATCH_INTERVAL_MS=1500` + 안정화 디바운스, 순수 Python `ui/controller.py`, `scripts/bench_ocr.py`.
- **Local-First Supabase 동기화**: `sync/supabase_sync.py` + `supabase/schema.sql` (`llm_cache.db` 제외).

---

## Phase 2 — 품질·음성·기억 모델 고도화

| 항목 | 설계 경계 | 갤북4 프로 16인치 전력/메모리 가이드 |
|---|---|---|
| **`COMETKiwi` QE 계단식 라우팅** | `llm/backend.py`의 `TranslationQualityGate` 인터페이스를 구현하는 `CometKiwiQualityGate` 플러그인 추가. `HeuristicQualityGate` 통과 문장에 대해서만 선택 실행해 로컬(`PLaMo 3 Translate 2B`) → 클라우드(`Gemini 3.5 Flash-Lite`) 에스컬레이션 정확도 향상. | 배터리 모드에서는 휴리스틱 단독 유지, 전원 연결(AC) 시 활성화 권장. |
| **`VOICEVOX CORE` CPU 예문 낭독** | 복습(`review/study.py`) 및 오버레이에서 필요할 때만 CPU로 단발 합성(온디맨드)하고 결과를 로컬 오디오 캐시에 저장. **실시간 ASR + TTS 동시 상주**는 공유 RAM 압박과 28W PL1 발열 때문에 기본 비활성화하고 `32GB RAM / AC 전원 전용 옵션`으로 분리. | 단발 TTS는 스레드 상한 4 이하 적용. 상시 음성 루프 금지. |
| **`RWKV-P` / `RWKV-Curve` / `FSRS-7` 활성화** | Phase 1에서 축적된 `review_logs`(`answer_time_ms`, `grade_time_ms`, `daily_review_count`, `daily_new_count`, `sibling_group_id`)를 기반으로 `review/srs.py`의 `BaseScheduler` 구현체(`FSRS7Scheduler`, `RWKVPScheduler`)를 교체 장착. | 오프라인 학습/튜닝은 유휴 시간 또는 AC 연결 시 배치 실행. |
| **`SudachiPy Mode C` + 피치 악센트** | `morph/tokenizer.py`의 토크나이저 인터페이스를 확장해 복합어 보존에 유리한 `SudachiPy Mode C`를 선택 옵션으로 제공하고, 오픈 피치 악센트 사전(예: UniDic/OJAD 기반 로컬 매핑)을 오버레이 후리가나/복습 뒷면에 표시. | 사전 메모리는 mmap/SQLite 지연 조회로 상주 RAM 최소화. |

---

## Phase 3 — 차세대 런타임 & UI · 멀티모달 확장

| 항목 | 설계 경계 | 갤북4 프로 16인치 제약 대응 |
|---|---|---|
| **`Windows ML` 동적 EP + D3D11/12 제로카피** | ONNX 추론기(WSD, QE 등)에 `OpenVINO EP`(Intel Arc iGPU / Meteor Lake 최적화) 및 `WebGPU EP` 동적 선택 계층 도입. **NPU LLM 실행은 제외** (AI Boost ~11 TOPS 한계). 캡처 경로는 향후 WGC(Windows Graphics Capture) 기반 D3D11/12 제로카피 텍스처로 확장하되 게임 프로세스 후킹은 금지. | OS 드라이버가 제공하는 동적 EP만 사용하고 미지원 시 CPU EP(4 스레드 상한)로 즉시 폴백. |
| **`Slint` 또는 Dual-Surface 외부 HUD** | Phase 1에서 분리한 순수 Python `ui/controller.py` 상태 머신을 그대로 유지한 채, 프레젠테이션 계층만 `Slint`(저전력 네이티브) 또는 `Tauri v2` 기반 외부 HUD로 교체 가능. | 120Hz OLED 잔상·전력 절감을 위해 정적 상태에서 불필요한 리페인트 금지, `WS_EX_NOACTIVATE` 포커스 미탈취 유지. |
| **이벤트 게이팅 `Gemini 3.8 Live` (텍스트 전용 출력)** | 상시 오디오/비디오 스트리밍 대신, 대사 변화 안정화 또는 사용자 트리거가 발생한 시점에만 프레임을 전송하는 이벤트 게이팅 세션으로 연동. 출력은 텍스트 전용(번역/뉘앙스)으로 제한해 스피커/TTS 경합과 발열·토큰 비용을 억제. | 키 미설정 또는 오프라인 시 기존 단건 원샷 파이프라인으로 무중단 폴백. |
