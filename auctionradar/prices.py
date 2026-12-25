"""시세: 낙찰 원본·정산정보를 품목별 하루 가격(원/kg 등)으로 모으고, 오늘 흐름·평소 대비·급등을 계산한다.

가격을 세는 방법
- 낙찰 한 건: 낙찰가는 포장 하나(단량) 값, 수량은 포장 개수, 단위물량·단위는 포장 하나의 양으로 본다.
  원/kg = 낙찰가 ÷ (포장 하나의 kg). 하루 값은 물량으로 가중한 평균 Σ(낙찰가×수량) ÷ Σ(kg×수량).
- 정산정보 한 행: 평균가는 포장 하나 값, 총가격 ÷ 평균가 = 포장 개수로 보고 같은 식으로 가중 평균을 낸다.
- kg으로 바꿀 수 없는 단위(개·단·속 등)는 그 단위 그대로(원/개) 따로 모은다. 품목마다 가장 많이 쓰인 단위 하나로만 비교한다.
- 이상값: 같은 날·같은 품목·같은 단위에서 단가 중앙값의 5배를 넘거나 1/5에 못 미치는 행은 뺀다(입력 실수 등). 뺀 수는 센다.
- 지난 날은 정산정보를 먼저 쓰고(확정 값), 없으면 낙찰 원본 집계를 쓴다. 오늘은 낙찰 원본으로 계산한 잠정 값이다.
- 정산은 며칠에 걸쳐 채워지고 낙찰 수집도 끊길 수 있다. 출처마다 그날 행 수를 평소(같은 요일 무리의 75% 지점)와 견줘
  70%가 안 되면 '덜 모인 날'이다. 정산이 덜 모였고 낙찰 원본이 다 모였으면 낙찰 원본을 쓴다. 둘 다 덜 모였으면 더 모인 쪽을 쓰되
  표시를 남기고, 예측의 기준일·정답으로는 쓰지 않는다. 30%도 안 모인 출처는 값을 내지 않는다.
- 낙찰가가 포장 하나 값이라는 가정 등은 실데이터가 들어오면 "같은 날 정산과 낙찰 집계 대조"(check)로 확인한다.

지난 날 집계(daily_items)는 수집기의 '시세 집계' 작업이 원본 행 수가 바뀐 날만 다시 만든다.
화면 데이터(snapshot)는 1분마다 오늘 원본과 지난 날 집계만 읽는다.
"""

from __future__ import annotations

import math
import re
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from statistics import median

from .db import get_meta, set_meta
from .timeutil import KST, kst_day, shift_day

# 따로 묶는 품목: 품종까지 봐야 갈리는 것(대파·애호박·청양고추 등)과 가상 식당의 메뉴에 드는 것. 화면 목록은 이것과 상관없이 모두 보인다. (보일 이름, 품목(중분류) 이름들, 품종(소분류)에 들어 있어야 할 말들)
# 품종 조건이 없으면 그 품목 전체.
WATCH: tuple[tuple[str, tuple[str, ...], tuple[str, ...]], ...] = (
    ("배추", ("배추",), ()),
    ("무", ("무",), ()),
    ("양파", ("양파",), ()),
    ("대파", ("파",), ("대파",)),
    ("마늘", ("마늘",), ()),
    ("감자", ("감자",), ()),
    ("당근", ("당근",), ()),
    ("애호박", ("호박",), ("애호박",)),
    ("오이", ("오이",), ()),
    ("양배추", ("양배추",), ()),
    ("청양고추", ("풋고추", "고추"), ("청양",)),
    ("상추", ("상추",), ()),
    ("깻잎", ("깻잎",), ()),
    ("시금치", ("시금치",), ()),
    ("새송이", ("새송이버섯", "새송이"), ()),
)

# 경매 자료의 대분류 이름 → (분야, 쉬운 이름, 보기)
MIDS = {
    "엽경채류": ("veg", "잎채소", "배추·상추"),
    "근채류": ("veg", "뿌리채소", "무·당근"),
    "조미채소류": ("veg", "양념채소", "고추·마늘·파"),
    "과채류": ("veg", "열매채소", "오이·호박"),
    "양채류": ("veg", "서양채소", "브로콜리·파프리카"),
    "버섯류": ("veg", "버섯", "새송이·표고"),
    "서류": ("veg", "감자·고구마", "감자·고구마"),
    "과실류": ("fruit", "나무 과일", "사과·감귤"),
    "과일과채류": ("fruit", "열매 과일", "딸기·토마토"),
}
# 동향 그래프에는 넣지 않고 시세 목록에서만 자리를 정해 주는 대분류. 여기에도 없으면 '그 밖'에 대분류 이름 그대로 둔다
LIST_ONLY = {"산채류": ("veg", "산나물"), "수실류": ("fruit", "밤·견과"),
             "두류": ("etc", "곡물·콩"), "잡곡류": ("etc", "곡물·콩"), "맥류": ("etc", "곡물·콩"), "미곡류": ("etc", "곡물·콩"),
             "특용작물류": ("etc", "깨·땅콩"), "약용작물류": ("etc", "약초·인삼"), "인삼류": ("etc", "약초·인삼"), "농림가공": ("etc", "가공식품")}
