"""상시 수집 루프: 작업 순서, 실패하면 간격 늘리기, 키 문제면 한 시간 쉬기, 예산 소진이면 다음 날까지, 상태 기록."""

import json
from dataclasses import replace
from datetime import datetime

from auctionradar import cli, db
from auctionradar.collect import Collector, make_client
from auctionradar.runner import Runner, load_status, next_kst_midnight, poll_days
from auctionradar.timeutil import KST
from conftest import KEY, gateway_error, settle_row, trade


def at(h: int, m: int = 0, day: int = 16) -> float:
    return datetime(2026, 12, day, h, m, tzinfo=KST).timestamp()


def make(fake, conn, settings, clock, key=KEY):
    client = make_client(key, conn, settings, transport=fake.transport(), sleep=lambda s: None, now=clock)
    return Runner(conn, Collector(conn, client, settings, clock), settings, now=clock)


def job(r, name):
    return next(j for j in r.jobs if j.name == name)


def upstream_timeout():
    return gateway_error(5, "SERVICETIMEOUT_ERROR", 504)


def test_poll_days_cover_night_auctions(settings):
    assert poll_days(at(5), settings) == ["2026-12-15", "2026-12-16"]
    assert poll_days(at(13), settings) == ["2026-12-16"]
    assert poll_days(at(20), settings) == ["2026-12-16", "2026-12-17"]


def test_first_step_runs_every_job_and_saves_status(fake, conn, settings, clock):
    fake.realtime["2026-12-16"] = [trade(i) for i in range(5)]
    fake.settle[("2026-12-15", "110001")] = [settle_row(i) for i in range(3)]
    r = make(fake, conn, settings, clock)
    delay = r.step()
    assert 1 <= delay <= 60
    st = load_status(conn)
    assert st["state"] == "ok" and st["message"] == "정상"
    jobs = {j["name"]: j for j in st["jobs"]}
    assert [j["name"] for j in st["jobs"]] == ["codes", "realtime", "settle", "survey", "rollup", "forecast", "orders", "purge"]
    assert all(j["last_ok_at"] == clock.t and j["streak"] == 0 for j in jobs.values())
    assert "새 행 5/전체 5" in jobs["realtime"]["last_result"]
    assert "최근 2일 4쌍 다시" in jobs["settle"]["last_result"]  # 시장 2곳 × 2일
    assert jobs["realtime"]["next_at"] == clock.t + settings.poll_every_s
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 5
    assert conn.execute("SELECT COUNT(*) FROM settlements").fetchone()[0] == 3
    assert KEY not in json.dumps(st)

    # 다음 차례 전에는 아무것도 부르지 않는다
    n = len(fake.calls)
    clock.t += 30
    r.step()
    assert len(fake.calls) == n


def test_upstream_timeout_doubles_interval_then_recovers(fake, conn, settings, clock):
    fake.realtime["2026-12-16"] = [trade(i) for i in range(3)]
    fake.respond_if = lambda path, q: upstream_timeout() if path.endswith("/trades2") else None
    r = make(fake, conn, settings, clock)
    t0 = clock.t
    r.step()
    rt = job(r, "realtime")
    assert rt.streak == 1 and rt.last_error_kind == "upstream" and "기관 서버 무응답" in rt.last_error
    assert rt.next_at == t0 + 240  # 120초 × 2
    assert len(fake.realtime_calls()) == 1  # 포털이 이미 60초를 기다렸으니 그 자리에서 되풀이하지 않는다
    st = load_status(conn)
    assert st["state"] == "backoff" and "실시간 경매(1회)" in st["message"]

    clock.t = t0 + 240
    r.step()
    assert rt.streak == 2 and rt.next_at == clock.t + 480

    fake.respond_if = None
    clock.t = rt.next_at
    r.step()
    assert rt.streak == 0 and rt.last_ok_at == clock.t and load_status(conn)["state"] == "ok"
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 3


def test_backoff_is_capped(fake, conn, settings, clock):
    fake.respond_if = lambda path, q: upstream_timeout() if path.endswith("/trades2") else None
    r = make(fake, conn, settings, clock)
    for _ in range(8):
        r.step()
        clock.t = job(r, "realtime").next_at
    rt = job(r, "realtime")
    assert rt.streak == 8 and rt.next_at - rt.last_run_at == settings.max_backoff_s


