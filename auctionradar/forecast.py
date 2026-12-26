"""예측과 자동 채점: 품목마다 다음 거래일 가격을 미리 내고, 정답(그날 시세)이 들어오면 채점한다.

모델 세 가지 (모두 "기준일 값 p에서 다음 거래일까지 얼마나 변할지(로그 변화율 ŷ)"를 내고 p·e^ŷ 로 바꾼다)
- naive "어제 값 그대로": ŷ = 0. 가장 단순한 기준선.
- mean7 "7일 평균": 최근 7번 거래된 값의 평균.
- ridge "학습 모델": 최근 세 번의 변화, 7·14번 평균과의 차이, 되돌아오는 정도, 흔들림, 거래량, 요일로 변화율을 맞히는 릿지 회귀.
  튀는 값의 비중을 낮춰 배우고(잔차가 큰 행일수록 덜 봄) 예측 폭은 0.8배로 줄인다. 설정은 backtest.py로 골랐다.
  품목마다 따로가 아니라 많이 거래되는 품목 전체를 한 모델로 배운다(품목 하나의 날짜 수로는 부족하다).

때 (한국 시간)
- 거래일 D는 그날 12시에 끝난 것으로 본다. 끝난 가장 최근 거래일 C가 기준일이고, C 뒤 그 품목의 첫 거래일 값을 맞힌다.
- 기준일마다 한 번만 내고 고치지 않는다. C 다음 거래일 자료가 이미 들어오기 시작했으면 그 기준일은 건너뛴다
  (미리 낸 예측만 채점한다). 특징은 C까지의 값만 쓴다.
- 값은 시세 화면과 같다: 정산이 있으면 정산, 없으면 낙찰 원본 집계(원/kg 등). 기준 단위는 예측할 때 정해 두고 채점도 그 단위로 한다.

채점
- 다음 거래일 값이 생기면 바로 채점(잠정). 정산 값이 들어오면 다시 채점하고, 정산이거나 3일이 지나면 확정한다.
- 기준일 뒤 5일 안에 그 품목 거래가 없으면 채점하지 않고 닫는다.
- 덜 모인 날(prices.py)은 기준일로도 정답으로도 쓰지 않는다. 정답 날이 덜 모였으면 정산이 찰 때까지 기준일 뒤 12일까지 기다리고,
  그래도 안 차면 채점하지 않고 닫는다.
- 오차는 |예측 ÷ 실제 − 1|의 평균(MAPE). 80% 구간 적중률, 방향 적중률(1% 넘게 움직인 날), 기준선 대비 개선(같은 품목·같은 날끼리)도 센다.

재학습과 관문 (새 기준일마다 한 번)
- 마지막 28개 기준일을 검증용으로 떼어 두고 그 앞으로 학습해 검증 오차를 잰 뒤, 통과하면 전체로 다시 학습해 쓴다.
- 관문: 학습 행이 200 미만이거나, 검증 오차가 '어제 값 그대로'보다 10% 넘게 나쁘거나, 지난 버전보다 25% 넘게 나쁘면
  새 버전을 쓰지 않고(rejected) 지난 버전을 계속 쓴다. 까닭을 기록한다.
- 80% 구간: 검증 구간의 (실제 − 예측) ÷ 품목 흔들림 분포의 10%·90% 지점으로 모델마다 다시 맞춘다.

챔피언·챌린저
- 화면에 앞세우는 예측은 챔피언 하나다. 처음 챔피언은 '어제 값 그대로'.
- 최근 28개 채점일에서 같은 품목·같은 날끼리 비교해(채점일 10일·200쌍 이상), 오차가 챔피언보다 5% 넘게 작고
  날짜별로 봐도 꾸준히 나으면(날짜별 평균 차이의 t값 2 이상) 교체한다. 교체한 뒤 3일은 다시 바꾸지 않는다.

경보 (데이터나 성적이 평소와 달라지면)
- 새 거래일 자료가 4일 넘게 없음 · 기준일 낙찰 수가 직전 7거래일 중앙값의 절반 미만
- 같은 날 낙찰 집계와 정산 값의 차이(중앙값)가 5% 넘음 · 하루 변화율 분포가 직전 28거래일과 달라짐(PSI 0.25 넘음)
- 챔피언의 최근 7일 오차가 28일 오차의 1.5배 넘음 · 챔피언의 80% 구간 적중률이 60% 미만
"""

from __future__ import annotations

import json
import math
import sqlite3
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime
from operator import mul
from statistics import median

from . import db, prices
from .prices import WATCH, History, load_history, pick_basis
from .timeutil import KST, kst_day, shift_day

MODELS = ("naive", "mean7", "ridge")
LABEL = {"naive": "어제 값 그대로", "mean7": "7일 평균", "ridge": "학습 모델"}
FEATURES = ("r1", "r2", "r3", "dev7", "dev14", "vol7", "nrat", "rebound", "gap_med", "gap_ewm", "log_n", "r1_n", "월", "화", "수", "목", "금", "토", "일")