# 수산물 대분류는 '신선 해면어류'처럼 상태와 갈래가 붙어 온다. 앞에서부터 처음 맞는 갈래를 쓴다
SEA = (("내수면", "민물고기"), ("해면어류", "생선"), ("해면패류", "조개·전복"), ("해면연체류", "오징어·낙지"), ("해면갑각류", "게·새우"),
       ("해조류", "해조류"), ("해면", "멍게·해삼"), ("건제품", "김·미역·건어물"), ("수산가공", "어묵·젓갈"))
# 살아 있는 채로 거래돼 회로 많이 쓰는 품목. 시세 목록에서 '횟감'으로 따로 모은다.
# 중분류 이름은 믿을 수 없어(방어 낙찰이 '전갱이' 아래에, 부시리가 '방어' 아래에 온다) 소분류 이름으로 나눈다
RAW_FISH = frozenset("넙치 볼락 돔 농어 숭어 방어 민어 전갱이 바리 가자미 쥐치 연어 고등어 노래미 전어 병어 오징어 갑오징어 낙지 문어 전복 해삼 개불 우렁쉥이".split())
SEA_STATE = re.compile(r"(신선|냉동|활) |(건제품)$")

ROLLUP_VERSION = "3"  # 원본 행을 읽는 방법을 바꾸면 올린다. 지난 날을 다시 모은다
REDO_MAX = 40  # 한 번에 다시 모을 (날, 출처) 수
ROLLUP_DAYS = 100  # 집계를 다시 볼 기간(달력 일). 정산 채우기(90일)와 예측 학습 기간을 덮는다
SNAPSHOT_DAYS = 60  # 시세 화면이 읽는 지난 날(달력 일). 차트 28거래일 + 평소 7거래일을 넉넉히 덮는다
SERIES_DAYS = 28  # 추이 차트(거래일)
USUAL_DAYS = 7  # 평소 = 직전 7거래일 하루 값의 중앙값
MIN_USUAL_DAYS = 3  # 이보다 적으면 평소를 내지 않는다
MIN_TODAY_TRADES = 5  # 오늘 낙찰이 이보다 적으면 "데이터 부족"
MOVE = 0.05  # ±5% 넘으면 상승·하락
SPIKE = 0.20  # ±20% 넘고
VOL_MOVE = 0.20  # 물량은 날마다 크게 흔들려 ±20%를 넘어야 많음·적음으로 본다
DAY_DONE_HOUR = 12  # 거래일 물량은 그날 이 시각이 지나야 다 모였다고 본다
SPIKE_Z = 2.0  # 평소 흔들림(σ)의 2배를 넘으면 급등·급락 (σ를 모르면 %만 본다)
MIN_SIGMA_DIFFS = 5  # σ를 낼 최소 날짜 간 변화 수
OUTLIER = 5.0
REF_ROWS = 20  # 하루 거래가 이보다 적은 품목은 앞뒤 날들의 값과 견줘 튀는 줄을 가린다
REF_DAYS = 45
REF_MIN = 5
PER_HEAD = "마리"  # 포장 이름이 '미(마리)'이고 무게가 1kg이면 한 마리 값이다
WET_SEAWEED = ("미역", "파래", "다시마")
DRY_MIN = 5000.0  # 원/kg. 마른미역은 1만 원이 넘는데, '건제품'으로 적힌 줄에 생미역 값(1천~4천 원)이 섞여 온다
FLOW_BUCKET_S = 900  # 오늘 흐름: 15분 단위
TOP_MARKETS = 8
TOP_ORIGINS = 10  # 물량이 많은 산지 수. 나머지는 한 줄로 합친다
FULL_SHARE = 0.70  # 그날 행 수가 평소의 이만큼은 돼야 '다 모인 날'
USABLE_SHARE = 0.30  # 이만큼도 안 모인 출처는 값을 내지 않는다
COVER_MIN_ROWS = 1000  # 평소 행 수가 이보다 적으면 모인 정도를 따지지 않는다
COVER_SIDE_DAYS = 30  # 평소 행 수는 읽는 기간의 앞뒤 이만큼까지 보고 잰다
WEEKEND_SHARE = 0.5  # 토·일 자료가 3일이 안 될 때 평일의 이만큼을 평소로 본다
NEXT_DAY_SHARE = 0.10  # 가장 새 거래일 낙찰이 그 전날의 10%도 안 되면(막 시작) 그 전날을 보여 준다


# ---- 단위와 단가 -----------------------------------------------------------
def basis_of(unit_nm: str | None) -> tuple[str, float] | None:
    """단위 이름 -> (기준 단위, 배수). kg·g·톤은 kg으로, 나머지는 그 이름 그대로."""
    raw = (unit_nm or "").strip()
    u = raw.lower().replace(" ", "")
    if u in ("kg", "킬로그램", "키로", "키로그램"):
        return ("kg", 1.0)
    if u in ("g", "그램"):
        return ("kg", 0.001)
    if u in ("t", "톤", "ton"):
        return ("kg", 1000.0)
    if not u:
        return None
    return (raw, 1.0)


