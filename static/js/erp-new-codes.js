/**
 * ERP 새 품목 — 자재 관리 품목코드 탭 맨 위 패널(책임자 전용, 2026-12-11).
 *
 * ERP 재고 파일에 나왔는데 품목 마스터·자재 어디에도 없는 원재료 코드를 보여 준다.
 * 마스터에는 있지만 자재로 등록한 적 없는 코드는 접힌 '미등록 품목'에 따로 보여 준다(2026-12-17).
 *   [등록] 아래 빠른 지정 바에 ERP 품목명과 코드를 채우고 이름 칸에 커서를 둔다.
 *          이름을 확인·수정한 뒤 [지정]을 누르는 것은 사람이다(이름 추측 없음).
 *   [무시] 레시피에 안 쓰는 품목. 접힌 '무시한 품목'에서 되돌릴 수 있다.
 * 자재·코드가 바뀌면 item-codes.js 가 irms:materials-changed 를 쏘고, 여기서 다시 읽는다.
 * /materials?assign=CODE 로 들어오면(배너의 [등록]) 그 코드를 바로 채운다.
 */
(function () {
  "use strict";
  const IRMS = (window.IRMS = window.IRMS || {});
  const esc = (v) => String(v == null ? "" : v).replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const num = (v) => {
    const n = Number(v);
    return Number.isFinite(n) ? n.toLocaleString("ko-KR", { maximumFractionDigits: 3 }) : "-";
  };
  const when = (iso) => {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return "";
    const p = (n) => String(n).padStart(2, "0");
    return `${d.getMonth() + 1}/${d.getDate()} ${p(d.getHours())}:${p(d.getMinutes())}`;
  };

  let pendingAssign = new URLSearchParams(window.location.search).get("assign");
  let lastItems = [];
  let loading = null;

  function fillQuickAssign(code, name) {
    const nameEl = document.getElementById("codes-quick-name");
    const codeEl = document.getElementById("codes-quick-code");
    if (!nameEl || !codeEl) return;
    nameEl.value = name || "";
    codeEl.value = code || "";
    nameEl.scrollIntoView({ block: "center", behavior: "smooth" });
    nameEl.focus();
    nameEl.select();
    IRMS.notify(`${code} · 자재명을 확인하고 [지정]을 누르세요.`, "info");
  }

  function render(data) {
    const panel = document.getElementById("erp-new-panel");
    if (!panel) return;
    const items = (data && data.items) || [];
    const ignored = (data && data.ignored) || [];
    const unreg = (data && data.unregistered) || [];
    lastItems = items.concat(unreg);
    panel.hidden = !items.length && !ignored.length && !unreg.length;
    if (panel.hidden) return;

    document.getElementById("erp-new-file").textContent = data.file_name ? `기준 ${data.file_name}` : "";
    document.getElementById("erp-new-list").hidden = !items.length;
    document.getElementById("erp-new-body").innerHTML = items.map((i) => `
      <tr data-code="${esc(i.code)}">
        <td class="code-cell"><span class="code-value">${esc(i.code)}</span></td>
        <td>${esc(i.name)}</td>
        <td class="num">${esc(i.lots)}</td>
        <td class="num">${num(i.stock)}</td>
        <td class="action-cell">
          <button class="btn btn-sm accent erp-new-assign" type="button">등록</button>
          <button class="btn btn-sm erp-new-ignore" type="button">무시</button>
        </td>
      </tr>`).join("");

    const unregBox = document.getElementById("erp-unreg");
    if (unregBox) {
      unregBox.hidden = !unreg.length;
      document.getElementById("erp-unreg-count").textContent = String(unreg.length);
      document.getElementById("erp-unreg-body").innerHTML = unreg.map((i) => `
      <tr data-code="${esc(i.code)}">
        <td class="code-cell"><span class="code-value">${esc(i.code)}</span></td>
        <td>${esc(i.name)}</td>
        <td class="num">${esc(i.lots)}</td>
        <td class="num">${num(i.stock)}</td>
        <td class="action-cell">
          <button class="btn btn-sm accent erp-new-assign" type="button">등록</button>
          <button class="btn btn-sm erp-new-ignore" type="button">무시</button>
        </td>
      </tr>`).join("");
    }

    const box = document.getElementById("erp-new-ignored");
    box.hidden = !ignored.length;
    document.getElementById("erp-new-ignored-count").textContent = String(ignored.length);
    document.getElementById("erp-new-ignored-body").innerHTML = ignored.map((r) => `
      <tr data-code="${esc(r.code)}">
        <td class="code-cell"><span class="code-value">${esc(r.code)}</span></td>
        <td>${esc(r.name)}</td>
        <td>${esc([r.ignored_by, when(r.ignored_at)].filter(Boolean).join(" · "))}</td>
        <td class="action-cell"><button class="btn btn-sm erp-new-unignore" type="button">되돌리기</button></td>
      </tr>`).join("");
  }

  async function load() {
    if (!document.getElementById("erp-new-panel") || !IRMS._core) return;
    if (loading) return loading;
    loading = IRMS._core.request("/item-codes/erp-new")
      .then((data) => {
        render(data);
        if (pendingAssign) {
          const code = pendingAssign.trim().toUpperCase();
          pendingAssign = null;
          const hit = lastItems.find((i) => i.code === code);
          // 목록에 없는 코드(이미 등록됐거나 Recipe-Intake 가 알려 준 코드)도 코드만은 채워 준다.
          fillQuickAssign(code, hit ? hit.name : "");
        }
      })
      .catch(() => { /* 조용히 · 아래 품목코드 표는 그대로 쓸 수 있다 */ })
      .finally(() => { loading = null; });
    return loading;
  }

  async function ignore(code, name) {
    try {
      await IRMS._core.request("/item-codes/erp-new/ignore", { method: "POST", body: { code, name } });
      IRMS.notify(`${code} · 무시 목록에 넣었습니다.`, "success");
      load();
    } catch (err) {
      IRMS.notify(`무시 실패: ${err.message}`, "error");
    }
  }

  async function unignore(code) {
    try {
      await IRMS._core.request(`/item-codes/erp-new/ignore/${encodeURIComponent(code)}`, { method: "DELETE" });
      IRMS.notify(`${code} · 목록에 되돌렸습니다.`, "success");
      load();
    } catch (err) {
      IRMS.notify(`되돌리기 실패: ${err.message}`, "error");
    }
  }

  document.addEventListener("irms:materials-changed", () => { load(); });
  document.addEventListener("DOMContentLoaded", () => {
    const panel = document.getElementById("erp-new-panel");
    if (!panel) return;
    panel.addEventListener("click", (e) => {
      const btn = e.target.closest("button");
      const row = btn && btn.closest("tr[data-code]");
      if (!row) return;
      const code = row.dataset.code;
      if (btn.classList.contains("erp-new-assign")) {
        const hit = lastItems.find((i) => i.code === code);
        fillQuickAssign(code, hit ? hit.name : "");
      } else if (btn.classList.contains("erp-new-ignore")) {
        const hit = lastItems.find((i) => i.code === code);
        ignore(code, hit ? hit.name : "");
      } else if (btn.classList.contains("erp-new-unignore")) {
        unignore(code);
      }
    });
    load();
  });
})();
