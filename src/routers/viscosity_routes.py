"""합성 점도 등록·추세·이상 분석 라우트.

접근(정책 ⓑ, 2026-07-22):
  - op_router(열람·측정 등록): 로그인 없이 누구나 — 사내 공용 단말 현장 등록 편의.
    등록 시 로그인 사용자가 있으면 그 이름으로, 없으면 '현장' 으로 created_by/audit 기록.
  - mgr_router(제품 생성/수정, 측정 삭제, Excel export): 관리(management) 성격의 쓰기라
    책임자 권한을 서버에서 강제한다. 의존성은 api.py 에서 mgr_router include 시
    require_access_level("manager") 로 건다(라우터 단위 wiring). 화면은 설정/삭제 버튼을
    can_manage 로 숨기므로, 관리 세션에서는 이 강제가 투명하다.

Plan:   docs/archive/2026-pdca/01-plan/features/viscosity-analysis.plan.md
Design: docs/archive/2026-pdca/02-design/features/viscosity-analysis.design.md

Endpoints:
    GET    /viscosity/overview                  (개방)
    GET    /viscosity/products                  (개방)
    GET    /viscosity/products/{id}             분석 포함 (개방)
    POST   /viscosity/readings                  (개방 — 현장 등록)
    POST   /viscosity/products                  (책임자)
    PATCH  /viscosity/products/{id}             (책임자)
    DELETE /viscosity/readings/{id}             (책임자)
    POST   /viscosity/readings/{id}/exclude     통계 제외 (책임자)
    POST   /viscosity/readings/{id}/include     제외 해제 (책임자)
    GET    /viscosity/anomalies                 전 제품 이상 목록 (개방)
    POST   /viscosity/readings/{id}/review      확인 처리 (배합 작업자 또는 로그인 사용자)
    POST   /viscosity/readings/review-batch     일괄 확인 처리 (위와 같은 사람)
    POST   /viscosity/readings/{id}/unreview    확인 취소 (책임자)
    GET    /viscosity/products/{id}/export      Excel (책임자)
    GET    /viscosity/sources                   원료 반제품 목록 (개방, 레시피에서 도출)
    GET    /viscosity/source-lots               원료 반제품의 최근 LOT 목록 (개방, source·q·limit)
    GET    /viscosity/source-lots/{lot_no}      원료 LOT 하나로 만든 반제품·시험 (개방, source)
    GET    /viscosity/blend-records/{id}/used-source  배합 기록의 원료 LOT 감지 미리보기 (개방)
    GET    /viscosity/test-records              시험 점도 목록 (개방, 반제품 무관, state=recorded|unrecorded|all)
    POST   /viscosity/test-records/{record_id}  시험 점도 등록 (개방 — 현장 등록)
    PUT    /viscosity/test-records/{record_id}  시험 점도 정정 (10분 유예 현장, 이후 책임자)
    DELETE /viscosity/test-records/{record_id}  시험 점도 삭제 (책임자)
"""

import io
import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from openpyxl import Workbook

# 판정 라벨(화면 STATUS_LABEL 과 동일) — Excel '측정 원본' 판정 열에 쓴다.
# 판정 라벨. 'excluded' 가 빠져 있어 전체 Excel 의 판정 칸이 빈칸으로 나갔고, 통계 제외된
# 측정이 정상 기록과 섞여 나중 분석에 다시 들어갔다(2026-09-21). 라벨 + 전용 열 두 가지로 막는다.
_STATUS_LABEL = {"normal": "정상", "warn": "경고", "anomaly": "이상", "excluded": "제외"}
_ALLOWED_GRANULARITY = ("day", "week", "month", "quarter", "year")


def _parse_reactor(raw):
    """reactor 쿼리 파라미터 해석 — "1"~"4" 는 정수, "none" 은 미지정(IS NULL) 뷰,
    그 외/빈 값은 필터 없음. 미지정 항목은 반응기 도입 전 과거 데이터 분리 목적(2026-07-23)."""
    if raw is None or raw == "":
        return None
    if raw == "none":
        return "none"
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return None
    return value if value in (1, 2, 3, 4) else None

_XLSX_MEDIA_TYPE = (
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
)


def _xlsx_safe(value: Any) -> Any:
    # 수식 인젝션 방지 — CSV 와 동일하게 =,+,-,@,\t,\r 로 시작하는 문자열은 앞에 ' 를 붙여
    # Excel 이 수식으로 해석하지 못하게 한다. 숫자/None 은 그대로 둔다.
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value

from ..auth import get_current_user, has_access_level
from ..db import get_db, local_today_text, utc_now_text, write_audit_log

# 측정값 정정 유예창 — 등록 후 이 시간 안에는 현장에서 직접 정정할 수 있다
# (2026-08-14 사용자 결정 '10분'). 이후는 책임자만.
CORRECTION_GRACE = timedelta(minutes=10)


