"""SQLite 스키마와 저장. 시각은 UTC epoch 초(INTEGER), 거래 날짜는 API의 거래정산일자(YYYY-MM-DD)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from .api import ApiError
from .timeutil import kst_day, parse_kst

SCHEMA_VERSION = 2

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL);

-- 코드표: 도매시장·법인·품목·단위·크기·산지·포장·등급
CREATE TABLE IF NOT EXISTS codes (
    kind        TEXT NOT NULL,
    code        TEXT NOT NULL,
    name        TEXT,
    raw         TEXT NOT NULL,
    updated_at  INTEGER NOT NULL,
    PRIMARY KEY (kind, code)
);

-- 실시간 경매 낙찰 한 건. 같은 행이 두 번 오면 row_hash로 한 번만 남긴다.
CREATE TABLE IF NOT EXISTS trades (
    row_hash       TEXT PRIMARY KEY,
    trd_date       TEXT NOT NULL,   -- 거래정산일자
    scsbd_dt       TEXT,            -- 낙찰일시 원문
    scsbd_at       INTEGER,         -- 낙찰일시 (UTC epoch, 형식을 모르면 NULL)
    market_cd      TEXT, market_nm TEXT,
    corp_cd        TEXT, corp_nm   TEXT,
    lclsf_cd       TEXT, lclsf_nm  TEXT,
    mclsf_cd       TEXT, mclsf_nm  TEXT,
    sclsf_cd       TEXT, sclsf_nm  TEXT,
    corp_gds_cd    TEXT, item_nm   TEXT, variety_nm TEXT,
    origin_cd      TEXT, origin_nm TEXT,
    price          REAL,            -- 단량당 낙찰가(원)
    qty            REAL,            -- 수량
    unit_qty       REAL,            -- 단위물량
    unit_cd        TEXT, unit_nm   TEXT,
    pkg_cd         TEXT, pkg_nm    TEXT,
    auctn_seq      TEXT,            -- 경매고유번호
    spm_no         TEXT,            -- 원표번호
    trd_se         TEXT,            -- 매매방법
    first_seen_at  INTEGER NOT NULL,
    via            TEXT NOT NULL    -- initial | incremental | resync (resync = 증분 수집이 놓친 행)
);
CREATE INDEX IF NOT EXISTS trades_date_item ON trades (trd_date, sclsf_cd);
CREATE INDEX IF NOT EXISTS trades_seen ON trades (first_seen_at);

-- 정산정보: 정산이 끝난 품목·등급·크기·단위별 하루 가격
CREATE TABLE IF NOT EXISTS settlements (
    row_hash      TEXT PRIMARY KEY,
    trd_date      TEXT NOT NULL,
    market_cd     TEXT, market_nm TEXT,
    corp_cd       TEXT, corp_nm   TEXT,
    lclsf_cd      TEXT, lclsf_nm  TEXT,
    mclsf_cd      TEXT, mclsf_nm  TEXT,
    sclsf_cd      TEXT, sclsf_nm  TEXT,
    trd_se        TEXT,
    unit_qty      REAL, unit_cd TEXT, unit_nm TEXT,
    pkg_cd        TEXT, pkg_nm  TEXT,
    sz_cd         TEXT, sz_nm   TEXT,
    grd_cd        TEXT, grd_nm  TEXT,
    origin_cd     TEXT, origin_nm TEXT,
    unit_tot_qty  REAL,             -- 단위총물량
    totprc        REAL,             -- 총가격
    lwprc         REAL, hgprc REAL, avgprc REAL,
    fetched_at    INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS settle_date_item ON settlements (trd_date, sclsf_cd);

-- API 호출 기록 (인증키는 넣지 않는다)
CREATE TABLE IF NOT EXISTS calls (
    id        INTEGER PRIMARY KEY,
    at        INTEGER NOT NULL,
    kst_day   TEXT NOT NULL,
    api       TEXT NOT NULL,
    params    TEXT NOT NULL,
    ok        INTEGER NOT NULL,
    rows      INTEGER NOT NULL,
    total     INTEGER NOT NULL,
    ms        INTEGER NOT NULL,
    err_kind  TEXT,
    err_code  TEXT,
    err_msg   TEXT
);
CREATE INDEX IF NOT EXISTS calls_day ON calls (kst_day, api);

-- 실시간 경매 수집 상태 (날짜 × 범위: '*' = 전국, 아니면 도매시장 코드)
CREATE TABLE IF NOT EXISTS rt_state (
    trd_date            TEXT NOT NULL,
    scope               TEXT NOT NULL,
    seen_total          INTEGER NOT NULL DEFAULT 0,
    last_poll_at        INTEGER,
    last_new_at         INTEGER,
    last_resync_at      INTEGER,
    last_resync_missed  INTEGER NOT NULL DEFAULT 0,
    resync_count        INTEGER NOT NULL DEFAULT 0,
    missed_total        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (trd_date, scope)
);

-- 시세 집계: 날짜 × 출처(rt = 낙찰 원본, settle = 정산정보) × 품목·품종 × 기준 단위(kg 또는 개·단 등)
-- amount(원)와 base(기준 단위 물량)를 더해 두고, 원/kg = amount / base 로 읽는다. 원본이 지워져도 남는다.
CREATE TABLE IF NOT EXISTS daily_items (
    trd_date  TEXT NOT NULL,
    src       TEXT NOT NULL,
    lclsf_nm  TEXT NOT NULL,
    mclsf_nm  TEXT NOT NULL,
    sclsf_nm  TEXT NOT NULL,
    basis     TEXT NOT NULL,
    amount    REAL NOT NULL,
    base      REAL NOT NULL,
    n         INTEGER NOT NULL,
    PRIMARY KEY (trd_date, src, lclsf_nm, mclsf_nm, sclsf_nm, basis)
);

-- 집계한 때의 원본 행 수. 원본 행 수가 바뀐 날만 다시 모은다
CREATE TABLE IF NOT EXISTS rollup_state (
    trd_date  TEXT NOT NULL,
    src       TEXT NOT NULL,
    src_rows  INTEGER NOT NULL,
    at        INTEGER NOT NULL,
    PRIMARY KEY (trd_date, src)
);

-- 정산정보 수집 상태 (날짜 × 도매시장)
CREATE TABLE IF NOT EXISTS settle_state (
    trd_date    TEXT NOT NULL,
    market_cd   TEXT NOT NULL,
    total       INTEGER NOT NULL,
    fetched_at  INTEGER NOT NULL,
    PRIMARY KEY (trd_date, market_cd)
);
"""

