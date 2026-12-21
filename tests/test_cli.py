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
    assert "[0] 연결·인증키 확인" in out and "코드표 API 정상 · 도매시장 2곳" in out and "110001 서울가락" in out
    assert "시장 110001만: 그날 5건" in out and "인증키가 실시간 API에 통함" in out and "전국: 그날 5건" in out
    assert "2026-12-15(화): 5건" in out and "기준일 2026-12-15(화)" in out
    assert "권장 한 번에 받을 건수: 100건" in out  # 5건뿐이라 100건 한 번으로 끝
    assert "1쪽을 두 번 받으면: 같음" in out
    assert "· 실시간 2026-12-15 1쪽×100건 요청 … " in out and "5건 받음 (전체 5)" in out  # 요청마다 진행 줄
    assert "끝. 이 출력에는 인증키가 없습니다." in out and "실패 0회" in out
    assert KEY not in out


def test_probe_skips_days_without_trades(fake, tmp_path, clock, monkeypatch, capsys):
    fake.realtime["2026-12-13"] = [trade(i, day="2026-12-13") for i in range(3)]  # 12-14·15는 비어 있음(휴장 흉내)
    assert run(["probe"], fake, tmp_path, clock, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "2026-12-15(화): 0건" in out and "2026-12-14(월): 0건" in out
    assert "기준일 2026-12-13(일)" in out


def test_probe_steps_page_size_and_survives_timeout(fake, tmp_path, clock, monkeypatch, capsys):
    fake.realtime["2026-12-15"] = [trade(i, day="2026-12-15", minute=i % 600) for i in range(250)]
    fake.slow_rows = 500  # 500건 이상은 시간 초과
    assert run(["probe"], fake, tmp_path, clock, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "1쪽×500건 요청 … " in out and "실패: 연결 오류 ReadTimeout" in out
    assert "500건: 실패 → 더 키우지 않습니다" in out and "1쪽×1000건" not in out
    assert "권장 한 번에 받을 건수: 100건" in out
    assert "마지막 3쪽: 50건" in out  # 권장 크기로 계속 진행
    assert "끝." in out and "실패 1회" in out


def test_probe_auth_error_stops_at_realtime(fake, tmp_path, clock, monkeypatch, capsys):
    assert run(["probe"], fake, tmp_path, clock, monkeypatch, key="unregistered") == 3
    cap = capsys.readouterr()
    # 코드표는 따로 신청하는 API라 실패해도 넘어가고, 실시간에서 키 문제면 멈춘다
    assert "[0] 연결·인증키 확인" in cap.out and "따로 활용신청" in cap.out and "[1]" in cap.out and "[2]" not in cap.out
    assert "인증키 문제" in cap.err and "unregistered" not in cap.out + cap.err
    assert len(fake.calls) == 2


def test_probe_stops_when_realtime_never_answers(fake, tmp_path, clock, monkeypatch, capsys):
    fake.slow_if = lambda path, q: path.endswith("/trades2")
    assert run(["probe"], fake, tmp_path, clock, monkeypatch) == 4
    cap = capsys.readouterr()
    assert "코드표 API 정상" in cap.out and "[2]" not in cap.out
    assert "실시간 경매 API만 응답하지 않습니다 (정산 API는 응답함)" in cap.err and "시간을 두고 다시" in cap.err
    assert "정산 API(비교용)" in cap.out
    assert len(fake.calls) == 4  # 코드표 1 + 실시간 작은 요청 2 + 정산 1


def test_probe_falls_back_to_one_market(fake, tmp_path, clock, monkeypatch, capsys):
    fake.realtime["2026-12-15"] = [trade(i, day="2026-12-15") for i in range(5)]
    fake.slow_if = lambda path, q: path.endswith("/trades2") and "cond[whsl_mrkt_cd::EQ]" not in q
    assert run(["probe"], fake, tmp_path, clock, monkeypatch) == 0
    out = capsys.readouterr().out
    assert "전국 조회가 응답하지 않아 이후는 시장 110001만 봅니다" in out
    assert "[3] 한 번에 몇 건까지 받을 수 있나 (2026-12-15 시장 110001" in out
    assert "끝." in out and "실패 1회" in out


def test_probe_stops_after_three_silent_requests(fake, tmp_path, clock, monkeypatch, capsys):
    fake.realtime["2026-12-15"] = [trade(i, day="2026-12-15") for i in range(5)]
    fake.slow_if = lambda path, q: path.endswith("/trades2") and q.get("cond[trd_clcln_ymd::EQ]") != "2026-12-15"
    assert run(["probe"], fake, tmp_path, clock, monkeypatch) == 4
    cap = capsys.readouterr()
    assert "[6] 오늘" in cap.out and "[8]" not in cap.out and "연속 3번 응답이 없어" in cap.err


def test_ctrl_c_exits_quietly(fake, tmp_path, clock, monkeypatch, capsys):
    fake.queue.append(KeyboardInterrupt())
    assert run(["probe"], fake, tmp_path, clock, monkeypatch) == 130
    assert "중단했습니다" in capsys.readouterr().err
