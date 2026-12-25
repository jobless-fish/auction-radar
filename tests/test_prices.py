"""시세: 단위 환산·가중 평균·이상값, 지난 날 집계(바뀐 날만), 품목 묶기, 평소 대비·급등 판정, 화면 데이터."""

import math

import pytest

from auctionradar import db, prices
from auctionradar.prices import basis_of, classify, drop_outliers, item_key, rollup, snapshot
from auctionradar.timeutil import shift_day
from conftest import NOW, settle_row, trade

TODAY = "2026-12-16"


def rt(i, day=TODAY, m="배추", s="배추", price=9000, unit_qty="10", unit_nm="kg", qty="10", market="110001", mname="서울가락", minute=None):
    t = trade(i, day=day, market=market, price=price, minute=minute)
    t.update({"gds_mclsf_nm": m, "gds_sclsf_nm": s, "corp_gds_item_nm": s, "unit_qty": unit_qty, "unit_nm": unit_nm,
              "qty": qty, "whsl_mrkt_nm": mname})
    return t


def st(i, day, m="배추", s="배추", avg=9000, unit_qty="10", tot=900000):
    r = settle_row(i, day=day)
    r.update({"gds_mclsf_nm": m, "gds_sclsf_nm": s, "avgprc": str(avg), "unit_qty": unit_qty, "totprc": str(tot),
              "unit_tot_qty": str(tot / avg * float(unit_qty))})
    return r


def test_basis_of_units():
    assert basis_of("kg") == ("kg", 1.0) and basis_of(" KG ") == ("kg", 1.0)
    assert basis_of("g") == ("kg", 0.001) and basis_of("톤") == ("kg", 1000.0)
    assert basis_of("개") == ("개", 1.0) and basis_of("단") == ("단", 1.0)
    assert basis_of("") is None and basis_of(None) is None


def test_item_key_groups_watch_items_and_others():
    assert item_key("배추", "월동배추") == ("w:배추", "배추", True)
    assert item_key("파", "대파") == ("w:대파", "대파", True)
    assert item_key("파", "쪽파") == ("g:파", "파", False)  # 대파가 아니면 관심 품목이 아니다
    assert item_key("대파", "") == ("w:대파", "대파", True)  # 품목 이름이 바로 대파로 오는 경우
    assert item_key("고추", "청양") == ("w:청양고추", "청양고추", True)
    assert item_key("고추", "꽈리") == ("g:고추", "고추", False)
    assert item_key("버섯", "새송이") == ("w:새송이", "새송이", True)
    assert item_key("새송이버섯", "새송이버섯(일반)") == ("w:새송이", "새송이", True)  # 실제 자료의 이름
    assert item_key("풋고추", "청양") == ("w:청양고추", "청양고추", True)
    assert item_key("풋고추", "오이맛고추") == ("g:풋고추", "풋고추", False)
    assert item_key("사과", "부사") == ("g:사과", "사과", False)
    assert item_key("", "") is None


def test_weighted_per_kg_and_outliers(conn):
    # 10kg 포장 9,000원 × 10개, 5kg 포장 6,000원 × 2개, 500g 포장 600원 × 4개(→ kg로 환산), 개 단위는 따로
    db.insert_trades(conn, [
        rt(1, price=9000), rt(2, price=6000, unit_qty="5", qty="2"), rt(3, price=600, unit_qty="500", unit_nm="g", qty="4"),
        rt(4, price=500, unit_qty="1", unit_nm="개", qty="3"),
    ], NOW, "initial")
    rollup(conn, NOW)
    rows = {r["basis"]: r for r in conn.execute("SELECT * FROM daily_items WHERE src='rt'")}
    kg = rows["kg"]
    assert kg["n"] == 3 and kg["amount"] == 9000 * 10 + 6000 * 2 + 600 * 4
    assert kg["base"] == pytest.approx(100 + 10 + 2)
    assert kg["amount"] / kg["base"] == pytest.approx(104400 / 112)  # 물량 가중 원/kg
    assert rows["개"]["amount"] / rows["개"]["base"] == 500

    pts = [prices.Point("", "배추", "", "kg", u, u, 1) for u in (900, 950, 1000, 980, 920, 99000, 9)]
    kept, dropped = drop_outliers(pts)
    assert dropped == 2 and sorted(p.unit for p in kept) == [900, 920, 950, 980, 1000]
    few, d0 = drop_outliers(pts[:3] + pts[5:6])  # 5행 미만이면 건드리지 않는다
    assert d0 == 0 and len(few) == 4