TRADE_COLS = {  # API 필드 -> 열
    "trd_clcln_ymd": "trd_date",
    "scsbd_dt": "scsbd_dt",
    "whsl_mrkt_cd": "market_cd",
    "whsl_mrkt_nm": "market_nm",
    "corp_cd": "corp_cd",
    "corp_nm": "corp_nm",
    "gds_lclsf_cd": "lclsf_cd",
    "gds_lclsf_nm": "lclsf_nm",
    "gds_mclsf_cd": "mclsf_cd",
    "gds_mclsf_nm": "mclsf_nm",
    "gds_sclsf_cd": "sclsf_cd",
    "gds_sclsf_nm": "sclsf_nm",
    "corp_gds_cd": "corp_gds_cd",
    "corp_gds_item_nm": "item_nm",
    "corp_gds_vrty_nm": "variety_nm",
    "plor_cd": "origin_cd",
    "plor_nm": "origin_nm",
    "scsbd_prc": "price",
    "qty": "qty",
    "unit_qty": "unit_qty",
    "unit_cd": "unit_cd",
    "unit_nm": "unit_nm",
    "pkg_cd": "pkg_cd",
    "pkg_nm": "pkg_nm",
    "auctn_seq": "auctn_seq",
    "spm_no": "spm_no",
    "trd_se": "trd_se",
}
TRADE_NUM = {"price", "qty", "unit_qty"}

SETTLE_COLS = {
    "trd_clcln_ymd": "trd_date",
    "whsl_mrkt_cd": "market_cd",
    "whsl_mrkt_nm": "market_nm",
    "corp_cd": "corp_cd",
    "corp_nm": "corp_nm",
    "gds_lclsf_cd": "lclsf_cd",
    "gds_lclsf_nm": "lclsf_nm",
    "gds_mclsf_cd": "mclsf_cd",
    "gds_mclsf_nm": "mclsf_nm",
    "gds_sclsf_cd": "sclsf_cd",
    "gds_sclsf_nm": "sclsf_nm",
    "trd_se": "trd_se",
    "unit_qty": "unit_qty",
    "unit_cd": "unit_cd",
    "unit_nm": "unit_nm",
    "pkg_cd": "pkg_cd",
    "pkg_nm": "pkg_nm",
    "sz_cd": "sz_cd",
    "sz_nm": "sz_nm",
    "grd_cd": "grd_cd",
    "grd_nm": "grd_nm",
    "plor_cd": "origin_cd",
    "plor_nm": "origin_nm",
    "unit_tot_qty": "unit_tot_qty",
    "totprc": "totprc",
    "lwprc": "lwprc",
    "hgprc": "hgprc",
    "avgprc": "avgprc",
}
SETTLE_NUM = {"unit_qty", "unit_tot_qty", "totprc", "lwprc", "hgprc", "avgprc"}

