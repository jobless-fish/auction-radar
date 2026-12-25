"""SQLite 스키마와 저장. 시각은 UTC epoch 초(INTEGER), 거래 날짜는 API의 거래정산일자(YYYY-MM-DD)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path

from .api import ApiError
from .timeutil import kst_day, parse_kst

SCHEMA_VERSION = 9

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

-- 예측: 기준일(끝난 가장 최근 거래일)마다 품목 × 모델 하나. 낸 뒤에는 예측 값을 고치지 않는다.
-- 정답(그 품목의 다음 거래일 값)이 들어오면 actual을 채우고, 정산 값이거나 며칠 지나면 final=1(확정).
CREATE TABLE IF NOT EXISTS forecasts (
    base_date    TEXT NOT NULL,
    item_key     TEXT NOT NULL,
    model        TEXT NOT NULL,     -- naive | mean7 | ridge
    label        TEXT NOT NULL,
    basis        TEXT NOT NULL,     -- 기준 단위(kg 등). 채점도 같은 단위로 한다
    version      TEXT,
    champion     INTEGER NOT NULL DEFAULT 0,  -- 낼 때 챔피언이던 모델이면 1
    base_price   REAL NOT NULL,
    pred         REAL NOT NULL,
    lo           REAL,              -- 80% 구간
    hi           REAL,
    made_at      INTEGER NOT NULL,
    target_date  TEXT,
    actual       REAL,
    actual_src   TEXT,              -- rt | settle
    scored_at    INTEGER,
    final        INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (base_date, item_key, model)
);
CREATE INDEX IF NOT EXISTS forecasts_open ON forecasts (final, base_date);
CREATE INDEX IF NOT EXISTS forecasts_target ON forecasts (target_date);

-- 모델 버전: 기준일마다 다시 학습(학습 모델)·다시 보정(80% 구간)한 기록과 관문 결과
CREATE TABLE IF NOT EXISTS models (
    model         TEXT NOT NULL,
    version       TEXT NOT NULL,
    trained_at    INTEGER NOT NULL,
    train_until   TEXT NOT NULL,
    n_rows        INTEGER NOT NULL,
    params        TEXT NOT NULL,     -- JSON (계수·표준화·구간 보정)
    holdout_mape  REAL,
    naive_mape    REAL,              -- 같은 검증 구간에서 '어제 값 그대로'의 오차
    prev_mape     REAL,              -- 같은 검증 구간에서 지난 버전의 오차
    status        TEXT NOT NULL,     -- active | retired | rejected
    note          TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (model, version)
);

-- 챔피언 교체·재학습·관문 탈락·기준일 놓침 기록
CREATE TABLE IF NOT EXISTS model_events (
    id      INTEGER PRIMARY KEY,
    at      INTEGER NOT NULL,
    kind    TEXT NOT NULL,           -- start | promote | retrain | reject | skip
    model   TEXT,
    detail  TEXT NOT NULL
);

-- 경보: 같은 종류가 이어지는 동안 한 행(last_at만 늘린다), 풀리면 resolved_at
CREATE TABLE IF NOT EXISTS alarms (
    id           INTEGER PRIMARY KEY,
    kind         TEXT NOT NULL,
    message      TEXT NOT NULL,
    value        REAL,
    first_at     INTEGER NOT NULL,
    last_at      INTEGER NOT NULL,
    resolved_at  INTEGER
);

-- ---- 5단계: 가상 식당 체인 (매장·메뉴·판매·재고·발주는 모두 지어낸 데이터, 가격만 실제 경매가) ----
-- 가상 POS 판매: 그날 매장·메뉴별 판매 그릇 수
CREATE TABLE IF NOT EXISTS chain_sales (
    day       TEXT NOT NULL,
    store     TEXT NOT NULL,
    menu      TEXT NOT NULL,
    servings  INTEGER NOT NULL,
    PRIMARY KEY (day, store, menu)
);

-- 재고 묶음(받은 날·마지막으로 쓸 수 있는 날별). 먼저 받은 것부터 쓰고, 기한이 지나면 버린다
CREATE TABLE IF NOT EXISTS stock_lots (
    id          INTEGER PRIMARY KEY,
    store       TEXT NOT NULL,
    item        TEXT NOT NULL,
    received    TEXT NOT NULL,
    expires     TEXT NOT NULL,
    qty         REAL NOT NULL,     -- kg
    unit_price  REAL,              -- 원/kg (매입가, 모르면 NULL)
    order_id    INTEGER
);
CREATE INDEX IF NOT EXISTS stock_lots_item ON stock_lots (store, item, expires);

-- 하루 재고 장부(매장·품목별): 시작·입고·사용·모자람·폐기·마감 (kg)
CREATE TABLE IF NOT EXISTS stock_days (
    day       TEXT NOT NULL,
    store     TEXT NOT NULL,
    item      TEXT NOT NULL,
    open      REAL NOT NULL,
    received  REAL NOT NULL,
    used      REAL NOT NULL,
    short     REAL NOT NULL,
    waste     REAL NOT NULL,
    waste_won REAL,
    close     REAL NOT NULL,
    PRIMARY KEY (day, store, item)
);

-- 발주 제안: 매장·주문일마다 하나. 사람이 승인해야만 주문이 된다
CREATE TABLE IF NOT EXISTS proposals (
    id           INTEGER PRIMARY KEY,
    store        TEXT NOT NULL,
    order_day    TEXT NOT NULL,
    deliver_day  TEXT NOT NULL,
    created_at   INTEGER NOT NULL,
    deadline_at  INTEGER NOT NULL,
    status       TEXT NOT NULL,     -- pending | approved | edited | rejected | expired
    revision     INTEGER NOT NULL DEFAULT 1,
    price_base   TEXT,              -- 값을 가져온 기준일(경매)
    champion     TEXT,              -- 가격 신호를 낸 모델
    decided_at   INTEGER,
    decided_by   TEXT,
    note         TEXT,
    total        REAL,              -- 제안(또는 승인된) 금액, 원
    fallback     TEXT,              -- 반려·만료 뒤 가상 점포가 한 일 (legacy)
    UNIQUE (store, order_day)
);
CREATE INDEX IF NOT EXISTS proposals_status ON proposals (status, deadline_at);

CREATE TABLE IF NOT EXISTS proposal_lines (
    proposal_id  INTEGER NOT NULL,
    item         TEXT NOT NULL,
    on_hand      REAL NOT NULL,     -- 지금 재고
    projected    REAL NOT NULL,     -- 받는 날 아침에 남아 있을 것(예상)
    need         REAL NOT NULL,     -- 받는 날 쓸 것(예상)
    safety       REAL NOT NULL,
    extra        REAL NOT NULL,     -- 가격 신호로 앞당겨 사는 몫
    suggested    REAL NOT NULL,
    final        REAL,              -- 승인된 양(수정하면 그 값)
    pack         REAL NOT NULL,
    unit_price   REAL,              -- 원/kg (매입가)
    signal       TEXT NOT NULL,     -- up | down | flat | none | stale
    reason       TEXT NOT NULL,
    PRIMARY KEY (proposal_id, item)
);

-- 실제로 낸 주문(가상): 승인된 제안, 또는 반려·만료 뒤 가상 점포의 예전 방식
CREATE TABLE IF NOT EXISTS orders (
    id           INTEGER PRIMARY KEY,
    store        TEXT NOT NULL,
    order_day    TEXT NOT NULL,
    deliver_day  TEXT NOT NULL,
    source       TEXT NOT NULL,     -- proposal | legacy | opening
    proposal_id  INTEGER,
    placed_at    INTEGER NOT NULL,
    total        REAL,
    received     INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS orders_deliver ON orders (received, deliver_day);

CREATE TABLE IF NOT EXISTS order_lines (
    order_id    INTEGER NOT NULL,
    item        TEXT NOT NULL,
    qty         REAL NOT NULL,
    unit_price  REAL,
    PRIMARY KEY (order_id, item)
);

-- 감사 로그: 덧붙이기만 한다(고치기·지우기는 트리거가 막는다). 행마다 앞 행의 해시를 이어 받아 끊기면 드러난다
CREATE TABLE IF NOT EXISTS audit_log (
    id      INTEGER PRIMARY KEY,
    at      INTEGER NOT NULL,
    actor   TEXT NOT NULL,
    action  TEXT NOT NULL,
    target  TEXT,
    detail  TEXT NOT NULL,
    prev    TEXT NOT NULL,
    hash    TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log는 덧붙이기만 합니다'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log는 덧붙이기만 합니다'); END;

-- Claude 해설: 보낸 근거, 받은 답, 코드가 다시 본 검증 결과, 토큰 수·추정 비용. 보낸 것마다 한 줄
CREATE TABLE IF NOT EXISTS explanations (
    id          INTEGER PRIMARY KEY,
    at          INTEGER NOT NULL,
    day         TEXT NOT NULL,      -- 한국 날짜(하루 상한을 센다)
    trigger     TEXT NOT NULL,      -- auto | force
    status      TEXT NOT NULL,      -- ok | refused | invalid | error
    model       TEXT NOT NULL,      -- 요청한 모델
    served      TEXT,               -- 실제로 답한 모델(대체 모델이면 다르다)
    fallback    INTEGER NOT NULL DEFAULT 0,
    endpoint    TEXT,               -- 보낸 곳(api.anthropic.com이 아니면 가짜 서버 = 가상 응답)
    sim         INTEGER NOT NULL DEFAULT 0,
    facts_hash  TEXT NOT NULL,
    facts       TEXT NOT NULL,      -- 보낸 근거(JSON)
    pending     TEXT NOT NULL,      -- 검증에 쓴 승인 대기 제안(JSON)
    output      TEXT,               -- 받은 답 그대로(JSON)
    checked     TEXT,               -- 검증을 거친 결과(JSON)
    usage       TEXT,
    cost_usd    REAL,
    ms          INTEGER,
    error       TEXT,
    request_id  TEXT
);
CREATE INDEX IF NOT EXISTS explanations_day ON explanations (day, status);

-- 소·돼지 실시간 경매: 낙찰 한 마리 (축산물품질평가원). price = 지육 원/kg, 0이면 유찰
CREATE TABLE IF NOT EXISTS meat_trades (
    id             TEXT PRIMARY KEY,   -- 축종|경매일|도매시장|도축일|도축번호
    kind           TEXT NOT NULL,      -- cattle | pig
    trd_date       TEXT NOT NULL,
    at             INTEGER,
    market         TEXT NOT NULL, breed TEXT NOT NULL, grade TEXT NOT NULL, sex TEXT NOT NULL,
    skin           TEXT NOT NULL,      -- 돼지: Y 탕박, N 박피
    weight         REAL NOT NULL,
    price          REAL NOT NULL,
    first_seen_at  INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS meat_trades_day ON meat_trades (trd_date, kind);
CREATE TABLE IF NOT EXISTS meat_daily (
    trd_date  TEXT NOT NULL, kind TEXT NOT NULL, item TEXT NOT NULL,
    amount    REAL NOT NULL, base REAL NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (trd_date, item)
);
CREATE TABLE IF NOT EXISTS meat_state (
    trd_date      TEXT NOT NULL, kind TEXT NOT NULL, rows INTEGER NOT NULL,
    last_poll_at  INTEGER NOT NULL, last_full_at INTEGER,
    closed        INTEGER NOT NULL DEFAULT 0,  -- 끝난 날을 끝까지 받았으면 1
    PRIMARY KEY (trd_date, kind)
);

-- 평가원이 낸 하루 평균(시장별 평균을 마릿수로 가중). 낙찰을 다 받지 못한 지난날에 쓴다
CREATE TABLE IF NOT EXISTS meat_official (
    trd_date  TEXT NOT NULL, item TEXT NOT NULL, price REAL NOT NULL, n INTEGER NOT NULL,
    PRIMARY KEY (trd_date, item)
);

-- 경매가 아닌 고기 값: 닭·오리·계란(하루), 양고기 수입 단가(달, 그 달 1일로 적는다)
CREATE TABLE IF NOT EXISTS quotes (
    day    TEXT NOT NULL, src TEXT NOT NULL,   -- src: 받은 기능 이름, 수입 단가는 trade
    type   TEXT NOT NULL,                      -- 생체·도체·산지… / 나라 코드
    field  TEXT NOT NULL,                      -- 규격·거래처 칸 이름 / HS 6자리
    price  REAL NOT NULL, qty REAL,            -- 원/kg·원/30개 / 달러/kg과 무게(kg)
    PRIMARY KEY (src, type, field, day)
);

-- 산지 위판장의 활어: 어종·조합마다 하루 합계. landing_days는 그날을 언제 끝까지 받았는지
CREATE TABLE IF NOT EXISTS landings (
    day TEXT NOT NULL, fish TEXT NOT NULL, place TEXT NOT NULL,
    amount REAL NOT NULL, weight REAL NOT NULL, n INTEGER NOT NULL,   -- 원, kg, 건
    PRIMARY KEY (day, fish, place)
);
CREATE TABLE IF NOT EXISTS landing_days (day TEXT PRIMARY KEY, rows INTEGER NOT NULL, fetched_at INTEGER NOT NULL);

-- 도·소매 조사가격(하루 한 번) 가운데 수산물·축산물. 값은 조사 단위(unit_sz × unit) 그대로
CREATE TABLE IF NOT EXISTS survey_prices (
    exmn_date  TEXT NOT NULL, ctgry_cd TEXT NOT NULL,
    se_cd      TEXT NOT NULL, se_nm TEXT NOT NULL,
    item_cd    TEXT NOT NULL, item_nm TEXT NOT NULL,
    vrty_cd    TEXT NOT NULL, vrty_nm TEXT NOT NULL,
    grd_cd     TEXT NOT NULL, grd_nm TEXT NOT NULL,
    unit       TEXT NOT NULL, unit_sz REAL,
    price      REAL NOT NULL,
    dd1        REAL, ww1 REAL, mm1 REAL, yy1 REAL,  -- 1일·1주일·1개월·1년 전 값
    fetched_at INTEGER NOT NULL,
    PRIMARY KEY (exmn_date, se_cd, item_cd, vrty_cd, grd_cd)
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


def replace_settlements(conn: sqlite3.Connection, day: str, market: str, items: list[dict], now: int) -> int:
    """그날 그 시장의 정산을 새로 받은 전체로 맞춘다. 정산 한 행은 묶음 합계라, 늦게 채워지면 값이 바뀐 새 행이 온다.
    그때 옛 행을 남기면 물량이 겹쳐 세어진다. 새로 들어간 행 수를 돌려준다. 빈 응답이면 있던 행을 그대로 둔다."""
    if not items:
        return 0
    keep = {row_hash(it) for it in items}
    old = {r[0] for r in conn.execute("SELECT row_hash FROM settlements WHERE trd_date = ? AND market_cd = ?", (day, market))}
    gone = old - keep
    if gone:
        conn.executemany("DELETE FROM settlements WHERE row_hash = ?", [(x,) for x in gone])
        conn.execute("DELETE FROM rollup_state WHERE trd_date = ? AND src = 'settle'", (day,))  # 행 수가 같아도 다시 모으게
    return insert_settlements(conn, items, now)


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


def used_today(conn: sqlite3.Connection, group: str, now: int) -> int:
    """작업 묶음이 오늘 쓴 호출. 소·돼지는 여러 기능을 합쳐 한 몫으로 센다."""
    if group == "meat":
        return conn.execute("SELECT COUNT(*) FROM calls WHERE kst_day = ? AND api LIKE 'meat.%'", (kst_day(now),)).fetchone()[0]
    if group in ("quote", "landing"):
        return conn.execute("SELECT COUNT(*) FROM calls WHERE kst_day = ? AND api LIKE ?", (kst_day(now), f"{group}.%")).fetchone()[0]
    return calls_today(conn, {"survey": "recent"}.get(group, group), now)


def get_meta(conn: sqlite3.Connection, key: str) -> str | None:
    row = conn.execute("SELECT v FROM meta WHERE k = ?", (key,)).fetchone()
    return row[0] if row else None


def set_meta(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute("INSERT INTO meta (k, v) VALUES (?, ?) ON CONFLICT (k) DO UPDATE SET v = excluded.v", (key, value))
    conn.commit()
