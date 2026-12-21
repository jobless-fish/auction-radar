#!/usr/bin/env bash
# auction-radar를 이미 Caddy가 도는 우분투 서버(예: 뷰엉이 허브 서버)에 얹는다. root로 실행한다.
#
#   sudo git clone https://github.com/jobless-fish/auction-radar.git /opt/auction-radar/src
#   sudo bash /opt/auction-radar/src/deploy/server-setup.sh
#
# 하는 일 (여러 번 실행해도 안전하다):
#   1) 계정 auctionradar(로그인 없음)와 폴더: /opt/auction-radar(코드·파이썬, root), /var/lib/auction-radar(DB·화면 파일),
#      /etc/auction-radar(공공데이터포털 인증키 env, root만 읽음)
#   2) 인증키: 처음 설치할 때(또는 --set-key) 화면에 보이지 않게 묻는다. 이 키는 주소(serviceKey)로만 받는 API라
#      다른 곳에 둘 수 없어 root만 읽는 파일 하나에만 둔다. 화면·기록·저장소에는 남기지 않는다.
#   3) 전용 파이썬 3.12: uv로 따로 받는다. 서버 기본 파이썬(우분투 22.04 = 3.10)과 허브·news-radar 파이썬은 건드리지 않는다.
#      새로 설치한 것은 빈 DB로 화면 만들기까지 시험한 뒤에만 바꿔 낀다.
#   4) systemd: auction-radar(수집, 계속 돈다), auction-radar-site.timer(운영 화면 1분마다),
#      auction-radar-update.timer(GitHub main을 10분마다 받아 반영, 실패하면 되돌림)
#      CPU 40%·메모리 300MB 상한과 낮은 우선순위로 같은 서버의 다른 서비스를 방해하지 않게 한다.
#   5) Caddy: /etc/caddy/auction-radar.caddy를 두고 Caddyfile 끝에 import 한 줄을 붙인다.
#      검사(caddy validate)를 통과할 때만 다시 읽고, 실패하면 원래대로 되돌린다. 허브 설정은 고치지 않는다.
#   6) 발주 승인 화면(/admin/): --set-admin으로 관리자 이름과 비밀번호를 정했을 때만 켠다.
#      비밀번호는 caddy hash-password로 암호화한 값만 /etc/auction-radar/admin(root만 읽음)에 두고, Caddy가 확인한다.
#      승인 서버(auction-radar-admin)는 127.0.0.1에서만 받는다.
#   7) Claude 해설: auction-radar-explain.timer가 30분마다 확인하고, 12시 뒤 하루 한 번(상한 있음) Claude에 숫자만 보낸다.
#      Claude API 키는 --set-claude-key로만 넣는다(화면에 보이지 않게). /etc/auction-radar/claude.env(root만 읽음)에 두고
#      해설 서비스만 읽는다. 키가 없으면 아무것도 보내지 않는다. 해설은 아무것도 실행하지 않는다(주문은 사람의 승인으로만).
#
# 옵션
#   --domain 주소   화면 주소 (기본: Caddyfile의 허브 주소 앞에 auction.을 붙인 것)
#   --set-key       인증키를 다시 넣는다 (입력은 화면에 보이지 않는다. 비워 두면 키를 지운다)
#   --set-admin     발주 승인 화면의 관리자 이름·비밀번호를 정한다 (비밀번호는 보이지 않게 두 번. 이름을 비우면 화면을 끈다)
#   --set-claude-key  Claude API 키를 넣는다 (Claude Console에서 만든 키. 입력은 화면에 보이지 않는다. 비워 두면 키를 지운다)
#   --no-autoupdate 자동 반영 타이머를 켜지 않는다
#   --update        자동 반영이 부른다: 묻지 않고, 바뀐 것만 다시 설치한다
#   --remove        서비스·Caddy 설정을 걷어 낸다 (DB와 코드는 남긴다). --purge를 더하면 모두 지운다
#
# 시험(tests/test_deploy.py): AR_* 환경 변수로 경로를 바꾸고 AR_TEST=1이면 계정·권한·파이썬·systemd·Caddy 검사는 건너뛴다.
set -uo pipefail

