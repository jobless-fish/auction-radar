"""auction-radar 명령."""

from __future__ import annotations

import argparse
import getpass
import logging
import sys
import time
from dataclasses import replace
from pathlib import Path

from . import backtest, db, explain, forecast, orders
from .api import KIND_LABEL, ApiError, KatClient
from .collect import Collector, make_client, make_ekape, make_quotes
from .config import KEY_ENV, load_settings, service_key
from .ekape import EkapeClient
from .runner import Runner, load_status
from .site import export_site, publish_site
from .probe import PROBE_RETRY_WAITS_S, PROBE_TIMEOUT_S, ProbeStopped, Progress, run_probe
from .probe_food import run_probe_food
from .probe_more import MoreClient, run_probe_more
from .timeutil import kst_day, kst_iso, valid_day

log = logging.getLogger("auction-radar")


def _day(text: str) -> str:
    try:
        return valid_day(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def _draft(text: str) -> int:
    """해설 번호: E3 또는 3."""
    t = text.strip()
    t = t[1:] if t[:1] in ("E", "e") else t
    if not t.isdigit() or int(t) <= 0:
        raise argparse.ArgumentTypeError(f"해설 번호는 E3이나 3처럼 주세요: {text}")
    return int(t)


def _key(interactive: bool) -> tuple[str | None, bool]:
    """(키, 화면에서 물어봤는지). 환경변수가 없고 터미널이면 보이지 않는 입력으로 한 번 묻는다."""
    key = service_key()
    if key:
        return key, False
    if interactive and sys.stdin.isatty():
        # 셸 기록에 남지 않게 화면에 보이지 않는 입력으로 받는다. 저장하지 않는다.
        key = getpass.getpass("공공데이터포털 인증키를 붙여 넣고 엔터를 한 번 누르세요 (화면에는 보이지 않습니다): ").strip()
        if key:
            print("인증키를 받았습니다. 다시 붙여 넣지 마세요. 이제 요청마다 결과가 한 줄씩 나옵니다.", file=sys.stderr)
        return key or None, True
    return None, False


def _drain_tty() -> None:
    """실행 중에 터미널에 쳐 둔 글자를 버린다. 키를 한 번 더 붙여 넣었더라도 끝난 뒤 셸 명령으로 실행·기록되지 않게."""
    try:
        import termios

        if sys.stdin.isatty():
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)
    except Exception:  # 윈도·파이프 등 터미널이 아니면 할 일이 없다
        pass


def _ago(epoch: int | None, now: int) -> str:
    if not epoch:
        return "-"
    m = (now - epoch) // 60
    return f"{m}분 전" if m < 120 else f"{m // 60}시간 전"