def test_settle_rows_use_total_over_average_as_packages(conn):
    # 평균가 9,000원(10kg 포장) · 총가격 900,000원 → 포장 100개 = 1,000kg, 원/kg 900
    db.insert_settlements(conn, [st(0, "2026-12-15"), st(1, "2026-12-15", avg=12000, tot=600000)], NOW)
    rollup(conn, NOW)
    r = conn.execute("SELECT * FROM daily_items WHERE src='settle'").fetchone()
    assert r["n"] == 2 and r["base"] == pytest.approx(1000 + 500)
    assert r["amount"] / r["base"] == pytest.approx((900000 + 600000) / 1500)


def test_settle_trusts_total_weight_over_pack_weight(conn):
    """포장 무게가 잘못 적혀도(1kg을 20kg으로) 총가격 ÷ 총물량으로 낸다. 총물량이 없으면 포장으로 센다."""
    wrong = st(0, "2026-12-15", avg=8000, unit_qty="20", tot=800000) | {"unit_tot_qty": "100"}
    none = st(1, "2026-12-15", s="봄배추", avg=9000, tot=900000) | {"unit_tot_qty": ""}
    db.insert_settlements(conn, [wrong, none], NOW)
    rollup(conn, NOW)
    got = {r["sclsf_nm"]: (r["amount"] / r["base"], r["base"]) for r in conn.execute("SELECT * FROM daily_items WHERE src='settle'")}
    assert got["배추"] == pytest.approx((8000, 100)) and got["봄배추"] == pytest.approx((900, 1000))


def test_total_weight_is_kg_even_when_pack_is_in_grams(conn):
    db.insert_settlements(conn, [st(0, "2026-12-15", avg=10400, unit_qty="100", tot=104000) | {"unit_nm": "g", "unit_tot_qty": "1"}], NOW)
    rollup(conn, NOW)
    r = conn.execute("SELECT * FROM daily_items").fetchone()
    assert (r["basis"], r["amount"] / r["base"]) == ("kg", 104000)


def test_rows_sold_by_head_do_not_enter_kg_average(conn):
    head = rt(1, m="방어", s="부시리", price=200000, unit_qty="1") | {"pkg_nm": "미(마리)"}
    heavy = rt(2, m="방어", s="부시리", price=60000, unit_qty="3") | {"pkg_nm": "미(마리)"}  # 무게가 제대로 적힌 줄은 kg으로 센다
    db.insert_trades(conn, [head, heavy], NOW, "initial")
    rollup(conn, NOW)
    got = {r["basis"]: r["amount"] / r["base"] for r in conn.execute("SELECT * FROM daily_items")}
    assert got == {"마리": 200000, "kg": 20000}


def test_wet_seaweed_labelled_dry_goes_to_fresh(conn):
    dry = {"gds_lclsf_nm": "건제품"}
    db.insert_trades(conn, [rt(1, m="미역", s="미역", price=7000, unit_qty="4") | dry, rt(2, m="미역", s="미역", price=15000, unit_qty="1") | dry], NOW, "initial")
    rollup(conn, NOW)
    got = {r["lclsf_nm"]: r["amount"] / r["base"] for r in conn.execute("SELECT * FROM daily_items")}
    assert got == {"신선 해조류": 1750, "건제품": 15000}


def test_thin_days_are_checked_against_other_days(conn):
    days = [shift_day(TODAY, -k) for k in range(2, 8)]
    db.insert_trades(conn, [rt(i, day=d) for i, d in enumerate(days)], NOW, "initial")
    rollup(conn, NOW)
    db.insert_trades(conn, [rt(50, day="2026-12-15"), rt(51, day="2026-12-15", price=90000)], NOW, "initial")  # 하나는 평소의 10배
    rollup(conn, NOW)
    r = conn.execute("SELECT * FROM daily_items WHERE trd_date = '2026-12-15'").fetchone()
    assert (r["n"], r["amount"] / r["base"]) == (1, 900)