CLOSE_HOUR = 12  # 거래일은 그날 12시에 끝난 것으로 본다
HIST_DAYS = 150  # 읽을 지난 날(달력 일)
MIN_OBS = 8  # 학습 모델 특징에 필요한 관측 수(7번의 변화)
MEAN_N = 7
MEAN_MIN = 3
TARGET_WITHIN = 5  # 기준일 뒤 이 달력 일 안에 거래가 없으면 닫는다
PARTIAL_WAIT = 12  # 정답 날 자료가 덜 모였으면 기준일 뒤 이만큼까지 기다린다
FINAL_AFTER = 3  # 정산이 없어도 이 날 수가 지나면 확정
FORECAST_OTHERS = 15  # 관심 품목 밖에서 예측할 품목 수(최근 거래 많은 순)
TRAIN_ITEMS = 80  # 학습에 쓰는 품목 수
HOLDOUT = 28  # 검증으로 떼어 둘 마지막 기준일 수
MIN_TRAIN_ROWS = 200
MIN_HOLD_ROWS = 30
GATE_VS_NAIVE = 1.10
GATE_VS_PREV = 1.25
LAMBDA = 100.0
HUBER = 0.03  # 로그 변화율이 이보다 크게 어긋난 행은 비중을 낮춘다
ROUNDS = 8  # 비중을 고쳐 다시 푸는 횟수
SHRINK = 0.8
CLIP_Y = 0.7  # 학습할 때 변화율을 ±0.7(약 ×2)로 자른다
CLIP_PRED = 0.5
CLIP_Z = 5.0
VOL_FLOOR = 0.02
VOL_DEFAULT = 0.08
MIN_CALIB = 30
Z80 = 1.2816
WINDOW = 28  # 성적·교체를 볼 최근 채점일 수
SHORT = 7
PROMOTE_MIN_PAIRS = 200
PROMOTE_MIN_DAYS = 10
PROMOTE_MARGIN = 0.95
PROMOTE_T = 2.0
COOLDOWN_S = 3 * 86400
DIR_MIN = 0.01  # 방향 적중은 실제로 1% 넘게 움직인 날만 센다
ALARM_STALE_DAYS = 4
ALARM_VOLUME = 0.5
ALARM_RT_SETTLE = 0.05
ALARM_RT_SETTLE_MIN = 10
ALARM_PSI = 0.25
ALARM_ERR_RATIO = 1.5
ALARM_ERR_MIN = 20
ALARM_COVER = 0.60
ALARM_COVER_MIN = 40
META_CHAMP = "forecast_champion"
META_SKIP = "forecast_skipped"
META_VOID = "forecast_void_partial"


# ---- 때 -------------------------------------------------------------------------
def closed_day(now: float) -> str:
    """끝난 가장 늦은 날: 12시가 지났으면 오늘, 아니면 어제."""
    today = kst_day(now)
    return today if datetime.fromtimestamp(now, KST).hour >= CLOSE_HOUR else shift_day(today, -1)


def latest_base(h: History, closed: str) -> str | None:
    days = [d for d in h.days if d <= closed]
    return days[-1] if days else None


# ---- 관측과 특징 -------------------------------------------------------------------
@dataclass
class Obs:
    days: list[str]
    p: list[float]
    n: list[int]
    src: list[str]
    full: list[bool]  # 다 모인 값인지


def observations(h: History, key: str, basis: str, until: str) -> Obs:
    per_day = h.cells.get(key, {}).get(basis, {})
    o = Obs([], [], [], [], [])
    for d in sorted(per_day):
        if d > until:
            break
        v = h.value(d, per_day[d])
        if v is None or v[0] <= 0:
            continue
        o.days.append(d)
        o.p.append(v[0])
        o.n.append(v[2])
        o.src.append(v[1])
        o.full.append(h.full(d, v[1]))
    return o


def vol_of(o: Obs, i: int) -> float:
    """최근 7번 로그 변화의 표준편차(흔들림). 모자라면 있는 만큼, 둘도 없으면 기본값."""
    lr = [math.log(o.p[j] / o.p[j - 1]) for j in range(max(1, i - 6), i + 1)]
    if len(lr) < 2:
        return VOL_DEFAULT
    mu = sum(lr) / len(lr)
    return max(VOL_FLOOR, math.sqrt(sum((x - mu) ** 2 for x in lr) / (len(lr) - 1)))


def rebound(p: list[float], i: int) -> float:
    """어제 튄 값이 오늘 되돌아올 몫: 최근 20번 변화의 앞뒤 상관(품목마다 다름) × 마지막 변화."""
    lr = [math.log(p[j] / p[j - 1]) for j in range(max(1, i - 19), i + 1)]
    mu = sum(lr) / len(lr)
    s2 = sum((x - mu) ** 2 for x in lr)
    return sum((a - mu) * (b - mu) for a, b in zip(lr, lr[1:])) / (s2 + 1e-4) * lr[-1]


def features(o: Obs, i: int) -> list[float] | None:
    if i < MIN_OBS - 1:
        return None
    p = o.p
    lr = [math.log(p[j] / p[j - 1]) for j in range(i - 6, i + 1)]
    m7 = sum(p[i - 6:i + 1]) / 7
    w14 = p[max(0, i - 13):i + 1]
    m14 = sum(w14) / len(w14)
    nmed = median(o.n[i - 6:i + 1])
    nrat = math.log(max(o.n[i], 1) / max(nmed, 1))
    lp = [math.log(x) for x in p[max(0, i - 9):i + 1]]
    ewm = lp[0]
    for x in lp[1:]:
        ewm += 0.5 * (x - ewm)
    n = max(o.n[i], 1)
    wd = date.fromisoformat(o.days[i]).weekday()
    return [lr[-1], lr[-2], lr[-3], math.log(p[i] / m7), math.log(p[i] / m14), vol_of(o, i), nrat,
            rebound(p, i), median(lp[-5:]) - lp[-1], ewm - lp[-1], math.log(n), 10 * lr[-1] / math.sqrt(n)] + \
        [1.0 if wd == k else 0.0 for k in range(7)]


def mean_pred(o: Obs, i: int) -> float | None:
    w = o.p[max(0, i - MEAN_N + 1):i + 1]
    if len(w) < MEAN_MIN:
        return None
    return math.log((sum(w) / len(w)) / o.p[i])


# ---- 릿지 회귀 (외부 라이브러리 없이) ----------------------------------------------------
def _solve(a: list[list[float]], b: list[float]) -> list[float]:
    """가우스 소거(부분 피벗). a는 대칭 양의 정부호(릿지)라 풀린다."""
    n = len(b)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for c in range(n):
        piv = max(range(c, n), key=lambda r: abs(m[r][c]))
        m[c], m[piv] = m[piv], m[c]
        d = m[c][c]
        if abs(d) < 1e-12:
            raise ValueError("특이 행렬")
        for r in range(c + 1, n):
            f = m[r][c] / d
            if f:
                rr, cc = m[r], m[c]
                for k in range(c, n + 1):
                    rr[k] -= f * cc[k]
    x = [0.0] * n
    for r in range(n - 1, -1, -1):
        x[r] = (m[r][n] - sum(m[r][k] * x[k] for k in range(r + 1, n))) / m[r][r]
    return x


