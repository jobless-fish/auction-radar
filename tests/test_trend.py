"""동향 그래프: 한 달 전 = 0%, 고정 바구니 가중, 빈 날 잇기, 분류, 없는 자료는 그리지 않기. 값은 모두 지어낸 것이다."""

from collections import defaultdict

from auctionradar import food, trend
from auctionradar.prices import History, Point
from auctionradar.timeutil import shift_day

DAY = "2026-12-16"


def hist(rows):
    """rows: (키, 대분류, {며칠 전: (원/kg, kg)})"""
    h = History()
    for key, group, by in rows:
        h.labels[key] = (key[2:], False)
        h.groups[key] = group
        for back, (p, kg) in by.items():
            d = shift_day(DAY, -back)
            h.cells[key]["kg"][d]["settle"] = [p * kg, kg, 10]
            h.srcs[d].add("settle")
    h.days = sorted(h.srcs)
    return h


def empty_food(**kw):
    return {"meat": {"day": {"date": None}, "items": kw.get("meat", [])}, "fish": {"day": kw.get("fish_day"), "items": kw.get("fish", [])}}


def live(key, price, n=5):
    out = defaultdict(lambda: defaultdict(list))
    out[key]["kg"] = [Point("", "", "", "kg", price, price * 10, 10) for _ in range(n)]
    return out


def test_index_uses_fixed_weights_and_carries_missing_days():
    pts, parts = trend._index(
        [("비쌈", 3.0, {"d0": 100, "d1": 120, "d3": 130}), ("쌈", 1.0, {"d0": 10, "d1": 10, "d2": 14, "d3": 14}), ("한 달 전 없음", 9.0, {"d2": 5})],
        ["d0", "d1", "d2", "d3"], ("d0", "d0"))
    assert pts == [["d0", 0.0], ["d1", 0.15], ["d2", 0.25], ["d3", 0.325]]  # d2: 비쌈은 +20%를 그대로 둔다
    assert [(p["label"], p["share"]) for p in parts] == [("비쌈", 0.75), ("쌈", 0.25)]


def test_groups_to_plain_names_and_adds_today():
    h = hist([("g:배추", "엽경채류", {30: (1000, 90), 10: (800, 90)}), ("g:사과", "과실류", {30: (3000, 10), 10: (3300, 10)}),
              ("g:장미", "화훼류", {30: (10, 10), 10: (99, 10)})])
    t = trend.snapshot({"history": h, "live": live("g:배추", 1500), "day": DAY, "state": "진행 중"}, empty_food())
    assert [(f["label"], f["change"]) for f in t["fields"]] == [("채소", 0.5), ("과일", 0.1)]
    assert t["fields"][0]["points"][-1] == [DAY, 0.5] and t["live"]
    assert [(m["field"], m["label"], m["change"]) for m in t["mids"]] == [("veg", "잎채소", 0.5), ("fruit", "나무 과일", 0.1)]
    assert t["missing"] == ["육류", "수산물"]


def meat_item(key, by):
    return {"key": key, "series": [{"d": shift_day(DAY, -b), "p": p, "n": n} for b, (p, n) in sorted(by.items(), reverse=True)]}


def test_meat_line_is_half_beef_half_pork_and_skips_tiny_days():
    beef = meat_item("meat:hanwoo", {30: (20000, 1000), 5: (99999, 10), 1: (22000, 1000)})
    pork = meat_item("meat:pig", {30: (5000, 3000), 1: (5000, 3000)})
    keep = {"history": History(), "live": {}, "day": DAY, "state": "마감"}
    t = trend.snapshot(keep, empty_food(meat=[beef, pork]))
    meat = next(f for f in t["fields"] if f["key"] == "meat")
    assert meat["points"] == [[shift_day(DAY, -30), 0.0], [shift_day(DAY, -1), 0.05]]  # 10마리뿐인 날은 뺀다
    only = trend.snapshot(keep, empty_food(meat=[beef]))
    assert "육류" in only["missing"] and [m["label"] for m in only["mids"]] == ["한우"]


def fish_item(name, price, mm1, ww1, dd1):
    return {"name": name, "date": DAY, "ago": {"mm1": mm1, "ww1": ww1, "dd1": dd1, "yy1": None}, "series": [{"d": DAY, "p": price, "n": 1}]}


def test_fish_uses_past_values_that_come_with_the_survey():
    t = trend.snapshot({"history": History(), "live": {}, "day": DAY, "state": "마감"}, empty_food(fish_day=DAY, fish=[
        fish_item("굴", 80, 100, 90, 85), fish_item("전복", 120, 100, 100, 110), fish_item("고등어", 100, None, 90, 90)]))
    assert t["fields"][0]["label"] == "수산물"
    assert t["fields"][0]["points"] == [[shift_day(DAY, -30), 0.0], [shift_day(DAY, -7), -0.05], [shift_day(DAY, -1), -0.025], [DAY, 0.0]]
    assert [m["label"] for m in t["mids"]] == ["조개류"]  # 고등어는 한 달 전 값이 없다


