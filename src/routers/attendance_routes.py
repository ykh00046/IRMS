"""Attendance view API endpoints.

All attendance endpoints share a single router under ``/api/attendance``:

- ``POST /login``            - Sa-beon + manager-issued password. Accounts are
                               provisioned through the admin reset endpoint.
- ``POST /change-password``  - New password (+ current password, except when the
                               session is still in the temporary-password state).
- ``POST /logout``           - Clear the attendance session.
- ``GET  /me?month=``        - Logged-in employee's own attendance.
- ``GET  /admin/employees?month=`` - List employees for admin drop-down.
- ``GET  /admin/view?emp_id=&month=`` - Admin views any employee.
- ``POST /admin/reset-password`` - Admin resets password to a temporary value.
"""

# NOTE: 이 파일에는 `from __future__ import annotations` 를 넣지 말 것.
# @limiter.limit(slowapi) 로 감싼 엔드포인트에서 타입힌트가 문자열로 남으면
# FastAPI 가 본문 모델(LoginRequest 등)을 못 풀어 본문을 쿼리로 오인 → 로그인/
# 비번변경이 무조건 422 로 거부된다(auth_routes 는 이 import 가 없어 정상이었음).
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from .. import attendance_auth
from ..limiter import limiter
from ..attendance_auth import (
    AttendanceAuthError,
    current_attendance_emp_id,
    is_admin_mode,
    login_session,
    logout_session,
    require_irms_manager,
    require_view_context,
    touch_session,
)
from ..db import get_connection, get_db, write_audit_log
from ..security import refresh_csrf_cookie
from ..services import attendance_approvals as approvals_service
from ..services import attendance_excel as excel_service


class LoginRequest(BaseModel):
    emp_id: str = Field(min_length=1, max_length=20)
    password: str = Field(min_length=1, max_length=200)


class ChangePasswordRequest(BaseModel):
    # 임시 비밀번호로 방금 로그인한 사람은 그것을 다시 타이핑하지 않는다(2026-08-28 B1).
    # 그래서 현재 비밀번호는 선택 항목이다 — 일반 세션에서 비면 종전대로 거부된다.
    current_password: str = Field(default="", max_length=200)
    new_password: str = Field(min_length=attendance_auth.MIN_PASSWORD_LENGTH, max_length=200)


class ResetPasswordRequest(BaseModel):
    emp_id: str = Field(min_length=1, max_length=20)


def _resolve_month(month: str | None) -> str:
    """`YYYY-MM` 만 통과시키고 그 밖은 현재월로 — 형식 검사가 모양만 보면 500 이 난다.

    종전 검사는 길이 7 · 5번째 글자가 `-` 만 봤다. `abcd-ef` 같은 값이 그대로 통과해
    뒤에서 `int(year_month[:4])`(연 집계·월 경계 계산)에 들어가며 500 으로 터졌다.
    """
    if month:
        value = month.strip()
        if len(value) == 7 and value[4] == "-":
            year, _, mon = value.partition("-")
            if year.isdigit() and mon.isdigit() and 1 <= int(mon) <= 12:
                return value
    return excel_service.current_year_month()


def _load_attendance_response(year_month: str, emp_id: str) -> dict[str, Any]:
    try:
        profile, rows, summary = excel_service.load_month_for_employee(year_month, emp_id)
        annual_summary = excel_service.load_year_summary_for_employee(
            int(year_month[:4]), emp_id
        )
    except excel_service.MonthFileNotFound:
        # 월초(ERP 야간 배치 전)엔 이번 달 파일이 아직 없다. 종전에는 문자열 하나만
        # 돌려줘 화면이 available_months 를 얻지 못해 이전/다음이 전부 죽었다
        # (지난달도 못 보는 막다른 골목, 2026-08-14 검토 3번). 이동 가능한 월 목록을
        # detail 에 실어 화면이 최신 월로 안내·이동할 수 있게 한다.
        raise HTTPException(
            status_code=404,
            detail={
                "code": "MONTH_FILE_NOT_FOUND",
                "requested_month": year_month,
                "available_months": excel_service.available_months(),
            },
        )
    except excel_service.FileLocked:
        raise HTTPException(status_code=503, detail="FILE_LOCKED_RETRY")
    except excel_service.FileFormatInvalid:
        raise HTTPException(status_code=500, detail="FILE_FORMAT_INVALID")

    return {
        "month": year_month,
        "profile": excel_service.serialize_profile(profile),
        "summary": excel_service.serialize_summary(summary),
        "annual_summary": excel_service.serialize_annual_summary(annual_summary),
        "rows": excel_service.serialize_rows(rows),
        "available_months": excel_service.available_months(),
    }


