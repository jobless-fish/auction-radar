"""데이터 모양 확인 보고서.

인증키를 받은 뒤 한 번 돌려 설계에 필요한 사실을 확인한다.
- 하루에 몇 건이 오는지, 한 번에 몇 건까지 받을 수 있는지
- 새 행이 뒤에 붙는지(증분 수집 가정), 같은 페이지를 두 번 받으면 같은지
- 오늘 데이터가 얼마나 늦게 들어오는지, 낙찰일시와 거래정산일자의 관계
- 과거 날짜를 어디까지 조회할 수 있는지(실시간·정산)

출력에는 인증키도 요청 주소도 넣지 않는다. 공공데이터(이용허락 제한 없음)라 채팅에 붙여 넣어도 된다.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable

from .api import ApiError, KatClient, Page, realtime_params, settle_params
from .timeutil import kst_day, kst_iso, parse_kst, shift_day

Out = Callable[[str], None]


def _top(c: Counter, n: int = 8) -> str:
    return ", ".join(f"{k}({v})" for k, v in c.most_common(n)) or "-"


def _try(out: Out, label: str, fn):
    try:
        return fn()
    except ApiError as e:
        if e.fatal:  # 키 문제·한도 초과면 더 불러도 소용없다
            raise
        out(f"  ! {label}: {e}")
        return None


def _first_page(client: KatClient, day: str, out: Out) -> tuple[Page | None, int]:
    for size in (1000, 500, 100):
        try:
            page = client.fetch("realtime", realtime_params(day), page_no=1, num_rows=size)
        except ApiError as e:
            if e.kind in ("bad_request", "bad_response"):
                out(f"  numOfRows={size} 거절: {e}")
                continue
            raise
        cap = ""
        if page.items and len(page.items) < size and page.total > len(page.items):
            cap = f"  ← {size}건 요청에 {len(page.items)}건: 상한이 {len(page.items)}건으로 보임"
        out(f"  전체 {page.total:,}건 · 1쪽 {len(page.items)}건 (numOfRows={size}) · {page.ms}ms{cap}")
        return page, size
    return None, 0


def _times(items: list[dict]) -> list[int]:
    return [t for t in (parse_kst(i.get("scsbd_dt")) for i in items) if t is not None]


def _order(items: list[dict]) -> str:
    ts = _times(items)
    if len(ts) < 2:
        return "판단 불가"
    asc = sum(1 for a, b in zip(ts, ts[1:]) if b >= a)
    desc = sum(1 for a, b in zip(ts, ts[1:]) if b <= a)
    n = len(ts) - 1
    if asc == n:
        return "낙찰일시 오름차순"
    if desc == n:
        return "낙찰일시 내림차순"
    return f"섞임 (오름 {asc}/{n}, 내림 {desc}/{n})"


def _span(items: list[dict]) -> str:
    raw = sorted(str(i.get("scsbd_dt") or "") for i in items if i.get("scsbd_dt"))
    return f"{raw[0]} ~ {raw[-1]}" if raw else "-"


def run_probe(client: KatClient, *, day: str | None = None, now: float | None = None, out: Out = print) -> None:
    now = now if now is not None else time.time()
    today = kst_day(now)
    day = day or shift_day(today, -1)

    out(f"auction-radar probe · 기준일 {day} · 오늘 {today} (KST)")
    out("")
    out(f"[1] 실시간 경매 {day}")
    first, size = _try(out, "첫 페이지", lambda: _first_page(client, day, out)) or (None, 0)
    sample: list[dict] = []
    if first is not None and first.items:
        sample.extend(first.items)
        again = _try(out, "같은 페이지 다시", lambda: client.fetch("realtime", realtime_params(day), page_no=1, num_rows=size))
        if again is not None:
            same = [str(sorted(i.items())) for i in again.items] == [str(sorted(i.items())) for i in first.items]
            out(f"  1쪽을 두 번 받으면: {'같음' if same else '다름(정렬이 고정되지 않음)'}")
        out(f"  1쪽 정렬: {_order(first.items)} · 낙찰일시 {_span(first.items)}")
        last_no = (first.total + size - 1) // size
        if last_no > 1:
            last = _try(out, "마지막 페이지", lambda: client.fetch("realtime", realtime_params(day), page_no=last_no, num_rows=size))
            if last is not None:
                sample.extend(last.items)
                out(f"  마지막 {last_no}쪽: {len(last.items)}건 · 정렬 {_order(last.items)} · 낙찰일시 {_span(last.items)}")
                t1, tl = _times(first.items), _times(last.items)
                if t1 and tl:
                    verdict = "뒤쪽이 더 늦음 → 새 행이 뒤에 붙는다고 볼 수 있음" if min(tl) >= max(t1) else (
                        "앞쪽이 더 늦음 → 새 행이 앞에 붙음(증분 방향 반대)" if max(tl) <= min(t1) else "시각이 겹침 → 정렬 기준이 낙찰일시가 아님")
                    out(f"  1쪽 vs 마지막 쪽: {verdict}")

    if sample:
        out("")
        out(f"[2] 표본 {len(sample)}건의 모양 (1쪽 + 마지막 쪽)")
        fields = sorted({k for i in sample for k in i})
        empty = {f: sum(1 for i in sample if str(i.get(f) or "").strip() == "") for f in fields}
        out("  필드: " + ", ".join(f"{f}{'(빈값 ' + str(empty[f]) + ')' if empty[f] else ''}" for f in fields))
        out("  도매시장: " + _top(Counter(i.get("whsl_mrkt_nm") for i in sample)))
        out("  대분류: " + _top(Counter(i.get("gds_lclsf_nm") for i in sample)))
        out("  품목(소분류): " + _top(Counter(i.get("gds_sclsf_nm") for i in sample), 12))
        out("  단위: " + _top(Counter(f"{i.get('unit_qty')}{i.get('unit_nm')}" for i in sample)))
        out("  포장: " + _top(Counter(i.get("pkg_nm") for i in sample)))
        out("  매매방법: " + _top(Counter(i.get("trd_se") for i in sample)))
        ex = sample[0]
        out(f"  낙찰일시 형식 예: {ex.get('scsbd_dt')!r} · 거래정산일자 예: {ex.get('trd_clcln_ymd')!r}")
        rel = Counter()
        for i in sample:
            t = parse_kst(i.get("scsbd_dt"))
            d = str(i.get("trd_clcln_ymd") or "")
            if t is None or not d:
                rel["알 수 없음"] += 1
                continue
            k = kst_day(t)
            rel["같은 날" if k == d else ("정산일 전날 낙찰" if shift_day(k, 1) == d else ("정산일 다음 날 낙찰" if shift_day(d, 1) == k else "그 밖"))] += 1
        out("  낙찰일 vs 거래정산일: " + _top(rel))
        seq = Counter((i.get("whsl_mrkt_cd"), i.get("corp_cd"), i.get("auctn_seq")) for i in sample)
        dup = sum(1 for v in seq.values() if v > 1)
        out(f"  (시장, 법인, 경매고유번호) 겹침: {dup}개 조합 {'→ 고유하지 않음' if dup else '→ 표본 안에서는 고유'}")
        prices = sorted(p for p in (_f(i.get("scsbd_prc")) for i in sample) if p is not None)
        if prices:
            out(f"  낙찰가(원): 최저 {prices[0]:,.0f} · 중앙 {prices[len(prices) // 2]:,.0f} · 최고 {prices[-1]:,.0f}")

    out("")
    out(f"[3] 오늘({today}) 실시간 흐름")
    tp = _try(out, "오늘 첫 페이지", lambda: client.fetch("realtime", realtime_params(today), page_no=1, num_rows=100))
    if tp is not None:
        out(f"  지금까지 {tp.total:,}건")
        if tp.total:
            last_no = (tp.total + 99) // 100
            lp = tp if last_no == 1 else _try(out, "오늘 마지막 페이지", lambda: client.fetch("realtime", realtime_params(today), page_no=last_no, num_rows=100))
            pool = (tp.items or []) + (lp.items if lp is not None and lp is not tp else [])
            ts = _times(pool)
            if ts:
                newest = max(ts)
                out(f"  가장 늦은 낙찰일시 {kst_iso(newest)} → 지금보다 {int((now - newest) // 60)}분 전")

    out("")
    out("[4] 실시간 경매 과거 조회 (그날 전체 건수)")
    for back in (7, 30, 90, 180, 365):
        d = shift_day(day, -back)
        pg = _try(out, d, lambda d=d: client.fetch("realtime", realtime_params(d), page_no=1, num_rows=1))
        if pg is not None:
            out(f"  {d} ({back}일 전): {pg.total:,}건")

    out("")
    market = "110001"
    out(f"[5] 정산정보 {day} · 도매시장 {market}")
    sp = _try(out, "정산 첫 페이지", lambda: client.fetch("settle", settle_params(day, market), page_no=1, num_rows=100))
    if sp is not None:
        out(f"  전체 {sp.total:,}건 · 1쪽 {len(sp.items)}건 · {sp.ms}ms")
        if sp.items:
            out("  등급: " + _top(Counter(i.get("grd_nm") for i in sp.items)))
            out("  크기: " + _top(Counter(i.get("sz_nm") for i in sp.items)))
            out("  품목: " + _top(Counter(i.get("gds_sclsf_nm") for i in sp.items), 10))
            ex = sp.items[0]
            keys = ("gds_sclsf_nm", "grd_nm", "sz_nm", "unit_qty", "unit_nm", "pkg_nm", "plor_nm", "unit_tot_qty", "lwprc", "avgprc", "hgprc", "totprc")
            out("  예: " + ", ".join(f"{k}={ex.get(k)!r}" for k in keys))
    out("  과거 조회:")
    for back in (30, 365, 730, 1095, 1825):
        d = shift_day(day, -back)
        pg = _try(out, d, lambda d=d: client.fetch("settle", settle_params(d, market), page_no=1, num_rows=1))
        if pg is not None:
            out(f"    {d} ({back}일 전): {pg.total:,}건")

    out("")
    out("[6] 도매시장 코드표")
    mk = _try(out, "도매시장 코드", lambda: client.fetch("markets", page_no=1, num_rows=200))
    if mk is not None:
        out(f"  {mk.total}곳: " + ", ".join(f"{i.get('whsl_mrkt_cd')} {i.get('whsl_mrkt_nm')}" for i in mk.items))
    out("")
    out("끝. 이 출력에는 인증키가 없습니다.")


def _f(v) -> float | None:
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None

