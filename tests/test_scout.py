import csv
import sqlite3

import pytest

from cutup import db, scout


def _conn(plays):
    """plays: list of (play_no, tags)"""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA)
    conn.execute("INSERT INTO films (id, path, label, source_type) VALUES (1,'g.mp4','CSM v SDM','broadcast')")
    for no, tags in plays:
        db.insert_play(conn, 1, no, float(no) * 10, float(no) * 10 + 6, "tagged", 1.0, tags)
    conn.commit()
    return conn


def _scrimmage():
    return _conn([
        (1, {"down": "1", "distance": "10", "hash": "L", "play_type": "run", "off_form": "trips"}),
        (2, {"down": "2", "distance": "8", "hash": "R", "play_type": "pass", "off_form": "trips"}),
        (3, {"down": "3", "distance": "12", "hash": "M", "play_type": "pass", "off_form": "empty"}),
        (4, {"down": "1", "distance": "10", "hash": "L", "play_type": "run", "off_form": "trips"}),
        (5, {"down": "4", "distance": "9", "play_type": "punt"}),          # special teams
    ])


# -- rows and columns ------------------------------------------------------


def test_rows_flatten_tags_into_columns():
    rows = scout.rows_for(_scrimmage())
    assert len(rows) == 5
    first = rows[0]
    assert first["play_no"] == 1 and first["down"] == "1" and first["hash"] == "L"
    assert first["film"] == "CSM v SDM"
    assert first["t_start"] == 10.0


def test_columns_put_the_scouting_order_first_then_extras():
    conn = _conn([(1, {"down": "1", "zz_custom": "x", "play_type": "run"})])
    cols = scout.columns_for(scout.rows_for(conn))
    assert cols.index("play_no") < cols.index("down") < cols.index("play_type")
    assert cols[-1] == "zz_custom"          # unknown tags survive, at the end


def test_rows_can_be_limited_to_one_film():
    conn = _scrimmage()
    conn.execute("INSERT INTO films (id, path, label, source_type) VALUES (2,'h.mp4','Other','broadcast')")
    db.insert_play(conn, 2, 1, 1.0, 2.0, "tagged", 1.0, {"down": "1"})
    conn.commit()
    assert len(scout.rows_for(conn, 1)) == 5
    assert len(scout.rows_for(conn, 2)) == 1


# -- distance buckets ------------------------------------------------------


@pytest.mark.parametrize("dist,expected", [
    (1, "short"), (3, "short"), (4, "medium"), (6, "medium"),
    (7, "long"), (10, "long"), (11, "very long"), (25, "very long"),
])
def test_distance_buckets(dist, expected):
    assert scout.distance_bucket(dist) == expected


def test_distance_bucket_ignores_junk():
    assert scout.distance_bucket(None) is None
    assert scout.distance_bucket("goal") is None
    assert scout.distance_bucket("") is None


# -- tendencies ------------------------------------------------------------


def test_tendencies_by_down_split_run_and_pass():
    t = scout.tendencies(scout.rows_for(_scrimmage()), "down")
    by = {b["value"]: b for b in t["buckets"]}
    assert by["1"]["run"] == 2 and by["1"]["pass"] == 0 and by["1"]["run_pct"] == 100
    assert by["2"]["pass"] == 1 and by["2"]["pass_pct"] == 100
    assert "4" not in by                     # the punt is not a scrimmage down


def test_special_teams_are_excluded_from_both_sides_of_the_ratio():
    """A punt says nothing about play-calling; it must not dilute the percentages."""
    t = scout.tendencies(scout.rows_for(_scrimmage()), "down")
    assert t["plays"] == 4                   # 5 plays, 4 scrimmage
    assert t["run"] == 2 and t["pass"] == 2
    assert t["run_pct"] == 50 and t["pass_pct"] == 50


def test_tendencies_by_hash_and_formation():
    rows = scout.rows_for(_scrimmage())
    by_hash = {b["value"]: b for b in scout.tendencies(rows, "hash")["buckets"]}
    assert by_hash["L"]["total"] == 2 and by_hash["L"]["run"] == 2
    by_form = {b["value"]: b for b in scout.tendencies(rows, "off_form")["buckets"]}
    assert by_form["trips"]["total"] == 3
    assert by_form["empty"]["pass"] == 1


