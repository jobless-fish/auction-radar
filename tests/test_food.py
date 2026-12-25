"""고기·수산물: 번호로 이어받기, 지난날 채우기, 등급 묶기, 유찰, 조사가격 비교, 채소 수집과의 분리. 값은 모두 지어낸 것이다."""

import json
from dataclasses import replace
from datetime import datetime

import pytest

from auctionradar import food
from auctionradar.collect import Collector, make_client, make_ekape
from auctionradar.ops import _param_text, snapshot as ops_snapshot
from auctionradar.runner import Runner, load_status
from auctionradar.site import export_site
from auctionradar.timeutil import KST, shift_day
from conftest import KEY, carcass, ekape_xml, survey, trade

DAY = "2026-12-16"  # 수요일


@pytest.fixture
def small(settings):
    return replace(settings, meat_poll_size=3, meat_page_size=4, meat_backfill_days=3)


def collector(fake, conn, s, clock):
    client = make_client(KEY, conn, s, transport=fake.transport(), sleep=lambda x: None, now=clock)
    return Collector(conn, client, s, clock, make_ekape(KEY, conn, s, transport=fake.transport(), now=clock))


def meat_calls(fake, kind="cattle", day=DAY):
    return [(q["startNo"], q["endNo"]) for p, q in fake.calls if p.endswith(f"/liveauct/{kind}") and q["auctDate"] == day.replace("-", "")]


def item(snap, key):
    return next(i for i in snap["meat"]["items"] if i["key"] == key)


def test_polls_newest_first_and_stops_at_known(fake, conn, small, clock):
    rows = fake.meat[("cattle", DAY)] = [carcass(i, f"10{i:02d}", 20000 + i) for i in range(10)]
    c = collector(fake, conn, small, clock)
    assert "소 새 낙찰 10/오늘 10 (전체 맞춤)" in c.food.poll_meat()
    assert meat_calls(fake) == [("1", "4"), ("5", "8"), ("9", "12"), ("11", "14")]  # 받은 만큼 나아가 빈 쪽에서 끝

    fake.calls.clear()
    rows += [carcass(10 + i, f"11{i:02d}", 21000) for i in range(4)]
    clock.t += 180
    assert "소 새 낙찰 4/오늘 14" in c.food.poll_meat()
    assert meat_calls(fake) == [("1", "3"), ("4", "6")]  # 둘째 쪽에 이미 가진 낙찰이 있어 멈춘다

    # 늦게 끼어든 낙찰은 증분이 놓치고, 전체 맞춤이 채운다
    rows.insert(2, carcass(99, "1002", 19000))
    clock.t += 180
    c.food.poll_meat()
    assert conn.execute("SELECT COUNT(*) FROM meat_trades WHERE trd_date = ?", (DAY,)).fetchone()[0] == 14
    clock.t += small.meat_resync_every_s
    c.food.poll_meat()
    assert conn.execute("SELECT COUNT(*) FROM meat_trades WHERE trd_date = ?", (DAY,)).fetchone()[0] == 15


def test_server_cap_smaller_than_asked_still_gets_all(fake, conn, small, clock):
    fake.meat[("pig", DAY)] = [carcass(i, "0900", 5000, kind="pig", grade="1", weight=88) for i in range(9)]
    fake.meat_cap = 2
    collector(fake, conn, small, clock).food.poll_meat()
    assert conn.execute("SELECT COUNT(*) FROM meat_trades WHERE kind = 'pig'").fetchone()[0] == 9


def test_range_ignored_by_server_does_not_loop(fake, conn, small, clock):
    same = ekape_xml([carcass(i, "0900", 5000) for i in range(4)])
    fake.meat_error = same  # 번호 범위를 무시하고 늘 같은 쪽을 준다
    collector(fake, conn, small, clock).food.poll_meat()
    assert len(meat_calls(fake)) == 2


