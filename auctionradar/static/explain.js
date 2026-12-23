// Claude 해설 화면 (data/explain.json). 데이터의 글자는 모두 textContent로만 넣는다(innerHTML 없음).
(() => {
  "use strict";
  const A = window.AR;
  const { $, el, table, kpi, hm, mdhm, ago, tag, withTip, start } = A;
  const KIND = {
    market: "시장", price: "시세", forecast: "예측", model: "예측 모델", alarm: "경보", health: "수집 상태",
    cost: "메뉴 원가 · 가상", proposal: "발주 제안 · 가상", line: "제안 줄 · 가상", stock: "재고 · 가상", ops: "운영 · 가상",
  };
  const STATE = {
    no_key: ["꺼짐", "muted"], waiting: ["기다림", "muted"], same: ["보낼 것 없음", "muted"], capped: ["오늘 상한", "warn"],
    sending: ["보내는 중", "warn"], ok: ["완료", "ok"], refused: ["거절", "warn"], invalid: ["답 형식 오류", "down"], error: ["보내기 실패", "down"],
  };
  const PSTATUS = { pending: ["승인 대기", "warn"], approved: ["승인", "ok"], edited: ["수정 승인", "ok"], rejected: ["반려", "down"], expired: ["만료", "muted"] };
  const kg = (v) => (v === null || v === undefined ? "-" : Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 1 }));
  const usd = (v) => (v === null || v === undefined ? "-" : v === 0 ? "$0" : `$${Number(v).toFixed(v < 1 ? 3 : 2)}`);
  let facts = {};
  const ORDERS = !!$("x-stores"); // 발주를 숨기면 초안과 발주 근거를 함께 감춘다
  const ORDER_KIND = ["proposal", "line", "stock"];

  // ---- 근거 칩: 누르면 근거 표의 그 줄로 ------------------------------------------------
  function chips(refs) {
    const box = el("span", "chips");
    (refs || []).forEach((r) => {
      const b = el("button", "chip", r);
      b.type = "button";
      b.setAttribute("aria-label", `근거 ${r} 보기`);
      if (facts[r]) withTip(b, `${r} · ${KIND[facts[r].kind] || facts[r].kind}\n${facts[r].text}`);
      b.addEventListener("click", () => pick(r));
      box.append(b);
    });
    return box;
  }
  function pick(id) {
    const tr = document.querySelector(`#tbl-facts tr[data-id="${CSS.escape(id)}"]`);
    if (!tr) return;
    document.querySelectorAll("#tbl-facts tr.hl").forEach((x) => x.classList.remove("hl"));
    tr.classList.add("hl");
    A.showPane($("card-facts"));
    tr.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  // ---- 요약 ------------------------------------------------------------------------
  function renderKpis(d, now) {
    const box = $("kpis");
    box.replaceChildren();
    const st = d.state || { status: "waiting", text: "아직 한 번도 돌지 않았습니다" };
    const [label, lv] = STATE[st.status] || [st.status, "muted"];
    box.append(kpi("해설 상태", label, "", st.text, lv === "down" ? "down" : lv === "warn" ? "warn" : undefined));
    const L = d.latest;
    box.append(kpi("마지막으로 보낸 때", L ? hm(L.at) : "-", "", L ? `${ago(L.at, now)} · ${L.status_label}${L.sim ? " · 가상 응답" : ""}` : "아직 보낸 적 없음"));
    const c = d.current;
    const m = d.metrics;
    box.append(kpi("검증 통과", c ? `${c.passed}/${c.total}` : "-", "문장",
      m.total ? `30일 ${Math.round((m.passed / m.total) * 100)}% 통과 · ${m.total - m.passed}개 뺌` : "아직 없음",
      c && c.passed < c.total ? "warn" : undefined));
    if (ORDERS) box.append(kpi("발주 초안", c ? String(c.changes) : "-", "줄", `30일 초안 ${m.offered}줄 · 사람이 참고한 결정 ${m.used}건`));
    box.append(kpi("비용(추정, 30일)", usd(m.cost), "", `${m.calls}번 보냄 · 거절 ${m.refused} · 실패 ${m.error + m.invalid} · 대체 모델 ${m.fallback}`));
  }

  // ---- 오늘의 해설 ------------------------------------------------------------------
  function renderMain(d, now) {
    const c = d.current;
    $("sim-banner").hidden = !(c && c.sim);
    const pts = $("x-points");
    pts.replaceChildren();
    if (ORDERS) $("x-stores").replaceChildren();
    $("x-caveats").replaceChildren();
    $("tbl-dropped").replaceChildren();
    if (!c) {
      $("x-sub").textContent = "";
      $("x-head").textContent = "아직 해설이 없습니다.";
      pts.append(el("li", "empty", d.state ? d.state.text : "해설 서비스가 아직 돌지 않았습니다."));
      $("x-dropped").hidden = true;
      $("x-cav-title").hidden = true;
      return;
    }
    const k = c.checked;
    $("x-sub").textContent = `E${c.id} · ${mdhm(c.at)} · ${c.served || c.model}${c.fallback ? " (대체 모델)" : ""}${c.sim ? " · 가상 응답" : ""}`;
    $("x-head").textContent = k.headline || "(제목은 검증에서 뺐습니다)";
    if (!k.points.length) pts.append(el("li", "empty", "통과한 문장이 없습니다."));
    k.points.filter((p) => ORDERS || !p.refs.some((r) => facts[r] && ORDER_KIND.includes(facts[r].kind))).forEach((p) => {
      const li = el("li", `pt ${p.kind}`);
      li.append(el("span", `kind ${p.kind}`, p.kind === "fact" ? "사실" : "추정"), el("span", "pt-text", p.text), chips(p.refs));
      pts.append(li);
    });

    const stores = $("x-stores") || el("div");
    if (!k.stores.length) stores.append(el("p", "note", "승인 대기 중인 발주 제안이 없어 초안이 없습니다."));
    k.stores.forEach((s) => {
      const box = el("div", "store");
      const head = el("div", "st-head");
      const [pl, plv] = PSTATUS[s.now_status] || [s.now_label || "-", "muted"];
      head.append(el("strong", "", `${s.proposal} ${s.store_name}`), tag(plv, `지금 ${pl}`));
      if (s.decided_by) head.append(el("span", "by", `${s.decided_by} 결정`));
      if (s.used) head.append(tag("ok", "초안을 보고 결정함"));
      box.append(head);
      const sum = el("p", "st-sum");
      sum.append(el("span", "", s.summary || "(풀이는 검증에서 뺐습니다)"));
      if (s.refs && s.refs.length) sum.append(chips(s.refs));
      box.append(sum);
      if (s.changes.length) {
        const tbl = el("table", "tbl drafts");
        table(tbl, [{ t: "품목" }, { t: "제안", num: true }, { t: "초안", num: true }, { t: "한도", num: true }, { t: "이유" }],
          s.changes.map((ch) => {
            const why = el("span", "why");
            why.append(el("span", "", ch.why), chips(ch.refs));
            return [ch.item, `${kg(ch.from)}kg`, { t: `${kg(ch.qty)}kg`, cls: "diff" }, `0~${kg(ch.cap)}`, why];
          }));
        box.append(tbl);
      } else {
        box.append(el("p", "note", "고칠 줄 없음: 제안 그대로가 낫다고 봤습니다."));
      }
      stores.append(box);
    });

    const caveats = k.caveats.filter((t) => ORDERS || !/발주|제안|승인/.test(t));
    $("x-cav-title").hidden = !caveats.length;
    caveats.forEach((t) => $("x-caveats").append(el("li", "", t)));

    $("x-dropped").hidden = false;
    $("x-dropped-sum").textContent = `검증에서 뺀 문장 ${k.dropped.length}개`;
    table($("tbl-dropped"), [{ t: "어디" }, { t: "뺀 까닭" }, { t: "문장", cls: "wrap" }],
      k.dropped.map((x) => [x.where, { t: x.why, cls: "cell-warn" }, { t: x.text || "-", cls: "wrap" }]), "뺀 문장이 없습니다");
  }

  function renderFacts(d) {
    const c = d.current;
    facts = {};
    const sent = c ? c.facts : [];
    sent.forEach((f) => { facts[f.id] = f; });
    const list = sent.filter((f) => ORDERS || !ORDER_KIND.includes(f.kind));
    const used = new Map();
    if (c) {
      const k = c.checked;
      const all = [...k.points.flatMap((p) => p.refs), ...(ORDERS ? k.stores : []).flatMap((s) => [...s.refs, ...s.changes.flatMap((x) => x.refs)])];
      all.forEach((r) => used.set(r, (used.get(r) || 0) + 1));
    }
    $("f-sub").textContent = c ? `${list.length}개 · 해설에 쓴 것 ${used.size}개${sent.length > list.length ? ` · 숨겨 둔 발주 기능의 근거 ${sent.length - list.length}개는 뺌` : ""}` : "";
    const tbl = $("tbl-facts");
    table(tbl, [{ t: "번호" }, { t: "종류" }, { t: "내용", cls: "wrap" }],
      list.map((f) => [{ t: f.id, cls: used.has(f.id) ? "fid used" : "fid" }, KIND[f.kind] || f.kind, { t: f.text, cls: "wrap" }]),
      "아직 보낸 근거가 없습니다");
    [...tbl.querySelectorAll("tbody tr")].forEach((tr, i) => { if (list[i]) tr.dataset.id = list[i].id; });
  }

  function renderHist(d) {
    table($("tbl-hist"), [
      { t: "번호" }, { t: "보낸 때" }, { t: "결과" }, { t: "답한 모델" }, { t: "문장 통과", num: true }, ...(ORDERS ? [{ t: "초안", num: true }] : []),
      { t: "토큰(입력·출력)", num: true }, { t: "비용", num: true }, { t: "걸린 시간", num: true },
    ], d.history.map((h) => {
      const [, lv] = STATE[h.status] || ["", "muted"];
      const res = el("span");
      res.append(tag(lv, h.status_label));
      if (h.sim) res.append(el("span", "sig muted", "가상 응답"));
      if (h.fallback) res.append(el("span", "sig muted", "대체 모델"));
      if (h.error) withTip(res, h.error);
      return [`E${h.id}`, mdhm(h.at), res, h.served || "-", h.total ? `${h.passed}/${h.total}` : "-", ...(ORDERS ? [h.changes ?? "-"] : []),
        h.usage ? `${A.n(h.usage.input)} · ${A.n(h.usage.output)}` : "-", usd(h.cost), h.ms ? A.sec(h.ms) : "-"];
    }), "아직 보낸 적이 없습니다");
  }

  function renderRules(d) {
    const g = d.config;
    const rules = [
      ["언제 보내나", `하루 한 번. ${g.start_hour}시(거래일 마감) 뒤, 그날 ${ORDERS ? "발주 제안이 나오면" : "값 계산이 끝나면"}(늦어도 ${g.wait_until}시) 보냅니다. 근거가 지난 해설과 같으면 보내지 않고, 실패해도 하루 ${g.daily_max}번을 넘기지 않습니다.`],
      ["무엇을 보내나", "시세·예측·메뉴 원가·발주 제안·재고·수집 상태에서 뽑은 숫자 문장(근거 숫자 표)만 보냅니다. 사람이 쓴 메모, 인증키, 기사 제목은 보내지 않습니다."],
      ["모델", `${g.model} · 노력(effort) ${g.effort} · 답은 정해진 JSON 모양(구조화 출력)으로 받습니다. 정책상 거절하면 서버 쪽 대체 모델이 이어 받고, 그래도 거절하면 '거절'로 남깁니다.`],
      ["검증", `문장마다 근거 번호가 실제로 있는지, 문장 속 숫자가 그 근거에 적힌 숫자인지(반올림만 허용) 코드가 다시 봅니다. ${ORDERS ? "발주 초안은 승인 대기 제안의 품목인지, 수정 한도 안인지, 포장 단위의 배수인지 봅니다. " : ""}못 지나간 것은 '검증에서 뺀 문장'에 남깁니다.`],
      ORDERS && ["실행", "해설은 아무것도 실행하지 않습니다. 관리자가 승인 화면에서 '초안 넣기'를 누르면 입력칸만 채워지고, 사유를 확인해 승인 버튼을 눌러야 주문이 됩니다. 그 결정은 사람 이름과 초안 번호와 함께 감사 로그에 남습니다."],
      ["비용", g.prices ? `공개 단가 입력 $${g.prices[0]}/백만 토큰 · 출력 $${g.prices[1]}/백만 토큰으로 셈한 추정입니다.` : "단가표에 없는 모델이라 비용을 셈하지 않습니다."],
    ];
    $("list-rules").replaceChildren(...rules.filter(Boolean).map(([h, t]) => {
      const li = el("li");
      const head = el("div", "f-head");
      head.append(el("strong", "", h));
      li.append(head, el("div", "f-text", t));
      return li;
    }));
    $("foot-method").textContent = `화면 데이터 ${mdhm(d.generated_at)}.`;
  }

  function render(d, now) {
    if (d.health) A.renderStatus(d, now);
    renderFacts(d);
    renderKpis(d, now);
    renderMain(d, now);
    renderHist(d);
    renderRules(d);
  }

  start({
    url: "data/explain.json",
    render,
    tick: (d, now) => { if (d.health) A.renderStatus(d, now); renderKpis(d, now); },
  });
})();
