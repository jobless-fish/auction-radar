"""고기·수산물 자료 확인 보고서.

화면을 만들기 전에 실제 응답으로 확인한다.
- 소·돼지: 낙찰 한 마리씩 시각과 함께 오는지, 얼마나 늦게 들어오는지
- 수산물: 산지공판장·부산국제수산·도소매 조사가격 가운데 어디에 실제로 들어 있는지

DB에 아무것도 쓰지 않는다. 출력에는 인증키도 요청 주소도 넣지 않는다. 한 자료가 실패해도 다음으로 넘어간다.
"""

from __future__ import annotations

import re
import statistics
import time
from collections import Counter
from collections.abc import Callable

from .api import ApiError, KatClient, Page, cond, realtime_params
from .ekape import EkapeClient
from .timeutil import kst_day, kst_iso, shift_day

Out = Callable[[str], None]

LOOKBACK_DAYS = 5
SAMPLE_HALL = "6228200903"  # 명세에 예로 나온 공판장
FISH_MARKET = "210005"  # 부산국제수산물도매시장
FISH = re.compile(r"수산|어류|생선|패류|갑각|연체|해조|고등어|갈치|오징어|명태|동태|조기|굴비|광어|넙치|우럭|삼치|꽁치|전복|새우|낙지|문어|바지락|홍합|멸치|미역|다시마")


def _num(v: object) -> float | None:
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _top(values, n: int = 8) -> str:
    return ", ".join(f"{k}({v})" for k, v in Counter(values).most_common(n)) or "-"


def _fields(rows: list[dict]) -> str:
    keys: dict[str, None] = {}
    for r in rows:
        keys.update(dict.fromkeys(r))
    return ", ".join(keys)


def _pairs(row: dict) -> str:
    return ", ".join(f"{k}={v}" for k, v in row.items() if v not in ("", None))


def _hhmm(v: object) -> int | None:
    """'1254' → 754분. 모양이 다르면 None."""
    s = str(v or "").replace(":", "").strip().zfill(4)[:4]
    if not s.isdigit() or int(s[:2]) > 23 or int(s[2:]) > 59:
        return None
    return int(s[:2]) * 60 + int(s[2:])


def _clock(m: int) -> str:
    return f"{m // 60:02d}:{m % 60:02d}"


class _Report:
    def __init__(self, out: Out):
        self.out = out
        self.verdicts: list[str] = []

    def call(self, label: str, fn):
        t0 = time.monotonic()
        try:
            res = fn()
        except ApiError as e:
            self.out(f"  · {label}: 실패 · {e} ({time.monotonic() - t0:.1f}초)")
            return None
        n = f"{len(res.items):,}건 받음 (전체 {res.total:,})" if isinstance(res, Page) else f"{len(res):,}건"
        self.out(f"  · {label}: {n} ({time.monotonic() - t0:.1f}초)")
        return res


