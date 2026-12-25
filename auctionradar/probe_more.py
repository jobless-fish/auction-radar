"""새로 활용신청한 자료 다섯 가지 확인 보고서.

수집기에 붙이기 전에 실제 응답으로 확인한다: 값이 들어오는지, 며칠 자까지 있는지, 가격이 무엇의 가격인지.
- 부산 국제수산물도매시장 경락정보 (15056673), 수협 위판장별 위탁판매 (15056856): 활어 어종이 있는지
- 닭·오리·계란 가격 (15073985), 소고기 부위별·제주돼지 경락가격 (15057912)
- 관세청 품목별 국가별 수출입실적 (15100475): 양고기(HS 0204) 수입 단가

DB에 아무것도 쓰지 않는다. 출력에는 인증키도 요청 주소도 넣지 않는다. 한 자료가 실패해도 다음으로 넘어간다.
"""

from __future__ import annotations

import re
import statistics
import time
from collections import defaultdict
from collections.abc import Callable
from urllib.parse import unquote

import httpx

from .api import ApiError, redact
from .ekape import EKAPE_URL, parse_xml
from .probe_food import Out, _fields, _num, _pairs, _top
from .timeutil import kst_day, kst_iso, shift_day

GOV = "https://apis.data.go.kr"
URLS: dict[str, str] = {
    "busan": f"{GOV}/6260000/KjMarketAuction/getAuctionResult",
    "busan_total": f"{GOV}/6260000/KjMarketAuction/getAuctionResultTotal",
    "landing": f"{GOV}/1192000/select0040List/getselect0040List",
    "trade": f"{GOV}/1220000/nitemtrade/getNitemtradeList",
    "chicken_farm": f"{EKAPE_URL}/poultry/chickenSanji",
    "chicken": f"{EKAPE_URL}/poultry/chickenDomae",
    "native": f"{EKAPE_URL}/poultry/nativechichen",  # 기관이 적은 철자 그대로다
    "egg": f"{EKAPE_URL}/poultry/egg",
    "duck": f"{EKAPE_URL}/poultry/duck",
    "beef_cut": f"{EKAPE_URL}/auct/beefGrade",
    "jeju_pig": f"{EKAPE_URL}/auct/pigJejuGrade",
}
LANDING_FISH = ("넙치", "조피볼락", "참돔", "감성돔", "방어", "농어", "우렁쉥이", "문어")
RAW = re.compile(r"넙치|광어|볼락|우럭|돔|방어|부시리|농어|숭어|민어|가자미|도다리|쥐치|능성어|바리|전복|낙지|문어|우렁쉥이|멍게|해삼|개불")
SHEEP = "0204"  # 면양·산양 고기
PAGE_ROWS = 1000
MAX_PAGES = 4
LANDING_ROWS = 100  # 이 API는 한 쪽에 100건까지만 준다
LANDING_PAGES = 12
RETRY_WAIT_S = 3.0
BACK_DAYS = (0, 1, 2, 3, 4, 7, 14, 30, 60)


class MoreClient:
    def __init__(self, key: str, *, timeout_s: float = 40.0, user_agent: str = "auction-radar/0.1", transport: httpx.BaseTransport | None = None):
        key = (key or "").strip()
        if not key:
            raise ValueError("인증키가 비어 있습니다")
        self._key = unquote(key) if "%" in key else key
        self._http = httpx.Client(timeout=timeout_s, headers={"User-Agent": user_agent}, transport=transport)

    def close(self) -> None:
        self._http.close()

    def fetch(self, api: str, **params: str | int) -> tuple[list[dict], int]:
        """(행, 전체 건수). 연결 오류와 서버 오류만 한 번 더 해 본다."""
        for attempt in (0, 1):
            try:
                return self._once(api, params)
            except ApiError as e:
                if attempt or e.kind not in ("network", "server", "upstream"):
                    raise
                time.sleep(RETRY_WAIT_S)
        raise AssertionError

    def _once(self, api: str, params: dict) -> tuple[list[dict], int]:
        try:
            r = self._http.get(URLS[api], params={"serviceKey": self._key, **params})
        except httpx.HTTPError as e:
            raise ApiError("network", type(e).__name__, redact(e, self._key)) from None
        try:
            rows = parse_xml(r.status_code, r.text)
        except ApiError as e:
            head = " ".join(r.text.split())[:160] if "resultCode" not in r.text and "returnReasonCode" not in r.text else ""
            raise ApiError(e.kind, e.code, redact(f"{e.message} {head}".strip(), self._key)) from None
        m = re.search(r"<totalCount>\s*(\d+)", r.text)
        return rows, int(m[1]) if m else len(rows)


