"""테스트용 가짜 API 서버. 응답 모양은 공공데이터포털 Swagger 명세(15141808·15141809·15141818)를 따른다.

여기 행은 모두 시험용으로 지어낸 값이다. 실제 경매 데이터가 아니다.
"""

from __future__ import annotations

from datetime import datetime

import httpx
import pytest

from auctionradar import db
from auctionradar.config import Settings
from auctionradar.timeutil import KST

KEY = "test+KEY/abc=="  # 포털 키처럼 + / = 가 섞인 가짜 키
NOW = int(datetime(2026, 12, 16, 15, 0, tzinfo=KST).timestamp())


def trade(i: int, day: str = "2026-12-16", market: str = "110001", item: str = "배추", price: int = 9000, minute: int | None = None) -> dict:
    m = i if minute is None else minute
    return {
        "auctn_seq": str(1000 + i),
        "scsbd_dt": f"{day} {(5 + m // 60) % 24:02d}:{m % 60:02d}:00",
        "trd_clcln_ymd": day,
        "whsl_mrkt_cd": market,
        "whsl_mrkt_nm": "서울가락",
        "corp_cd": market + "01",
        "corp_nm": "가상청과",
        "gds_lclsf_cd": "06",
        "gds_lclsf_nm": "채소류",
        "gds_mclsf_cd": "01",
        "gds_mclsf_nm": "배추",
        "gds_sclsf_cd": "00",
        "gds_sclsf_nm": item,
        "corp_gds_cd": "A1",
        "corp_gds_item_nm": item,
        "corp_gds_vrty_nm": "봄배추",
        "plor_cd": "1",
        "plor_nm": "전남 해남",
        "scsbd_prc": str(price),
        "qty": "10",
        "unit_qty": "10",
        "unit_cd": "12",
        "unit_nm": "kg",
        "pkg_cd": "1",
        "pkg_nm": "망",
        "spm_no": f"S{i}",
        "trd_se": "경매",
    }


def settle_row(i: int, day: str = "2026-12-15", market: str = "110001") -> dict:
    return {
        "trd_clcln_ymd": day,
        "whsl_mrkt_cd": market,
        "whsl_mrkt_nm": "서울가락",
        "corp_cd": market + "01",
        "corp_nm": "가상청과",
        "gds_lclsf_cd": "06",
        "gds_lclsf_nm": "채소류",
        "gds_mclsf_cd": "01",
        "gds_mclsf_nm": "배추",
        "gds_sclsf_cd": "00",
        "gds_sclsf_nm": "배추",
        "trd_se": "경매",
        "unit_qty": "10",
        "unit_cd": "12",
        "unit_nm": "kg",
        "pkg_cd": "1",
        "pkg_nm": "망",
        "sz_cd": "1",
        "sz_nm": "대",
        "grd_cd": str(i % 3),
        "grd_nm": ["특", "상", "보통"][i % 3],
        "plor_cd": "1",
        "plor_nm": "전남 해남",
        "unit_tot_qty": "1000",
        "totprc": "900000",
        "lwprc": str(8000 + i),
        "hgprc": "10000",
        "avgprc": "9000",
    }


def carcass(no: int, hhmm: str, price: float, *, day: str = "2026-12-16", kind: str = "cattle", grade: str = "1+B", breed: str = "한우",
            weight: float = 400, market: str = "가상축산", skin: str = "Y") -> dict:
    """소·돼지 낙찰 한 마리. 응답 모양은 명세(15058822)와 서버에서 받아 본 항목을 따르고, 값은 지어낸 것이다."""
    r = {"abattCode": "0000", "abattNm": market, "abattDate": day.replace("-", "."), "abattNo": str(no), "auctDate": day.replace("-", "."),
         "auctTime": hhmm, "auctAmt": f"{price:,.0f}", "gradeNm": grade, "judgeSexNm": "암", "weight": f"{weight:g}"}
    return r | ({"judgeBreedNm": breed} if kind == "cattle" else {"skinYn": skin, "skinYnNm": "탕박" if skin == "Y" else "박피"})


