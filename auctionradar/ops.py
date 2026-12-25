"""운영 화면에 실을 숫자 모으기 (DB만 읽는다, API는 부르지 않는다).

- 수집기 상태: 루프가 남긴 meta('runner')와 심장 박동 나이로 정상·주의·멈춤을 가른다.
- API별 호출: 오늘 성공·실패·응답 시간(중앙값·최대)·예산, 시간대별 호출 수.
- 실시간 경매: 날짜별 수집 상태(증분·재동기화·놓친 행), 최근 24시간 낙찰 시각 분포, 많이 거래된 품목.
- 정산정보: 최근 14일 × 도매시장 수집 현황.
- 최근 호출 기록과 오류. 호출 기록에는 키가 없다(요청 인자만 남긴다).
"""

from __future__ import annotations

import json
import os
import sqlite3
from statistics import median

from .api import KIND_SHORT
from .config import Settings
from .runner import load_status
from .timeutil import kst_day, shift_day

API_LABEL = {"realtime": "실시간 경매", "settle": "정산정보", "codes": "코드표", "meat": "소·돼지 경매", "survey": "조사가격", "quote": "닭·계란·수입 단가", "landing": "산지 위판장"}
STALE_HEARTBEAT_S = 300  # 수집기 신호가 이보다 오래되면 멈춘 것으로 본다
STALE_REALTIME_S = 15 * 60  # 실시간 수집이 이보다 오래 성공하지 못하면 주의
SETTLE_DAYS = 14

_DAY = "cond[trd_clcln_ymd::EQ]"
_MKT = "cond[whsl_mrkt_cd::EQ]"


def _group(api: str) -> str:
    if api.startswith("meat."):
        return "meat"
    if api.startswith(("quote.", "landing.")):
        return api.split(".")[0]
    return "survey" if api == "recent" else api if api in ("realtime", "settle") else "codes"


