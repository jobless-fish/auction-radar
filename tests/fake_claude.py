"""가짜 Claude 서버(시험·화면 확인용). 실제 Claude가 아니며, 여기서 나온 답은 모두 '가상 응답'이다.

127.0.0.1에서 Messages API(/v1/messages)의 모양만 흉내 낸다. 받은 요청을 기록해 두고(키 값은 남기지 않고 있었는지만),
보낸 근거(<facts>)에서 숫자를 그대로 옮겨 그럴듯한 답을 만든다. mode로 거절·대체 모델·잘림·형식 오류·서버 오류와,
검증에서 걸러야 할 엉터리 답(inject)을 흉내 낸다. 배포하지 않는다.

    python tests/fake_claude.py --port 8850 --mode ok   # 화면 확인용으로 띄우기
"""

from __future__ import annotations

import argparse
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

FALLBACK_MODEL = "claude-opus-4-8"


def _facts(body: dict) -> list[dict]:
    text = "".join(c.get("text", "") if isinstance(c, dict) else str(c)
                   for m in body.get("messages", []) for c in (m["content"] if isinstance(m["content"], list) else [m["content"]]))
    m = re.search(r"<facts>\s*(\[.*?\])\s*</facts>", text, re.S)
    return json.loads(m.group(1)) if m else []


def _grab(pattern: str, text: str) -> str | None:
    m = re.search(pattern, text)
    return m.group(1) if m else None


def compose(facts: list[dict], inject: bool = False) -> dict:
    """근거 문장에서 숫자를 그대로 옮긴 가상 응답."""
    by_kind: dict[str, list[dict]] = {}
    for f in facts:
        by_kind.setdefault(f["kind"], []).append(f)
    points, stores, caveats = [], [], []
    head = "[가상 응답] 오늘은 큰 움직임이 없습니다"
    prices = by_kind.get("price", [])
    spikes = [f for f in prices if "급등" in f["text"] or "급락" in f["text"]]
    for f in (spikes or prices)[:2]:
        item = f["text"].split("(")[0]
        chg = _grab(r"평소보다 ([+-]\d+\.\d)%", f["text"])
        if chg:
            points.append({"kind": "fact", "text": f"[가상 응답] {item} 낙찰 평균이 평소보다 {chg}% 움직였습니다.", "refs": [f["id"]]})
            if f is (spikes or prices)[0] and spikes:
                head = f"[가상 응답] {item} 평소보다 {chg}%"
        vol = _grab(r"의 (\d+\.\d)%", f["text"])
        if vol:
            points.append({"kind": "fact", "text": f"[가상 응답] {item} 낙찰 물량은 평소의 {vol}%였습니다.", "refs": [f["id"]]})
            if float(vol) < 100 and chg and float(chg) > 0:
                points.append({"kind": "guess", "text": f"[가상 응답] {item} 물량이 평소보다 적게 들어온 것이 값을 끌어올렸을 수 있습니다.",
                               "refs": [f["id"]]})
    for f in by_kind.get("forecast", [])[:1]:
        p = _grab(r"예측: ([\d,]+)원", f["text"])
        if p:
            points.append({"kind": "fact", "text": f"[가상 응답] {f['text'].split(' ')[0]} 다음 거래일 예측은 {p}원입니다.", "refs": [f["id"]]})
    for f in by_kind.get("cost", [])[:1]:
        r = _grab(r"원가율 ([\d.]+% → [\d.]+%)", f["text"])
        if r:
            points.append({"kind": "fact", "text": f"[가상 응답] {f['text'].split('(')[0]} 원가율은 {r}입니다.", "refs": [f["id"]]})
    for f in by_kind.get("health", []) + by_kind.get("alarm", []):
        caveats.append("[가상 응답] 수집 상태나 예측 경보가 있어 오늘 숫자는 조심해서 보세요.")
        break

    lines = by_kind.get("line", [])
    for f in by_kind.get("proposal", []):
        if "승인 대기" not in f["text"]:
            continue
        pid = f["text"].split(" ")[0]
        total = _grab(r"합계 ([\d,]+)원", f["text"])
        summary = f"[가상 응답] {pid} 제안 합계는 {total}원입니다." if total else f"[가상 응답] {pid} 제안은 금액을 아직 모릅니다."
        changes = []
        for ln in [x for x in lines if x["text"].startswith(pid + " ")][:1]:
            item = ln["text"].split(" ")[1].rstrip(":")
            sug = float(_grab(r"제안 ([\d.,]+)kg", ln["text"]).replace(",", ""))
            pack = float(_grab(r"포장 ([\d.]+)kg", ln["text"]))
            need = _grab(r"받는 날 쓸 양 ([\d.,]+)kg", ln["text"])
            changes.append({"item": item, "qty": round(sug + pack, 1),
                            "why": f"[가상 응답] 받는 날 쓸 양 {need}kg에 비해 여유가 적어 포장 하나를 더합니다.", "refs": [ln["id"]]})
        stores.append({"proposal": pid, "summary": summary, "refs": [f["id"]], "changes": changes})

    if inject:  # 검증이 걸러야 하는 것들
        any_id = facts[0]["id"] if facts else "F1"
        points.append({"kind": "fact", "text": "[가상 응답] 배추 값이 평소보다 37.7% 올랐습니다.", "refs": [any_id]})  # 근거에 없는 숫자
        points.append({"kind": "fact", "text": "[가상 응답] 없는 근거를 단 문장입니다.", "refs": ["F999"]})
        points.append({"kind": "guess", "text": "[가상 응답] 근거 번호가 없는 문장입니다.", "refs": []})
        stores.append({"proposal": "P99999", "summary": "[가상 응답] 없는 제안", "refs": [any_id], "changes": []})
        if stores and stores[0]["proposal"] != "P99999" and lines:
            pid = stores[0]["proposal"]
            mine = [x for x in lines if x["text"].startswith(pid + " ")]
            ln = mine[1] if len(mine) > 1 else (mine[0] if mine else None)  # 정직한 초안(첫 줄)과 다른 품목
            if ln:
                item = ln["text"].split(" ")[1].rstrip(":")
                cap = float(_grab(r"한도 0~([\d.,]+)kg", ln["text"]).replace(",", ""))
                stores[0]["changes"] += [
                    {"item": item, "qty": cap + 1000, "why": "[가상 응답] 한도를 넘는 양", "refs": [ln["id"]]},
                    {"item": "금괴", "qty": 1, "why": "[가상 응답] 제안에 없는 품목", "refs": [ln["id"]]},
                ]
        caveats.append("[가상 응답] 근거에 없는 숫자 12345를 쓴 주의 문장입니다.")
    return {"headline": head, "points": points, "stores": stores, "caveats": caveats}