def test_other_days_rows_are_not_mixed_in(fake, conn, small, clock):
    fake.meat[("cattle", "2026-12-15")] = [carcass(1, "1000", 20000, day=DAY)]  # 지난날을 물었는데 오늘 것을 준다
    collector(fake, conn, small, clock).food.poll_meat()
    assert conn.execute("SELECT COUNT(*) FROM meat_trades").fetchone()[0] == 0


def test_backfills_one_past_day_per_run_then_stops(fake, conn, small, clock):
    for b in (1, 2, 3):
        fake.meat[("cattle", shift_day(DAY, -b))] = [carcass(i, "1000", 20000, day=shift_day(DAY, -b)) for i in range(5)]
    c = collector(fake, conn, small, clock)
    clock.t = datetime(2026, 12, 16, 20, 0, tzinfo=KST).timestamp()  # 경매 시간 밖에도 지난날은 채운다
    texts = [c.food.poll_meat() for _ in range(4)]
    assert [[p for p in t.split(" · ") if p.startswith("지난날 12")] for t in texts] == [["지난날 12-15 5마리 채움"], ["지난날 12-14 5마리 채움"], ["지난날 12-13 5마리 채움"], []]
    assert not meat_calls(fake)  # 오늘 것은 부르지 않는다
    n = len(fake.calls)
    c.food.poll_meat()
    assert len(fake.calls) == n


def test_meat_prices_by_grade_weighted_and_unsold_skipped(fake, conn, small, clock):
    for b in range(1, 8):
        d = shift_day(DAY, -b)
        fake.meat[("cattle", d)] = [carcass(i, "1000", 20000, day=d) for i in range(6)]
    fake.meat[("cattle", DAY)] = [carcass(i, "1010", 24000, weight=400) for i in range(5)] + [
        carcass(20, "1030", 12000, grade="3C", weight=200), carcass(21, "1031", 0), carcass(22, "1032", 13000, breed="육우", grade="2A")]
    fake.meat[("pig", DAY)] = [carcass(i, "1100", 5000, kind="pig", grade="1", weight=90) for i in range(5)] + [
        carcass(30, "1101", 1000, kind="pig", grade="등외", weight=90), carcass(31, "1102", 9000, kind="pig", grade="1", weight=90, skin="N")]
    c = collector(fake, conn, replace(small, meat_backfill_days=7), clock)
    for _ in range(7):
        c.food.poll_meat()
    s = food.snapshot(conn, int(clock.t))
    han = item(s, "meat:hanwoo")
    assert han["today"]["n"] == 6 and han["today"]["price"] == round((24000 * 2000 + 12000 * 200) / 2200, 1)  # 무게로 가중, 유찰은 뺌
    assert han["usual"] == {"price": 20000, "days": 7, "from": "2026-12-09", "to": "2026-12-15"}
    assert item(s, "meat:hanwoo-1p")["change"] == 0.2 and item(s, "meat:hanwoo-1p")["level"] == "spike_up"
    assert item(s, "meat:hanwoo-3")["today"]["n"] == 1 and item(s, "meat:hanwoo-3")["level"] == "no_usual"
    assert item(s, "meat:yukwoo")["today"]["price"] == 13000
    assert item(s, "meat:pig")["today"] == {**item(s, "meat:pig-1")["today"], "price": 5000, "n": 5}  # 등외와 박피는 빠진다
    assert s["meat"]["day"]["unsold"] == 1 and s["meat"]["day"]["cattle"] == 8 and s["meat"]["day"]["state"] == "잠시 쉼"
    assert [b["n"] for b in han["flow"]] == [5, 1] and han["volume"]["done"] is False
    h = food.headline(s)
    assert [i["label"] for i in h["meat"]] == ["한우 전체", "한우 1+등급", "한우 3등급", "육우 전체", "돼지 전체", "돼지 1등급"]


