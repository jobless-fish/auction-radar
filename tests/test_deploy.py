"""상시 서버 설치 스크립트(deploy/server-setup.sh): 시험 모드로 틀 채우기, 키 숨김 입력, Caddy import, 되풀이, 걷어 내기,
발주 승인 화면의 관리자(비밀번호는 보이지 않게, 암호화한 값만 저장)와 Caddy 비밀번호 확인·승인 서버 연결.

AR_TEST=1이면 계정·권한·파이썬·systemd·Caddy 검사는 건너뛰고 파일만 만든다.
caddy나 systemd-analyze가 있으면 만든 설정을 실제로 검사한다.
"""

import base64
import http.client
import json
import os
import re
import select
import shutil
import socket
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "deploy" / "server-setup.sh"
UNITS = ["auction-radar.service", "auction-radar-site.service", "auction-radar-site.timer",
         "auction-radar-update.service", "auction-radar-update.timer", "auction-radar-admin.service",
         "auction-radar-explain.service", "auction-radar-explain.timer"]
HUB = ("viewops-team.duckdns.org {\n    encode gzip\n    reverse_proxy 127.0.0.1:8765\n}\n\n"
       "news.viewops-team.duckdns.org {\n    respond \"news\"\n}\n")
FAKE_KEY = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f9%2B=="
FAKE_CLAUDE = "sk-ant-api03-FAKE-deploy-test-Kq3Lm8Np2Rs7Tv5Wx9Yz"  # 시험용 가짜 키(실제 키 아님)

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash가 없음")


def env_for(tmp_path, **extra):
    return {**os.environ, "AR_TEST": "1", "AR_SRC": str(ROOT), "AR_BASE": str(tmp_path / "opt"),
            "AR_VAR": str(tmp_path / "var"), "AR_ETC": str(tmp_path / "etc"), "AR_UNIT_DIR": str(tmp_path / "units"),
            "AR_CADDYFILE": str(tmp_path / "Caddyfile"), "AR_SNIPPET": str(tmp_path / "auction-radar.caddy"), **extra}


def setup(tmp_path, *args, caddyfile=True):
    if caddyfile and not (tmp_path / "Caddyfile").exists():
        (tmp_path / "Caddyfile").write_text(HUB)
    return subprocess.run(["bash", str(SETUP), *args], env=env_for(tmp_path), capture_output=True, text=True,
                          check=False, stdin=subprocess.DEVNULL, timeout=60)