def test_long_jobs_retry_after_30_minutes_not_their_full_interval(fake, conn, settings, clock):
    # 코드표(하루)·정산(3시간)이 실패하면 원래 간격까지 기다리지 않고 30분 뒤 다시 보고, 1시간·2시간…으로 늘린다
    fake.respond_if = lambda path, q: upstream_timeout() if "/katCode/" in path or path.endswith("/katSale/trades") else None
    r = make(fake, conn, settings, clock)
    t0 = clock.t
    r.step()
    codes, settle = job(r, "codes"), job(r, "settle")
    assert codes.streak == 1 and codes.next_at == t0 + 1800
    assert settle.streak == 1 and settle.next_at == t0 + 1800
    clock.t = t0 + 1800
    r.step()
    assert codes.next_at == clock.t + 3600 and settle.next_at == clock.t + 3600
    for _ in range(6):
        clock.t = codes.next_at
        r.step()
    assert codes.next_at - codes.last_run_at == settings.codes_every_s  # 최대는 원래 간격
    assert settle.next_at - settle.last_run_at == settings.settle_every_s


def test_restart_keeps_schedule_and_retries_only_failing_jobs(fake, conn, settings, clock):
    fake.realtime["2026-12-16"] = [trade(i) for i in range(3)]
    fake.respond_if = lambda path, q: upstream_timeout() if path.endswith("/katSale/trades") else None
    r = make(fake, conn, settings, clock)
    r.step()
    assert job(r, "codes").streak == 0 and job(r, "settle").streak == 1

    clock.t += 300  # 자동 업데이트로 다시 시작
    r2 = make(fake, conn, settings, clock)
    codes, rt, settle = job(r2, "codes"), job(r2, "realtime"), job(r2, "settle")
    assert codes.next_at == job(r, "codes").next_at and codes.last_ok_at == job(r, "codes").last_ok_at
    assert rt.last_ok_at == job(r, "realtime").last_ok_at
    assert settle.streak == 1 and settle.next_at == 0 and settle.last_error_kind == "upstream"

    fake.respond_if = None
    n_codes = sum("/katCode/" in p for p, _ in fake.calls)
    r2.step()
    assert sum("/katCode/" in p for p, _ in fake.calls) == n_codes  # 코드표를 다시 받지 않는다
    assert settle.streak == 0 and settle.last_ok_at == clock.t  # 실패 중이던 작업은 바로 다시 본다


def test_auth_error_holds_everything_for_an_hour(fake, conn, settings, clock):
    r = make(fake, conn, settings, clock, key="unregistered")
    r.step()
    assert len(fake.calls) == 1  # 첫 요청에서 키 문제를 알고 나머지는 부르지 않는다
    assert all(j.next_at >= clock.t + settings.auth_hold_s for j in r.jobs)
    st = load_status(conn)
    assert st["state"] == "hold" and "인증키 문제" in st["message"] and st["hold_until"] == clock.t + 3600
    clock.t += 1800
    r.step()
    assert len(fake.calls) == 1
    assert "unregistered" not in json.dumps(load_status(conn))


def test_budget_exhausted_waits_until_tomorrow(fake, conn, settings, clock):
    s = replace(settings, daily_call_budget=2)
    for _ in range(2):
        db.record_call(conn, int(clock.t), "realtime", {}, None, 0, 0, 10)
    r = make(fake, conn, s, clock)
    r.step()
    rt = job(r, "realtime")
    assert rt.last_error_kind == "budget" and rt.next_at == next_kst_midnight(clock.t) + 300
    assert "다음 날까지" in rt.hold
    # 다른 API는 제 예산으로 따로 센다: 정산은 실시간 예산과 상관없이 제 몫 2회를 썼다
    assert conn.execute("SELECT COUNT(*) FROM calls WHERE api = 'settle'").fetchone()[0] == 2


