"""시각 도우미. 저장은 UTC epoch 초, 날짜 경계는 한국 시간(KST, 서머타임 없음)으로 본다."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

KST = timezone(timedelta(hours=9), "KST")

# 낙찰일시(scsbd_dt) 문자열로 받아들일 형식. 처음 보는 형식이면 None을 돌려주고 원문은 따로 남긴다.
_DT_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%Y%m%d%H%M%S",
    "%Y%m%d%H%M",
    "%Y/%m/%d %H:%M:%S",
)


def kst_day(epoch: float) -> str:
    """epoch 초가 한국 시간으로 며칠인지 (YYYY-MM-DD)."""
    return datetime.fromtimestamp(epoch, KST).strftime("%Y-%m-%d")


def kst_iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, KST).strftime("%Y-%m-%d %H:%M:%S")


def shift_day(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def parse_kst(text: str | None) -> int | None:
    """API의 한국 시간 문자열을 UTC epoch 초로. 형식을 모르면 None."""
    s = (text or "").strip()
    if not s:
        return None
    for fmt in _DT_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return int(dt.replace(tzinfo=KST).timestamp())
    return None


def valid_day(text: str) -> str:
    """argparse용: YYYY-MM-DD만 받는다."""
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError as e:
        raise ValueError(f"날짜는 YYYY-MM-DD 형식이어야 합니다: {text!r}") from e
