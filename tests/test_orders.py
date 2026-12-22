"""5단계 발주(가상 식당 체인): 판매·재고·제안 수량·가격 신호·사람의 결정·마감·감사 로그·승인 서버.

체인·매장·메뉴·레시피·판매·재고는 모두 지어낸 값이다(가상). 여기 경매가도 시험용으로 지어낸 값이다.
"""

from __future__ import annotations

import http.client
import json
import sqlite3
import threading
from datetime import datetime

import pytest

from auctionradar import chain, db, orders
from auctionradar.admin import AdminServer, parse_listen
from auctionradar.prices import WATCH
from auctionradar.timeutil import KST, shift_day

DAY = "2026-12-21"  # 월요일
S1 = chain.STORE_BY["s1"]


def at(day: str, hour: int, minute: int = 0) -> int:
    return int(datetime.fromisoformat(f"{day}T{hour:02d}:{minute:02d}").replace(tzinfo=KST).timestamp())


def prices(day: str = DAY, price: float | None = 2000.0, pred=None, lo=None, hi=None) -> dict:
    """chain.item_prices()와 같은 모양의 시험용 경매가(원/kg, 지어낸 값). 모든 품목이 같은 값."""
    def row(item):
        return {"item": item, "basis": "kg", "factor": 1.0, "day": day if price is not None else None, "price": price,
                "usual": price, "pred": pred, "lo": lo, "hi": hi, "src": "rt", "series": [], "note": None}
    return {"champion": "ridge", "champion_label": "학습 모델", "forecast_base": day, "closed": day,
            "items": {i: row(i) for i in chain.USED}}


@pytest.fixture
def started(conn):
    assert orders.ensure_started(conn, at(DAY, 9))
    return conn


def proposals(conn, day=DAY):
    return {r["store"]: r for r in conn.execute("SELECT * FROM proposals WHERE order_day = ? ORDER BY id", (day,))}


# ---- 가상 체인 정의와 판매 ------------------------------------------------------------
def test_chain_is_fictional_and_recipes_use_watched_items():
    assert "가상" in chain.CHAIN_NAME
    assert all(s.name.startswith("가상 ") for s in chain.STORES)
    labels = [label for label, _, _ in WATCH]
    for m in chain.MENUS:
        assert m.recipe and all(g > 0 for g in m.recipe.values())
        assert set(m.recipe) <= set(chain.ITEMS) <= set(labels)
        assert 0 < m.other < m.price
    assert list(chain.USED) == [x for x in labels if x in chain.USED]  # 시세 화면과 같은 순서
    assert all(it.shelf >= 3 and it.pack > 0 for it in chain.ITEMS.values())


def test_sales_are_deterministic_and_vary():
    m = chain.MENU_BY["kimchi"]
    days = [shift_day(DAY, -k) for k in range(56)]
    a = [chain.servings(S1, m, d) for d in days]
    assert a == [chain.servings(S1, m, d) for d in days]  # 같은 날이면 늘 같은 값
    assert min(a) >= 0 and len(set(a)) > 10
    weekdays = [n for d, n in zip(days, a) if datetime.fromisoformat(d).weekday() < 4]
    mean = sum(weekdays) / len(weekdays)
    assert abs(mean / S1.base["kimchi"] - 1) < 0.15
    sunday = [n for d, n in zip(days, a) if datetime.fromisoformat(d).weekday() == 6]
    assert sum(sunday) / len(sunday) < mean * 0.5  # 오피스 상권은 일요일이 한산하다
    use = chain.usage({"kimchi": 10, "bibim": 2})
    assert use["배추"] == pytest.approx(1.5) and use["무"] == pytest.approx(0.3 + 0.05)


def test_unit_conversion_is_explicit():
    assert chain.kg_factor("배추", "kg") == 1.0
    assert chain.kg_factor("배추", "포기") == 2.5 and chain.kg_factor("대파", "단") == 1.0
    assert chain.kg_factor("배추", "상자") is None  # 가정이 없는 단위는 원가에서 뺀다


