"""Snap and play-end detection.

Driven with synthetic tracks rather than film, because the point of testing it
here is the *logic* — does a pan fool it, does a tight zoom get flagged, does a
clip starting mid-play get refused — and each of those is a scenario you would
have to go find real footage of. Accuracy against real film is the accuracy
script's job (`cutup analyze accuracy`), on the machine with the graphics card.
"""

import random

import pytest

from cutup.analyze import snap
from cutup.analyze.snap import find_play_end, find_snap, find_snaps, motion_series

FPS = 10.0
HEIGHT = 100.0                 # a player 100 px tall
SPRINT = 2.0 * HEIGHT / FPS    # 2 player-heights a second, in px per frame


def make_film(segments, players=22, fps=FPS, pan=0.0, jitter=0.0, seed=1):
    """Tracks for a recording described as ``[('still', 2.0), ('action', 3.0)]``.

    Positions carry across segments, so a multi-rep recording is continuous —
    generating each rep from scratch would teleport everyone back to the line
    between reps, and a teleport reads as a burst of motion that isn't there.

    ``pan`` shifts every box by the same amount each frame — a camera panning,
    which must not read as players moving. ``jitter`` is per-player detector
    noise, which must not read as a snap.
    """
    rnd = random.Random(seed)
    pos = [[120.0 + i * 40, 300.0 + (i % 2) * 80] for i in range(players)]
    vel = [[SPRINT * (1 if i % 2 else -1), SPRINT * 0.3 * (1 if i % 3 else -1)]
           for i in range(players)]
    frames = []
    k = 0
    for kind, secs in segments:
        for _ in range(int(round(secs * fps))):
            if kind == "action":
                for i in range(players):
                    pos[i][0] += vel[i][0]
                    pos[i][1] += vel[i][1]
            w = HEIGHT * 0.4
            boxes = [{"id": i, "conf": 0.9,
                      "xyxy": [pos[i][0] + pan * k + rnd.uniform(-jitter, jitter) - w / 2,
                               pos[i][1] + rnd.uniform(-jitter, jitter) - HEIGHT / 2,
                               pos[i][0] + pan * k + rnd.uniform(-jitter, jitter) + w / 2,
                               pos[i][1] + rnd.uniform(-jitter, jitter) + HEIGHT / 2]}
                     for i in range(players)]
            frames.append({"t": round(k / fps, 3), "boxes": boxes})
            k += 1
    return frames


def make_play(still_s=2.0, action_s=3.0, tail_s=2.0, **kw):
    """One play: everyone set, everyone moving, everyone stopped."""
    return make_film([("still", still_s), ("action", action_s), ("still", tail_s)], **kw)


# -- the motion signal -----------------------------------------------------


def test_a_still_line_reads_as_no_motion():
    m = motion_series(make_play(still_s=3, action_s=0, tail_s=0))
    assert max(v for v in m.values if v is not None) < 0.01


def test_players_moving_reads_as_motion():
    m = motion_series(make_play(still_s=0, action_s=3, tail_s=0))
    assert min(v for v in m.values if v is not None) > 1.0


def test_a_panning_camera_is_not_players_moving():
    """Sideline film pans on every play. Without subtracting it, every frame
    of every play would look like a snap."""
    m = motion_series(make_play(still_s=3, action_s=0, tail_s=0, pan=25.0))
    assert max(v for v in m.values if v is not None) < 0.01


def test_motion_is_measured_in_player_heights_not_pixels():
    """A tight zoom and a wide shot have to produce the same numbers, or a
    threshold tuned on one camera is wrong on every other."""
    wide = motion_series(make_play(still_s=0, action_s=2, tail_s=0))
    scaled = make_play(still_s=0, action_s=2, tail_s=0)
    for f in scaled:                       # the same play, filmed twice as close
        for b in f["boxes"]:
            b["xyxy"] = [v * 2 for v in b["xyxy"]]
    assert motion_series(scaled).values[3] == pytest.approx(wide.values[3], rel=0.01)


