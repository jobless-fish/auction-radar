"""설치본 점검: 저장소의 화면·SQL 파일이 설치된 꾸러미에 다 들었는지 보고, 빈 DB로 화면을 만들어 본다 (CI가 부른다).

  python deploy/check-install.py 빈폴더

개발용 설치(pip install -e)는 저장소를 그대로 읽어 빠진 파일을 놓친다. 서버는 보통 설치를 쓰므로 여기서 잡는다.
"""

import json
import subprocess
import sys
from pathlib import Path

import auctionradar
from auctionradar.site import PAGES

SRC = Path(__file__).resolve().parent.parent / "auctionradar"
GOT = Path(auctionradar.__file__).resolve().parent


def main(out: Path) -> str | None:
    if GOT == SRC:
        return "설치본이 아니라 저장소를 읽고 있습니다"
    want = {p.relative_to(SRC) for p in SRC.rglob("*") if p.is_file() and p.suffix != ".pyc"}
    lost = sorted(str(p) for p in want if not (GOT / p).is_file())
    if lost:
        return "설치본에 빠진 파일: " + ", ".join(lost)
    out.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, "-m", "auctionradar", "--db", str(out / "smoke.db"), "site", "--out", str(out / "www")], check=True)
    missing = [p for p in PAGES if not (out / "www" / p).is_file()]
    if missing:
        return "만들어지지 않은 화면: " + ", ".join(missing)
    for f in sorted((out / "www" / "data").glob("*.json")):
        json.loads(f.read_text(encoding="utf-8"))
    print(f"파일 {len(want)}개 모두 있음 · 화면 {len(PAGES)}개 만듦")
    return None


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