def _livestock(rep: _Report, ek: EkapeClient, api: str, name: str, today: str, now: float) -> None:
    out = rep.out
    answered = False
    for back in range(LOOKBACK_DAYS + 1):
        day = shift_day(today, -back)
        rows = rep.call(f"{name} {day}", lambda: ek.fetch(api, auctDate=day.replace("-", "")))
        if rows is None:
            if back == 0:
                break  # 같은 요청을 날짜만 바꿔 되풀이하지 않는다
            continue
        answered = True
        if not rows:
            continue
        sold = [p for p in (_num(r.get("auctAmt")) for r in rows) if p]
        times = [m for m in (_hhmm(r.get("auctTime")) for r in rows) if m]
        out(f"    항목: {_fields(rows)}")
        out(f"    응답에 적힌 경매일: {_top(r.get('auctDate') for r in rows)}")
        out(f"    도매시장: {_top(r.get('abattNm') for r in rows)}")
        out(f"    등급: {_top(r.get('gradeNm') for r in rows)}")
        if api == "cattle":
            out(f"    품종: {_top(r.get('judgeBreedNm') for r in rows)}")
        else:
            out(f"    도축방법: {_top(r.get('skinYnNm') for r in rows)}")
        if sold:
            out(f"    낙찰가(원/kg): 최저 {min(sold):,.0f} · 중앙 {statistics.median(sold):,.0f} · 최고 {max(sold):,.0f} · 값 있는 행 {len(sold):,}/{len(rows):,}")
        late = ""
        if times:
            out(f"    경매시각: {_clock(min(times))} ~ {_clock(max(times))} · 서로 다른 시각 {len(set(times))}개")
            if back == 0:
                hm = kst_iso(now)[11:16]
                late = f", 가장 늦은 낙찰이 지금보다 {_hhmm(hm) - max(times)}분 전"  # type: ignore[operator]
        out(f"    예: {_pairs(rows[-1])}")
        when = "오늘" if back == 0 else day
        rep.verdicts.append(f"{name}: 들어 있음 · {when} {len(rows):,}건 · 건별 시각 {'있음' if times else '없음'}{late}")
        return
    rep.verdicts.append(f"{name}: " + (f"최근 {LOOKBACK_DAYS + 1}일에 행이 없음" if answered else "요청 실패"))


def _fishy(rows: list[dict]) -> list[dict]:
    return [r for r in rows if any(FISH.search(str(v)) for k, v in r.items() if k.endswith("_nm") and k not in ("whsl_mrkt_nm", "trhl_nm", "corp_nm"))]


def _show_kat(rep: _Report, rows: list[dict]) -> None:
    out = rep.out
    out(f"    항목: {_fields(rows)}")
    for k, label in (("whsl_mrkt_nm", "시장"), ("trhl_nm", "공판장"), ("gds_lclsf_nm", "대분류"), ("ctgry_nm", "부류"), ("gds_mclsf_nm", "중분류"), ("item_nm", "품목")):
        if any(r.get(k) for r in rows):
            out(f"    {label}: {_top((r.get(k) for r in rows), 12)}")
    fish = _fishy(rows)
    out(f"    수산물로 보이는 행: {len(fish):,}건")
    out(f"    예: {_pairs((fish or rows)[0])}")


def _trialhall(rep: _Report, kat: KatClient, today: str) -> None:
    """공판장 코드는 명세상 필수지만 목록이 없다. 코드 없이 먼저 물어 전체가 오는지 본다."""
    name = "산지공판장"
    fmt = None
    for back in range(LOOKBACK_DAYS + 1):
        day = shift_day(today, -back)
        shapes = [fmt] if fmt else ["%s", "compact"]
        for shape in shapes:
            ymd = day.replace("-", "") if shape == "compact" else day
            for hall in (None, SAMPLE_HALL):
                p = dict([cond("clcln_ymd", ymd)] + ([cond("trhl_cd", hall)] if hall else []))
                page = rep.call(
                    f"{name} {ymd} {'공판장 ' + hall if hall else '공판장 지정 없음'}",
                    lambda p=p: kat.fetch("trialhall", p, num_rows=1000),
                )
                if page is not None and page.items:
                    _show_kat(rep, page.items)
                    fish = len(_fishy(page.items))
                    rep.verdicts.append(f"{name}: {ymd} {page.total:,}건 · 받은 {len(page.items):,}건 가운데 수산물 {fish:,}건")
                    return
        if back == 1:
            break  # 이틀치(오늘·어제)를 두 가지 날짜 모양으로 봤다
    # 명세의 예 날짜로 한 번 더: 자료가 없는 것인지 요청이 틀린 것인지 가른다
    p = dict([cond("clcln_ymd", "20251204"), cond("trhl_cd", SAMPLE_HALL)])
    page = rep.call(f"{name} 명세 예시 날짜 20251204", lambda: kat.fetch("trialhall", p, num_rows=1000))
    if page is not None and page.items:
        _show_kat(rep, page.items)
        rep.verdicts.append(f"{name}: 명세 예시 날짜만 {page.total:,}건 (오늘·어제는 못 받음)")
    else:
        rep.verdicts.append(f"{name}: 받은 행이 없음")