def fit_ridge(xs: list[list[float]], ys: list[float], lam: float = LAMBDA, huber: float = HUBER, shrink: float = SHRINK) -> dict:
    """튀는 값에 끌려가지 않는 릿지: 크게 어긋난 행일수록 비중을 낮춰(잔차 분의 huber) 몇 번 다시 푼다.

    절편은 두지 않는다. 최근 장이 한쪽으로 올랐거나 내렸다고 그 흐름을 모든 품목에 더하지 않기 위해서다.
    """
    n, k = len(xs), len(xs[0])
    mu = [sum(x[j] for x in xs) / n for j in range(k)]
    sd = []
    for j in range(k):
        v = sum((x[j] - mu[j]) ** 2 for x in xs) / n
        sd.append(math.sqrt(v) if v > 1e-12 else 1.0)
    yc = [max(-CLIP_Y, min(CLIP_Y, y)) for y in ys]
    zs = [[max(-CLIP_Z, min(CLIP_Z, (x[j] - mu[j]) / sd[j])) for j in range(k)] for x in xs]
    u = [1.0] * n
    w = [0.0] * k
    for _ in range(ROUNDS):
        a = [[0.0] * k for _ in range(k)]
        b = [0.0] * k
        for z, y, ui in zip(zs, yc, u):
            for i in range(k):
                zi = z[i] * ui
                b[i] += zi * y
                row = a[i]
                for j in range(i, k):
                    row[j] += zi * z[j]
        for i in range(k):
            for j in range(i):
                a[i][j] = a[j][i]
            a[i][i] += lam
        w = _solve(a, b)
        u = [min(1.0, huber / max(abs(y - sum(map(mul, w, z))), 1e-9)) for z, y in zip(zs, yc)]
    return {"features": list(FEATURES), "mu": mu, "sd": sd, "w": w, "lam": lam, "huber": huber, "shrink": shrink}


def predict_ridge(params: dict, x: list[float]) -> float:
    mu, sd, w = params["mu"], params["sd"], params["w"]
    s = params.get("b0", 0.0) + sum(wj * max(-CLIP_Z, min(CLIP_Z, (xj - m) / d)) for wj, xj, m, d in zip(w, x, mu, sd))
    return max(-CLIP_PRED, min(CLIP_PRED, s * params.get("shrink", 1.0)))


def usable(params: dict | None) -> bool:
    """지금 특징으로 배운 모델인지. 특징이 바뀌기 전의 버전은 쓰지도 견주지도 않는다."""
    return bool(params and "w" in params and params.get("features") == list(FEATURES))


def predict(model: str, o: Obs, i: int, params: dict | None) -> float | None:
    if model == "naive":
        return 0.0
    if model == "mean7":
        return mean_pred(o, i)
    if not usable(params):
        return None
    x = features(o, i)
    return None if x is None else predict_ridge(params, x)  # type: ignore[arg-type]


# ---- 품목 고르기 ------------------------------------------------------------------
def _volume(h: History, key: str, days: list[str]) -> int:
    tot = 0
    for per_day in h.cells.get(key, {}).values():
        for d in days:
            c = per_day.get(d)
            if c:
                tot += max(v[2] for v in c.values())
    return tot


def forecast_items(h: History, until: str) -> list[str]:
    recent = [d for d in h.days if d <= until][-SHORT:]
    watch = [f"w:{label}" for label, _, _ in WATCH if f"w:{label}" in h.cells]
    others = sorted((k for k in h.cells if not k.startswith("w:")), key=lambda k: -_volume(h, k, recent))
    return watch + [k for k in others[:FORECAST_OTHERS] if _volume(h, k, recent) > 0]


def train_items(h: History, until: str) -> list[str]:
    days = [d for d in h.days if d <= until]
    keys = sorted(h.cells, key=lambda k: -_volume(h, k, days))[:TRAIN_ITEMS]
    return list(dict.fromkeys(forecast_items(h, until) + keys))


# ---- 학습 자료와 오차 -----------------------------------------------------------------
@dataclass
class Row:
    key: str
    base: str
    y: float  # 실제 로그 변화율
    x: list[float] | None
    m7: float | None
    vol: float


def dataset_with_targets(h: History, keys: list[str], until: str) -> list[tuple[Row, str]]:
    """기준일·다음 거래일이 모두 until 이하이고 다 모인 (품목, 기준일) 행과 그 정답 날."""
    rows = []
    for key in keys:
        o = observations(h, key, pick_basis(h.cells.get(key, {})), until)
        for i in range(len(o.days) - 1):
            if o.days[i + 1] > shift_day(o.days[i], TARGET_WITHIN) or not (o.full[i] and o.full[i + 1]):
                continue
            rows.append((Row(key, o.days[i], math.log(o.p[i + 1] / o.p[i]), features(o, i), mean_pred(o, i), vol_of(o, i)), o.days[i + 1]))
    return rows


def dataset(h: History, keys: list[str], until: str) -> list[Row]:
    return [r for r, _ in dataset_with_targets(h, keys, until)]


def ape(yhat: float, y: float) -> float:
    """예측 변화율·실제 변화율 → |예측 ÷ 실제 − 1|."""
    return abs(math.exp(yhat - y) - 1)


def _mean(xs: list[float]) -> float | None:
    return sum(xs) / len(xs) if xs else None


def quantile(sorted_vals: list[float], q: float) -> float:
    return prices._quantile(sorted_vals, q)


def calib(pairs: list[tuple[float, float, float]]) -> list[float]:
    """(ŷ, y, 흔들림) 목록 → 80% 구간을 낼 (실제 − 예측) ÷ 흔들림 의 10%·90% 지점."""
    if len(pairs) < MIN_CALIB:
        return [-Z80, Z80]
    z = sorted((y - yh) / vol for yh, y, vol in pairs)
    return [round(quantile(z, 0.1), 4), round(quantile(z, 0.9), 4)]


