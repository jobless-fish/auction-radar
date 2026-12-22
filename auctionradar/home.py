"""첫 화면('한눈에 보기')에 쓸 값 고르기. 문제 고르기와 사용자별 제안은 advice.py.

처음 온 사람이 품목 하나를 따라 경매 → 시세 → 원가 → 발주 → 승인을 볼 수 있게,
이미 만든 네 화면의 데이터(시세·발주·해설)에서 필요한 값만 옮겨 담는다. 여기서 새로 계산하는 숫자는
매장별 제안의 합계와, 시세 화면에 얹는 메뉴 영향(impact)뿐이다(같은 값이 화면마다 다르게 보이지 않게).

품목 고르기: 가상 식당 메뉴에 들어가고 오늘 시세와 평소가 다 있는 품목 중에서
- 평소보다 오른 품목(±5% 넘음)이 있으면 가장 많이 오른 것이 맨 앞
- 없으면 가장 많이 움직인 것이 맨 앞
뒤에는 많이 움직인 순서로 모두 둔다. 화면은 이것을 비싼 것부터 한 줄 시황판으로 놓는다. 견줄 값이 없는 품목은 absent에 이름만 둔다.
"""

from __future__ import annotations

from typing import Any

from . import advice
from .chain import kg_factor

SKIP_LEVELS = ("thin", "no_usual", "no_today")  # 판정하지 않는 품목은 앞세우지 않는다


def _pick(prices: dict, used: set[str]) -> list[dict]:
    move = prices["method"]["move"]
    items = [i for i in prices["items"]
             if i["watch"] and i["label"] in used and i["today"] and i["usual"]
             and i["change"] is not None and i["level"] not in SKIP_LEVELS]
    items.sort(key=lambda i: (-abs(i["change"]), i["label"]))
    risen = [i for i in items if i["change"] > move]
    if risen:
        lead = max(risen, key=lambda i: i["change"])
        items.remove(lead)
        items.insert(0, lead)
    return items


def impact(prices: dict, orders: dict) -> dict[str, dict]:
    """오늘 값이 평소와 다른 만큼 가상 메뉴에 드는 돈: 품목 → 지난 7일 판매로 친 합계와 메뉴별 몫(큰 순)."""
    out: dict[str, dict] = {}
    markup = orders["chain"]["markup"]
    for i in prices["items"]:
        f = kg_factor(i["label"], i["basis"]) if i["watch"] else None
        if not f or not i["today"] or not i["usual"] or i["level"] in SKIP_LEVELS:
            continue
        per_kg = (i["today"]["price"] - i["usual"]["price"]) / f * markup
        rows = [{"name": m["name"], "g": m["recipe"][i["label"]], "bowl": round(per_kg * m["recipe"][i["label"]] / 1000, 1),
                 "won7": round(per_kg * m["recipe"][i["label"]] / 1000 * (m.get("sold7") or 0))}
                for m in orders["costs"].get("menus", []) if i["label"] in m["recipe"]]
        if rows:
            rows.sort(key=lambda r: -abs(r["won7"]))
            out[i["label"]] = {"won7": sum(r["won7"] for r in rows), "menus": rows}
    return out


def _menu(orders: dict, label: str) -> dict | None:
    """이 품목 때문에 원가율이 가장 많이 움직인 메뉴 하나.

    원가율은 메뉴의 재료 전체로 계산한다. 그래서 이 품목이 민 방향과 원가율이 움직인 방향이 같은 메뉴를 먼저 고른다
    (대파가 내렸는데 다른 재료 때문에 원가율이 오른 메뉴를 보여 주면 헷갈린다)."""
    best = None
    for m in orders["costs"].get("menus", []):
        if m.get("ratio_now") is None or m.get("ratio_usual") is None:
            continue
        d = next((x for x in m.get("drivers", []) if x["item"] == label), None)
        if d is None or d.get("delta") is None:
            continue
        same = (m["ratio_now"] - m["ratio_usual"]) * d["delta"] > 0
        weight = (same, abs(d["delta"]) / m["price"])
        if best is None or weight > best[0]:
            best = (weight, m, d)
    if best is None:
        return None
    _, m, d = best
    return {"name": m["name"], "g": d["g"], "delta": d["delta"], "ratio_usual": m["ratio_usual"],
            "ratio_now": m["ratio_now"], "missing": m.get("missing", []),
            "day": orders["prices"]["items"].get(label, {}).get("day")}


def _order(orders: dict, label: str) -> dict | None:
    """매장별 제안에서 이 품목의 합계와, 가장 많이 제안한 매장의 계산 근거."""
    names = {s["id"]: s["name"] for s in orders["chain"]["stores"]}
    rows = [(p, ln) for p in orders["current"] for ln in p["lines"] if ln["item"] == label]
    if not rows:
        return None
    p, ln = max(rows, key=lambda r: r[1]["suggested"] or 0)
    return {"total": round(sum(x["suggested"] or 0 for _, x in rows), 1), "stores": len(rows),
            "store": names.get(p["store"], p["store"]), "qty": ln["suggested"], "reason": ln["reason"]}


def _approval(orders: dict) -> dict | None:
    cur = orders["current"]
    if not cur:
        return None
    counts: dict[str, int] = {}
    for p in cur:
        counts[p["status"]] = counts.get(p["status"], 0) + 1
    return {"order_day": cur[0]["order_day"], "deliver_day": cur[0]["deliver_day"], "deadline_at": cur[0]["deadline_at"],
            "total": len(cur), "counts": counts}


def _explain(explain: dict) -> dict | None:
    c = explain["current"]
    if not c or not c["checked"].get("headline"):
        return None
    k = c["checked"]
    return {"at": c["at"], "sim": c["sim"], "headline": k["headline"], "passed": c["passed"], "total": c["total"]}


def snapshot(prices: dict, orders: dict, explain: dict, forecast: dict, health: dict) -> dict[str, Any]:
    used = {i for m in orders["chain"]["menus"] for i in m["recipe"]}
    items = []
    picked = _pick(prices, used)
    names = {i["label"] for i in picked}
    money = impact(prices, orders)
    for i in picked:
        top = i["markets"][0] if i["markets"] else None
        items.append({
            "label": i["label"], "basis": i["basis"], "level": i["level"], "change": i["change"],
            "today": i["today"], "usual": i["usual"], "series": i["series"], "volume": i.get("volume"),
            "market": {"name": top["name"], "share": top["share"]} if top else None,
            "menu": _menu(orders, i["label"]), "order": _order(orders, i["label"]),
        })
    return {
        "generated_at": prices["generated_at"], "today": orders["today"], "fictional": True,
        "day": prices["day"], "move": prices["method"]["move"], "usual_days": prices["method"]["usual_days"],
        "min_usual_days": prices["method"]["min_usual_days"],
        "rules": {k: orders["rules"][k] for k in ("propose_hour", "deadline_hour")}, "markup": orders["chain"]["markup"],
        "items": items, "absent": [i["label"] for i in prices["items"] if i["watch"] and i["label"] in used and i["label"] not in names],
        "approval": _approval(orders), "glance": advice.glance(picked, orders, forecast, health),
        "issues": advice.issues(picked, money, orders, forecast, health), "advice": advice.advice(picked, money, orders, forecast),
        "explain": _explain(explain),
    }
