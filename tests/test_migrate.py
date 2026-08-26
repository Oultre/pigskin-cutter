"""The formation-key migration. It rewrites a coach's real data, so the
collision and idempotency cases matter more than the happy path."""

import sqlite3

import pytest

from cutup import db


def _old_library(rows):
    """A v1 library: schema present, version 1, tags as given."""
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA)
    conn.execute("PRAGMA user_version = 1")
    conn.execute("INSERT INTO films (id, path, source_type) VALUES (1,'g.mp4','broadcast')")
    for play_id, tags in enumerate(rows, start=1):
        conn.execute("INSERT INTO plays (id, film_id, play_no, source, confidence) "
                     "VALUES (?,1,?, 'pbp', 1.0)", (play_id, play_id))
        for k, v in tags.items():
            conn.execute("INSERT INTO tags (play_id, key, value, source, confidence) "
                         "VALUES (?,?,?, 'pbp', 1.0)", (play_id, k, v))
    conn.commit()
    return conn


def _keys(conn, play_id):
    return {r["key"]: r["value"] for r in
            conn.execute("SELECT key, value FROM tags WHERE play_id = ?", (play_id,))}


def test_imported_formations_become_off_form():
    """The whole point: the tendency dashboard reads off_form and found nothing."""
    conn = _old_library([{"formation": "Shotgun"}, {"formation": "I-Form"}])
    notes = db.migrate(conn)
    assert _keys(conn, 1) == {"off_form": "Shotgun"}
    assert _keys(conn, 2) == {"off_form": "I-Form"}
    assert any("renamed 2" in n for n in notes)


def test_a_play_holding_both_keeps_the_charted_value():
    """(play_id, key) is the primary key — a blind rename would collide."""
    conn = _old_library([{"formation": "Shotgun", "off_form": "Trips Right"}])
    db.migrate(conn)
    assert _keys(conn, 1) == {"off_form": "Trips Right"}      # the charted one wins


def test_no_formation_tags_left_anywhere():
    conn = _old_library([{"formation": "A"}, {"formation": "B", "off_form": "C"}])
    db.migrate(conn)
    assert conn.execute("SELECT COUNT(*) FROM tags WHERE key='formation'").fetchone()[0] == 0


def test_other_tags_are_untouched():
    conn = _old_library([{"formation": "Shotgun", "down": "3", "distance": "7"}])
    db.migrate(conn)
    assert _keys(conn, 1) == {"off_form": "Shotgun", "down": "3", "distance": "7"}


def test_the_version_is_stamped_so_it_runs_once():
    conn = _old_library([{"formation": "Shotgun"}])
    assert db.migrate(conn)                      # did work
    assert db.schema_version(conn) == db.SCHEMA_VERSION
    assert db.migrate(conn) == []                # second run is a no-op


def test_running_twice_does_not_corrupt_anything():
    conn = _old_library([{"formation": "Shotgun"}])
    db.migrate(conn); db.migrate(conn)
    assert _keys(conn, 1) == {"off_form": "Shotgun"}


def test_a_library_with_nothing_to_fix_still_stamps_the_version():
    conn = _old_library([{"down": "1"}])
    assert db.migrate(conn) == []
    assert db.schema_version(conn) == db.SCHEMA_VERSION


def test_a_new_library_is_created_at_the_current_version(tmp_path):
    conn = db.initialize(tmp_path / "new.sqlite")
    assert db.schema_version(conn) == db.SCHEMA_VERSION
    assert db.migrate(conn) == []                # nothing to do on a fresh one


# -- v3: mis-parsed formations --------------------------------------------

from cutup.ingest.pbp import looks_like_formation      # noqa: E402


@pytest.mark.parametrize("text", ["No Huddle-Shotgun", "No Huddle", "Shotgun",
                                  "Trips Right", "I-Form Offset"])
def test_real_formations_are_accepted(text):
    assert looks_like_formation(text)


@pytest.mark.parametrize("text", [
    "PENALTY Mines False Start (",
    "PENALTY SDM Offside (",
    "PENALTY Mines Personal Foul (",
    "",
    "   ",
    "Shotgun, and then a long sentence that keeps going about the play",
    "some prose ending in a comma,",
])
def test_junk_is_rejected(text):
    assert not looks_like_formation(text)


def test_a_penalty_row_records_no_formation():
    """The player is bracketed mid-sentence, so the prefix is not a formation."""
    from cutup.ingest import pbp
    tags = pbp.parse_play(
        "1st and 10 at CSM25",
        "PENALTY Mines False Start (Heckman,Zach) 5 yards from Mines29 to Mines24. NO PLAY.")
    assert "off_form" not in tags
    assert tags["player"] == "Heckman,Zach"        # the player is still read


def test_a_normal_snap_still_records_its_formation():
    from cutup.ingest import pbp
    tags = pbp.parse_play(
        "1st and 10 at CSM25",
        "No Huddle-Shotgun Frye,Jalen rush middle for 2 yards gain to the SDM27.")
    assert tags["off_form"] == "No Huddle-Shotgun"


def test_migration_removes_imported_junk_but_keeps_charted_values():
    conn = _old_library([])
    conn.execute("PRAGMA user_version = 2")
    for pid, (val, src) in enumerate([
        ("No Huddle-Shotgun", "pbp"),        # good import  -> kept
        ("PENALTY Mines False Start (", "pbp"),   # junk import -> removed
        ("PENALTY (whatever", "tagged"),     # a coach typed it -> kept, not ours to judge
    ], start=1):
        conn.execute("INSERT INTO plays (id, film_id, play_no, source, confidence) "
                     "VALUES (?,1,?,?,1.0)", (pid, pid, src))
        conn.execute("INSERT INTO tags (play_id, key, value, source, confidence) "
                     "VALUES (?,'off_form',?,?,1.0)", (pid, val, src))
    conn.commit()

    notes = db.migrate(conn)
    left = {r["value"] for r in conn.execute("SELECT value FROM tags WHERE key='off_form'")}
    assert left == {"No Huddle-Shotgun", "PENALTY (whatever"}
    assert any("removed 1" in n for n in notes)
    assert db.schema_version(conn) == db.SCHEMA_VERSION
