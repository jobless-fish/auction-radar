"""상시 수집 루프 (auction-radar run).

작업 아홉 가지를 각자 간격으로 돌린다.
- 코드표(하루 한 번) → 실시간 경매(2분마다 증분, 한 시간마다 전체 재동기화) → 소·돼지 경매(3분마다, 경매 시간에만)
  → 정산정보(3시간마다) → 도·소매 조사가격(3시간마다) → 시세 집계(10분마다) → 예측·채점(한 시간마다) → 발주(가상 체인, 10분마다) → 정리(하루 한 번)

실패하면 그 작업만 간격을 두 배씩 늘린다(최대 30분). 기관 서버가 멈춘 동안 같은 요청을 퍼붓지 않기 위해서다.
- 인증키 문제: 모든 작업을 한 시간 쉬었다 다시 본다(포털 반영이 늦는 경우가 있다).
  소·돼지와 조사가격은 활용신청이 따로라, 그 작업만 쉰다(채소 수집은 그대로 간다).
- 포털 한도·스스로 정한 예산을 다 썼으면: 그 작업은 다음 날(KST 자정 5분 뒤)까지 쉰다.
  이 일이 생기지 않도록 하루 몫을 시간에 고르게 나눠 쓴다: 남은 몫을 남은 시간으로 나눠, 모자라면 간격을 늘린다(늦어도 한 시간에 한 번).
- 전체 재동기화와 지난 정산 채우기처럼 미뤄도 되는 일은 지금까지의 몫보다 덜 썼을 때만 한다.

루프의 상태는 DB meta('runner')에 JSON으로 남기고, 운영 화면이 그것을 읽는다. 1분마다 심장 박동을 남겨
화면이 "수집기가 멈췄는지"를 알 수 있게 한다.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass, field, fields
from datetime import datetime
from statistics import median

from . import analysis, db, forecast, orders, prices, units
from .api import KIND_LABEL, ApiError
from .collect import Collector
from .config import Settings
from .timeutil import KST, kst_day, shift_day

log = logging.getLogger("auction-radar.run")

COSTS = 9  # 한 번에 드는 호출 수를 어림할 때 보는 최근 실행 수
HEARTBEAT_S = 60  # 할 일이 없어도 이 간격으로 깨어나 상태를 남긴다
META_KEY = "runner"
MEAT_LOOK = 2.5  # 소·돼지를 한 번 들여다보는 데 드는 호출(새 낙찰이 없어도 소 1, 돼지 1, 반쯤 찬 쪽)
PACED = ("realtime", "meat", "settle", "survey")  # 하루 호출 몫을 나눠 쓰는 작업. 코드표는 하루 한 번이라 뺀다


@dataclass
class Job:
    name: str
    label: str
    every_s: int
    fn: Callable[[], str] = field(repr=False)
    api: str = ""  # 예산을 세는 API 이름 (정보용)
    next_at: float = 0.0
    last_run_at: int | None = None
    last_ok_at: int | None = None
    last_ms: int = 0
    streak: int = 0  # 연속 실패
    runs: int = 0
    fails: int = 0
    last_result: str = ""
    last_error: str = ""
    last_error_kind: str = ""
    last_error_code: str = ""  # 포털 결과 코드(05 등). 화면에 짧게 보일 때 쓴다
    solo: bool = False  # 활용신청이 따로인 자료: 인증키 문제가 나도 이 작업만 쉰다
    hold: str = ""  # 쉬는 까닭(한도·예산)
    costs: list[int] = field(default_factory=list)  # 최근 몇 번 실행에 든 호출 수

    def public(self) -> dict:
        d = {f.name: getattr(self, f.name) for f in fields(self) if f.name != "fn"}
        d["next_at"] = int(self.next_at)
        return d


def next_kst_midnight(now: float) -> float:
    from datetime import datetime, timedelta

    t = datetime.fromtimestamp(now, KST)
    nxt = (t + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return nxt.timestamp()


def poll_days(now: float, s: Settings) -> list[str]:
    """실시간 경매를 볼 거래정산일자들. 오늘은 늘, 어제는 정오 전까지, 내일은 18시부터."""
    from datetime import datetime

    today = kst_day(now)
    hour = datetime.fromtimestamp(now, KST).hour
    days = []
    if hour < s.poll_yesterday_until_h:
        days.append(shift_day(today, -1))
    days.append(today)
    if hour >= s.poll_tomorrow_from_h:
        days.append(shift_day(today, 1))
    return days


class Runner:
    def __init__(
        self,
        conn: sqlite3.Connection,
        collector: Collector | None,
        settings: Settings,
        *,
        now: Callable[[], float] = time.time,
    ):
        self.conn = conn
        self.col = collector
        self.s = settings
        self._now = now
        self.started_at = int(now())
        self.hold_until = 0.0
        self.hold_reason = ""
        self.state = "starting"
        self.message = ""
        self.jobs: list[Job] = [
            Job("codes", "코드표", settings.codes_every_s, self._codes, api="codes"),
            Job("realtime", "실시간 경매", settings.poll_every_s, self._realtime, api="realtime"),
            *([Job("meat", "소·돼지 경매", settings.meat_every_s, self._meat, api="meat", solo=True)] if collector and collector.food.ek else []),
            Job("settle", "정산정보", settings.settle_every_s, self._settle, api="settle"),
            Job("survey", "조사가격", settings.survey_every_s, self._survey, api="survey", solo=True),
            *([Job("quotes", "닭·계란·수입 단가", settings.quote_every_s, self._quotes, api="quote", solo=True)] if collector and collector.quotes else []),
            *([Job("landing", "산지 위판장", settings.landing_every_s, self._landing, api="landing", solo=True)] if collector and collector.landing else []),
            Job("rollup", "시세 집계", settings.rollup_every_s, self._rollup),
            Job("forecast", "예측·채점", settings.forecast_every_s, self._forecast),
            Job("orders", "가상 식당 체인", settings.orders_every_s, self._orders),
            Job("purge", "정리", settings.purge_every_s, self._purge),
        ]
        self._restore(load_status(conn))

    def _restore(self, saved: dict | None) -> None:
        """다시 시작해도(자동 업데이트 등) 일정을 이어 간다.

        잘 돌던 작업은 남은 일정을 그대로 따르고, 실패 중이던 작업은 바로 한 번 다시 본다
        (새 인증키를 넣고 다시 시작한 경우 곧바로 확인되도록). 연속 실패 횟수는 이어 센다.
        """
        if not saved:
            return
        old = {j.get("name"): j for j in saved.get("jobs") or [] if isinstance(j, dict)}
        for job in self.jobs:
            o = old.get(job.name)
            if not o:
                continue
            for k in ("last_run_at", "last_ok_at", "last_ms", "last_result", "last_error", "last_error_kind", "last_error_code"):
                if o.get(k) is not None:
                    setattr(job, k, o[k])
            job.costs = [int(c) for c in o.get("costs") or []][-COSTS:]
            job.streak = int(o.get("streak") or 0)
            if not job.streak:
                job.next_at = float(o.get("next_at") or 0)
            if job.name == "rollup" and self.conn and units.stale(self.conn, self._now()):
                job.next_at = 0.0
            if job.name == "quotes" and self.col and self.col.quotes and self.col.quotes.behind():
                job.next_at = 0.0  # 새로 더한 자료를 다음 차례까지 기다리지 않는다

    # ---- 하루 몫 나눠 쓰기 ----------------------------------------------------
    def _budget(self, api: str) -> int:
        return self.s.meat_daily_budget if api == "meat" else self.s.daily_call_budget

    def _room(self, api: str) -> int:
        """하루 몫을 24시간에 고르게 나눴을 때 지금까지의 몫(한 시간 앞당겨 준다)에서 쓴 것을 뺀 수. 미뤄도 되는 일에 쓴다."""
        now = self._now()
        gone = 86400 - (next_kst_midnight(now) - now)
        return int(self._budget(api) * min(1.0, (gone + 3600) / 86400)) - db.used_today(self.conn, api, int(now))

    def _batch(self) -> int:
        return max(0, min(self.s.settle_backfill_batch, self._room("settle")))

    def _every(self, job: Job) -> float:
        """다음 차례까지의 초. 이대로 부르면 하루 몫이 모자랄 때만 남은 시간에 맞춰 늘린다."""
        if job.name not in PACED or not job.costs:
            return job.every_s
        now = self._now()
        end = next_kst_midnight(now)
        if job.name == "meat":  # 경매 시간에만 부르므로 그 시간 안에서 나눈다
            hour = datetime.fromtimestamp(now, KST).hour
            if not self.s.meat_from_h <= hour < self.s.meat_until_h:
                return job.every_s
            end -= (24 - self.s.meat_until_h) * 3600
        left = self._budget(job.api) * (1 - self.s.pace_keep) - db.used_today(self.conn, job.api, int(now))
        need = (end - now) * max(1, median(job.costs)) / left if left > 0 else self.s.pace_max_s
        if job.name == "meat":  # 새 낙찰을 받는 쪽수는 간격과 상관없이 든다. 그 몫을 먼저 떼고, 들여다보는 데 드는 호출만 나눈다
            ahead = self.col.food.pages_ahead()  # type: ignore[union-attr]
            if 0 < ahead < left:
                need = min(need, (end - now) * MEAT_LOOK / (left - ahead))
        return max(job.every_s, min(need, self.s.pace_max_s))

    # ---- 작업 -------------------------------------------------------------
    def _codes(self) -> str:
        out = self.col.refresh_codes()  # type: ignore[union-attr]
        return f"{len(out)}종 {sum(out.values()):,}행"

    def _realtime(self) -> str:
        now = self._now()
        allow = self._room("realtime") > 0
        parts = []
        for day in poll_days(now, self.s):
            for r in self.col.poll(day, allow_resync=allow):  # type: ignore[union-attr]
                scope = "전국" if r.scope == "*" else r.scope
                extra = f" · 재동기화에서 처음 본 행 {r.missed}" if r.mode == "resync" else ""
                parts.append(f"{day[5:]} {scope} {_MODE.get(r.mode, r.mode)} 새 행 {r.new:,}/전체 {r.total:,}{extra}")
        if not allow:
            parts.append("지금까지의 호출 몫을 넘어 재동기화 건너뜀")
        return " · ".join(parts)

    def _settle(self) -> str:
        col = self.col
        assert col is not None
        today = kst_day(self._now())
        markets = col.markets()
        refreshed = new = 0
        for i in range(1, self.s.settle_refresh_days + 1):
            day = shift_day(today, -i)
            for m in markets:
                r = col.settle_day(day, m)
                refreshed += 1
                new += r.new
        again = col.recheck_settle(end_day=shift_day(today, -(self.s.settle_refresh_days + 1)), days=self.s.settle_recheck_days,
                                   limit=self._batch())
        new += sum(r.new for r in again)
        back = col.backfill_settle(
            self.s.settle_backfill_days,
            end_day=shift_day(today, -(self.s.settle_refresh_days + 1)),
            markets=markets,
            limit=self._batch(),
        )
        filled = [r for r in back if not r.skipped]
        new += sum(r.new for r in filled)
        return f"최근 {self.s.settle_refresh_days}일 {refreshed}쌍 다시 · 덜 찬 날 {len(again)}쌍 다시 · 지난날 {len(filled)}쌍 채움 · 새 행 {new:,}"

    def _meat(self) -> str:
        return self.col.food.poll_meat()  # type: ignore[union-attr]

    def _survey(self) -> str:
        return self.col.food.poll_survey()  # type: ignore[union-attr]

    def _quotes(self) -> str:
        return self.col.quotes.poll()  # type: ignore[union-attr]

    def _landing(self) -> str:
        return self.col.landing.poll()  # type: ignore[union-attr]

    def _rollup(self) -> str:
        out = prices.rollup(self.conn, self._now())
        extra = units.refresh(self.conn, self._now()) or analysis.run(self.conn, self._now())  # 무거운 일은 한 번에 하나만
        return f"{out} · {extra}" if extra else out

    def _forecast(self) -> str:
        return forecast.run(self.conn, self._now())

    def _orders(self) -> str:
        return orders.run(self.conn, self._now())

    def _purge(self) -> str:
        out = self.col.purge()  # type: ignore[union-attr]
        names = {"trades": "낙찰", "settlements": "정산", "daily_items": "시세 집계", "forecasts": "예측", "chain": "가상 체인 기록", "calls": "호출 기록", "food": "고기·수산물", "quotes": "닭·계란·수입 단가", "landing": "산지 위판장"}
        return "지움: " + ", ".join(f"{names.get(k, k)} {v:,}행" for k, v in out.items())

    # ---- 돌리기 -----------------------------------------------------------
    def _backoff(self, job: Job) -> float:
        """연속 실패 뒤 다시 볼 때까지의 초.

        짧은 작업(실시간 2분)은 4분·8분…으로 늘려 최대 30분까지.
        긴 작업(정산 3시간·코드표 하루)은 원래 간격까지 기다리지 않고 30분 뒤 다시 본 뒤 1시간·2시간…으로 늘려 원래 간격까지.
        """
        first = min(job.every_s * 2, self.s.max_backoff_s)
        cap = max(self.s.max_backoff_s, job.every_s)
        return float(min(first * 2 ** max(0, job.streak - 1), cap))

    def run_job(self, job: Job) -> None:
        now = self._now()
        job.last_run_at = int(now)
        job.runs += 1
        t0 = time.monotonic()
        before = db.used_today(self.conn, job.api, int(now)) if job.name in PACED else 0
        try:
            result = job.fn()
        except ApiError as e:
            job.fails += 1
            job.streak += 1
            job.last_error = str(e)[:300]
            job.last_error_kind = e.kind
            job.last_error_code = e.code
            if e.kind == "auth" and job.solo:
                job.next_at = now + self.s.auth_hold_s
            elif e.kind == "auth":
                self.hold_until = now + self.s.auth_hold_s
                self.hold_reason = f"{KIND_LABEL['auth']}: {self.s.auth_hold_s // 60}분 뒤 다시 확인"
                for j in self.jobs:
                    j.next_at = max(j.next_at, self.hold_until)
            elif e.kind in ("quota", "budget"):
                job.hold = f"{KIND_LABEL[e.kind]}: 다음 날까지 쉼"
                job.next_at = next_kst_midnight(now) + 300
            else:
                job.next_at = now + self._backoff(job)
            log.warning("%s 실패(%d회째 연속): %s → %d초 뒤", job.label, job.streak, job.last_error, int(job.next_at - now))
        except Exception as e:  # 코드 문제: 기록하고 물러선다. 루프는 살아 있게 둔다
            job.fails += 1
            job.streak += 1
            job.last_error = f"{type(e).__name__}: {e}"[:300]
            job.last_error_kind = "internal"
            job.last_error_code = ""
            job.next_at = now + self._backoff(job)
            log.exception("%s 처리 중 예상하지 못한 오류", job.label)
        else:
            job.streak = 0
            job.hold = ""
            job.last_ok_at = int(self._now())
            if job.name in PACED:
                cost = self.col.food.live_calls if job.name == "meat" else db.used_today(self.conn, job.api, int(now)) - before  # type: ignore[union-attr]
                if cost > 0:
                    job.costs = [*job.costs, cost][-COSTS:]
            every = self._every(job)
            if every > job.every_s * 1.05:
                result = f"하루 몫에 맞춰 {every / 60:.0f}분 간격 · {result}"
            job.last_result = result[:400]
            job.next_at = now + every
            log.info("%s: %s", job.label, job.last_result)
        finally:
            job.last_ms = int((time.monotonic() - t0) * 1000)

    def step(self) -> float:
        """할 때가 된 작업을 차례로 돌리고 상태를 남긴다. 다음 작업까지 남은 초를 돌려준다."""
        if self.col is None:
            self.state, self.message = "nokey", "인증키가 없습니다: 서버에서 설치 스크립트를 --set-key로 다시 실행하세요"
            self.save()
            return HEARTBEAT_S
        now = self._now()
        if now >= self.hold_until:
            self.hold_reason = ""
            for job in self.jobs:
                if self._now() >= job.next_at:
                    self.state, self.message = "running", f"{job.label} 수집 중"
                    self.save()
                    self.run_job(job)
        self._settle_state()
        self.save()
        nxt = min(j.next_at for j in self.jobs)
        return max(1.0, min(HEARTBEAT_S, nxt - self._now()))

    def _settle_state(self) -> None:
        failing = [j for j in self.jobs if j.streak]
        if self.hold_reason and self._now() < self.hold_until:
            self.state, self.message = "hold", self.hold_reason
        elif failing:
            names = ", ".join(f"{j.label}({j.streak}회)" for j in failing)
            self.state, self.message = "backoff", f"연속 실패로 간격을 늘림: {names}"
        else:
            self.state, self.message = "ok", "정상"

    def status(self) -> dict:
        return {
            "pid": os.getpid(),
            "started_at": self.started_at,
            "updated_at": int(self._now()),
            "state": self.state,
            "message": self.message,
            "hold_until": int(self.hold_until) if self.hold_until > self._now() else None,
            "heartbeat_s": HEARTBEAT_S,
            "budget": self.s.daily_call_budget,
            "jobs": [j.public() for j in self.jobs],
        }

    def save(self) -> None:
        db.set_meta(self.conn, META_KEY, json.dumps(self.status(), ensure_ascii=False))

    def stopped(self) -> None:
        self.state, self.message = "stopped", "멈춤(서비스 종료)"
        self.save()

    def loop(self, wait: Callable[[float], bool], max_steps: int | None = None) -> None:
        """wait(초)가 True를 돌려주면(멈추라는 신호) 끝낸다."""
        steps = 0
        try:
            while True:
                delay = self.step()
                steps += 1
                if max_steps is not None and steps >= max_steps:
                    return
                if wait(delay):
                    return
        finally:
            self.stopped()


_MODE = {"initial": "처음", "incremental": "증분", "resync": "재동기화"}


def load_status(conn: sqlite3.Connection) -> dict | None:
    raw = db.get_meta(conn, META_KEY)
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None
