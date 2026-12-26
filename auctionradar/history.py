"""예측 시험용 지난 자료: 품종별 하루 집계를 하루 한 번 파일로 낸다 (data/history.json).

예측 모델을 고칠 때 서버 밖에서 같은 자료로 여러 방법을 견주려고 쓴다. 공개 도매시장 자료를 하루 단위로 합친 값이라
개별 낙찰 기록은 들어 있지 않다. 화면을 1분마다 새로 만들어도 다시 셈하지 않게, 오늘 만든 파일이 있으면 그대로 잇는다.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from pathlib import Path

from .prices import COVER_SIDE_DAYS, coverage, item_key
from .timeutil import kst_day, shift_day

VERSION = 1
DAYS = 150  # 예측이 읽는 기간과 같다
MIN_DAYS = 20  # 이보다 적은 날에만 거래된 품종은 뺀다


def dump(conn: sqlite3.Connection, now: float) -> dict:
    """series[] = {l, m, s, basis, rows: [[날짜 번호, 출처(0 정산·1 낙찰), 금액, 물량, 행 수], …]}. 오늘은 덜 모였으니 뺀다."""
    end = kst_day(now)
    start = shift_day(end, -DAYS)
    acc: dict[tuple, list] = {}
    for d, src, l, m, s, b, amount, base, n in conn.execute(
            "SELECT trd_date, src, lclsf_nm, mclsf_nm, sclsf_nm, basis, amount, base, n FROM daily_items "
            "WHERE trd_date >= ? AND trd_date < ? ORDER BY trd_date, src", (start, end)):
        if item_key(m, s, l or ""):
            acc.setdefault((l, m, s, b), []).append((d, src, amount, base, n))
    days = sorted({r[0] for rows in acc.values() for r in rows})
    no = {d: i for i, d in enumerate(days)}
    counts = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT trd_date, src, SUM(n) FROM daily_items WHERE trd_date >= ? AND trd_date <= ? GROUP BY trd_date, src",
        (shift_day(start, -COVER_SIDE_DAYS), shift_day(end, COVER_SIDE_DAYS)))}
    return {"day": end, "version": VERSION, "days": days,
            "cover": [[d, s, v] for (d, s), v in sorted(coverage(counts).items()) if d in no],
            "series": [{"l": l, "m": m, "s": s, "basis": b,
                        "rows": [[no[d], 0 if src == "settle" else 1, round(a), round(q, 1), n] for d, src, a, q, n in rows]}
                       for (l, m, s, b), rows in sorted(acc.items()) if len({r[0] for r in rows}) >= MIN_DAYS]}


def place_file(conn: sqlite3.Connection, now: float, cache_dir: Path, dest: Path) -> int:
    """오늘 만든 파일이 있으면 그대로 잇고, 없으면 새로 만든다. 파일 크기를 돌려준다."""
    cache = cache_dir / f".history-v{VERSION}-{kst_day(now)}.json"
    if not cache.exists():
        tmp = cache.with_suffix(".tmp")
        tmp.write_text(json.dumps(dump(conn, now), ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, cache)
        for old in cache_dir.glob(".history-v*.json"):
            if old != cache:
                old.unlink(missing_ok=True)
    try:
        os.link(cache, dest)
    except OSError:
        shutil.copyfile(cache, dest)
    return dest.stat().st_size