def test_price_correction_updates_row(fake, conn, small, clock):
    fake.meat[("cattle", DAY)] = [carcass(1, "1010", 24000)]
    c = collector(fake, conn, small, clock)
    c.food.poll_meat()
    fake.meat[("cattle", DAY)] = [carcass(1, "1010", 25000)]
    clock.t += 180
    c.food.poll_meat()
    assert item(food.snapshot(conn, int(clock.t)), "meat:hanwoo")["today"]["price"] == 25000


@pytest.mark.parametrize("raw,want", [("1++A", "1++"), ("1+C", "1+"), ("2B", "2"), ("1", "1"), ("등외", "등외"), ("", ""), (None, "")])
def test_grade(raw, want):
    assert food.grade_of(raw) == want


def test_survey_compares_with_week_ago_and_prefers_wholesale(fake, conn, small, clock):
    fake.recent = [
        survey("굴", 13140, ww1=10000),
        survey("고등어", 5000, ww1=5000, unit="마리", size="10", vrty="생선"), survey("고등어", 900, ww1=900, se="01", unit="마리", vrty="생선"),
        survey("전복", 30000, ww1=40000, unit="kg", size="5"),
        survey("갈치", 1000, ww1=None),
        survey("닭", 6000, ww1=6000, ctgry="500", se="01"),
        survey("배추", 3000, ww1=3000, ctgry="200"),
    ]
    assert collector(fake, conn, small, clock).food.poll_survey() == "조사일 12-15 · 농산물 1 · 수산물 5 · 축산물 1"
    s = food.snapshot(conn, int(clock.t))
    by = {i["label"].split()[0]: i for i in s["fish"]["items"]}
    assert set(by) == {"굴", "고등어", "전복", "갈치"}
    assert by["굴"]["change"] == 0.314 and by["굴"]["level"] == "spike_up" and by["굴"]["ago"]["yy1"] is None  # 0은 '없음'
    assert by["고등어"]["basis"] == "10마리" and by["고등어"]["se"] == "중도매" and by["고등어"]["others"] == [{"se": "소매", "price": 900.0, "basis": "마리", "change": 0.0}]
    assert by["전복"]["today"]["price"] == 6000 and by["전복"]["basis"] == "kg"
    assert by["갈치"]["change"] is None and by["갈치"]["level"] == "no_usual"
    assert s["fish"]["day"] == "2026-12-15" and s["fish"]["up"] and s["fish"]["down"]
    assert [i["label"] for i in s["meat"]["survey"]["items"]] == ["닭 국산(냉장)"]


def test_key_problem_in_meat_does_not_stop_vegetables(fake, conn, small, clock):
    fake.realtime[DAY] = [trade(i) for i in range(5)]
    fake.meat_error = ekape_xml([], "99", "등록되지 않은 서비스키")
    r = Runner(conn, collector(fake, conn, small, clock), small, now=clock)
    r.step()
    jobs = {j["name"]: j for j in load_status(conn)["jobs"]}
    assert jobs["meat"]["streak"] == 1 and jobs["meat"]["next_at"] == clock.t + small.auth_hold_s
    assert jobs["realtime"]["streak"] == 0 and r.hold_until == 0
    clock.t += small.poll_every_s
    r.step()
    assert load_status(conn)["jobs"][1]["last_ok_at"] == clock.t


def test_budget_stops_meat_until_next_day(fake, conn, small, clock):
    s = replace(small, meat_daily_budget=3)
    fake.meat[("cattle", DAY)] = [carcass(i, "1000", 20000) for i in range(20)]
    r = Runner(conn, collector(fake, conn, s, clock), s, now=clock)
    r.step()
    assert sum("/liveauct/" in p for p, _ in fake.calls) == 3
    assert "다음 날까지 쉼" in next(j for j in r.jobs if j.name == "meat").hold