@dataclass
class Point:
    l: str
    m: str
    s: str
    basis: str
    unit: float  # 원 / 기준 단위
    amount: float  # 원
    base: float  # 기준 단위 물량
    market: str = ""
    at: int | None = None
    origin: str = ""


def _pack(unit_nm: str | None, unit_qty: float | None) -> tuple[str, float] | None:
    b = basis_of(unit_nm)
    if b is None or not unit_qty or unit_qty <= 0:
        return None
    return b[0], unit_qty * b[1]


PROVINCES = {"서울": "서울", "부산": "부산", "대구": "대구", "인천": "인천", "광주": "광주", "대전": "대전", "울산": "울산", "세종": "세종",
             "경기": "경기", "강원": "강원", "충청북": "충북", "충북": "충북", "충청남": "충남", "충남": "충남", "전라북": "전북", "전북": "전북",
             "전라남": "전남", "전남": "전남", "경상북": "경북", "경북": "경북", "경상남": "경남", "경남": "경남", "제주": "제주"}
PROVINCE = re.compile(rf"({'|'.join(PROVINCES)})(특별자치도|특별자치시|특별시|광역시|도|시)?")
NO_ORIGIN = "산지 모름"
JEONNAM_GWANGJU = "전남광주통합특별시"
OLD_JEJU = {"남제주": "서귀포", "북제주": "제주시", "제주": "제주시"}  # 2006년에 합쳐진 군 이름이 아직 들어온다


@lru_cache(maxsize=8192)
def origin_of(raw: str | None) -> str:
    """산지 이름 → '전남 해남'처럼 시·도와 시·군·구까지만. 시·도로 시작하지 않는 이름(수입국 등)은 그대로 둔다."""
    parts = (raw or "").replace(",", " ").split()
    if not parts or not any(ch.isalnum() for ch in "".join(parts)):  # 빈 값과 '-'
        return NO_ORIGIN
    if parts[0] == JEONNAM_GWANGJU:  # 구는 옛 광주, 시·군은 옛 전남. 예전 이름으로 들어온 줄과 한 곳으로 센다
        parts = parts[1:]
        if not parts:
            return "전남·광주"
        if parts[0] not in ("광주", "전남"):
            parts.insert(0, "광주" if parts[0].endswith("구") else "전남")
    m = PROVINCE.fullmatch(parts[0])
    if not m:
        return " ".join(parts)
    town = parts[1] if len(parts) > 1 else ""
    if len(town) > 2 and town[-1] in "시군":  # '해남군'과 '해남'을 한 곳으로 센다
        town = town[:-1]
    prov = PROVINCES[m[1]]
    if prov == "제주":
        town = OLD_JEJU.get(town, town)
    return prov if town in ("", prov) else f"{prov} {town}"  # '대구 대구' → '대구'


def by_origin(pts: list[Point], total: float) -> list[dict]:
    """오늘 낙찰을 산지별로: 물량이 많은 순. 남는 산지는 '그 밖 N곳'으로, 이름이 없는 것은 맨 뒤에 둔다."""
    acc: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0])
    for p in pts:
        c = acc[p.origin or NO_ORIGIN]
        c[0] += p.amount
        c[1] += p.base
        c[2] += 1
    none = acc.pop(NO_ORIGIN, None)
    rows = sorted(acc.items(), key=lambda kv: (-kv[1][1], kv[0]))
    rest = rows[TOP_ORIGINS:]
    rows = rows[:TOP_ORIGINS]
    if len(rest) == 1:
        rows += rest
    elif rest:
        rows.append((f"그 밖 {len(rest)}곳", [sum(c[i] for _, c in rest) for i in range(3)]))
    if none:
        rows.append((NO_ORIGIN, none))
    return [{"name": name, "p": _r(_wavg(a, b)), "n": n, "share": round(b / total, 4) if total else None} for name, (a, b, n) in rows]


def pack_of(r: sqlite3.Row) -> tuple[str, float] | None:
    """(기준 단위, 포장 하나의 양). 마리로 판 줄은 무게 칸에 1kg이라고만 적혀 와 '마리'로 따로 센다."""
    pk = _pack(r["unit_nm"], r["unit_qty"])
    return (PER_HEAD, 1.0) if pk == ("kg", 1.0) and PER_HEAD in (r["pkg_nm"] or "") else pk


def group_of(l: str, m: str, basis: str, unit: float) -> str:
    """대분류. 값이 생것과 같은 '건제품' 해조류는 생것으로 본다."""
    return "신선 해조류" if l == "건제품" and m in WET_SEAWEED and basis == "kg" and unit < DRY_MIN else l


def trade_point(r: sqlite3.Row) -> Point | None:
    price = r["price"]
    if not price or price <= 0:
        return None
    pk = pack_of(r)
    if pk is None:
        return None
    basis, per = pk
    q = r["qty"] if r["qty"] and r["qty"] > 0 else 1.0
    m = r["mclsf_nm"] or ""
    return Point(group_of(r["lclsf_nm"] or "", m, basis, price / per), m, r["sclsf_nm"] or "", basis, price / per, price * q, per * q,
                 r["market_nm"] or "", r["scsbd_at"], origin_of(r["origin_nm"]))


