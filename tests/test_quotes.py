"""닭·오리·계란과 양고기 수입 단가: 종류 가르기, 0 버리기, 1주 전·지난달 비교, 실패해도 나머지 받기. 값은 모두 지어낸 것이다."""

from dataclasses import replace

import httpx
import pytest

from auctionradar import db, food, quotes
from auctionradar.api import ApiError
from auctionradar.collect import Collector, make_client, make_quotes
from auctionradar.ops import _param_text, snapshot as ops_snapshot
from auctionradar.runner import Runner
from auctionradar.timeutil import shift_day
from conftest import KEY, ekape_xml

DAY = "2026-12-16"
ymd = lambda d: d.replace("-", "")  # noqa: E731


class Feeds:
    def __init__(self):
        self.calls, self.fail = [], set()

    def rows(self, name, q):
        days = [d for b in range(0, 420) if q["startYmd"] <= ymd(d := shift_day(DAY, -b)) <= q["endYmd"]]
        old = lambda d: d <= shift_day(DAY, -7)  # noqa: E731
        if name == "chickenDomae":
            return [{"modYmd": ymd(d), "typeName": "도체", "avg": "2000" if old(d) else "2,200", "mart": "4000", "franchise": "0", "agency": "1900"} for d in days]
        if name == "chickenSanji":
            return [{"modYmd": ymd(d), "typeName": t, "big": b, "medium": m, "small": "0"} for d in days for t, b, m in (("생체", "1300", "0"), ("위탁생체", "0", "1852"))]
        if name == "egg":
            return [{"modYmd": ymd(d), "typeName": t, "verybig": "4800", "special": p, "big": "4200", "medium": "3600", "small": "3100"} for d in days for t, p in (("산지", "4600"), ("도매", "5000"))]
        if name == "beefGrade":
            assert q["startYmd"] == q["endYmd"]  # 여러 날을 물으면 합쳐 줄 수 있다
            return [{"cutmeatName": c, "hanAvgT": p if d != DAY else "", "hanBoxCnt": "70" if d != DAY else "0"} for d in days for c, p in (("안심", "90000" if old(d) else "99,000"), ("소계", "38000"))]
        if name == "pigJejuGrade":
            return [{"gradeName": g, "totPrice": "5500", "totCnt": "100", "publicTotPrice": "5200", "blackTotPrice": "6400", "blackTotCnt": "30"} for d in days for g in ("1+", "E제외", "평균")]
        if name == "duck":
            return [{"modYmd": ymd(d), "typeName": "산지" if q["type"] == "1" else "도체", "price": "2100" if q["type"] == "1" else "3500"} for d in days]
        return []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        q, name = dict(req.url.params), req.url.path.rsplit("/", 1)[-1]
        self.calls.append((name, q))
        assert q["serviceKey"] == KEY
        if name in self.fail:
            return ekape_xml([], "30", "SERVICE_KEY_IS_NOT_REGISTERED_ERROR")
        if name != "getNitemtradeList":
            return ekape_xml(self.rows(name, q))
        assert (q["hsSgn"], q["cntyCd"]) in quotes.TRADES and int(q["endYymm"]) - int(q["strtYymm"]) < 100  # 한 번에 1년까지
        kg = "300" if q["cntyCd"] == "AU" else "100"
        out = [{"year": "총계", "hsCd": "-", "impDlr": "9", "impWgt": "9"}]
        for m, usd in (("2026.10", 10), ("2026.11", 12 if q["cntyCd"] == "AU" else 8)):
            if q["strtYymm"] <= m.replace(".", "") <= q["endYymm"]:
                out += [{"year": m, "hsCd": {"0204": "020442", "0201": "020130"}.get(q["hsSgn"], "020230"), "impDlr": str(usd * int(kg)), "impWgt": kg}]
        return ekape_xml(out)


@pytest.fixture
def feeds():
    return Feeds()


def collector(conn, s, clock, feeds):
    t = httpx.MockTransport(feeds)
    return Collector(conn, make_client(KEY, conn, s, transport=t, sleep=lambda x: None, now=clock), s, clock, None, make_quotes(KEY, conn, s, transport=t, now=clock))


def test_prices_by_type_and_against_last_week(conn, settings, clock, feeds):
    col = collector(conn, settings, clock, feeds)
    col.quotes.poll()
    got = {i["key"]: i for i in food.snapshot(conn, int(clock.t))["meat"]["quotes"]["items"]}
    ch = got["q:chicken"]
    assert (ch["today"]["price"], ch["ago"]["ww1"], ch["ago"]["yy1"], ch["change"], ch["level"]) == (2200, 2000, 2000, 0.1, "up")
    assert [o["se"] for o in ch["others"]] == ["대형마트", "대리점"]  # 0은 값이 없는 것이다
    assert (got["q:chicken-farm"]["today"]["price"], got["q:chicken-farm"]["se"]) == (1300, "산지 · 큰 닭")  # 위탁생체와 섞지 않는다
    assert (got["q:egg"]["today"]["price"], got["q:egg-wholesale"]["today"]["price"], got["q:egg"]["basis"]) == (4600, 5000, "30개")
    assert (got["q:duck"]["today"]["price"], got["q:duck-farm"]["today"]["price"]) == (3500, 2100)
    assert "q:native" not in got