class _Report:
    def __init__(self, out: Out, cl: MoreClient):
        self.out, self.cl = out, cl
        self.verdicts: list[tuple[bool, str]] = []

    def call(self, label: str, api: str, **params) -> tuple[list[dict], int] | None:
        t0 = time.monotonic()
        try:
            rows, total = self.cl.fetch(api, **params)
        except ApiError as e:
            self.out(f"  · {label}: 실패 · {e} ({time.monotonic() - t0:.1f}초)")
            return None
        self.out(f"  · {label}: {len(rows):,}건 받음 (전체 {total:,}, {time.monotonic() - t0:.1f}초)")
        return rows, total

    def latest(self, label: str, api: str, today: str, params: Callable[[str], dict],
               filled: Callable[[dict], bool] = bool) -> tuple[str, list[dict], int] | None | bool:
        """오늘부터 거슬러 올라가 값이 있는 첫날. 요청이 실패하면 None, 끝까지 비어 있으면 False."""
        for back in BACK_DAYS:
            day = shift_day(today, -back)
            got = self.call(f"{label} {day}", api, **params(day.replace("-", "")))
            if got is None:
                return None  # 같은 요청을 날짜만 바꿔 되풀이하지 않는다
            if any(map(filled, got[0])):
                return day, *got
        return False

    def miss(self, name: str, got: None | bool) -> None:
        self.verdicts.append((False, f"{name}: " + ("요청 실패" if got is None else f"최근 {BACK_DAYS[-1]}일 가운데 물어본 날에 값이 없음")))


def _more_pages(rep: _Report, label: str, api: str, rows: list[dict], total: int, params: dict, pages: int = MAX_PAGES) -> list[dict]:
    for no in range(2, pages + 1):
        if len(rows) >= total:
            break
        got = rep.call(f"{label} {no}쪽", api, **{**params, "pageNo": no})
        if not got or not got[0]:
            break
        rows = rows + got[0]
    return rows


def _prices(out: Out, rows: list[dict], name: str, price: Callable[[dict], float | None], unit: str) -> None:
    by: dict[str, list[float]] = defaultdict(list)
    for r in rows:
        p = price(r)
        if p:
            by[r.get(name) or "-"].append(p)
    for k, v in sorted(by.items(), key=lambda kv: -len(kv[1]))[:25]:
        out(f"      {k}: {len(v):,}건 · 최저 {min(v):,.0f} · 중앙 {statistics.median(v):,.0f} · 최고 {max(v):,.0f} {unit}")


