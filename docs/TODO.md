# 미해결 문제

- [ ] **ST-037 · P2 · 실제 Supabase 프로젝트 E2E 검증** (`6c36211..34bbc01`, [review/supabase_sync.py](../review/supabase_sync.py), [supabase/schema.sql](../supabase/schema.sql)). 모의 PostgREST와 로컬 PostgreSQL 검증은 완료했습니다. 실제 원격 프로젝트에서 Push/Pull과 변경 번호 커서 동작을 확인해야 합니다.

- [ ] **ST-002 · P3 · Qt 스텁에서 드래그 회귀 테스트의 `QtTest` 가져오기 실패** (`d0084b9..a722d78`, [tests/test_release_fixes.py:25](../tests/test_release_fixes.py#L25)). PySide6가 없어 저장소의 Qt 스텁을 사용하면 드래그 취소를 확인하기 전에 `ModuleNotFoundError`가 발생합니다. 실제 PySide6 오프스크린 환경에서는 통과했고, PySide6 가져오기를 차단하고 스텁을 설치한 환경에서는 실패를 재현했습니다. 실제 Qt의 마우스 이벤트 검증을 유지하고, 스텁 환경에서는 오버레이 핸들러를 직접 호출해 드래그 취소를 검증합니다.
