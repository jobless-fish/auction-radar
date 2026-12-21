"""데이터 모양 확인 보고서.

인증키를 받은 뒤 한 번 돌려 설계에 필요한 사실을 확인한다.
- 키가 통하는지(작은 코드표 하나로 먼저), 하루에 몇 건이 오는지
- 한 번에 몇 건까지 받을 수 있는지, 그때 몇 초 걸리는지 (100 → 500 → 1000)
- 새 행이 뒤에 붙는지(증분 수집 가정), 같은 페이지를 두 번 받으면 같은지
- 오늘 데이터가 얼마나 늦게 들어오는지, 낙찰일시와 거래정산일자의 관계
- 과거 날짜를 어디까지 조회할 수 있는지(실시간·정산)

요청마다 걸린 시간을 바로 찍어서 멈춘 것처럼 보이지 않게 한다. 실패도 정보이므로
한 요청이 실패해도 다음 항목으로 넘어간다(인증키 문제·한도 초과만 그 자리에서 멈춤).

출력에는 인증키도 요청 주소도 넣지 않는다. 공공데이터(이용허락 제한 없음)라 채팅에 붙여 넣어도 된다.
"""

from __future__ import annotations

import sys
import time
from collections import Counter
from collections.abc import Callable
from datetime import date

from .api import KIND_LABEL, ApiError, KatClient, Page, realtime_params, settle_params
from .timeutil import kst_day, kst_iso, parse_kst, shift_day

Out = Callable[[str], None]

# 확인용 설정: 한 요청을 이만큼까지 기다리고, 실패해도 다시 부르지 않는다(실패도 결과다).
PROBE_TIMEOUT_S = 75.0  # 포털이 60초에 끊고 05 오류를 주므로 그보다 조금 길게
PROBE_RETRY_WAITS_S: tuple[float, ...] = ()
SIZES = (100, 500, 1000)
MARKET = "110001"  # 서울 가락시장
LOOKBACK_DAYS = 6  # 기준일을 고를 때 어제부터 거슬러 볼 날 수 (휴장일 건너뛰기)
STOP_AFTER = 3  # 연속으로 이만큼 응답이 없으면 멈춘다 (기다려 봐야 같은 결과)

_API_NAME = {"realtime": "실시간", "settle": "정산", "markets": "도매시장 코드"}
_DAY = "cond[trd_clcln_ymd::EQ]"
_MKT = "cond[whsl_mrkt_cd::EQ]"


def _label(api: str, params: dict) -> str:
    parts = [_API_NAME.get(api, api)]
    if params.get(_DAY):
        parts.append(str(params[_DAY]))
    if params.get(_MKT):
        parts.append(f"시장 {params[_MKT]}")
    parts.append(f"{params.get('pageNo', 1)}쪽×{params.get('numOfRows', '?')}건")
    return " ".join(parts)


