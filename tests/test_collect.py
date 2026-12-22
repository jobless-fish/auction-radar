from dataclasses import replace

import pytest

from auctionradar import prices
from auctionradar.api import ApiError
from auctionradar.collect import Collector, make_client
from conftest import KEY, settle_row, trade

DAY = "2026-12-16"


def collector(fake, conn, settings, clock):
    client = make_client(KEY, conn, settings, transport=fake.transport(), sleep=lambda s: None, now=clock)
    return Collector(conn, client, settings, now=clock)


def count(conn, sql="SELECT COUNT(*) FROM trades"):
    return conn.execute(sql).fetchone()[0]


def test_initial_then_incremental_fetches_only_new_pages(fake, conn, settings, clock):
    fake.realtime[DAY] = [trade(i) for i in range(7)]
    col = collector(fake, conn, settings, clock)
    r = col.poll_realtime(DAY)
    assert (r.mode, r.new, r.total, r.pages) == ("initial", 7, 7, 3)

    fake.realtime[DAY] += [trade(i) for i in range(7, 10)]
    fake.calls.clear()
    clock.t += 120
    r = col.poll_realtime(DAY)
    assert (r.mode, r.new, r.total) == ("incremental", 3, 10)
    pages = [int(q["pageNo"]) for q in fake.realtime_calls()]
    assert pages == [3, 4]  # 7건을 봤으니 3쪽(7번째 행)부터
    assert count(conn) == 10


def test_idle_poll_costs_one_call(fake, conn, settings, clock):
    fake.realtime[DAY] = [trade(i) for i in range(6)]
    col = collector(fake, conn, settings, clock)
    col.poll_realtime(DAY)
    fake.calls.clear()
    clock.t += 60
    r = col.poll_realtime(DAY)
    assert r.new == 0 and len(fake.realtime_calls()) == 1


def test_resync_counts_only_rows_incremental_missed(fake, conn, settings, clock):
    fake.realtime[DAY] = [trade(i) for i in range(6)]
    col = collector(fake, conn, settings, clock)
    col.poll_realtime(DAY)
    # 한 행은 뒤에 붙고(증분이 잡아야 함), 한 행은 중간에 끼어든다(증분이 놓침). 전체 건수는 8.
    rows = fake.realtime[DAY]
    fake.realtime[DAY] = rows[:2] + [trade(99, minute=1)] + rows[2:] + [trade(6)]
    clock.t += settings.resync_every_s + 1
    r = col.poll_realtime(DAY)
    assert r.mode == "resync"
    assert r.new == 2 and r.missed == 1
    st = conn.execute("SELECT * FROM rt_state").fetchone()
    assert st["missed_total"] == 1 and st["resync_count"] == 1 and st["seen_total"] == 8
    assert count(conn, "SELECT COUNT(*) FROM trades WHERE via = 'resync'") == 1


def test_total_decrease_triggers_full_resync(fake, conn, settings, clock):
    fake.realtime[DAY] = [trade(i) for i in range(6)]
    col = collector(fake, conn, settings, clock)
    col.poll_realtime(DAY)
    fake.realtime[DAY] = fake.realtime[DAY][:4]  # 정정·취소로 건수가 줄었다
    clock.t += 60
    r = col.poll_realtime(DAY)
    assert r.mode == "resync" and r.total == 4


def test_same_rows_stored_once(fake, conn, settings, clock):
    fake.realtime[DAY] = [trade(i) for i in range(4)]
    col = collector(fake, conn, settings, clock)
    col.poll_realtime(DAY)
    col.poll_realtime(DAY, force_resync=True)
    assert count(conn) == 4


def test_parsed_columns(fake, conn, settings, clock):
    fake.realtime[DAY] = [trade(0, price=12500)]
    collector(fake, conn, settings, clock).poll_realtime(DAY)
    r = conn.execute("SELECT * FROM trades").fetchone()
    assert r["price"] == 12500.0 and r["qty"] == 10.0 and r["sclsf_nm"] == "배추" and r["market_cd"] == "110001"
    assert r["scsbd_at"] is not None and r["via"] == "initial"


def test_per_market_scope(fake, conn, settings, clock):
    fake.realtime[DAY] = [trade(i, market="110001") for i in range(2)] + [trade(i, market="210001") for i in range(3)]
    s = replace(settings, markets=("110001", "210001"))
    res = collector(fake, conn, s, clock).poll(DAY)
    assert [(r.scope, r.new) for r in res] == [("110001", 2), ("210001", 3)]


def test_budget_stops_collection(fake, conn, settings, clock):
    fake.realtime[DAY] = [trade(i) for i in range(30)]
    s = replace(settings, daily_call_budget=4)
    col = collector(fake, conn, s, clock)
    with pytest.raises(ApiError) as e:
        col.poll_realtime(DAY)
    assert e.value.kind == "budget"
    assert len(fake.realtime_calls()) == 4
    assert count(conn, "SELECT COUNT(*) FROM calls") == 4