def test_a_frame_with_nobody_tracked_is_a_gap_not_a_zero():
    """"Nothing moved" and "nothing was seen" are different facts. Confusing
    them is how a detector reports a confident snap in footage of an empty
    field."""
    frames = make_play(still_s=1, action_s=1, tail_s=0)
    frames[5]["boxes"] = []
    m = motion_series(frames)
    assert m.values[4] is None and m.values[5] is None
    assert None not in m.values[:4]


def test_untracked_boxes_are_skipped():
    """Motion compares a player against himself; an anonymous box has no
    earlier self to compare to."""
    frames = make_play(still_s=1, action_s=0, tail_s=0, players=8)
    for f in frames:
        f["boxes"].append({"id": None, "conf": 0.3, "xyxy": [0, 0, 500, 500]})
    m = motion_series(frames)
    assert m.tracked[0] == 8


# -- finding the snap ------------------------------------------------------


def test_the_snap_lands_where_the_players_moved():
    m = motion_series(make_play(still_s=2.0, action_s=3.0))
    d = find_snap(m)
    assert d.time_s == pytest.approx(2.0, abs=0.2)
    assert d.confidence > 0.7


def test_the_snap_survives_a_panning_camera():
    """The headline claim of this module."""
    m = motion_series(make_play(still_s=2.0, action_s=3.0, pan=25.0))
    assert find_snap(m).time_s == pytest.approx(2.0, abs=0.2)


def test_the_snap_survives_detector_jitter():
    """Boxes wobble by a few pixels every frame. That is not a snap."""
    m = motion_series(make_play(still_s=2.0, action_s=3.0, jitter=2.0))
    d = find_snap(m)
    assert d.time_s == pytest.approx(2.0, abs=0.2) and d.confidence > 0.5


def test_a_clip_that_starts_mid_play_gets_no_snap():
    """Refusing beats guessing: with no snap found the coach's own in-point
    stands, instead of being moved somewhere wrong with confidence."""
    d = find_snap(motion_series(make_play(still_s=0, action_s=3, tail_s=2)))
    assert d.time_s is None and d.confidence == 0.0


def test_a_clip_that_is_all_play_says_it_started_late():
    """Half a second of a ballcarrier pausing is not a line getting set."""
    d = find_snap(motion_series(make_film([("action", 0.6), ("still", 0.3),
                                           ("action", 0.6)])))
    assert d.time_s is None and "start after the snap" in d.reason


def test_a_clip_with_no_change_in_it_at_all_says_so():
    d = find_snap(motion_series(make_film([("action", 3.0)])))
    assert d.time_s is None and "all play" in d.reason


def test_a_clip_that_ends_before_the_snap_says_that_instead():
    d = find_snap(motion_series(make_film([("action", 2.0), ("still", 2.0)])))
    assert d.time_s is None and "ends with the players still set" in d.reason


def test_footage_with_no_snap_in_it_gets_no_snap():
    d = find_snap(motion_series(make_play(still_s=4, action_s=0, tail_s=0)))
    assert d.time_s is None and "stand-around" in d.reason


def test_a_brief_pause_mid_route_is_not_a_snap():
    """A tenth of a second of stillness is a player planting his foot."""
    frames = make_play(still_s=0.2, action_s=3.0, tail_s=1.0)
    assert find_snap(motion_series(frames)).time_s is None


def test_a_clip_too_short_to_judge_says_so():
    d = find_snap(motion_series(make_play(still_s=0.2, action_s=0.1, tail_s=0)))
    assert d.time_s is None and "too few frames" in d.reason


def test_the_reason_is_always_filled_in():
    """A coach reviewing 150 plays needs to know whether a blank means "tight
    zoom" or "clip starts late" — they call for different fixes."""
    for frames in (make_play(still_s=2, action_s=3),
                   make_play(still_s=0, action_s=3),
                   make_play(still_s=4, action_s=0)):
        assert find_snap(motion_series(frames)).reason


