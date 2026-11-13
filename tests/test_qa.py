import sqlite3

from cutup import db, qa


def _conn():
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    c.executescript(db.SCHEMA)
    c.execute("INSERT INTO films (id, path, source_type) VALUES (1,'g.mp4','broadcast')")
    return c


def _play(c, no, ts, te, src="tagged", conf=1.0, tags=None):
    db.insert_play(c, 1, no, ts, te, src, conf, tags or {})


def test_low_confidence_and_untimed_flagged():
    c = _conn()
    _play(c, 1, 10.0, 15.0)
    _play(c, 2, None, None, src="pbp")                      # untimed
    _play(c, 3, 20.0, 25.0, src="ocr", conf=0.4, tags={"down": "2"})  # low conf
    c.commit()
    r = qa.check_film(c, 1, confidence_floor=0.8, expected_total=(1, 500))
    cats = {f.category for f in r.findings}
    assert "untimed" in cats and "low-confidence" in cats
    assert r.stats["untimed"] == 1 and r.stats["low_confidence"] == 1


def test_play_count_out_of_range():
    c = _conn()
    _play(c, 1, 1.0, 2.0)
    c.commit()
    r = qa.check_film(c, 1, expected_total=(80, 220))
    assert any(f.category == "play-count" for f in r.findings)


def test_inverted_times_is_error():
    c = _conn()
    _play(c, 1, 20.0, 10.0)          # end before start
    c.commit()
    r = qa.check_film(c, 1, expected_total=(1, 500))
    assert any(f.category == "bad-times" and f.severity == "error" for f in r.findings)


def _pbp(c, no, play_type=None):
    db.insert_play(c, 1, no, None, None, "pbp", 1.0,
                   {"play_type": play_type} if play_type else {})


def test_pbp_and_film_plays_are_counted_separately():
    """Importing a play-by-play must not read as the film doubling in length,
    nor as every play number appearing twice."""
    c = _conn()
    for n in range(1, 4):
        _play(c, n, float(n), n + 0.5)
        _pbp(c, n, "run")
    c.commit()
    r = qa.check_film(c, 1, expected_total=(1, 500))
    assert r.stats["plays"] == 3 and r.stats["pbp_plays"] == 3
    assert not any(f.category == "duplicate" for f in r.findings)


def test_pbp_count_agreeing_with_film_is_reported():
    c = _conn()
    for n in range(1, 4):
        _play(c, n, float(n), n + 0.5)
        _pbp(c, n, "pass")
    _pbp(c, 4, "punt")               # on the official list, not on coaches film
    c.commit()
    r = qa.check_film(c, 1, expected_total=(1, 500))
    f = next(f for f in r.findings if f.category == "pbp-count")
    assert f.severity == "info" and "agree" in f.message


def test_a_play_missing_from_the_film_is_flagged():
    """The failure no single-source check can see: the detector simply never
    proposed one of the snaps."""
    c = _conn()
    for n in range(1, 4):
        _pbp(c, n, "run")
    _play(c, 1, 1.0, 2.0)
    _play(c, 2, 3.0, 4.0)            # third snap never made it onto the cut
    c.commit()
    r = qa.check_film(c, 1, expected_total=(1, 500))
    f = next(f for f in r.findings if f.category == "pbp-count")
    assert f.severity == "warn" and "fewer on film" in f.message


def test_special_teams_only_in_the_pbp_is_not_a_discrepancy():
    """Coaches film cuts scrimmage downs; the PBP lists every kickoff and PAT.
    Counting those as missing plays would make the check cry wolf every game."""
    c = _conn()
    _play(c, 1, 1.0, 2.0)
    _pbp(c, 1, "run")
    for n, t in enumerate(("kickoff", "punt", "field_goal", "extra_point", "penalty"), 2):
        _pbp(c, n, t)
    c.commit()
    r = qa.check_film(c, 1, expected_total=(1, 500))
    assert next(f for f in r.findings if f.category == "pbp-count").severity == "info"


def test_no_pbp_means_no_cross_check():
    c = _conn()
    _play(c, 1, 1.0, 2.0)
    c.commit()
    r = qa.check_film(c, 1, expected_total=(1, 500))
    assert not any(f.category == "pbp-count" for f in r.findings)
    assert "pbp_plays" not in r.stats


def test_down_progression_gap():
    c = _conn()
    # 1st -> 2nd fine; then jump 2nd -> 4th same possession -> flagged
    _play(c, 1, 1.0, 2.0, tags={"possession": "Mines", "down": "1"})
    _play(c, 2, 3.0, 4.0, tags={"possession": "Mines", "down": "2"})
    _play(c, 3, 5.0, 6.0, tags={"possession": "Mines", "down": "4"})
    c.commit()
    r = qa.check_film(c, 1, expected_total=(1, 500))
    assert any(f.category == "down-gap" for f in r.findings)
