"""관리자 승인 서버: 발주 제안을 승인·수정·반려하는 작은 HTTP API. 127.0.0.1에서만 듣는다.

- 밖에서는 Caddy가 /admin 을 비밀번호(basic_auth)로 막고, 통과한 요청만 이 서버로 넘긴다. 로그인한 이름은 Caddy가
  X-AR-User 헤더에 넣어 준다(밖에서 보낸 같은 이름의 헤더는 Caddy가 덮어쓴다). 이 서버는 그 이름을 결정한 사람으로 적는다.
  이름이 없으면 아무것도 하지 않는다.
- 다른 사이트가 브라우저에 남은 로그인으로 요청을 보내지 못하게(CSRF): 쓰기 요청은 Origin이 이 사이트여야 하고
  (Sec-Fetch-Site가 있으면 same-origin), 본문은 JSON(Content-Type: application/json)만 받는다. 다른 사이트의 폼으로는
  JSON을 보낼 수 없고, 다른 사이트의 fetch는 사전 요청(CORS)에서 막힌다(이 서버는 CORS를 허락하지 않는다).
- 본문은 16KB까지, 응답은 캐시하지 않는다. 주소의 물음표 뒤는 보지 않는다.
- 결정 규칙(마감·사유·수량 상한·이미 처리됨)은 orders.decide가 지킨다. 화면을 거치지 않은 요청도 같은 규칙을 탄다.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import time
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

from . import db, explain, orders
from .orders import DecisionError

log = logging.getLogger("auction-radar.admin")

MAX_BODY = 16 * 1024
USER_HEADER = "X-AR-User"
DEFAULT_LISTEN = "127.0.0.1:18417"
_ORIGIN_RE = re.compile(r"^https?://[a-z0-9.-]+(:[0-9]{1,5})?$")


def parse_listen(text: str) -> tuple[str, int]:
    """'127.0.0.1:18417' → (host, port). 루프백 주소만 받는다(밖에 직접 열지 않는다)."""
    host, _, port = text.rpartition(":")
    host = host.strip("[]") or "127.0.0.1"
    if host == "localhost":
        host = "127.0.0.1"
    try:
        if not ipaddress.ip_address(host).is_loopback:
            raise ValueError
        p = int(port)
        if not 0 <= p <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError(f"듣는 주소는 127.0.0.1:포트 처럼 루프백이어야 합니다: {text!r}") from None
    return host, p


def check_origin(text: str) -> str:
    o = (text or "").strip().rstrip("/").lower()
    if not _ORIGIN_RE.match(o):
        raise ValueError(f"사이트 주소(origin)가 이상합니다: {text!r} (예: https://auction.example.org)")
    return o


class Handler(BaseHTTPRequestHandler):
    server: "AdminServer"
    server_version = "auction-radar-admin"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    _body_read = False

    def log_message(self, fmt: str, *args) -> None:  # 기본은 stderr로 모든 요청을 찍는다. 결정만 따로 남긴다
        log.debug("%s %s", self.address_string(), fmt % args)

    def _send(self, code: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        # 본문을 읽지 않고 거절한 쓰기 요청이면 연결을 닫는다. Caddy는 연결을 다시 쓰므로,
        # 남은 본문이 다음 요청의 머리로 읽히는 일을 막는다
        unread = self.command == "POST" and not self._body_read
        if unread:
            self.close_connection = True
        self.send_response(code)
        if unread:
            self.send_header("Connection", "close")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _user(self) -> str | None:
        try:
            return orders.check_actor(self.headers.get(USER_HEADER, ""))
        except DecisionError:
            return None

    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        user = self._user()
        if not user:
            return self._send(401, {"error": "로그인이 필요합니다"})
        if path != "/admin/api/orders":
            return self._send(404, {"error": "없는 주소입니다"})
        conn = self.server.connect()
        try:
            data = orders.snapshot(conn, int(self.server.now()))
            drafts = explain.drafts_for(conn, {p["id"]: p["revision"] for p in data["current"] if p["status"] == "pending"})
        finally:
            conn.close()
        data["drafts"] = drafts
        data["admin"] = True
        data["me"] = user
        data["cadence_s"] = 60
        data["health"] = {"level": "ok", "text": f"관리자 승인 화면 · {user}"}
        return self._send(200, data)

    def do_POST(self) -> None:
        self._body_read = False
        path = urlsplit(self.path).path
        user = self._user()
        if not user:
            return self._send(401, {"error": "로그인이 필요합니다"})
        if path != "/admin/api/decide":
            return self._send(404, {"error": "없는 주소입니다"})
        origin = (self.headers.get("Origin") or "").rstrip("/").lower()
        if origin != self.server.origin:
            return self._send(403, {"error": "다른 사이트에서 온 요청은 받지 않습니다"})
        sfs = self.headers.get("Sec-Fetch-Site")
        if sfs and sfs != "same-origin":
            return self._send(403, {"error": "다른 사이트에서 온 요청은 받지 않습니다"})
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if ctype != "application/json":
            return self._send(415, {"error": "JSON으로만 받습니다"})
        try:
            n = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            return self._send(400, {"error": "본문 길이가 이상합니다"})
        if n <= 0 or n > MAX_BODY:
            self.close_connection = True
            return self._send(413, {"error": "본문이 비었거나 너무 깁니다"})
        raw = self.rfile.read(n)
        self._body_read = True
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            return self._send(400, {"error": "JSON을 읽지 못했습니다"})
        if not isinstance(body, dict):
            return self._send(400, {"error": "JSON 객체여야 합니다"})
        pid, action, rev = body.get("id"), body.get("action"), body.get("revision")
        changes, note, draft = body.get("changes"), body.get("note", ""), body.get("draft")
        if not isinstance(pid, int) or isinstance(pid, bool) or not isinstance(action, str) \
                or not isinstance(rev, int) or isinstance(rev, bool) or not isinstance(note, str):
            return self._send(400, {"error": "id·action·revision·note 형식이 이상합니다"})
        if draft is not None and (not isinstance(draft, int) or isinstance(draft, bool) or draft <= 0):
            return self._send(400, {"error": "draft는 해설 번호(정수)여야 합니다"})
        if changes is not None:
            if not isinstance(changes, dict) or len(changes) > 40 or not all(
                    isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool) for k, v in changes.items()):
                return self._send(400, {"error": "changes는 {품목: kg} 형식이어야 합니다"})
        conn = self.server.connect()
        try:
            res = orders.decide(conn, pid, action, user, int(self.server.now()), revision=rev, changes=changes, note=note,
                                draft=draft)
        except DecisionError as e:
            return self._send(409, {"error": str(e)})
        finally:
            conn.close()
        log.info("결정: P%s %s (%s)", pid, res["status"], user)
        return self._send(200, {"ok": True, **res})


class AdminServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, listen: str, db_path: str, origin: str, now: Callable[[], float] = time.time):
        self.db_path = db_path
        self.origin = check_origin(origin)
        self.now = now
        super().__init__(parse_listen(listen), Handler)

    def connect(self):
        return db.connect(self.db_path)


def serve(listen: str, db_path: str, origin: str) -> int:
    srv = AdminServer(listen, db_path, origin)
    host, port = srv.server_address[:2]
    log.info("관리자 승인 서버: http://%s:%s (Caddy 뒤에서만, origin %s)", host, port, srv.origin)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0