def setup_tty(tmp_path, typed, *args, env=None):
    """터미널에서 실행한 것처럼(입력이 tty) 돌리고 typed를 친다(목록이면 한 줄씩 사이를 두고).
    (종료 코드, 표준 출력, 터미널에 보인 글자)"""
    if not (tmp_path / "Caddyfile").exists():
        (tmp_path / "Caddyfile").write_text(HUB)
    master, slave = os.openpty()
    p = subprocess.Popen(["bash", str(SETUP), *args], env=env or env_for(tmp_path), stdin=slave, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    os.close(slave)
    for chunk in [typed] if isinstance(typed, str) else typed:
        time.sleep(0.5)
        os.write(master, chunk.encode())
    out, err = p.communicate(timeout=60)
    screen = b""
    while select.select([master], [], [], 0.1)[0]:
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        screen += chunk
    os.close(master)
    return p.returncode, out + err, screen.decode(errors="ignore")


def test_setup_fills_templates_and_adds_one_import(tmp_path):
    r = setup(tmp_path)
    assert r.returncode == 0, r.stderr
    assert "https://auction.viewops-team.duckdns.org" in r.stdout and "인증키: 없음" in r.stdout
    snippet = (tmp_path / "auction-radar.caddy").read_text()
    assert "auction.viewops-team.duckdns.org {" in snippet and f"root * {tmp_path}/var/www/site" in snippet
    assert "hide .*" in snippet
    assert re.findall(r"frame-ancestors ([^;\"]+)", snippet) == ["https://jobless-fish.github.io"]
    for name in UNITS:
        text = (tmp_path / "units" / name).read_text()
        assert not re.search(r"@[A-Z_]+@", text), name
    assert not re.search(r"@[A-Z_]+@|#ON#|#OFF#", snippet)
    # 관리자를 정하지 않으면 /admin/ 은 꺼져 있고, 승인 서버로 넘기는 길도 없다
    assert 'respond "관리자 승인 화면이 꺼져 있습니다" 404' in snippet
    assert "reverse_proxy" not in snippet and "basic" not in snippet and "발주 승인 화면: 꺼짐" in r.stdout
    adm = (tmp_path / "units" / "auction-radar-admin.service").read_text()
    assert "admin-serve --listen 127.0.0.1:18417 --origin https://auction.viewops-team.duckdns.org" in adm
    assert "EnvironmentFile" not in adm and "IPAddressDeny=any" in adm
    collector = (tmp_path / "units" / "auction-radar.service").read_text()
    assert f'-m auctionradar --db "{tmp_path}/var/db/auction.db" run' in collector
    assert f"EnvironmentFile=-{tmp_path}/etc/env" in collector and "MemoryMax=300M" in collector
    site = (tmp_path / "units" / "auction-radar-site.service").read_text()
    assert f'site --out "{tmp_path}/var/www/site" --swap --cadence 60' in site
    assert "EnvironmentFile" not in site and "RestrictAddressFamilies=AF_UNIX" in site  # 화면 만들기에는 키도 인터넷도 없다
    # 해설: Claude 키 파일은 해설 서비스만 읽는다. 키가 없으면 아무것도 보내지 않는다
    ex = (tmp_path / "units" / "auction-radar-explain.service").read_text()
    assert f'-m auctionradar --db "{tmp_path}/var/db/auction.db" explain run' in ex and "Type=oneshot" in ex
    assert f"EnvironmentFile=-{tmp_path}/etc/claude.env" in ex and f"{tmp_path}/etc/env" not in ex
    assert "ProtectSystem=strict" in ex and "MemoryMax=350M" in ex
    for other in ("auction-radar.service", "auction-radar-site.service", "auction-radar-admin.service"):
        assert "claude.env" not in (tmp_path / "units" / other).read_text(), other
    assert "OnCalendar=*-*-* *:07,37:00" in (tmp_path / "units" / "auction-radar-explain.timer").read_text()
    assert "Claude 해설: 키 없음 · 꺼짐" in r.stdout and not (tmp_path / "etc" / "claude.env").exists()
    assert (tmp_path / "var" / "db").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "etc" / "domain").read_text().strip() == "auction.viewops-team.duckdns.org"

    before = (tmp_path / "Caddyfile").read_text()
    assert setup(tmp_path).returncode == 0
    caddyfile = (tmp_path / "Caddyfile").read_text()
    assert caddyfile == before and caddyfile.startswith(HUB)
    assert caddyfile.count(f"import {tmp_path}/auction-radar.caddy") == 1

    if shutil.which("caddy"):
        env = {**os.environ, "XDG_DATA_HOME": str(tmp_path / "xdg"), "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
        v = subprocess.run(["caddy", "validate", "--adapter", "caddyfile", "--config", str(tmp_path / "Caddyfile")],
                           capture_output=True, text=True, env=env, timeout=60, check=False)
        assert v.returncode == 0, v.stderr[-500:]
    if shutil.which("systemd-analyze"):
        py = tmp_path / "opt" / "venv" / "bin" / "python"
        py.parent.mkdir(parents=True, exist_ok=True)
        py.symlink_to(shutil.which("python3"))
        v = subprocess.run(["systemd-analyze", "verify", *[str(tmp_path / "units" / u) for u in UNITS]],
                           capture_output=True, text=True, timeout=60, check=False,
                           env={**os.environ, "SYSTEMD_LOG_LEVEL": "warning"})
        assert v.returncode == 0 and not v.stderr.strip(), v.stderr


def test_key_prompt_is_hidden_and_stored_root_only(tmp_path):
    code, out, screen = setup_tty(tmp_path, FAKE_KEY + "\n")
    assert code == 0, out
    env = tmp_path / "etc" / "env"
    assert env.read_text() == f"DATA_GO_KR_KEY={FAKE_KEY}\n"
    assert env.stat().st_mode & 0o777 == 0o600
    assert FAKE_KEY not in out and FAKE_KEY not in screen  # 출력에도, 터미널 화면에도 안 보인다
    assert "다시 붙여 넣지 마세요" in out and "인증키: 있음" in out
    # 다시 돌려도 묻지 않고 키를 그대로 둔다
    assert setup(tmp_path).returncode == 0 and env.read_text() == f"DATA_GO_KR_KEY={FAKE_KEY}\n"


def test_bad_key_is_refused_without_echo(tmp_path):
    bad = "abc def 'quoted' 1234567890123456789"
    code, out, screen = setup_tty(tmp_path, bad + "\n", "--set-key")
    assert code != 0 and "키 모양이 이상합니다" in out
    assert bad not in out and bad not in screen
    assert not (tmp_path / "etc" / "env").exists()


def test_set_key_empty_removes_key(tmp_path):
    setup_tty(tmp_path, FAKE_KEY + "\n")
    code, out, _ = setup_tty(tmp_path, "\n", "--set-key")
    assert code == 0 and not (tmp_path / "etc" / "env").exists() and "인증키: 없음" in out


def test_domain_option_then_remove_and_purge(tmp_path):
    assert setup(tmp_path, "--domain", "auction.example.com").returncode == 0
    assert "auction.example.com {" in (tmp_path / "auction-radar.caddy").read_text()
    assert setup(tmp_path).returncode == 0
    assert "auction.example.com {" in (tmp_path / "auction-radar.caddy").read_text()

    r = setup(tmp_path, "--remove")
    assert r.returncode == 0, r.stderr
    assert (tmp_path / "Caddyfile").read_text().strip() == HUB.strip()
    assert not (tmp_path / "auction-radar.caddy").exists()
    assert not any((tmp_path / "units").iterdir())
    assert (tmp_path / "var" / "db").is_dir()
    assert setup(tmp_path, "--remove", "--purge").returncode == 0
    assert not (tmp_path / "var").exists() and not (tmp_path / "etc").exists()


def test_needs_domain_without_caddy(tmp_path):
    r = setup(tmp_path, caddyfile=False)
    assert r.returncode != 0 and "--domain" in r.stderr
    r = setup(tmp_path, "--domain", "auction.example.com", caddyfile=False)
    assert r.returncode == 0 and "Caddy 없음" in r.stdout


# ---- 발주 승인 화면의 관리자 -----------------------------------------------------------------
PASSWORD = "가상-test-pass-12345"  # 시험용으로 지어낸 비밀번호
FAKE_CADDY = """#!/usr/bin/env bash
# 시험용 가짜 caddy: 받은 인자를 적어 두고(비밀번호가 인자로 오지 않는지 보려고), 표준 입력으로 받은 비밀번호로 가짜 해시를 낸다
printf '%s\\n' "$*" >> "$(dirname "$0")/argv.log"
case "$1" in
  version) echo "v2.8.4 h1:fake" ;;
  hash-password) IFS= read -r pw; printf '$2a$14$%s\\n' "$(printf '%s' "$pw" | sha256sum | cut -c1-53)" ;;
esac
"""


def fake_caddy(tmp_path):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    f = d / "caddy"
    f.write_text(FAKE_CADDY)
    f.chmod(0o755)
    return env_for(tmp_path, AR_CADDY=str(f)), d / "argv.log"


def test_set_admin_hides_password_and_turns_admin_on_and_off(tmp_path):
    env, argv = fake_caddy(tmp_path)
    code, out, screen = setup_tty(tmp_path, ["\n", "boss\n", PASSWORD + "\n", PASSWORD + "\n"], "--set-admin", env=env)
    assert code == 0, out
    stored = (tmp_path / "etc" / "admin").read_text()
    assert re.fullmatch(r"boss \$2a\$14\$[0-9a-f]{53}\n", stored)
    assert (tmp_path / "etc" / "admin").stat().st_mode & 0o777 == 0o600
    for where in (out, screen, argv.read_text(), stored):
        assert PASSWORD not in where  # 화면·출력·명령줄·저장 파일 어디에도 비밀번호 그대로는 없다
    snippet = (tmp_path / "auction-radar.caddy").read_text()
    hashed = stored.split()[1]
    assert f"basic_auth @admin {{\n\t\tboss {hashed}\n\t}}" in snippet
    assert "reverse_proxy 127.0.0.1:18417" in snippet and "header_up X-AR-User {http.auth.user.id}" in snippet
    assert "respond" not in snippet and not re.search(r"@[A-Z_]+@|#ON#|#OFF#", snippet)
    assert (tmp_path / "auction-radar.caddy").stat().st_mode & 0o777 == 0o600
    assert "발주 승인 화면: https://auction.viewops-team.duckdns.org/admin/ (관리자 boss" in out

    # 다시 돌려도(자동 반영) 묻지 않고 관리자를 그대로 둔다. 옛 Caddy(2.8 전)면 basicauth로 쓴다
    (tmp_path / "bin" / "caddy").write_text(FAKE_CADDY.replace("v2.8.4", "v2.6.2"))
    r = subprocess.run(["bash", str(SETUP), "--update"], env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       timeout=60, check=False)
    assert r.returncode == 0, r.stderr
    assert f"\tbasicauth @admin {{\n\t\tboss {hashed}" in (tmp_path / "auction-radar.caddy").read_text()

    code, out, _ = setup_tty(tmp_path, ["\n", "\n"], "--set-admin", env=env)  # 키(처음에 비워 둠)·관리자 이름 둘 다 비움
    assert code == 0 and not (tmp_path / "etc" / "admin").exists() and "발주 승인 화면: 꺼짐" in out
    snippet = (tmp_path / "auction-radar.caddy").read_text()
    assert "꺼져 있습니다" in snippet and "reverse_proxy" not in snippet
    assert (tmp_path / "auction-radar.caddy").stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize("typed, why", [
    (["boss\n", PASSWORD + "\n", PASSWORD + "x\n"], "두 비밀번호가 다릅니다"),
    (["boss\n", "short\n", "short\n"], "너무 짧습니다"),
    (["Boss Name\n"], "이름은"),
])
def test_set_admin_refuses_bad_input(tmp_path, typed, why):
    env, _ = fake_caddy(tmp_path)
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "env").write_text("DATA_GO_KR_KEY=x\n")  # 키는 이미 있다(묻지 않게)
    code, out, screen = setup_tty(tmp_path, typed, "--set-admin", env=env)
    assert code != 0 and why in out
    assert not (tmp_path / "etc" / "admin").exists()
    assert PASSWORD not in out and PASSWORD not in screen