def test_new_reading_method_redoes_settle_days_in_parts(conn, monkeypatch):
    days = [shift_day(TODAY, -k) for k in range(1, 6)]
    for i, d in enumerate(days):
        db.insert_settlements(conn, [st(i, d)], NOW)
    rollup(conn, NOW)
    conn.execute("UPDATE daily_items SET amount = 1")
    assert rollup(conn, NOW) == "바뀐 날 없음"
    monkeypatch.setattr(prices, "ROLLUP_VERSION", "next")
    monkeypatch.setattr(prices, "REDO_MAX", 3)
    left = lambda: [r[0] for r in conn.execute("SELECT trd_date FROM daily_items WHERE amount = 1 ORDER BY trd_date DESC")]  # noqa: E731
    rollup(conn, NOW)
    assert left() == days[3:]  # 새 날부터
    rollup(conn, NOW)
    assert left() == [] and rollup(conn, NOW) == "바뀐 날 없음"


def test_rollup_redoes_only_changed_days_and_keeps_history(conn):
    db.insert_trades(conn, [rt(i, day="2026-12-14") for i in range(3)], NOW, "initial")
    db.insert_trades(conn, [rt(i, day="2026-12-15") for i in range(3)], NOW, "initial")
    assert rollup(conn, NOW).startswith("다시 모은 날 2개")
    assert rollup(conn, NOW) == "바뀐 날 없음"
    db.insert_trades(conn, [rt(9, day="2026-12-15", price=12000)], NOW, "incremental")
    assert rollup(conn, NOW).startswith("다시 모은 날 1개")
    assert conn.execute("SELECT n FROM daily_items WHERE trd_date='2026-12-15'").fetchone()[0] == 4
    # 원본이 보관 기간으로 지워져도 집계는 남는다
    conn.execute("DELETE FROM trades WHERE trd_date='2026-12-14'")
    conn.commit()
    assert rollup(conn, NOW) == "바뀐 날 없음"
    assert conn.execute("SELECT COUNT(*) FROM daily_items WHERE trd_date='2026-12-14'").fetchone()[0] == 1


def test_classify_levels():
    assert classify(10, 0.33, 0.03, True, True) == "spike_up"
    assert classify(10, 0.33, 0.20, True, True) == "up"  # 원래 크게 흔들리는 품목이면 급등이 아니다
    assert classify(10, 0.25, None, True, True) == "spike_up"  # 흔들림을 모르면 %만 본다
    assert classify(10, 0.08, 0.01, True, True) == "up"
    assert classify(10, 0.02, 0.01, True, True) == "flat"
    assert classify(10, -0.07, 0.01, True, True) == "down"
    assert classify(10, -0.30, 0.02, True, True) == "spike_down"
    assert classify(3, 0.5, 0.01, True, True) == "thin"
    assert classify(10, None, None, True, False) == "no_usual"
    assert classify(0, None, None, False, True) == "no_today"


def _history(conn, days, m="배추", s="배추", avgs=None, with_rt=True):
    avgs = avgs or [9000] * len(days)
    for k, (d, a) in enumerate(zip(days, avgs)):
        db.insert_settlements(conn, [st(k, d, m=m, s=s, avg=a)], NOW)
        if with_rt:
            db.insert_trades(conn, [rt(100 * k + i, day=d, m=m, s=s, price=a) for i in range(6)], NOW, "initial")


