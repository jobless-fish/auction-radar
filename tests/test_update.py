"""자동 반영: CI를 통과한 커밋만 서버에 들어가는지. 가짜 GitHub(진짜 HTTP 서버)와 진짜 git 저장소로 본다."""

import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

ROOT = Path(__file__).resolve().parent.parent
UPDATE = ROOT / "deploy" / "server-update.sh"
pytestmark = pytest.mark.skipif(shutil.which("bash") is None or shutil.which("git") is None, reason="bash나 git이 없음")

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
           "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


class Server:
    def __init__(self, tmp: Path):
        self.tmp, self.origin, self.src = tmp, tmp / "origin", tmp / "src"
        self.answers: list = []  # 물어볼 때마다 앞에서 하나씩, 마지막 것은 계속
        self.asked: list[dict] = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                outer.asked.append({k: v[0] for k, v in parse_qs(urlsplit(self.path).query).items()})
                a = outer.answers.pop(0) if len(outer.answers) > 1 else outer.answers[0]
                self.send_response(200 if isinstance(a, list) else a)
                self.end_headers()
                self.wfile.write(json.dumps({"workflow_runs": a}).encode() if isinstance(a, list) else b"{}")

            def log_message(self, *a):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.git(tmp, "init", "-q", "-b", "main", str(self.origin))
        self.old = self.commit("처음")
        self.git(tmp, "clone", "-q", str(self.origin), str(self.src))
        self.new = self.commit("새 코드")

    def git(self, where: Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(where), *args], env=os.environ | GIT_ENV, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, text: str) -> str:
        d = self.origin / "deploy"
        d.mkdir(exist_ok=True)
        (d / "server-setup.sh").write_text(f'echo "{text}" >> "{self.tmp}/installed"\n')
        self.git(self.origin, "add", "-A")
        self.git(self.origin, "commit", "-qm", text)
        return self.git(self.origin, "rev-parse", "HEAD")

    def ran(self, conclusion: str | None = "success", sha: str | None = None, no: int = 1, branch: str = "main", event: str = "push") -> dict:
        return {"head_sha": sha or self.new, "head_branch": branch, "event": event, "run_number": no,
                "status": "completed" if conclusion else "in_progress", "conclusion": conclusion}

    def update(self, **env: str) -> str:
        r = subprocess.run(["bash", str(UPDATE)], capture_output=True, text=True, timeout=60, env=os.environ | GIT_ENV | {
            "AR_SRC": str(self.src), "AR_VAR": str(self.tmp), "AR_CI_URL": f"http://127.0.0.1:{self.http.server_port}/runs",
            "AR_CI_WAIT": "0", "AR_CI_TRIES": "3", "no_proxy": "127.0.0.1"} | env)
        assert r.returncode == 0, r.stderr
        return r.stdout

    @property
    def live(self) -> str:
        return self.git(self.src, "rev-parse", "HEAD")


@pytest.fixture
def server(tmp_path):
    s = Server(tmp_path)
    yield s
    s.http.shutdown()
    s.http.server_close()


def test_passed_commit_is_installed(server):
    server.answers = [[server.ran()]]
    assert "반영" in server.update() and server.live == server.new
    assert (server.tmp / "installed").read_text() == "새 코드\n"
    assert server.asked == [{"head_sha": server.new, "branch": "main", "event": "push", "per_page": "20"}]


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "action_required"])
def test_anything_but_success_stays_out(server, conclusion):
    server.answers = [[server.ran(conclusion)]]
    assert "통과하지 못해" in server.update() and server.live == server.old
    assert "통과하지 못해" in (server.tmp / "update-status").read_text()
    assert (server.tmp / "installed").read_text() == "처음\n"  # 옛 버전 그대로 Caddy 줄만 확인
    assert len(server.asked) == 1


def test_waits_while_running_then_installs(server):
    server.answers = [[], [server.ran(None)], [server.ran()]]
    server.update()
    assert server.live == server.new and len(server.asked) == 3


def test_still_running_goes_to_the_next_turn(server):
    server.answers = [[server.ran(None)]]
    assert "도는 중" in server.update() and server.live == server.old and len(server.asked) == 3
    server.answers = [[server.ran()]]
    server.update()
    assert server.live == server.new


def test_success_of_something_else_does_not_count(server):
    server.answers = [[server.ran(sha=server.old), server.ran(branch="other"), server.ran(event="pull_request")]]
    assert "아직 없어" in server.update() and server.live == server.old


def test_latest_run_decides(server):
    server.answers = [[server.ran("success", no=1), server.ran("failure", no=2)]]
    server.update()
    assert server.live == server.old


@pytest.mark.parametrize("answer", [403, 500])
def test_no_answer_from_github_keeps_the_current_version(server, answer):
    server.answers = [answer]
    assert "물어보지 못해" in server.update() and server.live == server.old


def test_unknown_origin_is_not_trusted(server):
    server.answers = [[server.ran()]]
    assert "물어보지 못해" in server.update(AR_CI_URL="") and server.live == server.old and server.asked == []


def test_owner_can_force_it_by_hand(server):
    server.answers = [500]
    server.update(AR_SKIP_CI="1")
    assert server.live == server.new and server.asked == []


def test_nothing_new_asks_nothing(server):
    server.answers = [[server.ran()]]
    server.update()
    server.asked.clear()
    server.update()
    assert server.asked == []


def test_server_looks_at_the_workflow_that_exists():
    assert "actions/workflows/ci.yml/runs" in UPDATE.read_text(encoding="utf-8")
    assert "\n  push:\n" in (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
