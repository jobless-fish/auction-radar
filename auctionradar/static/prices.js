// auction-radar 시세 화면(prices.html). data/prices.json을 읽어 그린다 (서버가 1분마다 새로 만든다).
// 공통 도구는 common.js(window.AR). 데이터의 글자는 모두 textContent로만 넣는다(innerHTML 없음).
(() => {
  "use strict";
  const { $, hm, n, el, table, withTip, svg, renderStatus, kpi, showPane, start,
    won, pct, md, wd, changeEl, amount, niceRange, frame, yAxis, noneText, legend, hover,
    per, srcText, trendLegend, usualLine, trendChart } = window.AR;

  const LEVEL = {
    spike_up: ["spike-up", "▲ 급등"], up: ["up", "▲ 상승"], flat: ["flat", "– 보합"], down: ["down", "▼ 하락"],
    spike_down: ["spike-down", "▼ 급락"], thin: ["muted", "데이터 부족"], no_usual: ["muted", "평소 없음"], no_today: ["muted", "오늘 없음"],
  };
  const ORDER_NULL = ["thin", "no_usual", "no_today"];
  const HINT = {
    watch: "오늘 낙찰 평균을 평소(직전 7거래일 하루 값의 중앙값)와 견줍니다. 줄을 누르면 자세히 보이고, 변화나 메뉴 영향 순서로 줄 세울 수 있습니다.",
    other: "관심 품목 밖에서 오늘 많이 거래된 농산물입니다. 오늘 낙찰 평균을 평소와 견줍니다.",
    meat: "소·돼지가 한 마리씩 낙찰될 때마다 들어옵니다. 값은 삼겹살 같은 부위가 아니라 지육(손질해 통째로 매단 고기) 1kg 값입니다.",
    fish: "경매가 아니라 하루 한 번 조사한 평균값입니다(실시간 아님). 자료에 함께 오는 1주 전 값과 견줍니다.",
  };
  let group = "watch";
  let sortBy = "change"; // change: 비싸진 순, impact: 가상 메뉴에 돈이 더 드는 순
  let selected = null;
  let data = null;

  const isSurvey = (item) => item.kind === "survey";
  const foodItems = (d) => d.food.meat.items.concat(d.food.meat.survey.items, d.food.fish.items);
  const allItems = (d) => d.items.concat(foodItems(d));
  function groupOf(d, item) {
    if (d.food.fish.items.includes(item)) return "fish";
    return foodItems(d).includes(item) ? "meat" : item.watch ? "watch" : "other";
  }
  const dayOf = (d, item) => (item.kind === "auction" ? d.food.meat.day : d.day);

  function levelTip(item, m) {
    if (isSurvey(item)) return item.change === null ? "1주 전 값이 없어 견주지 않습니다" : `1주 전보다 ${pct(item.change)} (±${m.move * 100}% 넘으면 상승·하락, ±${m.spike * 100}% 넘으면 급등·급락)`;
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
    const b = el("span", `lvl ${cls}`, isSurvey(item) && item.level === "no_usual" ? "견줄 값 없음" : text);
    if (m) withTip(b, levelTip(item, m));
    return b;
  }

  // ---- 오늘 흐름: 15분 평균(선) + 가운데 50% 범위(띠) + 평소(점선) ---------------
  function flowChart(box, item, bucketMin) {
    const m = { l: 52, r: 68, t: 10, b: 22 };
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
  function impactOf(d, it) { return (it.watch && d.impact && d.impact[it.label]) || null; }
  function won7(d, it) { const m = impactOf(d, it); return m ? m.won7 : 0; }
  function moneyEl(v, quiet) {
    const s = el("span", "chg");
    const dir = v > 0 ? "up" : v < 0 ? "down" : "flat";
    const a = el("i", quiet ? "flat" : dir, dir === "up" ? "▲" : dir === "down" ? "▼" : "–");
    a.setAttribute("aria-hidden", "true");
    s.append(a, document.createTextNode(`${v > 0 ? "+" : v < 0 ? "-" : ""}${won(Math.abs(v))}원`));
    return s;
  }
  function visible(d) {
    if (group === "meat") return d.food.meat.items.filter((i) => i.today || i.usual).concat(d.food.meat.survey.items);  // 등급 순서 그대로
    if (group === "fish") return d.food.fish.items;
    const items = d.items.filter((i) => (group === "watch" ? i.watch : !i.watch));
    const withChg = items.filter((i) => i.change !== null && !ORDER_NULL.includes(i.level)).sort((a, b) => b.change - a.change);
    if (group === "watch" && sortBy === "impact") withChg.sort((a, b) => won7(d, b) - won7(d, a));
    const rest = items.filter((i) => !withChg.includes(i));
    return withChg.concat(rest);
  }

  function meatWhen(day) {
    if (!day.date) return "아직 받은 낙찰 없음";
    return day.state === "진행 중" ? `진행 중 · 마지막 낙찰 ${hm(day.last_at)}` : `${day.state} · ${hm(day.first_at)}~${hm(day.last_at)}`;
  }
  function foodKpis(d) {
    if (group === "fish") {
      const f = d.food.fish;
      const names = (a) => (a.length ? `${a.slice(0, 4).join(", ")}${a.length > 4 ? ` 외 ${a.length - 4}` : ""}` : "없음");
      return [
        kpi("조사일", f.day ? md(f.day) : "-", f.day ? `(${wd(f.day)})` : "", "하루 한 번 조사 · 실시간 아님"),
        kpi("수산물", n(f.items.length), "품목", "품종·등급까지 나눈 수"),
        kpi("1주 전보다 오름", n(f.up.length), "품목", names(f.up)),
        kpi("1주 전보다 내림", n(f.down.length), "품목", names(f.down)),
        kpi("1주 전과 비슷", n(f.items.filter((i) => i.level === "flat").length), "품목", `±${d.method.move * 100}% 안에서 움직임`),
      ];
    }
    const m = d.food.meat;
    const one = (key, name) => {
      const i = m.items.find((x) => x.key === key);
      const t = i && i.today;
      return kpi(name, t ? won(t.price) : "-", t ? per("kg") : "", t ? (i.change === null ? "평소를 낼 기록이 아직 적음" : `평소보다 ${pct(i.change)}`) : "낙찰 없음", i && i.level === "spike_up" ? "warn" : "");
    };
    return [
      kpi("경매일", m.day.date ? md(m.day.date) : "-", m.day.date ? `(${wd(m.day.date)})` : "", meatWhen(m.day)),
      kpi("낙찰", n(m.day.cattle + m.day.pig - m.day.unsold), "마리", `소 ${n(m.day.cattle)} · 돼지 ${n(m.day.pig)}${m.day.unsold ? ` 가운데 유찰 ${n(m.day.unsold)}` : ""}`),
      one("meat:hanwoo", "한우 평균"), one("meat:yukwoo", "육우 평균"), one("meat:pig", "돼지 평균 (등외 제외)"),
    ];
  }

  function renderKpis(d) {
    if (group === "meat" || group === "fish") { $("kpis").replaceChildren(...foodKpis(d)); return; }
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
    const watch = group === "watch";
    const fish = group === "fish";
    const COLS = fish ? 6 : 7;
    $("t-hint").textContent = HINT[group];
    const heads = fish ? [["품목"], ["조사 값", "num"], ["1주 전", "num"], ["변화", "num"], ["1달 전보다", "num hide-sm"], ["판정"]] : [["품목"], ["오늘 평균", "num"], ["평소", "num"], watch ? ["변화", "num", "change"] : ["변화", "num"], ["추이", "hide-sm"],
      watch ? ["메뉴 영향", "num hide-sm", "impact"] : [group === "meat" ? "마리" : "낙찰", "num hide-sm"], ["판정"]];
    const thead = el("thead");
    const htr = el("tr");
    heads.forEach(([t, cls, key]) => {
      const th = el("th", cls || "", key ? "" : t);
      if (key) {
        const b = el("button", "sort", t);
        b.type = "button";
        b.dataset.sort = key;
        if (key === "impact") withTip(b, "오늘 값이 평소와 다른 만큼, 가상 식당이 지난 7일 판 그릇 수로 치면 더 들거나 덜 드는 돈");
        if (sortBy === key) th.setAttribute("aria-sort", "descending");
        b.addEventListener("click", () => { sortBy = key; renderTable(d); $("tbl-prices").querySelector(`[data-sort="${key}"]`)?.focus(); });
        th.append(b);
      }
      htr.append(th);
    });
    thead.append(htr);
    const tbody = el("tbody");
    const items = visible(d);
    if (!items.length) {
      const r = el("tr");
      const td = el("td", "empty", group === "other" ? "고른 거래일에 많이 거래된 품목이 아직 없습니다" : "아직 받은 자료가 없습니다");
      td.colSpan = heads.length;
      r.append(td);
      tbody.append(r);
    }
    let part = "";
    for (const it of items) {
      if (group === "meat" && isSurvey(it) && !part) {
        part = "축산물 조사가격 · 하루 한 번 (평소 칸은 1주 전 값)";
        const r = el("tr", "part");
        const c = el("td", "", part);
        c.colSpan = COLS;
        r.append(c);
        tbody.append(r);
      }
      const tr = el("tr", `row${it.key === selected ? " sel" : ""}`);
      tr.tabIndex = 0;
      tr.setAttribute("aria-selected", it.key === selected ? "true" : "false");
      const name = el("span", "item", it.label);
      name.append(el("small", "unit", isSurvey(it) ? `${per(it.basis)} · ${it.se}` : per(it.basis)));
      const td = (child, cls) => { const c = el("td", cls || ""); if (child instanceof Node) c.append(child); else c.textContent = child; return c; };
      const month = isSurvey(it) && it.ago.mm1 ? it.today.price / it.ago.mm1 - 1 : null;
      if (isSurvey(it)) {
        tr.append(td(name), td(won(it.today.price), "num"), td(won(it.ago.ww1), "num muted"), td(changeEl(it.change, d.method.move), "num"));
        if (fish) tr.append(td(changeEl(month, d.method.move), "num hide-sm"));
        else tr.append(td("", "hide-sm"), td("-", "num hide-sm"));
        tr.append(td(badge(it, d.method)));
      } else tr.append(
        td(name),
        td(it.today ? won(it.today.price) : "-", "num"),
        td(it.usual ? won(it.usual.price) : "-", "num muted"),
        td(changeEl(it.change, d.method.move), "num"),
        td(spark(it), "hide-sm"),
        td(watch ? (impactOf(d, it) ? moneyEl(impactOf(d, it).won7, it.level === "flat") : "-") : it.today ? n(it.today.n) : "-", "num hide-sm"),
        td(badge(it, d.method)),
      );
      const pick = () => {
        selected = it.key;
        renderTable(d);
        renderDetail(d);
        showPane($("card-detail"));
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

  function volumeSub(v, basis, m) {
    if (!v) return "";
    if (!v.done) return "아직 덜 모여 견주지 않음";
    if (v.usual === null) return `평소 물량을 잴 기록이 ${v.days}일(${m.min_usual_days}일부터 견줌)`;
    return `평소 ${amount(v.usual, basis)}보다 ${pct(v.change)}`;
  }
  function renderImpact(d, it) {
    const m = impactOf(d, it);
    $("d-impact").hidden = !m;
    if (!m) return;
    $("d-impact-sum").replaceChildren("지난 7일 판매로 치면 ", moneyEl(m.won7, it.level === "flat"));
    table($("tbl-impact"), ["메뉴", { t: "한 그릇에 쓰는 양", num: 1 }, { t: "한 그릇 차이", num: 1 }, { t: "7일 합계", num: 1 }],
      m.menus.map((r) => [r.name, `${n(r.g)}g`, moneyEl(Math.round(r.bowl), it.level === "flat"), moneyEl(r.won7, it.level === "flat")]), "");
  }

  // 조사가격 세부: 1일·1주·1달·1년 전과 견준다. 경매 흐름과 시장별 값은 없다
  function renderSurvey(d, it) {
    const p = it.today.price;
    const a = it.ago;
    $("d-title").textContent = it.label;
    $("d-level").replaceChildren(badge(it, d.method));
    $("d-sub").textContent = `${it.group} · ${it.se} · ${it.grade ? `${it.grade} · ` : ""}${per(it.basis)} · ${md(it.date)} (${wd(it.date)}) 조사 · 하루 한 번 조사한 평균이고 실시간 경매가 아닙니다`;
    $("d-nums").replaceChildren(
      stat("조사 값", `${won(p)}${per(it.basis)}`, `${it.se} 평균`),
      stat("1주 전", won(a.ww1), a.ww1 ? per(it.basis) : "자료 없음"),
      stat("1주 전 대비", changeEl(it.change, d.method.move), "판정의 기준"),
      it.others.length ? stat(it.others[0].se, `${won(it.others[0].price)}${per(it.others[0].basis)}`, "같은 품목의 다른 값") : stat("1년 전", won(a.yy1), a.yy1 ? per(it.basis) : "자료 없음"),
    );
    $("d-survey-unit").textContent = per(it.basis);
    table($("tbl-survey"), ["견준 때", { t: "그때 값", num: 1 }, { t: "지금은", num: 1 }],
      [["1일 전", a.dd1], ["1주 전", a.ww1], ["1달 전", a.mm1], ["1년 전", a.yy1]].map(([t, v]) => [t, won(v), changeEl(v ? p / v - 1 : null, d.method.move)]));
    $("d-survey-note").textContent = it.series.length < 3 ? `조사 값 그래프는 ${it.series.length}일 모였고, 3일이 쌓이면 나타납니다.` : "";
    if (it.series.length >= 3) {
      $("d-trend-name").textContent = "최근 조사 값";
      $("d-trend-unit").textContent = per(it.basis);
      drawTrend(it);
    }
  }
  function drawTrend(it) {
    legend($("legend-trend"), trendLegend(it));
    trendChart($("chart-trend"), it);
    table($("tbl-trend"), ["날짜", { t: "평균", num: 1 }, "출처", { t: "건·행", num: 1 }],
      it.series.slice().reverse().map((p) => [`${p.d} (${wd(p.d)})`, won(p.p), srcText(p), n(p.n)]), "아직 모은 날이 없습니다");
  }

  function renderDetail(d) {
    const it = allItems(d).find((i) => i.key === selected);
    if (!it) return;
    const sv = isSurvey(it);
    const meat = it.kind === "auction";
    $("d-survey").hidden = !sv;
    $("d-auction").hidden = sv;
    $("d-markets").hidden = sv;
    $("d-trend").hidden = sv && it.series.length < 3;
    $("d-check").hidden = sv;
    if (sv) { $("d-impact").hidden = true; renderSurvey(d, it); return; }
    const day = dayOf(d, it);
    $("d-trend-name").textContent = "최근 거래일 하루 평균";
    const t = it.today;
    $("d-title").textContent = it.label;
    $("d-level").replaceChildren(badge(it, d.method));
    $("d-sub").textContent = `${it.group ? `${it.group} · ` : ""}${per(it.basis)} · ${day.date ? `거래일 ${md(day.date)} (${day.state})` : "거래일 없음"} ${t && t.first_at ? ` · 낙찰 ${hm(t.first_at)}~${hm(t.last_at)}` : ""} · ${meat ? "부위가 아닌 지육 값" : "오늘 값은 낙찰 원본으로 계산한 잠정 값"}`;
    $("d-flow-unit").textContent = `${per(it.basis)} · ${d.method.bucket_min}분 단위`;
    $("d-trend-unit").textContent = `${per(it.basis)} · ${meat ? "무게로 가중한 평균" : "지난 날은 정산정보 우선"}`;
    $("d-nums").replaceChildren(
      stat("오늘 평균", t ? `${won(t.price)}${per(it.basis)}` : "-", t ? `물량 가중 · ${n(t.n)}${meat ? "마리" : "건"}` : "고른 거래일에 낙찰 없음"),
      stat("평소", it.usual ? `${won(it.usual.price)}${per(it.basis)}` : "-",
        it.usual ? `${md(it.usual.from)}~${md(it.usual.to)} 중 ${it.usual.days}일의 중앙값` : `값이 있는 날이 ${d.method.min_usual_days}일 미만`),
      stat("평소 대비", changeEl(it.change, d.method.move), it.sigma ? `평소 흔들림 하루 ±${(it.sigma * 100).toFixed(1)}%` : "흔들림을 잴 기록이 아직 적음"),
      stat("오늘 물량", it.volume ? amount(it.volume.now, it.basis) : "-", volumeSub(it.volume, it.basis, d.method)),
    );
    renderImpact(d, it);
    legend($("legend-flow"), [["line", `${d.method.bucket_min}분 평균`], ["band", "가운데 50% 범위"], ["usual", "평소"]]);
    flowChart($("chart-flow"), it, d.method.bucket_min);
    table($("tbl-flow"), ["시각", { t: "평균", num: 1 }, { t: "가운데 50%", num: 1 }, { t: "낙찰", num: 1 }],
      it.flow.map((b) => [hm(b.t), won(b.p), `${won(b.lo)}~${won(b.hi)}`, n(b.n)]), "오늘 낙찰 없음");
    drawTrend(it);
    table($("tbl-markets"), ["시장", { t: "평균", num: 1 }, { t: "오늘 평균 대비", num: 1 }, { t: "낙찰", num: 1 }, { t: "물량 비중", num: 1, cls: "hide-sm" }],
      it.markets.map((mk) => [mk.name, won(mk.p), changeEl(t && t.price ? mk.p / t.price - 1 : null), n(mk.n),
        mk.share === null ? "-" : `${(mk.share * 100).toFixed(1)}%`]), "오늘 낙찰 없음");
    if (meat) {
      $("d-check").textContent = "축산물품질평가원이 받는 낙찰을 한 마리씩 모아 계산했습니다. 값이 0인 유찰은 뺐고, 돼지 평균은 탕박만, 등외를 빼고 냅니다. 소의 지난날 가운데 낙찰을 다 모으지 못한 날은 평가원이 낸 시장별 하루 평균을 마릿수로 가중해 씁니다. 등급별 평소는 직접 모은 날이 3일 쌓이면 나타납니다. 시장에서 자료가 늦게 오면 값이 나중에 조금 바뀔 수 있습니다.";
      return;
    }
    const c = it.check;
    $("d-check").textContent = c
      ? `같은 날 두 출처 대조 (${md(c.day)}): 낙찰 원본 집계 ${won(c.rt)} · 정산정보 ${won(c.settle)} → 차이 ${pct(c.diff)}. 차이가 크면 단위·가격 해석을 다시 봐야 합니다.`
      : "낙찰 원본과 정산정보가 같은 날 모두 다 모인 적이 아직 없어 견주지 않았습니다(가격 해석 확인용).";
  }

  function renderFoot(d) {
    const m = d.method;
    $("foot-method").textContent = ` 판정: 평소(직전 ${m.usual_days}거래일 하루 값의 중앙값, 값이 있는 날 ${m.min_usual_days}일 이상) 대비 ±${m.move * 100}% 넘으면 상승·하락, ±${m.spike * 100}%를 넘고 평소 흔들림의 ${m.spike_z}배도 넘으면 급등·급락. 오늘 낙찰이 ${m.min_trades}건 미만이면 판정하지 않습니다. 원/kg은 낙찰가를 포장 하나의 무게로 나눠 물량으로 가중한 평균이고, 같은 날·품목에서 단가 중앙값의 ${m.outlier}배를 넘거나 1/${m.outlier}에 못 미치는 행은 뺍니다.`;
  }

  function setGroup(g) {
    group = g;
    for (const x of document.querySelectorAll(".seg button")) x.setAttribute("aria-selected", x.dataset.group === g ? "true" : "false");
  }

  function render(d, now) {
    renderStatus(d, now);
    if (!data && location.hash) {  // 첫 화면에서 품목을 골라 들어온 경우 (prices.html#상추)
      let want = "";
      try { want = decodeURIComponent(location.hash.slice(1)); } catch { /* 잘못된 주소는 무시 */ }
      const hit = d.items.find((i) => i.watch && i.label === want) || foodItems(d).find((i) => i.key === want);
      if (hit) { selected = hit.key; setGroup(groupOf(d, hit)); showPane($("card-detail")); }
    }
    data = d;
    renderKpis(d);
    const items = visible(d);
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
      setGroup(b.dataset.group);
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