def _within_correction_grace(created_raw: Any) -> bool:
    """등록 시각(UTC 텍스트)이 지금부터 정정 유예창(10분) 안인가.

    정식 측정 정정과 시험 점도 정정이 같은 규칙을 쓴다. 시각을 읽을 수 없으면 유예
    밖으로 본다(책임자만 정정).
    """
    try:
        created = datetime.fromisoformat(str(created_raw or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - created
    return timedelta(0) <= age <= CORRECTION_GRACE


from ..services import viscosity_service
from ..blend_session import current_blend_worker
from .models import (
    TestViscosityBody,
    ViscosityExcludeBody,
    ViscosityProductCodeBody,
    ViscosityProductCreateBody,
    ViscosityProductUpdateBody,
    ViscosityReadingBody,
    ViscosityReviewBatchBody,
    ViscosityReviewBody,
    actor_name,
)


def _resolve_reviewer(
    request: Request, connection: sqlite3.Connection, reviewer: str | None
) -> tuple[str, dict[str, Any] | None]:
    """확인한 사람 — 로그인 사용자 → 배합 작업자 세션 → 본문 reviewer(명단에 있는 이름) 순.
    점도 화면은 로그인 없이 쓰므로 이름 오류는 401 이 아니라 400 으로 모달 안에 알린다."""
    from ..services import worker_service

    current_user = get_current_user(request, required=False)
    if current_user:
        return actor_name(current_user), current_user
    by_name = current_blend_worker(request)
    if by_name:
        return by_name, None
    name = (reviewer or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="확인한 사람 이름을 적어 주세요.")
    if not worker_service.exists(connection, name):
        raise HTTPException(status_code=400, detail="명단에 없는 이름입니다. 이름을 확인해 주세요.")
    return name, None


def _require_product(connection: sqlite3.Connection, product_id: int) -> dict[str, Any]:
    product = viscosity_service.get_product(connection, product_id)
    if not product:
        raise HTTPException(status_code=404, detail="점도 제품을 찾을 수 없습니다.")
    return product


def build_router() -> tuple[APIRouter, APIRouter]:
    # op_router: 열람·측정 등록은 로그인 없이 누구나(현장 편의). 등록 시 로그인 사용자가
    # 있으면 그 이름으로, 없으면 '현장' 으로 기록. mgr_router: 제품 설정·측정 삭제·export 는
    # 책임자 전용(Excel export 포함) — api.py 에서 require_access_level("manager") 의존성을 라우터에 건다(정책 ⓑ).
    op_router = APIRouter()
    mgr_router = APIRouter()

    # ---- 조회 + 등록 -----------------------------------------------------
    @op_router.get("/viscosity/overview")
    def viscosity_overview(
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        return viscosity_service.overview(connection)

    @op_router.get("/viscosity/products")
    def viscosity_products(
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        return {"items": viscosity_service.list_products(connection)}

    @op_router.get("/viscosity/products/{product_id}")
    def viscosity_product_detail(
        product_id: int,
        granularity: str = "quarter",
        year: int | None = None,
        reactor: str | None = None,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        product = _require_product(connection, product_id)
        if granularity not in ("day", "week", "month", "quarter", "year"):
            granularity = "quarter"
        reactor = _parse_reactor(reactor)
        return viscosity_service.analyze_product(
            connection, product, granularity=granularity, year=year, reactor=reactor
        )

    # ---- 원료 LOT 역방향 조회(2026-09-21 PB → 2026-10-06 원료 반제품 일반화) ----
    # "이 원료 LOT 으로 무엇을 만들었나" — 연계 화면의 반대 방향. 모두 열람이라 개방.
    # 원료 반제품은 레시피에서 정해진다(APB→PB, 6-1 TOP→SBCT).
    @op_router.get("/viscosity/sources")
    def viscosity_sources(
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """다른 반제품의 원료로 쓰이는 반제품 목록(used_by = 그것을 쓰는 반제품 코드)."""
        return {"items": viscosity_service.list_source_products(connection)}

    @op_router.get("/viscosity/source-lots")
    def viscosity_source_lots(
        source: str | None = None,
        q: str | None = None,
        limit: int = 20,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """원료 반제품의 최근 LOT 목록(고르기용) — 최신 측정 먼저, q 는 LOT 부분 일치.

        모르는 원료(또는 미지정)는 빈 목록이다.
        """
        return viscosity_service.list_source_lots(
            connection, source_code=source, q=q, limit=limit
        )

    @op_router.get("/viscosity/source-lots/{lot_no}")
    def viscosity_source_lot_detail(
        lot_no: str,
        source: str | None = None,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """원료 LOT 하나의 점도와 그 LOT 으로 만든 반제품 측정·시험 배합 점도.

        모르는 LOT·원료도 404 가 아니라 빈 목록이다(검색 중간 입력에 오류창을 띄우지 않는다).
        """
        return viscosity_service.source_lot_detail(
            connection, source_code=source, lot_no=lot_no
        )

    @op_router.get("/viscosity/products/{product_id}/blend-records")
    def viscosity_blend_records(
        product_id: int,
        unregistered: str | None = None,
        q: str | None = None,
        reactor: str | None = None,
        limit: int = 20,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """등록 패널용 배합 기록 목록 — 한 번의 요청으로 등록 여부까지 함께.

        종전에는 화면이 /blend/records 검색 후 20건을 낱개 상세 조회(총 22회)했고,
        '미등록만' 필터는 잘라온 20건에만 적용돼 더 오래된 미등록 LOT 이 있어도
        빈 목록이 나왔다(2026-08-13 검토 4·10번). 여기서는 서버가 점도 등록 여부를
        LEFT JOIN 으로 함께 계산해 필터·집계까지 끝낸다.

        정식 배합만 담는다(계약 §9-3). 시험 배합 LOT 은 반제품과 무관한 '시험' 탭
        (GET /viscosity/test-records)이 따로 보여 준다 — 우연히 시험명이 반제품 이름과
        같아도 여기에는 섞이지 않는다.
        """
        from ..services import blend_service

        product = _require_product(connection, product_id)
        limit = max(1, min(int(limit or 20), 200))
        names = {product["name"], product["code"]}
        placeholders = ",".join("?" for _n in names)
        params: list[Any] = list(names)
        where = [
            f"br.product_name IN ({placeholders})",
            blend_service.not_test_clause(connection, "br"),
            "br.status = 'completed'",
            "COALESCE(br.is_bulk_regenerated, 0) = 0",
        ]
        query = (q or "").strip()
        if query:
            like = f"%{query}%"
            where.append("(br.product_lot LIKE ? OR br.worker LIKE ?)")
            params.extend([like, like])
        # 반응기 필터 — 화면 select 와 동일 규약(_parse_reactor). 클라이언트에서
        # 걸면 받아온 limit 건 안에서만 걸러져 반응기별 옛 기록을 놓친다.
        reactor_value = _parse_reactor(reactor)
        if reactor_value == "none":
            where.append("br.reactor IS NULL")
        elif reactor_value is not None:
            where.append("br.reactor = ?")
            params.append(reactor_value)
        # 등록 여부는 EXISTS 로 — 한 기록에 측정이 둘 이상 연결돼도 행이 불지 않는다.
        registered_sql = (
            "EXISTS (SELECT 1 FROM viscosity_readings vr "
            "        WHERE vr.blend_record_id = br.id)"
        )
        # 측정 불가 기록(2026-08-14) — 미등록 집계·필터에서 등록과 동일하게 빠진다.
        # 미등록 목록은 '해야 할 일' 대기열이고, 못 잰다고 기록한 배합은 대기열이 아니다.
        skipped_sql = (
            "EXISTS (SELECT 1 FROM viscosity_skips vs "
            "        WHERE vs.blend_record_id = br.id)"
        )
        base_sql = f"FROM blend_records br WHERE {' AND '.join(where)}"
        total = connection.execute(
            f"SELECT COUNT(*) {base_sql}", params
        ).fetchone()[0]
        unregistered_total = connection.execute(
            f"SELECT COUNT(*) {base_sql} AND NOT {registered_sql} AND NOT {skipped_sql}",
            params,
        ).fetchone()[0]
        only_unregistered = unregistered == "1"
        rows = connection.execute(
            f"""
            SELECT br.id, br.product_lot, br.work_date, br.worker,
                   br.total_amount, br.reactor,
                   {registered_sql} AS registered,
                   {skipped_sql} AS skipped,
                   (SELECT vs2.reason FROM viscosity_skips vs2
                     WHERE vs2.blend_record_id = br.id LIMIT 1) AS skip_reason,
                   (SELECT vr2.viscosity FROM viscosity_readings vr2
                     WHERE vr2.blend_record_id = br.id
                     ORDER BY vr2.id DESC LIMIT 1) AS reading_value
            {base_sql}
            {f"AND NOT {registered_sql} AND NOT {skipped_sql}" if only_unregistered else ""}
            ORDER BY br.work_date DESC, br.id DESC
            LIMIT ?
            """,
            [*params, limit],
        ).fetchall()
        return {
            "items": [
                {
                    "id": int(r["id"]),
                    "product_lot": r["product_lot"],
                    "work_date": r["work_date"],
                    "worker": r["worker"],
                    "total_amount": r["total_amount"],
                    "reactor": r["reactor"],
                    "registered": bool(r["registered"]),
                    "skipped": bool(r["skipped"]),
                    "skip_reason": r["skip_reason"],
                    "viscosity": (
                        float(r["reading_value"])
                        if r["reading_value"] is not None
                        else None
                    ),
                }
                for r in rows
            ],
            "total": int(total),
            "unregistered_total": int(unregistered_total),
            "limit": limit,
        }

    @op_router.post("/viscosity/blend-records/{record_id}/skip")
    def viscosity_skip_record(
        record_id: int,
        body: dict[str, Any],
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """측정 불가 기록(현장) — 시료 소진·출하·장비 문제 등으로 점도를 잴 수 없던
        배합을 사유와 함께 정식 결과로 남긴다(2026-08-14 사용자 결정).

        기록되면 알림·미등록 집계에서 등록과 동일하게 빠진다 — 종전에는 이런 배합이
        영원히 '미등록'으로 남아 알림이 계속 왔고, 유일한 탈출구가 책임자의
        [지금까지 정리](과거 전체 일괄)뿐이었다. 되돌리기는 책임자 전용(아래 DELETE).
        """
        current_user = get_current_user(request, required=False)
        reason = str(body.get("reason") or "").strip()
        if len(reason) < 2:
            raise HTTPException(status_code=400, detail="측정 불가 사유를 입력하세요.")
        if len(reason) > 200:
            raise HTTPException(status_code=400, detail="사유는 200자 이내로 입력하세요.")

        record = connection.execute(
            "SELECT id, product_lot, status FROM blend_records WHERE id = ?",
            (record_id,),
        ).fetchone()
        if not record:
            raise HTTPException(status_code=404, detail="배합 기록을 찾을 수 없습니다.")
        # 시험 배합은 알림·미등록 대기열에 없으므로 '측정 불가'로 닫을 일이 없다(계약 §9-5).
        if viscosity_service.is_test_blend_lot(connection, None, record_id):
            raise HTTPException(
                status_code=400, detail="시험 LOT은 측정 불가 기록이 필요 없습니다."
            )
        has_reading = connection.execute(
            "SELECT 1 FROM viscosity_readings WHERE blend_record_id = ? LIMIT 1",
            (record_id,),
        ).fetchone()
        if has_reading:
            raise HTTPException(
                status_code=400,
                detail="이미 점도가 등록된 기록입니다 — 측정 불가로 바꿀 수 없습니다.",
            )
        actor = actor_name(current_user) if current_user else "현장"
        try:
            connection.execute(
                "INSERT INTO viscosity_skips "
                "(blend_record_id, reason, created_by, created_at) "
                "VALUES (?, ?, ?, ?)",
                (record_id, reason, actor, utc_now_text()),
            )
        except sqlite3.IntegrityError:
            raise HTTPException(
                status_code=409, detail="이미 측정 불가로 기록된 배합입니다."
            )
        write_audit_log(
            connection,
            action="viscosity_skip_recorded",
            actor=current_user,
            target_type="blend_record",
            target_id=str(record_id),
            target_label=str(record["product_lot"]),
            details={"reason": reason},
        )
        connection.commit()
        return {"status": "ok", "record_id": record_id, "reason": reason}

    @mgr_router.delete("/viscosity/blend-records/{record_id}/skip")
    def viscosity_unskip_record(
        record_id: int,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """측정 불가 취소(책임자) — 잘못 눌린 불가 기록을 되돌려 알림을 재개한다."""
        current_user = get_current_user(request, required=False)
        row = connection.execute(
            "SELECT vs.id, vs.reason, br.product_lot "
            "FROM viscosity_skips vs JOIN blend_records br ON br.id = vs.blend_record_id "
            "WHERE vs.blend_record_id = ?",
            (record_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="측정 불가 기록이 없습니다.")
        connection.execute(
            "DELETE FROM viscosity_skips WHERE blend_record_id = ?", (record_id,)
        )
        write_audit_log(
            connection,
            action="viscosity_skip_removed",
            actor=current_user,
            target_type="blend_record",
            target_id=str(record_id),
            target_label=str(row["product_lot"]),
            details={"reason": row["reason"]},
        )
        connection.commit()
        return {"status": "ok", "record_id": record_id}

    @op_router.get("/viscosity/blend-records/{record_id}/used-source")
    def viscosity_used_source_preview(
        record_id: int,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """선택한 배합 기록의 원료 LOT 감지 미리보기 — 등록 전에 확인·수정 기회.

        배합 상세에서 자재명/코드가 점도 반제품(이 기록의 제품 자신 제외)인 행을 찾는다.
        method: 'matched'(LOT 찾음) · 'none'(원료 행이 없거나 LOT 이 빔).
        source_viscosity 는 그 원료 LOT 의 최신 점도(통계 제외 뺌, 없으면 null).
        """
        from ..services import blend_service

        record = blend_service.get_blend_record(connection, record_id)
        if not record:
            raise HTTPException(status_code=404, detail="배합 기록을 찾을 수 없습니다.")
        source_code, lot, method = viscosity_service.detect_source_lot(
            connection, record.get("details") or [], product_name=record.get("product_name")
        )
        value = None
        if source_code and lot:
            source = viscosity_service.get_product_by_code(connection, source_code)
            if source:
                value = viscosity_service.lookup_source_viscosity(
                    viscosity_service._source_viscosity_map(connection, source["id"]), lot
                )
        return {
            "source_code": source_code,
            "lot": lot,
            "method": method,
            "source_viscosity": value,
        }

    @op_router.post("/viscosity/readings")
    def viscosity_add_reading(
        body: ViscosityReadingBody,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        current_user = get_current_user(request, required=False)
        product = _require_product(connection, body.product_id)
        # 반응기는 배합 실적에서 지정하고 점도는 실적에서 물려받는다. 이 직접 등록
        # 경로(수동/임포트)는 reactor 를 선택적으로만 받는다.
        # 입력 전 '같은 연도' 표본 기준으로 판정 (연도별 기준 + 자기 자신 평균 오염 방지)
        resolved_date = (
            body.measured_date
            or viscosity_service.parse_lot_date(body.lot_no)
            # 측정일 기본값은 현장 기준 '오늘'(로컬) — UTC 로 자르면 자정 전
            # 등록이 어제로 밀려 '오늘 미입력' 리마인더와 어긋난다.
            or local_today_text()
        )
        reading_year = int(resolved_date[:4]) if resolved_date[:4].isdigit() else None
        verdict = viscosity_service.classify_value(
            connection, product, body.viscosity, year=reading_year, reactor=body.reactor
        )
        # 원료 LOT 을 적었으면 그것이 어느 원료의 LOT 인지 레시피에서 정해 함께 남긴다.
        direct_source = (
            viscosity_service.source_product_for(connection, product)
            if (body.material_lot or "").strip() else None
        )
        try:
            reading_id = viscosity_service.add_reading(
                connection,
                product_id=product["id"],
                lot_no=body.lot_no,
                viscosity=body.viscosity,
                # 판정에 쓴 날짜를 그대로 저장한다 — 원본(body.measured_date)을 넘기면
                # 서비스가 같은 폴백을 **다시** 돌려, 자정 경계에서 "A년 표본으로 판정 →
                # B년으로 저장"이 될 수 있다(감사 F-9). 폴백은 한 번만.
                measured_date=resolved_date,
                memo=body.memo,
                recipe_material=body.recipe_material,
                material_lot=body.material_lot,
                created_by=actor_name(current_user) if current_user else "현장",
                created_at=utc_now_text(),
                reactor=body.reactor,
                source_code=direct_source["code"] if direct_source else None,
            )
        except viscosity_service.TestLotError as exc:
            # 시험 LOT 은 정식 표본에 넣지 않는다(계약 §9-2) — 시험 탭으로 안내.
            raise HTTPException(status_code=400, detail=str(exc))
        except sqlite3.IntegrityError:
            raise HTTPException(
                status_code=409,
                detail=f"이미 등록된 LOT 입니다: {body.lot_no}",
            )
        write_audit_log(
            connection,
            action="viscosity_reading_add",
            actor=current_user,
            target_type="viscosity_reading",
            target_id=str(reading_id),
            target_label=f"{product['code']}/{body.lot_no}",
            details={"viscosity": body.viscosity, "lot_no": body.lot_no},
        )
        connection.commit()
        result = viscosity_service.analyze_product(
            connection, product, year=reading_year
        )
        result["new_reading"] = {
            "lot_no": body.lot_no,
            "viscosity": body.viscosity,
            "year": reading_year,
            "status": verdict["status"],
            "side": verdict["side"],
            "reasons": verdict["reasons"],
        }
        return result

    # ---- manager: 제품 설정 + 측정 삭제 + export -------------------------
    @mgr_router.post("/viscosity/products")
    def viscosity_create_product(
        body: ViscosityProductCreateBody,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        current_user = get_current_user(request, required=False)
        if viscosity_service.get_product_by_code(connection, body.code):
            raise HTTPException(status_code=409, detail=f"이미 존재하는 코드입니다: {body.code}")
        # 반제품 코드는 레시피 제품명과 연동되는 키 — 자유 입력 금지.
        # (배합 기록에 점도를 처음 등록하면 자동 생성되므로, 수동 추가는
        #  '첫 배합 전에 기준값·반응기 필수를 미리 세팅'하는 용도.)
        recipe_exists = connection.execute(
            "SELECT 1 FROM recipes WHERE product_name = ? LIMIT 1",
            (body.code.strip(),),
        ).fetchone()
        if not recipe_exists:
            raise HTTPException(
                status_code=400,
                detail=f"레시피에 없는 제품입니다: {body.code}. 레시피를 먼저 등록하세요.",
            )
        cur = connection.execute(
            """
            INSERT INTO viscosity_products
                (code, name, target, lower_limit, upper_limit, warn_low, warn_high,
                 sigma_k, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                body.code.strip(),
                body.name.strip(),
                body.target,
                body.lower_limit,
                body.upper_limit,
                body.warn_low,
                body.warn_high,
                body.sigma_k,
                utc_now_text(),
            ),
        )
        product_id = int(cur.lastrowid)
        write_audit_log(
            connection,
            action="viscosity_product_create",
            actor=current_user,
            target_type="viscosity_product",
            target_id=str(product_id),
            target_label=body.code,
            details={"name": body.name},
        )
        connection.commit()
        return viscosity_service.get_product(connection, product_id)

    @mgr_router.patch("/viscosity/products/{product_id}")
    def viscosity_update_product(
        product_id: int,
        body: ViscosityProductUpdateBody,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        current_user = get_current_user(request, required=False)
        product = _require_product(connection, product_id)
        # reactor-ownership: use_reactor 의 소유가 recipes 로 이전되어 이 라우트는 더 이상
        # use_reactor 를 쓰지 않는다. 본문 필드는 API 호환을 위해 그대로 받되 무시한다
        # — 반응기 설정은 레시피(PUT /recipes/{id}/use-reactor)에서 변경한다.
        connection.execute(
            """
            UPDATE viscosity_products
            SET name = ?, target = ?, lower_limit = ?, upper_limit = ?,
                warn_low = ?, warn_high = ?,
                sigma_k = ?, rpm = ?, temperature = ?, remind_daily = ?,
                is_active = ?
            WHERE id = ?
            """,
            (
                body.name.strip(),
                body.target,
                body.lower_limit,
                body.upper_limit,
                body.warn_low,
                body.warn_high,
                body.sigma_k,
                body.rpm,
                body.temperature,
                1 if body.remind_daily else 0,
                1 if body.is_active else 0,
                product_id,
            ),
        )
        write_audit_log(
            connection,
            action="viscosity_product_update",
            actor=current_user,
            target_type="viscosity_product",
            target_id=str(product_id),
            target_label=product["code"],
            details={
                "target": body.target,
                "lower_limit": body.lower_limit,
                "upper_limit": body.upper_limit,
                "warn_low": body.warn_low,
                "warn_high": body.warn_high,
                "sigma_k": body.sigma_k,
                "remind_daily": body.remind_daily,
                # use_reactor 는 이제 recipes 소유 — 여기서 받아도 기록하지 않는다(무시).
                "is_active": body.is_active,
            },
        )
        connection.commit()
        return viscosity_service.get_product(connection, product_id)

    @mgr_router.put("/viscosity/products/{product_id}/code")
    def viscosity_rename_product_code(
        product_id: int,
        body: ViscosityProductCodeBody,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """반제품 코드를 레시피 제품명과 같게 고친다(책임자 전용).

        배경(2026-10-05): 배합 기록과 점도 제품은 product_name = name 또는 code 의
        글자 그대로 일치로 묶인다. 레시피 제품명은 '6-1 TOP'(공백 있음)인데 점도 Excel
        임포트가 공백을 모두 지워 코드가 '6-1TOP' 으로 만들어졌고, 그 결과 배합 기록
        67건이 점도 화면과 트레이 알림에서 보이지 않았다. 이 경로로 DB 를 직접 만지지
        않고 코드를 바로잡는다. 측정은 product_id 로 묶여 있어 그대로 따라온다.
        """
        current_user = get_current_user(request, required=False)
        product = _require_product(connection, product_id)
        new_code = body.code.strip()
        old_code = product["code"]
        if new_code == old_code:
            return product
        recipe_exists = connection.execute(
            "SELECT 1 FROM recipes WHERE product_name = ? LIMIT 1",
            (new_code,),
        ).fetchone()
        if not recipe_exists:
            raise HTTPException(
                status_code=400,
                detail=f"레시피에 없는 제품입니다: {new_code}. 레시피를 먼저 등록하세요.",
            )
        clash = connection.execute(
            "SELECT 1 FROM viscosity_products WHERE upper(code) = upper(?) AND id != ? LIMIT 1",
            (new_code, product_id),
        ).fetchone()
        if clash:
            raise HTTPException(status_code=409, detail=f"이미 존재하는 코드입니다: {new_code}")
        # 이름이 코드를 그대로 베낀 것이면 함께 고친다. 따로 지은 이름은 건드리지 않는다.
        new_name = new_code if product["name"] == old_code else product["name"]
        connection.execute(
            "UPDATE viscosity_products SET code = ?, name = ? WHERE id = ?",
            (new_code, new_name, product_id),
        )
        write_audit_log(
            connection,
            action="viscosity_product_rename",
            actor=current_user,
            target_type="viscosity_product",
            target_id=str(product_id),
            target_label=new_code,
            details={"old_code": old_code, "new_code": new_code, "name": new_name},
        )
        connection.commit()
        return viscosity_service.get_product(connection, product_id)

    @op_router.put("/viscosity/readings/{reading_id}")
    def viscosity_update_reading(
        reading_id: int,
        body: dict[str, Any],
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """측정값 정정 — 오입력을 삭제+재등록 없이 바로 고친다.

        권한 2단계(2026-08-14 사용자 결정 '10분 유예'):
          · 등록 후 10분 이내 — 현장 누구나(오타는 등록 직후 발견되는 것이 대부분이라
            그때마다 책임자를 부르는 비용이 통제 효과보다 크다)
          · 그 이후 — 책임자만(시간이 지난 값 변경은 오타 정정이 아니라 기록 변경)
        어느 경로든 원래 값·새 값·사유가 감사 로그에 남는다 — 값이 소리 없이
        바뀌는 경로는 없다.
        """
        current_user = get_current_user(request, required=False)
        is_manager = bool(current_user) and has_access_level(current_user, "manager")
        try:
            new_value = float(body.get("viscosity"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="점도값을 숫자로 입력하세요.")
        if not (0 < new_value <= 100000):
            raise HTTPException(status_code=400, detail="점도값 범위가 올바르지 않습니다.")
        reason = str(body.get("reason") or "").strip()
        if len(reason) < 2:
            raise HTTPException(status_code=400, detail="정정 사유를 입력하세요.")

        row = connection.execute(
            "SELECT id, product_id, lot_no, viscosity, created_at "
            "FROM viscosity_readings WHERE id = ?",
            (reading_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="측정 기록을 찾을 수 없습니다.")

        within_grace = False
        if not is_manager:
            within_grace = _within_correction_grace(row["created_at"])
            if not within_grace:
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "정정 유예 시간(등록 후 10분)이 지났습니다 — "
                        "책임자 로그인 후 정정하세요."
                    ),
                )

        old_value = float(row["viscosity"])
        if old_value == new_value:
            return {"status": "ok", "old": old_value, "new": new_value}

        connection.execute(
            "UPDATE viscosity_readings SET viscosity = ? WHERE id = ?",
            (new_value, reading_id),
        )
        write_audit_log(
            connection,
            action="viscosity_reading_corrected",
            actor=current_user,
            target_type="viscosity_reading",
            target_id=str(reading_id),
            target_label=str(row["lot_no"]),
            details={
                "old": old_value,
                "new": new_value,
                "reason": reason,
                # 어느 경로였는지 — 유예창(현장) 정정인지 책임자 정정인지.
                "grace_window": within_grace,
            },
        )
        connection.commit()
        return {"status": "ok", "old": old_value, "new": new_value}

    @mgr_router.delete("/viscosity/readings/{reading_id}")
    def viscosity_delete_reading(
        reading_id: int,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        current_user = get_current_user(request, required=False)
        row = connection.execute(
            "SELECT id, product_id, lot_no FROM viscosity_readings WHERE id = ?",
            (reading_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="측정 기록을 찾을 수 없습니다.")
        connection.execute("DELETE FROM viscosity_readings WHERE id = ?", (reading_id,))
        write_audit_log(
            connection,
            action="viscosity_reading_delete",
            actor=current_user,
            target_type="viscosity_reading",
            target_id=str(reading_id),
            target_label=str(row["lot_no"]),
        )
        connection.commit()
        return {"deleted": reading_id}

    @mgr_router.post("/viscosity/readings/{reading_id}/exclude")
    def viscosity_exclude_reading(
        reading_id: int,
        body: ViscosityExcludeBody,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """측정 1건을 통계에서 제외(삭제 아님) — 책임자 전용. 이상 하나가 σ 를 스스로
        오염시키지 않도록, 기록은 남기되 평균/σ/관리한계/추세/집계에서 뺀다."""
        current_user = get_current_user(request, required=False)
        try:
            result = viscosity_service.exclude_reading(
                connection,
                reading_id,
                body.reason,
                by=current_user,
                now=utc_now_text(),
            )
        except ValueError:
            raise HTTPException(status_code=400, detail="제외 사유를 입력하세요.")
        if result is None:
            raise HTTPException(status_code=404, detail="측정 기록을 찾을 수 없습니다.")
        connection.commit()
        return {"ok": True, "id": reading_id}

    @mgr_router.post("/viscosity/readings/{reading_id}/include")
    def viscosity_include_reading(
        reading_id: int,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """측정 1건의 통계 제외를 해제 — 책임자 전용. 다시 통계에 포함된다."""
        current_user = get_current_user(request, required=False)
        result = viscosity_service.include_reading(
            connection,
            reading_id,
            by=current_user,
            now=utc_now_text(),
        )
        if result is None:
            raise HTTPException(status_code=404, detail="측정 기록을 찾을 수 없습니다.")
        connection.commit()
        return {"ok": True, "id": reading_id}

    # ---- 이상 확인 처리(2026-09-15) ---------------------------------------
    @op_router.get("/viscosity/anomalies")
    def viscosity_anomalies(
        state: str = "unreviewed",
        product_id: int | None = None,
        year: int | None = None,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """전 제품 이상 측정 목록 — 제품을 하나씩 고르지 않고 어느 LOT·날짜인지 본다."""
        try:
            return viscosity_service.list_anomalies(
                connection, state=state, product_id=product_id, year=year
            )
        except ValueError:
            raise HTTPException(status_code=400, detail="잘못된 상태 값입니다.")

    @op_router.post("/viscosity/readings/{reading_id}/review")
    def viscosity_review_reading(
        reading_id: int,
        body: ViscosityReviewBody,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """이상 측정 1건을 '확인 처리'(실제 이상, 조치 내용 기록). 통계에는 이상으로 남는다.
        누구나 가능하다 — 통계 제외(책임자 전용)와 다르다. 확인한 사람은 로그인 사용자 →
        배합 작업자 세션 → 본문 reviewer(명단에 있는 이름) 순으로 정한다.
        점도 화면은 로그인 없이 쓰는 화면이라 세션을 요구하면 401 이 공용 request() 의
        로그인 화면 이동을 부르고 적던 조치 내용이 사라졌다(2026-09-15 E2E). 그래서 401 대신 400."""
        by_name, actor = _resolve_reviewer(request, connection, body.reviewer)
        try:
            result = viscosity_service.review_reading(
                connection,
                reading_id,
                body.note,
                by_name=by_name,
                now=utc_now_text(),
                actor=actor,
            )
        except ValueError:
            raise HTTPException(status_code=400, detail="조치 내용을 2자 이상 적어 주세요.")
        if result is None:
            raise HTTPException(status_code=404, detail="측정 기록을 찾을 수 없습니다.")
        connection.commit()
        return {"ok": True, "id": reading_id}

    @op_router.post("/viscosity/readings/review-batch")
    def viscosity_review_readings_batch(
        body: ViscosityReviewBatchBody,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """고른 이상 측정 여러 건을 같은 조치 내용으로 한 번에 '확인 처리'.
        이미 확인됐거나 통계 제외된 측정, 없는 id 는 건너뛴다(덮어쓰지 않는다)."""
        by_name, actor = _resolve_reviewer(request, connection, body.reviewer)
        try:
            reviewed = viscosity_service.review_readings(
                connection,
                body.ids,
                body.note,
                by_name=by_name,
                now=utc_now_text(),
                actor=actor,
            )
        except ValueError:
            raise HTTPException(status_code=400, detail="조치 내용을 2자 이상 적어 주세요.")
        connection.commit()
        unique_count = len(set(body.ids))
        return {"ok": True, "reviewed": len(reviewed), "skipped": unique_count - len(reviewed)}

    @mgr_router.post("/viscosity/readings/{reading_id}/unreview")
    def viscosity_unreview_reading(
        reading_id: int,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """'확인 처리'를 취소 — 책임자 전용. 다시 미확인 이상으로 센다."""
        current_user = get_current_user(request, required=False)
        result = viscosity_service.unreview_reading(
            connection,
            reading_id,
            by=current_user,
            now=utc_now_text(),
        )
        if result is None:
            raise HTTPException(status_code=404, detail="측정 기록을 찾을 수 없습니다.")
        connection.commit()
        return {"ok": True, "id": reading_id}

    # ---- 시험 배합 LOT 점도(2026-09-18 2차 결정, 계약 §9) --------------------
    # 반제품과 무관하게 시험 LOT 하나에 값 하나(test_viscosity_readings). 등록·정정·삭제
    # 규칙은 위 정식 측정과 **같다**: 등록은 개방(로그인 이름 또는 '현장'), 정정은 사유
    # 필수·등록 후 10분은 현장·이후 책임자, 삭제는 책임자(mgr_router). 측정 불가는 없다.
    @op_router.get("/viscosity/test-records")
    def viscosity_test_records(
        q: str | None = None,
        # recorded(기본) = 점도를 기록한 시험 · unrecorded = 아직 없는 시험(기록 창의
        # LOT 고르기) · all. 잘못된 값은 422(배합 기록 test 필터와 같은 방식).
        state: str = Query(default="recorded", pattern="^(recorded|unrecorded|all)$"),
        limit: int = 20,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """시험 점도 탭 목록 — 완료된 시험 배합 기록(반제품 선택과 무관)."""
        return viscosity_service.list_test_records(
            connection, state=state, q=q, limit=limit
        )

    @op_router.post("/viscosity/test-records/{record_id}")
    def viscosity_test_record_add(
        record_id: int,
        body: TestViscosityBody,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """시험 점도 등록 — 정식 배합 연계 등록과 같은 규칙(개방, 로그인 이름 또는 '현장').

        완료된 시험 기록만(아니면 400), LOT 하나에 값 하나(이미 있으면 409).
        """
        current_user = get_current_user(request, required=False)
        measured_date = (body.measured_date or "").strip()
        if measured_date:
            try:
                measured_date = date.fromisoformat(measured_date).isoformat()
            except ValueError:
                raise HTTPException(status_code=400, detail="측정일 형식이 올바르지 않습니다.")
        try:
            saved = viscosity_service.add_test_reading(
                connection,
                blend_record_id=record_id,
                viscosity=body.viscosity,
                # 측정일 기본값은 현장 기준 '오늘'(로컬) — 정식 등록과 같은 규칙.
                measured_date=measured_date or local_today_text(),
                memo=body.memo,
                created_by=actor_name(current_user) if current_user else "현장",
                created_at=utc_now_text(),
            )
        except viscosity_service.TestViscosityError as exc:
            raise HTTPException(status_code=exc.status, detail=exc.detail)
        write_audit_log(
            connection,
            action="test_viscosity_add",
            actor=current_user,
            target_type="blend_record",
            target_id=str(record_id),
            target_label=str(saved.get("product_lot") or record_id),
            details={
                "viscosity": body.viscosity,
                "measured_date": saved.get("measured_date"),
            },
        )
        connection.commit()
        return {"status": "ok", "record_id": record_id, "reading": saved}

    @op_router.put("/viscosity/test-records/{record_id}")
    def viscosity_test_record_correct(
        record_id: int,
        body: dict[str, Any],
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """시험 점도 정정 — 정식 측정 정정(PUT /viscosity/readings/{id})과 같은 규칙.

        등록 후 10분 이내는 현장 누구나, 이후는 책임자만. 사유는 필수이고 원래 값·새 값·
        사유가 감사 로그에 남는다.
        """
        current_user = get_current_user(request, required=False)
        is_manager = bool(current_user) and has_access_level(current_user, "manager")
        try:
            new_value = float(body.get("viscosity"))
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="점도값을 숫자로 입력하세요.")
        if not (0 < new_value <= 100000):
            raise HTTPException(status_code=400, detail="점도값 범위가 올바르지 않습니다.")
        reason = str(body.get("reason") or "").strip()
        if len(reason) < 2:
            raise HTTPException(status_code=400, detail="정정 사유를 입력하세요.")

        reading = viscosity_service.get_test_reading(connection, record_id)
        if reading is None:
            raise HTTPException(status_code=404, detail="등록된 시험 점도가 없습니다.")

        within_grace = False
        if not is_manager:
            within_grace = _within_correction_grace(reading["created_at"])
            if not within_grace:
                raise HTTPException(
                    status_code=403,
                    detail="등록 후 10분이 지난 값은 책임자 로그인 후 정정하세요.",
                )

        result = viscosity_service.correct_test_reading(
            connection,
            record_id,
            viscosity=new_value,
            updated_by=actor_name(current_user) if current_user else "현장",
            updated_at=utc_now_text(),
        )
        if result is None:
            raise HTTPException(status_code=404, detail="등록된 시험 점도가 없습니다.")
        if not result["changed"]:
            return {"status": "ok", "old": result["old"], "new": result["new"]}
        write_audit_log(
            connection,
            action="test_viscosity_corrected",
            actor=current_user,
            target_type="blend_record",
            target_id=str(record_id),
            target_label=str(reading.get("product_lot") or record_id),
            details={
                "old": result["old"],
                "new": result["new"],
                "reason": reason,
                # 어느 경로였는지 — 유예창(현장) 정정인지 책임자 정정인지.
                "grace_window": within_grace,
            },
        )
        connection.commit()
        return {"status": "ok", "old": result["old"], "new": result["new"]}

    @mgr_router.delete("/viscosity/test-records/{record_id}")
    def viscosity_test_record_delete(
        record_id: int,
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """시험 점도 삭제(책임자) — 정식 측정 삭제와 같은 권한."""
        current_user = get_current_user(request, required=False)
        removed = viscosity_service.delete_test_reading(connection, record_id)
        if removed is None:
            raise HTTPException(status_code=404, detail="등록된 시험 점도가 없습니다.")
        write_audit_log(
            connection,
            action="test_viscosity_delete",
            actor=current_user,
            target_type="blend_record",
            target_id=str(record_id),
            target_label=str(removed.get("product_lot") or record_id),
            details={
                "viscosity": removed["viscosity"],
                "measured_date": removed["measured_date"],
            },
        )
        connection.commit()
        return {"deleted": record_id}

    @mgr_router.get("/viscosity/products/{product_id}/export")
    def viscosity_export(
        product_id: int,
        granularity: str = "quarter",
        year: int | None = None,
        reactor: str | None = None,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> StreamingResponse:
        product = _require_product(connection, product_id)
        # GAP-2: Excel 의 판정·기간 요약은 화면과 같은 필터(단위/연도/반응기)로 계산해야 한다.
        # granularity/year/reactor 없이 전 연도·기본 단위로 판정하면 같은 측정이 화면=정상,
        # Excel=경고/이상으로 갈리는 불일치가 생긴다(제품별로 연도마다 점도 대역이 다르다는
        # 이 도메인 전제와 상충). product 상세 라우트와 동일하게 검증한다.
        if granularity not in _ALLOWED_GRANULARITY:
            granularity = "quarter"
        reactor = _parse_reactor(reactor)
        analysis = viscosity_service.analyze_product(
            connection, product, granularity=granularity, year=year, reactor=reactor
        )

        workbook = Workbook()

        # 시트 1) 측정 원본 — 화면 배합 기록 표와 같은 필드(한글 헤더).
        ws_readings = workbook.active
        ws_readings.title = "측정 원본"
        # '통계 제외'는 전용 열로 — 판정 칸만으로는 나중에 이 파일로 평균·상관을 다시
        # 내는 사람이 제외된 행을 걸러내지 못한다(2026-09-21). 사유도 함께 싣는다.
        ws_readings.append(
            ["LOT", "측정일", "점도", "판정", "통계 제외", "제외 사유",
             "반응기", "메모", "배합 원료", "원료", "원료 LOT", "작성자"]
        )
        for it in analysis["readings"]:
            ws_readings.append([
                _xlsx_safe(it["lot_no"]),
                it["measured_date"],
                it["viscosity"],
                _STATUS_LABEL.get(it["status"], it["status"]),
                "제외" if it.get("excluded") else "",
                _xlsx_safe(it.get("exclude_reason") or ""),
                it["reactor"],
                _xlsx_safe(it["memo"] or ""),
                _xlsx_safe(it["recipe_material"] or ""),
                _xlsx_safe(it.get("source_code") or ""),
                _xlsx_safe(it["material_lot"] or ""),
                _xlsx_safe(it["created_by"] or ""),
            ])

        # 시트 2) 기간 요약 — 요청한 단위/연도/반응기의 전체 기간 집계(화면은 60개만 표시하나
        # Excel 은 전체). 컬럼은 화면 기간별 표와 동일.
        ws_periods = workbook.create_sheet("기간 요약")
        ws_periods.append(
            ["기간", "건수", "평균", "전기대비", "표준편차", "최소", "최대", "이상", "경고"]
        )
        for p in analysis["periods"]:
            ws_periods.append([
                p["period"], p["count"], p["mean"], p["mean_delta"], p["std"],
                p["min"], p["max"], p["anomaly_count"], p["warn_count"],
            ])

        buffer = io.BytesIO()
        workbook.save(buffer)
        buffer.seek(0)
        filename = f"viscosity_{product['code']}_{date.today().strftime('%Y%m%d')}.xlsx"
        return StreamingResponse(
            buffer,
            media_type=_XLSX_MEDIA_TYPE,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @mgr_router.get("/viscosity/export-all")
    def viscosity_export_all(
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> StreamingResponse:
        """전체 반제품의 점도 측정을 한 flat 시트로 내보낸다 — 책임자 전용.

        판정(status)은 화면과 **반드시 같아야** 한다. GAP-2(제품별 export 주석 참고):
        점도 기준이 연도별로 다르므로 전 연도를 한데 섞어 재계산하면 같은 측정이
        화면=정상 / Excel=경고(이상)으로 갈린다. 따라서 list_products 로 전 반제품을
        돌고, 각 반제품마다 available_years 의 각 연도별로 analyze_product(year=연도)
        를 호출해 그 readings 에 붙은 status 를 그대로 가져온다(연도 없는 측정은
        available_years 에 걸리지 않으므로 자연 누락 — 화면의 연도 탭 기준과 동일).
        """
        current_user = get_current_user(request, required=False)
        workbook = Workbook()
        ws = workbook.active
        ws.title = "전체 측정"
        ws.append([
            "반제품 코드", "반제품명", "연도", "LOT", "측정일",
            "점도", "판정", "통계 제외", "제외 사유",
            "반응기", "메모", "원료", "원료 LOT", "등록자", "등록일시",
        ])
        products = viscosity_service.list_products(connection)
        sources = viscosity_service._derived_sources(connection)
        row_count = 0
        for product in products:
            years = viscosity_service.available_years(connection, product["id"])
            for yr in years:
                analysis = viscosity_service.analyze_product(
                    connection, product, year=yr, sources=sources
                )
                # analyze_product 의 item 에는 created_at 이 없다(서비스 공개 키 아님).
                # 같은 연도 표본의 created_at 만 별도로 모아 매핑한다.
                ids = [r["id"] for r in analysis["readings"]]
                created_map: dict[int, str] = {}
                if ids:
                    placeholders = ",".join("?" for _ in ids)
                    crows = connection.execute(
                        f"SELECT id, created_at FROM viscosity_readings WHERE id IN ({placeholders})",
                        ids,
                    ).fetchall()
                    created_map = {int(r["id"]): (r["created_at"] or "") for r in crows}
                for r in analysis["readings"]:
                    ws.append([
                        product["code"],
                        product["name"],
                        yr,
                        _xlsx_safe(r["lot_no"]),
                        r["measured_date"],
                        r["viscosity"],
                        _STATUS_LABEL.get(r["status"], ""),
                        "제외" if r.get("excluded") else "",
                        _xlsx_safe(r.get("exclude_reason") or ""),
                        r["reactor"],
                        _xlsx_safe(r["memo"] or ""),
                        _xlsx_safe(r.get("source_code") or ""),
                        _xlsx_safe(r.get("material_lot") or ""),
                        _xlsx_safe(r["created_by"] or ""),
                        created_map.get(int(r["id"]), ""),
                    ])
                    row_count += 1

        write_audit_log(
            connection,
            action="viscosity_exported_all",
            actor=current_user,
            target_type="viscosity_reading",
            target_id=None,
            target_label=f"전체 {row_count}건",
            details={"row_count": row_count, "product_count": len(products)},
        )
        connection.commit()

        buffer = io.BytesIO()
        workbook.save(buffer)
        buffer.seek(0)
        filename = f"viscosity_all_{date.today().strftime('%Y%m%d')}.xlsx"
        return StreamingResponse(
            buffer,
            media_type=_XLSX_MEDIA_TYPE,
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    return op_router, mgr_router