def survey(item: str, price: float, *, ww1: float | None = None, ymd: str = "20261215", se: str = "02", ctgry: str = "600", unit: str = "kg",
           size: str = "1", vrty: str = "국산(냉장)", code: str | None = None, grd: str = "04", grd_nm: str = "상품") -> dict:
    return {"exmn_ymd": ymd, "se_cd": se, "se_nm": {"02": "중도매", "01": "소매"}[se], "ctgry_cd": ctgry, "ctgry_nm": "수산물", "item_cd": code or item,
            "item_nm": item, "vrty_cd": "00", "vrty_nm": vrty, "grd_cd": grd, "grd_nm": grd_nm, "unit": unit, "unit_sz": size,
            "exmn_dd_prc": str(price), "dd1_bfr_prc": str(price), "ww1_bfr_prc": "" if ww1 is None else str(ww1), "mm1_bfr_prc": str(price), "yy1_bfr_prc": "0"}


def ekape_xml(rows: list[dict], code: str = "00", msg: str = "NORMAL SERVICE") -> httpx.Response:
    items = "".join("<item>" + "".join(f"<{k}>{v}</{k}>" for k, v in r.items()) + "</item>" for r in rows)
    return httpx.Response(200, text=f"<response><header><resultCode>{code}</resultCode><resultMsg>{msg}</resultMsg></header><body><items>{items}</items></body></response>")


def ok(items: list[dict], page: int, rows: int, total: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "response": {
                "header": {"resultCode": "00", "resultMsg": "NORMAL SERVICE."},
                "body": {"items": {"item": items}, "numOfRows": rows, "pageNo": page, "totalCount": total, "dataType": "JSON"},
            }
        },
    )


def gateway_error(code: int, msg: str, status: int = 401) -> httpx.Response:
    return httpx.Response(
        status,
        json={"OpenAPI_ServiceResponse": {"cmmMsgHeader": {"errMsg": msg, "returnAuthMsg": msg, "returnReasonCode": str(code)}}},
    )


