"""상시 서버 설치 스크립트(deploy/server-setup.sh): 시험 모드로 틀 채우기, 키 숨김 입력, Caddy import, 되풀이, 걷어 내기.

AR_TEST=1이면 계정·권한·파이썬·systemd·Caddy 검사는 건너뛰고 파일만 만든다.
caddy나 systemd-analyze가 있으면 만든 설정을 실제로 검사한다.
"""

import os
import re
import select
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "deploy" / "server-setup.sh"
UNITS = ["auction-radar.service", "auction-radar-site.service", "auction-radar-site.timer",
         "auction-radar-update.service", "auction-radar-update.timer"]
HUB = ("viewops-team.duckdns.org {\n    encode gzip\n    reverse_proxy 127.0.0.1:8765\n}\n\n"
       "news.viewops-team.duckdns.org {\n    respond \"news\"\n}\n")
FAKE_KEY = "a1b2c3d4e5f60718293a4b5c6d7e8f90a1b2c3d4e5f60718293a4b5c6d7e8f9%2B=="

pytestmark = pytest.mark.skipif(shutil.which("bash") is None, reason="bash가 없음")


def env_for(tmp_path):
    return {**os.environ, "AR_TEST": "1", "AR_SRC": str(ROOT), "AR_BASE": str(tmp_path / "opt"),
            "AR_VAR": str(tmp_path / "var"), "AR_ETC": str(tmp_path / "etc"), "AR_UNIT_DIR": str(tmp_path / "units"),
            "AR_CADDYFILE": str(tmp_path / "Caddyfile"), "AR_SNIPPET": str(tmp_path / "auction-radar.caddy")}


def setup(tmp_path, *args, caddyfile=True):
    if caddyfile and not (tmp_path / "Caddyfile").exists():
        (tmp_path / "Caddyfile").write_text(HUB)
    return subprocess.run(["bash", str(SETUP), *args], env=env_for(tmp_path), capture_output=True, text=True,
                          check=False, stdin=subprocess.DEVNULL, timeout=60)


def setup_tty(tmp_path, typed: str, *args):
    """터미널에서 실행한 것처럼(입력이 tty) 돌리고 typed를 친다. (종료 코드, 표준 출력, 터미널에 보인 글자)"""
    if not (tmp_path / "Caddyfile").exists():
        (tmp_path / "Caddyfile").write_text(HUB)
    master, slave = os.openpty()
    p = subprocess.Popen(["bash", str(SETUP), *args], env=env_for(tmp_path), stdin=slave, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True)
    os.close(slave)
    time.sleep(0.5)
    os.write(master, typed.encode())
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
        assert not re.search(r"@[A-Z]+@", text), name
    collector = (tmp_path / "units" / "auction-radar.service").read_text()
    assert f'-m auctionradar --db "{tmp_path}/var/db/auction.db" run' in collector
    assert f"EnvironmentFile=-{tmp_path}/etc/env" in collector and "MemoryMax=300M" in collector
    site = (tmp_path / "units" / "auction-radar-site.service").read_text()
    assert f'site --out "{tmp_path}/var/www/site" --swap --cadence 60' in site
    assert "EnvironmentFile" not in site and "RestrictAddressFamilies=AF_UNIX" in site  # 화면 만들기에는 키도 인터넷도 없다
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
