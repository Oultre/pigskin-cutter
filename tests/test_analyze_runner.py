"""The Analyze pass end to end, and the accuracy script that scores it.

Detection is stubbed with a tracker that returns synthetic tracks, so the whole
pipeline — resume, dry run, proposals, applying, scoring — is exercised without
a graphics card. What's being tested is the plumbing around the model, which is
where a silent boundary edit or a lost overnight run would come from.
"""

import csv

import pytest

from cutup.analyze import accuracy as acc_mod
from cutup.analyze import runner as runner_mod
from cutup.analyze import sidecar as sidecar_mod
from cutup.analyze import tracking as tracking_mod
from cutup.analyze.runner import Proposal, analyze_library, apply_proposal
from cutup.analyze.tracking import TrackConfig
from cutup.errors import CutupError
from cutup.library import Library

from test_analyze_snap import make_play


class FakeTracker:
    """Returns a scripted play instead of running YOLO.

    ``snap_at`` is where the burst happens *within the clip*; the runner is
    responsible for the fact that clip time and film time are the same clock
    here, which is exactly the kind of off-by-a-window bug worth pinning down.
    """

    def __init__(self, snap_at=2.0, action=3.0, tail=2.0, players=22, fail_on=()):
        self.config = None
        self.snap_at, self.action, self.tail = snap_at, action, tail
        self.players = players
        self.fail_on = set(fail_on)
        self.calls = []

    def run_cached(self, root, play_id, video, start_s, end_s):
        self.calls.append(play_id)
        if play_id in self.fail_on:
            raise CutupError(f"play {play_id}: film unreadable")
        frames = make_play(still_s=self.snap_at, action_s=self.action,
                           tail_s=self.tail, players=self.players)
        for f in frames:                      # clip time -> film time
            f["t"] = round(f["t"] + start_s, 3)
        return frames, False


@pytest.fixture
def lib(tmp_path):
    lib = Library.init(tmp_path / "lib")
    video = lib.root / "g.mp4"
    video.write_bytes(b"x")
    lib.conn.execute("INSERT INTO films (id, path, label, source_type) "
                     "VALUES (1,'g.mp4','G1','broadcast')")
    for i in range(1, 6):
        lib.conn.execute(
            "INSERT INTO plays (id, film_id, play_no, t_start, t_end, source, confidence) "
            "VALUES (?,1,?,?,?,'detected',0.8)", (i, i, 100.0 * i, 100.0 * i + 7.0))
    # a charted play with no cut times — normal in this library, not an error
    lib.conn.execute("INSERT INTO plays (id, film_id, play_no, source, confidence) "
                     "VALUES (99,1,99,'hudl',1.0)")
    lib.conn.commit()
    yield lib
    lib.close()


def _with(lib, tracker, **kw):
    """analyze_library with detection stubbed out.

    Also reports the extras as installed, because that is what the stub stands
    in for — otherwise the pass is correctly refused before it starts, and
    these tests would be testing the refusal instead of the pipeline.
    """
    import cutup.analyze.runner as r
    real_tracker, real_missing = r.Tracker, r.missing_dependencies
    r.Tracker = lambda config: tracker
    r.missing_dependencies = lambda: []
    try:
        return analyze_library(lib, **kw)
    finally:
        r.Tracker, r.missing_dependencies = real_tracker, real_missing


# -- what gets analyzed ----------------------------------------------------


def test_only_timed_plays_are_analyzed(lib):
    """A charted play with no cut points is a normal thing in this library
    (PLAN §4) — left out, not reported as a failure. There is no window to
    sample."""
    assert [p["id"] for p in runner_mod.plays_to_analyze(lib)] == [1, 2, 3, 4, 5]


def test_an_interrupted_pass_resumes_where_it_stopped(lib):
    """An overnight job killed at play 3 of 150 must not start over."""
    _with(lib, FakeTracker(), limit=2)
    assert [p["id"] for p in runner_mod.plays_to_analyze(lib)] == [3, 4, 5]


