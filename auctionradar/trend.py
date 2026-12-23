"""첫 화면의 동향 그래프: 채소·과일·고기·수산물과 그 중분류가 한 달 사이 얼마나 오르내렸나.

배추 500원과 한우 23,000원을 한 그래프에 놓으려고, 품목마다 '한 달 전 값 = 0%'로 바꾼 뒤 묶는다.
- 한 달 전 값: 기준일 28~32일 전 다섯 날 가운데 값이 있는 날의 중앙값(하루만 쓰면 그날의 튐이 전체를 민다)
- 채소·과일: 품목별 변화율을 한 달 동안 팔린 금액으로 가중한 평균. 바구니(품목과 무게)를 고정해, 싼 품목이 많이 팔린 날
  평균이 내려가는 착시를 막는다. 그날 거래가 없는 품목은 바로 앞 값을 그대로 둔다
- 고기: 한우와 돼지를 반씩. 돼지는 대부분 경매를 거치지 않아, 경매 금액으로 가중하면 한우만 보인다
- 수산물: 하루 한 번 조사가격. 자료에 함께 오는 한 달·한 주·하루 전 값으로 선을 잇는다. 물량이 없어 품목마다 같은 무게다
- 한 달 전 값이 없는 품목은 빼고, 아무것도 안 남은 묶음은 그리지 않는다(지어내지 않는다)
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date
from statistics import median

from . import prices
from .timeutil import shift_day

BASE_FROM, BASE_TO = 32, 28  # 한 달 전 = 기준일 32~28일 전
MIN_DAY_SHARE = 0.30  # 고기: 그날 마릿수가 보통의 이만큼은 돼야 쓴다(하루 몇십 마리만 열린 날은 값이 크게 튄다)
TOP_ITEMS = 5

FIELDS = (("veg", "채소"), ("fruit", "과일"), ("meat", "고기"), ("fish", "수산물"))
# 경매 자료의 대분류 이름 → (분야, 쉬운 이름, 보기)
MIDS = {
    "엽경채류": ("veg", "잎채소", "배추·상추"),
    "근채류": ("veg", "뿌리채소", "무·당근"),
    "조미채소류": ("veg", "양념채소", "고추·마늘·파"),
    "과채류": ("veg", "열매채소", "오이·호박"),
    "양채류": ("veg", "서양채소", "브로콜리·파프리카"),
    "버섯류": ("veg", "버섯", "새송이·표고"),
    "서류": ("veg", "감자·고구마", "감자·고구마"),
    "과실류": ("fruit", "나무 과일", "사과·감귤"),
    "과일과채류": ("fruit", "열매 과일", "딸기·토마토"),
}
MEAT = (("meat:hanwoo", "한우"), ("meat:pig", "돼지"), ("meat:yukwoo", "육우"))
MEAT_LINE = ("meat:hanwoo", "meat:pig")
FISH = (
    ("생선", "고등어·갈치", ("고등어", "갈치", "명태", "삼치", "조기", "우럭", "넙치", "꽁치", "가자미", "대구", "임연수")),
    ("오징어·새우", "물오징어·새우", ("물오징어", "새우", "낙지", "주꾸미", "꽃게")),
    ("조개류", "굴·전복", ("굴", "전복", "가리비", "홍합", "바지락", "꼬막")),
    ("건어물·해조", "멸치·김", ("북어", "멸치", "마른", "김", "미역", "다시마", "젓")),
)


def _index(items: list[tuple[str, float, dict[str, float]]], days: list[str], base: tuple[str, str]) -> tuple[list, list[dict]]:
    """[(이름, 무게, {날: 값})] → ([[날, 변화율]…], 품목별 변화). 무게는 고정하고, 빈 날은 앞 값을 잇는다."""
    use = []
    for label, w, by in items:
        ref = [p for d, p in by.items() if base[0] <= d <= base[1] and p > 0]
        if ref and w > 0:
            use.append((label, w, by, median(ref)))
    total = sum(u[1] for u in use)
    if not total:
        return [], []
    last = {u[0]: 0.0 for u in use}
    pts = []
    for d in days:
        hit = False
        for label, _, by, ref in use:
            if by.get(d):
                last[label] = by[d] / ref - 1
                hit = True
        if hit:
            pts.append([d, round(sum(w * last[label] for label, w, _, _ in use) / total, 4)])
    parts = [{"label": label, "change": round(last[label], 4), "share": round(w / total, 4)} for label, w, _, _ in use]
    return pts, sorted(parts, key=lambda p: -p["share"])


def _produce(keep: dict, base: tuple[str, str]) -> tuple[dict[str, list], list[str]]:
    """대분류 이름 → 품목 목록. 지난 날은 다 모인 날만 쓰고, 오늘은 낙찰이 웬만큼 모인 뒤부터 센다."""
    h, cur = keep["history"], keep["day"]
    live = keep["live"] if keep.get("enough", True) else {}
    days = [d for d in h.days if d >= base[0] and h.full_day(d)]
    out: dict[str, list] = defaultdict(list)
    for key in set(h.cells) | set(live):
        group = h.groups.get(key) or ""
        if group not in MIDS:
            continue
        basis = prices.pick_basis(h.cells.get(key, {}), live.get(key))
        per_day = h.cells.get(key, {}).get(basis, {})
        by: dict[str, float] = {}
        amount = 0.0
        for d in days:
            v = h.value(d, per_day[d]) if d in per_day else None
            if v is None or v[2] < 3:
                continue
            by[d] = v[0]
            amount += per_day[d][v[1]][0]
        pts = live.get(key, {}).get(basis, [])
        if len(pts) >= prices.MIN_TODAY_TRADES:
            by[cur] = sum(p.amount for p in pts) / sum(p.base for p in pts)
        out[group].append((h.labels[key][0], amount, by))
    if live and cur not in days:
        days.append(cur)
    return out, days


def _meat(food: dict, start: str) -> dict[str, dict[str, float]]:
    out = {}
    for i in food["meat"]["items"]:
        usual_n = median([p["n"] for p in i["series"]]) if i["series"] else 0
        out[i["key"]] = {p["d"]: p["p"] for p in i["series"] if p["d"] >= start and p["n"] >= usual_n * MIN_DAY_SHARE}
    return out


def _fish(food: dict) -> tuple[dict[str, dict[str, float]], str | None]:
    """품목 이름 → {날: 한 달 전을 1로 본 값}. 한 품목에 품종·크기가 여럿이면 평균한다."""
    day = food["fish"]["day"]
    rows: dict[str, list[dict[str, float]]] = defaultdict(list)
    for i in food["fish"]["items"]:
        ref = i["ago"]["mm1"]
        if not ref or i["date"] != day:
            continue
        by = {shift_day(day, -30): 1.0}
        for k, back in (("ww1", 7), ("dd1", 1)):
            if i["ago"][k]:
                by[shift_day(day, -back)] = i["ago"][k] / ref
        by.update({p["d"]: p["p"] / ref for p in i["series"] if p["d"] > shift_day(day, -30)})
        rows[i["name"]].append(by)
    out = {}
    for name, bys in rows.items():
        both = set.intersection(*(set(b) for b in bys))  # 모두 값이 있는 날만 평균해 구성이 바뀌지 않게
        out[name] = {d: sum(b[d] for b in bys) / len(bys) for d in both}
    return out, day


def _fish_group(name: str) -> str | None:
    if name.startswith("마른") or name.startswith("건"):
        return "건어물·해조"
    return next((g for g, _, words in FISH if any(name == w or (len(w) > 1 and w in name) for w in words)), None)


def snapshot(keep: dict, food: dict) -> dict:
    """keep = prices.snapshot이 남긴 지난 날 집계와 오늘 낙찰. 다시 읽지 않고 함께 쓴다."""
    cur = keep["day"] or food["meat"]["day"]["date"] or food["fish"]["day"]
    if not cur:
        return {"day": None, "base": None, "fields": [], "mids": [], "missing": [label for _, label in FIELDS]}
    base = (shift_day(cur, -BASE_FROM), shift_day(cur, -BASE_TO))
    lines: dict[str, list] = {}
    mids = []

    def mid(field: str, label: str, eg: str, items: list, days: list[str], b: tuple[str, str]) -> None:
        pts, parts = _index(items, days, b)
        if len(pts) >= 2:
            mids.append({"key": f"{field}:{label}", "field": field, "label": label, "eg": eg, "points": pts, "change": pts[-1][1],
                         "items": parts[:TOP_ITEMS], "n": len(parts)})

    groups, days = _produce(keep, base)
    for field in ("veg", "fruit"):
        mine = [g for g, m in MIDS.items() if m[0] == field]
        lines[field] = _index([(f"{g}/{x[0]}", *x[1:]) for g in mine for x in groups.get(g, [])], days, base)[0]
        for g in mine:
            mid(field, MIDS[g][1], MIDS[g][2], groups.get(g, []), days, base)

    meat = _meat(food, base[0])
    mdays = sorted({d for by in meat.values() for d in by})
    if all(any(base[0] <= d <= base[1] for d in meat.get(k, {})) for k in MEAT_LINE):  # 한쪽만 있으면 '고기'라 하지 않는다
        lines["meat"] = _index([(k, 1.0, meat[k]) for k in MEAT_LINE], mdays, base)[0]
    for key, label in MEAT:
        mid("meat", label, "경매 지육", [(label, 1.0, meat.get(key, {}))], sorted(meat.get(key, {})), base)

    fish, fday = _fish(food)
    if fday:
        fb = (shift_day(fday, -30),) * 2
        fdays = sorted({d for by in fish.values() for d in by})
        lines["fish"] = _index([(n, 1.0, by) for n, by in fish.items()], fdays, fb)[0]
        for label, eg, _ in FISH:
            mine_f = [(n, 1.0, by) for n, by in fish.items() if _fish_group(n) == label]
            mid("fish", label, eg, mine_f, sorted({d for _, _, by in mine_f for d in by}), fb)

    fields = [{"key": k, "label": label, "points": lines[k], "change": lines[k][-1][1]} for k, label in FIELDS if len(lines.get(k, [])) >= 2]
    got = {f["key"] for f in fields}
    return {"day": cur, "base": {"from": base[0], "to": base[1]}, "live": keep.get("state") == "진행 중", "fish_day": fday,
            "fields": fields, "mids": mids, "missing": [label for k, label in FIELDS if k not in got],
            "span": (date.fromisoformat(cur) - date.fromisoformat(base[0])).days}