def test_menu_cost_math():
    pr = prices(price=1000.0, pred=1100.0, lo=1050.0, hi=1150.0)
    pr["items"]["배추"]["usual"] = 600.0
    out = {m["id"]: m for m in chain.menu_costs(pr)["menus"]}
    k = chain.MENU_BY["kimchi"]
    grams = sum(k.recipe.values())
    now = k.other + grams / 1000 * 1000 * chain.MARKUP
    usual = now - 150 / 1000 * 400 * chain.MARKUP
    nxt = k.other + grams / 1000 * 1100 * chain.MARKUP
    km = out["kimchi"]
    assert km["now"] == round(now) and km["usual"] == round(usual) and km["next"] == round(nxt)
    assert km["ratio_now"] == round(now / k.price, 4) and km["ratio_next"] == round(nxt / k.price, 4)
    assert km["drivers"][0]["item"] == "배추" and km["drivers"][0]["delta"] == pytest.approx(84.0)
    assert km["alert"] is ((now - usual) / k.price >= chain.COST_ALERT)
    assert out["bibim"]["alert"] is False  # 배추가 없는 메뉴는 그대로

    pr["items"]["배추"].update(price=None, usual=None, pred=None)
    km = {m["id"]: m for m in chain.menu_costs(pr)["menus"]}["kimchi"]
    assert km["missing"] == ["배추"] and km["known"] == len(k.recipe) - 1


# ---- 재고: 먼저 받은(기한이 먼저 끝나는) 것부터 쓰고, 기한이 끝난 남은 것은 버린다 ------------------
def test_fifo_waste_and_shortage(started):
    conn = started
    conn.execute("DELETE FROM stock_lots")
    old = shift_day(DAY, -6)
    conn.executemany(
        "INSERT INTO stock_lots (store, item, received, expires, qty, unit_price, order_id) VALUES (?, ?, ?, ?, ?, ?, NULL)",
        [("s1", "배추", old, DAY, 5.0, 2000.0), ("s1", "배추", shift_day(DAY, -1), shift_day(DAY, 5), 10.0, 2100.0),
         ("s1", "무", shift_day(DAY, -1), shift_day(DAY, 8), 0.1, 900.0)])
    conn.executemany("INSERT INTO chain_sales (day, store, menu, servings) VALUES (?, 's1', ?, ?)",
                     [(DAY, m.id, 20 if m.id == "kimchi" else 0) for m in chain.MENUS])
    conn.commit()
    with orders.tx(conn):
        orders.close_day(conn, DAY)
    row = conn.execute("SELECT * FROM stock_days WHERE day = ? AND store = 's1' AND item = '배추'", (DAY,)).fetchone()
    # 20그릇 × 150g = 3kg을 기한이 오늘인 묶음에서 먼저 쓰고, 남은 2kg은 버린다
    assert (row["open"], row["used"], row["short"], row["waste"], row["close"]) == (15.0, 3.0, 0.0, 2.0, 10.0)
    assert row["waste_won"] == 4000
    left = conn.execute("SELECT qty FROM stock_lots WHERE store = 's1' AND item = '배추'").fetchall()
    assert [r[0] for r in left] == [10.0]
    mu = conn.execute("SELECT * FROM stock_days WHERE day = ? AND store = 's1' AND item = '무'", (DAY,)).fetchone()
    assert mu["used"] == pytest.approx(0.1) and mu["short"] == pytest.approx(20 * 0.03 - 0.1)  # 모자람


