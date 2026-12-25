"""새 자료 확인 보고서. 응답 모양은 포털 명세를 따르고, 값은 모두 지어낸 가상 값이다."""

import httpx

from auctionradar import cli
from auctionradar.probe_more import URLS
from conftest import KEY, NOW
from test_probe_food import xml

PATH = {httpx.URL(u).path: k for k, u in URLS.items()}


def run(monkeypatch, handler):
    monkeypatch.setenv("DATA_GO_KR_KEY", KEY)
    monkeypatch.setattr("auctionradar.probe_more.RETRY_WAIT_S", 0)
    calls = []

    def h(req):
        q = dict(req.url.params)
        assert q.pop("serviceKey") == KEY
        api = PATH[req.url.path]
        calls.append((api, q))
        return handler(api, q)

    return cli.main(["probe-more"], transport=httpx.MockTransport(h), now=lambda: NOW), calls


def test_reports_live_fish_and_dates(monkeypatch, capsys):
    def handler(api, q):
        if api == "busan" and q["auDate"] == "20261215":
            return xml([{"auDate": "20261215", "compName": "가상수산", "fishName": f, "amoNo": "1", "goodScale": "10", "acceptCost": c} for f, c in (("(활)넙치", "200000"), ("(냉)명태", "30000"))])
        if api == "landing":
            assert int(q["numOfRows"]) <= 100
        if api == "landing" and q["baseDt"] == "20261216":
            return xml([{"csmtDe": "20261216", "csmtmktNm": "가상위판장", "mprcStdCodeNm": "조피볼락", "kdfshSttusNm": "활어", "csmtWt": "10", "csmtAmount": "150000"}])
        if api == "chicken":
            return xml([{"modYmd": "20261216", "avg": "4000"}, {"modYmd": "20261215", "avg": "3900"}])
        if api == "beef_cut":
            return xml([{"cutmeatName": "안심", "hanBoxCnt": "0"} if q["startYmd"] == "20261216" else {"cutmeatName": "안심", "hanAvgT": "77,473", "hanBoxCnt": "12"}])
        if api == "trade":
            assert (q["strtYymm"], q["endYymm"], q["hsSgn"]) == ("202607", "202611", "0204")
            return xml([{"year": "2026.11", "impDlr": "1000", "impWgt": "100"}])
        return xml([])

    code, calls = run(monkeypatch, handler)
    out = capsys.readouterr().out
    assert code == 0
    assert "부산 국제수산물도매시장: 열흘 가운데 1일에 2건 · 활어 1건(횟감 어종 1건)" in out
    assert "조피볼락: 1건 · 최저 15,000 · 중앙 15,000 · 최고 15,000 원/kg" in out
    assert "닭고기 도매: 2건 · 마지막 발표일 20261216" in out and "계란 도매: 최근 10일에 값이 없음" in out
    assert "10.00달러/kg" in out and "소고기 부위별: 2026-12-15 1줄" in out  # 쉬는 날의 빈 표는 건너뛴다
    assert KEY not in out and "serviceKey" not in out
    assert len(calls) < 70


def test_failures_do_not_stop_or_repeat(monkeypatch, capsys):
    code, calls = run(monkeypatch, lambda api, q: xml([], "30", f"SERVICE_KEY_IS_NOT_REGISTERED_ERROR {KEY}"))
    out = capsys.readouterr().out
    assert code == 4 and "[5]" in out and KEY not in out
    assert sum(a == "landing" for a, _ in calls) == 1


def test_unknown_answer_shows_its_head_without_key(monkeypatch, capsys):
    run(monkeypatch, lambda api, q: httpx.Response(404, text=f"API not found {KEY}"))
    out = capsys.readouterr().out
    assert "API not found" in out and KEY not in out
