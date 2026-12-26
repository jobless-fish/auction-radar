"""운영 화면: 수집기 상태 판정, 화면 데이터(키 없음), 정적 파일 만들기와 바꿔 끼우기."""

import json
import re

from auctionradar import cli, db, site
from auctionradar.collect import Collector, make_client
from auctionradar.ops import health, snapshot
from auctionradar.runner import Runner
from auctionradar.site import STATIC_DIR, export_site, publish_site
from conftest import KEY, gateway_error, settle_row, trade


def runner_status(**kw):
    base = {"updated_at": 1000, "state": "ok", "message": "정상", "jobs": [{"name": "realtime", "streak": 0, "last_ok_at": 990}]}
    base.update(kw)
    return base


def test_health_levels():
    assert health(None, 1000)["level"] == "down"
    assert health(runner_status(), 1030) == {"level": "ok", "text": "정상 수집 중"}
    assert "응답 없음" in health(runner_status(), 1000 + 301)["text"]
    assert health(runner_status(state="stopped"), 1001) == {"level": "warn", "text": "수집기 다시 켜는 중 (새 버전 반영)"}
    assert health(runner_status(state="stopped"), 1200)["level"] == "down"
    spent = runner_status(state="backoff", jobs=[{"name": "meat", "label": "소·돼지 경매", "streak": 4, "last_error_kind": "budget"}])
    assert health(spent, 1001)["text"] == "소·돼지 경매: 오늘 호출 몫을 다 써 0시 5분에 이어 받음"
    assert health(runner_status(state="nokey", message="인증키가 없습니다"), 1001)["text"] == "인증키가 없습니다"
    warn = health(runner_status(state="backoff", jobs=[{"name": "realtime", "streak": 3, "last_error_kind": "upstream"}]), 1001)
    assert warn["level"] == "warn" and "3회 연속 실패" in warn["text"] and "기관 서버 무응답" in warn["text"]
    stale = health(runner_status(jobs=[{"name": "realtime", "streak": 0, "last_ok_at": 1000 - 16 * 60}]), 1001)
    assert stale["level"] == "warn" and "16분 전" in stale["text"]
    # 아직 한 번도 못 받았으면 "정상"이 아니다 (설치 직후, 기관 서버가 멈춘 동안)
    fresh = health(runner_status(state="running", jobs=[{"name": "realtime", "streak": 0, "last_ok_at": None}]), 1001)
    assert fresh == {"level": "warn", "text": "아직 실시간 경매를 한 번도 받지 못했습니다"}
    # 실시간이 아닌 작업이 실패 중이어도(작업 도중이라 state가 running이어도) 주의로 보인다
    codes = health(runner_status(state="running", jobs=[
        {"name": "codes", "label": "코드표", "streak": 1, "last_error_kind": "upstream"},
        {"name": "realtime", "streak": 0, "last_ok_at": 990},
    ]), 1001)
    assert codes == {"level": "warn", "text": "코드표 1회 연속 실패(기관 서버 무응답): 간격을 늘려 다시 시도 중"}


def collected(fake, conn, settings, clock):
    fake.realtime["2026-12-16"] = [trade(i, minute=i * 7) for i in range(30)]
    fake.settle[("2026-12-15", "110001")] = [settle_row(i) for i in range(3)]
    client = make_client(KEY, conn, settings, transport=fake.transport(), sleep=lambda s: None, now=clock)
    r = Runner(conn, Collector(conn, client, settings, clock), settings, now=clock)
    r.step()
    fake.respond_if = lambda path, q: gateway_error(5, "SERVICETIMEOUT_ERROR", 504) if path.endswith("/trades2") else None
    clock.t += settings.poll_every_s
    r.step()
    return r