class FakeKat:
    def __init__(self):
        self.realtime: dict[str, list[dict]] = {}
        self.settle: dict[tuple[str, str], list[dict]] = {}
        self.codes: dict[str, list[dict]] = {
            "wholesaleMarkets": [
                {"whsl_mrkt_cd": "110001", "whsl_mrkt_nm": "서울가락"},
                {"whsl_mrkt_cd": "210001", "whsl_mrkt_nm": "부산엄궁"},
            ],
            "goods": [
                {"gds_lclsf_cd": "06", "gds_lclsf_nm": "채소류", "gds_mclsf_cd": "01", "gds_mclsf_nm": "배추", "gds_sclsf_cd": "00", "gds_sclsf_nm": "배추"}
            ],
        }
        self.meat: dict[tuple[str, str], list[dict]] = {}  # (cattle|pig, 날짜) → 낙찰된 순서
        self.meat_cap: int | dict | None = None  # 한 번에 주는 행 상한 흉내
        self.meat_summary: dict[str, list[dict]] = {}  # 날짜 → 시장별 하루 평균
        self.meat_grades: dict[tuple[str, str], list[dict]] = {}  # ("cattle"|"pigGrade", 날짜) → 등급별 경락가격
        self.meat_error: httpx.Response | None = None
        self.recent: list[dict] = []  # 도·소매 조사가격
        self.calls: list[tuple[str, dict]] = []
        self.queue: list = []  # 먼저 돌려줄 응답(또는 예외)
        self.max_rows: int | None = None  # API 페이지 상한 흉내
        self.slow_rows: int | None = None  # 이 건수 이상을 한 번에 요청하면 응답이 늦어 시간 초과 흉내
        self.slow_if = None  # (경로, 조회 인자) → True면 시간 초과 흉내
        self.respond_if = None  # (경로, 조회 인자) → 응답을 주면 그것을 돌려준다(오류 흉내)

    def handler(self, request: httpx.Request) -> httpx.Response:
        q = dict(request.url.params)
        self.calls.append((request.url.path, q))
        if self.queue:
            nxt = self.queue.pop(0)
            if isinstance(nxt, BaseException):
                raise nxt
            return nxt
        if not q.get("serviceKey"):
            return gateway_error(20, "SERVICE_KEY_IS_NULL")
        if q["serviceKey"] != KEY:
            return gateway_error(30, "SERVICE_KEY_IS_NOT_REGISTERED_ERROR")
        if "/service/user/grade/liveauct/" in request.url.path:
            if self.meat_error is not None:
                return self.meat_error
            d = q["auctDate"]
            cap = self.meat_cap if not isinstance(self.meat_cap, dict) else self.meat_cap.get(request.url.path.rsplit("/", 1)[-1])
            rows_ = self.meat.get((request.url.path.rsplit("/", 1)[-1], f"{d[:4]}-{d[4:6]}-{d[6:]}"), [])[::-1]  # 새 낙찰이 1번
            a, b = int(q["startNo"]), int(q["endNo"])
            cut = rows_[a - 1:b][:cap]
            return ekape_xml([{**r, "auctRank": str(a + i)} for i, r in enumerate(cut)])
        if request.url.path.endswith(("/beefGrade", "/pigJejuGrade", "/getselect0040List")):
            return ekape_xml([])  # test_quotes.py·test_landing.py에서 따로 흉내 낸다
        if "/service/user/grade/auct/" in request.url.path:
            d = q["startYmd"]
            assert d == q["endYmd"]  # 여러 날을 물으면 합쳐 줄 수 있다
            return ekape_xml(self.meat_grades.get((request.url.path.rsplit("/", 1)[-1], f"{d[:4]}-{d[4:6]}-{d[6:]}"), []))
        if request.url.path.endswith("/service/user/grade/liveauct"):
            d = q["auctDate"]
            return ekape_xml(self.meat_summary.get(f"{d[:4]}-{d[4:6]}-{d[6:]}", []))
        if "/service/user/grade/poultry/" in request.url.path or request.url.path.endswith("/getNitemtradeList"):
            return ekape_xml([])  # 값은 test_quotes.py에서 따로 흉내 낸다
        page = int(q.get("pageNo", 1))
        rows = int(q.get("numOfRows", 10))
        if (self.slow_rows and rows >= self.slow_rows) or (self.slow_if and self.slow_if(request.url.path, q)):
            raise httpx.ReadTimeout("The read operation timed out", request=request)
        if self.respond_if:
            forced = self.respond_if(request.url.path, q)
            if forced is not None:
                return forced
        eff = min(rows, self.max_rows) if self.max_rows else rows
        path = request.url.path
        if path.endswith("/katRealTime2/trades2"):
            data = self.realtime.get(q.get("cond[trd_clcln_ymd::EQ]", ""), [])
            mk = q.get("cond[whsl_mrkt_cd::EQ]")
            if mk:
                data = [d for d in data if d["whsl_mrkt_cd"] == mk]
        elif path.endswith("/katSale/trades"):
            data = self.settle.get((q.get("cond[trd_clcln_ymd::EQ]", ""), q.get("cond[whsl_mrkt_cd::EQ]", "")), [])
        elif path.endswith("/recent/price"):
            data = self.recent
        elif "/katCode/" in path:
            data = self.codes.get(path.rsplit("/", 1)[-1], [])
        else:
            return gateway_error(12, "NO_OPENAPI_SERVICE_ERROR", 400)
        chunk = data[(page - 1) * eff : page * eff]
        return ok(chunk, page, rows, len(data))

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def realtime_calls(self) -> list[dict]:
        return [q for p, q in self.calls if p.endswith("/trades2")]


@pytest.fixture
def fake() -> FakeKat:
    return FakeKat()


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(db_path=str(tmp_path / "t.db"), page_size=3, retry_waits_s=(0.0, 0.0), resync_every_s=3600)


@pytest.fixture
def conn(settings):
    c = db.connect(settings.db_path)
    yield c
    c.close()


class Clock:
    def __init__(self, t: float = NOW):
        self.t = t

    def __call__(self) -> float:
        return self.t


@pytest.fixture
def clock() -> Clock:
    return Clock()