# ---- 제안 수량과 가격 신호 ----------------------------------------------------------------
def test_plan_quantity_math(started):
    conn = started
    with orders.tx(conn):
        orders.receive(conn, DAY)
        conn.execute("UPDATE stock_lots SET qty = qty * 0.3")  # 처음 재고(2.5일치)를 줄여 주문이 나오게
    lines = {ln["item"]: ln for ln in orders.plan(conn, S1, DAY, prices(pred=2000, lo=1980, hi=2020))}
    assert list(lines) == list(chain.USED)
    need = chain.usage(orders.forecast_servings(conn, S1, shift_day(DAY, 1)))
    for item, ln in lines.items():
        pack = chain.ITEMS[item].pack
        gap = ln["need"] + ln["safety"] + ln["extra"] - ln["projected"]
        assert ln["signal"] == "flat" and ln["extra"] == 0
        assert ln["need"] == pytest.approx(need[item], abs=0.01) and ln["safety"] > 0
        assert ln["suggested"] >= gap - 0.02 and ln["suggested"] < max(gap, 0) + pack + 0.02  # 포장 단위로 올림
        assert abs(ln["suggested"] / pack - round(ln["suggested"] / pack)) < 1e-6
        assert ln["unit_price"] == pytest.approx(2000 * chain.MARKUP)
    assert any(ln["suggested"] > 0 for ln in lines.values())


def test_buys_ahead_only_when_the_whole_interval_is_up(started):
    conn = started
    with orders.tx(conn):
        orders.receive(conn, DAY)
    flat = {ln["item"]: ln for ln in orders.plan(conn, S1, DAY, prices(pred=2000, lo=1980, hi=2020))}
    up = {ln["item"]: ln for ln in orders.plan(conn, S1, DAY, prices(pred=2200, lo=2100, hi=2300))}
    wide = {ln["item"]: ln for ln in orders.plan(conn, S1, DAY, prices(pred=2200, lo=1900, hi=2500))}
    down = {ln["item"]: ln for ln in orders.plan(conn, S1, DAY, prices(pred=1800, lo=1700, hi=1900))}
    for item in chain.USED:
        assert up[item]["signal"] == "up" and up[item]["extra"] > 0 and "앞당겨" in up[item]["reason"]
        assert up[item]["suggested"] >= flat[item]["suggested"]
        assert wide[item]["signal"] == "flat" and wide[item]["extra"] == 0  # 구간이 넓으면(불확실) 그대로
        assert down[item]["signal"] == "down"
        assert down[item]["safety"] == pytest.approx(flat[item]["safety"] * 0.5, abs=0.01)
    # 보관 기한 3일인 상추는 하루치만, 7일인 배추는 이틀치를 앞당긴다
    d2 = chain.usage(orders.forecast_servings(conn, S1, shift_day(DAY, 2)))
    d3 = chain.usage(orders.forecast_servings(conn, S1, shift_day(DAY, 3)))
    assert up["상추"]["extra"] == pytest.approx(d2["상추"], abs=0.01)
    assert up["배추"]["extra"] == pytest.approx(d2["배추"] + d3["배추"], abs=0.01)


def test_no_signal_without_fresh_price_or_forecast(started):
    conn = started
    stale = orders.plan(conn, S1, DAY, prices(day=shift_day(DAY, -5), pred=2200, lo=2100, hi=2300))
    assert {ln["signal"] for ln in stale} == {"stale"} and all(ln["extra"] == 0 for ln in stale)
    none = orders.plan(conn, S1, DAY, prices(price=None))
    assert {ln["signal"] for ln in none} == {"none"} and all(ln["unit_price"] is None for ln in none)
    assert all("금액 모름" in ln["reason"] for ln in none)