def test_site_and_ops_carry_food_without_key(fake, conn, small, clock, tmp_path):
    fake.meat[("cattle", DAY)] = [carcass(i, "1000", 20000) for i in range(6)]
    fake.recent = [survey("굴", 13140, ww1=10000)]
    Runner(conn, collector(fake, conn, small, clock), small, now=clock).step()
    export_site(conn, tmp_path / "s", int(clock.t), small)
    pr = json.loads((tmp_path / "s/data/prices.json").read_text())
    hm = json.loads((tmp_path / "s/data/home.json").read_text())
    assert pr["food"]["meat"]["day"]["cattle"] == 6 and hm["food"]["fish"][0]["label"].startswith("굴")
    ops = ops_snapshot(conn, int(clock.t), small)
    api = {a["api"]: a for a in ops["apis"]}
    assert api["meat"]["calls"] >= 2 and api["meat"]["budget"] == small.meat_daily_budget and api["survey"]["calls"] == 1
    assert _param_text("meat.cattle", json.dumps({"auctDate": "20261216", "startNo": "1", "endNo": "4"})) == "2026-12-16 · 소 · 1~4번"
    for f in (tmp_path / "s").rglob("*"):
        assert not f.is_file() or KEY not in f.read_text(errors="ignore")


def test_empty_food_renders(conn, clock):
    s = food.snapshot(conn, int(clock.t))
    assert s["fish"]["items"] == [] and s["meat"]["day"]["date"] is None
    assert all(i["level"] == "no_today" for i in s["meat"]["items"]) and food.headline(s)["meat"] == []


def test_brief_line_names_only_comparable(fake, conn, small, clock):
    assert food.brief(food.snapshot(conn, int(clock.t))) == ""
    fake_items = [{"key": "meat:hanwoo", "change": 0.0312}, {"key": "meat:pig", "change": None}, {"key": "meat:yukwoo", "change": 0.5}]
    assert food.brief({"meat": {"items": fake_items}}) == "한우 +3.1%"


def test_backfill_leaves_budget_for_live(fake, conn, small, clock):
    fake.meat[("cattle", "2026-12-15")] = [carcass(i, "1000", 20000, day="2026-12-15") for i in range(5)]
    c = collector(fake, conn, replace(small, meat_daily_budget=200), clock)
    clock.t = datetime(2026, 12, 16, 9, 0, tzinfo=KST).timestamp()
    assert "지난날 12" not in c.food.poll_meat()  # 아침: 남은 실시간 몫이 더 크다
    clock.t = datetime(2026, 12, 16, 19, 0, tzinfo=KST).timestamp()
    assert "지난날 12-15 5마리 채움" in c.food.poll_meat()


def test_heavy_day_never_runs_out(fake, conn, small, clock):
    """소 4,300마리를 10마리씩만 주는 날에도, 하루 900번으로 경매가 끝날 때까지 멈추지 않는다."""
    s = replace(small, meat_page_size=1000, meat_poll_size=200, meat_backfill_days=30)
    fake.meat_cap = {"cattle": 10}
    for b in range(1, 4):
        d = shift_day(DAY, -b)
        fake.meat[("cattle", d)] = [carcass(i, "1000", 20000, day=d) for i in range(4300)]
        conn.execute("INSERT INTO meat_state VALUES (?, 'cattle', 4300, 0, NULL, 0)", (d,))
        fake.meat[("pig", d)] = [carcass(i, "1000", 5000, day=d, kind="pig", grade="1", weight=90) for i in range(100)]
    conn.execute("INSERT INTO meta (k, v) VALUES ('meat_cap_cattle', '10')")
    start = datetime(2026, 12, 16, 0, 5, tzinfo=KST).timestamp()
    opens, shuts, end = start + 8.5 * 3600, start + 15 * 3600, start + 23.8 * 3600
    clock.t = start
    r = Runner(conn, collector(fake, conn, s, clock), s, now=clock)
    meat = next(j for j in r.jobs if j.name == "meat")
    rows = fake.meat[("cattle", DAY)] = []
    gaps, before7, last = [], None, start
    while clock.t < end:
        want = int(4300 * min(1.0, max(0.0, (clock.t - opens) / (shuts - opens))))
        rows.extend(carcass(i, "1000", 20000) for i in range(len(rows), want))
        r.run_job(meat)
        assert meat.streak == 0, meat.last_error
        gaps.append(clock.t - last)
        last = clock.t
        if clock.t < start + 6.9 * 3600:
            before7 = r.col.food._used()
        clock.t = max(meat.next_at, clock.t + 60)
    assert max(gaps) <= 8 * 60  # 가장 길어도 8분 안에 다시 본다
    assert 0 < before7 <= 90 and r.col.food._used() < 900
    assert conn.execute("SELECT rows, closed FROM meat_state WHERE trd_date = ? AND kind = 'cattle'", (DAY,)).fetchone()[:] == (4300, 1)
    print(before7, r.col.food._used(), max(gaps))


