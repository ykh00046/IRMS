# 작업일(work_date) 형식 검증 — 결과 (2026-11-26)

브랜치 `fix/work-date-validation`(기반 `test/gap-top`). 대상 결함은 docs/test-gap-top-RESULT.md의 BUG-1이다.

## 1. 작업일이 들어오는 곳과 보내는 쪽

저장하거나 LOT 채번에 쓰는 입력(이번에 고친 곳)
- POST /api/blend/records (src/routers/blend_routes.py:1457) — 모델 BlendCreateBody(src/routers/models.py:274, 필드 280행)
  - 보내는 쪽: static/js/blend.js:3725 등, `$("blend-date").value || todayISO()`. 입력칸은 templates/blend.html:77 `type="date"`이고, todayISO(static/js/blend_lib.js:71)는 `YYYY-MM-DD`를 만든다.
- PUT /api/blend/records/{record_id} (blend_routes.py:1780) — 같은 BlendCreateBody
  - 화면: static/js/status.js:833 `$("e-date").value`. 입력칸은 status.js:771 `type="date"`다.
  - 도구: tools/fix_material_lot_quotes.py:97, tools/fix_material_lot_typos.py:255. 둘 다 GET으로 받은 기록의 work_date를 그대로 다시 보낸다.
- POST /api/blend/records/continuous (blend_routes.py:2121) — BlendContinuousBody(models.py:332, 필드 346행)
  - 화면: static/js/blend_continuous.js:3045. 입력칸은 templates/blend_continuous.html:63 `type="date"`다.
- POST /api/blend/records/bulk (blend_routes.py:2084) — BlendBulkEntryBody(models.py:442, 필드 443행)
  - 화면: static/js/blend.js:971~973. `.bulk-date` 입력칸은 `type="date"`이고, 기본값은 todayISO()다(blend.js:227).
- POST /api/blend/batch-discards (blend_routes.py:1412) — BlendBatchDiscardBody(models.py:248, 필드 256행)
  - 화면: static/js/blend.js:3713~3725. 값은 `blend-date || todayISO()`다.
- 이 다섯 경로 말고는 서비스 생성·수정 함수(create_blend_record, update_blend_record, create_bulk, create_continuous, create_batch_discard)를 부르는 곳이 src에 없다.

API를 거치지 않고 DB에 바로 쓰는 도구(이번 변경과 관계없음)
- tools/import_legacy.py:107~113 — '날짜 시각' 문자열의 앞 10자를 work_date로 넣는다.
- tools/import_legacy_records.py:88·141 — 구 실적서 셀의 "날짜: …" 뒤 문자열을 그대로 넣는다. 형식은 원본 엑셀에 달려 있고, 여기서는 확인하지 못했다(실 파일을 열지 않았다).

조회와 미리보기(바꾸지 않음, 검증 방식만 적음)
- GET /api/blend/next-lot `date` (blend_routes.py:451~465) — 검증 없는 str이다. 저장하지 않고, LOT 미리보기에만 쓴다.
- GET /api/blend/records, material-usage, analysis, product-usage, mistake-stats 등의 start_date·end_date(blend_routes.py:469~725, 896~) — 검증 없는 str이다. 서비스가 문자열 비교에 그대로 쓴다(blend_service.py:848·851·900·903·1043·1046). 형식이 틀리면 결과가 비거나 어긋날 뿐, 아무것도 저장하지 않는다. 필드 정의가 work_date와 달라서 손대지 않았다.
- dashboard_routes.py:40 — date.fromisoformat으로 파싱한다.
- recipe_operator_routes.py:702 — `date` 타입이다(FastAPI가 422를 낸다).
- 비슷한 빈틈(범위 밖): ViscosityReadingBody.measured_date(models.py:99)는 max_length=10만 보고 저장한다(viscosity_routes.py:471~496). 반면 TestViscosityBody 경로(viscosity_routes.py:963~968)는 fromisoformat으로 검사하고, 틀리면 400을 낸다.

`YYYY-MM-DD`가 아닌 형식을 보내는 정당한 호출자
- 찾지 못했다. 화면은 모두 `input type=date`이거나 todayISO다. 도구 두 개는 저장된 값을 되돌려 보낼 뿐이다.
- 시험 중에서 ISO가 아닌 값을 API로 보내는 것은 BUG-1을 고정한 시험(test_blend_bulk_lots.py)뿐이었다. 전체 실행에서 기존 시험은 하나도 실패하지 않았다.

## 2. 변경

- src/routers/models.py:12~31에 공용 타입 `WorkDate = Annotated[str, AfterValidator(_validate_work_date)]`를 추가했다.
  - ASCII `[0-9]{4}-[0-9]{2}-[0-9]{2}`와 전체가 일치해야 한다. 틀리면 "작업일은 YYYY-MM-DD 형식으로 입력하세요."를 낸다.
  - 그다음 `date.fromisoformat`으로 달력 날짜인지 본다. 틀리면 "작업일이 달력에 없는 날짜입니다."를 낸다.
  - 값을 바꾸지 않는다. 공백 제거나 20260705 → 2026-07-05 같은 변환을 하지 않는다.
  - str이 아닌 값(숫자·null·목록)은 pydantic의 기본 str 검사에서 거부된다.
- 4개 모델의 `work_date: str = Field(min_length=8, max_length=10)`을 `work_date: WorkDate`로 바꿨다. 대상은 BlendBatchDiscardBody, BlendCreateBody(생성과 PUT 수정), BlendContinuousBody, BlendBulkEntryBody다.
- 오류 응답은 기존 모델 검증(lot_totals 등)과 같다. FastAPI 기본 422이고, detail[].msg는 "Value error, 작업일…" 꼴이다. 앱에 RequestValidationError 전용 처리기는 없다.
- 저장된 데이터, 마이그레이션, 서비스 코드는 건드리지 않았다.

