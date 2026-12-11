document.addEventListener("DOMContentLoaded", () => {
  const request = IRMS._core && IRMS._core.request;
  const esc = IRMS.escapeHtml;
  const currentUserIdInput = document.getElementById("current-user-id");
  const currentUserId = Number(currentUserIdInput?.value || 0);

  // 담당자(사람) 명단 refs
  const addWorkerForm = document.getElementById("add-worker-form");
  const addWorkerName = document.getElementById("add-worker-name");
  const addWorkerSubmit = document.getElementById("add-worker-submit");
  const workersBody = document.getElementById("workers-body");
  const workersRefresh = document.getElementById("workers-refresh");

  // 내 비밀번호 변경 refs
  const changePwForm = document.getElementById("change-pw-form");
  const cpwCurrent = document.getElementById("cpw-current");
  const cpwNew = document.getElementById("cpw-new");
  const cpwSubmit = document.getElementById("cpw-submit");
  const summaryTotal = document.getElementById("summary-total");
  const summaryManagers = document.getElementById("summary-managers");

  // 감사 로그 refs
  const auditRefreshBtn = document.getElementById("audit-refresh");
  const auditActionFilter = document.getElementById("audit-action-filter");
  const auditLimitFilter = document.getElementById("audit-limit-filter");
  const auditLogList = document.getElementById("audit-log-list");

  // 감사로그 이벤트 사전 — 한글 라벨과 필터 목록의 유일한 출처.
  // 예전엔 라벨 맵(JS)과 필터 목록(HTML)이 따로 있어서 둘 다 낡았다: 서버가 남기는
  // 49종 중 26종이 라벨 없이 영문 코드로 찍혔고, 하필 수기 승인·증량 거절·계정
  // 삭제처럼 책임자가 정작 찾아보는 이벤트들이 거기 있었다. 필터는 이 표에서 만든다.
  const AUDIT_GROUPS = [
    ["인증", [
      ["management_login", "책임자 로그인"],
      ["blend_worker_login", "작업자 로그인"],
      ["logout", "로그아웃"],
      ["login_failed", "로그인 실패"],
      ["attendance_login_failed", "근태 로그인 실패"],
      ["password_changed", "비밀번호 변경(본인)"],
      ["worker_manager_password_changed", "책임자 비번 변경(본인)"],
    ]],
    ["담당자·권한", [
      ["worker_register", "담당자 등록"],
      ["worker_reactivated", "담당자 재활성화"],
      ["worker_update", "담당자 수정"],
      ["worker_deleted", "담당자 삭제"],
      ["worker_manager_granted", "책임자 지정"],
      ["worker_manager_revoked", "책임자 해제"],
      ["worker_manager_password_reset", "책임자 비번 초기화"],
      ["user_created", "로그인 계정 생성"],
      ["user_updated", "로그인 계정 수정"],
      ["user_deleted", "로그인 계정 삭제"],
      ["user_password_reset", "로그인 계정 비번 초기화"],
      ["admin_deactivate_others", "admin 외 계정 일괄 비활성화"],
      ["attendance_password_reset", "근태 비번 초기화"],
      ["attendance_password_set_after_reset", "근태 비번 설정(임시 비번 이후)"],
      ["attendance_lockout_cleared", "근태 잠금 해제"],
    ]],
    ["배합 기록", [
      ["blend_record_create", "배합 기록 생성"],
      ["blend_record_continuous_create", "배합 기록 생성(다중 계량)"],
      ["blend_record_bulk_create", "배합 일괄 생성"],
      ["blend_record_update", "배합 기록 수정"],
      ["blend_record_cancel", "배합 기록 취소"],
      ["blend_record_restore", "배합 기록 취소 해제"],
      ["blend_record_deleted", "배합 기록 삭제"],
      ["blend_rescale_acked", "증량 확인 처리"],
      ["blend_manual_absence_acked", "수기 입력 확인 처리"],
      ["dhr_exported", "배합일지 출력"],
      ["product_lot_dedup", "제품 LOT 중복 정리"],
      ["blend_record_purged", "배합 기록 자동 정리(취소 경과)"],
    ]],
    ["승인·예외", [
      ["blend_manual_entry_approved", "수기 입력 승인"],
      ["blend_test_no_weighing", "시험 배합 계량 없이 기록"],
      ["blend_manual_absence_saved", "수기 입력(책임자 부재)"],
      ["blend_rescale_saved", "증량 배합 저장"],
      ["blend_discard_saved", "계량 중 자재 폐기"],
      ["blend_reactor_version_kept", "계량한 판으로 저장(반응기 지정 변경)"],
      ["blend_batch_discarded", "배치 폐기"],
      ["blend_rescale_approve_denied", "증량 승인 거절"],
      // 총량 통제(2026-08-04) — 둘 다 저장을 막지 않고 기록만 남기는 사후 점검 신호.
      ["blend_total_oversize", "1회 배합 상한 초과 저장"],
      ["blend_total_bypass_suspect", "증량 승인 우회 의심"],
    ]],
    ["레시피", [
      ["recipes_imported", "레시피 등록"],
      ["recipe_status_updated", "레시피 상태"],
      ["recipe_deleted", "레시피 삭제"],
      ["recipe_dhr_set", "DHR 전용 지정"],
      ["recipe_anchor_set", "기준 자재 지정"],
      ["recipe_tolerance_set", "허용 편차 지정"],
      ["recipe_version_name_set", "버전 이름 지정"],
      ["recipe_current_set", "현재판 지정"],
      ["recipe_reactor_assigned", "반응기별 판 지정"],
      ["recipe_loss_comp_set", "투입 로스 보정 지정"],
      ["recipe_category_set", "레시피 분류 지정"],
      ["recipe_stage1_set", "1차 레시피 연결"],
      ["recipe_chain_linked", "개정 계보 소급 연결"],
      ["recipe_use_reactor_set", "반응기 사용 지정"],
      ["recipe_is_derived_set", "파생 레시피 지정"],
      ["material_code_set", "품목코드 지정"],
      ["material_code_cleared", "품목코드 해제"],
      ["material_created", "자재 등록"],
      ["material_deleted", "자재 삭제"],
      ["erp_new_code_ignored", "ERP 새 품목 무시"],
      ["erp_new_code_unignored", "ERP 새 품목 되돌리기"],
      ["recipe_product_code_set", "반제품 코드 지정"],
      ["material_loss_comp_set", "품목 로스 보정 지정"],
      ["recipes_exported", "레시피 전체 내보내기"],
    ]],
    ["점도", [
      ["viscosity_reading_add", "점도 등록"],
      ["viscosity_reading_delete", "점도 삭제"],
      ["viscosity_reading_corrected", "점도값 정정"],
      ["viscosity_reading_excluded", "점도 통계 제외"],
      ["viscosity_reading_restored", "점도 제외 해제"],
      ["viscosity_reading_reviewed", "점도 이상 확인 처리"],
      ["viscosity_reading_review_cleared", "점도 이상 확인 취소"],
      ["viscosity_skip_recorded", "점도 측정 불가 기록"],
      ["viscosity_skip_removed", "점도 측정 불가 취소"],
      ["viscosity_product_create", "점도 품목 추가"],
      ["viscosity_product_update", "점도 품목 수정"],
      ["viscosity_product_rename", "점도 품목 코드 변경"],
      ["blend_viscosity_link", "점도 등록(배합 연계)"],
      ["viscosity_exported_all", "점도 전체 내보내기"],
      // 시험 배합 LOT 점도(2026-09-18) — 정식 표본과 따로 남는다(점도 화면 '시험' 탭).
      ["test_viscosity_add", "시험 점도 등록"],
      ["test_viscosity_corrected", "시험 점도값 정정"],
      ["test_viscosity_delete", "시험 점도 삭제"],
      ["test_viscosity_migrated", "시험 점도 이관"],
    ]],
    ["자재 LOT", [
      ["material_lot_added", "수동 LOT 추가"],
      ["material_lot_deleted", "수동 LOT 삭제"],
    ]],
    ["설정·백업", [
      ["attendance_viewed_by_admin", "근태 조회"],
      ["attendance_approvals_collected", "근태허가원 수집"],
      ["setting_scale_only_set", "저울 전용 입력 설정"],
      ["setting_viscosity_reminder_since_set", "점도 알림 정리 기준일 갱신"],
      ["setting_scale_since_set", "저울 도입일 설정"],
      ["setting_blend_window_override_set", "배합 창 예외 코드 변경"],
      ["setting_assistant_set", "AI 도우미 설정 변경"],
      ["signature_config_updated", "서명 설정 변경"],
      ["signature_sample_added", "서명 이미지 등록"],
      ["signature_sample_deleted", "서명 이미지 삭제"],
      ["sheets_config_updated", "시트 백업 설정"],
      ["sheets_backup_run", "시트 백업 실행"],
    ]],
  ];

  const AUDIT_LABELS = {};
  AUDIT_GROUPS.forEach(([, items]) => items.forEach(([k, v]) => { AUDIT_LABELS[k] = v; }));

  function actionLabel(action) {
    return AUDIT_LABELS[action] || action;
  }

  function buildAuditFilterOptions() {
    if (!auditActionFilter) return;
    const keep = auditActionFilter.value;
    auditActionFilter.innerHTML = '<option value="">전체</option>';
    AUDIT_GROUPS.forEach(([groupName, items]) => {
      const group = document.createElement("optgroup");
      group.label = groupName;
      items.forEach(([value, label]) => {
        const opt = document.createElement("option");
        opt.value = value;
        opt.textContent = label;
        group.appendChild(opt);
      });
      auditActionFilter.appendChild(group);
    });
    auditActionFilter.value = keep;
  }

  function formatCreatedAt(value) {
    return IRMS.formatDateTime(value);
  }

  // ── 담당자 명단 ──────────────────────────────────────────────
  function renderSummary(items) {
    if (summaryTotal) summaryTotal.textContent = String(items.length);
    // 활성 책임자만 센다 — 서버의 "마지막 책임자" 가드가 활성 기준이라, 비활성까지 세면
    // 화면엔 3명인데 해제가 막히는 어긋남이 생긴다(2026-08-08 감사).
    if (summaryManagers) {
      summaryManagers.textContent = String(
        items.filter((w) => w.is_manager && w.is_active).length,
      );
    }
  }

  function renderWorkerRow(worker) {
    const isSelf = worker.id === currentUserId;
    // 권한·상태는 '값'이므로 칩으로 읽히게 두고, 누르는 것은 전부 [관리] 한 칸에 모은다
    // (2026-09-08: 종전엔 상태 열에 버튼만 있어 지금 상태를 읽을 수 없었다).
    const roleChip = worker.is_manager
      ? '<span class="status-chip status-completed">책임자</span>'
      : '<span class="status-chip chip-neutral">담당자</span>';
    const stateChip = worker.is_active
      ? '<span class="status-chip chip-neutral">활성</span>'
      : '<span class="status-chip status-canceled">비활성</span>';
    // 비밀번호 칸은 [책임자 지정]·[비밀번호 변경]을 눌렀을 때만 편다 — 종전엔 책임자
    // 행마다 상시 노출돼(8명이면 8칸) 이 화면의 주 용도가 '비밀번호 설정'처럼 보였다.
    const grantFields = worker.is_manager
      ? `
        <div class="grant-fields" hidden>
          <input type="password" class="input row-password mono" data-field="new-password" maxlength="100"
            placeholder="새 비밀번호(8자 이상)" />
          <div class="button-row">
            <button type="button" class="btn accent btn-sm" data-action="reset-password">저장</button>
            <button type="button" class="btn btn-sm" data-action="grant-cancel">취소</button>
          </div>
        </div>`
      : `
        <div class="grant-fields" hidden>
          <input type="password" class="input row-password mono" data-field="new-password" maxlength="100"
            placeholder="비밀번호 설정(8자 이상)" />
          <div class="button-row">
            <button type="button" class="btn accent btn-sm" data-action="grant">지정</button>
            <button type="button" class="btn btn-sm" data-action="grant-cancel">취소</button>
          </div>
        </div>`;
    // 삭제는 '정리 모드'에서만 — 되돌릴 수 없는 버튼이 모든 행에 상시 떠 있으면
    // 실수 클릭 거리 안에 있다(레시피 관리 품목코드 탭과 같은 방식).
    const manageCell = `
      <div class="password-stack">
        <div class="button-row">
          ${worker.is_manager
            ? '<button type="button" class="btn btn-sm" data-action="grant-open">비밀번호 변경</button>'
            : '<button type="button" class="btn btn-sm" data-action="grant-open">책임자 지정</button>'}
          ${worker.is_manager && !isSelf
            ? '<button type="button" class="btn btn-sm danger" data-action="revoke">책임자 해제</button>' : ""}
          ${worker.is_active
            ? '<button type="button" class="btn btn-sm" data-action="deactivate">비활성화</button>'
            : '<button type="button" class="btn btn-sm" data-action="activate">활성화</button>'}
          <button type="button" class="btn btn-sm danger worker-delete-btn" data-action="delete" hidden>삭제</button>
        </div>
        ${grantFields}
      </div>`;
    // 파트(약품/합성/잉크/용수) — 변경 즉시 저장. 빈 값 = 미지정(해제).
    // 작업자 로그인 화면의 파트 필터가 이 값으로 명단을 거른다.
    const PARTS = ["약품", "합성", "잉크", "용수"];
    const partCell = `
      <td><select class="input worker-part-select">
        <option value=""${!worker.category ? " selected" : ""}>미지정</option>
        ${PARTS.map((p) => `<option value="${p}"${worker.category === p ? " selected" : ""}>${p}</option>`).join("")}
      </select></td>`;
    return `
      <tr data-worker-id="${worker.id}" data-name="${esc(worker.name)}">
        <td>
          <span class="user-name">
            ${esc(worker.name)}
            ${isSelf ? '<span class="inline-chip current">본인</span>' : ""}
          </span>
        </td>
        ${partCell}
        <td>${roleChip}</td>
        <td>${stateChip}</td>
        <td>${manageCell}</td>
      </tr>`;
  }

  function renderWorkers(items) {
    if (!items.length) {
      workersBody.innerHTML =
        '<tr><td colspan="5"><div class="empty-state-block">등록된 담당자가 없습니다.</div></td></tr>';
      return;
    }
    workersBody.innerHTML = items.map(renderWorkerRow).join("");
    // 다시 그린 뒤에도 정리 모드 상태를 유지한다(삭제 버튼 노출 여부).
    if (typeof applyCleanupMode === "function") applyCleanupMode();
  }

  async function loadWorkers() {
    try {
      if (workersRefresh) workersRefresh.disabled = true;
      const data = await request("/workers/all");
      const items = data.items || [];
      renderSummary(items);
      renderWorkers(items);
    } catch (error) {
      IRMS.notify(`담당자 목록 조회 실패: ${error.message}`, "error");
    } finally {
      if (workersRefresh) workersRefresh.disabled = false;
    }
  }

  async function handleAddWorker(event) {
    event.preventDefault();
    const name = String(addWorkerName?.value || "").trim();
    if (!name) {
      IRMS.notify("이름을 입력하세요.", "error");
      return;
    }
    IRMS.btnLoading(addWorkerSubmit, true);
    try {
      const result = await request("/workers", { method: "POST", body: { name } });
      addWorkerForm.reset();
      IRMS.notify(result.created ? `${name} 담당자를 추가했습니다.` : `${name}은(는) 이미 명단에 있습니다.`, "success");
      await refreshDashboard();
    } catch (error) {
      IRMS.notify(`추가 실패: ${error.message}`, "error");
    } finally {
      IRMS.btnLoading(addWorkerSubmit, false);
    }
  }

  async function handleChangePassword(event) {
    event.preventDefault();
    const current = String(cpwCurrent?.value || "");
    const next = String(cpwNew?.value || "");
    if (!current) {
      IRMS.notify("현재 비밀번호를 입력하세요.", "error");
      return;
    }
    if (next.length < 8) {
      IRMS.notify("새 비밀번호는 8자 이상이어야 합니다.", "error");
      return;
    }
    IRMS.btnLoading(cpwSubmit, true);
    try {
      await request("/auth/change-password", {
        method: "POST",
        body: { current_password: current, new_password: next },
      });
      changePwForm.reset();
      IRMS.notify("비밀번호를 변경했습니다.", "success");
    } catch (error) {
      const msg = error.message === "INVALID_CURRENT_PASSWORD"
        ? "현재 비밀번호가 올바르지 않습니다."
        : error.message;
      IRMS.notify(`변경 실패: ${msg}`, "error");
    } finally {
      IRMS.btnLoading(cpwSubmit, false);
    }
  }

  const workerErrorMap = {
    WORKER_NOT_FOUND: "대상 담당자를 찾을 수 없습니다.",
    NOT_A_MANAGER: "책임자가 아닙니다.",
    CANNOT_REVOKE_SELF: "본인의 책임자 권한은 해제할 수 없습니다.",
    CANNOT_DELETE_MANAGER: "책임자는 삭제할 수 없습니다. 먼저 책임자를 해제한 뒤 삭제하세요.",
    HAS_RECORDS: "배합 기록이 있는 이름은 삭제할 수 없습니다. 비활성화해 주세요.",
  };

  async function handleWorkerAction(event) {
    const button = event.target.closest("button[data-action]");
    if (!button) return;
    const row = button.closest("tr[data-worker-id]");
    if (!row) return;
    const workerId = Number(row.dataset.workerId);
    const name = row.dataset.name || "";
    const action = button.dataset.action;
    const passwordInput = row.querySelector('[data-field="new-password"]');
    const password = String(passwordInput?.value || "");

    // 책임자 지정 — 비밀번호 칸을 펴고/접는 두 동작은 서버 호출이 없다.
    const fields = row.querySelector(".grant-fields");
    if (action === "grant-open" || action === "grant-cancel") {
      const opening = action === "grant-open";
      if (fields) fields.hidden = !opening;
      button.hidden = opening;                       // [책임자 지정] 버튼은 펼치면 감춘다
      const openBtn = row.querySelector('[data-action="grant-open"]');
      if (openBtn && !opening) openBtn.hidden = false;
      if (passwordInput) {
        passwordInput.value = "";
        if (opening) passwordInput.focus();
      }
      button.disabled = false;
      return;
    }

    button.disabled = true;
    try {
      if (action === "grant" || action === "reset-password") {
        if (password.length < 8) {
          IRMS.notify("비밀번호는 8자 이상이어야 합니다.", "error");
          return;
        }
        // 초기화만 확인창이 없어 같은 행의 해제·비활성화·삭제보다 가드가 약했다
        // (2026-08-05 전수 감사 R-7) — 누르는 즉시 기존 비밀번호가 교체되는 동작이다.
        if (action === "reset-password"
          && !window.confirm(`${name}의 책임자 비밀번호를 지금 입력한 값으로 바꿉니다. 계속할까요?`)) {
          return;
        }
        const path = action === "grant"
          ? `/workers/${workerId}/manager`
          : `/workers/${workerId}/manager/password`;
        await request(path, { method: "POST", body: { password } });
        if (passwordInput) passwordInput.value = "";
        IRMS.notify(action === "grant" ? `${name}을(를) 책임자로 지정했습니다.` : `${name}의 비밀번호를 초기화했습니다.`, "success");
      } else if (action === "revoke") {
        if (!window.confirm(`'${name}'의 책임자 권한을 해제하시겠습니까? (이름만 쓰는 담당자로 돌아갑니다)`)) return;
        await request(`/workers/${workerId}/manager`, { method: "DELETE" });
        IRMS.notify(`${name}의 책임자 권한을 해제했습니다.`, "success");
      } else if (action === "deactivate") {
        if (!window.confirm(`'${name}'을(를) 비활성화하시겠습니까?`)) return;
        await request(`/workers/${workerId}`, { method: "PATCH", body: { is_active: false } });
        IRMS.notify(`${name}을(를) 비활성화했습니다.`, "success");
      } else if (action === "activate") {
        await request(`/workers/${workerId}`, { method: "PATCH", body: { is_active: true } });
        IRMS.notify(`${name}을(를) 활성화했습니다.`, "success");
      } else if (action === "delete") {
        if (!window.confirm(`'${name}'을(를) 명단에서 완전히 삭제하시겠습니까? 되돌릴 수 없습니다.\n(사람이 그만둔 경우는 삭제 대신 "비활성화"를 권장합니다.)`)) return;
        await request(`/workers/${workerId}`, { method: "DELETE" });
        IRMS.notify(`${name}을(를) 삭제했습니다.`, "success");
      }
      await refreshDashboard();
    } catch (error) {
      IRMS.notify(`실패: ${workerErrorMap[error.message] || error.message}`, "error");
    } finally {
      button.disabled = false;
    }
  }

  // ── 감사 로그 ────────────────────────────────────────────────
  function detailsSummary(log) {
    const details = log.details || {};
    if (log.action === "recipe_status_updated") {
      return `${details.from_status || "-"} -> ${details.to_status || "-"}`;
    }
    if (log.action === "recipes_imported") {
      return `${details.created_count || 0}건 등록`;
    }
    if (log.action === "attendance_viewed_by_admin") {
      return `${details.month || "-"} 근태 조회`;
    }
    if (log.action === "management_login" || log.action === "operator_select" || log.action === "auth_login") {
      return details.entry_point || "session";
    }
    const entries = Object.entries(details);
    if (!entries.length) return "세부정보 없음";
    return entries.slice(0, 2).map(([key, value]) => `${key}: ${String(value)}`).join(" / ");
  }

  function actorSummary(log) {
    return {
      display: log.actorDisplayName || log.actorUsername || "system",
      username: log.actorUsername ? `@${log.actorUsername}` : "system",
      accessLevel: log.actorAccessLevel || "system",
    };
  }

  function usernameWithRole(actor) {
    return `${actor.username} · ${actor.accessLevel}`;
  }

  function renderAuditLogs(items) {
    if (!items.length) {
      auditLogList.innerHTML = '<div class="empty-state-block">표시할 감사 로그가 없습니다.</div>';
      return;
    }
    // 표로 본다 — 카드 한 장이 140px 이라 50건이면 7,000px 를 훑어야 했고, 감사 로그를
    // 보는 이유가 대개 "언제 누가 무엇을"의 훑기라 세로 나열은 그 일에 최악이었다.
    const rows = items
      .map((log) => {
        const actor = actorSummary(log);
        const targetLabel = log.targetLabel || `${log.targetType || "target"} ${log.targetId || "-"}`;
        const detail = detailsSummary(log);
        return `
          <tr>
            <td class="audit-c-time mono">${esc(formatCreatedAt(log.createdAt))}</td>
            <td class="audit-c-action"><span class="status-chip">${esc(actionLabel(log.action))}</span></td>
            <td class="audit-c-actor">
              <strong>${esc(actor.display)}</strong>
              <span class="audit-meta">${esc(usernameWithRole(actor))}</span>
            </td>
            <td class="audit-c-target">${esc(targetLabel)}</td>
            <td class="audit-c-detail">${detail ? esc(detail) : "<span class='audit-meta'>-</span>"}</td>
          </tr>`;
      })
      .join("");
    auditLogList.innerHTML = `
      <table class="user-table audit-table">
        <thead>
          <tr><th>시각</th><th>이벤트</th><th>수행자</th><th>대상</th><th>내용</th></tr>
        </thead>
        <tbody>${rows}</tbody>
      </table>`;
  }

  async function loadAuditLogs() {
    IRMS.btnLoading(auditRefreshBtn, true);
    try {
      const result = await IRMS.listAuditLogs({
        action: String(auditActionFilter?.value || "") || undefined,
        limit: Number(auditLimitFilter?.value || 50),
      });
      renderAuditLogs(result.items || []);
    } catch (error) {
      IRMS.notify(`감사 로그 조회 실패: ${error.message}`, "error");
    } finally {
      IRMS.btnLoading(auditRefreshBtn, false);
    }
  }

  async function refreshDashboard() {
    await Promise.all([loadWorkers(), loadAuditLogs()]);
  }

  buildAuditFilterOptions();

  // ── 탭 전환 ──────────────────────────────────────────────────
  // 성격이 다른 블록이 한 화면에 6,800px 로 쌓여 있던 것을 담당자/근태/감사/서명/설정으로
  // 나눴다(2026-08-08). 레시피 관리와 같은 규약: .mgmt-tab + .tab-panel#tab-<name>.
  const adminTabBtns = document.querySelectorAll(".admin-tabs .mgmt-tab");
  const adminTabTitles = {
    people: "담당자", attendance: "근태 계정", audit: "감사 로그",
    signature: "서명", system: "시스템 설정",
  };
  adminTabBtns.forEach((btn) => {
    btn.addEventListener("click", () => {
      adminTabBtns.forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      const panel = document.getElementById(`tab-${btn.dataset.tab}`);
      if (panel) panel.classList.add("active");
      const heading = document.querySelector(".topbar-heading");
      const name = adminTabTitles[btn.dataset.tab];
      if (heading && name) heading.textContent = `사용자 관리 · ${name}`;
      // 탭에 들어갈 때 최신화 — 근태·감사는 다른 사람이 바꿀 수 있는 목록이다.
      if (btn.dataset.tab === "attendance") loadAttendanceUsers();
      if (btn.dataset.tab === "audit") loadAuditLogs();
    });
  });

  // 정리 모드 — 켤 때만 행 삭제 버튼이 보인다.
  const cleanupToggle = document.getElementById("workers-cleanup");
  function applyCleanupMode() {
    const on = !!(cleanupToggle && cleanupToggle.checked);
    document.querySelectorAll(".worker-delete-btn").forEach((b) => { b.hidden = !on; });
  }
  cleanupToggle?.addEventListener("change", applyCleanupMode);

  // 비상 코드 보기 — 기본은 가려 두고 누를 때만 드러낸다.
  const codeInput = document.getElementById("blend-window-code-input");
  const codeReveal = document.getElementById("blend-window-code-reveal");
  codeReveal?.addEventListener("click", () => {
    if (!codeInput) return;
    const hidden = codeInput.type === "password";
    codeInput.type = hidden ? "text" : "password";
    codeReveal.textContent = hidden ? "가리기" : "보기";
  });

  // 저울 도입일 — 배합 분석의 '저울 계량률' 기준 시작점.
  const scaleSinceInput = document.getElementById("scale-since-input");
  const scaleSinceSave = document.getElementById("scale-since-save");
  if (scaleSinceInput && scaleSinceSave) {
    request("/settings/scale-since")
      .then((d) => { scaleSinceInput.value = d.since || ""; })
      .catch(() => { /* 없으면 빈 칸 · 전 구간 계산(종전 동작) */ });
    scaleSinceSave.addEventListener("click", async () => {
      IRMS.btnLoading(scaleSinceSave, true);
      try {
        const d = await request("/settings/scale-since", {
          method: "PUT",
          body: { since: scaleSinceInput.value || "" },
        });
        IRMS.notify(
          d.since
            ? `저울 도입일을 ${d.since} 로 저장했습니다. 배합 분석의 계량률이 이 날짜 이후로 계산됩니다.`
            : "저울 도입일을 해제했습니다. 전 구간으로 계산합니다.",
          "success",
        );
      } catch (e) {
        IRMS.notify(`저장 실패: ${e.message}`, "error");
      } finally {
        IRMS.btnLoading(scaleSinceSave, false);
      }
    });
  }

  addWorkerForm?.addEventListener("submit", handleAddWorker);
  changePwForm?.addEventListener("submit", handleChangePassword);
  workersRefresh?.addEventListener("click", loadWorkers);
  workersBody?.addEventListener("click", handleWorkerAction);
  // 파트 변경 즉시 저장 — PATCH /workers/{id} {category}. 빈 값("")은 미지정으로 해제.
  workersBody?.addEventListener("change", async (event) => {
    const sel = event.target.closest(".worker-part-select");
    if (!sel) return;
    const row = sel.closest("tr[data-worker-id]");
    if (!row) return;
    try {
      await request(`/workers/${row.dataset.workerId}`, {
        method: "PATCH",
        body: { category: sel.value },
      });
      IRMS.notify(
        sel.value ? `파트를 '${sel.value}'(으)로 지정했습니다.` : "파트를 미지정으로 되돌렸습니다.",
        "success",
      );
    } catch (error) {
      IRMS.notify(`파트 저장 실패: ${error.message}`, "error");
    }
  });
  auditRefreshBtn?.addEventListener("click", loadAuditLogs);
  auditActionFilter?.addEventListener("change", loadAuditLogs);
  auditLimitFilter?.addEventListener("change", loadAuditLogs);

  // Attendance users
  const attUsersBody = document.getElementById("att-users-body");
  const attUsersRefresh = document.getElementById("att-users-refresh");

  // 근태 관리 오류 코드 → 사용자용 한국어 메시지. 서버 코드를 날것으로 노출하지 않는다
  // (예: 근태 엑셀에 없는 사번을 최초 발급 시도 → 404 EMP_NOT_IN_EXCEL).
  const attErrorMap = {
    EMP_NOT_IN_EXCEL: "근태 자료(엑셀)에 없는 사번입니다. 사번을 확인하세요.",
    // 엑셀을 한 파일도 못 읽은 상태 — 종전엔 이것도 '없는 사번'으로 안내해 사번을
    // 의심하며 헛수고하게 만들었다(2026-08-08 감사).
    ATTENDANCE_SOURCE_UNAVAILABLE:
      "근태 자료(엑셀)를 읽을 수 없습니다. 사번 문제가 아닙니다. "
      + "누군가 파일을 열어두었는지(잠김) 확인한 뒤 다시 시도하세요.",
  };
  const attErrorMessage = (msg) => attErrorMap[msg] || msg;

  async function attendanceFetch(path, options) {
    const opts = options || {};
    const method = opts.method || "GET";
    const csrfMatch = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    const csrfToken = csrfMatch ? decodeURIComponent(csrfMatch[1]) : "";
    const headers = opts.body
      ? { "Content-Type": "application/json", "x-csrftoken": csrfToken }
      : undefined;
    const response = await fetch(path, {
      method,
      credentials: "same-origin",
      headers,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    if (!response.ok) {
      let detail = "";
      try {
        const payload = await response.json();
        detail = payload?.detail?.detail || payload?.detail || "";
      } catch (_) {
        detail = response.statusText;
      }
      throw new Error(String(detail));
    }
    return response.json();
  }

  // ── 임시 비밀번호 발급 결과 카드 ──────────────────────────────────────
  // 종전엔 window.prompt 로 보여줬다. 공용 PC 에서 브라우저가 prompt 를 막으면
  // 발급된 비밀번호가 통째로 사라졌고(다시 발급해야 한다), 복사도 어려웠으며,
  // 직원에게 무엇을 안내해야 하는지도 알 수 없었다. 화면 안 카드로 옮긴다.
  const attIssueResult = document.getElementById("att-issue-result");
  const attIssueWho = document.getElementById("att-issue-result-who");
  const attIssuePw = document.getElementById("att-issue-result-pw");
  const attIssueScript = document.getElementById("att-issue-result-script");
  const attIssueCopy = document.getElementById("att-issue-result-copy");
  const attIssueClose = document.getElementById("att-issue-result-close");

  // 목록에 이미 있는 사번인가 — '최초 발급'과 '남의 비밀번호 덮어쓰기'를 가른다.
  const attKnownEmpIds = new Set();

  function hideIssueResult() {
    if (!attIssueResult) return;
    attIssueResult.hidden = true;
    if (attIssuePw) attIssuePw.textContent = "";
    if (attIssueWho) attIssueWho.textContent = "";
    if (attIssueScript) attIssueScript.textContent = "";
  }

  function showIssueResult(empId, result) {
    const password = String((result && result.temporary_password) || "");
    const label = String((result && result.employee_label) || `사번 ${empId}`);
    if (!attIssueResult || !attIssuePw) {
      // 카드가 없는 화면(구 템플릿)에서도 비밀번호를 잃지 않게 최후 수단.
      window.prompt(`${label} 임시 비밀번호`, password);
      return;
    }
    if (attIssueWho) attIssueWho.textContent = label;
    attIssuePw.textContent = password;
    if (attIssueScript) {
      attIssueScript.textContent =
        `홈 › 근태 확인 → 사번 ${empId} + 임시 비밀번호 ${password} 로 로그인 → 새 비밀번호 설정`;
    }
    attIssueResult.hidden = false;
    attIssueResult.scrollIntoView({ block: "nearest" });
  }

  async function copyIssuePassword() {
    const password = String(attIssuePw?.textContent || "");
    if (!password) return;
    try {
      await navigator.clipboard.writeText(password);
      IRMS.notify("임시 비밀번호를 복사했습니다.", "success");
      return;
    } catch (_) {
      /* 아래 폴백 */
    }
    // 클립보드 API 가 막힌 브라우저(비 HTTPS 등) — 최소한 선택은 해 준다.
    try {
      const range = document.createRange();
      range.selectNodeContents(attIssuePw);
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(range);
      IRMS.notify("복사하지 못했습니다. 선택된 글자를 Ctrl+C로 복사하세요.", "error");
    } catch (_) {
      IRMS.notify("복사하지 못했습니다. 화면의 비밀번호를 직접 옮겨 적으세요.", "error");
    }
  }

  attIssueCopy?.addEventListener("click", copyIssuePassword);
  attIssueClose?.addEventListener("click", hideIssueResult);

  // 근태 표의 시각 — 저장값은 UTC(...Z)다. 종전엔 T/Z 만 지우고 그대로 찍어, 같은 화면의
  // 감사 로그(현지 시각 변환)와 9시간 어긋났다. "잠금 해제 15:12"를 보고 이미 풀렸다고
  // 판단하는데 실제로는 자정인 식(2026-08-08 감사). 감사 로그와 같은 변환기를 쓴다.
  function formatAttDate(text) {
    if (!text) return "—";
    return IRMS.formatDateTime(text);
  }

  async function loadAttendanceUsers() {
    if (!attUsersBody) return;
    attUsersBody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:#64748b">로딩 중...</td></tr>';
    try {
      const data = await attendanceFetch("/api/attendance/admin/users");
      const items = data.items || [];
      attKnownEmpIds.clear();
      items.forEach((item) => attKnownEmpIds.add(String(item.emp_id)));
      if (!items.length) {
        attUsersBody.innerHTML = '<tr><td colspan="7" style="text-align:center;color:#64748b">등록된 근태 계정이 없습니다.</td></tr>';
        return;
      }
      attUsersBody.innerHTML = "";
      items.forEach((item) => {
        const tr = document.createElement("tr");
        const resetTag = item.password_reset_required
          ? '<span style="color:#b45309;font-weight:700">초기 상태</span>'
          : '<span style="color:#166534">사용자 설정됨</span>';
        tr.innerHTML = `
          <td class="mono">${item.emp_id}</td>
          <td>${resetTag}</td>
          <td>${item.failed_attempts}</td>
          <td>${formatAttDate(item.locked_until)}</td>
          <td>${formatAttDate(item.last_login_at)}</td>
          <td>${formatAttDate(item.created_at)}</td>
          <td class="att-actions">
            ${item.locked_until
              ? `<button type="button" class="btn compact" data-unlock-emp-id="${item.emp_id}">잠금 해제</button>`
              : ""}
            <button type="button" class="btn compact danger" data-emp-id="${item.emp_id}">임시 비밀번호 발급</button>
          </td>`;
        attUsersBody.appendChild(tr);
      });
      attUsersBody.querySelectorAll("button[data-emp-id]").forEach((btn) => {
        btn.addEventListener("click", async (event) => {
          const empId = event.currentTarget.dataset.empId;
          if (!empId) return;
          // 표의 행은 전부 '이미 계정이 있는' 사람이다 — 발급하면 그 사람이 쓰던
          // 비밀번호가 사라진다. 되돌릴 수 없으니 확인을 남긴다.
          if (!window.confirm(
            `사번 ${empId}의 임시 비밀번호를 발급할까요?\n지금 쓰고 있는 비밀번호는 사라집니다.`,
          )) return;
          try {
            event.currentTarget.disabled = true;
            const result = await attendanceFetch("/api/attendance/admin/reset-password", {
              method: "POST",
              body: { emp_id: empId },
            });
            showIssueResult(empId, result);
            IRMS.notify(`사번 ${empId} 임시 비밀번호를 발급했습니다.`, "success");
            loadAttendanceUsers();
          } catch (err) {
            IRMS.notify(`초기화 실패: ${attErrorMessage(err.message)}`, "error");
            event.currentTarget.disabled = false;
          }
        });
      });
      // 잠금 해제 — 비밀번호를 그대로 두고 잠금만 푼다. 종전에는 잠긴 직원을 풀려면
      // 임시 비밀번호를 발급해 그 사람의 비밀번호를 반드시 잃어야 했다.
      attUsersBody.querySelectorAll("button[data-unlock-emp-id]").forEach((btn) => {
        btn.addEventListener("click", async (event) => {
          const empId = event.currentTarget.dataset.unlockEmpId;
          if (!empId) return;
          if (!window.confirm(
            `사번 ${empId}의 잠금을 풀까요?\n비밀번호는 그대로 두고 잠금만 해제합니다.`,
          )) return;
          try {
            event.currentTarget.disabled = true;
            await attendanceFetch("/api/attendance/admin/unlock", {
              method: "POST",
              body: { emp_id: empId },
            });
            IRMS.notify(`사번 ${empId} 잠금을 해제했습니다.`, "success");
            loadAttendanceUsers();
          } catch (err) {
            IRMS.notify(`잠금 해제 실패: ${attErrorMessage(err.message)}`, "error");
            event.currentTarget.disabled = false;
          }
        });
      });
    } catch (err) {
      attUsersBody.innerHTML = `<tr><td colspan="7" style="color:#dc2626;text-align:center">${err.message}</td></tr>`;
    }
  }

  attUsersRefresh?.addEventListener("click", loadAttendanceUsers);

  // 계정 미발급 직원 최초 발급 — 목록(발급된 계정만)에 없는 사번을 직접 입력해 발급.
  // 백엔드 POST /admin/reset-password 가 미발급 사번이면 계정을 새로 만든다
  // (근태 명단에 없는 사번은 404 EMP_NOT_IN_EXCEL — attErrorMap 으로 한국어 메시지 노출).
  const attNewEmp = document.getElementById("att-user-new-emp");
  const attIssueBtn = document.getElementById("att-user-issue-btn");
  attIssueBtn?.addEventListener("click", async () => {
    const empId = String(attNewEmp?.value || "").trim();
    if (!empId) {
      IRMS.notify("사번을 입력하세요.", "error");
      attNewEmp?.focus();
      return;
    }
    // 최초 발급(목록에 없는 사번)은 지울 것이 없으니 확인을 묻지 않는다 — 신입
    // 등록 때마다 뜨는 확인창은 읽지 않고 누르는 습관만 만든다. 반대로 이미 계정이
    // 있는 사번이면 그 사람의 비밀번호를 덮어쓰므로 반드시 확인한다.
    if (attKnownEmpIds.has(empId) && !window.confirm(
      `사번 ${empId}는 이미 근태 계정이 있습니다.\n임시 비밀번호를 발급하면 지금 쓰고 있는 비밀번호는 사라집니다. 계속할까요?`,
    )) return;
    try {
      attIssueBtn.disabled = true;
      const result = await attendanceFetch("/api/attendance/admin/reset-password", {
        method: "POST",
        body: { emp_id: empId },
      });
      showIssueResult(empId, result);
      IRMS.notify(`사번 ${empId} 임시 비밀번호를 발급했습니다.`, "success");
      if (attNewEmp) attNewEmp.value = "";
      loadAttendanceUsers();
    } catch (err) {
      IRMS.notify(`발급 실패: ${attErrorMessage(err.message)}`, "error");
    } finally {
      attIssueBtn.disabled = false;
    }
  });
  attNewEmp?.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      attIssueBtn?.click();
    }
  });
  loadAttendanceUsers();

  // ── 배합일지 서명 합성 설정 (signature_qa_tool 이식) ──
  (function initSignatureConfig() {
    const grid = document.getElementById("sig-config-grid");
    const preview = document.getElementById("sig-preview");
    const req = IRMS._core && IRMS._core.request;
    if (!grid || !req) return;
    // 라벨만 있고 설명이 없어서(2026-08-08 검토) "펜압 노이즈 0.35"를 올려야 할지
    // 내려야 할지 화면만 봐선 알 수 없었다. 값을 올렸을 때 무슨 일이 나는지 적는다.
    const LABELS = {
      gaussian_blur_sigma: ["가우시안 블러", "올릴수록 획이 뭉개져 번진 느낌"],
      pressure_noise_strength: ["펜압 노이즈", "올릴수록 획 굵기가 불규칙해짐(손 떨림)"],
      ink_alpha_factor: ["서명 진하기", "올릴수록 서명이 진해짐"],
      signature_brightness_factor: ["서명 밝기", "올릴수록 서명이 밝아짐(연해짐)"],
      final_contrast_factor: ["최종 대비", "올릴수록 진한 곳과 옅은 곳 차이가 커짐"],
      rotation_angle: ["회전 각도(°)", "서명을 무작위로 기울이는 최대 각도"],
      scale_min: ["최소 크기", "서명 크기를 무작위로 고르는 범위의 아래쪽 배율"],
      scale_max: ["최대 크기", "위쪽 배율. 최소보다 작으면 크기가 고정됨"],
      scan_noise_range: ["스캔 노이즈", "올릴수록 종이 잡티가 많아짐"],
      scan_blur_radius: ["스캔 블러", "올릴수록 스캔한 듯 흐릿해짐"],
      scan_contrast: ["스캔 대비", "올릴수록 종이 전체 대비가 세짐"],
      scan_brightness: ["스캔 밝기", "올릴수록 종이가 밝아짐"],
      scan_paper_tone: ["종이톤(여백)", "낮출수록 여백이 어둡고 누런 종이색"],
    };
    let defaults = {};

    function refreshPreview() {
      if (preview) preview.src = `/api/admin/signature-preview?t=${Date.now()}`;
    }
    function render(cfg, ranges) {
      grid.innerHTML = Object.keys(LABELS).map((k) => {
        const r = ranges[k] || [0, 10];
        const [label, hint] = LABELS[k];
        const def = defaults[k];
        const range = `${r[0]}~${r[1]}${def === undefined ? "" : ` · 기본 ${def}`}`;
        return `<div class="form-group">
          <label class="filter-label" for="sig-f-${k}">${label}</label>
          <input id="sig-f-${k}" type="number" data-key="${k}" value="${cfg[k]}" step="0.05"
            min="${r[0]}" max="${r[1]}" class="input" />
          <span class="helper-text">${esc(hint)}<br />범위 ${esc(range)}</span>
        </div>`;
      }).join("");
    }
    function collect() {
      const out = {};
      grid.querySelectorAll("input[data-key]").forEach((el) => { out[el.dataset.key] = Number(el.value); });
      return out;
    }
    async function load() {
      try {
        const data = await req("/admin/signature-config");
        defaults = data.defaults || {};
        render(data.config, data.ranges || {});
      } catch (e) { IRMS.notify(`서명 설정 로드 실패: ${e.message}`, "error"); }
    }
    document.getElementById("sig-config-save")?.addEventListener("click", async () => {
      try {
        await req("/admin/signature-config", { method: "PUT", body: collect() });
        IRMS.notify("서명 설정을 저장했습니다.", "success");
        refreshPreview();
      } catch (e) { IRMS.notify(`저장 실패: ${e.message}`, "error"); }
    });
    document.getElementById("sig-config-reset")?.addEventListener("click", async () => {
      try {
        await req("/admin/signature-config", { method: "PUT", body: defaults });
        await load();
        IRMS.notify("기본값으로 되돌렸습니다.", "success");
        refreshPreview();
      } catch (e) { IRMS.notify(`초기화 실패: ${e.message}`, "error"); }
    });
    document.getElementById("sig-preview-refresh")?.addEventListener("click", refreshPreview);
    load().then(refreshPreview);
  })();

  // ── 작업자 서명 샘플 관리 ──
  (function initSignatureSamples() {
    const req = IRMS._core && IRMS._core.request;
    const listEl = document.getElementById("sig-sample-list");
    const roleEl = document.getElementById("sig-sample-role");
    const workerEl = document.getElementById("sig-sample-worker");
    const workerWrap = document.getElementById("sig-sample-worker-wrap");
    const fileEl = document.getElementById("sig-sample-file");
    if (!req || !listEl) return;
    const ROLE_KO = { charge: "담당", review: "검토", approve: "승인" };

    function toggleWorker() { workerWrap.style.display = roleEl.value === "charge" ? "" : "none"; }
    function render(items) {
      if (!items || !items.length) { listEl.innerHTML = '<p class="panel-subtitle">샘플이 없습니다.</p>'; return; }
      listEl.innerHTML = items.map((g) => {
        const title = g.role === "charge" ? `담당 · ${g.worker}` : (ROLE_KO[g.role] || g.base);
        const files = g.files.map((f) =>
          `<span style="display:inline-flex;align-items:center;gap:3px;border:1px solid var(--line);border-radius:6px;padding:2px 6px;margin:2px;font-size:12px">${f}<button data-del="${f}" title="삭제" style="border:0;background:none;cursor:pointer;color:#dc2626;font-weight:700">×</button></span>`
        ).join("");
        return `<div style="margin-bottom:8px"><b>${title}</b> <span style="color:var(--text-secondary)">(${g.count})</span><div>${files}</div></div>`;
      }).join("");
      listEl.querySelectorAll("button[data-del]").forEach((b) => b.addEventListener("click", async () => {
        if (!confirm(`${b.dataset.del} 샘플을 삭제할까요?`)) return;
        try {
          const r = await req(`/admin/signature-samples/${encodeURIComponent(b.dataset.del)}`, { method: "DELETE" });
          render(r.items); IRMS.notify("샘플을 삭제했습니다.", "success");
        } catch (e) { IRMS.notify(`삭제 실패: ${e.message}`, "error"); }
      }));
    }
    async function load() {
      try { const r = await req("/admin/signature-samples"); render(r.items); }
      catch (e) { IRMS.notify(`샘플 로드 실패: ${e.message}`, "error"); }
    }
    roleEl.addEventListener("change", toggleWorker);
    toggleWorker();
    document.getElementById("sig-sample-upload").addEventListener("click", () => {
      const file = fileEl.files && fileEl.files[0];
      if (!file) { IRMS.notify("서명 이미지를 선택하세요.", "warn"); return; }
      if (roleEl.value === "charge" && !workerEl.value.trim()) { IRMS.notify("작업자 이름을 입력하세요.", "warn"); return; }
      const reader = new FileReader();
      reader.onload = async () => {
        try {
          const r = await req("/admin/signature-samples", {
            method: "POST",
            body: { role: roleEl.value, worker: workerEl.value.trim(), image_data: reader.result },
          });
          render(r.items); fileEl.value = "";
          IRMS.notify(`업로드: ${r.filename}`, "success");
        } catch (e) { IRMS.notify(`업로드 실패: ${e.message}`, "error"); }
      };
      reader.readAsDataURL(file);
    });
    load();
  })();

  // ── Google Sheets 백업 (선택, google_sheets_backup 이식) ──
  (function initSheetsBackup() {
    const req = IRMS._core && IRMS._core.request;
    const urlEl = document.getElementById("sheets-url");
    const credsEl = document.getElementById("sheets-creds");
    const enabledEl = document.getElementById("sheets-enabled");
    const statusEl = document.getElementById("sheets-status");
    if (!req || !urlEl) return;

    function renderStatus(s) {
      const parts = [
        s.gspread_available ? "gspread 설치됨" : "⚠ gspread 미설치 (pip install gspread google-auth)",
        s.configured ? "설정 완료" : "설정 미완료",
        s.enabled ? "활성화" : "비활성화",
      ];
      statusEl.textContent = parts.join("  ·  ");
      statusEl.style.color = s.gspread_available && s.configured && s.enabled
        ? "var(--status-success)" : "var(--text-secondary)";
    }
    async function load() {
      try {
        const s = await req("/admin/sheets-config");
        urlEl.value = s.spreadsheet_url || "";
        credsEl.value = s.credentials_file || "";
        enabledEl.checked = !!s.enabled;
        renderStatus(s);
      } catch (e) { IRMS.notify(`Sheets 설정 로드 실패: ${e.message}`, "error"); }
    }
    document.getElementById("sheets-save")?.addEventListener("click", async () => {
      try {
        const s = await req("/admin/sheets-config", {
          method: "PUT",
          body: { spreadsheet_url: urlEl.value, credentials_file: credsEl.value, enabled: enabledEl.checked },
        });
        renderStatus(s);
        IRMS.notify("Google Sheets 설정을 저장했습니다.", "success");
      } catch (e) { IRMS.notify(`저장 실패: ${e.message}`, "error"); }
    });
    document.getElementById("sheets-backup-now")?.addEventListener("click", async (ev) => {
      const btn = ev.currentTarget;
      btn.disabled = true;
      try {
        const r = await req("/admin/sheets-backup", { method: "POST", body: {} });
        IRMS.notify(r.message || (r.ok ? "백업 완료" : "백업 실패"), r.ok ? "success" : "error");
      } catch (e) { IRMS.notify(`백업 실패: ${e.message}`, "error"); }
      finally { btn.disabled = false; }
    });
    load();
  })();

  // ── 저울 전용 입력 모드 설정 카드(대시보드에서 이전, 2026-07-20) ──────
  // GET 으로 현재 상태를 표시하고, 토글 버튼으로 PUT(x-csrftoken 직접 부착).
  (function initScaleOnlyCard() {
    const card = document.getElementById("scale-only-card");
    const statusEl = document.getElementById("scale-only-status");
    const toggleBtn = document.getElementById("scale-only-toggle");
    if (!card || !statusEl || !toggleBtn) return;

    async function loadScaleOnly() {
      try {
        const res = await fetch("/api/settings/scale-only-input", { credentials: "same-origin" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const enabled = Boolean(data && data.enabled);
        statusEl.textContent = enabled ? "켜짐" : "꺼짐";
        toggleBtn.textContent = enabled ? "끄기" : "켜기";
        toggleBtn.dataset.enabled = enabled ? "1" : "0";
        toggleBtn.disabled = false;
      } catch (err) {
        statusEl.textContent = "상태 조회 실패";
        IRMS.notify(`저울 전용 입력 상태 조회 실패: ${err.message}`, "error");
      }
    }

    toggleBtn.addEventListener("click", async () => {
      const next = toggleBtn.dataset.enabled !== "1";
      toggleBtn.disabled = true;
      try {
        const headers = { "Content-Type": "application/json" };
        const token = IRMS._core && IRMS._core.getCsrfToken ? IRMS._core.getCsrfToken() : "";
        if (token) headers["x-csrftoken"] = token;
        const res = await fetch("/api/settings/scale-only-input", {
          method: "PUT",
          credentials: "same-origin",
          headers,
          body: JSON.stringify({ enabled: next }),
        });
        if (!res.ok) {
          let msg = `HTTP ${res.status}`;
          try {
            const p = await res.json();
            if (p && p.detail) msg = typeof p.detail === "object" ? (p.detail.message || msg) : String(p.detail);
          } catch (_e) { /* noop */ }
          throw new Error(msg);
        }
        const data = await res.json();
        const enabled = Boolean(data && data.enabled);
        statusEl.textContent = enabled ? "켜짐" : "꺼짐";
        toggleBtn.textContent = enabled ? "끄기" : "켜기";
        toggleBtn.dataset.enabled = enabled ? "1" : "0";
        IRMS.notify(enabled ? "저울 전용 입력 모드를 켰습니다." : "저울 전용 입력 모드를 껐습니다.", "success");
      } catch (err) {
        IRMS.notify(`저울 전용 입력 변경 실패: ${err.message}`, "error");
      } finally {
        toggleBtn.disabled = false;
      }
    });

    loadScaleOnly();
  })();

  // ── 배합 창 예외 코드 설정 카드 ──────────────────────────────────
  // GET 으로 현재 코드를 표시하고, 저장 버튼으로 PUT(x-csrftoken 직접 부착). 책임자 전용.
  (function initBlendWindowCodeCard() {
    const card = document.getElementById("blend-window-code-card");
    const input = document.getElementById("blend-window-code-input");
    const saveBtn = document.getElementById("blend-window-code-save");
    if (!card || !input || !saveBtn) return;

    async function loadCode() {
      try {
        const res = await fetch("/api/settings/blend-window-override", { credentials: "same-origin" });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        input.value = (data && data.code) || "";
        saveBtn.disabled = false;
      } catch (err) {
        IRMS.notify(`배합 창 예외 코드 조회 실패: ${err.message}`, "error");
      }
    }

    saveBtn.addEventListener("click", async () => {
      const code = String(input.value || "").trim();
      if (code.length < 4 || code.length > 32) {
        IRMS.notify("코드는 4자 이상 32자 이하여야 합니다.", "error");
        return;
      }
      saveBtn.disabled = true;
      try {
        const headers = { "Content-Type": "application/json" };
        const token = IRMS._core && IRMS._core.getCsrfToken ? IRMS._core.getCsrfToken() : "";
        if (token) headers["x-csrftoken"] = token;
        const res = await fetch("/api/settings/blend-window-override", {
          method: "PUT",
          credentials: "same-origin",
          headers,
          body: JSON.stringify({ code }),
        });
        if (!res.ok) {
          let msg = `HTTP ${res.status}`;
          try {
            const p = await res.json();
            if (p && p.detail) msg = typeof p.detail === "object" ? (p.detail.message || msg) : String(p.detail);
          } catch (_e) { /* noop */ }
          throw new Error(msg);
        }
        IRMS.notify("배합 창 예외 코드를 변경했습니다.", "success");
      } catch (err) {
        IRMS.notify(`배합 창 예외 코드 변경 실패: ${err.message}`, "error");
      } finally {
        saveBtn.disabled = false;
      }
    });

    loadCode();
  })();

  // ── AI 도우미 설정 ────────────────────────────────────────────
  // 전 화면에 뜨는 질문 창의 켬/끔·모델·API 키. 키는 GET 으로 마스킹된 값만
  // 내려오므로 화면은 그것을 placeholder 로만 보여준다. 빈 칸으로 저장하면
  // 서버가 기존 키를 유지하고, [삭제]가 빈 문자열을 보내 지운다.
  (function initAiAssistantSettings() {
    const card = document.getElementById("ai-assistant-card");
    if (!card) return;

    const enabledEl = document.getElementById("ai-enabled");
    const modelEl = document.getElementById("ai-model");
    const saveBtn = document.getElementById("ai-save");
    const checkBtn = document.getElementById("ai-check");
    const checkResult = document.getElementById("ai-check-result");

    const KEYS = [
      { id: "gemini", field: "gemini_api_key", maskField: "gemini_key_masked", setField: "gemini_set", sourceField: "gemini_source", label: "Gemini" },
      { id: "groq", field: "groq_api_key", maskField: "groq_key_masked", setField: "groq_set", sourceField: "groq_source", label: "Groq" },
    ];

    function sourceLabel(source, isSet) {
      const text = String(source || "").toLowerCase();
      if (text.indexOf("env") !== -1) return { label: "환경변수", tone: "status-in_progress" };
      if (isSet || text === "db" || text === "settings" || text === "saved") {
        return { label: "저장됨", tone: "status-completed" };
      }
      return { label: "없음", tone: "status-pending" };
    }

    function applySettings(data) {
      if (enabledEl) enabledEl.checked = !!data.enabled;
      if (modelEl) {
        // 선택지는 서버 목록으로 다시 그린다. 저장된 값이 목록에 없으면 그 값도 넣어 둔다.
        const choices = Array.isArray(data.model_choices) ? data.model_choices.slice() : [];
        if (data.model && !choices.includes(data.model)) choices.push(data.model);
        modelEl.innerHTML = choices
          .map((name) => `<option value="${esc(name)}">${esc(name)}</option>`)
          .join("");
        if (data.model) modelEl.value = data.model;
      }
      const quotaEl = document.getElementById("ai-quota-note");
      if (quotaEl) {
        // Gemini 는 429 를 맞아야, Groq 는 성공 응답 헤더로 한도를 알려 준다. 알아낸 것만 적는다.
        const seen = data.quotas && typeof data.quotas === "object" ? data.quotas : {};
        const KIND = { minute: "분당", day: "하루" };
        const lines = Object.keys(seen)
          .map((name) => {
            const q = seen[name] || {};
            if (!q.value) return "";
            return `${name} ${KIND[q.kind] || ""} ${q.value}회`;
          })
          .filter(Boolean);
        quotaEl.textContent = lines.length ? `확인한 무료 한도 · ${lines.join(" · ")}` : "";
        quotaEl.hidden = !lines.length;
      }
      KEYS.forEach((key) => {
        const input = document.getElementById(`ai-${key.id}-key`);
        const chip = document.getElementById(`ai-${key.id}-source`);
        const isSet = !!data[key.setField];
        const masked = data[key.maskField] || "";
        if (input) {
          input.value = "";
          input.placeholder = masked || (isSet ? "저장됨" : "없음");
        }
        if (chip) {
          const info = sourceLabel(data[key.sourceField], isSet);
          chip.className = `status-chip ${info.tone} ai-key-source`;
          chip.textContent = info.label;
        }
      });
    }

    async function loadSettings() {
      try {
        applySettings(await request("/assistant/settings"));
      } catch (_error) {
        // 백엔드가 아직 없거나 권한이 없으면 기본값 그대로 둔다.
      }
    }

    KEYS.forEach((key) => {
      const input = document.getElementById(`ai-${key.id}-key`);
      const reveal = document.getElementById(`ai-${key.id}-reveal`);
      const clear = document.getElementById(`ai-${key.id}-clear`);
      reveal?.addEventListener("click", () => {
        if (!input) return;
        const hidden = input.type === "password";
        input.type = hidden ? "text" : "password";
        reveal.textContent = hidden ? "가리기" : "보기";
      });
      clear?.addEventListener("click", async () => {
        if (!window.confirm(`${key.label} 키를 지울까요?`)) return;
        IRMS.btnLoading(clear, true);
        try {
          const body = {};
          body[key.field] = "";
          applySettings(await request("/assistant/settings", { method: "PUT", body }));
          IRMS.notify(`${key.label} 키를 지웠습니다.`, "success");
        } catch (error) {
          IRMS.notify(`삭제 실패: ${error.message}`, "error");
        } finally {
          IRMS.btnLoading(clear, false);
        }
      });
    });

    saveBtn?.addEventListener("click", async () => {
      const body = {
        enabled: !!(enabledEl && enabledEl.checked),
        model: modelEl ? modelEl.value : undefined,
      };
      KEYS.forEach((key) => {
        const input = document.getElementById(`ai-${key.id}-key`);
        const value = input ? input.value.trim() : "";
        if (value) body[key.field] = value;
      });
      IRMS.btnLoading(saveBtn, true);
      try {
        applySettings(await request("/assistant/settings", { method: "PUT", body }));
        IRMS.notify("AI 도우미 설정을 저장했습니다.", "success");
      } catch (error) {
        IRMS.notify(`저장 실패: ${error.message}`, "error");
      } finally {
        IRMS.btnLoading(saveBtn, false);
      }
    });

    checkBtn?.addEventListener("click", async () => {
      IRMS.btnLoading(checkBtn, true);
      try {
        const data = await request("/assistant/status");
        const label = [data.provider, data.model].filter(Boolean).join(" · ");
        if (checkResult) {
          checkResult.hidden = false;
          checkResult.className = data.enabled ? "status-chip status-completed" : "status-chip status-canceled";
          checkResult.textContent = data.enabled ? (label || "연결됨") : "꺼짐";
        }
      } catch (error) {
        if (checkResult) {
          checkResult.hidden = false;
          checkResult.className = "status-chip status-canceled";
          checkResult.textContent = "꺼짐";
        }
        IRMS.notify(`연결 확인 실패: ${error.message}`, "error");
      } finally {
        IRMS.btnLoading(checkBtn, false);
      }
    });

    loadSettings();
  })();

  refreshDashboard();
});
