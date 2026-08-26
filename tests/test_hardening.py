"""Three review findings: template traversal, operator interpolation, and the
per-play query storm behind the scout sheet."""

import sqlite3

import pytest

from cutup import db, filters, scout
from cutup.errors import FilterError
from cutup.render import _render_filename


# -- filename templates ----------------------------------------------------


def test_a_template_cannot_walk_from_a_field_to_module_globals():
    """str.format would happily traverse into __globals__ and put it in a name."""
    out = _render_filename("{play_no.__class__.__init__.__globals__}.mp4", 7, "G1", {})
    assert "globals" not in out and "module" not in out
    assert out == "007.mp4"                      # refused, fell back to the default


@pytest.mark.parametrize("template", [
    "{play_no.__class__}.mp4",
    "{film.__len__}.mp4",
    "{play_no[0]}.mp4",
    "{film.upper}.mp4",
])
def test_attribute_and_index_access_are_refused(template):
    out = _render_filename(template, 7, "G1", {"film": "x"})
    assert out == "007.mp4"


def test_ordinary_templates_still_work():
    assert _render_filename("{play_no:03d}.mp4", 7, "G1", {}) == "007.mp4"
    assert _render_filename("{play_no}_{off_form}.mp4", 7, "G1",
                            {"off_form": "trips"}) == "7_trips.mp4"
    assert _render_filename("{film}-{down}.mp4", 7, "CSM", {"down": "3"}) == "CSM-3.mp4"


def test_an_unknown_field_is_still_just_blank():
    assert _render_filename("{play_no}{nope}.mp4", 7, "G1", {}) == "7.mp4"


# -- the SQL operator ------------------------------------------------------


def test_an_operator_outside_the_allowlist_is_refused_at_the_sql():
    """The safety must live where the string is built, not only in the parser."""
    evil = filters.Predicate(key="down", op="= 1 OR 1=1 --", values=["3"])
    with pytest.raises(FilterError, match="operator"):
        filters._predicate_sql(evil, None)


@pytest.mark.parametrize("op", ["=", "!=", ">", "<", ">=", "<="])
def test_every_real_operator_still_compiles(op):
    sql, params = filters._predicate_sql(
        filters.Predicate(key="down", op=op, values=["3"]), None)
    assert f"t.value {op} ?" in sql or "CAST(t.value AS REAL)" in sql
    assert params[0] == "down"


def test_in_and_exists_are_unaffected():
    sql, _ = filters._predicate_sql(
        filters.Predicate(key="down", op="in", values=["1", "2"]), None)
    assert "t.value IN (?, ?)" in sql
    sql, _ = filters._predicate_sql(filters.Predicate(key="down", op="exists", values=[]), None)
    assert "t.key = ?" in sql


# -- the scout sheet's query count ----------------------------------------


class _CountingConn:
    """Wraps a connection and counts execute() calls."""

    def __init__(self, conn):
        self._conn, self.queries = conn, 0

    def execute(self, *a, **k):
        self.queries += 1
        return self._conn.execute(*a, **k)


def _library(n_plays):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA)
    conn.execute("INSERT INTO films (id, path, label, source_type) VALUES (1,'g.mp4','G','broadcast')")
    for i in range(1, n_plays + 1):
        db.insert_play(conn, 1, i, float(i), float(i) + 5, "tagged", 1.0,
                       {"down": "1", "distance": "10", "off_form": "Trips"})
    conn.commit()
    return conn


def test_the_sheet_costs_the_same_two_queries_at_any_size():
    """It used to be one query per play: 160 round trips for a single game."""
    small = _CountingConn(_library(5))
    scout.rows_for(small)
    big = _CountingConn(_library(200))
    scout.rows_for(big)
    assert small.queries == big.queries == 2, f"{small.queries} vs {big.queries}"


