"""가상 식당 체인: 매장·메뉴·레시피·판매(모두 지어낸 데이터)와, 실제 경매가로 계산한 메뉴 원가.

실제 데이터는 경매가뿐이다(시세 집계 daily_items, 예측 forecasts). 매장·메뉴·판매가·레시피·판매량·보관일·포장 단위·
유통 배율·단위 무게는 설명을 위해 지어낸 값이다. 화면과 README에 "가상"으로 표시한다.

- 판매(가상 POS)는 매장·메뉴·날짜로 정해지는 결정적 난수로 만든다(다시 돌려도 같은 값). 요일·완만한 계절·
  가끔 단체 손님(×1.35)을 넣어, 수요 예측이 할 일이 있게 했다.
- 매입가 = 경매가(원/kg) × 유통 배율(1.4, 가정). 경매가가 kg이 아닌 단위(단·개·포기)면 단위 무게 가정으로 바꾸고,
  가정이 없는 단위면 그 품목은 원가에서 빼고 "환산 불가"로 보인다.
"""

from __future__ import annotations

import hashlib
import math
import sqlite3
from dataclasses import dataclass
from datetime import date
from statistics import median

from .forecast import LABEL, champion, closed_day, observations
from .prices import WATCH, load_history, pick_basis
from .timeutil import shift_day

MARKUP = 1.4  # 경매가 → 식당 매입가(유통·운송·손질, 가정)
PRICE_DAYS = 60  # 원가 계산에 읽는 지난 날(달력 일)
TREND = 28  # 원가율 추이(거래일)
USUAL = 7  # 평소 = 직전 7거래일 값의 중앙값
STALE_DAYS = 3  # 경매가가 이 날 수보다 오래되면 가격 신호를 쓰지 않는다
COST_ALERT = 0.02  # 원가율이 평소보다 2%p 넘게 오르면 경고


@dataclass(frozen=True)
class Store:
    id: str
    name: str
    area: str
    base: dict[str, float]  # 메뉴별 하루 기본 판매(그릇)
    week: tuple[float, ...]  # 요일 배수(월~일)
    phase: float  # 계절 흔들림의 위상


@dataclass(frozen=True)
class Menu:
    id: str
    name: str
    price: int  # 판매가(원)
    other: int  # 경매가로 잡지 않는 재료비(고기·두부·쌀·양념 등, 원/그릇, 고정)
    recipe: dict[str, float]  # 품목 → g/그릇


@dataclass(frozen=True)
class Item:
    shelf: int  # 받은 날부터 쓸 수 있는 날 수
    pack: float  # 주문 단위(kg)
    units: dict[str, float]  # kg이 아닌 경매 단위 하나의 무게(kg, 가정)


CHAIN_NAME = "가상 식당 체인"

MENUS: tuple[Menu, ...] = (
    Menu("kimchi", "김치찌개 정식", 9000, 1900,
         {"배추": 150, "무": 30, "대파": 20, "양파": 40, "마늘": 8, "청양고추": 5}),
    Menu("doenjang", "된장찌개 정식", 8500, 1300,
         {"애호박": 60, "감자": 50, "양파": 40, "대파": 15, "새송이": 30, "청양고추": 5, "마늘": 5}),
    Menu("jeyuk", "제육쌈밥 정식", 10000, 2600,
         {"양파": 70, "대파": 25, "당근": 25, "양배추": 50, "마늘": 10, "청양고추": 6, "상추": 40, "깻잎": 8}),
    Menu("bibim", "채소 비빔밥", 9000, 1500,
         {"시금치": 40, "당근": 25, "애호박": 30, "상추": 25, "오이": 30, "새송이": 25, "무": 25}),
)

STORES: tuple[Store, ...] = (
    Store("s1", "가상 1호점", "오피스 상권", {"kimchi": 110, "doenjang": 80, "jeyuk": 100, "bibim": 60},
          (1.0, 1.0, 1.0, 1.0, 0.95, 0.45, 0.30), 0.0),
    Store("s2", "가상 2호점", "주거 상권", {"kimchi": 70, "doenjang": 65, "jeyuk": 55, "bibim": 55},
          (0.85, 0.85, 0.9, 0.95, 1.05, 1.3, 1.2), 2.1),
    Store("s3", "가상 3호점", "대학가", {"kimchi": 85, "doenjang": 50, "jeyuk": 120, "bibim": 75},
          (1.0, 1.0, 1.0, 0.95, 0.85, 0.5, 0.4), 4.2),
)