def test_set_admin_needs_terminal(tmp_path):
    env, _ = fake_caddy(tmp_path)
    (tmp_path / "Caddyfile").write_text(HUB)
    r = subprocess.run(["bash", str(SETUP), "--set-admin"], env=env, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=60, check=False)
    assert r.returncode != 0 and "터미널" in r.stderr


# ---- 진짜 Caddy로: 비밀번호 확인 → 승인 서버, 꺼지면 404 ------------------------------------------
def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def get(port, method, path, auth=None, headers=None, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    h = dict(headers or {})
    if auth:
        h["Authorization"] = "Basic " + base64.b64encode(auth.encode()).decode()
    c.request(method, path, body=body, headers=h)
    r = c.getresponse()
    out = r.status, r.read().decode("utf-8", "replace")
    c.close()
    return out


def start_caddy(tmp_path, port):
    """설치 스크립트가 만든 조각을 그대로 쓰되, 주소만 http://127.0.0.1:포트로 바꿔 띄운다."""
    snippet = (tmp_path / "auction-radar.caddy").read_text().replace("auction.example.com {", f"http://127.0.0.1:{port} {{")
    conf = tmp_path / "run.caddy"
    conf.write_text("{\n\tadmin off\n\tauto_https off\n}\n\n" + snippet)
    env = {**os.environ, "XDG_DATA_HOME": str(tmp_path / "xdg"), "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    p = subprocess.Popen(["caddy", "run", "--adapter", "caddyfile", "--config", str(conf)], env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            return p
        except OSError:
            if p.poll() is not None:
                raise AssertionError(p.stderr.read().decode()[-800:]) from None
            time.sleep(0.1)
    p.kill()
    raise AssertionError("caddy가 뜨지 않음")


@pytest.mark.skipif(shutil.which("caddy") is None, reason="caddy가 없음")
def test_real_caddy_guards_admin_and_passes_login_name(tmp_path):
    from auctionradar import db, orders
    from auctionradar.admin import AdminServer
    from auctionradar.config import Settings
    from auctionradar.site import export_site
    from auctionradar.timeutil import KST

    port, api = free_port(), free_port()
    code, out, _ = setup_tty(tmp_path, ["\n", "boss\n", PASSWORD + "\n", PASSWORD + "\n"], "--set-admin",
                             "--domain", "auction.example.com", env=env_for(tmp_path, AR_ADMIN_PORT=str(api)))
    assert code == 0, out
    # 가상 체인으로 화면 파일을 만들고, 승인 서버를 띄운다(시각은 결정을 받는 14시로 고정)
    t = int(datetime(2026, 12, 21, 13, 5, tzinfo=KST).timestamp())
    dbp = tmp_path / "var" / "db" / "auction.db"
    conn = db.connect(str(dbp))
    orders.run(conn, t)
    export_site(conn, tmp_path / "var" / "www" / "site", t, Settings())
    pid = conn.execute("SELECT id FROM proposals WHERE store = 's1'").fetchone()[0]
    conn.close()
    srv = AdminServer(f"127.0.0.1:{api}", str(dbp), f"http://127.0.0.1:{port}", now=lambda: t + 3300)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    p = start_caddy(tmp_path, port)
    login = "boss:" + PASSWORD
    try:
        assert get(port, "GET", "/orders.html")[0] == 200 and get(port, "GET", "/data/orders.json")[0] == 200
        for path in ("/admin/", "/admin/index.html", "/admin/api/orders"):
            assert get(port, "GET", path)[0] == 401, path
            assert get(port, "GET", path, auth="boss:wrong-password")[0] == 401, path
        code, body = get(port, "GET", "/admin/", auth=login)
        assert code == 200 and 'data-admin="1"' in body
        # 밖에서 X-AR-User를 보내도 Caddy가 로그인한 이름으로 덮어쓴다
        code, body = get(port, "GET", "/admin/api/orders", auth=login, headers={"X-AR-User": "mallory"})
        assert code == 200 and json.loads(body)["me"] == "boss"
        req = json.dumps({"id": pid, "action": "approve", "revision": 1, "note": ""})
        code, _ = get(port, "POST", "/admin/api/decide", auth=login, body=req,
                      headers={"Content-Type": "application/json", "Origin": "https://evil.example"})
        assert code == 403
        code, body = get(port, "POST", "/admin/api/decide", auth=login, body=req,
                         headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}"})
        assert code == 200 and json.loads(body)["status"] == "approved", body
    finally:
        p.terminate()
        p.wait(timeout=10)
    conn = db.connect(str(dbp))
    assert tuple(conn.execute("SELECT actor, action FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()) == ("boss", "approve")
    conn.close()

    # 관리자를 지우면 /admin/ 은 비밀번호와 상관없이 404
    code, out, _ = setup_tty(tmp_path, ["\n", "\n"], "--set-admin", env=env_for(tmp_path, AR_ADMIN_PORT=str(api)))
    assert code == 0, out
    p = start_caddy(tmp_path, port)
    try:
        code, body = get(port, "GET", "/admin/", auth=login)
        assert code == 404 and "꺼져 있습니다" in body
        assert get(port, "GET", "/admin/api/orders", auth=login)[0] == 404
        assert get(port, "GET", "/orders.html")[0] == 200
    finally:
        p.terminate()
        p.wait(timeout=10)
        srv.shutdown()
        srv.server_close()


def test_set_claude_key_hidden_root_only_and_removable(tmp_path):
    setup_tty(tmp_path, FAKE_KEY + "\n")
    code, out, screen = setup_tty(tmp_path, FAKE_CLAUDE + "\n", "--set-claude-key")
    assert code == 0, out
    f = tmp_path / "etc" / "claude.env"
    assert f.read_text() == f"ANTHROPIC_API_KEY={FAKE_CLAUDE}\n" and f.stat().st_mode & 0o777 == 0o600
    assert FAKE_CLAUDE not in out and FAKE_CLAUDE not in screen  # 출력에도, 터미널 화면에도 안 보인다
    assert "Claude 해설: 키 있음" in out and "다시 붙여 넣지 마세요" in out
    assert (tmp_path / "etc" / "env").read_text() == f"DATA_GO_KR_KEY={FAKE_KEY}\n"  # 경매 인증키는 그대로
    for p in (tmp_path / "units").iterdir():
        assert FAKE_CLAUDE not in p.read_text()
    assert FAKE_CLAUDE not in (tmp_path / "auction-radar.caddy").read_text()
    # 다시 돌려도 묻지 않고 그대로, 비워 넣으면 지운다
    assert setup(tmp_path).returncode == 0 and f.exists()
    code, out, _ = setup_tty(tmp_path, "\n", "--set-claude-key")
    assert code == 0 and not f.exists() and "Claude 해설: 키 없음" in out


@pytest.mark.parametrize("typed", ["sk-proj-abcdefghijklmnopqrstuvwxyz0123", "sk-ant-short", "sk-ant-api03 has space 1234567890"])
def test_bad_claude_key_is_refused_without_echo(tmp_path, typed):
    code, out, screen = setup_tty(tmp_path, typed + "\n", "--set-claude-key")
    assert code != 0 and "Claude 키 모양이 이상합니다" in out
    assert typed not in out and typed not in screen
    assert not (tmp_path / "etc" / "claude.env").exists()


def test_set_claude_key_needs_terminal_and_does_not_ask_data_key(tmp_path):
    r = setup(tmp_path, "--set-claude-key")
    assert r.returncode != 0 and "터미널에서 실행하세요" in r.stderr
    # Claude 키만 넣을 때는 경매 인증키를 묻지 않는다
    code, out, _ = setup_tty(tmp_path, FAKE_CLAUDE + "\n", "--set-claude-key")
    assert code == 0 and "공공데이터포털 인증키" not in out and not (tmp_path / "etc" / "env").exists()