def test_redo_runs_them_all_again(lib):
    _with(lib, FakeTracker(), limit=2)
    assert len(runner_mod.plays_to_analyze(lib, redo=True)) == 5


def test_one_bad_film_does_not_end_the_pass(lib):
    r = _with(lib, FakeTracker(fail_on=[3]))
    assert len(r.proposals) == 4 and len(r.skipped) == 1
    assert r.skipped[0][0] == 3


def test_a_pass_that_cannot_finish_is_refused_once_not_per_play(lib):
    """159 plays with no extras installed used to mean 159 identical skip
    lines, burying the one sentence that matters."""
    if not runner_mod.missing_dependencies():
        pytest.skip("analyze extras are installed here")
    plays = runner_mod.plays_to_analyze(lib)
    with pytest.raises(CutupError, match=r"5 of 5 plays.*pigskin-cutter\[analyze\]"):
        runner_mod.check_can_run(lib, plays, TrackConfig())


def test_rescoring_cached_tracks_needs_nothing_installed(lib):
    """The tuning loop: change a threshold, re-score a whole game. Making that
    need a 2.5 GB dependency would be absurd."""
    cfg = TrackConfig()
    for p in runner_mod.plays_to_analyze(lib):
        tracking_mod.save_tracks(lib.root, p["id"], cfg, [])
    runner_mod.check_can_run(lib, runner_mod.plays_to_analyze(lib), cfg)


def test_nothing_to_do_is_never_refused(lib):
    runner_mod.check_can_run(lib, [], TrackConfig())


# -- proposals -------------------------------------------------------------


def test_the_snap_is_reported_in_film_time_not_clip_time(lib):
    """Play 1 runs 100.0-107.0 with the burst 2s in, so the snap is at 102."""
    r = _with(lib, FakeTracker(snap_at=2.0), limit=1)
    assert r.proposals[0].snap_s == pytest.approx(102.0, abs=0.2)


def test_the_new_in_point_keeps_the_pre_snap_read(lib):
    """Three seconds of pre-roll is what makes a clip coachable."""
    r = _with(lib, FakeTracker(snap_at=2.0), limit=1)
    p = r.proposals[0]
    assert p.new_start == pytest.approx(p.snap_s - lib.config.pre_roll, abs=0.01)


def test_a_boundary_move_too_small_to_matter_is_not_a_change(lib):
    p = Proposal(play_id=1, film_id=1, play_no=1, old_start=10.0, old_end=20.0,
                 new_start=10.1, new_end=20.1, snap_confidence=0.9)
    assert not p.changes


def test_a_real_boundary_move_is_a_change(lib):
    p = Proposal(play_id=1, film_id=1, play_no=1, old_start=10.0, old_end=20.0,
                 new_start=12.5, new_end=20.1, snap_confidence=0.9)
    assert p.changes and p.start_shift == 2.5


def test_low_confidence_changes_go_to_the_review_queue(lib):
    low = Proposal(play_id=1, film_id=1, play_no=1, old_start=10.0, old_end=20.0,
                   new_start=13.0, snap_confidence=0.3)
    high = Proposal(play_id=2, film_id=1, play_no=2, old_start=10.0, old_end=20.0,
                    new_start=13.0, snap_confidence=0.9)
    r = runner_mod.Report(proposals=[high, low])
    assert [p.play_id for p in r.review] == [1]
    assert [p.play_id for p in r.confident] == [2]


def test_the_review_queue_puts_the_shakiest_first(lib):
    ps = [Proposal(play_id=i, film_id=1, play_no=i, old_start=10.0, old_end=20.0,
                   new_start=13.0, snap_confidence=c)
          for i, c in ((1, 0.5), (2, 0.2), (3, 0.4))]
    assert [p.play_id for p in runner_mod.Report(proposals=ps).review] == [2, 3, 1]


