"""예측·채점: 기준일 정하기, 세 모델, 릿지 회귀, 채점·확정, 재학습 관문, 챔피언 교체, 경보, 화면 데이터.

여기 값은 모두 시험용으로 지어낸 것이다. 실제 경매 데이터가 아니다.
"""

import json
import math
import random
from datetime import date, datetime, timedelta

import pytest

from auctionradar import cli, db, forecast
from auctionradar.forecast import CLIP_PRED, Z80, closed_day, compare, fit_ridge, predict_ridge, psi, review_champion
from auctionradar.prices import load_history
from auctionradar.timeutil import KST, shift_day
from conftest import trade


def at(day: str, hour: int, minute: int = 0) -> int:
    return int(datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}").replace(tzinfo=KST).timestamp())


def trading_days(end: str, count: int) -> list[str]:
    out, d = [], date.fromisoformat(end)
    while len(out) < count:
        if d.weekday() != 6:  # 일요일 휴장
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out[::-1]


def put(conn, day, ms, price, src="rt", n=20, basis="kg"):
    m, s = ms
    base = n * 10.0
    conn.execute("INSERT OR REPLACE INTO daily_items VALUES (?, ?, '채소류', ?, ?, ?, ?, ?, ?)",
                 (day, src, m, s, basis, price * base, base, n))
    conn.commit()


CABBAGE, APPLE = ("배추", "배추"), ("사과", "부사")


def rows(conn, base=None, key=None):
    q, args = "SELECT * FROM forecasts WHERE 1=1", []
    if base:
        q, args = q + " AND base_date = ?", args + [base]
    if key:
        q, args = q + " AND item_key = ?", args + [key]
    return {r["model"]: r for r in conn.execute(q, args)}


def kinds(conn):
    return [r[0] for r in conn.execute("SELECT kind FROM model_events ORDER BY id")]


def test_closed_day_turns_at_noon():
    assert closed_day(at("2026-12-16", 11, 59)) == "2026-12-15"
    assert closed_day(at("2026-12-16", 12, 0)) == "2026-12-16"


def test_ridge_learns_a_linear_rule():
    rnd = random.Random(1)
    xs, ys = [], []
    for _ in range(400):
        x = [rnd.gauss(0, 1) for _ in range(3)]
        xs.append(x)
        ys.append(0.2 * x[0] - 0.1 * x[1] + rnd.gauss(0, 0.01))
    for i in range(0, 400, 25):
        ys[i] = 0.6  # 한쪽으로 튄 값이 섞여도 규칙을 찾는다
    p = fit_ridge(xs, ys, lam=0.1, shrink=1.0)
    assert predict_ridge(p, [1, 0, 0]) == pytest.approx(0.2, abs=0.015)
    assert predict_ridge(p, [0, 2, 5]) == pytest.approx(-0.2, abs=0.015)
    assert predict_ridge(p, [30, 0, 0]) == CLIP_PRED  # 너무 큰 변화는 자른다