def build_router() -> APIRouter:
    router = APIRouter(prefix="/attendance", tags=["attendance"])

    @router.post("/login")
    # 15/min — IP 기준 제한이라 공용 현장 PC 한 대에서 여러 직원이 이어서 로그인하면
    # 한 명의 오타 연타가 전원을 막았다(2026-08-14 검토 10번). 무차별 대입 방어는
    # 계정 단위 잠금(5회 실패/15분 창/5분 잠금, attendance_auth)이 이미 담당한다.
    @limiter.limit("15/minute")
    def login(
        body: LoginRequest, request: Request, response: Response
    ) -> dict[str, Any]:
        emp_id = body.emp_id.strip()
        try:
            record = attendance_auth.authenticate(emp_id, body.password)
        except AttendanceAuthError as exc:
            raise exc.to_http() from exc

        reset_required = bool(record.get("password_reset_required"))
        login_session(request, emp_id, reset_required)
        refresh_csrf_cookie(response)
        return {
            "emp_id": emp_id,
            "password_reset_required": reset_required,
        }

    @router.post("/logout")
    def logout(request: Request) -> dict[str, str]:
        logout_session(request)
        return {"status": "ok"}

    @router.post("/change-password")
    @limiter.limit("5/minute")
    def change_password(
        body: ChangePasswordRequest, request: Request
    ) -> dict[str, str]:
        emp_id = current_attendance_emp_id(request)
        if not emp_id:
            raise HTTPException(
                status_code=401, detail="ATTENDANCE_LOGIN_REQUIRED"
            )
        sess = request.session.get(attendance_auth.SESSION_KEY) or {}
        reset_flow = bool(sess.get("password_reset_required"))
        try:
            if reset_flow and not body.current_password:
                # 임시 비밀번호 상태 — 새 비밀번호만 받는다(DB 플래그로 재확인).
                attendance_auth.set_password_after_reset(emp_id, body.new_password)
            else:
                attendance_auth.change_password(
                    emp_id, body.current_password, body.new_password
                )
        except AttendanceAuthError as exc:
            raise exc.to_http() from exc
        sess = request.session.get(attendance_auth.SESSION_KEY) or {}
        sess["password_reset_required"] = False
        request.session[attendance_auth.SESSION_KEY] = sess
        touch_session(request)
        return {"status": "ok"}

    @router.get("/me")
    def me(
        request: Request, month: str | None = Query(default=None, max_length=7)
    ) -> dict[str, Any]:
        context = require_view_context(request)
        if context.admin_mode and not context.emp_id:
            # Pure admin without own sa-beon session: cannot query /me.
            raise HTTPException(
                status_code=400, detail="ATTENDANCE_EMP_REQUIRED_IN_ADMIN_MODE"
            )
        payload = _load_attendance_response(_resolve_month(month), context.emp_id or "")
        payload["admin_mode"] = context.admin_mode
        payload["password_reset_required"] = (
            context.password_reset_required and bool(context.emp_id)
        )
        return payload

    @router.get("/admin/anomalies")
    def admin_anomalies(
        request: Request, month: str | None = Query(default=None, max_length=7)
    ) -> dict[str, Any]:
        """이번 달 근태 이상 전체 목록(책임자 전용) — 트레이 팝업 8행의 웹 본판.

        종전에는 이 데이터가 무인증 트레이 API에만 노출돼, 팝업을 닫으면 책임자가
        같은 목록을 다시 볼 화면이 없었다(2026-08-14 검토 2번). details[].issues 에
        판정 원문 사유가 그대로 실린다(팝업의 축약 표기와 달리 화면은 원문을 보여준다).
        """
        require_irms_manager(request)
        year_month = _resolve_month(month)
        # 그달 파일이 없는 것과 '이상 0건' 을 구분한다 — 둘 다 빈 목록이라 화면이 가를 수 없었다.
        file_missing = False
        try:
            items = excel_service.detect_month_anomalies(year_month)
        except excel_service.MonthFileNotFound:
            items = []
            file_missing = True
        except excel_service.FileLocked:
            raise HTTPException(status_code=503, detail="FILE_LOCKED_RETRY")
        return {
            "month": year_month,
            "items": items,
            "total": len(items),
            "detail_total": sum(len(i.get("details") or []) for i in items),
            "file_missing": file_missing,
            "available_months": excel_service.available_months(),
        }

    @router.get("/admin/approvals")
    def admin_approvals(
        request: Request,
        month: str | None = Query(default=None, max_length=7),
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """그 달 근태허가원과 ERP 엑셀의 대조 — 책임자 전용(결재 대조 구역).

        개인 사정(종류·오전/오후·사유)이 실리는 유일한 응답이다. 공용 화면·트레이는
        "결재 있음" 수준까지만 본다(docs/attendance-approvals.md §1.3).

        엑셀을 못 읽은 달(월초·파일 잠김)에도 허가원 목록은 그대로 보여준다 —
        수집이 멈추든 엑셀이 없든 한쪽이 없다고 화면이 통째로 비면 안 된다.

        이 조회는 포털을 부르지 않는다(읽기만). 수집은 '지금 가져오기' 버튼
        (POST /admin/approvals/collect)과 하루 1회 자동 실행이 맡는다.
        """
        require_irms_manager(request)
        year_month = _resolve_month(month)
        try:
            roster = excel_service.employee_list(year_month)
            erp_rows = excel_service.month_employee_rows(year_month)
        except (
            excel_service.MonthFileNotFound,
            excel_service.FileLocked,
            excel_service.FileFormatInvalid,
        ):
            roster, erp_rows = [], []
        payload = approvals_service.build_month_view(
            connection, year_month, roster=roster, erp_rows=erp_rows
        )
        payload["available_months"] = excel_service.available_months()
        return payload

    @router.post("/admin/approvals/collect")
    def admin_collect_approvals(
        request: Request,
        connection: sqlite3.Connection = Depends(get_db),
    ) -> dict[str, Any]:
        """지금 포털에서 근태허가원을 가져온다 — 책임자 전용.

        수집이 실패해도 예외를 내보내지 않는다(서비스가 결과 코드로 돌려준다).
        화면은 그 코드를 한글 한 줄로 바꿔 보여주고, 근태 조회는 계속 된다.
        """
        user = require_irms_manager(request)
        result = approvals_service.collect_from_portal(connection)
        if result.get("status") == approvals_service.RUN_OK:
            # 실행당 한 줄(문서마다 X). 자격증명은 어디에도 싣지 않는다.
            write_audit_log(
                connection,
                action="attendance_approvals_collected",
                actor=user,
                target_type="attendance_approvals",
                target_id=result.get("received"),
                target_label=(
                    f"포털 수집 {result.get('received', 0)}건 · "
                    f"신규 {result.get('created', 0)} · 갱신 {result.get('updated', 0)} · "
                    f"그대로 {result.get('unchanged', 0)} · "
                    f"읽을 수 없음 {result.get('forbidden', 0)}"
                ),
                details={
                    "via": "portal",
                    "trigger": "manual",
                    "rows": result.get("rows"),
                    "received": result.get("received"),
                    "created": result.get("created"),
                    "updated": result.get("updated"),
                    "unchanged": result.get("unchanged"),
                    "fetched": result.get("fetched"),
                    "remaining": result.get("remaining"),
                    "forbidden": result.get("forbidden"),
                    "incomplete": result.get("incomplete_total"),
                    "unresolved": result.get("unresolved_total"),
                    "rejected": result.get("rejected_total"),
                },
            )
            connection.commit()
        return result

    @router.get("/admin/employees")
    def admin_employees(
        request: Request, month: str | None = Query(default=None, max_length=7)
    ) -> dict[str, Any]:
        require_irms_manager(request)
        year_month = _resolve_month(month)
        try:
            items = excel_service.employee_list(year_month)
        except excel_service.MonthFileNotFound:
            items = []
        except excel_service.FileLocked:
            raise HTTPException(status_code=503, detail="FILE_LOCKED_RETRY")
        return {
            "month": year_month,
            "items": items,
            "available_months": excel_service.available_months(),
        }

    @router.get("/admin/view")
    def admin_view(
        request: Request,
        emp_id: str = Query(..., min_length=1, max_length=20),
        month: str | None = Query(default=None, max_length=7),
    ) -> dict[str, Any]:
        user = require_irms_manager(request)
        year_month = _resolve_month(month)
        payload = _load_attendance_response(year_month, emp_id.strip())
        profile = payload.get("profile") or {}
        with get_connection() as connection:
            write_audit_log(
                connection,
                action="attendance_viewed_by_admin",
                actor=user,
                target_type="attendance",
                target_id=emp_id.strip(),
                target_label=(
                    f"{profile.get('name', '-')} (사번 {emp_id.strip()}) {year_month}"
                ),
                details={"month": year_month},
            )
            connection.commit()
        payload["admin_mode"] = True
        return payload

    @router.post("/admin/reset-password")
    def admin_reset_password(
        body: ResetPasswordRequest, request: Request
    ) -> dict[str, Any]:
        user = require_irms_manager(request)
        emp_id = body.emp_id.strip()
        try:
            temporary_password = attendance_auth.reset_password_to_temporary(emp_id)
        except AttendanceAuthError as exc:
            raise exc.to_http() from exc
        profile = excel_service.employee_profile_from_any_month(emp_id)
        target_label = (
            f"{profile.name} (사번 {emp_id})"
            if profile and profile.name
            else f"사번 {emp_id}"
        )
        with get_connection() as connection:
            write_audit_log(
                connection,
                action="attendance_password_reset",
                actor=user,
                target_type="attendance",
                target_id=emp_id,
                target_label=target_label,
                details={"temporary_password_issued": True},
            )
            connection.commit()
        return {
            "status": "ok",
            "temporary_password": temporary_password,
            # 화면 카드가 "홍길동 (사번 171013)" 로 누구 것인지 못 박게 한다 — 사번만
            # 보이면 옆자리 사람에게 잘못 불러줘도 알 길이 없다.
            "employee_label": target_label,
            "password_reset_required": True,
        }

    @router.get("/admin/header-check")
    def admin_header_check(
        request: Request, month: str | None = Query(default=None, max_length=7)
    ) -> dict[str, Any]:
        """근태 엑셀의 열 인식 상태 — 책임자 전용.

        ERP 가 열 순서를 바꾸면(2026-06 실제 발생) 고정 인덱스로 읽던 값이 조용히
        어긋난다. 헤더 자동 매핑이 그 대책이고 폴백 경고가 안전망인데, 그 경고가 서버
        로그에만 남아 아무도 보지 않았다(2026-08-08). 화면이 물어볼 수 있게 연다.
        """
        require_irms_manager(request)
        year_month = _resolve_month(month)
        return {
            "month": year_month,
            "files": excel_service.header_diagnostics(year_month),
        }

    @router.post("/admin/unlock")
    def admin_unlock(body: ResetPasswordRequest, request: Request) -> dict[str, Any]:
        """잠금 해제 — 비밀번호는 그대로 두고 실패 횟수·잠금만 푼다(책임자 전용)."""
        user = require_irms_manager(request)
        emp_id = body.emp_id.strip()
        try:
            attendance_auth.clear_lockout(emp_id)
        except AttendanceAuthError as exc:
            raise exc.to_http() from exc
        profile = excel_service.employee_profile_from_any_month(emp_id)
        target_label = (
            f"{profile.name} (사번 {emp_id})"
            if profile and profile.name
            else f"사번 {emp_id}"
        )
        with get_connection() as connection:
            write_audit_log(
                connection,
                action="attendance_lockout_cleared",
                actor=user,
                target_type="attendance",
                target_id=emp_id,
                target_label=target_label,
                details={},
            )
            connection.commit()
        return {"status": "ok"}

    @router.get("/admin/users")
    def admin_users(request: Request) -> dict[str, Any]:
        require_irms_manager(request)
        with get_connection() as connection:
            rows = connection.execute(
                """
                SELECT emp_id, password_reset_required, failed_attempts,
                       locked_until, last_login_at, created_at
                FROM attendance_users
                ORDER BY emp_id ASC
                """
            ).fetchall()
        items = [
            {
                "emp_id": row["emp_id"],
                "password_reset_required": bool(row["password_reset_required"]),
                "failed_attempts": int(row["failed_attempts"] or 0),
                "locked_until": row["locked_until"],
                "last_login_at": row["last_login_at"],
                "created_at": row["created_at"],
            }
            for row in rows
        ]
        return {"items": items, "total": len(items)}

    @router.get("/session")
    def session_status(request: Request) -> dict[str, Any]:
        emp_id = current_attendance_emp_id(request)
        admin = is_admin_mode(request)
        if emp_id:
            touch_session(request)
        sess = request.session.get(attendance_auth.SESSION_KEY) or {}
        return {
            "authenticated": bool(emp_id),
            "admin_mode": admin,
            "emp_id": emp_id,
            "password_reset_required": bool(sess.get("password_reset_required")),
        }

    return router