# -- writing ---------------------------------------------------------------


def test_a_pass_writes_a_sidecar_per_play(lib):
    _with(lib, FakeTracker())
    assert sidecar_mod.analyzed_play_ids(lib.root) == [1, 2, 3, 4, 5]
    assert sidecar_mod.load(lib.root, 1)["snap"]["time_s"] is not None


def test_a_dry_run_writes_nothing_at_all(lib):
    r = _with(lib, FakeTracker(), dry_run=True)
    assert len(r.proposals) == 5                  # it still did the work
    assert sidecar_mod.analyzed_play_ids(lib.root) == []
    assert not (lib.root / "analyze").exists()


def test_a_pass_never_moves_a_cut_point_on_its_own(lib):
    """The whole point of proposals. Only a coach moves a boundary."""
    before = lib.conn.execute("SELECT t_start FROM plays WHERE id = 1").fetchone()[0]
    _with(lib, FakeTracker())
    after = lib.conn.execute("SELECT t_start FROM plays WHERE id = 1").fetchone()[0]
    assert after == before


def test_the_sidecar_points_at_its_tracks(lib):
    _with(lib, FakeTracker(), limit=1)
    assert sidecar_mod.load(lib.root, 1)["tracks_file"] == "analyze/tracks/1.json.gz"


# -- confirming ------------------------------------------------------------


def test_confirming_moves_the_cut_points(lib):
    r = _with(lib, FakeTracker(), limit=1)
    p = r.proposals[0]
    apply_proposal(lib, p)
    row = lib.conn.execute("SELECT t_start, t_end FROM plays WHERE id = 1").fetchone()
    assert row["t_start"] == p.new_start and row["t_end"] == p.new_end


def test_confirming_marks_the_sidecar_so_a_rerun_knows(lib):
    r = _with(lib, FakeTracker(), limit=1)
    apply_proposal(lib, r.proposals[0])
    assert sidecar_mod.load(lib.root, 1)["confirmed"]["boundaries"] is True


def test_confirming_one_end_leaves_the_other_alone(lib):
    r = _with(lib, FakeTracker(), limit=1)
    p = r.proposals[0]
    before_end = p.old_end
    apply_proposal(lib, p, end=False)
    row = lib.conn.execute("SELECT t_start, t_end FROM plays WHERE id = 1").fetchone()
    assert row["t_start"] == p.new_start and row["t_end"] == before_end


def test_a_hand_tagged_play_keeps_its_provenance(lib):
    """A coach confirmed these times either way; overwriting 'tagged' would
    lose the fact that a person put the play there in the first place."""
    lib.conn.execute("UPDATE plays SET source = 'tagged' WHERE id = 1")
    r = _with(lib, FakeTracker(), limit=1)
    apply_proposal(lib, r.proposals[0])
    assert lib.conn.execute("SELECT source FROM plays WHERE id = 1").fetchone()[0] == "tagged"


def test_an_auto_detected_play_becomes_analyzed(lib):
    r = _with(lib, FakeTracker(), limit=1)
    apply_proposal(lib, r.proposals[0])
    assert lib.conn.execute("SELECT source FROM plays WHERE id = 1").fetchone()[0] == "analyzed"


# -- the report ------------------------------------------------------------


def test_the_dry_run_report_lists_the_changes_per_play(lib):
    """The handoff's "done when" for this feature."""
    out = runner_mod.format_report(_with(lib, FakeTracker(), dry_run=True))
    assert "Would analyze 5 plays" in out
    assert "conf" in out and "->" in out
    assert "nothing was written" in out


def test_the_report_groups_the_plays_it_could_not_read(lib):
    """Fifty plays that all failed for one reason should read as one line."""
    out = runner_mod.format_report(_with(lib, FakeTracker(snap_at=0.0), dry_run=True))
    assert "kept their own cut points" in out


def test_the_report_after_a_real_run_does_not_claim_a_dry_run(lib):
    assert "nothing was written" not in runner_mod.format_report(_with(lib, FakeTracker()))


