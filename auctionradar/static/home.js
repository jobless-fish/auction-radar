// auction-radar 첫 화면(한눈에 보기). data/home.json을 읽어 품목 하나를 경매 → 시세 → 원가 → 발주 → 승인으로 보인다.
// 글과 단계의 뼈대는 index.html에 있고, 여기서는 숫자만 채운다. 값이 없으면 뼈대의 설명을 그대로 둔다.
(() => {
  "use strict";
  const { $, el, table, n, won, pct, md, wd, hm, mdhm, changeEl, amount, volumeText, legend, renderStatus, per, srcText, trendLegend, trendChart, start } = window.AR;
  const STEPS = ["s-auction", "s-price", "s-cost", "s-order", "s-approve"];
  const LEVEL = { spike_up: "급등", up: "상승", flat: "평소와 비슷", down: "하락", spike_down: "급락" };
  const kg = (v) => Number(v).toLocaleString("ko-KR", { maximumFractionDigits: 1 });
  const rate = (v) => `${(v * 100).toFixed(1)}%`;
  const base = Object.fromEntries(STEPS.map((id) => [id, $(id).querySelector(".say").textContent]));
  let picked = null; // 사람이 고른 품목. 없으면 맨 앞(오늘 가장 많이 오른 품목)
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
      b.setAttribute("aria-pressed", x === it ? "true" : "false");
      b.append(el("strong", "", x.label), changeEl(x.change, d.move), el("span", "t-price", `${won(x.today.price)}${per(x.basis)}`),
        el("span", "t-vol", volumeText(x.volume, x.basis)));
      b.addEventListener("click", () => {
        picked = x.label;
        render(data, Math.floor(Date.now() / 1000));
        $("pick").querySelector('[aria-pressed="true"]')?.focus({ preventScroll: true });
        if (window.matchMedia("(max-width: 1100px)").matches) $("follow-item").scrollIntoView({ behavior: "smooth", block: "start" });
      });
      return b;
    }));
    const vols = d.items.map((x) => x.volume).filter(Boolean);
    const short = vols.length && vols.every((v) => v.usual === null);
    $("board-note").textContent = [
      board.length ? "칸에 색이 깔린 품목은 평소보다 크게 벗어난 급등·급락입니다." : "오늘 낙찰이 들어오면 품목이 채워집니다.",
      short ? `평소 물량과의 비교는 낙찰 기록이 ${d.min_usual_days}거래일 쌓이면 나타납니다(지금 ${Math.max(...vols.map((v) => v.days))}일).` : "",
      board.length && d.absent.length ? `오늘 견줄 값이 없는 품목: ${d.absent.join(", ")}.` : "",
    ].filter(Boolean).join(" ");
    $("follow-item").textContent = it ? `${it.label}${eul(it.label)} 따라가 보면` : "품목 하나가 거쳐 가는 과정";
    const day = d.day;
    $("day").textContent = day.date
      ? `${md(day.date)} (${wd(day.date)}) 거래일 · ${day.state === "진행 중" ? `경매 진행 중, ${hm(day.last_at)}까지` : "경매 마감"} · 전체 낙찰 ${n(day.trades)}건`
      : "아직 오늘 낙찰이 없습니다";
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
  function eul(w) { return iga(w) === "이" ? "을" : "를"; }

  function renderTrend(d, it) {
    $("t-title").textContent = it ? `${it.label}, 최근 거래일 하루 평균` : "최근 거래일 하루 평균";
    $("t-sub").textContent = it ? `${per(it.basis)} · 오늘 값은 아직 확정 전입니다` : "";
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

  function renderExplain(d) {
    const e = d.explain;
    $("e-sim").hidden = !(e && e.sim);
    $("e-sub").textContent = e ? `${mdhm(e.at)}에 씀 · 문장 ${e.total}개 중 ${e.passed}개 통과` : "";
    $("e-head").textContent = e ? e.headline : "아직 해설이 없습니다. 거래일마다 한 번, 발주 제안이 나온 뒤에 씁니다.";
    $("e-points").replaceChildren(...(e ? e.points : []).map((p) => {
      const li = el("li");
      li.append(el("span", `kind ${p.kind}`, p.kind === "fact" ? "사실" : "추정"), el("span", "", p.text));
      return li;
    }));
  }

  function current(d) { return d.items.find((x) => x.label === picked) || d.items[0] || null; }
  function render(d, now) {
    data = d;
    const it = current(d);
    renderStatus(d, now);
    renderPick(d, it);
    renderSteps(d, it);
    renderTrend(d, it);
    renderExplain(d);
    $("foot-method").textContent = ` 원가는 경매가에 유통 비용을 더해(×${d.markup}) 계산합니다.`;
  }
  start({ url: "data/home.json", render, tick: renderStatus, resize: (d) => renderTrend(d, current(d)) });
})();
