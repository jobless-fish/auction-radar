"""지난 자료로 예측 방법을 견준다: auction-radar backtest history.json

날짜 순서를 지킨다. 기준일마다 그날까지 정답이 나온 행으로만 배워 다음 거래일 값을 맞히고, '어제 값 그대로'와 같은 행에서 견준다.
자료는 서버가 하루 한 번 내는 data/history.json(history.py)이다. DB와 인증키가 없어도 돈다.
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from . import forecast as fc
from .prices import History, item_key

SRC = ("settle", "rt")


def read(path: str | Path) -> History:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    h = History()
    for s in d["series"]:
        k = item_key(s["m"], s["s"], s["l"])
        if not k:
            continue
        key, label, watch = k
        h.labels[key] = (label, watch)
        h.groups.setdefault(key, s["l"])
        for i, src, amount, base, n in s["rows"]:
            day = d["days"][i]
            c = h.cells[key][s["basis"]][day].setdefault(SRC[src], [0.0, 0.0, 0])
            c[0] += amount
            c[1] += base
            c[2] += n
            h.srcs[day].add(SRC[src])
    h.days = d["days"]
    h.cover = {(day, src): v for day, src, v in d["cover"]}
    return h


def walk(h: History, days: int = 18, every: int = 3) -> list[tuple[str, str, float, float, float | None]]:
    """(기준일, 품목, 실제 변화, 학습 모델, 7일 평균). every 기준일마다 다시 배운다."""
    until = h.days[-1]
    keys = fc.train_items(h, until)
    rows = [(r, t) for r, t in fc.dataset_with_targets(h, keys, until) if r.x is not None]
    bases = sorted({r.base for r, _ in rows})[-days:]
    out = []
    for i in range(0, len(bases), every):
        part = set(bases[i:i + every])
        train = [r for r, t in rows if t <= bases[i]]
        if len(train) < fc.MIN_TRAIN_ROWS:
            continue
        p = fc.fit_ridge([r.x for r in train], [r.y for r in train])  # type: ignore[misc]
        out += [(r.base, r.key, r.y, fc.predict_ridge(p, r.x), r.m7) for r, _ in rows if r.base in part]  # type: ignore[arg-type]
    return out


def report(h: History, days: int = 18, every: int = 3) -> str:
    res = walk(h, days, every)
    if not res:
        return "견줄 자료가 모자랍니다."
    shown = set(fc.forecast_items(h, h.days[-1]))
    lines = [f"기준일 {res[0][0]} ~ {res[-1][0]} · {len({r[0] for r in res})}일"]
    for name, sel in (("예측 품목", [r for r in res if r[1] in shown]), ("학습 품목 전체", res)):
        if not sel:
            continue
        err = lambda f: sum(f(r) for r in sel) / len(sel)  # noqa: E731
        naive, model = err(lambda r: fc.ape(0.0, r[2])), err(lambda r: fc.ape(r[3], r[2]))
        mean = err(lambda r: fc.ape(r[4] or 0.0, r[2]))
        day: dict[str, list[float]] = {}
        for b, _, y, yh, _ in sel:
            day.setdefault(b, []).append(fc.ape(0.0, y) - fc.ape(yh, y))
        dm = [sum(v) / len(v) for v in day.values()]
        mu = sum(dm) / len(dm)
        sd = math.sqrt(sum((x - mu) ** 2 for x in dm) / (len(dm) - 1)) if len(dm) > 1 else 0.0
        t = f" · 날짜별 t {mu / (sd / math.sqrt(len(dm))):.1f}" if sd else ""
        lines.append(f"{name} {len(sel):,}건: 학습 모델 {model:.2%} · 어제 값 그대로 {naive:.2%} · 7일 평균 {mean:.2%} "
                     f"→ 어제 값보다 {1 - model / naive:+.1%}{t} · 나은 날 {sum(x > 0 for x in dm)}/{len(dm)}")
    return "\n".join(lines)