def test_the_rows_are_unchanged_by_the_regrouping():
    rows = scout.rows_for(_library(3))
    assert len(rows) == 3
    assert rows[0]["down"] == "1" and rows[0]["off_form"] == "Trips"
    assert rows[0]["film"] == "G" and rows[0]["play_no"] == 1
    assert [r["play_no"] for r in rows] == [1, 2, 3]


def test_a_play_with_no_tags_still_produces_a_row():
    conn = _library(1)
    conn.execute("INSERT INTO plays (film_id, play_no, t_start, t_end, source, confidence) "
                 "VALUES (1, 2, 50, 56, 'detected', 0.5)")
    conn.commit()
    rows = scout.rows_for(conn)
    assert len(rows) == 2
    assert rows[1]["source"] == "detected" and "down" not in rows[1]


def test_filtering_by_film_still_scopes_the_tags():
    conn = _library(2)
    conn.execute("INSERT INTO films (id, path, label, source_type) VALUES (2,'h.mp4','H','broadcast')")
    db.insert_play(conn, 2, 1, 1.0, 2.0, "tagged", 1.0, {"down": "4", "off_form": "Empty"})
    conn.commit()
    one = scout.rows_for(conn, 2)
    assert len(one) == 1 and one[0]["off_form"] == "Empty"
    assert len(scout.rows_for(conn, 1)) == 2


# -- DNS rebinding ---------------------------------------------------------

from fastapi.testclient import TestClient          # noqa: E402

from cutup.library import Library                  # noqa: E402
from cutup.web.app import LOOPBACK_HOSTS, create_app, host_is_allowed, host_only  # noqa: E402


@pytest.mark.parametrize("header,expected", [
    ("127.0.0.1:8777", "127.0.0.1"),
    ("127.0.0.1", "127.0.0.1"),
    ("localhost:8000", "localhost"),
    ("[::1]:8777", "::1"),
    ("EVIL.EXAMPLE:8777", "evil.example"),
    ("", ""),
])
def test_the_port_is_stripped_from_the_host_header(header, expected):
    assert host_only(header) == expected


@pytest.mark.parametrize("header", ["127.0.0.1:8777", "localhost:8000", "[::1]:8777", ""])
def test_reaching_the_app_at_its_own_address_is_fine(header):
    assert host_is_allowed(header, LOOPBACK_HOSTS)


@pytest.mark.parametrize("header", [
    "evil.example:8777",          # the rebinding case: browser thinks it's here
    "attacker.test",
    "192.168.1.50:8777",          # not bound there, so not a way in
])
def test_a_host_we_do_not_answer_to_is_refused(header):
    assert not host_is_allowed(header, LOOPBACK_HOSTS)


def test_an_address_the_user_chose_to_bind_is_allowed():
    """serve --host 192.168.1.50 makes that a legitimate way to reach the app."""
    allowed = LOOPBACK_HOSTS | {"192.168.1.50"}
    assert host_is_allowed("192.168.1.50:8777", allowed)
    assert not host_is_allowed("evil.example:8777", allowed)


def _served(tmp_path):
    lib = Library.init(tmp_path / "guard")
    lib.conn.commit(); root = lib.root; lib.close()
    return create_app(root)


def test_a_rebinding_request_is_blocked_end_to_end(tmp_path):
    """The whole point: a page on another domain must not read the library."""
    c = TestClient(_served(tmp_path), base_url="http://evil.example:8777")
    r = c.get("/api/films")
    assert r.status_code == 403
    assert "own address" in r.json()["error"]


def test_the_same_request_from_localhost_succeeds(tmp_path):
    c = TestClient(_served(tmp_path), base_url="http://127.0.0.1:8777")
    assert c.get("/api/films").status_code == 200


def test_writes_are_blocked_too_not_just_reads(tmp_path):
    c = TestClient(_served(tmp_path), base_url="http://evil.example:8777")
    r = c.post("/api/scout/export", json={"format": "csv"})
    assert r.status_code == 403