def test_beef_cuts_skip_the_closed_day(conn, settings, clock, feeds):
    collector(conn, settings, clock, feeds).quotes.poll()
    got = {i["key"]: i for i in quotes.snapshot(conn, int(clock.t))["items"]}
    cut = got["q:cut:안심"]
    assert (cut["label"], cut["date"], cut["today"]["price"], cut["ago"]["ww1"], cut["change"]) == ("한우 안심", shift_day(DAY, -1), 99000, 90000, 0.1)
    assert "부분육" in cut["part"] and len([k for k in got if k.startswith("q:cut:")]) == 1  # 소계는 부위가 아니다
    assert (got["q:jeju-black"]["today"]["price"], got["q:jeju"]["today"]["price"]) == (6400, 5200)


def test_import_price_is_weighted_and_against_last_month(conn, settings, clock, feeds):
    collector(conn, settings, clock, feeds).quotes.poll()
    it = next(i for i in quotes.snapshot(conn, int(clock.t))["items"] if i["key"] == "q:020442")
    assert (it["today"]["price"], it["ago"]["mm1"], it["change"]) == (11, 10, 0.1)  # (12×300 + 8×100) ÷ 400
    assert (it["cur"], it["date"], it["vs"]) == ("달러", "2026-11-01", "mm1")
    assert [(o["se"], o["change"]) for o in it["others"]] == [("호주 (0톤)", 0.2), ("뉴질랜드 (0톤)", -0.2)]


def test_imported_beef_is_kept_apart_by_country(conn, settings, clock, feeds):
    collector(conn, settings, clock, feeds).quotes.poll()
    got = {i["key"]: i for i in quotes.snapshot(conn, int(clock.t))["items"] if i["group"] == "수입 소고기"}
    assert set(got) == {"q:020130:US", "q:020130:AU", "q:020230:US", "q:020230:AU"}
    us, au = got["q:020130:US"], got["q:020130:AU"]
    assert (us["label"], us["today"]["price"], au["today"]["price"]) == ("미국산 소고기 (냉장, 뼈 없는 것)", 8, 12)
    assert [o["price"] for o in us["others"]] == [8, 12] and us["cur"] == "달러"


def test_history_is_filled_once(conn, settings, clock, feeds):
    col = collector(conn, settings, clock, feeds)
    col.quotes.poll()
    first = len(feeds.calls)
    assert first < settings.quote_daily_budget
    clock.t += settings.quote_every_s
    col.quotes.poll()
    again = feeds.calls[first:]
    assert len([n for n, _ in again if n != "getNitemtradeList"]) <= len(quotes.FEEDS) + len(quotes.TABLES) * (quotes.TABLE_RECHECK + 2)
    assert all(q["startYmd"] >= ymd(shift_day(DAY, -15)) for n, q in again if n != "getNitemtradeList")


def test_one_refused_feed_does_not_stop_the_rest(conn, settings, clock, feeds):
    col = collector(conn, settings, clock, feeds)
    feeds.fail = {"egg"}
    assert "실패 2번(auth)" in col.quotes.poll()
    keys = {i["key"] for i in quotes.snapshot(conn, int(clock.t))["items"]}
    assert "q:chicken" in keys and "q:egg" not in keys
    feeds.fail = {"egg", "chickenDomae", "chickenSanji", "nativechichen", "duck", "getNitemtradeList", "beefGrade", "pigJejuGrade"}
    clock.t += 86400
    with pytest.raises(ApiError):
        col.quotes.poll()


def test_old_values_are_hidden(conn, settings, clock, feeds):
    collector(conn, settings, clock, feeds).quotes.poll()
    assert [i["key"] for i in quotes.snapshot(conn, int(clock.t) + 30 * 86400)["items"] if i["group"] == "양고기"] == ["q:020442"]
    assert all(i["monthly"] for i in quotes.snapshot(conn, int(clock.t) + 30 * 86400)["items"])
    assert quotes.snapshot(conn, int(clock.t) + 200 * 86400) == {"day": None, "month": None, "items": []}


def test_runs_with_its_own_budget(conn, settings, clock, feeds):
    s = replace(settings, quote_daily_budget=5)
    r = Runner(conn, collector(conn, s, clock, feeds), s, now=clock)
    r.step()
    assert "quotes" in [j.name for j in r.jobs]
    assert db.used_today(conn, "quote", int(clock.t)) == 5 and db.used_today(conn, "meat", int(clock.t)) == 0
    api = {a["api"]: a for a in ops_snapshot(conn, int(clock.t), s)["apis"]}
    assert (api["quote"]["calls"], api["quote"]["budget"]) == (5, 5)
    assert _param_text("quote.trade", '{"strtYymm": "202601", "endYymm": "202612", "cntyCd": "AU"}') == "202601~202612 · AU"


def test_new_source_is_fetched_right_after_an_update(conn, settings, clock, feeds):
    Runner(conn, collector(conn, settings, clock, feeds), settings, now=clock).step()
    due = lambda: next(j for j in Runner(conn, collector(conn, settings, clock, feeds), settings, now=clock).jobs if j.name == "quotes").next_at  # noqa: E731
    clock.t += 60
    assert due() > clock.t  # 다시 켜도 일정은 그대로 이어 간다
    conn.execute("DELETE FROM meta WHERE k LIKE 'quote_trade_0201%'")
    assert due() == 0
