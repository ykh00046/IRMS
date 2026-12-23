# 시험 공백 상위 5건 시험 추가 결과 (2026-11-26)

- 브랜치: `test/gap-top` (기준 5f2ad91), 작업 폴더 `C:/X/IRMS/.claude/worktrees/test-gap-top`
- 범위: 시험 파일만 추가했다. 운영 코드는 바꾸지 않았다. 기존 시험은 지우거나 건너뛰게 하거나 느슨하게 만들지 않았다.
- 근거 문서: `C:/X/_ops/glm-assets-20261126/testgap/IRMS.md` §2(12건). 항목마다 코드와 기존 시험을 직접 열어 대조했다.

## 1. 감사 12건 대조 결과

1. tools/restore_backup.py — **확인(맞음)**
   - main 103~166행, verify 50~90행. 시험 파일 어디에도 `restore_backup` 문자열이 없다.
2. tools/fix_material_lot_typos.py(354행)·fix_material_lot_quotes.py(166행) — **확인(맞음)**
   - 줄 수 일치, 시험에서 참조 0건. 기본 API는 운영 주소(fix_material_lot_typos.py:68, fix_material_lot_quotes.py:28).
3. scripts/import_viscosity.py(246행)·import_excel_recipes.py(279행) — **확인(맞음)**
   - 줄 수 일치, 시험 참조 0건. commit은 import_viscosity.py:234, import_excel_recipes.py:260.
4. blend_routes.py blend_update(1779~1976행) "3건으로 얕음" — **일부 틀림**
   - 감사가 "미확인"이라 한 것 가운데 여럿은 이미 시험이 있다.
     - 수정 경로 이월 강제·비기준 자재 이월 400: tests/test_blend.py:1396~1418
     - 새로 생기는 실제량 결손 400: tests/test_blend_save_integrity.py:411
     - 총량 플래그 재판정: tests/test_lot_audit.py:499
     - 자재 LOT 비움 400: tests/test_blend.py:2109, 편차 초과 400: tests/test_blend.py:451, 2126
     - 감사 before/after 기본형: tests/test_blend.py:416
   - 실제로 시험이 없던 것: 대사 기록 replace(blend_routes.py:1943), 감사 terse 행의 비율·이론량(1898~1913), 기록된 반응기를 비우는 정정 400(1811~1816).
5. blend_routes.py blend_create_bulk(2084행) "1건" — **일부 틀림**
   - 라우트 시험 1건(tests/test_route_coverage.py:145)에 서비스층 시험 1건(tests/test_blend.py:1592)이 더 있다. 도중 실패·채번 이음·같은 날짜는 시험이 없었다(맞음).
6. src/services/dhr_pdf.py Excel 정확 경로 — **확인(맞음)**
   - _excel_convert 230, _excel_to_pdf_bytes 279, _build_signed_stamp 346, build_signed_dhr_xlsx 356, render_signed_dhr 424행. tests/test_dhr_pdf.py 시험 8건, test_exact_path_when_available(85행)은 환경 조건부다. 이 PC의 Excel COM을 써야 해서 이번에는 다루지 않았다.
7. worker_routes.py reset_manager_password(181~198행) — **확인(맞음)**
   - `manager/password`, `reset_manager_password` 시험 참조 0건.
8. attendance_routes.py admin_unlock(386~412행) — **확인(맞음)**
   - `/admin/unlock`, `admin_unlock` 시험 참조 0건.
9. serve.py _watch_once 일일 슬롯(716~754행) — **확인(맞음)**
   - `_watch_once` 시험 참조 0건.
10. serve.py free_port(398~415행) — **확인(맞음)**
    - tests/test_serve_ops.py:106 test_free_port_exists가 함수 존재만 확인한다.
11. settings_routes.py scale-since(113, 120행) — **확인(맞음)**
    - 라우트 시험 0건. 저장값을 집계에 쓰는 쪽은 tests/test_blend_analysis.py:314~353에서 app_settings에 직접 넣어 시험한다.
12. 읽기 전용 미시험 묶음 — **일부 틀림**
    - lot-history export는 시험이 있다: tests/test_lot_history.py:286.
    - 나머지(notifications/recipe-imports, recipes/products, mistake-stats, blend/workers, attendance admin/employees·view·users·me)는 시험 참조 0건으로 맞다.

## 2. 고른 5건과 추가한 시험