def test_snapshot_numbers_and_no_key(fake, conn, settings, clock):
    collected(fake, conn, settings, clock)
    d = snapshot(conn, int(clock.t), settings)
    assert d["health"]["level"] == "warn"
    apis = {a["api"]: a for a in d["apis"]}
    assert apis["realtime"]["fail"] == 1 and apis["realtime"]["ok"] >= 1 and apis["realtime"]["budget"] == settings.daily_call_budget
    assert apis["codes"]["budget"] is None and apis["codes"]["calls"] == 8
    assert sum(h["ok"] + h["fail"] for h in d["hourly_calls"]) == sum(a["calls"] for a in d["apis"])
    assert d["trades"]["total"] == 30 and d["trades"]["items"][0] == {"item": "배추", "n": 30, "markets": 1}
    assert d["errors"][0]["err"] == "기관 서버 무응답 (05)" and d["errors"][0]["what"].startswith("2026-12-16 · ")
    rt = next(j for j in d["runner"]["jobs"] if j["name"] == "realtime")
    assert rt["last_error_code"] == "5" and rt["last_error_short"] == "기관 서버 무응답 (05)"
    assert d["health"]["text"] == "실시간 경매 1회 연속 실패(기관 서버 무응답): 간격을 늘려 다시 시도 중"
    mk = {m["code"]: m for m in d["settle"]["markets"]}
    assert d["settle"]["days"][-1] == "2026-12-15" and mk["110001"]["totals"][-1] == 3 and mk["110001"]["name"] == "서울가락"
    assert json.dumps(d, ensure_ascii=False).count(KEY) == 0