def cmd_status(conn, s, now: int) -> int:
    today = kst_day(now)
    print(f"오늘 {today} (KST) · DB {s.db_path}")
    rs = load_status(conn)
    print("\n[수집기]")
    if rs is None:
        print("  아직 실행되지 않음 (auction-radar run)")
    else:
        print(f"  {rs.get('state')} · {rs.get('message')} · 마지막 신호 {_ago(rs.get('updated_at'), now)}")
        for j in rs.get("jobs") or []:
            last = j.get("last_error") if j.get("streak") else j.get("last_result")
            print(f"  {j['label']:<6} 연속 실패 {j.get('streak', 0)} · 마지막 성공 {_ago(j.get('last_ok_at'), now)} · {last or '-'}")
    print("\n[호출] 오늘 API별 (성공/실패 · 예산)")
    rows = conn.execute(
        "SELECT api, SUM(ok) AS ok, SUM(1 - ok) AS fail, SUM(rows) AS rows, AVG(ms) AS ms "
        "FROM calls WHERE kst_day = ? GROUP BY api ORDER BY api",
        (today,),
    ).fetchall()
    if not rows:
        print("  아직 없음")
    for r in rows:
        print(f"  {r['api']:<10} {r['ok']}/{r['fail']} · 예산 {r['ok'] + r['fail']}/{s.daily_call_budget} · 받은 행 {r['rows']:,} · 평균 {r['ms']:.0f}ms")

    print("\n[실시간 경매] 최근 날짜")
    st = conn.execute("SELECT * FROM rt_state ORDER BY trd_date DESC, scope LIMIT 6").fetchall()
    if not st:
        print("  아직 없음")
    for r in st:
        print(
            f"  {r['trd_date']} {r['scope']:<7} 전체 {r['seen_total']:,}건 · 마지막 수집 {_ago(r['last_poll_at'], now)}"
            f" · 새 행 {_ago(r['last_new_at'], now)} · 재동기화 {r['resync_count']}회, 놓친 행 누적 {r['missed_total']}"
        )
    n = conn.execute("SELECT COUNT(*), MAX(scsbd_at) FROM trades WHERE trd_date = ?", (today,)).fetchone()
    print(f"  오늘 저장 {n[0]:,}건" + (f" · 가장 늦은 낙찰 {kst_iso(n[1])} ({_ago(n[1], now)})" if n[1] else ""))

    print("\n[정산정보]")
    sr = conn.execute(
        "SELECT COUNT(DISTINCT trd_date) AS days, MIN(trd_date) AS first, MAX(trd_date) AS last, COUNT(*) AS pairs, SUM(total) AS rows "
        "FROM settle_state"
    ).fetchone()
    if not sr["pairs"]:
        print("  아직 없음")
    else:
        print(f"  {sr['first']} ~ {sr['last']} · {sr['days']}일 · 날짜×시장 {sr['pairs']}개 · {sr['rows'] or 0:,}건")

    print("\n[코드표]")
    cr = conn.execute("SELECT kind, COUNT(*) AS n FROM codes GROUP BY kind ORDER BY kind").fetchall()
    print("  " + (", ".join(f"{r['kind']} {r['n']}" for r in cr) if cr else "아직 없음"))

    errs = conn.execute(
        "SELECT at, api, err_kind, err_code, err_msg FROM calls WHERE ok = 0 ORDER BY id DESC LIMIT 5"
    ).fetchall()
    if errs:
        print("\n[최근 오류]")
        for e in errs:
            print(f"  {kst_iso(e['at'])} {e['api']} · {KIND_LABEL.get(e['err_kind'], e['err_kind'])} {e['err_code'] or ''} {e['err_msg'] or ''}".rstrip())
    return 0


def cmd_run(conn, s, *, once: bool, transport, now, sleep) -> int:
    import signal
    import threading

    stop = threading.Event()

    def on_signal(signum, frame) -> None:  # noqa: ARG001
        log.info("멈춤 신호를 받았습니다. 하던 작업을 마치고 끝냅니다")
        stop.set()

    if threading.current_thread() is threading.main_thread():
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, on_signal)
    key = service_key()
    client = make_client(key, conn, s, transport=transport, sleep=sleep, now=now) if key else None
    ekape = make_ekape(key, conn, s, transport=transport, now=now) if key else None
    quotes = make_quotes(key, conn, s, transport=transport, now=now) if key else None
    landing = make_quotes(key, conn, s, transport=transport, now=now, group="landing") if key else None
    del key
    if client is None:
        log.warning("인증키(%s)가 없어 수집하지 않고 기다립니다. 운영 화면에 '인증키 없음'으로 보입니다", KEY_ENV)
    runner = Runner(conn, Collector(conn, client, s, now, ekape, quotes, landing) if client else None, s, now=now)
    try:
        runner.loop(stop.wait, max_steps=1 if once else None)
    finally:
        for c in (client, ekape, quotes, landing):
            if c is not None:
                c.close()
    return 0


