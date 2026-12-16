import logging
from urllib.parse import quote

import httpx
import pytest

from auctionradar.api import ApiError, KatClient, parse_response, realtime_params, redact
from conftest import KEY, gateway_error, ok, trade


def client(fake, **kw) -> KatClient:
    kw.setdefault("retry_waits_s", (0.0, 0.0))
    return KatClient(KEY, transport=fake.transport(), sleep=lambda s: None, **kw)


def test_key_goes_in_query_with_cond_params(fake):
    fake.realtime["2026-12-15"] = [trade(1, "2026-12-15")]
    with client(fake) as c:
        page = c.fetch("realtime", realtime_params("2026-12-15", "110001"), num_rows=10)
    assert page.total == 1 and page.items[0]["gds_sclsf_nm"] == "배추"
    path, q = fake.calls[0]
    assert path == "/B552845/katRealTime2/trades2"
    assert q["serviceKey"] == KEY  # + / = 가 그대로 살아서 도착
    assert q["cond[trd_clcln_ymd::EQ]"] == "2026-12-15" and q["cond[whsl_mrkt_cd::EQ]"] == "110001"
    assert q["returnType"] == "json"


def test_encoding_key_is_decoded_once(fake):
    fake.realtime["2026-12-15"] = []
    c = KatClient(quote(KEY, safe=""), transport=fake.transport())
    c.fetch("realtime", realtime_params("2026-12-15"))
    assert fake.calls[0][1]["serviceKey"] == KEY


def test_auth_error_is_not_retried(fake):
    with KatClient("wrong-key", transport=fake.transport(), sleep=lambda s: None) as c:
        with pytest.raises(ApiError) as e:
            c.fetch("realtime", realtime_params("2026-12-15"))
    assert e.value.kind == "auth" and e.value.fatal
    assert len(fake.calls) == 1


def test_network_error_retried_then_succeeds(fake):
    fake.realtime["2026-12-15"] = [trade(1, "2026-12-15")]
    fake.queue = [httpx.ConnectError("Connection reset by peer"), httpx.Response(503, text="")]
    seen = []
    with client(fake, on_call=lambda api, p, err, rows, total, ms: seen.append(err.kind if err else "ok")) as c:
        page = c.fetch("realtime", realtime_params("2026-12-15"))
    assert page.total == 1
    assert seen == ["network", "server", "ok"]


def test_retries_give_up(fake):
    fake.queue = [httpx.ConnectError("x")] * 5
    with client(fake) as c:
        with pytest.raises(ApiError) as e:
            c.fetch("realtime", realtime_params("2026-12-15"))
    assert e.value.kind == "network"
    assert len(fake.calls) == 3  # 처음 1번 + 재시도 2번


def test_key_never_in_errors_or_hook(fake):
    fake.queue = [httpx.ConnectError(f"failed GET https://apis.data.go.kr/x?serviceKey={quote(KEY, safe='')}&a=1")] * 3
    recorded = []
    with client(fake, on_call=lambda *a: recorded.append(a)) as c:
        with pytest.raises(ApiError) as e:
            c.fetch("realtime", realtime_params("2026-12-15"))
    blob = str(e.value) + repr(recorded)
    assert KEY not in blob and quote(KEY, safe="") not in blob
    assert "serviceKey=***" in str(e.value)
    assert all("serviceKey" not in a[1] for a in recorded)


def test_httpx_logger_quiet():
    assert logging.getLogger("httpx").getEffectiveLevel() >= logging.WARNING


def test_redact_forms():
    s = f"a serviceKey=abc%2Bdef&x=1 {KEY} {quote(KEY, safe='')}"
    out = redact(s, KEY)
    assert KEY not in out and "abc%2Bdef" not in out and quote(KEY, safe="") not in out


def test_parse_single_item_and_empty_and_nodata():
    one = ok([trade(1)], 1, 10, 1).json()
    one["response"]["body"]["items"]["item"] = trade(1)  # 한 건이면 객체로 온다
    import json

    items, total, _, _ = parse_response(200, json.dumps(one))
    assert len(items) == 1 and total == 1
    empty = {"response": {"header": {"resultCode": "00"}, "body": {"items": "", "totalCount": 0}}}
    assert parse_response(200, json.dumps(empty))[0] == []
    nodata = {"response": {"header": {"resultCode": "03", "resultMsg": "NODATA_ERROR"}, "body": {}}}
    assert parse_response(200, json.dumps(nodata))[:2] == ([], 0)


def test_parse_xml_gateway_error_and_quota():
    xml = (
        "<OpenAPI_ServiceResponse><cmmMsgHeader><errMsg>SERVICE ERROR</errMsg>"
        "<returnAuthMsg>LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR</returnAuthMsg>"
        "<returnReasonCode>22</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"
    )
    with pytest.raises(ApiError) as e:
        parse_response(200, xml)
    assert e.value.kind == "quota" and e.value.fatal


def test_parse_service_error_code():
    import json

    bad = {"response": {"header": {"resultCode": "10", "resultMsg": "INVALID_REQUEST_PARAMETER_ERROR"}, "body": {}}}
    with pytest.raises(ApiError) as e:
        parse_response(200, json.dumps(bad))
    assert e.value.kind == "bad_request" and not e.value.retryable


def test_gateway_json_error_kind():
    with pytest.raises(ApiError) as e:
        parse_response(400, gateway_error(12, "NO_OPENAPI_SERVICE_ERROR", 400).text)
    assert e.value.kind == "bad_request"


def test_iter_pages_walks_to_end(fake):
    fake.realtime["2026-12-15"] = [trade(i, "2026-12-15") for i in range(7)]
    with client(fake) as c:
        pages = list(c.iter_pages("realtime", realtime_params("2026-12-15"), num_rows=3))
    assert [len(p.items) for p in pages] == [3, 3, 1]


def test_iter_pages_stops_on_page_cap(fake):
    fake.realtime["2026-12-15"] = [trade(i, "2026-12-15") for i in range(7)]
    fake.max_rows = 2
    with client(fake) as c:
        with pytest.raises(ApiError) as e:
            list(c.iter_pages("realtime", realtime_params("2026-12-15"), num_rows=3))
    assert e.value.code == "page_cap"


def test_budget_hook_blocks_before_call(fake):
    def allow(api):
        raise ApiError("budget", api, "다 씀")

    with client(fake, allow=allow) as c:
        with pytest.raises(ApiError) as e:
            c.fetch("realtime", realtime_params("2026-12-15"))
    assert e.value.kind == "budget" and fake.calls == []