def test_snapshot_compares_today_with_usual_and_flags_spike(conn):
    past = [shift_day(TODAY, -i) for i in range(9, 0, -1)]  # 12-07 ~ 12-15
    _history(conn, past, avgs=[9000, 9100, 8900, 9050, 8950, 9000, 9100, 8950, 9050])
    _history(conn, past, m="양파", s="양파", avgs=[20000] * 9, with_rt=False)
    today = [rt(i, price=12000, minute=i * 7) for i in range(12)]  # 배추 1,200원/kg: 평소 900원의 +33%
    today += [rt(50 + i, m="양파", s="양파", price=20400, unit_qty="20", minute=i * 5, market="210001", mname="부산엄궁") for i in range(8)]
    today += [rt(80 + i, m="무", s="무", price=5000) for i in range(3)]  # 3건뿐 → 데이터 부족
    today += [rt(90 + i, m="사과", s="부사", price=30000) for i in range(7)]  # 관심 품목 밖
    db.insert_trades(conn, today, NOW, "initial")
    rollup(conn, NOW)
    d = snapshot(conn, NOW)

    assert d["day"]["date"] == TODAY and d["day"]["trades"] == len(today) and d["day"]["next"] is None
    items = {i["key"]: i for i in d["items"]}
    cab = items["w:배추"]
    assert cab["basis"] == "kg" and cab["today"]["price"] == 1200 and cab["today"]["n"] == 12
    assert cab["usual"]["price"] == 900 and cab["usual"]["days"] == 7 and cab["usual"]["to"] == "2026-12-15"
    assert cab["change"] == pytest.approx(1200 / 900 - 1, abs=1e-4) and cab["level"] == "spike_up"
    assert cab["series"][-1] == {"d": TODAY, "p": 1200, "src": "live", "n": 12}
    assert all(p["src"] == "settle" for p in cab["series"][:-1])  # 지난 날은 정산정보 우선
    assert cab["check"]["day"] == "2026-12-15" and cab["check"]["diff"] == pytest.approx(0, abs=1e-6)
    assert sum(b["n"] for b in cab["flow"]) == 12 and all(b["lo"] <= b["p"] <= b["hi"] for b in cab["flow"])
    assert all(b["t"] % prices.FLOW_BUCKET_S == 0 for b in cab["flow"])
    assert cab["markets"][0]["name"] == "서울가락" and cab["markets"][0]["share"] == 1.0

    onion = items["w:양파"]
    assert onion["usual"]["price"] == 2000 and onion["today"]["price"] == 1020 and onion["level"] == "spike_down"
    assert onion["check"] is None  # 지난 날 낙찰 원본이 없으니 대조할 날이 없다
    assert items["w:무"]["level"] == "no_usual"
    assert items["w:감자"]["level"] == "no_today" and items["w:감자"]["series"] == []
    assert items["g:사과"]["watch"] is False and items["g:사과"]["level"] == "no_usual"
    assert d["summary"]["spike_up"] == ["배추"] and d["summary"]["spike_down"] == ["양파"]
    assert d["summary"]["compared"] == 2 and d["summary"]["items"] == 4 and d["summary"]["history_days"] == 9


def test_every_traded_item_is_listed(conn):
    many = [f"나물{k:02d}" for k in range(40)]
    db.insert_trades(conn, [rt(k, m=m, s=m) for k, m in enumerate(many)] + [rt(90 + k, m="부추", s="부추") for k in range(3)], NOW, "initial")
    _history(conn, [shift_day(TODAY, -i) for i in range(8, 0, -1)], m="두릅", s="두릅", with_rt=False)  # 오늘은 없고 며칠 전에 거래됨
    _history(conn, [shift_day(TODAY, -40)], m="오래전", s="오래전", with_rt=False)
    rollup(conn, NOW)
    d = snapshot(conn, NOW)
    got = [i["label"] for i in d["items"] if not i["watch"]]
    assert got[0] == "부추" and got[-1] == "두릅" and set(many) <= set(got) and "오래전" not in got  # 거래 많은 순, 오늘 없는 것은 뒤
    assert d["summary"]["items"] == 41


def test_origin_names_are_grouped_by_town():
    same = ("전라남도 해남군 산이면", "전남 해남", "전남 해남군", " 전라남도  해남군 ")
    assert {prices.origin_of(x) for x in same} == {"전남 해남"}
    assert prices.origin_of("제주특별자치도 서귀포시") == "제주 서귀포" and prices.origin_of("강원특별자치도 평창군") == "강원 평창"
    assert prices.origin_of("대구광역시 군위군") == "대구 군위" and prices.origin_of("경기도") == "경기" and prices.origin_of("서울 중구") == "서울 중구"
    assert prices.origin_of("미국") == "미국" and prices.origin_of("상주시") == "상주시" and prices.origin_of("부산물 가공") == "부산물 가공"
    assert prices.origin_of("") == prices.origin_of(None) == prices.origin_of("-") == prices.NO_ORIGIN