# ---- 상태 --------------------------------------------------------------------------
def champion(conn: sqlite3.Connection) -> dict:
    raw = db.get_meta(conn, META_CHAMP)
    if raw:
        try:
            c = json.loads(raw)
            if c.get("model") in MODELS:
                return c
        except ValueError:
            pass
    return {"model": "naive", "since": None}


def _set_champion(conn: sqlite3.Connection, model: str, now: int) -> None:
    db.set_meta(conn, META_CHAMP, json.dumps({"model": model, "since": now}))


def active_params(conn: sqlite3.Connection, model: str) -> tuple[str, dict] | None:
    r = conn.execute("SELECT version, params FROM models WHERE model = ? AND status = 'active' "
                     "ORDER BY train_until DESC, trained_at DESC LIMIT 1", (model,)).fetchone()
    return (r["version"], json.loads(r["params"])) if r else None


def event(conn: sqlite3.Connection, now: int, kind: str, model: str | None, detail: str) -> None:
    conn.execute("INSERT INTO model_events (at, kind, model, detail) VALUES (?, ?, ?, ?)", (now, kind, model, detail))


def _pct(v: float | None) -> str:
    return "—" if v is None else f"{v * 100:.1f}%"


# ---- 재학습 -----------------------------------------------------------------------
def retrain(conn: sqlite3.Connection, h: History, until: str, now: int, version: str | None = None) -> str:
    """until까지 정답이 나온 자료로 다시 학습·보정한다. 결과 한 줄을 돌려준다."""
    rows = dataset(h, train_items(h, until), until)
    bases = sorted({r.base for r in rows})
    hold_set = set(bases[-HOLDOUT:])
    train = [r for r in rows if r.base not in hold_set and r.x is not None]
    hold = [r for r in rows if r.base in hold_set]
    hold_x = [r for r in hold if r.x is not None]
    version = version or until

    def save(model: str, n: int, params: dict, mape: float | None, naive: float | None, prev: float | None,
             status: str, note: str) -> None:
        if status == "active":
            conn.execute("UPDATE models SET status = 'retired' WHERE model = ? AND status = 'active'", (model,))
        conn.execute(
            "INSERT INTO models (model, version, trained_at, train_until, n_rows, params, holdout_mape, naive_mape, prev_mape, status, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT (model, version) DO UPDATE SET trained_at = excluded.trained_at, "
            "n_rows = excluded.n_rows, params = excluded.params, holdout_mape = excluded.holdout_mape, naive_mape = excluded.naive_mape, "
            "prev_mape = excluded.prev_mape, status = excluded.status, note = excluded.note",
            (model, version, now, until, n, json.dumps(params), mape, naive, prev, status, note))

    # 기준선 두 개: 학습할 것은 없고 80% 구간만 다시 맞춘다
    naive_pairs = [(0.0, r.y, r.vol) for r in hold]
    mean_pairs = [(r.m7, r.y, r.vol) for r in hold if r.m7 is not None]
    save("naive", len(naive_pairs), {"calib": calib(naive_pairs)}, _mean([ape(a, b) for a, b, _ in naive_pairs]), None, None,
         "active", "구간 보정")
    save("mean7", len(mean_pairs), {"calib": calib(mean_pairs)}, _mean([ape(a, b) for a, b, _ in mean_pairs]), None, None,
         "active", "구간 보정")

    # 학습 모델: 관문을 넘어야 쓴다
    prev = active_params(conn, "ridge")
    naive_on = _mean([ape(0.0, r.y) for r in hold_x])
    reason = ""
    mape = prev_mape = None
    if len(train) < MIN_TRAIN_ROWS or len(hold_x) < MIN_HOLD_ROWS:
        reason = f"학습 행 부족 ({len(train):,}행 · 검증 {len(hold_x):,}행, 필요 {MIN_TRAIN_ROWS}·{MIN_HOLD_ROWS})"
    else:
        try:
            p_h = fit_ridge([r.x for r in train], [r.y for r in train])  # type: ignore[misc]
            preds = [predict_ridge(p_h, r.x) for r in hold_x]  # type: ignore[arg-type]
            mape = _mean([ape(a, r.y) for a, r in zip(preds, hold_x)])
            if prev and usable(prev[1]):
                prev_mape = _mean([ape(predict_ridge(prev[1], r.x), r.y) for r in hold_x])  # type: ignore[arg-type]
        except (ValueError, OverflowError, ZeroDivisionError) as e:
            reason = f"학습 실패: {e}"
        if not reason:
            if mape is None or not math.isfinite(mape):
                reason = "검증 오차를 낼 수 없음"
            elif naive_on and mape > naive_on * GATE_VS_NAIVE:
                reason = f"기준선보다 나쁨 (검증 {_pct(mape)} > 어제 값 {_pct(naive_on)} × {GATE_VS_NAIVE})"
            elif prev_mape and mape > prev_mape * GATE_VS_PREV:
                reason = f"지난 버전보다 나쁨 (검증 {_pct(mape)} > 지난 버전 {_pct(prev_mape)} × {GATE_VS_PREV})"
    if reason:
        last = conn.execute("SELECT note FROM models WHERE model = 'ridge' ORDER BY train_until DESC, trained_at DESC LIMIT 1").fetchone()
        save("ridge", len(train), {}, mape, naive_on, prev_mape, "rejected", reason)
        keep = f" · 지난 버전 {prev[0]} 계속 씀" if prev and usable(prev[1]) else " · 쓸 수 있는 학습 모델 없음"
        if not (reason.startswith("학습 행 부족") and last and last["note"].startswith("학습 행 부족")):
            event(conn, now, "reject", "ridge", reason + keep)  # 자료가 모이는 동안 같은 까닭을 날마다 남기지 않는다
        return "관문 탈락"
    params = fit_ridge([r.x for r in train + hold_x], [r.y for r in train + hold_x])  # type: ignore[misc]
    params["calib"] = calib([(predict_ridge(p_h, r.x), r.y, r.vol) for r in hold_x])  # type: ignore[arg-type]
    note = f"학습 {len(train):,}행 + 검증 {len(hold_x):,}행"
    save("ridge", len(train) + len(hold_x), params, mape, naive_on, prev_mape, "active", note)
    detail = f"{note} · 검증 오차 {_pct(mape)} (어제 값 {_pct(naive_on)}" + (f", 지난 버전 {_pct(prev_mape)})" if prev_mape else ")")
    event(conn, now, "retrain", "ridge", detail)
    return "재학습"


