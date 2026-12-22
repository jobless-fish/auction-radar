// 발주(가상 식당 체인) 화면. 공개 화면(orders.html)은 읽기만 하고,
// 관리자 화면(/admin/)은 같은 그림에 승인·수정·반려 조작을 붙여 api/decide로 보낸다(로그인은 웹 서버가 맡는다).
// 데이터의 글자는 모두 textContent로만 넣는다(innerHTML 없음).
(() => {
  "use strict";
  const A = window.AR;
  const { $, el, table, kpi, won, md, wd, hm, mdhm, ago, until, tag, svg, niceRange, frame, yAxis, noneText, hover } = A;
  const ADMIN = document.body.dataset.admin === "1";
  const URL_DATA = ADMIN ? "api/orders" : "data/orders.json";
  const STATUS = {
    pending: ["승인 대기", "warn"], approved: ["승인", "ok"], edited: ["수정 승인", "ok"],
    rejected: ["반려", "down"], expired: ["만료", "muted"],
  };
  const ACTION = {
    start: "시작", propose: "제안", approve: "승인", edit: "수정 승인", reject: "반려", expire: "만료", legacy: "예전 방식 주문",
    draft: "해설 초안",
  };
  const MACHINE = new Set(["시스템", "가상 점포(시뮬레이션)", "Claude 해설"]);
  // draft: 관리자가 '초안 넣기'를 누른 해설 {key: "제안id:revision", id: 해설 번호}. 결정을 보낼 때 함께 보내 감사 로그에 남긴다
  const state = { data: null, loadedAt: 0, store: null, menu: null, edits: {}, editsFor: null, busy: false, draft: null };

  const kg = (v) => (v === null || v === undefined ? "-" : Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 1 }));
  const pp = (r) => (r === null || r === undefined ? "-" : `${(r * 100).toFixed(1)}%`);
  const ppd = (a, b) => (a === null || b === null || a === undefined || b === undefined ? "-"
    : `${b - a >= 0 ? "+" : "−"}${Math.abs((b - a) * 100).toFixed(1)}%p`);
  const signed = (v) => (v === null || v === undefined ? "-" : `${v > 0 ? "+" : v < 0 ? "−" : "±"}${won(Math.abs(v))}`);
  const dayWd = (d) => (d ? `${md(d)}(${wd(d)})` : "-");
  const storeOf = (d, id) => d.chain.stores.find((s) => s.id === id) || { name: id, area: "" };
  const statusTag = (s) => { const [t, lv] = STATUS[s] || [s, "muted"]; return tag(lv, t); };

  // ---- 머리·요약 ------------------------------------------------------------
  function renderStatus(d, now) {
    if (d.health) A.renderStatus(d, now);
    if (ADMIN) $("fiction-admin").textContent = `관리자 화면 · ${d.me || "?"} 로그인 · 여기서 한 결정은 이름과 함께 감사 로그에 남습니다.`;
  }

  function weightedRatio(menus, key) {
    let c = 0, p = 0;
    for (const m of menus) {
      const w = m.sold7 || 0;
      if (m[key] === null || m[key] === undefined || !w) continue;
      c += m[key] * w; p += m.price * w;
    }
    return p ? c / p : null;
  }

  function renderKpis(d, now) {
    const box = $("kpis");
    const cur = d.current || [];
    const met = d.metrics;
    const menus = d.costs.menus || [];
    const rNow = weightedRatio(menus, "now");
    const rUsual = weightedRatio(menus, "usual");
    const alerts = menus.filter((m) => m.alert).length;
    const totals = cur.map((p) => p.total);
    const known = totals.some((t) => t !== null && t !== undefined);
    const unpriced = [...new Set(cur.flatMap((p) => p.unpriced || []))];
    const sum = totals.reduce((a, t) => a + (t || 0), 0);
    const day = cur[0]?.order_day;
    box.replaceChildren(
      kpi("승인 대기", String(d.pending), "건",
        d.next_deadline ? `마감 ${hm(d.next_deadline)} (${until(d.next_deadline, now)})` : (cur.length ? "오늘 제안은 모두 처리됨" : "아직 제안 없음 · 13시에 냄"),
        d.pending ? "warn" : undefined),
      kpi("이번 제안 금액", cur.length && known ? won(sum) : "-", cur.length && known ? "원" : "",
        cur.length ? `${md(day)} 주문 · 매장 ${cur.length}곳${!known ? " · 경매가 없어 금액 모름" : unpriced.length ? ` · 시세 없는 ${unpriced.length}품목 뺌` : ""}` : "제안이 나오면 보입니다"),
      kpi("메뉴 원가율", rNow === null ? "-" : pp(rNow).replace("%", ""), rNow === null ? "" : "%",
        rNow === null ? "경매가가 들어오면 계산" : `평소 ${pp(rUsual)} · ${ppd(rUsual, rNow)}${alerts ? ` · 경고 ${alerts}개` : ""}`,
        alerts ? "warn" : undefined),
      kpi("승인율 (28일)", met.approve_rate === null ? "-" : String(Math.round(met.approve_rate * 100)), met.approve_rate === null ? "" : "%",
        met.decided ? `결정 ${met.decided}건 · 수정 ${Math.round((met.edit_rate || 0) * 100)}% · 반려 ${met.counts.rejected} · 만료 ${met.counts.expired}`
          : "아직 사람이 결정한 제안 없음"),
      kpi("결품 (28일)", String(met.short_n), "품목·일",
        `모자람 ${kg(met.short_kg)}kg · 폐기 ${kg(met.waste_kg)}kg${met.waste_won ? ` (${won(met.waste_won)}원)` : ""}`,
        met.short_n ? "warn" : undefined),
    );
  }

  // ---- 발주 제안 -------------------------------------------------------------
  function current(d) {
    const cur = d.current || [];
    if (!cur.find((p) => p.store === state.store)) {
      state.store = (cur.find((p) => p.status === "pending") || cur[0] || {}).store || null;
    }
    return cur.find((p) => p.store === state.store) || null;
  }

  function renderSeg(d) {
    const box = $("seg-store");
    box.replaceChildren();
    for (const p of d.current || []) {
      const b = el("button");
      b.type = "button";
      b.setAttribute("role", "tab");
      b.setAttribute("aria-selected", String(p.store === state.store));
      b.append(document.createTextNode(storeOf(d, p.store).name), el("small", "", STATUS[p.status]?.[0] || p.status));
      b.addEventListener("click", () => { state.store = p.store; renderProposal(state.data, A.nowS(), true); renderSeg(state.data); });
      box.append(b);
    }
  }

  function edited(p) {
    if (state.editsFor !== `${p.id}:${p.revision}`) { state.edits = {}; state.editsFor = `${p.id}:${p.revision}`; state.draft = null; }
    return Object.entries(state.edits).filter(([item, v]) => {
      const ln = p.lines.find((l) => l.item === item);
      return ln && Math.abs(Number(v) - ln.suggested) > 1e-9;
    });
  }

  function renderProposal(d, now, force) {
    const p = current(d);
    const tbl = $("tbl-prop");
    // 관리자가 수량을 고치는 중이면 표를 다시 그리지 않는다(입력이 날아가지 않게)
    if (!force && ADMIN && tbl.contains(document.activeElement)) return;
    const meta = $("p-meta");
    meta.replaceChildren();
    $("decide").hidden = true;
    $("draft").hidden = true;
    if (!p) {
      $("p-sub").textContent = "";
      table(tbl, ["품목"], [], "아직 제안이 없습니다. 가상 체인은 수집기의 발주 작업이 처음 돌 때 시작하고, 매일 13시에 제안을 냅니다.");
      $("p-note").textContent = "";
      return;
    }
    const st = storeOf(d, p.store);
    $("p-sub").textContent = `${st.name}(${st.area}) · ${dayWd(p.order_day)} 주문 → ${dayWd(p.deliver_day)} 아침 받음`;
    const pending = p.status === "pending";
    const editable = ADMIN && pending && now < p.deadline_at;
    const items = (k, v) => { const s = el("span", "pm"); s.append(document.createTextNode(`${k} `), el("strong", "", v)); return s; };
    meta.append(statusTag(p.status));
    const totalEl = items("금액", p.total === null || p.total === undefined ? "모름(경매가 없음)" : `${won(p.total)}원`);
    if (p.total !== null && p.unpriced && p.unpriced.length) totalEl.append(document.createTextNode(` (경매가 없는 ${p.unpriced.join("·")} 제외)`));
    meta.append(totalEl);
    if (pending) meta.append(items("마감", `${hm(p.deadline_at)} (${until(p.deadline_at, now)})`));
    meta.append(items("경매가 기준일", p.price_base ? dayWd(p.price_base) : "없음"));
    if (p.decided_by) meta.append(items("결정", `${p.decided_by} · ${mdhm(p.decided_at)}`));
    if (p.note) meta.append(items("사유", p.note));

    const changes = editable ? Object.fromEntries(edited(p)) : {};
    const showAll = editable;
    const shown = p.lines.filter((l) => showAll || l.suggested > 0 || (l.final || 0) > 0);
    const hidden = p.lines.length - shown.length;
    const heads = [
      { t: "품목" }, { t: "지금 재고", num: true }, { t: "받는 날 남을", num: true }, { t: "쓸 양 + 안전", num: true },
      { t: "제안", num: true }, { t: editable ? "승인할 양" : "주문된 양", num: true }, { t: "원/kg", num: true }, { t: "금액", num: true },
    ];
    const priced = p.lines.some((l) => l.unit_price !== null && l.unit_price !== undefined);
    const qtyOf = (l) => Number(state.edits[l.item] ?? l.suggested);
    // 수량을 고치면 그 줄의 금액과 전체 금액을 바로 다시 센다(보내기 전 확인용)
    const retotal = () => {
      if (!editable || !priced) return;
      const sum = p.lines.reduce((a, l) => a + (Number.isFinite(qtyOf(l)) ? qtyOf(l) : 0) * (l.unit_price || 0), 0);
      const strong = totalEl.querySelector("strong");
      strong.textContent = edited(p).length && p.total !== null && p.total !== undefined
        ? `${won(sum)}원 (제안 ${won(p.total)}원)` : `${won(sum)}원`;
    };
    const rows = shown.map((l) => {
      const name = el("span", "item");
      name.append(document.createTextNode(l.item));
      if (l.signal === "up") name.append(el("span", "sig up", "오를 전망"));
      if (l.signal === "down") name.append(el("span", "sig down", "내릴 전망"));
      if (l.signal === "stale") name.append(el("span", "sig muted", "시세 오래됨"));
      name.append(el("span", "why", l.reason));
      let fin;
      let amountEl = null;
      if (editable) {
        const inp = el("input");
        inp.type = "number"; inp.min = "0"; inp.step = String(Math.min(l.pack, 0.5)); inp.inputMode = "decimal";
        inp.value = String(changes[l.item] ?? state.edits[l.item] ?? l.suggested);
        inp.setAttribute("aria-label", `${l.item} 승인할 양(kg)`);
        if (Math.abs(Number(inp.value) - l.suggested) > 1e-9) inp.classList.add("changed");
        inp.addEventListener("input", () => {
          state.edits[l.item] = inp.value;
          inp.classList.toggle("changed", Math.abs(Number(inp.value) - l.suggested) > 1e-9);
          if (amountEl) amountEl.textContent = Number.isFinite(qtyOf(l)) ? won(qtyOf(l) * l.unit_price) : "-";
          retotal();
          updateButtons(p);
        });
        fin = inp;
      } else {
        const ordered = p.status === "approved" || p.status === "edited" ? l.final : p.fallback ? p.fallback.lines[l.item] || 0 : null;
        fin = ordered === null || ordered === undefined ? { t: "-" } : { t: kg(ordered), cls: ordered !== l.suggested ? "diff" : "" };
      }
      const qty = editable ? qtyOf(l) : (l.final ?? l.suggested);
      let amount = l.unit_price === null || l.unit_price === undefined ? "-" : won(qty * l.unit_price);
      if (editable && amount !== "-") { amountEl = el("span", "", amount); amount = amountEl; }
      const r = [name, kg(l.on_hand), kg(l.projected), `${kg(l.need)} + ${kg(l.safety)}${l.extra ? ` + ${kg(l.extra)}` : ""}`,
        { t: kg(l.suggested), cls: l.suggested > 0 ? "strong" : "" }, fin, l.unit_price === null ? "-" : won(l.unit_price), amount];
      return r;
    });
    table(tbl, heads, rows, "주문할 품목이 없습니다(재고로 충분)");
    [...tbl.querySelectorAll("tbody tr")].forEach((tr, i) => { if (shown[i] && shown[i].suggested <= 0) tr.classList.add("zero"); });

    const notes = [];
    if (hidden > 0) notes.push(`나머지 ${hidden}품목은 재고로 충분해 0kg입니다.`);
    if (p.fallback) {
      notes.push(`${STATUS[p.status][0]} 뒤 가상 점포가 예전 방식(지난주 같은 요일 사용량 ×1.3까지)으로 직접 주문했습니다`
        + `${p.fallback.total !== null && p.fallback.total !== undefined ? ` · ${won(p.fallback.total)}원` : ""}. 시스템 제안은 주문되지 않았습니다.`);
    } else if (p.status === "rejected" || p.status === "expired") {
      notes.push("18시 마감 뒤 가상 점포가 예전 방식으로 직접 주문합니다. 시스템 제안은 주문되지 않습니다.");
    }
    if (pending && !ADMIN) notes.push("승인은 관리자 화면(로그인)에서만 합니다. 이 화면은 읽기 전용입니다.");
    notes.push("쓸 양 = 같은 요일 지난 4주 평균(가상 판매) × 레시피, 안전 = 하루 사용량 흔들림의 1.28배, + 뒤 숫자는 가격 신호로 앞당겨 사는 몫.");
    $("p-note").textContent = notes.join(" ");

    if (editable) {
      $("decide").hidden = false;
      renderDraft(d, p);
      retotal();
      updateButtons(p);
    }
  }

  // ---- Claude 해설 초안 (관리자 화면에서만) -------------------------------------
  // '초안 넣기'는 입력칸과 사유만 채운다. 주문은 사람이 승인 버튼을 눌러야 일어난다.
  function renderDraft(d, p) {
    const box = $("draft");
    const dr = (d.drafts || {})[String(p.id)];
    box.replaceChildren();
    if (!dr || dr.revision !== p.revision) return;
    const key = `${p.id}:${p.revision}`;
    const used = state.draft && state.draft.key === key;
    const head = el("div", "dr-head");
    head.append(el("strong", "", `Claude 초안 E${dr.explain}`), el("span", "dr-at", mdhm(dr.at)));
    if (dr.sim) head.append(el("span", "sig muted", "가상 응답"));
    if (used) head.append(tag("ok", "넣음 · 아직 주문 아님"));
    box.append(head);
    if (dr.summary) box.append(el("p", "dr-sum", dr.summary));
    const list = el("ul", "dr-list");
    if (!dr.changes.length) list.append(el("li", "", "고칠 줄 없음: 제안 그대로가 낫다고 봤습니다."));
    dr.changes.forEach((c) => {
      const li = el("li");
      li.append(el("strong", "", c.item), document.createTextNode(` ${kg(c.from)} → `), el("strong", "diff", `${kg(c.qty)}kg`),
        el("span", "why", c.why));
      list.append(li);
    });
    box.append(list);
    const row = el("div", "dr-row");
    const btn = el("button", "btn", used ? "초안 다시 넣기" : "초안 넣기");
    btn.type = "button";
    btn.disabled = state.busy;
    btn.addEventListener("click", () => {
      state.draft = { key, id: dr.explain };
      dr.changes.forEach((c) => { state.edits[c.item] = String(c.qty); });
      const note = $("d-note");
      // 사유칸에는 초안이 든 이유만(초안 번호는 감사 로그가 따로 붙인다). 사람이 고쳐 쓸 수 있다
      const why = dr.changes.length ? dr.changes.map((c) => `${c.item} ${c.why}`).join(" / ") : dr.summary;
      if (!note.value.trim() && why) note.value = why.slice(0, 200);
      renderProposal(state.data, A.nowS(), true);
      msg(`초안 E${dr.explain}을 넣었습니다. 숫자와 사유를 확인한 뒤 승인해야 주문됩니다.`, true);
    });
    row.append(btn, el("span", "hint", "넣기만 합니다. 승인 버튼을 눌러야 주문되고, 결정은 내 이름과 초안 번호로 감사 로그에 남습니다."));
    box.append(row);
    box.hidden = false;
  }

  function updateButtons(p) {
    const ch = edited(p);
    const b = $("btn-approve");
    b.textContent = ch.length ? `수정 승인 (${ch.length}품목 바꿈)` : "승인";
    b.disabled = state.busy;
    $("btn-reject").disabled = state.busy;
    $("btn-reset").disabled = state.busy || (!ch.length && !state.draft);
  }

  function msg(text, ok) {
    const m = $("d-msg");
    m.textContent = text;
    m.className = `d-msg ${ok ? "ok" : "err"}`;
  }

  async function send(action) {
    const d = state.data;
    const p = d && current(d);
    if (!p || state.busy) return;
    const note = $("d-note").value.trim();
    const ch = Object.fromEntries(edited(p).map(([k, v]) => [k, Number(v)]));
    const name = storeOf(d, p.store).name;
    if (action === "reject" && note.length < 2) { msg("반려 사유를 적어 주세요.", false); $("d-note").focus(); return; }
    if (action === "approve" && Object.keys(ch).length && note.length < 2) { msg("수정한 이유를 적어 주세요.", false); $("d-note").focus(); return; }
    if (Object.values(ch).some((v) => !Number.isFinite(v) || v < 0)) { msg("수량은 0 이상의 숫자여야 합니다.", false); return; }
    const what = action === "reject" ? "반려" : Object.keys(ch).length ? `${Object.keys(ch).length}품목을 고쳐서 승인` : "제안 그대로 승인";
    if (!window.confirm(`${name} ${dayWd(p.order_day)} 발주를 ${what}할까요?\n결정은 되돌릴 수 없고, 이름과 함께 감사 로그에 남습니다.`)) return;
    state.busy = true;
    updateButtons(p);
    msg("보내는 중…", true);
    try {
      const r = await fetch("api/decide", {
        method: "POST", cache: "no-store", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          id: p.id, action, revision: p.revision, changes: Object.keys(ch).length ? ch : null, note,
          ...(state.draft && state.draft.key === `${p.id}:${p.revision}` ? { draft: state.draft.id } : {}),
        }),
      });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.error || `요청 실패 (${r.status})`);
      msg(`${name}: ${STATUS[body.status]?.[0] || body.status} 처리했습니다${body.order ? ` · 주문 O${body.order}` : ""}.`, true);
      $("d-note").value = "";
      state.edits = {};
      state.draft = null;
      await load();
    } catch (e) {
      msg(String(e.message || e), false);
    } finally {
      state.busy = false;
      const q = state.data && current(state.data);
      if (q && q.status === "pending") updateButtons(q);
    }
  }

  // ---- 메뉴 원가 -------------------------------------------------------------
  function renderCosts(d) {
    const c = d.costs || { menus: [] };
    const pr = d.prices || { items: {} };
    const days = Object.values(pr.items || {}).map((r) => r.day).filter(Boolean).sort();
    $("c-sub").textContent = days.length ? `경매가 ${dayWd(days[days.length - 1])} · 매입가 = 경매가 × ${d.chain.markup}(가정)` : "경매가 없음";
    const menus = c.menus || [];
    if (!menus.find((m) => m.id === state.menu)) state.menu = (menus.find((m) => m.alert) || menus[0] || {}).id || null;
    const tbl = $("tbl-cost");
    const heads = [{ t: "메뉴" }, { t: "원가 평소→오늘", num: true }, { t: "원가율", num: true },
      { t: "다음 거래일", num: true }, { t: "7일 영향", num: true }, { t: "가장 큰 원인" }];
    const cause = (dr) => {
      const s = el("span", "", dr.item);
      s.append(el("span", "why", `${signed(dr.delta)}원`));
      return s;
    };
    const rows = menus.map((m) => {
      const name = el("span", "item");
      name.append(document.createTextNode(m.name));
      if (m.alert) name.append(el("span", "sig up", "원가 경고"));
      name.append(el("span", "why", `판매가 ${won(m.price)}원`));
      if (m.missing && m.missing.length) name.append(el("span", "why", `${m.missing.join("·")} 빼고 계산(경매가 없음)`));
      if (m.now === null) return [name, "-", "-", "-", "-", "-"];
      const ratio = el("span");
      ratio.append(document.createTextNode(`${pp(m.ratio_usual)} → `), el("strong", "", pp(m.ratio_now)), el("span", "why", ppd(m.ratio_usual, m.ratio_now)));
      const dr = m.drivers[0];
      return [name, `${won(m.usual)} → ${won(m.now)}`, ratio, pp(m.ratio_next),
        m.impact7 === null || m.impact7 === undefined ? "-" : `${signed(m.impact7)}원`,
        dr ? cause(dr) : "-"];
    });
    table(tbl, heads, rows, "경매가가 아직 없어 원가를 계산하지 못했습니다(레시피·판매는 가상 그대로).");
    [...tbl.querySelectorAll("tbody tr")].forEach((tr, i) => {
      const m = menus[i];
      if (!m) return;
      tr.classList.add("row");
      tr.tabIndex = 0;
      if (m.id === state.menu) tr.classList.add("sel");
      const pick = () => { state.menu = m.id; renderCosts(state.data); };
      tr.addEventListener("click", pick);
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });
    renderMenu(d, menus.find((m) => m.id === state.menu));
    $("c-note").textContent = "원가 경고: 오늘 원가율이 평소(직전 7거래일 중앙값으로 계산)보다 "
      + `${Math.round((d.rules.cost_alert || 0.02) * 100)}%p 넘게 높을 때. 7일 영향 = (오늘 원가 − 평소 원가) × 지난 7일 판매 그릇 수(가상).`;
  }

  function renderMenu(d, m) {
    const box = $("chart-ratio");
    $("m-title").textContent = m ? `원가율 추이 · ${m.name}` : "원가율 추이";
    const tr = m ? (d.costs.trend[m.id] || []) : [];
    const M = { l: 46, r: 64, t: 12, b: 24 };
    const f = frame(box, m ? `${m.name} 원가율 추이` : "원가율 추이", M);
    box.append(f.s);
    if (!m || tr.length < 2) {
      noneText(f, M, "경매가가 이틀 넘게 쌓이면 그립니다");
      table($("tbl-ratio"), ["날짜", "원가율"], [], "없음");
    } else {
      const vals = tr.map((p) => p[1]).concat(m.ratio_usual ?? [], m.ratio_next ?? []);
      const [lo, hi, ticks] = niceRange(Math.min(...vals), Math.max(...vals), 4);
      const n = tr.length + (m.ratio_next !== null ? 1 : 0);
      const x = (i) => M.l + (n <= 1 ? 0 : (i / (n - 1)) * f.iw);
      const y = (v) => M.t + f.ih - ((v - lo) / (hi - lo || 1)) * f.ih;
      yAxis(f.s, ticks, y, M, f.W, (v) => `${(v * 100).toFixed(0)}%`);
      if (m.ratio_usual !== null) {
        f.s.append(svg("line", { x1: M.l, x2: f.W - M.r, y1: y(m.ratio_usual), y2: y(m.ratio_usual), class: "usual" }));
        const t = svg("text", { x: f.W - M.r + 6, y: y(m.ratio_usual) + 4, class: "usual-label" });
        t.textContent = `평소 ${pp(m.ratio_usual)}`;
        f.s.append(t);
      }
      const pts = tr.map((p, i) => `${x(i).toFixed(1)},${y(p[1]).toFixed(1)}`);
      f.s.append(svg("polyline", { points: pts.join(" "), class: "line" }));
      const last = tr.length - 1;
      f.s.append(svg("circle", { cx: x(last), cy: y(tr[last][1]), r: 4, class: "pt" }));
      if (m.ratio_next !== null) {
        f.s.append(svg("line", { x1: x(last), y1: y(tr[last][1]), x2: x(last + 1), y2: y(m.ratio_next), class: "line dashed" }));
        f.s.append(svg("circle", { cx: x(last + 1), cy: y(m.ratio_next), r: 4.5, class: "pt live" }));
      }
      // 날짜 눈금: 글자 폭(약 44px)보다 가까운 눈금은 건너뛴다. 끝(마지막 날·다음)이 먼저다.
      const GAP = 48;
      const marks = [];
      if (m.ratio_next !== null) marks.push([x(last + 1), "다음"]);
      marks.push([x(last), md(tr[last][0])]);
      const step = Math.max(1, Math.ceil(tr.length / 6));
      for (let i = last - step; i >= 0; i -= step) marks.push([x(i), md(tr[i][0])]);
      const kept = [];
      for (const [px, label] of marks) {
        if (kept.some(([kx]) => Math.abs(kx - px) < GAP)) continue;
        kept.push([px, label]);
        const t = svg("text", { x: px, y: f.H - 6, "text-anchor": "middle", class: "tick" });
        t.textContent = label;
        f.s.append(t);
      }
      const xs = tr.map((_, i) => x(i)).concat(m.ratio_next !== null ? [x(last + 1)] : []);
      hover(f, M, xs, (i) => {
        if (i >= tr.length) return { x: x(i), y: y(m.ratio_next), text: `다음 거래일(예측)\n원가율 ${pp(m.ratio_next)} · 원가 ${won(m.next)}원` };
        return { x: x(i), y: y(tr[i][1]), text: `${dayWd(tr[i][0])}\n원가율 ${pp(tr[i][1])} · 원가 ${won(tr[i][1] * m.price)}원` };
      });
      table($("tbl-ratio"), ["날짜", { t: "원가율", num: true }, { t: "원가(원)", num: true }],
        tr.map((p) => [dayWd(p[0]), pp(p[1]), won(p[1] * m.price)]).reverse(), "없음");
    }
    // 레시피와 원가 구성
    const items = d.prices.items || {};
    $("m-sub").textContent = m ? `${m.name} · 판매가 ${won(m.price)}원 · 고정 재료비 ${won(m.other)}원` : "";
    const rows = m ? Object.entries(m.recipe).map(([item, g]) => {
      const r = items[item] || {};
      const conv = r.basis && r.basis !== "kg";
      const label = el("span");
      label.append(document.createTextNode(item));
      if (r.note) label.append(el("span", "why", r.note));
      else if (conv) label.append(el("span", "why", `1${r.basis} = ${r.factor ?? "?"}kg로 봄(가정)`));
      const cost = r.price === null || r.price === undefined ? null : (g / 1000) * r.price * d.chain.markup;
      const delta = r.price !== null && r.price !== undefined && r.usual !== null && r.usual !== undefined
        ? (g / 1000) * (r.price - r.usual) * d.chain.markup : null;
      return [label, `${g}g`, r.price === null || r.price === undefined ? "-" : won(r.price),
        r.price === null || r.price === undefined ? "-" : won(r.price * d.chain.markup),
        cost === null ? "-" : won(cost), delta === null ? "-" : `${signed(delta)}원`, r.day ? dayWd(r.day) : "-"];
    }) : [];
    table($("tbl-recipe"), [{ t: "품목" }, { t: "한 그릇", num: true }, { t: "경매가 원/kg", num: true }, { t: "매입가 원/kg", num: true },
      { t: "한 그릇 원가", num: true }, { t: "평소 대비", num: true }, { t: "값의 날", num: true }], rows, "메뉴를 고르세요");
  }

  // ---- 감사 로그·지난 결정·재고·규칙 ------------------------------------------------
  function renderAudit(d) {
    const v = d.verify;
    const sub = $("a-sub");
    sub.replaceChildren(!v.n ? el("span", "", "아직 기록 없음")
      : v.ok ? tag("ok", `해시 사슬 이상 없음 · ${v.n}행 · 마지막 ${v.last}…`)
      : tag("down", `${v.broken_at}번 행에서 해시 사슬이 끊김`));
    const rows = d.audit.map((r) => {
      const who = el("span", MACHINE.has(r.actor) ? "actor sys" : "actor", r.actor);
      const hash = el("span", "hash", r.hash);
      A.withTip(hash, `이 행 ${r.hash}…\n앞 행 ${r.prev}…`);
      return [mdhm(r.at), who, ACTION[r.action] || r.action, r.target || "-", { t: r.text, cls: "wrap" }, hash];
    });
    table($("tbl-audit"), ["시각", "누가", "한 일", "대상", "내용", "해시"], rows, "아직 기록이 없습니다");
  }

  function renderHist(d) {
    const days = [...new Set(d.history.map((h) => h.day))];
    const stores = d.chain.stores;
    const rows = days.map((day) => [dayWd(day), ...stores.map((s) => {
      const h = d.history.find((x) => x.day === day && x.store === s.id);
      if (!h) return "-";
      const t = statusTag(h.status);
      const bits = [];
      if (h.by) bits.push(h.by);
      if (h.mins !== null && h.mins !== undefined) bits.push(`${h.mins}분`);
      if (bits.length) A.withTip(t, bits.join(" · "));
      return t;
    })]);
    table($("tbl-hist"), ["주문일", ...stores.map((s) => s.name.replace("가상 ", ""))], rows, "아직 결정한 제안이 없습니다");
    const c = d.metrics.counts;
    $("h-hint").textContent = `승인 ${c.approved} · 수정 승인 ${c.edited} · 반려 ${c.rejected} · 만료 ${c.expired} · 대기 ${c.pending}`
      + (d.metrics.median_mins !== null ? ` · 제안에서 결정까지 중간 ${Math.round(d.metrics.median_mins)}분` : "");
  }

  function renderStock(d) {
    const stores = d.chain.stores;
    const items = Object.keys(d.chain.items);
    const by = Object.fromEntries(d.stock.map((s) => [s.store, Object.fromEntries(s.items.map((r) => [r.item, r]))]));
    const rows = items.map((item) => {
      const it = d.chain.items[item];
      const name = el("span");
      name.append(document.createTextNode(item), el("span", "why", `보관 ${it.shelf}일 · 포장 ${it.pack}kg`));
      return [name, ...stores.map((s) => {
        const r = by[s.id]?.[item];
        if (!r) return "-";
        const low = r.cover !== null && r.cover < 1;
        const cell = el("span", low ? "cell-warn" : "");
        cell.textContent = `${kg(r.qty)}${r.cover !== null ? ` (${r.cover}일)` : ""}`;
        if (r.soon > 0) cell.append(el("span", "why", `내일까지 기한 ${kg(r.soon)}kg`));
        return cell;
      })];
    });
    table($("tbl-stock"), [{ t: "품목" }, ...stores.map((s) => ({ t: `${s.name.replace("가상 ", "")} · ${s.area}`, num: true }))], rows, "재고 없음");
  }

  function renderRules(d) {
    const r = d.rules;
    const champ = d.prices?.champion_label || "어제 값 그대로";
    const lines = [
      ["제안", `매일 ${r.propose_hour}시(예측이 나온 뒤), 매장마다 내일 아침 받을 양: 같은 요일 지난 4주 평균 사용량 + 안전재고(${r.safety_z}σ) − 받는 날 아침 남을 양, 포장 단위로 올림.`],
      ["가격 신호", `지금 챔피언(${champ}) 예측의 80% 구간이 통째로 +${Math.round(r.signal * 100)}% 위면 보관 기한 안에서 최대 ${r.buy_ahead}일치를 앞당겨 삽니다(예상 아낌이 보관 비용보다 클 때만). 통째로 −${Math.round(r.signal * 100)}% 아래면 안전재고를 절반으로. 기준선이 챔피언이면 신호가 없습니다.`],
      ["사람의 승인", `${r.deadline_hour}시까지 승인(그대로·수정)된 것만 주문이 되어 다음 날 아침 들어옵니다. 수정·반려는 사유가 있어야 하고, 결정은 되돌리지 않습니다.`],
      ["마감 뒤", `결정이 없으면 만료. 반려·만료된 매장은 가상 점포가 예전 방식(지난주 같은 요일 사용량 ×${r.legacy_par}까지 채우기)으로 직접 주문합니다. 시스템 제안은 승인 없이 주문되지 않습니다.`],
      ["가상 설정", `매장 ${d.chain.stores.length}곳·메뉴 ${d.chain.menus.length}개·레시피·판매·재고, 유통 배율 ×${d.chain.markup}, 보관일·포장 단위·경매 단위의 무게(대파 1단 = 1kg 등)는 지어낸 값입니다.`],
    ];
    const box = $("list-rules");
    box.replaceChildren(...lines.map(([h, t]) => {
      const li = el("li");
      const head = el("div", "f-head");
      head.append(el("strong", "", h));
      li.append(head, el("div", "f-text", t));
      return li;
    }));
  }

  function renderFoot(d) {
    $("foot-method").textContent = `${d.costs_at ? `원가 계산 ${mdhm(d.costs_at)} · ` : ""}화면 데이터 ${mdhm(d.generated_at)}.`;
  }

  // ---- 그리기와 불러오기 ------------------------------------------------------------
  function render(d, now, force) {
    renderStatus(d, now);
    renderKpis(d, now);
    current(d);
    renderSeg(d);
    renderProposal(d, now, force);
    renderCosts(d);
    renderAudit(d);
    renderHist(d);
    renderStock(d);
    renderRules(d);
    renderFoot(d);
  }

  async function load() {
    try {
      const r = await fetch(`${URL_DATA}?t=${Date.now()}`, { cache: "no-store", credentials: "same-origin" });
      if (!r.ok) throw new Error(String(r.status));
      state.data = await r.json();
      state.loadedAt = Date.now();
    } catch (e) {
      $("status").dataset.level = "down";
      $("status-text").textContent = ADMIN ? "승인 서버에 닿지 못했습니다(로그인·서비스 확인)" : "화면 데이터를 읽지 못했습니다";
      return;
    }
    try { render(state.data, A.nowS(), false); } catch (e) { console.error(e); }
  }

  if (ADMIN) {
    $("btn-approve").addEventListener("click", () => send("approve"));
    $("btn-reject").addEventListener("click", () => send("reject"));
    $("btn-reset").addEventListener("click", () => {
      state.edits = {};
      state.draft = null;
      if (state.data) renderProposal(state.data, A.nowS(), true);
    });
  }
  load();
  setInterval(load, Math.max(15, A.cadence) * 1000);
  setInterval(() => {
    if (state.data && Date.now() - state.loadedAt > 5000) {
      try { renderStatus(state.data, A.nowS()); renderKpis(state.data, A.nowS()); } catch (e) { console.error(e); }
    }
  }, 10000);
  const redraw = () => { if (state.data) renderMenu(state.data, (state.data.costs.menus || []).find((m) => m.id === state.menu)); };
  window.addEventListener("ar:layout", redraw);
  let rz = 0;
  window.addEventListener("resize", () => {
    clearTimeout(rz);
    rz = setTimeout(redraw, 150);
  });
})();