def test_fish_names_go_to_groups():
    got = {n: trend._fish_group(n) for n in ("굴", "마른오징어", "물오징어", "북어", "건다시마", "수입조기", "김", "염장미역", "모르는것")}
    assert got == {"굴": "조개류", "마른오징어": "건어물·해조", "물오징어": "오징어·새우", "북어": "건어물·해조", "건다시마": "건어물·해조",
                   "수입조기": "생선", "김": "건어물·해조", "염장미역": "건어물·해조", "모르는것": None}


def test_nothing_collected_yet():
    t = trend.snapshot({"history": History(), "live": {}, "day": None, "state": None}, empty_food())
    assert t["fields"] == [] and t["mids"] == [] and len(t["missing"]) == 4


def grade(name, price, n, **kw):
    return {"gradeNm": name, "CTotAmt": str(price), "CTotCnt": str(n), **kw}


def test_grade_avg_counts_each_head_once():
    rows = [grade("1+", 6000, 100), grade("1", 5000, 300), grade("등외", 2000, 50), grade("평균", 5100, 450), grade("등외제외", 5250, 400), grade("2", "", "")]
    assert food.grade_avg(rows) == (5250.0, 400)
    sexes = [grade("1+", 6000, 40, judgeSexNm="암"), grade("1+", 6000, 60, judgeSexNm="거세")]
    assert food.grade_avg(sexes) == (6000.0, 100)
    assert food.grade_avg([*sexes, grade("1+", 6000, 100, judgeSexNm="전체")]) == (6000.0, 100)  # 합친 줄이 있으면 그 줄만
    yields = [grade("1++", 24000, 10), grade("1++(9)", 26000, 4), grade("2", 18000, 10), grade("A", 20000, 12), grade("B", 22000, 8)]
    assert food.grade_avg(yields) == (21000.0, 20)  # 육량등급·근내지방 줄은 같은 소를 다시 센 것
    assert food.grade_avg([grade("1++A", 24000, 5), grade("1++B", 22000, 5)]) == (23000.0, 10)
    assert food.grade_avg([grade("2B", 9000, 10, judgeBreedNm="육우")]) == (0.0, 0)


def test_official_month_starts_from_a_month_ago(fake, conn, settings, clock):
    from auctionradar.collect import Collector, make_client, make_ekape
    from conftest import KEY
    conn.execute("INSERT INTO meat_official VALUES ('2026-12-10', 'meat:pig', 5000, 9999)")  # 합계 줄까지 센 예전 값
    for b in range(1, 46):
        d = shift_day(DAY, -b)
        fake.meat_grades["cattle", d] = [grade("1+B", 20000, 30, judgeBreedNm="한우")]
        fake.meat_grades["pigGrade", d] = [grade("1", 5000, 90)]
        fake.meat_summary[d] = [{"abattCode": c, "auctDate": d.replace("-", "."), "yukwooAuctAmt": "12000", "yukwooAuctCnt": "8"} for c in ("0302", "9999")]
    client = make_client(KEY, conn, settings, transport=fake.transport(), sleep=lambda x: None, now=clock)
    c = Collector(conn, client, settings, clock, make_ekape(KEY, conn, settings, transport=fake.transport(), now=clock))
    c.food.poll_meat()
    days = {r[0] for r in conn.execute("SELECT DISTINCT trd_date FROM meat_official")}
    assert days == {shift_day(DAY, -b) for b in range(28, 33)}
    for _ in range(6):
        c.food.poll_meat()
    assert sum("/grade/auct/" in p for p, _ in fake.calls) == 90 and sum(p.endswith("/grade/liveauct") for p, _ in fake.calls) == 7
    s = food.snapshot(conn, int(clock.t))
    by = {i["key"]: i["series"] for i in s["meat"]["items"]}
    assert len(by["meat:pig"]) == 28 and by["meat:pig"][0]["src"] == "official" and by["meat:hanwoo"][-1]["n"] == 30
    assert by["meat:yukwoo"][-1]["n"] == 8  # 전국 합계 줄(9999)은 세지 않는다


def test_official_failure_does_not_stop_live(fake, conn, settings, clock, monkeypatch):
    from auctionradar.api import ApiError
    from auctionradar.collect import Collector, make_client, make_ekape
    from conftest import KEY, carcass
    fake.meat["pig", DAY] = [carcass(1, "0900", 5000, day=DAY, kind="pig", grade="1", weight=90)]
    client = make_client(KEY, conn, settings, transport=fake.transport(), sleep=lambda x: None, now=clock)
    c = Collector(conn, client, settings, clock, make_ekape(KEY, conn, settings, transport=fake.transport(), now=clock))
    monkeypatch.setattr(c.food, "_official", lambda *a: (_ for _ in ()).throw(ApiError("server", "99", "x")))
    text = c.food.poll_meat()
    assert "멈춤 (server)" in text and "돼지 새 낙찰 1" in text