def cmd_orders(conn, a, now: int) -> int:
    if a.ocmd == "run":
        print("발주: " + orders.run(conn, now))
        return 0
    if a.ocmd == "verify":
        v = orders.verify(conn)
        if v["ok"]:
            print(f"감사 로그 {v['n']}행: 해시 사슬 이상 없음 (마지막 {v['last']})")
            return 0
        print(f"감사 로그가 {v['broken_at']}번 행에서 끊겼습니다 (그 앞 {v['n']}행은 이상 없음)", file=sys.stderr)
        return 5
    if a.ocmd == "list":
        snap = orders.snapshot(conn, now)
        if not snap["current"]:
            print("아직 제안이 없습니다 (가상 체인은 수집 루프의 발주 작업이 처음 돌 때 시작합니다)")
            return 0
        names = {s["id"]: s["name"] for s in snap["chain"]["stores"]}
        for p in snap["current"]:
            tot = f"{p['total']:,}원" if p["total"] is not None else "금액 모름"
            print(f"P{p['id']} {names[p['store']]} {p['order_day']} 주문 → {p['deliver_day']} 받음 · "
                  f"{orders.STATUS[p['status']]} · {tot} · 고친 판 {p['revision']}")
            for ln in p["lines"]:
                if ln["suggested"] > 0 or (ln["final"] or 0) > 0:
                    fin = f" → {ln['final']:g}" if ln["final"] is not None and ln["final"] != ln["suggested"] else ""
                    print(f"    {ln['item']} {ln['suggested']:g}kg{fin} · {ln['reason']}")
        return 0
    by = a.by or f"cli:{getpass.getuser()}"
    changes = {}
    for kv in getattr(a, "set", []) or []:
        item, sep, val = kv.partition("=")
        if not sep:
            print(f"--set은 품목=kg 형식입니다: {kv}", file=sys.stderr)
            return 2
        changes[item.strip()] = val.strip()
    try:
        res = orders.decide(conn, a.id, "approve" if a.ocmd == "approve" else "reject", by, now,
                            changes=changes or None, note=a.note, draft=a.draft)
    except orders.DecisionError as e:
        print(f"결정하지 못했습니다: {e}", file=sys.stderr)
        return 3
    print(f"P{res['id']}: {orders.STATUS[res['status']]}" + (f" · 주문 O{res['order']}" if res.get("order") else ""))
    return 0


def cmd_explain(conn, a, now: int, client=None) -> int:
    if a.ecmd == "run":
        if a.dry_run:
            bundle = explain.collect(conn, now)
            print(f"[보내지 않음 · 확인용] 모델 {explain.model_name()} · 노력 {explain.EFFORT} · 근거 {len(bundle['facts'])}개 · "
                  f"승인 대기 제안 {len(bundle['pending'])}건 · 근거 해시 {explain.facts_hash(bundle['facts'])[:12]}")
            print("\n--- system ---\n" + explain.SYSTEM_PROMPT)
            print("\n--- user ---\n" + explain.user_message(bundle["facts"]))
            return 0
        print("해설: " + explain.run(conn, now, client=client, force=a.force))
        return 0
    snap = explain.snapshot(conn, now)
    st = snap["state"]
    if st:
        print(f"상태: {st['text']}")
    cur = snap["current"]
    if not cur:
        print("아직 완료된 해설이 없습니다")
        return 0
    c = cur["checked"]
    print(f"E{cur['id']} · {cur['served'] or cur['model']}{' (대체 모델)' if cur['fallback'] else ''}"
          f"{' · 가상 응답(가짜 서버)' if cur['sim'] else ''} · 문장 {c['passed']}/{c['total']} 통과")
    print(f"제목: {c['headline'] or '(검증에서 뺌)'}")
    for p in c["points"]:
        print(f"  [{'사실' if p['kind'] == 'fact' else '추정'}] {p['text']} ({', '.join(p['refs'])})")
    for s in c["stores"]:
        print(f"  {s['proposal']} {s['store_name']}: {s['summary'] or '(풀이 뺌)'}")
        for ch in s["changes"]:
            print(f"      초안 {ch['item']} {ch['from']:g} → {ch['qty']:g}kg · {ch['why']}")
    for t in c["caveats"]:
        print(f"  주의: {t}")
    for d in c["dropped"]:
        print(f"  검증에서 뺌 [{d['where']}] {d['why']}: {d['text']}")
    return 0