def settle_point(r: sqlite3.Row) -> Point | None:
    avg = r["avgprc"]
    if not avg or avg <= 0:
        return None
    pk = pack_of(r)
    if pk is None:
        return None
    basis, per = pk
    tot, qty = r["totprc"], r["unit_tot_qty"]
    if tot and tot > 0 and qty and qty > 0:  # 총물량이 함께 온다. 포장 무게는 잘못 적힌 줄이 섞여 있어(부추·만감 등) 이쪽을 믿는다
        unit, amount, base = tot / qty, tot, qty  # 단위가 g인 줄도 총물량은 kg으로 온다
    else:
        pkgs = tot / avg if tot and tot > 0 else 1.0
        unit, amount, base = avg / per, avg * pkgs, per * pkgs
    m = r["mclsf_nm"] or ""
    return Point(group_of(r["lclsf_nm"] or "", m, basis, unit), m, r["sclsf_nm"] or "", basis, unit, amount, base)


def reference(conn: sqlite3.Connection, day: str) -> dict[tuple, float]:
    """(대분류·품목·품종·단위) → 그날 앞뒤 REF_DAYS일의 하루 값 중앙값. 거래가 적은 날의 튀는 줄을 가리는 데 쓴다."""
    acc: dict[tuple, list[float]] = defaultdict(list)
    for l, m, s, b, v in conn.execute("SELECT lclsf_nm, mclsf_nm, sclsf_nm, basis, amount / base FROM daily_items WHERE trd_date BETWEEN ? AND ? AND trd_date <> ? AND base > 0",
                                      (shift_day(day, -REF_DAYS), shift_day(day, REF_DAYS), day)):
        acc[(l, m, s, b)].append(v)
    return {k: median(v) for k, v in acc.items() if len(v) >= REF_MIN}


def drop_outliers(points: list[Point], ref: dict[tuple, float] | None = None) -> tuple[list[Point], int]:
    """같은 (품목·품종·단위)에서 단가 중앙값의 5배 초과·1/5 미만을 뺀다.

    거래가 적으면(REF_ROWS행 미만) 그날 중앙값도 믿기 어려워, 앞뒤 날들의 값(ref)이 있으면 그것과 견준다.
    견줄 값이 없고 5행 미만이면 그대로 둔다.
    """
    groups: dict[tuple, list[Point]] = defaultdict(list)
    for p in points:
        groups[(p.l, p.m, p.s, p.basis)].append(p)
    kept: list[Point] = []
    dropped = 0
    for k, g in groups.items():
        med = (ref or {}).get(k) if len(g) < REF_ROWS else None
        if med is None:
            if len(g) < 5:
                kept.extend(g)
                continue
            med = median(p.unit for p in g)
        for p in g:
            if med / OUTLIER <= p.unit <= med * OUTLIER:
                kept.append(p)
            else:
                dropped += 1
    return kept, dropped


# ---- 지난 날 집계 -----------------------------------------------------------
TRADE_SQL = ("SELECT lclsf_nm, mclsf_nm, sclsf_nm, market_nm, origin_nm, scsbd_at, price, qty, unit_qty, unit_nm, pkg_nm "
             "FROM trades WHERE trd_date = ?")
SETTLE_SQL = "SELECT lclsf_nm, mclsf_nm, sclsf_nm, totprc, avgprc, unit_qty, unit_nm, unit_tot_qty, pkg_nm FROM settlements WHERE trd_date = ?"


def _rollup_day(conn: sqlite3.Connection, day: str, src: str) -> int:
    if src == "rt":
        pts = [p for r in conn.execute(TRADE_SQL, (day,)) if (p := trade_point(r))]
    else:
        pts = [p for r in conn.execute(SETTLE_SQL, (day,)) if (p := settle_point(r))]
    kept, _ = drop_outliers(pts, reference(conn, day))
    acc: dict[tuple, list[float]] = defaultdict(lambda: [0.0, 0.0, 0])
    for p in kept:
        a = acc[(p.l, p.m, p.s, p.basis)]
        a[0] += p.amount
        a[1] += p.base
        a[2] += 1
    conn.execute("DELETE FROM daily_items WHERE trd_date = ? AND src = ?", (day, src))
    conn.executemany(
        "INSERT INTO daily_items (trd_date, src, lclsf_nm, mclsf_nm, sclsf_nm, basis, amount, base, n) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(day, src, k[0], k[1], k[2], k[3], v[0], v[1], int(v[2])) for k, v in acc.items() if v[1] > 0],
    )
    return len(pts) - len(kept)


