"""산지 위판장의 활어 값: 해양수산부 위판장별 위탁판매 현황 (공공데이터포털 15056856).

- 어민이 잡은 것을 수협 위판장에서 처음 파는 값이다. 도매시장에 오기 전이라 도매가와 섞지 않고 따로 보인다.
- 판매 한 건씩 온다. csmtUntpc는 한 상자·한 마리 값이라 쓰지 않고, 위판금액 ÷ 위판중량으로 1kg 값을 낸다. 무게나 금액이 빈 줄은 뺀다.
- 한 쪽에 100건까지만 준다(넘기면 오류 12). 하루 2천 건 안팎이라 스무 쪽쯤 된다. 늦게 올라오는 판매가 있어 다음 날 낮에 한 번 더 받아 맞춘다.
- 상태가 '활어'이고 회로 먹는 어종만 어종·조합마다 하루로 합쳐 둔다. 한 건씩은 저장하지 않는다.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from datetime import datetime
from statistics import median

from . import db, prices
from .api import ApiError
from .config import Settings
from .db import num
from .ekape import EkapeClient
from .prices import _r, _sigma, classify
from .timeutil import KST, kst_day, shift_day

PAGE_ROWS = 100
MAX_PAGES = 80
KEEP_DAYS = 400
SERIES_DAYS = 28
USUAL_DAYS = 7
USUAL_WITHIN = 14
MIN_USUAL_DAYS = 3
STALE_DAYS = 7
SETTLED_H = 36  # 그날 0시부터 이만큼 지난 뒤에 받았으면 더 받지 않는다
OUTLIER = 5  # 그날 가운데 값의 5배를 넘거나 5분의 1이 안 되는 줄은 무게를 잘못 적은 것으로 보고 뺀다
TOP_PLACES = 6
RAW = re.compile(r"넙치|볼락|돔|방어|농어|숭어|민어|가자미|도다리|쥐치|능성어|쏨뱅이|붕장어|갯장어|전복|낙지|문어|오징어|꼴뚜기|우렁쉥이|해삼|개불")
PART = "산지 위판가(활어) · 전국 수협 위판장에서 처음 팔린 값 (평소 칸은 최근 7일 가운데 값)"
HOW = "수협 위판장에서 어민이 처음 판 값이고 도매시장 값이 아닙니다. 운송·유통 비용이 붙기 전이고, 파는 곳과 크기가 날마다 달라 도매 값보다 크게 흔들립니다"


def is_raw(name: str, state: str) -> bool:
    return state == "활어" and not name.startswith("기타") and bool(RAW.search(name))


def day_rows(rows: list[dict]) -> dict[tuple[str, str], list[float]]:
    """{(어종, 조합): [금액, 무게, 건수]}"""
    by: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
    for r in rows:
        name = str(r.get("mprcStdCodeNm") or "").strip()
        amt, kg = num(r.get("csmtAmount")), num(r.get("csmtWt"))
        if is_raw(name, str(r.get("kdfshSttusNm") or "").strip()) and amt and kg and amt > 0 and kg > 0:
            by[name].append((str(r.get("mxtrNm") or "").strip() or "(조합 이름 없음)", amt, kg))
    out: dict[tuple[str, str], list[float]] = defaultdict(lambda: [0.0, 0.0, 0])
    for name, sales in by.items():
        mid = median(a / w for _, a, w in sales)
        for place, a, w in sales:
            if mid / OUTLIER <= a / w <= mid * OUTLIER:
                o = out[name, place]
                o[0] += a
                o[1] += w
                o[2] += 1
    return out


class LandingCollector:
    def __init__(self, conn: sqlite3.Connection, client: EkapeClient, s: Settings, now: Callable[[], float]):
        self.conn, self.cl, self.s, self._now = conn, client, s, now

    def _day(self, day: str) -> int:
        """하루를 끝까지 받아 통째로 바꾼다. 중간에 실패하면 전에 받은 값을 그대로 둔다."""
        seen: dict[tuple, dict] = {}
        for page in range(1, MAX_PAGES + 1):
            got = self.cl.fetch("landing", pageNo=str(page), numOfRows=str(PAGE_ROWS), type="xml", baseDt=day.replace("-", ""))
            before = len(seen)
            seen.update({tuple(sorted(r.items())): r for r in got})  # 받는 동안 줄이 밀려 같은 판매가 두 번 올 수 있다
            if len(got) < PAGE_ROWS or len(seen) == before:
                break
        rows = [r for r in seen.values() if str(r.get("csmtDe") or "") in ("", day.replace("-", ""))]
        self.conn.execute("DELETE FROM landings WHERE day = ?", (day,))
        self.conn.executemany("INSERT INTO landings (day, fish, place, amount, weight, n) VALUES (?, ?, ?, ?, ?, ?)",
                              [(day, f, p, a, w, int(n)) for (f, p), (a, w, n) in day_rows(rows).items()])
        self.conn.execute("INSERT OR REPLACE INTO landing_days (day, rows, fetched_at) VALUES (?, ?, ?)", (day, len(rows), int(self._now())))
        self.conn.commit()
        return len(rows)

    def poll(self) -> str:
        now = self._now()
        today = kst_day(now)
        n = self._day(today)
        done = {r["day"]: r["fetched_at"] for r in self.conn.execute("SELECT * FROM landing_days")}

        def due(day: str) -> bool:
            settled = datetime.fromisoformat(day).replace(tzinfo=KST).timestamp() + SETTLED_H * 3600
            return done.get(day, 0) < min(settled, now)

        filled, note = 0, ""
        for back in range(1, self.s.landing_backfill_days + 1):
            day = shift_day(today, -back)
            if not due(day):
                continue
            if back > 1 and (filled >= self.s.landing_fill_per_poll or db.used_today(self.conn, "landing", int(now)) >= self.s.landing_daily_budget / 2):
                break  # 지난날을 채우느라 오늘 몫을 다 쓰지 않는다
            try:
                self._day(day)
                filled += 1
            except ApiError as e:
                note = f" · {day[5:]}에서 멈춤({e.kind})"
                break
        return f"오늘 위판 {n:,}건" + (f" · 지난날 {filled}일 채움" if filled else "") + note

    def purge(self, today: str) -> int:
        old = shift_day(today, -KEEP_DAYS)
        self.conn.execute("DELETE FROM landing_days WHERE day < ?", (old,))
        return self.conn.execute("DELETE FROM landings WHERE day < ?", (old,)).rowcount


# ---- 화면 데이터 --------------------------------------------------------------
def snapshot(conn: sqlite3.Connection, now: int) -> dict:
    today = kst_day(now)
    acc: dict[str, dict[str, dict[str, sqlite3.Row]]] = defaultdict(lambda: defaultdict(dict))
    for r in conn.execute("SELECT * FROM landings WHERE day >= ? ORDER BY day", (shift_day(today, -60),)):
        acc[r["fish"]][r["day"]][r["place"]] = r
    items = []
    for fish, days in acc.items():
        kg = {d: sum(r["weight"] for r in p.values()) for d, p in days.items()}
        cnt = {d: sum(r["n"] for r in p.values()) for d, p in days.items()}
        price = {d: sum(r["amount"] for r in p.values()) / kg[d] for d, p in days.items()}
        enough = [d for d in days if cnt[d] >= prices.MIN_TODAY_TRADES]
        if not enough:
            continue  # 하루에 몇 건씩만 팔린 어종은 시세라고 하기 어렵다
        day = max(enough)  # 이른 아침 한두 건으로 값을 바꾸지 않는다
        if day < shift_day(today, -STALE_DAYS):
            continue
        base = [price[d] for d in enough if shift_day(day, -USUAL_WITHIN) <= d < day][-USUAL_DAYS:]
        usual = median(base) if len(base) >= MIN_USUAL_DAYS else None
        change = round(price[day] / usual - 1, 4) if usual else None
        week = shift_day(day, -7)
        places = sorted(days[day].values(), key=lambda r: -r["weight"])[:TOP_PLACES]
        others = []
        for r in places:
            w = days.get(week, {}).get(r["place"])
            p = r["amount"] / r["weight"]
            others.append({"se": f"{r['place'].replace('수산업협동조합', '수협')} ({r['n']}건)", "price": _r(p), "basis": "kg", "change": round(p / (w["amount"] / w["weight"]) - 1, 4) if w else None})
        before = [d for d in days if d < day]
        items.append({
            "key": f"l:{fish}", "name": fish, "label": f"{fish}(활)", "grade": "", "watch": False, "kind": "survey", "basis": "kg", "field": "fish", "mid": "산지 위판가", "group": "활어",
            "part": PART, "how": HOW, "term": "위판 평균", "by": "위판이 많은 조합", "by_vs": "1주 전보다", "se": "산지", "date": day, "vs": "usual",
            "today": {"price": _r(price[day]), "n": cnt[day]}, "kg": _r(kg[day]),
            "ago": {"usual": _r(usual), "dd1": _r(price[max(before)]) if before else None, "ww1": _r(price.get(week)), "mm1": _r(price.get(shift_day(day, -28))), "yy1": None},
            "change": change, "level": classify(cnt[day], change, _sigma([price[d] for d in sorted(enough)][-SERIES_DAYS:]), True, usual is not None), "others": others,
            "series": [{"d": d, "p": _r(price[d]), "src": "landing", "n": cnt[d]} for d in sorted(enough)][-SERIES_DAYS:],
        })
    items.sort(key=lambda i: -(i["kg"] or 0))
    return {"day": max((i["date"] for i in items), default=None), "items": items}
