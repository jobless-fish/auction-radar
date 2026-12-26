#!/usr/bin/env bash
# auction-radar 자동 반영 — auction-radar-update.timer가 10분마다 root로 부른다.
# GitHub main에 새 커밋이 있고 그 커밋의 CI(.github/workflows/ci.yml)가 통과했으면
# 받아서 server-setup.sh --update로 다시 설치한다(빈 DB로 시험한 뒤에만 바꿔 낌).
# CI가 도는 중이면 조금 기다렸다가 다음 차례로 넘기고, 실패했거나 결과를 알 수 없으면 지금 버전을 그대로 둔다.
# GitHub Actions가 멈췄는데 급히 반영해야 하면: sudo AR_SKIP_CI=1 bash /opt/auction-radar/src/deploy/server-update.sh
# 실패하면 직전 커밋으로 되돌린다. 새 커밋이 없어도 Caddy import 한 줄이 빠졌으면 다시 붙인다
# (허브 설치 스크립트가 Caddyfile을 새로 쓰면 빠질 수 있다).
# 결과는 /var/lib/auction-radar/update-status 에 한 줄로 남는다.
set -uo pipefail

SRC="${AR_SRC:-/opt/auction-radar/src}"
STATUS="${AR_VAR:-/var/lib/auction-radar}/update-status"
CI_TRIES="${AR_CI_TRIES:-5}"   # 도는 중일 때 이번 차례에 물어볼 횟수
CI_WAIT="${AR_CI_WAIT:-60}"    # 그 사이 간격(초). 로그인 없는 조회는 한 시간에 60번까지다

# 이 파일도 git이 바꿀 수 있으니, 사본으로 옮겨 실행한다
if [ -z "${AR_UPDATE_COPY:-}" ]; then
  copy=$(mktemp)
  cp "$0" "$copy"
  AR_UPDATE_COPY="$copy" AR_SRC="$SRC" exec bash "$copy" "$@"
fi
trap 'rm -f "$AR_UPDATE_COPY"' EXIT

# 커밋 하나의 CI 결과를 한 단어로: pass · wait(도는 중) · none(아직 없음) · fail · unknown(물어보지 못함)
ci_state() {
  local url="${AR_CI_URL:-}" slug
  if [ -z "$url" ]; then
    slug=$(git -C "$SRC" remote get-url origin | sed -nE 's#^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)$#\1#p')
    [ -n "$slug" ] || { echo unknown; return; }
    url="https://api.github.com/repos/${slug%.git}/actions/workflows/ci.yml/runs"
  fi
  python3 -I - "$url" "$1" <<'PY' 2>/dev/null || echo unknown
import json, sys, urllib.request
url, sha = sys.argv[1:]
req = urllib.request.Request(f"{url}?head_sha={sha}&branch=main&event=push&per_page=20",
                             headers={"Accept": "application/vnd.github+json", "User-Agent": "auction-radar-update"})
with urllib.request.urlopen(req, timeout=20) as r:
    runs = json.load(r)["workflow_runs"]
# 거르는 일을 GitHub에만 맡기지 않고, 바로 이 커밋이 main에 올라가 돈 것인지 다시 본다
runs = [x for x in runs if x["head_sha"] == sha and x["head_branch"] == "main" and x["event"] == "push"]
if not runs:
    print("none")
else:
    last = max(runs, key=lambda x: x["run_number"])
    print("wait" if last["status"] != "completed" else "pass" if last["conclusion"] == "success" else "fail")
PY
}

note() { printf '%s %s\n' "$(date '+%F %T')" "$*" | tee "$STATUS"; }

if ! git -C "$SRC" fetch -q origin main 2>/dev/null; then
  note "가져오기 실패(인터넷·GitHub 확인), 지금 버전 $(git -C "$SRC" rev-parse --short HEAD) 그대로"
  exit 0
fi
old=$(git -C "$SRC" rev-parse HEAD)
new=$(git -C "$SRC" rev-parse origin/main)
if [ "$old" = "$new" ]; then
  bash "$SRC/deploy/server-setup.sh" --update >/dev/null 2>&1 || true   # 바뀐 것이 없으면 Caddy 줄만 확인한다
  exit 0
fi
if [ "${AR_SKIP_CI:-}" != 1 ]; then
  state=none
  for i in $(seq 1 "$CI_TRIES"); do
    state=$(ci_state "$new")
    case "$state" in wait|none) [ "$i" = "$CI_TRIES" ] || sleep "$CI_WAIT" ;; *) break ;; esac
  done
  case "$state" in
    pass) why="" ;;
    wait) why="CI가 도는 중이라 다음 차례에 다시 봄" ;;
    none) why="CI 기록이 아직 없어 다음 차례에 다시 봄" ;;
    fail) why="CI를 통과하지 못해 반영하지 않음" ;;
    *) why="CI 결과를 물어보지 못해 반영하지 않음" ;;
  esac
  if [ -n "$why" ]; then
    note "${new:0:7}: $why, 지금 버전 ${old:0:7} 그대로"
    bash "$SRC/deploy/server-setup.sh" --update >/dev/null 2>&1 || true   # 기다리는 동안에도 Caddy 줄은 확인한다
    exit 0
  fi
fi
git -C "$SRC" reset -q --hard "$new"
if out=$(bash "$SRC/deploy/server-setup.sh" --update 2>&1); then
  note "반영 ${old:0:7} → ${new:0:7}"
else
  git -C "$SRC" reset -q --hard "$old"
  bash "$SRC/deploy/server-setup.sh" --update >/dev/null 2>&1 || true
  note "반영 실패, ${old:0:7}로 되돌림: $(printf '%s' "$out" | tail -2 | tr '\n' ' ' | cut -c1-300)"
  exit 1
fi