def rollup(conn: sqlite3.Connection, now: float) -> str:
    """원본 행 수가 바뀐 날만 다시 모은다. 원본이 보관 기간으로 지워진 날의 집계는 그대로 둔다."""
    start = shift_day(kst_day(now), -ROLLUP_DAYS)
    if get_meta(conn, "rollup_version") != ROLLUP_VERSION:
        conn.execute("DELETE FROM rollup_state")
        conn.execute("DELETE FROM daily_items WHERE src = 'settle' AND base > 0 AND amount / base > 1000000")  # 2판이 g 단위 꽃을 1,000배로 낸 줄. 곧 다시 모은다
        set_meta(conn, "rollup_version", ROLLUP_VERSION)
    done = {(r[0], r[1]): r[2] for r in conn.execute("SELECT trd_date, src, src_rows FROM rollup_state WHERE trd_date >= ?", (start,))}
    redo = []
    for src, table in (("rt", "trades"), ("settle", "settlements")):
        for day, cnt in conn.execute(f"SELECT trd_date, COUNT(*) FROM {table} WHERE trd_date >= ? GROUP BY trd_date", (start,)):
            if cnt and done.get((day, src)) != cnt:
                redo.append((day, src, cnt))
    redo = sorted(redo, reverse=True)[:REDO_MAX]  # 한꺼번에 많으면 새 날부터 나눠서 한다. 그동안 수집이 멈추지 않게
    dropped = 0
    for day, src, cnt in redo:
        dropped += _rollup_day(conn, day, src)
        conn.execute(
            "INSERT INTO rollup_state (trd_date, src, src_rows, at) VALUES (?, ?, ?, ?) "
            "ON CONFLICT (trd_date, src) DO UPDATE SET src_rows = excluded.src_rows, at = excluded.at",
            (day, src, cnt, int(now)),
        )
        conn.commit()
    if not redo:
        return "바뀐 날 없음"
    rt = sum(1 for r in redo if r[1] == "rt")
    return f"다시 모은 날 {len(redo)}개 (낙찰 {rt} · 정산 {len(redo) - rt}) · 이상값 {dropped:,}행 뺌"


# ---- 품목 묶기 ----------------------------------------------------------------
@lru_cache(maxsize=8192)
def sea_mid(lclsf: str) -> str | None:
    return next((name for word, name in SEA if word in lclsf), None)


def is_raw_fish(key: str) -> bool:
    return key.endswith("·활어")


def item_key(m: str, s: str, lclsf: str = "") -> tuple[str, str, bool] | None:
    """(키, 보일 이름, 따로 묶는 품목인지). 아니면 품목(중분류) 이름으로 묶는다."""
    if m and sea_mid(lclsf):  # 생물·냉동·건제품은 값이 크게 달라 이름이 같아도 나눈다
        st = SEA_STATE.match(lclsf)
        st = (st[1] or st[2]) if st else ""
        if st == "활" and m in RAW_FISH:
            name = f"기타 {m}" if s == "기타" else s or m
            return f"g:{name}·활어", f"{name[:-1]}·활)" if name.endswith(")") else f"{name}(활)", False
        return f"g:{m}·{st or lclsf}", f"{m}({st})" if st else m, False
    if m == "기타":  # 대분류마다 있는 이름이라 서로 다른 것이 섞인다
        return f"g:기타·{lclsf}", f"기타 {lclsf}".strip(), False
    for label, mm, subs in WATCH:
        if m in mm and (not subs or any(x in s for x in subs)):
            return f"w:{label}", label, True
        if subs and (m == label or s == label):  # 품목 이름이 바로 '대파'처럼 오는 경우
            return f"w:{label}", label, True
        if not subs and s == label and m != label:  # 예: 버섯 > 새송이
            return f"w:{label}", label, True
    if not m:
        return None
    return f"g:{m}", m, False


def place(lclsf: str) -> tuple[str, str]:
    """대분류 → (시세 목록의 묶음, 종류 이름)."""
    if sea := sea_mid(lclsf):
        return "fish", sea
    hit = MIDS.get(lclsf) or LIST_ONLY.get(lclsf)
    return (hit[0], hit[1]) if hit else ("etc", lclsf or "분류 없음")


# ---- 지난 날 읽기 (시세 화면과 예측이 함께 쓴다) ---------------------------------
@dataclass
class History:
    """cells[키][기준 단위][날짜][출처] = [금액, 물량, 행 수]"""

    cells: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(lambda: defaultdict(dict))))
    labels: dict[str, tuple[str, bool]] = field(default_factory=dict)
    groups: dict[str, str] = field(default_factory=dict)
    days: list[str] = field(default_factory=list)
    cover: dict[tuple[str, str], float] = field(default_factory=dict)  # (날짜, 출처) → 평소 대비 모인 비율
    srcs: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))  # 날짜 → 자료가 있는 출처

    def share(self, day: str, src: str) -> float:
        """그날 그 출처가 평소의 몇 배로 모였는지. 잴 수 없으면 1(다 모인 것으로 본다)."""
        return self.cover.get((day, src), 1.0)

    def full(self, day: str, src: str) -> bool:
        return self.share(day, src) >= FULL_SHARE

    def full_day(self, day: str) -> bool:
        """어느 한 출처라도 다 모인 날. 예측의 기준일·정답은 이런 날만 쓴다."""
        return any(self.full(day, s) for s in self.srcs.get(day, ()))

    def usable(self, day: str) -> bool:
        return any(self.share(day, s) >= USABLE_SHARE for s in self.srcs.get(day, ()))

    def value(self, day: str, cells: dict) -> tuple[float, str, int] | None:
        """그날 값: 다 모인 정산 → 다 모인 낙찰 원본 → 더 모인 쪽. (원/단위, 출처, 행 수)"""
        use = [s for s in ("settle", "rt") if s in cells and self.share(day, s) >= USABLE_SHARE]
        use.sort(key=lambda s: (not self.full(day, s), 0 if self.full(day, s) else -self.share(day, s)))  # 같으면 정산 먼저
        for src in use:
            a, b, n = cells[src]
            p = _wavg(a, b)
            if p is not None:
                return p, src, n
        return None