def _kst_hour(epoch: int) -> int:
    return ((epoch + 9 * 3600) // 3600) % 24

RESTART_S = 180  # 멈춘 지 이보다 짧으면 다시 켜는 중으로 본다. 넘기면 정말 멈춘 것이다


def health(runner: dict | None, now: int) -> dict:
    """level: ok | warn | down, text: 한 줄 설명"""
    if runner is None:
        return {"level": "down", "text": "수집기가 아직 상태를 남기지 않았습니다"}
    age = now - int(runner.get("updated_at") or 0)
    state = runner.get("state")
    if state == "stopped" and age < RESTART_S:  # 새 버전을 올리면 1분쯤 껐다 켠다
        return {"level": "warn", "text": "수집기 다시 켜는 중 (새 버전 반영)"}
    if state == "stopped":
        return {"level": "down", "text": "수집기 멈춤 (서비스 종료)"}
    if age > STALE_HEARTBEAT_S:
        return {"level": "down", "text": f"수집기 응답 없음 (마지막 신호 {age // 60}분 전)"}
    if state == "nokey":
        return {"level": "down", "text": runner.get("message") or "인증키 없음"}
    if state == "hold":
        return {"level": "down", "text": runner.get("message") or "쉬는 중"}
    jobs = {j["name"]: j for j in runner.get("jobs") or []}
    rt = jobs.get("realtime") or {}
    why = lambda j: KIND_SHORT.get(j.get("last_error_kind") or "", "실패")  # noqa: E731
    if rt.get("streak"):
        return {"level": "warn", "text": f"실시간 경매 {rt['streak']}회 연속 실패({why(rt)}): 간격을 늘려 다시 시도 중"}
    failing = [j for j in jobs.values() if j.get("streak")]
    spent = [j for j in failing if j.get("last_error_kind") in ("budget", "quota")]
    if spent and len(spent) == len(failing):
        return {"level": "warn", "text": f"{'·'.join(j.get('label') or j['name'] for j in spent)}: 오늘 호출 몫을 다 써 0시 5분에 이어 받음"}
    if failing:
        names = "·".join(f"{j.get('label') or j['name']} {j['streak']}회" for j in failing)
        return {"level": "warn", "text": f"{names} 연속 실패({why(failing[0])}): 간격을 늘려 다시 시도 중"}
    if state == "backoff":
        return {"level": "warn", "text": runner.get("message") or "일부 작업 실패"}
    last_ok = rt.get("last_ok_at")
    if not last_ok:
        return {"level": "warn", "text": "아직 실시간 경매를 한 번도 받지 못했습니다"}
    if now - int(last_ok) > STALE_REALTIME_S:
        return {"level": "warn", "text": f"실시간 경매 마지막 성공 {(now - int(last_ok)) // 60}분 전"}
    return {"level": "ok", "text": "정상 수집 중"}


def _apis(conn: sqlite3.Connection, today: str, budget: int, meat_budget: int, quote_budget: int, landing_budget: int) -> list[dict]:
    rows = conn.execute(
        "SELECT api, ok, ms, at, err_kind, err_code FROM calls WHERE kst_day = ? ORDER BY at", (today,)
    ).fetchall()
    acc: dict[str, dict] = {}
    for r in rows:
        g = _group(r["api"])
        a = acc.setdefault(g, {"api": g, "label": API_LABEL[g], "calls": 0, "ok": 0, "fail": 0, "ms_ok": [],
                               "last_ok_at": None, "last_fail_at": None, "last_err": None})
        a["calls"] += 1
        if r["ok"]:
            a["ok"] += 1
            a["ms_ok"].append(r["ms"])
            a["last_ok_at"] = r["at"]
        else:
            a["fail"] += 1
            a["last_fail_at"] = r["at"]
            a["last_err"] = _err_text(r["err_kind"], r["err_code"])
    out = []
    for g in ("realtime", "meat", "settle", "survey", "quote", "landing", "codes"):
        a = acc.get(g) or {"api": g, "label": API_LABEL[g], "calls": 0, "ok": 0, "fail": 0, "ms_ok": [],
                           "last_ok_at": None, "last_fail_at": None, "last_err": None}
        ms = a.pop("ms_ok")
        a["p50_ms"] = int(median(ms)) if ms else None
        a["max_ms"] = max(ms) if ms else None
        # 예산은 API(상세기능)마다 따로다. 코드표는 종류마다 따로라 합계에는 예산을 달지 않는다
        a["budget"] = {"codes": None, "meat": meat_budget, "quote": quote_budget, "landing": landing_budget}.get(g, budget)
        out.append(a)
    return out


def _hourly_calls(conn: sqlite3.Connection, today: str) -> list[dict]:
    hours = [{"h": h, "ok": 0, "fail": 0} for h in range(24)]
    for r in conn.execute("SELECT at, ok FROM calls WHERE kst_day = ?", (today,)):
        hours[_kst_hour(r["at"])]["ok" if r["ok"] else "fail"] += 1
    return hours


def _trades_24h(conn: sqlite3.Connection, now: int) -> dict:
    start = (now // 3600 - 23) * 3600  # 지금 시각이 든 시간까지 24칸
    buckets = [{"at": start + i * 3600, "h": _kst_hour(start + i * 3600), "n": 0} for i in range(24)]
    rows = conn.execute(
        "SELECT (scsbd_at - ?) / 3600 AS b, COUNT(*) AS n FROM trades WHERE scsbd_at >= ? AND scsbd_at < ? GROUP BY b",
        (start, start, start + 24 * 3600),
    ).fetchall()
    for r in rows:
        if 0 <= r["b"] < 24:
            buckets[r["b"]]["n"] = r["n"]
    items = conn.execute(
        "SELECT COALESCE(NULLIF(sclsf_nm, ''), item_nm, '-') AS item, COUNT(*) AS n, COUNT(DISTINCT market_cd) AS markets "
        "FROM trades WHERE scsbd_at >= ? GROUP BY item ORDER BY n DESC LIMIT 10",
        (now - 24 * 3600,),
    ).fetchall()
    latest = conn.execute("SELECT MAX(scsbd_at), MAX(first_seen_at) FROM trades").fetchone()
    return {
        "hours": buckets,
        "total": sum(b["n"] for b in buckets),
        "items": [{"item": r["item"], "n": r["n"], "markets": r["markets"]} for r in items],
        "latest_scsbd_at": latest[0],
        "latest_seen_at": latest[1],
    }


def _rt_state(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute("SELECT * FROM rt_state ORDER BY trd_date DESC, scope LIMIT 6").fetchall()
    out = []
    for r in rows:
        stored = conn.execute("SELECT COUNT(*) FROM trades WHERE trd_date = ?", (r["trd_date"],)).fetchone()[0]
        out.append({**dict(r), "stored": stored})
    return out


def _settle(conn: sqlite3.Connection, today: str) -> dict:
    days = [shift_day(today, -i) for i in range(SETTLE_DAYS, 0, -1)]  # 오래된 날 → 어제
    names = {r["code"]: r["name"] for r in conn.execute("SELECT code, name FROM codes WHERE kind = 'markets'")}
    got = conn.execute(
        "SELECT trd_date, market_cd, total, fetched_at FROM settle_state WHERE trd_date >= ? AND trd_date <= ?",
        (days[0], days[-1]),
    ).fetchall()
    cells: dict[str, dict[str, int]] = {}
    for r in got:
        cells.setdefault(r["market_cd"], {})[r["trd_date"]] = r["total"]
    codes = sorted(set(names) | set(cells))
    markets = [
        {"code": c, "name": names.get(c) or c, "totals": [cells.get(c, {}).get(d) for d in days]} for c in codes
    ]
    summary = conn.execute(
        "SELECT COUNT(DISTINCT trd_date) AS days, MIN(trd_date) AS first, MAX(trd_date) AS last, COUNT(*) AS pairs "
        "FROM settle_state"
    ).fetchone()
    rows = conn.execute("SELECT COUNT(*) FROM settlements").fetchone()[0]
    return {"days": days, "markets": markets, "summary": {**dict(summary), "rows": rows}}


def _param_text(api: str, raw: str) -> str:
    try:
        p = json.loads(raw or "{}")
    except ValueError:
        return ""
    bits = []
    if p.get(_DAY):
        bits.append(str(p[_DAY]))
    if p.get(_MKT):
        bits.append(f"시장 {p[_MKT]}")
    if api.startswith("landing."):
        return f"{p.get('baseDt', '')} · {p.get('pageNo', '')}쪽"
    if api.startswith("quote."):
        a, b = (str(p.get(k) or "") for k in (("strtYymm", "endYymm") if api == "quote.trade" else ("startYmd", "endYmd")))
        return f"{a}~{b}" + (f" · {p['cntyCd']}" if p.get("cntyCd") else "")
    if api.startswith("meat."):
        d = str(p.get("auctDate") or p.get("startYmd") or "")
        rng = f"{p['startNo']}~{p.get('endNo')}번" if p.get("startNo") else "하루 평균"
        return f"{d[:4]}-{d[4:6]}-{d[6:]} · {'소' if 'cattle' in api else '돼지' if 'pig' in api else '시장별'} · {rng}"
    if _group(api) == "codes":
        bits.append(api)
    if p.get("pageNo") is not None:
        bits.append(f"{p.get('pageNo')}쪽×{p.get('numOfRows')}")
    return " · ".join(bits)


def _err_text(kind: str | None, code: str | None) -> str:
    label = KIND_SHORT.get(kind or "", kind or "실패")
    if not code:
        return label
    code = code.zfill(2) if code.isdigit() else code  # 포털 코드는 두 자리(05)로 알려져 있다
    return f"{label} ({code})"


def _calls(conn: sqlite3.Connection, where: str, limit: int) -> list[dict]:
    rows = conn.execute(
        f"SELECT at, api, params, ok, rows, total, ms, err_kind, err_code FROM calls {where} ORDER BY id DESC LIMIT ?",
        (limit,),
    ).fetchall()
    return [
        {
            "at": r["at"],
            "api": API_LABEL[_group(r["api"])],
            "what": _param_text(r["api"], r["params"]),
            "ok": bool(r["ok"]),
            "rows": r["rows"],
            "total": r["total"],
            "ms": r["ms"],
            "err": None if r["ok"] else _err_text(r["err_kind"], r["err_code"]),
        }
        for r in rows
    ]


def snapshot(conn: sqlite3.Connection, now: int, s: Settings, db_path: str | None = None) -> dict:
    today = kst_day(now)
    runner = load_status(conn)
    for j in (runner or {}).get("jobs") or []:
        j["last_error_short"] = _err_text(j.get("last_error_kind"), j.get("last_error_code")) if j.get("last_error") else ""
    counts = {
        "trades": conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0],
        "settlements": conn.execute("SELECT COUNT(*) FROM settlements").fetchone()[0],
        "codes": conn.execute("SELECT COUNT(*) FROM codes").fetchone()[0],
        "calls": conn.execute("SELECT COUNT(*) FROM calls").fetchone()[0],
    }
    size = None
    if db_path and os.path.exists(db_path):
        size = sum(os.path.getsize(p) for p in (db_path, db_path + "-wal") if os.path.exists(p))
    return {
        "generated_at": now,
        "today": today,
        "health": health(runner, now),
        "runner": runner,
        "apis": _apis(conn, today, s.daily_call_budget, s.meat_daily_budget, s.quote_daily_budget, s.landing_daily_budget),
        "hourly_calls": _hourly_calls(conn, today),
        "trades": _trades_24h(conn, now),
        "today_trades": conn.execute("SELECT COUNT(*) FROM trades WHERE trd_date = ?", (today,)).fetchone()[0],
        "rt_state": _rt_state(conn),
        "settle": _settle(conn, today),
        "recent_calls": _calls(conn, "", 30),
        "errors": _calls(conn, "WHERE ok = 0", 12),
        "storage": {**counts, "db_bytes": size},
        "settings": {
            "poll_every_s": s.poll_every_s,
            "resync_every_s": s.resync_every_s,
            "settle_every_s": s.settle_every_s,
            "budget": s.daily_call_budget,
            "page_size": s.page_size,
            "timeout_s": s.timeout_s,
            "trade_retain_days": s.trade_retain_days,
            "settle_retain_days": s.settle_retain_days,
        },
    }