고른 기준: 공백이 실제로 있고, 수량·LOT·삭제·데이터 손실을 지키며, 기존 픽스처(테스트 DB, tmp_path, monkeypatch)로 안전하게 돌릴 수 있는 것.
고르지 않은 것: 3번은 엑셀 입력 픽스처를 새로 만들어야 해서 뒤로 미뤘다. 6번은 Excel COM이 필요하다. 7·8·11번은 인증·설정이고, 10번은 프로세스를 끝내는 경로다. 12번은 읽기 전용이다.

### 2-1. 4번 배합 기록 PUT 정정 — tests/test_blend_update_lot_acks.py (6건)
- test_update_to_registered_lot_removes_the_old_ack_row — 등록된 LOT으로 고치면 옛 대사 행이 남지 않는다.
- test_update_to_another_unregistered_lot_keeps_exactly_one_current_row — 다른 미등록 LOT으로 고치면 새 LOT 행 1개만 남는다.
- test_update_leaves_other_records_acks_alone — replace는 그 기록의 대사 행만 지운다.
- test_audit_terse_rows_carry_ratio_and_rederived_theory — 총량을 바꾸면 감사 before/after 행에 비율·이론량(60/40에서 120/80으로)이 담기고 저장값과 일치한다.
- test_lot_only_fix_audit_rows_show_only_the_lot_change — LOT만 고친 정정은 감사 행에서 LOT 칸만 다르다.
- test_update_cannot_blank_a_recorded_reactor — 기록된 반응기를 비우는 정정은 400이고 반응기 값이 유지된다.
- 아직 못 하는 것: 동시 PUT 두 건의 경합, 대사 행의 acknowledged 값 보존 여부, 이월 행과 대사 기록이 겹치는 경우.

### 2-2. 5번 일괄 생성 — tests/test_blend_bulk_lots.py (8건, 그중 2건 xfail strict)
- test_bulk_numbers_lots_per_date_in_order — 같은 날짜는 01·02·03으로 이어지고, 날짜가 바뀌면 01부터 다시 시작한다(항목 순서가 섞여도 맞다).
- test_bulk_continues_after_existing_same_day_record — 같은 날 기록이 이미 있으면 그다음 순번부터 매긴다.
- test_bulk_theory_follows_recipe_ratio_per_entry — 이론량·실제량은 레시피 비율 × 항목 총량이다.
- test_bulk_failure_midway_rolls_back_every_entry — 2번째 저장에서 예외가 나면 1번째도 남지 않고, 다시 만들면 01부터 매긴다.
- test_bulk_unknown_recipe_creates_nothing — 없는 레시피는 404이고 아무것도 저장되지 않는다.
- test_bulk_empty_entries_is_400
- test_bulk_rejects_impossible_calendar_date — **xfail(strict), 버그**(아래 3절)
- test_bulk_non_iso_work_date_is_rejected_or_normalised — **xfail(strict), 버그**(아래 3절)
- 아직 못 하는 것: 일괄 생성과 단건 생성이 동시에 같은 날 LOT을 채번하는 경합(별도 프로세스 필요), 세션 만료 도중의 동작.

### 2-3. 1번 백업 복구 도구 — tests/test_restore_backup_tool.py (10건)
- test_restore_moves_db_wal_shm_together_and_copies_backup — 체크포인트되지 않은 행이 -wal에만 있는 DB를 복구하는 경우를 본다. 복구본은 백업 내용만 담고, 본체·-wal·-shm 셋이 restore-before 폴더 하나로 옮겨지며, 그 셋을 열면 WAL에만 있던 행까지 남아 있다.
- test_verify_keeps_pre_existing_wal_and_shm — 현재 DB를 검증해도 원래 있던 -wal/-shm은 지워지지 않는다(크기 그대로).
- test_verify_removes_only_the_side_files_it_created
- test_bad_backup_changes_nothing[garbage / missing_table / absent] — 손상된 백업이면 종료 코드 2를 내고, 대상 파일은 바이트 단위로 그대로이며, 대피 폴더도 만들지 않는다.
- test_declined_prompt_changes_nothing — 확인 질문에 n으로 답하면 아무것도 바뀌지 않는다.
- test_restore_into_empty_data_dir
- test_latest_backup_picks_newest_and_skips_corrupt
- test_default_backup_comes_from_root_backups — --backup을 생략하면 ROOT/backups에서 가장 최신 백업을 고른다(ROOT는 tmp로 바꿨다).
- 아직 못 하는 것: 서버가 켜져 DB를 잡고 있을 때의 동작(Windows 파일 잠금), 대상 폴더 권한 오류, 복사 뒤 재검증이 실패하는 경로(152~161행).

