/**
 * 저울 PRINT 이벤트 고르기(selectScaleEvents) — "간혹 저울이 안 먹는다, 껐다 켜면 된다"
 * 검토(2026-12-08)에서 찾은 브라우저 쪽 원인을 잠근다.
 *  - 에이전트(현장 도우미)가 다시 시작하면 번호가 1부터 다시 매겨지는데, 화면은 옛 커서에
 *    머물러 재시작 직후 PRINT 를 못 봤다.
 *  - 연결이 잠깐 끊겼다 붙으면 첫 응답을 통째로 버렸다(그 사이 누른 PRINT 무음 소실).
 */
const test = require("node:test");
const assert = require("node:assert");
const path = require("node:path");

global.window = {};
require(path.join(__dirname, "..", "..", "static", "js", "blend_lib.js"));
const { selectScaleEvents, SCALE_EVENT_FRESH_S } = global.window.IRMS.blendLib;

const ev = (id, at, value = 10) => ({ id, at, value, source: "cas" });

test("페이지 처음 응답은 쌓인 PRINT 를 넣지 않고 커서만 맞춘다", () => {
  const r = selectScaleEvents({ last_id: 5, boot: "A", items: [ev(5, 100)] },
    { last: 0, boot: null, synced: false }, 100);
  assert.deepStrictEqual(r.apply, []);
  assert.deepStrictEqual(r.next, { last: 5, boot: "A", synced: true });
});

test("맞춘 뒤에는 새 PRINT 를 넣는다", () => {
  const r = selectScaleEvents({ last_id: 6, boot: "A", items: [ev(6, 100)] },
    { last: 5, boot: "A", synced: true }, 101);
  assert.strictEqual(r.apply.length, 1);
  assert.strictEqual(r.next.last, 6);
});

test("에이전트가 다시 시작하면 커서를 0으로 돌려 다시 받는다", () => {
  // 옛 커서 57, 재시작 뒤 번호는 2까지. after=57 로는 아무것도 안 온다.
  const r = selectScaleEvents({ last_id: 2, boot: "B", items: [] },
    { last: 57, boot: "A", synced: true }, 200);
  assert.strictEqual(r.refetch, true);
  assert.deepStrictEqual(r.next, { last: 0, boot: "B", synced: true });
  // 다시 받은 응답의 최근 PRINT 는 들어간다.
  const r2 = selectScaleEvents({ last_id: 2, boot: "B", items: [ev(1, 195), ev(2, 199)] }, r.next, 200);
  assert.deepStrictEqual(r2.apply.map((e) => e.id), [1, 2]);
});

test("연결이 끊긴 사이 오래된 PRINT 는 넣지 않고 개수만 센다", () => {
  const now = 1000;
  const r = selectScaleEvents(
    { last_id: 3, boot: "A", items: [ev(2, now - SCALE_EVENT_FRESH_S - 5), ev(3, now - 2)] },
    { last: 1, boot: "A", synced: true }, now);
  assert.deepStrictEqual(r.apply.map((e) => e.id), [3]);
  assert.strictEqual(r.stale, 1);
});

test("구버전 에이전트(boot·at 없음)도 종전처럼 동작하고, 재시작은 번호로 알아챈다", () => {
  const ok = selectScaleEvents({ last_id: 8, items: [ev(8)] }, { last: 7, boot: null, synced: true }, 0);
  assert.strictEqual(ok.apply.length, 1);
  const restarted = selectScaleEvents({ last_id: 1, items: [] }, { last: 7, boot: null, synced: true }, 0);
  assert.strictEqual(restarted.refetch, true);
  assert.strictEqual(restarted.next.synced, false, "at 이 없으니 재시작 뒤 첫 응답은 안전하게 버린다");
});

test("두 화면 모두 공용 규칙(takeScaleEvents→selectScaleEvents)을 쓰고 끊기면 빨리 다시 찾는다", () => {
  const fs = require("node:fs");
  const SRC = path.join(__dirname, "..", "..", "static", "js");
  for (const f of ["blend.js", "blend_continuous.js"]) {
    const src = fs.readFileSync(path.join(SRC, f), "utf8");
    assert.match(src, /selectScaleEvents\(/, `${f}: 공용 규칙을 써야 한다`);
    assert.match(src, /scaleDetectLoop\(\)/, `${f}: 연결 확인은 상태에 따라 간격을 바꾸는 루프여야 한다`);
    assert.doesNotMatch(src, /setInterval\(detectScale,\s*30000\)/, `${f}: 30초 고정 확인이 남아 있다`);
    assert.doesNotMatch(src, /if \(!state\.scaleReady\) \{ scaleEventSynced = false/,
      `${f}: 연결 공백 뒤 첫 응답을 통째로 버리는 옛 분기가 남아 있다`);
  }
});

test("이벤트 폴링이 끊김을 알면 다음 연결 확인을 3초 뒤로 당긴다", () => {
  const fs = require("node:fs");
  const SRC = path.join(__dirname, "..", "..", "static", "js");
  for (const f of ["blend.js", "blend_continuous.js"]) {
    const src = fs.readFileSync(path.join(SRC, f), "utf8");
    assert.match(src, /function markScaleLost\(\)[\s\S]{0,200}scheduleScaleDetect\(3000\)/,
      `${f}: 끊김을 안 뒤에도 30초 뒤 확인을 기다리면 다시 붙어도 30초 동안 PRINT 를 못 받는다`);
  }
});