def test_export_and_swap(fake, conn, settings, clock, tmp_path):
    collected(fake, conn, settings, clock)
    out = tmp_path / "www" / "site"
    info = publish_site(conn, out, int(clock.t), settings, cadence_s=60)
    assert out.is_symlink() and info["health"] == "warn"
    for page, script in (("index.html", "home.js"), ("prices.html", "prices.js"), ("forecast.html", "forecast.js"), ("orders.html", "orders.js"),
                         ("explain.html", "explain.js"), ("ops.html", "ops.js"), ("sql.html", "sql.js")):
        html = (out / page).read_text()
        assert "Content-Security-Policy" in html and "script-src 'self'" in html and 'name="ar-cadence" content="60"' in html
        assert '<script src="common.js" defer></script>' in html and f'<script src="{script}" defer></script>' in html
        assert 'href="./"' in html and 'href="forecast.html"' in html  # 화면을 오가는 탭
        assert "<!--orders" not in html and "<!--/orders" not in html
        if page != "orders.html":
            assert "orders.html" not in html and "발주" not in html  # 숨긴 동안에는 링크도 말도 없다
        assert 'id="cases-open"' in html and 'src="cases.js"' in html  # ? 활용 사례 창
        assert 'href="ops.html"' in html and 'href="explain.html"' in html and 'href="prices.html"' in html
        assert html.index('id="updated"') < html.index('id="status"') < html.index("<main")  # 상태 글은 화면 데이터 시각 바로 아래
    # 발주 화면: 공개는 읽기만(data-admin="0"), 관리자 화면은 같은 틀에서 경로·탭만 바꾼다
    orders_html = (out / "orders.html").read_text()
    assert 'data-admin="0"' in orders_html and "가상 식당 체인" in orders_html
    admin = (out / "admin" / "index.html").read_text()
    assert 'data-admin="1"' in admin and 'src="../orders.js"' in admin and 'href="../style.css"' in admin
    assert '<a href="./" aria-current="page">승인</a>' in admin and 'href="../ops.html"' in admin and 'href="../sql.html"' in admin
    assert '<a href="../">한눈에 보기</a>' in admin and '<a href="../prices.html">오늘 시세</a>' in admin
    assert not re.search(r'href="(?!\.\./|\./")', admin)  # 관리자 화면(한 단계 아래)에 고치지 않은 링크가 남지 않는다
    assert 'href="../explain.html"' in admin and 'id="draft"' in admin  # 관리자 화면에만 '초안 넣기'가 움직인다
    assert "Content-Security-Policy" in admin and "form-action 'none'" in admin
    od = json.loads((out / "data" / "orders.json").read_text())
    assert od["fictional"] is True and od["cadence_s"] == 60 and od["health"] == data_health(out)
    assert "admin" not in od and "me" not in od  # 공개 데이터에는 관리자 표시가 없다
    ex = json.loads((out / "data" / "explain.json").read_text())
    assert ex["cadence_s"] == 60 and ex["health"] == data_health(out) and ex["current"] is None and ex["history"] == []
    assert ex["config"]["model"] == "claude-opus-5-5" and ex["metrics"]["calls"] == 0
    assert "drafts" not in ex  # 초안 넣기는 관리자 데이터(api/orders)에서만
    for name in ("common.js", "home.js", "ops.js", "prices.js", "forecast.js", "orders.js", "explain.js"):
        js = (out / name).read_text()
        assert ".innerHTML" not in js and "insertAdjacentHTML" not in js and "eval(" not in js and "document.write" not in js
    data = json.loads((out / "data" / "ops.json").read_text())
    assert data["cadence_s"] == 60 and data["today"] == "2026-12-16"
    pr = json.loads((out / "data" / "prices.json").read_text())
    assert pr["cadence_s"] == 60 and pr["health"] == data["health"] and pr["day"]["date"] == "2026-12-16"
    assert all("flow" not in i and "markets" not in i for i in pr["items"])  # 목록은 가볍게, 세부는 품목마다 따로
    cab = next(i for i in pr["items"] if i["key"] == "w:배추")
    one = json.loads((out / "data" / "item" / f"{cab['id']}.json").read_text())
    assert one["key"] == "w:배추" and one["generated_at"] == pr["generated_at"] and one["flow"] and one["markets"] and one["origins"][0]["name"] == "전남 해남"
    assert len(list((out / "data" / "item").iterdir())) == len(pr["items"])
    assert info["day"] == "2026-12-16" and info["forecast_base"] == "2026-12-16"  # 수집 루프의 예측 작업이 낸 것
    fc = json.loads((out / "data" / "forecast.json").read_text())
    assert fc["cadence_s"] == 60 and fc["health"] == data["health"] and fc["base"] == "2026-12-16"
    assert [i["label"] for i in fc["next"]] == ["배추"] and set(fc["next"][0]["preds"]) == {"naive"}  # 하루치라 7일 평균(3일 이상)은 아직 없다
    hm = json.loads((out / "data" / "home.json").read_text())
    assert {"fields", "mids", "missing"} <= hm["trend"].keys()
    assert hm["cadence_s"] == 60 and hm["health"] == data["health"] and hm["day"] == pr["day"] and hm["fictional"] is True
    first = out.resolve()
    publish_site(conn, out, int(clock.t) + 60, settings)
    assert out.resolve() != first and not first.exists()  # 지난 폴더는 지운다
    assert len([p for p in out.parent.iterdir() if p.name.startswith(".site-")]) == 1
    for f in out.parent.rglob("*"):
        if f.is_file():
            assert KEY not in f.read_text(errors="ignore")


def test_empty_db_still_renders(tmp_path, settings, clock):
    conn = db.connect(str(tmp_path / "empty.db"))
    info = export_site(conn, tmp_path / "s", int(clock.t), settings)
    assert info["health"] == "down"
    d = json.loads((tmp_path / "s" / "data" / "ops.json").read_text())
    assert d["trades"]["total"] == 0 and d["settle"]["markets"] == [] and d["runner"] is None
    pr = json.loads((tmp_path / "s" / "data" / "prices.json").read_text())
    assert pr["day"]["date"] is None and pr["summary"]["compared"] == 0
    assert [i["level"] for i in pr["items"] if i["watch"]] == ["no_today"] * 15
    fc = json.loads((tmp_path / "s" / "data" / "forecast.json").read_text())
    assert fc["base"] is None and fc["next"] == [] and fc["alarms"] == []
    od = json.loads((tmp_path / "s" / "data" / "orders.json").read_text())
    assert od["current"] == [] and od["audit"] == [] and od["verify"]["n"] == 0 and info["pending"] == 0
    assert (tmp_path / "s" / "admin" / "index.html").exists()
    hm = json.loads((tmp_path / "s" / "data" / "home.json").read_text())
    assert hm["items"] == [] and hm["approval"] is None and hm["day"]["date"] is None
    ex = json.loads((tmp_path / "s" / "data" / "explain.json").read_text())
    assert ex["state"] is None and ex["latest"] is None and ex["metrics"]["cost"] == 0