def test_forecast_then_score_then_finalize(conn):
    days = trading_days("2026-12-16", 12)
    for i, d in enumerate(days):
        put(conn, d, CABBAGE, 1000 + 10 * i)
        if d != days[-1]:
            put(conn, d, CABBAGE, 1000 + 10 * i, src="settle")  # 정산은 하루 늦게 들어온다
        put(conn, d, APPLE, 3000)
    out = forecast.run(conn, at("2026-12-16", 13))
    assert "기준일 2026-12-16 새 예측 4건" in out and "챔피언 어제 값 그대로" in out
    f = rows(conn, "2026-12-16", "w:배추")
    assert set(f) == {"naive", "mean7"}  # 학습 모델은 관문(학습 행 200)을 못 넘어 내지 않는다
    assert f["naive"]["pred"] == 1110 and f["naive"]["base_price"] == 1110 and f["naive"]["champion"] == 1
    assert f["mean7"]["pred"] == pytest.approx(1080)  # 최근 7번(1050~1110)의 평균
    assert f["mean7"]["champion"] == 0 and f["naive"]["basis"] == "kg"
    assert f["naive"]["lo"] == pytest.approx(1110 * math.exp(-Z80 * forecast.VOL_FLOOR), abs=0.01)
    assert f["naive"]["lo"] < 1110 < f["naive"]["hi"]
    assert kinds(conn) == ["reject", "start"]
    assert "학습 행 부족" in conn.execute("SELECT detail FROM model_events WHERE kind = 'reject'").fetchone()[0]
    assert conn.execute("SELECT status FROM models WHERE model = 'ridge'").fetchone()[0] == "rejected"

    # 같은 기준일에 다시 돌아도 예측을 고치지 않는다
    put(conn, days[-1], CABBAGE, 5000)
    assert "기준일 2026-12-16 예측 있음" in forecast.run(conn, at("2026-12-16", 14))
    assert rows(conn, "2026-12-16", "w:배추")["naive"]["pred"] == 1110
    put(conn, days[-1], CABBAGE, 1110)

    # 다음 거래일 낙찰이 들어오면 잠정 채점
    put(conn, "2026-12-17", CABBAGE, 1210)
    out = forecast.run(conn, at("2026-12-17", 13))
    assert "채점 1건" in out and "기준일 2026-12-17 새 예측 2건" in out  # 사과는 17일 거래가 없어 예측하지 않는다
    f = rows(conn, "2026-12-16", "w:배추")
    assert f["naive"]["actual"] == 1210 and f["naive"]["actual_src"] == "rt" and f["naive"]["final"] == 0
    assert f["naive"]["target_date"] == "2026-12-17" and f["mean7"]["actual"] == 1210

    # 정산 값이 들어오면 다시 채점하고 확정
    put(conn, "2026-12-17", CABBAGE, 1200, src="settle")
    forecast.run(conn, at("2026-12-18", 9))
    f = rows(conn, "2026-12-16", "w:배추")
    assert f["naive"]["actual"] == 1200 and f["naive"]["actual_src"] == "settle" and f["naive"]["final"] == 1

    # 사과: 기준일 뒤 5일 안에 거래가 없으면 채점 없이 닫는다
    assert rows(conn, "2026-12-16", "g:사과")["naive"]["final"] == 0
    out = forecast.run(conn, at("2026-12-21", 13))
    assert "거래 없어 닫음 1건" in out
    a = rows(conn, "2026-12-16", "g:사과")["naive"]
    assert a["final"] == 1 and a["actual"] is None
    assert kinds(conn).count("start") == 1

    snap = forecast.snapshot(conn, at("2026-12-21", 13))
    assert snap["base"] == "2026-12-17" and snap["champion"]["model"] == "naive"
    nxt = {i["key"]: i for i in snap["next"]}
    assert set(nxt) == {"w:배추"} and nxt["w:배추"]["preds"]["naive"]["champ"] is True
    assert nxt["w:배추"]["watch"] is True and nxt["w:배추"]["base_price"] == 1210
    naive = next(m for m in snap["models"] if m["model"] == "naive")
    assert naive["champion"] and naive["m28"]["n"] == 1 and naive["m28"]["mape"] == pytest.approx(1 - 1110 / 1200, abs=1e-4)
    mean7 = next(m for m in snap["models"] if m["model"] == "mean7")
    assert mean7["skill_n"] == 1 and mean7["skill"] is not None
    assert snap["daily"][0]["d"] == "2026-12-17" and snap["daily"][0]["naive"] == naive["m28"]["mape"]
    tr = snap["track"]["w:배추"]
    assert [x["b"] for x in tr] == ["2026-12-16", "2026-12-17"] and tr[0]["a"] == 1200 and tr[1]["a"] is None
    assert snap["counts"]["forecasts"] == 6 and snap["counts"]["final"] == 4
    assert [e["kind"] for e in snap["events"]] == ["start", "reject"]  # 새 것부터, 재학습 기록은 따로
    json.dumps(snap)


def test_skips_base_when_next_day_already_started(conn):
    for i, d in enumerate(trading_days("2026-12-15", 10)):
        put(conn, d, CABBAGE, 1000 + i)
    # 정오 전에는 어제가 기준일
    assert "기준일 2026-12-15 새 예측" in forecast.run(conn, at("2026-12-16", 10))
    conn.execute("DELETE FROM forecasts")
    # 16일 자료가 생긴 뒤에는 15일 예측을 내지 않는다(미리 낸 예측이 아니므로)
    db.insert_trades(conn, [trade(1, day="2026-12-16")], at("2026-12-16", 6), "initial")
    out = forecast.run(conn, at("2026-12-16", 10))
    assert "기준일 2026-12-15 건너뜀" in out and not rows(conn)
    forecast.run(conn, at("2026-12-16", 11))
    assert kinds(conn).count("skip") == 1  # 같은 기준일은 한 번만 남긴다