ITEMS: dict[str, Item] = {
    "배추": Item(7, 5.0, {"포기": 2.5}),
    "무": Item(10, 5.0, {"개": 1.5}),
    "양파": Item(30, 5.0, {}),
    "대파": Item(5, 1.0, {"단": 1.0}),
    "마늘": Item(30, 1.0, {}),
    "감자": Item(21, 5.0, {}),
    "당근": Item(14, 2.0, {}),
    "애호박": Item(5, 2.0, {"개": 0.3}),
    "오이": Item(5, 2.0, {"개": 0.2}),
    "양배추": Item(10, 3.0, {"개": 1.5, "포기": 1.5}),
    "청양고추": Item(7, 0.5, {}),
    "상추": Item(3, 1.0, {}),
    "깻잎": Item(4, 0.5, {}),
    "시금치": Item(3, 1.0, {}),
    "새송이": Item(7, 1.0, {}),
}

STORE_BY = {s.id: s for s in STORES}
MENU_BY = {m.id: m for m in MENUS}
# 레시피에 쓰는 품목(관심 품목 순서)
USED = tuple(label for label, _, _ in WATCH if any(label in m.recipe for m in MENUS))


# ---- 가상 판매 -------------------------------------------------------------------
def _uniform(*parts: str) -> tuple[float, float]:
    h = hashlib.sha256("|".join(parts).encode("utf-8")).digest()
    return int.from_bytes(h[:8], "big") / 2**64, int.from_bytes(h[8:16], "big") / 2**64


def expected_servings(store: Store, menu: Menu, day: str) -> float:
    d = date.fromisoformat(day)
    season = 1 + 0.06 * math.sin(2 * math.pi * d.toordinal() / 56 + store.phase)
    return store.base[menu.id] * store.week[d.weekday()] * season


def servings(store: Store, menu: Menu, day: str) -> int:
    """그날 판매 그릇 수(가상). 같은 매장·메뉴·날짜면 늘 같은 값."""
    u1, u2 = _uniform("sales", store.id, menu.id, day)
    z = math.sqrt(-2 * math.log(max(u1, 1e-12))) * math.cos(2 * math.pi * u2)
    event = 1.35 if _uniform("event", store.id, day)[0] < 0.04 else 1.0  # 가끔 단체 손님
    return max(0, round(expected_servings(store, menu, day) * event * math.exp(0.12 * z - 0.0072)))


def usage(sales: dict[str, float]) -> dict[str, float]:
    """메뉴별 그릇 수 → 품목별 kg."""
    out: dict[str, float] = {}
    for mid, n in sales.items():
        for item, g in MENU_BY[mid].recipe.items():
            out[item] = out.get(item, 0.0) + n * g / 1000
    return out


# ---- 경매가 → 원/kg ----------------------------------------------------------------
def kg_factor(item: str, basis: str) -> float | None:
    """경매 기준 단위 하나가 몇 kg인지. kg이면 1, 가정이 없는 단위면 None."""
    if basis == "kg":
        return 1.0
    return ITEMS[item].units.get(basis)