SRC="${AR_SRC:-$(cd "$(dirname "$0")/.." && pwd)}"
BASE="${AR_BASE:-/opt/auction-radar}"
VAR="${AR_VAR:-/var/lib/auction-radar}"
ETC="${AR_ETC:-/etc/auction-radar}"
UNIT_DIR="${AR_UNIT_DIR:-/etc/systemd/system}"
CADDYFILE="${AR_CADDYFILE:-/etc/caddy/Caddyfile}"
SNIP="${AR_SNIPPET:-/etc/caddy/auction-radar.caddy}"
TEST="${AR_TEST:-}"
CADDY_BIN="${AR_CADDY:-caddy}"
ADMIN_PORT="${AR_ADMIN_PORT:-18417}"
AUSER=auctionradar
PYVER=3.12
UV_PIN="uv==0.13.15"
PY="$BASE/venv/bin/python"
UNITS="auction-radar.service auction-radar-site.service auction-radar-site.timer auction-radar-update.service auction-radar-update.timer auction-radar-admin.service auction-radar-explain.service auction-radar-explain.timer"

MODE=setup DOMAIN="" SET_KEY="" SET_ADMIN="" SET_CLAUDE="" AUTOUPDATE=on PURGE=""
while [ $# -gt 0 ]; do
  case "$1" in
    --domain) DOMAIN="${2:-}"; shift 2 ;;
    --set-key) SET_KEY=1; shift ;;
    --set-admin) SET_ADMIN=1; shift ;;
    --set-claude-key) SET_CLAUDE=1; shift ;;
    --no-autoupdate) AUTOUPDATE=off; shift ;;
    --update) MODE=update; shift ;;
    --remove) MODE=remove; shift ;;
    --purge) PURGE=1; shift ;;
    *) echo "모르는 옵션: $1" >&2; exit 2 ;;
  esac
done

say() { printf '%s\n' "$*"; }
die() { printf '실패: %s\n' "$*" >&2; exit 1; }
run_systemctl() { [ -n "$TEST" ] || systemctl "$@"; }
CODE_CHANGED=0 UNITS_CHANGED=0 KEY_CHANGED=0 CLAUDE_CHANGED=0 CADDY_OK="" VENV_OK=""

check_root() {
  [ -n "$TEST" ] && return 0
  [ "$(id -u)" = 0 ] || die "root로 실행하세요: sudo bash $0"
  command -v git >/dev/null || die "git이 없습니다"
  command -v python3 >/dev/null || die "python3이 없습니다"
  [ -f "$SRC/pyproject.toml" ] && [ -d "$SRC/auctionradar" ] || die "$SRC에 auction-radar 저장소가 없습니다"
}

# 허브 주소: Caddyfile의 첫 사이트 주소 (dash.·news.·auction.으로 시작하는 것은 뺀다). 한 번 정하면 $ETC/domain에 남긴다
pick_domain() {
  if [ -z "$DOMAIN" ] && [ -f "$ETC/domain" ]; then DOMAIN=$(head -1 "$ETC/domain"); fi
  if [ -z "$DOMAIN" ] && [ -f "$CADDYFILE" ]; then
    local hub
    hub=$(sed -nE 's#^(https?://)?([a-z0-9][a-z0-9.-]*\.[a-z]{2,})(:[0-9]+)?[[:space:]]*\{[[:space:]]*$#\2#p' "$CADDYFILE" \
          | grep -vE '^(dash|news|auction)\.' | head -1)
    [ -n "$hub" ] && DOMAIN="auction.$hub"
  fi
  printf '%s' "$DOMAIN" | grep -qE '^[a-z0-9][a-z0-9.-]*\.[a-z]{2,}$' \
    || die "화면 주소를 정하지 못했습니다. --domain auction.예시.duckdns.org 처럼 주세요"
  printf '%s\n' "$DOMAIN" > "$ETC/domain"
}