def mean_reverting(conn, n_items=12, n_days=70, seed=3):
    """평균으로 돌아가는 가상 시세: 학습 모델이 '어제 값 그대로'를 이길 수 있는 자료."""
    rnd = random.Random(seed)
    days = trading_days("2026-12-16", n_days)
    for k in range(n_items):
        x = 0.0
        for d in days:
            x = 0.3 * x + rnd.gauss(0, 0.08)
            put(conn, d, (f"품목{k}", f"품목{k}"), 1000 * math.exp(x))
    return days


def test_retrain_passes_gate_and_beats_baseline(conn):
    days = mean_reverting(conn)
    out = forecast.run(conn, at(days[-1], 13))
    assert "재학습" in out
    m = conn.execute("SELECT * FROM models WHERE model = 'ridge'").fetchone()
    assert m["status"] == "active" and m["n_rows"] > 600 and m["holdout_mape"] < m["naive_mape"] * 0.9
    p = json.loads(m["params"])
    assert len(p["w"]) == len(forecast.FEATURES) and p["calib"][0] < 0 < p["calib"][1]
    f = rows(conn, days[-1], "g:품목0")
    assert set(f) == {"naive", "mean7", "ridge"} and f["ridge"]["version"] == days[-1]
    assert kinds(conn) == ["retrain", "start"]


def test_old_feature_set_is_not_used_and_is_retrained(conn):
    days = mean_reverting(conn)
    h = load_history(conn, shift_day(days[-1], -200), shift_day(days[-1], 1))
    forecast.retrain(conn, h, days[-1], at(days[-1], 12))
    p = json.loads(conn.execute("SELECT params FROM models WHERE model = 'ridge'").fetchone()[0])
    old = p | {"features": p["features"][:3], "w": p["w"][:3]}
    conn.execute("UPDATE models SET params = ? WHERE model = 'ridge'", (json.dumps(old),))
    assert not forecast.usable(old)
    assert "재학습" in forecast.run(conn, at(days[-1], 13))
    assert forecast.usable(forecast.active_params(conn, "ridge")[1]) and "ridge" in rows(conn, days[-1], "g:품목0")


def test_new_features_after_forecast_keep_the_made_forecast(conn):
    days = mean_reverting(conn)
    forecast.run(conn, at(days[-1], 13))
    before = dict(rows(conn, days[-1], "g:품목0")["ridge"])
    p = json.loads(conn.execute("SELECT params FROM models WHERE model = 'ridge'").fetchone()[0])
    conn.execute("UPDATE models SET params = ? WHERE model = 'ridge'", (json.dumps(p | {"features": ["r1"]}),))
    assert "재학습" in forecast.run(conn, at(days[-1], 14))
    assert dict(rows(conn, days[-1], "g:품목0")["ridge"]) == before
    assert forecast.active_params(conn, "ridge")[0] == days[-1] + "-2"
    assert "재학습" not in forecast.run(conn, at(days[-1], 15))


def test_gate_rejects_worse_than_baseline(conn, monkeypatch):
    days = mean_reverting(conn)
    monkeypatch.setattr(forecast, "GATE_VS_NAIVE", 0.1)
    forecast.run(conn, at(days[-1], 13))
    m = conn.execute("SELECT * FROM models WHERE model = 'ridge'").fetchone()
    assert m["status"] == "rejected" and m["note"].startswith("기준선보다 나쁨")
    assert "ridge" not in rows(conn, days[-1], "g:품목0")
    assert "쓸 수 있는 학습 모델 없음" in conn.execute("SELECT detail FROM model_events WHERE kind = 'reject'").fetchone()[0]


def test_gate_keeps_previous_version_when_new_one_is_worse(conn, monkeypatch):
    days = mean_reverting(conn)
    h = load_history(conn, shift_day(days[-1], -200), shift_day(days[-1], 1))
    assert forecast.retrain(conn, h, days[-2], at(days[-2], 13)) == "재학습"
    monkeypatch.setattr(forecast, "GATE_VS_PREV", 0.5)
    assert forecast.retrain(conn, h, days[-1], at(days[-1], 13)) == "관문 탈락"
    st = {r["version"]: r["status"] for r in conn.execute("SELECT version, status FROM models WHERE model = 'ridge'")}
    assert st == {days[-2]: "active", days[-1]: "rejected"}
    assert forecast.active_params(conn, "ridge")[0] == days[-2]
    assert "지난 버전 " + days[-2] + " 계속 씀" in conn.execute(
        "SELECT detail FROM model_events WHERE kind = 'reject'").fetchone()[0]


