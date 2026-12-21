// auction-radar 화면 공통 도구 (시세 화면·운영 화면이 함께 쓴다).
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

  // ---- 머리(상태)와 요약 칸 ---------------------------------------------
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
    if (resize) window.addEventListener("resize", () => { clearTimeout(rz); rz = setTimeout(() => { if (data) draw(resize); }, 150); });
  }

  window.AR = Object.freeze({
    $, SVG, cadence, hm, mdhm, n, nowS, ago, until, sec, el, tag, table,
    showTip, moveTip, hideTip, withTip, svg, topRounded, niceMax, bars, renderStatus, kpi, start,
  });
})();