def _stdout(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()


class Progress:
    """요청을 보낼 때 한 줄을 열고, 응답이 오면 걸린 시간과 결과로 그 줄을 닫는다."""

    def __init__(self, write: Callable[[str], None] | None = None):
        self._write = write or _stdout
        self.calls = 0
        self.fails = 0
        self.slowest_ms = 0

    def start(self, api: str, params: dict, attempt: int) -> None:
        again = " (다시)" if attempt else ""
        self._write(f"    · {_label(api, params)}{again} 요청 … ")

    def done(self, api: str, params: dict, err: ApiError | None, rows: int, total: int, ms: int) -> None:
        self.calls += 1
        self.slowest_ms = max(self.slowest_ms, ms)
        sec = f"{ms / 1000:.1f}초"
        if err is None:
            self._write(f"{sec} · {rows:,}건 받음 (전체 {total:,})\n")
        else:
            self.fails += 1
            self._write(f"{sec} · 실패: {err}\n")

    def summary(self) -> str:
        return f"요청 {self.calls}회 · 실패 {self.fails}회 · 가장 오래 걸린 요청 {self.slowest_ms / 1000:.1f}초"


def _top(c: Counter, n: int = 8) -> str:
    return ", ".join(f"{k}({v})" for k, v in c.most_common(n)) or "-"


class ProbeStopped(Exception):
    """더 물어봐도 소용없어 보고서를 중간에 멈출 때."""


class _Guard:
    """요청 하나를 감싼다. 실패하면 한 줄 남기고 None. 키·한도 문제거나 연속으로 응답이 없으면 멈춘다."""

    def __init__(self, out: Out, stop_after: int):
        self.out = out
        self.stop_after = stop_after
        self.streak = 0  # 연속 무응답(연결 오류·시간 초과) 횟수

    def __call__(self, label: str, fn, *, fatal_ok: bool = False):
        try:
            result = fn()
        except ApiError as e:
            if e.fatal and not fatal_ok:  # 키 문제·한도 초과면 더 불러도 소용없다
                raise
            self.out(f"  ! {label}: 실패 ({KIND_LABEL.get(e.kind, e.kind)})")
            self.streak = self.streak + 1 if e.kind in ("network", "upstream") else 0
            if self.streak >= self.stop_after:
                raise ProbeStopped(f"연속 {self.streak}번 응답이 없어 보고서를 멈춥니다") from None
            return None
        self.streak = 0
        return result


def _weekday(day: str) -> str:
    try:
        return "월화수목금토일"[date.fromisoformat(day).weekday()]
    except ValueError:
        return "?"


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


def _pick_day(client: KatClient, today: str, market: str | None, guard: _Guard, out: Out) -> str:
    """어제부터 거슬러 올라가며 거래가 있는 첫 날을 고른다. 1건만 받아 전체 건수만 본다."""
    fallback = shift_day(today, -1)
    for back in range(1, LOOKBACK_DAYS + 1):
        d = shift_day(today, -back)
        pg = guard(d, lambda d=d: client.fetch("realtime", realtime_params(d, market), page_no=1, num_rows=1))
        if pg is None:
            continue
        out(f"  {d}({_weekday(d)}): {pg.total:,}건")
        if pg.total > 0:
            return d
    out(f"  최근 {LOOKBACK_DAYS}일에서 거래가 있는 날을 찾지 못해 어제({fallback})로 봅니다")
    return fallback


def _sizes(client: KatClient, day: str, market: str | None, guard: _Guard, out: Out) -> tuple[Page | None, int]:
    """100 → 500 → 1000으로 늘려 가며 한 번에 받을 수 있는 크기와 걸리는 시간을 잰다."""
    best: Page | None = None
    best_size = 0
    for size in SIZES:
        page = guard(f"{size}건", lambda size=size: client.fetch("realtime", realtime_params(day, market), page_no=1, num_rows=size))
        if page is None:
            out(f"  {size}건: 실패 → 더 키우지 않습니다")
            break
        if page.items and len(page.items) < size and page.total > len(page.items):
            out(f"  {size}건을 요청했는데 {len(page.items)}건만 옴 → 한 번에 {len(page.items)}건이 상한으로 보임")
            if best is None or len(page.items) > best_size:
                best, best_size = page, len(page.items)
            break
        best, best_size = page, size
        if page.total <= size:
            break  # 그날 전부가 한 쪽에 들어왔다. 더 키워 볼 수 없다
    if best is not None:
        out(f"  → 권장 한 번에 받을 건수: {best_size}건 (1쪽 {best.ms / 1000:.1f}초)")
    return best, best_size


def run_probe(
    client: KatClient,
    *,
    day: str | None = None,
    now: float | None = None,
    out: Out = print,
    timeout_s: float | None = None,
) -> None:
    now = now if now is not None else time.time()
    today = kst_day(now)

    out(f"auction-radar probe · 오늘 {today} (KST)")
    wait = f" 한 요청은 최대 {timeout_s:.0f}초까지 기다립니다." if timeout_s else ""
    out(f"요청마다 걸린 시간을 바로 보여 줍니다.{wait} 실패해도 다음 항목으로 넘어갑니다.")
    out("")

    guard = _Guard(out, STOP_AFTER)

    out("[0] 연결·인증키 확인 (작은 코드표 하나)")
    mk = guard("도매시장 코드", lambda: client.fetch("markets", page_no=1, num_rows=200), fatal_ok=True)
    if mk is not None:
        names = ", ".join(f"{i.get('whsl_mrkt_cd')} {i.get('whsl_mrkt_nm')}" for i in mk.items)
        out(f"  코드표 API 정상 · 도매시장 {mk.total}곳: {names}")
    else:
        out("  (코드표 API는 따로 활용신청해야 합니다. 신청 전이면 여기만 실패하고 실시간은 될 수 있습니다)")
    guard.streak = 0  # 코드표 실패는 실시간 판단과 따로 본다

    out("")
    probe_day = day or shift_day(today, -1)
    out(f"[1] 실시간 경매 API가 응답하나 ({probe_day}, 작은 요청 셋: 시장 하나 · 전국 · 비교용 정산)")
    filtered = guard(
        f"시장 {MARKET}", lambda: client.fetch("realtime", realtime_params(probe_day, MARKET), page_no=1, num_rows=10)
    )
    if filtered is not None:
        out(f"  시장 {MARKET}만: 그날 {filtered.total:,}건 · {filtered.ms / 1000:.1f}초 → 인증키가 실시간 API에 통함")
    nation = guard("전국", lambda: client.fetch("realtime", realtime_params(probe_day), page_no=1, num_rows=1))
    if nation is not None:
        out(f"  전국: 그날 {nation.total:,}건 · {nation.ms / 1000:.1f}초")
    guard.streak = 0  # 정산은 다른 API다. 같은 기관(농수산식품유통공사) 서버가 답하는지 비교용
    settle = guard(
        f"정산 시장 {MARKET}", lambda: client.fetch("settle", settle_params(probe_day, MARKET), page_no=1, num_rows=1), fatal_ok=True
    )
    if settle is not None:
        out(f"  정산 API(비교용): 그날 {settle.total:,}건 · {settle.ms / 1000:.1f}초")
    if filtered is None and nation is None:
        which = "실시간 경매 API만 응답하지 않습니다 (정산 API는 응답함)" if settle is not None else "실시간·정산 API 모두 응답하지 않습니다"
        raise ProbeStopped(f"{which}. 작은 요청에도 답이 없어 보고서를 멈춥니다")
    market = None if nation is not None else MARKET
    if market:
        out(f"  전국 조회가 응답하지 않아 이후는 시장 {MARKET}만 봅니다")

    out("")
    scope = f"시장 {market}" if market else "전국"
    if day:
        out(f"[2] 기준일 {day}({_weekday(day)})")
    else:
        out(f"[2] 기준일 고르기 ({scope}, 어제부터 거슬러 거래가 있는 날)")
        day = _pick_day(client, today, market, guard, out)
    out(f"  기준일 {day}({_weekday(day)})")

    out("")
    out(f"[3] 한 번에 몇 건까지 받을 수 있나 ({day} {scope}, " + " → ".join(str(x) for x in SIZES) + "건)")
    first, size = _sizes(client, day, market, guard, out)

    sample: list[dict] = []
    if first is not None and first.items:
        sample.extend(first.items)
        out("")
        out(f"[4] 정렬·증분 가정 ({day} {scope}, 한 번에 {size}건)")
        again = guard("같은 페이지 다시", lambda: client.fetch("realtime", realtime_params(day, market), page_no=1, num_rows=size))
        if again is not None:
            same = [str(sorted(i.items())) for i in again.items] == [str(sorted(i.items())) for i in first.items]
            out(f"  1쪽을 두 번 받으면: {'같음' if same else '다름(정렬이 고정되지 않음)'}")
        out(f"  1쪽 정렬: {_order(first.items)} · 낙찰일시 {_span(first.items)}")
        last_no = (first.total + size - 1) // size
        if last_no > 1:
            last = guard("마지막 페이지", lambda: client.fetch("realtime", realtime_params(day, market), page_no=last_no, num_rows=size))
            if last is not None:
                sample.extend(last.items)
                out(f"  마지막 {last_no}쪽: {len(last.items)}건 · 정렬 {_order(last.items)} · 낙찰일시 {_span(last.items)}")
                t1, tl = _times(first.items), _times(last.items)
                if t1 and tl:
                    verdict = "뒤쪽이 더 늦음 → 새 행이 뒤에 붙는다고 볼 수 있음" if min(tl) >= max(t1) else (
                        "앞쪽이 더 늦음 → 새 행이 앞에 붙음(증분 방향 반대)" if max(tl) <= min(t1) else "시각이 겹침 → 정렬 기준이 낙찰일시가 아님")
                    out(f"  1쪽 vs 마지막 쪽: {verdict}")
        else:
            out("  그날 전체가 한 쪽에 들어와 마지막 쪽 비교는 건너뜀")

    if sample:
        out("")
        out(f"[5] 표본 {len(sample)}건의 모양 (1쪽 + 마지막 쪽)")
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
    out(f"[6] 오늘({today}) 실시간 흐름 ({scope})")
    tp = guard("오늘 첫 페이지", lambda: client.fetch("realtime", realtime_params(today, market), page_no=1, num_rows=100))
    if tp is not None:
        out(f"  지금까지 {tp.total:,}건")
        if tp.total:
            last_no = (tp.total + 99) // 100
            lp = tp if last_no == 1 else guard("오늘 마지막 페이지", lambda: client.fetch("realtime", realtime_params(today, market), page_no=last_no, num_rows=100))
            pool = (tp.items or []) + (lp.items if lp is not None and lp is not tp else [])
            ts = _times(pool)
            if ts:
                newest = max(ts)
                out(f"  가장 늦은 낙찰일시 {kst_iso(newest)} → 지금보다 {int((now - newest) // 60)}분 전")

    out("")
    out(f"[7] 실시간 경매 과거 조회 (그날 전체 건수, {scope})")
    for back in (7, 30, 90, 180, 365):
        d = shift_day(day, -back)
        pg = guard(d, lambda d=d: client.fetch("realtime", realtime_params(d, market), page_no=1, num_rows=1))
        if pg is not None:
            out(f"  {d} ({back}일 전): {pg.total:,}건")

    out("")
    out(f"[8] 정산정보 {day} · 도매시장 {MARKET}")
    guard.streak = 0  # 정산은 다른 API다
    sp = guard("정산 첫 페이지", lambda: client.fetch("settle", settle_params(day, MARKET), page_no=1, num_rows=100), fatal_ok=True)
    if sp is not None:
        out(f"  전체 {sp.total:,}건 · 1쪽 {len(sp.items)}건 · {sp.ms / 1000:.1f}초")
        if sp.items:
            out("  등급: " + _top(Counter(i.get("grd_nm") for i in sp.items)))
            out("  크기: " + _top(Counter(i.get("sz_nm") for i in sp.items)))
            out("  품목: " + _top(Counter(i.get("gds_sclsf_nm") for i in sp.items), 10))
            ex = sp.items[0]
            keys = ("gds_sclsf_nm", "grd_nm", "sz_nm", "unit_qty", "unit_nm", "pkg_nm", "plor_nm", "unit_tot_qty", "lwprc", "avgprc", "hgprc", "totprc")
            out("  예: " + ", ".join(f"{k}={ex.get(k)!r}" for k in keys))
    out("  과거 조회:" if sp is not None else "  과거 조회: 첫 요청이 실패해 건너뜀")
    for back in (30, 365, 730, 1095, 1825) if sp is not None else ():
        d = shift_day(day, -back)
        pg = guard(d, lambda d=d: client.fetch("settle", settle_params(d, MARKET), page_no=1, num_rows=1))
        if pg is not None:
            out(f"    {d} ({back}일 전): {pg.total:,}건")

    out("")
    out("끝. 이 출력에는 인증키가 없습니다.")


def _f(v) -> float | None:
    try:
        return float(str(v).replace(",", ""))
    except (TypeError, ValueError):
        return None