def day_kind(day: str) -> int:
    """평일 0, 토 1, 일 2: 토·일은 평일보다 거래가 적어 따로 견준다."""
    return max(0, date.fromisoformat(day).weekday() - 4)


def coverage(counts: dict[tuple[str, str], int]) -> dict[tuple[str, str], float]:
    """(날짜, 출처)별 행 수 → 평소 대비 비율. 평소를 잴 수 없는 날은 넣지 않는다."""
    groups: dict[tuple[str, int], list[int]] = defaultdict(list)
    for (day, src), n in counts.items():
        if n > 0:
            groups[(src, day_kind(day))].append(n)
    ref = {k: _quantile(sorted(v), 0.75) for k, v in groups.items()}
    out = {}
    for (day, src), n in counts.items():
        k = (src, day_kind(day))
        r = ref.get(k)
        if k[1] and len(groups[k]) < 3:
            weekday = ref.get((src, 0))
            r = weekday * WEEKEND_SHARE if weekday else None
        if r and r >= COVER_MIN_ROWS:
            out[(day, src)] = round(n / r, 4)
    return out


def load_history(conn: sqlite3.Connection, start: str, end: str) -> History:
    """daily_items에서 start ≤ 날짜 < end 를 품목 키로 묶어 읽는다."""
    h = History()
    seen: set[str] = set()
    have = h.srcs
    for r in conn.execute(
        "SELECT trd_date, src, lclsf_nm, mclsf_nm, sclsf_nm, basis, amount, base, n FROM daily_items "
        "WHERE trd_date >= ? AND trd_date < ?", (start, end)):
        k = item_key(r["mclsf_nm"], r["sclsf_nm"], r["lclsf_nm"] or "")
        if not k:
            continue
        key, label, watch = k
        h.labels[key] = (label, watch)
        h.groups.setdefault(key, r["lclsf_nm"])
        cell = h.cells[key][r["basis"]][r["trd_date"]].setdefault(r["src"], [0.0, 0.0, 0])
        cell[0] += r["amount"]
        cell[1] += r["base"]
        cell[2] += r["n"]
        seen.add(r["trd_date"])
        have[r["trd_date"]].add(r["src"])
    h.days = sorted(seen)
    # 낙찰 원본은 모은 날이 적을 수 있어, 읽는 기간 밖(오늘까지)도 함께 세어 평소 행 수를 잰다
    h.cover = coverage({(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT trd_date, src, SUM(n) FROM daily_items WHERE trd_date >= ? AND trd_date <= ? GROUP BY trd_date, src",
        (shift_day(start, -COVER_SIDE_DAYS), shift_day(end, COVER_SIDE_DAYS)))})
    return h


def pick_basis(per_basis: dict, live: dict | None = None) -> str:
    """기준 단위: 지난 날과 오늘을 통틀어 행이 가장 많은 단위."""
    use: dict[str, int] = defaultdict(int)
    for b, per_day in per_basis.items():
        for cells in per_day.values():
            use[b] += max(c[2] for c in cells.values())
    for b, pts in (live or {}).items():
        use[b] += len(pts)
    return max(use, key=lambda b: use[b]) if use else "kg"


# ---- 화면 데이터 --------------------------------------------------------------
def _choose_day(counts: list[tuple[str, int]]) -> tuple[str | None, dict | None]:
    if not counts:
        return None, None
    latest, n_latest = counts[-1]
    if len(counts) >= 2:
        prev, n_prev = counts[-2]
        if n_latest < n_prev * NEXT_DAY_SHARE:
            return prev, {"date": latest, "trades": n_latest}
    return latest, None


def _wavg(amount: float, base: float) -> float | None:
    return amount / base if base > 0 else None


def _quantile(sorted_vals: list[float], q: float) -> float:
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = math.floor(pos)
    hi = min(lo + 1, len(sorted_vals) - 1)
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _sigma(prices: list[float]) -> float | None:
    """날짜 간 로그 변화의 흔들림(MAD×1.4826)."""
    diffs = [math.log(b / a) for a, b in zip(prices, prices[1:]) if a > 0 and b > 0]
    if len(diffs) < MIN_SIGMA_DIFFS:
        return None
    mid = median(diffs)
    return 1.4826 * median(abs(d - mid) for d in diffs) or None