def _busan(rep: _Report, today: str) -> None:
    """하루만 보면 활어가 없는 날일 수 있어 열흘치를 날마다 본다."""
    name, out = "부산 국제수산물도매시장", rep.out
    rows: list[dict] = []
    days = 0
    for back in range(11):
        day = shift_day(today, -back)
        p = {"pageNo": 1, "numOfRows": PAGE_ROWS, "resultType": "xml", "auDate": day.replace("-", "")}
        got = rep.call(f"{name} {day}", "busan", **p)
        if got is None:
            break
        if got[0]:
            days += 1
            rows += _more_pages(rep, f"{name} {day}", "busan", *got, p)
    if not rows:
        return rep.miss(name, None if got is None else False)
    live = [r for r in rows if "활" in (r.get("fishName") or "")[:4]]
    out(f"    날짜별 건수: {_top((r.get('auDate') for r in rows), 11)}")
    out(f"    도매법인: {_top(r.get('compName') for r in rows)}")
    out(f"    품목: {_top((r.get('fishName') for r in rows), 30)}")
    out(f"    활어 품목: {_top((r.get('fishName') for r in live), 40)}")
    for r in (live or rows)[:4]:
        out(f"    예: {_pairs(r)}")
    out("    낙찰가를 그대로 읽으면 (한 상자 값인지 kg 값인지는 이 숫자로 가린다)")
    _prices(out, live or rows, "fishName", lambda r: _num(r.get("acceptCost")), "원")
    raw = sum(bool(RAW.search(r.get("fishName") or "")) for r in live)
    rep.verdicts.append((True, f"{name}: 열흘 가운데 {days}일에 {len(rows):,}건 · 활어 {len(live):,}건(횟감 어종 {raw:,}건)"))


def _landing(rep: _Report, today: str) -> None:
    name, out = "수협 위판장", rep.out
    p = lambda d: {"pageNo": 1, "numOfRows": LANDING_ROWS, "type": "xml", "baseDt": d}  # noqa: E731
    got = rep.latest(name, "landing", today, p)
    if not got:
        return rep.miss(name, got)  # type: ignore[arg-type]
    day, rows, total = got  # type: ignore[misc]
    rows = _more_pages(rep, f"{name} {day}", "landing", rows, total, p(day.replace("-", "")), LANDING_PAGES)
    live = [r for r in rows if "활" in (r.get("kdfshSttusNm") or "")]
    out(f"    항목: {_fields(rows)}")
    out(f"    응답에 적힌 날짜: {_top(r.get('csmtDe') for r in rows)}")
    out(f"    상태: {_top(r.get('kdfshSttusNm') for r in rows)}")
    out(f"    위판장: {_top((r.get('csmtmktNm') for r in rows), 15)}")
    out(f"    활어 품목: {_top((r.get('mprcStdCodeNm') for r in live), 40)}")
    for r in (live or rows)[:3]:
        out(f"    예: {_pairs(r)}")

    def per_kg(r: dict) -> float | None:
        amt, kg = _num(r.get("csmtAmount")), _num(r.get("csmtWt"))
        return amt / kg if amt and kg else None

    out("    위판금액 ÷ 위판중량")
    _prices(out, live, "mprcStdCodeNm", per_kg, "원/kg")
    out("    어종 이름으로 골라 받아지는지")
    for fish in LANDING_FISH:
        got = rep.call(f"{name} {day} {fish}", "landing", **p(day.replace("-", "")), mprcStdCodeNm=fish)
        if got is None:
            break
        if got[0]:
            out(f"      이름 {_top((r.get('mprcStdCodeNm') for r in got[0]), 5)} · 상태 {_top(r.get('kdfshSttusNm') for r in got[0])}")
            _prices(out, got[0], "kdfshSttusNm", per_kg, "원/kg")
    raw = sum(bool(RAW.search(r.get("mprcStdCodeNm") or "")) for r in live)
    rep.verdicts.append((True, f"{name}: {day} {total:,}건 · 받은 {len(rows):,}건 가운데 활어 {len(live):,}건(횟감 어종 {raw:,}건)"))


