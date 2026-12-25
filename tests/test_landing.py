"""산지 위판장 활어: 횟감만, 금액 ÷ 무게, 쪽 넘기기, 다 모인 날은 다시 받지 않기. 값은 모두 지어낸 것이다."""

from dataclasses import replace

import httpx
import pytest

from auctionradar import db, landing
from auctionradar.api import ApiError
from auctionradar.collect import Collector, make_client, make_quotes
from auctionradar.ops import _param_text, snapshot as ops_snapshot
from auctionradar.runner import Runner
from auctionradar.timeutil import shift_day
from conftest import KEY, ekape_xml

DAY = "2026-12-16"


def sale(day, name, amount, kg, state="활어", place="가상수산업협동조합", no=1):
    return {"csmtDe": day.replace("-", ""), "mxtrNm": place, "prchasNo": str(no), "mprcStdCodeNm": name, "csmtQy": "10", "csmtWt": str(kg),
            "csmtUntpc": "999", "csmtAmount": str(amount), "kdfshSttusNm": state}


class Port:
    def __init__(self):
        self.calls, self.broken = [], set()

    def rows(self, day):
        if day == shift_day(DAY, -2):
            return []  # 쉬는 날
        up = 1.2 if day == DAY else 1
        out = [sale(day, "넙치", 20000 * up * 2, 2, no=i) for i in range(5)] + [sale(day, "넙치", 40000 * up * 1, 1, place="나라수산업협동조합", no=9)]
        out += [sale(day, "넙치", 5_000_000, 1, no=90), sale(day, "넙치", 30000, 0, no=91), sale(day, "넙치", 1000, 1, state="선어", no=92)]
        out += [sale(day, "대게", 30000, 1), sale(day, "기타돔류", 30000, 1), sale(day, "참돔", 6100, 1)]
        return out + [sale(day, "명태", 100, 1, state="선어", no=i) for i in range(150)]

    def __call__(self, req):
        q = dict(req.url.params)
        d = f"{q['baseDt'][:4]}-{q['baseDt'][4:6]}-{q['baseDt'][6:]}"
        self.calls.append((d, int(q["pageNo"])))
        assert q["serviceKey"] == KEY and int(q["numOfRows"]) <= 100  # 넘기면 오류 12
        if d in self.broken and q["pageNo"] == "2":
            return ekape_xml([], "30", "SERVICE_KEY_IS_NOT_REGISTERED_ERROR")
        a = (int(q["pageNo"]) - 1) * 100
        return ekape_xml(self.rows(d)[a:a + 100])


@pytest.fixture
def port():
    return Port()


def collector(conn, s, clock, port):
    t = httpx.MockTransport(port)
    return Collector(conn, make_client(KEY, conn, s, transport=t, sleep=lambda x: None, now=clock), s, clock, None, None, make_quotes(KEY, conn, s, transport=t, now=clock, group="landing"))


def test_price_is_amount_over_weight_of_sashimi_fish(conn, settings, clock, port):
    col = collector(conn, replace(settings, landing_fill_per_poll=20), clock, port)
    col.landing.poll()
    got = {i["name"]: i for i in landing.snapshot(conn, int(clock.t))["items"]}
    assert set(got) == {"넙치", "참돔"}  # 대게·기타·선어는 뺀다
    f = got["넙치"]
    assert (f["today"], f["kg"]) == ({"price": 26181.8, "n": 6}, 11)  # (2만×10 + 4만) ÷ 11 × 1.2. 한 건에 500만 원은 무게를 잘못 적은 것
    assert (f["ago"]["usual"], f["change"], f["level"], f["vs"]) == (21818.2, 0.2, "spike_up", "usual")
    assert [o["se"] for o in f["others"]] == ["가상수협 (5건)", "나라수협 (1건)"]
    assert got["참돔"]["level"] == "no_usual"  # 하루 한 건뿐이면 평소도 판정도 내지 않는다


def test_settled_days_are_not_asked_again(conn, settings, clock, port):
    col = collector(conn, replace(settings, landing_fill_per_poll=3), clock, port)
    col.landing.poll()
    days = [d for d, p in port.calls if p == 1]
    assert days == [DAY, *(shift_day(DAY, -b) for b in (1, 2, 3))]
    port.calls.clear()
    clock.t += settings.landing_every_s
    col.landing.poll()
    asked = {d for d, _ in port.calls}
    assert shift_day(DAY, -2) not in asked and shift_day(DAY, -4) in asked


def test_broken_day_keeps_the_old_rows(conn, settings, clock, port):
    col = collector(conn, settings, clock, port)
    col.landing.poll()
    before = landing.snapshot(conn, int(clock.t))
    port.broken = {DAY, shift_day(DAY, 1)}
    with pytest.raises(ApiError):
        col.landing.poll()
    assert landing.snapshot(conn, int(clock.t)) == before


def test_has_its_own_budget_and_old_fish_disappear(conn, settings, clock, port):
    s = replace(settings, landing_daily_budget=6)
    r = Runner(conn, collector(conn, s, clock, port), s, now=clock)
    r.step()
    assert db.used_today(conn, "landing", int(clock.t)) <= 6 and db.used_today(conn, "quote", int(clock.t)) == 0
    api = {a["api"]: a for a in ops_snapshot(conn, int(clock.t), s)["apis"]}
    assert api["landing"]["budget"] == 6
    assert _param_text("landing.landing", '{"baseDt": "20261216", "pageNo": "2"}') == "20261216 · 2쪽"
    assert landing.snapshot(conn, int(clock.t) + 30 * 86400) == {"day": None, "items": []}
