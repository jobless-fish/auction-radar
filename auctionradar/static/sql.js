// SQL 분석 화면: 질문마다 답·결과·쿼리·실행 계획, 그리고 같은 답을 내는 방법들의 속도 비교.
(() => {
  "use strict";
  const { $, el, n, mdhm, table, kpi, renderStatus, start } = window.AR;
  let data = null;
  let picked = null;
  let stepNo = null;

  const WORDS = new Set(("SELECT FROM WHERE GROUP BY ORDER HAVING LIMIT WITH RECURSIVE AS JOIN LEFT ON AND OR NOT IN IS NULL EXISTS BETWEEN LIKE CASE WHEN THEN ELSE END " +
    "OVER PARTITION WINDOW ROWS PRECEDING FOLLOWING UNBOUNDED DISTINCT UNION ALL DESC ASC CREATE INDEX CAST INTEGER").split(" "));
  // 글자는 모두 textContent로만 넣는다. 주석·글자값·예약어만 색을 다르게 한다
  function code(box, sql) {
    box.replaceChildren();
    for (const part of sql.split(/(--[^\n]*|'[^']*'|\b[A-Z_]+\b)/)) {
      if (!part) continue;
      const cls = part.startsWith("--") ? "c-note" : part.startsWith("'") ? "c-text" : WORDS.has(part) ? "c-word" : "";
      box.append(cls ? el("span", cls, part) : part);
    }
  }
  const ms = (v) => (v === null || v === undefined ? "-" : v >= 1000 ? `${(v / 1000).toFixed(1)}초` : `${v >= 10 ? Math.round(v) : v}ms`);
  const UNIT = { 값: "원/kg", 평소: "원/kg", 시작전값: "원/kg", 낙찰값: "원/kg", 정산값: "원/kg", 변화율: "%", 전날대비: "%", 누적: "%", 차이: "%", 비중: "%", 누적비중: "%",
    전국대비: "%", 물량비율: "%", 금액억원: "억 원", 물량톤: "톤", 거래: "건", 낙찰: "건", 낙찰건수: "건", 일수: "일" };
  const NAME = { 금액억원: "금액", 물량톤: "물량", 구할: "90%", 시작전값: "시작 전 값", 낙찰건수: "낙찰", 비교한칸: "비교한 칸", A품목수: "A 품목 수", 전체품목수: "전체 품목 수", 싼요일: "싼 요일", 비싼요일: "비싼 요일" };
  const isNum = (v) => typeof v === "number";

  function renderKpis(d) {
    const done = d.queries.filter((q) => q.result && !q.result.error);
    const total = done.reduce((a, q) => a + q.result.ms, 0);
    const t = d.tuning && d.tuning.steps;
    const best = t && Math.min(...t.map((s) => s.ms));
    $("kpis").replaceChildren(
      kpi("실시간 낙찰", n(d.size.trades), "행", "경매 한 건이 한 줄"),
      kpi("정산 자료", n(d.size.settlements), "행", "품목·등급·크기별 하루 값"),
      kpi("분석 쿼리", done.length, `/ ${d.queries.length}개`, done.length ? `모두 돌리는 데 ${ms(total)}` : "차례로 돌리는 중"),
      t ? kpi("속도 개선", `${n(Math.round(t[0].ms / best))}배`, t[0].over ? "넘게" : "", `${ms(t[0].ms)}${t[0].over ? " 넘게" : ""} → ${ms(best)}`) : kpi("속도 개선", "-", "", "아직 재기 전"),
    );
  }

  function renderAsks(d) {
    $("asks").replaceChildren(...d.queries.map((q) => {
      const b = el("button", "ask-row");
      b.type = "button";
      b.setAttribute("aria-pressed", q.id === picked ? "true" : "false");
      b.append(el("strong", "", q.title), el("span", "", q.result ? q.result.answer || q.result.error || "해당하는 품목 없음" : "아직 돌리기 전"));
      b.addEventListener("click", () => { picked = q.id; renderAsks(data); renderQuery(data); window.AR.showPane($("card-query")); });
      return b;
    }));
  }

  function renderQuery(d) {
    const q = d.queries.find((x) => x.id === picked);
    const r = q.result;
    $("q-title").textContent = q.title;
    $("q-question").textContent = q.question;
    $("q-answer").textContent = r ? r.answer || r.error || "해당하는 품목이 없습니다." : "아직 돌리기 전입니다. 10분마다 조금씩 이어서 돌립니다.";
    const cols = r ? r.columns : [];
    const num = cols.map((_, i) => r.rows.some((x) => isNum(x[i])));
    table($("tbl-result"), cols.map((c, i) => ({ t: `${NAME[c] || c}${UNIT[c] ? ` (${UNIT[c]})` : ""}`, num: num[i] })),
      r ? r.rows.map((row) => row.map((v, i) => ({ t: v === null ? "-" : isNum(v) ? n(v) : v, cls: num[i] ? "num" : "" }))) : [], "결과 없음");
    $("q-why").textContent = q.why;
    $("q-tech").replaceChildren(...q.tech.split(/, (?![^(]*\))/).map((t) => el("span", "", t)));
    code($("q-sql"), q.sql);
    $("q-ms").textContent = r ? `${ms(r.ms)} · 기준일 ${r.day} · ${mdhm(r.at)}에 돌림` : "";
    $("q-plan").textContent = r && r.plan.length ? r.plan.join("\n") : "아직 없음";
  }

  function renderTune(d) {
    const t = d.tuning;
    $("t-hint").textContent = t ? `${t.question} · ${t.day} 낙찰 ${n(t.rows)}줄에서 ${n(t.groups)}묶음` : "질문 쿼리를 다 돌린 뒤에 잽니다.";
    const steps = t ? t.steps : [];
    if (stepNo === null || stepNo >= steps.length) stepNo = 0;
    const max = Math.max(1, ...steps.map((s) => s.ms));
    table($("tbl-tune"), ["방법", { t: "걸린 시간", num: true }, "", { t: "처음보다", num: true }], steps.map((s, i) => {
      const b = el("button", "link", s.name);
      b.type = "button";
      b.setAttribute("aria-pressed", i === stepNo ? "true" : "false");
      b.addEventListener("click", () => { stepNo = i; renderTune(data); window.AR.showPane($("card-step")); });
      const bar = el("meter", "speed");
      bar.max = max;
      bar.value = s.ms;
      bar.setAttribute("aria-label", `${s.name} ${ms(s.ms)}`);
      return [b, { t: `${ms(s.ms)}${s.over ? " 넘게" : ""}`, cls: "num" }, bar, { t: i ? `${n(Math.round(steps[0].ms / s.ms))}배${steps[0].over ? " 넘게" : ""} 빠름` : "기준", cls: "num" }];
    }), "아직 재기 전");
    const slow = steps.filter((x) => x.over).map((x) => x.name);
    const made = steps.find((x) => x.setup_ms);
    $("t-note").textContent = !t ? "" : [
      t.same ? `앞의 ${n(t.sample)}줄에서 네 방법의 답이 모두 같은지 확인했습니다.` : "답이 서로 다른 방법이 있어 확인이 필요합니다.",
      slow.length ? `${slow.join("·")}: ${data.limit_s}초를 넘겨 멈췄습니다. 실제 차이는 표보다 큽니다.` : "",
      made ? `셋째부터는 인덱스가 있는 상태이고, 인덱스를 만드는 데 ${ms(made.setup_ms)}가 따로 들었습니다.` : "",
      "세 번 재서 가운데 값입니다(3초를 넘으면 한 번).",
    ].filter(Boolean).join(" ");
    const s = steps[stepNo];
    $("s-title").textContent = s ? s.name : "방법";
    $("s-why").textContent = s ? s.note : "";
    code($("s-sql"), s ? (s.setup ? `${s.setup};\n\n` : "") + s.sql : "");
    $("s-plan").textContent = s ? s.plan.join("\n") : "";
  }

  function render(d, now) {
    data = d;
    if (!d.queries.some((q) => q.id === picked)) picked = d.queries[0].id;
    renderStatus(d, now);
    renderKpis(d);
    renderAsks(d);
    renderQuery(d);
    renderTune(d);
  }
  start({ url: "data/sql.json", render, tick: renderStatus });
})();
