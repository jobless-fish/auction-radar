#!/usr/bin/env bash
# 고기·수산물 자료 확인 보고서를 서버에서 한 번 찍는다. root로 실행한다.
#   sudo bash /opt/auction-radar/src/deploy/probe-food.sh              고기·수산물
#   sudo bash /opt/auction-radar/src/deploy/probe-food.sh probe-more   새로 신청한 자료 다섯 가지
# 수집기와 같은 계정(auctionradar)으로 돌리고, 서버에 둔 인증키를 systemd가 직접 넘긴다.
# 키는 명령줄에도 화면에도 나오지 않는다. DB와 설정은 읽지도 쓰지도 않는다.
set -euo pipefail
CMD="${1:-probe-food}"
case "$CMD" in probe-food|probe-more) ;; *) echo "probe-food 또는 probe-more만 됩니다" >&2; exit 1;; esac
BASE="${AR_BASE:-/opt/auction-radar}"
ETC="${AR_ETC:-/etc/auction-radar}"
[ "$(id -u)" = 0 ] || { echo "sudo로 실행해 주세요" >&2; exit 1; }
[ -s "$ETC/env" ] || { echo "인증키가 없습니다: server-setup.sh --set-key 로 먼저 넣어 주세요" >&2; exit 2; }
exec systemd-run --quiet --pipe --wait --collect --unit="auction-radar-$CMD-$$" \
  -p User=auctionradar -p Group=auctionradar -p EnvironmentFile="$ETC/env" \
  -p Nice=10 -p CPUQuota=40% -p MemoryMax=300M -p RuntimeMaxSec=900 \
  -p NoNewPrivileges=true -p ProtectSystem=strict -p ProtectHome=true -p PrivateTmp=true \
  -E PYTHONUNBUFFERED=1 -E PYTHONIOENCODING=utf-8 \
  "$BASE/venv/bin/python" -m auctionradar "$CMD"
