// auction-radar 첫 화면. data/home.json을 읽어 ① 시장 동향(전체·중분류 그래프) ② 지금 볼 문제와 세부 ③ 사용자별 제안을 그린다.
// 품목 세부는 경매 → 시세 → 원가 → 발주 → 승인 순서다. 문제와 제안의 문장은 서버(advice.py)가 만든다.
(() => {
  "use strict";
  const { $, el, table, n, won, md, wd, hm, mdhm, changeEl, amount, volumeText, legend, renderStatus, kpi, showPane, per, srcText, trendLegend, trendChart, withTip, svg, frame, yAxis, niceRange, hover, pct, noneText, start } = window.AR;
  const STEPS = ["s-auction", "s-price", "s-cost", "s-order", "s-approve"];
  const LEVEL = { spike_up: "급등", up: "상승", flat: "평소와 비슷", down: "하락", spike_down: "급락" };
  const kg = (v) => Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 1 });
  const rate = (v) => `${(v * 100).toFixed(1)}%`;
  const base = Object.fromEntries(STEPS.map((id) => [id, $(id).querySelector(".say").textContent]));
  let picked = null; // 사람이 고른 세부: 문제의 id 또는 "price:품목". 없으면 값이 뛴 품목 문제부터
  let data = null;

  // big: 글자나 Node, say: 줄 목록. 둘 다 없으면 '-'와 뼈대 설명으로 되돌린다
  function fill(id, big, says) {
    const s = $(id);
    s.classList.toggle("none", big === null);
    s.querySelector(".big").replaceChildren(big === null ? "-" : big);
    s.querySelector(".say").textContent = says && says.length ? says.filter(Boolean).join(" ") : base[id];
  }
  function withUnit(v, unit) {
    const s = el("span", "", v);
    s.append(el("small", "", unit));
    return s;
  }
  function fromTo(a, b) {
    const s = el("span", "from-to");
    s.append(el("small", "", a), el("i", "", "→"), document.createTextNode(b));
    s.querySelector("i").setAttribute("aria-label", "에서");
    return s;
  }

  function renderPick(d, it) {
    const board = d.items.slice().sort((a, b) => b.change - a.change);
    $("pick").replaceChildren(...board.map((x) => {
      const b = el("button", x.level.startsWith("spike") ? `tile ${x.level.replace("_", "-")}` : "tile");
      b.type = "button";
      const id = `price:${x.label}`;
      b.dataset.id = id;
      b.setAttribute("aria-pressed", x === it ? "true" : "false");
      b.append(el("strong", "", x.label), changeEl(x.change, d.move), el("span", "t-price", `${won(x.today.price)}${per(x.basis)}`),
        el("span", "t-vol", tileVolume(x)));
      b.title = volumeText(x.volume, x.basis);
      b.addEventListener("click", () => choose(id, "pick"));
      return b;
    }));
    const vols = d.items.map((x) => x.volume).filter(Boolean);
    const short = vols.length && vols.every((v) => v.usual === null);
    $("board-note").textContent = [
      board.length ? "시황판에서 색이 깔린 칸은 평소보다 크게 벗어난 급등·급락입니다." : "",
      short ? `평소 물량과의 비교는 낙찰 기록이 ${d.min_usual_days}거래일 쌓이면 나타납니다(지금 ${Math.max(...vols.map((v) => v.days))}일).` : "",
      board.length && d.absent.length ? `오늘 견줄 값이 없는 품목: ${d.absent.join(", ")}.` : "",
    ].filter(Boolean).join(" ");
    if (!board.length) $("pick").replaceChildren(el("p", "note", "오늘 낙찰이 들어오면 품목이 채워집니다."));
    const day = d.day;
    $("day").textContent = day.date
      ? `${md(day.date)} (${wd(day.date)}) 거래일 · ${day.state === "진행 중" ? `경매 진행 중, ${hm(day.last_at)}까지` : "경매 마감"} · 전체 낙찰 ${n(day.trades)}건`
      : "아직 오늘 낙찰이 없습니다";
  }

  // 고기(실시간 경매)와 수산물(하루 한 번 조사). 누르면 시세 화면의 그 품목으로 간다
  function renderFood(d) {
    const f = d.food;
    const tile = (x, price, title) => {
      const a = el("a", x.level.startsWith("spike") ? `tile ${x.level.replace("_", "-")}` : "tile");
      a.href = `prices.html#${encodeURIComponent(x.key)}`;
      a.title = title;
      a.append(el("strong", "", x.label), el("span", "t-price", price), changeEl(x.change, d.move));
      return a;
    };
    const m = f.meat_day;
    $("meat-sub").textContent = f.meat.length
      ? `실시간 경매(${m.today ? `오늘 ${hm(m.last_at)}까지` : `${md(m.date)} 하루`}). 값은 지육 원/kg(부위 아님)이고, 평소와 견줍니다. 누르면 하루 흐름과 시장별 값이 보입니다.`
      : "소·돼지 경매가 시작되면 채워집니다.";
    $("fish-sub").textContent = f.fish.length
      ? `실시간이 아니라 하루 한 번 조사한 값입니다(${md(f.fish_day)}). 1주 전보다 많이 움직인 ${f.fish.length}가지이고, 누르면 전체 시세로 갑니다.`
      : "조사가격을 받으면 채워집니다.";
    $("pick-meat").replaceChildren(...f.meat.map((x) => tile(x, won(x.today.price), `${x.label} · ${n(x.today.n)}마리 낙찰`)));
    $("pick-fish").replaceChildren(...f.fish.map((x) => tile(x, `${won(x.today.price)}${per(x.basis)}`, x.label)));
  }

  function renderSteps(d, it) {
    if (!it) {
      STEPS.slice(0, 4).forEach((id) => fill(id, null));
    } else {
      const t = it.today;
      const u = it.usual;
      const live = d.day.state === "진행 중";
      fill("s-auction", withUnit(won(t.price), per(it.basis)), [
        `${it.label}${iga(it.label)} ${live ? "지금까지" : "하루 동안"} ${n(t.n)}건 낙찰됐습니다.`,
        it.market && it.market.share !== null ? `물량이 가장 많은 곳은 ${it.market.name}(${Math.round(it.market.share * 100)}%)입니다.` : "",
      ]);
      fill("s-price", changeEl(it.change, d.move), [
        `'${LEVEL[it.level] || "-"}'으로 봅니다. 평소 값은 직전 ${d.usual_days}거래일의 가운데 값, ${won(u.price)}${per(it.basis)}입니다.`,
        volumeSay(it),
      ]);
      const m = it.menu;
      if (m) {
        const late = m.day && m.day !== d.day.date ? `${md(m.day)} 경매가 기준입니다.` : "";
        fill("s-cost", fromTo(rate(m.ratio_usual), rate(m.ratio_now)), [
          `${m.name}의 원가율(재료 전체)입니다. 그중 ${it.label} ${kg(m.g)}g 값이 평소보다 ${n(Math.abs(Math.round(m.delta)))}원 ${m.delta >= 0 ? "더" : "덜"} 듭니다.`,
          m.missing.length ? `${m.missing.join("·")} 값은 빠져 있습니다.` : "", late,
        ]);
      } else fill("s-cost", null, [`${it.label} 때문에 크게 달라진 메뉴가 없습니다.`]);
      const o = it.order;
      if (!o) fill("s-order", null, [`${d.rules.propose_hour}시에 매장마다 살 양을 제안합니다.`]);
      else if (!o.total) fill("s-order", "0kg", [`매장 ${o.stores}곳 모두 남은 재고로 충분해 사지 않습니다.`]);
      else {
        fill("s-order", withUnit(`${kg(o.total)}kg`, `매장 ${o.stores}곳 합계`),
          [`${o.store}은 ${kg(o.qty)}kg입니다(${o.reason}).`, "포장 단위로 올려 정합니다."]);
      }
    }
    const a = d.approval;
    if (!a) { fill("s-approve", null); return; }
    const c = a.counts;
    const ok = (c.approved || 0) + (c.edited || 0);
    const today = a.order_day === d.today;
    const head = c.pending ? `승인 대기 ${c.pending}건` : ok ? `승인 ${ok}건` : c.rejected ? `반려 ${c.rejected}건` : `만료 ${c.expired || 0}건`;
    const rule = "승인하지 않으면 제안은 버려지고 매장이 예전 방식으로 주문합니다.";
    fill("s-approve", head, c.pending
      ? [`사람이 ${hm(a.deadline_at)}까지 승인해야 이 제안대로 주문됩니다.`, rule]
      : [`${today ? "오늘" : md(a.order_day)} 제안 ${a.total}건 중 ${ok}건을 사람이 승인했습니다.`, ok < a.total ? rule : ""]);
  }
  function volumeSay(it) {
    const v = it.volume;
    if (!v || !v.level) return "";
    if (v.level === "flat") return `들어온 물량(${amount(v.now, it.basis)})은 평소만큼입니다.`;
    return `들어온 물량(${amount(v.now, it.basis)})은 평소보다 ${Math.abs(v.change * 100).toFixed(0)}% ${v.level === "more" ? "많습니다" : "적습니다"}.`;
  }
  // 받침이 있으면 '이', 없으면 '가'
  function iga(w) {
    const code = w.charCodeAt(w.length - 1) - 0xac00;
    return code >= 0 && code < 11172 && code % 28 ? "이" : "가";
  }

  function renderTrend(d, it) {
    $("t-title").textContent = it ? `최근 거래일 하루 평균 (${per(it.basis)}, 오늘 값은 확정 전)` : "최근 거래일 하루 평균";
    if (!it) {
      $("legend-trend").replaceChildren();
      $("chart-trend").replaceChildren(el("p", "note", "오늘 낙찰이 들어오면 그려집니다."));
      table($("tbl-trend"), ["날짜", { t: "평균", num: 1 }], [], "아직 없음");
      return;
    }
    legend($("legend-trend"), trendLegend(it));
    trendChart($("chart-trend"), it);
    table($("tbl-trend"), ["날짜", { t: "평균", num: 1 }, "출처"],
      it.series.slice().reverse().map((p) => [`${p.d} (${wd(p.d)})`, won(p.p), srcText(p)]), "아직 없음");
  }

  // 칸이 좁아 물량은 짧게: 평소와 다르면 방향, 아니면 양. 자세한 말은 마우스를 올리거나 세부에서 본다
  function tileVolume(x) {
    const v = x.volume;
    if (!v || !v.done) return "";
    return v.level === "more" ? "물량 ▲" : v.level === "less" ? "물량 ▼" : amount(v.now, x.basis);
  }
  // ---- 시장 동향: 분야 네 줄을 한 그래프에, 중분류는 한 줄씩 작은 흐름과 막대로
  const FIELD = [["veg", "채소"], ["fruit", "과일"], ["meat", "고기"], ["fish", "수산물"]];
  const DAY = 86400000;
  const at = (d) => Date.parse(`${d}T00:00:00Z`);
  let focus = { field: null, mid: null }; // 강조한 분야, 겹쳐 볼 중분류
  function setFocus(field, mid) {
    focus = { field, mid };
    renderTrends(data);
  }
  function renderTrends(d) {
    const t = d.trend;
    if (!t) return;
    const by = Object.fromEntries(t.fields.map((f) => [f.key, f]));
    const mid = t.mids.find((m) => m.key === focus.mid) || null;
    const field = mid ? mid.field : by[focus.field] ? focus.field : null;
    const had = document.activeElement && document.activeElement.dataset ? document.activeElement.dataset.key : null;
    $("fields").replaceChildren(...FIELD.map(([key, label]) => {
      const f = by[key];
      const b = el("button", "field");
      b.type = "button";
      b.dataset.key = key;
      b.disabled = !f;
      b.setAttribute("aria-pressed", field === key ? "true" : "false");
      const name = el("span", "f-name");
      name.append(el("i", `sw ${key}`), document.createTextNode(label));
      b.append(name, f ? changeEl(f.change) : el("small", "", "모으는 중"));
      b.title = f ? `${label}: 한 달 전보다 ${pct(f.change)}` : `${label}: 한 달 전 값을 모으는 중입니다`;
      b.addEventListener("click", () => setFocus(field === key && !mid ? null : key, null));
      return b;
    }));
    fieldChart($("chart-fields"), t, field, mid);
    table($("tbl-fields"), ["날짜", ...t.fields.map((f) => ({ t: f.label, num: 1 }))],
      [...new Set(t.fields.flatMap((f) => f.points.map((p) => p[0])))].sort().reverse().map((day) => [`${day} (${wd(day)})`,
        ...t.fields.map((f) => { const p = f.points.find((x) => x[0] === day); return p ? pct(p[1]) : "-"; })]), "아직 없음");
    renderMids(t, mid);
    if (had) document.querySelector(`#card-fields [data-key="${had}"], #card-mids [data-key="${had}"]`)?.focus({ preventScroll: true });
  }
  function fieldChart(box, t, field, mid) {
    const lines = t.fields.map((f) => ({ cls: f.key, label: f.label, points: f.points, dim: field && f.key !== field }));
    if (mid) lines.push({ cls: "mid", label: mid.label, points: mid.points, dim: false });
    const m = { l: 44, r: 104, t: 12, b: 22 };
    const f = frame(box, `분야별 한 달 동향. ${t.fields.map((x) => `${x.label} ${pct(x.change)}`).join(", ")}`, m, 110);
    if (!lines.length) { noneText(f, m, "한 달 전 값이 모이면 그려집니다"); box.append(f.s); return; }
    const vals = lines.flatMap((l) => l.points.map((p) => p[1]));
    const [lo, hi, ticks] = niceRange(Math.min(0, ...vals), Math.max(0, ...vals));
    const days = [...new Set(lines.flatMap((l) => l.points.map((p) => p[0])))].sort();
    const a = at(days[0]);
    const z = Math.max(at(days[days.length - 1]), a + DAY);
    const x = (day) => m.l + ((at(day) - a) / (z - a)) * f.iw;
    const y = (v) => m.t + (1 - (v - lo) / (hi - lo)) * f.ih;
    yAxis(f.s, ticks, y, m, f.W, (v) => `${v > 0 ? "+" : ""}${Math.round(v * 100)}%`);
    f.s.append(svg("line", { x1: m.l, x2: m.l + f.iw, y1: y(0), y2: y(0), class: "zero" }));
    const span = Math.round((z - a) / DAY);
    const step = Math.max(1, Math.ceil(span / Math.max(2, Math.floor(f.iw / 70))));
    for (let back = 0; back <= span; back += step) {
      const day = new Date(z - back * DAY).toISOString().slice(0, 10);
      const tx = svg("text", { x: x(day), y: f.H - 6, "text-anchor": "middle", class: "tick" });
      tx.textContent = back === 0 && day === t.day && t.live ? "오늘" : md(day);
      f.s.append(tx);
    }
    for (const l of lines) {
      const g = svg("g", { class: l.dim ? "dim" : "" });
      g.append(svg("path", { d: l.points.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(""), class: `fl ${l.cls}` }));
      const dots = l.points.length < 8 ? l.points : l.points.slice(-1);
      for (const p of dots) g.append(svg("circle", { cx: x(p[0]), cy: y(p[1]), r: 4.5, class: `fp ${l.cls}` }));
      f.s.append(g);
    }
    // 끝 이름표: 서로 겹치면 아래로 밀고, 넘치면 전체를 끌어올린다
    const ends = lines.map((l) => ({ l, y: y(l.points[l.points.length - 1][1]) })).sort((p, q) => p.y - q.y);
    ends.forEach((e, i) => { if (i) e.y = Math.max(e.y, ends[i - 1].y + 16); });
    const bottom = m.t + f.ih;
    for (let i = ends.length - 1, max = bottom; i >= 0; i -= 1, max -= 16) ends[i].y = Math.min(ends[i].y, max);
    for (const e of ends) {
      const tx = svg("text", { x: m.l + f.iw + 10, y: e.y + 4, class: e.l.dim ? "f-label dim" : "f-label" });
      tx.textContent = `${e.l.label} ${pct(e.l.points[e.l.points.length - 1][1])}`;
      f.s.append(tx);
    }
    const lead = lines.find((l) => !l.dim) || lines[0];
    hover(f, m, days.map(x), (i) => {
      const day = days[i];
      const rows = lines.map((l) => [l, l.points.filter((p) => p[0] <= day).pop()]).filter(([, p]) => p);
      const own = rows.find(([l]) => l === lead);
      return { x: x(day), y: y((own || rows[0])[1][1]), text: `${day} (${wd(day)}) · 한 달 전과 견줘\n${rows.map(([l, p]) => `${l.label} ${pct(p[1])}${p[0] === day ? "" : ` (${md(p[0])} 값)`}`).join("\n")}` };
    });
    box.append(f.s);
  }
  function renderMids(t, mid) {
    // 막대는 모든 줄이 같은 눈금이고 0의 자리도 같다. 오른 쪽이 길면 그만큼 0을 왼쪽에 둔다
    const lo = Math.min(-0.02, ...t.mids.map((m) => m.change));
    const hi = Math.max(0.02, ...t.mids.map((m) => m.change));
    const scale = (v) => ((v - lo) / (hi - lo)) * 100;
    const groups = FIELD.map(([key, label]) => {
      const rows = t.mids.filter((m) => m.field === key).sort((a, b) => b.change - a.change);
      if (!rows.length) return null;
      const s = el("section", "mid-group");
      const h = el("h3");
      h.append(el("i", `sw ${key}`), document.createTextNode(label));
      s.append(h, ...rows.map((m) => midRow(m, m === mid, scale)));
      return s;
    });
    const cols = el("div", "mid-cols");
    const left = el("div");
    const right = el("div");
    left.append(...groups.slice(0, 1).filter(Boolean));
    right.append(...groups.slice(1).filter(Boolean));
    cols.append(...[left, right].filter((c) => c.children.length));
    $("mids").replaceChildren(t.mids.length ? cols : el("p", "note", "한 달 전 값이 모이면 채워집니다."));
    $("mid-say").textContent = mid
      ? `${mid.label} 안에서: ${mid.items.map((i) => `${i.label} ${pct(i.change)}`).join(" · ")}${mid.n > mid.items.length ? ` 등 ${mid.n}품목` : ""}`
      : "선은 한 달 흐름, 막대는 오르내린 폭. 누르면 품목이 나옵니다.";
  }
  function midRow(m, on, scale) {
    const b = el("button", "mid");
    b.type = "button";
    b.dataset.key = m.key;
    b.setAttribute("aria-pressed", on ? "true" : "false");
    const name = el("span", "m-name", m.label);
    if (m.eg !== m.label) name.append(el("small", "", m.eg));
    const a = at(m.points[0][0]);
    const z = at(m.points[m.points.length - 1][0]);
    const top = Math.max(0.1, ...m.points.map((p) => Math.abs(p[1]))); // 흐름은 모양만 본다. ±10%보다 작은 움직임은 크게 부풀리지 않는다
    const sy = (v) => 12 - (v / top) * 11;
    const spark = svg("svg", { viewBox: "0 0 100 24", preserveAspectRatio: "none", "aria-hidden": "true" });
    spark.append(svg("line", { x1: 0, x2: 100, y1: 12, y2: 12, class: "axis" }),
      svg("path", { d: m.points.map((p, i) => `${i ? "L" : "M"}${(((at(p[0]) - a) / (z - a || 1)) * 100).toFixed(1)},${sy(p[1]).toFixed(1)}`).join(""), class: "spark" }));
    const bar = svg("svg", { "aria-hidden": "true" });
    const zero = scale(0);
    const end = scale(m.change);
    bar.append(svg("rect", { x: `${Math.min(zero, end)}%`, y: 5, width: `${Math.abs(end - zero)}%`, height: 12, rx: 2, class: m.change >= 0 ? "up" : "down" }),
      svg("line", { x1: `${zero}%`, x2: `${zero}%`, y1: 0, y2: 22, class: "axis" }));
    b.append(name, spark, bar, changeEl(m.change));
    b.addEventListener("click", () => setFocus(on ? null : m.field, on ? null : m.key));
    withTip(b, `${m.label} (${m.points[0][0]} → ${m.points[m.points.length - 1][0]})\n${m.items.map((i) => `${i.label} ${pct(i.change)}`).join("\n")}`);
    return b;
  }
  function renderExplain(d) {
    const e = d.explain;
    $("e-line").hidden = !e;
    if (!e) return;
    $("e-head").textContent = e.sim ? `(가상 응답) ${e.headline}` : e.headline;
    $("e-sub").textContent = `${mdhm(e.at)}에 씀 · 문장 ${e.total}개 중 ${e.passed}개 검증 통과`;
  }

  const TAG = { now: "오늘 결정", warn: "문제", info: "알아 둘 것" };
  function mark(fake) { return el("span", fake ? "mark fake" : "mark real", fake ? "가상" : "실제"); }
  function renderIssues(d, id) {
    $("issues").replaceChildren(...d.issues.list.map((x) => {
      const b = el("button", "issue");
      b.type = "button";
      b.dataset.id = x.id;
      b.setAttribute("aria-pressed", x.id === id ? "true" : "false");
      b.append(el("span", `itag ${x.level}`, TAG[x.level]), el("strong", "", x.title), el("span", "i-val", x.value), el("span", "i-sub", x.sub));
      b.addEventListener("click", () => choose(x.id, "issues"));
      return b;
    }));
    const more = d.issues.more;
    $("issue-more").textContent = !d.issues.list.length ? "지금 눈에 띄는 문제가 없습니다. 시황판에서 품목을 눌러 세부를 볼 수 있습니다."
      : more.length ? `급등한 품목이 더 있습니다: ${more.join(", ")}. 시황판에서 누르면 세부가 나옵니다.` : "";
  }
  function renderDetail(d, id, it) {
    const x = d.issues.list.find((v) => v.id === id && v.kind !== "price");
    $("d-price").hidden = !!x;
    $("d-other").hidden = !x;
    if (x) {
      $("d-title").textContent = x.title;
      $("d-mark").replaceChildren(mark(x.fake));
      $("d-say").textContent = x.say;
      table($("tbl-issue"), x.head.map((t, i) => (i && x.kind !== "data" ? { t, num: 1 } : t)), x.rows, "없음");
      $("d-link").href = x.link[0];
      $("d-link").textContent = x.link[1];
      return;
    }
    $("d-title").textContent = it ? `${it.label}, 경매에서 발주까지` : "품목 하나가 거쳐 가는 과정";
    $("d-mark").replaceChildren();
    $("d-say").textContent = it ? "도매시장에서 바뀐 값이 메뉴 원가와 내일 발주로 이어지는 과정입니다." : "오늘 낙찰이 들어오면 숫자가 채워집니다.";
    $("s-price").querySelector(".more").href = it ? `prices.html#${encodeURIComponent(it.label)}` : "prices.html";
    renderSteps(d, it);
    renderTrend(d, it);
  }
  function renderAdvice(d) {
    $("advice").replaceChildren(...d.advice.map((a) => {
      const c = el("article", "adv");
      const top = el("div", "adv-top");
      top.append(el("strong", "", a.who), el("small", "", a.org), mark(a.fake));
      const go = el("a", "more", a.link[1]);
      go.href = a.link[0];
      const dl = el("dl");
      dl.append(el("dt", "", "지금 되는 것"), el("dd", "", a.now), el("dt", "next", "넓힐 수 있는 것"), el("dd", "", a.next));
      c.append(top, el("h3", "", a.title), el("p", "", a.why), go, dl);
      return c;
    }));
  }

  // 고른 것이 사라졌으면(값이 바뀌어 문제에서 빠짐) 처음 고르는 것으로 돌아간다
  function current(d) {
    const ids = d.issues.list.map((x) => x.id).concat(d.items.map((x) => `price:${x.label}`));
    if (ids.includes(picked)) return picked;
    const first = d.issues.list.find((x) => x.kind === "price") || d.issues.list[0];
    return first ? first.id : ids[0] || null;
  }
  function choose(id, from) {
    picked = id;
    render(data, Math.floor(Date.now() / 1000));
    [...$(from).children].find((b) => b.dataset.id === id)?.focus({ preventScroll: true });
    $("d-title").closest(".card").querySelector(".scroll").scrollTop = 0;
    showPane($("detail"));
  }
  for (const b of $("kinds").children) {
    b.addEventListener("click", () => {
      for (const x of $("kinds").children) {
        x.setAttribute("aria-pressed", x === b ? "true" : "false");
        $(x.dataset.kind).hidden = x !== b;
      }
    });
  }
  function itemOf(d, id) { return d.items.find((x) => `price:${x.label}` === id) || null; }
  function render(d, now) {
    data = d;
    const id = current(d);
    const it = itemOf(d, id);
    renderStatus(d, now);
    $("glance").replaceChildren(...d.glance.map((g) => kpi(g.label, g.value, "", g.sub, g.level)));
    renderExplain(d);
    renderPick(d, it);
    renderFood(d);
    renderTrends(d); // 위쪽 줄이 다 놓인 뒤에 그려야 그래프가 남은 높이에 맞는다
    renderIssues(d, id);
    renderDetail(d, id, it);
    renderAdvice(d);
    $("foot-method").textContent = ` 원가는 경매가에 유통 비용을 더해(×${d.markup}) 계산합니다.`;
  }
  start({ url: "data/home.json", render, tick: renderStatus, resize: (d) => { renderTrends(d); renderDetail(d, current(d), itemOf(d, current(d))); } });
})();
