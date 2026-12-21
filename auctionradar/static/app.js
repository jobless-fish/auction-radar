// auction-radar 운영 화면. data/ops.json을 읽어 그린다 (서버가 1분마다 새로 만든다).
// 데이터의 글자는 모두 textContent로만 넣는다(innerHTML 없음). 외부 자원은 쓰지 않는다.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  const cadence = Number(document.querySelector('meta[name="ar-cadence"]')?.content || 60);
  let data = null;
  let loadedAt = 0;

  const STATE = {
    ok: "정상", running: "수집 중", backoff: "간격 늘림", hold: "쉬는 중", nokey: "인증키 없음",
    stopped: "멈춤", starting: "시작 중",
  };

  // ---- 작은 도구 ---------------------------------------------------------
  const kst = new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", hour: "2-digit", minute: "2-digit", hour12: false });
  const kstDay = new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", month: "2-digit", day: "2-digit" });
  const hm = (t) => (t ? kst.format(new Date(t * 1000)) : "-");
  const mdhm = (t) => (t ? `${kstDay.format(new Date(t * 1000)).replace(/\.\s?/g, "-").replace(/-$/, "")} ${hm(t)}` : "-");
  const n = (v) => (v === null || v === undefined ? "-" : Number(v).toLocaleString("ko-KR"));
  const nowS = () => Math.floor(Date.now() / 1000);
  function ago(t, now) {
    if (!t) return "-";
    const d = Math.max(0, now - t);
    if (d < 60) return `${d}초 전`;
    if (d < 3600) return `${Math.floor(d / 60)}분 전`;
    if (d < 86400 * 2) return `${Math.floor(d / 3600)}시간 ${Math.floor((d % 3600) / 60)}분 전`;
    return `${Math.floor(d / 86400)}일 전`;
  }
  function until(t, now) {
    if (!t) return "-";
    const d = t - now;
    if (d <= 5) return "곧";
    if (d < 3600) return `${Math.ceil(d / 60)}분 뒤`;
    return `${Math.floor(d / 3600)}시간 ${Math.floor((d % 3600) / 60)}분 뒤`;
  }
  const sec = (ms) => (ms === null || ms === undefined ? "-" : `${(ms / 1000).toFixed(1)}초`);

  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  }
  function tag(level, text) { return el("span", `tag ${level}`, text); }

  // rows: [[cell, ...]], cell = 글자 | Node | {t, cls}
  function table(tbl, heads, rows, emptyText) {
    tbl.replaceChildren();
    const thead = el("thead");
    const tr = el("tr");
    heads.forEach((h) => {
      const th = el("th", h.num ? "num" : "", h.t ?? h);
      tr.append(th);
    });
    thead.append(tr);
    const tbody = el("tbody");
    if (!rows.length) {
      const r = el("tr");
      const td = el("td", "empty", emptyText || "아직 없음");
      td.colSpan = heads.length;
      r.append(td);
      tbody.append(r);
    }
    rows.forEach((row) => {
      const r = el("tr");
      row.forEach((c, i) => {
        const td = el("td", heads[i]?.num ? "num" : "");
        if (c instanceof Node) td.append(c);
        else if (c && typeof c === "object") { td.textContent = c.t ?? ""; if (c.cls) td.classList.add(...c.cls.split(" ")); }
        else td.textContent = c ?? "";
        r.append(td);
      });
      tbody.append(r);
    });
    tbl.append(thead, tbody);
  }

  // ---- 말풍선 -----------------------------------------------------------
  const tip = $("tip");
  function showTip(e, text) {
    tip.textContent = text;
    tip.hidden = false;
    moveTip(e);
  }
  function moveTip(e) {
    const pad = 14;
    const w = tip.offsetWidth, h = tip.offsetHeight;
    let x = e.clientX + pad, y = e.clientY + pad;
    if (x + w > window.innerWidth - 8) x = e.clientX - w - pad;
    if (y + h > window.innerHeight - 8) y = e.clientY - h - pad;
    tip.style.left = `${x}px`;
    tip.style.top = `${y}px`;
  }
  function hideTip() { tip.hidden = true; }
  function withTip(node, text) {
    node.addEventListener("mouseenter", (e) => showTip(e, text));
    node.addEventListener("mousemove", moveTip);
    node.addEventListener("mouseleave", hideTip);
  }

  // ---- 막대그래프 (한 축, 위만 둥근 막대, 쌓으면 2px 틈) --------------------
  function svg(tag, attrs) {
    const e = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs || {})) e.setAttribute(k, v);
    return e;
  }
  function topRounded(x, y, w, h, r) {
    r = Math.min(r, w / 2, h);
    return `M${x},${y + h}V${y + r}Q${x},${y} ${x + r},${y}H${x + w - r}Q${x + w},${y} ${x + w},${y + r}V${y + h}Z`;
  }
  function niceMax(v) {
    if (v <= 4) return 4;
    const p = 10 ** Math.floor(Math.log10(v));
    for (const m of [1, 2, 2.5, 5, 10]) if (m * p >= v) return m * p;
    return 10 * p;
  }
  // series: [{key, cls}] 아래부터 쌓는다. labelOf(i), tipOf(i)
  function bars(box, buckets, series, labelOf, tipOf, emptyText) {
    box.replaceChildren();
    const W = Math.max(240, box.clientWidth), H = Math.max(150, box.clientHeight);
    const m = { l: 34, r: 6, t: 8, b: 22 };
    const iw = W - m.l - m.r, ih = H - m.t - m.b;
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": box.getAttribute("aria-label") || "" });
    const tot = buckets.map((b) => series.reduce((a, sr) => a + (b[sr.key] || 0), 0));
    const max = niceMax(Math.max(0, ...tot));
    const y = (v) => m.t + ih - (v / max) * ih;
    for (const f of [0, 0.5, 1]) {
      const v = max * f;
      s.append(svg("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: f === 0 ? "base-line" : "grid-line" }));
      const t = svg("text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end", class: "tick" });
      t.textContent = n(Math.round(v));
      s.append(t);
    }
    const slot = iw / buckets.length;
    const bw = Math.max(3, Math.min(22, slot - 4));
    buckets.forEach((b, i) => {
      const x = m.l + i * slot + (slot - bw) / 2;
      let base = 0;
      const shown = series.filter((sr) => (b[sr.key] || 0) > 0);
      shown.forEach((sr, k) => {
        const v = b[sr.key];
        const y0 = y(base), y1 = y(base + v);
        const gap = base > 0 ? 2 : 0; // 쌓인 칸 사이 2px 틈
        const h = Math.max(1, y0 - y1 - gap);
        const top = k === shown.length - 1;
        s.append(svg("path", { d: top ? topRounded(x, y1, bw, h, 4) : `M${x},${y1 + h}V${y1}H${x + bw}V${y1 + h}Z`, class: sr.cls }));
        base += v;
      });
      if (i % 3 === 0) {
        const t = svg("text", { x: x + bw / 2, y: H - 6, "text-anchor": "middle", class: "tick" });
        t.textContent = labelOf(i);
        s.append(t);
      }
      const hit = svg("rect", { x: m.l + i * slot, y: m.t, width: slot, height: ih, class: "hit" });
      withTip(hit, tipOf(i));
      s.append(hit);
    });
    if (!tot.some((v) => v > 0)) {
      const t = svg("text", { x: m.l + iw / 2, y: m.t + ih / 2, "text-anchor": "middle", class: "none" });
      t.textContent = emptyText || "아직 없음";
      s.append(t);
    }
    box.append(s);
  }

  // ---- 그리기 -----------------------------------------------------------
  function renderStatus(d, now) {
    const st = $("status");
    st.dataset.level = d.health.level;
    $("status-text").textContent = d.health.text;
    const age = now - d.generated_at;
    $("updated").textContent = `화면 데이터 ${hm(d.generated_at)} (${ago(d.generated_at, now)}) · ${d.cadence_s || cadence}초마다 새로`;
    if (age > Math.max(180, 3 * (d.cadence_s || cadence))) {
      st.dataset.level = "down";
      $("status-text").textContent = `멈춤 · 화면 데이터가 ${ago(d.generated_at, now)} 것입니다(화면 만들기 타이머 확인)`;
    }
  }

  function kpi(label, value, unit, sub, level) {
    const box = el("div", "kpi");
    if (level) box.dataset.level = level;
    box.append(el("div", "label", label));
    const v = el("div", "value", value);
    if (unit) v.append(el("small", "", unit));
    box.append(v, el("div", "sub", sub));
    return box;
  }

  function renderKpis(d, now) {
    const r = d.runner || {};
    const calls = d.apis.reduce((a, x) => a + x.calls, 0);
    const fails = d.apis.reduce((a, x) => a + x.fail, 0);
    const rt = d.apis.find((a) => a.api === "realtime") || {};
    const failShare = calls ? fails / calls : 0;
    const s = d.settle.summary || {};
    $("kpis").replaceChildren(
      kpi("수집기", STATE[r.state] || "기록 없음", "", r.updated_at ? `마지막 신호 ${ago(r.updated_at, now)} · 시작 ${mdhm(r.started_at)}` : "아직 실행되지 않음", d.health.level === "ok" ? "" : d.health.level),
      kpi("최근 24시간 낙찰", n(d.trades.total), "건", `오늘 정산일자로 저장 ${n(d.today_trades)}건`),
      kpi("마지막 새 낙찰", d.trades.latest_scsbd_at ? (d.trades.latest_scsbd_at > now ? "방금" : ago(d.trades.latest_scsbd_at, now)) : "-", "", d.trades.latest_scsbd_at ? `낙찰 ${mdhm(d.trades.latest_scsbd_at)} · 수집 ${mdhm(d.trades.latest_seen_at)}` : "아직 받은 낙찰 없음"),
      kpi("오늘 API 호출", n(calls), "회", `실패 ${n(fails)} · 실시간 ${n(rt.calls)}/${n(rt.budget)}`, failShare > 0.2 ? "warn" : ""),
      kpi("정산정보", n(s.days || 0), "일", s.pairs ? `${s.first} ~ ${s.last} · ${n(s.rows)}행` : "아직 받은 날 없음"),
    );
  }

  function renderJobs(d, now) {
    const jobs = (d.runner && d.runner.jobs) || [];
    table($("tbl-jobs"), ["작업", "상태", "마지막 성공", "다음", "결과 / 오류"], jobs.map((j) => {
      let st;
      if (j.hold) st = tag("down", "쉬는 중");
      else if (j.streak) st = tag("warn", `연속 실패 ${j.streak}`);
      else if (j.last_ok_at) st = tag("ok", "정상");
      else st = { t: "대기", cls: "muted" };
      const every = j.every_s >= 3600 ? `${j.every_s / 3600}시간마다` : `${j.every_s / 60}분마다`;
      const name = el("div", "job");
      name.append(el("div", "", j.label), el("div", "every", every));
      let res;
      if (j.streak) {
        res = el("span", "", j.hold || j.last_error_short || j.last_error);
        withTip(res, `${j.last_error}\n마지막 시도 ${mdhm(j.last_run_at)}`);
      } else res = { t: j.last_result || "-", cls: "muted" };
      return [name, st, { t: ago(j.last_ok_at, now), cls: "nowrap" }, { t: until(j.next_at, now), cls: "nowrap" }, res];
    }), "수집기가 아직 실행되지 않았습니다");
  }

  function renderApis(d, now) {
    table($("tbl-apis"), ["API", { t: "호출", num: 1 }, { t: "실패", num: 1 }, { t: "응답 중앙/최대", num: 1 }, { t: "예산", num: 1 }, "마지막 성공"],
      d.apis.map((a) => {
        const fail = a.fail ? tag("down", n(a.fail)) : "0";
        if (a.fail) withTip(fail, `마지막 실패 ${hm(a.last_fail_at)}\n${a.last_err || ""}`);
        return [a.label, n(a.calls), fail, a.p50_ms === null ? "-" : `${sec(a.p50_ms)} / ${sec(a.max_ms)}`,
          a.budget ? `${n(a.calls)}/${n(a.budget)}` : "-", { t: ago(a.last_ok_at, now), cls: "nowrap" }];
      }));
  }

  function renderCalls(d) {
    const legend = $("legend-calls");
    legend.replaceChildren();
    for (const [cls, text] of [["ok", "성공"], ["fail", "실패"]]) {
      const s = el("span", cls);
      s.append(el("i"), document.createTextNode(text));
      legend.append(s);
    }
    const hrs = d.hourly_calls;
    bars($("chart-calls"), hrs, [{ key: "ok", cls: "bar-ok" }, { key: "fail", cls: "bar-fail" }],
      (i) => `${hrs[i].h}시`, (i) => `${hrs[i].h}시대\n성공 ${n(hrs[i].ok)}회 · 실패 ${n(hrs[i].fail)}회`, "오늘 호출 없음");
    table($("tbl-calls"), ["시간", { t: "성공", num: 1 }, { t: "실패", num: 1 }],
      hrs.filter((h) => h.ok || h.fail).map((h) => [`${h.h}시`, n(h.ok), n(h.fail)]));
  }

  function renderTrades(d) {
    const hrs = d.trades.hours;
    bars($("chart-trades"), hrs, [{ key: "n", cls: "bar-n" }],
      (i) => `${hrs[i].h}시`, (i) => `${mdhm(hrs[i].at)} ~ ${hrs[i].h + 1 === 24 ? 0 : hrs[i].h + 1}시\n낙찰 ${n(hrs[i].n)}건`, "최근 24시간 낙찰 없음");
    table($("tbl-trades"), ["시각", { t: "낙찰", num: 1 }], hrs.filter((h) => h.n).map((h) => [mdhm(h.at), n(h.n)]));
  }

  function renderRt(d, now) {
    table($("tbl-rt"), ["정산일자", "범위", { t: "API 전체", num: 1 }, { t: "저장", num: 1 }, "마지막 수집", "새 행", { t: "재동기화", num: 1 }, { t: "놓친 행", num: 1 }],
      d.rt_state.map((r) => [r.trd_date, r.scope === "*" ? "전국" : r.scope, n(r.seen_total), n(r.stored),
        { t: ago(r.last_poll_at, now), cls: "nowrap" }, { t: ago(r.last_new_at, now), cls: "nowrap" }, n(r.resync_count),
        r.missed_total ? tag("warn", n(r.missed_total)) : "0"]));
    table($("tbl-items"), ["품목", { t: "낙찰", num: 1 }, { t: "시장 수", num: 1 }], d.trades.items.map((i) => [i.item, n(i.n), n(i.markets)]));
  }

  function renderSettle(d) {
    const box = $("heat-settle");
    box.replaceChildren();
    const days = d.settle.days;
    const mk = d.settle.markets;
    box.style.gridTemplateColumns = `minmax(64px, max-content) repeat(${days.length}, minmax(14px, 1fr))`;
    box.append(el("div"));
    const wd = "일월화수목금토";
    days.forEach((day) => {
      const w = new Date(`${day}T12:00:00Z`).getUTCDay(); // 정오(UTC)는 어느 시간대로 봐도 같은 날이다
      const h = el("div", "h-day", `${day.slice(8)}\n${wd[w]}`);
      h.style.whiteSpace = "pre";
      box.append(h);
    });
    const max = Math.max(0, ...mk.flatMap((m) => m.totals.filter((v) => v !== null)));
    const level = (v) => (v <= 0 || max <= 0 ? 0 : Math.max(1, Math.ceil((6 * Math.log1p(v)) / Math.log1p(max))));
    if (!mk.length) {
      const e = el("div", "", "도매시장 코드표를 아직 받지 못했습니다");
      e.style.gridColumn = `1 / span ${days.length + 1}`;
      e.style.color = "var(--text-3)";
      box.append(e);
    }
    mk.forEach((m) => {
      const name = el("div", "h-name", m.name);
      name.title = `${m.name} (${m.code})`;
      box.append(name);
      m.totals.forEach((v, i) => {
        const c = el("div", v === null ? "cell missing" : `cell l${level(v)}`);
        withTip(c, `${m.name} · ${days[i]}\n${v === null ? "아직 받지 않음" : `${n(v)}행${v === 0 ? " (거래 없음·휴장)" : ""}`}`);
        box.append(c);
      });
    });
    const lg = el("div", "heat-legend");
    lg.style.gridColumn = `1 / span ${days.length + 1}`;
    const sw = (cls, text) => { const c = el("span", `cell ${cls}`); lg.append(c, el("span", "", text)); };
    sw("missing", "미수집");
    sw("", "0행");
    lg.append(el("span", "", "· 적음"));
    for (let i = 1; i <= 6; i++) lg.append(el("span", `cell l${i}`));
    lg.append(el("span", "", `많음 (최대 ${n(max)}행)`));
    box.append(lg);
    lg.querySelectorAll(".cell").forEach((c) => { c.style.display = "inline-block"; });
  }

  function renderLog(d) {
    table($("tbl-log"), ["시각", "API", "조건", "결과", { t: "행", num: 1 }, { t: "전체", num: 1 }, { t: "걸린 시간", num: 1 }],
      d.recent_calls.map((c) => [{ t: mdhm(c.at), cls: "nowrap" }, c.api, c.what, c.ok ? tag("ok", "성공") : tag("down", c.err || "실패"), n(c.rows), n(c.total), sec(c.ms)]),
      "아직 호출하지 않았습니다");
    table($("tbl-errors"), ["시각", "API", "조건", "오류"],
      d.errors.map((c) => [{ t: mdhm(c.at), cls: "nowrap" }, c.api, c.what, c.err || "실패"]), "오류 없음");
    const st = d.settings;
    $("foot-settings").textContent = ` 설정: 실시간 ${st.poll_every_s / 60}분마다 · 재동기화 ${st.resync_every_s / 3600}시간마다 · 정산 ${st.settle_every_s / 3600}시간마다 · 한 번에 ${n(st.page_size)}행 · 요청당 최대 ${st.timeout_s}초 · API별 하루 ${n(st.budget)}회 · 낙찰 원본 ${st.trade_retain_days}일, 정산 ${st.settle_retain_days}일 보관.`;
  }

  function render() {
    if (!data) return;
    const now = nowS();
    renderStatus(data, now);
    renderKpis(data, now);
    renderJobs(data, now);
    renderApis(data, now);
    renderCalls(data);
    renderTrades(data);
    renderRt(data, now);
    renderSettle(data);
    renderLog(data);
  }

  async function load() {
    try {
      const r = await fetch(`data/ops.json?t=${Date.now()}`, { cache: "no-store" });
      if (!r.ok) throw new Error(String(r.status));
      data = await r.json();
      loadedAt = Date.now();
      render();
    } catch (e) {
      $("status").dataset.level = "down";
      $("status-text").textContent = "화면 데이터를 읽지 못했습니다";
    }
  }

  load();
  setInterval(load, Math.max(15, cadence) * 1000);
  setInterval(() => { if (data && Date.now() - loadedAt > 5000) { const now = nowS(); renderStatus(data, now); renderKpis(data, now); } }, 10000);
  let rz = 0;
  window.addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(() => { if (data) { renderCalls(data); renderTrades(data); } }, 150); });
})();