def item_prices(conn: sqlite3.Connection, now: float) -> dict:
    """관심 품목의 경매가(원/kg): 마지막 거래일 값, 평소(직전 7거래일 중앙값), 다음 거래일 예측(지금 챔피언), 추이."""
    closed = closed_day(now)
    h = load_history(conn, shift_day(closed, -PRICE_DAYS), shift_day(closed, 1))
    champ = champion(conn)["model"]
    fc_base = conn.execute("SELECT MAX(base_date) FROM forecasts WHERE base_date <= ?", (closed,)).fetchone()[0]
    preds = {}
    if fc_base:
        for r in conn.execute(
                "SELECT item_key, basis, base_price, pred, lo, hi FROM forecasts "
                "WHERE base_date = ? AND model = ? AND item_key LIKE 'w:%'", (fc_base, champ)):
            preds[r["item_key"]] = r
    out: dict[str, dict] = {}
    for item in USED:
        key = f"w:{item}"
        per = h.cells.get(key, {})
        row: dict = {"item": item, "basis": None, "factor": None, "day": None, "price": None, "usual": None,
                     "pred": None, "lo": None, "hi": None, "src": None, "series": [], "note": None}
        out[item] = row
        if not per:
            row["note"] = "경매 자료 없음"
            continue
        basis = pick_basis(per)
        f = kg_factor(item, basis)
        row["basis"], row["factor"] = basis, f
        if f is None:
            row["note"] = f"'{basis}' 단위를 kg으로 바꿀 가정이 없어 원가에서 뺌"
            continue
        o = observations(h, key, basis, closed)
        if not o.days:
            row["note"] = "경매 자료 없음"
            continue
        row["day"], row["price"], row["src"] = o.days[-1], round(o.p[-1] / f, 1), o.src[-1]
        prev = o.p[-1 - USUAL:-1]
        if len(prev) >= 3:
            row["usual"] = round(median(prev) / f, 1)
        row["series"] = [[d, round(p / f, 1)] for d, p in zip(o.days[-TREND:], o.p[-TREND:])]
        r = preds.get(key)
        if r is not None and fc_base == o.days[-1] and r["basis"] == basis:
            row["pred"], row["lo"], row["hi"] = (round(r[c] / f, 1) for c in ("pred", "lo", "hi"))
    return {"champion": champ, "champion_label": LABEL.get(champ, champ), "forecast_base": fc_base,
            "closed": closed, "items": out}


def _cost(menu: Menu, price_of) -> tuple[float, list[str]]:
    total, missing = float(menu.other), []
    for item, g in menu.recipe.items():
        p = price_of(item)
        if p is None:
            missing.append(item)
            continue
        total += g / 1000 * p * MARKUP
    return total, missing


def menu_costs(pr: dict) -> dict:
    """메뉴별 원가(원/그릇)와 원가율: 평소·오늘(마지막 거래일)·다음 거래일 예측. 원인 품목과 원가율 추이."""
    items = pr["items"]

    def field(name: str):
        def get(item: str) -> float | None:
            r = items.get(item) or {}
            v = r.get(name)
            return v if v is not None else r.get("price")  # 평소·예측이 없으면 오늘 값
        return get

    menus = []
    for m in MENUS:
        now_c, missing = _cost(m, lambda i: (items.get(i) or {}).get("price"))
        usual_c, _ = _cost(m, field("usual"))
        next_c, _ = _cost(m, field("pred"))
        known = len(m.recipe) - len(missing)
        drivers = []
        for item, g in m.recipe.items():
            r = items.get(item) or {}
            if r.get("price") is None:
                continue
            base = r.get("usual") if r.get("usual") is not None else r["price"]
            drivers.append({"item": item, "g": g, "delta": round(g / 1000 * (r["price"] - base) * MARKUP, 1),
                            "now": round(g / 1000 * r["price"] * MARKUP, 1)})
        drivers.sort(key=lambda d: -abs(d["delta"]))
        menus.append({
            "id": m.id, "name": m.name, "price": m.price, "other": m.other, "recipe": m.recipe,
            "known": known, "missing": missing,
            "usual": round(usual_c) if known else None, "now": round(now_c) if known else None,
            "next": round(next_c) if known else None,
            "ratio_usual": round(usual_c / m.price, 4) if known else None,
            "ratio_now": round(now_c / m.price, 4) if known else None,
            "ratio_next": round(next_c / m.price, 4) if known else None,
            "alert": bool(known and (now_c - usual_c) / m.price >= COST_ALERT),
            "drivers": drivers[:4],
        })
    # 원가율 추이: 그날까지 마지막으로 알려진 값으로 채운다. 경매가가 한 번도 없던 품목은 원가처럼 빼고,
    # 나머지 품목 값이 다 있는 날만
    series = {i: dict((d, p) for d, p in (items.get(i) or {}).get("series", [])) for i in USED}
    days = sorted({d for s in series.values() for d in s})[-TREND:]
    trend: dict[str, list] = {m.id: [] for m in MENUS}
    last: dict[str, float] = {}
    first_days = sorted({d for s in series.values() for d in s})
    for d in first_days:
        for i in USED:
            if d in series[i]:
                last[i] = series[i][d]
        if d not in days:
            continue
        for m in MENUS:
            known = [i for i in m.recipe if series[i]]
            if known and all(i in last for i in known):
                c, _ = _cost(m, lambda i: last.get(i))
                trend[m.id].append([d, round(c / m.price, 4)])
    return {"menus": menus, "trend": trend, "days": days}
