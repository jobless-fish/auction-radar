"""고기·수산물 확인 보고서. 응답 모양은 포털 명세(15058822·15156054·15156063)를 따르고, 값은 모두 지어낸 가상 값이다."""

import subprocess
from pathlib import Path

import httpx
import pytest

from auctionradar import cli
from auctionradar.api import ApiError
from auctionradar.ekape import parse_xml
from conftest import KEY, NOW, gateway_error, ok


def xml(rows, code="00", msg="NORMAL SERVICE"):
    items = "".join("<item>" + "".join(f"<{k}>{v}</{k}>" for k, v in r.items()) + "</item>" for r in rows)
    return httpx.Response(200, text=f"<response><header><resultCode>{code}</resultCode><resultMsg>{msg}</resultMsg></header><body><items>{items}</items></body></response>")


def cow(t, amt, day="2026.12.16"):
    return {"abattCode": "0000", "abattNm": "가상축산", "auctDate": day, "auctTime": t, "auctRank": "1", "judgeBreedNm": "한우", "gradeNm": "1+B", "weight": "424", "auctAmt": amt}


def run(monkeypatch, handler, key=KEY):
    monkeypatch.setenv("DATA_GO_KR_KEY", key)
    calls = []

    def h(req):
        q = dict(req.url.params)
        calls.append((req.url.path, q))
        assert q["serviceKey"] == KEY
        return handler(req.url.path, q)

    return cli.main(["probe-food"], transport=httpx.MockTransport(h), now=lambda: NOW), calls


def test_report_finds_meat_and_fish(monkeypatch, capsys, tmp_path):
    monkeypatch.chdir(tmp_path)

    def handler(path, q):
        if path.endswith("/liveauct/cattle"):
            return xml([cow("1000", "18000"), cow("1430", "22000")])
        if path.endswith("/liveauct/pig"):
            return xml([cow("1451", "5000")] if q["auctDate"] == "20261215" else [])
        if path.endswith("/liveauct") or path.endswith("/abattoir"):
            return xml([{"abattCode": "0000", "auctionMarkgetNm": "가상축산", "cowliveauctStartTime": "1000", "cowliveauctEndTime": "1150"}])
        if path.endswith("/originTrialHall/dealings"):
            if "cond[trhl_cd::EQ]" not in q:
                return gateway_error(11, "NO_MANDATORY_REQUEST_PARAMETERS_ERROR", 400)
            if "-" in q["cond[clcln_ymd::EQ]"]:
                return ok([], 1, 1000, 0)
            return ok([{"gds_lclsf_nm": "과실류", "gds_mclsf_nm": "사과"}, {"gds_lclsf_nm": "수산물", "gds_mclsf_nm": "고등어"}], 1, 1000, 2)
        if path.endswith("/recent/price"):
            return ok([{"ctgry_nm": "수산물", "item_nm": "갈치"}], 1, 1000, 1)
        return ok([], 1, 1000, 0)

    code, calls = run(monkeypatch, handler)
    out = capsys.readouterr().out
    assert code == 0
    assert "소: 들어 있음 · 오늘 2건 · 건별 시각 있음, 가장 늦은 낙찰이 지금보다 30분 전" in out
    assert "돼지: 들어 있음 · 2026-12-15 1건" in out
    assert "산지공판장: 20261216 2건 · 받은 2건 가운데 수산물 1건" in out
    assert "부산국제수산(실시간 경매 API): 최근 3일 0건" in out
    assert "갈치(1)" in out
    assert KEY not in out and "serviceKey" not in out
    assert list(tmp_path.iterdir()) == []  # DB를 만들지 않는다
    assert len(calls) < 40


def test_failures_do_not_stop_the_report(monkeypatch, capsys):
    def handler(path, q):
        if "/grade/" in path:
            return xml([], "99", "등록되지 않은 서비스키")
        return gateway_error(30, "SERVICE_KEY_IS_NOT_REGISTERED_ERROR")

    code, calls = run(monkeypatch, handler)
    out = capsys.readouterr().out
    assert code == 4
    assert "소: 요청 실패" in out and "인증키 문제" in out and "[7]" in out
    assert sum(p.endswith("/cattle") for p, _ in calls) == 1  # 날짜만 바꿔 되풀이하지 않는다
    assert KEY not in out


def test_market_name_alone_is_not_fish(monkeypatch, capsys):
    from auctionradar.probe_food import _fishy

    assert _fishy([{"whsl_mrkt_nm": "부산국제수산", "gds_mclsf_nm": "배추"}]) == []


@pytest.mark.parametrize("text,kind", [
    ("", "bad_response"),
    ("<!DOCTYPE x [<!ENTITY a 'b'>]><response/>", "bad_response"),
    ("그냥 글", "bad_response"),
    ("<response><header><resultCode>99</resultCode><resultMsg>등록되지 않은 서비스키</resultMsg></header></response>", "auth"),
    ("<response><header><resultCode>22</resultCode><resultMsg>LIMITED</resultMsg></header></response>", "quota"),
])
def test_xml_errors(text, kind):
    with pytest.raises(ApiError) as e:
        parse_xml(200, text)
    assert e.value.kind == kind


def test_xml_nodata_is_empty():
    assert parse_xml(200, "<response><header><resultCode>03</resultCode><resultMsg>NODATA_ERROR</resultMsg></header></response>") == []


def test_script_passes_key_by_file_only():
    p = Path(__file__).parent.parent / "deploy" / "probe-food.sh"
    subprocess.run(["bash", "-n", str(p)], check=True)
    s = p.read_text(encoding="utf-8")
    assert 'EnvironmentFile="$ETC/env"' in s and "DATA_GO_KR_KEY" not in s
