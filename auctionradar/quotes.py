"""소·돼지 경매 말고 고기 값: 한우 부위별·제주 돼지(하루 한 번 집계), 닭·오리·계란(하루 한 번 발표)과 소고기·양고기 수입 단가(한 달에 한 번).

닭·오리·계란 = 축산물품질평가원 가금산물 일일거래가격 (공공데이터포털 15073985).
- 응답은 typeName(생체·도체·산지…)마다 한 줄이고, 규격·거래처별 값이 칸으로 나뉜다. 0은 그날 값이 없다는 뜻이라 버린다.
- type 인자를 주어도 다른 종류가 섞여 오는 기능이 있어(2026-12-25 확인) 늘 typeName으로 가른다.
- 단위는 명세에 없다. 평가원 다봄 화면과 같은 날 값을 맞춰 보고 정했다: 계란은 30개, 닭·오리는 1kg.

한우 부위별·제주 돼지 = 축산물품질평가원 축산물 경락가격정보 (15057912).
- 부위별은 도매시장에서 부분육(뼈를 발라 부위로 나눈 고기)이 팔린 하루 평균이다. 실시간 소 경매의 지육 값과 다르다.
- 여러 날을 물으면 합쳐 줄 수 있어 하루씩 묻는다. 쉬는 날은 값이 비어 온다. 다시 묻지 않게 빈 날도 표시(MARK)를 남긴다.
- 단위는 명세에 없어 값의 크기로 1kg이라고 보았다(2026-12-24 한우 안심 127,187 · 제주 돼지 5,508).

소고기·양고기·염소고기 = 관세청 품목별 국가별 수출입실적 (15100475). 들여온 금액(달러) ÷ 무게(kg).
- 소고기는 HS 0201(냉장)·0202(냉동)이고 미국산과 호주산을 섞지 않는다. 양고기는 HS 0204이고 호주·뉴질랜드를 무게로 가중한다.
- 나라와 냉장·냉동, 뼈 유무로만 나뉜다. 부위나 와규 같은 품종은 가를 수 없다.
- 관세·운송·유통 비용이 붙기 전 값이라 식당이 사는 값과 다르다. 원으로 바꾸지 않고 달러 그대로 보인다.

1주 전(수입 단가는 한 달 전)과 견준다. 고기 경매와 하루 호출 몫을 따로 세고, 한 자료가 실패해도 나머지는 받는다.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime

from . import db, prices
from .api import ApiError
from .config import Settings
from .db import num
from .ekape import EkapeClient
from .prices import _r, classify
from .timeutil import kst_day, shift_day

FILL_DAYS = 400  # 1년 전 값까지 견줄 수 있게
CHUNK_DAYS = 90
REFRESH_DAYS = 14
PAGE_ROWS = 500
SERIES_DAYS = 28
SERIES_MONTHS = 24
STALE_DAYS = 14  # 마지막 발표가 이보다 오래되면 보이지 않는다
STALE_MONTH_DAYS = 100
COUNTRY = {"US": "미국", "AU": "호주", "NZ": "뉴질랜드"}
TRADES: tuple[tuple[str, str], ...] = (("0201", "US"), ("0201", "AU"), ("0202", "US"), ("0202", "AU"), ("0204", "AU"), ("0204", "NZ"))  # (HS 4자리, 나라)
# (기능, type 인자)
FEEDS: tuple[tuple[str, str], ...] = (("chicken", ""), ("chicken_farm", "1"), ("chicken_farm", "2"), ("native", ""), ("egg", "1"), ("egg", "2"), ("duck", "1"), ("duck", "2"))
CUTS = ("안심", "등심", "채끝", "특수부위", "갈비", "양지", "목심", "앞다리", "우둔", "설도", "사태", "꼬리", "우족", "사골")
TABLES = ("beef_cut", "jeju_pig")
MARK = "_"  # 이날을 물었다는 표시. 값은 0
TABLE_RECHECK = 3  # 최근 며칠은 늦게 올라올 수 있어 다시 묻는다
TABLE_BACK = (*range(TABLE_RECHECK + 1, 39), *range(363, 369))  # 한 달 흐름과 1년 전 이맘때
SHOP = (("mart", "대형마트"), ("franchise", "프랜차이즈"), ("agency", "대리점"))
EGGS = (("verybig", "왕란(2XL)"), ("big", "대란(L)"), ("medium", "중란(M)"), ("small", "소란(S)"))
SIZES = (("big", "큰 닭"), ("medium", "중간 닭"), ("small", "작은 닭"))
# (키, 이름, 기능, typeName, 앞세울 칸(앞에서부터 값이 있는 것), 단위, 구분, 같은 자료의 다른 칸, 묶음)
DAILY: tuple[tuple, ...] = (
    *((f"q:cut:{c}", f"한우 {c}", "beef_cut", c, ("hanAvgT",), "kg", "부분육 평균", (), "한우 부위") for c in CUTS),
    ("q:jeju-black", "제주 흑돼지", "jeju_pig", "E제외", ("blackTotPrice",), "kg", "지육 · 등외 제외", (), "제주 돼지"),
    ("q:jeju", "제주 돼지 (흑돼지 빼고)", "jeju_pig", "E제외", ("publicTotPrice",), "kg", "지육 · 등외 제외", (), "제주 돼지"),
    ("q:chicken", "닭고기", "chicken", "도체", ("avg",), "kg", "도매 평균", SHOP, "닭"),
    ("q:native", "토종닭", "native", "도체", ("average",), "kg", "도매 평균", SHOP, "닭"),
    ("q:chicken-farm", "산닭(육계)", "chicken_farm", "생체", ("big", "medium", "small"), "kg", "산지", SIZES, "닭"),
    ("q:duck", "오리고기", "duck", "도체", ("price", "verybig"), "kg", "도매", (), "오리"),
    ("q:duck-farm", "산오리", "duck", "산지", ("price", "verybig"), "kg", "산지", (), "오리"),
    ("q:egg", "계란 특란(XL)", "egg", "산지", ("special",), "30개", "산지", EGGS, "계란"),
    ("q:egg-wholesale", "계란 특란(XL) 도매", "egg", "도매", ("special",), "30개", "도매", EGGS, "계란"),
)
PART_OF = {
    "beef_cut": ("한우 부위별 · 도매시장 부분육 하루 평균 (평소 칸은 1주 전 값)", "뼈를 발라 부위로 나눈 고기가 도매시장에서 팔린 하루 평균입니다. 모든 등급을 합친 값입니다"),
    "jeju_pig": ("제주 돼지 · 하루 평균 (평소 칸은 1주 전 값)", "제주에서 경매한 지육(손질해 통째로 매단 고기)의 하루 평균입니다"),
}
PART_DAILY = "닭·오리·계란 · 하루 한 번 발표 (평소 칸은 1주 전 값)"
PART_BEEF = "수입 소고기 단가 · 한 달에 한 번 (평소 칸은 한 달 전 값)"
PART_MONTHLY = "양고기·염소고기 수입 단가 · 한 달에 한 번 (평소 칸은 한 달 전 값)"
_BEEF = (("020130", "냉장, 뼈 없는 것"), ("020120", "냉장, 뼈 있는 것"), ("020230", "냉동, 뼈 없는 것"), ("020220", "냉동, 뼈 있는 것"))
_LAMB = ("AU", "NZ")
# (키, HS 6자리, 이름, 무게로 가중해 한 값으로 묶을 나라, 세부에 나란히 보일 나라, 갈래, 묶음 제목)
MONTHLY: tuple[tuple, ...] = (
    *((f"q:{hs}:{cc}", hs, f"{COUNTRY[cc]}산 소고기 ({name})", (cc,), ("US", "AU"), "수입 소고기", PART_BEEF) for cc in ("US", "AU") for hs, name in _BEEF),
    ("q:020423", "020423", "양고기 뼈 없는 것 (냉장)", _LAMB, _LAMB, "양고기", PART_MONTHLY),
    ("q:020422", "020422", "양고기 뼈 있는 것 (냉장)", _LAMB, _LAMB, "양고기", PART_MONTHLY),
    ("q:020443", "020443", "양고기 뼈 없는 것 (냉동)", _LAMB, _LAMB, "양고기", PART_MONTHLY),
    ("q:020442", "020442", "양고기 뼈 있는 것 (냉동)", _LAMB, _LAMB, "양고기", PART_MONTHLY),
    ("q:020450", "020450", "염소고기", _LAMB, _LAMB, "염소고기", PART_MONTHLY),
)


def _ymd(raw: object) -> str | None:
    s = "".join(c for c in str(raw or "") if c.isdigit())
    try:
        return datetime.strptime(s, "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def _month(day: str, back: int) -> str:
    """back달 전의 첫날."""
    m = int(day[:4]) * 12 + int(day[5:7]) - 1 - back
    return f"{m // 12}-{m % 12 + 1:02d}-01"


class QuoteCollector:
    def __init__(self, conn: sqlite3.Connection, client: EkapeClient, s: Settings, now: Callable[[], float]):
        self.conn, self.cl, self.s, self._now = conn, client, s, now

    def _save(self, rows: list[tuple]) -> None:
        self.conn.executemany("INSERT OR REPLACE INTO quotes (day, src, type, field, price, qty) VALUES (?, ?, ?, ?, ?, ?)", rows)
        self.conn.commit()

    def _feed(self, api: str, type_: str, start: str, end: str) -> int:
        q = {"startYmd": start.replace("-", ""), "endYmd": end.replace("-", ""), "pageNo": "1", "numOfRows": str(PAGE_ROWS)} | ({"type": type_} if type_ else {})
        rows = []
        for r in self.cl.fetch(api, **q):
            day, name = _ymd(r.get("modYmd")), str(r.get("typeName") or "").strip()
            if not day or not name:
                continue
            rows += [(day, api, name, k, p, None) for k, v in r.items() if k not in ("modYmd", "typeName") and (p := num(v)) and p > 0]
        self._save(rows)
        return len(rows)

    def _table(self, api: str, day: str) -> int:
        """하루치 표(부위별·등급별). 평균 값 칸만 남긴다."""
        ymd = day.replace("-", "")
        rows = [(day, api, "", MARK, 0.0, None)]
        for r in self.cl.fetch(api, startYmd=ymd, endYmd=ymd):
            name = str(r.get("cutmeatName") or r.get("gradeName") or "").strip()
            rows += [(day, api, name, f, p, num(r.get(c))) for f, c in (("hanAvgT", "hanBoxCnt"), ("publicTotPrice", "totCnt"), ("blackTotPrice", "blackTotCnt"))
                     if name and (p := num(r.get(f))) and p > 0]
        self._save(rows)
        return len(rows) - 1

    def _trade(self, hs4: str, cc: str, first: str, last: str) -> int:
        """달·품목마다 금액과 무게를 더해 1kg 값을 낸다. '총계' 줄은 달이 없어 저절로 빠진다."""
        acc: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0])
        for r in self.cl.fetch("trade", strtYymm=first[:7].replace("-", ""), endYymm=last[:7].replace("-", ""), hsSgn=hs4, cntyCd=cc):
            y, _, m = str(r.get("year") or "").partition(".")
            usd, kg = num(r.get("impDlr")), num(r.get("impWgt"))
            if not (y.isdigit() and m.isdigit()) or not usd or not kg:
                continue
            a = acc[f"{y}-{int(m):02d}-01", str(r.get("hsCd") or "")[:6]]
            a[0] += usd
            a[1] += kg
        self._save([(day, "trade", cc, hs, usd / kg, kg) for (day, hs), (usd, kg) in acc.items()])
        return len(acc)

    def behind(self) -> bool:
        """한 번도 받지 않은 자료가 있는지(새 버전에서 자료가 늘었을 때)."""
        have = {r[0] for r in self.conn.execute("SELECT DISTINCT src FROM quotes")}
        return any(t not in have for t in TABLES) or any(db.get_meta(self.conn, f"quote_trade_{h}_{c}") is None for h, c in TRADES)

    def poll(self) -> str:
        today = kst_day(self._now())
        n, fails = 0, []

        def attempt(fn: Callable[..., int], *a) -> bool:
            nonlocal n
            try:
                n += fn(*a)
                return True
            except ApiError as e:
                fails.append(e)
                return False

        tried = 0
        for api, type_ in FEEDS:
            tried += 1
            if not attempt(self._feed, api, type_, shift_day(today, -REFRESH_DAYS), today):
                continue
            mark = f"quote_fill_{api}{type_}"
            if db.get_meta(self.conn, mark) is None:  # 처음 한 번만 지난 1년 남짓을 채운다
                spans = [(shift_day(today, -min(b + CHUNK_DAYS, FILL_DAYS)), shift_day(today, -b)) for b in range(REFRESH_DAYS, FILL_DAYS, CHUNK_DAYS)]
                if all(attempt(self._feed, api, type_, *sp) for sp in spans):
                    db.set_meta(self.conn, mark, today)
        for api in TABLES:
            tried += 1
            have = {r[0] for r in self.conn.execute("SELECT day FROM quotes WHERE src = ? AND field = ?", (api, MARK))}
            days = [shift_day(today, -b) for b in range(TABLE_RECHECK + 1)] + [d for b in TABLE_BACK if (d := shift_day(today, -b)) not in have]
            for d in days:
                if not attempt(self._table, api, d):
                    break  # 남은 날은 다음 차례에
        for hs4, cc in TRADES:
            mark = f"quote_trade_{hs4}_{cc}"
            last = db.get_meta(self.conn, mark)
            if last == today:
                continue  # 한 달에 한 번 바뀌므로 하루 한 번이면 된다
            tried += 1
            done = attempt(self._trade, hs4, cc, _month(today, 12), _month(today, 1))
            if done and last is None:
                done = attempt(self._trade, hs4, cc, _month(today, 24), _month(today, 13))
            if done:
                db.set_meta(self.conn, mark, today)
        if fails and len(fails) >= tried:
            raise fails[0]
        day = self.conn.execute("SELECT MAX(day) FROM quotes WHERE src != 'trade' AND price > 0").fetchone()[0]
        return f"발표일 {day[5:] if day else '-'} · 값 {n:,}개" + (f" · 실패 {len(fails)}번({fails[0].kind})" if fails else "")

    def purge(self, today: str) -> int:
        cur = self.conn.execute("DELETE FROM quotes WHERE day < ?", (shift_day(today, -800),))
        return cur.rowcount


# ---- 화면 데이터 --------------------------------------------------------------
def _near(by_day: dict[str, float], day: str, back: int, slack: int) -> float | None:
    """back일 전, 없으면 그보다 slack일까지 더 앞선 날의 값."""
    for b in range(back, back + slack + 1):
        if (v := by_day.get(shift_day(day, -b))) is not None:
            return v
    return None


def _item(key: str, label: str, by_day: dict[str, float], ago: dict, vs: str, **more) -> dict:
    day = max(by_day)
    base = ago[vs]
    change = round(by_day[day] / base - 1, 4) if base else None
    return {"key": key, "name": label, "label": label, "grade": "", "watch": False, "kind": "survey", "date": day, "vs": vs,
            "today": {"price": _r(by_day[day]), "n": 1}, "ago": {k: _r(v) for k, v in ago.items()}, "change": change,
            "level": classify(prices.MIN_TODAY_TRADES, change, None, True, change is not None), **more}


def snapshot(conn: sqlite3.Connection, now: int) -> dict:
    today = kst_day(now)
    val: dict[tuple[str, str, str], dict[str, float]] = defaultdict(dict)
    kg: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
    for r in conn.execute("SELECT * FROM quotes WHERE price > 0 ORDER BY day"):
        val[r["src"], r["type"], r["field"]][r["day"]] = r["price"]
        if r["src"] == "trade":
            kg[r["type"], r["field"]][r["day"]] = r["qty"]
    items = []
    for key, label, src, type_, fields, basis, se, cols, group in DAILY:
        have = [f for f in fields if val.get((src, type_, f))]
        if not have:
            continue
        lead = max(have, key=lambda f: (max(val[src, type_, f]), -fields.index(f)))  # 가장 최근까지 발표되는 규격. 날마다 규격을 바꿔 잇지 않는다
        by_day = val[src, type_, lead]
        day = max(by_day)
        if day < shift_day(today, -STALE_DAYS):
            continue
        ago = {"dd1": max((d, p) for d, p in by_day.items() if d < day)[1] if len(by_day) > 1 else None,
               "ww1": _near(by_day, day, 7, 4), "mm1": _near(by_day, day, 30, 6), "yy1": _near(by_day, day, 365, 10)}
        others = []
        for f, name in cols:
            o = val.get((src, type_, f), {})
            if f != lead and day in o:
                w = _near(o, day, 7, 4)
                others.append({"se": name, "price": _r(o[day]), "basis": basis, "change": round(o[day] / w - 1, 4) if w else None})
        part, how = PART_OF.get(src, (PART_DAILY, ""))
        size = dict(SIZES).get(lead) if src == "chicken_farm" else None
        items.append(_item(key, label, by_day, ago, "ww1", basis=basis, se=f"{se} · {size}" if size else se, group=group, part=part, others=others, **({"how": how, "term": "하루 평균"} if how else {}),
                           series=[{"d": d, "p": _r(p), "src": "quote", "n": 1} for d, p in sorted(by_day.items())][-SERIES_DAYS:]))
    for key, hs, label, mix, show, group, part in MONTHLY:
        usd: dict[str, float] = defaultdict(float)
        wt: dict[str, float] = defaultdict(float)
        for cc in mix:
            for d, w in kg.get((cc, hs), {}).items():
                usd[d] += val["trade", cc, hs][d] * w
                wt[d] += w
        if not wt or max(wt) < shift_day(today, -STALE_MONTH_DAYS):
            continue
        by_day = {d: usd[d] / wt[d] for d in wt}
        day = max(by_day)
        last = _month(day, 1)
        others = []
        for cc in show:
            o = val.get(("trade", cc, hs), {})
            if day in o:
                others.append({"se": f"{COUNTRY[cc]} ({kg[cc, hs][day] / 1000:,.0f}톤)", "price": _r(o[day], 2), "basis": "kg", "change": round(o[day] / o[last] - 1, 4) if o.get(last) else None})
        it = _item(key, label, by_day, {"dd1": None, "ww1": None, "mm1": by_day.get(last), "yy1": by_day.get(_month(day, 12))}, "mm1", basis="kg", cur="달러", monthly=True,
                   se=f"{'·'.join(COUNTRY[c] for c in mix)} 수입", group=group, part=part, others=others,
                   series=[{"d": d, "p": _r(p, 2), "src": "trade", "n": 1} for d, p in sorted(by_day.items())][-SERIES_MONTHS:])
        it["today"]["price"] = _r(by_day[day], 2)
        it["ago"] = {k: _r(v, 2) for k, v in it["ago"].items()}
        items.append(it)
    return {"day": max((i["date"] for i in items if not i.get("monthly")), default=None),
            "month": max((i["date"] for i in items if i.get("monthly")), default=None), "items": items}
