// auction-radar 예측 화면. data/forecast.json을 읽어 그린다 (서버가 1분마다 새로 만든다).
// 공통 도구는 common.js(window.AR). 데이터의 글자는 모두 textContent로만 넣는다(innerHTML 없음).
(() => {
  "use strict";
  const { $, hm, mdhm, n, el, tag, table, withTip, svg, renderStatus, kpi, start,
    won, pct, md, wd, changeEl, niceRange, frame, yAxis, noneText, legend, hover } = window.AR;

  const MODELS = ["naive", "mean7", "ridge"];
  const SLOT = { naive: "m1", mean7: "m2", ridge: "m3" }; // 범주 색 1·2·3번. 모델마다 늘 같은 색
  const FLAT = 0.02; // 예측 변화가 ±2% 안이면 '비슷'
  const KIND = { promote: ["ok", "교체"], reject: ["down", "관문 탈락"], skip: ["warn", "건너뜀"], void: ["warn", "채점 제외"], start: ["ok", "시작"] };
  const ALARM = { stale: "자료 끊김", volume: "거래량 급감", rt_settle: "출처 차이", drift: "분포 변화", error_up: "오차 증가", coverage: "구간 적중 낮음" };
  let group = "watch";
  let selected = null;
  let data = null;

  const per = (b) => `원/${b}`;
  const rate = (v) => (v === null || v === undefined ? "-" : `${(v * 100).toFixed(1)}%`);
  const label = (m) => (data && data.labels[m]) || m;
  const dayWd = (d) => (d ? `${md(d)}(${wd(d)})` : "-");

  // 화면에 앞세울 모델: 지금 챔피언의 예측이 있으면 그것, 없으면 낼 때 챔피언이던 것
  function champOf(it) {
    if (it.preds[data.champion.model]) return data.champion.model;
    return MODELS.find((m) => it.preds[m] && it.preds[m].champ) || MODELS.find((m) => it.preds[m]);
  }
  function lead(it) {
    const m = champOf(it);
    const p = m ? it.preds[m] : null;
    return { m, p, c: p && it.base_price ? p.p / it.base_price - 1 : null };
  }
  function swatch(m) {
    const s = el("span", "sw-name");
    s.append(el("i", `sw ${SLOT[m]}`), document.createTextNode(label(m)));
    return s;
  }
  function dirBadge(c) {
    if (c === null || c === undefined) return el("span", "lvl muted", "예측 없음");
    if (c >= FLAT) return el("span", "lvl up", "▲ 오름 예상");
    if (c <= -FLAT) return el("span", "lvl down", "▼ 내림 예상");
    return el("span", "lvl flat", "– 비슷");
  }
  // 이 품목에서 그때 챔피언이 낸 예측의 성적
  function itemScore(key) {
    const rows = (data.track[key] || []).filter((r) => r.a !== null && r.a !== undefined);
    if (!rows.length) return null;
    const errs = rows.map((r) => Math.abs(r.p / r.a - 1));
    const inside = rows.filter((r) => r.lo <= r.a && r.a <= r.hi).length;
    return { mape: errs.reduce((a, b) => a + b, 0) / errs.length, n: rows.length, inside };
  }

  // ---- 요약 칸 -----------------------------------------------------------------
  function renderKpis(d) {
    const champ = d.models.find((m) => m.model === d.champion.model);
    const naive = d.models.find((m) => m.model === "naive");
    const nx = d.next.filter((i) => Object.keys(i.preds).length);
    const made = nx.length ? nx[0].made_at : null;
    const active = d.alarms.filter((a) => !a.resolved_at);
    let skillVal = "-", skillUnit = "", skillSub = "채점한 예측이 아직 없음";
    if (champ && champ.model === "naive") {
      const best = d.models.filter((m) => m.model !== "naive" && m.skill !== null).sort((a, b) => b.skill - a.skill)[0];
      skillVal = "기준선";
      skillSub = best ? `가장 나은 도전 모델: ${best.label} ${best.skill >= 0 ? `${rate(best.skill)} 줄임` : `${rate(-best.skill)} 늘어남`}` : skillSub;
    } else if (champ && champ.skill !== null) {
      skillVal = rate(Math.abs(champ.skill)).replace("%", "");
      skillUnit = champ.skill >= 0 ? "% 줄임" : "% 늘어남";
      skillSub = `같은 품목·같은 날 ${n(champ.skill_n)}쌍${champ.skill_t !== null ? ` · 날짜별 t ${champ.skill_t}` : ""}`;
    }
    $("kpis").replaceChildren(
      kpi("챔피언", d.champion.label, "", d.champion.since ? `${mdhm(d.champion.since)}부터 맡음` : "기준선 '어제 값 그대로'에서 출발"),
      kpi("다음 거래일 예측", d.base ? n(nx.length) : "-", d.base ? "품목" : "",
        d.base ? `기준일 ${dayWd(d.base)} 값으로 · ${hm(made)}에 냄` : "아직 예측 없음 · 12시 이후 냄"),
      kpi(d.counts.targets ? `챔피언 오차 (최근 ${d.counts.targets}채점일)` : "챔피언 오차 (최근 28채점일)", champ && champ.m28.mape !== null ? rate(champ.m28.mape).replace("%", "") : "-", champ && champ.m28.mape !== null ? "%" : "",
        champ && champ.m28.n ? `${d.counts.targets < 5 ? "며칠 안 돼 아직 참고용 · " : ""}${n(champ.m28.n)}건 · 최근 ${d.method.short}일 ${rate(champ.m7.mape)} · 어제 값 ${rate(naive.m28.mape)}` : "채점한 예측이 아직 없음"),
      kpi("기준선 대비 오차", skillVal, skillUnit, skillSub),
      kpi("경보", n(active.length), "건", active.length ? active.map((a) => ALARM[a.kind] || a.kind).join(", ") : "없음", active.length ? "warn" : ""),
    );
  }

  // ---- 다음 거래일 예측 표 ------------------------------------------------------------
  function visible(d) {
    const items = d.next.filter((i) => (group === "watch" ? i.watch : !i.watch));
    return items.slice().sort((a, b) => {
      const ca = lead(a).c, cb = lead(b).c;
      if (ca === null) return 1;
      if (cb === null) return -1;
      return cb - ca;
    });
  }

  function renderTable(d) {
    $("t-sub").textContent = d.base ? `기준일 ${dayWd(d.base)}` : "";
    const heads = ["품목", { t: "기준일 값", num: 1 }, { t: "예측", num: 1 }, { t: "변화", num: 1 }, { t: "80% 구간", num: 1, cls: "hide-sm" },
      { t: "세 모델", cls: "hide-sm" }, { t: "지난 오차", num: 1, cls: "hide-sm" }];
    const items = visible(d);
    const rows = items.map((it) => {
      const { m, p, c } = lead(it);
      const name = el("span", "item", it.label);
      name.append(el("small", "unit", per(it.basis)));
      const three = el("span", "three");
      for (const mm of MODELS) {
        const q = it.preds[mm];
        const s = el("span", `t3${mm === m ? " lead" : ""}`);
        s.append(el("i", `sw ${SLOT[mm]}`), document.createTextNode(q ? won(q.p) : "-"));
        withTip(s, `${label(mm)}: ${q ? `${won(q.p)}${per(it.basis)} (80% ${won(q.lo)}~${won(q.hi)})` : "이 품목은 내지 않음(자료 부족)"}`);
        three.append(s);
      }
      const sc = itemScore(it.key);
      return { it, cells: [name, won(it.base_price), p ? won(p.p) : "-", changeEl(c, FLAT), p ? `${won(p.lo)}~${won(p.hi)}` : "-", three,
        sc ? `${rate(sc.mape)} (${sc.n})` : "-"] };
    });
    table($("tbl-next"), heads, rows.map((r) => r.cells),
      d.base ? (group === "watch" ? "기준일에 거래된 관심 품목이 없습니다" : "기준일에 많이 거래된 다른 품목이 없습니다")
        : "아직 예측이 없습니다. 거래일 자료가 모이면 기준일마다(12시 이후) 한 번 냅니다.");
    const trs = $("tbl-next").querySelectorAll("tbody tr");
    rows.forEach((r, i) => {
      const tr = trs[i];
      tr.classList.add("row");
      if (r.it.key === selected) tr.classList.add("sel");
      tr.tabIndex = 0;
      tr.setAttribute("aria-selected", r.it.key === selected ? "true" : "false");
      const pick = () => {
        selected = r.it.key;
        renderTable(d);
        renderDetail(d);
        if (window.matchMedia("(max-width: 1100px)").matches) $("card-detail").scrollIntoView({ behavior: "smooth", block: "start" });
      };
      tr.addEventListener("click", pick);
      tr.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); pick(); } });
    });
  }

  // ---- 품목 자세히: 예측 대 실제 -------------------------------------------------------
  function stat(lbl, value, sub) {
    const b = el("div", "dn");
    b.append(el("div", "label", lbl));
    const v = el("div", "value");
    if (value instanceof Node) v.append(value); else v.textContent = value;
    b.append(v, el("div", "sub", sub || ""));
    return b;
  }

  function trackRows(key) {
    // 채점된 것 + 아직 정답이 없는 가장 최근 예측. 거래가 없어 닫힌 것은 뺀다
    return (data.track[key] || []).filter((r) => r.a !== null || (!r.fin && r.b === data.base));
  }

  function trackChart(box, it) {
    const m = { l: 52, r: 16, t: 10, b: 22 };
    const f = frame(box, `${it.label} 예측 대 실제`, m);
    const rows = trackRows(it.key);
    if (!rows.length) { noneText(f, m, "아직 예측이 없습니다"); box.append(f.s); return; }
    const vals = rows.flatMap((r) => [r.p, r.lo, r.hi, r.a]).filter((v) => v !== null && v !== undefined);
    const [lo, hi, ticks] = niceRange(Math.min(...vals), Math.max(...vals));
    const slot = f.iw / rows.length;
    const x = (i) => m.l + slot * (i + 0.5);
    const y = (v) => m.t + (1 - (v - lo) / (hi - lo || 1)) * f.ih;
    yAxis(f.s, ticks, y, m, f.W);
    const every = Math.max(1, Math.ceil(rows.length / Math.max(2, Math.floor(f.iw / 48))));
    rows.forEach((r, i) => {
      if ((rows.length - 1 - i) % every) return;
      const t = svg("text", { x: x(i), y: f.H - 6, "text-anchor": "middle", class: "tick" });
      t.textContent = r.a === null ? "다음" : md(r.t);
      f.s.append(t);
    });
    // 80% 구간(세로 막대) → 실제(선·점) → 예측(색 점, 낼 때 챔피언 모델의 색)
    const cap = Math.min(5, slot / 4);
    rows.forEach((r, i) => {
      const cls = `iv ${SLOT[r.m]}${r.a === null ? " next" : ""}`;
      f.s.append(svg("line", { x1: x(i), x2: x(i), y1: y(r.lo), y2: y(r.hi), class: cls }));
      for (const v of [r.lo, r.hi]) f.s.append(svg("line", { x1: x(i) - cap, x2: x(i) + cap, y1: y(v), y2: y(v), class: cls }));
    });
    const act = rows.map((r, i) => [r, i]).filter(([r]) => r.a !== null);
    if (act.length > 1) {
      f.s.append(svg("path", { d: act.map(([r, i], k) => `${k ? "L" : "M"}${x(i).toFixed(1)},${y(r.a).toFixed(1)}`).join(""), class: "actual" }));
    }
    for (const [r, i] of act) f.s.append(svg("circle", { cx: x(i), cy: y(r.a), r: 4, class: "apt" }));
    rows.forEach((r, i) => {
      f.s.append(svg("circle", { cx: x(i), cy: y(r.p), r: 4.5, class: `dot ${SLOT[r.m]}${r.a === null ? " next" : ""}` }));
    });
    hover(f, m, rows.map((_, i) => x(i)), (i) => {
      const r = rows[i];
      const head = r.a === null ? `다음 거래일 (기준일 ${dayWd(r.b)})` : `${dayWd(r.t)} (기준일 ${dayWd(r.b)})`;
      let text = `${head}\n예측 ${won(r.p)}${per(it.basis)} · ${label(r.m)}\n80% 구간 ${won(r.lo)}~${won(r.hi)}`;
      if (r.a !== null) {
        const inside = r.lo <= r.a && r.a <= r.hi;
        text += `\n실제 ${won(r.a)} · ${r.src === "settle" ? "정산 확정" : r.fin ? "확정" : "낙찰 집계(잠정)"}\n오차 ${rate(Math.abs(r.p / r.a - 1))} · ${inside ? "구간 안" : "구간 밖"}`;
      }
      return { x: x(i), y: y(r.a !== null ? r.a : r.p), text };
    });
    box.append(f.s);
  }

  function renderDetail(d) {
    const it = d.next.find((i) => i.key === selected);
    $("d-body").hidden = !it;
    $("d-empty").hidden = !!it;
    if (!it) {
      $("d-title").textContent = "예측 없음";
      $("d-dir").replaceChildren();
      $("d-sub").textContent = d.base ? "고른 묶음에 예측한 품목이 없습니다." : "";
      $("d-empty").textContent = d.base
        ? "다른 묶음을 골라 보세요."
        : "아직 낸 예측이 없습니다. 거래일 자료가 들어오면 그날 12시가 지난 뒤 품목마다 다음 거래일 예측을 내고, 다음 거래일 시세가 들어오면 스스로 채점합니다. 수집 상태는 '수집 운영' 화면에서 봅니다.";
      return;
    }
    const { m, p, c } = lead(it);
    $("d-title").textContent = it.label;
    const b = dirBadge(c);
    withTip(b, `챔피언(${label(m)}) 예측이 기준일 값보다 ${pct(c)}. ±${FLAT * 100}% 안이면 '비슷'으로 봅니다.`);
    $("d-dir").replaceChildren(b);
    $("d-sub").textContent = `${per(it.basis)} · 기준일 ${dayWd(d.base)} · ${mdhm(it.made_at)}에 냄 · 맞힐 날 = 기준일 뒤 이 품목의 첫 거래일`;
    $("d-track-unit").textContent = `${per(it.basis)} · 그때 챔피언이 낸 예측 · 최근 ${d.method.window}개 기준일`;
    const sc = itemScore(it.key);
    $("d-nums").replaceChildren(
      stat("기준일 값", `${won(it.base_price)}${per(it.basis)}`, `${dayWd(d.base)} · 낼 때 들어와 있던 값`),
      stat("챔피언 예측", p ? `${won(p.p)}${per(it.basis)}` : "-", p ? `${label(m)} · 기준일 대비 ${pct(c)}` : ""),
      stat("80% 구간", p ? `${won(p.lo)}~${won(p.hi)}` : "-", "열 번 중 여덟 번 들어오도록 맞춘 폭"),
      stat("이 품목 지난 성적", sc ? `오차 ${rate(sc.mape)}` : "-", sc ? `채점 ${n(sc.n)}건 · 구간 안 ${n(sc.inside)}건` : "아직 채점한 예측이 없음"),
    );
    const present = [...new Set(trackRows(it.key).map((r) => r.m))];
    legend($("legend-track"), [["actual", "실제(그날 시세)"], ...present.map((mm) => [`dot ${SLOT[mm]}`, `예측 · ${label(mm)}`]),
      ["whisker", "80% 구간"], ["next", "다음 거래일(아직 정답 없음)"]]);
    trackChart($("chart-track"), it);
    table($("tbl-track"), ["맞힐 날", "기준일", { t: "예측", num: 1 }, { t: "80% 구간", num: 1 }, { t: "실제", num: 1 }, { t: "오차", num: 1 }, "모델"],
      trackRows(it.key).slice().reverse().map((r) => [r.a === null ? "다음 거래일" : dayWd(r.t), dayWd(r.b), won(r.p), `${won(r.lo)}~${won(r.hi)}`,
        r.a === null ? "-" : `${won(r.a)}${r.src === "settle" ? "" : " (잠정)"}`, r.a === null ? "-" : rate(Math.abs(r.p / r.a - 1)), label(r.m)]),
      "아직 예측이 없습니다");
    table($("tbl-models-item"), ["모델", { t: "예측", num: 1 }, { t: "변화", num: 1 }, { t: "80% 구간", num: 1 }, { t: "버전", cls: "hide-sm" }],
      MODELS.map((mm) => {
        const q = it.preds[mm];
        const name = swatch(mm);
        if (mm === m) name.append(el("span", "champ", "챔피언"));
        return [name, q ? won(q.p) : "-", changeEl(q ? q.p / it.base_price - 1 : null, FLAT), q ? `${won(q.lo)}~${won(q.hi)}` : "-",
          q ? (q.v ? `${md(q.v)}${mm === "ridge" ? " 학습" : " 보정"}` : "고정 규칙") : "내지 않음"];
      }));
    $("d-note").textContent = "실제 값은 시세 화면과 같습니다(정산정보 우선, 없으면 낙찰 원본 집계). 정산 값이 들어오면 다시 채점하고 확정합니다.";
  }

  // ---- 모델 성적: 표 + 채점일별 오차 선 ----------------------------------------------
  function renderScore(d) {
    $("s-sub").textContent = d.counts.targets ? `최근 ${d.counts.targets}채점일` : "";
    table($("tbl-score"), ["모델", { t: `${d.method.window}일 오차`, num: 1 }, { t: `${d.method.short}일 오차`, num: 1 }, { t: "기준선 대비", num: 1 },
      { t: "80% 구간 적중", num: 1 }, { t: "방향 적중", num: 1, cls: "hide-sm" }, { t: "쓰는 버전", cls: "hide-sm" }],
    d.models.map((mm) => {
      const name = swatch(mm.model);
      if (mm.champion) name.append(el("span", "champ", "챔피언"));
      let skill = mm.model === "naive" ? "기준" : "-";
      if (mm.skill !== null) skill = mm.skill >= 0 ? `${rate(mm.skill)} 줄임` : `${rate(-mm.skill)} 늘어남`;
      const sk = el("span", "", skill);
      if (mm.skill !== null) withTip(sk, `같은 품목·같은 날 ${n(mm.skill_n)}쌍에서 '어제 값 그대로'와 견준 오차 변화${mm.skill_t !== null ? `\n날짜별 평균 차이의 t값 ${mm.skill_t} (2 넘으면 꾸준히 나음)` : ""}`);
      let ver = mm.active ? `${md(mm.active.version)}${mm.model === "ridge" ? " 학습" : " 보정"}` : "없음";
      if (mm.latest && mm.latest.status === "rejected") ver += " · 최신 탈락";
      return [name, rate(mm.m28.mape), rate(mm.m7.mape), sk, rate(mm.m28.cover),
        mm.m28.dir === null ? "-" : `${rate(mm.m28.dir)} (${n(mm.m28.dir_n)})`, ver];
    }), "아직 없음");
    legend($("legend-daily"), MODELS.map((mm) => [`ln ${SLOT[mm]}`, label(mm)]));
    dailyChart($("chart-daily"), d);
    table($("tbl-daily"), ["채점일", ...MODELS.map((mm) => ({ t: label(mm), num: 1 })), { t: "품목", num: 1 }],
      d.daily.slice().reverse().map((x) => [dayWd(x.d), ...MODELS.map((mm) => rate(x[mm])), n(x.n)]), "채점한 날이 아직 없습니다");
  }

  function dailyChart(box, d) {
    const m = { l: 44, r: 78, t: 10, b: 22 };
    const f = frame(box, "채점일별 모델 오차", m);
    const days = d.daily;
    if (!days.length) { noneText(f, m, "채점한 날이 아직 없습니다"); box.append(f.s); return; }
    const vals = days.flatMap((x) => MODELS.map((mm) => x[mm])).filter((v) => v !== null && v !== undefined);
    const [, hi, ticks] = niceRange(0, Math.max(0.01, ...vals));
    const step = days.length > 1 ? f.iw / (days.length - 1) : 0;
    const x = (i) => (days.length > 1 ? m.l + step * i : m.l + f.iw / 2);
    const y = (v) => m.t + (1 - v / (hi || 1)) * f.ih;
    yAxis(f.s, ticks, y, m, f.W, (v) => `${Math.round(v * 1000) / 10}%`);
    const every = Math.max(1, Math.ceil(days.length / Math.max(2, Math.floor(f.iw / 52))));
    days.forEach((p, i) => {
      if ((days.length - 1 - i) % every) return;
      const t = svg("text", { x: x(i), y: f.H - 6, "text-anchor": "middle", class: "tick" });
      t.textContent = md(p.d);
      f.s.append(t);
    });
    const ends = [];
    for (const mm of MODELS) {
      const pts = days.map((p, i) => [p[mm], i]).filter(([v]) => v !== null && v !== undefined);
      if (!pts.length) continue;
      if (pts.length > 1) f.s.append(svg("path", { d: pts.map(([v, i], k) => `${k ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(""), class: `ln ${SLOT[mm]}` }));
      else f.s.append(svg("circle", { cx: x(pts[0][1]), cy: y(pts[0][0]), r: 4, class: `dot ${SLOT[mm]}` }));
      const [lv, li] = pts[pts.length - 1];
      ends.push({ mm, x: x(li), y: y(lv) });
    }
    // 선 끝 이름표: 겹치지 않게 12px씩 띄운다
    ends.sort((a, b) => a.y - b.y);
    for (let i = 1; i < ends.length; i++) ends[i].ly = Math.max(ends[i].y, (ends[i - 1].ly ?? ends[i - 1].y) + 13);
    for (const e of ends) {
      const t = svg("text", { x: e.x + 8, y: (e.ly ?? e.y) + 4, class: "direct" });
      t.textContent = label(e.mm);
      f.s.append(t);
    }
    hover(f, m, days.map((_, i) => x(i)), (i) => {
      const p = days[i];
      const lines = MODELS.filter((mm) => p[mm] !== null && p[mm] !== undefined).map((mm) => `${label(mm)} ${rate(p[mm])}`);
      const top = MODELS.map((mm) => p[mm]).filter((v) => v !== null && v !== undefined);
      return { x: x(i), y: y(top.length ? Math.min(...top) : 0), text: `${dayWd(p.d)} · ${n(p.n)}품목\n${lines.join("\n")}` };
    });
    box.append(f.s);
  }

  // ---- 재학습·교체·경보 --------------------------------------------------------------
  function renderRetrain(d) {
    const md0 = d.method;
    $("r-hint").textContent = `기준일마다 마지막 ${md0.holdout}개 기준일을 떼어 검증한 뒤, 관문(학습 행 ${md0.min_train} 이상 · 어제 값보다 ${Math.round((md0.gate_naive - 1) * 100)}% 넘게 나쁘지 않음 · 지난 버전보다 ${Math.round((md0.gate_prev - 1) * 100)}% 넘게 나쁘지 않음)을 넘으면 전체로 다시 배워 씁니다.`;
    table($("tbl-retrain"), ["버전(학습 끝 날)", { t: "학습 시각", cls: "hide-sm" }, { t: "학습 행", num: 1 }, { t: "검증 오차", num: 1 },
      { t: "어제 값", num: 1 }, { t: "지난 버전", num: 1, cls: "hide-sm" }, "결과"],
    d.retrains.map((r) => {
      let res;
      if (r.status === "active") res = tag("ok", "사용 중");
      else if (r.status === "retired") res = el("span", "muted-text", "지난 버전");
      else { res = tag("down", "탈락"); res.append(el("span", "why", r.note)); }
      return [dayWd(r.train_until), mdhm(r.trained_at), n(r.n_rows), rate(r.holdout_mape), rate(r.naive_mape), rate(r.prev_mape), res];
    }), "아직 학습한 적이 없습니다");
  }

  function feed(ul, items, emptyText, emptyLevel) {
    ul.replaceChildren();
    if (!items.length) {
      const li = el("li", "empty");
      li.append(tag(emptyLevel || "ok", emptyText));
      ul.append(li);
      return;
    }
    for (const it of items) {
      const li = el("li");
      const head = el("div", "f-head");
      head.append(it.badge, el("span", "f-time", it.time));
      li.append(head, el("div", "f-text", it.text));
      ul.append(li);
    }
  }

  function renderLists(d) {
    feed($("list-alarms"), d.alarms.map((a) => ({
      badge: tag(a.resolved_at ? "ok" : "warn", `${ALARM[a.kind] || a.kind}${a.resolved_at ? " · 풀림" : ""}`),
      time: a.resolved_at ? `${mdhm(a.first_at)} ~ ${mdhm(a.resolved_at)}` : `${mdhm(a.first_at)}부터 · 마지막 확인 ${mdhm(a.last_at)}`,
      text: a.message,
    })), "경보 없음");
    feed($("list-events"), d.events.map((e) => {
      const [lv, t] = KIND[e.kind] || ["warn", e.kind];
      return { badge: tag(lv, t), time: mdhm(e.at), text: e.detail };
    }), "아직 기록 없음", "muted");
  }

  function renderFoot(d) {
    const m = d.method;
    $("foot-method").textContent = ` 방법: 거래일은 그날 ${m.close_hour}시에 끝난 것으로 보고, 끝난 가장 최근 거래일을 기준일로 품목마다 한 번 예측합니다(고치지 않음). 모델은 '어제 값 그대로', '7일 평균', 학습 모델(최근 변화·평균과의 차이·흔들림·거래량·요일로 다음 거래일 변화율을 맞히는 릿지 회귀) 셋입니다. 챔피언은 최근 ${m.window}채점일에서 같은 품목·같은 날끼리 견줘 오차가 ${Math.round((1 - m.promote_margin) * 100)}% 넘게 작고(채점일 ${m.promote_days}일·${m.promote_pairs}쌍 이상) 날짜별로도 꾸준히 나을 때(t ≥ ${m.promote_t}) 바꾸고, 바꾼 뒤 ${m.cooldown_days}일은 그대로 둡니다. 정답이 기준일 뒤 ${m.target_within}일 안에 없으면 채점하지 않고 닫습니다.`;
  }

  function render(d, now) {
    data = d;
    renderStatus(d, now);
    renderKpis(d);
    const items = visible(d);
    if (!items.some((i) => i.key === selected)) {
      const first = items.find((i) => lead(i).p) || items[0];
      selected = first ? first.key : null;
    }
    renderTable(d);
    renderDetail(d);
    renderScore(d);
    renderRetrain(d);
    renderLists(d);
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
    url: "data/forecast.json",
    render,
    tick: (d, now) => renderStatus(d, now),
    resize: (d) => { renderDetail(d); dailyChart($("chart-daily"), d); },
  });
})();
