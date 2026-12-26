"""SQL 분석: sql/*.sql을 실제 자료에 돌려 결과·걸린 시간·실행 계획을 남긴다 (sql.html, data/sql.json).

- 쿼리는 파일 하나에 하나씩이고, 맨 위 주석(제목·질문·답·쓴 것·까닭)이 화면의 설명이 된다. 화면과 저장소의 글이 어긋나지 않게 한 곳에만 둔다.
- 수집을 막지 않으려고 시세 집계 때마다(10분) BUDGET_S만큼만 돌리고, 쓰기를 막은 채 쿼리 하나가 LIMIT_S를 넘기면 멈춘다.
- 속도 개선 실험은 하루치 낙찰을 메모리에 복사해 거기서 한다. 운영 DB에는 인덱스도 표도 만들지 않는다.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
from pathlib import Path
from statistics import median

from .db import get_meta, set_meta
from .timeutil import kst_day, shift_day

SQL_DIR = Path(__file__).parent / "sql"
META = "sql_analysis:"
VERSION = 1  # 돌리는 방법이나 담는 값을 바꾸면 올린다
START_DAYS = 89
NOON_S = 12 * 3600
LIMIT_S = 20.0
BUDGET_S = 8.0
STEP = 20000  # 이만큼의 VM 명령마다 시간을 본다
HEAD = {"제목": "title", "질문": "question", "답": "answer", "쓴 것": "tech", "까닭": "why"}
TUNE = "tuning"
TUNE_VERSION = 2
TUNE_ROWS_MAX = 150_000
SAMPLE_ROWS = 5_000  # 네 방법의 답을 모두 견줄 줄 수


def queries() -> list[dict]:
    out = []
    for f in sorted(SQL_DIR.glob("*.sql")):
        text = f.read_text(encoding="utf-8")
        q: dict = {"id": f.stem}
        body = []
        for line in text.splitlines():
            m = re.match(r"-- (제목|질문|답|쓴 것|까닭): (.+)$", line)
            if m and not body:
                q[HEAD[m[1]]] = m[2].strip()
            else:
                body.append(line)
        q["sql"] = "\n".join(body).strip()
        out.append(q)
    return out


def _guard(conn: sqlite3.Connection, limit_s: float) -> None:
    end = time.monotonic() + limit_s
    conn.set_progress_handler(lambda: 1 if time.monotonic() > end else 0, STEP)


def _plan(conn: sqlite3.Connection, sql: str, args: dict) -> list[str]:
    """실행 계획을 들여쓴 줄로."""
    depth = {0: -1}
    lines = []
    for r in conn.execute("EXPLAIN QUERY PLAN " + sql, args):
        depth[r[0]] = depth.get(r[1], -1) + 1
        lines.append("  " * depth[r[0]] + r[3])
    return lines


def last_day(conn: sqlite3.Connection, now: float) -> str | None:
    """어제까지 가운데 제대로 모인 마지막 날. 일요일처럼 몇 건뿐인 날은 건너뛴다."""
    today = kst_day(now)
    return conn.execute("""
        WITH d AS (SELECT trd_date, SUM(n) AS n FROM daily_items WHERE trd_date >= ? AND trd_date < ? GROUP BY trd_date)
        SELECT MAX(trd_date) FROM d WHERE n >= 0.3 * (SELECT AVG(n) FROM d)""", (shift_day(today, -30), today)).fetchone()[0]


def run_query(conn: sqlite3.Connection, q: dict, day: str, limit_s: float = LIMIT_S) -> dict:
    args = {k: v for k, v in (("day", day), ("start", shift_day(day, -START_DAYS))) if f":{k}" in q["sql"]}
    out: dict = {"day": day, "columns": [], "rows": [], "plan": [], "answer": None, "error": None}
    conn.execute("PRAGMA query_only = ON")
    _guard(conn, limit_s)
    t = time.perf_counter()
    try:
        out["plan"] = _plan(conn, q["sql"], args)
        t = time.perf_counter()
        cur = conn.execute(q["sql"], args)
        out["columns"] = [c[0] for c in cur.description]
        out["rows"] = [list(r) for r in cur.fetchall()]
    except sqlite3.OperationalError as e:
        out["error"] = f"{limit_s:.0f}초를 넘겨 멈춤" if "interrupt" in str(e) else str(e)
    finally:
        conn.set_progress_handler(None, 0)
        conn.execute("PRAGMA query_only = OFF")
    out["ms"] = round((time.perf_counter() - t) * 1000)
    out["answer"] = _answer(q, out)
    return out


def _answer(q: dict, r: dict) -> str | None:
    """결과 첫 줄로 '답' 문장을 채운다."""
    return q["answer"].format(**{c: _say(v) for c, v in zip(r["columns"], r["rows"][0])}) if r["rows"] else None


def _say(v: object) -> str:
    if isinstance(v, float):
        return f"{v:,.0f}" if v == round(v) and abs(v) >= 1000 else f"{v:g}"
    return "없음" if v is None else str(v)


# ---- 속도 개선 실험 ----------------------------------------------------------------
TUNE_QUESTION = "시장·품목마다 그날 마지막 낙찰가 하나씩 뽑기"
_SUB = """SELECT t.market_nm, t.sclsf_cd, t.price
FROM trades t
WHERE t.rowid = (
    SELECT x.rowid FROM trades x
    WHERE x.market_nm = t.market_nm AND x.sclsf_cd = t.sclsf_cd AND x.trd_date = t.trd_date
    ORDER BY x.scsbd_at DESC LIMIT 1)"""
_WIN = """SELECT market_nm, sclsf_cd, price
FROM (
    SELECT market_nm, sclsf_cd, price,
           ROW_NUMBER() OVER (PARTITION BY market_nm, sclsf_cd
                              ORDER BY scsbd_at DESC) AS rk
    FROM trades)