def test_origin_names_seen_in_real_data():
    big = "전남광주통합특별시"
    assert {prices.origin_of(x) for x in (f"{big} 영암군", f"{big} 영암군 신북면", f"{big} 영암군 신북면 명동리", "전남 영암군")} == {"전남 영암"}
    assert {prices.origin_of(x) for x in (f"{big} 광주 남구", f"{big} 남구", "광주광역시 남구")} == {"광주 남구"}
    assert prices.origin_of(f"{big} 서구 매월동") == "광주 서구" and prices.origin_of(big) == "전남·광주"
    assert prices.origin_of("제주 남제주군") == "제주 서귀포" and prices.origin_of("제주 제주시") == prices.origin_of("제주 북제주군") == "제주 제주시"
    assert prices.origin_of("대구 대구") == "대구" and prices.origin_of("제주") == "제주"


def test_origins_are_weighted_and_the_rest_is_folded(conn):
    rows = [rt(0, price=10000), rt(1, price=20000, qty="30")] + [rt(10 + k, price=5000, qty="1") for k in range(13)]
    for r, name in zip(rows, ["전라남도 해남군", "전남 해남"] + [f"경북 가상{k:02d}군" for k in range(12)] + [""]):
        r["plor_nm"] = name
    db.insert_trades(conn, rows, NOW, "initial")
    o = next(i for i in snapshot(conn, NOW)["items"] if i["key"] == "w:배추")["origins"]
    assert o[0]["name"] == "전남 해남" and o[0]["n"] == 2 and o[0]["p"] == 1750  # 물량(10·30상자)으로 가중
    assert len(o) == prices.TOP_ORIGINS + 2 and o[-2]["name"] == "그 밖 3곳" and o[-2]["n"] == 3 and o[-1]["name"] == prices.NO_ORIGIN
    assert sum(x["n"] for x in o) == len(rows) and sum(x["share"] for x in o) == pytest.approx(1, abs=0.001)


def test_place_puts_unknown_groups_in_etc():
    assert prices.place("엽경채류") == ("veg", "잎채소") and prices.place("과실류") == ("fruit", "나무 과일")
    assert prices.place("산채류") == ("veg", "산나물") and prices.place("관엽식물류") == ("etc", "관엽식물류") and prices.place("") == ("etc", "분류 없음")


def test_seafood_is_split_by_state(conn):
    names = {"신선 해면어류": "생선", "활 내수면어류": "민물고기", "냉동 내수면기타": "민물고기", "활 해면패류": "조개·전복", "신선 해면연체류": "오징어·낙지",
             "신선 해면갑각류": "게·새우", "신선 해조류": "해조류", "신선 해면기타": "멍게·해삼", "건제품": "김·미역·건어물", "수산가공": "어묵·젓갈"}
    assert {k: prices.place(k) for k in names} == {k: ("fish", v) for k, v in names.items()}
    rows = [rt(i, m="오징어", s="오징어", price=p) for i, p in enumerate([5000, 20000, 9000, 3000, 4000])]
    for r, l in zip(rows, ["냉동 해면연체류", "건제품", "신선 해면연체류", "두류", "과실류"]):
        r["gds_lclsf_nm"] = l
    for r in rows[3:]:
        r["gds_mclsf_nm"] = "기타"
    db.insert_trades(conn, rows, NOW, "initial")
    got = {i["label"]: (i["field"], i["mid"], i["today"]["price"]) for i in snapshot(conn, NOW)["items"] if i["today"]}
    assert got == {"오징어(냉동)": ("fish", "오징어·낙지", 500), "오징어(건제품)": ("fish", "김·미역·건어물", 2000), "오징어(신선)": ("fish", "오징어·낙지", 900),
                   "기타 두류": ("etc", "곡물·콩", 300), "기타 과실류": ("fruit", "나무 과일", 400)}