# ---- 제안·결정·마감 --------------------------------------------------------------------
def test_proposals_only_in_the_window_and_once_per_store(started):
    conn = started
    orders.run(conn, at(DAY, 12, 50))
    assert not proposals(conn)
    orders.run(conn, at(DAY, 13, 5))
    ps = proposals(conn)
    assert sorted(ps) == ["s1", "s2", "s3"]
    for p in ps.values():
        assert p["status"] == "pending" and p["revision"] == 1 and p["deliver_day"] == shift_day(DAY, 1)
        assert p["deadline_at"] == at(DAY, 18)
        some = started.execute("SELECT COUNT(*) FROM proposal_lines WHERE proposal_id = ? AND suggested > 0",
                               (p["id"],)).fetchone()[0]
        assert p["total"] is None if some else p["total"] == 0  # 경매가가 없으면 금액은 모름
    orders.run(conn, at(DAY, 14))
    assert conn.execute("SELECT COUNT(*) FROM proposals").fetchone()[0] == 3
    # 경매가는 있는데 오늘 기준 예측이 아직이면 15시까지 기다린다
    assert not orders._ready(conn, at(DAY, 13, 30), prices(day=DAY) | {"forecast_base": shift_day(DAY, -1)})
    assert orders._ready(conn, at(DAY, 15), prices(day=DAY) | {"forecast_base": shift_day(DAY, -1)})


def test_people_decide_and_only_approved_proposals_become_orders(started):
    conn = started
    orders.run(conn, at(DAY, 13, 5))
    ps = proposals(conn)
    p1, p2, p3 = (ps[s]["id"] for s in ("s1", "s2", "s3"))
    t = at(DAY, 14)

    res = orders.decide(conn, p1, "approve", "boss", t, revision=1)
    assert res["status"] == "approved"
    sug = {r["item"]: r["suggested"] for r in conn.execute("SELECT * FROM proposal_lines WHERE proposal_id = ?", (p1,))}
    got = {r["item"]: r["qty"] for r in conn.execute("SELECT * FROM order_lines WHERE order_id = ?", (res["order"],))}
    assert got == {i: q for i, q in sug.items() if q > 0}
    with pytest.raises(orders.DecisionError, match="이미"):
        orders.decide(conn, p1, "approve", "boss", t)

    with pytest.raises(orders.DecisionError, match="이유"):
        orders.decide(conn, p2, "approve", "boss", t, revision=1, changes={"배추": 30})
    with pytest.raises(orders.DecisionError, match="사이여야"):
        orders.decide(conn, p2, "approve", "boss", t, revision=1, changes={"배추": 10_000}, note="너무 많이")
    with pytest.raises(orders.DecisionError, match="없는 품목"):
        orders.decide(conn, p2, "approve", "boss", t, revision=1, changes={"트러플": 1}, note="없는 품목")
    with pytest.raises(orders.DecisionError, match="바뀌었습니다"):
        orders.decide(conn, p2, "approve", "boss", t, revision=7)
    res = orders.decide(conn, p2, "approve", "boss", t, revision=1, changes={"배추": 30}, note="주말 단체 예약(가상)")
    assert res["status"] == "edited"
    assert conn.execute("SELECT qty FROM order_lines WHERE order_id = ? AND item = '배추'", (res["order"],)).fetchone()[0] == 30
    p = conn.execute("SELECT * FROM proposals WHERE id = ?", (p2,)).fetchone()
    assert p["decided_by"] == "boss" and p["note"] == "주말 단체 예약(가상)" and p["revision"] == 2

    for bad in ("시스템", orders.STORE_SIM, "<script>", ""):
        with pytest.raises(orders.DecisionError, match="이름"):
            orders.decide(conn, p3, "approve", bad, t)
    with pytest.raises(orders.DecisionError, match="반려 사유"):
        orders.decide(conn, p3, "reject", "boss", t, note=" ")
    assert orders.decide(conn, p3, "reject", "boss", t, note="재고 실사 먼저\x00")["status"] == "rejected"
    assert conn.execute("SELECT note FROM proposals WHERE id = ?", (p3,)).fetchone()[0] == "재고 실사 먼저"
    src = [r[0] for r in conn.execute("SELECT source FROM orders WHERE proposal_id IS NOT NULL ORDER BY id")]
    assert src == ["proposal", "proposal"]  # 반려된 제안은 주문이 되지 않는다

    acts = [(r["actor"], r["action"]) for r in conn.execute("SELECT * FROM audit_log ORDER BY id")]
    assert acts[0] == (orders.SYSTEM, "start") and acts[-3:] == [("boss", "approve"), ("boss", "edit"), ("boss", "reject")]
    edit = json.loads(conn.execute("SELECT detail FROM audit_log WHERE action = 'edit'").fetchone()[0])
    assert edit["changes"] == [{"item": "배추", "from": sug_of(conn, p2, "배추"), "to": 30.0}]