### 2-4. 9번 감시 루프 일일 슬롯 — tests/test_serve_daily_slot.py (5건)
- test_successful_backup_runs_purge_then_collect_once — 백업 → 취소기록 정리 → 근태 수집 순서로 돌고, 같은 날 두 번째 주기에는 아무것도 다시 돌지 않는다.
- test_failed_backup_blocks_purge_and_retries_next_cycle[failed / corrupt] — 백업이 실패하면 정리·수집을 돌리지 않고 날짜도 남기지 않는다. 다음 주기에 재시도해 성공하면 그때 1회 돈다.
- test_purge_failure_does_not_block_collect_or_reopen_slot
- test_new_day_reopens_the_slot
- 방법: backup_db·subprocess.run·_leave_notice·has_update는 가짜로 바꿨다. free_port·start_server는 호출되면 시험이 실패하게 막았다. 실제 도구·git·서버는 실행하지 않았다.
- 아직 못 하는 것: serve.py를 재시작한 뒤 같은 날 중복 실행을 막는 장치(도구 쪽 DB 마킹)와 BACKUP_SKIPPED_MISSING일 때의 동작은 단언하지 않았다. 현재 코드는 SKIPPED_MISSING도 성공처럼 날짜를 남기고 정리를 돌린다.

### 2-5. 2번 LOT 오타 정정 도구 — tests/test_fix_lot_typos_tool.py (20건, 파라미터 포함)
- test_typo_kind_recognises_each_documented_shape[6가지] — 문서에 적힌 오타 꼴 6가지(drop-zero, drop-digit, add-digit, cut-tail, case, typo-1)를 판정한다.
- test_typo_kind_rejects_non_typo_pairs[4가지]
- test_scan_flags_a_blip_between_identical_lots — 앞뒤가 같은 LOT 사이에 낀 오타만 후보가 되고, 정정 대상은 오타가 든 기록 1건이며, 등급은 high다.
- test_scan_ignores_a_real_lot_change / _alternation_of_two_unrelated_lots / _alternation_of_two_similar_lots_used_often — 실제 LOT 교체와 두 LOT을 번갈아 쓴 경우는 후보에서 뺀다.
- test_scan_drops_a_candidate_used_ten_times_or_more / test_scan_marks_repeated_typo_as_mid_tier / test_scan_skips_blank_lots_and_keeps_materials_apart
- test_apply_group_changes_only_the_typo_lot_of_that_material — 다른 자재의 같은 LOT 값은 그대로 두고, 총량·실제량·작업일도 기록 값 그대로 보낸다.
- test_apply_group_skips_record_that_is_already_fixed / test_apply_group_reports_any_non_lot_change_after_put
- test_main_without_apply_never_writes — 점검 모드는 GET만 부르고, 캐시는 tmp에만 쓴다.
- 방법: Api는 가짜로 바꾸고 주소도 블랙홀(127.0.0.1:1)로 줬다. 네트워크는 쓰지 않았다.
- 아직 못 하는 것: fix_material_lot_quotes.py, --apply에서 로그인까지 가는 흐름, 취소 기록이 섞인 캐시(scan은 status를 보지 않는다).

## 3. 찾은 버그

### BUG-1 일괄 생성(그리고 같은 모델을 쓰는 생성 경로)이 작업일 형식을 검사하지 않는다
- 위치: src/routers/models.py:419 `work_date: str = Field(min_length=8, max_length=10)`. 길이만 본다. 단건 생성 모델(models.py:232, 256, 322)도 같은 정의라 같은 문제가 있을 것으로 보이지만, 이번에는 시험하지 않았다.
- 증거 1: tests/test_blend_bulk_lots.py::test_bulk_rejects_impossible_calendar_date를 `--runxfail`로 돌린 결과
  - `AssertionError: {"created":1,"ids":[1],"product_lots":["BLKBD7CB26134501"]}` / `assert 200 in (400, 422)`
  - 달력에 없는 2026-13-45가 저장되고, 제품 LOT이 `…261345 01`로 채번된다.
- 증거 2: test_bulk_non_iso_work_date_is_rejected_or_normalised를 `--runxfail`로 돌린 결과
  - `assert ['20260705'] == ['2026-07-05']` — 20260705가 그대로 저장된다.
  - 기간 조회는 work_date를 'YYYY-MM-DD' 문자열로 비교한다(blend_service.py:848·851·900 등). 문자열로 비교하면 '20260705'가 '2026-07-31'보다 크므로('0' > '-'), 이 기록은 7월 조회·분석·DHR 일괄 출력에서 빠진다. LOT은 숫자만 뽑아 매기므로 `…26070501`로 정상처럼 보여 발견이 늦다.