step_dirs() {
  if [ -z "$TEST" ] && ! id "$AUSER" >/dev/null 2>&1; then
    useradd --system --home-dir "$VAR" --no-create-home --shell /usr/sbin/nologin "$AUSER" || die "계정 $AUSER를 만들지 못했습니다"
  fi
  install -d -m 755 "$BASE" "$ETC" "$VAR" "$VAR/db" "$VAR/www"
  chmod 700 "$VAR/db"
  if [ -z "$TEST" ]; then
    chown root:root "$BASE" "$ETC"
    chown "$AUSER:$AUSER" "$VAR" "$VAR/db" "$VAR/www"
  fi
}

# 인증키: 처음 설치할 때(또는 --set-key) 묻는다. 화면에 보이지 않게 받고, 어디에도 출력하지 않는다
step_key() {
  [ "$MODE" = update ] && return 0
  if [ -f "$ETC/env" ] && [ -z "$SET_KEY" ]; then return 0; fi
  if [ -n "$SET_CLAUDE" ] && [ -z "$SET_KEY" ]; then return 0; fi  # Claude 키만 넣으러 왔으면 묻지 않는다
  if [ ! -t 0 ]; then
    [ -n "$SET_KEY" ] && die "--set-key는 터미널에서 실행하세요"
    return 0
  fi
  local key=""
  say "공공데이터포털 인증키를 붙여 넣고 엔터를 한 번 누르세요 (화면에 보이지 않습니다. 비워 두면 키 없이 설치합니다):"
  IFS= read -rs key || key=""
  say ""
  if [ -z "$key" ]; then
    rm -f "$ETC/env"; KEY_CHANGED=1
    say "  인증키 없음: 수집기는 기다리기만 합니다(운영 화면에 '인증키 없음'). 나중에 --set-key로 넣을 수 있습니다."
    return 0
  fi
  printf '%s' "$key" | grep -qE '^[A-Za-z0-9%+/=]{20,200}$' || { key=""; die "키 모양이 이상합니다(공백이나 따옴표가 섞였는지 확인)"; }
  (umask 077; printf 'DATA_GO_KR_KEY=%s\n' "$key" > "$ETC/env.new") && mv "$ETC/env.new" "$ETC/env"
  [ -n "$TEST" ] || chown root:root "$ETC/env"
  chmod 600 "$ETC/env"
  key=""
  KEY_CHANGED=1
  say "  인증키를 $ETC/env 에 넣었습니다 (root만 읽음). 받았으니 다시 붙여 넣지 마세요."
}

# 발주 승인 화면의 관리자: --set-admin일 때만 묻는다. 비밀번호는 보이지 않게 두 번 받고,
# 명령줄 인자가 아니라 표준 입력으로 caddy hash-password에 넘겨 암호화한 값만 남긴다
step_admin() {
  [ -n "$SET_ADMIN" ] || return 0
  [ -t 0 ] || die "--set-admin은 터미널에서 실행하세요"
  local name="" pw="" pw2="" hash=""
  say "발주 승인 화면의 관리자 이름 (영문 소문자·숫자·_- 2~20자. 공개 화면의 감사 로그에 결정한 사람으로 보입니다."
  say "  비워 두면 관리자 화면을 끕니다):"
  IFS= read -r name || name=""
  if [ -z "$name" ]; then
    rm -f "$ETC/admin"
    say "  관리자 화면을 껐습니다 (/admin/ 은 '꺼져 있습니다'로 답합니다)."
    return 0
  fi
  printf '%s' "$name" | grep -qE '^[a-z0-9_-]{2,20}$' || die "이름은 영문 소문자·숫자·_- 2~20자로 주세요"
  say "비밀번호 (10자 이상, 화면에 보이지 않습니다):"
  IFS= read -rs pw || pw=""
  say ""
  say "같은 비밀번호를 한 번 더:"
  IFS= read -rs pw2 || pw2=""
  say ""
  if [ "$pw" != "$pw2" ]; then pw="" pw2=""; die "두 비밀번호가 다릅니다"; fi
  pw2=""
  if [ "${#pw}" -lt 10 ]; then pw=""; die "비밀번호가 너무 짧습니다 (10자 이상)"; fi
  if ! command -v "$CADDY_BIN" >/dev/null 2>&1; then pw=""; die "caddy가 없어 비밀번호를 암호화하지 못합니다"; fi
  hash=$(printf '%s\n' "$pw" | "$CADDY_BIN" hash-password 2>/dev/null | tail -1 | tr -d '\r')
  pw=""
  printf '%s' "$hash" | grep -qE '^(\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}|[A-Za-z0-9+/]{40,}={0,2})$' \
    || die "caddy hash-password가 알 수 없는 값을 냈습니다"
  (umask 077; printf '%s %s\n' "$name" "$hash" > "$ETC/admin.new") && mv "$ETC/admin.new" "$ETC/admin"
  [ -n "$TEST" ] || chown root:root "$ETC/admin"
  chmod 600 "$ETC/admin"
  hash=""
  say "  관리자 '$name'을(를) 정했습니다. 비밀번호는 암호화한 값만 $ETC/admin 에 둡니다(root만 읽음)."
}

