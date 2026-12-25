"""첫 화면(한눈에 보기): 따라갈 품목 고르기, 메뉴·제안·승인·해설 값 옮겨 담기, 값이 없을 때."""

import copy
import json

from auctionradar import advice, home


def item(label, change, level="up", watch=True, **kw):
    base = {"label": label, "watch": watch, "basis": "kg", "level": level, "change": change,
            "today": {"price": 1000, "n": 50}, "usual": {"price": 900}, "series": [],
            "markets": [{"name": "서울가락", "p": 1000, "n": 30, "share": 0.6}]}
    base.update(kw)
    return base


def prices(*items):
    return {"generated_at": 1, "day": {"date": "2026-12-22", "state": "진행 중"}, "items": list(items),
            "summary": {"items": len(items), "compared": sum(i["change"] is not None for i in items),
                        "spike_up": [i["label"] for i in items if i["level"] == "spike_up"], "spike_down": [i["label"] for i in items if i["level"] == "spike_down"]},
            "method": {"move": 0.05, "usual_days": 7, "min_usual_days": 3}}


def menu(name, price, usual, now, drivers, missing=()):
    return {"id": name, "name": name, "price": price, "ratio_usual": usual, "ratio_now": now, "missing": list(missing),
            "recipe": {i: 40 for i, _ in drivers},
            "drivers": [{"item": i, "g": 40, "delta": d, "now": 1} for i, d in drivers]}


def orders(menus=(), current=(), recipe=("상추", "대파", "무", "배추", "오이", "깻잎", "감자")):
    return {"today": "2026-12-22", "rules": {"propose_hour": 13, "deadline_hour": 18, "signal": 0.03, "cost_alert": 0.02},
            "chain": {"markup": 1.4, "stores": [{"id": "s1", "name": "가상 1호점"}, {"id": "s2", "name": "가상 2호점"}],
                      "menus": [{"id": "m", "recipe": {i: 10 for i in recipe}}]},
            "prices": {"items": {"상추": {"day": "2026-12-21"}}}, "costs": {"menus": list(menus)}, "current": list(current)}


def proposal(store, status, *lines):
    return {"store": store, "status": status, "order_day": "2026-12-22", "deliver_day": "2026-12-23", "deadline_at": 99,
            "lines": [{"item": i, "suggested": q, "reason": f"{store} 이유"} for i, q in lines]}


OK = {"level": "ok", "text": "정상 수집 중"}
FORECAST = {"champion": {"model": "naive", "label": "어제 값 그대로"}, "next": [], "alarms": [], "counts": {"scored": 0},
            "models": [{"model": "ridge", "champion": False, "active": None}]}


def snap(p, o, f=FORECAST, h=OK):
    return home.snapshot(p, o, f, h)


def labels(p, o=None):
    return [i["label"] for i in snap(p, o or orders())["items"]]


def test_market_card_counts_every_item_not_only_menu_ones():
    got = snap(prices(item("상추", 0.3, "spike_up"), item("딸기", 0.5, "spike_up", watch=False), item("부추", -0.3, "spike_down", watch=False)), orders())
    assert got["glance"][0]["value"] == "급등 2 · 급락 1" and got["glance"][0]["sub"] == "3품목 가운데"


def test_pick_leads_with_biggest_rise_then_biggest_move():
    p = prices(item("무", -0.01, "flat"), item("대파", -0.40, "spike_down"), item("상추", 0.30), item("오이", 0.10))
    assert labels(p) == ["상추", "대파", "오이", "무"]  # 가장 많이 오른 것이 맨 앞, 뒤는 움직인 크기 순서
    # 5% 넘게 오른 품목이 없으면 가장 많이 움직인 것
    assert labels(prices(item("무", 0.04, "flat"), item("대파", -0.20, "down"))) == ["대파", "무"]


