"""화면을 정적 파일로 만든다 (상시 서버에서 Caddy가 내려 준다).

- index.html: 한눈에 보기 (data/home.json, 아래 화면들의 값을 옮겨 담은 것)
- prices.html: 오늘 시세 (data/prices.json은 목록, 품목 하나의 흐름·시장·조사가격은 data/item/*.json)
- forecast.html: 예측·채점 (data/forecast.json)
- orders.html: 발주(가상 식당 체인, 읽기 전용) (data/orders.json)
- explain.html: Claude 해설(근거 숫자·검증·발주 초안) (data/explain.json)
- admin/index.html: 발주 승인(관리자). 웹 서버가 비밀번호로 막고, 데이터와 결정은 승인 서버(api/)가 맡는다
- sql.html: SQL 분석 (data/sql.json, 쿼리는 sql/*.sql)
- ops.html: 수집 운영 (data/ops.json, 거래 단위 점검은 data/units.json, 예측 시험용 지난 자료는 data/history.json)

파이썬 프로그램을 밖에 열지 않는다. 1분마다 DB를 읽어 JSON을 굳히고, 화면(js)이 그것을 그린다.
옆 폴더에 다 만든 뒤 링크만 바꿔 끼워(publish_site) 웹 서버가 반쯤 만든 폴더를 내보내지 않게 한다.
인증키는 이 파일들에 들어가지 않는다(호출 기록에도 키는 없다).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from .config import Settings
from . import advice, analysis, explain, food, forecast, history, home, orders, prices, trend, units
from .ops import snapshot

STATIC_DIR = Path(__file__).parent / "static"
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; "
       "font-src 'self'; base-uri 'none'; form-action 'none'")
PAGES = ("index.html", "prices.html", "forecast.html", "orders.html", "explain.html", "ops.html", "sql.html")
ADMIN_PAGE = "admin/index.html"
# 발주 화면을 첫 화면·탭·해설에 드러낼지. 끄면 링크와 문구만 빠진다(제안 계산, 관리자 승인 화면, orders.html 주소는 그대로).
SHOW_ORDERS = False
# 첫 화면의 '문제와 제안' 묶음과 가상 메뉴 원가 칸. 급등 품목은 시세 화면에서, 활용 사례는 ? 창에서 보이므로 뺐다
SHOW_ADVICE = False
ADVICE_ONLY = re.compile(r"<!--advice-->(.*?)<!--/advice-->", re.S)
ORDERS_ONLY = re.compile(r"<!--orders-->(.*?)<!--/orders-->", re.S)  # HTML에서 발주를 드러낼 때만 남기는 토막
# 관리자 화면은 발주 화면(orders.html)을 그대로 쓰고, 이 바꿈만 한다(한 벌만 고치면 되게)
ADMIN_SWAPS = (
    ("<title>auction-radar · 발주 (가상 식당 체인)</title>", "<title>auction-radar · 발주 승인 (관리자)</title>"),
    ('href="style.css"', 'href="../style.css"'),
    ('src="common.js"', 'src="../common.js"'),
    ('src="cases.js"', 'src="../cases.js"'),
    ('src="orders.js"', 'src="../orders.js"'),
    ('data-admin="0"', 'data-admin="1"'),
    ('<a class="brand" href="./"', '<a class="brand" href="../"'),
    ('<a href="./">한눈에 보기</a>', '<a href="../">한눈에 보기</a>'),
    ('<a href="prices.html">', '<a href="../prices.html">'),
    ('<a href="forecast.html">', '<a href="../forecast.html">'),
    ('<a href="orders.html" aria-current="page">발주</a>',
     '<a href="../orders.html">발주</a>\n    <a href="./" aria-current="page">승인</a>'),
    ('<a href="explain.html">', '<a href="../explain.html">'),
    ('<a href="sql.html">', '<a href="../sql.html">'),
    ('<a href="ops.html">', '<a href="../ops.html">'),
)
CASE_IMAGES = tuple(f"case-{n}.webp" for n in ("order", "biz", "growth", "md", "report", "ship"))  # ? 창의 그림
STATIC_FILES = (*CASE_IMAGES, "common.js", "cases.js", "home.js", "ops.js", "prices.js", "forecast.js", "orders.js", "explain.js", "sql.js", "style.css")

DETAIL = ("flow", "markets", "origins", "check", "survey")  # 품목을 눌러야 보이는 값. 목록 파일에서 빼 가볍게 둔다


def split_items(items: list[dict]) -> tuple[list[dict], dict[str, dict]]:
    """(목록에 둘 값, 파일 이름 → 품목 하나의 세부). 파일 이름은 키에서 정해 새로 만들어도 바뀌지 않는다."""
    rows, files = [], {}
    for i in items:
        fid = hashlib.sha256(i["key"].encode()).hexdigest()[:12]
        rows.append({k: v for k, v in i.items() if k not in DETAIL} | {"id": fid})
        files[fid] = {"key": i["key"]} | {k: i.get(k) for k in DETAIL}
    return rows, files


def page_html(cadence_s: int, name: str = "index.html") -> str:
    html = (STATIC_DIR / name).read_text(encoding="utf-8")
    html = ADVICE_ONLY.sub(r"\1" if SHOW_ADVICE else "", html)
    html = ORDERS_ONLY.sub(r"\1" if SHOW_ORDERS else "", html)
    marker = '<meta charset="utf-8">'
    if marker not in html:
        raise RuntimeError(f"{name}에 charset meta가 없습니다")
    extra = (f'\n<meta http-equiv="Content-Security-Policy" content="{CSP}">'
             '\n<meta name="referrer" content="no-referrer">'
             f'\n<meta name="ar-cadence" content="{int(cadence_s)}">')
    return html.replace(marker, marker + extra, 1)


def admin_html(cadence_s: int) -> str:
    html = page_html(cadence_s, "orders.html")
    for old, new in ADMIN_SWAPS:
        if html.count(old) != 1:
            raise RuntimeError(f"orders.html에서 관리자 화면용으로 바꿀 곳을 못 찾음: {old}")
        html = html.replace(old, new, 1)
    return html


def export_site(conn: sqlite3.Connection, out: Path, now: int, s: Settings, *, cadence_s: int = 60,
                db_path: str | None = None) -> dict[str, Any]:
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    (out / "data").mkdir(parents=True)
    data = snapshot(conn, now, s, db_path=db_path)
    data["cadence_s"] = cadence_s
    keep: dict[str, Any] = {}
    pr = prices.snapshot(conn, now, keep)
    pr["cadence_s"] = cadence_s
    pr["food"] = food.snapshot(conn, now)
    pr["food"]["farm"]["items"] = food.attach_survey(pr["items"], pr["food"]["farm"])
    pr["health"] = data["health"]  # 시세 화면 머리에도 수집 상태를 보인다
    fc = forecast.snapshot(conn, now)
    fc["cadence_s"] = cadence_s
    fc["health"] = data["health"]
    od = orders.snapshot(conn, now)
    od["cadence_s"] = cadence_s
    od["health"] = data["health"]
    ex = explain.snapshot(conn, now)  # 키는 읽지 않는다: 상태는 해설 서비스가 DB에 남긴 것을 쓴다
    ex["cadence_s"] = cadence_s
    ex["health"] = data["health"]
    sq = analysis.snapshot(conn, now)
    sq["cadence_s"] = cadence_s
    sq["health"] = data["health"]
    pr["impact"] = home.impact(pr, od)
    hm = home.snapshot(pr, od, fc, data["health"], show_orders=SHOW_ORDERS)
    hm["cadence_s"] = cadence_s
    hm["food"] = food.headline(pr["food"])
    hm["trend"] = trend.snapshot(keep, pr["food"])
    if hm["items"] and (meat := food.brief(pr["food"])):
        hm["glance"][0]["sub"] = f"{pr['summary']['compared']}품목 · {meat}"
    if not SHOW_ADVICE:
        hm["glance"] = [g for g in hm["glance"] if g["label"] != advice.MENU_COST]
        for k in ("issues", "advice"):
            hm.pop(k)
    hm["health"] = data["health"]
    pr["items"], details = split_items(pr["items"])
    (out / "data" / "item").mkdir()
    for fid, d in details.items():
        body = json.dumps(d | {"generated_at": now}, ensure_ascii=False, separators=(",", ":"))
        (out / "data" / "item" / f"{fid}.json").write_text(body, encoding="utf-8")
    sizes = {}
    for name, d in (("ops.json", data), ("prices.json", pr), ("forecast.json", fc), ("orders.json", od),
                    ("explain.json", ex), ("home.json", hm), ("units.json", units.load(conn) or {}), ("sql.json", sq)):
        body = json.dumps(d, ensure_ascii=False, separators=(",", ":"))
        (out / "data" / name).write_text(body, encoding="utf-8")
        sizes[name] = len(body.encode())
    history.place_file(conn, now, out.parent, out / "data" / "history.json")
    for name in PAGES:
        (out / name).write_text(page_html(cadence_s, name), encoding="utf-8")
    (out / "admin").mkdir()
    (out / ADMIN_PAGE).write_text(admin_html(cadence_s), encoding="utf-8")
    for name in STATIC_FILES:
        shutil.copyfile(STATIC_DIR / name, out / name)
    return {"generated_at": now, "bytes": sum(sizes.values()), "health": data["health"]["level"],
            "day": pr["day"]["date"], "spike_up": len(pr["summary"]["spike_up"]), "forecast_base": fc["base"],
            "pending": od["pending"]}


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
