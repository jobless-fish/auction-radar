// auction-radar 화면 공통 도구 (모든 화면이 함께 쓴다).
// 데이터의 글자는 모두 textContent로만 넣는다(innerHTML 없음). 외부 자원은 쓰지 않는다.
(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  const cadence = Number(document.querySelector('meta[name="ar-cadence"]')?.content || 60);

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
      const th = el("th", [h.num ? "num" : "", h.cls || ""].join(" ").trim(), h.t ?? h);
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
        const td = el("td", [heads[i]?.num ? "num" : "", heads[i]?.cls || ""].join(" ").trim());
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
    tip.style.left = `${Math.max(8, x)}px`; // 좁은 화면에서 왼쪽·위로 나가지 않게
    tip.style.top = `${Math.max(8, y)}px`;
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

  // ---- 숫자 ---------------------------------------------------------------
  const won = (v) => (v === null || v === undefined ? "-"
    : Math.abs(v) >= 100 ? Math.round(v).toLocaleString("ko-KR") : Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 1 }));
  const pct = (c) => (c === null || c === undefined ? "-" : `${c > 0 ? "+" : ""}${(c * 100).toFixed(1)}%`);
  const md = (d) => (d ? d.slice(5) : "-");
  const WD = "일월화수목금토";
  const wd = (d) => WD[new Date(`${d}T12:00:00Z`).getUTCDay()]; // 정오(UTC)는 어느 시간대로 봐도 같은 날이다

  // move(보합 범위)를 주면 그 안쪽의 작은 변화는 화살표를 회색으로 둔다
  // 물량: 평소와 견줄 기록이 있으면 많음·적음, 없으면 오늘 양만. 빨강·파랑은 값에만 쓰므로 색 없이 화살표로 보인다
  function amount(v, basis) {
    if (basis !== "kg") return `${n(Math.round(v))}${basis}`;
    return v >= 10000 ? `${n(Math.round(v / 1000))}톤` : v >= 1000 ? `${(v / 1000).toFixed(1)}톤` : `${n(Math.round(v))}kg`;
  }
  function volumeText(v, basis) {
    if (!v) return "";
    if (!v.done) return "물량 집계 중";
    if (v.level === null) return `물량 ${amount(v.now, basis)}`;
    return v.level === "more" ? `물량 ▲ 많음 ${pct(v.change)}` : v.level === "less" ? `물량 ▼ 적음 ${pct(v.change)}` : "물량 – 평소만큼";
  }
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

  // ---- 선 그래프 도구 (눈금·틀·범례·십자선) ----------------------------------------------------------------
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
  function frame(box, label, m, min = 170) {
    box.replaceChildren();
    const W = Math.max(260, box.clientWidth);
    const H = Math.max(min, box.clientHeight);
    const s = svg("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": label });
    return { s, W, H, iw: W - m.l - m.r, ih: H - m.t - m.b };
  }
  function yAxis(s, ticks, y, m, W, fmt = won) {
    ticks.forEach((v, i) => {
      s.append(svg("line", { x1: m.l, x2: W - m.r, y1: y(v), y2: y(v), class: i === 0 ? "base-line" : "grid-line" }));
      const t = svg("text", { x: m.l - 6, y: y(v) + 4, "text-anchor": "end", class: "tick" });
      t.textContent = fmt(v);
      s.append(t);
    });
  }
  // 점을 모두 지나는 부드러운 곡선(단조 3차). 실제 값보다 더 오르내린 것처럼 넘치지 않는다
  function smooth(ps) {
    const at = (p) => `${p[0].toFixed(1)},${p[1].toFixed(1)}`;
    if (ps.length < 3) return ps.map((p, i) => `${i ? "L" : "M"}${at(p)}`).join("");
    const h = ps.slice(1).map((p, i) => p[0] - ps[i][0]);
    const d = h.map((w, i) => (ps[i + 1][1] - ps[i][1]) / w);
    const k = ps.map((_, i) => {
      if (i === 0) return d[0];
      if (i === ps.length - 1) return d[i - 1];
      if (d[i - 1] * d[i] <= 0) return 0;
      return (3 * (h[i - 1] + h[i])) / ((2 * h[i] + h[i - 1]) / d[i - 1] + (h[i] + 2 * h[i - 1]) / d[i]);
    });
    return `M${at(ps[0])}` + h.map((w, i) => `C${at([ps[i][0] + w / 3, ps[i][1] + (k[i] * w) / 3])} ${at([ps[i + 1][0] - w / 3, ps[i + 1][1] - (k[i + 1] * w) / 3])} ${at(ps[i + 1])}`).join("");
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
  // 가까운 날을 짚는 십자선과 말풍선. 점은 기본 하나(y), 여러 선을 한꺼번에 짚으면 marks=[[y, 색 이름]]로 선마다 하나씩
  function hover(f, m, xs, onPick) {
    const cross = svg("line", { y1: m.t, y2: m.t + f.ih, class: "cross", visibility: "hidden" });
    const dots = svg("g", { visibility: "hidden" });
    const hit = svg("rect", { x: m.l, y: m.t, width: f.iw, height: f.ih, class: "hit" });
    f.s.append(cross, dots, hit);
    const pick = (e) => {
      const r = f.s.getBoundingClientRect();
      const px = ((e.clientX - r.left) / r.width) * f.W;
      let best = 0;
      xs.forEach((x, i) => { if (Math.abs(x - px) < Math.abs(xs[best] - px)) best = i; });
      const { x, y, text, marks = [[y, ""]] } = onPick(best);
      cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
      dots.replaceChildren(...marks.map(([cy, cls]) => svg("circle", { cx: x, cy, r: 5, class: cls ? `fp ${cls}` : "pick" })));
      dots.setAttribute("visibility", "visible");
      showTip(e, text);
      moveTip(e);
    };
    hit.addEventListener("mousemove", pick);
    hit.addEventListener("mouseenter", pick);
    hit.addEventListener("mouseleave", () => { cross.setAttribute("visibility", "hidden"); dots.setAttribute("visibility", "hidden"); hideTip(); });
  }

  // ---- 최근 거래일 추이: 하루 평균(선·점) + 오늘(빈 점, 잠정) + 평소 계산 구간(옅은 띠)·평소(점선) ----
  // 시세 화면과 첫 화면이 함께 쓴다
  const per = (b) => `원/${b}`;
  const perOf = (item) => (item.cur ? `${item.cur}/${item.basis}` : per(item.basis)); // 수입 단가는 달러다
  const dayText = (item, d) => (item.monthly ? `${d.slice(0, 4)}년 ${Number(d.slice(5, 7))}월` : `${d} (${wd(d)})`);
  const SRC = { settle: "정산정보", rt: "낙찰 원본 집계", live: "오늘 낙찰(잠정)", meat: "낙찰 집계", official: "평가원 시장 평균", survey: "조사가격", quote: "평가원 발표", landing: "수협 위판장", trade: "관세청 수출입실적" };
  function usualLine(f, m, y, v, label) {
    f.s.append(svg("line", { x1: m.l, x2: m.l + f.iw, y1: y(v), y2: y(v), class: "usual" }));
    const t = svg("text", { x: m.l + f.iw + 6, y: y(v) + 4, class: "usual-label" });
    t.textContent = label;
    f.s.append(t);
  }
  // 출처 이름. 그날 자료가 평소보다 덜 모였으면 얼마나 모였는지도 적는다
  function srcText(p) {
    return (SRC[p.src] || p.src) + (p.cov ? ` · 평소의 ${Math.round(p.cov * 100)}%만 모임` : "");
  }

  // 하루 평균 추이의 범례
  function trendLegend(item) {
    if (item.kind === "survey") return [["line-pt", item.monthly ? "한 달 수입 단가" : item.term || (item.part ? "발표 값" : "조사가격")]];
    const out = [["line-pt", "하루 평균"], ["live", "오늘(잠정)"], ["zone", "평소 계산 구간"], ["usual", "평소"]];
    if (item.series.some((p) => p.cov)) out.splice(1, 0, ["part", "덜 모인 날"]);
    return out;
  }

  function trendChart(box, item) {
    const m = { l: 52, r: 68, t: 10, b: 22 };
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
      t.textContent = p.src === "live" ? "오늘" : item.monthly ? p.d.slice(2, 7).replace("-", ".") : md(p.d);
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
    for (const [p, i] of past) f.s.append(svg("circle", { cx: x(i), cy: y(p.p), r: 4, class: p.cov ? "pt part" : "pt" }));
    if (live >= 0) f.s.append(svg("circle", { cx: x(live), cy: y(sr[live].p), r: 5, class: "pt live" }));
    hover(f, m, sr.map((_, i) => x(i)), (i) => {
      const p = sr[i];
      return { x: x(i), y: y(p.p), text: `${dayText(item, p.d)}\n${won(p.p)}${perOf(item)}\n${srcText(p)}${item.kind === "survey" && p.src !== "landing" ? "" : ` · ${n(p.n)}${p.src === "settle" ? "행" : "건"}`}` };
    });
    box.append(f.s);
  }

  // ---- 머리(상태)와 요약 칸 ---------------------------------------------
  function renderStatus(d, now) {
    const st = $("status");
    st.dataset.level = d.health.level;
    $("status-text").textContent = d.health.text;
    st.title = d.health.text; // 좁은 화면에서는 줄이므로 전체 글을 남긴다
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

  // ---- 데이터 읽기: 처음 한 번, 그 뒤 cadence마다. 10초마다 "몇 분 전"만 다시 쓴다 ----
  function start({ url, render, tick, resize }) {
    let data = null;
    let loadedAt = 0;
    function draw(fn) {
      try { fn(data, nowS()); } catch (e) { console.error(e); }
    }
    async function load() {
      try {
        const r = await fetch(`${url}?t=${Date.now()}`, { cache: "no-store" });
        if (!r.ok) throw new Error(String(r.status));
        data = await r.json();
        loadedAt = Date.now();
      } catch (e) {
        $("status").dataset.level = "down";
        $("status-text").textContent = "화면 데이터를 읽지 못했습니다";
        return;
      }
      draw(render);
    }
    load();
    setInterval(load, Math.max(15, cadence) * 1000);
    if (tick) setInterval(() => { if (data && Date.now() - loadedAt > 5000) draw(tick); }, 10000);
    let rz = 0;
    if (resize) window.addEventListener("ar:layout", () => { if (data) draw(resize); });
    if (resize) window.addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(() => { if (data) draw(resize); }, 150); });
  }

  // ---- 화면 나누기: 전체 스크롤 없이 한 화면에 맞춘다 ----
  // 넓으면 묶음(data-view)을 하나씩, 좁거나 낮으면 섹션(data-pane)을 하나씩 보인다. 넘치는 내용은 섹션 안에서 스크롤한다
  const NARROW = window.matchMedia("(max-width: 1100px), (max-height: 560px)");
  let showPane = () => {};
  function panes() {
    const main = document.querySelector("main");
    const parts = [...main.querySelectorAll("[data-pane]")];
    const views = [...main.querySelectorAll("[data-view]")];
    if (!views.length) return;
    const nav = el("nav", "panes");
    nav.setAttribute("aria-label", "이 화면의 섹션");
    main.insertBefore(nav, views[0]);
    const names = [...new Set(parts.map((p) => p.dataset.pane))];
    let pane = names[0];
    let view = views[0].dataset.view;
    function apply() {
      const narrow = NARROW.matches;
      main.dataset.mode = narrow ? "pane" : "wide";
      for (const p of parts) p.classList.toggle("off", narrow && p.dataset.pane !== pane);
      for (const v of views) v.classList.toggle("off", narrow ? !v.querySelector("[data-pane]:not(.off)") : v.dataset.view !== view);
      const list = narrow ? names : views.map((v) => v.dataset.view);
      nav.hidden = list.length < 2;
      nav.replaceChildren(...list.map((t) => {
        const b = el("button", "", t);
        b.type = "button";
        b.setAttribute("aria-pressed", t === (narrow ? pane : view) ? "true" : "false");
        b.addEventListener("click", () => {
          if (narrow) pane = t; else view = t;
          apply();
          nav.querySelector('[aria-pressed="true"]').focus({ preventScroll: true });
        });
        return b;
      }));
      const on = nav.querySelector('[aria-pressed="true"]');
      if (on) nav.scrollLeft = on.offsetLeft - (nav.clientWidth - on.offsetWidth) / 2;
      window.dispatchEvent(new Event("ar:layout"));  // 숨어 있던 차트를 제 크기로 다시 그린다
    }
    showPane = (node) => {
      const p = node.closest("[data-pane]");
      const v = node.closest("[data-view]");
      if ((!p || p.dataset.pane === pane) && (!v || v.dataset.view === view)) return;
      if (p) pane = p.dataset.pane;
      if (v) view = v.dataset.view;
      apply();
    };
    NARROW.addEventListener("change", apply);
    apply();
  }

  const FADE = 76; // 아래 흐림의 높이(px). 낮은 섹션이거나 남은 내용이 적으면 줄인다
  // ---- 섹션 안 스크롤: 기본 막대 대신 얇은 막대, 더 있으면 아래(오른쪽)를 흐리게 ----
  function scrollUi(box) {
    const host = box.parentElement;
    host.classList.add("sb-host");
    const bars = ["y", "x"].map((axis) => {
      const bar = el("div", `sbar ${axis}`);
      const fade = el("div", `sfade ${axis}`);
      const thumb = el("i");
      bar.setAttribute("aria-hidden", "true");
      fade.setAttribute("aria-hidden", "true");
      bar.append(thumb);
      host.append(fade, bar);
      const y = axis === "y";
      const size = () => (y ? [box.clientHeight, box.scrollHeight, box.scrollTop] : [box.clientWidth, box.scrollWidth, box.scrollLeft]);
      const go = (v) => { if (y) box.scrollTop = v; else box.scrollLeft = v; };
      let len = 0;
      let grab = null;
      bar.addEventListener("pointerdown", (e) => {
        const at = y ? e.offsetY : e.offsetX;
        const [view, all, pos] = size();
        if (e.target !== thumb) go(((at - len / 2) / (view - len)) * (all - view));  // 막대 밖을 누르면 그 자리로
        grab = { from: y ? e.clientY : e.clientX, pos: e.target === thumb ? pos : size()[2] };
        bar.setPointerCapture(e.pointerId);
        bar.classList.add("drag");
        e.preventDefault();
      });
      bar.addEventListener("pointermove", (e) => {
        if (!grab) return;
        const [view, all] = size();
        go(grab.pos + (((y ? e.clientY : e.clientX) - grab.from) * (all - view)) / Math.max(1, view - len));
      });
      const drop = () => { grab = null; bar.classList.remove("drag"); };
      bar.addEventListener("pointerup", drop);
      bar.addEventListener("pointercancel", drop);
      bar.addEventListener("wheel", (e) => { box.scrollTop += e.deltaY; box.scrollLeft += e.deltaX; }, { passive: true });
      return () => {
        const [view, all, pos] = size();
        const over = view > 0 && all - view > 2 && getComputedStyle(box)[y ? "overflowY" : "overflowX"] !== "visible";
        bar.hidden = !over;
        fade.hidden = !over || all - view - pos < 4;
        if (!over) return false;
        const top = box.offsetTop;
        const left = box.offsetLeft;
        len = Math.max(28, (view * view) / all);
        const off = (pos / (all - view)) * (view - len);
        const px = (n1, k, v) => { n1.style[k] = `${v}px`; };
        if (y) {
          px(bar, "top", top); px(bar, "height", view); px(bar, "left", left + box.clientWidth - 11);
          px(thumb, "height", len); thumb.style.transform = `translateY(${off}px)`;
          const h = Math.round(Math.min(FADE, view * 0.4, (all - view - pos) * 3));
          px(fade, "height", h); px(fade, "top", top + view - h); px(fade, "left", left); px(fade, "width", box.clientWidth);
        } else {
          px(bar, "left", left); px(bar, "width", view); px(bar, "top", top + box.clientHeight - 11);
          px(thumb, "width", len); thumb.style.transform = `translateX(${off}px)`;
          px(fade, "left", left + view - 32); px(fade, "top", top); px(fade, "height", box.clientHeight);
        }
        return true;
      };
    });
    let raf = 0;
    const update = () => { raf = 0; const over = bars.map((f) => f()).some(Boolean); if (over) box.tabIndex = 0; else box.removeAttribute("tabindex"); };
    const soon = () => { if (!raf) raf = requestAnimationFrame(update); };
    box.addEventListener("scroll", soon, { passive: true });
    const ro = new ResizeObserver(soon);
    ro.observe(box);
    for (const c of box.children) ro.observe(c);
    new MutationObserver(soon).observe(box, { childList: true, subtree: true, attributes: true, attributeFilter: ["open", "hidden"] });
    soon();
  }
  panes();
  document.querySelectorAll(".scroll").forEach(scrollUi);

  window.AR = Object.freeze({
    showPane: (node) => showPane(node), scrollUi,
    $, SVG, cadence, hm, mdhm, n, nowS, ago, until, sec, el, tag, table,
    showTip, moveTip, hideTip, withTip, svg, topRounded, niceMax, bars, renderStatus, kpi, start,
    won, pct, md, wd, changeEl, amount, volumeText, niceRange, frame, yAxis, smooth, noneText, legend, hover,
    per, perOf, dayText, SRC, srcText, trendLegend, usualLine, trendChart,
  });
})();