# Claude API 키: --set-claude-key일 때만 묻는다. 화면에 보이지 않게 받고, 어디에도 출력하지 않는다.
# 해설 서비스만 읽는 파일(root만 읽음)에 둔다. 수집기·화면·승인 서버는 이 키를 받지 않는다
step_claude_key() {
  [ -n "$SET_CLAUDE" ] || return 0
  [ -t 0 ] || die "--set-claude-key는 터미널에서 실행하세요"
  local key=""
  say "Claude API 키(sk-ant-로 시작)를 붙여 넣고 엔터를 한 번 누르세요 (화면에 보이지 않습니다. 비워 두면 키를 지워 해설을 끕니다):"
  IFS= read -rs key || key=""
  say ""
  if [ -z "$key" ]; then
    rm -f "$ETC/claude.env"; CLAUDE_CHANGED=1
    say "  Claude 키를 지웠습니다: 해설은 아무것도 보내지 않습니다(해설 화면에 '키 없음')."
    return 0
  fi
  printf '%s' "$key" | grep -qE '^sk-ant-[A-Za-z0-9_-]{20,300}$' || { key=""; die "Claude 키 모양이 이상합니다(sk-ant-로 시작하는지, 공백이 섞였는지 확인)"; }
  (umask 077; printf 'ANTHROPIC_API_KEY=%s\n' "$key" > "$ETC/claude.env.new") && mv "$ETC/claude.env.new" "$ETC/claude.env"
  [ -n "$TEST" ] || chown root:root "$ETC/claude.env"
  chmod 600 "$ETC/claude.env"
  key=""
  CLAUDE_CHANGED=1
  say "  Claude 키를 $ETC/claude.env 에 넣었습니다 (root만 읽음, 해설 서비스만 씀). 받았으니 다시 붙여 넣지 마세요."
}

admin_user() { [ -f "$ETC/admin" ] && awk 'NR==1 && NF==2 {print $1}' "$ETC/admin"; }