def classify(today_n: int, change: float | None, sigma: float | None, has_today: bool, has_usual: bool) -> str:
    if not has_today:
        return "no_today"
    if not has_usual or change is None:
        return "no_usual"
    if today_n < MIN_TODAY_TRADES:
        return "thin"
    z = abs(math.log1p(change)) / sigma if sigma else None
    big = abs(change) >= SPIKE and (z is None or z >= SPIKE_Z)
    if change >= MOVE:
        return "spike_up" if big else "up"
    if change <= -MOVE:
        return "spike_down" if big else "down"
    return "flat"


def _r(v: float | None, nd: int = 1) -> float | None:
    return None if v is None else round(v, nd)


def volume(h: History, per_day: dict, day: str, base: float, done: bool) -> dict:
    """그날 물량과 평소 물량(같은 요일 무리의 직전 7거래일 중앙값).
    낙찰 원본과 정산은 세는 범위가 다를 수 있어, 낙찰 원본이 다 모인 날끼리만 견준다."""
    days = [d for d in sorted(per_day) if d < day and "rt" in per_day[d] and h.full(d, "rt") and day_kind(d) == day_kind(day)]
    vals = [per_day[d]["rt"][1] for d in days[-USUAL_DAYS:]]
    out: dict = {"now": round(base, 1), "usual": None, "days": len(vals), "change": None, "level": None, "done": done}
    if len(vals) >= MIN_USUAL_DAYS:
        out["usual"] = round(median(vals), 1)
        if done and out["usual"]:
            c = base / out["usual"] - 1
            out["change"] = round(c, 4)
            out["level"] = "more" if c >= VOL_MOVE else "less" if c <= -VOL_MOVE else "flat"
    return out