def sug_of(conn, pid, item):
    return conn.execute("SELECT suggested FROM proposal_lines WHERE proposal_id = ? AND item = ?", (pid, item)).fetchone()[0]


def test_deadline_expires_and_store_falls_back_to_the_old_way(started):
    conn = started
    orders.run(conn, at(DAY, 13, 5))
    ps = proposals(conn)
    orders.decide(conn, ps["s1"]["id"], "approve", "boss", at(DAY, 14))
    orders.decide(conn, ps["s2"]["id"], "reject", "boss", at(DAY, 14), note="가상 반려")
    with pytest.raises(orders.DecisionError, match="마감"):
        orders.decide(conn, ps["s3"]["id"], "approve", "boss", at(DAY, 18))
    orders.run(conn, at(DAY, 18, 5))
    after = proposals(conn)
    assert after["s3"]["status"] == "expired"
    assert after["s1"]["fallback"] is None and after["s2"]["fallback"] and after["s3"]["fallback"]
    by = {r["store"]: r["source"] for r in conn.execute("SELECT store, source FROM orders WHERE order_day = ?", (DAY,))}
    assert by == {"s1": "proposal", "s2": "legacy", "s3": "legacy"}
    legacy = conn.execute("SELECT actor FROM audit_log WHERE action = 'legacy'").fetchall()
    assert [r[0] for r in legacy] == [orders.STORE_SIM, orders.STORE_SIM]
    orders.run(conn, at(DAY, 18, 30))  # 다시 돌아도 두 번 주문하지 않는다
    assert conn.execute("SELECT COUNT(*) FROM orders WHERE order_day = ?", (DAY,)).fetchone()[0] == 3
    # 다음 날 아침: 승인·예전 방식 주문이 재고로 들어오고 지난날 장부가 닫힌다
    orders.run(conn, at(shift_day(DAY, 1), 9))
    assert conn.execute("SELECT COUNT(*) FROM orders WHERE order_day = ? AND received = 1", (DAY,)).fetchone()[0] == 3
    assert conn.execute("SELECT COUNT(*) FROM stock_days WHERE day = ?", (DAY,)).fetchone()[0] == 3 * len(chain.USED)


def test_day_without_proposals_gets_legacy_orders(started):
    conn = started
    orders.run(conn, at(DAY, 19))  # 13~18시에 수집기가 멈춰 제안이 없던 날
    rows = conn.execute("SELECT store, source, proposal_id FROM orders WHERE order_day = ?", (DAY,)).fetchall()
    assert sorted((r[0], r[1], r[2]) for r in rows) == [("s1", "legacy", None), ("s2", "legacy", None), ("s3", "legacy", None)]
    assert not proposals(conn)


# ---- 감사 로그 -----------------------------------------------------------------------
def test_audit_log_is_append_only_and_tamper_evident(started):
    conn = started
    orders.run(conn, at(DAY, 13, 5))
    pid = proposals(conn)["s1"]["id"]
    orders.decide(conn, pid, "approve", "boss", at(DAY, 14))
    v = orders.verify(conn)
    assert v["ok"] and v["n"] == conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] >= 5
    first = conn.execute("SELECT * FROM audit_log ORDER BY id LIMIT 1").fetchone()
    assert first["prev"] == orders.ZERO_HASH
    with pytest.raises(sqlite3.DatabaseError, match="덧붙이기만"):
        conn.execute("UPDATE audit_log SET actor = 'x' WHERE id = 2")
    with pytest.raises(sqlite3.DatabaseError, match="덧붙이기만"):
        conn.execute("DELETE FROM audit_log WHERE id = 2")
    conn.rollback()
    # 트리거를 걷어 내고 몰래 고쳐도 해시 사슬이 그 자리를 짚는다
    conn.execute("DROP TRIGGER audit_no_update")
    conn.execute("UPDATE audit_log SET detail = '{}' WHERE id = 2")
    conn.commit()
    v = orders.verify(conn)
    assert not v["ok"] and v["broken_at"] == 2