# 전용 파이썬: 지금 커밋으로 아직 설치하지 않았을 때만 새로 만든다. 빈 DB로 화면 만들기까지 해 보고 바꿔 낀다
step_venv() {
  local commit pins
  commit=$(git -C "$SRC" rev-parse HEAD 2>/dev/null || echo unknown)
  pins="$commit|$PYVER|$UV_PIN"
  if [ -x "$PY" ] && [ "$(cat "$BASE/venv/.pins" 2>/dev/null)" = "$pins" ]; then VENV_OK=ok; return 0; fi
  if [ -n "$TEST" ]; then VENV_OK=skip; return 0; fi
  local uv="$BASE/uvtool/bin/uv"
  if ! "$uv" --version 2>/dev/null | grep -qF "${UV_PIN#uv==}"; then
    rm -rf "$BASE/uvtool"
    if ! python3 -m venv "$BASE/uvtool" >/dev/null 2>&1; then
      rm -rf "$BASE/uvtool"
      if ! { apt-get install -y python3-venv && python3 -m venv "$BASE/uvtool"; } >/dev/null 2>&1; then
        VENV_OK="uv를 설치할 가상 환경을 만들지 못함(python3-venv)"; return 1
      fi
    fi
    "$BASE/uvtool/bin/pip" install -q --disable-pip-version-check "$UV_PIN" >/dev/null 2>&1 \
      || { VENV_OK="uv를 설치하지 못함(인터넷 확인)"; return 1; }
  fi
  export UV_PYTHON_INSTALL_DIR="$BASE/python" UV_CACHE_DIR="$BASE/.uvcache" UV_NO_PROGRESS=1
  local smoke
  smoke=$(mktemp -d)
  rm -rf "$BASE/venv.new"
  if ! { "$uv" venv -q --relocatable --python "$PYVER" --python-preference only-managed "$BASE/venv.new" \
         && "$uv" pip install -q --compile-bytecode --python "$BASE/venv.new/bin/python" "$SRC" \
         && env -u DATA_GO_KR_KEY "$BASE/venv.new/bin/python" -m auctionradar --db "$smoke/smoke.db" \
              site --out "$smoke/site" --swap \
         && env -u ANTHROPIC_API_KEY "$BASE/venv.new/bin/python" -c "import anthropic" \
         && env -u ANTHROPIC_API_KEY "$BASE/venv.new/bin/python" -m auctionradar --db "$smoke/smoke.db" explain run; } \
       >"$smoke/log" 2>&1; then
    VENV_OK="파이썬 $PYVER·패키지 설치나 시험에 실패: $(tail -3 "$smoke/log" | tr '\n' ' ' | cut -c1-300)"
    rm -rf "$BASE/venv.new" "$BASE/.uvcache" "$smoke"
    return 1
  fi
  rm -rf "$smoke"
  printf '%s' "$pins" > "$BASE/venv.new/.pins"
  rm -rf "$BASE/venv.old"
  [ -d "$BASE/venv" ] && mv "$BASE/venv" "$BASE/venv.old"
  mv "$BASE/venv.new" "$BASE/venv"
  rm -rf "$BASE/venv.old" "$BASE/.uvcache"
  chown -R root:root "$BASE/venv" "$BASE/python" "$BASE/uvtool"
  chmod -R go-w,a+rX "$BASE/venv" "$BASE/python"
  VENV_OK=ok; CODE_CHANGED=1
}

render() {  # 틀 파일의 @...@를 채운다
  sed -e "s|@SRC@|$SRC|g" -e "s|@VAR@|$VAR|g" -e "s|@ETC@|$ETC|g" -e "s|@PY@|$PY|g" -e "s|@DOMAIN@|$DOMAIN|g" \
      -e "s|@ADMIN_PORT@|$ADMIN_PORT|g" "$1"
}

# Caddy 조각: 관리자가 있으면 #ON# 줄(비밀번호 확인·승인 서버로 넘기기), 없으면 #OFF# 줄(/admin/ 은 꺼짐)을 쓴다.
# 비밀번호 지시어는 Caddy 2.8부터 basic_auth, 그 전에는 basicauth다
render_caddy() {
  local user="" hash="" word=basic_auth minor
  if [ -f "$ETC/admin" ]; then read -r user hash _ < "$ETC/admin" || true; fi
  if [ -n "$user" ] && [ -n "$hash" ]; then
    minor=$("$CADDY_BIN" version 2>/dev/null | sed -nE 's/^v?2\.([0-9]+)\..*/\1/p' | head -1)
    if [ -n "$minor" ] && [ "$minor" -lt 8 ]; then word=basicauth; fi
    render "$SRC/deploy/server/caddy-auction-radar.caddy" | sed -e '/^#OFF#/d' -e 's/^#ON#//' \
      -e "s|@AUTH@|$word|" -e "s|@ADMIN_USER@|$user|" -e "s|@ADMIN_HASH@|$hash|"
  else
    render "$SRC/deploy/server/caddy-auction-radar.caddy" | sed -e '/^#ON#/d' -e 's/^#OFF#//'
  fi
}

