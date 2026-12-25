"""거래 단위 점검. 값은 모두 지어낸 것이다."""

from __future__ import annotations

from auctionradar import db, units
from conftest import NOW, settle_row, trade


def fish(i: int, price: float, size: str, unit: str, **kw) -> dict:
    return trade(i) | {"gds_lclsf_nm": "신선 해면어류", "gds_mclsf_nm": "갈치", "gds_sclsf_nm": "갈치", "scsbd_prc": str(price),
                           "unit_qty": size, "unit_nm": unit, "pkg_nm": "상자", "qty": "2"} | kw


def test_audit_counts_units_and_compares_packs(tmp_path):
    conn = db.connect(str(tmp_path / "u.db"))
    rows = [fish(i, 100000, "10", "kg") for i in range(6)] + [fish(10 + i, 90000, "1", "kg") for i in range(2)]
    rows += [fish(20, 5000, "1", "마리"), fish(21, 5000, "0", "kg")]
    db.insert_trades(conn, rows, int(NOW), "initial")
    crab = {"gds_lclsf_nm": "활 해면갑각류", "gds_mclsf_nm": "게", "gds_sclsf_nm": "대게", "unit_qty": "1", "unit_tot_qty": "20"}
    db.insert_settlements(conn, [settle_row(1), settle_row(2) | crab], int(NOW))
    d = units.audit(conn, NOW)
    assert d["sea"] == [{"label": "게(활)", "n": 1, "p": 45000.0, "packs": [{"size": 1.0, "unit": "kg", "pkg": "망", "n": 1, "p": 45000.0}]}]
    f = d["fields"]["fish"]
    assert (f["rows"], f["skipped"], f["units"]) == (10, 1, {"kg": 9, "마리": 1})
    it = d["items"][0]
    assert it["label"].startswith("갈치") and it["n"] == 9
    assert (it["more"], it["one"]["n"]) == ({"n": 6, "p": 10000.0}, 3)
    assert {(p["size"], p["unit"], p["n"], p["p"]) for p in it["packs"]} == {(10.0, "kg", 6, 10000.0), (1.0, "kg", 2, 90000.0), (1.0, "마리", 1, 5000.0)}


def test_settle_two_ways_agree(tmp_path):
    conn = db.connect(str(tmp_path / "u.db"))
    db.insert_trades(conn, [trade(i) for i in range(5)], int(NOW), "initial")
    db.insert_settlements(conn, [settle_row(1)], int(NOW))
    st = units.audit(conn, NOW)["items"][0]["settle"]
    assert st == {"n": 1, "by_total": 900.0, "by_pack": 900.0}


def test_refresh_runs_once_a_day(tmp_path):
    conn = db.connect(str(tmp_path / "u.db"))
    assert units.stale(conn, NOW)
    assert units.refresh(conn, NOW).startswith("단위 점검")
    assert units.refresh(conn, NOW + 600) == "" and not units.stale(conn, NOW)
    assert units.stale(conn, NOW + 86400)
