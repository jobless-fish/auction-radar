"""SQL 분석: 손으로 셈한 답과 맞는지, 읽기 전용·시간 제한이 지켜지는지. 값은 시험용으로 지어낸 것이다."""

import sqlite3

import pytest

from auctionradar import analysis, db
from auctionradar.timeutil import kst_day, shift_day
from conftest import NOW, settle_row, trade

DAY = shift_day(kst_day(NOW), -1)  # 2026-12-15


def q(no):
    return next(x for x in analysis.queries() if x["id"].startswith(no))


def table(conn, no, day=DAY):
    r = analysis.run_query(conn, q(no), day)
    assert r["error"] is None, r["error"]
    return [dict(zip(r["columns"], row)) for row in r["rows"]], r


def put(conn, back, price, m="배추", src="settle", n=50, base=100.0, l="채소류", day=DAY):
    conn.execute("INSERT INTO daily_items VALUES (?, ?, ?, ?, ?, 'kg', ?, ?, ?)", (shift_day(day, -back), src, l, m, m, price * base, base, n))
    conn.commit()


def test_every_file_has_its_explanation_and_only_reads():
    qs = analysis.queries()
    assert len(qs) == 7 and len({x["id"] for x in qs}) == 7
    for x in qs:
        assert all(x.get(k) for k in ("title", "question", "answer", "tech", "why")), x["id"]
        assert x["sql"].startswith("WITH") and x["sql"].endswith(";")


def test_spike_compares_with_the_seven_days_before_today(conn):
    for k in range(1, 9):
        put(conn, k, 100 if k < 8 else 9999)  # 여드레 전 값은 평균에 들어가지 않는다
    put(conn, 0, 150)
    for k in range(5):
        put(conn, k, 100, m="무")  # 비교할 7번이 안 되면 빼야 한다
    rows, r = table(conn, "01")
    assert [(x["품목"], x["값"], x["평소"], x["변화율"], x["전날대비"]) for x in rows] == [("배추", 150, 100, 50.0, 50.0)]
    assert r["answer"] == "가장 크게 오른 품목은 배추, 평소보다 50% (100원 → 150원/kg)" and r["plan"]


def test_streak_counts_the_last_unbroken_run(conn):
    for k, p in enumerate([130, 120, 110, 100, 105, 90]):  # 오늘부터 거슬러: 90→105 오름, 100 내림, 그 뒤 사흘 오름
        put(conn, k, p)
    for k, p in enumerate([80, 90, 85, 95]):
        put(conn, k, p, m="무")
    rows, _ = table(conn, "02")
    assert [(x["품목"], x["방향"], x["일수"], x["시작전값"], x["값"], x["누적"]) for x in rows] == [("배추", "오름", 3, 100, 130, 30.0)]


def test_weekday_removes_the_trend(conn):
    # 날마다 1%씩 오르면서 월요일만 20% 비싼 품목
    for k in range(80):
        d = shift_day(DAY, -k)
        dow = int(conn.execute("SELECT strftime('%w', ?)", (d,)).fetchone()[0])
        if dow:
            put(conn, k, 100 * 1.01 ** -k * (1.2 if dow == 1 else 1), base=1e7)
    rows, _ = table(conn, "03")
    assert len(rows) == 1 and rows[0]["비싼요일"] == "월" and rows[0]["월"] > 110
    others = [rows[0][k] for k in "화수목금토"]
    assert max(others) - min(others) < 5


def test_abc_puts_the_item_crossing_80_percent_in_a(conn):
    for m, won in (("가", 70), ("나", 15), ("다", 12), ("라", 3)):
        put(conn, 1, won, m=m)
    rows, r = table(conn, "04")
    assert [(x["품목"], x["등급"], x["누적비중"]) for x in rows] == [("가", "A", 70.0), ("나", "A", 85.0), ("다", "B", 97.0), ("라", "C", 100.0)]
    assert r["answer"].startswith("전체 4품목 가운데 2개가")


def test_market_gap_is_not_fooled_by_grade_mix(conn):
    """좋은 등급만 많이 파는 시장이 평균값은 비싸도, 같은 등급끼리 견주면 차이가 없어야 한다."""
    rows = []
    for i, day in enumerate(shift_day(DAY, -k) for k in range(5)):
        for v in range(10):
            for g, price in (("특", 2000), ("상", 1000)):
                for m in range(6):
                    kg = 900 if (g == "특") == (m == 0) else 100
                    p = price * (0.9 if m == 5 else 1.0)
                    rows.append(settle_row(len(rows), day=day, market=f"11000{m}") | {
                        "whsl_mrkt_nm": f"시장{m}", "gds_sclsf_cd": f"{v:02d}", "gds_sclsf_nm": f"품종{v}", "grd_nm": g,
                        "unit_tot_qty": str(kg), "totprc": str(kg * p), "avgprc": str(p * 10)})
    db.insert_settlements(conn, rows, NOW)
    got, r = table(conn, "05")
    by = {x["시장"]: x["전국대비"] for x in got}
    assert got[0]["시장"] == "시장5" and by["시장5"] < -7 and len(by) == 6
    # 단순 평균값은 시장0이 70% 넘게 비싸다. 남는 1%p는 전국 값에 싼 시장5가 등급마다 다른 비중으로 섞인 탓이다
    raw = {m: 1.0 * (900 * a + 100 * b) / 1000 for m, a, b in (("시장0", 2000, 1000), ("시장1", 1000, 2000))}
    assert raw["시장0"] / raw["시장1"] > 1.7 and abs(by["시장0"] - by["시장1"]) < 1.5