# -- accuracy --------------------------------------------------------------


def _labels(path, rows):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["play_id", "snap_s"])
        w.writerows(rows)
    return path


def test_labels_read_back(tmp_path):
    p = _labels(tmp_path / "l.csv", [(1, 12.4), (2, 7.95)])
    assert acc_mod.read_labels(p) == {1: 12.4, 2: 7.95}


def test_a_missing_label_file_says_so(tmp_path):
    with pytest.raises(CutupError, match="No label file"):
        acc_mod.read_labels(tmp_path / "nope.csv")


def test_a_label_file_with_the_wrong_columns_says_which(tmp_path):
    p = tmp_path / "l.csv"
    p.write_text("play,time\n1,2\n", encoding="utf-8")
    with pytest.raises(CutupError, match="play_id.*snap_s"):
        acc_mod.read_labels(p)


def test_a_bad_number_names_the_line(tmp_path):
    p = tmp_path / "l.csv"
    p.write_text("play_id,snap_s\n1,2.0\n2,about four\n", encoding="utf-8")
    with pytest.raises(CutupError, match="line 3"):
        acc_mod.read_labels(p)


def test_plays_not_marked_yet_are_skipped_not_scored(tmp_path):
    p = tmp_path / "l.csv"
    p.write_text("play_id,snap_s\n1,2.0\n2,\n", encoding="utf-8")
    assert acc_mod.read_labels(p) == {1: 2.0}


def test_extra_columns_are_tolerated(tmp_path):
    """Later features score against the same file, so a coach marks a game once."""
    p = tmp_path / "l.csv"
    p.write_text("play_id,snap_s,hash,odk\n1,2.0,L,O\n", encoding="utf-8")
    assert acc_mod.read_labels(p) == {1: 2.0}


def test_scoring_measures_against_the_hand_marks(lib, tmp_path):
    _with(lib, FakeTracker(snap_at=2.0))
    truth = {i: 100.0 * i + 2.0 for i in range(1, 6)}
    acc = acc_mod.score_snaps(lib.root, truth)
    assert acc.summary()["labeled"] == 5
    assert acc.within(acc_mod.TARGET_S) == 5
    assert abs(acc.median_error_s) < 0.2


def test_a_refusal_is_not_counted_as_a_wrong_answer(lib):
    """A refusal leaves the coach's cut point alone; a confident miss moves it
    somewhere wrong. Averaging them together hides the difference that matters."""
    _with(lib, FakeTracker(snap_at=0.0))          # every clip starts mid-play
    acc = acc_mod.score_snaps(lib.root, {i: 100.0 * i + 2.0 for i in range(1, 6)})
    assert len(acc.declined) == 5 and acc.found == []
    assert acc.summary()["within_target"] == 0


def test_plays_never_analyzed_are_reported_separately(lib):
    _with(lib, FakeTracker(), limit=2)
    acc = acc_mod.score_snaps(lib.root, {i: 100.0 * i + 2.0 for i in range(1, 6)})
    assert acc.summary()["missing_sidecar"] == 3


def test_a_systematic_offset_shows_up_as_bias(lib):
    """Scatter is the model; a constant offset is a bug."""
    _with(lib, FakeTracker(snap_at=2.0))
    acc = acc_mod.score_snaps(lib.root, {i: 100.0 * i + 1.0 for i in range(1, 6)})
    assert acc.bias_s > 0.8                       # found a second late, every time
    assert "bug" in acc_mod.format_accuracy(acc)


def test_the_accuracy_report_leads_with_the_target(lib):
    _with(lib, FakeTracker(snap_at=2.0))
    out = acc_mod.format_accuracy(
        acc_mod.score_snaps(lib.root, {i: 100.0 * i + 2.0 for i in range(1, 6)}))
    assert "the target" in out and "within 0.5s" in out
    assert "declined to guess" in out