def cmd_probe_more(s, *, transport, now) -> int:
    key, _ = _key(interactive=True)
    if not key:
        print(f"인증키가 없습니다. 환경변수 {KEY_ENV}에 넣어 주세요 (서버에서는 deploy/probe-food.sh probe-more).", file=sys.stderr)
        return 2
    cl = MoreClient(key, user_agent=s.user_agent, transport=transport)
    del key
    try:
        return run_probe_more(cl, now=now())
    finally:
        cl.close()


def cmd_probe_food(s, *, transport, now) -> int:
    key, asked = _key(interactive=True)
    if not key:
        print(f"인증키가 없습니다. 환경변수 {KEY_ENV}에 넣어 주세요 (서버에서는 deploy/probe-food.sh).", file=sys.stderr)
        return 2
    ek = EkapeClient(key, user_agent=s.user_agent, transport=transport)
    kat = KatClient(key, base_url=s.base_url, timeout_s=PROBE_TIMEOUT_S, retry_waits_s=PROBE_RETRY_WAITS_S, user_agent=s.user_agent, transport=transport)
    del key
    try:
        return run_probe_food(ek, kat, now=now())
    finally:
        ek.close()
        kat.close()
        if asked:
            _drain_tty()


def main(argv: list[str] | None = None, *, transport=None, now=time.time, sleep=time.sleep) -> int:
    try:
        return _main(argv, transport=transport, now=now, sleep=sleep)
    except KeyboardInterrupt:
        print("\n중단했습니다 (Ctrl+C).", file=sys.stderr)
        return 130


