"""축산물품질평가원 축산물등급판정정보 API 클라이언트 (공공데이터포털 15058822).

- 실시간 경매시황   /liveauct        : 도매시장별 한우·육우·돼지 평균가 (시장 한 곳에 한 줄)
- 실시간 소도체     /liveauct/cattle : 낙찰 한 마리씩 (경매시각 HHMM·등급·도체중·원/kg)
- 실시간 돼지도체   /liveauct/pig    : 낙찰 한 마리씩
- 도매시장 정보     /abattoir        : 시장 이름과 경매 시작·끝 시각

응답은 XML이고, 기관 안내에는 http 주소만 있다. 인증키는 aT API와 같은 포털 키를 쿼리로 보낸다.
키는 로그·예외 메시지에 남기지 않는다.
"""

from __future__ import annotations

import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from urllib.parse import unquote

import httpx

from .api import ApiError, CallHook, _error_for, redact

EKAPE_URL = "http://data.ekape.or.kr/openapi-data/service/user/grade"

EKAPE_PATHS: dict[str, str] = {
    "markets": "/abattoir",
    "summary": "/liveauct",
    "cattle": "/liveauct/cattle",
    "pig": "/liveauct/pig",
    "cattle_day": "/auct/cattle",  # 기간별 등급별 경락가격. 여러 날을 물으면 합쳐 줄 수 있어 하루씩 묻는다
    "pig_day": "/auct/pigGrade",
    # 가금산물 일일거래가격 (15073985)
    "chicken": "/poultry/chickenDomae",
    "chicken_farm": "/poultry/chickenSanji",
    "native": "/poultry/nativechichen",  # 기관이 적은 철자 그대로다
    "egg": "/poultry/egg",
    "duck": "/poultry/duck",
    # 축산물 경락가격정보 (15057912). 하루씩 묻는다
    "beef_cut": "/auct/beefGrade",
    "jeju_pig": "/auct/pigJejuGrade",
    # 해양수산부 위판장별 위탁판매 현황 (15056856)
    "landing": "https://apis.data.go.kr/1192000/select0040List/getselect0040List",
    # 관세청 품목별 국가별 수출입실적 (15100475). 응답 모양이 같아 함께 쓴다
    "trade": "https://apis.data.go.kr/1220000/nitemtrade/getNitemtradeList",
}


def parse_xml(status: int, text: str) -> list[dict]:
    """<item>마다 {태그: 값}. 오류면 ApiError."""
    t = (text or "").strip()
    if not t:
        raise _error_for("", "빈 응답", status)
    if "<!DOCTYPE" in t or "<!ENTITY" in t:  # 우리가 받을 응답에는 없다. 엔티티 폭탄을 막으려고 읽지 않는다
        raise ApiError("bad_response", str(status), "DOCTYPE이 든 XML")
    try:
        root = ET.fromstring(t)
    except ET.ParseError:
        raise _error_for("", "XML이 아닌 응답", status) from None
    code = (root.findtext(".//returnReasonCode") or root.findtext(".//resultCode") or "").strip()
    msg = (root.findtext(".//errMsg") or root.findtext(".//resultMsg") or "").strip()
    if "서비스키" in msg:  # 이 기관은 키 오류도 99(알 수 없는 오류)로 준다
        raise ApiError("auth", code, msg[:200])
    if code.lstrip("0") == "3" and code:  # NODATA
        return []
    if code.strip("0"):
        raise _error_for(code, msg, status)
    if not code or status != 200:
        raise _error_for("", msg or "resultCode 없음", status)
    return [{c.tag: (c.text or "").strip() for c in item} for item in root.iter("item")]


class EkapeClient:
    def __init__(self, key: str, *, base_url: str = EKAPE_URL, timeout_s: float = 30.0, user_agent: str = "auction-radar/0.1", transport: httpx.BaseTransport | None = None,
                 on_call: CallHook | None = None, allow: Callable[[str], None] | None = None, group: str = "meat"):
        key = (key or "").strip()
        if not key:
            raise ValueError("인증키가 비어 있습니다")
        self._key = unquote(key) if "%" in key else key
        self._http = httpx.Client(base_url=base_url, timeout=timeout_s, headers={"User-Agent": user_agent}, transport=transport)
        self._on_call = on_call
        self._allow = allow
        self._group = group  # 호출 기록에서 몫을 나누는 이름

    def close(self) -> None:
        self._http.close()

    def fetch(self, api: str, **params: str) -> list[dict]:
        if self._allow is not None:
            self._allow(api)  # 예산을 넘었으면 ApiError("budget")
        t0 = time.monotonic()
        err: ApiError | None = None
        rows: list[dict] = []
        try:
            r = self._http.get(EKAPE_PATHS[api], params={"serviceKey": self._key, **params})
            rows = parse_xml(r.status_code, r.text)
        except httpx.HTTPError as e:
            err = ApiError("network", type(e).__name__, redact(e, self._key))
        except ApiError as e:
            err = e
            err.message = redact(err.message, self._key)
        if self._on_call is not None:
            self._on_call(f"{self._group}.{api}", params, err, len(rows), len(rows), int((time.monotonic() - t0) * 1000))
        if err is not None:
            raise err from None
        return rows