def test_resync_skipped_when_budget_mostly_used(fake, conn, settings, clock):
    fake.realtime["2026-12-16"] = [trade(i) for i in range(4)]
    s = replace(settings, daily_call_budget=100, resync_every_s=60)
    r = make(fake, conn, s, clock)
    r.step()  # 처음: 전체
    for _ in range(80):
        db.record_call(conn, int(clock.t), "realtime", {}, None, 0, 0, 10)
    clock.t = job(r, "realtime").next_at  # 모자란 몫에 맞춰 늘어난 다음 차례
    r.step()
    assert "증분" in job(r, "realtime").last_result and "재동기화 건너뜀" in job(r, "realtime").last_result


def test_busy_day_stretches_interval_instead_of_stopping(fake, conn, settings, clock):
    """하루 몫이 모자라면 멈추지 않고 간격을 늘려 자정까지 간다."""
    s = replace(settings, daily_call_budget=200)
    fake.realtime["2026-12-16"] = [trade(i) for i in range(4)]
    r = make(fake, conn, s, clock)
    end = next_kst_midnight(clock.t)
    oks = []
    while clock.t < end - 60:
        r.run_job(job(r, "realtime"))
        assert job(r, "realtime").streak == 0
        oks.append(clock.t)
        clock.t = job(r, "realtime").next_at
    gaps = [b - a for a, b in zip(oks, oks[1:])]
    assert max(gaps) <= s.pace_max_s and max(gaps) > s.poll_every_s and end - oks[-1] <= s.pace_max_s
    assert "하루 몫에 맞춰" in job(r, "realtime").last_result
    used = db.used_today(conn, "realtime", int(end - 60))
    assert 150 < used < 200
    again = make(fake, conn, s, clock)  # 다시 시작해도 한 번에 드는 수를 기억한다
    r.save()
    again._restore(load_status(conn))
    assert job(again, "realtime").costs == job(r, "realtime").costs


def test_settle_backfill_waits_for_its_share(fake, conn, settings, clock):
    r = make(fake, conn, replace(settings, daily_call_budget=2400), clock)
    room = r._room("settle")
    assert 0 < room < 2400 and r._batch() == min(settings.settle_backfill_batch, room)
    for _ in range(room):
        db.record_call(conn, int(clock.t), "settle", {}, None, 0, 0, 10)
    assert r._batch() == 0


def test_no_key_waits_and_says_so(conn, settings, clock):
    r = Runner(conn, None, settings, now=clock)
    assert r.step() == 60
    st = load_status(conn)
    assert st["state"] == "nokey" and "인증키가 없습니다" in st["message"]


def test_loop_stops_on_signal_and_marks_stopped(fake, conn, settings, clock):
    r = make(fake, conn, settings, clock)
    waits = []

    def wait(sec):
        waits.append(sec)
        return len(waits) >= 2

    r.loop(wait)
    assert len(waits) == 2 and load_status(conn)["state"] == "stopped"


def test_cli_run_once(fake, tmp_path, clock, monkeypatch):
    fake.realtime["2026-12-16"] = [trade(i) for i in range(2)]
    monkeypatch.setenv("DATA_GO_KR_KEY", KEY)
    path = tmp_path / "r.db"
    assert cli.main(["--db", str(path), "run", "--once"], transport=fake.transport(), now=clock, sleep=lambda s: None) == 0
    conn = db.connect(str(path))
    st = load_status(conn)
    assert st["state"] == "stopped" and all(j["streak"] == 0 for j in st["jobs"])
    assert conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0] == 2


def test_cli_run_without_key_keeps_waiting(tmp_path, clock, monkeypatch):
    monkeypatch.delenv("DATA_GO_KR_KEY", raising=False)
    path = tmp_path / "r.db"
    assert cli.main(["--db", str(path), "run", "--once"], now=clock, sleep=lambda s: None) == 0
    assert load_status(db.connect(str(path)))["jobs"][0]["runs"] == 0


def test_status_shows_runner(fake, tmp_path, clock, monkeypatch, capsys):
    monkeypatch.setenv("DATA_GO_KR_KEY", KEY)
    path = str(tmp_path / "r.db")
    cli.main(["--db", path, "run", "--once"], transport=fake.transport(), now=clock, sleep=lambda s: None)
    capsys.readouterr()
    assert cli.main(["--db", path, "status"], now=clock) == 0
    out = capsys.readouterr().out
    assert "[수집기]" in out and "stopped" in out and "실시간 경매" in out and KEY not in out