def _fish_market(rep: _Report, kat: KatClient, today: str) -> None:
    name = "부산국제수산(실시간 경매 API)"
    seen = False
    for back in range(3):
        day = shift_day(today, -back)
        page = rep.call(f"{name} {day}", lambda: kat.fetch("realtime", realtime_params(day, FISH_MARKET), num_rows=1000))
        if page is None:
            continue
        seen = True
        if page.items:
            _show_kat(rep, page.items)
            rep.verdicts.append(f"{name}: {day} {page.total:,}건 · 받은 {len(page.items):,}건 가운데 수산물 {len(_fishy(page.items)):,}건")
            return
    rep.verdicts.append(f"{name}: " + ("최근 3일 0건" if seen else "요청 실패"))


def _survey(rep: _Report, kat: KatClient) -> None:
    name = "도·소매 조사가격(하루 한 번)"
    rows: list[dict] = []
    total = 0
    for no in range(1, 6):  # 품목이 많아도 5쪽까지만
        page = rep.call(f"{name} {no}쪽", lambda: kat.fetch("recent", page_no=no, num_rows=1000))
        if page is None:
            break
        rows += page.items
        total = page.total
        if not page.items or no * 1000 >= page.total:
            break
    if not rows:
        rep.verdicts.append(f"{name}: 받은 행이 없음")
        return
    _show_kat(rep, rows)
    fish = _fishy(rows)
    if fish:
        rep.out(f"    수산물 품목: {_top((r.get('item_nm') for r in fish), 40)}")
    rep.verdicts.append(f"{name}: {total:,}건 · 받은 {len(rows):,}건 가운데 수산물 {len(fish):,}건")


def run_probe_food(ek: EkapeClient, kat: KatClient, *, now: float | None = None, out: Out = print) -> int:
    """0 = 하나라도 행을 받음, 4 = 아무것도 못 받음."""
    now = time.time() if now is None else now
    today = kst_day(now)
    rep = _Report(out)
    out(f"auction-radar 고기·수산물 자료 확인 · {kst_iso(now)[:16].replace('T', ' ')} (KST)")
    out("요청 사이에 몇 초씩 걸릴 수 있습니다. 실패해도 다음 항목으로 넘어갑니다.")

    out("\n[1] 축산 도매시장과 경매 시간표")
    mk = rep.call("도매시장", lambda: ek.fetch("markets"))
    for r in mk or []:
        out(
            f"    {r.get('abattCode', '')} {r.get('auctionMarkgetNm', '')} · 소 {r.get('cowliveauctStartTime') or '-'}~{r.get('cowliveauctEndTime') or '-'}"
            f" · 돼지 {r.get('pigliveauctStartTime') or '-'}~{r.get('pigliveauctEndTime') or '-'}"
        )
    out("\n[2] 오늘 시장별 평균 (소·돼지)")
    sm = rep.call(f"경매시황 {today}", lambda: ek.fetch("summary", auctDate=today.replace("-", "")))
    for r in (sm or [])[:3]:
        out(f"    {_pairs(r)}")
    out("\n[3] 소 낙찰 한 마리씩")
    _livestock(rep, ek, "cattle", "소", today, now)
    out("\n[4] 돼지 낙찰 한 마리씩")
    _livestock(rep, ek, "pig", "돼지", today, now)
    out("\n[5] 산지공판장")
    _trialhall(rep, kat, today)
    out("\n[6] 부산국제수산물도매시장")
    _fish_market(rep, kat, today)
    out("\n[7] 도·소매 조사가격")
    _survey(rep, kat)

    out("\n== 정리 ==")
    for v in rep.verdicts:
        out(f"  - {v}")
    out("이 출력에는 인증키가 없습니다. 그대로 붙여 넣어도 됩니다.")
    bad = ("요청 실패", "행이 없음", "0건")
    return 4 if all(v.endswith(bad) for v in rep.verdicts) else 0
