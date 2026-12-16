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
    timeout_s: float = 30.0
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


def load_settings(**overrides) -> Settings:
    s = Settings()
    db = os.environ.get(DB_ENV, "").strip()
    if db:
        s = replace(s, db_path=db)
    return replace(s, **overrides) if overrides else s


def service_key() -> str | None:
    key = os.environ.get(KEY_ENV, "").strip()
    return key or None
