"""첫 화면(한눈에 보기): 따라갈 품목 고르기, 메뉴·제안·승인·해설 값 옮겨 담기, 값이 없을 때."""

from auctionradar import home


def item(label, change, level="up", watch=True, **kw):
    base = {"label": label, "watch": watch, "basis": "kg", "level": level, "change": change,
            "today": {"price": 1000, "n": 50}, "usual": {"price": 900}, "series": [],
            "markets": [{"name": "서울가락", "p": 1000, "n": 30, "share": 0.6}]}
    base.update(kw)
    return base


def prices(*items):
    return {"generated_at": 1, "day": {"date": "2026-12-22", "state": "진행 중"}, "items": list(items),
            "method": {"move": 0.05, "usual_days": 7, "min_usual_days": 3}}


def menu(name, price, usual, now, drivers, missing=()):
    return {"id": name, "name": name, "price": price, "ratio_usual": usual, "ratio_now": now, "missing": list(missing),
            "drivers": [{"item": i, "g": 40, "delta": d, "now": 1} for i, d in drivers]}


def orders(menus=(), current=(), recipe=("상추", "대파", "무", "배추", "오이", "깻잎", "감자")):
    return {"today": "2026-12-22", "rules": {"propose_hour": 13, "deadline_hour": 18, "signal": 0.03},
            "chain": {"markup": 1.4, "stores": [{"id": "s1", "name": "가상 1호점"}, {"id": "s2", "name": "가상 2호점"}],
                      "menus": [{"id": "m", "recipe": {i: 10 for i in recipe}}]},
            "prices": {"items": {"상추": {"day": "2026-12-21"}}}, "costs": {"menus": list(menus)}, "current": list(current)}


def proposal(store, status, *lines):
    return {"store": store, "status": status, "order_day": "2026-12-22", "deliver_day": "2026-12-23", "deadline_at": 99,
            "lines": [{"item": i, "suggested": q, "reason": f"{store} 이유"} for i, q in lines]}


NO_EXPLAIN = {"current": None}


def labels(p, o=None):
    return [i["label"] for i in home.snapshot(p, o or orders(), NO_EXPLAIN)["items"]]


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
    s = home.snapshot(p, orders(), NO_EXPLAIN)
    assert s["absent"] == ["상추", "무", "배추"]  # 견줄 값이 없는 품목은 이름만 (메뉴에 없는 청양고추는 빼고)


def test_menu_follows_the_item_direction():
    ms = [menu("쌈밥", 10000, 0.35, 0.39, [("상추", 370), ("대파", -13)], ["청양고추"]),
          menu("찌개", 9000, 0.25, 0.24, [("대파", -10)]), menu("비빔밥", 9000, 0.27, 0.31, [("상추", 230)]),
          menu("값 모름", 9000, None, None, [("상추", 9999)])]
    s = home.snapshot(prices(item("상추", 1.0), item("대파", -0.2, "spike_down"), item("오이", 0.1)), orders(ms), NO_EXPLAIN)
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
    s = home.snapshot(prices(item("상추", 1.0), item("오이", 0.1)), orders(current=cur), NO_EXPLAIN)
    assert s["items"][0]["order"] == {"total": 7.5, "stores": 2, "store": "가상 2호점", "qty": 5.5, "reason": "s2 이유"}
    assert s["items"][1]["order"] is None
    assert s["approval"] == {"order_day": "2026-12-22", "deliver_day": "2026-12-23", "deadline_at": 99, "total": 2,
                             "counts": {"approved": 1, "pending": 1}}
    assert s["rules"] == {"propose_hour": 13, "deadline_hour": 18}


def test_explain_carries_checked_text_only():
    cur = {"at": 5, "sim": True, "passed": 4, "total": 5, "facts": [{"id": "F1"}],
           "checked": {"headline": "상추 급등", "dropped": [{"text": "틀린 문장"}],
                       "points": [{"kind": "fact", "text": f"문장 {k}", "refs": ["F1"]} for k in range(5)]}}
    e = home.snapshot(prices(), orders(), {"current": cur})["explain"]
    assert e["headline"] == "상추 급등" and e["sim"] is True and [p["text"] for p in e["points"]] == ["문장 0", "문장 1", "문장 2"]
    assert "틀린 문장" not in str(e)  # 검증에서 뺀 문장은 첫 화면에 오지 않는다
    cur["checked"]["headline"] = None
    assert home.snapshot(prices(), orders(), {"current": cur})["explain"] is None
