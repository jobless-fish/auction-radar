"""거래 단위 점검: 원본의 단위와 포장 무게가 '원/kg'으로 바꿔도 되는 값인지 하루 한 번 센다.

세 가지를 본다.
- 분야별로 원본에 적힌 단위(kg·마리·상자…)가 몇 건인지. 무게나 단위가 없어 계산에서 빠진 건수도 센다.
- 품목별로 포장 크기마다 kg당 값이 얼마인지. '1kg'이라 적었지만 실은 한 마리·한 상자 값이면 이 칸만 크게 비싸다.
- 정산정보의 총가격 ÷ 총물량이 '평균가 ÷ 포장 무게'와 맞는지. 두 길로 낸 값이 같으면 환산이 맞다.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict

from .db import get_meta, set_meta
from .prices import _r, basis_of, item_key, place
from .timeutil import kst_day, shift_day

META = "units"
VERSION = 2  # 세는 방법을 바꾸면 올린다. 다르면 그날 안이라도 다시 센다
TRADE_DAYS = 7
SETTLE_DAYS = 3
TOP_PACKS = 8
SEA_DAYS = 14  # 생선은 실시간 낙찰에 거의 없어 정산정보로 본다
MIN_ROWS = 5

TRADES = ("SELECT lclsf_nm, mclsf_nm, sclsf_nm, unit_nm, unit_qty, pkg_nm, COUNT(*), "
          "SUM(price * CASE WHEN qty > 0 THEN qty ELSE 1 END), SUM(CASE WHEN qty > 0 THEN qty ELSE 1 END) "
          "FROM trades WHERE trd_date >= ? AND price > 0 GROUP BY 1, 2, 3, 4, 5, 6")
SETTLES = ("SELECT lclsf_nm, mclsf_nm, sclsf_nm, unit_nm, COUNT(*), SUM(totprc), SUM(unit_tot_qty), SUM(totprc / avgprc * unit_qty) "
           "FROM settlements WHERE trd_date IN ({}) AND totprc > 0 AND avgprc > 0 AND unit_qty > 0 AND unit_tot_qty > 0 GROUP BY 1, 2, 3, 4")

SEA = ("SELECT lclsf_nm, mclsf_nm, sclsf_nm, unit_nm, unit_qty, pkg_nm, COUNT(*), SUM(totprc), SUM(unit_tot_qty) "
       "FROM settlements WHERE trd_date >= ? AND lclsf_nm IN ({}) AND totprc > 0 AND unit_tot_qty > 0 GROUP BY 1, 2, 3, 4, 5, 6")


def sea(conn: sqlite3.Connection, today: str) -> list[dict]:
    """수산물 품목마다 정산정보의 단위·포장 크기별 건수와 kg당 값."""
    start = shift_day(today, -SEA_DAYS)
    groups = [r[0] for r in conn.execute("SELECT DISTINCT lclsf_nm FROM settlements WHERE trd_date >= ?", (start,)) if place(r[0] or "")[0] == "fish"]
    acc: dict[tuple, dict] = defaultdict(dict)
    for l, m, s, unit, size, pkg, n, won, tot in conn.execute(SEA.format(", ".join("?" * len(groups))), (start, *groups)) if groups else ():
        k = item_key(m or "", s or "", l or "")
        if not k:
            continue
        b = basis_of(unit)
        c = acc[(k[0], k[1])].setdefault((size, unit, pkg or ""), [0, 0.0, 0.0])
        c[0] += n
        c[1] += won
        c[2] += tot * (b[1] if b else 1.0)
    out = []
    for (_, label), by in acc.items():
        out.append({"label": label, "n": sum(c[0] for c in by.values()), "p": _r(sum(c[1] for c in by.values()) / sum(c[2] for c in by.values())),
                    "packs": [{"size": z, "unit": u, "pkg": g, "n": c[0], "p": _r(c[1] / c[2])} for (z, u, g), c in sorted(by.items(), key=lambda kv: -kv[1][0])[:TOP_PACKS]]})
    return sorted(out, key=lambda i: -i["n"])


def audit(conn: sqlite3.Connection, now: float) -> dict:
    today = kst_day(now)
    fields: dict[str, dict] = defaultdict(lambda: {"rows": 0, "skipped": 0, "units": defaultdict(int)})
    packs: dict[str, dict] = defaultdict(lambda: defaultdict(lambda: [0, 0.0, 0.0]))
    names: dict[str, tuple[str, str]] = {}
    for l, m, s, unit, size, pkg, n, won, cnt in conn.execute(TRADES, (shift_day(today, -TRADE_DAYS),)):
        k = item_key(m or "", s or "", l or "")
        if not k:
            continue
        f = fields[place(l or "")[0]]
        f["rows"] += n
        f["units"][unit or "없음"] += n
        names.setdefault(k[0], (k[1], place(l or "")[0]))
        b = basis_of(unit)
        if b is None or not size or size <= 0:
            f["skipped"] += n
            continue
        c = packs[k[0]][(size, unit, pkg or "")]
        c[0] += n
        c[1] += won
        c[2] += cnt * size * b[1]
    days = [r[0] for r in conn.execute("SELECT DISTINCT trd_date FROM settlements WHERE trd_date < ? ORDER BY trd_date DESC LIMIT ?", (today, SETTLE_DAYS))]
    settle: dict[str, list[float]] = defaultdict(lambda: [0, 0.0, 0.0, 0.0])
    for l, m, s, unit, n, won, tot, base in conn.execute(SETTLES.format(", ".join("?" * len(days))), days) if days else ():
        k = item_key(m or "", s or "", l or "")
        if k:
            names.setdefault(k[0], (k[1], place(l or "")[0]))
            for i, v in enumerate((n, won, tot, base)):
                settle[k[0]][i] += v
    items = []
    for key, by in packs.items():
        rows = sum(c[0] for c in by.values())
        if rows < MIN_ROWS:
            continue
        top = sorted(by.items(), key=lambda kv: -kv[1][0])
        one = [c for (size, _, _), c in by.items() if size == 1]
        more = [c for (size, _, _), c in by.items() if size != 1]
        per = lambda cs: _r(sum(c[1] for c in cs) / b) if (b := sum(c[2] for c in cs)) else None  # noqa: E731
        st = settle.get(key)
        items.append({
            "label": names[key][0], "field": names[key][1], "n": rows,
            "one": {"n": sum(c[0] for c in one), "p": per(one)}, "more": {"n": sum(c[0] for c in more), "p": per(more)},
            "packs": [{"size": size, "unit": unit, "pkg": pkg, "n": c[0], "p": per([c])} for (size, unit, pkg), c in top[:TOP_PACKS]],
            "settle": {"n": st[0], "by_total": _r(st[1] / st[2]), "by_pack": _r(st[1] / st[3])} if st and st[2] and st[3] else None,
        })
    items.sort(key=lambda i: -i["n"])
    return {"day": today, "version": VERSION, "trade_days": TRADE_DAYS, "settle_days": days,
            "fields": {k: {"rows": f["rows"], "skipped": f["skipped"], "units": dict(sorted(f["units"].items(), key=lambda kv: -kv[1]))} for k, f in fields.items()},
            "items": items, "sea": sea(conn, today)}


def load(conn: sqlite3.Connection) -> dict | None:
    raw = get_meta(conn, META)
    return json.loads(raw) if raw else None


def stale(conn: sqlite3.Connection, now: float) -> bool:
    old = load(conn)
    return not (old and old.get("version") == VERSION and old.get("day") == kst_day(now))


def refresh(conn: sqlite3.Connection, now: float) -> str:
    """오늘 이미 셌으면 그대로 둔다."""
    if not stale(conn, now):
        return ""
    t = time.perf_counter()
    d = audit(conn, now)
    d["took_ms"] = round((time.perf_counter() - t) * 1000)
    set_meta(conn, META, json.dumps(d, ensure_ascii=False, separators=(",", ":")))
    return f"단위 점검 {len(d['items'])}품목"