def _poultry(rep: _Report, today: str) -> None:
    start, end = shift_day(today, -10).replace("-", ""), today.replace("-", "")
    base = {"startYmd": start, "endYmd": end, "pageNo": 1, "numOfRows": 50}
    for label, api, extra in (("닭고기 도매", "chicken", {}), ("육계 산지", "chicken_farm", {"type": 1}), ("토종닭", "native", {}),
                              ("계란 산지", "egg", {"type": 1}), ("계란 도매", "egg", {"type": 2}), ("오리 산지", "duck", {"type": 1}), ("오리 도매", "duck", {"type": 2})):
        got = rep.call(f"{label} 최근 10일", api, **base, **extra)
        if not got or not got[0]:
            rep.verdicts.append((False, f"{label}: " + ("요청 실패" if got is None else "최근 10일에 값이 없음")))
            continue
        rows = sorted(got[0], key=lambda r: str(r.get("modYmd")))
        for r in {r.get("typeName"): r for r in rows}.values():
            rep.out(f"    예: {_pairs(r)}")
        rep.verdicts.append((True, f"{label}: {len(rows)}건 · 마지막 발표일 {rows[-1].get('modYmd')}"))


def _cuts(rep: _Report, today: str) -> None:
    for name, api, count, show in (("소고기 부위별", "beef_cut", "hanBoxCnt", ("cutmeatName", "hanAvgT", "hanBoxCnt", "yukAvgT", "yukBoxCnt")),
                            ("제주 돼지", "jeju_pig", "totCnt", ("gradeName", "totPrice", "totCnt", "publicTotPrice", "blackTotPrice", "blackTotCnt"))):
        got = rep.latest(name, api, today, lambda d: {"startYmd": d, "endYmd": d}, lambda r: bool(_num(r.get(count))))
        if not got:
            rep.miss(name, got)  # type: ignore[arg-type]
            continue
        day, rows, _ = got  # type: ignore[misc]
        for r in rows[:30]:
            rep.out("      " + _pairs({k: r.get(k) for k in show}))
        rep.verdicts.append((True, f"{name}: {day} {len(rows):,}줄"))


def _sheep(rep: _Report, today: str) -> None:
    y, m = int(today[:4]), int(today[5:7])
    ym = lambda back: f"{(y * 12 + m - 1 - back) // 12}{(y * 12 + m - 1 - back) % 12 + 1:02d}"  # noqa: E731
    for cc, country in (("AU", "호주"), ("NZ", "뉴질랜드")):
        name = f"양고기 수입 {country}"
        got = rep.call(f"{name} {ym(5)}~{ym(1)}", "trade", strtYymm=ym(5), endYymm=ym(1), hsSgn=SHEEP, cntyCd=cc)
        rows = got[0] if got else []
        if not rows:
            rep.verdicts.append((False, f"{name}: " + ("요청 실패" if got is None else "값이 없음")))
            continue
        for r in rows[-3:]:
            usd, kg = _num(r.get("impDlr")), _num(r.get("impWgt"))
            rep.out(f"      {_pairs(r)}" + (f" → {usd / kg:,.2f}달러/kg" if usd and kg else ""))
        rep.verdicts.append((True, f"{name}: {len(rows)}줄"))


def run_probe_more(cl: MoreClient, *, now: float | None = None, out: Out = print) -> int:
    """0 = 하나라도 값을 받음, 4 = 아무것도 못 받음."""
    now = time.time() if now is None else now
    today = kst_day(now)
    rep = _Report(out, cl)
    out(f"auction-radar 새 자료 확인 · {kst_iso(now)[:16].replace('T', ' ')} (KST)")
    out("몇 분 걸릴 수 있습니다. 실패해도 다음 항목으로 넘어갑니다.")
    for title, step in (("[1] 부산 국제수산물도매시장 경락", _busan), ("[2] 수협 위판장별 위탁판매", _landing), ("[3] 닭·오리·계란", _poultry),
                        ("[4] 소고기 부위별·제주 돼지", _cuts), ("[5] 양고기 수입 단가", _sheep)):
        out(f"\n{title}")
        step(rep, today)
    out("\n== 정리 ==")
    for _, v in rep.verdicts:
        out(f"  - {v}")
    out("이 출력에는 인증키가 없습니다. 그대로 붙여 넣어도 됩니다.")
    return 0 if any(ok for ok, _ in rep.verdicts) else 4