def test_numeric_dimensions_sort_in_order_not_by_volume():
    conn = _conn([
        (1, {"down": "3", "play_type": "pass"}),
        (2, {"down": "3", "play_type": "pass"}),
        (3, {"down": "1", "play_type": "run"}),
    ])
    t = scout.tendencies(scout.rows_for(conn), "down")
    assert [b["value"] for b in t["buckets"]] == ["1", "3"]


def test_distance_dimension_sorts_short_to_long():
    conn = _conn([
        (1, {"distance": "15", "play_type": "pass"}),
        (2, {"distance": "2", "play_type": "run"}),
        (3, {"distance": "8", "play_type": "pass"}),
    ])
    t = scout.tendencies(scout.rows_for(conn), "distance")
    assert [b["value"] for b in t["buckets"]] == ["short", "long", "very long"]


def test_plays_missing_the_dimension_are_skipped_not_bucketed_as_blank():
    conn = _conn([
        (1, {"down": "1", "play_type": "run"}),
        (2, {"play_type": "pass"}),                    # no down recorded
    ])
    t = scout.tendencies(scout.rows_for(conn), "down")
    assert [b["value"] for b in t["buckets"]] == ["1"]
    assert t["plays"] == 1


def test_no_scrimmage_plays_reports_zero_rather_than_dividing_by_zero():
    conn = _conn([(1, {"down": "4", "play_type": "punt"})])
    t = scout.tendencies(scout.rows_for(conn), "down")
    assert t["plays"] == 0 and t["run_pct"] == 0 and t["pass_pct"] == 0
    assert t["buckets"] == []


# -- export ----------------------------------------------------------------


def test_csv_export_round_trips(tmp_path):
    rows = scout.rows_for(_scrimmage())
    out = scout.to_csv(rows, tmp_path / "sheet.csv")
    lines = list(csv.reader(out.open(encoding="utf-8-sig")))
    assert len(lines) == 6                       # header + 5 plays
    header = lines[0]
    assert header[0] == "play_no" and "hash" in header
    assert lines[1][header.index("play_type")] == "run"


def test_csv_export_uses_a_bom_so_excel_reads_utf8(tmp_path):
    out = scout.to_csv(scout.rows_for(_scrimmage()), tmp_path / "s.csv")
    assert out.read_bytes().startswith(b"\xef\xbb\xbf")


def test_xlsx_export_has_a_frozen_filterable_header(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    rows = scout.rows_for(_scrimmage())
    out = scout.to_xlsx(rows, tmp_path / "sheet.xlsx")
    ws = openpyxl.load_workbook(out).active
    assert ws.max_row == 6                       # header + 5 plays
    assert ws.freeze_panes == "A2"
    assert ws.auto_filter.ref is not None
    assert ws.cell(row=1, column=1).value == "play_no"
    assert ws.cell(row=1, column=1).font.bold


def test_export_creates_the_folder_if_it_is_missing(tmp_path):
    out = scout.to_csv(scout.rows_for(_scrimmage()), tmp_path / "new" / "deep" / "s.csv")
    assert out.exists()


# -- tag-field upgrade -----------------------------------------------------


def test_personnel_ships_in_the_default_tag_fields():
    from cutup.config import Config
    assert "personnel" in Config().tag_fields


def test_a_library_on_the_old_stock_fields_gains_personnel(tmp_path):
    """Otherwise the tag pass would never offer the field tendencies read."""
    from cutup.config import Config
    (tmp_path / "config.json").write_text(
        '{"tag_fields": ["distance", "off_form", "play_type"]}', encoding="utf-8")
    assert Config.load(tmp_path).tag_fields == ["distance", "personnel", "off_form", "play_type"]


def test_a_coachs_own_field_list_is_left_alone(tmp_path):
    from cutup.config import Config
    (tmp_path / "config.json").write_text(
        '{"tag_fields": ["distance", "coverage"]}', encoding="utf-8")
    assert Config.load(tmp_path).tag_fields == ["distance", "coverage"]