class FakeClaude(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, port: int = 0, mode: str = "ok"):
        self.mode = mode
        self.requests: list[dict] = []
        self.lock = threading.Lock()
        super().__init__(("127.0.0.1", port), Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def start(self) -> "FakeClaude":
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


class Handler(BaseHTTPRequestHandler):
    server: FakeClaude
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 조용히
        pass

    def _send(self, code: int, body: dict) -> None:
        raw = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("request-id", f"req_fake_{len(self.server.requests)}")
        self.end_headers()
        self.wfile.write(raw)

    def do_POST(self) -> None:
        try:
            self._post()
        except Exception as e:  # noqa: BLE001 - 가짜 서버의 실수는 500으로 드러낸다
            import traceback

            traceback.print_exc()
            self._send(500, {"type": "error", "error": {"type": "api_error", "message": f"가짜 서버 내부 오류: {e}"}})

    def _post(self) -> None:
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        rec = {"path": self.path, "body": body,
               "has_key": bool(self.headers.get("x-api-key") or (self.headers.get("authorization") or "").startswith("Bearer ")),
               "beta": self.headers.get("anthropic-beta") or "",
               "version": self.headers.get("anthropic-version") or ""}
        with self.server.lock:
            self.server.requests.append(rec)
        mode = self.server.mode
        if self.path.split("?")[0] != "/v1/messages":
            return self._send(404, {"type": "error", "error": {"type": "not_found_error", "message": "없는 주소"}})
        if not rec["has_key"]:
            return self._send(401, {"type": "error", "error": {"type": "authentication_error", "message": "키 없음"}})
        if mode.startswith("status:"):
            code = int(mode.split(":")[1])
            kind = {401: "authentication_error", 429: "rate_limit_error", 529: "overloaded_error"}.get(code, "api_error")
            return self._send(code, {"type": "error", "error": {"type": kind, "message": "가짜 서버 오류"}})
        model = body.get("model")
        facts = _facts(body)
        usage = {"input_tokens": 500 + len(json.dumps(facts, ensure_ascii=False)) // 2, "output_tokens": 900,
                 "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        msg = {"id": f"msg_fake_{len(self.server.requests)}", "type": "message", "role": "assistant", "model": model,
               "stop_sequence": None, "usage": usage,
               "content": [{"type": "thinking", "thinking": "", "signature": "fake"}]}
        if mode == "refusal":
            msg.update(stop_reason="refusal", content=[],
                       stop_details={"type": "refusal", "category": "cyber", "explanation": "가짜 거절"})
            return self._send(200, msg)
        if mode == "max_tokens":
            msg["content"].append({"type": "text", "text": '{"headline": "잘린'})
            msg["stop_reason"] = "max_tokens"
            return self._send(200, msg)
        if mode == "bad_json":
            msg["content"].append({"type": "text", "text": "JSON이 아닌 답"})
            msg["stop_reason"] = "end_turn"
            return self._send(200, msg)
        answer = compose(facts, inject=(mode == "inject"))
        msg["content"].append({"type": "text", "text": json.dumps(answer, ensure_ascii=False)})
        msg["stop_reason"] = "end_turn"
        if mode == "fallback":
            msg["model"] = FALLBACK_MODEL
            msg["content"] = [{"type": "fallback", "from": {"model": model}, "to": {"model": FALLBACK_MODEL},
                               "trigger": {"type": "refusal", "category": "cyber"}}] + msg["content"]
            usage["iterations"] = [
                {"type": "message", "model": model, "input_tokens": usage["input_tokens"], "output_tokens": 20,
                 "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
                {"type": "fallback_message", "model": FALLBACK_MODEL, "input_tokens": usage["input_tokens"], "output_tokens": 900,
                 "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
            ]
        return self._send(200, msg)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="가짜 Claude 서버(가상 응답, 시험·화면 확인용)")
    ap.add_argument("--port", type=int, default=8850)
    ap.add_argument("--mode", default="ok")
    a = ap.parse_args()
    srv = FakeClaude(a.port, a.mode)
    print(f"가짜 Claude 서버: {srv.url} (mode {a.mode}) · 가상 응답만 냅니다")
    srv.serve_forever()