def test_small_cattle_pages_tail_check_and_official_history(fake, conn, small, clock):
    """소가 10마리씩만 올 때처럼: 낮에는 증분만, 17시 뒤 끝 번호와 견줘 닫고, 지난날은 평가원의 하루 평균으로."""
    s = replace(small, meat_page_size=1000, meat_poll_size=200, meat_backfill_days=4)
    fake.meat_cap = {"cattle": 2}
    clock.t = datetime(2026, 12, 16, 11, 0, tzinfo=KST).timestamp()
    rows = fake.meat[("cattle", DAY)] = [carcass(i, f"10{i:02d}", 22000) for i in range(9)]
    for b in range(1, 5):
        d = shift_day(DAY, -b)
        fake.meat[("pig", d)] = [carcass(i, "0900", 5000, day=d, kind="pig", grade="1", weight=90) for i in range(6)]
        fake.meat_summary[d] = [
            {"abattNm": "가", "auctDate": d.replace("-", "."), "hanwooAuctAmt": "20000", "hanwooAuctCnt": "30", "yukwooAuctAmt": "0", "yukwooAuctCnt": "0"},
            {"abattNm": "나", "auctDate": d.replace("-", "."), "hanwooAuctAmt": "24000", "hanwooAuctCnt": "10", "yukwooAuctAmt": "12,000", "yukwooAuctCnt": "0", "yukwooAuctexpectCnt": "7"}]
    c = collector(fake, conn, s, clock)
    c.food.poll_meat()  # 첫 수집은 끝까지, 이때 상한을 알아챈다
    assert c.food._small_pages("cattle") and not c.food._small_pages("pig")
    clock.t += s.meat_resync_every_s + 60
    fake.calls.clear()
    c.food.poll_meat()
    assert len(meat_calls(fake)) == 1  # 두 시간이 지나도 소는 전체를 다시 받지 않는다
    rows.insert(0, carcass(50, "0959", 22000))  # 가장 이른 낙찰이 늦게 들어왔다
    fake.calls.clear()
    clock.t = datetime(2026, 12, 16, 17, 1, tzinfo=KST).timestamp()
    c.food.poll_meat()
    assert conn.execute("SELECT rows, closed FROM meat_state WHERE trd_date = ? AND kind = 'cattle'", (DAY,)).fetchone()[:] == (10, 1)
    assert meat_calls(fake) == [("1", "200"), ("10", "209"), ("11", "210")]  # 전체를 다시 받지 않는다
    fake.calls.clear()
    assert "소 마감 10" in c.food.poll_meat() and not meat_calls(fake)
    c.food.poll_meat()
    assert not any(p.endswith("/liveauct/cattle") for p, _ in fake.calls)
    snap = food.snapshot(conn, int(clock.t))
    han = item(snap, "meat:hanwoo")
    assert han["usual"]["price"] == 21000 and han["usual"]["days"] == 4 and {p["src"] for p in han["series"]} == {"official", "live"}
    assert item(snap, "meat:yukwoo")["usual"]["price"] == 12000
    assert item(snap, "meat:hanwoo-1p")["usual"] is None and item(snap, "meat:pig")["usual"]["price"] == 5000