def test_pick_skips_items_that_cannot_be_followed():
    p = prices(item("상추", 2.0, "thin"), item("딸기", 0.9, watch=False), item("청양고추", 0.8),  # 청양고추는 메뉴에 없음
               item("무", None, "no_today", today=None), item("배추", None, "no_usual", usual=None), item("오이", 0.06))
    assert labels(p) == ["오이"]
    many = prices(*[item(x, 0.1 * k) for k, x in enumerate(("상추", "대파", "무", "배추", "오이", "깻잎", "감자"), 1)])
    assert labels(many) == ["감자", "깻잎", "오이", "배추", "무", "대파", "상추"]  # 시황판에 모두 둔다
    s = snap(p, orders())
    assert s["absent"] == ["상추", "무", "배추"]  # 견줄 값이 없는 품목은 이름만 (메뉴에 없는 청양고추는 빼고)


def test_menu_follows_the_item_direction():
    ms = [menu("쌈밥", 10000, 0.35, 0.39, [("상추", 370), ("대파", -13)], ["청양고추"]),
          menu("찌개", 9000, 0.25, 0.24, [("대파", -10)]), menu("비빔밥", 9000, 0.27, 0.31, [("상추", 230)]),
          menu("값 모름", 9000, None, None, [("상추", 9999)])]
    s = snap(prices(item("상추", 1.0), item("대파", -0.2, "spike_down"), item("오이", 0.1)), orders(ms))
    got = {i["label"]: i["menu"] for i in s["items"]}
    assert got["상추"]["name"] == "쌈밥" and got["상추"]["missing"] == ["청양고추"] and got["상추"]["day"] == "2026-12-21"
    assert got["대파"]["name"] == "찌개"  # 쌈밥에서 더 많이 내렸지만, 쌈밥 원가율은 다른 재료 때문에 올랐다
    assert got["오이"] is None


def test_impact_turns_price_change_into_menu_money():
    o = orders([{**menu("쌈밥", 10000, 0.3, 0.3, []), "recipe": {"상추": 50, "오이": 10}, "sold7": 100},
                {**menu("비빔밥", 9000, 0.3, 0.3, []), "recipe": {"상추": 100}, "sold7": 10}])
    got = home.impact(prices(item("상추", 0.11), item("오이", 1.0, basis="개", today={"price": 300, "n": 9}, usual={"price": 100}),
                             item("대파", 0.1), item("무", 0.5, "thin"), item("딸기", 0.9, watch=False)), o)
    # 상추: kg에 100원 비싸짐 × 유통 1.4 → 50g이면 7원, 100그릇이면 700원
    assert got["상추"] == {"won7": 840, "menus": [{"name": "쌈밥", "g": 50, "bowl": 7.0, "won7": 700},
                                               {"name": "비빔밥", "g": 100, "bowl": 14.0, "won7": 140}]}
    assert got["오이"]["won7"] == 1400  # 개당 200원 ÷ 0.2kg × 1.4 × 10g × 100그릇
    assert set(got) == {"상추", "오이"}  # 메뉴에 안 들어가거나 판정하지 않는 품목은 없다


def test_order_total_and_approval_counts():
    cur = [proposal("s1", "approved", ("상추", 2.0), ("무", 1.0)), proposal("s2", "pending", ("상추", 5.5))]
    s = snap(prices(item("상추", 1.0), item("오이", 0.1)), orders(current=cur))
    assert s["items"][0]["order"] == {"total": 7.5, "stores": 2, "store": "가상 2호점", "qty": 5.5, "reason": "s2 이유"}
    assert s["items"][1]["order"] is None
    assert s["approval"] == {"order_day": "2026-12-22", "deliver_day": "2026-12-23", "deadline_at": 99, "total": 2,
                             "counts": {"approved": 1, "pending": 1}}
    assert s["rules"] == {"propose_hour": 13, "deadline_hour": 18}


def hot_menu(name, usual, now, item_="상추"):
    return {**menu(name, 10000, usual, now, [(item_, 300)]), "recipe": {item_: 50}, "sold7": 100, "alert": True,
            "usual": usual * 10000, "now": now * 10000}