# ---- 예측 내기 --------------------------------------------------------------------
def _data_after(conn: sqlite3.Connection, base: str, now: float) -> bool:
    hi = shift_day(kst_day(now), 1)
    for table in ("trades", "daily_items"):
        if conn.execute(f"SELECT 1 FROM {table} WHERE trd_date > ? AND trd_date <= ? LIMIT 1", (base, hi)).fetchone():
            return True
    return False


def make(conn: sqlite3.Connection, h: History, base: str, now: int) -> int:
    champ = champion(conn)
    first = conn.execute("SELECT 1 FROM forecasts LIMIT 1").fetchone() is None
    if champ["since"] is None:
        _set_champion(conn, champ["model"], now)
    act = {m: active_params(conn, m) for m in MODELS}
    made = 0
    for key in forecast_items(h, base):
        basis = pick_basis(h.cells.get(key, {}))
        o = observations(h, key, basis, base)
        if not o.days or o.days[-1] != base or not o.full[-1]:
            continue  # 기준일에 거래가 없거나 덜 모인 품목
        i = len(o.days) - 1
        p, vol = o.p[i], vol_of(o, i)
        label = h.labels.get(key, (key[2:], False))[0]
        for m in MODELS:
            ver, params = act[m] if act[m] else (None, None)
            yh = predict(m, o, i, params)
            if yh is None:
                continue
            q10, q90 = (params or {}).get("calib") or [-Z80, Z80]
            conn.execute(
                "INSERT OR IGNORE INTO forecasts (base_date, item_key, model, label, basis, version, champion, base_price, pred, lo, hi, made_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (base, key, m, label, basis, ver, 1 if m == champ["model"] else 0, round(p, 2), round(p * math.exp(yh), 2),
                 round(p * math.exp(yh + q10 * vol), 2), round(p * math.exp(yh + q90 * vol), 2), now))
            made += 1
    if first and made:
        event(conn, now, "start", champ["model"], f"예측 시작 · 챔피언은 기준선 '{LABEL[champ['model']]}'에서 출발")
    return made


# ---- 채점 ------------------------------------------------------------------------
def score(conn: sqlite3.Connection, h: History, closed: str, now: int) -> tuple[int, int, int]:
    """(새로 채점, 새로 확정, 거래 없어 닫음)"""
    new = fin = shut = 0
    for r in conn.execute("SELECT base_date, item_key, basis, MAX(actual IS NOT NULL) AS had FROM forecasts WHERE final = 0 "
                          "GROUP BY base_date, item_key, basis").fetchall():
        b, key, basis = r["base_date"], r["item_key"], r["basis"]
        per_day = h.cells.get(key, {}).get(basis, {})
        last = min(closed, shift_day(b, TARGET_WITHIN))
        hit, waiting = None, False
        for d in sorted(x for x in per_day if b < x <= last):
            v = h.value(d, per_day[d])
            if v is None or not h.full(d, v[1]):  # 덜 모인 날을 건너뛰고 그다음 날로 채점하지 않는다
                waiting = True
                break
            if v[0] > 0:
                hit = (d, v)
                break
        if hit:
            d, (p, src, _) = hit
            final = 1 if src == "settle" or closed >= shift_day(d, FINAL_AFTER) else 0
            conn.execute("UPDATE forecasts SET target_date = ?, actual = ?, actual_src = ?, scored_at = ?, final = ? "
                         "WHERE base_date = ? AND item_key = ? AND final = 0", (d, round(p, 2), src, now, final, b, key))
            new += 0 if r["had"] else 1
            fin += final
        elif closed >= shift_day(b, PARTIAL_WAIT if waiting else TARGET_WITHIN):
            conn.execute("UPDATE forecasts SET final = 1, scored_at = ? WHERE base_date = ? AND item_key = ? AND final = 0",
                         (now, b, key))
            shut += 1
    return new, fin, shut


def void_partial(conn: sqlite3.Connection, h: History, now: int) -> int:
    """모인 정도를 따지기 전에 낸 예측을 한 번만 살핀다: 낙찰 원본이 덜 모인 날 값으로 낸 예측은 채점에서 뺀다(기록은 남긴다)."""
    if db.get_meta(conn, META_VOID):
        return 0
    bad = [r[0] for r in conn.execute("SELECT DISTINCT base_date FROM forecasts ORDER BY base_date") if not h.full(r[0], "rt")]
    n = 0
    for b in bad:
        cur = conn.execute("UPDATE forecasts SET target_date = NULL, actual = NULL, actual_src = NULL, scored_at = ?, final = 1 "
                           "WHERE base_date = ?", (now, b))
        n += cur.rowcount
        event(conn, now, "void", None, f"기준일 {b} 예측 {cur.rowcount}건을 채점에서 뺌: 그날 낙찰 원본이 평소의 "
                                       f"{h.share(b, 'rt'):.0%}만 모인 값으로 낸 예측")
    db.set_meta(conn, META_VOID, str(now))
    return n


# ---- 성적 ------------------------------------------------------------------------
def recent_targets(conn: sqlite3.Connection, n: int) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT target_date FROM forecasts WHERE actual IS NOT NULL ORDER BY target_date DESC LIMIT ?", (n,))][::-1]


