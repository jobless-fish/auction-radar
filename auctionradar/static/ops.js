// auction-radar 운영 화면. data/ops.json을 읽어 그린다 (서버가 1분마다 새로 만든다).
// 공통 도구는 common.js(window.AR). 데이터의 글자는 모두 textContent로만 넣는다.
(() => {
  "use strict";
  const { $, hm, mdhm, n, ago, until, sec, el, tag, table, withTip, bars, renderStatus, kpi, start } = window.AR;

  const STATE = {
    ok: "정상", running: "수집 중", backoff: "간격 늘림", hold: "쉬는 중", nokey: "인증키 없음",
    stopped: "멈춤", starting: "시작 중",
  };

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

  function render(d, now) {
    renderStatus(d, now);
    renderKpis(d, now);
    renderJobs(d, now);
    renderApis(d, now);
    renderCalls(d);
    renderTrades(d);
    renderRt(d, now);
    renderSettle(d);
    renderLog(d);
  }

  start({
    url: "data/ops.json",
    render,
    tick: (d, now) => { renderStatus(d, now); renderKpis(d, now); renderJobs(d, now); },
    resize: (d) => { renderCalls(d); renderTrades(d); },
  });
})();