def test_issues_put_decisions_first_then_problems():
    p = prices(item("상추", 1.0, "spike_up", today={"price": 2000, "n": 50}, usual={"price": 1000}), item("대파", -0.3, "spike_down"),
               item("오이", 0.5, "spike_up"), item("무", 0.0, "flat"))
    cur = [{**proposal("s1", "pending", ("상추", 2.0), ("무", 0)), "total": 12345.6}]
    f = {**FORECAST, "alarms": [{"message": "풀린 경보", "resolved_at": 5}, {"message": "값 차이", "resolved_at": None}]}
    got = snap(p, orders([hot_menu("쌈밥", 0.35, 0.40)], cur), f)
    ls = got["issues"]["list"]
    assert [x["id"] for x in ls] == ["approve", "menu:쌈밥", "price:상추", "price:대파", "data"]
    assert [x["level"] for x in ls] == ["now", "warn", "warn", "info", "info"]
    assert ls[0]["rows"] == [["가상 1호점", "1품목", "12,346원"]]  # 0kg은 살 품목으로 세지 않는다
    assert "10,000원을 약 11,400원" in ls[1]["say"] and "상추(+300원)" in ls[1]["say"]
    assert ls[4]["rows"] == [["자료·예측 감시", "값 차이"]]  # 풀린 경보는 빼고
    assert got["issues"]["more"] == ["오이"]  # 메뉴에 드는 돈을 모르는 급등은 시황판으로 안내
    assert [g["level"] for g in got["glance"]] == ["warn", "warn", "", "warn", ""]


def test_quiet_day_has_no_issues_and_calm_advice():
    done = [proposal("s1", "approved", ("무", 1.0))]
    calm = {**hot_menu("찌개", 0.3, 0.3, "무"), "alert": False}
    s = snap(prices(item("무", 0.0, "flat")), orders([calm], done))
    assert s["issues"] == {"list": [], "more": []}
    assert [a["title"] for a in s["advice"][:3]] == ["평소대로 사도 되는 날", "지금 결정할 일 없음", "지금 메뉴 그대로"]
    none = snap(prices(), orders())  # 자료가 없을 때 괜찮다고 말하지 않는다
    assert [a["title"] for a in none["advice"] if a["title"] == advice.WAIT[0]] == [advice.WAIT[0]] * 3
    assert none["glance"][0]["value"] == "-"
    late = copy.deepcopy(done)
    late[0]["status"] = "expired"
    x = snap(prices(), orders(current=late))["issues"]["list"]
    assert [(i["title"], i["level"]) for i in x] == [("승인 없이 마감된 발주 제안", "warn")]
    down = snap(prices(), orders(), h={"level": "down", "text": "수집기 멈춤"})
    assert [i["id"] for i in down["issues"]["list"]] == ["data"] and down["glance"][4]["level"] == "warn"


def test_orders_hidden_everywhere():
    """발주를 숨기면 첫 화면 자료에 발주 칸·결정할 일·제안·링크가 하나도 남지 않는다. 메뉴 원가는 남는다."""
    p = prices(item("상추", 1.0, "spike_up", today={"price": 2000, "n": 50}, usual={"price": 1000}))
    o = orders([hot_menu("쌈밥", 0.35, 0.40)], [proposal("s1", "pending", ("상추", 2.0))])
    got = home.snapshot(p, o, FORECAST, OK, show_orders=False)
    assert len(got["glance"]) == 4 and [x["id"] for x in got["issues"]["list"]] == ["menu:쌈밥", "price:상추"]
    assert len(got["advice"]) == len(snap(p, o)["advice"]) - 1
    text = json.dumps(got, ensure_ascii=False)
    assert "orders.html" not in text and "발주" not in text and "승인" not in text


def test_shipper_advice_needs_enough_trades():
    ms = [{"name": "서울가락", "p": 1000, "n": 900, "share": 0.6}, {"name": "작은시장", "p": 3000, "n": 9, "share": 0.01}]
    title = lambda m: advice._shipper([item("상추", 0.5, markets=m)])[0]  # noqa: E731
    assert title(ms) == "평소 보내던 시장 그대로"  # 몇 건 안 되는 시장의 높은 평균은 권하지 않는다
    assert title([*ms, {"name": "부산반여", "p": 1200, "n": 80, "share": 0.1}]) == "상추 보낼 곳으로 부산반여 시세 확인"