step_units() {
  local u tmp
  install -d "$UNIT_DIR"
  for u in $UNITS; do
    tmp=$(mktemp)
    render "$SRC/deploy/server/$u" > "$tmp"
    if ! cmp -s "$tmp" "$UNIT_DIR/$u"; then
      install -m 644 "$tmp" "$UNIT_DIR/$u"; UNITS_CHANGED=1
    fi
    rm -f "$tmp"
  done
  [ "$UNITS_CHANGED" = 1 ] && run_systemctl daemon-reload
  run_systemctl enable --now auction-radar.service auction-radar-site.timer auction-radar-explain.timer >/dev/null 2>&1 \
    || die "서비스를 켜지 못했습니다: journalctl -u auction-radar 확인"
  if [ -n "$(admin_user)" ]; then
    run_systemctl enable --now auction-radar-admin.service >/dev/null 2>&1 \
      || say "  승인 서버를 켜지 못했습니다: journalctl -u auction-radar-admin 확인"
    if [ "$CODE_CHANGED" = 1 ] || [ "$UNITS_CHANGED" = 1 ]; then run_systemctl restart auction-radar-admin.service; fi
  else
    run_systemctl disable --now auction-radar-admin.service >/dev/null 2>&1 || true
  fi
  if [ "$AUTOUPDATE" = on ]; then
    run_systemctl enable --now auction-radar-update.timer >/dev/null 2>&1 || say "  자동 반영 타이머를 켜지 못했습니다"
  elif [ "$MODE" = setup ]; then
    run_systemctl disable --now auction-radar-update.timer >/dev/null 2>&1 || true
  fi
  # 코드·서비스 정의·인증키가 바뀌었으면 수집기를 다시 띄운다(하던 작업은 마치고 끝난다)
  if [ "$CODE_CHANGED" = 1 ] || [ "$UNITS_CHANGED" = 1 ] || [ "$KEY_CHANGED" = 1 ]; then
    run_systemctl restart auction-radar.service
  fi
  # Claude 키를 바꿨으면 해설 상태를 바로 고친다(보낼 때가 아니면 아무것도 보내지 않는다)
  if [ "$CLAUDE_CHANGED" = 1 ]; then run_systemctl start --no-block auction-radar-explain.service; fi
  run_systemctl start --no-block auction-radar-site.service  # 첫 화면을 바로 만든다
}

# Caddy: 조각 파일을 두고 import 한 줄을 붙인다. 검사를 통과할 때만 다시 읽고, 실패하면 되돌린다
step_caddy() {
  if [ ! -f "$CADDYFILE" ] || { [ -z "$TEST" ] && ! command -v caddy >/dev/null 2>&1; }; then
    CADDY_OK="Caddy 없음: 화면 파일은 $VAR/www/site 에 만들어집니다"; return 0
  fi
  local tmp bak_cf="" bak_snip="" changed=0 line="import $SNIP"
  tmp=$(mktemp)
  render_caddy > "$tmp"
  if ! cmp -s "$tmp" "$SNIP"; then
    if [ -f "$SNIP" ]; then bak_snip=$(mktemp); cp -p "$SNIP" "$bak_snip"; fi
    install -m 644 "$tmp" "$SNIP"; changed=1
  fi
  rm -f "$tmp"
  # 암호화한 비밀번호가 든 조각은 Caddy(caddy 그룹)만 읽게 한다. 그룹이 없으면(Caddy가 root로 도는 설치) root만
  if [ -n "$(admin_user)" ]; then
    if [ -z "$TEST" ] && getent group caddy >/dev/null 2>&1; then chown root:caddy "$SNIP"; chmod 640 "$SNIP"
    else chmod 600 "$SNIP"; fi
  else
    chmod 644 "$SNIP"
  fi
  if ! grep -qxF "$line" "$CADDYFILE"; then
    bak_cf=$(mktemp); cp "$CADDYFILE" "$bak_cf"
    printf '\n%s\n' "$line" >> "$CADDYFILE"; changed=1
  fi
  if [ "$changed" = 0 ]; then CADDY_OK=ok; rm -f "$bak_cf" "$bak_snip"; return 0; fi
  local out=""
  if [ -n "$TEST" ] || out=$("$CADDY_BIN" validate --config "$CADDYFILE" --adapter caddyfile 2>&1); then
    if [ -z "$TEST" ] && ! systemctl reload caddy; then
      CADDY_OK="Caddy 다시 읽기 실패: journalctl -u caddy 확인"
    else
      CADDY_OK=ok
    fi
  else
    if [ -n "$bak_cf" ]; then cp "$bak_cf" "$CADDYFILE"; fi
    if [ -n "$bak_snip" ]; then cp -p "$bak_snip" "$SNIP"; else rm -f "$SNIP"; fi
    CADDY_OK="설정 검사 실패로 되돌림(허브는 그대로): $(printf '%s' "$out" | grep -iE 'error' | tail -1 | cut -c1-200)"
  fi
  rm -f "$bak_cf" "$bak_snip"
}