# -- confidence ------------------------------------------------------------


def test_a_tight_shot_cannot_produce_a_confident_snap():
    """With four players visible, "they all moved at once" is not a statement
    about a football play."""
    m = motion_series(make_play(still_s=2, action_s=3, players=4))
    d = find_snap(m)
    assert d.time_s is not None
    assert d.confidence <= snap.LOW_COVERAGE_CAP


def test_a_full_shot_beats_a_half_shot():
    full = find_snap(motion_series(make_play(still_s=2, action_s=3, players=22)))
    half = find_snap(motion_series(make_play(still_s=2, action_s=3, players=8)))
    assert full.confidence > half.confidence


def test_a_longer_set_beats_a_shorter_one():
    long_set = find_snap(motion_series(make_play(still_s=2.5, action_s=3)))
    short_set = find_snap(motion_series(make_play(still_s=0.6, action_s=3)))
    assert long_set.confidence > short_set.confidence


def test_confidence_never_reaches_certainty_or_goes_negative():
    for frames in (make_play(still_s=3, action_s=4), make_play(still_s=0.5, action_s=3),
                   make_play(still_s=2, action_s=3, players=4, jitter=3)):
        d = find_snap(motion_series(frames))
        assert 0.0 <= d.confidence <= 1.0


# -- finding the end -------------------------------------------------------


def test_the_play_ends_when_the_movement_stops():
    m = motion_series(make_play(still_s=2.0, action_s=3.0, tail_s=2.5))
    d = find_play_end(m, snap_s=2.0)
    assert d.time_s == pytest.approx(5.0, abs=0.3) and d.confidence > 0.5


def test_a_play_still_going_at_the_cut_has_no_end():
    """Better an unchanged out-point than one placed inside the run."""
    d = find_play_end(motion_series(make_play(still_s=2, action_s=4, tail_s=0)), 2.0)
    assert d.time_s is None and "still going" in d.reason


def test_a_stumble_does_not_end_the_play_twice():
    """A back stood up at the line and then breaking free is one play."""
    frames = make_film([("still", 2.0), ("action", 1.0), ("still", 0.4),
                        ("action", 1.5), ("still", 2.0)])
    d = find_play_end(motion_series(frames), snap_s=2.0)
    assert d.time_s is None or d.time_s > 4.5


def test_the_end_cannot_come_before_the_play_does():
    m = motion_series(make_play(still_s=2.0, action_s=3.0, tail_s=2.5))
    d = find_play_end(m, snap_s=2.0)
    assert d.time_s >= 2.0 + snap.MIN_PLAY_S


# -- continuous footage ----------------------------------------------------


def test_every_rep_in_a_practice_recording_is_found():
    """Phone-on-a-tripod practice film has no camera cuts to split on, so the
    snaps themselves have to be the split points."""
    frames = make_film([("still", 2.0), ("action", 2.0), ("still", 2.0)] * 3)
    # Six-second reps: far tighter than game film, so the broadcast-tuned
    # spacing floor is relaxed to match what this fixture actually contains.
    snaps = find_snaps(motion_series(frames), min_spacing_s=4.0)
    assert len(snaps) == 3
    for i, d in enumerate(snaps):
        assert d.time_s == pytest.approx(2.0 + i * 6.0, abs=0.3)


def test_a_recording_with_one_rep_yields_one_snap():
    frames = make_play(still_s=2.0, action_s=2.0, tail_s=2.5)
    assert len(find_snaps(motion_series(frames), min_spacing_s=4.0)) == 1


def test_a_recording_with_no_reps_yields_none():
    assert find_snaps(motion_series(make_play(still_s=5, action_s=0, tail_s=0))) == []


def test_the_search_always_moves_forward():
    """A play whose end is unclear must still advance the cursor, or the same
    snap is found forever."""
    frames = make_play(still_s=2.0, action_s=6.0, tail_s=0.0)
    assert len(find_snaps(motion_series(frames), max_snaps=5)) < 5
