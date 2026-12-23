"""한국농수산식품유통공사 도매시장 공공데이터 API 클라이언트 (공공데이터포털, 기관 코드 B552845).

- 실시간 경매정보  /katRealTime2/trades2 : 낙찰 한 건씩 (낙찰일시·낙찰가·수량·원산지)
- 정산정보        /katSale/trades       : 정산이 끝난 품목·등급별 최저·최고·평균가 (도매시장 코드 필수)
- 표준코드        /katCode/*            : 도매시장·법인·품목·단위·등급 등 코드표
- 산지공판장      /originTrialHall/dealings, 도·소매 조사가격 /recent/price : 아직 확인용(probe-food)으로만 부른다

인증키는 쿼리 serviceKey로만 받는다. 헤더로 보내면 게이트웨이가 SERVICE_KEY_IS_NULL로 거절한다.
키는 로그·예외 메시지·호출 기록에 남기지 않는다.
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from urllib.parse import quote, unquote

import httpx

# httpx는 INFO 로그에 요청 URL 전체(serviceKey 포함)를 찍는다. 키가 새지 않게 올려 둔다.
for _name in ("httpx", "httpcore"):
    logging.getLogger(_name).setLevel(logging.WARNING)

BASE_URL = "https://apis.data.go.kr/B552845"

PATHS: dict[str, str] = {
    "realtime": "/katRealTime2/trades2",
    "settle": "/katSale/trades",
    "markets": "/katCode/wholesaleMarkets",
    "corps": "/katCode/corps",
    "goods": "/katCode/goods",
    "units": "/katCode/units",
    "sizes": "/katCode/sizes",
    "origins": "/katCode/placeOrigins",
    "packagings": "/katCode/packagings",
    "grades": "/katCode/grades",
    "trialhall": "/originTrialHall/dealings",
    "recent": "/recent/price",
}
CODE_KINDS: tuple[str, ...] = tuple(k for k, p in PATHS.items() if p.startswith("/katCode/"))

# 공공데이터포털 오류 코드(게이트웨이 returnReasonCode, 서비스 resultCode 공통)
_KINDS = {
    "1": "server",  # APPLICATION_ERROR
    "2": "server",  # DB_ERROR
    "4": "server",  # HTTP_ERROR
    "5": "upstream",  # SERVICETIMEOUT_ERROR: 포털이 기관 서버를 60초 기다리다 포기(HTTP 504)
    "10": "bad_request",  # INVALID_REQUEST_PARAMETER_ERROR
    "11": "bad_request",  # NO_MANDATORY_REQUEST_PARAMETERS_ERROR
    "12": "bad_request",  # NO_OPENAPI_SERVICE_ERROR
    "20": "auth",  # SERVICE_ACCESS_DENIED / SERVICE_KEY_IS_NULL
    "21": "auth",  # TEMPORARILY_DISABLE_THE_SERVICEKEY_ERROR
    "22": "quota",  # LIMITED_NUMBER_OF_SERVICE_REQUESTS_EXCEEDS_ERROR
    "30": "auth",  # SERVICE_KEY_IS_NOT_REGISTERED_ERROR
    "31": "auth",  # DEADLINE_HAS_EXPIRED_ERROR
    "32": "auth",  # UNREGISTERED_IP_ERROR
    "33": "auth",  # UNSIGNED_CALL_ERROR
    "99": "server",  # UNKNOWN_ERROR
}

KIND_LABEL = {
    "auth": "인증키 문제(미등록·만료·승인 전)",
    "quota": "포털 일일 호출 한도 초과",
    "budget": "오늘 호출 예산 소진(스스로 멈춤)",
    "bad_request": "요청 형식 오류",
    "server": "서버 오류",
    "upstream": "기관 서버 무응답(포털이 60초 기다리다 포기)",
    "network": "연결 오류",
    "bad_response": "응답 모양 이상",
}


# 표·로그용 짧은 이름
KIND_SHORT = {
    "auth": "인증키 문제",
    "quota": "포털 한도 초과",
    "budget": "예산 소진",
    "bad_request": "요청 형식 오류",
    "server": "서버 오류",
    "upstream": "기관 서버 무응답",
    "network": "연결 오류",
    "bad_response": "응답 모양 이상",
}


class ApiError(Exception):
    """kind
    - auth·quota·budget: 다시 불러도 소용없다. 그 실행을 멈춘다.
    - bad_request: 요청을 고치기 전까지 실패한다.
    - server·network·bad_response: 잠시 뒤 다시 부른다.
    - upstream: 포털이 이미 60초를 기다린 끝이다. 그 자리에서 되풀이하지 않고, 수집 루프가 간격을 늘려 다시 본다.
    """

    RETRYABLE = frozenset({"server", "network", "bad_response", "upstream"})
    NO_INSTANT_RETRY = frozenset({"upstream"})
    FATAL = frozenset({"auth", "quota", "budget"})

    def __init__(self, kind: str, code: str = "", message: str = ""):
        super().__init__(kind)
        self.kind = kind
        self.code = str(code or "")
        self.message = str(message or "")

    def __str__(self) -> str:
        return " ".join(x for x in (KIND_LABEL.get(self.kind, self.kind), self.code, self.message) if x)

    @property
    def retryable(self) -> bool:
        return self.kind in self.RETRYABLE

    @property
    def fatal(self) -> bool:
        return self.kind in self.FATAL


@dataclass
class Page:
    api: str
    items: list[dict]
    total: int
    page_no: int
    num_rows: int
    ms: int = 0
    params: dict = field(default_factory=dict)


_KEY_IN_URL = re.compile(r"(serviceKey=)[^&\s'\"]+", re.I)


def redact(text: object, key: str | None = None) -> str:
    """문자열에서 인증키를 지운다. URL 속 serviceKey=… 도, 키 원문·인코딩 형태도 가린다."""
    s = _KEY_IN_URL.sub(r"\1***", str(text))
    if key:
        for form in {key, quote(key, safe=""), quote(key)}:
            if form:
                s = s.replace(form, "***")
    return s


def cond(field_name: str, value: str, op: str = "EQ") -> tuple[str, str]:
    return f"cond[{field_name}::{op}]", value


def realtime_params(day: str, market: str | None = None) -> dict[str, str]:
    p = dict([cond("trd_clcln_ymd", day)])
    if market:
        p.update([cond("whsl_mrkt_cd", market)])
    return p


def settle_params(day: str, market: str) -> dict[str, str]:
    return dict([cond("trd_clcln_ymd", day), cond("whsl_mrkt_cd", market)])


def _norm_code(code: object) -> str:
    c = str(code if code is not None else "").strip()
    return (c.lstrip("0") or "0") if c.isdigit() else c


def _error_for(code: object, msg: object, status: int) -> ApiError:
    c = _norm_code(code)
    if c in _KINDS:
        kind = _KINDS[c]
    elif status >= 500 or status == 0:
        kind = "server"
    elif status in (401, 403):
        kind = "auth"
    elif status == 429:
        kind = "quota"
    elif 400 <= status < 500:
        kind = "bad_request"
    else:
        kind = "bad_response"
    return ApiError(kind, str(code or status), str(msg or "").strip()[:200])


def _xml_get(text: str, tag: str) -> str:
    m = re.search(rf"<{tag}>\s*([^<]*?)\s*</{tag}>", text)
    return m.group(1) if m else ""


def _int(v: object) -> int:
    try:
        return int(str(v).strip())
    except (TypeError, ValueError):
        return 0


def _items(body: object) -> list[dict]:
    items = body.get("items") if isinstance(body, dict) else None
    if isinstance(items, dict):
        items = items.get("item")
    if items in (None, ""):
        return []
    if isinstance(items, dict):  # 한 건이면 목록이 아니라 객체로 온다
        return [items]
    if isinstance(items, list):
        return [i for i in items if isinstance(i, dict)]
    raise ApiError("bad_response", "", "items 모양을 알 수 없음")


def parse_response(status: int, text: str) -> tuple[list[dict], int, int, int]:
    """(행 목록, 전체 건수, 페이지 번호, 페이지 크기). 오류면 ApiError."""
    t = (text or "").lstrip()
    if not t:
        raise _error_for("", "빈 응답", status)
    if t.startswith("<"):  # json을 요청했는데 XML이면 게이트웨이 오류다
        code = _xml_get(t, "returnReasonCode") or _xml_get(t, "resultCode")
        msg = _xml_get(t, "errMsg") or _xml_get(t, "returnAuthMsg") or _xml_get(t, "resultMsg")
        if _norm_code(code) == "0":
            raise ApiError("bad_response", code, "JSON 대신 XML 응답")
        raise _error_for(code, msg or "XML 오류 응답", status)
    try:
        data = json.loads(t)
    except ValueError:
        raise _error_for("", "JSON이 아닌 응답", status) from None
    if not isinstance(data, dict):
        raise ApiError("bad_response", str(status), "JSON 객체가 아님")
    gw = data.get("OpenAPI_ServiceResponse")
    if isinstance(gw, dict):
        h = gw.get("cmmMsgHeader") or {}
        raise _error_for(h.get("returnReasonCode"), h.get("errMsg") or h.get("returnAuthMsg"), status)
    resp = data.get("response")
    if not isinstance(resp, dict):
        raise _error_for("", "response 없음", status)
    header = resp.get("header") or {}
    body = resp.get("body") or {}
    code = _norm_code(header.get("resultCode"))
    page_no, num_rows = _int(body.get("pageNo")), _int(body.get("numOfRows"))
    if code == "3" or code.upper() == "INFO-200":  # NODATA
        return [], 0, page_no, num_rows
    if code != "0" and code.upper() != "INFO-000":
        raise _error_for(header.get("resultCode"), header.get("resultMsg"), status)
    return _items(body), _int(body.get("totalCount")), page_no, num_rows


# api, 키를 뺀 요청 항목, 오류(성공이면 None), 받은 행 수, 전체 건수, 걸린 ms
CallHook = Callable[[str, dict, "ApiError | None", int, int, int], None]
# 요청을 보내기 직전에 부른다 (api, 키를 뺀 인자, 몇 번째 재시도인지). 진행 상황 표시용.
StartHook = Callable[[str, dict, int], None]


class KatClient:
    def __init__(
        self,
        key: str,
        *,
        base_url: str = BASE_URL,
        timeout_s: float = 75.0,
        retry_waits_s: tuple[float, ...] = (2.0, 5.0, 12.0),
        user_agent: str = "auction-radar/0.1",
        transport: httpx.BaseTransport | None = None,
        on_call: CallHook | None = None,
        on_start: StartHook | None = None,
        allow: Callable[[str], None] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        key = (key or "").strip()
        if not key:
            raise ValueError("인증키가 비어 있습니다")
        # 포털은 Encoding 키(%2B 등)와 Decoding 키를 함께 준다. 어느 쪽을 넣어도 되게 한 번 풀어 둔다.
        self._key = unquote(key) if "%" in key else key
        self._http = httpx.Client(
            base_url=base_url,
            timeout=timeout_s,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            transport=transport,
        )
        self._waits = tuple(retry_waits_s)
        self._on_call = on_call
        self._on_start = on_start
        self._allow = allow
        self._sleep = sleep

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "KatClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def fetch(self, api: str, params: dict | None = None, *, page_no: int = 1, num_rows: int = 100) -> Page:
        if api not in PATHS:
            raise KeyError(api)
        public = {"returnType": "json", "pageNo": page_no, "numOfRows": num_rows, **(params or {})}
        attempt = 0
        while True:
            if self._allow is not None:
                self._allow(api)  # 예산을 넘었으면 ApiError("budget")
            if self._on_start is not None:
                self._on_start(api, public, attempt)
            t0 = time.monotonic()
            err: ApiError | None = None
            page: Page | None = None
            try:
                r = self._http.get(PATHS[api], params={"serviceKey": self._key, **public})
            except httpx.HTTPError as e:
                err = ApiError("network", type(e).__name__, redact(e, self._key))
            else:
                try:
                    items, total, pno, rows = parse_response(r.status_code, r.text)
                    page = Page(api, items, total, pno or page_no, rows or num_rows, params=dict(params or {}))
                except ApiError as e:
                    err = e
            ms = int((time.monotonic() - t0) * 1000)
            if err is not None:
                err.message = redact(err.message, self._key)
            if page is not None:
                page.ms = ms
            if self._on_call is not None:
                self._on_call(api, public, err, len(page.items) if page else 0, page.total if page else 0, ms)
            if err is None:
                return page  # type: ignore[return-value]
            if not err.retryable or err.kind in ApiError.NO_INSTANT_RETRY or attempt >= len(self._waits):
                raise err
            self._sleep(self._waits[attempt])
            attempt += 1

    def iter_pages(
        self, api: str, params: dict | None = None, *, start_page: int = 1, num_rows: int = 1000
    ) -> Iterator[Page]:
        """start_page부터 끝까지. API가 요청보다 적게 주면(페이지 상한) 그 자리에서 멈춘다."""
        p = max(1, start_page)
        while True:
            page = self.fetch(api, params, page_no=p, num_rows=num_rows)
            if page.items and len(page.items) < num_rows and p * num_rows < page.total:
                raise ApiError(
                    "bad_response",
                    "page_cap",
                    f"{num_rows}건을 요청했는데 {len(page.items)}건만 왔습니다. page_size를 줄여야 합니다",
                )
            yield page
            if not page.items or p * num_rows >= page.total:
                return
            p += 1