def scored_rows(conn: sqlite3.Connection, since: str | None) -> list[sqlite3.Row]:
    if since is None:
        return []
    return conn.execute(
        "SELECT base_date, item_key, model, champion, base_price, pred, lo, hi, target_date, actual, actual_src, final "
        "FROM forecasts WHERE actual IS NOT NULL AND target_date >= ?", (since,)).fetchall()


def metrics(rows: list) -> dict:
    n = len(rows)
    if not n:
        return {"n": 0, "mape": None, "bias": None, "cover": None, "dir": None, "dir_n": 0}
    errs = [r["pred"] / r["actual"] - 1 for r in rows]
    cov = [1 if r["lo"] is not None and r["lo"] <= r["actual"] <= r["hi"] else 0 for r in rows]
    moved = [r for r in rows if abs(r["actual"] / r["base_price"] - 1) >= DIR_MIN and r["pred"] != r["base_price"]]
    hits = [1 if (r["pred"] > r["base_price"]) == (r["actual"] > r["base_price"]) else 0 for r in moved]
    return {"n": n, "mape": round(sum(abs(e) for e in errs) / n, 4), "bias": round(median(errs), 4),
            "cover": round(sum(cov) / n, 3), "dir": round(sum(hits) / len(hits), 3) if hits else None, "dir_n": len(hits)}


def compare(rows: list, a: str, b: str) -> tuple[int, float | None, float | None, float | None]:
    """(쌍 수, a 오차, b 오차, t값). t값은 채점일마다 (b 오차 − a 오차) 평균을 낸 뒤 그 날짜들로 잰다.
    같은 날 품목들은 함께 움직이므로 쌍 하나하나를 따로 세면 증거를 부풀리게 된다."""
    by: dict[tuple, dict] = {}
    for r in rows:
        by.setdefault((r["base_date"], r["item_key"]), {"t": r["target_date"]})[r["model"]] = abs(r["pred"] / r["actual"] - 1)
    pa = [(v[a], v[b], v["t"]) for v in by.values() if a in v and b in v]
    if not pa:
        return 0, None, None, None
    per_day: dict[str, list[float]] = {}
    for x, y, t in pa:
        per_day.setdefault(t, []).append(y - x)
    dm = [sum(v) / len(v) for v in per_day.values()]
    t_val = None
    if len(dm) >= 2:
        mu = sum(dm) / len(dm)
        sd = math.sqrt(sum((x - mu) ** 2 for x in dm) / (len(dm) - 1))
        t_val = round(mu / (sd / math.sqrt(len(dm))), 2) if sd > 0 else None
    return len(pa), sum(x for x, _, _ in pa) / len(pa), sum(y for _, y, _ in pa) / len(pa), t_val


def review_champion(conn: sqlite3.Connection, now: int) -> str | None:
    """오차가 5% 넘게 작고(쌍 200개·채점일 10일 이상), 날짜별로 봐도 꾸준히 나을 때(t ≥ 2)만 챔피언을 바꾼다."""
    champ = champion(conn)
    if champ["since"] is not None and now - champ["since"] < COOLDOWN_S:
        return None
    tds = recent_targets(conn, WINDOW)
    if len(tds) < PROMOTE_MIN_DAYS:
        return None
    rows = scored_rows(conn, tds[0])
    best = None
    for m in MODELS:
        if m == champ["model"]:
            continue
        n, em, ec, t_val = compare(rows, m, champ["model"])
        if (n >= PROMOTE_MIN_PAIRS and em is not None and ec and em <= ec * PROMOTE_MARGIN
                and t_val is not None and t_val >= PROMOTE_T):
            if best is None or em / ec < best[1] / best[2]:
                best = (m, em, ec, n, t_val)
    if not best:
        return None
    m, em, ec, n, t_val = best
    _set_champion(conn, m, now)
    event(conn, now, "promote", m, f"챔피언 교체: {LABEL[champ['model']]} → {LABEL[m]} · 최근 {len(tds)}채점일 {n}쌍 오차 "
                                   f"{_pct(em)} < {_pct(ec)} · 날짜별 t {t_val}")
    return m


# ---- 경보 ------------------------------------------------------------------------
def psi(ref: list[float], cur: list[float], bins: int = 10) -> float:
    qs = sorted(ref)
    edges = [quantile(qs, k / bins) for k in range(1, bins)]

    def share(xs: list[float]) -> list[float]:
        c = [0] * bins
        for x in xs:
            c[bisect_right(edges, x)] += 1
        return [max(v / len(xs), 1e-4) for v in c]

    e, a = share(ref), share(cur)
    return sum((x - y) * math.log(x / y) for x, y in zip(a, e))