def _main(argv: list[str] | None, *, transport, now, sleep) -> int:
    p = argparse.ArgumentParser(prog="auction-radar", description="전국 공영도매시장 경매가 수집기")
    p.add_argument("--db", help="SQLite 파일 (기본: data/auction.db 또는 AUCTION_RADAR_DB)")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("codes", help="코드표(도매시장·법인·품목·단위·크기·산지·포장·등급)를 새로 받는다")
    sp = sub.add_parser("poll", help="실시간 경매를 한 번 모은다 (기본: 오늘)")
    sp.add_argument("--date", type=_day)
    sp.add_argument("--resync", action="store_true", help="증분 대신 그날 전체를 다시 받아 맞춘다")
    ss = sub.add_parser("settle", help="정산정보를 받는다")
    g = ss.add_mutually_exclusive_group(required=True)
    g.add_argument("--date", type=_day, help="이 날짜 하나")
    g.add_argument("--backfill", type=int, metavar="N", help="어제부터 거슬러 N일 (받은 날짜는 건너뜀)")
    ss.add_argument("--market", action="append", help="도매시장 코드 (여러 번 가능, 기본: 전체)")
    sub.add_parser("status", help="오늘 호출 수와 수집 상태")
    pr = sub.add_parser("probe", help="데이터 모양 확인 보고서 (인증키를 출력하지 않으므로 붙여 넣어도 안전)")
    pr.add_argument("--date", type=_day, help="기준일 (기본: 어제)")
    sub.add_parser("probe-food", help="고기·수산물 자료 확인 보고서 (DB에 쓰지 않고, 인증키를 출력하지 않음)")
    sub.add_parser("probe-more", help="새로 신청한 자료(횟감·닭·계란·소고기 부위·양고기 수입) 확인 보고서")
    sub.add_parser("purge", help="보관 기간이 지난 행을 지운다")
    sub.add_parser("forecast", help="예측·채점을 한 번 돌린다 (기준일 예측·정답 채점·재학습·챔피언 교체·경보)")
    bt = sub.add_parser("backtest", help="지난 자료(data/history.json)로 학습 모델과 '어제 값 그대로'를 견준다. DB와 인증키가 필요 없다")
    bt.add_argument("file", help="서버의 data/history.json을 받은 파일")
    bt.add_argument("--days", type=int, default=18, help="견줄 마지막 기준일 수")
    st = sub.add_parser("site", help="화면을 정적 파일(index.html·prices.html·forecast.html·orders.html·admin/·sql.html·ops.html과 data/*.json)로 만든다")
    st.add_argument("--out", required=True, help="만들 폴더")
    st.add_argument("--swap", action="store_true", help="옆 폴더에 만든 뒤 링크만 바꿔 끼운다(서버에서 1분마다)")
    st.add_argument("--cadence", type=int, default=60, help="화면이 다시 읽는 간격(초)")
    od = sub.add_parser("orders", help="발주(가상 체인): 제안 보기·승인·수정·반려, 감사 로그 확인")
    osub = od.add_subparsers(dest="ocmd", required=True)
    osub.add_parser("run", help="발주 작업을 한 번 돌린다 (지난 날 마감·13시 제안·18시 마감)")
    osub.add_parser("list", help="가장 최근 발주 제안")
    oa = osub.add_parser("approve", help="제안 승인. --set 품목=kg 으로 고치면 수정 승인(사유 필요)")
    oa.add_argument("id", type=int)
    oa.add_argument("--set", action="append", default=[], metavar="품목=kg")
    oa.add_argument("--note", default="", help="사유(수정할 때 필수)")
    oa.add_argument("--by", help="결정한 사람 (기본: cli:계정이름)")
    oa.add_argument("--draft", type=_draft, metavar="E번호", help="참고한 Claude 해설 초안 번호(E3 또는 3, 감사 로그에 남김)")
    orj = osub.add_parser("reject", help="제안 반려(사유 필수)")
    orj.add_argument("id", type=int)
    orj.add_argument("--note", required=True)
    orj.add_argument("--by")
    orj.add_argument("--draft", type=_draft, metavar="E번호")
    osub.add_parser("verify", help="감사 로그의 해시 사슬을 처음부터 다시 계산해 확인")
    ex = sub.add_parser("explain", help="Claude 해설: 숫자를 근거로 급등 이유와 발주 초안을 설명 (키: ANTHROPIC_API_KEY)")
    esub = ex.add_subparsers(dest="ecmd", required=True)
    er = esub.add_parser("run", help="보낼 때가 됐으면 한 번 보낸다 (12시 뒤·그날 제안이 나온 뒤 하루 한 번)")
    er.add_argument("--force", action="store_true", help="때를 기다리지 않고 지금 보낸다 (하루 상한은 지킴)")
    er.add_argument("--dry-run", action="store_true", help="보내지 않고 보낼 근거와 프롬프트만 찍는다 (키 필요 없음)")
    esub.add_parser("show", help="가장 최근 해설과 검증 결과")
    ad = sub.add_parser("admin-serve", help="관리자 승인 서버 (127.0.0.1만, Caddy 비밀번호 뒤에서 /admin/api 를 받는다)")
    ad.add_argument("--listen", default="127.0.0.1:18417")
    ad.add_argument("--origin", required=True, help="사이트 주소, 예: https://auction.example.org (다른 곳에서 온 쓰기 요청은 거절)")
    rn = sub.add_parser("run", help="상시 수집 루프 (코드표·실시간·정산·시세 집계·예측·발주·정리를 각자 간격으로). SIGTERM이면 하던 일을 마치고 끝낸다")
    rn.add_argument("--once", action="store_true", help="할 때가 된 작업을 한 번만 돌리고 끝낸다")
    a = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if a.cmd == "backtest":
        print(backtest.report(backtest.read(a.file), a.days))
        return 0
    s = load_settings(**({"db_path": a.db} if a.db else {}))
    if a.cmd == "probe-more":
        return cmd_probe_more(s, transport=transport, now=now)
    if a.cmd == "probe-food":
        return cmd_probe_food(s, transport=transport, now=now)
    conn = db.connect(s.db_path)
    t = int(now())

    if a.cmd == "status":
        return cmd_status(conn, s, t)
    if a.cmd == "purge":
        out = Collector(conn, None, s, now).purge()  # type: ignore[arg-type]
        print("지움: " + ", ".join(f"{k} {v:,}" for k, v in out.items()))
        return 0

    if a.cmd == "forecast":
        print("예측: " + forecast.run(conn, t))
        return 0

    if a.cmd == "orders":
        return cmd_orders(conn, a, t)
    if a.cmd == "explain":
        return cmd_explain(conn, a, t)
    if a.cmd == "admin-serve":
        from .admin import serve

        conn.close()
        return serve(a.listen, s.db_path, a.origin)

    if a.cmd == "site":
        fn = publish_site if a.swap else export_site
        info = fn(conn, Path(a.out), t, s, cadence_s=a.cadence, db_path=s.db_path)
        print(f"화면: {a.out} · {info['bytes']:,}바이트 · 상태 {info['health']} · 시세 거래일 {info['day'] or '없음'}"
              f" · 급등 {info['spike_up']}품목 · 예측 기준일 {info['forecast_base'] or '없음'} · 승인 대기 {info['pending']}건")
        return 0
    if a.cmd == "run":
        return cmd_run(conn, s, once=a.once, transport=transport, now=now, sleep=sleep)

    key, asked = _key(interactive=(a.cmd == "probe"))
    if not key:
        print(f"인증키가 없습니다. 환경변수 {KEY_ENV}에 넣어 주세요 (서버에서는 /etc/auction-radar/env).", file=sys.stderr)
        return 2
    progress = None
    if a.cmd == "probe":
        # 확인용: 오래 기다려 보되 다시 부르지 않는다. 요청마다 진행 상황을 찍는다.
        s = replace(s, timeout_s=PROBE_TIMEOUT_S, retry_waits_s=PROBE_RETRY_WAITS_S)
        progress = Progress()
    client = make_client(key, conn, s, transport=transport, sleep=sleep, now=now, progress=progress)
    del key
    col = Collector(conn, client, s, now)
    try:
        if a.cmd == "codes":
            out = col.refresh_codes()
            print("코드표: " + ", ".join(f"{k} {v}" for k, v in out.items()))
        elif a.cmd == "poll":
            for r in col.poll(a.date, force_resync=a.resync):
                extra = f" · 재동기화에서 처음 본 행 {r.missed}" if r.mode == "resync" else ""
                print(f"{r.day} {r.scope}: {r.mode} · {r.pages}쪽 · 받음 {r.fetched:,} · 새 행 {r.new:,} · 전체 {r.total:,}{extra}")
        elif a.cmd == "settle":
            if a.date:
                res = [col.settle_day(a.date, m) for m in (a.market or col.markets())]
            else:
                res = col.backfill_settle(a.backfill, markets=a.market)
            done = [r for r in res if not r.skipped]
            print(
                f"정산: 날짜×시장 {len(res)}개 중 새로 받음 {len(done)}개 · 새 행 {sum(r.new for r in done):,}"
                f" · 건너뜀 {len(res) - len(done)}개"
            )
        elif a.cmd == "probe":
            run_probe(client, day=a.date, now=t, timeout_s=s.timeout_s)
            print(f"({progress.summary()})")  # type: ignore[union-attr]
    except ProbeStopped as e:
        print(f"({progress.summary()})")  # type: ignore[union-attr]
        print(
            f"멈춤: {e}.\n"
            "인증키 문제였다면 포털이 1초 안에 '등록되지 않은 서비스키'(30) 같은 오류를 돌려줍니다. "
            "'기관 서버 무응답'(05)이나 시간 초과라면 키는 포털을 통과했고, 그 뒤의 데이터 서버(농수산식품유통공사)가 "
            "지금 답하지 않는 것입니다. 시간을 두고 다시 실행해 보세요.",
            file=sys.stderr,
        )
        return 4
    except ApiError as e:
        print(f"멈춤: {e}", file=sys.stderr)
        return 3
    finally:
        client.close()
        if asked:
            _drain_tty()
    return 0
