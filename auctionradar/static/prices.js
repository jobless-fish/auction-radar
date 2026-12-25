// auction-radar 시세 화면(prices.html). data/prices.json을 읽어 그린다 (서버가 1분마다 새로 만든다).
// 공통 도구는 common.js(window.AR). 데이터의 글자는 모두 textContent로만 넣는다(innerHTML 없음).
(() => {
  "use strict";
  const { $, hm, n, el, table, withTip, svg, renderStatus, kpi, showPane, start,
    won, pct, md, wd, changeEl, amount, niceRange, frame, yAxis, noneText, legend, hover,
    per, perOf, dayText, srcText, trendLegend, usualLine, trendChart, hideTip } = window.AR;

  const LEVEL = {
    spike_up: ["spike-up", "▲ 급등"], up: ["up", "▲ 상승"], flat: ["flat", "– 보합"], down: ["down", "▼ 하락"],
    spike_down: ["spike-down", "▼ 급락"], thin: ["muted", "데이터 부족"], no_usual: ["muted", "평소 없음"], no_today: ["muted", "오늘 없음"],
  };
  const ORDER_NULL = ["thin", "no_usual", "no_today"];
  const HINT = {
    veg: "오늘 낙찰 평균을 평소(직전 7거래일 하루 값의 중앙값)와 견줍니다. 표 머리를 누르면 종류별, 변화, 낙찰 순으로 바뀝니다.",
    fruit: "오늘 낙찰 평균을 평소(직전 7거래일 하루 값의 중앙값)와 견줍니다. 표 머리를 누르면 종류별, 변화, 낙찰 순으로 바뀝니다.",
    etc: "경매 값은 들어오는 대로 바뀝니다. 조사가격은 하루 한 번 바뀌어, 평소 칸에 1주 전 값을 둡니다.",
    meat: "소·돼지 경매 값은 한 마리씩 낙찰될 때마다 들어오고, 아래 부위별·닭·계란·수입 고기는 하루나 한 달에 한 번 나오는 값입니다. 소·돼지 값은 삼겹살 같은 부위가 아니라 지육(손질해 통째로 매단 고기) 1kg 값입니다.",
    fish: "도매시장 경매 값은 들어오는 대로 바뀝니다. 이름 뒤 괄호는 자료에 적힌 상태(신선·냉동·활·건제품)입니다. 조사가격은 하루 한 번 바뀝니다.",
  };
  const GROUPS = [["veg", "채소"], ["fish", "수산물"], ["fruit", "과일"], ["meat", "육류"], ["etc", "곡물·그 밖"]];
  const MIDS = ["잎채소", "뿌리채소", "양념채소", "열매채소", "서양채소", "버섯", "감자·고구마", "산나물", "나무 과일", "열매 과일", "밤·견과",
    "생선", "오징어·낙지", "조개·전복", "게·새우", "멍게·해삼", "해조류", "김·미역·건어물", "어묵·젓갈", "민물고기",
    "곡물·콩", "깨·땅콩", "약초·인삼", "가공식품"]; // 첫 화면과 같은 순서
  let group = "veg";
  let sortBy = ""; // 비면 종류별 묶음. 아니면 누른 제목(SORT의 이름)
  let sortDir = -1; // -1 큰 것부터, 1 작은 것부터
  let query = "";
  let detail = null; // 누른 품목의 세부 {key, generated_at, flow, markets, origins, check, survey} (data/item/*.json)
  let selected = null;
  let data = null;

  const isSurvey = (item) => item.kind === "survey";
  const agoOf = (item) => item.ago[item.vs || "ww1"]; // 조사 값은 1주 전과, 한 달에 한 번 나오는 수입 단가는 한 달 전과 견준다
  const agoName = (item) => ({ mm1: "한 달 전", usual: "평소" }[item.vs] || "1주 전");
  const foodItems = (d) => d.food.meat.items.concat(d.food.meat.survey.items, d.food.meat.quotes.items, d.food.fish.items, d.food.fish.landing.items);
  const farmItems = (d) => d.items.filter((i) => i.today || i.usual).concat(d.food.farm.items);
  const allItems = (d) => farmItems(d).concat(foodItems(d));
  function groupOf(d, item) {
    if (d.food.fish.items.includes(item) || d.food.fish.landing.items.includes(item)) return "fish";
    return foodItems(d).includes(item) ? "meat" : item.field;
  }
  const RAW = "횟감";
  const midRank = (i) => (i.mid === RAW ? -1 : i.part ? -0.5 : isSurvey(i) ? 200 : !i.today ? 300 : MIDS.includes(i.mid) ? MIDS.indexOf(i.mid) : 100);
  const midName = (i) => (i.mid === RAW ? "횟감(활어) · 전국 공영도매시장 경매" : i.part ? i.part : isSurvey(i) ? `${i.field === "etc" ? i.mid : i.field ? "경매에 없는 품목" : "조사가격"} · 하루 한 번 조사 (평소 칸은 1주 전 값)`
    : i.today ? i.mid : "이날 낙찰이 없는 품목 (평소 값만)");
  // 자료에 적힌 이름과 흔히 부르는 이름. 앞 줄은 같은 품목이라 이름 옆에 보이고, 뒷줄은 찾기에만 쓴다
  const ALSO = { 넙치: "광어", 조피볼락: "우럭", 우렁쉥이: "멍게", 다랑어: "참치", 고막: "꼬막", 아귀: "아구", 쭈꾸미: "주꾸미" };
  const FIND = { 참돔: "도미", 감성돔: "도미", 돌돔: "도미", 전갱이: "아지" };
  const baseName = (i) => (i.field === "fish" && (i.part || !isSurvey(i)) ? i.label.split("(")[0] : "");
  const callNames = (i) => `${i.label} ${ALSO[baseName(i)] || ""} ${FIND[baseName(i)] || ""} ${i.mid === RAW ? "횟감" : i.field === "fish" && i.part ? "횟감 산지 위판장" : ""} ${i.monthly ? "수입" : ""} ${i.group === "수입 소고기" ? "쇠고기 수입소고기 수입쇠고기" : ""}`.split(" ").map(plain);
  const plain = (s) => s.toLowerCase().replace(/\s/g, "");
  const dayOf = (d, item) => (item.kind === "auction" ? d.food.meat.day : d.day);

  function levelTip(item, m) {
    if (item.level === "thin" && isSurvey(item)) return `이날 판매가 ${m.min_trades}건 미만이라 판정하지 않습니다`;
    if (isSurvey(item)) return item.change === null ? `${agoName(item)} 값이 없어 견주지 않습니다` : `${agoName(item)}보다 ${pct(item.change)} (±${m.move * 100}% 넘으면 상승·하락, ±${m.spike * 100}% 넘으면 급등·급락)`;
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
  // 30분 넘게 낙찰이 없던 곳에서 나눈 토막들. 그 사이는 값이 없으므로 실선으로 잇지 않는다
  function flowParts(flow, bucketMin) {
    const segs = [];
    flow.forEach((b, i) => {
      if (!i || b.t - flow[i - 1].t > 2 * bucketMin * 60) segs.push([]);
      segs[segs.length - 1].push(b);
    });
    return segs;
  }
  function flowChart(box, item, bucketMin, note) {
    const m = { l: 52, r: 68, t: 10, b: 22 };
    const f = frame(box, `${item.label} 오늘 경매가 흐름`, m);
    const fl = item.flow;
    if (!fl.length) { noneText(f, m, note); box.append(f.s); return; }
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
    const segs = flowParts(fl, bucketMin);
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
    segs.slice(1).forEach((sg, i) => {
      const a = segs[i][segs[i].length - 1];
      f.s.append(svg("line", { x1: cx(a), y1: y(a.p), x2: cx(sg[0]), y2: y(sg[0].p), class: "gap" }));
    });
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
  function moneyEl(v, quiet) {
    const s = el("span", "chg");
    const dir = v > 0 ? "up" : v < 0 ? "down" : "flat";
    const a = el("i", quiet ? "flat" : dir, dir === "up" ? "▲" : dir === "down" ? "▼" : "–");
    a.setAttribute("aria-hidden", "true");
    s.append(a, document.createTextNode(`${v > 0 ? "+" : v < 0 ? "-" : ""}${won(Math.abs(v))}원`));
    return s;
  }
  // [[묶음 이름(없으면 ""), 품목들]]
  function visible(d) {
    const parts = groupedItems(d);
    return sortBy ? sorted(parts.flatMap(([, items]) => items)) : parts;
  }
  // 제목을 누르면 묶음을 풀고 한 줄로 세운다. 값이 없는 품목은 어느 방향이든 맨 뒤에 둔다
  const LEVEL_RANK = { spike_up: 5, up: 4, flat: 3, down: 2, spike_down: 1 };
  const changeOf = (i) => (ORDER_NULL.includes(i.level) ? null : i.change);
  const usualOf = (i) => (isSurvey(i) ? agoOf(i) : i.usual && i.usual.price);
  const countOf = (i) => (i.today && (!isSurvey(i) || i.kg) ? i.today.n : null);
  const trendOf = (i) => (i.series.length > 1 && (!isSurvey(i) || i.part) ? i.series[i.series.length - 1].p / i.series[0].p - 1 : null);
  const SORT = {
    label: { first: 1, by: (i) => i.label, tip: "가나다순" },
    price: { first: -1, by: (i) => i.today && i.today.price, unit: true, tip: "비싼 순. 단위가 다른 값은 나눠서 세웁니다" },
    usual: { first: -1, by: usualOf, unit: true, tip: "평소 값이 비싼 순. 단위가 다른 값은 나눠서 세웁니다" },
    change: { first: -1, by: changeOf, tip: "평소보다 많이 오른 순" },
    trend: { first: -1, by: trendOf, tip: "그래프의 처음보다 지금이 많이 오른 순" },
    n: { first: -1, by: countOf, tip: "많이 팔린 순" },
    level: { first: -1, by: (i) => LEVEL_RANK[i.level] || null, tip: "급등 → 상승 → 보합 → 하락 → 급락 순" },
  };
  function sorted(items) {
    const { by, unit } = SORT[sortBy];
    const none = (v) => v === null || v === undefined;
    const cmp = (a, b) => (typeof a === "string" ? a.localeCompare(b, "ko") : a - b) * sortDir;
    const order = (a, b) => {
      const x = by(a);
      const y = by(b);
      if (none(x) || none(y)) return none(x) - none(y);
      return cmp(x, y) || (sortBy === "level" ? cmp(a.change || 0, b.change || 0) : 0) || a.label.localeCompare(b.label, "ko");
    };
    const list = items.slice().sort(order);
    if (!unit) return [["", list]];
    const units = new Map();
    for (const i of list) {
      const u = perOf(i);
      if (!units.has(u)) units.set(u, []);
      units.get(u).push(i);
    }
    const parts = [...units].sort((a, b) => b[1].length - a[1].length);
    return parts.length > 1 ? parts.map(([u, a]) => [`${u} 값`, a]) : [["", list]];
  }
  function groupedItems(d) {
    if (query) return GROUPS.map(([key, name]) => [name, allItems(d).filter((i) => groupOf(d, i) === key && callNames(i).concat(plain(i.label)).some((t) => t.includes(plain(query))))]);
    if (group === "meat") return [["", d.food.meat.items.filter((i) => i.today || i.usual).concat(d.food.meat.quotes.items, d.food.meat.survey.items)]]; // 등급 순서 그대로
    return farmParts(farmItems(d).filter((i) => i.field === group).concat(group === "fish" ? d.food.fish.items.concat(d.food.fish.landing.items) : []));
  }
  function farmParts(items) {
    const cnt = (i) => (i.today && !isSurvey(i) ? i.today.n : 0);
    const by = new Map();
    for (const i of items.slice().sort((a, b) => midRank(a) - midRank(b) || (midName(a) < midName(b) ? -1 : midName(a) > midName(b) ? 1 : 0) || cnt(b) - cnt(a))) {
      const k = midName(i);
      if (!by.has(k)) by.set(k, []);
      by.get(k).push(i);
    }
    return [...by];
  }
  function meatWhen(day) {
    if (!day.date) return "아직 받은 낙찰 없음";
    return day.state === "진행 중" ? `진행 중 · 마지막 낙찰 ${hm(day.last_at)}` : `${day.state} · ${hm(day.first_at)}~${hm(day.last_at)}`;
  }
  function foodKpis(d) {
    if (group === "fish") {
      const f = d.food.fish;
      const names = (a) => (a.length ? `${a.slice(0, 4).join(", ")}${a.length > 4 ? ` 외 ${a.length - 4}` : ""}` : "없음");
      const live = d.items.filter((i) => i.field === "fish" && i.today);
      return [
        kpi("도매시장 낙찰", n(live.reduce((a, i) => a + i.today.n, 0)), "건", d.day.date ? `${md(d.day.date)} (${wd(d.day.date)}) · ${n(live.length)}품목` : "아직 받은 낙찰 없음"),
        kpi("조사가격", n(f.items.length), "품목", f.day ? `조사일 ${md(f.day)} · 하루 한 번` : "아직 받은 조사 없음"),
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
    const mine = d.items.filter((i) => i.field === group && i.today).sort((a, b) => b.today.n - a.today.n);
    const at = (lv) => mine.filter((i) => i.level === lv).map((i) => i.label);
    const up = at("spike_up");
    const down = at("spike_down");
    const dayText = day.date ? md(day.date) : "-";
    let daySub = "아직 받은 낙찰 없음";
    if (day.date) {
      daySub = day.state === "진행 중" ? `진행 중 · 마지막 낙찰 ${hm(day.last_at)}` : `마감 · ${hm(day.first_at)}~${hm(day.last_at)}`;
      if (day.next) daySub += ` · 다음 거래일 ${md(day.next.date)} 시작(${n(day.next.trades)}건)`;
    }
    const names = (a) => (a.length ? `${a.slice(0, 4).join(", ")}${a.length > 4 ? ` 외 ${a.length - 4}` : ""}` : "없음");
    $("kpis").replaceChildren(
      kpi("거래일", dayText, day.date ? `(${wd(day.date)})` : "", daySub),
      kpi("낙찰", n(day.trades), "건", day.trades ? `시세 계산에 ${n(day.used)}건 · 이상값 ${n(day.dropped)}건 뺌` : "고른 거래일 기준"),
      kpi("급등", n(up.length), "품목", names(up), up.length ? "warn" : ""),
      kpi("급락", n(down.length), "품목", names(down)),
      kpi("평소와 견준 품목", `${n(mine.filter((i) => i.change !== null && i.level !== "thin").length)}/${n(mine.length)}`, "", `기록 ${n(d.summary.history_days)}거래일 · 평소 = 직전 ${d.method.usual_days}거래일 중앙값`),
    );
  }

  function renderTable(d) {
    const tbl = $("tbl-prices");
    hideTip(); // 새로 그리면 말풍선의 주인이 사라진다
    tbl.replaceChildren();
    const COLS = 7;
    $("t-hint").textContent = query ? "이름에 이 글자가 들어간 품목을 모든 묶음에서 찾습니다. 조사한 품목의 평소 칸은 1주 전 값입니다." : HINT[group];
    const heads = [["품목", "", "label"], ["오늘 평균", "num", "price"], ["평소", "num hide-xs", "usual"], ["변화", "num", "change"], ["추이", "hide-sm", "trend"],
      [group === "meat" && !query ? "마리" : "낙찰", "num hide-sm", "n"], ["판정", "", "level"]];
    const thead = el("thead");
    const htr = el("tr");
    heads.forEach(([t, cls, key]) => {
      const th = el("th", cls || "");
      const b = el("button", "sort", t);
      b.type = "button";
      b.dataset.sort = key;
      withTip(b, `${SORT[key].tip}. 다시 누르면 거꾸로, 한 번 더 누르면 원래 묶음으로 돌아갑니다`);
      if (sortBy === key) th.setAttribute("aria-sort", sortDir < 0 ? "descending" : "ascending");
      b.addEventListener("click", () => {
        if (sortBy !== key) [sortBy, sortDir] = [key, SORT[key].first];
        else if (sortDir === SORT[key].first) sortDir = -sortDir;
        else sortBy = "";
        renderTable(d);
        tbl.closest(".scroll").scrollTop = 0;
        tbl.querySelector(`[data-sort="${key}"]`)?.focus({ preventScroll: true });
      });
      th.append(b);
      htr.append(th);
    });
    thead.append(htr);
    const tbody = el("tbody");
    const parts = visible(d).filter(([, items]) => items.length);
    if (!parts.length) {
      const r = el("tr");
      const td = el("td", "empty", query ? "찾는 품목이 없습니다" : "아직 받은 자료가 없습니다");
      td.colSpan = heads.length;
      r.append(td);
      tbody.append(r);
    }
    const partRow = (text) => {
      const r = el("tr", "part");
      const c = el("td", "", text);
      c.colSpan = COLS;
      r.append(c);
      tbody.append(r);
    };
    const rows = parts.flatMap(([name, items]) => items.map((it, i) => [it, i ? "" : name]));
    let meatPart = "";
    for (const [it, head] of rows) {
      if (head) partRow(head);
      if (!query && !sortBy && group === "meat" && isSurvey(it) && meatPart !== (it.part || "survey")) {
        meatPart = it.part || "survey";
        partRow(it.part || "축산물 조사가격 · 하루 한 번 (평소 칸은 1주 전 값)");
      }
      const tr = el("tr", `row${it.key === selected ? " sel" : ""}`);
      tr.tabIndex = 0;
      tr.setAttribute("aria-selected", it.key === selected ? "true" : "false");
      const name = el("span", "item", it.label);
      name.append(el("small", "unit", isSurvey(it) ? `${ALSO[baseName(it)] ? `${ALSO[baseName(it)]} · ` : ""}${perOf(it)} · ${it.se}` : `${ALSO[baseName(it)] ? `${ALSO[baseName(it)]} · ` : ""}${per(it.basis)}`));
      const td = (child, cls) => { const c = el("td", cls || ""); if (child instanceof Node) c.append(child); else c.textContent = child; return c; };
      if (isSurvey(it)) {
        tr.append(td(name), td(won(it.today.price), "num"), td(won(agoOf(it)), "num muted hide-xs"), td(changeEl(it.change, d.method.move), "num"));
        tr.append(td(it.part ? spark(it) : "", "hide-sm"), td(it.kg ? n(it.today.n) : "-", "num hide-sm"));
        tr.append(td(badge(it, d.method)));
      } else tr.append(
        td(name),
        td(it.today ? won(it.today.price) : "-", "num"),
        td(it.usual ? won(it.usual.price) : "-", "num muted hide-xs"),
        td(changeEl(it.change, d.method.move), "num"),
        td(spark(it), "hide-sm"),
        td(it.today ? n(it.today.n) : "-", "num hide-sm"),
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

  // 조사가격·발표 값 세부: 1일·1주·1달·1년 전과 견준다. 경매 흐름과 시장별 값은 없다
  function renderSurvey(d, it) {
    const p = it.today.price;
    const a = it.ago;
    const unit = perOf(it);
    const how = it.monthly ? "수입 신고 금액을 무게로 나눈 값입니다. 관세·운송·유통 비용이 붙기 전이라 식당이 사는 값보다 낮습니다"
      : it.how ? it.how : it.part ? "축산물품질평가원이 하루 한 번 발표하는 값이고 경매가 아닙니다" : "하루 한 번 조사한 평균이고 실시간 경매가 아닙니다";
    $("d-title").textContent = it.label;
    $("d-level").replaceChildren(badge(it, d.method));
    $("d-sub").textContent = `${it.group} · ${it.se} · ${it.grade ? `${it.grade} · ` : ""}${unit} · ${it.monthly ? dayText(it, it.date) : `${md(it.date)} (${wd(it.date)}) ${it.how ? "값" : it.part ? "발표" : "조사"}`} · ${how}`;
    const others = it.part && it.others.length;
    const term = it.term || (it.part ? "발표 값" : "조사 값");
    $("d-nums").replaceChildren(
      stat(it.monthly ? `${Number(it.date.slice(5, 7))}월 수입 단가` : term, `${won(p)}${unit}`, it.kg ? `판매 ${n(it.today.n)}건 · ${amount(it.kg, "kg")}` : it.part ? it.se : `${it.se} 평균`),
      stat(agoName(it), won(agoOf(it)), agoOf(it) ? unit : "자료 없음"),
      stat(`${agoName(it)} 대비`, changeEl(it.change, d.method.move), "판정의 기준"),
      it.others.length && !it.part ? stat(it.others[0].se, `${won(it.others[0].price)}${per(it.others[0].basis)}`, "같은 품목의 다른 값") : it.kg ? stat("1주 전", won(a.ww1), a.ww1 ? unit : "자료 없음") : stat("1년 전", won(a.yy1), a.yy1 ? unit : "자료 없음"),
    );
    $("d-survey-unit").textContent = unit;
    const when = it.monthly ? [["한 달 전", a.mm1], ["지난해 같은 달", a.yy1]] : it.kg ? [["평소 (최근 7일 가운데 값)", a.usual], ["바로 앞 판매일", a.dd1], ["1주 전", a.ww1], ["4주 전", a.mm1]] : [["1일 전", a.dd1], ["1주 전", a.ww1], ["1달 전", a.mm1], ["1년 전", a.yy1]];
    table($("tbl-survey"), ["견준 때", { t: "그때 값", num: 1 }, { t: "지금은", num: 1 }],
      when.map(([t, v]) => [t, won(v), changeEl(!v ? null : v === agoOf(it) ? it.change : p / v - 1, d.method.move)]));
    $("d-others").hidden = !others;
    if (others) {
      $("d-others-name").textContent = it.by ? it.by : it.monthly ? "나라별" : it.basis === "kg" ? "파는 곳·크기별" : "크기별";
      $("d-others-unit").textContent = unit;
      table($("tbl-others"), ["구분", { t: "값", num: 1 }, { t: it.by_vs || `${agoName(it)}보다`, num: 1 }], it.others.map((o) => [o.se, won(o.price), changeEl(o.change, d.method.move)]));
    }
    $("d-survey-note").textContent = it.series.length < 3 ? `값 그래프는 ${it.series.length}일 모였고, 3일이 쌓이면 나타납니다.` : "";
    if (it.series.length >= 3) {
      $("d-trend-name").textContent = it.monthly ? "달마다 수입 단가" : `최근 ${term}`;
      $("d-trend-unit").textContent = unit;
      drawTrend(it);
    }
  }
  function drawTrend(it) {
    legend($("legend-trend"), trendLegend(it));
    trendChart($("chart-trend"), it);
    table($("tbl-trend"), ["날짜", { t: "평균", num: 1 }, "출처", { t: "건·행", num: 1 }],
      it.series.slice().reverse().map((p) => [dayText(it, p.d), won(p.p), srcText(p), n(p.n)]), "아직 모은 날이 없습니다");
  }

  // 흐름·시장·조사가격은 누른 품목만 따로 받는다(목록을 가볍게). 받는 동안은 앞서 받은 값을 그대로 둔다
  let asking = "";
  async function askDetail(d, it) {
    const want = `${it.id}@${d.generated_at}`;
    if (asking === want) return;
    asking = want;
    let got = null;
    try {
      const r = await fetch(`data/item/${it.id}.json?t=${d.generated_at}`, { cache: "no-store" });
      if (r.ok) got = await r.json();
    } catch { /* 아래에서 알린다 */ }
    if (asking !== want || data !== d) return;
    asking = "";
    if (got) detail = got;
    else if (!detail || detail.key !== it.key) detail = { key: it.key, failed: true };
    detail.at = d.generated_at; // 읽지 못했으면 다음 갱신 때 다시 묻는다
    renderDetail(d);
  }
  function renderAuctionSurvey(it) {
    const list = it.survey || [];
    $("d-prices").hidden = !list.length;
    if (!list.length) return;
    $("d-prices-day").textContent = `${md(list.map((s) => s.date).sort().pop())} 조사 · 하루 한 번`;
    table($("tbl-prices-survey"), ["품종·등급", "구분", { t: "값", num: 1 }, { t: "1주 전보다", num: 1 }],
      list.flatMap((s) => s.rows.map((r, i) => [i ? "" : `${s.label}${s.grade && !s.label.endsWith(s.grade) ? ` ${s.grade}` : ""}`, r.se, `${won(r.price)}${per(r.basis)}`, changeEl(r.change, data.method.move)])));
  }

  function renderOrigins(d, it) {
    const list = it.origins || []; // 고기와 조사가격에는 산지가 없다
    $("d-origins").hidden = !list.length;
    if (!list.length) return;
    const few = d.method.min_trades;
    table($("tbl-origins"), ["산지", { t: "평균", num: 1 }, { t: "오늘 평균 대비", num: 1 }, { t: "낙찰", num: 1 }, { t: "물량 비중", num: 1, cls: "hide-sm" }],
      list.map((o) => [o.name, won(o.p), o.n < few ? el("span", "muted", "낙찰 적음") : changeEl(it.today && it.today.price ? o.p / it.today.price - 1 : null), n(o.n),
        o.share === null ? "-" : `${(o.share * 100).toFixed(1)}%`]));
  }

  function renderDetail(d) {
    let it = allItems(d).find((i) => i.key === selected);
    if (!it) return;
    let note = "오늘 낙찰 없음";
    if (it.id) {
      const have = detail && detail.key === it.key ? detail : null;
      if (!have || have.at !== d.generated_at) askDetail(d, it);
      if (!have || have.failed) note = have ? "세부 자료를 읽지 못했습니다" : "불러오는 중";
      it = { ...it, flow: [], markets: [], origins: [], check: null, ...(have && !have.failed ? have : {}) };
    }
    renderAuctionSurvey(it);
    renderOrigins(d, it);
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
    legend($("legend-flow"), [["line", `${d.method.bucket_min}분 평균`], ["band", "가운데 50% 범위"], ["usual", "평소"]]
        .concat(flowParts(it.flow, d.method.bucket_min).length > 1 ? [["gap", "낙찰 없던 시간"]] : []));
    flowChart($("chart-flow"), it, d.method.bucket_min, note);
    table($("tbl-flow"), ["시각", { t: "평균", num: 1 }, { t: "가운데 50%", num: 1 }, { t: "낙찰", num: 1 }],
      it.flow.map((b) => [hm(b.t), won(b.p), `${won(b.lo)}~${won(b.hi)}`, n(b.n)]), note);
    drawTrend(it);
    table($("tbl-markets"), ["시장", { t: "평균", num: 1 }, { t: "오늘 평균 대비", num: 1 }, { t: "낙찰", num: 1 }, { t: "물량 비중", num: 1, cls: "hide-sm" }],
      it.markets.map((mk) => [mk.name, won(mk.p), changeEl(t && t.price ? mk.p / t.price - 1 : null), n(mk.n),
        mk.share === null ? "-" : `${(mk.share * 100).toFixed(1)}%`]), note);
    if (meat) {
      $("d-check").textContent = "축산물품질평가원이 받는 낙찰을 한 마리씩 모아 계산했습니다. 값이 0인 유찰은 뺐고, 돼지 평균은 탕박만, 등외를 빼고 냅니다. 소의 지난날 가운데 낙찰을 다 모으지 못한 날은 평가원이 낸 시장별 하루 평균을 마릿수로 가중해 씁니다. 등급별 평소는 직접 모은 날이 3일 쌓이면 나타납니다. 시장에서 자료가 늦게 오면 값이 나중에 조금 바뀔 수 있습니다.";
      return;
    }
    const c = it.check;
    if (note !== "오늘 낙찰 없음") { $("d-check").textContent = ""; return; }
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
      const hit = farmItems(d).find((i) => i.label === want) || foodItems(d).find((i) => i.key === want);
      if (hit) { selected = hit.key; setGroup(groupOf(d, hit)); showPane($("card-detail")); }
    }
    data = d;
    renderKpis(d);
    $("seg-etc").hidden = !farmItems(d).some((i) => i.field === "etc");
    const items = visible(d).flatMap(([, list]) => list);
    if (items.length && !items.some((i) => i.key === selected)) {
      selected = (items.find((i) => i.today) || items[0]).key;
    }
    renderTable(d);
    renderDetail(d);
    renderFoot(d);
  }

  for (const b of document.querySelectorAll(".seg button")) {
    b.addEventListener("click", () => {
      setGroup(b.dataset.group);
      selected = null;
      query = $("find").value = "";
      if (data) render(data, Math.floor(Date.now() / 1000));
    });
  }

  $("find").addEventListener("input", () => {
    query = $("find").value.trim();
    if (!data) return;
    const now = allItems(data).find((i) => i.key === selected);
    if (!query && now) setGroup(groupOf(data, now)); // 찾은 품목이 있는 묶음으로 돌아간다
    render(data, Math.floor(Date.now() / 1000));
  });

  start({
    url: "data/prices.json",
    render,
    tick: (d, now) => renderStatus(d, now),
    resize: (d) => renderDetail(d),
  });
})();