def check_alarms(conn: sqlite3.Connection, h: History, base: str | None, closed: str) -> dict[str, tuple[str, float]]:
    found: dict[str, tuple[str, float]] = {}
    if base is None:
        return found
    gap = (date.fromisoformat(closed) - date.fromisoformat(base)).days
    if gap >= ALARM_STALE_DAYS:
        found["stale"] = (f"새 거래일 자료가 {gap}일째 없습니다 (마지막 거래일 {base})", gap)

    days = [d for d in h.days if d <= base]

    def rt_total(d: str) -> int:
        tot = 0
        for per_basis in h.cells.values():
            for per_day in per_basis.values():
                c = per_day.get(d)
                if c and "rt" in c:
                    tot += c["rt"][2]
        return tot

    if len(days) >= 4:
        cur = rt_total(base)
        ref = median(rt_total(d) for d in days[-SHORT - 1:-1])
        if cur and ref and cur < ref * ALARM_VOLUME:
            found["volume"] = (f"기준일 {base} 낙찰 {cur:,}건: 직전 7거래일 중앙값 {ref:,.0f}건의 {cur / ref:.0%}", cur / ref)

    diffs = []
    for per_basis in h.cells.values():
        for per_day in per_basis.values():
            for d in days[-SHORT:]:
                c = per_day.get(d)
                if c and "rt" in c and "settle" in c and h.full(d, "rt") and h.full(d, "settle") and c["rt"][2] >= prices.MIN_TODAY_TRADES:
                    rp, sp = c["rt"][0] / c["rt"][1], c["settle"][0] / c["settle"][1]
                    if sp > 0:
                        diffs.append(abs(rp / sp - 1))
    if len(diffs) >= ALARM_RT_SETTLE_MIN and median(diffs) > ALARM_RT_SETTLE:
        found["rt_settle"] = (f"같은 날 낙찰 집계와 정산 값 차이 중앙값 {median(diffs):.1%} ({len(diffs)}쌍, 최근 7거래일)",
                              median(diffs))

    recent, refset = set(days[-SHORT:]), set(days[-SHORT - WINDOW:-SHORT])
    r_cur, r_ref = [], []
    for key in forecast_items(h, base):
        o = observations(h, key, pick_basis(h.cells.get(key, {})), base)
        for j in range(1, len(o.days)):
            lr = math.log(o.p[j] / o.p[j - 1])
            if o.days[j] in recent:
                r_cur.append(lr)
            elif o.days[j] in refset:
                r_ref.append(lr)
    if len(r_ref) >= 100 and len(r_cur) >= 30:
        v = psi(r_ref, r_cur)
        if v > ALARM_PSI:
            found["drift"] = (f"하루 변화율 분포가 달라졌습니다: PSI {v:.2f} (최근 7거래일 대 그 앞 {WINDOW}거래일)", v)

    tds = recent_targets(conn, WINDOW)
    rows = [r for r in scored_rows(conn, tds[0] if tds else None) if r["champion"]]
    if rows:
        short = [r for r in rows if r["target_date"] in set(tds[-SHORT:])]
        m_all, m_short = metrics(rows), metrics(short)
        if m_short["n"] >= ALARM_ERR_MIN and m_all["mape"] and m_short["mape"] > m_all["mape"] * ALARM_ERR_RATIO:
            found["error_up"] = (f"챔피언 오차가 커졌습니다: 최근 7채점일 {_pct(m_short['mape'])} (28채점일 {_pct(m_all['mape'])})",
                                 m_short["mape"] / m_all["mape"])
        if m_all["n"] >= ALARM_COVER_MIN and m_all["cover"] < ALARM_COVER:
            found["coverage"] = (f"80% 구간 적중률이 {m_all['cover']:.0%}입니다 ({m_all['n']}건)", m_all["cover"])
    return found


def set_alarms(conn: sqlite3.Connection, found: dict[str, tuple[str, float]], now: int) -> int:
    active = {r["kind"]: r["id"] for r in conn.execute("SELECT id, kind FROM alarms WHERE resolved_at IS NULL")}
    for kind, (msg, val) in found.items():
        if kind in active:
            conn.execute("UPDATE alarms SET message = ?, value = ?, last_at = ? WHERE id = ?", (msg, val, now, active[kind]))
        else:
            conn.execute("INSERT INTO alarms (kind, message, value, first_at, last_at) VALUES (?, ?, ?, ?, ?)",
                         (kind, msg, val, now, now))
    for kind, aid in active.items():
        if kind not in found:
            conn.execute("UPDATE alarms SET resolved_at = ? WHERE id = ?", (now, aid))
    return len(found)


# ---- 한 번 돌리기 (수집 루프의 '예측·채점' 작업) -------------------------------------------
def run(conn: sqlite3.Connection, now: float) -> str:
    now = int(now)
    closed = closed_day(now)
    h = load_history(conn, shift_day(closed, -HIST_DAYS), shift_day(closed, 1))
    base = latest_base(h, closed)
    void_partial(conn, h, now)
    new, fin, shut = score(conn, h, closed, now)
    promoted = review_champion(conn, now)  # 새 예측을 내기 전에: 오늘 예측부터 새 챔피언 표시가 붙게
    parts = []
    act = active_params(conn, "ridge")
    old = act is not None and not usable(act[1])  # 특징이 바뀌었으면 같은 기준일이라도 다시 배운다
    if base is None:
        parts.append("예측할 거래일 자료 없음")
    elif conn.execute("SELECT 1 FROM forecasts WHERE base_date = ? LIMIT 1", (base,)).fetchone():
        # 이미 낸 예측과 그 버전은 그대로 두고, 다음 기준일에 쓸 모델만 새 이름으로 배운다
        parts.append(f"기준일 {base} 예측 있음" + (f" · {retrain(conn, h, base, now, f'{base}-2')}" if old else ""))
    elif _data_after(conn, base, now):
        if db.get_meta(conn, META_SKIP) != base:
            db.set_meta(conn, META_SKIP, base)
            why = ("다음 거래일 자료가 먼저 들어와 미리 낸 예측이 될 수 없음" if h.full_day(base)
                   else "다음 거래일이 시작될 때까지 그날 자료가 다 모이지 않음")
            event(conn, now, "skip", None, f"기준일 {base} 건너뜀: {why}")
        parts.append(f"기준일 {base} 건너뜀")
    elif not h.full_day(base):
        parts.append(f"기준일 {base} 자료가 덜 모여 기다림")
    else:
        latest = conn.execute("SELECT MAX(train_until) FROM models").fetchone()[0]
        rt = retrain(conn, h, base, now) if latest is None or latest < base or old else "학습 그대로"
        made = make(conn, h, base, now)
        parts.append(f"기준일 {base} 새 예측 {made}건 · {rt}")
    parts.append(f"채점 {new}건 · 확정 {fin}건" + (f" · 거래 없어 닫음 {shut}건" if shut else ""))
    if promoted:
        parts.append(f"챔피언 교체 → {LABEL[promoted]}")
    n_alarm = set_alarms(conn, check_alarms(conn, h, base, closed), now)
    parts.append(f"챔피언 {LABEL[champion(conn)['model']]} · 경보 {n_alarm}")
    conn.commit()
    return " · ".join(parts)


