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
            "method": {"move": 0.05, "usual_days": 7}}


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
    assert labels(many) == ["감자", "깻잎", "오이", "배추", "무"]


def test_menu_follows_the_item_direction():
    ms = [menu("쌈밥", 10000, 0.35, 0.39, [("상추", 370), ("대파", -13)], ["청양고추"]),
          menu("찌개", 9000, 0.25, 0.24, [("대파", -10)]), menu("비빔밥", 9000, 0.27, 0.31, [("상추", 230)]),
          menu("값 모름", 9000, None, None, [("상추", 9999)])]
    s = home.snapshot(prices(item("상추", 1.0), item("대파", -0.2, "spike_down"), item("오이", 0.1)), orders(ms), NO_EXPLAIN)
    got = {i["label"]: i["menu"] for i in s["items"]}
    assert got["상추"]["name"] == "쌈밥" and got["상추"]["missing"] == ["청양고추"] and got["상추"]["day"] == "2026-12-21"
    assert got["대파"]["name"] == "찌개"  # 쌈밥에서 더 많이 내렸지만, 쌈밥 원가율은 다른 재료 때문에 올랐다
    assert got["오이"] is None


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
