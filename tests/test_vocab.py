import sqlite3

from cutup import db, vocab


def _conn(tag_rows=()):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(db.SCHEMA)
    conn.execute("INSERT INTO films (id, path, source_type) VALUES (1,'g.mp4','broadcast')")
    for i, tags in enumerate(tag_rows, start=1):
        db.insert_play(conn, 1, i, float(i), float(i) + 5, "tagged", 1.0, tags)
    conn.commit()
    return conn


# -- closed fields ---------------------------------------------------------


def test_play_type_is_closed_so_it_cannot_be_misspelled():
    """A typed "rush" silently vanished from tendencies; buttons fix that."""
    out = vocab.suggestions(_conn(), "play_type")
    assert out["closed"] is True
    assert "run" in out["values"] and "pass" in out["values"]


def test_closed_fields_keep_their_own_order_not_usage_order():
    conn = _conn([{"down": "3"}, {"down": "3"}, {"down": "1"}])
    assert vocab.suggestions(conn, "down")["values"][:4] == ["1", "2", "3", "4"]


def test_a_value_outside_the_closed_set_still_shows_up():
    """Imported or older data must not become invisible."""
    conn = _conn([{"play_type": "reverse"}])
    out = vocab.suggestions(conn, "play_type")
    assert "reverse" in out["values"]
    assert out["values"].index("run") < out["values"].index("reverse")


def test_the_closed_set_is_not_duplicated_by_usage():
    conn = _conn([{"play_type": "run"}, {"play_type": "run"}])
    values = vocab.suggestions(conn, "play_type")["values"]
    assert values.count("run") == 1


# -- open fields -----------------------------------------------------------


def test_open_fields_offer_the_coachs_own_words_first():
    conn = _conn([{"off_form": "Gun Trey"}] * 3 + [{"off_form": "Pistol Ace"}])
    out = vocab.suggestions(conn, "off_form")
    assert out["closed"] is False
    assert out["values"][0] == "Gun Trey"        # most used leads
    assert out["values"][1] == "Pistol Ace"
    assert "Trips" in out["values"]              # generic seeds still follow


def test_a_fresh_library_falls_back_to_the_seed_terms():
    out = vocab.suggestions(_conn(), "off_form")
    assert out["values"][:3] == vocab.SEEDS["off_form"][:3]


def test_a_seed_already_in_use_is_not_offered_twice():
    conn = _conn([{"off_form": "Trips"}])
    values = vocab.suggestions(conn, "off_form")["values"]
    assert values.count("Trips") == 1
    assert values[0] == "Trips"


def test_case_differences_do_not_produce_duplicate_suggestions():
    conn = _conn([{"off_form": "trips"}])
    values = vocab.suggestions(conn, "off_form")["values"]
    assert [v.casefold() for v in values].count("trips") == 1


def test_learned_values_are_ordered_by_how_often_they_are_used():
    conn = _conn([{"off_play": "Power"}] * 2 + [{"off_play": "Counter"}] * 5)
    assert vocab.learned(conn, "off_play")[:2] == ["Counter", "Power"]


def test_blank_values_are_never_suggested():
    conn = _conn([{"off_form": "Trips"}, {"off_form": "   "}])
    assert "   " not in vocab.suggestions(conn, "off_form")["values"]


def test_an_unknown_field_returns_an_empty_open_list():
    out = vocab.suggestions(_conn(), "made_up_field")
    assert out["closed"] is False and out["values"] == []


def test_every_advertised_field_answers():
    conn = _conn()
    for key in vocab.FIELDS:
        out = vocab.suggestions(conn, key)
        assert out["key"] == key and isinstance(out["values"], list)


def test_no_playbook_data_set_is_bundled():
    """The seeds are generic terminology, not a shipped playbook database."""
    total = sum(len(v) for v in vocab.SEEDS.values())
    assert total < 200
