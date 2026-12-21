// auction-radar 시세 화면. data/prices.json을 읽어 그린다 (서버가 1분마다 새로 만든다).
// 공통 도구는 common.js(window.AR). 데이터의 글자는 모두 textContent로만 넣는다(innerHTML 없음).
(() => {
  "use strict";
  const { $, hm, mdhm, n, el, table, withTip, showTip, moveTip, hideTip, svg, renderStatus, kpi, start } = window.AR;

  const LEVEL = {
    spike_up: ["spike-up", "▲ 급등"], up: ["up", "▲ 상승"], flat: ["flat", "– 보합"], down: ["down", "▼ 하락"],
    spike_down: ["spike-down", "▼ 급락"], thin: ["muted", "데이터 부족"], no_usual: ["muted", "평소 없음"], no_today: ["muted", "오늘 없음"],
  };
  const ORDER_NULL = ["thin", "no_usual", "no_today"];
  let group = "watch";
  let selected = null;
  let data = null;

  // ---- 숫자 ---------------------------------------------------------------
  const won = (v) => (v === null || v === undefined ? "-"
    : Math.abs(v) >= 100 ? Math.round(v).toLocaleString("ko-KR") : Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 1 }));
  const per = (b) => `원/${b}`;
  const pct = (c) => (c === null || c === undefined ? "-" : `${c > 0 ? "+" : ""}${(c * 100).toFixed(1)}%`);
  const md = (d) => (d ? d.slice(5) : "-");
  const WD = "일월화수목금토";
  const wd = (d) => WD[new Date(`${d}T12:00:00Z`).getUTCDay()]; // 정오(UTC)는 어느 시간대로 봐도 같은 날이다
  const SRC = { settle: "정산정보", rt: "낙찰 원본 집계", live: "오늘 낙찰(잠정)" };

  function levelTip(item, m) {
    switch (item.level) {
      case "spike_up": case "spike_down":
        return `평소보다 ${pct(item.change)}: ±${m.spike * 100}%를 넘고${item.sigma ? ` 평소 흔들림(하루 ±${(item.sigma * 100).toFixed(1)}%)의 ${m.spike_z}배도 넘었습니다` : " 흔들림을 잴 기록이 아직 적습니다"}`;
      case "up": case "down": return `평소보다 ${pct(item.change)} (±${m.move * 100}% 넘음)`;
      case "flat": return `평소와 ±${m.move * 100}% 안쪽`;
      case "thin": return `오늘 낙찰이 ${m.min_trades}건 미만이라 판정하지 않습니다`;
      case "no_usual": return `직전 ${m.usual_days}거래일 중 값이 있는 날이 ${m.min_usual_days}일 미만이라 평소를 내지 않습니다`;
      default: return "고른 거래일에 이 품목 낙찰이 없습니다";
    }
  }
  function badge(item, m) {
    const [cls, text] = LEVEL[item.level] || ["muted", item.level];
    const b = el("span", `lvl ${cls}`, text);
    if (m) withTip(b, levelTip(item, m));
    return b;
  }
  // move(보합 범위)를 주면 그 안쪽의 작은 변화는 화살표를 회색으로 둔다
  function changeEl(c, move) {
    const s = el("span", "chg");
    if (c === null || c === undefined) { s.textContent = "-"; return s; }
    const dir = c >= 0.0005 ? "up" : c <= -0.0005 ? "down" : "flat";
    const quiet = move !== undefined && Math.abs(c) < move;
    const a = el("i", quiet ? "flat" : dir, dir === "up" ? "▲" : dir === "down" ? "▼" : "–");
    a.setAttribute("aria-hidden", "true");
    s.append(a, document.createTextNode(pct(c)));
    return s;
  }

  // ---- 눈금 ----------------------------------------------------------------
  function niceRange(a, b, count = 4) {
    if (!Number.isFinite(a) || !Number.isFinite(b)) return [0, 1, [0, 1]];
    if (a === b) { const d = Math.abs(a) * 0.1 || 1; a -= d; b += d; }
    const raw = (b - a) / count;
    const p = 10 ** Math.floor(Math.log10(raw));
    const step = [1, 2, 2.5, 5, 10].map((k) => k * p).find((s) => s >= raw);
    const lo = Math.floor(a / step) * step;
    const hi = Math.ceil(b / step) * step;
    const ticks = [];
    for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Number(v.toFixed(6)));
    return [lo, hi, ticks];
  }
  function frame(box, label, m) {
    box.replaceChildren();
    const W = Math.max(260, box.clientWidth);
    const H = Math.max(170, box.clientHeight);
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label });
    return { s, W, H, iw: W - m.l - m.r, ih: H - m.t - m.b };
  }
  function yAxis(s, ticks, y, m, W) {
    ticks.forEach((v, i) => {
      s.append(svg("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: i === 0 ? "base-line" : "grid-line" }));
      const t = svg("text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end", class: "tick" });
      t.textContent = won(v);
      s.append(t);
    });
  }
  function noneText(f, m, text) {
    const t = svg("text", { x: m.l + f.iw / 2, y: m.t + f.ih / 2, "text-anchor": "middle", class: "none" });
    t.textContent = text;
    f.s.append(t);
  }
  function legend(box, entries) {
    box.replaceChildren();
    for (const [cls, text] of entries) {
      const s = el("span", "lg");
      s.append(el("i", cls), document.createTextNode(text));
      box.append(s);
    }
  }
  // 가까운 점 하나를 짚는 십자선과 말풍선
  function hover(f, m, xs, onPick) {
    const cross = svg("line", { y1: m.t, y2: m.t + f.ih, class: "cross", visibility: "hidden" });
    const dot = svg("circle", { r: 5, class: "pick", visibility: "hidden" });
    const hit = svg("rect", { x: m.l, y: m.t, width: f.iw, height: f.ih, class: "hit" });
    f.s.append(cross, dot, hit);
    const pick = (e) => {
      const r = f.s.getBoundingClientRect();
      const px = ((e.clientX - r.left) / r.width) * f.W;
      let best = 0;
      xs.forEach((x, i) => { if (Math.abs(x - px) < Math.abs(xs[best] - px)) best = i; });
      const { x, y, text } = onPick(best);
      cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
      dot.setAttribute("cx", x); dot.setAttribute("cy", y); dot.setAttribute("visibility", "visible");
      showTip(e, text);
      moveTip(e);
    };
    hit.addEventListener("mousemove", pick);
    hit.addEventListener("mouseenter", pick);
    hit.addEventListener("mouseleave", () => { cross.setAttribute("visibility", "hidden"); dot.setAttribute("visibility", "hidden"); hideTip(); });
  }
  function usualLine(f, m, y, v, label) {
    f.s.append(svg("line", { x1: m.l, x2: m.l + f.iw, y1: y(v), y2: y(v), class: "usual" }));
    const t = svg("text", { x: m.l + f.iw + 6, y: y(v) + 4, class: "usual-label" });
    t.textContent = label;
    f.s.append(t);
  }

  // ---- 오늘 흐름: 15분 평균(선) + 가운데 50% 범위(띠) + 평소(점선) ---------------
  function flowChart(box, item, bucketMin) {
    const m = { l: 52, r: 58, t: 10, b: 22 };
    const f = frame(box, `${item.label} 오늘 경매가 흐름`, m);
    const fl = item.flow;
    if (!fl.length) { noneText(f, m, "오늘 낙찰 없음"); box.append(f.s); return; }
    const B = bucketMin * 60;
    const t0 = fl[0].t;
    const t1 = fl[fl.length - 1].t + B;
    const usual = item.usual && item.usual.price;
    const vals = fl.flatMap((b) => [b.lo, b.hi, b.p]).concat(usual ? [usual] : []);
    const [lo, hi, ticks] = niceRange(Math.min(...vals), Math.max(...vals));
    const x = (t) => m.l + ((t - t0) / Math.max(1, t1 - t0)) * f.iw;
    const y = (v) => m.t + (1 - (v - lo) / (hi - lo || 1)) * f.ih;
    yAxis(f.s, ticks, y, m, f.W);
    const span = t1 - t0;
    const step = span > 14 * 3600 ? 3 * 3600 : span > 6 * 3600 ? 2 * 3600 : 3600;
    for (let t = Math.ceil(t0 / step) * step; t <= t1; t += step) {
      const tx = svg("text", { x: x(t), y: f.H - 6, "text-anchor": "middle", class: "tick" });
      tx.textContent = hm(t);
      f.s.append(tx);
    }
    const cx = (b) => x(b.t + B / 2);
    // 30분 넘게 비면 선을 끊는다 (경매가 쉰 동안을 이어 그리지 않는다)
    const segs = [];
    fl.forEach((b, i) => {
      if (!i || b.t - fl[i - 1].t > 2 * B) segs.push([]);
      segs[segs.length - 1].push(b);
    });
    for (const sg of segs) {
      if (sg.length === 1) {
        const b = sg[0];
        f.s.append(svg("rect", { x: cx(b) - 3, y: y(b.hi), width: 6, height: Math.max(1, y(b.lo) - y(b.hi)), class: "band", rx: 2 }));
        continue;
      }
      const top = sg.map((b, i) => `${i ? "L" : "M"}${cx(b).toFixed(1)},${y(b.hi).toFixed(1)}`).join("");
      const bot = sg.slice().reverse().map((b) => `L${cx(b).toFixed(1)},${y(b.lo).toFixed(1)}`).join("");
      f.s.append(svg("path", { d: `${top}${bot}Z`, class: "band" }));
    }
    if (usual) usualLine(f, m, y, usual, `평소 ${won(usual)}`);
    for (const sg of segs) {
      if (sg.length === 1) {
        f.s.append(svg("circle", { cx: cx(sg[0]), cy: y(sg[0].p), r: 4, class: "pt" }));
        continue;
      }
      f.s.append(svg("path", { d: sg.map((b, i) => `${i ? "L" : "M"}${cx(b).toFixed(1)},${y(b.p).toFixed(1)}`).join(""), class: "line" }));
    }
    hover(f, m, fl.map(cx), (i) => {
      const b = fl[i];
      return { x: cx(b), y: y(b.p),
        text: `${hm(b.t)}~${hm(b.t + B)}\n평균 ${won(b.p)}${per(item.basis)}\n가운데 50% ${won(b.lo)}~${won(b.hi)}\n낙찰 ${n(b.n)}건` };
    });
    box.append(f.s);
  }

  // ---- 최근 거래일: 하루 평균(선·점) + 오늘(빈 점, 잠정) + 평소 계산 구간(옅은 띠)·평소(점선) ----
  function trendChart(box, item) {
    const m = { l: 52, r: 58, t: 10, b: 22 };
    const f = frame(box, `${item.label} 최근 거래일 하루 평균`, m);
    const sr = item.series;
    if (!sr.length) { noneText(f, m, "아직 모은 날이 없습니다"); box.append(f.s); return; }
    const usual = item.usual && item.usual.price;
    const vals = sr.map((p) => p.p).concat(usual ? [usual] : []);
    const [lo, hi, ticks] = niceRange(Math.min(...vals), Math.max(...vals));
    const slot = f.iw / sr.length;
    const x = (i) => m.l + slot * (i + 0.5);
    const y = (v) => m.t + (1 - (v - lo) / (hi - lo || 1)) * f.ih;
    if (item.usual) {
      const idx = sr.map((p, i) => (p.d >= item.usual.from && p.d <= item.usual.to ? i : -1)).filter((i) => i >= 0);
      if (idx.length) {
        f.s.append(svg("rect", { x: m.l + slot * idx[0], y: m.t, width: slot * (idx[idx.length - 1] - idx[0] + 1), height: f.ih, class: "usual-zone" }));
      }
    }
    yAxis(f.s, ticks, y, m, f.W);
    const every = Math.max(1, Math.ceil(sr.length / Math.max(2, Math.floor(f.iw / 56))));
    sr.forEach((p, i) => {
      if ((sr.length - 1 - i) % every) return;
      const t = svg("text", { x: x(i), y: f.H - 6, "text-anchor": "middle", class: "tick" });
      t.textContent = p.src === "live" ? "오늘" : md(p.d);
      f.s.append(t);
    });
    if (usual) usualLine(f, m, y, usual, `평소 ${won(usual)}`);
    const past = sr.map((p, i) => [p, i]).filter(([p]) => p.src !== "live");
    if (past.length > 1) {
      f.s.append(svg("path", { d: past.map(([p, i], k) => `${k ? "L" : "M"}${x(i).toFixed(1)},${y(p.p).toFixed(1)}`).join(""), class: "line" }));
    }
    const live = sr[sr.length - 1].src === "live" ? sr.length - 1 : -1;
    if (live > 0 && past.length) {
      const [lp, li] = past[past.length - 1];
      f.s.append(svg("line", { x1: x(li), y1: y(lp.p), x2: x(live), y2: y(sr[live].p), class: "line dashed" }));
    }
    for (const [p, i] of past) f.s.append(svg("circle", { cx: x(i), cy: y(p.p), r: 4, class: "pt" }));
    if (live >= 0) f.s.append(svg("circle", { cx: x(live), cy: y(sr[live].p), r: 5, class: "pt live" }));
    hover(f, m, sr.map((_, i) => x(i)), (i) => {
      const p = sr[i];
      return { x: x(i), y: y(p.p), text: `${p.d} (${wd(p.d)})\n${won(p.p)}${per(item.basis)}\n${SRC[p.src] || p.src} · ${n(p.n)}${p.src === "settle" ? "행" : "건"}` };
    });
    box.append(f.s);
  }

  // ---- 표 안의 작은 추이 ------------------------------------------------------
  function spark(item) {
    const W = 92, H = 24, pad = 3;
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, width: W, height: H, class: "spark", "aria-hidden": "true" });
    const sr = item.series;
    if (sr.length < 2) return s;
    const vals = sr.map((p) => p.p).concat(item.usual ? [item.usual.price] : []);
    let lo = Math.min(...vals);
    let hi = Math.max(...vals);
    if (hi === lo) { hi += 1; lo -= 1; }
    const x = (i) => pad + (i * (W - 2 * pad)) / (sr.length - 1);
    const y = (v) => H - pad - ((v - lo) / (hi - lo)) * (H - 2 * pad);
    if (item.usual) s.append(svg("line", { x1: pad, x2: W - pad, y1: y(item.usual.price), y2: y(item.usual.price), class: "sp-usual" }));
    s.append(svg("path", { d: sr.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.p).toFixed(1)}`).join(""), class: "sp-line" }));
    const last = sr[sr.length - 1];
    s.append(svg("circle", { cx: x(sr.length - 1), cy: y(last.p), r: 2.5, class: last.src === "live" ? "sp-live" : "sp-end" }));
    return s;
  }

  // ---- 그리기 -----------------------------------------------------------------
  function visible(d) {
    const items = d.items.filter((i) => (group === "watch" ? i.watch : !i.watch));
    const withChg = items.filter((i) => i.change !== null && !ORDER_NULL.includes(i.level)).sort((a, b) => b.change - a.change);
    const rest = items.filter((i) => !withChg.includes(i));
    return withChg.concat(rest);
  }

  function renderKpis(d) {
    const day = d.day;
    const s = d.summary;
    const dayText = day.date ? md(day.date) : "-";
    let daySub = "아직 받은 낙찰 없음";
    if (day.date) {
      daySub = day.state === "진행 중" ? `진행 중 · 마지막 낙찰 ${hm(day.last_at)}` : `마감 · ${hm(day.first_at)}~${hm(day.last_at)}`;
      if (day.next) daySub += ` · 다음 거래일 ${md(day.next.date)} 시작(${n(day.next.trades)}건)`;
    }
    const names = (a) => (a.length ? a.join(", ") : "없음");
    $("kpis").replaceChildren(
      kpi("거래일", dayText, day.date ? `(${wd(day.date)})` : "", daySub),
      kpi("낙찰", n(day.trades), "건", day.trades ? `시세 계산에 ${n(day.used)}건 · 이상값 ${n(day.dropped)}건 뺌` : "고른 거래일 기준"),
      kpi("급등", n(s.spike_up.length), "품목", names(s.spike_up), s.spike_up.length ? "warn" : ""),
      kpi("급락", n(s.spike_down.length), "품목", names(s.spike_down)),
      kpi("평소와 견준 관심 품목", `${n(s.compared)}/${n(s.watch)}`, "", `기록 ${n(s.history_days)}거래일 · 평소 = 직전 ${d.method.usual_days}거래일 중앙값`),
    );
  }

  function renderTable(d) {
    const tbl = $("tbl-prices");
    tbl.replaceChildren();
    const heads = [["품목"], ["오늘 평균", "num"], ["평소", "num"], ["변화", "num"], ["추이", "hide-sm"], ["낙찰", "num hide-sm"], ["판정"]];
    const thead = el("thead");
    const htr = el("tr");
    heads.forEach(([t, cls]) => htr.append(el("th", cls || "", t)));
    thead.append(htr);
    const tbody = el("tbody");
    const items = visible(d);
    if (!items.length) {
      const r = el("tr");
      const td = el("td", "empty", group === "watch" ? "아직 없음" : "고른 거래일에 많이 거래된 품목이 아직 없습니다");
      td.colSpan = heads.length;
      r.append(td);
      tbody.append(r);
    }
    for (const it of items) {
      const tr = el("tr", `row${it.key === selected ? " sel" : ""}`);
      tr.tabIndex = 0;
      tr.setAttribute("aria-selected", it.key === selected ? "true" : "false");
      const name = el("span", "item", it.label);
      name.append(el("small", "unit", per(it.basis)));
      const td = (child, cls) => { const c = el("td", cls || ""); if (child instanceof Node) c.append(child); else c.textContent = child; return c; };
      tr.append(
        td(name),
        td(it.today ? won(it.today.price) : "-", "num"),
        td(it.usual ? won(it.usual.price) : "-", "num muted"),
        td(changeEl(it.change, d.method.move), "num"),
        td(spark(it), "hide-sm"),
        td(it.today ? n(it.today.n) : "-", "num hide-sm"),
        td(badge(it, d.method)),
      );
      const pick = () => {
        selected = it.key;
        renderTable(d);
        renderDetail(d);
        if (window.matchMedia("(max-width: 1100px)").matches) $("card-detail").scrollIntoView({ behavior: "smooth", block: "start" });
      };
      tr.addEventListener("click", pick);
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
      tbody.append(tr);
    }
    tbl.append(thead, tbody);
  }

  function stat(label, value, sub) {
    const b = el("div", "dn");
    b.append(el("div", "label", label));
    const v = el("div", "value");
    if (value instanceof Node) v.append(value); else v.textContent = value;
    b.append(v, el("div", "sub", sub || ""));
    return b;
  }

  function renderDetail(d) {
    const it = d.items.find((i) => i.key === selected);
    if (!it) return;
    const day = d.day;
    $("d-title").textContent = it.label;
    $("d-level").replaceChildren(badge(it, d.method));
    $("d-sub").textContent = `${it.group ? `${it.group} · ` : ""}${per(it.basis)} · ${day.date ? `거래일 ${md(day.date)} (${day.state})` : "거래일 없음"} · 오늘 값은 낙찰 원본으로 계산한 잠정 값`;
    $("d-flow-unit").textContent = `${per(it.basis)} · ${d.method.bucket_min}분 단위`;
    $("d-trend-unit").textContent = `${per(it.basis)} · 지난 날은 정산정보 우선`;
    const t = it.today;
    $("d-nums").replaceChildren(
      stat("오늘 평균", t ? `${won(t.price)}${per(it.basis)}` : "-", t ? `물량 가중 · ${n(t.n)}건` : "고른 거래일에 낙찰 없음"),
      stat("평소", it.usual ? `${won(it.usual.price)}${per(it.basis)}` : "-",
        it.usual ? `${md(it.usual.from)}~${md(it.usual.to)} 중 ${it.usual.days}일의 중앙값` : `값이 있는 날이 ${d.method.min_usual_days}일 미만`),
      stat("평소 대비", changeEl(it.change, d.method.move), it.sigma ? `평소 흔들림 하루 ±${(it.sigma * 100).toFixed(1)}%` : "흔들림을 잴 기록이 아직 적음"),
      stat("오늘 낙찰 시각", t && t.first_at ? `${hm(t.first_at)}~${hm(t.last_at)}` : "-", t && t.last_at ? `마지막 ${mdhm(t.last_at)}` : ""),
    );
    legend($("legend-flow"), [["line", `${d.method.bucket_min}분 평균`], ["band", "가운데 50% 범위"], ["usual", "평소"]]);
    flowChart($("chart-flow"), it, d.method.bucket_min);
    table($("tbl-flow"), ["시각", { t: "평균", num: 1 }, { t: "가운데 50%", num: 1 }, { t: "낙찰", num: 1 }],
      it.flow.map((b) => [hm(b.t), won(b.p), `${won(b.lo)}~${won(b.hi)}`, n(b.n)]), "오늘 낙찰 없음");
    legend($("legend-trend"), [["line-pt", "하루 평균"], ["live", "오늘(잠정)"], ["zone", "평소 계산 구간"], ["usual", "평소"]]);
    trendChart($("chart-trend"), it);
    table($("tbl-trend"), ["날짜", { t: "평균", num: 1 }, "출처", { t: "건·행", num: 1 }],
      it.series.slice().reverse().map((p) => [`${p.d} (${wd(p.d)})`, won(p.p), SRC[p.src] || p.src, n(p.n)]), "아직 모은 날이 없습니다");
    table($("tbl-markets"), ["시장", { t: "평균", num: 1 }, { t: "오늘 평균 대비", num: 1 }, { t: "낙찰", num: 1 }, { t: "물량 비중", num: 1, cls: "hide-sm" }],
      it.markets.map((mk) => [mk.name, won(mk.p), changeEl(t && t.price ? mk.p / t.price - 1 : null), n(mk.n),
        mk.share === null ? "-" : `${(mk.share * 100).toFixed(1)}%`]), "오늘 낙찰 없음");
    const c = it.check;
    $("d-check").textContent = c
      ? `같은 날 두 출처 대조 (${md(c.day)}): 낙찰 원본 집계 ${won(c.rt)} · 정산정보 ${won(c.settle)} → 차이 ${pct(c.diff)}. 차이가 크면 단위·가격 해석을 다시 봐야 합니다.`
      : "같은 날 낙찰 원본과 정산정보를 견줄 날이 아직 없습니다(가격 해석 확인용).";
  }

  function renderFoot(d) {
    const m = d.method;
    $("foot-method").textContent = ` 판정: 평소(직전 ${m.usual_days}거래일 하루 값의 중앙값, 값이 있는 날 ${m.min_usual_days}일 이상) 대비 ±${m.move * 100}% 넘으면 상승·하락, ±${m.spike * 100}%를 넘고 평소 흔들림의 ${m.spike_z}배도 넘으면 급등·급락. 오늘 낙찰이 ${m.min_trades}건 미만이면 판정하지 않습니다. 원/kg은 낙찰가를 포장 하나의 무게로 나눠 물량으로 가중한 평균이고, 같은 날·품목에서 단가 중앙값의 ${m.outlier}배를 넘거나 1/${m.outlier}에 못 미치는 행은 뺍니다.`;
  }

  function render(d, now) {
    data = d;
    renderStatus(d, now);
    renderKpis(d);
    const items = visible(d);
    if (!d.items.some((i) => i.key === selected)) selected = null;
    if (!selected || !items.some((i) => i.key === selected)) {
      const pickFirst = items.find((i) => i.level === "spike_up") || items.find((i) => i.today) || items[0];
      selected = pickFirst ? pickFirst.key : null;
    }
    renderTable(d);
    renderDetail(d);
    renderFoot(d);
  }

  for (const b of document.querySelectorAll(".seg button")) {
    b.addEventListener("click", () => {
      group = b.dataset.group;
      for (const x of document.querySelectorAll(".seg button")) x.setAttribute("aria-selected", x === b ? "true" : "false");
      selected = null;
      if (data) render(data, Math.floor(Date.now() / 1000));
    });
  }

  start({
    url: "data/prices.json",
    render,
    tick: (d, now) => renderStatus(d, now),
    resize: (d) => renderDetail(d),
  });
})();