def test_live_fish_are_split_by_kind_as_sashimi(conn):
    kinds = [("넙치", "넙치", "활 해면어류"), ("넙치", "넙치", "신선 해면어류"), ("아귀", "아귀", "활 해면어류"), ("장어", "뱀장어", "활 내수면어류"),
             ("전갱이", "방어", "활 해면어류"), ("방어", "부시리", "활 해면어류"), ("전갱이", "부시리", "활 해면어류"),
             ("방어", "방어(수입)", "활 해면어류"), ("돔", "기타", "활 해면어류"), ("우렁쉥이", "", "활 해면기타")]
    rows = [rt(i, m=m, s=s, price=20000) for i, (m, s, _) in enumerate(kinds)]
    for r, (*_, l) in zip(rows, kinds):
        r["gds_lclsf_nm"] = l
    db.insert_trades(conn, rows, NOW, "initial")
    got = {i["label"]: (i["mid"], i["today"]["n"]) for i in snapshot(conn, NOW)["items"] if i["today"]}
    assert got == {"넙치(활)": ("횟감", 1), "방어(활)": ("횟감", 1), "부시리(활)": ("횟감", 2), "방어(수입·활)": ("횟감", 1), "기타 돔(활)": ("횟감", 1),
                   "우렁쉥이(활)": ("횟감", 1), "넙치(신선)": ("생선", 1), "아귀(활)": ("생선", 1), "장어(활)": ("민물고기", 1)}


def test_thin_today_with_usual(conn):
    past = [shift_day(TODAY, -i) for i in range(5, 0, -1)]
    _history(conn, past, m="무", s="무", avgs=[5000] * 5)
    db.insert_trades(conn, [rt(i, m="무", s="무", price=5000) for i in range(3)], NOW, "initial")
    rollup(conn, NOW)
    radish = next(i for i in snapshot(conn, NOW)["items"] if i["key"] == "w:무")
    assert radish["usual"]["price"] == 500 and radish["change"] == 0 and radish["level"] == "thin"


def test_barely_started_next_day_shows_previous_day(conn):
    db.insert_trades(conn, [rt(i, day=TODAY) for i in range(40)], NOW, "initial")
    db.insert_trades(conn, [rt(i, day="2026-12-17") for i in range(2)], NOW, "initial")  # 다음 거래일 경매가 막 시작
    d = snapshot(conn, NOW)
    assert d["day"]["date"] == TODAY and d["day"]["next"] == {"date": "2026-12-17", "trades": 2}
    db.insert_trades(conn, [rt(100 + i, day="2026-12-17") for i in range(10)], NOW, "incremental")
    assert snapshot(conn, NOW)["day"]["date"] == "2026-12-17"


def test_sigma_from_day_to_day_changes():
    assert prices._sigma([100, 101, 99, 100]) is None  # 변화가 5개 미만
    flat = prices._sigma([100, 102, 100, 102, 100, 102, 100])
    assert flat == pytest.approx(1.4826 * abs(math.log(1.02)), rel=1e-6)


def test_purge_keeps_rollup_within_settle_retention(conn, settings, clock):
    from auctionradar.collect import Collector

    old = shift_day(TODAY, -(settings.settle_retain_days + 1))
    conn.execute("INSERT INTO daily_items VALUES (?, 'settle', '', '배추', '배추', 'kg', 1, 1, 1)", (old,))
    conn.execute("INSERT INTO daily_items VALUES (?, 'settle', '', '배추', '배추', 'kg', 1, 1, 1)", (shift_day(TODAY, -40),))
    conn.commit()
    out = Collector(conn, None, settings, clock).purge()
    assert out["daily_items"] == 1
    assert conn.execute("SELECT COUNT(*) FROM daily_items").fetchone()[0] == 1


# ---- 덜 모인 날 ----------------------------------------------------------------
def put(conn, day, src, price, n, m="배추", s="배추"):
    conn.execute("INSERT OR REPLACE INTO daily_items VALUES (?, ?, '채소류', ?, ?, 'kg', ?, ?, ?)", (day, src, m, s, price * n * 10.0, n * 10.0, n))