def test_half_collected_past_day_is_not_used(fake, conn, small, clock):
    """중간에 끊겨 끝까지 못 받은 날은 평소 계산에 쓰지 않고 다시 채운다."""
    conn.execute("INSERT INTO meat_daily VALUES ('2026-12-15', 'cattle', 'meat:hanwoo', 9e9, 1e5, 500)")
    conn.execute("INSERT INTO meat_state VALUES ('2026-12-15', 'cattle', 500, 0, NULL, 1)")
    assert item(food.snapshot(conn, int(clock.t)), "meat:hanwoo")["series"] == []
    fake.meat[("cattle", "2026-12-15")] = [carcass(i, "1000", 20000, day="2026-12-15") for i in range(6)]
    collector(fake, conn, small, clock).food.poll_meat()
    assert [p["p"] for p in item(food.snapshot(conn, int(clock.t)), "meat:hanwoo")["series"]] == [20000]


def test_interrupted_first_pass_resumes_from_tail(fake, conn, small, clock):
    """처음 받다 끊기면(예산·오류) 이른 낙찰이 빈다. 다음에는 가진 수 다음 번호부터 메운다."""
    fake.meat_cap = {"cattle": 2}
    rows = fake.meat[("cattle", DAY)] = [carcass(i, f"10{i:02d}", 22000) for i in range(12)]
    s = replace(small, meat_page_size=1000, meat_poll_size=200)
    c = collector(fake, conn, replace(s, meat_daily_budget=3), clock)
    with pytest.raises(Exception, match="예산"):
        c.food.poll_meat()
    c = collector(fake, conn, s, clock)
    rows.append(carcass(12, "1030", 22000))
    c.food.poll_meat()  # 상태가 아직 없으니 다시 끝까지
    conn.execute("DELETE FROM meat_trades WHERE at < ?", (int(datetime(2026, 12, 16, 10, 5, tzinfo=KST).timestamp()),))
    conn.execute("UPDATE meat_state SET last_full_at = NULL")
    fake.calls.clear()
    clock.t += 180
    c.food.poll_meat()
    assert meat_calls(fake) == [("1", "200"), ("9", "208"), ("11", "210"), ("13", "212"), ("14", "213")]
    assert conn.execute("SELECT rows, last_full_at FROM meat_state WHERE kind = 'cattle' AND trd_date = ?", (DAY,)).fetchone()[:] == (13, clock.t)


def test_hole_in_the_middle_is_not_called_whole(fake, conn, small, clock):
    fake.meat_cap = {"cattle": 2}
    fake.meat[("cattle", DAY)] = [carcass(i, f"10{i:02d}", 22000) for i in range(12)]
    s = replace(small, meat_page_size=1000, meat_poll_size=200)
    c = collector(fake, conn, s, clock)
    c.food.poll_meat()
    conn.execute("DELETE FROM meat_trades WHERE id LIKE '%|5' OR id LIKE '%|6'")
    clock.t = datetime(2026, 12, 16, 17, 1, tzinfo=KST).timestamp()
    c.food.poll_meat()
    assert conn.execute("SELECT closed, last_full_at FROM meat_state WHERE kind = 'cattle' AND trd_date = ?", (DAY,)).fetchone()[:] == (0, None)


def test_same_name_items_carry_size_in_hangul(fake, conn, small, clock):
    fake.recent = [survey("갈치", 29000, ww1=29000, grd="01", grd_nm="大"), survey("갈치", 24000, ww1=24000, grd="02", grd_nm="中")]
    collector(fake, conn, small, clock).food.poll_survey()
    assert sorted(i["label"] for i in food.snapshot(conn, int(clock.t))["fish"]["items"]) == ["갈치 국산(냉장) 대", "갈치 국산(냉장) 중"]


