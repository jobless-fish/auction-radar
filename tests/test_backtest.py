"""지난 자료로 견주기. 값은 시험용으로 지어낸 것이다."""

import json

from auctionradar import backtest, cli, history
from auctionradar.prices import load_history
from auctionradar.timeutil import shift_day
from test_forecast import at, mean_reverting


def test_backtest_reads_the_file_like_the_db_and_learns_only_from_the_past(conn, tmp_path, capsys):
    days = mean_reverting(conn)
    now = at(shift_day(days[-1], 1), 13)
    f = tmp_path / "history.json"
    f.write_text(json.dumps(history.dump(conn, now)), encoding="utf-8")
    h = backtest.read(f)
    ref = load_history(conn, shift_day(days[-1], -history.DAYS), shift_day(days[-1], 1))
    assert set(h.cells) == set(ref.cells) and h.days == ref.days and h.cover == ref.cover

    res = backtest.walk(h, days=6)
    cut = h.days[-4]
    for per in h.cells.values():  # 뒷날 값을 바꿔도 앞날 예측은 그대로여야 한다
        for d in per["kg"]:
            if d > cut:
                for c in per["kg"][d].values():
                    c[0] *= 3
    later = {(b, k): yh for b, k, _, yh, _ in backtest.walk(h, days=6)}
    early = [r for r in res if r[0] <= cut]
    assert early and all(abs(later[(b, k)] - yh) < 1e-9 for b, k, _, yh, _ in early)

    assert cli.main(["backtest", str(f), "--days", "10"]) == 0
    out = capsys.readouterr().out
    assert "학습 품목 전체" in out and "→ 어제 값보다 +" in out
