"""보안 문서(docs/security.md)가 코드와 어긋나지 않는지: 적어 둔 테스트가 있는지, 서비스 설정과 화면 코드가 적은 대로인지."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DOC = (ROOT / "docs" / "security.md").read_text(encoding="utf-8")
UNITS = {n: (ROOT / "deploy" / "server" / f"auction-radar{n}.service").read_text(encoding="utf-8") for n in ("", "-site", "-admin", "-explain")}


def lines(unit: str) -> set[str]:
    return {x.strip() for x in unit.splitlines() if not x.startswith("#")}


def test_every_test_named_in_the_document_exists():
    named = set(re.findall(r"`(test_\w+)`", DOC))
    here = {m for f in (ROOT / "tests").glob("test_*.py") for m in re.findall(r"^def (test_\w+)", f.read_text(encoding="utf-8"), re.M)}
    assert len(named) > 10 and named <= here, named - here


def test_each_service_gets_only_its_own_key():
    files = {n: [x for x in lines(u) if x.startswith("EnvironmentFile")] for n, u in UNITS.items()}
    assert files == {"": ["EnvironmentFile=-@ETC@/env"], "-site": [], "-admin": [], "-explain": ["EnvironmentFile=-@ETC@/claude.env"]}


@pytest.mark.parametrize("name", UNITS)
def test_services_are_locked_down(name):
    u = lines(UNITS[name])
    assert {"User=auctionradar", "NoNewPrivileges=true", "ProtectSystem=strict", "ProtectHome=true", "PrivateTmp=true",
            "CapabilityBoundingSet=", "ReadWritePaths=@VAR@"} <= u
    assert all(any(x.startswith(k) for x in u) for k in ("CPUQuota=", "MemoryMax=", "Nice="))
    net = next(x for x in u if x.startswith("RestrictAddressFamilies="))
    if name == "-site":
        assert net == "RestrictAddressFamilies=AF_UNIX"
    if name == "-admin":
        assert {"IPAddressAllow=localhost", "IPAddressDeny=any"} <= u


def test_screens_never_build_html_from_text():
    risky = re.compile(r"\.(inner|outer)HTML|insertAdjacentHTML|document\.write|\beval\(|new Function|srcdoc")
    scripts = list((ROOT / "auctionradar" / "static").glob("*.js"))
    assert len(scripts) > 5 and not [f.name for f in scripts if risky.search(f.read_text(encoding="utf-8"))]
    pages = list((ROOT / "auctionradar" / "static").glob("*.html"))
    assert pages and not [f.name for f in pages if re.search(r"<script(?![^>]*\bsrc=)|\son\w+=", f.read_text(encoding="utf-8"))]


def test_caddy_sends_the_promised_headers():
    c = (ROOT / "deploy" / "server" / "caddy-auction-radar.caddy").read_text(encoding="utf-8")
    assert "default-src 'none'; script-src 'self'" in c and "Strict-Transport-Security" in c and "X-Content-Type-Options nosniff" in c