def test_farm_survey_joins_auction_items(fake, conn, small, clock):
    fake.recent = [
        survey("배추", 3000, ww1=2000, ctgry="200", vrty="봄"), survey("배추", 5000, ww1=5000, ctgry="200", vrty="봄", se="01", unit="포기"),
        survey("파", 2500, ctgry="200", vrty="대파"), survey("파", 2600, ctgry="200", vrty="쪽파", code="파2"), survey("깐마늘(국산)", 9000, ctgry="200", vrty="깐마늘(국산)"),
        survey("피망", 7000, ctgry="200", vrty="청"), survey("건고추", 15000, ctgry="200", vrty="화건"),
        survey("쌀", 60000, ctgry="100", vrty="20kg", size="20"), survey("바나나", 3000, ctgry="400", vrty="수입"),
    ]
    collector(fake, conn, small, clock).food.poll_survey()
    items = [{"key": k, "label": n} for k, n in (("w:배추", "배추"), ("w:대파", "대파"), ("g:쪽파", "쪽파"), ("w:마늘", "마늘"), ("g:피망(단고추)", "피망(단고추)"))]
    alone = food.attach_survey(items, food.snapshot(conn, int(clock.t))["farm"])
    assert all(len(i["survey"]) == 1 for i in items)
    assert items[0]["survey"][0]["rows"] == [{"se": "중도매", "price": 3000.0, "basis": "kg", "change": 0.5}, {"se": "소매", "price": 5000.0, "basis": "포기", "change": 0.0}]
    assert {(i["name"], i["field"], i["mid"]) for i in alone} == {("건고추", "veg", "채소류"), ("쌀", "etc", "식량작물"), ("바나나", "fruit", "과일류")}


def test_farm_survey_is_not_joined_by_variety_name_alone(fake, conn, small, clock):
    fake.recent = [
        survey("고구마", 3462, ctgry="200", vrty="밤"), survey("붉은고추", 6028, ctgry="200", vrty="붉은고추"),
        survey("풋고추", 12950, ctgry="200", vrty="꽈리고추"), survey("배추", 7115, ctgry="200", vrty="월동", unit="kg(그물망 3포기)", size="10"),
    ]
    collector(fake, conn, small, clock).food.poll_survey()
    items = [{"key": f"g:{n}", "label": n} for n in ("밤", "고구마", "홍고추", "꽈리고추", "배추")]
    assert food.attach_survey(items, food.snapshot(conn, int(clock.t))["farm"]) == []
    assert [i["label"] for i in items if "survey" not in i] == ["밤"]  # 밤고구마 값이 견과 밤에 붙지 않는다
    assert [(r["price"], r["basis"]) for r in items[4]["survey"][0]["rows"]] == [(711.5, "kg")]


def test_stale_survey_is_hidden(fake, conn, small, clock):
    fake.recent = [survey("굴", 100), survey("쇠고기", 30000, ymd="20220401", ctgry="500")]
    collector(fake, conn, small, clock).food.poll_survey()
    s = food.snapshot(conn, int(clock.t))
    assert s["fish"]["items"] and s["meat"]["survey"] == {"day": None, "items": []}


def test_usual_ignores_old_and_tiny_days(conn, clock):
    """한 달 전을 먼저 채우는 동안에도, 평소는 최근 두 주의 보통 규모인 날로만 낸다."""
    for back, price, n in ((30, 90000, 3000), (29, 90000, 3000), (28, 90000, 3000), (4, 20000, 3000), (3, 21000, 3000), (2, 99999, 60)):
        conn.execute("INSERT INTO meat_official VALUES (?, 'meat:hanwoo', ?, ?)", (shift_day(DAY, -back), price, n))
    assert item(food.snapshot(conn, int(clock.t)), "meat:hanwoo")["usual"] is None
    conn.execute("INSERT INTO meat_official VALUES (?, 'meat:hanwoo', 22000, 3000)", (shift_day(DAY, -1),))
    assert item(food.snapshot(conn, int(clock.t)), "meat:hanwoo")["usual"]["price"] == 21000