def test_reconcile_only_uses_days_with_both_sources(conn):
    put(conn, 0, 100, src="rt", n=200)
    put(conn, 0, 130, src="settle")
    put(conn, 1, 100, src="rt", n=200)  # 정산이 아직 없는 날
    rows, _ = table(conn, "06")
    assert [(x["날짜"], x["차이"], x["물량비율"]) for x in rows] == [(DAY, 30.0, 100)]


def test_auction_clock_finds_when_90_percent_is_sold(conn):
    ts = []
    for i in range(200):  # 05:00부터 1분에 한 건, 같은 물량
        ts.append(trade(i, day=DAY, minute=i) | {"auctn_seq": str(i)})
    db.insert_trades(conn, ts, NOW, "initial")
    rows, _ = table(conn, "07")
    assert [(x["시장"], x["시작"], x["절반"], x["구할"], x["낙찰"]) for x in rows] == [("서울가락", "12-15 05:00", "12-15 06:35", "12-15 07:55", 200)]


def test_query_cannot_write_and_is_stopped_when_slow(conn):
    bad = {"id": "x", "answer": "", "sql": "DELETE FROM meta"}
    assert "readonly" in analysis.run_query(conn, bad, DAY)["error"]
    slow = {"id": "y", "answer": "", "sql": "WITH RECURSIVE a(i) AS (SELECT 1 UNION ALL SELECT i + 1 FROM a) SELECT COUNT(*) FROM a"}
    r = analysis.run_query(conn, slow, DAY, limit_s=0.2)
    assert "넘겨 멈춤" in r["error"] and r["ms"] < 3000
    db.set_meta(conn, "after", "1")  # 끝난 뒤에는 다시 쓸 수 있다
    with pytest.raises(sqlite3.OperationalError):
        conn.execute("SELECT * FROM no_such_table")


def test_tuning_checks_that_all_four_agree(conn):
    db.insert_trades(conn, [trade(i, day=DAY, market=f"11000{i % 3}", item=f"품목{i % 7}", price=1000 + i) | {
        "whsl_mrkt_nm": f"시장{i % 3}", "gds_sclsf_cd": f"{i % 7:02d}"} for i in range(300)], NOW, "initial")
    before = [r[0] for r in conn.execute("SELECT name FROM sqlite_master ORDER BY 1")]
    t = analysis.tune(conn, DAY)
    assert t["same"] and t["groups"] == 21 and t["rows"] == 300 and len(t["steps"]) == 4
    assert any("COVERING INDEX" in x for x in t["steps"][2]["plan"]) and not any("TEMP B-TREE" in x for x in t["steps"][2]["plan"])
    assert t["sample"] == 300 and t["steps"][2]["setup_ms"] is not None and t["steps"][0]["setup_ms"] is None
    assert [r[0] for r in conn.execute("SELECT name FROM sqlite_master ORDER BY 1")] == before


def test_tuning_does_not_claim_the_same_answer_when_one_was_cut_off(conn, monkeypatch):
    db.insert_trades(conn, [trade(i, day=DAY, price=1000 + i) for i in range(50)], NOW, "initial")
    real = analysis._race
    monkeypatch.setattr(analysis, "_race", lambda rows, limit: (lambda s, a: (s, [None] + a[1:]))(*real(rows, limit)))
    assert analysis.tune(conn, DAY)["same"] is False


def test_one_at_a_time_then_nothing_until_tomorrow(conn):
    assert analysis.step(conn, NOW) == ""  # 자료가 없으면 돌리지 않는다
    put(conn, 0, 100)
    db.insert_trades(conn, [trade(i, day=DAY) for i in range(5)], NOW, "initial")
    said = [analysis.step(conn, NOW) for _ in range(9)]
    assert all(s.startswith("SQL 분석") for s in said[:7]) and said[7].startswith("SQL 속도 실험") and said[8] == ""
    d = analysis.snapshot(conn, NOW)
    assert all(x["result"] and x["result"]["error"] is None for x in d["queries"]) and d["tuning"]["same"]
    assert analysis.step(conn, NOW + 86400 - 6 * 3600) == ""  # 다음 날 오전 9시: 정산이 더 들어올 수 있어 기다린다
    assert analysis.step(conn, NOW + 86400).startswith("SQL 분석")


def test_run_stops_at_its_time_budget(conn):
    put(conn, 0, 100)
    assert analysis.run(conn, NOW, budget_s=0) == ""
    assert analysis.run(conn, NOW, budget_s=30).count("SQL 분석") == 7


def test_day_with_a_handful_of_rows_is_not_the_base_day(conn):
    put(conn, 0, 100, n=2)  # 휴장일에 몇 건만 들어온 날
    put(conn, 1, 100, n=500)
    put(conn, 2, 100, n=500)
    assert analysis.last_day(conn, NOW) == shift_day(DAY, -1)
