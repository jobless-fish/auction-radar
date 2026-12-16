from auctionradar import cli
from conftest import KEY, settle_row, trade


def run(argv, fake, tmp_path, clock, monkeypatch, key=KEY):
    if key is None:
        monkeypatch.delenv("DATA_GO_KR_KEY", raising=False)
    else:
        monkeypatch.setenv("DATA_GO_KR_KEY", key)
    return cli.main(["--db", str(tmp_path / "c.db"), *argv], transport=fake.transport(), now=clock, sleep=lambda s: None)


def test_missing_key_exits_2(fake, tmp_path, clock, monkeypatch, capsys):
    assert run(["poll"], fake, tmp_path, clock, monkeypatch, key=None) == 2
    assert "DATA_GO_KR_KEY" in capsys.readouterr().err


def test_poll_then_status(fake, tmp_path, clock, monkeypatch, capsys):
    fake.realtime["2026-12-16"] = [trade(i) for i in range(5)]
    assert run(["poll"], fake, tmp_path, clock, monkeypatch) == 0
    assert run(["status"], fake, tmp_path, clock, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "initial" in out and "전체 5건" in out and "realtime" in out
    assert KEY not in out


def test_auth_error_stops_with_code_3(fake, tmp_path, clock, monkeypatch, capsys):
    assert run(["poll"], fake, tmp_path, clock, monkeypatch, key="unregistered") == 3
    err = capsys.readouterr().err
    assert "인증키 문제" in err and "unregistered" not in err


def test_settle_backfill(fake, tmp_path, clock, monkeypatch, capsys):
    fake.settle[("2026-12-15", "110001")] = [settle_row(i) for i in range(3)]
    assert run(["settle", "--backfill", "1", "--market", "110001"], fake, tmp_path, clock, monkeypatch) == 0
    assert "새 행 3" in capsys.readouterr().out


def test_probe_report_has_no_key(fake, tmp_path, clock, monkeypatch, capsys):
    fake.realtime["2026-12-15"] = [trade(i, day="2026-12-15") for i in range(5)]
    fake.realtime["2026-12-16"] = [trade(i) for i in range(2)]
    fake.settle[("2026-12-15", "110001")] = [settle_row(i) for i in range(4)]
    assert run(["probe"], fake, tmp_path, clock, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "[1] 실시간 경매 2026-12-15" in out and "전체 5건" in out
    assert "1쪽을 두 번 받으면: 같음" in out
    assert "[6] 도매시장 코드표" in out and "110001 서울가락" in out
    assert "인증키가 없습니다" in out and KEY not in out