def test_calls_logged_without_key(fake, conn, settings, clock):
    fake.realtime[DAY] = [trade(0)]
    collector(fake, conn, settings, clock).poll_realtime(DAY)
    dump = "\n".join(str(tuple(r)) for r in conn.execute("SELECT * FROM calls"))
    assert KEY not in dump and "serviceKey" not in dump
    assert "trd_clcln_ymd" in dump


def test_codes_and_markets(fake, conn, settings, clock):
    col = collector(fake, conn, settings, clock)
    assert col.markets() == ["110001", "210001"]  # 코드표가 비어 있으면 먼저 받는다
    out = col.refresh_codes(("goods",))
    assert out == {"goods": 1}
    assert conn.execute("SELECT code, name FROM codes WHERE kind='goods'").fetchone()[:] == ("06-01-00", "채소류 > 배추 > 배추")


def test_settle_and_backfill_skip_done(fake, conn, settings, clock):
    fake.settle[("2026-12-15", "110001")] = [settle_row(i) for i in range(5)]
    fake.settle[("2026-12-14", "110001")] = [settle_row(i, day="2026-12-14") for i in range(2)]
    col = collector(fake, conn, settings, clock)
    res = col.backfill_settle(2, markets=["110001"])
    assert [(r.day, r.total, r.new) for r in res] == [("2026-12-15", 5, 5), ("2026-12-14", 2, 2)]
    fake.calls.clear()
    res = col.backfill_settle(2, markets=["110001"])
    assert all(r.skipped for r in res) and fake.calls == []
    r = conn.execute("SELECT avgprc, grd_nm FROM settlements ORDER BY grd_cd LIMIT 1").fetchone()
    assert r["avgprc"] == 9000.0


def test_purge_by_retention(fake, conn, settings, clock):
    fake.realtime["2026-10-01"] = [trade(0, day="2026-10-01")]
    fake.realtime[DAY] = [trade(1)]
    col = collector(fake, conn, settings, clock)
    col.poll_realtime("2026-10-01")
    col.poll_realtime(DAY)
    out = col.purge()
    assert out["trades"] == 1 and count(conn) == 1


def test_settle_refetch_replaces_changed_rows(fake, conn, settings, clock):
    key = ("2026-12-15", "110001")
    fake.settle[key] = [settle_row(i) for i in range(3)]
    other = dict(settle_row(9, market="210001"))
    fake.settle[("2026-12-15", "210001")] = [other]
    col = collector(fake, conn, settings, clock)
    col.settle_day(*key)
    col.settle_day("2026-12-15", "210001")
    prices.rollup(conn, clock())
    fake.settle[key][0] = dict(settle_row(0), totprc="1800000")  # 같은 묶음의 물량이 늦게 더 찼다
    r = col.settle_day(*key)
    assert (r.total, r.new) == (3, 1)
    assert conn.execute("SELECT COUNT(*), SUM(totprc) FROM settlements WHERE market_cd = '110001'").fetchone()[:] == (3, 3600000)
    assert conn.execute("SELECT COUNT(*) FROM settlements WHERE market_cd = '210001'").fetchone()[0] == 1
    assert "정산 1" in prices.rollup(conn, clock())  # 행 수가 같아도 다시 모은다
    fake.settle[key] = []  # 빈 응답이 오면 있던 값을 지우지 않는다
    col.settle_day(*key)
    assert conn.execute("SELECT COUNT(*) FROM settlements WHERE market_cd = '110001'").fetchone()[0] == 3
    assert conn.execute("SELECT total FROM settle_state WHERE market_cd = '110001'").fetchone()[0] == 3


def test_recheck_settle_refetches_only_thin_days(fake, conn, settings, clock):
    days = ["2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"]
    for d in days:
        fake.settle[(d, "110001")] = [settle_row(i, day=d) for i in range(10)]
    fake.settle[("2026-12-10", "110001")] = fake.settle[("2026-12-10", "110001")][:4]  # 절반도 안 참
    fake.settle[("2026-12-11", "110001")] = []  # 아직 비었음
    col = collector(fake, conn, settings, clock)
    for d in [*days, "2026-12-13"]:  # 13일은 일요일: 평소를 모르니 다시 받지 않는다
        col.settle_day(d, "110001")
    kw = {"end_day": "2026-12-13", "days": 14, "limit": 50}
    assert col.recheck_settle(**kw) == []  # 방금 받은 것은 다시 받지 않는다
    clock.t += 12 * 3600
    fake.settle[("2026-12-11", "110001")] = [settle_row(i, day="2026-12-11") for i in range(10)]
    res = col.recheck_settle(**kw)
    assert [(r.day, r.total, r.new) for r in res] == [("2026-12-11", 10, 10), ("2026-12-10", 4, 0)]
    clock.t += 12 * 3600
    assert [r.day for r in col.recheck_settle(**kw)] == ["2026-12-10"]
    assert len(col.recheck_settle(**{**kw, "limit": 0})) == 0
