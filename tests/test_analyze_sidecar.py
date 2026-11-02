"""Per-play Analyze sidecars. These survive re-cutting and travel with the
library, so the durability and schema-versioning cases matter most."""

import json

import pytest

from cutup import analyze
from cutup.analyze import sidecar


# -- shape -----------------------------------------------------------------


def test_a_blank_sidecar_has_every_section():
    s = sidecar.blank(7, "film/game.mp4")
    for key in ("snap", "play_end", "field", "odk", "formation_hint",
                "practice", "confirmed"):
        assert key in s, f"a later feature would have to defend against {key} missing"
    assert s["schema_version"] == sidecar.SCHEMA_VERSION
    assert s["clip_id"] == "7" and s["source_video"] == "film/game.mp4"


def test_nothing_starts_confirmed():
    """Every value is a suggestion until a coach says otherwise."""
    assert set(sidecar.blank(1)["confirmed"]) == set(sidecar.CONFIRMABLE)
    assert not any(sidecar.blank(1)["confirmed"].values())


def test_an_unanalyzed_field_is_none_not_missing():
    """None means 'looked and found nothing'; absent would be ambiguous."""
    s = sidecar.blank(1)
    assert s["field"]["hash"] is None and "hash" in s["field"]


# -- storage ---------------------------------------------------------------


def test_sidecars_live_in_the_library_not_beside_the_clips(tmp_path):
    """Clips are output a coach deletes and re-cuts; the library is durable."""
    p = sidecar.path_for(tmp_path, 12)
    assert p.parent == tmp_path / "analyze"
    assert p.name == "12.json"


def test_save_then_load_round_trips(tmp_path):
    s = sidecar.blank(3, "film/g.mp4")
    s["field"]["hash"] = "L"
    s["field"]["confidence"] = 0.82
    sidecar.save(tmp_path, 3, s)

    back = sidecar.load(tmp_path, 3)
    assert back["field"]["hash"] == "L" and back["field"]["confidence"] == 0.82
    assert back["analyzed_at"]                     # stamped on save


def test_loading_a_play_never_analyzed_returns_none(tmp_path):
    assert sidecar.load(tmp_path, 99) is None


def test_save_creates_the_folder(tmp_path):
    sidecar.save(tmp_path, 1, sidecar.blank(1))
    assert (tmp_path / "analyze").is_dir()


def test_a_half_written_file_reads_as_absent_not_as_a_crash(tmp_path):
    """A killed job should mean 'analyze this again', not an error a coach
    cannot act on."""
    sidecar.folder_for(tmp_path).mkdir(parents=True)
    sidecar.path_for(tmp_path, 5).write_text('{"schema_version": 1, "sn',
                                             encoding="utf-8")
    assert sidecar.load(tmp_path, 5) is None


def test_the_write_is_atomic_so_a_kill_cannot_truncate(tmp_path):
    sidecar.save(tmp_path, 4, sidecar.blank(4))
    leftovers = list(sidecar.folder_for(tmp_path).glob("*.part"))
    assert not leftovers, "a temp file was left behind"
    assert json.loads(sidecar.path_for(tmp_path, 4).read_text(encoding="utf-8"))


def test_save_stamps_the_play_id_even_if_the_payload_disagrees(tmp_path):
    wrong = sidecar.blank(1)
    wrong["clip_id"] = "999"
    sidecar.save(tmp_path, 1, wrong)
    assert sidecar.load(tmp_path, 1)["clip_id"] == "1"


# -- schema versioning -----------------------------------------------------


def test_an_older_sidecar_gains_sections_added_later(tmp_path):
    """A feature added later must be able to read its own keys off an old file."""
    old = {"schema_version": 0, "clip_id": "8", "field": {"hash": "R"}}
    up = sidecar.migrate(old)
    assert up["schema_version"] == sidecar.SCHEMA_VERSION
    assert up["field"]["hash"] == "R"              # kept
    assert up["field"]["confidence"] is None       # filled
    assert "odk" in up and "confirmed" in up       # whole sections filled


def test_migrating_keeps_values_the_old_file_had():
    old = {"schema_version": 0, "clip_id": "2",
           "snap": {"time_s": 12.5, "confidence": 0.9, "method": "motion"}}
    assert sidecar.migrate(old)["snap"]["time_s"] == 12.5


def test_a_newer_sidecar_is_left_alone():
    """This build has no business rewriting a schema it doesn't understand."""
    future = {"schema_version": 99, "clip_id": "1", "something_new": True}
    assert sidecar.migrate(future) == future


def test_migration_is_safe_to_run_twice():
    once = sidecar.migrate({"schema_version": 0, "clip_id": "1"})
    assert sidecar.migrate(once) == once


# -- confirming ------------------------------------------------------------


def test_confirming_a_field_marks_only_that_field():
    s = sidecar.confirm(sidecar.blank(1), "hash")
    assert s["confirmed"]["hash"] is True
    assert s["confirmed"]["odk"] is False


def test_confirming_an_unknown_field_is_refused():
    with pytest.raises(KeyError, match="confirmable"):
        sidecar.confirm(sidecar.blank(1), "vibes")


# -- resume ----------------------------------------------------------------


def test_analyzed_ids_are_what_a_resumed_job_skips(tmp_path):
    for pid in (3, 1, 2):
        sidecar.save(tmp_path, pid, sidecar.blank(pid))
    assert sidecar.analyzed_play_ids(tmp_path) == [1, 2, 3]


def test_a_library_never_analyzed_lists_nothing(tmp_path):
    assert sidecar.analyzed_play_ids(tmp_path) == []


def test_stray_files_in_the_folder_are_ignored(tmp_path):
    sidecar.save(tmp_path, 1, sidecar.blank(1))
    (sidecar.folder_for(tmp_path) / "notes.json").write_text("{}", encoding="utf-8")
    assert sidecar.analyzed_play_ids(tmp_path) == [1]


# -- optional dependencies -------------------------------------------------


def test_the_base_app_reports_analyze_as_unavailable_not_broken():
    """torch is ~2.5 GB against a 181 MB app, so it is not in the base install.
    Absence must be a legible message, never an import error at start-up."""
    missing = analyze.missing_dependencies()
    if missing:
        assert not analyze.available()
        msg = analyze.unavailable_message()
        assert "pigskin-cutter[analyze]" in msg
        assert "Everything else in the app works" in msg
    else:
        assert analyze.available() and analyze.unavailable_message() == ""


def test_importing_analyze_never_needs_the_heavy_extras():
    """Importing the package must not drag in torch — the base app imports it
    to ask whether Analyze is available at all."""
    import importlib
    import sys
    for mod in ("cutup.analyze", "cutup.analyze.sidecar"):
        sys.modules.pop(mod, None)
    importlib.import_module("cutup.analyze.sidecar")      # must not raise
