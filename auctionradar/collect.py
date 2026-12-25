"""수집: 실시간 경매(증분 + 주기적 전체 재동기화), 정산정보(날짜 × 도매시장), 코드표.

실시간 경매는 그날 전체 건수(totalCount)가 계속 늘어난다. 새 행이 뒤에 붙는다고 가정하고
지난번에 본 건수 다음 페이지부터만 받는다(증분). 이 가정이 맞는지 resync_every_s마다 그날
전체를 다시 받아 확인한다. 전체 재동기화에서 처음 보는 행은 via='resync'로 남는데, 이것이
'증분 수집이 놓친 행'이다. 이 값이 계속 0이 아니면 정렬 가정이 틀린 것이다.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from statistics import median

from . import db, prices
from .ekape import EkapeClient
from .landing import LandingCollector
from .quotes import QuoteCollector
from .food import FoodCollector
from .api import CODE_KINDS, ApiError, KatClient, realtime_params, settle_params
from .config import Settings
from .timeutil import kst_day, shift_day


SETTLE_RECHECK_S = 11 * 3600  # 덜 찬 정산을 다시 볼 간격(약 반나절)


@dataclass
class PollResult:
    day: str
    scope: str
    mode: str  # initial | incremental | resync
    pages: int
    fetched: int
    new: int
    total: int
    missed: int


@dataclass
class SettleResult:
    day: str
    market: str
    total: int
    new: int
    skipped: bool = False


def budget_guard(conn: sqlite3.Connection, budget: int, now: Callable[[], float] = time.time) -> Callable[[str], None]:
    def allow(api: str) -> None:
        used = db.calls_today(conn, api, int(now()))
        if used >= budget:
            raise ApiError("budget", api, f"오늘 {used}회 호출해 예산 {budget}회를 다 썼습니다")

    return allow


def call_recorder(conn: sqlite3.Connection, now: Callable[[], float] = time.time):
    def on_call(api, params, err, rows, total, ms) -> None:
        db.record_call(conn, int(now()), api, params, err, rows, total, ms)

    return on_call


def make_client(
    key: str, conn: sqlite3.Connection, s: Settings, *, transport=None, sleep=time.sleep, now=time.time, progress=None
) -> KatClient:
    """progress가 있으면 요청마다 시작(start)과 끝(done)을 알려 준다(probe에서 화면에 찍는다)."""
    record = call_recorder(conn, now)

    def on_call(*a) -> None:
        record(*a)
        if progress is not None:
            progress.done(*a)

    return KatClient(
        key,
        base_url=s.base_url,
        timeout_s=s.timeout_s,
        retry_waits_s=s.retry_waits_s,
        user_agent=s.user_agent,
        transport=transport,
        on_call=on_call,
        on_start=progress.start if progress is not None else None,
        allow=budget_guard(conn, s.daily_call_budget, now),
        sleep=sleep,
    )


def make_ekape(key: str, conn: sqlite3.Connection, s: Settings, *, transport=None, now=time.time) -> EkapeClient:
    def allow(api: str) -> None:
        used = db.used_today(conn, "meat", int(now()))
        if used >= s.meat_daily_budget:
            raise ApiError("budget", api, f"오늘 {used}회 호출해 예산 {s.meat_daily_budget}회를 다 썼습니다")

    return EkapeClient(key, user_agent=s.user_agent, transport=transport, on_call=call_recorder(conn, now), allow=allow)



def make_quotes(key: str, conn: sqlite3.Connection, s: Settings, *, transport=None, now=time.time, group: str = "quote") -> EkapeClient:
    """발표 값과 수입 단가(quote), 산지 위판장(landing). 경매와 다른 자료라 호출 몫을 따로 센다."""
    budget = s.quote_daily_budget if group == "quote" else s.landing_daily_budget

    def allow(api: str) -> None:
        used = db.used_today(conn, group, int(now()))
        if used >= budget:
            raise ApiError("budget", api, f"오늘 {used}회 호출해 예산 {budget}회를 다 썼습니다")

    return EkapeClient(key, user_agent=s.user_agent, transport=transport, on_call=call_recorder(conn, now), allow=allow, group=group)


class Collector:
    def __init__(self, conn: sqlite3.Connection, client: KatClient, settings: Settings, now: Callable[[], float] = time.time,
                 ekape: EkapeClient | None = None, quotes: EkapeClient | None = None, landing: EkapeClient | None = None):
        self.conn = conn
        self.client = client
        self.s = settings
        self._now = now
        self.food = FoodCollector(conn, ekape, client, settings, now)
        self.quotes = QuoteCollector(conn, quotes, settings, now) if quotes else None
        self.landing = LandingCollector(conn, landing, settings, now) if landing else None

    # ---- 코드표 -------------------------------------------------------------
    def refresh_codes(self, kinds: tuple[str, ...] = CODE_KINDS) -> dict[str, int]:
        out: dict[str, int] = {}
        for kind in kinds:
            items: list[dict] = []
            for page in self.client.iter_pages(kind, num_rows=self.s.page_size):
                items.extend(page.items)
            out[kind] = db.upsert_codes(self.conn, kind, items, int(self._now()))
        return out

    def markets(self) -> list[str]:
        """수집할 도매시장 코드. 설정에 없으면 코드표 전체(코드표가 비면 먼저 받는다)."""
        if self.s.markets:
            return list(self.s.markets)
        rows = self.conn.execute("SELECT code FROM codes WHERE kind = 'markets' ORDER BY code").fetchall()
        if not rows:
            self.refresh_codes(("markets",))
            rows = self.conn.execute("SELECT code FROM codes WHERE kind = 'markets' ORDER BY code").fetchall()
        return [r[0] for r in rows]

    # ---- 실시간 경매 ---------------------------------------------------------
    def _rt_state(self, day: str, scope: str) -> sqlite3.Row | None:
        return self.conn.execute("SELECT * FROM rt_state WHERE trd_date = ? AND scope = ?", (day, scope)).fetchone()

    def poll_realtime(
        self, day: str | None = None, *, market: str | None = None, force_resync: bool = False, allow_resync: bool = True
    ) -> PollResult:
        now = int(self._now())
        day = day or kst_day(now)
        scope = market or "*"
        st = self._rt_state(day, scope)
        size = self.s.page_size
        if st is None or st["last_resync_at"] is None:
            mode = "initial"
        elif force_resync or (allow_resync and now - st["last_resync_at"] >= self.s.resync_every_s):
            mode = "resync"
        else:
            mode = "incremental"
        params = realtime_params(day, market)
        pages = fetched = new = total = 0
        missed = 0

        if mode in ("incremental", "resync") and st is not None:
            # 뒤에 새로 붙은 행은 증분으로 먼저 받는다. 그래야 재동기화에서 처음 보는 행만 '놓친 행'이 된다.
            p, f, n, total, decreased = self._pass(params, st["seen_total"] // size + 1, "incremental", st["seen_total"])
            pages, fetched, new = pages + p, fetched + f, new + n
            if decreased:  # 전체 건수가 줄었다: 정정·취소가 있었다. 처음부터 다시 맞춘다.
                mode = "resync"
        if mode in ("initial", "resync"):
            p, f, n, total, _ = self._pass(params, 1, mode, None)
            pages, fetched, new = pages + p, fetched + f, new + n
            if mode == "resync":
                missed = n
        prev = dict(st) if st is not None else {}
        did_full = mode in ("initial", "resync")
        self.conn.execute(
            """
            INSERT INTO rt_state (trd_date, scope, seen_total, last_poll_at, last_new_at, last_resync_at,
                                  last_resync_missed, resync_count, missed_total)
            VALUES (:d, :s, :total, :now, :new_at, :resync_at, :last_missed, :rc, :mt)
            ON CONFLICT (trd_date, scope) DO UPDATE SET
                seen_total = excluded.seen_total, last_poll_at = excluded.last_poll_at,
                last_new_at = excluded.last_new_at, last_resync_at = excluded.last_resync_at,
                last_resync_missed = excluded.last_resync_missed, resync_count = excluded.resync_count,
                missed_total = excluded.missed_total
            """,
            {
                "d": day,
                "s": scope,
                "total": total,
                "now": now,
                "new_at": now if new else prev.get("last_new_at"),
                "resync_at": now if did_full else prev.get("last_resync_at"),
                "last_missed": missed if mode == "resync" else prev.get("last_resync_missed", 0),
                "rc": prev.get("resync_count", 0) + (1 if mode == "resync" else 0),
                "mt": prev.get("missed_total", 0) + missed,
            },
        )
        self.conn.commit()
        return PollResult(day, scope, mode, pages, fetched, new, total, missed)

    def _pass(self, params: dict, start: int, via: str, min_total: int | None) -> tuple[int, int, int, int, bool]:
        """start 페이지부터 끝까지 받아 저장. (페이지 수, 받은 행, 새 행, 전체 건수, 건수가 줄었는지)"""
        pages = fetched = new = total = 0
        now = int(self._now())
        for page in self.client.iter_pages("realtime", params, start_page=start, num_rows=self.s.page_size):
            pages += 1
            total = page.total
            if min_total is not None and page.total < min_total:
                return pages, fetched, new, total, True
            fetched += len(page.items)
            new += db.insert_trades(self.conn, page.items, now, via=via)
        return pages, fetched, new, total, False

    def poll(self, day: str | None = None, *, force_resync: bool = False, allow_resync: bool = True) -> list[PollResult]:
        """설정한 범위(전국 또는 도매시장 목록)를 한 번 돈다."""
        kw = {"force_resync": force_resync, "allow_resync": allow_resync}
        if not self.s.markets:
            return [self.poll_realtime(day, **kw)]
        return [self.poll_realtime(day, market=m, **kw) for m in self.s.markets]

    # ---- 정산정보 ------------------------------------------------------------
    def settle_day(self, day: str, market: str, *, skip_done: bool = False) -> SettleResult:
        if skip_done:
            done = self.conn.execute(
                "SELECT total FROM settle_state WHERE trd_date = ? AND market_cd = ?", (day, market)
            ).fetchone()
            if done is not None:
                return SettleResult(day, market, done[0], 0, skipped=True)
        now = int(self._now())
        total = 0
        items: list[dict] = []
        for page in self.client.iter_pages("settle", settle_params(day, market), num_rows=self.s.page_size):
            total = page.total
            items.extend(page.items)
        new = db.replace_settlements(self.conn, day, market, items, now)  # 끝까지 받은 뒤 한꺼번에 맞춘다
        self.conn.execute(
            "INSERT INTO settle_state (trd_date, market_cd, total, fetched_at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (trd_date, market_cd) DO UPDATE SET fetched_at = excluded.fetched_at, "
            "total = CASE WHEN excluded.total > 0 THEN excluded.total ELSE settle_state.total END",
            (day, market, total, now),
        )
        self.conn.commit()
        return SettleResult(day, market, total, new)

    def recheck_settle(self, *, end_day: str, days: int, limit: int) -> list[SettleResult]:
        """이미 받았지만 덜 찬 (날짜, 시장)을 다시 받는다. 정산은 며칠에 걸쳐 채워지므로, 한 번 받았다고 끝내지 않는다.
        덜 참 = 그 시장의 평소(같은 요일 무리 중앙값, 0인 날은 빼고)의 70% 미만. 같은 쌍은 반나절에 한 번만 본다."""
        now = int(self._now())
        rows = self.conn.execute("SELECT trd_date, market_cd, total, fetched_at FROM settle_state").fetchall()
        usual: dict[tuple[str, int], list[int]] = {}
        for r in rows:
            if r["total"] > 0:
                usual.setdefault((r["market_cd"], prices.day_kind(r["trd_date"])), []).append(r["total"])
        start = shift_day(end_day, -(days - 1))
        due = []
        for r in rows:
            ref = usual.get((r["market_cd"], prices.day_kind(r["trd_date"])))
            if (start <= r["trd_date"] <= end_day and now - r["fetched_at"] >= SETTLE_RECHECK_S
                    and ref and r["total"] < median(ref) * prices.FULL_SHARE):
                due.append((r["trd_date"], r["market_cd"]))
        due.sort(key=lambda x: x[1])
        due.sort(key=lambda x: x[0], reverse=True)  # 가까운 날부터
        return [self.settle_day(d, m) for d, m in due[:limit]]

    def backfill_settle(
        self, days: int, *, end_day: str | None = None, markets: list[str] | None = None, limit: int | None = None
    ) -> list[SettleResult]:
        """end_day(기본: 어제)부터 거슬러 days일. 이미 받은 날짜·시장은 건너뛴다.
        limit: 새로 받은 (날짜, 시장)이 이만큼 되면 멈춘다(나머지는 다음 차례에)."""
        end_day = end_day or shift_day(kst_day(self._now()), -1)
        markets = markets or self.markets()
        out = []
        fetched = 0
        for i in range(days):
            day = shift_day(end_day, -i)
            for m in markets:
                if limit is not None and fetched >= limit:
                    return out
                r = self.settle_day(day, m, skip_done=True)
                out.append(r)
                fetched += 0 if r.skipped else 1
        return out

    # ---- 보관 기간 -----------------------------------------------------------
    def purge(self) -> dict[str, int]:
        today = kst_day(self._now())
        now = int(self._now())
        out = {}
        before = self.conn.total_changes
        self.conn.execute("DELETE FROM trades WHERE trd_date < ?", (shift_day(today, -self.s.trade_retain_days),))
        out["trades"] = self.conn.total_changes - before
        self.conn.execute("DELETE FROM rt_state WHERE trd_date < ?", (shift_day(today, -self.s.trade_retain_days),))
        before = self.conn.total_changes
        self.conn.execute("DELETE FROM settlements WHERE trd_date < ?", (shift_day(today, -self.s.settle_retain_days),))
        out["settlements"] = self.conn.total_changes - before
        before = self.conn.total_changes
        self.conn.execute("DELETE FROM daily_items WHERE trd_date < ?", (shift_day(today, -self.s.settle_retain_days),))
        self.conn.execute("DELETE FROM rollup_state WHERE trd_date < ?", (shift_day(today, -self.s.settle_retain_days),))
        out["daily_items"] = self.conn.total_changes - before
        before = self.conn.total_changes
        old = shift_day(today, -self.s.settle_retain_days)
        self.conn.execute("DELETE FROM forecasts WHERE base_date < ?", (old,))
        out["forecasts"] = self.conn.total_changes - before
        self.conn.execute("DELETE FROM model_events WHERE at < ?", (now - self.s.settle_retain_days * 86400,))
        self.conn.execute("DELETE FROM alarms WHERE resolved_at < ?", (now - self.s.settle_retain_days * 86400,))
        self.conn.execute("DELETE FROM models WHERE train_until < ? AND status != 'active'", (old,))
        # 가상 체인: 판매·재고 장부·제안·주문. 감사 로그는 지우지 않는다(덧붙이기만)
        before = self.conn.total_changes
        self.conn.execute("DELETE FROM chain_sales WHERE day < ?", (old,))
        self.conn.execute("DELETE FROM stock_days WHERE day < ?", (old,))
        self.conn.execute("DELETE FROM proposal_lines WHERE proposal_id IN (SELECT id FROM proposals WHERE order_day < ?)", (old,))
        self.conn.execute("DELETE FROM proposals WHERE order_day < ?", (old,))
        self.conn.execute("DELETE FROM order_lines WHERE order_id IN (SELECT id FROM orders WHERE order_day < ? AND received = 1)", (old,))
        self.conn.execute("DELETE FROM orders WHERE order_day < ? AND received = 1", (old,))
        out["chain"] = self.conn.total_changes - before
        before = self.conn.total_changes
        self.conn.execute("DELETE FROM calls WHERE at < ?", (now - self.s.call_log_retain_days * 86400,))
        out["calls"] = self.conn.total_changes - before
        out["food"] = self.food.purge(today)
        if self.quotes:
            out["quotes"] = self.quotes.purge(today)
        if self.landing:
            out["landing"] = self.landing.purge(today)
        self.conn.commit()
        return out