def test_purge_keeps_the_audit_log(started, settings, clock):
    from auctionradar.collect import Collector
    conn = started
    orders.run(conn, at(DAY, 13, 5))
    n = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
    clock.t = at(shift_day(DAY, settings.settle_retain_days + 30), 9)
    out = Collector(conn, None, settings, clock).purge()
    assert out["chain"] > 0 and conn.execute("SELECT COUNT(*) FROM chain_sales").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == n and orders.verify(conn)["ok"]


def test_snapshot_is_labelled_fictional(started):
    conn = started
    orders.run(conn, at(DAY, 13, 5))
    s = orders.snapshot(conn, at(DAY, 13, 6))
    assert s["fictional"] is True and s["pending"] == 3 and len(s["current"]) == 3
    assert all(st["name"].startswith("가상") for st in s["chain"]["stores"])
    assert s["verify"]["ok"] and s["audit"][0]["action"] == "propose"
    json.dumps(s, ensure_ascii=False)


# ---- 승인 서버(Caddy 비밀번호 뒤) ----------------------------------------------------------
ORIGIN = "https://auction.example.org"


@pytest.fixture
def admin(started, settings):
    orders.run(started, at(DAY, 13, 5))
    srv = AdminServer("127.0.0.1:0", settings.db_path, ORIGIN, now=lambda: at(DAY, 14))
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def call(srv, method, path, body=None, user="boss", headers=None):
    c = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    h = {"Origin": ORIGIN, "Content-Type": "application/json", **(headers or {})}
    if user is not None:
        h["X-AR-User"] = user
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    c.request(method, path, body=data, headers={k: v for k, v in h.items() if v is not None})
    r = c.getresponse()
    out = r.status, json.loads(r.read() or b"{}")
    c.close()
    return out


def test_admin_only_listens_on_loopback():
    assert parse_listen("127.0.0.1:18417") == ("127.0.0.1", 18417)
    for bad in ("0.0.0.0:18417", "10.0.0.5:80", ":80x"):
        with pytest.raises(ValueError):
            parse_listen(bad)


def test_admin_reads_with_login_name(admin):
    assert call(admin, "GET", "/admin/api/orders", user=None)[0] == 401
    assert call(admin, "GET", "/admin/api/orders", user="<b>boss</b>")[0] == 401  # 이름 모양이 이상하면 받지 않는다
    code, d = call(admin, "GET", "/admin/api/orders")
    assert code == 200 and d["admin"] is True and d["me"] == "boss" and d["pending"] == 3
    assert call(admin, "GET", "/admin/api/secret")[0] == 404