def snapshot(conn: sqlite3.Connection, now: int, keep: dict | None = None) -> dict:
    """keep을 주면 읽은 지난 날 집계와 오늘 낙찰을 남겨, 동향 그래프(trend.py)가 다시 읽지 않게 한다."""
    today = kst_day(now)
    counts = [(r[0], r[1]) for r in conn.execute(
        "SELECT trd_date, COUNT(*) FROM trades WHERE trd_date BETWEEN ? AND ? GROUP BY trd_date ORDER BY trd_date",
        (shift_day(today, -10), shift_day(today, 1)))]
    cur, nxt = _choose_day(counts)
    anchor = cur or today

    # 오늘(고른 거래일) 낙찰 원본
    live, dropped = drop_outliers([p for r in conn.execute(TRADE_SQL, (cur,)) if (p := trade_point(r))], reference(conn, cur)) if cur else ([], 0)
    day_rows = dict(counts).get(cur, 0) if cur else 0
    ats = [p.at for p in live if p.at]

    # 지난 날 집계
    h = load_history(conn, shift_day(anchor, -SNAPSHOT_DAYS), anchor)
    hist, labels, lclsf = h.cells, h.labels, h.groups
    days = [d for d in h.days if h.usable(d)][-SERIES_DAYS:]
    done = bool(cur) and (cur < today or datetime.fromtimestamp(now, KST).hour >= DAY_DONE_HOUR)
    rows: dict[str, int] = defaultdict(int)
    for per_basis in hist.values():
        for per_day in per_basis.values():
            for d, c in per_day.items():
                if cur and "rt" in c and h.full(d, "rt") and day_kind(d) == day_kind(cur):
                    rows[d] += c["rt"][2]
    if rows and len(live) < FULL_SHARE * median(rows.values()):
        done = False  # 수집이 끊겨 덜 모인 날의 물량을 '적음'으로 읽지 않는다
    usual_days = days[-USUAL_DAYS:]

    live_by: dict = defaultdict(lambda: defaultdict(list))
    for p in live:
        k = item_key(p.m, p.s, p.l)
        if not k:
            continue
        key, label, watch = k
        labels[key] = (label, watch)
        lclsf.setdefault(key, p.l)
        live_by[key][p.basis].append(p)

    def build(key: str) -> dict:
        label, watch = labels.get(key, (key[2:], key.startswith("w:")))
        basis = pick_basis(hist[key], live_by[key])
        per_day = hist[key].get(basis, {})

        series, check = [], None
        for d in days:
            cells = per_day.get(d)
            if not cells:
                continue
            v = h.value(d, cells)
            if v is not None:
                e = {"d": d, "p": _r(v[0]), "src": v[1], "n": v[2]}
                if not h.full(d, v[1]):
                    e["cov"] = round(h.share(d, v[1]), 2)  # 덜 모인 날: 평소의 몇 배가 모였는지
                series.append(e)
            if "settle" in cells and "rt" in cells and h.full(d, "settle") and h.full(d, "rt") and cells["rt"][2] >= MIN_TODAY_TRADES:
                rp, sp = _wavg(*cells["rt"][:2]), _wavg(*cells["settle"][:2])
                if rp and sp:
                    check = {"day": d, "rt": _r(rp), "settle": _r(sp), "diff": round(rp / sp - 1, 4)}
        by_day = {x["d"]: x["p"] for x in series}
        usual_vals = [by_day[d] for d in usual_days if d in by_day]
        usual = None
        if len(usual_vals) >= MIN_USUAL_DAYS:
            usual = {"price": _r(median(usual_vals)), "days": len(usual_vals), "from": usual_days[0], "to": usual_days[-1]}
        sigma = _sigma([x["p"] for x in series])

        pts = live_by[key].get(basis, [])
        today_d = None
        flow, markets, origins = [], [], []
        if pts:
            amt = sum(p.amount for p in pts)
            base = sum(p.base for p in pts)
            tat = [p.at for p in pts if p.at]
            today_d = {"price": _r(_wavg(amt, base)), "n": len(pts), "base": round(base, 1),
                       "first_at": min(tat) if tat else None, "last_at": max(tat) if tat else None}
            buckets: dict[int, list[Point]] = defaultdict(list)
            for p in pts:
                if p.at:
                    buckets[p.at - p.at % FLOW_BUCKET_S].append(p)
            for t in sorted(buckets):
                g = buckets[t]
                u = sorted(p.unit for p in g)
                flow.append({"t": t, "p": _r(_wavg(sum(p.amount for p in g), sum(p.base for p in g))), "n": len(g),
                             "lo": _r(_quantile(u, 0.25)), "hi": _r(_quantile(u, 0.75))})
            mk: dict[str, list[float]] = defaultdict(lambda: [0.0, 0.0, 0])
            for p in pts:
                c = mk[p.market or "(시장 이름 없음)"]
                c[0] += p.amount
                c[1] += p.base
                c[2] += 1
            for name, (a, b, n) in sorted(mk.items(), key=lambda kv: -kv[1][1])[:TOP_MARKETS]:
                markets.append({"name": name, "p": _r(_wavg(a, b)), "n": n, "share": round(b / base, 4) if base else None})
            origins = by_origin(pts, base)
            series.append({"d": cur, "p": today_d["price"], "src": "live", "n": len(pts)})

        change = None
        if today_d and usual and usual["price"]:
            change = round(today_d["price"] / usual["price"] - 1, 4)
        level = classify(today_d["n"] if today_d else 0, change, sigma, today_d is not None, usual is not None)
        field, mid = place(lclsf.get(key) or "")
        if is_raw_fish(key):
            mid = "횟감"
        return {"key": key, "label": label, "watch": watch, "group": lclsf.get(key) or "", "field": field, "mid": mid, "basis": basis,
                "volume": volume(h, per_day, cur, today_d["base"], done) if today_d else None,
                "today": today_d, "usual": usual, "change": change, "sigma": _r(sigma, 4), "level": level,
                "series": series, "flow": flow, "markets": markets, "origins": origins, "check": check}

    items = [build(f"w:{label}") for label, _, _ in WATCH]
    # 오늘이나 평소를 재는 날들에 한 번이라도 거래된 품목은 모두 보인다. 거래가 많은 순
    near = set(usual_days)
    seen_n = {k: sum(len(v) for v in per.values()) for k, per in live_by.items()}
    past_n = {k: sum(max(c[2] for c in cells.values()) for per in per_basis.values() for d, cells in per.items() if d in near)
              for k, per_basis in hist.items()}
    others = [k for k in {*seen_n, *past_n} if not k.startswith("w:") and (seen_n.get(k) or past_n.get(k))]
    items += [build(k) for k in sorted(others, key=lambda k: (-seen_n.get(k, 0), -past_n.get(k, 0), k))]

    state = None
    if cur:
        state = "진행 중" if ats and now - max(ats) < 3600 else "마감"
    if keep is not None:
        enough = not rows or len(live) >= USABLE_SHARE * median(rows.values())  # 새벽에 막 시작한 날은 몇 시장 값뿐이다
        keep.update(history=h, live=live_by, day=cur, state=state, enough=enough)
    live_items = [i for i in items if i["today"]]
    loud = sorted(live_items, key=lambda i: -i["today"]["n"])  # 이름을 몇 개만 적을 때 거래가 많은 품목이 앞에 오게
    return {
        "generated_at": now,
        "day": {"date": cur, "state": state, "first_at": min(ats) if ats else None, "last_at": max(ats) if ats else None,
                "trades": day_rows, "used": len(live), "dropped": dropped, "next": nxt},
        "summary": {
            "items": len(live_items),
            "compared": sum(1 for i in live_items if i["change"] is not None and i["level"] != "thin"),
            "spike_up": [i["label"] for i in loud if i["level"] == "spike_up"],
            "spike_down": [i["label"] for i in loud if i["level"] == "spike_down"],
            "history_days": len(days),
        },
        "items": items,
        "method": {"usual_days": USUAL_DAYS, "min_usual_days": MIN_USUAL_DAYS, "series_days": SERIES_DAYS,
                   "move": MOVE, "spike": SPIKE, "spike_z": SPIKE_Z, "vol_move": VOL_MOVE, "min_trades": MIN_TODAY_TRADES,
                   "outlier": OUTLIER, "full_share": FULL_SHARE, "usable_share": USABLE_SHARE, "bucket_min": FLOW_BUCKET_S // 60},
    }
