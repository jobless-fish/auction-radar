"""설정.

인증키는 환경변수 DATA_GO_KR_KEY에서만 읽는다. 키를 파일·로그·화면·저장소에 남기지 않는다.
서버에서는 systemd의 EnvironmentFile(root만 읽는 파일)로 넣는다.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace

KEY_ENV = "DATA_GO_KR_KEY"
DB_ENV = "AUCTION_RADAR_DB"


@dataclass(frozen=True)
class Settings:
    db_path: str = "data/auction.db"
    base_url: str = "https://apis.data.go.kr/B552845"
    user_agent: str = "auction-radar/0.1 (public data collector)"
    # 포털은 기관 서버를 60초까지 기다렸다가 SERVICETIMEOUT_ERROR(05)를 돌려준다. 그 답을 받도록 조금 더 기다린다.
    timeout_s: float = 75.0
    # 한 번에 받을 행 수. API가 이보다 적게 주면(상한) 수집을 멈추고 알린다.
    page_size: int = 1000
    # 연결 끊김·서버 오류일 때 기다렸다 다시 부르는 간격(초)
    retry_waits_s: tuple[float, ...] = (2.0, 5.0, 12.0)
    # 공공데이터포털 개발계정 일 트래픽은 상세기능(API)마다 따로 센다. 한도 전에 스스로 멈춘다.
    daily_call_budget: int = 9000
    # 비워 두면 전국 도매시장 전체
    markets: tuple[str, ...] = ()
    # 실시간 경매: 증분 수집이 놓친 행이 없는지 이 간격마다 그날 전체를 다시 받아 맞춘다
    resync_every_s: int = 3600
    # 낙찰 한 건씩 쌓이는 원본은 크므로 이 기간만 둔다. 정산(품목·등급별 일 단위)은 더 오래 둔다.
    trade_retain_days: int = 35
    settle_retain_days: int = 800
    call_log_retain_days: int = 60

    # ---- 상시 수집 루프(run) ----
    poll_every_s: int = 120  # 실시간 경매 증분 수집 간격
    settle_every_s: int = 3 * 3600  # 정산정보
    codes_every_s: int = 24 * 3600  # 코드표
    purge_every_s: int = 24 * 3600  # 보관 기간 지난 행 지우기
    rollup_every_s: int = 600  # 시세 집계(원본 행 수가 바뀐 날만 다시 모은다)
    forecast_every_s: int = 3600  # 예측·채점(기준일마다 한 번 예측, 정답이 들어오면 채점)
    orders_every_s: int = 600  # 발주(가상 체인): 지난 날 마감, 13시 제안, 18시 마감
    # 실시간: 자정을 넘는 야간 경매가 있어 어제(정오 전까지)와 내일(18시부터) 날짜도 함께 본다
    poll_yesterday_until_h: int = 12
    poll_tomorrow_from_h: int = 18
    # 하루 호출 몫을 시간에 고르게 나눠 쓴다: 남은 몫을 남은 시간으로 나눠 간격을 늘리되, 아무리 모자라도 이 간격으로는 부른다
    pace_max_s: int = 3600
    pace_keep: float = 0.03  # 끝까지 비워 두는 몫(다시 부르기·마감 확인용)
    night_backfill_share: float = 0.1  # 소·돼지: 경매가 열리기 전 지난날 채우기에 쓸 수 있는 몫
    # 소·돼지 경매: 새 낙찰부터 번호로 받는다. 경매 시간(가장 이른 7시~늦은 16시대)에만 부른다
    meat_every_s: int = 180
    meat_from_h: int = 7
    meat_until_h: int = 18
    meat_poll_size: int = 200
    meat_page_size: int = 1000
    meat_resync_every_s: int = 2 * 3600
    meat_backfill_days: int = 45
    meat_daily_budget: int = 900  # 소·돼지를 합친 하루 호출. 개발계정 한도(1,000회로 알려짐) 앞에서 멈춘다
    quote_every_s: int = 6 * 3600  # 닭·오리·계란·한우 부위(하루 한 번 발표)와 소고기·양고기 수입 단가(한 달에 한 번)
    quote_daily_budget: int = 300
    landing_every_s: int = 6 * 3600  # 산지 위판장 활어. 하루치가 스무 쪽쯤이다
    landing_daily_budget: int = 900
    landing_backfill_days: int = 35
    landing_fill_per_poll: int = 5
    survey_every_s: int = 3 * 3600  # 도·소매 조사가격(하루 한 번 바뀐다)
    # 정산: 최근 며칠은 매번 다시 받고(늦게 들어오는 행), 그 앞은 빈 날짜·시장만 한 번에 이만큼씩 채운다
    settle_refresh_days: int = 2
    settle_recheck_days: int = 14  # 그 앞 이만큼은 덜 찬 날짜·시장을 다시 받는다(정산은 며칠에 걸쳐 채워진다)
    settle_backfill_days: int = 90  # 예측 모델이 배울 지난 값(정산)을 이만큼 채운다
    settle_backfill_batch: int = 150
    # 실패가 이어지면 간격을 두 배씩 늘린다(이 값까지). 인증키 문제면 이만큼 쉬었다 다시 본다
    max_backoff_s: int = 1800
    auth_hold_s: int = 3600


def load_settings(**overrides) -> Settings:
    s = Settings()
    db = os.environ.get(DB_ENV, "").strip()
    if db:
        s = replace(s, db_path=db)
    return replace(s, **overrides) if overrides else s


def service_key() -> str | None:
    key = os.environ.get(KEY_ENV, "").strip()
    return key or None