WHERE rk = 1"""
_INDEX = "CREATE INDEX trades_last ON trades (market_nm, sclsf_cd, scsbd_at DESC, price)"
_BARE = """SELECT market_nm, sclsf_cd, price
FROM (
    SELECT market_nm, sclsf_cd, price, MAX(scsbd_at)
    FROM trades
    GROUP BY market_nm, sclsf_cd)"""


_STEPS = (
    ("상관 서브쿼리", "줄마다 '내가 마지막인가'를 다시 묻는다. 같은 품목의 줄을 매번 훑는다.", None, _SUB),
    ("창 함수", "한 번만 읽고 묶음 안에서 순위를 매긴다. 대신 전체를 정렬한다.", None, _WIN),
    ("창 함수 + 덮는 인덱스", "인덱스가 이미 그 순서라 정렬이 사라지고, 필요한 칸이 다 들어 있어 표를 읽지 않는다.", _INDEX, _WIN),
    ("GROUP BY 한 번", "순위를 매기지 않고 묶음마다 가장 늦은 줄만 남긴다. MAX와 같은 줄의 값을 주는 것은 SQLite만의 약속이라 다른 DB로 옮기면 못 쓴다.",
     None, _BARE))


def _race(rows: list[tuple], limit_s: float) -> tuple[list[dict], list]:
    """메모리 DB에 담아 네 방법을 차례로 잰다. 제한에 걸려 멈춘 방법의 답은 None."""
    mem = sqlite3.connect(":memory:")
    try:
        mem.execute("CREATE TABLE trades (trd_date TEXT, market_nm TEXT, sclsf_cd TEXT, scsbd_at INTEGER, price REAL)")
        mem.executemany("INSERT INTO trades VALUES (?, ?, ?, ?, ?)", rows)
        mem.execute("CREATE INDEX trades_date_item ON trades (trd_date, sclsf_cd)")  # 운영 DB와 같은 인덱스에서 시작한다
        steps, answers = [], []
        for name, note, setup, sql in _STEPS:
            step: dict = {"name": name, "note": note, "setup": setup, "setup_ms": None, "sql": sql, "ms": None, "over": False}
            if setup:
                t = time.perf_counter()
                mem.execute(setup)
                step["setup_ms"] = round((time.perf_counter() - t) * 1000, 1)
            step["plan"] = _plan(mem, sql, {})
            times = []
            ans = None
            for _ in range(3):
                _guard(mem, limit_s)
                t = time.perf_counter()
                try:
                    ans = sorted(tuple(r) for r in mem.execute(sql))
                except sqlite3.OperationalError:
                    step["over"] = True
                finally:
                    mem.set_progress_handler(None, 0)
                times.append((time.perf_counter() - t) * 1000)
                if step["over"] or times[-1] > 3000:
                    break
            step["ms"] = round(median(times), 1)
            steps.append(step)
            answers.append(ans)
        return steps, answers
    finally:
        mem.close()


def tune(conn: sqlite3.Connection, day: str, limit_s: float = LIMIT_S) -> dict:
    """같은 답을 내는 네 가지 쓰기를 하루치 복사본에서 잰다. 느린 방법은 다 못 끝낼 수 있어, 답은 앞쪽 일부로 네 방법을 모두 견준다."""
    # 같은 시각 낙찰이 여럿이면 어느 줄이 마지막인지 정해지지 않는다. 답을 견줄 수 있게 시각마다 하나(가장 비싼 값)만 옮긴다
    rows = [tuple(r) for r in conn.execute(
        "SELECT trd_date, market_nm, lclsf_cd || mclsf_cd || sclsf_cd, scsbd_at, MAX(price) FROM trades "
        "WHERE trd_date = ? AND scsbd_at IS NOT NULL AND price > 0 AND market_nm IS NOT NULL AND sclsf_cd IS NOT NULL "
        "GROUP BY 1, 2, 3, 4 LIMIT ?", (day, TUNE_ROWS_MAX))]
    sample = rows[:SAMPLE_ROWS]
    _, small = _race(sample, limit_s)
    steps, full = _race(rows, limit_s)
    done = [a for a in full if a is not None]
    same = small[0] is not None and all(a == small[0] for a in small) and all(a == done[0] for a in done)
    return {"day": day, "question": TUNE_QUESTION, "rows": len(rows), "groups": len(done[0]) if done else 0,
            "same": same, "sample": len(sample), "steps": steps}


# ---- 하나씩 돌리기 --------------------------------------------------------------------
def _key(q: dict) -> str:
    return META + q["id"]


def _done(conn: sqlite3.Connection, key: str) -> dict | None:
    raw = get_meta(conn, key)
    return json.loads(raw) if raw else None


def step(conn: sqlite3.Connection, now: float) -> str:
    """오늘 아직 안 돌린 것 하나만 돌린다. 쿼리 글이 바뀌었으면 다시 돌린다."""
    day = last_day(conn, now)
    if day is None:
        return ""
    today = kst_day(now)
    early = kst_day(now - NOON_S) != today  # 어제 정산이 오전에도 들어오므로 낮 12시까지는 지난 결과를 둔다
    for q in queries():
        old = _done(conn, _key(q))
        if old and (old["version"], old["sql"]) == (VERSION, q["sql"]) and (old["ran"] == today or early):
            continue
        r = run_query(conn, q, day)
        set_meta(conn, _key(q), json.dumps(r | {"version": VERSION, "ran": today, "at": int(now), "sql": q["sql"]}, ensure_ascii=False))
        return f"SQL 분석 '{q['title']}' {r['ms']:,}ms" + (f" ({r['error']})" if r["error"] else "")
    old = _done(conn, META + TUNE)
    if old is None or old["version"] != TUNE_VERSION:  # 속도 실험은 한 번이면 된다
        r = tune(conn, day)
        if not r["rows"]:
            return ""
        set_meta(conn, META + TUNE, json.dumps(r | {"version": TUNE_VERSION, "ran": today, "at": int(now)}, ensure_ascii=False))
        return f"SQL 속도 실험 {r['rows']:,}행"
    return ""


def run(conn: sqlite3.Connection, now: float, budget_s: float = BUDGET_S) -> str:
    """budget_s가 지날 때까지 이어서 돌린다. 남은 것은 다음 차례에 한다."""
    end = time.monotonic() + budget_s
    said = []
    while time.monotonic() < end and (s := step(conn, now)):
        said.append(s)
    return " · ".join(said)


def snapshot(conn: sqlite3.Connection, now: int) -> dict:
    items = []
    for q in queries():
        old = _done(conn, _key(q))
        fresh = old if old and old["version"] == VERSION and old["sql"] == q["sql"] else None
        items.append({k: q[k] for k in ("id", "title", "question", "tech", "why", "sql")} | {"result": fresh and {
            k: fresh[k] for k in ("day", "at", "ms", "columns", "rows", "plan", "error")} | {"answer": _answer(q, fresh)}})
    tuning = _done(conn, META + TUNE)
    size = {r[0]: r[1] for r in conn.execute("SELECT src, SUM(src_rows) FROM rollup_state GROUP BY src")}
    return {"generated_at": now, "queries": items, "tuning": tuning if tuning and tuning["version"] == TUNE_VERSION else None,
            "size": {"trades": size.get("rt", 0), "settlements": size.get("settle", 0)}, "limit_s": LIMIT_S}