do_remove() {
  local u
  for u in $UNITS; do run_systemctl disable --now "$u" >/dev/null 2>&1 || true; rm -f "$UNIT_DIR/$u"; done
  run_systemctl daemon-reload
  if [ -f "$CADDYFILE" ] && grep -qxF "import $SNIP" "$CADDYFILE"; then
    local bak; bak=$(mktemp); cp "$CADDYFILE" "$bak"
    grep -vxF "import $SNIP" "$bak" > "$CADDYFILE"
    if [ -z "$TEST" ]; then
      if caddy validate --config "$CADDYFILE" --adapter caddyfile >/dev/null 2>&1; then systemctl reload caddy || true
      else cp "$bak" "$CADDYFILE"; say "Caddy 검사에 실패해 Caddyfile은 그대로 두었습니다"; fi
    fi
    rm -f "$bak"
  fi
  rm -f "$SNIP"
  rm -rf "$BASE/venv" "$BASE/venv.new" "$BASE/python" "$BASE/uvtool" "$BASE/.uvcache"
  if [ -n "$PURGE" ]; then
    rm -rf "$VAR" "$ETC"
    [ -z "$TEST" ] && { userdel "$AUSER" >/dev/null 2>&1 || true; }
    say "auction-radar를 지웠습니다 (DB·인증키 포함). 코드 폴더 $SRC 는 직접 지우세요."
  else
    say "auction-radar 서비스와 Caddy 설정을 걷어 냈습니다. DB($VAR)와 인증키($ETC)는 남겼습니다(--purge로 모두 지움)."
  fi
}

main() {
  check_root
  if [ "$MODE" = remove ]; then do_remove; return 0; fi
  install -d -m 755 "$ETC"
  pick_domain
  step_dirs
  step_key
  step_admin
  step_claude_key
  if ! step_venv; then
    [ -x "$PY" ] || die "$VENV_OK"
    say "  새 버전 설치는 실패해 지금 버전을 그대로 씁니다: $VENV_OK"
    [ "$MODE" = update ] && return 1
  fi
  step_units
  step_caddy
  say ""
  say "auction-radar 운영 화면: https://$DOMAIN"
  say "  수집기: ${TEST:+(시험) }systemctl status auction-radar   기록: journalctl -u auction-radar -f"
  say "  인증키: $([ -f "$ETC/env" ] && echo "있음 ($ETC/env, root만 읽음)" || echo '없음 (--set-key로 넣으면 수집 시작)')"
  say "  화면 파일: $VAR/www/site (1분마다)   자동 반영: $AUTOUPDATE   Caddy: $CADDY_OK   파이썬: $VENV_OK"
  local adm; adm=$(admin_user)
  if [ -n "$adm" ]; then say "  발주 승인 화면: https://$DOMAIN/admin/ (관리자 $adm, 승인 서버 127.0.0.1:$ADMIN_PORT)"
  else say "  발주 승인 화면: 꺼짐 (--set-admin으로 관리자를 정하면 켜집니다)"; fi
  if [ -f "$ETC/claude.env" ]; then
    say "  Claude 해설: 키 있음 ($ETC/claude.env, root만 읽음) · 12시 뒤 하루 한 번   기록: journalctl -u auction-radar-explain"
  else say "  Claude 해설: 키 없음 · 꺼짐 (--set-claude-key로 키를 넣으면 켜집니다. 키가 없으면 아무것도 보내지 않습니다)"; fi
}

main
