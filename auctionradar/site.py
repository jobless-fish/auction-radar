"""화면을 정적 파일로 만든다 (상시 서버에서 Caddy가 내려 준다).

- index.html: 오늘 시세 (data/prices.json)
- forecast.html: 예측·채점 (data/forecast.json)
- ops.html: 수집 운영 (data/ops.json)

파이썬 프로그램을 밖에 열지 않는다. 1분마다 DB를 읽어 JSON을 굳히고, 화면(js)이 그것을 그린다.
옆 폴더에 다 만든 뒤 링크만 바꿔 끼워(publish_site) 웹 서버가 반쯤 만든 폴더를 내보내지 않게 한다.
인증키는 이 파일들에 들어가지 않는다(호출 기록에도 키는 없다).
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from .config import Settings
from . import forecast, prices
from .ops import snapshot

STATIC_DIR = Path(__file__).parent / "static"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "font-src 'self'; base-uri 'none'; form-action 'none'")
PAGES = ("index.html", "forecast.html", "ops.html")
STATIC_FILES = ("common.js", "ops.js", "prices.js", "forecast.js", "style.css")


def page_html(cadence_s: int, name: str = "index.html") -> str:
    html = (STATIC_DIR / name).read_text(encoding="utf-8")
    marker = '<meta charset="utf-8">'
    if marker not in html:
        raise RuntimeError(f"{name}에 charset meta가 없습니다")
    extra = (f'\n<meta http-equiv="Content-Security-Policy" content="{CSP}">'
             '\n<meta name="referrer" content="no-referrer">'
             f'\n<meta name="ar-cadence" content="{int(cadence_s)}">')
    return html.replace(marker, marker + extra, 1)


def export_site(conn: sqlite3.Connection, out: Path, now: int, s: Settings, *, cadence_s: int = 60,
                db_path: str | None = None) -> dict[str, Any]:
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True)
    data = snapshot(conn, now, s, db_path=db_path)
    data["cadence_s"] = cadence_s
    pr = prices.snapshot(conn, now)
    pr["cadence_s"] = cadence_s
    pr["health"] = data["health"]  # 시세 화면 머리에도 수집 상태를 보인다
    fc = forecast.snapshot(conn, now)
    fc["cadence_s"] = cadence_s
    fc["health"] = data["health"]
    sizes = {}
    for name, d in (("ops.json", data), ("prices.json", pr), ("forecast.json", fc)):
        body = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
        (out / "data" / name).write_text(body, encoding="utf-8")
        sizes[name] = len(body.encode())
    for name in PAGES:
        (out / name).write_text(page_html(cadence_s, name), encoding="utf-8")
    for name in STATIC_FILES:
        shutil.copyfile(STATIC_DIR / name, out / name)
    return {"generated_at": now, "bytes": sum(sizes.values()), "health": data["health"]["level"],
            "day": pr["day"]["date"], "spike_up": len(pr["summary"]["spike_up"]), "forecast_base": fc["base"]}


def publish_site(conn: sqlite3.Connection, out: Path, *args: Any, **kwargs: Any) -> dict[str, Any]:
    """옆 폴더에 만든 뒤 out(심볼릭 링크)만 바꿔 끼운다. 지난 폴더는 바꾼 뒤 지운다."""
    out = Path(out)
    parent = out.parent
    parent.mkdir(parents=True, exist_ok=True)
    name = f".{out.name}-{time.time_ns()}"
    info = export_site(conn, parent / name, *args, **kwargs)
    link = parent / f"{name}.link"
    link.symlink_to(name)
    if out.is_dir() and not out.is_symlink():
        shutil.rmtree(out)
    os.replace(link, out)
    for old in parent.glob(f".{out.name}-*"):
        if old.name == name:
            continue
        if old.is_symlink() or old.is_file():
            old.unlink(missing_ok=True)
        else:
            shutil.rmtree(old, ignore_errors=True)
    return info