## 3. 시험

- tests/test_blend_bulk_lots.py — strict xfail 표시 두 개만 지웠다. 단언은 그대로다. 이제 둘 다 통과한다.
- tests/test_work_date_validation.py(새 파일)
  - 모델 단위(4개 모델 모두)
    - 정상 날짜를 그대로 받는다: 윤일 2024-02-29, 연초·연말, 평년 2월 말, 월 경계, 30일 달·31일 달 말일.
    - 달력에 없는 날짜를 거부한다: 2026-13-45, 2026-02-29, 2026-04-31, 0월, 0일, 0000년.
    - ISO가 아닌 형식을 거부한다: 20260705, 2026/07/05, 2026.07.05, 2026-7-5, 26-07-05, 07-05-2026, 시각이 붙은 값, 전각 숫자.
    - 빈 문자열, 공백, 앞뒤 공백이 붙은 값을 거부한다.
    - 잘못된 타입을 거부한다: None, 정수, 실수, 목록, 객체, bool.
    - 필드가 없으면 거부한다.
  - 엔드포인트 단위
    - 단건 생성: 나쁜 값은 422이고 기록이 생기지 않는다. 정상 값의 LOT 채번은 그대로다(…24022901, …24022902, …26123101, …27010101).
    - PUT 수정: 나쁜 값은 422이고 기존 기록의 작업일과 LOT이 그대로 남는다. 정상 값으로 바꾸면 200이다.
    - 연속: 나쁜 값은 422이고 기록이 생기지 않는다.
    - 배치 폐기: 나쁜 값은 422이고 저장되지 않는다. 윤일은 저장된다.
    - 일괄: 경계 날짜의 LOT 순번이 날짜별로 이어진다. 항목 하나만 나빠도 요청 전체가 422이고, 오류 위치는 `body.entries.1.work_date`다. 기록은 생기지 않는다.
- 대상 시험만 실행: `C:/X/IRMS/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider tests/test_work_date_validation.py tests/test_blend_bulk_lots.py` → 158 passed
- 전체 실행(워크트리 루트에서): `C:/X/IRMS/.venv/Scripts/python.exe -m pytest -q -p no:cacheprovider` → `1900 passed, 4 warnings, 20 subtests passed in 808.05s`
  - 변경 전 기준은 1748 passed, 2 xfailed였다. 1900은 1748에 xfail에서 통과로 바뀐 2건과 새 시험 150건을 더한 수다. 실패와 xfail은 없다.

## 4. 영향받는 호출자

- 정당한 호출자 중 영향받는 곳은 찾지 못했다(1절 참고).
- 주의할 점: 운영 DB에 이미 ISO가 아닌 작업일이 있으면, 그 기록을 수정할 때 막힌다.
  - 그런 값은 구 도구 이관분이나 직접 API 호출로 생겼을 수 있다.
  - fix_material_lot_quotes.py와 fix_material_lot_typos.py는 그 값을 되돌려 보내므로 422를 받는다. typos 도구는 problems 목록에 남기고, quotes 도구는 예외로 멈출 수 있다.
  - 화면의 수정 창(type=date)은 그런 값을 빈칸으로 보여 준다. 날짜를 다시 고르면 저장된다.
  - 막히는 것은 의도한 동작이다. 다만 운영 데이터에 그런 행이 있는지는 아래 방법으로 먼저 확인하는 것이 좋다.

## 5. 이미 저장된 잘못된 작업일 확인(읽기 전용, 실행하지 않음)

운영 DB 사본이나 백업 파일을 읽기 전용으로 열어서 확인한다. 예: `sqlite3 "file:irms_copy.db?mode=ro" -cmd ".mode list"`.

```sql
-- 형식이 YYYY-MM-DD 가 아니거나 달력에 없는 날짜(date() 가 다르게 돌려주면 무효)
SELECT id, product_lot, work_date, created_by FROM blend_records
WHERE work_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
   OR date(work_date) IS NULL OR date(work_date) <> work_date;

SELECT id, product_name, work_date FROM blend_batch_discards
WHERE work_date NOT GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
   OR date(work_date) IS NULL OR date(work_date) <> work_date;
```
- SQLite의 date()는 2026-13-45에는 NULL을, 2026-02-30에는 넘친 날짜(2026-03-02)를 돌려준다. 그래서 `date(work_date) <> work_date`로 둘 다 잡힌다. 이 동작은 메모리 DB(`:memory:`)에서 확인했다. 결과는 date('2026-13-45')=NULL, date('2026-02-30')='2026-03-02', date('20260705')=NULL이었다. 운영 DB 사본에 실제로 돌려 보지는 않았다.
- 고칠지 말지, 어떻게 고칠지는 사람이 정한다. 이번 작업은 데이터를 고치지 않았다.

## 6. 확인하지 못한 것

- 운영 DB에 잘못된 작업일이 실제로 있는지. 실 DB와 백업에는 접근하지 않았다.
- tools/import_legacy_records.py가 읽는 구 실적서의 "날짜:" 셀 형식. 실 파일을 열지 않았다.
- 외부 호출자: 다른 PC의 스크립트나 Hermes·대시보드 등이 쓰기 API로 작업일을 보내는지는 이 저장소 밖이라 확인하지 못했다. 이 저장소 안에는 그런 호출이 없다.
- JS 시험(node --test)은 돌리지 않았다. JS는 바꾸지 않았다.
- 서버를 띄우지 않았고, 포트·네트워크·운영 PC에는 닿지 않았다.