def test_admin_write_guards_and_decision(admin, started):
    pid = proposals(started)["s1"]["id"]
    ok = {"id": pid, "action": "approve", "revision": 1, "note": ""}
    assert call(admin, "POST", "/admin/api/decide", ok, user=None)[0] == 401
    assert call(admin, "POST", "/admin/api/decide", ok, headers={"Origin": None})[0] == 403
    assert call(admin, "POST", "/admin/api/decide", ok, headers={"Origin": "https://evil.example"})[0] == 403
    assert call(admin, "POST", "/admin/api/decide", ok, headers={"Sec-Fetch-Site": "cross-site"})[0] == 403
    assert call(admin, "POST", "/admin/api/decide", ok, headers={"Content-Type": "text/plain"})[0] == 415
    assert call(admin, "POST", "/admin/api/decide", b"{" + b" " * 20000 + b"}")[0] == 413
    assert call(admin, "POST", "/admin/api/decide", b"{not json")[0] == 400
    assert call(admin, "POST", "/admin/api/decide", {**ok, "id": "1"})[0] == 400
    assert call(admin, "POST", "/admin/api/decide", {**ok, "changes": {"배추": True}})[0] == 400
    assert started.execute("SELECT status FROM proposals WHERE id = ?", (pid,)).fetchone()[0] == "pending"

    code, d = call(admin, "POST", "/admin/api/decide", ok, headers={"Sec-Fetch-Site": "same-origin"})
    assert code == 200 and d["ok"] and d["status"] == "approved"
    code, d = call(admin, "POST", "/admin/api/decide", ok)
    assert code == 409 and "이미" in d["error"]
    row = started.execute("SELECT actor, action FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    assert tuple(row) == ("boss", "approve")


def test_admin_refused_write_does_not_poison_a_reused_connection(admin, started):
    """Caddy는 승인 서버와의 연결을 다시 쓴다. 본문을 읽지 않고 거절한 요청 뒤에도 다음 요청이 멀쩡해야 한다."""
    pid = proposals(started)["s1"]["id"]
    body = json.dumps({"id": pid, "action": "approve", "revision": 1, "note": ""}).encode()
    c = http.client.HTTPConnection("127.0.0.1", admin.server_address[1], timeout=10)
    base = {"X-AR-User": "boss", "Content-Type": "application/json"}
    c.request("POST", "/admin/api/decide", body=body, headers={**base, "Origin": "https://evil.example"})
    r = c.getresponse()
    assert r.status == 403 and r.getheader("Connection") == "close"
    r.read()
    c.request("POST", "/admin/api/decide", body=body, headers={**base, "Origin": ORIGIN})
    r = c.getresponse()
    assert r.status == 200 and json.loads(r.read())["status"] == "approved"
    c.close()


# ---- 경매가 없는 품목이 섞였을 때 -------------------------------------------------------
def test_total_sums_known_items_and_names_the_rest():
    assert orders._total([("배추", 10, 500.0), ("새송이", 2, None), ("무", 0, None)]) == (5000, ["새송이"])
    assert orders._total([("새송이", 2, None)]) == (None, ["새송이"])
    assert orders._total([("무", 0, None)]) == (0, [])


def test_old_unknown_totals_are_filled_from_lines(started):
    conn = started
    orders.run(conn, at(DAY, 13, 5))
    pid = proposals(conn)["s1"]["id"]
    conn.execute("UPDATE proposal_lines SET suggested = 0, unit_price = NULL WHERE proposal_id = ?", (pid,))
    conn.execute("UPDATE proposal_lines SET suggested = 10, unit_price = 500 WHERE proposal_id = ? AND item = '배추'", (pid,))
    conn.execute("UPDATE proposal_lines SET suggested = 2 WHERE proposal_id = ? AND item = '새송이'", (pid,))
    conn.execute("UPDATE proposals SET total = NULL WHERE id = ?", (pid,))
    conn.commit()
    orders.run(conn, at(DAY, 13, 20))
    cur = {p["store"]: p for p in orders.snapshot(conn, at(DAY, 13, 20))["current"]}
    assert cur["s1"]["total"] == 5000 and cur["s1"]["unpriced"] == ["새송이"]


def test_cost_trend_skips_items_without_any_price():
    pr = prices(price=1000)
    for i, r in pr["items"].items():
        r["series"] = [["2026-12-15", 900.0], ["2026-12-16", 1000.0]]
    pr["items"]["새송이"].update(price=None, series=[])
    c = chain.menu_costs(pr)
    assert [d for d, _ in c["trend"]["doenjang"]] == ["2026-12-15", "2026-12-16"]
    m = next(x for x in c["menus"] if x["id"] == "doenjang")
    assert m["missing"] == ["새송이"] and c["trend"]["doenjang"][-1][1] == m["ratio_now"]  # 원가와 추이가 같은 기준
