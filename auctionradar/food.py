"""고기·수산물 시세.

고기 = 축산물품질평가원 실시간 소·돼지 경매. 낙찰 한 마리씩, 경매시각(시:분)과 원/kg 값이 온다.
- 값은 부위가 아니라 지육(도축해 머리·내장 등을 뺀 몸통) 1kg 값이다. 하루 값은 무게로 가중한 평균이다.
- API는 새 낙찰부터 번호(auctRank)를 매겨 준다. startNo·endNo는 그 번호 범위다. 그래서 1번부터 받다가
  이미 가진 낙찰이 나오면 멈춘다(증분). 늦게 끼어든 낙찰은 전체를 다시 받아 채운다.
- 돼지는 한 번에 1,000마리까지 주지만 소는 얼마를 요청해도 10마리씩 준다(2026-12-23 확인). 하루 3,000마리가 넘는 날이
  있어 전체를 다시 받을 수 없다. 돼지는 두 시간마다 전체를 맞추고, 소는 가진 수 다음 번호부터 끝까지 받는다(_tail). 끝까지 받은 날은 닫고(closed) 다시 부르지 않는다.
- 지난날은 평가원의 등급별 경락가격(전국 하루 평균, 하루에 축종마다 호출 1번)으로 먼저 채운다. 돼지는 낙찰을 다 받은 날부터 낙찰 값으로 바꾼다.
- 값이 0인 행은 유찰로 보고 시세에서 뺀다. 돼지 평균은 탕박만, 등외를 빼고 낸다(다봄 화면과 같은 기준).

수산물 = 한국농수산식품유통공사 도·소매 조사가격. 하루 한 번 조사한 평균이라 경매도 실시간도 아니다.
- 낙찰이 아니므로 '평소' 대신 자료에 함께 오는 1주 전 값과 견준다.
- 무게 단위는 원/kg으로 바꾸고, 마리·속·장 등은 조사 단위 그대로 둔다. 조사가격에 든 축산물(소매 등)은 고기 묶음 아래에 따로 둔다.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from statistics import median

from . import db, landing, prices, quotes
from .api import ApiError, KatClient
from .config import Settings
from .db import num
from .ekape import EkapeClient
from .prices import _quantile, _r, _sigma, _wavg, basis_of, classify
from .timeutil import KST, kst_day, shift_day
from .trend import BASE_FROM, BASE_TO, MIN_DAY_SHARE

KINDS = ("cattle", "pig")
MAX_PAGES = 250  # 하루치를 받다 끝없이 돌지 않게
SMALL_PAGE = 100  # 한 번에 이보다 적게 주면 끝까지 받기에 호출이 많이 든다
DAY_COST = 350  # 소의 하루치 낙찰을 다 받는 데 들 수 있는 호출(3,500마리를 10마리씩)
MISS_OK = 0.02  # 이만큼까지 빠진 날은 다 받은 날로 친다
OFFICIAL_PER_RUN = 10
SUMMARY_DAYS = 7  # 시장별 경매시황에 값이 남아 있는 날 (2026-12-23 확인)
META_OFFICIAL = "meat_official_day2"  # 세는 방법이 바뀌면 이름을 바꿔 다시 받는다
GRADE = re.compile(r"(1\+\+|1\+|1|2|3)(등급)?")  # 품질 등급 줄만. 평균·등외제외·육량등급처럼 같은 마리를 다시 세는 줄과 등외는 뺀다
USUAL_WITHIN = 14  # 평소는 이 안의 날로만 낸다(달력 일). 지난날을 띄엄띄엄 채우는 동안 한 달 전 값이 섞이지 않게
WHOLE = "closed = 1 AND last_full_at IS NOT NULL"  # 끝까지 받은 날. 나머지 날의 평균은 지난 값으로 쓰지 않는다
READ_DAYS = 60  # 화면이 읽는 지난 날(달력 일)
DAY_DONE_HOUR = 17  # 이 시각이 지나야 그날 경매가 다 모였다고 본다(가장 늦은 제주 돼지가 16시에 끝난다)
SURVEY_CTGRY = {"600": "fish", "500": "meat", "100": "farm", "200": "farm", "300": "farm", "400": "farm"}  # 부류 → 쓰는 곳
CTGRY_NAME = {"100": "식량작물", "200": "채소류", "300": "특용작물", "400": "과일류", "500": "축산물", "600": "수산물"}
FARM_FIELD = {"200": "veg", "400": "fruit"}  # 경매에 없는 농산물을 놓을 묶음. 나머지는 '그 밖'
SURVEY_SERIES = 28
SURVEY_STALE = 30  # 가장 새 조사일이 이보다 오래되면 보이지 않는다
HANJA = {"大": "대", "中": "중", "小": "소"}  # 조사가격의 크기 표기
WHOLESALE = "02"  # 구분 코드: 중도매

# (키, 이름, 축종, 고르는 조건). 같은 낙찰이 '한우 전체'와 '한우 1++'에 함께 들어간다
ITEMS: tuple[tuple[str, str, str, Callable[[str, str, str], bool]], ...] = (
    ("meat:hanwoo", "한우 전체", "cattle", lambda b, g, s: b == "한우"),
    ("meat:hanwoo-1pp", "한우 1++등급", "cattle", lambda b, g, s: b == "한우" and g == "1++"),
    ("meat:hanwoo-1p", "한우 1+등급", "cattle", lambda b, g, s: b == "한우" and g == "1+"),
    ("meat:hanwoo-1", "한우 1등급", "cattle", lambda b, g, s: b == "한우" and g == "1"),
    ("meat:hanwoo-2", "한우 2등급", "cattle", lambda b, g, s: b == "한우" and g == "2"),
    ("meat:hanwoo-3", "한우 3등급", "cattle", lambda b, g, s: b == "한우" and g == "3"),
    ("meat:yukwoo", "육우 전체", "cattle", lambda b, g, s: b == "육우"),
    ("meat:pig", "돼지 전체", "pig", lambda b, g, s: s != "N" and g in ("1+", "1", "2")),
    ("meat:pig-1p", "돼지 1+등급", "pig", lambda b, g, s: s != "N" and g == "1+"),
    ("meat:pig-1", "돼지 1등급", "pig", lambda b, g, s: s != "N" and g == "1"),
    ("meat:pig-2", "돼지 2등급", "pig", lambda b, g, s: s != "N" and g == "2"),
)


def grade_of(raw: object) -> str:
    """'1++A' → '1++' (뒤의 A·B·C는 고기 양 등급). 모르는 말은 그대로."""
    g = str(raw or "").strip()
    return g[:-1] if len(g) > 1 and g[-1] in "ABC" and g[0].isdigit() else g


def _heads(pairs: Iterable[tuple[float | None, float | None]]) -> tuple[float, int]:
    """(평균, 마릿수)들을 마릿수로 가중한 평균과 합."""
    ok = [(p, n) for p, n in pairs if p and n and p > 0 and n > 0]
    total = sum(n for _, n in ok)
    return (sum(p * n for p, n in ok) / total, int(total)) if total else (0.0, 0)


def grade_avg(rows: list[dict]) -> tuple[float, int]:
    """등급별 경락가격 → 전국 평균과 마릿수. 품질 등급 줄만 세고(없으면 1++A처럼 육량까지 나눈 줄), 성별을 합친 줄이 따로 있으면 그 줄만 쓴다."""
    name = lambda r, k: str(r.get(k) or "").strip()  # noqa: E731
    rows = [r for r in rows if name(r, "judgeBreedNm") in ("", "한우")]
    rows = [r for r in rows if GRADE.fullmatch(name(r, "gradeNm"))] or [r for r in rows if GRADE.fullmatch(grade_of(name(r, "gradeNm")))]
    both = [r for r in rows if name(r, "judgeSexNm") in ("", "전체")]
    return _heads((num(r.get("CTotAmt")), num(r.get("CTotCnt"))) for r in both or rows)


def _at(day: str, hhmm: object) -> int | None:
    s = str(hhmm or "").replace(":", "").strip()
    if not s.isdigit() or len(s) > 4:
        return None
    h, m = divmod(int(s), 100)
    if h > 23 or m > 59 or not int(s):
        return None
    return int(datetime.fromisoformat(day).replace(hour=h, minute=m, tzinfo=KST).timestamp())


def _date(raw: object) -> str | None:
    s = "".join(c for c in str(raw or "") if c.isdigit())
    try:
        return datetime.strptime(s, "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def meat_row(kind: str, r: dict) -> dict | None:
    """API 한 행 → 저장할 행. 날짜나 무게를 모르면 None."""
    day = _date(r.get("auctDate"))
    weight = num(r.get("weight"))
    if not day or not weight or weight <= 0:
        return None
    no = str(r.get("abattNo") or "").strip()
    price = num(r.get("auctAmt")) or 0.0
    at = _at(day, r.get("auctTime"))
    tail = no or f"{at}|{weight:g}|{price:g}|{r.get('gradeNm')}"  # 도축번호가 없으면 값들로 가른다
    return {
        "id": "|".join((kind, day, str(r.get("abattCode") or ""), str(r.get("abattDate") or ""), tail)),
        "kind": kind, "trd_date": day, "at": at, "market": str(r.get("abattNm") or "").strip(),
        "breed": str(r.get("judgeBreedNm") or "").strip(), "grade": str(r.get("gradeNm") or "").strip(),
        "sex": str(r.get("judgeSexNm") or "").strip(), "skin": str(r.get("skinYn") or "").strip(),
        "weight": weight, "price": price,
    }


@dataclass
class MeatPass:
    pages: int = 0
    rows: int = 0
    new: int = 0
    full: bool = False  # 끝까지 받았는지


class FoodCollector:
    def __init__(self, conn: sqlite3.Connection, ekape: EkapeClient | None, kat: KatClient, s: Settings, now: Callable[[], float]):
        self.conn, self.ek, self.kat, self.s, self._now = conn, ekape, kat, s, now
        self.live_calls = 0

    # ---- 소·돼지 ------------------------------------------------------------
    def _store(self, rows: list[dict], now: int) -> int:
        """새로 넣은 행 수. 이미 있는 낙찰은 값이 고쳐졌을 때만 바꾼다."""
        before = self.conn.execute("SELECT COUNT(*) FROM meat_trades").fetchone()[0]
        self.conn.executemany(
            "INSERT INTO meat_trades (id, kind, trd_date, at, market, breed, grade, sex, skin, weight, price, first_seen_at) "
            f"VALUES (:id, :kind, :trd_date, :at, :market, :breed, :grade, :sex, :skin, :weight, :price, {int(now)}) "
            "ON CONFLICT (id) DO UPDATE SET at = excluded.at, grade = excluded.grade, weight = excluded.weight, price = excluded.price "
            "WHERE price != excluded.price OR at IS NOT excluded.at OR grade != excluded.grade OR weight != excluded.weight", rows)
        return self.conn.execute("SELECT COUNT(*) FROM meat_trades").fetchone()[0] - before

    def _pull(self, kind: str, day: str, *, full: bool) -> MeatPass:
        """새 낙찰부터 받는다. full이 아니면 이미 가진 낙찰이 나오는 쪽에서 멈춘다."""
        out = MeatPass()
        now = int(self._now())
        size = self.s.meat_page_size if full else self.s.meat_poll_size
        start = 1
        seen: set[str] = set()
        short = 0  # 요청보다 적게 온 앞쪽의 행 수
        while out.pages < MAX_PAGES:
            got = self.ek.fetch(kind, auctDate=day.replace("-", ""), startNo=str(start), endNo=str(start + size - 1))  # type: ignore[union-attr]
            out.pages += 1
            rows = {r["id"]: r for r in (meat_row(kind, g) for g in got) if r and r["trd_date"] == day}
            fresh = [r for i, r in rows.items() if i not in seen]
            seen.update(rows)
            if not got or not fresh:  # 끝에 닿았거나, 번호 범위를 무시하고 같은 쪽을 또 준다
                out.full = True
                break
            if short or len(got) >= SMALL_PAGE:  # 적게 주고도 다음 쪽이 더 있으면, 그것이 한 번에 주는 상한이다
                db.set_meta(self.conn, f"meat_cap_{kind}", str(max(short, len(got))))
            short = len(got) if len(got) < size else 0
            new = self._store(fresh, now)
            out.rows += len(fresh)
            out.new += new
            if not full and new < len(fresh):
                break
            start += len(got)
        self._rollup(kind, day)
        full_at = now if out.full else None
        self.conn.execute(
            "INSERT INTO meat_state (trd_date, kind, rows, last_poll_at, last_full_at, closed) VALUES (?, ?, ?, ?, ?, 0) "
            "ON CONFLICT (trd_date, kind) DO UPDATE SET rows = excluded.rows, last_poll_at = excluded.last_poll_at, "
            "last_full_at = COALESCE(excluded.last_full_at, last_full_at)",
            (day, kind, self._count(kind, day), now, full_at))
        self.conn.commit()
        return out

    def _tail(self, kind: str, day: str) -> int:
        """새 낙찰이 1번이라, 앞서 못 받은 이른 낙찰은 '가진 수 + 1'번부터 있다. 거기부터 끝까지 받고, 끝 번호와 가진 수를 견준다."""
        now = int(self._now())
        size = self.s.meat_poll_size
        had = have = self._count(kind, day)
        at = have + 1
        whole = False
        for _ in range(MAX_PAGES):
            got = self.ek.fetch(kind, auctDate=day.replace("-", ""), startNo=str(at), endNo=str(at + size - 1))  # type: ignore[union-attr]
            if not got:
                have = self._count(kind, day)
                whole = at - 1 - have <= (at - 1) * MISS_OK
                break
            self._store([r for r in (meat_row(kind, g) for g in got) if r and r["trd_date"] == day], now)
            at += len(got)
        self._rollup(kind, day)
        self.conn.execute("UPDATE meat_state SET rows = ?, last_full_at = CASE WHEN ? THEN ? ELSE NULL END WHERE trd_date = ? AND kind = ?",
                          (self._count(kind, day), whole, now, day, kind))
        self.conn.commit()
        return self._count(kind, day) - had

    def _count(self, kind: str, day: str) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM meat_trades WHERE trd_date = ? AND kind = ?", (day, kind)).fetchone()[0]

    def _rollup(self, kind: str, day: str) -> None:
        acc: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0])
        for r in self.conn.execute("SELECT * FROM meat_trades WHERE trd_date = ? AND kind = ? AND price > 0", (day, kind)):
            for key in keys_of(r):
                a = acc[key]
                a[0] += r["price"] * r["weight"]
                a[1] += r["weight"]
                a[2] += 1
        self.conn.execute("DELETE FROM meat_daily WHERE trd_date = ? AND kind = ?", (day, kind))
        self.conn.executemany("INSERT INTO meat_daily (trd_date, kind, item, amount, base, n) VALUES (?, ?, ?, ?, ?, ?)",
                              [(day, kind, k, v[0], v[1], int(v[2])) for k, v in acc.items()])

    def _state(self, kind: str, day: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM meat_state WHERE trd_date = ? AND kind = ?", (day, kind)).fetchone()

    def _close(self, kind: str, day: str) -> None:
        self.conn.execute("UPDATE meat_state SET closed = 1 WHERE trd_date = ? AND kind = ?", (day, kind))
        self.conn.commit()

    def _small_pages(self, kind: str) -> bool:
        """한 번에 몇 마리만 주는 자료인지(소는 얼마를 요청해도 10마리). 끝까지 받는 데 호출이 많이 든다."""
        cap = db.get_meta(self.conn, f"meat_cap_{kind}")
        return cap is not None and int(cap) < SMALL_PAGE

    def poll_meat(self) -> str:
        now = self._now()
        today = kst_day(now)
        hour = datetime.fromtimestamp(now, KST).hour
        parts = [t for t in (self._fill_official(today),) if t]
        before = self._used()
        if self.s.meat_from_h <= hour < self.s.meat_until_h:
            for kind in KINDS:
                name = "소" if kind == "cattle" else "돼지"
                st = self._state(kind, today)
                if st and st["closed"]:
                    parts.append(f"{name} 마감 {st['rows']:,}")
                    continue
                done = hour >= DAY_DONE_HOUR
                small = self._small_pages(kind)
                due = st is None or now - (st["last_full_at"] or 0) >= self.s.meat_resync_every_s
                full = st is None or (not small and (done or due))
                r = self._pull(kind, today, full=full)
                if small and not r.full and (done or not (st and st["last_full_at"])):
                    r.new += self._tail(kind, today)
                    r.full = bool(self._state(kind, today)["last_full_at"])  # type: ignore[index]
                if done and r.full:
                    self._close(kind, today)
                parts.append(f"{name} 새 낙찰 {r.new:,}/오늘 {self._count(kind, today):,}{' (전체 맞춤)' if full else ''}")
        else:
            parts.append("경매 시간 밖")
        self.live_calls = self._used() - before  # 지난날 채우기를 뺀, 오늘 낙찰을 보는 데 쓴 호출
        parts += [t for t in (self._backfill(today),) if t]
        return " · ".join(parts)

    def _used(self) -> int:
        return db.used_today(self.conn, "meat", int(self._now()))

    def pages_ahead(self) -> float:
        """오늘 앞으로 올 낙찰을 받는 데 들 쪽수. 한 번에 몇 마리만 주는 자료는 마릿수만큼 호출이 더 든다. 가장 많던 날만큼 온다고 본다."""
        today, n = kst_day(self._now()), 0.0
        for kind in KINDS:
            if self._small_pages(kind):
                most = self.conn.execute("SELECT MAX(rows) FROM meat_state WHERE kind = ?", (kind,)).fetchone()[0] or 0
                n += max(0, most - self._count(kind, today)) / int(db.get_meta(self.conn, f"meat_cap_{kind}") or 1)
        return n

    def _spare(self, cost: int) -> bool:
        """지난날을 채우는 데 cost번을 써도 오늘 낙찰을 볼 몫이 남는지.
        경매 전에는 하루 몫의 일부만, 경매 시간에는 마감까지 볼 몫을 뺀 나머지만, 마감 뒤에는 남은 것을 쓴다."""
        now = datetime.fromtimestamp(self._now(), KST)
        hour = now.hour + now.minute / 60
        used = self._used() + cost
        if hour < self.s.meat_from_h:
            return used <= self.s.meat_daily_budget * self.s.night_backfill_share
        left_h = max(0.0, self.s.meat_until_h - hour)
        ahead = left_h * 3600 / self.s.meat_every_s * len(KINDS) + (self.pages_ahead() if left_h else 0)
        return used + ahead * 1.1 <= self.s.meat_daily_budget * (1 - self.s.pace_keep)

    def _backfill(self, today: str) -> str:
        """어제부터 거슬러, 아직 닫지 않은 하루를 채운다. 오늘 남은 실시간 수집이 쓸 호출은 남겨 둔다."""
        # 소를 한 번에 몇 마리씩 주는지 아직 모르면, 하루를 받는 데 많이 들 수 있다고 보고 마감 뒤로 미룬다
        unsure = db.get_meta(self.conn, "meat_cap_cattle") is None and datetime.fromtimestamp(self._now(), KST).hour < self.s.meat_until_h
        if not self._spare(DAY_COST if unsure else 10):
            return ""
        ok = {(r[0], r[1]) for r in self.conn.execute(f"SELECT trd_date, kind FROM meat_state WHERE {WHOLE}")}
        for back in range(1, self.s.meat_backfill_days + 1):
            day = shift_day(today, -back)
            todo = [k for k in KINDS if (day, k) not in ok and not self._small_pages(k)]  # 소의 지난날은 하루 평균으로 끝
            if not todo:
                continue
            n = 0
            for kind in todo:
                r = self._pull(kind, day, full=True)
                n += r.rows
                if r.full:
                    self._close(kind, day)
            return f"지난날 {day[5:]} {n:,}마리 채움"
        return ""

    def _fill_official(self, today: str) -> str:
        """지난날의 하루 평균을 채운다. 하루에 두세 번이면 되어 실시간 몫을 거의 쓰지 않고, 첫 화면의 한 달 흐름이 여기서 나온다.
        한 달 전 무렵이 있어야 선을 그릴 수 있어 그 며칠을 맨 먼저 받는다."""
        if db.get_meta(self.conn, META_OFFICIAL) != today:  # 하루 한 번: 값이 늦게 올라온 최근 날을 다시 묻는다
            if db.get_meta(self.conn, META_OFFICIAL) is None:
                self.conn.execute("DELETE FROM meat_official")  # 전국 합계 줄까지 더해 마릿수가 두 배이던 예전 값
            self.conn.execute("DELETE FROM meat_official WHERE n = 0 AND trd_date >= ?", (shift_day(today, -3),))
            db.set_meta(self.conn, META_OFFICIAL, today)
        have = {r[0] for r in self.conn.execute("SELECT trd_date FROM meat_official WHERE item = 'meat:pig'")}
        want = [d for b in range(1, self.s.meat_backfill_days + 1) if (d := shift_day(today, -b)) not in have]
        first = [d for d in want if shift_day(today, -BASE_FROM) <= d <= shift_day(today, -BASE_TO)]
        todo = (first or want)[:OFFICIAL_PER_RUN]
        if not todo or not self._spare(3 * len(todo)):
            return ""
        n = 0
        for done, d in enumerate(todo):
            try:
                n += self._official(d, today)
            except ApiError as e:  # 지난날을 못 받아도 오늘 낙찰은 계속 받는다
                return f"지난날 하루 평균 {done}일 채우고 멈춤 ({e.kind})"
        return f"지난날 하루 평균 {len(todo)}일({todo[-1][5:]}까지) {n:,}마리 채움"

    def _official(self, day: str, today: str) -> int:
        """등급별 전국 평균(CTot)을 마릿수로 가중한다. 돼지는 탕박. 무게와 등급별 값은 쓰지 않는다.
        시장별 경매시황은 최근 며칠만 값이 있어, 그 날들의 육우와 아직 안 올라온 값에 쓴다."""
        ymd = day.replace("-", "")
        span = {"startYmd": ymd, "endYmd": ymd}
        fetch = self.ek.fetch  # type: ignore[union-attr]
        got = {
            "meat:hanwoo": grade_avg(fetch("cattle_day", **span, breedCd="024001", defectIncludeYn="Y")),
            "meat:pig": grade_avg(fetch("pig_day", **span, skinYn="Y", egradeExceptYn="Y")),
        }
        if day >= shift_day(today, -SUMMARY_DAYS):
            rows = [r for r in fetch("summary", auctDate=ymd) if str(r.get("abattCode") or "") != "9999" and _date(r.get("auctDate")) in (day, None)]
            for key, name in (("meat:hanwoo", "hanwoo"), ("meat:yukwoo", "yukwoo"), ("meat:pig", "skinY")):
                if not got.get(key, (0, 0))[1]:
                    got[key] = _heads((num(r.get(f"{name}AuctAmt")), num(r.get(f"{name}AuctCnt")) or num(r.get(f"{name}AuctexpectCnt"))) for r in rows)
        # 쉬는 날도 0으로 남겨 다시 묻지 않는다
        self.conn.executemany("INSERT OR REPLACE INTO meat_official VALUES (?, ?, ?, ?)", [(day, k, p, n) for k, (p, n) in got.items()])
        self.conn.commit()
        return sum(n for _, n in got.values())

    # ---- 조사가격 -------------------------------------------------------------
    def poll_survey(self) -> str:
        items = [i for page in self.kat.iter_pages("recent", num_rows=1000) for i in page.items]
        now = int(self._now())
        rows = []
        for i in items:
            ctgry, day, price = str(i.get("ctgry_cd") or ""), _date(i.get("exmn_ymd")), num(i.get("exmn_dd_prc"))
            if ctgry not in SURVEY_CTGRY or not day or not price:
                continue
            t = lambda k: str(i.get(k) or "").strip()  # noqa: E731,B023
            rows.append((day, ctgry, t("se_cd"), t("se_nm"), t("item_cd"), t("item_nm"), t("vrty_cd"), t("vrty_nm"), t("grd_cd"), t("grd_nm"),
                         t("unit"), num(i.get("unit_sz")), price, *(num(i.get(f"{k}_bfr_prc")) for k in ("dd1", "ww1", "mm1", "yy1")), now))
        self.conn.executemany(f"INSERT OR REPLACE INTO survey_prices VALUES ({', '.join('?' * 18)})", rows)
        self.conn.commit()
        if not rows:
            return f"받은 {len(items):,}행에 쓸 값 없음"
        num_of = lambda want: sum(1 for r in rows if SURVEY_CTGRY[r[1]] == want)  # noqa: E731
        return f"조사일 {max(r[0] for r in rows)[5:]} · 농산물 {num_of('farm')} · 수산물 {num_of('fish')} · 축산물 {num_of('meat')}"

    def purge(self, today: str) -> int:
        before = self.conn.total_changes
        self.conn.execute("DELETE FROM meat_trades WHERE trd_date < ?", (shift_day(today, -self.s.trade_retain_days),))
        old = shift_day(today, -self.s.settle_retain_days)
        for t, c in (("meat_daily", "trd_date"), ("meat_state", "trd_date"), ("survey_prices", "exmn_date")):
            self.conn.execute(f"DELETE FROM {t} WHERE {c} < ?", (old,))
        return self.conn.total_changes - before


def keys_of(r: sqlite3.Row) -> list[str]:
    g = grade_of(r["grade"])
    return [key for key, _, kind, ok in ITEMS if kind == r["kind"] and ok(r["breed"], g, r["skin"])]


# ---- 화면 데이터 --------------------------------------------------------------
def _meat(conn: sqlite3.Connection, now: int) -> dict:
    today = kst_day(now)
    row = conn.execute("SELECT MAX(trd_date) FROM meat_trades WHERE price > 0 AND trd_date BETWEEN ? AND ?", (shift_day(today, -10), today)).fetchone()
    cur = row[0]
    anchor = cur or today
    hist: dict[str, dict[str, tuple]] = defaultdict(dict)
    span = (shift_day(anchor, -READ_DAYS), anchor)
    whole = {(r[0], r[1]) for r in conn.execute(f"SELECT trd_date, kind FROM meat_state WHERE {WHOLE}")}
    own = {(r["trd_date"], r["item"]): r for r in conn.execute("SELECT * FROM meat_daily WHERE trd_date >= ? AND trd_date < ?", span)
           if (r["trd_date"], r["kind"]) in whole}
    official = {(r["trd_date"], r["item"]): r for r in conn.execute("SELECT * FROM meat_official WHERE n > 0 AND trd_date >= ? AND trd_date < ?", span)}
    for d, key in sorted(own.keys() | official.keys()):  # 끝까지 받은 낙찰이 먼저, 없으면 평가원의 하루 평균
        r = own.get((d, key))
        hist[key][d] = (_wavg(r["amount"], r["base"]), r["base"], r["n"], "meat") if r else (official[d, key]["price"], None, official[d, key]["n"], "official")
    live: dict[str, list[sqlite3.Row]] = defaultdict(list)
    n_rows = {"cattle": 0, "pig": 0}
    unsold = 0
    ats: list[int] = []
    for r in conn.execute("SELECT * FROM meat_trades WHERE trd_date = ?", (cur,)) if cur else ():
        n_rows[r["kind"]] += 1
        if not r["price"]:
            unsold += 1
            continue
        if r["at"]:
            ats.append(r["at"])
        for key in keys_of(r):
            live[key].append(r)
    done = bool(cur) and (cur < today or datetime.fromtimestamp(now, KST).hour >= DAY_DONE_HOUR)

    def build(key: str, label: str, kind: str) -> dict:
        past = hist[key]
        series = [{"d": d, "p": _r(p), "src": src, "n": n} for d, (p, _, n, src) in past.items() if n >= prices.MIN_TODAY_TRADES][-prices.SERIES_DAYS:]
        few = median(x["n"] for x in series) * MIN_DAY_SHARE if series else 0  # 몇십 마리만 열린 날은 값이 크게 튄다
        base_days = [x for x in series if x["n"] >= few and x["d"] >= shift_day(anchor, -USUAL_WITHIN)][-prices.USUAL_DAYS:]
        usual = None
        if len(base_days) >= prices.MIN_USUAL_DAYS:
            usual = {"price": _r(median(x["p"] for x in base_days)), "days": len(base_days), "from": base_days[0]["d"], "to": base_days[-1]["d"]}
        sigma = _sigma([x["p"] for x in series])
        pts = live[key]
        today_d, flow, markets, vol = None, [], [], None
        if pts:
            amt, base = sum(p["price"] * p["weight"] for p in pts), sum(p["weight"] for p in pts)
            tat = [p["at"] for p in pts if p["at"]]
            today_d = {"price": _r(_wavg(amt, base)), "n": len(pts), "base": round(base, 1),
                       "first_at": min(tat) if tat else None, "last_at": max(tat) if tat else None}
            buckets: dict[int, list] = defaultdict(list)
            by_market: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0])
            for p in pts:
                if p["at"]:
                    buckets[p["at"] - p["at"] % prices.FLOW_BUCKET_S].append(p)
                m = by_market[p["market"] or "(시장 이름 없음)"]
                m[0] += p["price"] * p["weight"]
                m[1] += p["weight"]
                m[2] += 1
            for t in sorted(buckets):
                g = buckets[t]
                u = sorted(p["price"] for p in g)
                flow.append({"t": t, "p": _r(_wavg(sum(p["price"] * p["weight"] for p in g), sum(p["weight"] for p in g))), "n": len(g),
                             "lo": _r(_quantile(u, 0.25)), "hi": _r(_quantile(u, 0.75))})
            markets = [{"name": k, "p": _r(_wavg(a, b)), "n": n, "share": round(b / base, 4)}
                       for k, (a, b, n) in sorted(by_market.items(), key=lambda kv: -kv[1][1])[:prices.TOP_MARKETS]]
            series.append({"d": cur, "p": today_d["price"], "src": "live", "n": len(pts)})
            same = [b for d, (_, b, _n, _s) in past.items() if b and prices.day_kind(d) == prices.day_kind(cur)][-prices.USUAL_DAYS:]
            vol = {"now": round(base, 1), "usual": None, "days": len(same), "change": None, "level": None, "done": done}
            if len(same) >= prices.MIN_USUAL_DAYS:
                vol["usual"] = round(median(same), 1)
                if done:
                    c = base / vol["usual"] - 1
                    vol["change"] = round(c, 4)
                    vol["level"] = "more" if c >= prices.VOL_MOVE else "less" if c <= -prices.VOL_MOVE else "flat"
        change = round(today_d["price"] / usual["price"] - 1, 4) if today_d and usual and usual["price"] else None
        return {"key": key, "label": label, "watch": False, "group": "소" if kind == "cattle" else "돼지", "basis": "kg", "kind": "auction",
                "volume": vol, "today": today_d, "usual": usual, "change": change, "sigma": _r(sigma, 4),
                "level": classify(len(pts), change, sigma, today_d is not None, usual is not None),
                "series": series, "flow": flow, "markets": markets, "check": None}

    state = None
    if cur:
        state = "진행 중" if cur == today and ats and now - max(ats) < 3600 else "마감"
        if cur == today and not done and state == "마감":
            state = "잠시 쉼"  # 시장마다 시간이 달라 한 시간쯤 비는 때가 있다
    return {"day": {"date": cur, "state": state, "first_at": min(ats) if ats else None, "last_at": max(ats) if ats else None,
                    "cattle": n_rows["cattle"], "pig": n_rows["pig"], "unsold": unsold, "today": cur == today},
            "history_days": len({d for v in hist.values() for d in v}),
            "items": [build(k, label, kind) for k, label, kind, _ in ITEMS]}


def _unit(unit: str, size: float | None) -> tuple[str, float]:
    """(보일 단위, 조사 값을 나눌 수). 무게는 kg으로, 나머지는 조사 단위 그대로(예: 10마리)."""
    size = size or 1.0
    b = basis_of((unit or "").split("(")[0])  # 'kg(그물망 3포기)'처럼 포장을 덧붙인 것도 무게로 본다
    if b and b[0] == "kg":
        return "kg", size * b[1]
    return (unit or "개") if size == 1 else f"{size:g}{unit}", 1.0


def _survey(conn: sqlite3.Connection, want: str, now: int) -> dict:
    codes = [c for c, g in SURVEY_CTGRY.items() if g == want]
    marks = ", ".join("?" * len(codes))
    day = conn.execute(f"SELECT MAX(exmn_date) FROM survey_prices WHERE ctgry_cd IN ({marks})", codes).fetchone()[0]
    if not day or day < shift_day(kst_day(now), -SURVEY_STALE):
        return {"day": None, "items": []}  # 자료가 끊긴 부류(축산물은 2022년 값에 멈춰 있다)를 오늘 시세처럼 보이지 않는다
    groups: dict[tuple, dict[str, list[sqlite3.Row]]] = defaultdict(lambda: defaultdict(list))
    for r in conn.execute(f"SELECT * FROM survey_prices WHERE ctgry_cd IN ({marks}) AND exmn_date >= ? ORDER BY exmn_date", (*codes, shift_day(day, -READ_DAYS))):
        groups[(r["item_cd"], r["vrty_cd"], r["grd_cd"])][r["se_cd"]].append(r)
    items = []
    for key, by_se in groups.items():
        fresh = {se: rows for se, rows in by_se.items() if rows[-1]["exmn_date"] >= shift_day(day, -7)}  # 일주일 넘게 조사가 없으면 뺀다
        if not fresh:
            continue
        se = WHOLESALE if WHOLESALE in fresh else sorted(fresh)[0]  # 식당은 도매로 사므로 중도매 값을 앞세운다
        rows = fresh[se]
        r = rows[-1]
        basis, div = _unit(r["unit"], r["unit_sz"])
        at = lambda v: _r(v / div) if v else None  # noqa: E731,B023
        change = round(r["price"] / r["ww1"] - 1, 4) if r["ww1"] else None
        others = []
        for o, orows in sorted(fresh.items()):
            if o != se:
                ob, od = _unit(orows[-1]["unit"], orows[-1]["unit_sz"])
                ow = orows[-1]["ww1"]
                others.append({"se": orows[-1]["se_nm"], "price": _r(orows[-1]["price"] / od), "basis": ob,
                               "change": round(orows[-1]["price"] / ow - 1, 4) if ow else None})
        name = r["item_nm"] if r["vrty_nm"] in ("", r["item_nm"]) else f"{r['item_nm']} {r['vrty_nm']}"
        items.append({
            "key": f"{want}:" + ":".join(key), "name": r["item_nm"], "label": name, "grade": HANJA.get(r["grd_nm"], r["grd_nm"]), "se": r["se_nm"], "watch": False, "basis": basis, "kind": "survey",
            "group": CTGRY_NAME[r["ctgry_cd"]], "ctgry": r["ctgry_cd"], "vrty": r["vrty_nm"], "date": r["exmn_date"], "today": {"price": at(r["price"]), "n": 1},
            "ago": {k: at(r[k]) for k in ("dd1", "ww1", "mm1", "yy1")}, "change": change, "others": others,
            "level": classify(prices.MIN_TODAY_TRADES, change, None, True, change is not None),
            "series": [{"d": x["exmn_date"], "p": _r(x["price"] / _unit(x["unit"], x["unit_sz"])[1]), "src": "survey", "n": 1}
                       for x in rows if _unit(x["unit"], x["unit_sz"])[0] == basis][-SURVEY_SERIES:],
        })
    seen: dict[str, int] = defaultdict(int)
    for i in items:
        seen[i["label"]] += 1
    for i in items:
        if seen[i["label"]] > 1 and i["grade"]:  # 이름이 겹치면 등급·크기까지 적는다
            i["label"] = f"{i['label']} {i['grade']}"
    items.sort(key=lambda i: (i["change"] is None, -(i["change"] or 0), i["label"]))
    return {"day": day, "items": items}


def _plain(name: str) -> str:
    """이름 맞추기용: 괄호와 빈칸을 뺀다. '브로콜리(녹색꽃양배추)' → '브로콜리'"""
    return re.sub(r"\(.*?\)|\s", "", name)


SURVEY_ALIAS = {"붉은고추": "홍고추"}  # 조사 이름 → 경매 이름 (같은 품목)


def _same_kind(name: str, vrty: str) -> bool:
    """품종 이름만으로 짝지어도 되는지. '파 > 대파'·'풋고추 > 꽈리고추'는 되고, '고구마 > 밤'(밤고구마)은 견과 밤과 다르다."""
    return bool(name and vrty) and name[-1] == vrty[-1]


def attach_survey(items: list[dict], farm: dict) -> list[dict]:
    """농산물 조사가격을 같은 이름의 경매 품목에 붙이고(item["survey"]), 짝이 없는 것은 목록에 따로 놓을 줄로 돌려준다."""
    keys = {i["key"]: i for i in items}
    names: dict[str, dict] = {}
    for i in items:
        names.setdefault(_plain(i["label"]), i)
    alone = []
    for s in farm["items"]:
        k = prices.item_key(s["name"], s["vrty"])
        name, vrty = _plain(s["name"]), _plain(s["vrty"])
        hit = ((names.get(vrty) if _same_kind(name, vrty) else None) or names.get(SURVEY_ALIAS.get(name, ""))
               or (keys.get(k[0]) if k else None) or names.get(name)
               or (names.get("마늘") if s["name"].endswith("마늘") or "마늘(" in s["name"] else None))
        if hit is None:
            alone.append(s | {"field": FARM_FIELD.get(s["ctgry"], "etc"), "mid": s["group"]})
            continue
        rows = [{"se": s["se"], "price": s["today"]["price"], "basis": s["basis"], "change": s["change"]}, *s["others"]]
        hit.setdefault("survey", []).append({"label": s["label"], "grade": s["grade"], "date": s["date"], "rows": rows})
    return alone


def snapshot(conn: sqlite3.Connection, now: int) -> dict:
    meat, fish, retail = _meat(conn, now), _survey(conn, "fish", now), _survey(conn, "meat", now)
    up = lambda items, lv: [i["label"] for i in items if i["level"] in lv]  # noqa: E731
    meat["survey"] = retail
    meat["quotes"] = quotes.snapshot(conn, now)
    fish["landing"] = landing.snapshot(conn, now)
    fish["up"], fish["down"] = up(fish["items"], ("up", "spike_up")), up(fish["items"], ("down", "spike_down"))
    return {"meat": meat, "fish": fish, "farm": _survey(conn, "farm", now)}


def brief(food: dict) -> str:
    """맨 위 요약에 붙일 한 줄: '한우 +3.1% · 돼지 -1.2%'. 견줄 값이 없으면 빈 글."""
    names = {"meat:hanwoo": "한우", "meat:pig": "돼지"}
    return " · ".join(f"{names[i['key']]} {i['change']:+.1%}" for i in food["meat"]["items"] if i["key"] in names and i["change"] is not None)


def headline(food: dict) -> dict:
    """첫 화면에 놓을 만큼만: 오늘 낙찰된 고기와, 1주 전보다 많이 움직인 수산물 여섯."""
    keep = ("key", "label", "basis", "level", "change", "today", "volume")
    meat = [{k: i[k] for k in keep} for i in food["meat"]["items"] if i["today"]]
    fish = sorted((i for i in food["fish"]["items"] if i["change"] is not None), key=lambda i: -abs(i["change"]))[:6]
    return {"meat": meat, "meat_day": food["meat"]["day"], "fish_day": food["fish"]["day"],
            "fish": [{k: i[k] for k in ("key", "label", "basis", "level", "change", "today")} for i in sorted(fish, key=lambda i: -i["change"])]}