def test_pages_scroll_only_inside_sections():
    """전체 스크롤이 없으니, 카드마다 스크롤 칸이 꼭 하나 있어야 내용이 잘리지 않는다."""
    css = (STATIC_DIR / "style.css").read_text(encoding="utf-8")
    assert "height: 100dvh; overflow: hidden" in css
    pages = sorted(STATIC_DIR.glob("*.html"))
    assert len(pages) == 7
    for page in pages:
        html = page.read_text(encoding="utf-8")
        cards = re.findall(r'<article class="card[^>]*>.*?</article>', html, re.S)
        assert cards and 'data-view="' in html, page.name
        for card in cards:
            assert "data-pane=" in card.split(">", 1)[0], (page.name, card[:80])
            card = re.sub(r'<details class="pop">.*?</details>', "", card, flags=re.S)  # 눌러야 뜨는 표는 제 스크롤을 따로 갖는다
            assert len(re.findall(r'class="[^"]*\bscroll\b', card)) == 1, (page.name, card[:80])


def test_cli_site(tmp_path, clock, capsys):
    assert cli.main(["--db", str(tmp_path / "x.db"), "site", "--out", str(tmp_path / "w" / "site"), "--swap"], now=clock) == 0
    assert "상태 down" in capsys.readouterr().out
    assert (tmp_path / "w" / "site" / "data" / "ops.json").exists()


def data_health(out):
    return json.loads((out / "data" / "ops.json").read_text())["health"]


def test_orders_shown_again(monkeypatch):
    """발주를 다시 드러내면 탭과 첫 화면의 두 단계, 해설의 초안 자리가 돌아온다."""
    monkeypatch.setattr(site, "SHOW_ORDERS", True)
    monkeypatch.setattr(site, "SHOW_ADVICE", True)
    for page in ("index.html", "prices.html", "forecast.html", "explain.html", "ops.html", "sql.html"):
        html = site.page_html(60, page)
        assert '<a href="orders.html">발주</a>' in html and "<!--" not in html
    assert 'id="s-order"' in site.page_html(60, "index.html") and 'id="x-stores"' in site.page_html(60, "explain.html")


def test_advice_is_hidden_and_can_return(monkeypatch):
    """첫 화면은 시장 동향만 보인다. 스위치를 켜면 '문제와 제안' 묶음이 돌아온다."""
    html = site.page_html(60, "index.html")
    assert html.count("data-view=") == 1 and "문제와 제안" not in html and "<!--" not in html and 'id="chart-fields"' in html
    monkeypatch.setattr(site, "SHOW_ADVICE", True)
    html = site.page_html(60, "index.html")
    assert html.count("data-view=") == 2 and 'id="advice"' in html and "<!--" not in html


def test_case_images():
    """사례 창이 부르는 그림이 모두 있고, 내보내는 목록과 같다."""
    js = (site.STATIC_DIR / "cases.js").read_text(encoding="utf-8")
    used = set(re.findall(r'img: "([^"]+)"', js))
    assert used == set(site.CASE_IMAGES)
    for n in used:
        b = (site.STATIC_DIR / n).read_bytes()
        assert b[:4] == b"RIFF" and b[8:12] == b"WEBP" and 5_000 < len(b) < 200_000
