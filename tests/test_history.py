"""예측 시험용 지난 자료 파일."""

import json

from auctionradar import history
from auctionradar.timeutil import kst_day, shift_day
from conftest import NOW


def put(conn, day, src, m="배추", amount=1000.0, base=2.0, n=3):
    conn.execute("INSERT INTO daily_items (trd_date, src, lclsf_nm, mclsf_nm, sclsf_nm, basis, amount, base, n) "
                 "VALUES (?, ?, '엽경채류', ?, ?, 'kg', ?, ?, ?)", (day, src, m, m, amount, base, n))


def test_dump_keeps_daily_totals_without_today_or_rare_items(conn):
    today = kst_day(NOW)
    for k in range(0, 25):
        put(conn, shift_day(today, -k), "settle")
    put(conn, shift_day(today, -1), "rt", amount=900.0)
    put(conn, shift_day(today, -1), "settle", m="드문것")
    d = history.dump(conn, NOW)
    assert today not in d["days"] and len(d["days"]) == 24
    assert [s["m"] for s in d["series"]] == ["배추"]
    assert d["series"][0]["rows"][-2:] == [[23, 1, 900, 2.0, 3], [23, 0, 1000, 2.0, 3]]


def test_file_is_made_once_a_day(conn, tmp_path):
    a, b, c = (tmp_path / x for x in ("a.json", "b.json", "c.json"))
    history.place_file(conn, NOW, tmp_path, a)
    for k in range(1, 25):
        put(conn, shift_day(kst_day(NOW), -k), "settle")
    history.place_file(conn, NOW, tmp_path, b)
    assert json.loads(b.read_text())["series"] == []  # 같은 날은 다시 만들지 않는다
    history.place_file(conn, NOW + 86400, tmp_path, c)
    assert json.loads(c.read_text())["series"] and len(list(tmp_path.glob(".history-v*"))) == 1