- 영향: 화면은 ISO 날짜를 보내므로 평소에는 생기지 않는다. 화면을 거치지 않는 호출(도구·스크립트·직접 API)에서 생긴다.
- 처리: 두 시험 모두 `pytest.mark.xfail(strict=True, reason=...)`로 남겼다. 고치면 XPASS가 되어 실패로 알려준다. 운영 코드는 고치지 않았다.

이번 5건에서 다른 실패는 없었다. 대사 행 replace, 감사 terse 행, 반응기 가드, 롤백, 복구 순서, 일일 슬롯 순서는 모두 현재 코드에서 기대대로 동작했다.

## 4. 실행 명령과 결과

- 수집 수(변경 전): `C:/X/IRMS/.venv/Scripts/python.exe -m pytest --collect-only -q` → `1700 tests collected`
- 전체(변경 전): `C:/X/IRMS/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider` → `1700 passed, 4 warnings, 20 subtests passed in 844.65s`
- 새 시험만: `python -m pytest -p no:cacheprovider -q -rxXf tests/test_fix_lot_typos_tool.py tests/test_restore_backup_tool.py tests/test_serve_daily_slot.py tests/test_blend_update_lot_acks.py tests/test_blend_bulk_lots.py` → `48 passed, 2 xfailed in 14.55s`
- xfail 근거 확인: `python -m pytest -q --runxfail -k "calendar_date or non_iso" tests/test_blend_bulk_lots.py` → `2 failed`(3절 메시지)
- 수집 수(변경 후): `1750 tests collected` (+50 = 새 시험 49건 + 파라미터 전개분. 새 파일 5개 합계 50건)

## 5. 변경 후 전체 실행

- 1차: `python -m pytest -q -p no:cacheprovider` → `1 failed, 1747 passed, 2 xfailed`
  - 실패: tests/test_hardening.py::test_unhandled_exception_written_to_errors_log (`assert log_file.exists()`)
  - 원인: 새 롤백 시험이 앱 안에서 미처리 예외를 일으키면, src/main.py:88~101이 전역 `irms.errors` 로거의 propagate를 False로 바꾸고 파일 핸들러를 붙인다. 그 상태가 남아 pytest가 이 로거에 캡처 핸들러를 붙였고, 뒤에 도는 hardening 시험은 `if not logger.handlers`(main.py:91) 때문에 자기 tmp 경로로 핸들러를 만들지 못했다. 단독으로 돌리면 hardening은 16건 모두 통과했다. 롤백 시험 하나와 함께 돌릴 때만 실패해서, 이 상호작용이 원인임을 확인했다.
  - 조치: 롤백 시험이 끝날 때 `irms.errors` 로거의 핸들러·propagate·level과 `src.main._error_logger`를 원래대로 돌린다. 시험 코드만 고쳤고, 기존 시험과 운영 코드는 건드리지 않았다.
  - 참고(버그 아님, 격리 약점): `irms.errors` 로거는 프로세스 전역이고 핸들러를 한 번만 붙인다. 그래서 운영 중에 IRMS_DATA_DIR이 바뀌어도 처음 경로에 계속 기록한다. 운영에서는 경로가 하나라 실제 영향은 없다.
- 2차(조치 후): `python -m pytest -q -p no:cacheprovider` → `1748 passed, 2 xfailed, 4 warnings, 20 subtests passed in 692.87s`
  - 변경 전 1700 passed와 비교하면 기존 시험의 회귀는 없다. 새 시험은 48 passed, 2 xfailed(BUG-1)다.

## 6. 못 돌린 것과 한계

- JS 시험(`node --test tests/js/*.test.js`)은 이번 변경과 관련이 없어 돌리지 않았다.
- 6번 DHR Excel 정확 경로는 Excel COM이 필요하다. 이 PC에서 돌리면 실제 Excel 프로세스를 띄우므로 다루지 않았다.
- 서버는 띄우지 않았고 포트도 쓰지 않았다. 네트워크·운영 PC·실 DB·실 백업에는 닿지 않았다. DB 시험은 루트 conftest가 지정한 `.tmp-tests/pytest-data`에서만 돌고, 파일 시험은 pytest tmp_path에서만 돈다.
- 가상환경은 본 체크아웃의 `C:/X/IRMS/.venv`를 인터프리터로만 썼다. 패키지는 설치하지 않았다.