# ---- 화면 데이터 ------------------------------------------------------------------
def _model_row(r: sqlite3.Row | None) -> dict | None:
    if r is None:
        return None
    return {"version": r["version"], "status": r["status"], "trained_at": r["trained_at"], "train_until": r["train_until"],
            "n_rows": r["n_rows"], "holdout_mape": r["holdout_mape"], "naive_mape": r["naive_mape"], "prev_mape": r["prev_mape"],
            "note": r["note"]}


def snapshot(conn: sqlite3.Connection, now: int) -> dict:
    champ = champion(conn)
    base = conn.execute("SELECT MAX(base_date) FROM forecasts").fetchone()[0]
    tds = recent_targets(conn, WINDOW)
    rows = scored_rows(conn, tds[0] if tds else None)
    short = set(tds[-SHORT:])

    models = []
    for m in MODELS:
        mine = [r for r in rows if r["model"] == m]
        n, em, en, t_val = compare(rows, m, "naive")
        models.append({
            "model": m, "label": LABEL[m], "champion": m == champ["model"],
            "m28": metrics(mine), "m7": metrics([r for r in mine if r["target_date"] in short]),
            "skill": round(1 - em / en, 4) if m != "naive" and n and en else None, "skill_n": n if m != "naive" else 0,
            "skill_t": t_val if m != "naive" else None,
            "active": _model_row(conn.execute("SELECT * FROM models WHERE model = ? AND status = 'active' "
                                              "ORDER BY train_until DESC, trained_at DESC LIMIT 1", (m,)).fetchone()),
            "latest": _model_row(conn.execute("SELECT * FROM models WHERE model = ? ORDER BY train_until DESC, trained_at DESC LIMIT 1",
                                              (m,)).fetchone()),
        })

    daily = []
    for d in tds:
        day_rows = [r for r in rows if r["target_date"] == d]
        e = {"d": d, "n": 0}
        for m in MODELS:
            mm = metrics([r for r in day_rows if r["model"] == m])
            e[m] = mm["mape"]
            e["n"] = max(e["n"], mm["n"])
        daily.append(e)

    nxt: dict[str, dict] = {}
    if base:
        for r in conn.execute("SELECT * FROM forecasts WHERE base_date = ? ORDER BY item_key, model", (base,)):
            it = nxt.setdefault(r["item_key"], {"key": r["item_key"], "label": r["label"], "watch": r["item_key"].startswith("w:"),
                                                "basis": r["basis"], "base_price": r["base_price"], "made_at": r["made_at"],
                                                "target_date": r["target_date"], "actual": r["actual"], "preds": {}})
            it["preds"][r["model"]] = {"p": r["pred"], "lo": r["lo"], "hi": r["hi"], "v": r["version"], "champ": bool(r["champion"])}
    order = {f"w:{label}": i for i, (label, _, _) in enumerate(WATCH)}
    nxt_list = sorted(nxt.values(), key=lambda x: (order.get(x["key"], 99), x["label"]))

    bases = [r[0] for r in conn.execute("SELECT DISTINCT base_date FROM forecasts ORDER BY base_date DESC LIMIT ?", (WINDOW,))]
    track: dict[str, list] = {}
    if bases:
        for r in conn.execute("SELECT base_date, item_key, model, base_price, pred, lo, hi, target_date, actual, actual_src, final "
                              "FROM forecasts WHERE champion = 1 AND base_date >= ? ORDER BY base_date", (bases[-1],)):
            track.setdefault(r["item_key"], []).append(
                {"b": r["base_date"], "t": r["target_date"], "bp": r["base_price"], "p": r["pred"], "lo": r["lo"], "hi": r["hi"],
                 "a": r["actual"], "src": r["actual_src"], "fin": r["final"], "m": r["model"]})

    counts = conn.execute("SELECT COUNT(*) AS n, SUM(actual IS NOT NULL) AS scored, SUM(final) AS fin, "
                          "COUNT(DISTINCT base_date) AS bases FROM forecasts").fetchone()
    retrains = [dict(_model_row(r) or {}, model=r["model"]) for r in conn.execute(
        "SELECT * FROM models WHERE model = 'ridge' ORDER BY train_until DESC, trained_at DESC LIMIT 14")]
    events = [dict(r) for r in conn.execute("SELECT at, kind, model, detail FROM model_events WHERE kind != 'retrain' "
                                            "ORDER BY at DESC, id DESC LIMIT 30")]
    alarms = [dict(r) for r in conn.execute(
        "SELECT kind, message, value, first_at, last_at, resolved_at FROM alarms WHERE resolved_at IS NULL OR resolved_at >= ? "
        "ORDER BY resolved_at IS NOT NULL, first_at DESC LIMIT 30", (now - 14 * 86400,))]
    return {
        "generated_at": now,
        "base": base,
        "closed": closed_day(now),
        "champion": {"model": champ["model"], "label": LABEL[champ["model"]], "since": champ["since"]},
        "labels": LABEL,
        "models": models,
        "daily": daily,
        "next": nxt_list,
        "track": track,
        "retrains": retrains,
        "events": events,
        "alarms": alarms,
        "counts": {"forecasts": counts["n"] or 0, "scored": counts["scored"] or 0, "final": counts["fin"] or 0,
                   "bases": counts["bases"] or 0, "targets": len(tds)},
        "method": {"window": WINDOW, "short": SHORT, "holdout": HOLDOUT, "min_train": MIN_TRAIN_ROWS, "gate_naive": GATE_VS_NAIVE,
                   "gate_prev": GATE_VS_PREV, "promote_pairs": PROMOTE_MIN_PAIRS, "promote_days": PROMOTE_MIN_DAYS, "promote_margin": PROMOTE_MARGIN,
                   "promote_t": PROMOTE_T,
                   "cooldown_days": COOLDOWN_S // 86400, "close_hour": CLOSE_HOUR, "final_after": FINAL_AFTER,
                   "target_within": TARGET_WITHIN, "partial_wait": PARTIAL_WAIT, "features": list(FEATURES)},
    }