def scored(conn, plan, items=20):
    """plan: 채점일마다 {모델: 오차}. 실제 값 100에 예측을 그만큼 어긋나게 넣는다."""
    tds = trading_days("2026-12-16", len(plan))
    for d, errs in zip(tds, plan):
        b = shift_day(d, -1)
        for k in range(items):
            for m, e in errs.items():
                sign = 1 if k % 2 else -1
                conn.execute(
                    "INSERT INTO forecasts (base_date, item_key, model, label, basis, champion, base_price, pred, lo, hi, made_at, "
                    "target_date, actual, actual_src, final) VALUES (?, ?, ?, '', 'kg', ?, 100, ?, 90, 110, 0, ?, 100, 'settle', 1)",
                    (b, f"g:{k}", m, 1 if m == "naive" else 0, 100 * (1 + sign * e), d))
    conn.commit()


def test_promotes_challenger_only_with_steady_evidence(conn):
    db.set_meta(conn, forecast.META_CHAMP, json.dumps({"model": "naive", "since": 0}))
    scored(conn, [{"naive": 0.10, "ridge": 0.06 + 0.002 * (i % 3), "mean7": 0.11} for i in range(12)])
    now = at("2026-12-16", 13)
    assert review_champion(conn, now) == "ridge"
    assert forecast.champion(conn) == {"model": "ridge", "since": now}
    detail = conn.execute("SELECT detail FROM model_events WHERE kind = 'promote'").fetchone()[0]
    assert "어제 값 그대로 → 학습 모델" in detail and "240쌍" in detail
    assert review_champion(conn, now + 3600) is None  # 바꾼 뒤 3일은 그대로


def test_no_promotion_when_better_only_on_a_few_days(conn):
    db.set_meta(conn, forecast.META_CHAMP, json.dumps({"model": "naive", "since": 0}))
    plan = [{"naive": 0.40, "ridge": 0.10}] * 2 + [{"naive": 0.05, "ridge": 0.07}] * 10
    scored(conn, plan)
    rs = forecast.scored_rows(conn, "2000-01-01")
    n, er, en, t = compare(rs, "ridge", "naive")
    assert n == 240 and er < en * forecast.PROMOTE_MARGIN and t < forecast.PROMOTE_T  # 평균은 낫지만 이틀 덕분
    assert review_champion(conn, at("2026-12-16", 13)) is None


def test_no_promotion_with_too_few_days(conn):
    db.set_meta(conn, forecast.META_CHAMP, json.dumps({"model": "naive", "since": 0}))
    scored(conn, [{"naive": 0.10, "ridge": 0.05}] * 5, items=60)
    assert review_champion(conn, at("2026-12-16", 13)) is None


def test_psi_and_alarm_lifecycle(conn):
    rnd = random.Random(5)
    ref = [rnd.gauss(0, 0.05) for _ in range(500)]
    assert psi(ref, [rnd.gauss(0, 0.05) for _ in range(200)]) < 0.1
    assert psi(ref, [rnd.gauss(0, 0.15) for _ in range(200)]) > forecast.ALARM_PSI

    forecast.set_alarms(conn, {"volume": ("적음", 0.3)}, 100)
    forecast.set_alarms(conn, {"volume": ("더 적음", 0.2)}, 200)
    a = conn.execute("SELECT * FROM alarms").fetchall()
    assert len(a) == 1 and a[0]["message"] == "더 적음" and a[0]["first_at"] == 100 and a[0]["last_at"] == 200
    forecast.set_alarms(conn, {}, 300)
    assert conn.execute("SELECT resolved_at FROM alarms").fetchone()[0] == 300
    forecast.set_alarms(conn, {"volume": ("또", 0.3)}, 400)
    assert conn.execute("SELECT COUNT(*) FROM alarms WHERE resolved_at IS NULL").fetchone()[0] == 1


def test_volume_and_stale_alarms(conn):
    days = trading_days("2026-12-16", 10)
    for d in days:
        put(conn, d, CABBAGE, 1000, n=100 if d != days[-1] else 30)
    h = load_history(conn, "2026-01-01", "2026-12-31")
    found = forecast.check_alarms(conn, h, days[-1], "2026-12-16")
    assert set(found) == {"volume"} and found["volume"][1] == pytest.approx(0.3)
    found = forecast.check_alarms(conn, h, days[-1], "2026-12-21")
    assert "stale" in found and "5일째" in found["stale"][0]


def test_purge_old_forecasts(conn, settings, clock):
    from auctionradar.collect import Collector

    old = shift_day("2026-12-16", -(settings.settle_retain_days + 1))
    for b in (old, "2026-12-15"):
        conn.execute("INSERT INTO forecasts (base_date, item_key, model, label, basis, base_price, pred, made_at) "
                     "VALUES (?, 'w:배추', 'naive', '배추', 'kg', 1, 1, 0)", (b,))
    conn.commit()
    out = Collector(conn, None, settings, clock).purge()
    assert out["forecasts"] == 1 and conn.execute("SELECT COUNT(*) FROM forecasts").fetchone()[0] == 1


