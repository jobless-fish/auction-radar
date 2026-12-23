"""첫 화면의 2·3번 묶음: 지금 볼 문제(이슈)와 사용자별 제안.

화면이 보여 주는 순서는 '전체 → 문제를 눌러 세부 → 누구에게 무엇을 제안하나'다. 여기서는 이미 계산된
시세·발주·예측 값에서 규칙으로 문제를 고르고 문장을 만든다. AI가 쓰는 글이 아니고, 새 예측도 하지 않는다.
제안은 사람이 검토할 거리이지 결정이 아니다. 아직 없는 기능은 next(넓힐 수 있는 것)에만 적는다.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from .timeutil import KST

MAX_UP = 3  # 값이 뛴 품목은 메뉴에 드는 돈이 큰 순서로 이만큼만 문제로 올린다(나머지는 시황판에 있다)
MAX_MENU = 3
MAX_DOWN = 2
CHEAP = -0.10  # 이보다 싸지고
CHEAP_SHELF = 5  # 이만큼(일) 보관할 수 있으면 미리 살지 검토할 거리로 본다
MARKET_MIN_N = 50  # 낙찰이 이보다 적은 시장의 평균은 내세우지 않는다
MARKET_GAP = 0.05
WAIT = ("오늘 값을 기다리는 중", "오늘 경매 값이 모이면 제안을 만듭니다.")


def money(v: float) -> str:
    """어림 금액: 만 원 이상은 만 원 단위로."""
    a = abs(v)
    return f"약 {round(a / 10000):,}만 원" if a >= 10000 else f"{round(a):,}원"


def pct(c: float) -> str:
    return f"{c * 100:+.1f}%"


def rate(r: float) -> str:
    return f"{r * 100:.1f}%"


def _sign(v: float) -> str:
    return f"{round(v):+,}원"


def _hm(t: int) -> str:
    return datetime.fromtimestamp(t, KST).strftime("%H:%M")


def _josa(word: str, yes: str, no: str) -> str:
    """받침이 있으면 yes, 없으면 no를 붙인다."""
    code = ord(word[-1]) - 0xAC00
    return word + (yes if 0 <= code < 11172 and code % 28 else no)


def _ups(items: list[dict], impact: dict) -> list[dict]:
    ups = [i for i in items if i["level"] == "spike_up" and impact.get(i["label"], {}).get("won7", 0) > 0]
    return sorted(ups, key=lambda i: -impact[i["label"]]["won7"])


def _menus(orders: dict) -> list[dict]:
    """원가율이 기준(cost_alert)보다 많이 오른 메뉴, 많이 오른 순."""
    ms = [m for m in orders["costs"].get("menus", []) if m.get("alert") and m.get("ratio_now") is not None
          and m.get("ratio_usual") is not None and m["ratio_now"] > m["ratio_usual"]]
    return sorted(ms, key=lambda m: m["ratio_usual"] - m["ratio_now"])


def _pending(orders: dict) -> list[dict]:
    return [p for p in orders["current"] if p["status"] == "pending"]


def _learner(forecast: dict) -> dict | None:
    return next((m for m in forecast["models"] if m["model"] == "ridge"), None)


def _moves(forecast: dict, signal: float) -> tuple[list[str], list[str]]:
    """지금 쓰는 예측 방식이 다음 거래일에 오르거나 내린다고 본 관심 품목."""
    up, down = [], []
    champ = forecast["champion"]["model"]
    for i in forecast["next"]:
        p = i["preds"].get(champ)
        if not i["watch"] or not p or not i["base_price"]:
            continue
        c = p["p"] / i["base_price"] - 1
        if c >= signal:
            up.append(i["label"])
        elif c <= -signal:
            down.append(i["label"])
    return up, down


def glance(items: list[dict], orders: dict, forecast: dict, health: dict, show_orders: bool = True) -> list[dict]:
    """맨 위 요약 칸. level이 warn이면 눈에 띄게 그린다. show_orders가 꺼지면 발주 칸을 뺀다."""
    up = [i["label"] for i in items if i["level"] == "spike_up"]
    down = [i["label"] for i in items if i["level"] == "spike_down"]
    out = [{"label": "오늘 시장", "value": f"급등 {len(up)} · 급락 {len(down)}" if items else "-", "level": "warn" if up else "",
            "sub": f"메뉴에 쓰는 {len(items)}품목 가운데" if items else "오늘 견줄 값이 아직 없음"}]
    menus = orders["costs"].get("menus", [])
    hot = _menus(orders)
    out.append({"label": "메뉴 원가 (가상)", "value": f"{len(hot)}/{len(menus)}개 오름" if menus else "-", "level": "warn" if hot else "",
                "sub": f"원가율이 평소보다 {orders['rules']['cost_alert'] * 100:.0f}%p 넘게 오른 메뉴"})
    fu, fd = _moves(forecast, orders["rules"]["signal"])
    same = forecast["champion"]["model"] == "naive"
    out.append({"label": "다음 거래일 값", "level": "",
                "value": "-" if not forecast["next"] else "오늘과 비슷" if same else f"오름 {len(fu)} · 내림 {len(fd)}",
                "sub": f"지금 쓰는 예측: {forecast['champion']['label']}"})
    cur, pend = orders["current"], _pending(orders)
    if show_orders and pend:
        out.append({"label": "발주 (가상)", "value": f"승인 대기 {len(pend)}건", "level": "warn", "sub": f"{_hm(pend[0]['deadline_at'])}까지 사람이 결정"})
    elif show_orders:
        ok = sum(1 for p in cur if p["status"] in ("approved", "edited"))
        out.append({"label": "발주 (가상)", "value": f"승인 {ok}/{len(cur)}건" if cur else "-", "level": "",
                    "sub": "결정이 끝났습니다" if cur else f"{orders['rules']['propose_hour']}시에 제안을 만듭니다"})
    alarms = [a for a in forecast["alarms"] if not a["resolved_at"]]
    # 까닭(health["text"])은 화면 오른쪽 위에 작게 나온다
    out.append({"label": "자료", "value": {"ok": "정상 수집", "warn": "일부 지연"}.get(health["level"], "멈춤"), "level": "" if health["level"] == "ok" else "warn",
                "sub": f"확인할 경보 {len(alarms)}건" if alarms else "열린 경보 없음"})
    return out


def issues(items: list[dict], impact: dict, orders: dict, forecast: dict, health: dict, show_orders: bool = True) -> dict[str, Any]:
    """지금 볼 문제. level: now(오늘 안에 결정), warn(문제), info(알아 둘 것)."""
    out: list[dict] = []
    names = {s["id"]: s["name"] for s in orders["chain"]["stores"]}
    cur, pend = orders["current"], _pending(orders)
    expired = [p for p in cur if p["status"] == "expired"]
    todo = pend or expired
    if todo and show_orders:
        rows = [[names.get(p["store"], p["store"]), f"{sum(1 for x in p['lines'] if x['suggested'])}품목",
                 f"{round(p['total']):,}원" if p.get("total") is not None else "-"] for p in todo]
        rule = "승인하지 않으면 제안은 버려지고 매장이 예전 방식으로 주문합니다."
        out.append({"id": "approve", "kind": "order", "level": "now" if pend else "warn", "fake": True,
                    "title": "내일 발주 승인 대기" if pend else "승인 없이 마감된 발주 제안", "value": f"{len(todo)}건",
                    "sub": f"{_hm(todo[0]['deadline_at'])} 마감",
                    "say": (f"{_hm(todo[0]['deadline_at'])}까지 사람이 승인해야 제안대로 주문됩니다. " if pend else
                            f"{_hm(todo[0]['deadline_at'])}까지 결정한 사람이 없었습니다. ") + rule,
                    "head": ["매장", "살 품목", "금액"], "rows": rows, "link": ["orders.html", "품목마다 제안한 까닭 보기"]})
    for m in _menus(orders)[:MAX_MENU]:
        dr = [d for d in m["drivers"] if d.get("delta") is not None]
        top = dr[0] if dr else None
        need = m["now"] / m["ratio_usual"]
        out.append({"id": f"menu:{m['name']}", "kind": "menu", "level": "warn", "fake": True, "title": f"{m['name']} 원가율",
                    "value": rate(m["ratio_now"]), "sub": f"평소 {rate(m['ratio_usual'])}",
                    "say": f"한 그릇 원가가 평소보다 {round(m['now'] - m['usual']):,}원 늘었습니다."
                           + (f" 가장 큰 원인은 {top['item']}({_sign(top['delta'])})입니다." if top else "")
                           + f" 판매가만으로 평소 원가율에 맞추려면 {m['price']:,}원을 약 {round(need, -2):,.0f}원으로 올려야 합니다.",
                    "head": ["재료", "한 그릇에 쓰는 양", "평소와 차이"],
                    "rows": [[d["item"], f"{d['g']}g", _sign(d["delta"])] for d in dr], "link": ["orders.html", "메뉴 원가와 추이 보기"] if show_orders else ["prices.html", "재료 시세 보기"]})
    ups = _ups(items, impact)
    for i in ups[:MAX_UP]:
        im = impact[i["label"]]
        out.append({"id": f"price:{i['label']}", "kind": "price", "level": "warn", "fake": False, "item": i["label"],
                    "title": f"{i['label']} 급등", "value": pct(i["change"]), "sub": f"7일 판매로 치면 {money(im['won7'])} 더 듦"})
    downs = sorted((i for i in items if i["level"] == "spike_down"), key=lambda i: i["change"])
    for i in downs[:MAX_DOWN]:
        out.append({"id": f"price:{i['label']}", "kind": "price", "level": "info", "fake": False, "item": i["label"],
                    "title": f"{i['label']} 급락", "value": pct(i["change"]), "sub": "평소보다 싸게 살 수 있는 때"})
    alarms = [a for a in forecast["alarms"] if not a["resolved_at"]]
    if health["level"] != "ok" or alarms:
        rows = ([["수집", health["text"]]] if health["level"] != "ok" else []) + [["자료·예측 감시", a["message"]] for a in alarms]
        out.append({"id": "data", "kind": "data", "level": "warn" if health["level"] != "ok" else "info", "fake": False,
                    "title": "자료를 믿어도 되나", "value": f"{len(rows)}건", "sub": "시스템이 스스로 찾은 이상",
                    "say": "수집이 멈추거나, 같은 날 두 출처의 값이 다르거나, 예측이 자주 빗나가면 여기에 올라옵니다. 풀릴 때까지는 그날 값을 조심해서 봐야 합니다.",
                    "head": ["어디", "무엇"], "rows": rows,
                    "link": ["ops.html", "수집 상태 보기"] if health["level"] != "ok" else ["forecast.html", "예측 감시 보기"]})
    rank = {"now": 0, "warn": 1, "info": 2}
    out.sort(key=lambda x: rank[x["level"]])  # 같은 단계 안에서는 위에서 넣은 순서 그대로
    return {"list": out, "more": [i["label"] for i in items if i["level"] == "spike_up" and i not in ups[:MAX_UP]]}


def _buyer(items: list[dict], impact: dict, orders: dict) -> tuple[str, str]:
    if not items:
        return WAIT
    ups = _ups(items, impact)[:MAX_UP]
    shelf = {k: v["shelf"] for k, v in orders["chain"].get("items", {}).items()}
    cheap = [i for i in items if i["change"] <= CHEAP and shelf.get(i["label"], 0) >= CHEAP_SHELF]
    low = min(cheap, key=lambda i: i["change"]) if cheap else None
    do, why = [], []
    if ups:
        do.append(f"{_josa('·'.join(i['label'] for i in ups), '은', '는')} 내일 쓸 만큼만 사기")
        won = sum(impact[i["label"]]["won7"] for i in ups)
        why.append(f"평소보다 크게 비쌉니다. 지난 7일 판매로 치면 합쳐서 {money(won)} 더 듭니다.")
    if low:
        do.append(f"{low['label']} 미리 살지 검토")
        why.append(f"{_josa(low['label'], '은', '는')} 평소보다 {abs(low['change']) * 100:.1f}% 싸고 {shelf[low['label']]}일쯤 보관할 수 있습니다(가정).")
    return (", ".join(do), " ".join(why)) if do else ("평소대로 사도 되는 날", "크게 비싸거나 싼 품목이 없습니다.")


def _manager(orders: dict) -> tuple[str, str]:
    pend = _pending(orders)
    soon: dict[str, float] = {}
    for s in orders.get("stock", []):
        for x in s["items"]:
            if x["soon"]:
                soon[x["item"]] = soon.get(x["item"], 0) + x["soon"]
    first = sorted(soon, key=lambda k: -soon[k])[:2]
    use = f"{'·'.join(first)}부터 쓰기" if first else ""
    why = f"매장 재고 가운데 {', '.join(f'{k} {soon[k]:.1f}kg' for k in first)}의 보관 기한이 가깝습니다." if first else "보관 기한이 가까운 재고가 없습니다."
    if pend:
        total = sum(p.get("total") or 0 for p in pend)
        return (f"{_hm(pend[0]['deadline_at'])}까지 발주 {len(pend)}건 확인" + (f", {use}" if use else ""),
                f"제안 금액은 합쳐서 {round(total):,}원입니다. {why}")
    return use or "지금 결정할 일 없음", why


def _menu_owner(orders: dict) -> tuple[str, str]:
    if not orders["costs"].get("menus"):
        return WAIT
    hot = _menus(orders)
    if not hot:
        return "지금 메뉴 그대로", "원가율이 평소보다 크게 오른 메뉴가 없습니다."
    m = hot[0]
    top = next((d for d in m["drivers"] if d.get("delta")), None)
    return (f"{m['name']}에서 {round(m['now'] - m['usual']):,}원 줄일 방법 찾기",
            f"원가율이 {rate(m['ratio_usual'])}에서 {rate(m['ratio_now'])}로 올랐습니다."
            + (f" {top['item']} {top['g']}g이 가장 큰 원인이라, 양이나 곁들임을 바꾸는 쪽부터 볼 만합니다." if top else ""))


def _shipper(items: list[dict]) -> tuple[str, str, str]:
    if not items:
        return *WAIT, "prices.html"
    for i in sorted(items, key=lambda i: -i["change"]):
        ms = [m for m in i["markets"] if m["n"] >= MARKET_MIN_N and m["p"]]
        if len(ms) < 2:
            continue
        best = max(ms, key=lambda m: m["p"])
        gap = best["p"] / i["today"]["price"] - 1
        if gap >= MARKET_GAP:
            return (f"{i['label']} 보낼 곳으로 {best['name']} 시세 확인",
                    f"오늘 평균 {round(best['p']):,}원/{i['basis']}으로 전국보다 {gap * 100:.0f}% 높습니다({best['n']:,}건). 등급·포장·운송비는 반영하지 않았습니다.", f"prices.html#{i['label']}")
    return "평소 보내던 시장 그대로", "거래가 많은 시장 사이에 오늘 값 차이가 크지 않습니다.", "prices.html"


def _data_owner(forecast: dict) -> tuple[str, str]:
    alarms = [a for a in forecast["alarms"] if not a["resolved_at"]]
    r = _learner(forecast)
    waiting = r is not None and not r["champion"] and r["active"] is None
    model = ("학습 모델은 기록이 모자라 대기 중이고, 그동안 단순한 기준선이 예측합니다." if waiting
             else f"지금 예측은 '{forecast['champion']['label']}'이 맡습니다.")
    done = f" 지금까지 {forecast['counts']['scored']:,}개를 채점했습니다." if forecast["counts"]["scored"] else " 채점은 다음 거래일 값이 모이면 시작합니다."
    return (f"경보 {len(alarms)}건 원인 확인" if alarms else "학습에 쓸 기록 쌓기" if waiting else "예측 성적 지켜보기"), model + done


def advice(items: list[dict], impact: dict, orders: dict, forecast: dict, show_orders: bool = True) -> list[dict]:
    """사용자별 오늘의 제안. now: 지금 되는 것, next: 같은 자료와 ML로 넓힐 수 있는 것(아직 없음)."""
    *ship, ship_link = _shipper(items)
    cards = (
        ("구매 담당", "식당 본사", True, _buyer(items, impact, orders), ["prices.html", "품목별 시세"],
         "급등 감지, 다음 거래일 값 예측과 매일 채점", "급등 알림 보내기, 거래처 견적과 경매가 견주기"),
        ("점장", "매장", True, _manager(orders), ["orders.html", "매장별 제안"],
         "판매·재고로 살 양 제안, 사람이 승인", "실제 판매(POS)와 재고 연결, 판매량 예측 학습"),
        ("메뉴·가격 담당", "식당 본사", True, _menu_owner(orders), ["orders.html", "메뉴 원가"] if show_orders else ["prices.html", "재료 시세"],
         "경매가가 바뀌면 메뉴 원가율 다시 계산", "목표 원가율을 넘으면 대체 재료와 가격안 제안"),
        ("산지·출하 담당", "농가·유통", False, ship, [ship_link, "시장별 평균"],
         "시장마다 오늘 평균 비교", "등급·운송비를 넣은 출하 시장 추천"),
        ("데이터·ML 담당", "운영", False, _data_owner(forecast), ["forecast.html", "예측 성적"],
         "모델끼리 겨뤄 나은 쪽으로 교체, 자료 이상 경보", "다른 품목·지역, 거래처 자료로 확장"),
    )
    return [{"who": w, "org": o, "fake": f, "title": t, "why": y, "link": ln, "now": n, "next": x}
            for w, o, f, (t, y), ln, n, x in cards if show_orders or w != "점장"]  # 점장에게 할 말은 발주 제안뿐이다
