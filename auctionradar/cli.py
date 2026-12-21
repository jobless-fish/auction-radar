"""auction-radar 명령."""

from __future__ import annotations

import argparse
import getpass
import logging
import sys
import time
from dataclasses import replace

from . import db
from .api import KIND_LABEL, ApiError
from .collect import Collector, make_client
from .config import KEY_ENV, load_settings, service_key
from .probe import PROBE_RETRY_WAITS_S, PROBE_TIMEOUT_S, ProbeStopped, Progress, run_probe
from .timeutil import kst_day, kst_iso, valid_day

log = logging.getLogger("auction-radar")


def _day(text: str) -> str:
    try:
        return valid_day(text)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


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
    sub.add_parser("purge", help="보관 기간이 지난 행을 지운다")
    a = p.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    s = load_settings(**({"db_path": a.db} if a.db else {}))
    conn = db.connect(s.db_path)
    t = int(now())

    if a.cmd == "status":
        return cmd_status(conn, s, t)
    if a.cmd == "purge":
        out = Collector(conn, None, s, now).purge()  # type: ignore[arg-type]
        print("지움: " + ", ".join(f"{k} {v:,}" for k, v in out.items()))
        return 0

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
            "인증키 문제였다면 포털 관문이 1초 안에 '등록되지 않은 서비스키' 같은 오류를 돌려줍니다. "
            "응답 없이 시간만 넘었다면 키는 관문을 통과했고, 그 뒤의 데이터 서버(농수산식품유통공사)가 "
            "지금 답하지 않는 것으로 보입니다. 시간을 두고 다시 실행해 보세요.",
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
