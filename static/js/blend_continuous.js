/**
 * blend_continuous.js — 다중 계량(연속 배합) 컨트롤러.
 *
 * 한 레시피로 N개 로트를 "자재 열 우선"으로 연속 계량한다: 같은 재료를 로트1·2·3
 * 가로로 연달아 계량하고(통 바꾸는 횟수 최소화), 다음 재료로 넘어간다. 저장은
 * 로트별로 쪼개 배합 기록 N건으로 남긴다(POST /blend/records/continuous).
 *
 * 총 배합량·자재 LOT·서명·반응기·비고는 전 로트 공통. 실제량만 (재료×로트) 셀별.
 * 기준 자재(먼저 계량) 레시피는 로트마다 총량이 달라지므로 이 화면에서 지원하지 않는다
 * (단건 배합 화면에서 진행).
 *
 * 순수 헬퍼는 blend_lib.js(window.IRMS.blendLib) 재사용. CSRF·인증은 IRMS._core.request.
 */
(function () {
  "use strict";

  const IRMS = window.IRMS || {};
  const request = IRMS._core && IRMS._core.request;
  const notify = IRMS.notify || function (m) { console.log(m); };

  // 임시저장 슬롯 저장소(최대 3칸) + 레시피 변경 정합성 헬퍼 — blend_drafts.js.
  const blendDrafts = IRMS.blendDrafts;

  const {
    esc, TOLERANCE_G, fmt, toleranceDecimals, todayISO, nowTime,
    computeTheoryAmount, findAnchorIndex, theoryFromWeights,
    baseTotalValues, baseTotalLinksHtml,
    rescalePlan, rescaleBarsHtml, exceedsBatchLimit,
    appliedRescaleRowHtml,
    createIdleLogout,
    pickScaleRow, isAddModeRow, resolveAddPortion, varianceVerdict,
    selectScaleEvents,
  } = window.IRMS.blendLib;

  const $ = (id) => document.getElementById(id);

  // LOT 검사 모달(공용 컴포넌트) — 배합·다중 계량이 공유. cont- 접두어로 기존 id 유지.
  const lotModal = window.IRMS.blendLotModal.create({
    prefix: "cont-",
    esc,
    notify,
    csrfToken,
  });

  // LOT 등록 여부 조회 캐시(공용) — 부정 결과에만 TTL. 예전 state.lotChecked 는 만료가
  // 없어, 1차 배합을 저장하고 돌아와도 같은 LOT 이 새로고침 전까지 계속 막혔다(B-1).
  const lotCheckCache = window.IRMS.blendLotModal.createCache({});

  const MIN_LOTS = 1;
  const MAX_LOTS = 12;

  const state = {
    recipes: [],
    current: null,        // /blend/recipes/{id} 응답
    // 이 창이 쓰고 있는 임시저장 슬롯 id(최대 3칸 중 하나). 같은 레시피로 이어서 작업하는
    // 동안은 이 슬롯만 갱신한다. 저장 완료·복구 실패 시 null 로 되돌린다.
    draftSlotId: null,
    weighingStartedAt: null,  // 계량 시작 시각(ISO) · 초안 왕복 · 저장에 실린다
    materials: [],        // [{material_id, material_code, material_name, ratio, is_anchor, value_weight}]
    theory: [],           // theory[i] · 전 로트 공통 이론량(총량×ratio)
    // cells[i][j] = { actual:"", manual:false, lot:"" }
    // 자재 LOT 은 이제 (자재 × 로트)마다 개별(cell.lot) — 로트별로 다른 원료 봉지를 쓴 실제를
    // 그대로 기록해 추적성을 확보한다. (구: 재료별 전 로트 공통 sharedLot[i] — 제거.)
    cells: [],
    lotCount: 2,
    total: 0,
    toleranceG: TOLERANCE_G,
    anchorBlocked: false,
    workers: [],
    sessionWorker: "",
    scaleReady: false,
    workerPad: null,
    // 초과 계량 증량(로트별). lotRescale[j] = null(미사용) 또는 증량 후 그 로트의 총량.
    // lotRescale 이 전부 null 이면 기존 동작(state.total 만 사용)과 완전 동일.
    lotRescale: [],
    // 로트별 증량 적용 plan 스냅샷(요약줄 표시용). lotRescalePlan[j] = plan 또는 null.
    lotRescalePlan: [],
    // 로트별 증량 승인 이벤트(저장 payload lot_rescale_events 로 전송). lotRescaleEvents[j] =
    // [{before_total, after_total, approval_id, approver} | {before_total, after_total, absence_reason}].
    // 증량 1회당 1건. 같은 로트에 2건이면 3회째 제안은 차단(단건 blend.js state.rescaleEvents 의 로트별 버전).
    lotRescaleEvents: [],
    // 추가분 입력 모드에 들어간 셀(저울 PRINT 를 추가분으로 합산하기 위한 플래그).
    addModeCell: null,     // {i,j} 또는 null
    // 작업자가 ⚖ 버튼으로 직접 지정한 저울 PRINT 대상 셀(수동 오버라이드). null 이면 미지정.
    // activeScaleCell 우선순위: (1)추가모드 (2)이 값 (3)포커스 셀 (4)첫 빈 셀. 지정 후 그
    // 셀이 허용 편차 내로 완료·레시피 변경·로트 수 변경 시 해제(sticky, blend.js scaleTargetIdx 의 셀 버전).
    scaleTargetCell: null, // {i,j} 또는 null
    // 증량(rescale) 후 추가 대기 셀 — blend.js state.addPending 의 셀(i:j) 버전.
    // 대기 중인 셀은 편차 경고·음수 표시 대신 '추가 +X' 배지만 보인다.
    addPendingCells: {},   // {"i:j": addNeeded}
    // 보류 중인 로트별 증량 제안({j, plan}) — discard 모달 '그래도 증량' 시 재사용.
    pendingContRescale: null,
    // 저울 전용 입력 모드(운영 대시보드 토글). true 면 실제량·증량 인라인 입력이
    // readonly 가 되고 저울 PRINT 로만 입력된다. false(기본)면 동작 변화 없음.
    scaleOnlyInput: false,
    // 저울 전용 모드 수기 입력 승인 — 책임자 승인 시 {approver}. 이 배합에 한해 실제량
    // 손입력을 허용(잠금 해제)한다. 레시피 변경 시 null 로 되돌려 재잠금(저장은 화면 이동).
    manualApproved: null,
    // 반제품 원료 LOT 자동 제안: 레시피 자재명 → 최근 product_lot 목록(자재별 1회 조회).
    // 자재 LOT 은 셀별이지만 제안 목록은 자재 단위라 (자재 × 로트) 모든 셀이 공유한다.
    lotSuggest: {},
    // (LOT 등록 여부 캐시는 모듈 상단 lotCheckCache 로 옮겼다 — 부정 결과 TTL 필요.
    //  예전 state.lotChecked 는 만료가 없어, 1차 배합을 저장하고 돌아와도 같은 LOT 이
    //  새로고침 전까지 계속 막혔다.)
    // 앞 단계 기록에 없는 LOT '확인하고 진행' — (자재명::LOT) → 사유(빈 값 가능).
    lotOverrides: {},
    // 계량 완료 저장 확인 창('계량이 끝났습니다') 자동 제안을 작업자가 '다시 보기'로
    // 닫았다. 이 화면에서는 다시 자동으로 뜨지 않는다(수동 저장 버튼은 언제나 연다).
    // 레시피 변경·초안 복구 시 false 로 되돌린다(blend.js saveOfferDismissed 와 동일).
    saveOfferDismissed: false,
  };

  // ── 저울 에이전트(현장 PC 127.0.0.1:8787) — 배합 화면과 동일 연동 ──
  const SCALE_URL = "http://127.0.0.1:8787";

  // 이 페이지에서 에이전트가 한 번이라도 응답했는가. 응답한 적이 있는 PC 는 끊기면 3초마다
  // 다시 찾고(종전 30초 — 그동안 PRINT 가 조용히 버려졌다), 저울 없는 PC 는 30초마다만 본다.
  let scaleAgentSeen = false;

  function setScaleReady(ready) {
    state.scaleReady = Boolean(ready);
    updateScaleOnlyBanner();
    updateScaleTargetIndicator();  // 저울 연결 상태 변화 → ⚖ 버튼·대상 표시 토글
  }

  async function detectScale() {
    let ready = false;
    try {
      const res = await fetch(`${SCALE_URL}/health`, { signal: AbortSignal.timeout(1200) });
      const data = await res.json();
      scaleAgentSeen = true;
      ready = Boolean(data && data.ok);
    } catch (_e) {
      ready = false;
    }
    setScaleReady(ready);
  }

  let scaleDetectTimer = null;
  function scheduleScaleDetect(ms) {
    clearTimeout(scaleDetectTimer);
    scaleDetectTimer = setTimeout(scaleDetectLoop, ms);
  }

  function scaleDetectLoop() {
    detectScale().finally(() => {
      scheduleScaleDetect(state.scaleReady ? 30000 : (scaleAgentSeen ? 3000 : 10000));
    });
  }

  // 이벤트 폴링이 끊김을 먼저 알아챘을 때 — 30초 뒤로 잡혀 있던 확인을 3초 뒤로 당긴다
  // (브라우저 실연 2026-12-08: 당기지 않으면 다시 붙어도 최대 30초 동안 '연결 안 됨'이었다).
  function markScaleLost() {
    scaleAgentSeen = true;
    setScaleReady(false);
    scheduleScaleDetect(3000);
  }

  // ── 저울 전용 입력 모드(scale-only-input) ───────────────────────
  // 페이지 로드 시 GET 으로 현재 상태를 가져온다(실패 시 false 폴백 — 화면이 죽으면 안 됨).
  // enabled=true 면 실제량 입력칸(.cont-actual)과 증량 추가분 인라인 입력(.cont-add-inline)을
  // readonly 로 잠그고(title 안내), 저울 미연결 시 상시 배너를 띄운다.
  // enabled=false 면 어떤 동작 변화도 없어야 한다(readonly 미적용, 배너 숨김).
  async function loadScaleOnlyInput() {
    try {
      const res = await fetch("/api/settings/scale-only-input", { credentials: "same-origin" });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      state.scaleOnlyInput = Boolean(data && data.enabled);
    } catch (_e) {
      state.scaleOnlyInput = false;  // 폴백 · 화면이 죽으면 안 됨
    }
    applyScaleOnlyToCells();
    updateScaleOnlyBanner();
  }

  // 저울 전용 모드일 때 현재 DOM 의 실제량·증량 입력칸에 readonly + title 부여.
  // 새로 렌더되는 셀에도 적용되도록 renderRows 직후에도 호출한다.
  // 책임자 수기 입력 승인(state.manualApproved)이 있으면 이 배합에 한해 잠금을 해제한다.
  // 용수 분류는 수기 입력 허용 — blend.js 와 동일 정책(2026-07-23).
  function isWaterCategoryRecipe() {
    const rid = selectedRecipeId();
    if (rid == null || !Array.isArray(state.recipes)) return false;
    const rec = state.recipes.find((r) => String(r.id) === String(rid));
    return Boolean(rec && rec.category === "용수");
  }

  function applyScaleOnlyToCells() {
    if (!state.scaleOnlyInput) return;  // 모드 아니면 손대지 않음(기본 동작)
    if (isWaterCategoryRecipe()) {
      document.querySelectorAll("#cont-mat-body .cont-actual, #cont-mat-body .blend-add-inline")
        .forEach((el) => { el.readOnly = false; el.removeAttribute("title"); });
      return;
    }
    const lock = !state.manualApproved;
    const titleText = "저울 전용 모드 · 저울 PRINT로만 입력됩니다";
    document.querySelectorAll("#cont-mat-body .cont-actual").forEach((el) => {
      el.readOnly = lock;
      if (lock) el.title = titleText; else el.removeAttribute("title");
    });
    document.querySelectorAll("#cont-mat-body .blend-add-inline").forEach((el) => {
      el.readOnly = lock;
      if (lock) el.title = titleText; else el.removeAttribute("title");
    });
  }

  // (구) 상단 배너는 아래 컨트롤 줄과 중복 + 해제 방법은 작업자 대상 정보가 아니라 제거
  // (2026-07-23). 저울 미연결 상태는 컨트롤 줄 텍스트가 흡수한다.
  function updateScaleOnlyBanner() {
    const banner = document.getElementById("cont-scale-only-banner");
    if (banner) banner.hidden = true;  // 옛 템플릿 캐시 대비 항상 숨김
    updateManualEntryControl();
  }

  // 저울 전용 모드 수기 입력 승인 컨트롤 — 모드가 켜져 있을 때만 노출. 승인 전에는
  // '수기 입력 승인 요청' 버튼, 승인 후에는 승인자 안내 텍스트만(버튼 숨김).
  function updateManualEntryControl() {
    const box = $("cont-scale-only-control");
    if (!box) return;
    box.hidden = !state.scaleOnlyInput;
    if (!state.scaleOnlyInput) return;
    if (isWaterCategoryRecipe()) {
      const text = $("cont-scale-only-control-text");
      const btn = $("cont-manual-entry-request-btn");
      if (text) text.textContent = "용수 분류 · 수기 입력이 허용됩니다(저울 전용 예외).";
      if (btn) btn.hidden = true;
      box.classList.add("is-approved");
      applyScaleOnlyToCells();
      return;
    }
    const text = $("cont-scale-only-control-text");
    const btn = $("cont-manual-entry-request-btn");
    if (state.manualApproved) {
      if (text) {
        // 승인자·사유는 사용자 입력이라 이스케이프. 안내 본문은 고정 문자열.
        const escText = IRMS.escapeHtml;
        text.innerHTML = state.manualApproved.absence_reason
          ? `<b>수기 입력 진행</b> 책임자 부재(${escText(state.manualApproved.absence_reason)}). `
            + "손입력한 값은 미승인 수기로 표시되어 책임자가 사후 확인합니다."
          : `<b>수기 입력 승인됨</b> 승인자 ${escText(state.manualApproved.approver)} · 이 배합에 한함. `
            + "손입력한 값은 기록에 수기 표시로 남습니다.";
      }
      if (btn) btn.hidden = true;
      box.classList.add("is-approved");
    } else {
      // 저울 미연결 상태를 이 한 줄이 흡수 — 별도 상단 배너는 중복이라 폐기(2026-07-23).
      if (text) {
        // 누르는 사람 입장: PRINT 가 안 돼서 누른다. 저울 상태 설명은 빼고
        // 무엇을 하면 되는지 · 책임자가 없으면 · 손입력의 결과만 적는다(사용자 지적 2026-09-09).
        text.innerHTML = "<b>PRINT가 안 될 때</b> 책임자 승인을 받아 이 배합만 손으로 입력합니다. 책임자가 없으면 사유를 적고 진행할 수 있습니다. 손입력한 값은 기록에 수기 표시로 남아 나중에 책임자가 확인합니다.";
      }
      if (btn) btn.hidden = false;
      box.classList.remove("is-approved");
    }
  }

  // ── 빠른 사유 태그(채움형) ──────────────────────────────────────
  // [책임자 부재]/[야간 근무] 버튼을 누르면 사유 입력칸에 그 문구를 토글로 넣고 뺀다.
  // 자유 텍스트도 그대로 편집 가능(사유는 " · "로 이어붙인다). 증량·수기 부재 공용.
  function toggleReasonTag(inputEl, tag) {
    if (!inputEl) return;
    const parts = String(inputEl.value || "").split("·").map((s) => s.trim()).filter(Boolean);
    const at = parts.indexOf(tag);
    if (at >= 0) parts.splice(at, 1);
    else parts.push(tag);
    inputEl.value = parts.join(" · ");
    syncReasonTags(inputEl);
  }
  function syncReasonTags(inputEl) {
    if (!inputEl) return;
    const wrap = document.querySelector(`.rescale-absence-tags[data-reason-target="${inputEl.id}"]`);
    if (!wrap) return;
    const val = String(inputEl.value || "");
    wrap.querySelectorAll(".reason-tag").forEach((b) => {
      b.classList.toggle("is-on", val.includes(b.dataset.tag));
    });
  }
  function wireReasonTags() {
    document.querySelectorAll(".rescale-absence-tags .reason-tag").forEach((btn) => {
      btn.addEventListener("click", () => {
        const wrap = btn.closest(".rescale-absence-tags");
        const input = wrap && document.getElementById(wrap.dataset.reasonTarget);
        toggleReasonTag(input, btn.dataset.tag);
      });
    });
  }

  // ── 저울 전용 모드 수기 입력 승인 게이트 ───────────────────────
  // '수기 입력 승인 요청' → /api/blend/manager-verify(purpose=manual) 200 → 이 배합에 한해
  // 손입력 허용. 책임자 부재 시엔 사유(+빠른 사유 태그)만 남기고 진행하며, 그 로트는
  // manual_entry 표시 + 비고의 부재 사유로 책임자가 사후 확인한다. 레시피 변경 시 재잠금.
  function openManualApproveModal() {
    const modal = $("cont-manual-approve-modal");
    if (!modal) return;
    const nameEl = $("cont-manual-approve-name");
    const pwEl = $("cont-manual-approve-pw");
    const reasonEl = $("cont-manual-absence-reason");
    if (nameEl) nameEl.value = "";
    if (pwEl) pwEl.value = "";
    if (reasonEl) { reasonEl.value = ""; syncReasonTags(reasonEl); }
    hideManualApproveError();
    modal.hidden = false;
    if (nameEl) nameEl.focus();
  }
  function closeManualApproveModal() {
    const modal = $("cont-manual-approve-modal");
    if (modal) modal.hidden = true;
  }
  function showManualApproveError(msg) {
    const err = $("cont-manual-approve-error");
    if (err) { err.textContent = msg; err.hidden = false; }
  }
  function hideManualApproveError() {
    const err = $("cont-manual-approve-error");
    if (err) { err.hidden = true; err.textContent = ""; }
  }

  async function submitManualApproval() {
    const nameEl = $("cont-manual-approve-name");
    const pwEl = $("cont-manual-approve-pw");
    const name = nameEl ? nameEl.value.trim() : "";
    const pw = pwEl ? pwEl.value : "";
    if (!name) { showManualApproveError("책임자 이름을 입력하세요."); if (nameEl) nameEl.focus(); return; }
    if (!pw) { showManualApproveError("비밀번호를 입력하세요."); if (pwEl) pwEl.focus(); return; }
    hideManualApproveError();
    const btn = $("cont-manual-approve-submit");
    if (btn) btn.disabled = true;
    try {
      const res = await fetch("/api/blend/manager-verify", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "x-csrftoken": csrfToken() },
        body: JSON.stringify({ username: name, password: pw, purpose: "manual" }),
      });
      if (res.status === 401) { showManualApproveError("비밀번호가 올바르지 않습니다."); return; }
      if (res.status === 403) { showManualApproveError("책임자 권한이 없습니다."); return; }
      if (!res.ok) { showManualApproveError("승인 확인 중 오류가 발생했습니다. 다시 시도하세요."); return; }
      const data = await res.json().catch(() => ({}));
      const approver = data.approver || name;
      state.manualApproved = { approver };
      closeManualApproveModal();
      applyScaleOnlyToCells();     // 이 배합의 실제량 입력칸 잠금 해제
      updateManualEntryControl();  // 배너 텍스트를 승인 안내로 전환(버튼 숨김)
      notify(`수기 입력 승인 완료 (${approver}) · 이 배합에 한해 손입력이 허용됩니다.`, "success");
    } catch (_e) {
      showManualApproveError("승인 확인 중 오류가 발생했습니다. 다시 시도하세요.");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  // [부재로 진행]: 사유 필수 → 비밀번호 없이 이 배합의 손입력 잠금을 해제하되, 부재 사유를
  // 남겨 저장 시 '미승인 수기 입력'으로 표시된다(manual_entry + 비고). 증량 부재와 달리 반복
  // 알림 루프는 붙이지 않는다 — 성격상 manual_entry 표시로 사후 확인이 성립.
  function submitManualAbsence() {
    const reasonEl = $("cont-manual-absence-reason");
    const reason = reasonEl ? reasonEl.value.trim() : "";
    if (!reason) {
      showManualApproveError("책임자 부재 사유를 입력하세요.");
      if (reasonEl) reasonEl.focus();
      return;
    }
    hideManualApproveError();
    state.manualApproved = { approver: null, absence_reason: reason };
    closeManualApproveModal();
    applyScaleOnlyToCells();
    updateManualEntryControl();
    notify("책임자 부재로 수기 입력을 진행합니다. 사유가 기록에 남아 사후 확인됩니다.", "warn");
  }

  // 저장 시 비고에 남길 수기 입력 승인/부재 표시(미등록 LOT 사유와 동일 방식으로 append).
  function buildManualApprovalNote() {
    if (!state.manualApproved) return "";
    if (state.manualApproved.absence_reason) {
      return `[수기 입력 · 책임자 부재] 사유: ${state.manualApproved.absence_reason}`;
    }
    return `[수기 입력 승인] 승인자: ${state.manualApproved.approver}`;
  }

  // ── 다중 계량 임시 저장·복구 ────────────────────────────────
  // 공용 PC 에서 연속 배합 중 자동 로그아웃·창 닫힘으로 계량값(승인된 증량 이력 포함)이
  // 날아가는 것을 막는다. 진행 중 입력을 이 PC 의 localStorage 에 최대 3칸까지 저장하고
  // (서버·다른 작업 무관), 끊긴 작업은 "작성 중 배합"(/blend/drafts)에서만 이어간다
  // (진입 배너 폐지). 저장 완료 시 그 슬롯만 삭제. 24시간 지난 초안은 목록에서 빠진다.
  // (단건 배합 blend.js 초안의 다중 계량 버전 — 셀 매트릭스·로트별 증량에 맞춰 확장.)
  const DRAFT_KIND = "cont";
  let _draftTimer = null;

  function currentDraft() {
    if (!state.current || !state.current.recipe) return null;
    // 의미 있는 입력이 있을 때만 초안을 만든다: 실제량을 넣은 셀이 있거나 자재 LOT 을 적었을 때.
    const hasCell = state.cells.some((row) =>
      row && row.some((c) => c && c.actual !== "" && c.actual != null));
    const hasLot = state.cells.some((row) =>
      row && row.some((c) => c && (c.lot || "").trim()));
    if (!hasCell && !hasLot) { state.weighingStartedAt = null; return null; }
    // 계량 시작 시각 — 첫 입력이 초안에 담기는 순간. 그 뒤 책임자가 반응기 지정을 바꿔도
    // 서버는 이 시각의 판으로 저장을 받는다(_ensure_expected_revision · 2026-10-30).
    if (!state.weighingStartedAt) state.weighingStartedAt = new Date().toISOString();
    return {
      recipe_id: state.current.recipe.id,
      // 목록에서 고른 id — 반응기별 판으로 바뀐 경우 recipe_id 는 목록에 없는 판일 수 있다.
      recipe_option_id: state.selectedRecipeOptionId || state.current.recipe.id,
      product_name: state.current.recipe.product_name,
      // 계량한 작업자 — 공용 PC 에서 다른 사람이 이어서 저장해도 계량한 사람 이름으로
      // 교대해 기록하고(2026-09-14 사용자 결정), 저장 안 된 배합 안내에 이름을 보여 준다.
      worker: lockedWorkerName() || state.sessionWorker || "",
      schema: blendDrafts ? blendDrafts.SCHEMA : 2,
      // 줄(재료)마다 품목 식별자 — 복구 시 위치가 아니라 이 값으로 매칭한다. 초안 저장 후
      // 재료 순서가 바뀌거나 중간에 삽입/삭제돼도 계량값이 다른 재료 줄로 흘러들지 않는다.
      materials: blendDrafts ? blendDrafts.materialIdentities(state.materials) : [],
      // 기준 배합량·허용 편차·기준 자재 설정 스냅샷 — 복구 전 변경 고지에 쓴다.
      recipeMeta: blendDrafts ? blendDrafts.recipeMetaOf(state.current.recipe) : null,
      lotCount: state.lotCount,
      total: $("cont-total").value,
      date: $("cont-date").value,
      time: $("cont-time").value,
      scale: $("cont-scale").value,
      note: $("cont-note").value,
      reactor: $("cont-reactor").value,
      lotOverrides: state.lotOverrides || {},
      // 수기 입력 승인/부재 진행 상태 — 누락하면 복구 후 저장이 사유·미확인 표시 없는
      // 정상 배치로 기록된다(추적 구멍). lotRescaleEvents 와 같은 이유로 왕복시킨다.
      manualApproved: state.manualApproved ? { ...state.manualApproved } : null,
      // 셀 매트릭스 — cells[i][j] = {actual, manual, lot}. actual·lot 은 문자열로 통일.
      // 자재 LOT 은 이제 셀별(cell.lot). (구 초안의 sharedLot 은 복구 시 마이그레이션.)
      cells: state.cells.map((row) => (row || []).map((c) => ({
        actual: (c.actual === "" || c.actual == null) ? "" : String(c.actual),
        manual: c.manual === true,
        lot: (c.lot === "" || c.lot == null) ? "" : String(c.lot),
      }))),
      // 로트별 증량 상태 — override 총량·요약 plan·승인 이벤트(깊은 복사). 반드시 함께
      // 보관해야 복구 후 저장 payload(lot_totals·lot_rescale_events)로 전송돼 추적성이
      // 유지된다(누락 시 서버가 '증량 없음'으로 조용히 저장 — 추적 구멍).
      lotRescale: (state.lotRescale || []).map((v) => v || null),
      lotRescalePlan: (state.lotRescalePlan || []).map((p) => p || null),
      lotRescaleEvents: (state.lotRescaleEvents || []).map((e) =>
        e && e.length ? e.map((ev) => ({ ...ev })) : null),
      weighingStartedAt: state.weighingStartedAt,
      savedAt: new Date().toISOString(),
    };
  }

  // 진행 중인 초안이 차지한 슬롯 id. 같은 레시피로 이어서 작업하는 동안은 이 슬롯을
  // 계속 갱신한다(저장할 때마다 새 칸을 만들면 3칸이 같은 작업으로 순식간에 찬다).
  function persistDraft() {
    // 가드에 막힌 창은 공유 초안을 덮어쓰지 않는다(blend.js 와 동일).
    if (window.IRMS && window.IRMS.blendWindowBlocked) return;
    if (!blendDrafts) return;
    const d = currentDraft();
    if (!d) return;
    const id = blendDrafts.saveSlot(DRAFT_KIND, d, null, state.draftSlotId);
    if (id) state.draftSlotId = id;
  }

  function scheduleDraftSave() {
    if (_draftTimer) clearTimeout(_draftTimer);
    _draftTimer = setTimeout(() => {
      try { persistDraft(); } catch (_e) { /* 저장공간 없음 등 무시 */ }
    }, 600);
  }

  // 초안 즉시 저장(동기 flush) — 유휴 자동 로그아웃 직전 진행분을 잃지 않도록,
  // scheduleDraftSave 의 600ms 디바운스를 기다리지 않고 바로 localStorage 에 쓴다.
  function flushDraftNow() {
    try { persistDraft(); } catch (_e) { /* 저장공간 없음 등 무시 */ }
  }

  // 저장 완료·중단 — 지금 작업 중인 슬롯 하나만 지운다(다른 초안 2칸은 보존).
  function clearDraft() {
    if (_draftTimer) { clearTimeout(_draftTimer); _draftTimer = null; }
    try {
      if (blendDrafts && state.draftSlotId) blendDrafts.removeSlot(DRAFT_KIND, state.draftSlotId);
    } catch (_e) { /* 무시 */ }
    state.draftSlotId = null;
    state.weighingStartedAt = null;
  }

  // F12: 본인 초안(이 kind)이 1건 이상이면 페이지 로드당 1회 안내 + 사이드바
  // [작성 중 배합] 링크에 개수 배지. 초안 복구로 진입한 경우는 호출부에서 제외한다(중복 안내 금지).
  // opts.silent — 화면에 '저장 전' 안내 상자가 이미 떠 있을 때 토스트만 생략한다(배지는 갱신).
  // localStorage 직접 파싱 금지 — blendDrafts.listAll(localStorage) 사용.
  function notifyDraftCount(kind, opts) {
    if (!blendDrafts || typeof blendDrafts.listAll !== "function") return;
    let slots = [];
    try { slots = blendDrafts.listAll(localStorage).filter((s) => s.kind === kind); }
    catch (_e) { return; }  // 저장소 접근 불가 등 · 조용히 무동작
    if (!slots.length) return;
    if (!(opts && opts.silent)) {
      notify(`작성 중 배합 ${slots.length}건이 있습니다. 사이드바 [작성 중 배합]에서 이어서 작업할 수 있습니다.`, "warn");
    }
    // 사이드바 링크에 개수 배지(이미 있으면 갱신).
    const link = document.querySelector('a[href="/blend/drafts"]');
    if (link) {
      const badgeCls = "nav-draft-count-badge";
      let badge = link.querySelector("." + badgeCls);
      if (!badge) {
        badge = document.createElement("span");
        badge.className = badgeCls;
        link.appendChild(badge);
      }
      badge.textContent = String(slots.length);
    }
  }

  // 재진입 안내 — 이 PC 에 "계량을 다 마치고도 저장하지 않은" 초안(두 화면 모두)이 남아
  // 있으면 목록으로 가는 상자를 화면에 띄운다. 완료 판정은 blendDrafts.isComplete 로
  // 화면 공통으로 한다. 반환: 안내를 띄웠는지(호출부가 토스트 중복을 피하는 근거).
  function showUnsavedDrafts() {
    const box = $("cont-unsaved-drafts");
    const body = $("cont-unsaved-drafts-body");
    if (!box || !body) return false;
    if (!blendDrafts || typeof blendDrafts.listAll !== "function") { box.hidden = true; return false; }
    let entries = [];
    try {
      entries = blendDrafts.listAll(localStorage)
        .filter((e) => blendDrafts.isComplete(e.kind, e.slot));
    } catch (_e) { box.hidden = true; return false; }
    if (!entries.length) { box.hidden = true; return false; }
    const esc = blendDrafts.esc;
    body.innerHTML = '<p class="blend-draft-notice-line"><b>계량을 마치고 저장하지 않은 배합이 있습니다</b></p>'
      + '<ul class="blend-draft-notice-list">'
      + entries.map((e) => `<li>${esc(e.slot.product_name)} · `
        + `${esc(blendDrafts.workerOf(e.slot) || "작업자 미상")} · `
        + `${esc(blendDrafts.savedAtText(e.slot))} · ${esc(e.label)}</li>`).join("")
      + "</ul>";
    box.hidden = false;
    return true;
  }

  // 복구 후 남는 안내 상자(사라진 재료의 계량값·신규 재료·기준 배합량 변경).
  // 토스트는 사라지므로, 값이 걸린 고지는 화면에 남긴다.
  function showDraftNotice(html) {
    const box = $("cont-draft-notice");
    const body = $("cont-draft-notice-body");
    if (!box || !body) return;
    if (!html) { box.hidden = true; body.innerHTML = ""; return; }
    body.innerHTML = html;
    box.hidden = false;
  }

  // "작성 중 배합" 화면에서 [이어서 하기]로 넘어온 슬롯을 복원한다.
  // (배너 폐지 후 유일한 진입 경로 — 복구 실행 로직 자체는 그대로 재사용.)
  async function restoreDraft(slotId) {
    let draft = blendDrafts ? blendDrafts.getSlot(DRAFT_KIND, slotId) : null;
    if (!draft || !draft.recipe_id) {
      notify("이어서 할 임시저장을 찾지 못했습니다(만료되었거나 이미 삭제됨).", "warn");
      return;
    }
    state.draftSlotId = draft.id || null;
    state.saveOfferDismissed = false;  // 이어서 하는 작업 · 완료 상태면 저장 확인 제안이 다시 뜬다
    // 레시피 목록이 아직이면 먼저 로드해 select 옵션이 존재하게 한다(값 세팅이 붙도록).
    if (!state.recipes.length) {
      try { await loadRecipes(); } catch (_e) { /* onRecipeChange가 id로 직접 조회 */ }
    }
    // 로트 수를 먼저 맞춰야 onRecipeChange 의 rebuildCells 가 올바른 매트릭스를 만든다.
    if (draft.lotCount) {
      state.lotCount = Math.max(MIN_LOTS, Math.min(MAX_LOTS, Number(draft.lotCount) || 2));
      $("cont-lot-count").textContent = String(state.lotCount);
    }
    // 분류 필터를 전체로 되돌려 그 레시피 option 이 반드시 존재하게 한다
    // (분류로 걸러져 있으면 value 지정이 붙지 않는다).
    const catSel = $("cont-recipe-cat");
    if (catSel && catSel.value !== "") { catSel.value = ""; populateRecipeSelect(); }
    const recipeSel = $("cont-recipe");
    recipeSel.value = String(draft.recipe_option_id || draft.recipe_id);
    if (!recipeSel.value) recipeSel.value = String(draft.recipe_id);
    await onRecipeChange();  // 레시피 로드 + 초기화 + 빈 렌더 · 이후 초안 값을 덮어씌운다.
    // 레시피가 삭제·비활성화돼 option 이 없으면 value 지정이 붙지 않아 state.current 가
    // 비어 있다. 이 상태로 진행하면 아래 정합성 판정이 터지므로 여기서 멈춘다(초안은 보존 —
    // 레시피가 되살아나면 다시 이어서 할 수 있다).
    if (!state.current || !state.current.recipe) {
      state.draftSlotId = null;
      notify("이 임시저장의 레시피를 찾을 수 없습니다. 레시피가 삭제되었거나 비활성화되었습니다.", "error");
      return;
    }
    // 기준 자재 레시피면 다중 계량 자체가 불가 — 복구 중단(빈 상태 유지, 초안 폐기).
    if (state.anchorBlocked) {
      notify("이 레시피는 기준 자재 방식이라 다중 계량 복구를 지원하지 않습니다.", "warn");
      clearDraft();
      return;
    }
    if (draft.date) $("cont-date").value = draft.date;
    if (draft.time) $("cont-time").value = draft.time;
    if (draft.scale) $("cont-scale").value = draft.scale;
    if (draft.note) $("cont-note").value = draft.note;
    if (draft.reactor) $("cont-reactor").value = draft.reactor;
    state.reactorPrev = $("cont-reactor").value;
    // 반응기별 판 지정 — 복구한 반응기로 판을 다시 정한다. 초안과 다른 판이면 새 판으로
    // 바꾸고 계량값은 버린다(목표량이 달라 그대로 얹으면 편차 판정이 틀린다).
    let versionKeptLine = "";
    // 구 초안(시작 시각 없음)은 마지막 저장 시각으로 대신한다 — 그 뒤에 바뀐 지정은 걸러진다.
    const draftStarted = draft.weighingStartedAt || draft.savedAt || null;
    if (draft.reactor && reactorVersionRelevant()) {
      try {
        // 계량값이 있는 초안은 계량한 판 id 와 시작 시각을 보낸다 — 그 시각에 이 반응기의 판이었으면
        // 서버가 그 판을 그대로 돌려준다(그 뒤 지정만 바뀐 경우 · 저장도 같은 규칙으로 받는다).
        const weighed = (draft.cells || []).some((row) => (row || []).some((c) =>
          c && ((c.actual !== "" && c.actual != null) || (c.lot || "").trim())));
        const optionId = weighed ? draft.recipe_id : (state.selectedRecipeOptionId || state.current.recipe.id);
        const startedQ = weighed && draftStarted ? `&weighing_started_at=${encodeURIComponent(draftStarted)}` : "";
        const data = await request(`/blend/recipes/${optionId}?reactor=${encodeURIComponent(draft.reactor)}${startedQ}`);
        if (data.recipe.id !== state.current.recipe.id) applyRecipeData(data, { keepSettings: true });
        if (data.recipe.version_kept) {
          const esc = blendDrafts ? blendDrafts.esc : String;
          versionKeptLine = `<p class="blend-draft-notice-line">반응기 ${esc(draft.reactor)} 지정 판이 `
            + `${esc(data.recipe.assigned_version_label)}로 바뀌었습니다. 계량한 `
            + `${esc(data.recipe.version_label)} 그대로 이어서 합니다.</p>`;
        }
        if (Number(data.recipe.id) !== Number(draft.recipe_id)) {
          // 판이 바뀌었으면 총량도 새 판의 기본량으로(없으면 초안 값 유지).
          const base = baseTotalValues(state.current);
          draft = {
            ...draft, cells: [], sharedLot: null,
            total: base.length ? String(base[0]) : draft.total,
          };
          notify("반응기에 맞는 판으로 바꿨습니다.", "info");
        }
      } catch (e) {
        notify(e.message, "error");
      }
    }
    renderReactorVersionChip();
    state.lotOverrides = draft.lotOverrides || {};
    // 수기 입력 승인/부재 상태 복구(onRecipeChange 가 null 로 리셋했으므로 되살린다).
    state.manualApproved = draft.manualApproved ? { ...draft.manualApproved } : null;
    // 계량한 작업자로 교대(사용자 결정: 기록은 계량한 사람 이름으로 남긴다). 입력칸 값만
    // 바꾸는 것으로는 부족하다 — 입력칸의 focus 핸들러가 값을 지우고 blur 가 세션 작업자로
    // 되돌리므로 반드시 switchWorker 로 세션 자체를 넘겨야 복구 후 저장에 계량자가 실린다.
    const weigher = blendDrafts ? blendDrafts.workerOf(draft) : "";
    let workerLine = "";
    if (weigher && weigher !== state.sessionWorker) {
      if (await switchWorker(weigher)) workerLine = `<p class="blend-draft-notice-line">계량한 작업자 ${blendDrafts.esc(weigher)} 이름으로 교대했습니다.</p>`;
      else workerLine = `<p class="blend-draft-notice-line">계량한 작업자는 ${blendDrafts.esc(weigher)}입니다.</p>`;
    }
    // 총 배합량 복구 → 이론량 재산출(placeholder·편차 기준).
    if (draft.total) {
      $("cont-total").value = draft.total;
      state.total = Number(draft.total) || 0;
      recomputeTheory();
    }
    // ── 레시피 변경 정합성 ──────────────────────────────────────
    // 초안의 계량값을 '위치'가 아니라 '품목 식별자'로 현재 레시피 줄에 얹는다. 재료 순서가
    // 바뀌거나 중간에 삽입/삭제돼도 사람이 저울로 잰 값이 제 자리를 찾는다. 식별자가 없는
    // 옛 초안(schema<2)만 종전처럼 위치 기반으로 복구하고 경고한다.
    const diff = blendDrafts
      ? blendDrafts.buildDiff(DRAFT_KIND, draft, { recipe: state.current.recipe, items: state.materials })
      : { legacy: true, align: { map: null } };
    const rowMap = diff.align && diff.align.map;
    // 셀 매트릭스 복구(actual/manual/lot).
    // 레거시 마이그레이션: 옛 초안은 자재 LOT 이 전 로트 공통(draft.sharedLot[i]) 이고
    // 셀에 lot 필드가 없다. 이 경우 그 재료의 공통 LOT 을 그 재료의 모든 로트 셀에 복사한다
    // (자연스러운 이월 — 그 시점엔 로트별 구분이 없었으므로 동일 값으로 채우는 것이 안전).
    const legacyShared = Array.isArray(draft.sharedLot) ? draft.sharedLot : null;
    (draft.cells || []).forEach((row, i) => {
      const target = rowMap ? rowMap[i] : i;
      if (target === undefined || target < 0) return;   // 레시피에서 사라진 재료 · 아래에서 보고
      (row || []).forEach((c, j) => {
        if (!(state.cells[target] && state.cells[target][j])) return;
        state.cells[target][j].actual = (c.actual === "" || c.actual == null) ? "" : c.actual;
        state.cells[target][j].manual = c.manual === true;
        let lot = (c && typeof c.lot === "string") ? c.lot : "";
        if (!lot && legacyShared && typeof legacyShared[i] === "string") lot = legacyShared[i] || "";
        state.cells[target][j].lot = lot;
      });
    });
    // 로트별 증량 상태 복구 — onRecipeChange 가 이미 [] 로 리셋했으므로 초안 값으로 되살린다.
    // (깊은 복사로 원본 초안 객체와 분리.)
    state.lotRescale = Array.isArray(draft.lotRescale) ? draft.lotRescale.slice() : [];
    state.lotRescalePlan = Array.isArray(draft.lotRescalePlan) ? draft.lotRescalePlan.slice() : [];
    state.lotRescaleEvents = Array.isArray(draft.lotRescaleEvents)
      ? draft.lotRescaleEvents.map((e) => (e && e.length ? e.map((ev) => ({ ...ev })) : null))
      : [];
    state.addPendingCells = {};  // renderAddBadges가 로트별로 다시 채운다.
    rebuildLotRescale();  // 현재 lotCount에 맞춰 패딩(값 보존).
    render();  // 복구된 state 값으로 표를 다시 그린다(실제량·LOT·이론·편차·총량 잠금).
    // 증량된 로트는 요약줄·추가 배지를 명시적으로 다시 그린다.
    renderContRescaleSummary();
    for (let j = 0; j < state.lotCount; j++) {
      if (state.lotRescale[j] > 0) renderAddBadges(j);
    }
    updateContTotalLock();  // 실측이 있으면 공용 총 배합량 잠금 재적용.
    // 복구된 수기 입력 승인/부재 상태를 화면에 반영(잠금 해제 + 배너 문구).
    applyScaleOnlyToCells();
    updateManualEntryControl();
    state.weighingStartedAt = draftStarted;  // 저장 때 서버가 판 판정에 쓴다
    notify("작성 중이던 다중 계량을 복원했습니다.", "success");
    // 레시피 변경 고지 — 사라진 재료의 계량값은 조용히 버리지 않고 값까지 적어 남긴다.
    // 작업자 교대 문구를 앞에 얹어, 변경이 없어도 누가 계량했는지는 남는다(빈 상자 없음).
    if (blendDrafts) {
      showDraftNotice(workerLine + versionKeptLine + blendDrafts.restoreNoticeHtml(diff));
      if (diff.legacy) {
        notify("레시피 변경 여부를 확인할 수 없는 오래된 임시저장입니다. 재료별 값을 확인하세요.", "warn");
      }
      if (diff.dropped && diff.dropped.length) {
        notify(`레시피에서 삭제된 재료의 계량값 ${diff.dropped.length}건은 옮기지 못했습니다. 화면 상단 안내를 확인하세요.`, "error");
      }
    }
    // 증량 이력이 있으면 1회 안내(blend.js 와 동일 취지).
    if (state.lotRescaleEvents.some((e) => e && e.length)) {
      notify("복구된 계량에 증량 이력이 포함되어 있습니다.", "warn");
    }
    // anti-cheat: 승인 대기 중 새로고침으로 증량 승인 게이트를 우회하지 못하게 한다.
    reofferPendingRescaleAfterRestore();
  }

  // 복구 직후 +방향 허용 편차 초과 셀(=미승인 증량 대기 상태로 창을 닫았던 경우)이 남아 있으면
  // 즉시 그 로트의 증량 제안/승인 모달을 다시 띄운다 — 깨끗한 화면 대신 곧장 승인 게이트로.
  // 이미 승인·적용된 로트의 셀은 renderAddBadges 로 addPending 처리돼 여기서 걸러진다(재트리거 안 함).
  function reofferPendingRescaleAfterRestore() {
    const tol = state.toleranceG;
    for (let i = 0; i < state.materials.length; i++) {
      for (let j = 0; j < state.lotCount; j++) {
        if (state.addPendingCells && state.addPendingCells[`${i}:${j}`] != null) continue;
        const th = theoryFor(i, j);
        const raw = state.cells[i][j].actual;
        if (raw === "" || th == null) continue;
        if (varianceVerdict(Number(raw), th, tol).over) {
          // warnIfVariance(+방향) → offerContRescale(j) → 제안/승인 모달. 첫 초과 셀 하나면 충분.
          warnIfVariance(i, j);
          return;
        }
      }
    }
  }

  let scaleEventLast = 0;
  let scaleEventSynced = false;
  let scaleEventBoot = null;  // 에이전트 시작 표식 — 바뀌면 재시작(번호가 1부터 다시)
  let scaleFailStreak = 0;    // 연속 응답 실패 수 — 한 번 느린 건 '연결 안 됨'으로 치지 않는다

  // /events 응답 하나를 커서에 반영하고 이번에 넣을 PRINT 를 돌려준다(blend_lib 공용 규칙).
  function takeScaleEvents(data) {
    const r = selectScaleEvents(
      data, { last: scaleEventLast, boot: scaleEventBoot, synced: scaleEventSynced }, Date.now() / 1000);
    scaleEventLast = r.next.last;
    scaleEventBoot = r.next.boot;
    scaleEventSynced = r.next.synced;
    // 연결 상태도 이 응답으로 따라간다(0.8초마다). 종전엔 30초 /health 확인뿐이었다.
    if (data && typeof data.ok === "boolean" && data.ok !== state.scaleReady) {
      if (data.ok) setScaleReady(true); else markScaleLost();
    }
    if (r.stale > 0) {
      notify(`저울 연결이 끊긴 사이 누른 PRINT ${r.stale}건은 넣지 않았습니다. 다시 눌러주세요.`, "warn");
    }
    return r.apply;
  }
  // 차단 모달이 열려 있을 때 저울 PRINT 를 한 번 알리고, 그 뒤론 조용히(매 폴링 스팸 방지).
  let _modalPrintWarned = false;

  // 저울 PRINT 를 소비하면 안 되는 차단 모달이 보이는가 — blend.js 와 동일 가드.
  // 승인 모달은 포커스를 승인자 이름칸으로 옮겨 라우팅 플래그를 전부 비우고, 제안·폐기·3회
  // 차단·LOT 확인 모달도 버튼 선택을 기다리는 동안 들어온 PRINT 가 폴백('다음 미계량 셀')으로
  // 흘렀다(현장 실측 2026-08-04 — "포커스를 안 뺏으니 안전"이라던 이전 판단은 틀렸다).
  function printBlockingModalVisible() {
    // cont-scale-state-modal: 저울 상태(추가분/누계) 선택 전의 PRINT 는 해석할 방법이 없다.
    // cont-save-confirm-modal: 저장 확인이 떠 있는 동안 저장이 확정되지 않았으므로 버린다.
    return ["cont-rescale-approve-modal", "cont-manual-approve-modal", "cont-rescale-modal",
      "cont-discard-modal", "cont-rescale-block-modal",
      "cont-lot-invalid-modal", "cont-scale-state-modal", "cont-save-confirm-modal",
      "cont-reactor-switch-modal"].some((id) => { const m = $(id); return m && !m.hidden; });
  }

  async function pollScaleEvents() {
    // 창 단일화 가드에 막힌 창은 저울 이벤트를 소비하지 않는다(blend.js 와 동일 이유).
    if (window.IRMS && window.IRMS.blendWindowBlocked) { scaleEventSynced = false; return; }
    // 차단 모달이 열려 있으면 PRINT 를 소비하지 않는다(blend.js 와 동일 이유·방식).
    // 1회만 안내(매 폴링 스팸 금지).
    if (printBlockingModalVisible()) {
      if (!_modalPrintWarned) {
        _modalPrintWarned = true;
        notify("안내 창이 열려 있어 저울 PRINT를 받지 않습니다. 창의 버튼으로 먼저 마쳐주세요.", "warn");
      }
      // 모달이 열려 있는 동안에도 이벤트 커서는 전진시켜 stale PRINT 를 그 자리에서 버린다.
      // 종전에는 synced=false 로 두고 닫힌 뒤 첫 폴을 통째로 재동기화로 삼켰는데, 그 폴
      // 주기(≤0.8s) 안에 들어온 '그림 선택 직후의 유효한 PRINT'까지 무음 소실됐다(주행
      // 재현 2026-08-05). 커서만 전진하고 적용은 안 하므로 차단 성질은 그대로다.
      try {
        const res = await fetch(`${SCALE_URL}/events?after=${scaleEventLast}`, {
          signal: AbortSignal.timeout(1500),
        });
        if (res.ok) {
          const data = await res.json();
          // last_id 는 after 와 무관한 에이전트의 현재 번호라, 에이전트가 다시 시작해
          // 번호가 작아졌어도 그대로 따르면 된다(창이 열린 사이 PRINT 는 버리는 게 이 분기의 뜻).
          scaleEventLast = Number.isFinite(data.last_id) ? data.last_id : scaleEventLast;
          if (data.boot) scaleEventBoot = data.boot;
        }
      } catch (_e) { /* 폴링 실패는 조용히 */ }
      return;
    }
    _modalPrintWarned = false;  // 모달이 닫혔으니 다음 열림 때 다시 안내
    // 연결이 안 된 동안은 받지 않는다. 다시 붙으면 그 사이 쌓인 PRINT 는 takeScaleEvents 가
    // 받은 시각으로 가른다(최근 것만 넣고 나머지는 개수를 알린다). 종전엔 여기서 synced=false
    // 로 두어 다시 붙은 뒤 첫 응답을 통째로 버렸다.
    if (!state.scaleReady) return;
    let items;
    try {
      const res = await fetch(`${SCALE_URL}/events?after=${scaleEventLast}`, {
        signal: AbortSignal.timeout(1500),
      });
      if (!res.ok) return;
      items = takeScaleEvents(await res.json());
      scaleFailStreak = 0;
    } catch (_e) {
      // 에이전트가 두 번 연달아 응답하지 않으면(트레이 종료·저울 끄기) '연결 안 됨'으로
      // 바꾸고 detectScale 이 3초마다 다시 찾는다.
      scaleFailStreak += 1;
      if (scaleFailStreak >= 2) { scaleFailStreak = 0; markScaleLost(); }
      return;
    }
    try {
      if (!items.length || !state.materials.length || state.anchorBlocked) return;
      for (const ev of items) {
        const pos = activeScaleCell();
        if (pos === null) {
          notify("모든 셀의 실제량이 입력되어 있습니다. (PRINT 무시)", "warn");
          break;
        }
        fillScaleValue(pos.i, pos.j, ev.value);
        const src = ev.source ? `[${ev.source}] ` : "";
        notify(`${src}저울 입력: ${state.materials[pos.i].material_name} = ${ev.value} g`, "success");
      }
    } catch (_e) { /* 폴링 실패는 조용히 */ }
  }

  // PRINT 가 들어갈 셀: 추가(합산) 모드 중이면 무조건 그 셀(배합 화면 activeScaleRow 와
  // 동일). 인라인 추가 입력칸은 cont-actual 클래스가 아니어서 포커스 감지에 안 걸리고,
  // 그 셀의 actual 은 이미 채워져 있어 폴백도 건너뛰었다 — 부족 보충 PRINT 가 엉뚱한
  // 빈 셀로 가던 버그(2026-07-22 흐름 재검토 BUG-1). 커서 우선 → 첫 미입력 셀 폴백.
  // 셀 동등 판정 — {i,j} 객체를 값으로 비교(pickScaleRow/isAddModeRow 의 eq 인자).
  // pickScaleRow/isAddModeRow 는 행 인덱스(숫자)와 셀 객체 양쪽 모두에 쓰이도록
  // 위치를 불투명하게 두었으므로, 셀 형태에서는 eq 로 넘겨 동등함을 판정한다.
  const cellEq = (a, b) => !!a && !!b && a.i === b.i && a.j === b.j;

  function activeScaleCell() {
    // 우선순위 규칙은 blend_lib.pickScaleRow 가 소유(배합 화면과 동일 규칙, 테스트로 잠금).
    // 위치는 {i,j} 셀 객체 — pickScaleRow 는 opaque 위치를 그대로 돌려준다.
    // 반응기를 고르기 전에는 판이 정해지지 않았다 — PRINT 를 어느 셀에도 넣지 않는다.
    if (reactorGated()) return null;
    const focused = document.activeElement;
    const focusedCell = (focused && focused.classList && focused.classList.contains("cont-actual"))
      ? { i: Number(focused.dataset.i), j: Number(focused.dataset.j) }
      : null;
    const t = state.scaleTargetCell;
    const stickyValid = !!(t && state.cells[t.i] && state.cells[t.i][t.j] && t.j < state.lotCount);
    const picked = pickScaleRow({
      addModeIdx: state.addModeCell,
      addWeighIdx: _addWeighCell,
      // 부족 채움 대기 중인 셀(_contScaleStateShortageCell) — 그림 선택 창이 떠 있는 동안
      // PRINT 는 게이트가 버리지만, 강조 표시·라우팅은 이 셀을 가리켜야 한다(F11′).
      // 지금까지 null 이라 강조가 다음 빈 셀로 가 표시와 실제 PRINT 가 어긋났다.
      shortageIdx: _contScaleStateShortageCell,
      stickyIdx: t,
      stickyValid,
      focusedIdx: focusedCell,
    });
    if (picked != null) return { i: picked.i, j: picked.j };
    // 폴백: 첫 미입력 셀(자재 열 우선).
    for (let i = 0; i < state.materials.length; i++) {
      for (let j = 0; j < state.lotCount; j++) {
        if (state.cells[i][j].actual === "") return { i, j };
      }
    }
    return null;
  }

  // ── 저울 PRINT 대상 셀 지정·표시 ─────────────────────────────
  // ⚖ 버튼으로 대상 셀을 직접 고르면 sticky 로 보관(scaleTargetCell). 다음 PRINT 를 그
  // 셀로 라우팅하고, 어디로 들어갈지 셀 강조(cell-scale-target)로 보이게 한다. 저울
  // 연결 시에만 표시 — 수동 전용 현장 노이즈 제거.
  function setScaleTargetCell(i, j) {
    // 작업자가 ⚖ 로 다른 셀을 명시 지정하면, 열려 있던 추가 입력칸 참조는 놓는다.
    // 우선순위상 _addWeighCell 이 sticky 보다 위라, 안 놓으면 방금 고른 셀이 무시된다.
    if (_addWeighCell && !(_addWeighCell.i === i && _addWeighCell.j === j)) {
      _addWeighCell = null;
      _addWeighMode = null;  // 해석 모드도 같은 수명 · 다른 셀에 옛 해석 적용 방지
    }
    state.scaleTargetCell = { i, j };
    updateScaleTargetIndicator();
  }

  function updateScaleTargetIndicator() {
    const body = $("cont-mat-body");
    if (!body) return;
    // 수동 지정 셀이 허용 편차 내로 채워졌거나 무효해졌으면 자동 해제.
    const t = state.scaleTargetCell;
    if (t) {
      const cell = state.cells[t.i] && state.cells[t.i][t.j];
      const pend = state.addPendingCells && state.addPendingCells[`${t.i}:${t.j}`] != null;
      const th = theoryFor(t.i, t.j);
      if (!cell || t.j >= state.lotCount) {
        state.scaleTargetCell = null;
      } else if (cell.actual !== "" && !pend && th != null
        && varianceVerdict(Number(cell.actual), th, state.toleranceG).within) {
        state.scaleTargetCell = null;
      }
    }
    body.querySelectorAll("td.cell-scale-target").forEach((td) => td.classList.remove("cell-scale-target"));
    body.querySelectorAll(".scale-target-tag").forEach((el) => el.remove());
    body.querySelectorAll(".cont-scale-btn.is-active").forEach((b) => b.classList.remove("is-active"));
    body.classList.toggle("scale-connected", Boolean(state.scaleReady));
    if (!state.scaleReady || state.anchorBlocked) return;
    // 추가 합산 모드(인라인)면 그 셀 ⚖ 만 활성 표시 — 인라인 입력칸이 안내 역할.
    if (state.addModeCell) {
      const b = body.querySelector(`.cont-scale-btn[data-i="${state.addModeCell.i}"][data-j="${state.addModeCell.j}"]`);
      if (b) b.classList.add("is-active");
      return;
    }
    const pos = activeScaleCell();
    if (!pos) return;
    const inp = body.querySelector(`.cont-actual[data-i="${pos.i}"][data-j="${pos.j}"]`);
    const td = inp && inp.closest("td.cont-cell");
    if (td) {
      td.classList.add("cell-scale-target");
      if (!td.querySelector(".scale-target-tag")) {
        const tag = document.createElement("span");
        tag.className = "scale-target-tag";
        tag.textContent = "⚖ 저울";
        td.appendChild(tag);
      }
    }
    const btn = body.querySelector(`.cont-scale-btn[data-i="${pos.i}"][data-j="${pos.j}"]`);
    if (btn) btn.classList.add("is-active");
  }

  function fillScaleValue(i, j, value) {
    const input = document.querySelector(`.cont-actual[data-i="${i}"][data-j="${j}"]`);
    if (!input) return;
    // 추가 입력 모드 셀이면 PRINT 값을 추가분으로 합산(누계 = 기존 actual + 입력값).
    // addModeCell 만 보면 applyAddAmount 가 매번 null 로 되돌려 2회차 PRINT 가 덮어쓰기가
    // 되므로, 입력칸이 열려 있는 한 살아있는 _addWeighCell 도 함께 본다(blend.js isAddModeRow).
    if (isAddModeCell(i, j)) {
      // 저울 상태 선택에 따라 환산: tared=추가분 그대로 / loaded=표시값−현재.
      // 구분 없이 합산하면 영점 안 잡힌 저울의 PRINT(누계)가 이중 계산된다(2026-08-04 시안).
      if (_addWeighMode) {
        const cell = state.cells[i] && state.cells[i][j];
        const cur = cell && cell.actual !== "" ? (Number(cell.actual) || 0) : 0;
        const res = resolveAddPortion(_addWeighMode, Number(value), cur);
        if (!res.ok) {
          notify(res.reason === "not-above-current"
            ? `PRINT 값(${value} g)이 현재 담은 양(${fmt(cur, dp())} g)보다 크지 않습니다. 저울 상태 선택이 맞는지 확인하세요.`
            : `PRINT 값(${value} g)을 적용할 수 없습니다. 값을 확인하세요.`, "error big");
          return;
        }
        applyAddAmount(i, j, res.portion);
        return;
      }
      applyAddAmount(i, j, Number(value));
      return;
    }
    input.value = String(value);
    state.cells[i][j].actual = input.value;
    state.cells[i][j].manual = false;  // 저울 입력 · 손입력 표시 해제
    updateContTotalLock();  // 저울 PRINT로 첫 실제량이 들어와도 총량 잠금
    input.classList.remove("manual-warn");
    input.removeAttribute("title");
    updateCellVar(i, j);
    const over = warnIfVariance(i, j);
    // 저울 PRINT 값이 허용 편차를 벗어나면 다음 셀로 넘어가지 않는다 — 해당 실제량
    // 칸에 머물러 재계량(부족: 더 넣기 / 초과: 증량 제안)을 유도(blend.js:377-381 와 동일).
    // 안 그러면 초과한 셀이 커서를 잃고, 작업자의 재계량이 '다음 LOT'에 담긴다.
    if (over) {
      if (input) { input.focus(); if (input.select) input.select(); }
      updateScaleTargetIndicator();
      scheduleDraftSave();  // 저울 PRINT 입력분도 임시 저장(복구용)
      return;
    }
    // 이 셀이 수동 지정 대상이었고 허용 편차 내로 완료됐으면 지정 해제(sticky 종료).
    if (state.scaleTargetCell
      && state.scaleTargetCell.i === i && state.scaleTargetCell.j === j) {
      state.scaleTargetCell = null;
    }
    scheduleDraftSave();  // 저울 PRINT 입력분도 임시 저장(복구용)
    focusNextFrom(i, j);
    updateScaleTargetIndicator();
  }

  // ── 작업자 세션 ─────────────────────────────────────────────
  function lockedWorkerName() {
    const worker = $("cont-worker");
    return worker ? worker.value.trim() : "";
  }

  async function loadWorkerNames() {
    try {
      const data = await request("/workers");
      const items = data.items || [];
      state.workers = items.map((w) => w.name);
      // 작업자 파트(약품/합성/…) — 레시피 분류와 같은 값이다. 분류 초기값에 쓴다(blend.js 와 동일).
      state.workerParts = {};
      items.forEach((w) => { if (w.category) state.workerParts[w.name] = w.category; });
      const dl = $("worker-names");
      if (dl) dl.innerHTML = state.workers.map((n) => `<option value="${esc(n)}"></option>`).join("");
    } catch (_e) { /* optional */ }
  }

  // 작업자 파트로 분류를 미리 고른다(blend.js applyWorkerPart 와 같은 규칙) — 레시피를 이미
  // 골랐거나 작업자가 분류를 직접 바꿨으면 두고, 파트가 없거나 선택지에 없는 값이면 그대로 둔다.
  function applyWorkerPart(name) {
    const catSel = $("cont-recipe-cat");
    if (!catSel || state.current || state.catTouched) return;
    const part = (state.workerParts || {})[name];
    if (!part || catSel.value === part) return;
    if (![...catSel.options].some((o) => o.value === part)) return;
    catSel.value = part;
    populateRecipeSelect();
  }

  async function switchWorker(name) {
    const clean = (name || "").trim();
    if (!clean) return false;
    if (clean === state.sessionWorker) return true;
    if (!state.workers.includes(clean)) {
      if (!window.confirm(`처음 보는 이름입니다: "${clean}"\n작업자로 등록하고 교대할까요?`)) return false;
      try {
        await request("/workers", { method: "POST", body: { name: clean } });
        state.workers.push(clean);
        const dl = $("worker-names");
        if (dl) dl.insertAdjacentHTML("beforeend", `<option value="${esc(clean)}"></option>`);
      } catch (e) { notify(`작업자 등록 실패: ${e.message}`, "error"); return false; }
    }
    try {
      await request("/blend/session/login", { method: "POST", body: { worker: clean } });
      state.sessionWorker = clean;
      $("cont-worker").value = clean;
      // 사람이 바뀌었으니 앞사람이 고른 분류 표시를 풀고 새 작업자 파트로(레시피를 골랐으면 그대로).
      state.catTouched = false;
      applyWorkerPart(clean);
      notify(`작업자 교대: ${clean}`, "success");
      return true;
    } catch (e) {
      notify(`작업자 교대 실패: ${e.message}`, "error");
      return false;
    }
  }

  // ── 전자서명 패드 (배합 화면과 동일) ──────────────────────────
  function attachSignaturePad(canvas) {
    if (!canvas || canvas._padAttached) return canvas && canvas._pad;
    const ctx2 = canvas.getContext("2d");
    ctx2.lineWidth = 2; ctx2.lineCap = "round"; ctx2.strokeStyle = "#111";
    let drawing = false, dirty = false;
    // 빈 서명칸이 깨진 점선 상자처럼 보이지 않게 옅은 안내를 그린다. 첫 획에서 지우고,
    // 비면 다시 그린다. dirty 로 저장 여부를 판단하므로 안내 텍스트는 서명으로 저장되지 않는다.
    const drawHint = () => {
      ctx2.save();
      ctx2.clearRect(0, 0, canvas.width, canvas.height);
      ctx2.fillStyle = "#c4c9d4";
      ctx2.font = "13px Pretendard, sans-serif";
      ctx2.textAlign = "center"; ctx2.textBaseline = "middle";
      ctx2.fillText("여기에 서명", canvas.width / 2, canvas.height / 2);
      ctx2.restore();
    };
    drawHint();
    const pos = (e) => {
      const r = canvas.getBoundingClientRect();
      const t = e.touches ? e.touches[0] : e;
      return { x: t.clientX - r.left, y: t.clientY - r.top };
    };
    const start = (e) => { if (!dirty) ctx2.clearRect(0, 0, canvas.width, canvas.height); drawing = true; const p = pos(e); ctx2.beginPath(); ctx2.moveTo(p.x, p.y); e.preventDefault(); };
    const move = (e) => { if (!drawing) return; const p = pos(e); ctx2.lineTo(p.x, p.y); ctx2.stroke(); dirty = true; e.preventDefault(); };
    const end = () => { drawing = false; };
    canvas.addEventListener("mousedown", start); canvas.addEventListener("mousemove", move);
    window.addEventListener("mouseup", end);
    canvas.addEventListener("touchstart", start); canvas.addEventListener("touchmove", move);
    canvas.addEventListener("touchend", end);
    const pad = {
      clear() { ctx2.clearRect(0, 0, canvas.width, canvas.height); dirty = false; drawHint(); },
      isEmpty() { return !dirty; },
      dataUrl() { return dirty ? canvas.toDataURL("image/png") : null; },
    };
    canvas._padAttached = true; canvas._pad = pad;
    return pad;
  }

  // ── 레시피 로드/선택 ────────────────────────────────────────
  async function loadRecipes() {
    const data = await request("/blend/recipes");
    state.recipes = data.items || [];
    populateRecipeSelect();
  }

  // 분류 → 레시피 2단계 선택(배합 화면과 동일). native select 라 클릭 시 즉시 열리고 리셋.
  function recipesForCategory() {
    const cat = $("cont-recipe-cat") ? $("cont-recipe-cat").value : "";
    if (cat === "") return state.recipes;                       // 전체
    return state.recipes.filter((r) => r.category === cat);
  }

  function populateRecipeSelect() {
    const sel = $("cont-recipe");
    if (!sel) return;
    const prev = sel.value;
    const list = recipesForCategory();
    sel.innerHTML = '<option value="">레시피 선택…</option>'
      + list.map((r) => `<option value="${esc(r.id)}">${esc(r.product_name)}</option>`).join("");
    if (prev && list.some((r) => String(r.id) === prev)) sel.value = prev;
  }

  function selectedRecipeId() {
    return $("cont-recipe").value || "";
  }

  async function onRecipeChange() {
    const id = selectedRecipeId();
    if (!id) return;
    const prevId = state.current && state.current.recipe ? String(state.current.recipe.id) : "";
    if (id === prevId || (state.current && id === String(state.selectedRecipeOptionId || ""))) return;
    const data = await request(`/blend/recipes/${id}`);
    // 목록에서 고른 id(반응기별 판 귀결의 기준).
    state.selectedRecipeOptionId = Number(id);
    applyRecipeData(data, { keepSettings: false });
  }

  // 레시피 상세(data)를 화면 상태에 적용한다. keepSettings=true 면 총 배합량·작업자·
  // 작업일자·비고·반응기를 그대로 두고 자재·셀·증량 상태만 새로 잡는다(반응기별 판 전환).
  function applyRecipeData(data, { keepSettings = false } = {}) {
    state.current = data;
    // 판이 바뀌면 옛 자재 기준으로 열려 있던 증량·폐기 창은 뜻을 잃는다. 닫고 시작한다.
    ["cont-rescale-modal", "cont-discard-modal"].forEach((id) => {
      const m = $(id); if (m) m.hidden = true;
    });
    state.materials = (data.items || []).map((it) => ({
      material_id: it.material_id,
      material_code: it.material_code,
      material_name: it.material_name,
      ratio: it.ratio,
      is_anchor: it.is_anchor,
      value_weight: it.value_weight,
      // 투입 로스 보정(고정 g) — 클라이언트 이론 재계산·증량(rescalePlan) 에 반영(2라운드).
      loss_comp_g: Number(it.loss_comp_g) || 0,
    }));
    state.toleranceG = (data.recipe && data.recipe.tolerance_g) || TOLERANCE_G;

    // 새 레시피 → 입력 초기화
    if (!keepSettings) {
      $("cont-total").value = "";
      $("cont-note").value = "";
      $("cont-reactor").value = "";
      if (state.workerPad) state.workerPad.clear();
    }
    // 레시피(판)가 바뀌면 입력한 실제량·LOT 은 새 레시피의 것이 아니다. 예전에는 셀을 비우지
    // 않아 rebuildCells 가 같은 자리의 옛 값을 그대로 이어 붙였고, 그 값 때문에 총량 잠금이
    // 걸린 채 총량은 비어 있는 상태(기본량 버튼도 눌리지 않음)가 됐다(현장 2026-10-21).
    state.cells = [];
    state.reactorPrev = $("cont-reactor").value;
    state.total = keepSettings ? (Number($("cont-total").value) || 0) : 0;
    state.theory = state.materials.map(() => null);
    state.lotOverrides = {};        // 레시피 변경 → 미등록 LOT 진행 승인 리셋
    state.lotRescale = [];          // 레시피 변경 → 증량 오버라이드 전부 리셋(스펙)
    state.lotRescalePlan = [];      // 레시피 변경 → 증량 요약줄도 리셋
    state.lotRescaleEvents = [];    // 레시피 변경 → 증량 승인 이력도 리셋(총량 잠금도 함께 풀림)
    state.addPendingCells = {};     // 레시피 변경 → 증량 대기 셀 억제도 리셋
    state.scaleTargetCell = null;   // 레시피 변경 → 저울 대상 지정 해제
    _addWeighCell = null;           // 레시피 변경 → 열려 있던 추가 입력칸 참조도 해제
    _addWeighMode = null;           // 해석 모드도 같은 수명
    state.manualApproved = null;    // 레시피 변경 → 수기 입력 승인 해제(다음 배합은 다시 잠금)
    // 레시피가 바뀌면 '같은 저장의 재시도'가 아니다 — 실패한 저장의 멱등 키를 버린다
    // (blend.js 와 동일 규약).
    _saveRequestId = null;
    state.saveOfferDismissed = false;  // 새 레시피 = 새 작업 · 저장 확인 자동 제안 다시 허용
    rebuildCells();
    rebuildLotRescale();
    clearContRescaleSummary();
    updateManualEntryControl();     // 승인 해제 반영(배너 텍스트·버튼 복귀)

    // 기준 자재 레시피는 지원 불가 — 안내 후 표를 비운다.
    state.anchorBlocked = findAnchorIndex(state.materials) >= 0;
    const warn = $("cont-anchor-warn");
    if (state.anchorBlocked) {
      warn.textContent = "이 레시피는 기준 자재(먼저 계량) 방식이라 로트마다 총량이 달라집니다. "
        + "다중 계량은 지원하지 않습니다. 배합(단건) 화면에서 진행하세요.";
      warn.hidden = false;
    } else {
      warn.hidden = true;
    }
    if (keepSettings && state.total > 0) recomputeTheory();
    renderReactorField();
    renderBaseTotals();
    render();
    loadLotSuggest();
  }

  // ── 반응기별 현재판(2026-10-21) · blend.js 와 같은 규칙 ─────────
  function reactorVersionRelevant() {
    const r = state.current && state.current.recipe;
    return Boolean(r && r.use_reactor && r.chain_has_reactor_assignments);
  }

  function reactorGated() {
    return reactorVersionRelevant() && !$("cont-reactor").value;
  }

  function renderReactorVersionChip() {
    const chip = $("cont-reactor-version");
    if (!chip) return;
    const r = state.current && state.current.recipe;
    const reactor = $("cont-reactor") ? $("cont-reactor").value : "";
    if (!reactorVersionRelevant() || !reactor || !r.version_label) {
      chip.hidden = true;
      chip.textContent = "";
      return;
    }
    // 라벨 줄 칩이라 짧게 — 반응기 번호는 바로 아래 선택칸에 보이므로 판만 적는다.
    let text = r.version_label;
    if (r.version_kept) {
      text += " 계량한 판";  // 계량을 시작한 뒤 반응기 지정이 바뀌었다 · 이 판으로 저장된다
    } else if (r.reactor_assigned) {
      if (r.version_name) text += ` ${r.version_name}`;
    } else {
      text += " 현재판";
    }
    chip.textContent = text;
    chip.title = `반응기 ${reactor} · ${text}`;
    chip.hidden = false;
  }

  function hasEnteredWeighing() {
    return state.cells.some((row) => row && row.some((c) =>
      c && ((c.actual !== "" && c.actual != null) || (c.lot || "").trim())));
  }

  // 반응기 변경 확인 모달 — 입력한 실제량이 지워진다는 것을 알리고 확답을 받는다.
  function confirmReactorSwitch() {
    const modal = $("cont-reactor-switch-modal");
    if (!modal) return Promise.resolve(true);
    return new Promise((resolve) => {
      const ok = $("cont-reactor-switch-ok");
      const cancel = $("cont-reactor-switch-cancel");
      const done = (answer) => {
        modal.hidden = true;
        ok.removeEventListener("click", onOk);
        cancel.removeEventListener("click", onCancel);
        resolve(answer);
      };
      const onOk = () => done(true);
      const onCancel = () => done(false);
      ok.addEventListener("click", onOk);
      cancel.addEventListener("click", onCancel);
      modal.hidden = false;
      ok.focus();
    });
  }

  async function onReactorChange() {
    const sel = $("cont-reactor");
    if (!sel || !reactorVersionRelevant()) {
      state.reactorPrev = sel ? sel.value : "";
      renderReactorVersionChip();
      return;
    }
    const reactor = sel.value;
    const optionId = state.selectedRecipeOptionId || state.current.recipe.id;
    if (!reactor) {
      state.reactorPrev = "";
      render();
      renderReactorVersionChip();
      return;
    }
    let data;
    try {
      data = await request(`/blend/recipes/${optionId}?reactor=${encodeURIComponent(reactor)}`);
    } catch (e) {
      notify(e.message, "error");
      sel.value = state.reactorPrev || "";
      return;
    }
    if (data.recipe.id === state.current.recipe.id) {
      state.current.recipe.reactor_assigned = data.recipe.reactor_assigned;
      state.reactorPrev = reactor;
      render();
      // 게이트를 처음 푸는 순간이면 이 판의 기본량을 총량으로 넣는다(계량 전에만).
      if (!hasEnteredWeighing()) applyVersionBaseTotal();
      renderReactorVersionChip();
      return;
    }
    if (hasEnteredWeighing() && !(await confirmReactorSwitch())) {
      sel.value = state.reactorPrev || "";
      return;
    }
    applyRecipeData(data, { keepSettings: true });
    applyVersionBaseTotal();
    state.reactorPrev = reactor;
    renderReactorVersionChip();
    scheduleDraftSave();
  }

  // 반응기로 판이 정해지면 그 판의 기본량(첫 값)을 총 배합량으로 넣는다. 판마다 기본량이
  // 달라 옛 판의 총량을 그대로 두면 이론량이 어긋난다(현장 요청 2026-10-21). 기본량이
  // 없는 판은 입력값을 그대로 둔다. 기준 버튼 클릭과 같은 경로.
  function applyVersionBaseTotal() {
    if (state.anchorBlocked) return;
    const values = baseTotalValues(state.current);
    if (!values.length) return;
    const totalInput = $("cont-total");
    totalInput.value = String(values[0]);
    totalInput.dispatchEvent(new Event("input", { bubbles: true }));
  }

  // ── 반제품 원료 LOT 자동 제안 ───────────────────────────────
  // 자재명 전체로 1회 조회 → state.lotSuggest(자재명→[lots]) 보관. 실패는 조용히 무시.
  async function loadLotSuggest() {
    const names = state.materials
      .map((m) => (m.material_name || "").trim())
      .filter((n) => n);
    if (!names.length) { state.lotSuggest = {}; return; }
    try {
      const data = await request("/blend/recent-product-lots", {
        query: { names: names.join(","), limit: 5 },
      });
      state.lotSuggest = (data && data.items) || {};
    } catch (_e) {
      state.lotSuggest = {};
    }
  }

  // .cont-lot 칸 아래 제안 목록. native datalist 금지(클릭 불만) — blend_login suggest 패턴.
  // 항목 mousedown(preventDefault) → LOT 칸 채움 + input 이벤트 + 목록 닫기.
  function renderLotSuggest(input) {
    const i = Number(input.dataset.i);
    const j = Number(input.dataset.j);
    const name = (state.materials[i] && state.materials[i].material_name) || "";
    const lots = (state.lotSuggest && state.lotSuggest[name]) || [];
    if (!lots.length) { hideLotSuggest(input); return; }
    // 각 항목은 {lot, total} — total(1차 배치 총량)은 회색 접미로 같이 표시(클릭은 LOT 만).
    const q = (input.value || "").trim().toLowerCase();
    const matches = q ? lots.filter((l) => String(l.lot).toLowerCase().startsWith(q)) : lots.slice();
    let box = input._lotBox;
    if (!box) {
      box = document.createElement("div");
      box.className = "lot-suggest";
      const anchor = input.parentElement || input.parentNode;
      if (anchor) {
        anchor.style.position = anchor.style.position || "relative";
        anchor.appendChild(box);
      } else {
        document.body.appendChild(box);
      }
      input._lotBox = box;
    }
    box.innerHTML = "";
    matches.forEach((entry) => {
      const lot = entry.lot;
      const item = document.createElement("button");
      item.type = "button";
      item.className = "lot-suggest-item";
      // LOT 텍스트 + 회색 '· N g' 총량 접미(클릭 시 LOT 만 채운다).
      item.textContent = lot;
      if (entry.total != null) {
        const suf = document.createElement("span");
        suf.className = "lot-suggest-total";
        suf.textContent = ` · ${entry.total} g`;
        item.appendChild(suf);
      }
      item.addEventListener("mousedown", (event) => {
        event.preventDefault();
        input.value = lot;  // LOT만 채운다(총량은 표시 전용).
        if (state.cells[i] && state.cells[i][j]) state.cells[i][j].lot = lot;
        input.dispatchEvent(new Event("input"));  // state 반영 경로 재사용
        hideLotSuggest(input);
        input.focus();
        // 제안에서 고른 LOT 은 change 가 안 나므로 점도 안내를 직접 갱신한다.
        refreshLotViscNote(input, name, lot);
      });
      box.appendChild(item);
    });
    box.hidden = !matches.length;
    if (!box.hidden) positionLotSuggest(input, box);
  }

  // 아래 공간이 부족하면(맨 아래 행 등 .table-wrap overflow 로 잘리는 경우) 위로 연다.
  // 배합 화면 renderLotSuggest 와 동일한 보정 — 자세한 배경은 blend.js 참고.
  function positionLotSuggest(input, box) {
    box.classList.remove("lot-suggest--up");
    const wrap = input.closest(".table-wrap");
    if (!wrap) return;
    const inRect = input.getBoundingClientRect();
    const wrapRect = wrap.getBoundingClientRect();
    const boxH = box.offsetHeight || 216;
    const spaceBelow = wrapRect.bottom - inRect.bottom;
    const spaceAbove = inRect.top - wrapRect.top;
    if (spaceBelow < boxH + 8 && spaceAbove > spaceBelow) {
      box.classList.add("lot-suggest--up");
    }
  }

  function hideLotSuggest(input) {
    if (!input._lotBox) return;
    input._lotBox.hidden = true;
  }

  // ── 앞 단계 기록에 없는 반제품 LOT 확인(차단 아님) ──────────────
  // 제안(state.lotSuggest)이 있는 자재 = 완료 배합 기록이 있는 반제품. 이 자재의 자재 LOT
  // 칸이 그 반제품의 실제 product_lot 이 아니면 #cont-lot-invalid-modal 로 **확인만** 받는다
  // (2026-08-04 차단 해제 — 단건 배합 화면과 동일 정책). 일반 자재(제안 없음)는 동작 불변.
  // 자재 LOT 이 셀별(cells[i][j].lot)이므로 (자재 × 로트) 셀마다 개별 검증한다.
  //
  // 판정 우선순위: 빈 값(공백 trim) → 통과 / 제안 목록에 있는 값 → 통과 /
  // 그 외 → 서버 /blend/product-lot-exists 로 확인(공용 lotCheckCache — '없음'만 TTL 만료).
  // 네트워크 오류는 통과(loadLotSuggest 와 동일한 fail-open 철학 — 현장 입력을 막지 않는다).
  async function checkLotRegistered(name, lot) {
    if (!lot) return true;
    const lots = (state.lotSuggest && state.lotSuggest[name]) || [];
    // 제안 항목이 이제 {lot, total} 객체이므로 .lot 값으로 비교한다(즉시 통과 판정).
    if (lots.some((e) => String(e && e.lot) === lot)) return true;
    const key = lotCheckCache.key(name, lot);
    const cached = lotCheckCache.get(key);
    // undefined = 미지 또는 '없음' 캐시 만료 → 서버에 다시 물어본다(B-1).
    if (cached !== undefined) return cached;
    try {
      const data = await request("/blend/product-lot-exists", { query: { name, lot } });
      const ok = Boolean(data && data.exists);
      lotCheckCache.set(key, ok);
      return ok;
    } catch (_e) {
      // 조회 실패 — 통과(기존 동작 유지). loadLotSuggest 의 fail-open 철학과 동일.
      return true;
    }
  }

  // 셀 LOT 입력칸 하나 검증 — 앞 단계 기록에 없으면 확인 창 + 주황 테두리(잔존 표시).
  // 값은 지우지 않는다. 자재 LOT 이 셀별(cells[i][j].lot)이므로 (자재 × 로트) 셀마다 개별
  // 검증한다. 확인 기록은 (자재명, LOT) 키라 같은 봉지를 여러 로트에 쓰면 한 번으로 끝난다.
  async function validateLotInput(input) {
    const i = Number(input.dataset.i);
    const j = Number(input.dataset.j);
    const m = state.materials[i];
    if (!m || !(state.cells[i] && state.cells[i][j])) return;
    const name = (m.material_name || "").trim();
    // 제안이 없는 자재(일반 원료)는 검증하지 않는다 — 기존 동작 유지.
    if (!state.lotSuggest || !state.lotSuggest[name]) return;
    const lot = (input.value || "").trim();
    input.value = lot;  // trim 반영
    state.cells[i][j].lot = lot;
    if (!lot) { setErpLotWarn(input, false); return; }
    // 이미 확인 창을 거친 조합 — 다시 띄우지 않되 잔존 표시는 유지한다.
    if (lotOverrideKey(name, lot) in state.lotOverrides) {
      setErpLotWarn(input, true, "앞 단계 배합 기록에 없는 LOT · 확인하고 진행함");
      return;
    }
    if (await checkLotRegistered(name, lot)) { setErpLotWarn(input, false); return; }  // 등록됨
    setErpLotWarn(input, true, "앞 단계 배합 기록에 없는 LOT 입니다.");
    openContLotInvalidModal(name, lot, input);
  }

  // '확인하고 진행' 기록 키·비고 — 배합 화면과 동일 취지(사유는 선택).
  function lotOverrideKey(name, lot) { return `${name}::${lot}`; }
  function buildOverrideNote() {
    // 자재 LOT 이 셀별이므로 전 셀을 훑어 승인된 (자재, LOT) 조합을 중복 없이 모은다.
    const parts = [];
    const seen = new Set();
    state.materials.forEach((m, i) => {
      const name = (m.material_name || "").trim();
      (state.cells[i] || []).forEach((c) => {
        const lot = (c && c.lot || "").trim();
        if (!lot) return;
        const key = lotOverrideKey(name, lot);
        if (seen.has(key)) return;
        if (key in state.lotOverrides) {
          seen.add(key);
          const reason = String(state.lotOverrides[key] || "").trim();
          parts.push(`[앞 단계 기록에 없는 LOT 진행] ${name}/${lot}${reason ? ": " + reason : " (사유 미기재)"}`);
        }
      });
    });
    return parts.join("\n");
  }

  // 대사용 구조화 기록 — 단건 blend.js buildLotOverrides 의 연속판.
  // 서버는 이걸로 저장을 막지 않는다(차단 해제). 서버가 스스로 감지한 '앞 단계 기록에
  // 없는 LOT' 에 여기서 온 사유·확인 여부를 채워 blend_lot_acks 에 남긴다.
  function buildLotOverrides() {
    const out = [];
    Object.keys(state.lotOverrides || {}).forEach((key) => {
      const sep = key.indexOf("::");
      if (sep < 0) return;
      const material_name = key.slice(0, sep);
      const material_lot = key.slice(sep + 2);
      const reason = String(state.lotOverrides[key] || "").trim();
      // 사유가 비어도 버리지 않는다(단건 blend.js 와 동일 — 대사 신호 보존).
      if (!material_name || !material_lot) return;
      out.push({ material_name, material_lot, reason, acknowledged: true });
    });
    return out;
  }

  // 확인 창에 이 자재의 기록된 LOT 후보 목록을 함께 넘긴다(이미 로드된 state.lotSuggest).
  // 항목을 누르면 그 셀을 바로 채우고 닫힌다 — 오타가 이 창 안에서 끝난다.
  function openContLotInvalidModal(name, lot, input) {
    const i = input ? Number(input.dataset.i) : -1;
    const j = input ? Number(input.dataset.j) : -1;
    lotModal.openInvalid({
      name, lot, input,
      lots: (state.lotSuggest && state.lotSuggest[name]) || [],
      onPick: (picked) => {
        if (!input) return;
        input.value = picked;
        if (state.cells[i] && state.cells[i][j]) state.cells[i][j].lot = picked;
        setErpLotWarn(input, false);        // 등록된 LOT로 바뀌었으니 잔존 표시 해제
        input.dispatchEvent(new Event("input"));   // state 반영 경로 재사용
        input.focus();
      },
    });
  }

  function closeContLotInvalidModal() { lotModal.close(); }

  // ── ERP 원재료 LOT 검사(반제품 자재는 제외) ─────────────────────
  // 반제품(제안이 있는 자재)은 위 validateLotInput 가 다루므로 건드리지 않는다.
  // 일반 원료(제안 없음 + material_code 가 있는 자재)의 LOT 입력 확정(change) 시
  // GET /api/material-lots/check 로 유효성을 본다. valid=False 면 경고 모달을 띄우되
  // 저장을 막지 않는다(값은 지우지 않음). fetch 실패·file_ok=False 는 통과(fail-open).
  function setErpLotWarn(input, on, reason) {
    if (!input) return;
    if (on) {
      input.classList.add("erp-lot-warn");
      input.title = reason || "등록되지 않은 LOT 입니다.";
    } else {
      input.classList.remove("erp-lot-warn");
      input.title = "";
    }
  }

  // ── 반제품 LOT 점도 경고(행 아래 안내) ────────────────────────────
  // PB 를 쓰는 품목에서 PB LOT 을 넣으면 그 PB 의 점도가 경고 하한(48) 이하인지 작업자가
  // 그 자리에서 알아야 한다(2026-09-08). GET /blend/product-lot-viscosity 는 점도 제품이
  // 없는 일반 원료엔 found=false 를 바로 돌려주므로 자재 종류를 가리지 않고 물어본다.
  // 저장을 막지 않는 안내이며, 실패는 조용히 무시한다(fail-open — 현장 입력을 막지 않는다).
  const lotViscCache = {};
  function setLotViscNote(input, data) {
    if (!input) return;
    let note = input._viscNote;
    const on = !!(data && data.level && data.message);
    if (!on) { if (note) note.hidden = true; return; }
    if (!note) {
      note = document.createElement("div");
      note.className = "lot-visc-note";
      const anchor = input.closest(".cont-lot-wrap") || input.parentElement;
      (anchor || document.body).appendChild(note);
      input._viscNote = note;
    }
    note.className = `lot-visc-note lot-visc-note--${data.level}`;
    note.textContent = `⚠ ${data.message}`;
    note.title = data.level === "anomaly" ? "관리 범위를 벗어난 점도입니다. 이 LOT은 사용 금지, 책임자에게 알리세요." : "경고 구간의 점도입니다. 확인 후 진행하세요.";
    note.hidden = false;
  }
  async function refreshLotViscNote(input, name, lot) {
    if (!input) return;
    name = (name || "").trim();
    lot = (lot || "").trim();
    if (!name || !lot) { setLotViscNote(input, null); return; }
    const key = `${name}::${lot}`;
    let data = lotViscCache[key];
    if (data === undefined) {
      try {
        data = await request("/blend/product-lot-viscosity", { query: { name, lot } });
      } catch (_e) {
        data = null;
      }
      if (data) lotViscCache[key] = data;
    }
    // 그새 값이 바뀌었으면 옛 응답으로 덮어쓰지 않는다.
    if ((input.value || "").trim() !== lot) return;
    setLotViscNote(input, data);
  }

  async function checkErpLot(input) {
    if (!input) return;
    const i = Number(input.dataset.i);
    const j = Number(input.dataset.j);
    const m = state.materials[i];
    if (!m || !(state.cells[i] && state.cells[i][j])) return;
    const code = (m.material_code || "").trim();
    const name = (m.material_name || "").trim();
    // 반제품(제안 대상)은 validateLotInput 이 다룬다 — 여기서 제외.
    if (state.lotSuggest && state.lotSuggest[name]) return;
    if (!code) {
      // 품목코드 없는 자재는 ERP 대조 자체가 불가능 — 경고는 아니지만 건너뛴다는
      // 사실을 툴팁으로 남긴다(단건 화면과 동일).
      if ((input.value || "").trim()) {
        input.title = "품목코드 미지정 자재 · ERP 재고 대조를 건너뜁니다.";
      }
      return;
    }
    const lot = ((state.cells[i][j] && state.cells[i][j].lot) || (input.value || "")).trim();
    if (!lot) { setErpLotWarn(input, false); return; }  // 빈 값이면 경고 해제
    let data;
    try {
      data = await request("/material-lots/check", { query: { code, lot } });
    } catch (_e) {
      setErpLotWarn(input, false);
      return;
    }
    if (!data || data.file_ok === false) {
      setErpLotWarn(input, false);
      return;
    }
    if (data.valid) {
      setErpLotWarn(input, false);
      return;
    }
    // 음수 재고는 소진과 다르다 — ERP 전표 지연/누락 신호(실물은 돌고 있을 확률이
    // 높다). 실제 값을 보여줘야 "재고 0"이라는 거짓 안내가 되지 않는다.
    const stock = Number(data.stock);
    // 경고 이유 4가지(품목코드 자체가 없음 / LOT 없음 / 재고 0 / 재고 마이너스) —
    // 제목도 이유별로 달라야 한다(단건 화면과 동일). 코드 없음은 LOT 문제가 아니라
    // 자재 마스터의 코드가 틀렸거나 폐기됐다는 신호다.
    const reasonKind =
      data.source === "erp"
        ? (stock < 0 ? "negative" : "zero")
        : (data.reason === "code_not_in_file" ? "code" : "missing");
    const reason =
      data.source === "erp"
        ? (stock < 0
            ? `ERP 재고가 마이너스인 LOT 입니다(재고 ${stock}). 전산 반영 지연일 수 있으니 실물을 확인하세요.`
            : "재고가 소진된 LOT 입니다(재고 0).")
        : (reasonKind === "code"
            ? `품목코드 ${code} 가 ERP 재고 파일에 없습니다. 코드가 틀렸거나 폐기된 코드일 수 있습니다. 책임자에게 품목코드 확인을 요청하세요.`
            : "ERP 원재료 목록에 없는 LOT 입니다.");
    setErpLotWarn(input, true, reason);
    openContErpLotModal(name, code, lot, reason, reasonKind, input);
  }

  // ERP LOT 경고 모달 — 본체·인증 POST 는 공용 컴포넌트(lotModal)가 담당.
  // 인증 성공 시 입력의 .erp-lot-warn 주황 테두리 해제(onVerified).
  function openContErpLotModal(name, code, lot, reason, reasonKind, input) {
    lotModal.openErp({
      name, code, lot, reason, reasonKind, input,
      onVerified: () => setErpLotWarn(input, false),
    });
  }

  function closeContErpLotModal() { lotModal.close(); }

  function renderReactorField() {
    const field = $("cont-reactor-field");
    if (!field) return;
    const use = Boolean(state.current && state.current.recipe && state.current.recipe.use_reactor);
    field.hidden = !use;
    if (!use) $("cont-reactor").value = "";
    renderReactorVersionChip();
  }

  // cells 를 (재료 수 × lotCount)에 맞춘다 — 기존 값 보존.
  function rebuildCells() {
    const next = [];
    for (let i = 0; i < state.materials.length; i++) {
      const prevRow = state.cells[i] || [];
      const row = [];
      for (let j = 0; j < state.lotCount; j++) {
        row.push(prevRow[j] || { actual: "", manual: false, lot: "" });
      }
      next.push(row);
    }
    state.cells = next;
  }

  // 계량값 표시 소수 자릿수 — 현재 레시피 허용 편차(state.toleranceG)를 따른다(표시 전용).
  // 계산·검증·저장은 그대로 2자리 이론 기준을 유지한다.
  function dp() { return toleranceDecimals(state.toleranceG); }

  function recomputeTheory() {
    // value_weight 비례 방식 — 서버(blend_service.scale_theory)와 동일 산술로
    // 반올림된 ratio(%) 로 인한 꼬리를 없앤다. value_weight 이 빠진 옛 레시피는
    // null 배열 → 기존 computeTheoryAmount(ratio, total) 로 폴백. total<=0 이면
    // null 배열 → 폴백도 total>0 검사로 자연히 null(표시 '-').
    const byWeights = theoryFromWeights(state.materials, state.total);
    state.theory = state.materials.map((m, i) =>
      byWeights[i] !== null
        ? byWeights[i]
        : (state.total > 0 ? computeTheoryAmount(m.ratio, state.total, m.loss_comp_g) : null)
    );
  }

  // ── 로트별 증량(rescale) 핵심 산술 ──────────────────────────
  // lotRescale[j] 가 있으면 그 값, 없으면 공용 총량. lotRescale 전부 null → 기존 동작.
  function lotTotal(j) {
    const override = state.lotRescale && state.lotRescale[j];
    return Math.max(state.total, override || 0);
  }

  // 자재 i 가 로트 j 에서 가져야 할 이론량(로트별 총량 기준).
  // 증량 안 된 로트는 state.theory[i] 그대로(원값 비례 — 정밀), 증량된 로트만
  // 그 로트의 총량으로 원값 비례 재산출(폴백: 반올림 ratio).
  function theoryFor(i, j) {
    const m = state.materials[i];
    if (!m) return null;
    if (!(state.lotRescale[j] > 0)) return state.theory[i];
    const total = lotTotal(j);
    if (!(total > 0)) return null;
    const byWeights = theoryFromWeights(state.materials, total);
    if (byWeights[i] !== null) return byWeights[i];
    // 폴백 — 비율×총량 + 보정(고정 g). theoryFromWeights 가 loss_comp_g 를 반영하므로
    // 여기도 동일하게 더해 서버 재산출과 일치시킨다(2라운드 2026-08-05).
    const base = Math.round((Number(m.ratio) / 100) * total * 100) / 100;
    const comp = Number(m.loss_comp_g);
    return comp > 0 ? Math.round((base + comp) * 100) / 100 : base;
  }

  // lotRescale(과 lotRescalePlan)을 lotCount 에 맞춘다 — 기존 값 보존, 늘어난 칸은 null.
  function rebuildLotRescale() {
    const next = [];
    const nextPlan = [];
    const nextEvents = [];
    for (let j = 0; j < state.lotCount; j++) {
      next.push((state.lotRescale && state.lotRescale[j]) || null);
      nextPlan.push((state.lotRescalePlan && state.lotRescalePlan[j]) || null);
      nextEvents.push((state.lotRescaleEvents && state.lotRescaleEvents[j]) || null);
    }
    state.lotRescale = next;
    state.lotRescalePlan = nextPlan;
    state.lotRescaleEvents = nextEvents;
  }

  // 공정 설명 줄 HTML(전폭). position === 자재 인덱스면 그 자재 앞에, === 자재 수면 끝에.
  // blendLib.stepRowsHtml 은 colspan 이 배합표(7)로 고정이라, 로트 수에 맞춰 별도로 만든다.
  function contStepRowsHtml(steps, position, colspan) {
    return (steps || [])
      .filter((st) => st.position === position)
      .map((st) => `<tr class="blend-step-row"><td colspan="${colspan}">▸ ${esc(st.note)}</td></tr>`)
      .join("");
  }

  // 기본 배합량 버튼(최대 3개) — 레시피 관리에서 지정한 레시피에서만 노출(배합 화면과 동일).
  function renderBaseTotals() {
    const wrap = $("cont-base-links");
    if (!wrap) return;
    const values = (state.anchorBlocked || !state.current) ? [] : baseTotalValues(state.current);
    if (!values.length) { wrap.hidden = true; wrap.innerHTML = ""; return; }
    wrap.innerHTML = baseTotalLinksHtml(values);
    wrap.hidden = false;
  }

  // ── 렌더 ────────────────────────────────────────────────────
  function render() {
    const head = $("cont-mat-head");
    const body = $("cont-mat-body");
    if (!state.materials.length || state.anchorBlocked) {
      head.innerHTML = "";
      body.innerHTML = `<tr><td class="muted">${state.anchorBlocked ? "기준 자재 레시피 · 배합(단건) 화면을 이용하세요." : "레시피를 선택하세요."}</td></tr>`;
      return;
    }
    // 반응기별 판 지정이 있는 레시피는 반응기를 고르기 전까지 자재를 보이지 않는다.
    if (reactorGated()) {
      head.innerHTML = "";
      body.innerHTML = '<tr><td class="empty-state">반응기를 선택하면 자재 목록이 나옵니다.</td></tr>';
      return;
    }
    const lotHeads = [];
    for (let j = 0; j < state.lotCount; j++) {
      // 로트 열마다 색을 순환(cont-lc0~3)해 세로 색띠로 구분 — "지금 몇 번 로트를 재는지" 가독.
      const lc = `cont-lc${j % 4}${j === 0 ? " cont-first-lot" : ""}`;
      // 증량된 로트는 헤더에 조정 총량 표시 + 강조 클래스(주황 계열). 미사용이면 순번만.
      const rescaled = state.lotRescale && state.lotRescale[j];
      const chip = `<span class="cont-lot-chip">로트 ${j + 1}</span>`;
      const totalBadge = rescaled
        ? ` <small class="cont-lot-total">· ${fmt(rescaled, dp())} g</small>`
        : "";
      const emphCls = rescaled ? " cont-lot-rescaled" : "";
      lotHeads.push(
        `<th class="num cont-lot-col ${lc}${emphCls}">${chip}${totalBadge}<br>`
        + `<small class="cont-lot-preview" data-j="${j}">-</small></th>`
      );
    }
    // 자재 LOT 은 이제 열이 아니라 각 로트 셀 안(실제량 위)에 들어간다 — 헤더에서 제거.
    head.innerHTML = "<tr>"
      + '<th>#</th><th>품목</th><th class="num">비율(%)</th><th class="num">이론량(g)</th>'
      + lotHeads.join("")
      + "</tr>";

    // 공정 설명 줄(레시피 '설명') — 자재 사이/끝에 전폭 안내 행으로 끼워넣는다.
    const steps = (state.current && state.current.steps) || [];
    const colspan = 4 + state.lotCount;  // 자재 LOT 열 제거 → 4 고정열(#·품목·비율·이론량) + 로트 수
    const parts = [];
    state.materials.forEach((m, i) => {
      parts.push(contStepRowsHtml(steps, i, colspan));  // 이 자재 앞(=앞선 자재 i개 뒤) 설명
      const cells = [];
      for (let j = 0; j < state.lotCount; j++) {
        const cell = state.cells[i][j];
        // 셀 placeholder 도 로트별 이론(theoryFor) 기준 — 증량 로트는 큰 값 표시.
        const th = theoryFor(i, j);
        const ph = th == null ? "" : fmt(th, dp());
        const lc = `cont-lc${j % 4}${j === 0 ? " cont-first-lot" : ""}`;
        // 각 셀 = 자재 LOT(위) + 실제량(아래). LOT 은 셀별(cells[i][j].lot) — 로트마다 다른
        // 봉지를 쓴 실제를 그대로 기록. j>0 셀엔 '↩' 이전-로트 LOT 복사 버튼(명시적 클릭만).
        const copyBtn = j > 0
          ? `<button type="button" class="cont-lot-copy" data-i="${i}" data-j="${j}" tabindex="-1" title="이전 로트 LOT 복사">↩</button>`
          : "";
        cells.push(
          `<td class="num cont-cell ${lc}">`
          + `<div class="cont-lot-wrap">`
          + `<input class="input blend-lot cont-lot cont-cell-lot" data-i="${i}" data-j="${j}" value="${esc(cell.lot || "")}" placeholder="LOT" autocomplete="off" />`
          + copyBtn
          + `</div>`
          + `<input class="input cont-actual" data-i="${i}" data-j="${j}" type="number" step="any" min="0" `
          + `value="${esc(cell.actual)}" placeholder="${ph}" />`
          + `<button type="button" class="cont-scale-btn" data-i="${i}" data-j="${j}" tabindex="-1" title="여기로 저울 입력">⚖</button>`
          + `<span class="cont-var" data-i="${i}" data-j="${j}">-</span>`
          + `</td>`
        );
      }
      // 자재 행 홀짝 줄무늬(cont-mrow-alt) — 넓은 표에서 같은 원재료 행을 가로로 추적.
      // 투입 로스 보정 자재 — 이론량 옆 작은 배지(2라운드 2026-08-05).
      const compBadge = Number(m.loss_comp_g) > 0
        ? ` <span class="blend-losscomp-badge" title="투입 로스 보정 ${fmt(m.loss_comp_g, 2)}g 포함. 붓는 로스만큼 더 계량하는 공정 기준입니다">보정 +${fmt(m.loss_comp_g, 2)}g</span>`
        : "";
      parts.push(`<tr class="cont-mrow${i % 2 ? " cont-mrow-alt" : ""}">`
        + `<td>${i + 1}</td>`
        + `<td class="cont-matname">${esc(m.material_name)}</td>`
        + `<td class="num">${fmt(m.ratio, 2)}</td>`
        + `<td class="num cont-theory" data-i="${i}">${fmt(state.theory[i], dp())}${compBadge}</td>`
        + cells.join("")
        + "</tr>");
    });
    parts.push(contStepRowsHtml(steps, state.materials.length, colspan));  // 마지막 자재 뒤 설명
    body.innerHTML = parts.join("");
    bindCellEvents();
    // 편차 표시 초기화
    for (let i = 0; i < state.materials.length; i++) {
      for (let j = 0; j < state.lotCount; j++) updateCellVar(i, j);
    }
    // 재료가 0줄이면 위 루프가 안 돌아 진행 표시가 앞 레시피 값에 머문다 — 직접 부른다.
    updateProgress();
    updateLotPreview();
    // 저울 전용 모드가 켜져 있으면 새로 렌더된 셀의 실제량 칸도 readonly 로 잠근다.
    applyScaleOnlyToCells();
    // 이미 계량된 셀이 있으면(로트 수 변경 등 재렌더 후) 총량 잠금 상태를 새 DOM 에 다시 적용.
    updateContTotalLock();
    // 저울 대상 셀 표시 갱신(재렌더 후).
    updateScaleTargetIndicator();
  }

  function bindCellEvents() {
    const body = $("cont-mat-body");
    // ⚖ 셀 지정 버튼 — 증량 대기 셀이면 인라인 추가 입력, 아니면 대상 셀 지정 + 포커스.
    body.querySelectorAll(".cont-scale-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const i = Number(btn.dataset.i);
        const j = Number(btn.dataset.j);
        if (state.addPendingCells && state.addPendingCells[`${i}:${j}`] != null) {
          requestAddInline(i, j);
          return;
        }
        setScaleTargetCell(i, j);
        focusActual(i, j);
      });
    });
    body.querySelectorAll(".cont-cell-lot").forEach((el) => {
      const i = Number(el.dataset.i);
      const j = Number(el.dataset.j);
      el.addEventListener("input", () => {
        if (state.cells[i] && state.cells[i][j]) state.cells[i][j].lot = el.value;
        if (el._lotBox) renderLotSuggest(el);
        scheduleDraftSave();  // 진행분 임시 저장(복구용)
      });
      // 포커스 시 제안 목록 표시(제안이 있는 자재만). blend_login suggest 패턴 재사용.
      el.addEventListener("focus", () => renderLotSuggest(el));
      el.addEventListener("blur", () => hideLotSuggest(el));
      el.addEventListener("keydown", (e) => {
        if (e.key === "Escape" && el._lotBox) { hideLotSuggest(el); return; }
        if (e.key !== "Enter" || e.isComposing) return;
        e.preventDefault();
        // 셀별 LOT → 그 셀의 실제량으로(LOT-먼저-실제량 흐름).
        focusActual(i, j);
      });
      // 미등록 LOT 차단 — 반제품(제안이 있는 자재)만. 편집 확정(change) 시 셀별 검증.
      // 일반 자재(제안 없음)는 변화 없음. 미등록이면 #cont-lot-invalid-modal 표시 후 값을 비운다.
      el.addEventListener("change", () => {
        // 붙여넣기 따옴표·공백 정리 후 검증(2026-09-09 사고 재발 방지)
        const cleaned = IRMS.blendLib.cleanLot(el.value);
        if (cleaned !== el.value) {
          el.value = cleaned;
          if (state.cells[i] && state.cells[i][j]) state.cells[i][j].lot = cleaned;
        }
        validateLotInput(el); checkErpLot(el);
        const mat = state.materials[Number(el.dataset.i)];
        refreshLotViscNote(el, mat && mat.material_name, el.value);
      });
      // 초안 복구·재렌더로 이미 LOT 이 차 있는 셀 — 점도 안내를 다시 붙인다.
      if ((el.value || "").trim()) {
        const mat = state.materials[Number(el.dataset.i)];
        refreshLotViscNote(el, mat && mat.material_name, el.value);
      }
    });
    // ↩ 이전 로트 LOT 복사 — 명시적 클릭만(자동 이월 없음: 봉지 교체를 놓쳐 조용히 잘못
    // 기록되는 것을 막기 위해 사용자가 직접 확인하고 복사한다). 같은 자재의 직전 로트 LOT 을
    // 이 셀에 채우고 검증한 뒤 실제량으로 포커스를 옮긴다.
    body.querySelectorAll(".cont-lot-copy").forEach((btn) => {
      btn.addEventListener("click", () => {
        const i = Number(btn.dataset.i);
        const j = Number(btn.dataset.j);
        copyPrevLot(i, j);
      });
    });
    body.querySelectorAll(".cont-actual").forEach((el) => {
      const i = Number(el.dataset.i);
      const j = Number(el.dataset.j);
      el.addEventListener("input", () => {
        state.cells[i][j].actual = el.value;
        updateContTotalLock();  // 첫 실제량 입력 순간 공용 총량 잠금(승인 우회 방지)
        // 손입력 '수동 입력' 표시 조건 — 저울 연결 중이거나 저울 전용 모드(blend.js 와 동일).
        // 저울 전용 모드를 빼면 승인/부재로 손계량한 로트가 manual_entry=false 로 저장된다.
        if (state.scaleReady || state.scaleOnlyInput) {
          if (!state.cells[i][j].manual && state.scaleReady) {
            notify("저울 연결 중 · 실제량은 저울 PRINT 키로 입력하세요. 수기 입력은 기록에 표시되며, 앞으로 제한될 예정입니다.", "warn big");
          }
          state.cells[i][j].manual = true;
          el.classList.add("manual-warn");
          el.title = "수기 입력됨. 저울 PRINT로 다시 계량하면 해제됩니다";
        }
        updateCellVar(i, j);
        // 값이 채워지면 '미입력' 표시는 즉시 거둔다. 마지막 빈 칸까지 채워지면 아래
        // 경고 문구도 함께 거둔다 — 안 그러면 '계량 완료' 와 '미입력 5칸' 이 한 화면에
        // 같이 떠서 어느 쪽이 맞는지 알 수 없다.
        el.classList.remove("cont-missing");
        clearMissingErrorIfResolved();
        scheduleDraftSave();  // 진행분 임시 저장(복구용)
      });
      el.addEventListener("change", () => warnIfVariance(i, j));
      el.addEventListener("keydown", (e) => {
        if (e.key !== "Enter" || e.isComposing) return;
        e.preventDefault();
        // Enter(완료)로 계량을 마치는 순간에도 즉시 경고 — change(blur)에만 기대지 않는다.
        // 허용 편차를 벗어난 값이 들어있는 채로는 다음 칸으로 내려가지 않는다(2026-07-22).
        if (warnIfVariance(i, j)) {
          el.focus();
          try { el.select(); } catch (_e) { /* number select 미지원 무시 */ }
          return;
        }
        focusNextFrom(i, j);
      });
    });
  }

  // 계량 진행 — 채운 칸 / 전체 칸. 로트 4개 × 재료 10종이면 40칸이라, 화면이 세어
  // 주지 않으면 어디까지 했는지 눈으로 훑는 수밖에 없다(저장을 눌러야 빈 칸을 알려주는
  // 것은 너무 늦다). PRINT·손입력·초안 복구 어느 경로로 값이 들어와도 같이 갱신되도록
  // 셀 상태(state.cells)에서 직접 센다.
  function updateProgress() {
    const el = $("cont-progress");
    if (!el) return;
    const note = $("cont-unsaved-note");
    const rows = (state.materials || []).length;
    const lots = state.lotCount || 0;
    let done = false;   // 조기 반환 경로(표 없음)에서는 완료가 아니다
    if (!rows || !lots) {
      el.hidden = true;
      if (note) note.hidden = true;   // 레시피가 없으면 '저장 전' 안내도 내려간다
    } else {
      let filled = 0;
      for (let i = 0; i < rows; i++) {
        for (let j = 0; j < lots; j++) {
          const cell = state.cells[i] && state.cells[i][j];
          if (cell && cell.actual !== "" && cell.actual !== null && cell.actual !== undefined) filled += 1;
        }
      }
      const total = rows * lots;
      done = filled === total;
      el.hidden = false;
      el.classList.toggle("done", done);
      el.textContent = done
        ? `계량 완료 · ${total}칸 모두 입력되었습니다.`
        : `계량 ${filled} / ${total} 칸 · ${total - filled}칸 남음`;
      // 다 계량했지만 저장 전 상태 안내 — 기록은 저장을 눌러야 남는다(저장 후 초기화·
      // 레시피 변경 뒤에는 내려간다). PRINT·손입력·복구 어느 경로든 이 함수가 체감한다.
      if (note) note.hidden = !(state.current && rows && lots && done);
    }
    // 계량 완료 전환 순간 저장 확인 창 자동 제안(2026-09-12 미저장 사고 · blend.js 와 동일).
    // 레시피가 없는 조기 반환 경로도 doneNow=false 로 항상 갱신한다.
    const doneNow = Boolean(state.current) && done;
    if (doneNow && !_contWasDone) scheduleSaveOffer();
    _contWasDone = doneNow;
  }

  // ── 계량 완료 → 저장 확인 창 자동 제안 ──────────────────────
  // blend.js 와 같은 목적(계량만 끝내고 저장을 잊는 사고 방지)의 다중 계량 판.
  // 모든 칸이 채워지는 순간 한 번 띄우고, '다시 보기'로 닫으면 이 작업에서는 다시
  // 자동으로 뜨지 않는다. _saving/_addWeighCell 은 아래쪽 let 선언을 호출 시점에 읽는다.
  let _contWasDone = false;

  function scheduleSaveOffer() { setTimeout(maybeOfferSave, 500); }

  function maybeOfferSave() { if (saveOfferReady()) save(); }

  // 자동 제안이 떠도 되는가 — 조용히 조건만 확인한다(알림 없음·부작용 없음).
  // saveInner 의 저장 가능 판정(빈 칸·편차·LOT·반응기·총량·작업자)을 미리 거울해,
  // 확인 창이 떴다가 곧바로 오류만 남기고 닫히는 일이 없게 한다.
  function saveOfferReady() {
    if (!state.current || !state.current.recipe) return false;
    if (state.anchorBlocked) return false;
    if (_saving) return false;
    if (state.saveOfferDismissed) return false;
    if (window.IRMS && window.IRMS.blendWindowBlocked) return false;
    if (printBlockingModalVisible()) return false;
    if (_addWeighCell != null) return false;
    if (state.pendingContRescale) return false;
    for (let i = 0; i < state.materials.length; i++) {
      for (let j = 0; j < state.lotCount; j++) {
        const cell = state.cells[i] && state.cells[i][j];
        if (!cell) return false;
        if (cell.actual === "" || cell.actual == null) return false;
        if (Number(cell.actual) > 0 && !(cell.lot || "").trim()) return false;
        if (!varianceVerdict(Number(cell.actual), theoryFor(i, j) || 0, state.toleranceG).within) return false;
      }
    }
    if (state.current.recipe.use_reactor && !$("cont-reactor").value) return false;
    if (!(state.total > 0)) return false;
    if (!lockedWorkerName()) return false;
    return true;
  }

  // 저장에서 빈 칸이 걸렸을 때 그 칸을 표에서 짚어 준다 — 문구로 이름만 나열하면
  // 40칸짜리 표에서 다시 찾아야 한다. 첫 빈 칸으로 스크롤하고 포커스를 준다.
  // 이 경고를 띄운 게 '미입력' 검사인지 기억한다 — 오류 칸(#cont-error)은 편차 초과 등
  // 다른 메시지와 공용이라, 빈 칸이 채워졌다고 아무 오류나 지우면 진짜 경고가 사라진다.
  let missingErrorShown = false;

  function clearMissingErrorIfResolved() {
    if (!missingErrorShown) return;
    if (document.querySelectorAll(".cont-actual.cont-missing").length) return;
    const err = $("cont-error");
    if (err) err.hidden = true;
    missingErrorShown = false;
  }

  function markMissingCells() {
    document.querySelectorAll(".cont-actual.cont-missing")
      .forEach((el) => el.classList.remove("cont-missing"));
    let first = null;
    for (let i = 0; i < (state.materials || []).length; i++) {
      for (let j = 0; j < state.lotCount; j++) {
        const cell = state.cells[i] && state.cells[i][j];
        if (cell && (cell.actual === "" || cell.actual === null || cell.actual === undefined)) {
          const el = document.querySelector(`.cont-actual[data-i="${i}"][data-j="${j}"]`);
          if (el) {
            el.classList.add("cont-missing");
            if (!first) first = el;
          }
        }
      }
    }
    missingErrorShown = Boolean(first);
    if (first) {
      try { first.scrollIntoView({ block: "center", behavior: "smooth" }); } catch (_e) { /* 구형 무시 */ }
      first.focus({ preventScroll: true });
    }
  }

  function focusActual(i, j) {
    const el = document.querySelector(`.cont-actual[data-i="${i}"][data-j="${j}"]`);
    if (!el) return false;
    el.focus();
    try { el.select(); } catch (_e) { /* number select 미지원 무시 */ }
    return true;
  }

  function focusLot(i, j) {
    const el = document.querySelector(`.cont-cell-lot[data-i="${i}"][data-j="${j}"]`);
    if (!el) return false;
    el.focus();
    try { el.select(); } catch (_e) { /* noop */ }
    return true;
  }

  // 가로 우선 흐름(셀별 LOT): 실제량 완료 → 같은 재료의 다음 로트 LOT → 없으면 다음 재료의
  // 첫 로트 LOT → 없으면 저장. (셀마다 LOT-먼저-실제량이라 다음 셀은 그 셀의 LOT 칸으로.)
  function focusNextFrom(i, j) {
    if (j + 1 < state.lotCount) { focusLot(i, j + 1); return; }
    if (focusLot(i + 1, 0)) return;
    const save = $("cont-save");
    if (save) save.focus();
  }

  // ↩ 이전 로트 LOT 복사 — 같은 자재(i)의 직전 로트(j-1) LOT 을 이 셀(j)에 채운다.
  // 명시적 클릭만(자동 이월 금지). 채운 뒤 미등록 LOT 검증을 돌리고 실제량으로 포커스 이동.
  function copyPrevLot(i, j) {
    if (j <= 0) return;
    const prevCell = state.cells[i] && state.cells[i][j - 1];
    const prev = (prevCell && prevCell.lot || "").trim();
    if (!prev) { notify("이전 로트에 복사할 LOT이 없습니다.", "warn"); focusLot(i, j); return; }
    if (!(state.cells[i] && state.cells[i][j])) return;
    state.cells[i][j].lot = prev;
    const input = document.querySelector(`.cont-cell-lot[data-i="${i}"][data-j="${j}"]`);
    if (input) {
      input.value = prev;
      validateLotInput(input);  // 미등록이면 모달로 막고 값을 비운다(직접 입력과 동일 경로)
    }
    scheduleDraftSave();
    focusActual(i, j);
  }

  function updateCellVar(i, j) {
    // 진행도는 state.cells 만 보면 되므로 아래 early return 들보다 먼저 갱신한다.
    // 이 함수는 손입력·PRINT·이전 로트 복사·초안 복구·증량 등 값이 바뀌는 모든 경로가
    // 지나는 자리라, 여기 한 곳에 걸어두면 어느 경로로 채워도 숫자가 따라온다.
    updateProgress();
    const span = document.querySelector(`.cont-var[data-i="${i}"][data-j="${j}"]`);
    if (!span) return;
    // 증량 후 추가 대기 셀은 음수 편차 대신 배지(renderAddBadges)가 넣을 양을 안내 —
    // 여기서 편차 텍스트를 덮어쓰지 않는다(blend.js addPending 과 동일 규칙).
    if (state.addPendingCells && state.addPendingCells[`${i}:${j}`] != null) return;
    const th = theoryFor(i, j);
    const raw = state.cells[i][j].actual;
    const act = raw === "" ? null : Number(raw);
    if (act === null || th == null) { span.textContent = "-"; span.className = "cont-var"; return; }
    const tol = state.toleranceG;
    const verdict = varianceVerdict(act, th, tol);
    const v = verdict.variance;  // raw 편차 · 판정은 verdict로, 표시는 fmt로
    // 편차 0(정확히 계량)은 "0.00" 반복 노이즈 대신 옅은 체크로 — 넓은 매트릭스가 차분해진다.
    // 편차가 있으면 부호 포함 숫자(허용 내는 중립색, 초과는 var-up/down 색).
    if (v === 0) {
      span.textContent = "✓";
      span.className = "cont-var cont-var-ok";
    } else {
      span.textContent = (v > 0 ? "+" : "") + fmt(v, 2);
      span.className = "cont-var " + (verdict.within ? "" : (v > 0 ? "var-up" : "var-down"));
    }
  }

  // 같은 셀·같은 값 중복 경고 억제 — Enter 직후 change 이벤트 재발생으로 동일 경고가
  // 2번 뜨던 문제(blend.js 와 동일 패턴, 2026-07-22).
  let _lastVarWarn = { key: "", at: 0 };

  function warnIfVariance(i, j) {
    // 증량 대기 셀(추가 배지 표시 중)은 편차 경고 대상이 아니다 — 증량으로 이론량이
    // 커져 생긴 '아직 안 넣은 양'이지 잘못 계량한 게 아니다(blend.js addPending 과 동일).
    if (state.addPendingCells && state.addPendingCells[`${i}:${j}`] != null) return false;
    const th = theoryFor(i, j);
    const raw = state.cells[i][j].actual;
    if (raw === "" || th == null) return false;
    const tol = state.toleranceG;
    const verdict = varianceVerdict(Number(raw), th, tol);
    const v = verdict.variance;  // raw 편차 · 판정은 verdict로, 표시·부족량은 fmt/그대로
    if (!verdict.within) {
      const key = `${i}:${j}:${raw}`;
      const now = Date.now();
      if (_lastVarWarn.key === key && now - _lastVarWarn.at < 1500) return true;
      _lastVarWarn = { key, at: now };
      notify(`허용 편차 초과: ${state.materials[i].material_name} 로트 ${j + 1} · `
        + `이론 ${fmt(th)} / 실제 ${fmt(Number(raw))} (편차 ${v > 0 ? "+" : ""}${fmt(v, 2)}g > ±${tol}g). 다시 계량하세요.`, "error");
      // 초과(+) 방향일 때만 그 로트 증량 제안 모달을 띄운다.
      if (v > 0) {
        offerContRescale(j);
      } else {
        // 부족(-): 저울 상태 선택(그림) 모달에 부족 안내를 실어 바로 띄운다(배합 화면과 동일,
        // 부족 창 통합). 그림 선택 시 chooseContScaleState → openAddInline(i, j, mode) 로 이어져
        // 추가분 합산 입력을 열고, [처음부터 다시 계량] 시 그 칸으로 되돌아간다(값 유지).
        const shortage = Math.abs(v);
        openContScaleStateModal({
          i, j,
          shortage: { theory: Number(th) || 0, actual: Number(raw) || 0, missing: shortage },
        });
      }
      return true;
    }
    return false;
  }

  // 총량을 나중에 입력/변경하면 이론량이 바뀌어 이미 계량한 셀이 초과될 수 있다 —
  // 확정(change) 시점에 전 셀을 재검사해 바로 알린다. 여럿이면 묶어서 한 번에.
  function warnAllVariance() {
    const tol = state.toleranceG;
    const bad = [];
    for (let i = 0; i < state.materials.length; i++) {
      for (let j = 0; j < state.lotCount; j++) {
        const th = theoryFor(i, j);
        if (th == null) continue;
        const raw = state.cells[i][j].actual;
        if (raw === "") continue;
        if (!varianceVerdict(Number(raw), th, tol).within) {
          bad.push({ i, j });
        }
      }
    }
    if (!bad.length) return;
    if (bad.length === 1) { warnIfVariance(bad[0].i, bad[0].j); return; }
    const names = bad.slice(0, 6).map((b) => `${state.materials[b.i].material_name} 로트 ${b.j + 1}`).join(", ");
    notify(`허용 편차(±${tol}g) 초과: ${names}${bad.length > 6 ? " 외" : ""}. 해당 셀을 다시 계량하세요.`, "error");
  }

  function refreshTheoryCells() {
    document.querySelectorAll("#cont-mat-body .cont-theory").forEach((cell) => {
      const i = Number(cell.dataset.i);
      // 보정 배지가 있으면 textContent 가 지우지 않도록 innerHTML 로 재구성(2라운드).
      const comp = Number(state.materials[i] && state.materials[i].loss_comp_g);
      const badge = comp > 0
        ? ` <span class="blend-losscomp-badge" title="투입 로스 보정 ${fmt(comp, 2)}g 포함. 붓는 로스만큼 더 계량하는 공정 기준입니다">보정 +${fmt(comp, 2)}g</span>`
        : "";
      cell.innerHTML = fmt(state.theory[i], dp()) + badge;
    });
    document.querySelectorAll("#cont-mat-body .cont-actual").forEach((act) => {
      const i = Number(act.dataset.i);
      const j = Number(act.dataset.j);
      const th = theoryFor(i, j);
      act.placeholder = th == null ? "" : fmt(th, dp());
    });
    for (let i = 0; i < state.materials.length; i++) {
      for (let j = 0; j < state.lotCount; j++) updateCellVar(i, j);
    }
  }

  async function updateLotPreview() {
    if (!state.current || state.anchorBlocked) return;
    const product = state.current.recipe.product_name;
    const date = $("cont-date").value || todayISO();
    let baseSeq = null;
    let base = "";
    try {
      const data = await request("/blend/next-lot", { query: { product, date } });
      const lot = String(data.next_lot || "");
      const m = lot.match(/^(.*?)(\d{2})$/);
      if (m) { base = m[1]; baseSeq = Number(m[2]); }
    } catch (_e) { /* 미리보기 실패는 무시 */ }
    document.querySelectorAll(".cont-lot-preview").forEach((el) => {
      const j = Number(el.dataset.j);
      if (baseSeq != null) {
        el.textContent = `${base}${String(baseSeq + j).padStart(2, "0")}`;
      } else {
        el.textContent = "-";
      }
    });
  }

  // ── 로트 수 조절 ────────────────────────────────────────────
  function setLotCount(n) {
    const next = Math.max(MIN_LOTS, Math.min(MAX_LOTS, n));
    if (next === state.lotCount) return;
    state.lotCount = next;
    $("cont-lot-count").textContent = String(next);
    _addWeighCell = null;  // 로트 수 변경 → 셀 매트릭스 재구성, 열려 있던 추가 입력칸 참조 해제
    _addWeighMode = null;  // 해석 모드도 같은 수명
    rebuildCells();
    rebuildLotRescale();   // 로트 수 변경 → lotRescale을 새 lotCount에 맞춘다(기존 값 보존)
    render();
    renderContRescaleSummary();  // 로트 수 변경 → 요약줄도 새 lotCount에 맞춰 갱신
    scheduleDraftSave();         // 로트 수 변경도 임시 저장(복구용)
  }

  // ── 초과 계량 증량(rescale) — 로트별 스코프 ─────────────────
  // 배합 화면(blend.js 91caf17) 의 rescale 통합을 로트 단위로 이식. 차이: 초과가 난
  // '그 로트만' 증량한다(다른 로트 절대 불변). rescalePlan(순수, blend_lib) 으로 newTotal
  // 산출 → 25,000g 초과면 #cont-discard-modal, 아니면 #cont-rescale-modal.
  function offerContRescale(j) {
    // 이미 모달 열려 있거나 보류 제안이 있으면 중복 트리거 방지(Enter/change/총량 변경 경로).
    if (!$("cont-rescale-modal").hidden || !$("cont-discard-modal").hidden) return;
    if (!$("cont-rescale-approve-modal").hidden || !$("cont-rescale-block-modal").hidden) return;
    if (state.pendingContRescale) return;
    // 3회 금지 — 이미 2회 증량된 '그 로트'는 3회째 제안 자체를 막고 폐기 협의를 유도한다
    // (blend.js 단건과 동일 규칙, 로트별 스코프). pendingContRescale 을 세우지 않으므로 승인 경로 미도달.
    const applied = (state.lotRescaleEvents && state.lotRescaleEvents[j]) || [];
    if (applied.length >= 2) {
      openContRescaleBlockModal();
      return;
    }
    const currentTotal = lotTotal(j);
    // rescalePlan 은 items=[{ratio, actual_amount, theory_amount, material_name, loss_comp_g}] 받는다 — 로트 j 의 셀로 구성.
    // loss_comp_g 를 실어야 newTheory(=비율×newTotal+보정) 가 서버 재산출과 일치한다(2라운드).
    const items = state.materials.map((m, i) => ({
      ratio: m.ratio,
      actual_amount: state.cells[i][j].actual,
      theory_amount: theoryFor(i, j),
      material_name: m.material_name,
      loss_comp_g: m.loss_comp_g,
    }));
    const plan = rescalePlan(items, currentTotal, state.toleranceG);
    if (!plan.changed) return;
    state.pendingContRescale = { j, plan };
    // 용수는 1회 상한이 없다(배합 화면과 같은 정책, 2026-09-30).
    if (exceedsBatchLimit(plan.newTotal) && !isWaterCategoryRecipe()) {
      openContDiscardModal(j, plan);
    } else {
      openContRescaleModal(j, plan);
    }
  }

  // 증량 제안 모달 본문(배합 화면 buildRescaleSummary 와 동일 구조, 로트 문구만 추가).
  function buildContRescaleSummary(j, plan) {
    const items = state.materials.map((m, i) => ({
      material_name: m.material_name,
      ratio: m.ratio,
      actual_amount: state.cells[i][j].actual,
    }));
    const overRows = plan.rows
      .filter((r) => r.addNeeded !== null)
      .map((r) => ({ ...r, name: items[r.idx] ? items[r.idx].material_name : "" }));
    let html = "";
    const over = overRows.map((r) => esc(r.name)).join(", ");
    if (over) html += `<p class="rescale-summary">초과 자재(로트 ${j + 1}): ${over}</p>`;
    html += `<div class="rescale-totals">`
      + `<span>총 배합량</span>`
      + `<span class="old">${fmt(lotTotal(j), dp())} g</span>`
      + `<span>→</span>`
      + `<span class="new">${fmt(plan.newTotal, dp())} g</span>`
      + `</div>`;
    // 비율 막대 그림 — 배합 화면과 동일(P-4). items 는 위에서 이 로트 기준으로 구성됨.
    html += rescaleBarsHtml(items, plan, dp());
    if (overRows.length) {
      html += `<table class="rescale-add-table"><thead><tr><th>자재</th>`
        + `<th class="num">현재 실제량</th><th class="num">새 이론량</th>`
        + `<th class="num">추가로 넣을 양</th></tr></thead><tbody>`;
      overRows.forEach((r) => {
        const act = items[r.idx] ? items[r.idx].actual_amount : "";
        html += `<tr><td>${esc(r.name)}</td>`
          + `<td class="num">${fmt(Number(act), dp())}</td>`
          + `<td class="num">${fmt(r.newTheory, dp())}</td>`
          + `<td class="num add-cell">+${fmt(r.addNeeded, dp())}</td></tr>`;
      });
      html += `</tbody></table>`;
    }
    return html;
  }

  function openContRescaleModal(j, plan) {
    const title = document.getElementById("cont-rescale-modal-title");
    if (title) title.textContent = `로트 ${j + 1} 배합량 증량`;
    const body = $("cont-rescale-modal-body");
    if (body) body.innerHTML = buildContRescaleSummary(j, plan);
    $("cont-rescale-modal").hidden = false;
  }
  function closeContRescaleModal() { $("cont-rescale-modal").hidden = true; }

  function openContDiscardModal(j, plan) {
    const body = $("cont-discard-modal-body");
    if (body) {
      body.innerHTML = `<p>로트 ${j + 1}: 증량하면 총 배합량이 25,000 g을 초과합니다 `
        + `(예상 ${fmt(plan.newTotal, dp())} g). 폐기를 권장합니다.</p>`;
    }
    $("cont-discard-modal").hidden = false;
  }
  function closeContDiscardModal() { $("cont-discard-modal").hidden = true; }

  // 증량 적용 — 모달 [증량 적용] 또는 #cont-discard-modal [그래도 증량].
  // 그 로트의 lotRescale[j] 를 newTotal 로 올린다. 다른 로트는 절대 건드리지 않는다.
  function applyContRescale() {
    const pending = state.pendingContRescale;
    if (!pending) return;
    state.pendingContRescale = null;
    closeContRescaleModal();
    closeContDiscardModal();
    const { j, plan } = pending;
    state.lotRescale[j] = plan.newTotal;
    state.lotRescalePlan[j] = plan;
    // 그 로트 열의 셀 편차·placeholder·헤더 즉시 재계산. 다른 로트는 불변.
    for (let i = 0; i < state.materials.length; i++) {
      updateCellVar(i, j);
      const inp = document.querySelector(`.cont-actual[data-i="${i}"][data-j="${j}"]`);
      if (inp) inp.placeholder = theoryFor(i, j) == null ? "" : fmt(theoryFor(i, j), dp());
    }
    renderContLotHeader(j);
    renderAddBadges(j);
    renderContRescaleSummary();
    updateContTotalLock();  // 증량은 lotRescale[j]만 바꾸므로 잠금 상태는 유지 · 방어적 재적용.
    scheduleDraftSave();    // 증량 적용(override 총량·plan)도 임시 저장(복구용)
    notify(`로트 ${j + 1} 배합량을 ${fmt(plan.newTotal, dp())} g으로 증량했습니다. 추가분을 계량하세요.`, "warn");
  }

  // ── 증량 승인 게이트(책임자 승인 없이는 증량 불가) — 로트별 스코프 ────────────
  // 배합 화면 blend.js 의 승인 게이트를 다중 계량에 이식. [증량 적용]/[그래도 증량]을
  // 누르면 즉시 applyContRescale 하지 않고 이 승인 모달을 띄운다.
  //   [승인]: /api/blend/manager-verify 200 → 그 로트 증량 + {approval_id, approver} 이벤트.
  //   [부재로 진행]: 사유 필수 + 재확인 → 그 로트 증량 + {absence_reason} 이벤트(미승인 증량).
  // 승인 1회 = 증량 1회. 부족 채우기(추가분 계량)는 이 경로를 타지 않는다 — 승인 불필요.
  function csrfToken() {
    if (IRMS._core && IRMS._core.getCsrfToken) {
      const t = IRMS._core.getCsrfToken();
      if (t) return t;
    }
    const m = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : "";
  }

  function openContRescaleApproveModal() {
    // 제안/폐기 모달을 닫고 승인 모달을 연다(pendingContRescale 은 그대로 보존).
    closeContRescaleModal();
    closeContDiscardModal();
    const modal = $("cont-rescale-approve-modal");
    if (!modal) return;
    const pending = state.pendingContRescale;
    const lead = $("cont-rescale-approve-lead");
    if (lead && pending) {
      lead.textContent = `로트 ${pending.j + 1} 증량(→ ${fmt(pending.plan.newTotal, dp())} g)은 책임자 승인이 필요합니다. 책임자 이름과 비밀번호를 입력하세요.`;
    }
    const nameEl = $("cont-rescale-approve-name");
    const pwEl = $("cont-rescale-approve-pw");
    const reasonEl = $("cont-rescale-absence-reason");
    if (nameEl) nameEl.value = "";
    if (pwEl) pwEl.value = "";
    if (reasonEl) { reasonEl.value = ""; syncReasonTags(reasonEl); }
    hideContApproveError();
    modal.hidden = false;
    if (nameEl) nameEl.focus();
  }

  function closeContRescaleApproveModal() {
    const modal = $("cont-rescale-approve-modal");
    if (modal) modal.hidden = true;
  }

  // 승인/부재 모달 취소(Escape/overlay) — 보류 중인 증량 제안을 버린다. 초과 계량 상태는
  // 그대로라 다음 change/Enter 에서 다시 제안이 뜬다.
  // 허용 편차를 +방향으로 벗어난 셀의 실제량을 비운다 — 증량 제안/승인 거절(다시 계량) 시
  // 초과 상태가 남아 누적되던 사고 방지(blend.js clearOverActuals 동일).
  //
  // ⚠️ **반드시 로트 하나만** 대상으로 한다. 증량 제안은 offerContRescale(j) 로 그 로트
  // 한정인데, 예전엔 전 로트를 훑어 취소 한 번에 다른 로트의 계량값까지 지웠다
  // ("초과가 난 그 로트만 증량한다 — 다른 로트 절대 불변" 설계 위반, 2026-08-04 적발).
  function clearOverContActuals(lotIndex) {
    const tol = state.toleranceG;
    let firstEl = null;
    state.materials.forEach((_, i) => {
      state.cells[i].forEach((cell, j) => {
        if (lotIndex != null && j !== lotIndex) return;  // 지정 로트 밖은 손대지 않는다
        const th = theoryFor(i, j);
        if (cell.actual === "" || th == null) return;
        if (varianceVerdict(Number(cell.actual), th, tol).over) {
          cell.actual = "";
          const el = document.querySelector(`.cont-actual[data-i="${i}"][data-j="${j}"]`);
          if (el) { el.value = ""; if (!firstEl) firstEl = el; }
          updateCellVar(i, j);
        }
      });
    });
    updateContTotalLock();  // 셀 비움 후 잠금 상태 재평가(별도 합계 함수 없음)
    if (firstEl) {
      firstEl.focus();
      try { firstEl.select(); } catch (_e) { /* noop */ }
      notify("초과 계량 값을 비웠습니다. 다시 계량하세요.", "warn");
    }
  }

  function cancelContRescaleApprove() {
    state.pendingContRescale = null;
    closeContRescaleApproveModal();
  }

  function showContApproveError(msg) {
    const err = $("cont-rescale-approve-error");
    if (err) { err.textContent = msg; err.hidden = false; }
  }
  function hideContApproveError() {
    const err = $("cont-rescale-approve-error");
    if (err) { err.hidden = true; err.textContent = ""; }
  }

  // 증량 확정 — pendingContRescale 소비 전에 그 로트의 before/after 총량을 잡아 이벤트를 기록한다.
  // applyContRescale 이 state.pendingContRescale 을 null 로 만들므로 순서가 중요하다.
  function finalizeContRescale(meta) {
    const pending = state.pendingContRescale;
    if (!pending) return;
    const { j } = pending;
    const before_total = lotTotal(j);          // 증량 전 그 로트의 현재 총량
    const after_total = pending.plan.newTotal;
    applyContRescale();                          // 총량·이론량·배지 갱신(기존 경로 재사용)
    const ev = { before_total, after_total };
    if (meta && meta.approval_id != null) ev.approval_id = meta.approval_id;
    if (meta && meta.approver != null) ev.approver = meta.approver;
    if (meta && meta.absence_reason != null) ev.absence_reason = meta.absence_reason;
    // 증량을 몰아온 자재(이론/실제/초과량) — 미확인 증량 알림에서 '어디를 증량했는지' 보여준다.
    if (pending.plan && Array.isArray(pending.plan.drivers) && pending.plan.drivers.length) {
      ev.drivers = pending.plan.drivers;
    }
    if (!state.lotRescaleEvents[j]) state.lotRescaleEvents[j] = [];
    state.lotRescaleEvents[j].push(ev);
    scheduleDraftSave();  // 증량 승인 이벤트가 반드시 초안에 남도록 즉시 갱신(추적성)
  }

  async function submitContManagerApproval() {
    const nameEl = $("cont-rescale-approve-name");
    const pwEl = $("cont-rescale-approve-pw");
    const name = nameEl ? nameEl.value.trim() : "";
    const pw = pwEl ? pwEl.value : "";
    if (!name) { showContApproveError("책임자 이름을 입력하세요."); if (nameEl) nameEl.focus(); return; }
    if (!pw) { showContApproveError("비밀번호를 입력하세요."); if (pwEl) pwEl.focus(); return; }
    hideContApproveError();
    const btn = $("cont-rescale-approve-submit");
    if (btn) btn.disabled = true;
    try {
      const res = await fetch("/api/blend/manager-verify", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "x-csrftoken": csrfToken() },
        body: JSON.stringify({ username: name, password: pw }),
      });
      if (res.status === 401) { showContApproveError("비밀번호가 올바르지 않습니다."); return; }
      if (res.status === 403) { showContApproveError("책임자 권한이 없습니다."); return; }
      if (!res.ok) { showContApproveError("승인 확인 중 오류가 발생했습니다. 다시 시도하세요."); return; }
      const data = await res.json().catch(() => ({}));
      closeContRescaleApproveModal();
      finalizeContRescale({ approval_id: data.approval_id, approver: data.approver || name });
      notify(`책임자 승인 완료 (${data.approver || name}) · 증량을 적용합니다.`, "success");
    } catch (_e) {
      showContApproveError("승인 확인 중 오류가 발생했습니다. 다시 시도하세요.");
    } finally {
      if (btn) btn.disabled = false;
    }
  }

  function submitContAbsenceProceed() {
    const reasonEl = $("cont-rescale-absence-reason");
    const reason = reasonEl ? reasonEl.value.trim() : "";
    if (!reason) { showContApproveError("책임자 부재 사유를 입력하세요."); if (reasonEl) reasonEl.focus(); return; }
    if (!window.confirm("책임자 승인 없이 증량을 적용합니다.\n이 로트는 '미승인 증량'으로 표시되고, 책임자 확인 전까지 알림이 반복됩니다.")) return;
    hideContApproveError();
    closeContRescaleApproveModal();
    finalizeContRescale({ absence_reason: reason });
    notify("미승인 증량으로 적용했습니다. 책임자 확인 전까지 알림이 반복됩니다.", "warn");
  }

  function openContRescaleBlockModal() {
    const modal = $("cont-rescale-block-modal");
    if (modal) { modal.hidden = false; return; }
    notify("3회 증량은 불가합니다. 이 로트는 책임자와 폐기 여부를 협의하세요.", "error big");
  }
  function closeContRescaleBlockModal() {
    const modal = $("cont-rescale-block-modal");
    if (modal) modal.hidden = true;
  }

  // 총 배합량 잠금 — 셀 실제량이 하나라도 입력되면 공용 총 배합량(cont-total)을 바꿀 수 없다.
  // (배합 화면 updateTotalLock 의 다중 계량 버전 — 증량은 lotRescale[j] 로만, 총량 직접 상향으로
  // 승인 게이트를 우회하지 못하게 한다.) 기본 배합량 버튼도 함께 비활성화. 레시피/셀 초기화 시 자동 해제.
  function updateContTotalLock() {
    const totalInput = $("cont-total");
    if (!totalInput) return;
    // 잠그는 대상은 '정해진 총량'이다 — 총량이 비어 있으면(이론량 없음) 잠글 것이 없고,
    // 잠그면 사용자가 총량을 넣을 길이 없어 화면이 막힌다. 그때는 실측이 있어도 열어 둔다.
    const anyActual = (Number(totalInput.value) || 0) > 0 && state.cells.some((row) =>
      row && row.some((c) => c && c.actual !== "" && c.actual != null)
    );
    const links = $("cont-base-links");
    if (links) {
      links.querySelectorAll(".blend-base-link").forEach((b) => { b.disabled = anyActual; });
    }
    if (anyActual) {
      totalInput.readOnly = true;
      totalInput.title = "계량 시작 후에는 총 배합량을 바꿀 수 없습니다 (증량은 로트별 승인으로만)";
    } else {
      totalInput.readOnly = false;
      totalInput.removeAttribute("title");
    }
  }

  // 증량 적용 요약줄(로트별) — 각 증량된 로트의 자재별 '더 넣을 양'을 상시 표시.
  // 저장·레시피 변경 전까지 유지(타이핑 중에는 사라지지 않는다).
  function renderContRescaleSummary() {
    const el = $("cont-rescale-applied-summary");
    if (!el) return;
    const lots = [];
    for (let j = 0; j < state.lotCount; j++) {
      const plan = state.lotRescalePlan && state.lotRescalePlan[j];
      if (!plan) continue;
      const parts = [];
      plan.rows.forEach((r) => {
        if (r.addNeeded != null && Number(r.addNeeded) > 0) {
          const name = state.materials[r.idx] ? state.materials[r.idx].material_name : "";
          parts.push(appliedRescaleRowHtml(name, r));
        }
      });
      if (parts.length) {
        lots.push(`<span class="rescale-applied-title">로트 ${j + 1} (목표 ${fmt(plan.newTotal, 1)}g):</span>` + parts.join(""));
      }
    }
    if (!lots.length) { el.hidden = true; el.innerHTML = ""; return; }
    el.innerHTML = lots.join("");
    el.hidden = false;
  }
  function clearContRescaleSummary() {
    const el = $("cont-rescale-applied-summary");
    if (el) { el.hidden = true; el.innerHTML = ""; }
  }

  // 헤더 한 칸만 다시 그린다(증량 적용 직후 — 전체 render() 보다 가볍다).
  function renderContLotHeader(j) {
    const cols = document.querySelectorAll("#cont-mat-head th.cont-lot-col");
    const th = cols[j];
    if (!th) return;
    const rescaled = state.lotRescale && state.lotRescale[j];
    const chip = `<span class="cont-lot-chip">로트 ${j + 1}</span>`;
    const totalBadge = rescaled ? ` <small class="cont-lot-total">· ${fmt(rescaled, dp())} g</small>` : "";
    // 기존 cont-lc*/cont-first-lot 클래스는 보존, cont-lot-rescaled 만 토글.
    th.classList.toggle("cont-lot-rescaled", Boolean(rescaled));
    th.innerHTML = `${chip}${totalBadge}<br><small class="cont-lot-preview" data-j="${j}">-</small>`;
    // 로트 번호 미리보기(…01/02)는 updateLotPreview 가 비동기로 다시 채운다.
    updateLotPreview();
  }

  // 그 로트의 계량된 셀 중 잔여 addNeeded>0 인 셀에 '추가 +X g' 배지(클릭 → 인라인 입력).
  // 배합 화면 renderAddBadges(91caf17) 와 동일 UX — 셀 스코프(i,j)로 확장한 것만 다르다.
  function renderAddBadges(j) {
    document.querySelectorAll(`#cont-mat-body .blend-add-badge[data-j="${j}"]`).forEach((el) => el.remove());
    if (j == null) return;
    const tol = state.toleranceG;
    const items = state.materials.map((m, i) => ({
      ratio: m.ratio,
      actual_amount: state.cells[i][j].actual,
      theory_amount: theoryFor(i, j),
      material_name: m.material_name,
      loss_comp_g: m.loss_comp_g,
    }));
    const plan = rescalePlan(items, lotTotal(j), tol);
    // 직전 대기 집합(이 lot 만) 기억 — 이번에 빠진(충족된) 셀은 편차 표시를 복원해야 한다.
    const prevPending = {};
    Object.keys(state.addPendingCells || {}).forEach((k) => {
      const parts = k.split(":");
      if (Number(parts[1]) === j) prevPending[k] = state.addPendingCells[k];
    });
    plan.rows.forEach((r) => {
      if (r.addNeeded === null || r.addNeeded <= tol + 1e-9) return;
      const key = `${r.idx}:${j}`;
      // 대기 셀로 등록 — updateCellVar/warnIfVariance 가 이 셀을 억제한다.
      state.addPendingCells[key] = r.addNeeded;
      const td = document.querySelector(`.cont-var[data-i="${r.idx}"][data-j="${j}"]`);
      if (!td) return;
      // 음수 편차 텍스트를 지우고 배지만 남긴다.
      td.textContent = "";
      td.className = "cont-var";
      const badge = document.createElement("button");
      badge.type = "button";
      badge.className = "blend-add-badge";
      badge.dataset.i = String(r.idx);
      badge.dataset.j = String(j);
      badge.textContent = `추가 +${fmt(r.addNeeded, dp())} g`;
      badge.title = "클릭해서 추가분을 입력하세요 (저울 PRINT도 추가분으로 합산됩니다)";
      badge.addEventListener("click", () => requestAddInline(r.idx, j));
      td.appendChild(badge);
    });
    // 이전에 대기였다가 이번에 충족된 셀 — 빈칸으로 남지 않게 편차 표시를 다시 그린다.
    Object.keys(prevPending).forEach((k) => {
      if (!(k in state.addPendingCells)) {
        const parts = k.split(":");
        updateCellVar(Number(parts[0]), Number(parts[1]));
      }
    });
    updateScaleTargetIndicator();  // 증량 대기 배지 변화 → 대상 표시 갱신
  }

  // 셀 안 인라인 추가분 입력 — 배지를 작은 input 으로 교체. Enter 확정 시 누계 합산.
  // blend.js openAddInline(91caf17) 을 셀 스코프로 이식. 배합 화면에서 잡은 버그 3건 가드:
  //   (a) Enter 확정 후 입력칸 제거 시 blur 재발화 이중 합산 — input._applied 플래그
  //   (b) blur 취소 시 잠금 해제(addModeCell=null, 실제량 readOnly 해제)
  //   (c) 추가 모드 중 누계 입력칸 readOnly(직접 타이핑하면 누계가 통째로 덮어써짐)
  //
  // _addWeighCell: 인라인 추가 입력칸이 '열려 있는' 셀(blend.js _addWeighIdx 의 셀 버전).
  // applyAddAmount 가 addModeCell 을 매번 null 로 되돌리므로, 모달이 열려 있는 동안의
  // 2회차 이후 PRINT 는 addModeCell 만 보면 빈 셀로 새어 나간다. 그래서 입력칸이 실제로
  // 닫힐 때까지 살아있는 별도 참조를 둔다.
  let _addWeighCell = null;

  // ── 저울 상태 선택 — blend.js 와 동일 규약(2026-08-04 시안) ──
  // 추가 계량(인라인 입력) 진입 전 저울 상태를 그림으로 고른다:
  //   "tared"  — 영점 잡힘: PRINT/입력 = 이번 추가분(현행 합산)
  //   "loaded" — 무게 남음: PRINT/입력 = 지금까지 담은 누계 → 추가분 = 값 − 현재
  // _addWeighMode 는 _addWeighCell 과 **같은 수명** — 입력칸이 닫혀도 잔여 부족분이
  // 남아 PRINT 가 계속 이 셀에 합산되는 동안은 해석 방법도 함께 살아야 한다.
  // 참조를 놓는 모든 지점에서 함께 놓는다(안 놓으면 다음 셀에 옛 해석이 적용된다).
  let _addWeighMode = null;
  let _contScaleStatePending = null;  // 선택 후 열 대상 {i, j}
  // 부족 감지로 이 모달이 열렸을 때의 대상 셀 {i, j}. null 이 아니면 부족 컨텍스트 —
  // [처음부터 다시 계량] 버튼이 보이고 Esc/바깥 클릭으로 닫히지 않는다(blend.js 와 동일,
  // 부족 창 통합). 그림 선택 시 chooseContScaleState 가 openAddInline(i, j, mode) 로 이어진다.
  let _contScaleStateShortageCell = null;

  // 저울 상태 선택 모달을 연다. pending 에는 선택적 shortage {theory, actual, missing} 가
  // 붙을 수 있다 — 부족 감지로 열린 경우로, 이때 부족 안내줄을 띄우고 [처음부터 다시 계량]
  // 버튼을 노출하며 [취소]는 숨긴다(blend.js openScaleStateModal 과 동일 패턴). shortage 가
  // 없으면(나눠 담기·변경) 부족줄·다시 계량 버튼을 숨기고 [취소]를 보여준다.
  function openContScaleStateModal(pending) {
    const modal = $("cont-scale-state-modal");
    if (!modal) {  // 옛 템플릿 폴백 · 선택 없이 현행(추가분 합산)으로 진행
      if (pending) openAddInline(pending.i, pending.j, "tared");
      return;
    }
    _contScaleStatePending = pending || null;
    const mat = pending ? state.materials[pending.i] : null;
    const matEl = $("cont-scale-state-material");
    if (matEl) matEl.textContent = mat ? `${mat.material_name} · ${pending.j + 1}로트` : "";
    const shortage = pending && pending.shortage ? pending.shortage : null;
    _contScaleStateShortageCell = shortage && pending && pending.i != null && pending.j != null
      ? { i: pending.i, j: pending.j } : null;
    const shortageEl = $("cont-scale-state-shortage");
    const reweighBtn = $("cont-scale-state-reweigh");
    const cancelBtn = $("cont-scale-state-cancel");
    if (shortage) {
      if (shortageEl) {
        shortageEl.textContent =
          `이론 ${fmt(shortage.theory, dp())} g / 실제 ${fmt(shortage.actual, dp())} g · ${fmt(shortage.missing, dp())} g 부족`;
        shortageEl.hidden = false;
      }
      if (reweighBtn) reweighBtn.hidden = false;
      if (cancelBtn) cancelBtn.hidden = true;
    } else {
      if (shortageEl) { shortageEl.textContent = ""; shortageEl.hidden = true; }
      if (reweighBtn) reweighBtn.hidden = true;
      if (cancelBtn) cancelBtn.hidden = false;
    }
    modal.hidden = false;
    const first = $("cont-scale-state-tared");
    if (first) first.focus();  // 오버레이 뒤 입력 방지 · 봉인 모달 공통 규약
    // 부족 컨텍스트가 잡혔으면 저울 대상 강조를 부족 셀로 옮긴다(F11′) — 그림 선택 창이
    // 떠 있는 동안 강조가 다음 빈 셀에 가면 표시와 실제 PRINT 라우팅이 어긋난다.
    updateScaleTargetIndicator();
  }

  function closeContScaleStateModal() {
    const modal = $("cont-scale-state-modal");
    if (modal) modal.hidden = true;
    _contScaleStatePending = null;
    _contScaleStateShortageCell = null;
  }

  function chooseContScaleState(mode) {
    const pending = _contScaleStatePending;
    closeContScaleStateModal();
    if (pending) openAddInline(pending.i, pending.j, mode);
  }

  // 추가 계량(인라인 입력)의 유일한 진입문 — 항상 상태 선택을 거친다.
  function requestAddInline(i, j) {
    openContScaleStateModal({ i, j });
  }

  // 저울 PRINT 가 들어갈 셀이 '추가(합산) 모드'인가 — addModeCell 또는 _addWeighCell.
  // 판정은 blend_lib.isAddModeRow 에 맡긴다(배합 화면과 동일 규칙, 테스트로 잠금).
  // 셀은 {i,j} 객체이므로 cellEq 로 동등 판정.
  function isAddModeCell(i, j) {
    const pos = { i, j };
    return isAddModeRow(pos, state.addModeCell, _addWeighCell, cellEq);
  }

  function openAddInline(i, j, mode) {
    const td = document.querySelector(`.cont-var[data-i="${i}"][data-j="${j}"]`);
    if (!td) return;
    const badge = td.querySelector(".blend-add-badge");
    if (badge) badge.remove();
    if (td.querySelector(".blend-add-inline")) return;
    // 값 해석 모드 — requestAddInline(상태 선택)을 거쳐 들어온다. 미지정 폴백은 현행과
    // 같은 '추가분 합산'(tared) — 동작이 조용히 바뀌지 않게.
    _addWeighMode = mode || "tared";
    const loaded = _addWeighMode === "loaded";
    const input = document.createElement("input");
    input.type = "number";
    input.step = "any";
    input.min = "0";
    input.className = "input blend-add-inline";
    input.dataset.i = String(i);
    input.dataset.j = String(j);
    input.placeholder = loaded ? "저울 표시값(전체) g" : "추가분 g";
    input.title = loaded
      ? "저울 표시값 전체를 입력 · 이미 담은 양을 빼고 기록합니다"
      : "추가분 입력 후 Enter · 누계로 합산됩니다";
    // 저울 전용 모드면 증량 추가분 인라인 입력도 잠금(저울 PRINT/addMode 합산으로만).
    // 단, 수기 입력 승인(manualApproved)이 있으면 이 배합에 한해 손입력을 허용한다.
    if (state.scaleOnlyInput && !state.manualApproved) {
      input.readOnly = true;
      input.title = "저울 전용 모드 · 저울 PRINT로만 입력됩니다";
    }
    // 입력값을 모드에 따라 추가분으로 환산해 적용. 실패 시 false(입력 유지).
    const applyFromInput = () => {
      const cell = state.cells[i] && state.cells[i][j];
      const cur = cell && cell.actual !== "" ? (Number(cell.actual) || 0) : 0;
      const res = resolveAddPortion(_addWeighMode || "tared", Number(input.value), cur);
      if (!res.ok) {
        if (res.reason === "not-above-current") {
          notify(`입력값이 현재 담은 양(${fmt(cur, dp())} g)보다 크지 않습니다. 저울 상태 선택이 맞는지 확인하세요.`, "error");
        }
        return false;
      }
      // Enter 확정 표시 — 입력칸 제거 시 blur 가 한 번 더 발화해 이중 합산되는 것 차단
      input._applied = true;
      applyAddAmount(i, j, res.portion);
      return true;
    };
    input.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing) return;
      e.preventDefault();
      const add = Number(input.value);
      if (!add || !(add > 0)) { input.focus(); return; }
      if (!applyFromInput()) input.focus();
    });
    input.addEventListener("blur", () => {
      if (input._applied) return;
      const add = Number(input.value);
      if (add > 0) { applyFromInput(); return; }
      // (b) 빈 값으로 벗어나면 취소 — 추가 모드·누계 칸 잠금도 함께 해제해야 한다
      input.remove();
      state.addModeCell = null;
      _addWeighCell = null;  // 입력칸이 닫혔으므로 참조도 해제(다음 빈 셀로 새지 않게)
      _addWeighMode = null;  // 해석 모드도 같은 수명
      const actualInput = document.querySelector(`.cont-actual[data-i="${i}"][data-j="${j}"]`);
      if (actualInput) {
        actualInput.classList.remove("add-mode");
        actualInput.readOnly = false;
      }
      renderAddBadges(j);
    });
    td.appendChild(input);
    // 이 셀을 추가 입력 모드로 — 저울 PRINT 값이 추가분으로 합산된다.
    // (c) 실제량(누계) 칸은 잠근다: 추가 모드 중 직접 타이핑하면 누계가 통째로 덮어써져
    //     기존 계량값이 사라진다(스모크에서 재현된 실수 경로).
    state.addModeCell = { i, j };
    _addWeighCell = { i, j };  // 입력칸이 닫힐 때까지 살아있는 참조(2회차 PRINT 누적 합산)
    const actualInput = document.querySelector(`.cont-actual[data-i="${i}"][data-j="${j}"]`);
    if (actualInput) {
      actualInput.classList.add("add-mode");
      actualInput.readOnly = true;
    }
    input.focus();
    // 추가 모드 진입 직후 저울 대상 표시 갱신(F11′) — 부족 셀 강조가 추가 모드 셀로
    // 자연스럽게 이어지게(모달에서 그림을 고른 직후의 표시·라우팅 일치).
    updateScaleTargetIndicator();
  }
  function applyAddAmount(i, j, add) {
    const cell = state.cells[i] && state.cells[i][j];
    if (!cell) return;
    const prev = cell.actual === "" ? 0 : (Number(cell.actual) || 0);
    const next = prev + Number(add);
    // 저울 해상도(2자리)로 누계 — 배합 화면(blend.js)/rescalePlan 과 동일 단위 통일.
    cell.actual = String(Math.round(next * 100) / 100);
    cell.manual = false;
    // 추가 적용 셀은 더 이상 대기 상태가 아니다 — 억제 해제(편차·배지가 실제 상태 반영).
    if (state.addPendingCells) delete state.addPendingCells[`${i}:${j}`];
    const input = document.querySelector(`.cont-actual[data-i="${i}"][data-j="${j}"]`);
    if (input) {
      input.value = cell.actual;
      input.classList.remove("manual-warn");
    }
    // 인라인 입력칸 제거 + 추가 모드 해제(단일 추가 완료). 잔여 배지는 renderAddBadges 가 갱신.
    // ⚠️ _applied 를 먼저 세운다 — 포커스된 입력칸을 remove() 하면 Chrome 이 제거 도중
    // blur 를 동기 발화하고, blur 취소 경로가 재진입해 입력칸을 먼저 제거하면 이
    // remove() 가 NotFoundError 로 죽는다. 그 예외가 폴러의 조용한 catch 로 삼켜져
    // 아래 편차 갱신·배지 렌더가 전부 건너뛰어졌다(편차 -20 고착, 주행 재현 2026-08-05).
    // Enter 확정 경로가 같은 이유로 이미 쓰는 플래그를 PRINT 경로도 세우는 것.
    const inline = document.querySelector(`.blend-add-inline[data-i="${i}"][data-j="${j}"]`);
    if (inline) { inline._applied = true; inline.remove(); }
    state.addModeCell = null;
    const actualInput = document.querySelector(`.cont-actual[data-i="${i}"][data-j="${j}"]`);
    if (actualInput) {
      actualInput.classList.remove("add-mode");
      actualInput.readOnly = false;
    }
    updateCellVar(i, j);
    warnIfVariance(i, j);
    renderAddBadges(j);
    // F10: 저울 PRINT 로 부족분을 채운 뒤에도 편차 표시(.cont-var)가 옛 값(빨간 -20.00)
    // 에 멈추는 현장 신고. renderAddBadges 가 대기 셀(배지 표시)의 텍스트를 비우므로, 그
    // 이후에 한 번 더 updateCellVar 를 돌려 채워진 셀의 편차가 실제 상태를 반영하게 한다.
    // (대기 셀은 updateCellVar 내부에서 억제되어 배지가 살아있고, 충족된 셀은 편차로 복원.)
    updateCellVar(i, j);
    // ⚠️ _addWeighCell 수명 — 여기서 놓으면 이후 모든 PRINT 가 이 셀에 계속 합산된다.
    // 이 참조는 "아직 더 담아야 하는 동안"만 살아야 한다. 배합 화면은 모달이 열려 있는
    // 동안으로 묶여 있고 닫힐 때 반드시 해제되지만, 여기 인라인 입력칸은 한 번 적용하면
    // 사라지므로 같은 수명 규칙이 성립하지 않는다(2026-08-04 회귀 검토 적발 — 2회차
    // 누수를 막으려던 수정이 반대로 '영구 고착'을 만들었다).
    // 기준: renderAddBadges 가 다시 계산한 잔여(addPendingCells)가 없으면 놓는다.
    const stillPending = state.addPendingCells
      && state.addPendingCells[`${i}:${j}`] != null;
    if (!stillPending) { _addWeighCell = null; _addWeighMode = null; }
    updateContTotalLock();  // 추가분 합산으로 실제량이 채워진 경우도 총량 잠금 유지
    scheduleDraftSave();    // 추가분 합산 결과도 임시 저장(복구용)
  }

  // ── 저장 ────────────────────────────────────────────────────
  let _saving = false;   // 중복 저장 방지(blend.js와 동일) · 늦으면 한 번 더 누른다.

  // 새 배포 자동 새로고침(auto-refresh.js)이 묻는 '지금 진행 중인 배합이 있나'. 이 화면이 쓰는
  // 초안 슬롯이 있거나 저장 중이면 새로고침을 미룬다(저장소 키 추측 대신 화면이 직접 답한다).
  window.IRMS = window.IRMS || {};
  window.IRMS.blendDraftActive = () => Boolean(state.draftSlotId) || _saving;
  // 저장 멱등 키(blend.js 와 동일 규약) — 성공할 때까지 유지한다. 재시도가 N로트를
  // 두 벌 만드는 것을 서버가 이 키로 막는다.
  let _saveRequestId = null;

  function newRequestId() {
    try {
      if (window.crypto && typeof window.crypto.randomUUID === "function") {
        return window.crypto.randomUUID();
      }
    } catch (e) { /* 구형 브라우저 · 아래 폴백 */ }
    return "r" + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
  }

  // ── 저장 확인 창(계량이 끝났습니다) ──────────────────────────
  // 저장 직전 작업자 확인을 브라우저 window.confirm 대신 화면 한가운데 창으로 한다
  // (배합 화면 blend.js confirmSaveModal 과 같은 규칙의 다중 계량 판). 바깥 클릭·Esc
  // 로는 닫히지 않고 버튼으로만 닫는다('다시 보기' 취소 · '저장' 확정). 창 요소가 없는
  // 환경에서는 예전 window.confirm 으로 폴백.
  let _saveConfirmBound = false;
  let _saveConfirmResolve = null;

  function _settleSaveConfirm(result) {
    const resolve = _saveConfirmResolve;
    _saveConfirmResolve = null;
    if (resolve) resolve(result);
  }

  // 저장 창에 보일 로트별 제품 LOT — 첫 번호를 창을 여는 시점에 새로 받아 로트 순서대로
  // 순번을 붙인다(서버도 같은 순서로 매긴다). 로트 머리글 미리보기는 레시피·날짜를 바꿀
  // 때만 갱신돼 그사이 다른 PC 의 저장을 반영하지 못한다. 실패하면 번호 자리에 "-".
  async function fetchLotPreviews() {
    const out = Array.from({ length: state.lotCount }, () => "-");
    if (!state.current || !state.current.recipe) return out;
    try {
      const data = await request("/blend/next-lot", {
        query: { product: state.current.recipe.product_name, date: $("cont-date").value || todayISO() },
      });
      const m = String((data && data.next_lot) || "").match(/^(.*?)(\d{2})$/);
      if (m) {
        const seq = Number(m[2]);
        for (let j = 0; j < state.lotCount; j++) out[j] = `${m[1]}${String(seq + j).padStart(2, "0")}`;
      }
    } catch (_e) { /* 번호 없이 "-" 로 보여 준다 */ }
    return out;
  }

  function confirmSaveModal(info) {
    const modal = $("cont-save-confirm-modal");
    if (!modal) {
      return Promise.resolve(window.confirm(`작업자 '${info.worker}' 이름으로 ${state.lotCount}개 로트를 저장합니다. 맞습니까?`));
    }
    if (!modal.hidden) return Promise.resolve(false);  // 이미 열려 있으면 새 확인을 무시한다
    const productEl = $("cont-save-confirm-product");
    const workerEl = $("cont-save-confirm-worker");
    const lotsEl = $("cont-save-confirm-lots");
    if (productEl) productEl.textContent = info.product || "";
    if (workerEl) workerEl.textContent = info.worker || "";
    if (lotsEl) {
      // 로트별 한 줄(제품 LOT · 로트 총량). 제품명·LOT 에 어떤 문자가 와도 안전하게 textContent 로만 채운다.
      lotsEl.textContent = "";
      (info.lots || []).forEach((row) => {
        const li = document.createElement("li");
        const lot = document.createElement("span");
        lot.className = "save-confirm-lot";
        lot.textContent = row.lot || "-";
        const total = document.createElement("span");
        total.textContent = row.totalText || "";
        li.append(lot, total);
        lotsEl.appendChild(li);
      });
    }
    // 버튼 리스너는 한 번만 단다(모달 요소는 화면 수명 동안 같은 것을 쓴다).
    if (!_saveConfirmBound) {
      _saveConfirmBound = true;
      const okBtn = $("cont-save-confirm-ok");
      if (okBtn) okBtn.addEventListener("click", (event) => {
        // 키보드(Enter/Space)가 만든 클릭은 detail 이 0이다 — 확인 없이 흘러가는
        // 저장을 막으려는 창이므로 마우스·터치 클릭만 저장으로 받는다.
        if (event.detail === 0) return;
        modal.hidden = true;
        _settleSaveConfirm(true);
      });
      const reviewBtn = $("cont-save-confirm-review");
      if (reviewBtn) reviewBtn.addEventListener("click", () => {
        modal.hidden = true;
        _settleSaveConfirm(false);
      });
    }
    return new Promise((resolve) => {
      _saveConfirmResolve = resolve;
      modal.hidden = false;
      const focusBtn = $("cont-save-confirm-review");
      if (focusBtn) focusBtn.focus();  // 기본 포커스는 취소 쪽 · Enter 로 잘못 저장하지 않는다
    });
  }

  // 중복 저장 가드는 **첫 await 앞**에서 세운다 — 예전에는 `_saving = true` 가 작업자
  // 교대·미등록 LOT 조회 await 뒤에 있어, 그 사이 재클릭이면 N로트가 두 벌 생겼다.
  async function save() {
    if (_saving) return;
    _saving = true;
    const saveBtn = $("cont-save");
    if (saveBtn) saveBtn.disabled = true;   // 즉시 비활성화 · 재클릭 자체를 막는다
    try {
      await saveInner(saveBtn);
    } finally {
      _saving = false;
      if (saveBtn) {
        saveBtn.disabled = false;
        if (saveBtn.dataset.label) saveBtn.textContent = saveBtn.dataset.label;
      }
    }
  }

  async function saveInner(saveBtn) {
    const err = $("cont-error");
    err.hidden = true;
    if (!state.current) { return fail(err, "레시피를 선택하세요."); }
    if (state.anchorBlocked) { return fail(err, "기준 자재 레시피는 다중 계량을 지원하지 않습니다."); }
    const worker = lockedWorkerName();
    if (!worker) { return fail(err, "작업자를 입력하세요."); }
    if (!(state.total > 0)) { return fail(err, "총 배합량을 입력하세요."); }

    // 반응기 필수 여부
    const useReactor = Boolean(state.current.recipe && state.current.recipe.use_reactor);
    const reactorRaw = useReactor ? $("cont-reactor").value : "";
    if (useReactor && !reactorRaw) { return fail(err, "반응기를 선택하세요."); }

    // 모든 셀 입력 확인
    const missing = [];
    for (let i = 0; i < state.materials.length; i++) {
      for (let j = 0; j < state.lotCount; j++) {
        if (state.cells[i][j].actual === "" || state.cells[i][j].actual == null) {
          missing.push(`로트 ${j + 1} · ${state.materials[i].material_name}`);
        }
      }
    }
    if (missing.length) {
      markMissingCells();
      return fail(
        err,
        `실제량 미입력 ${missing.length}칸: `
        + `${missing.slice(0, 6).join(", ")}${missing.length > 6 ? " 외" : ""}`
        + " · 빨간 테두리 칸을 채우세요.",
      );
    }

    // 편차 초과 확인(클라이언트 사전 차단 — 서버도 재검사). 로트별 이론(theoryFor) 기준.
    const tol = state.toleranceG;
    const bad = [];
    for (let i = 0; i < state.materials.length; i++) {
      for (let j = 0; j < state.lotCount; j++) {
        const verdict = varianceVerdict(Number(state.cells[i][j].actual), theoryFor(i, j) || 0, tol);
        if (!verdict.within) {
          const v = verdict.variance;
          bad.push(`로트 ${j + 1} · ${state.materials[i].material_name}(${v > 0 ? "+" : ""}${fmt(v, 2)}g)`);
        }
      }
    }
    if (bad.length) {
      notify(`허용 편차 ±${fmt(tol, 2)}g 초과 · 저장할 수 없습니다.`, "error");
      return fail(err, `허용 편차(±${tol}g) 초과: ${bad.slice(0, 6).join(", ")}${bad.length > 6 ? " 외" : ""}. 해당 셀을 다시 계량하세요.`);
    }

    // 자재 LOT 필수 — 자재 LOT 이 셀별이므로 실제량을 넣은 (자재 × 로트) 셀마다 LOT 필수.
    // 앞 단계 기록에 없는 LOT 를 '확인하고 진행' 한 셀도 cell.lot 이 채워져 있어 만족된다.
    const lotMissingCells = [];
    let firstMissingLot = null;  // {i, j}
    for (let i = 0; i < state.materials.length; i++) {
      for (let j = 0; j < state.lotCount; j++) {
        const c = state.cells[i][j];
        const hasActual = c && c.actual !== "" && c.actual != null && Number(c.actual) > 0;
        const lot = (c && c.lot || "").trim();
        if (hasActual && !lot) {
          lotMissingCells.push(`로트 ${j + 1} · ${state.materials[i].material_name}`);
          if (!firstMissingLot) firstMissingLot = { i, j };
        }
      }
    }
    if (lotMissingCells.length) {
      notify("자재 LOT를 입력하세요: " + lotMissingCells.slice(0, 6).join(", ") + (lotMissingCells.length > 6 ? " …" : ""), "error");
      if (firstMissingLot) focusLot(firstMissingLot.i, firstMissingLot.j);
      return fail(err, `자재 LOT 미입력: ${lotMissingCells.slice(0, 6).join(", ")}${lotMissingCells.length > 6 ? " 외" : ""}. LOT를 입력하세요.`);
    }

    // 작업자 확인/교대
    if (worker !== state.sessionWorker && !(await switchWorker(worker))) return;
    // 앞 단계 기록에 없는 반제품 LOT — **저장을 막지 않는다**(2026-08-04 차단 해제).
    // 확인 창을 거치지 않고 여기까지 온 조합은 acknowledged=false 로 그대로 보낸다 —
    // 사유가 없다고 신호를 버리면 나중에 대사할 것이 남지 않는다.
    const unackedLots = [];
    const unackedSeen = new Set();
    for (let i = 0; i < state.materials.length; i++) {
      const name = (state.materials[i].material_name || "").trim();
      if (!state.lotSuggest || !state.lotSuggest[name]) continue;
      for (let j = 0; j < state.lotCount; j++) {
        const lot = (state.cells[i][j] && state.cells[i][j].lot || "").trim();
        if (!lot) continue;
        const key = lotOverrideKey(name, lot);
        if (key in state.lotOverrides) continue;  // 확인 창을 거쳤다(사유는 선택)
        if (unackedSeen.has(key)) continue;
        if (!(await checkLotRegistered(name, lot))) {
          unackedSeen.add(key);
          const input = document.querySelector(`.cont-cell-lot[data-i="${i}"][data-j="${j}"]`);
          if (input) setErpLotWarn(input, true, "앞 단계 배합 기록에 없는 LOT 입니다.");
          unackedLots.push({ material_name: name, material_lot: lot, reason: "", acknowledged: false });
        }
      }
    }
    // 저장 직전 작업자 확인 — 교대 잊고 앞사람 이름으로 저장되는 것 차단
    // (화면 중앙 저장 확인 창 · '다시 보기'로 닫으면 이 작업의 자동 제안은 끈다)
    // 로트별 한 줄 — 제품 LOT(예정)과 그 로트의 총량. 증량된 로트는 lotTotal(j) 로 그 로트 총량이 나온다.
    const lotNos = await fetchLotPreviews();
    const lotRows = lotNos.map((lot, j) => ({ lot, totalText: `${fmt(lotTotal(j), 2)} g` }));
    if (!(await confirmSaveModal({ product: state.current.recipe.product_name, worker: state.sessionWorker, lots: lotRows }))) { state.saveOfferDismissed = true; return; }
    // 이 저장 시도의 멱등 키 — 성공할 때까지 재사용(재시도 = 같은 요청).
    if (!_saveRequestId) _saveRequestId = newRequestId();
    // 승인된 미등록 LOT 이 저장에 포함되면 사유를 비고 앞에 남긴다(전 로트 공통 비고).
    const overrideNote = buildOverrideNote();

    const lots = [];
    for (let j = 0; j < state.lotCount; j++) {
      lots.push(state.materials.map((m, i) => ({
        material_id: m.material_id,
        material_name: m.material_name,
        material_code: m.material_code,
        ratio: m.ratio,
        theory_amount: theoryFor(i, j),
        actual_amount: Number(state.cells[i][j].actual),
        material_lot: (state.cells[i][j].lot || "").trim() || null,
        manual_entry: state.cells[i][j].manual === true,
        sequence_order: i + 1,
      })));
    }
    const body = {
      recipe_id: state.current.recipe.id,
      product_name: state.current.recipe.product_name,
      ink_name: state.current.recipe.ink_name,
      position: state.current.recipe.position,
      work_date: $("cont-date").value || todayISO(),
      work_time: $("cont-time").value || nowTime(),
      total_amount: state.total,
      scale: $("cont-scale").value.trim() || null,
      note: [overrideNote, buildManualApprovalNote(), $("cont-note").value.trim()].filter(Boolean).join("\n") || null,
      reactor: reactorRaw ? Number(reactorRaw) : null,
      worker_sign: state.workerPad ? state.workerPad.dataUrl() : null,
      // 수기 입력을 책임자 부재로 진행했으면 그 사유(화면 단위 승인이라 전 로트 공통).
      // 서버가 각 로트 기록에 남기고 책임자 확인 전까지 미확인으로 표시한다.
      manual_absence_reason: (state.manualApproved && state.manualApproved.absence_reason) || null,
      // 대사용: 앞 단계 기록에 없는 LOT 진행 기록(사유 선택 + 확인 여부). 확인 창을 거친
      // 건(acknowledged=true)과 거치지 않은 건(false)을 함께 보낸다 — 저장은 막지 않는다.
      lot_overrides: (function () {
        const o = buildLotOverrides().concat(unackedLots);
        return o.length ? o : null;
      })(),
      // 저장 멱등 키 — 응답 유실 후 재시도해도 로트가 두 벌 생기지 않는다.
      request_id: _saveRequestId,
      // 계량 시작 시각 — 그 뒤 반응기 지정이 바뀌어도 계량한 판으로 저장된다(서버 판정).
      weighing_started_at: state.weighingStartedAt || null,
      lots,
    };
    // lotRescale 이 하나라도 있으면 lot_totals 전송(그 로트만 큰 총량).
    // 전부 null 이면 미전송 — 기존 동작(total_amount 만)과 완전 동일(스펙).
    const hasLotRescale = state.lotRescale.some((v) => v && v > 0);
    if (hasLotRescale) {
      body.lot_totals = Array.from({ length: state.lotCount }, (_, j) => lotTotal(j));
    }
    // 증량 승인 이벤트(로트별) — lots 와 평행(인덱스 j = 로트 j). 이벤트 없는 로트는 null.
    // 하나라도 있으면 전송(서버가 로트마다 validate_rescale_events 로 승인 소비·검증·3회 제한).
    // 전부 없으면 미전송 — 기존 동작(rescale 컬럼 기본값 유지)과 완전 동일.
    const hasRescaleEvents = state.lotRescaleEvents.some((e) => e && e.length);
    if (hasRescaleEvents) {
      body.lot_rescale_events = Array.from({ length: state.lotCount }, (_, j) => {
        const e = state.lotRescaleEvents[j];
        return e && e.length ? e : null;
      });
    }
    // 가드·비활성화는 save 가 첫 await 전에 이미 세웠다 — 여기서는 라벨만 바꾼다.
    if (saveBtn) {
      if (!saveBtn.dataset.label) saveBtn.dataset.label = saveBtn.textContent;
      saveBtn.textContent = "저장 중…";
    }
    try {
      const res = await request("/blend/records/continuous", { method: "POST", body });
      _saveRequestId = null;   // 저장 성공 → 다음 회차는 새 멱등 키
      // 저장 성공 → LOT 조회 캐시를 비운다. 방금 저장한 기록으로 '없던' LOT 이 생겼을 수
      // 있다(B-1: 시킨 대로 저장하고 돌아와도 계속 막히던 원인).
      lotCheckCache.clear();
      clearDraft();  // 저장 완료 → 이 작업이 쓰던 임시저장 슬롯만 삭제
      notify(`${res.created}개 로트 저장 완료: ${(res.product_lots || []).join(", ")} · 배합 기록으로 이동합니다.`, "success");
      setTimeout(() => window.location.assign("/status"), 900);
    } catch (e) {
      const msg = (e && e.message) || "";
      // 복구된 초안의 증량 승인(approval_id)은 30분 경과 시 서버(validate_rescale_events)에서
      // 만료된다. 단건 배합(blend.js)의 저장 시점 재인증 전체 플로우는 다중 계량에 아직 없다 —
      // 대신 만료가 확인되면 초과 계량 증량을 다시 승인받도록 명확히 안내한다(간소 정책).
      // 해당 로트의 초과 셀을 다시 확정(Enter/blur)하면 offer→승인 모달이 다시 뜬다.
      if (msg.includes("증량 승인이 유효하지 않습니다")) {
        notify("증량 승인이 만료되었습니다. 초과 계량 증량을 다시 승인받으세요(책임자 재인증 필요). "
          + "해당 로트의 초과 셀 값을 다시 확정하면 승인 창이 다시 뜹니다.", "error big");
        return fail(err, "증량 승인이 만료되었습니다(30분 경과). 초과 계량 증량을 다시 승인받은 뒤 저장하세요. 책임자 재인증 필요.");
      }
      // 실패 시 _saveRequestId 는 유지 — 재저장이 같은 멱등 키로 가서, 첫 요청이 사실
      // 커밋됐다면 서버가 그 로트들을 돌려준다(두 벌 생성 방지).
      fail(err, msg);
      notify(`저장 실패: ${msg}`, "error");   // 폼 한 줄만으로는 놓치기 쉽다
    }
    // 저장 버튼 복구·중복 가드 해제는 save 의 finally 가 담당한다.
  }

  function fail(err, msg) {
    err.textContent = msg;
    err.hidden = false;
  }

  // ── 바인딩/초기화 ───────────────────────────────────────────
  function bind() {
    // 셀 포커스 이동 시 저울 대상 표시 갱신(delegated — 재렌더돼도 유지). tbody 는
    // render 가 innerHTML 만 갈아끼우므로 한 번만 부착한다. focusout 후 새 focusin 이
    // activeElement 를 확정하도록 microtask 로 지연 갱신.
    const matBody = $("cont-mat-body");
    if (matBody) {
      matBody.addEventListener("focusin", updateScaleTargetIndicator);
      matBody.addEventListener("focusout", () => setTimeout(updateScaleTargetIndicator, 0));
    }
    const onRecipePick = () => onRecipeChange().catch((e) => notify(e.message, "error"));
    const recipeSel = $("cont-recipe");
    recipeSel.addEventListener("change", onRecipePick);
    recipeSel.addEventListener("focus", () => { loadRecipes().catch(() => {}); });
    const catSel = $("cont-recipe-cat");
    if (catSel) {
      // 직접 바꾼 분류는 이 화면에 있는 동안 유지한다(작업자 파트 초기값이 다시 덮지 않게).
      catSel.addEventListener("change", () => { state.catTouched = true; populateRecipeSelect(); });
      catSel.addEventListener("focus", () => { loadRecipes().catch(() => {}); });
    }

    $("cont-total").addEventListener("input", () => {
      state.total = Number($("cont-total").value) || 0;
      recomputeTheory();
      refreshTheoryCells();
      updateContTotalLock();  // 실측이 있는 상태에서 총량이 정해지면 그 순간부터 잠근다
      scheduleDraftSave();  // 총 배합량 변경도 임시 저장(복구용)
    });
    // 비고·반응기·저울 변경도 임시 저장에 반영(단건 배합 blend.js 와 동일).
    const noteEl = $("cont-note");
    if (noteEl) noteEl.addEventListener("input", scheduleDraftSave);
    const reactorEl = $("cont-reactor");
    if (reactorEl) {
      reactorEl.addEventListener("change", scheduleDraftSave);
      // 반응기별 판 지정 — 반응기를 고르면 그 반응기의 판으로 자재를 다시 잡는다.
      reactorEl.addEventListener("change", () => {
        onReactorChange().catch((e) => notify(e.message, "error"));
      });
    }
    const scaleEl = $("cont-scale");
    if (scaleEl) scaleEl.addEventListener("input", scheduleDraftSave);
    // 총량 확정(change) 시 — 이미 계량된 셀이 새 이론량 기준으로 초과면 즉시 경고
    $("cont-total").addEventListener("change", warnAllVariance);
    // 기본 배합량 버튼 클릭 → 총량에 채우고 이론량 재산출(배합 화면과 동일 경로).
    $("cont-base-links").addEventListener("click", (ev) => {
      const btn = ev.target.closest(".blend-base-link");
      if (!btn) return;
      const base = Number(btn.dataset.value);
      if (!(base > 0)) return;
      const totalInput = $("cont-total");
      totalInput.value = String(base);
      totalInput.dispatchEvent(new Event("input", { bubbles: true }));
      warnAllVariance();  // 이미 계량된 셀이 새 이론량 기준으로 초과면 즉시 경고
    });

    $("cont-worker").addEventListener("focus", () => { $("cont-worker").value = ""; });
    $("cont-worker").addEventListener("change", async () => {
      const name = $("cont-worker").value.trim();
      if (name && name !== state.sessionWorker) {
        if (!(await switchWorker(name))) $("cont-worker").value = state.sessionWorker;
      }
    });
    $("cont-worker").addEventListener("blur", () => {
      if (!$("cont-worker").value.trim()) $("cont-worker").value = state.sessionWorker;
    });

    $("cont-date").addEventListener("change", () => { updateLotPreview(); scheduleDraftSave(); });
    $("cont-lot-plus").addEventListener("click", () => setLotCount(state.lotCount + 1));
    $("cont-lot-minus").addEventListener("click", () => setLotCount(state.lotCount - 1));
    $("cont-save").addEventListener("click", () => save());

    const extraToggle = $("cont-extra-toggle");
    if (extraToggle) {
      extraToggle.addEventListener("click", () => {
        const box = $("cont-extra");
        const open = box.hidden;
        box.hidden = !open;
        extraToggle.setAttribute("aria-expanded", String(open));
        extraToggle.textContent = (open ? "▾" : "▸") + " 작업시간 · 저울 변경";
      });
    }

    // 레시피 변경 고지 상자 닫기 — 복구 배너는 폐지됐고, 이어서 하기는 "작성 중 배합"에서만.
    const noticeClose = $("cont-draft-notice-close");
    if (noticeClose) noticeClose.addEventListener("click", () => showDraftNotice(""));

    state.workerPad = attachSignaturePad($("cont-worker-sign"));
    const wclr = $("cont-worker-sign-clear");
    if (wclr && state.workerPad) wclr.addEventListener("click", () => state.workerPad.clear());

    // 증량(rescale) 모달 — hidden 속성 토글로만 열고 닫는다(display 직접 지정 금지).
    // [증량 적용]/[그래도 증량]은 즉시 적용하지 않고 책임자 승인 모달로 게이트한다(승인 1회=증량 1회).
    const rescaleApply = $("cont-rescale-apply");
    if (rescaleApply) rescaleApply.addEventListener("click", openContRescaleApproveModal);
    const rescaleCancel = $("cont-rescale-cancel");
    if (rescaleCancel) rescaleCancel.addEventListener("click", () => {
      // 어느 로트의 제안이었는지 먼저 집는다 — pendingContRescale 을 비우면 알 수 없다.
      const lot = state.pendingContRescale ? state.pendingContRescale.j : null;
      state.pendingContRescale = null;
      closeContRescaleModal();
      // 닫기만 하면 초과값이 셀에 남아 다음 초과와 함께 마지막 승인 하나로 뭉뚱그려
      // 재계산된다(배합 화면이 현장 신고로 2026-07-22 에 고친 사고). 단 **그 로트만** 비운다.
      clearOverContActuals(lot);
    });
    const discardForce = $("cont-discard-force");
    if (discardForce) discardForce.addEventListener("click", openContRescaleApproveModal);
    const discardCancel = $("cont-discard-cancel");
    if (discardCancel) discardCancel.addEventListener("click", () => {
      state.pendingContRescale = null;
      closeContDiscardModal();
    });
    // 증량 승인 모달 — [승인](책임자 검증) / [부재로 진행](사유+재확인). Esc/overlay=취소.
    const approveSubmit = $("cont-rescale-approve-submit");
    if (approveSubmit) approveSubmit.addEventListener("click", () => submitContManagerApproval());
    const approvePw = $("cont-rescale-approve-pw");
    if (approvePw) approvePw.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing) return;
      e.preventDefault();
      submitContManagerApproval();
    });
    const absenceSubmit = $("cont-rescale-absence-submit");
    if (absenceSubmit) absenceSubmit.addEventListener("click", submitContAbsenceProceed);
    const approveModal = $("cont-rescale-approve-modal");
    // 바깥 클릭으로는 닫히지 않는다 — 미해소 초과 누적 방지(blend.js 와 동일 정책).
    function dismissContApproveWithReweigh() {
      if (!window.confirm("입력한 초과값을 비우고 다시 계량합니다. 계속할까요?")) return;
      const lot = state.pendingContRescale ? state.pendingContRescale.j : null;
      state.pendingContRescale = null;
      closeContRescaleApproveModal();
      clearOverContActuals(lot);  // 그 로트만 · 다른 로트의 계량값은 건드리지 않는다
    }
    const contReweigh = $("cont-rescale-approve-reweigh");
    if (contReweigh) contReweigh.addEventListener("click", dismissContApproveWithReweigh);
    if (approveModal) approveModal.addEventListener("click", (e) => {
      if (e.target === approveModal) {
        showContApproveError("승인, 부재로 진행, 또는 [다시 계량] 중에서 선택하세요.");
      }
    });
    // 저울 전용 모드 수기 입력 승인 — 요청 버튼/모달 [승인]·[취소]·Enter·Esc.
    const manualReq = $("cont-manual-entry-request-btn");
    if (manualReq) manualReq.addEventListener("click", openManualApproveModal);
    const manualSubmit = $("cont-manual-approve-submit");
    if (manualSubmit) manualSubmit.addEventListener("click", () => submitManualApproval());
    const manualCancel = $("cont-manual-approve-cancel");
    if (manualCancel) manualCancel.addEventListener("click", closeManualApproveModal);
    const manualAbsence = $("cont-manual-absence-submit");
    if (manualAbsence) manualAbsence.addEventListener("click", submitManualAbsence);
    const manualPw = $("cont-manual-approve-pw");
    if (manualPw) manualPw.addEventListener("keydown", (e) => {
      if (e.key !== "Enter" || e.isComposing) return;
      e.preventDefault();
      submitManualApproval();
    });
    const manualModal = $("cont-manual-approve-modal");
    if (manualModal) manualModal.addEventListener("click", (e) => {
      if (e.target === manualModal) closeManualApproveModal();
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && manualModal && !manualModal.hidden) closeManualApproveModal();
    });
    // 저울 상태 선택 모달 — 그림 두 장 중 선택, [취소]/[처음부터 다시 계량]/Esc.
    // 바깥 클릭 봉인(다른 봉인 모달과 동일) — 실수 클릭이 선택을 건너뛰면 안 된다.
    // 부족 컨텍스트(_contScaleStateShortageCell)에서는 [취소]가 없고 Esc 도 닫지 않는다 —
    // 나가는 길은 그림 둘 또는 [처음부터 다시 계량] 뿐이다(blend.js 와 동일 패턴).
    const ssModal = $("cont-scale-state-modal");
    const ssTared = $("cont-scale-state-tared");
    const ssLoaded = $("cont-scale-state-loaded");
    const ssCancel = $("cont-scale-state-cancel");
    const ssReweigh = $("cont-scale-state-reweigh");
    if (ssTared) ssTared.addEventListener("click", () => chooseContScaleState("tared"));
    if (ssLoaded) ssLoaded.addEventListener("click", () => chooseContScaleState("loaded"));
    if (ssCancel) ssCancel.addEventListener("click", closeContScaleStateModal);
    if (ssReweigh) ssReweigh.addEventListener("click", () => {
      // 부족 셀의 실제량 칸으로 돌아가 처음부터 다시 계량하게 한다 — 값은 지우지 않는다
      // (재입력 대기). 칸 포커스+선택으로 재계량을 유도.
      const cell = _contScaleStateShortageCell;
      closeContScaleStateModal();
      if (!cell) return;
      const input = document.querySelector(`.cont-actual[data-i="${cell.i}"][data-j="${cell.j}"]`);
      if (input) { input.focus(); input.select(); }
    });
    if (ssModal) ssModal.addEventListener("click", (e) => {
      if (e.target === ssModal) notify("두 그림 중 하나를 고르거나 아래 버튼을 누르세요.", "warn");
    });
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && ssModal && !ssModal.hidden) {
        if (_contScaleStateShortageCell) {
          notify("두 그림 중 하나를 고르거나 [처음부터 다시 계량]을 누르세요.", "warn");
        } else {
          closeContScaleStateModal();
        }
      }
    });
    // 빠른 사유 태그(증량·수기 부재 공용) — 누르면 사유칸 토글 채움.
    wireReasonTags();
    // 3회 증량 차단 모달 — 확인만.
    const blockClose = $("cont-rescale-block-close");
    if (blockClose) blockClose.addEventListener("click", closeContRescaleBlockModal);
    const blockModal = $("cont-rescale-block-modal");
    document.addEventListener("keydown", (e) => {
      if (e.key !== "Escape") return;
      if (approveModal && !approveModal.hidden) { dismissContApproveWithReweigh(); return; }
      if (blockModal && !blockModal.hidden) { closeContRescaleBlockModal(); return; }
    });
    // LOT 검사 모달 — 공용 컴포넌트(lotModal)가 footer 버튼을 한 번에 묶는다.
    // 화면별 동작만 콜백으로: 'LOT 지우고 다시 입력'의 값 비우기, '계속'의 확인 기록 보관.
    lotModal.bind({
      // 'LOT 지우고 다시 입력' — 명시 선택일 때만 값을 지운다(더 이상 자동 삭제 아님).
      onClear: (input) => {
        const i = Number(input.dataset.i);
        const j = Number(input.dataset.j);
        if (state.cells[i] && state.cells[i][j]) state.cells[i][j].lot = "";
        input.value = "";
        setErpLotWarn(input, false);
        input.focus();
      },
      // '확인했습니다 · 계속' — 그 (자재,LOT) 을 확인 완료로 표시 + 사유(선택) 보관.
      // **사유가 비어 있어도 반드시 기록한다**(대사 신호 보존). 값은 그대로 두고 주황
      // 테두리만 남긴다. 다중 계량은 확인 기록도 임시 저장한다(scheduleDraftSave).
      onProceed: (name, lot, reason, input) => {
        state.lotOverrides[lotOverrideKey(name, lot)] = reason || "";
        if (input) setErpLotWarn(input, true, "앞 단계 배합 기록에 없는 LOT · 확인하고 진행함");
        scheduleDraftSave();
      },
    });
  }

  document.addEventListener("DOMContentLoaded", () => {
    if (!request) { console.error("IRMS core not loaded"); return; }
    state.sessionWorker = lockedWorkerName();
    $("cont-date").value = todayISO();
    $("cont-time").value = nowTime();
    $("cont-lot-count").textContent = String(state.lotCount);
    rebuildLotRescale();   // lotRescale을 초기 lotCount(2)에 맞춰 [null,null]로 초기화
    bind();
    loadRecipes().catch((e) => notify(`레시피 로드 실패: ${e.message}`, "error"));
    // 끊긴 작업은 "작성 중 배합"(/blend/drafts)에서만 이어간다 — 진입 배너는 폐지했다.
    // 그 화면의 [이어서 하기]가 sessionStorage 에 슬롯 id 를 남기고 여기로 보낸다.
    const resumeId = blendDrafts ? blendDrafts.takeResume("cont") : null;
    if (resumeId) restoreDraft(resumeId).catch((e) => notify(e.message, "error"));
    // 작업자 파트로 분류 초기값 — 이어서 하기로 들어온 경우는 복구가 분류를 '전체'로 풀어
    // 복구한 레시피가 반드시 보이게 하므로 건드리지 않는다(blend.js 와 동일).
    loadWorkerNames().then(() => { if (!resumeId) applyWorkerPart(state.sessionWorker); });
    // F12: 초안 복구로 진입(resumeId)이 아니면 본인 초안이 있을 때 안내 + 사이드바 배지.
    // '저장 전' 완료 초안 안내 상자를 띄웠으면 토스트는 생략(안내 중복 금지).
    if (!resumeId) {
      const shown = showUnsavedDrafts();
      notifyDraftCount("cont", { silent: shown });
    }
    const unsavedClose = $("cont-unsaved-drafts-close");
    const unsavedBox = $("cont-unsaved-drafts");
    if (unsavedClose && unsavedBox) unsavedClose.addEventListener("click", () => { unsavedBox.hidden = true; });
    scaleDetectLoop();
    setInterval(pollScaleEvents, 800);
    // 저울 전용 입력 모드 로드(실패 시 false 폴백). 켜져 있으면 실제량 입력칸 잠금.
    loadScaleOnlyInput();
    // 활동 기반 60분 유휴 자동 로그아웃(공용 PC 보안). 만료 시 최종 초안 저장 후 홈(/)으로
    // 이동해 재로그인하면 "작성 중 배합" 화면에서 진행분을 이어서 할 수 있다. 작업자
    // 세션이 있을 때만 무장.
    if (createIdleLogout) {
      state.idleLogout = createIdleLogout({
        // window-guard 로 막힌 중복 창은 서버 세션을 공유하므로, 활동이 없어도
        // 만료시켜 주 창의 진행 중 배합 세션을 로그아웃시키면 안 된다. 다른 공유
        // 상태 경로(저울 폴링·flushDraftNow)와 같이 blendWindowBlocked 를 함께 확인한다.
        isActive: () =>
          Boolean(lockedWorkerName()) &&
          !(window.IRMS && window.IRMS.blendWindowBlocked),
        saveDraft: flushDraftNow,
        request: request,
        notify: notify,
        redirectTo: "/",
      });
      state.idleLogout.arm();
    }
  });
})();
