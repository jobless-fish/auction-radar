"""발주: 가상 체인의 하루 운영(판매·재고), 발주 제안, 사람의 승인·수정·반려, 마감, 감사 로그.

흐름 (한국 시간)
- 지난 날 마감: 그날 받은 물건을 재고에 넣고, 가상 POS 판매만큼 먼저 받은 것부터 쓰고, 기한이 지난 것은 버린다.
- 13시부터(예측이 나온 뒤): 매장마다 내일 아침 받을 발주를 제안한다. 제안은 주문이 아니다.
- 18시 마감까지 사람이 승인(그대로 또는 수정)하거나 반려한다. 승인된 것만 주문이 되어 다음 날 아침 들어온다.
  수정·반려에는 사유가 있어야 한다. 마감이 지나면 결정을 받지 않는다.
- 마감까지 결정이 없으면 만료. 반려·만료된 매장은 가상 점포가 예전 방식(지난주 같은 요일 사용량 ×1.3까지 채우기)으로
  직접 주문한다. 시스템 제안은 승인 없이는 절대 주문이 되지 않는다.
- 제안·승인·수정·반려·만료·예전 방식 주문은 모두 감사 로그에 남는다. 감사 로그는 덧붙이기만 하고(DB 트리거가
  고치기·지우기를 막는다), 행마다 앞 행의 해시를 이어 받아 중간이 바뀌면 verify()가 찾아낸다.

제안 수량 = 받는 날 쓸 양(같은 요일 4주 평균) + 안전재고(1.28σ) − 받는 날 아침 남을 양(지금 재고 − 오늘 쓸 양 − 기한 지날 것),
포장 단위로 올림. 지금 챔피언 예측의 80% 구간이 통째로 +3% 위면 보관 기한 안에서 1~2일치를 앞당겨 사고(예상 아낌이
보관 비용보다 클 때만), 통째로 −3% 아래면 안전재고를 절반으로 줄인다. 기준선(어제 값 그대로)이 챔피언이면 가격 신호는 없다.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from statistics import median

from . import chain
from .chain import ITEMS, MARKUP, MENUS, STORES, STORE_BY, USED
from .db import get_meta, set_meta
from .timeutil import KST, kst_day, shift_day

PROPOSE_HOUR = 13
READY_HOUR = 15  # 이때까지 오늘 기준일 예측이 없으면 있는 값으로 제안한다
DEADLINE_HOUR = 18
SAFETY_Z = 1.2816  # 90% 서비스 수준
DEMAND_WEEKS = 4
SIGMA_DAYS = 28
SIGMA_FLOOR = 0.08  # 하루 사용량 흔들림의 바닥(평균의 8%)
SIGNAL = 0.03  # 80% 구간이 통째로 이 밖에 있어야 가격 신호로 본다
BUY_AHEAD_MAX = 2
HOLD_RATE = 0.01  # 하루 보관 비용(값의 1%, 신선도·공간, 가정)
LEGACY_PAR = 1.3
SEED_DAYS = 28  # 처음 시작할 때 만들어 두는 지난 판매(가상)
OPENING_COVER = 2.5  # 처음 재고: 며칠 쓸 만큼
EDIT_CAP = 5.0  # 수정 상한: 제안의 5배(또는 포장 20개)
NOTE_MAX = 200
SYSTEM = "시스템"
STORE_SIM = "가상 점포(시뮬레이션)"
EXPLAINER = "Claude 해설"  # 6단계 해설이 감사 로그에 쓰는 기계 이름. 승인·반려는 할 수 없다
META_DAY = "chain_day"
META_COSTS = "chain_costs"
STATUS = {"pending": "승인 대기", "approved": "승인", "edited": "수정 승인", "rejected": "반려", "expired": "만료"}
ACTION = {"start": "시작", "propose": "제안", "approve": "승인", "edit": "수정 승인", "reject": "반려",
          "expire": "만료", "legacy": "예전 방식 주문", "draft": "해설 초안"}
ZERO_HASH = "0" * 64
_ACTOR_RE = re.compile(r"^[0-9A-Za-z가-힣_.:() -]{1,40}$")


class DecisionError(Exception):
    """사람의 결정을 받을 수 없을 때(이미 처리됨·마감·사유 없음 등). 메시지는 화면에 그대로 보인다."""


@contextmanager
def tx(conn: sqlite3.Connection):
    """쓰기를 한 덩어리로(수집기와 승인 서버가 같은 DB에 쓴다). 실패하면 통째로 되돌린다."""
    if conn.in_transaction:
        conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.rollback()
        raise
    conn.commit()


def _hour(now: float) -> int:
    return datetime.fromtimestamp(now, KST).hour


def _at(day: str, hour: int) -> int:
    y, m, d = (int(x) for x in day.split("-"))
    return int(datetime(y, m, d, hour, tzinfo=KST).timestamp())


def _days(start: str, end: str) -> list[str]:
    out, d = [], start
    while d <= end:
        out.append(d)
        d = shift_day(d, 1)
    return out


def _ceil(q: float, pack: float) -> float:
    return round(math.ceil(q / pack - 1e-9) * pack, 2) if q > 1e-9 else 0.0


# ---- 감사 로그 ---------------------------------------------------------------------
def _digest(prev: str, rid: int, at: int, actor: str, action: str, target: str, detail: str) -> str:
    return hashlib.sha256("\x1f".join([prev, str(rid), str(at), actor, action, target, detail]).encode("utf-8")).hexdigest()


def audit(conn: sqlite3.Connection, at: int, actor: str, action: str, target: str | None, detail: dict) -> int:
    """감사 로그에 한 줄 덧붙인다(트랜잭션 안에서 부른다)."""
    last = conn.execute("SELECT id, hash FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
    rid = (last["id"] + 1) if last else 1
    prev = last["hash"] if last else ZERO_HASH
    body = json.dumps(detail, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    h = _digest(prev, rid, at, actor, action, target or "", body)
    conn.execute("INSERT INTO audit_log (id, at, actor, action, target, detail, prev, hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                 (rid, at, actor, action, target, body, prev, h))
    return rid


def verify(conn: sqlite3.Connection) -> dict:
    """감사 로그의 해시 사슬을 처음부터 다시 계산한다. 중간 행이 바뀌거나 빠지면 그 자리를 알려 준다."""
    prev, n = ZERO_HASH, 0
    for r in conn.execute("SELECT id, at, actor, action, target, detail, prev, hash FROM audit_log ORDER BY id"):
        if r["prev"] != prev or r["hash"] != _digest(prev, r["id"], r["at"], r["actor"], r["action"], r["target"] or "",
                                                    r["detail"]):
            return {"ok": False, "n": n, "broken_at": r["id"], "last": prev[:12]}
        prev, n = r["hash"], n + 1
    return {"ok": True, "n": n, "broken_at": None, "last": prev[:12]}


# ---- 판매와 재고 -------------------------------------------------------------------
def _sales(conn: sqlite3.Connection, store: str, day: str) -> dict[str, int] | None:
    rows = conn.execute("SELECT menu, servings FROM chain_sales WHERE day = ? AND store = ?", (day, store)).fetchall()
    return {r["menu"]: r["servings"] for r in rows} if rows else None


def _record_sales(conn: sqlite3.Connection, store: chain.Store, day: str) -> dict[str, int]:
    sales = {m.id: chain.servings(store, m, day) for m in MENUS}
    conn.executemany("INSERT OR REPLACE INTO chain_sales (day, store, menu, servings) VALUES (?, ?, ?, ?)",
                     [(day, store.id, mid, n) for mid, n in sales.items()])
    return sales


def _lots(conn: sqlite3.Connection, store: str, item: str, upto: str) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT id, received, expires, qty, unit_price FROM stock_lots WHERE store = ? AND item = ? AND received <= ? "
        "AND qty > 1e-9 ORDER BY expires, received, id", (store, item, upto)).fetchall()


def receive(conn: sqlite3.Connection, today: str) -> int:
    """받는 날이 된 주문을 재고 묶음으로 넣는다(아침 배송)."""
    n = 0
    for o in conn.execute("SELECT id, store, deliver_day FROM orders WHERE received = 0 AND deliver_day <= ?",
                          (today,)).fetchall():
        for ln in conn.execute("SELECT item, qty, unit_price FROM order_lines WHERE order_id = ?", (o["id"],)).fetchall():
            if ln["qty"] <= 0:
                continue
            exp = shift_day(o["deliver_day"], ITEMS[ln["item"]].shelf - 1)
            conn.execute("INSERT INTO stock_lots (store, item, received, expires, qty, unit_price, order_id) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)",
                         (o["store"], ln["item"], o["deliver_day"], exp, ln["qty"], ln["unit_price"], o["id"]))
        conn.execute("UPDATE orders SET received = 1 WHERE id = ?", (o["id"],))
        n += 1
    return n


def close_day(conn: sqlite3.Connection, day: str) -> dict[str, float]:
    """그날 판매(가상)만큼 재고를 쓰고(먼저 받은 것부터), 기한이 그날인 남은 것은 버린다. 장부를 남긴다."""
    tot = {"used": 0.0, "short": 0.0, "waste": 0.0}
    for st in STORES:
        sales = _sales(conn, st.id, day) or _record_sales(conn, st, day)
        use = chain.usage(sales)
        for item in USED:
            lots = _lots(conn, st.id, item, day)
            opening = sum(l["qty"] for l in lots if l["received"] < day)
            got = sum(l["qty"] for l in lots if l["received"] == day)
            left = use.get(item, 0.0)
            remain = {}
            for l in lots:
                take = min(l["qty"], left)
                left -= take
                remain[l["id"]] = l["qty"] - take
            waste = waste_won = 0.0
            for l in lots:
                q = remain[l["id"]]
                if q > 1e-9 and l["expires"] <= day:
                    waste += q
                    waste_won += q * (l["unit_price"] or 0)
                    remain[l["id"]] = 0.0
            for lid, q in remain.items():
                conn.execute("UPDATE stock_lots SET qty = ? WHERE id = ?", (round(q, 4), lid))
            used = use.get(item, 0.0) - left
            close = sum(remain.values())
            conn.execute(
                "INSERT OR REPLACE INTO stock_days (day, store, item, open, received, used, short, waste, waste_won, close) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (day, st.id, item, round(opening, 3), round(got, 3), round(used, 3), round(left, 3), round(waste, 3),
                 round(waste_won), round(close, 3)))
            tot["used"] += used
            tot["short"] += left
            tot["waste"] += waste
    conn.execute("DELETE FROM stock_lots WHERE qty <= 1e-9")
    return tot


# ---- 수요 예측과 제안 수량 ------------------------------------------------------------
def forecast_servings(conn: sqlite3.Connection, store: chain.Store, day: str) -> dict[str, float]:
    """같은 요일 지난 4주 평균(가상 판매). 두 주보다 적으면 기본값(요일·계절)으로."""
    out = {}
    for m in MENUS:
        vals = []
        for w in range(1, DEMAND_WEEKS + 1):
            r = conn.execute("SELECT servings FROM chain_sales WHERE day = ? AND store = ? AND menu = ?",
                             (shift_day(day, -7 * w), store.id, m.id)).fetchone()
            if r is not None:
                vals.append(r[0])
        out[m.id] = sum(vals) / len(vals) if len(vals) >= 2 else chain.expected_servings(store, m, day)
    return out


def usage_sigma(conn: sqlite3.Connection, store: chain.Store, today: str) -> dict[str, float]:
    """품목별 하루 사용량의 흔들림: 요일 평균을 뺀 나머지의 표준편차(지난 28일)."""
    days = _days(shift_day(today, -SIGMA_DAYS), shift_day(today, -1))
    per_wd: dict[int, list[dict[str, float]]] = {}
    for d in days:
        s = _sales(conn, store.id, d)
        if s:
            per_wd.setdefault(datetime.fromisoformat(d).weekday(), []).append(chain.usage(s))
    out = {}
    for item in USED:
        sq, n, tot, cnt = 0.0, 0, 0.0, 0
        for uses in per_wd.values():
            xs = [u.get(item, 0.0) for u in uses]
            if len(xs) < 2:
                continue
            mu = sum(xs) / len(xs)
            sq += sum((x - mu) ** 2 for x in xs)
            n += len(xs) - 1
            tot += sum(xs)
            cnt += len(xs)
        mean = tot / cnt if cnt else 0.0
        sd = math.sqrt(sq / n) if n else 0.0
        out[item] = max(sd, SIGMA_FLOOR * mean)
    return out


def _signal(row: dict | None, today: str) -> tuple[str, float | None, float | None, float | None]:
    """(신호, 예측 변화, 구간 아래, 구간 위). 신호: up | down | flat | none | stale."""
    if not row or row.get("price") is None:
        return "none", None, None, None
    if (datetime.fromisoformat(today) - datetime.fromisoformat(row["day"])).days > chain.STALE_DAYS:
        return "stale", None, None, None
    if row.get("pred") is None:
        return "none", None, None, None
    p = row["price"]
    chg, lo, hi = row["pred"] / p - 1, row["lo"] / p - 1, row["hi"] / p - 1
    if lo > SIGNAL:
        return "up", chg, lo, hi
    if hi < -SIGNAL:
        return "down", chg, lo, hi
    return "flat", chg, lo, hi


def plan(conn: sqlite3.Connection, store: chain.Store, today: str, prices: dict) -> list[dict]:
    """매장 하나의 내일 받을 발주 제안(품목마다 한 줄, 0도 포함)."""
    deliver = shift_day(today, 1)
    horizon = [deliver] + [shift_day(deliver, k) for k in range(1, BUY_AHEAD_MAX + 1)]
    demand = {d: chain.usage(forecast_servings(conn, store, d)) for d in [today] + horizon}
    sigma = usage_sigma(conn, store, today)
    items = (prices or {}).get("items", {})
    lines = []
    for item in USED:
        it = ITEMS[item]
        lots = _lots(conn, store.id, item, today)
        on_hand = sum(l["qty"] for l in lots)
        left = demand[today].get(item, 0.0)
        projected = 0.0
        for l in lots:  # 오늘 쓸 것을 먼저 받은 것부터 빼고, 오늘로 기한이 끝나는 것은 버린다
            take = min(l["qty"], left)
            left -= take
            if l["expires"] > today:
                projected += l["qty"] - take
        need = demand[deliver].get(item, 0.0)
        safety = SAFETY_Z * sigma.get(item, 0.0)
        row = items.get(item)
        sig, chg, lo, hi = _signal(row, today)
        price = row.get("price") if row else None
        unit = round(price * MARKUP, 1) if price is not None else None
        extra, reason_sig = 0.0, ""
        if sig == "up":
            k = min(BUY_AHEAD_MAX, it.shelf - 2)
            add = sum(demand[d].get(item, 0.0) for d in horizon[1:1 + k]) if k >= 1 else 0.0
            saving = add * price * MARKUP * chg - HOLD_RATE * k * add * price * MARKUP if add else 0.0
            if add and saving > 0:
                extra = add
                reason_sig = (f" · 오를 전망 {chg:+.0%}(80% 구간 {lo:+.0%}~{hi:+.0%}) → {k}일치 {add:.1f}kg 앞당겨 사기"
                              f"(예상 아낌 약 {saving:,.0f}원)")
            else:
                reason_sig = f" · 오를 전망 {chg:+.0%}이나 보관 기한({it.shelf}일)이 짧아 앞당기지 않음"
        elif sig == "down":
            safety *= 0.5
            reason_sig = f" · 내릴 전망 {chg:+.0%}(80% 구간 {lo:+.0%}~{hi:+.0%}) → 안전재고 절반"
        elif sig == "stale":
            reason_sig = f" · 경매가가 {row['day']} 값이라 가격 신호는 쓰지 않음"
        elif sig == "none" and price is None:
            reason_sig = " · 경매가 없음(금액 모름)"
        target = need + safety + extra
        sug = _ceil(max(0.0, target - projected), it.pack)
        reason = f"내일 쓸 {need:.1f} + 안전 {safety:.1f} − 남을 {projected:.1f}kg" + reason_sig
        lines.append({"item": item, "on_hand": round(on_hand, 2), "projected": round(projected, 2),
                      "need": round(need, 2), "safety": round(safety, 2), "extra": round(extra, 2),
                      "suggested": sug, "pack": it.pack, "unit_price": unit, "signal": sig, "reason": reason})
    return lines


def legacy_lines(conn: sqlite3.Connection, store: chain.Store, deliver: str, lines: list[dict]) -> list[dict]:
    """가상 점포의 예전 방식: 지난주 같은 요일 사용량 ×1.3까지 채운다(예측·가격은 보지 않는다)."""
    last = _sales(conn, store.id, shift_day(deliver, -7))
    use = chain.usage(last) if last else None
    out = []
    for ln in lines:
        base = use.get(ln["item"], 0.0) if use is not None else ln["need"]
        q = _ceil(max(0.0, LEGACY_PAR * base - ln["projected"]), ln["pack"])
        out.append({"item": ln["item"], "qty": q, "unit_price": ln["unit_price"]})
    return out


def _total(lines: list[tuple[str, float | None, float | None]]) -> tuple[int | None, list[str]]:
    """(품목, 수량, 원/kg) → (경매가를 아는 품목의 합계, 경매가가 없어 뺀 품목). 아는 품목이 하나도 없으면 합계는 None."""
    buy = [(i, q, p) for i, q, p in lines if q and q > 0]
    miss = [i for i, _, p in buy if p is None]
    if buy and len(miss) == len(buy):
        return None, miss
    return round(sum(q * p for _, q, p in buy if p is not None)), miss


def _fill_totals(conn: sqlite3.Connection) -> None:
    """경매가 없는 품목이 하나라도 있으면 합계를 비워 두던 때의 기록을 아는 품목의 합계로 채운다."""
    for table, lines, fk, qty in (("proposals", "proposal_lines", "proposal_id", "COALESCE(l.final, l.suggested)"),
                                  ("orders", "order_lines", "order_id", "l.qty")):
        conn.execute(f"UPDATE {table} SET total = (SELECT ROUND(SUM({qty} * l.unit_price)) FROM {lines} l "
                     f"WHERE l.{fk} = {table}.id AND {qty} > 0 AND l.unit_price IS NOT NULL) WHERE total IS NULL")


def _place(conn: sqlite3.Connection, store: str, day: str, source: str, pid: int | None, now: int,
           lines: list[dict]) -> tuple[int, float | None]:
    total, _ = _total([(l["item"], l["qty"], l["unit_price"]) for l in lines])
    cur = conn.execute(
        "INSERT INTO orders (store, order_day, deliver_day, source, proposal_id, placed_at, total) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (store, day, shift_day(day, 1), source, pid, now, total))
    oid = cur.lastrowid
    conn.executemany("INSERT INTO order_lines (order_id, item, qty, unit_price) VALUES (?, ?, ?, ?)",
                     [(oid, l["item"], l["qty"], l["unit_price"]) for l in lines if l["qty"] > 0])
    return oid, total


# ---- 시작·제안·마감 ------------------------------------------------------------------
def ensure_started(conn: sqlite3.Connection, now: int) -> bool:
    """처음 한 번: 지난 28일 판매(가상)와 처음 재고(2.5일치)를 만든다."""
    if get_meta(conn, META_DAY):
        return False
    today = kst_day(now)
    with tx(conn):
        for d in _days(shift_day(today, -SEED_DAYS), shift_day(today, -1)):
            for st in STORES:
                _record_sales(conn, st, d)
        for st in STORES:
            per = chain.usage({m.id: chain.expected_servings(st, m, today) for m in MENUS})
            lines = [{"item": i, "qty": _ceil(OPENING_COVER * per.get(i, 0.0), ITEMS[i].pack), "unit_price": None}
                     for i in USED]
            cur = conn.execute(
                "INSERT INTO orders (store, order_day, deliver_day, source, proposal_id, placed_at, total) "
                "VALUES (?, ?, ?, 'opening', NULL, ?, NULL)", (st.id, shift_day(today, -1), today, now))
            conn.executemany("INSERT INTO order_lines (order_id, item, qty, unit_price) VALUES (?, ?, ?, NULL)",
                             [(cur.lastrowid, l["item"], l["qty"]) for l in lines if l["qty"] > 0])
        conn.execute("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v",
                     (META_DAY, shift_day(today, -1)))
        audit(conn, now, SYSTEM, "start", None, {
            "chain": chain.CHAIN_NAME, "stores": [s.name for s in STORES], "menus": [m.name for m in MENUS],
            "note": f"가상 체인 시작: 지난 {SEED_DAYS}일 판매와 처음 재고({OPENING_COVER}일치)는 지어낸 값"})
    return True


def close_days(conn: sqlite3.Connection, today: str) -> int:
    last = get_meta(conn, META_DAY)
    if not last:
        return 0
    n = 0
    for d in _days(shift_day(last, 1), shift_day(today, -1)):
        with tx(conn):
            close_day(conn, d)
            conn.execute("UPDATE meta SET v = ? WHERE k = ?", (d, META_DAY))
        n += 1
    return n


def refresh_costs(conn: sqlite3.Connection, now: int) -> dict:
    pr = chain.item_prices(conn, now)
    data = {"at": now, "prices": pr, "costs": chain.menu_costs(pr)}
    set_meta(conn, META_COSTS, json.dumps(data, ensure_ascii=False, separators=(",", ":")))
    return data


def _ready(conn: sqlite3.Connection, now: int, pr: dict) -> bool:
    """오늘 기준일의 예측이 나왔거나, 15시가 지났거나, 경매 자료가 아예 없으면 제안한다."""
    if _hour(now) >= READY_HOUR:
        return True
    days = [r["day"] for r in pr["items"].values() if r.get("day")]
    if not days:
        return True
    return pr.get("forecast_base") is not None and pr["forecast_base"] >= max(days)


def propose(conn: sqlite3.Connection, now: int, pr: dict) -> int:
    today = kst_day(now)
    if not (PROPOSE_HOUR <= _hour(now) < DEADLINE_HOUR) or not _ready(conn, now, pr):
        return 0
    made = 0
    for st in STORES:
        if conn.execute("SELECT 1 FROM proposals WHERE store = ? AND order_day = ?", (st.id, today)).fetchone():
            continue
        lines = plan(conn, st, today, pr)
        total, miss = _total([(l["item"], l["suggested"], l["unit_price"]) for l in lines])
        with tx(conn):
            cur = conn.execute(
                "INSERT INTO proposals (store, order_day, deliver_day, created_at, deadline_at, status, revision, price_base, "
                "champion, total) VALUES (?, ?, ?, ?, ?, 'pending', 1, ?, ?, ?)",
                (st.id, today, shift_day(today, 1), now, _at(today, DEADLINE_HOUR), pr.get("forecast_base"),
                 pr.get("champion"), total))
            pid = cur.lastrowid
            conn.executemany(
                "INSERT INTO proposal_lines (proposal_id, item, on_hand, projected, need, safety, extra, suggested, final, pack, "
                "unit_price, signal, reason) VALUES (?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?)",
                [(pid, l["item"], l["on_hand"], l["projected"], l["need"], l["safety"], l["extra"], l["suggested"], l["pack"],
                  l["unit_price"], l["signal"], l["reason"]) for l in lines])
            sigs = sorted({l["item"] for l in lines if l["signal"] in ("up", "down") and l["suggested"] > 0})
            audit(conn, now, SYSTEM, "propose", f"P{pid}", {
                "store": st.name, "order_day": today, "deliver_day": shift_day(today, 1),
                "lines": {l["item"]: l["suggested"] for l in lines if l["suggested"] > 0},
                "total": total, "unpriced": miss, "price_signal": sigs, "champion": pr.get("champion_label")})
        made += 1
    return made


def close_deadlines(conn: sqlite3.Connection, now: int) -> tuple[int, int]:
    """마감이 지난 대기 제안은 만료. 반려·만료(또는 제안이 없던) 매장은 가상 점포가 예전 방식으로 주문한다."""
    expired = legacy = 0
    for p in conn.execute("SELECT id, store FROM proposals WHERE status = 'pending' AND deadline_at <= ?", (now,)).fetchall():
        with tx(conn):
            n = conn.execute("UPDATE proposals SET status = 'expired', revision = revision + 1 WHERE id = ? AND status = 'pending'",
                             (p["id"],)).rowcount
            if n:
                audit(conn, now, SYSTEM, "expire", f"P{p['id']}",
                      {"store": STORE_BY[p["store"]].name, "note": "마감(18시)까지 결정이 없어 만료. 시스템 제안은 주문하지 않음"})
                expired += 1
    for p in conn.execute("SELECT * FROM proposals WHERE status IN ('rejected', 'expired') AND fallback IS NULL "
                          "AND deadline_at <= ?", (now,)).fetchall():
        st = STORE_BY[p["store"]]
        lines = [dict(r) for r in conn.execute("SELECT * FROM proposal_lines WHERE proposal_id = ?", (p["id"],))]
        ll = legacy_lines(conn, st, p["deliver_day"], lines)
        with tx(conn):
            oid, total = _place(conn, st.id, p["order_day"], "legacy", p["id"], now, ll)
            conn.execute("UPDATE proposals SET fallback = ? WHERE id = ?", (f"legacy:{oid}", p["id"]))
            audit(conn, now, STORE_SIM, "legacy", f"O{oid}", {
                "store": st.name, "after": f"P{p['id']} {STATUS[p['status']]}", "lines": {l["item"]: l["qty"] for l in ll if l["qty"] > 0},
                "total": total, "note": "지난주 같은 요일 사용량 ×1.3까지 채움(가상 점포 자체 주문)"})
        legacy += 1
    # 제안 자체가 없던 매장(수집기가 13~18시에 멈춰 있던 날): 오늘·어제만 본다
    today = kst_day(now)
    pr = None
    for day in (shift_day(today, -1), today):
        if now < _at(day, DEADLINE_HOUR):
            continue
        for st in STORES:
            if conn.execute("SELECT 1 FROM proposals WHERE store = ? AND order_day = ?", (st.id, day)).fetchone() or \
                    conn.execute("SELECT 1 FROM orders WHERE store = ? AND order_day = ?", (st.id, day)).fetchone():
                continue
            if pr is None:
                pr = json.loads(get_meta(conn, META_COSTS) or "null") or {}
                pr = pr.get("prices") or {}
            ll = legacy_lines(conn, st, shift_day(day, 1), plan(conn, st, day, pr))
            with tx(conn):
                oid, total = _place(conn, st.id, day, "legacy", None, now, ll)
                audit(conn, now, STORE_SIM, "legacy", f"O{oid}", {
                    "store": st.name, "after": f"{day} 제안 없음", "lines": {l["item"]: l["qty"] for l in ll if l["qty"] > 0},
                    "total": total, "note": "제안이 나오지 않은 날(수집기 멈춤 등): 가상 점포가 예전 방식으로 주문"})
            legacy += 1
    return expired, legacy


# ---- 사람의 결정 ---------------------------------------------------------------------
def clean_note(text: object) -> str:
    s = re.sub(r"[\x00-\x1f\x7f]+", " ", str(text or "")).strip()
    return s[:NOTE_MAX]


def check_actor(actor: object) -> str:
    a = str(actor or "").strip()
    if not _ACTOR_RE.match(a) or a in (SYSTEM, STORE_SIM, EXPLAINER):
        raise DecisionError("결정한 사람 이름이 올바르지 않습니다")
    return a


def _draft_ok(conn: sqlite3.Connection, eid: int, pid: int) -> bool:
    """해설 E{eid}가 이 제안의 초안을 냈는지(검증을 통과한 해설만)."""
    r = conn.execute("SELECT checked FROM explanations WHERE id = ? AND status = 'ok'", (eid,)).fetchone()
    if not r or not r["checked"]:
        return False
    return any(s.get("pid") == pid for s in json.loads(r["checked"]).get("stores", []))


def decide(conn: sqlite3.Connection, pid: int, action: str, actor: str, now: int, *, revision: int | None = None,
           changes: dict[str, float] | None = None, note: str = "", draft: int | None = None) -> dict:
    """승인(approve, 수정은 changes로)·반려(reject). 승인된 것만 주문이 된다. 결정은 되돌리지 않는다.
    draft: 관리자가 '초안 넣기'로 본 Claude 해설 번호. 감사 로그에 함께 남긴다(결정은 여전히 사람이 한다)."""
    actor = check_actor(actor)
    note = clean_note(note)
    if action not in ("approve", "reject"):
        raise DecisionError("모르는 결정입니다")
    if draft is not None and not _draft_ok(conn, int(draft), pid):
        raise DecisionError("이 제안에 대한 해설 초안이 아닙니다")
    ref = {"draft": f"E{int(draft)}"} if draft is not None else {}
    with tx(conn):
        p = conn.execute("SELECT * FROM proposals WHERE id = ?", (pid,)).fetchone()
        if p is None:
            raise DecisionError("없는 제안입니다")
        if p["status"] != "pending":
            raise DecisionError(f"이미 '{STATUS[p['status']]}' 처리된 제안입니다")
        if now >= p["deadline_at"]:
            raise DecisionError("마감(18시)이 지나 결정을 받지 않습니다")
        if revision is not None and int(revision) != p["revision"]:
            raise DecisionError("그사이 제안이 바뀌었습니다. 새로 불러온 뒤 다시 결정하세요")
        st = STORE_BY[p["store"]]
        lines = {r["item"]: dict(r) for r in conn.execute("SELECT * FROM proposal_lines WHERE proposal_id = ?", (pid,))}
        if action == "reject":
            if len(note) < 2:
                raise DecisionError("반려 사유를 적어 주세요")
            conn.execute("UPDATE proposals SET status = 'rejected', decided_at = ?, decided_by = ?, note = ?, "
                         "revision = revision + 1 WHERE id = ?", (now, actor, note, pid))
            audit(conn, now, actor, "reject", f"P{pid}", {"store": st.name, "order_day": p["order_day"], "note": note, **ref})
            return {"id": pid, "status": "rejected"}
        final = {i: l["suggested"] for i, l in lines.items()}
        diffs = []
        for item, raw in (changes or {}).items():
            if item not in lines:
                raise DecisionError(f"제안에 없는 품목입니다: {item}")
            try:
                q = round(float(raw), 1)
            except (TypeError, ValueError):
                raise DecisionError(f"{item} 수량이 숫자가 아닙니다") from None
            ln = lines[item]
            cap = max(ln["suggested"] * EDIT_CAP, ln["suggested"] + 20 * ln["pack"])
            if not (0 <= q <= cap) or math.isnan(q):
                raise DecisionError(f"{item} 수량은 0~{cap:g}kg 사이여야 합니다")
            if abs(q - ln["suggested"]) > 1e-9:
                diffs.append({"item": item, "from": ln["suggested"], "to": q})
            final[item] = q
        if diffs and len(note) < 2:
            raise DecisionError("수정한 이유를 적어 주세요")
        status = "edited" if diffs else "approved"
        for item, q in final.items():
            conn.execute("UPDATE proposal_lines SET final = ? WHERE proposal_id = ? AND item = ?", (q, pid, item))
        ol = [{"item": i, "qty": q, "unit_price": lines[i]["unit_price"]} for i, q in final.items()]
        oid, total = _place(conn, st.id, p["order_day"], "proposal", pid, now, ol)
        conn.execute("UPDATE proposals SET status = ?, decided_at = ?, decided_by = ?, note = ?, total = ?, "
                     "revision = revision + 1 WHERE id = ?", (status, now, actor, note or None, total, pid))
        audit(conn, now, actor, "edit" if diffs else "approve", f"P{pid}", {
            "store": st.name, "order_day": p["order_day"], "order": f"O{oid}", "total": total,
            "changes": diffs, "note": note or None, **ref})
        return {"id": pid, "status": status, "order": oid, "total": total}


# ---- 한 번 돌기(수집 루프의 '발주' 작업) -----------------------------------------------
def run(conn: sqlite3.Connection, now: int) -> str:
    now = int(now)
    started = ensure_started(conn, now)
    today = kst_day(now)
    with tx(conn):
        _fill_totals(conn)
    exp, leg = close_deadlines(conn, now)
    with tx(conn):
        got = receive(conn, today)
    closed = close_days(conn, today)
    data = refresh_costs(conn, now)
    made = propose(conn, now, data["prices"])
    parts = []
    if started:
        parts.append("가상 체인 시작")
    if closed:
        parts.append(f"지난 날 마감 {closed}일")
    if got:
        parts.append(f"입고 {got}건")
    if made:
        parts.append(f"제안 {made}건")
    if exp:
        parts.append(f"만료 {exp}건")
    if leg:
        parts.append(f"예전 방식 주문 {leg}건")
    pend = conn.execute("SELECT COUNT(*) FROM proposals WHERE status = 'pending'").fetchone()[0]
    parts.append(f"승인 대기 {pend}건")
    return " · ".join(parts)


# ---- 화면용 -----------------------------------------------------------------------
def _proposal(conn: sqlite3.Connection, p: sqlite3.Row) -> dict:
    lines = [dict(r) for r in conn.execute(
        "SELECT item, on_hand, projected, need, safety, extra, suggested, final, pack, unit_price, signal, reason "
        "FROM proposal_lines WHERE proposal_id = ?", (p["id"],))]
    order = {i: n for n, i in enumerate(USED)}
    lines.sort(key=lambda l: order.get(l["item"], 99))
    fb = None
    if p["fallback"]:
        oid = int(p["fallback"].split(":")[1])
        o = conn.execute("SELECT total FROM orders WHERE id = ?", (oid,)).fetchone()
        fb = {"order": oid, "total": o["total"] if o else None,
              "lines": {r["item"]: r["qty"] for r in conn.execute("SELECT item, qty FROM order_lines WHERE order_id = ?", (oid,))}}
    return {"id": p["id"], "store": p["store"], "order_day": p["order_day"], "deliver_day": p["deliver_day"],
            "created_at": p["created_at"], "deadline_at": p["deadline_at"], "status": p["status"], "revision": p["revision"],
            "price_base": p["price_base"], "champion": p["champion"], "decided_at": p["decided_at"],
            "decided_by": p["decided_by"], "note": p["note"], "total": p["total"], "fallback": fb, "lines": lines,
            "unpriced": _total([(l["item"], l["final"] if l["final"] is not None else l["suggested"], l["unit_price"]) for l in lines])[1]}


def _detail_text(action: str, d: dict) -> str:
    st = d.get("store") or ""
    by = f" · Claude 초안 {d['draft']} 참고" if d.get("draft") else ""
    if action == "draft":
        ch = d.get("changes") or []
        chs = ", ".join(f"{c['store']} {c['item']} {c['from']:g}→{c['to']:g}kg" for c in ch[:4]) + (" 외" if len(ch) > 4 else "")
        return f"{', '.join(d.get('proposals') or [])} 초안 {len(ch)}줄({chs}) · 사람이 승인해야 주문" + (" · 가상 응답" if d.get("sim") else "")
    if action == "start":
        return d.get("note") or ""
    if action == "propose":
        n = len(d.get("lines") or {})
        sig = f" · 가격 신호 {', '.join(d['price_signal'])}" if d.get("price_signal") else ""
        tot = f" · {d['total']:,}원" if d.get("total") is not None else ""
        tot += f"({'·'.join(d['unpriced'])} 제외)" if tot and d.get("unpriced") else ""
        return f"{st} {d.get('deliver_day', '')} 받을 {n}품목{tot}{sig}"
    if action in ("approve", "edit"):
        ch = d.get("changes") or []
        chs = ", ".join(f"{c['item']} {c['from']:g}→{c['to']:g}kg" for c in ch[:4]) + (" 외" if len(ch) > 4 else "")
        tot = f" · {d['total']:,}원" if d.get("total") is not None else ""
        return f"{st} {d.get('order', '')}{tot}" + (f" · {chs}" if chs else "") + (f" · 사유: {d['note']}" if d.get("note") else "") + by
    if action == "reject":
        return f"{st} · 사유: {d.get('note', '')}{by}"
    if action == "expire":
        return f"{st} · {d.get('note', '')}"
    if action == "legacy":
        tot = f" · {d['total']:,}원" if d.get("total") is not None else ""
        return f"{st} ({d.get('after', '')}){tot} · {d.get('note', '')}"
    return ""


def snapshot(conn: sqlite3.Connection, now: int) -> dict:
    now = int(now)
    today = kst_day(now)
    cached = json.loads(get_meta(conn, META_COSTS) or "null") or {}
    costs = cached.get("costs") or {"menus": [], "trend": {}, "days": []}
    prices = cached.get("prices") or {"items": {}, "champion": None, "champion_label": None, "forecast_base": None}
    last_day = conn.execute("SELECT MAX(order_day) FROM proposals").fetchone()[0]
    current = [_proposal(conn, p) for p in conn.execute(
        "SELECT * FROM proposals WHERE order_day = ? ORDER BY store", (last_day,))] if last_day else []
    since = shift_day(today, -28)
    hist = [{"id": p["id"], "store": p["store"], "day": p["order_day"], "status": p["status"], "total": p["total"],
             "by": p["decided_by"], "mins": round((p["decided_at"] - p["created_at"]) / 60) if p["decided_at"] else None,
             "fallback": bool(p["fallback"])}
            for p in conn.execute("SELECT * FROM proposals WHERE order_day >= ? ORDER BY order_day DESC, store", (since,))]
    counts = {k: 0 for k in STATUS}
    for h in hist:
        counts[h["status"]] += 1
    decided = counts["approved"] + counts["edited"] + counts["rejected"]
    mins = sorted(h["mins"] for h in hist if h["mins"] is not None)
    # 재고: 지금 가진 것, 내일까지 기한이 끝나는 것, 지난 7일 평균 사용량으로 며칠 버티는지
    stock = []
    for st in STORES:
        rows = []
        for item in USED:
            lots = _lots(conn, st.id, item, today)
            qty = sum(l["qty"] for l in lots)
            soon = sum(l["qty"] for l in lots if l["expires"] <= shift_day(today, 1))
            u = conn.execute("SELECT AVG(used + short) FROM stock_days WHERE store = ? AND item = ? AND day >= ?",
                             (st.id, item, shift_day(today, -7))).fetchone()[0]
            rows.append({"item": item, "qty": round(qty, 1), "soon": round(soon, 1),
                         "cover": round(qty / u, 1) if u else None, "daily": round(u, 1) if u else None})
        stock.append({"store": st.id, "items": rows})
    led = conn.execute(
        "SELECT COUNT(DISTINCT day) AS days, SUM(waste) AS waste, SUM(waste_won) AS waste_won, SUM(used) AS used, "
        "SUM(short) AS short, SUM(short > 0) AS short_n, COUNT(*) AS cells FROM stock_days WHERE day >= ?", (since,)).fetchone()
    buy = {r["source"]: {"n": r["n"], "total": r["total"]} for r in conn.execute(
        "SELECT source, COUNT(*) AS n, SUM(total) AS total FROM orders WHERE order_day >= ? AND source != 'opening' GROUP BY source",
        (since,))}
    sales7 = {r["menu"]: r["n"] for r in conn.execute(
        "SELECT menu, SUM(servings) AS n FROM chain_sales WHERE day >= ? AND day < ? GROUP BY menu",
        (shift_day(today, -7), today))}
    daily = [{"day": r["day"], "n": r["n"]} for r in conn.execute(
        "SELECT day, SUM(servings) AS n FROM chain_sales WHERE day >= ? AND day < ? GROUP BY day ORDER BY day",
        (shift_day(today, -14), today))]
    for m in costs.get("menus", []):
        n = sales7.get(m["id"], 0)
        m["sold7"] = n
        m["impact7"] = round((m["now"] - m["usual"]) * n) if m.get("now") is not None and m.get("usual") is not None else None
    audit_rows = []
    for r in conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 80"):
        d = json.loads(r["detail"])
        audit_rows.append({"id": r["id"], "at": r["at"], "actor": r["actor"], "action": r["action"], "target": r["target"],
                           "text": _detail_text(r["action"], d), "hash": r["hash"][:10], "prev": r["prev"][:10]})
    pend = [p for p in current if p["status"] == "pending"]
    return {
        "generated_at": now, "today": today, "fictional": True,
        "chain": {"name": chain.CHAIN_NAME, "markup": MARKUP,
                  "stores": [{"id": s.id, "name": s.name, "area": s.area} for s in STORES],
                  "menus": [{"id": m.id, "name": m.name, "price": m.price, "other": m.other, "recipe": m.recipe} for m in MENUS],
                  "items": {i: {"shelf": ITEMS[i].shelf, "pack": ITEMS[i].pack, "units": ITEMS[i].units} for i in USED}},
        "rules": {"propose_hour": PROPOSE_HOUR, "deadline_hour": DEADLINE_HOUR, "signal": SIGNAL, "buy_ahead": BUY_AHEAD_MAX,
                  "legacy_par": LEGACY_PAR, "safety_z": SAFETY_Z, "cost_alert": chain.COST_ALERT},
        "prices": prices, "costs": costs, "costs_at": cached.get("at"),
        "current": current, "pending": len(pend),
        "next_deadline": min((p["deadline_at"] for p in pend), default=None),
        "history": hist,
        "metrics": {"counts": counts, "decided": decided,
                    "approve_rate": round((counts["approved"] + counts["edited"]) / decided, 3) if decided else None,
                    "edit_rate": round(counts["edited"] / (counts["approved"] + counts["edited"]), 3)
                    if counts["approved"] + counts["edited"] else None,
                    "median_mins": median(mins) if mins else None,
                    "days": led["days"] or 0, "waste_kg": round(led["waste"] or 0, 1), "waste_won": round(led["waste_won"] or 0),
                    "used_kg": round(led["used"] or 0, 1), "short_kg": round(led["short"] or 0, 1),
                    "short_n": led["short_n"] or 0, "cells": led["cells"] or 0,
                    "buy": buy},
        "stock": stock, "sales_daily": daily,
        "audit": audit_rows, "verify": verify(conn),
    }