# 코드표 종류별 (코드 필드, 이름 필드). goods는 대·중·소분류를 함께 주므로 따로 다룬다.
CODE_FIELDS = {
    "markets": ("whsl_mrkt_cd", "whsl_mrkt_nm"),
    "corps": ("corp_cd", "corp_nm"),
    "units": ("unit_cd", "unit_nm"),
    "sizes": ("sz_cd", "sz_nm"),
    "origins": ("plor_cd", "plor_nm"),
    "packagings": ("pkg_cd", "pkg_nm"),
    "grades": ("grd_cd", "grd_nm"),
}


def connect(path: str) -> sqlite3.Connection:
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO meta (k, v) VALUES ('schema_version', ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v",
        (str(SCHEMA_VERSION),),
    )
    conn.commit()
    return conn


def row_hash(item: dict) -> str:
    canon = json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha1(canon.encode("utf-8")).hexdigest()


def num(v: object) -> float | None:
    if v is None:
        return None
    s = str(v).strip().replace(",", "")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _text(v: object) -> str | None:
    s = str(v).strip() if v is not None else ""
    return s or None


def _values(item: dict, cols: dict[str, str], numeric: set[str]) -> dict[str, object]:
    out: dict[str, object] = {}
    for src, col in cols.items():
        v = item.get(src)
        out[col] = num(v) if col in numeric else _text(v)
    return out


def insert_trades(conn: sqlite3.Connection, items: list[dict], now: int, via: str) -> int:
    """새로 들어간 행 수."""
    if not items:
        return 0
    rows = []
    for it in items:
        v = _values(it, TRADE_COLS, TRADE_NUM)
        if not v["trd_date"]:
            continue
        v["row_hash"] = row_hash(it)
        v["scsbd_at"] = parse_kst(v["scsbd_dt"])  # type: ignore[arg-type]
        v["first_seen_at"] = now
        v["via"] = via
        rows.append(v)
    if not rows:
        return 0
    cols = list(rows[0])
    sql = f"INSERT OR IGNORE INTO trades ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})"
    before = conn.total_changes
    conn.executemany(sql, rows)
    conn.commit()
    return conn.total_changes - before


def insert_settlements(conn: sqlite3.Connection, items: list[dict], now: int) -> int:
    if not items:
        return 0
    rows = []
    for it in items:
        v = _values(it, SETTLE_COLS, SETTLE_NUM)
        if not v["trd_date"]:
            continue
        v["row_hash"] = row_hash(it)
        v["fetched_at"] = now
        rows.append(v)
    if not rows:
        return 0
    cols = list(rows[0])
    sql = f"INSERT OR IGNORE INTO settlements ({', '.join(cols)}) VALUES ({', '.join(':' + c for c in cols)})"
    before = conn.total_changes
    conn.executemany(sql, rows)
    conn.commit()
    return conn.total_changes - before


def upsert_codes(conn: sqlite3.Connection, kind: str, items: list[dict], now: int) -> int:
    rows = []
    for it in items:
        if kind == "goods":
            # 품목은 대·중·소분류 코드를 이어 붙여 하나의 코드로 둔다 (예: 06-12-98)
            parts = [_text(it.get(k)) for k in ("gds_lclsf_cd", "gds_mclsf_cd", "gds_sclsf_cd")]
            code = "-".join(p for p in parts if p)
            names = [_text(it.get(k)) for k in ("gds_lclsf_nm", "gds_mclsf_nm", "gds_sclsf_nm")]
            name = " > ".join(n for n in names if n)
        else:
            cf, nf = CODE_FIELDS[kind]
            code, name = _text(it.get(cf)) or "", _text(it.get(nf))
        if code:
            rows.append((kind, code, name, json.dumps(it, ensure_ascii=False, sort_keys=True), now))
    conn.executemany(
        "INSERT INTO codes (kind, code, name, raw, updated_at) VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT (kind, code) DO UPDATE SET name = excluded.name, raw = excluded.raw, updated_at = excluded.updated_at",
        rows,
    )
    conn.commit()
    return len(rows)


def record_call(
    conn: sqlite3.Connection, now: int, api: str, params: dict, err: ApiError | None, rows: int, total: int, ms: int
) -> None:
    conn.execute(
        "INSERT INTO calls (at, kst_day, api, params, ok, rows, total, ms, err_kind, err_code, err_msg) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            now,
            kst_day(now),
            api,
            json.dumps(params, ensure_ascii=False, sort_keys=True),
            0 if err else 1,
            rows,
            total,
            ms,
            err.kind if err else None,
            err.code if err else None,
            err.message[:300] if err else None,
        ),
    )
    conn.commit()


def calls_today(conn: sqlite3.Connection, api: str, now: int) -> int:
    return conn.execute("SELECT COUNT(*) FROM calls WHERE kst_day = ? AND api = ?", (kst_day(now), api)).fetchone()[0]


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v", (key, value))
    conn.commit()