def uneven(conn):
    """평일 정산 3만 행. 14일은 절반만, 15일은 정산이 비고 낙찰 원본만, 11일은 낙찰 원본이 6%만(정산은 다 참)."""
    for d in ("2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"):
        put(conn, d, "settle", 500, 30000)
    put(conn, "2026-12-12", "settle", 520, 17000)  # 토요일은 원래 적다
    put(conn, "2026-12-11", "rt", 900, 6000)
    put(conn, "2026-12-14", "settle", 480, 15000)
    put(conn, "2026-12-14", "rt", 900, 6000)
    put(conn, "2026-12-15", "rt", 450, 100000)
    put(conn, "2026-12-16", "rt", 440, 98000)
    conn.commit()


def test_partial_days_pick_the_fuller_source(conn):
    uneven(conn)
    h = prices.load_history(conn, "2026-12-01", "2026-12-16")
    per = h.cells["w:배추"]["kg"]
    assert h.value("2026-12-11", per["2026-12-11"])[:2] == (500, "settle")
    assert h.value("2026-12-14", per["2026-12-14"])[:2] == (480, "settle")  # 둘 다 덜 모였으면 더 모인 쪽
    assert h.share("2026-12-14", "settle") == 0.5 and h.share("2026-12-14", "rt") < 0.1
    assert not h.full_day("2026-12-14") and h.usable("2026-12-14")
    assert h.full_day("2026-12-12")  # 토요일은 평일의 절반으로 견준다
    assert h.value("2026-12-15", per["2026-12-15"])[:2] == (450, "rt")
    # 정산이 덜 찼는데 낙찰 원본이 다 모였으면 낙찰 원본을 쓴다
    put(conn, "2026-12-15", "settle", 700, 14000)
    h = prices.load_history(conn, "2026-12-01", "2026-12-16")
    assert h.value("2026-12-15", h.cells["w:배추"]["kg"]["2026-12-15"])[:2] == (450, "rt")


def test_barely_collected_day_gives_no_value(conn):
    uneven(conn)
    conn.execute("DELETE FROM daily_items WHERE trd_date = '2026-12-14' AND src = 'settle'")
    h = prices.load_history(conn, "2026-12-01", "2026-12-16")
    assert h.value("2026-12-14", h.cells["w:배추"]["kg"]["2026-12-14"]) is None and not h.usable("2026-12-14")
    cab = next(i for i in snapshot(conn, NOW)["items"] if i["key"] == "w:배추")
    assert "2026-12-14" not in [x["d"] for x in cab["series"]]


def test_snapshot_marks_partial_days_and_checks_only_full_ones(conn):
    uneven(conn)
    cab = next(i for i in snapshot(conn, NOW)["items"] if i["key"] == "w:배추")
    by = {x["d"]: x for x in cab["series"]}
    assert by["2026-12-14"]["cov"] == 0.5 and "cov" not in by["2026-12-11"] and "cov" not in by["2026-12-12"]
    assert cab["check"] is None  # 6%만 모인 낙찰 원본과는 견주지 않는다


def test_volume_compares_only_full_auction_days():
    h = prices.History()
    days = ("2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-19")  # 월·화·수·목, 토
    per = {d: {"rt": [1.0, b, 9]} for d, b in zip(days, (100.0, 200.0, 300.0, 5.0, 9999.0))}
    per["2026-12-18"] = {"settle": [1.0, 7777.0, 9]}  # 정산만 있는 날은 세는 범위가 달라 쓰지 않는다
    h.cover = {(d, "rt"): 1.0 for d in days} | {("2026-12-17", "rt"): 0.07}
    v = prices.volume(h, per, "2026-12-21", 130.0, True)
    assert (v["usual"], v["days"], v["change"], v["level"]) == (200.0, 3, -0.35, "less")
    assert prices.volume(h, per, "2026-12-21", 210.0, True)["level"] == "flat"
    busy = prices.volume(h, per, "2026-12-21", 130.0, False)
    assert busy["level"] is None and busy["change"] is None  # 모으는 중에는 적다고 하지 않는다
    few = prices.volume(h, {d: per[d] for d in days[:2]}, "2026-12-21", 130.0, True)
    assert few["usual"] is None and few["days"] == 2 and few["level"] is None
