"""The derived down & distance. A wrong answer here looks confident and is worse
than a blank, so the refusals matter as much as the arithmetic."""

import pytest

from cutup import scoutlog


def prev(**kw):
    base = {"down": "1", "distance": "10", "gain": "0"}
    base.update(kw)
    return base


# -- the ordinary case -----------------------------------------------------


@pytest.mark.parametrize("down,dist,gain,expected", [
    ("1", "10", "4", (2, 6)),
    ("2", "6", "2", (3, 4)),
    ("3", "4", "1", (4, 3)),
    ("1", "10", "0", (2, 10)),
])
def test_short_of_the_sticks_advances_the_down(down, dist, gain, expected):
    assert scoutlog.next_down_distance(prev(down=down, distance=dist, gain=gain)) == expected


@pytest.mark.parametrize("down,dist,gain", [
    ("1", "10", "10"), ("2", "6", "9"), ("3", "4", "4"), ("4", "1", "2"),
])
def test_making_the_line_to_gain_is_first_and_ten(down, dist, gain):
    assert scoutlog.next_down_distance(prev(down=down, distance=dist, gain=gain)) == (1, 10)


def test_a_loss_adds_to_the_distance():
    assert scoutlog.next_down_distance(prev(down="1", distance="10", gain="-3")) == (2, 13)


def test_distance_never_drops_below_one():
    """Arithmetic can't produce '2nd & 0'."""
    down, dist = scoutlog.next_down_distance(prev(down="1", distance="10", gain="9"))
    assert (down, dist) == (2, 1)


# -- the refusals ----------------------------------------------------------


@pytest.mark.parametrize("result", ["touchdown", "interception", "fumble", "safety"])
def test_possession_changing_results_are_not_guessed(result):
    assert scoutlog.next_down_distance(prev(gain="4", result=result)) is None


def test_fourth_down_short_of_the_sticks_is_not_guessed():
    """Turnover on downs — the next snap belongs to the other team."""
    assert scoutlog.next_down_distance(prev(down="4", distance="3", gain="1")) is None


@pytest.mark.parametrize("play_type", ["punt", "kickoff", "field_goal", "extra_point"])
def test_special_teams_do_not_predict_the_next_snap(play_type):
    assert scoutlog.next_down_distance(prev(gain="0", play_type=play_type)) is None


def test_missing_yardage_is_not_guessed():
    """The down advanced, but by how much is unknown — leave it blank."""
    assert scoutlog.next_down_distance({"down": "2", "distance": "7"}) is None


def test_missing_down_or_distance_is_not_guessed():
    assert scoutlog.next_down_distance({"gain": "4", "distance": "10"}) is None
    assert scoutlog.next_down_distance({"gain": "4", "down": "1"}) is None


def test_junk_values_do_not_crash_or_invent():
    assert scoutlog.next_down_distance({"down": "goal", "distance": "x", "gain": "?"}) is None
    assert scoutlog.next_down_distance({}) is None


# -- building the entry ----------------------------------------------------


def test_context_carries_forward():
    derived, _ = scoutlog.new_entry_tags(
        prev(gain="4", quarter="2", possession="CSM", drive="5"))
    assert derived["quarter"] == "2"
    assert derived["possession"] == "CSM"
    assert derived["drive"] == "5"
    assert derived["down"] == "2" and derived["distance"] == "6"


def test_the_first_entry_of_a_film_has_nothing_to_carry():
    derived, defaults = scoutlog.new_entry_tags(None)
    assert derived == {}
    assert defaults == {"personnel": "11"}


def test_defaults_never_overwrite_something_derived():
    derived, defaults = scoutlog.new_entry_tags(prev(gain="4", personnel="12"))
    assert "personnel" not in derived        # personnel isn't carried forward
    assert defaults["personnel"] == "11"     # so the default still applies


def test_blank_context_is_not_carried_as_empty_strings():
    derived, _ = scoutlog.new_entry_tags(prev(gain="4", quarter="", possession=None))
    assert "quarter" not in derived and "possession" not in derived


def test_derived_values_are_marked_as_inference():
    """CLAUDE.md: nothing derived is silently trusted."""
    assert scoutlog.DERIVED_SOURCE == "derived"
    assert scoutlog.DERIVED_CONFIDENCE < 1.0


def test_describe_explains_what_was_filled_in():
    derived, defaults = scoutlog.new_entry_tags(prev(gain="4", quarter="2"))
    text = scoutlog.describe(derived, defaults)
    assert "2 & 6" in text and "last play" in text
    assert "carried quarter" in text
    assert "personnel 11" in text


def test_describe_handles_an_empty_first_entry():
    assert scoutlog.describe({}, {}) == "new entry"
