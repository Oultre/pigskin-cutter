"""Splitting coaches film into plays by what is on screen.

Driven with synthetic field-green series rather than video, because what is
being tested is the *decision* — where a run of field becomes a play, what
counts as separable, which spans get flagged for review. Whether
``field_fraction`` reads real turf correctly is a different question, settled
by measuring real film, and the numbers that came out of that measurement are
recorded in the module docstring.
"""

import pytest

from cutup import fieldsplit as fs
from cutup.fieldsplit import field_to_segments, long_spans, looks_separable

FPS = fs.SAMPLE_FPS
ON, OFF = 0.85, 0.03          # the two populations measured on real film


def series(segments):
    """Build (times, fractions) from ``[('play', 20.0), ('bar', 2.0)]``."""
    times, vals = [], []
    k = 0
    for kind, secs in segments:
        for _ in range(int(round(secs * FPS))):
            times.append(round(k / FPS, 3))
            vals.append(ON if kind == "play" else OFF)
            k += 1
    return times, vals


def cutup(n_plays=5, play_s=21.0, bar_s=2.0):
    """A coaches cut-up: play, scoreboard, play, scoreboard…"""
    return series([("play", play_s), ("bar", bar_s)] * n_plays)


# -- finding the plays -----------------------------------------------------


def test_every_play_between_scoreboard_shots_is_found():
    segs = field_to_segments(*cutup(n_plays=6))
    assert len(segs) == 6


def test_a_play_spans_both_camera_angles():
    """Coaches film shows each play wide then tight. Both are on the field, so
    both belong to one play — splitting there is the bug this method avoids."""
    times, vals = cutup(n_plays=1, play_s=22.0)
    segs = field_to_segments(times, vals)
    assert len(segs) == 1 and segs[0][1] - segs[0][0] == pytest.approx(22.0, abs=0.6)


def test_the_scoreboard_shot_is_not_a_play():
    segs = field_to_segments(*cutup(n_plays=3))
    for a, b in segs:
        assert b - a > fs.MIN_PLAY_S


def test_a_stray_field_frame_is_not_a_play():
    """A flash of grass in a replay sting is not a snap."""
    times, vals = series([("bar", 3.0), ("play", 1.0), ("bar", 3.0), ("play", 20.0)])
    assert len(field_to_segments(times, vals)) == 1


def test_a_play_running_to_the_end_of_the_film_still_counts():
    times, vals = series([("bar", 2.0), ("play", 20.0)])
    segs = field_to_segments(times, vals)
    assert len(segs) == 1 and segs[0][1] >= 21.0


def test_no_samples_is_no_plays():
    assert field_to_segments([], []) == []


# -- is this film splittable this way at all? ------------------------------


def test_a_cutup_with_scoreboard_shots_is_separable():
    ok, decisive = looks_separable(cutup(n_plays=5)[1])
    assert ok and decisive > 0.95


def test_continuous_single_camera_film_is_not_separable():
    """A phone on a tripod is all field, all the time. There is no boundary in
    it to find, and saying so beats returning the whole recording as one play."""
    ok, _ = looks_separable(series([("play", 300.0)])[1])
    assert not ok


def test_film_sitting_in_the_undecided_middle_is_not_separable():
    """Washed-out or night film where nothing is clearly on or off the field
    must refuse rather than split on noise."""
    ok, decisive = looks_separable([fs.FIELD_ON] * 200)
    assert not ok and decisive < 0.5


def test_no_samples_is_not_separable():
    assert looks_separable([]) == (False, 0.0)


# -- the review queue ------------------------------------------------------


def test_an_overlong_span_is_flagged_not_dropped():
    """A missed boundary and a genuine kick return look identical here, so
    this is a queue for a human, not a filter."""
    times, vals = series([("play", 48.0), ("bar", 2.0), ("play", 20.0)])
    segs = field_to_segments(times, vals)
    assert len(segs) == 2
    assert len(long_spans(segs)) == 1


def test_ordinary_plays_are_not_flagged():
    assert long_spans(field_to_segments(*cutup(n_plays=4))) == []