def test_empty_db_snapshot_and_cli(tmp_path, capsys):
    path = str(tmp_path / "e.db")
    assert cli.main(["--db", path, "forecast"], now=lambda: at("2026-12-16", 13)) == 0
    assert "예측할 거래일 자료 없음" in capsys.readouterr().out
    snap = forecast.snapshot(db.connect(path), at("2026-12-16", 13))
    assert snap["base"] is None and snap["next"] == [] and snap["champion"]["model"] == "naive"
    assert [m["m28"]["n"] for m in snap["models"]] == [0, 0, 0]


# ---- 덜 모인 날 ----------------------------------------------------------------
def weekdays(conn, last, price=500):
    d = "2026-12-01"
    while d <= last:
        if date.fromisoformat(d).weekday() < 5:
            put(conn, d, CABBAGE, price, src="settle", n=30000)
            put(conn, d, CABBAGE, price, n=90000)
        d = shift_day(d, 1)


def test_no_forecast_from_partial_base(conn):
    weekdays(conn, "2026-12-15")
    put(conn, "2026-12-16", CABBAGE, 900, n=5000)
    out = forecast.run(conn, at("2026-12-16", 13))
    assert "기준일 2026-12-16 자료가 덜 모여 기다림" in out and not rows(conn)
    put(conn, "2026-12-16", CABBAGE, 510, n=88000)  # 다 모이면 낸다
    assert "기준일 2026-12-16 새 예측" in forecast.run(conn, at("2026-12-16", 14))


def test_score_waits_for_partial_target_instead_of_skipping_it(conn):
    weekdays(conn, "2026-12-14")
    forecast.run(conn, at("2026-12-14", 13))
    put(conn, "2026-12-15", CABBAGE, 900, n=5000)
    put(conn, "2026-12-16", CABBAGE, 600, n=90000)
    forecast.run(conn, at("2026-12-16", 13))
    assert rows(conn, "2026-12-14")["naive"]["actual"] is None  # 16일을 다음 거래일로 잘못 쓰지 않는다
    put(conn, "2026-12-15", CABBAGE, 550, src="settle", n=29000)
    forecast.run(conn, at("2026-12-17", 9))
    r = rows(conn, "2026-12-14")["naive"]
    assert (r["target_date"], r["actual"], r["final"]) == ("2026-12-15", 550, 1)


def test_partial_target_is_closed_unscored_after_waiting(conn):
    weekdays(conn, "2026-12-14")
    forecast.run(conn, at("2026-12-14", 13))
    put(conn, "2026-12-15", CABBAGE, 900, n=5000)
    forecast.run(conn, at("2026-12-22", 13))
    assert rows(conn, "2026-12-14")["naive"]["final"] == 0
    forecast.run(conn, at("2026-12-26", 13))
    r = rows(conn, "2026-12-14")["naive"]
    assert r["final"] == 1 and r["actual"] is None


def test_old_scores_from_partial_base_are_voided_once(conn):
    weekdays(conn, "2026-12-14")
    put(conn, "2026-12-15", CABBAGE, 900, n=5000)
    put(conn, "2026-12-16", CABBAGE, 500, n=90000)
    conn.execute("INSERT INTO forecasts (base_date, item_key, model, label, basis, champion, base_price, pred, lo, hi, made_at, target_date, "
                 "actual, actual_src, final) VALUES ('2026-12-15', 'w:배추', 'naive', '배추', 'kg', 1, 900, 900, 800, 1000, 0, "
                 "'2026-12-16', 500, 'rt', 0)")
    put(conn, "2026-12-15", CABBAGE, 505, src="settle", n=30000)  # 뒤에 정산이 다 차도, 예측은 6% 값으로 낸 것이다
    forecast.run(conn, at("2026-12-16", 13))
    r = rows(conn, "2026-12-15")["naive"]
    assert r["final"] == 1 and r["actual"] is None and r["pred"] == 900  # 기록은 남는다
    assert kinds(conn).count("void") == 1
    assert next(m for m in forecast.snapshot(conn, at("2026-12-16", 13))["models"] if m["model"] == "naive")["m28"]["n"] == 0
    forecast.run(conn, at("2026-12-16", 14))
    assert kinds(conn).count("void") == 1
