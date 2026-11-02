"""Detection and tracking. YOLO itself needs a GPU box, so what's tested here
is everything around it: the cache that decides whether detection runs at all,
the record shapes every later feature reads, and the guard that keeps the base
app working with none of the extras installed."""

import gzip
import json

import pytest

from cutup.analyze import tracking
from cutup.analyze.tracking import TrackConfig, TrackingError


def _frames(n=3, per_frame=2):
    return [tracking.frame_record(i * 0.1,
                                  [tracking.box_record(j, [0, 0, 10, 20], 0.9)
                                   for j in range(per_frame)])
            for i in range(n)]


# -- settings --------------------------------------------------------------


def test_the_default_is_the_small_model():
    """8 GB of VRAM and a whole game to get through overnight."""
    assert TrackConfig().model == "n"
    assert TrackConfig().weights == "yolov8n.pt"


def test_an_unknown_model_size_is_refused_with_the_choices():
    with pytest.raises(TrackingError, match="yolov8|Pick one of"):
        TrackConfig(model="xl")


def test_settings_that_change_the_boxes_change_the_fingerprint():
    base = TrackConfig()
    for changed in (TrackConfig(model="s"), TrackConfig(fps=5),
                    TrackConfig(conf=0.5), TrackConfig(imgsz=640)):
        assert changed.fingerprint() != base.fingerprint()


def test_the_device_is_not_part_of_the_fingerprint():
    """CPU and GPU give the same boxes, only slower. Re-running a whole game
    because a coach moved machines would be waste, not caution."""
    assert TrackConfig(device="cpu").fingerprint() == \
        TrackConfig(device="cuda").fingerprint()


def test_the_settings_come_off_the_library_config():
    from cutup.config import Config
    cfg = TrackConfig.from_library_config(Config(analyze_model="s", analyze_fps=5,
                                                 analyze_device="cpu"))
    assert (cfg.model, cfg.fps, cfg.device) == ("s", 5.0, "cpu")


def test_the_stock_config_gives_the_stock_tracker():
    from cutup.config import Config
    assert TrackConfig.from_library_config(Config()) == TrackConfig()


@pytest.mark.parametrize("bad,match", [
    ({"analyze_model": "huge"}, "analyze_model"),
    ({"analyze_fps": 0}, "above zero"),
    ({"analyze_device": "gpu"}, "analyze_device"),
])
def test_a_typo_in_the_config_file_is_caught_before_the_pass_starts(bad, match):
    """config.json is documented as hand-editable, so a typo reaches here.
    Better a named refusal than an overnight pass that dies on play one."""
    from cutup.config import Config
    with pytest.raises(TrackingError, match=match):
        TrackConfig.from_library_config(Config(**bad))


def test_analyze_settings_survive_a_save_and_reload(tmp_path):
    from cutup.config import Config
    Config(analyze_model="s", analyze_fps=5.0, analyze_odk=True).save(tmp_path)
    back = Config.load(tmp_path)
    assert back.analyze_model == "s" and back.analyze_fps == 5.0
    assert back.analyze_odk is True


def test_only_the_measured_feature_is_on_by_default():
    """Nobody should inherit an unvalidated suggestion by upgrading."""
    from cutup.config import Config
    c = Config()
    assert c.analyze_snap is True
    assert not any([c.analyze_field, c.analyze_odk, c.analyze_formation,
                    c.analyze_practice])


def test_the_device_is_probed_not_assumed():
    """Without torch installed there is no CUDA to fall back from."""
    assert tracking.resolve_device("auto") in ("cpu", "cuda")
    assert tracking.resolve_device("cpu") == "cpu"


# -- the cache -------------------------------------------------------------


def test_tracks_round_trip(tmp_path):
    cfg = TrackConfig()
    tracking.save_tracks(tmp_path, 4, cfg, _frames())
    back = tracking.load_tracks(tmp_path, 4, cfg)
    assert len(back["frames"]) == 3
    assert back["frames"][0]["boxes"][0]["xyxy"] == [0, 0, 10, 20]


def test_tracks_live_under_the_library_beside_the_sidecars(tmp_path):
    p = tracking.tracks_path(tmp_path, 4)
    assert p.parent == tmp_path / "analyze" / "tracks"
    assert p.name == "4.json.gz"


def test_tracks_are_compressed(tmp_path):
    """A season of six-second plays at 22 players a frame adds up on a laptop."""
    tracking.save_tracks(tmp_path, 1, TrackConfig(), _frames(60, 22))
    raw = tracking.tracks_path(tmp_path, 1).read_bytes()
    assert raw[:2] == b"\x1f\x8b"
    with gzip.open(tracking.tracks_path(tmp_path, 1), "rt") as fh:
        assert len(json.load(fh)["frames"]) == 60


def test_a_play_never_tracked_is_a_miss(tmp_path):
    assert tracking.load_tracks(tmp_path, 99, TrackConfig()) is None


def test_tracks_from_different_settings_are_refused(tmp_path):
    """A stale cache is worse than none: every later feature would read boxes
    from a model the coach has since changed and never be told."""
    tracking.save_tracks(tmp_path, 2, TrackConfig(model="n"), _frames())
    assert tracking.load_tracks(tmp_path, 2, TrackConfig(model="s")) is None
    assert tracking.load_tracks(tmp_path, 2, TrackConfig(fps=5)) is None


def test_tracks_are_readable_without_asking_about_settings(tmp_path):
    """Inspecting what's on disk shouldn't require guessing what made it."""
    tracking.save_tracks(tmp_path, 2, TrackConfig(model="s"), _frames())
    assert tracking.load_tracks(tmp_path, 2)["config"]["model"] == "s"


def test_a_half_written_cache_reads_as_a_miss(tmp_path):
    tracking.tracks_folder(tmp_path).mkdir(parents=True)
    tracking.tracks_path(tmp_path, 3).write_bytes(b"\x1f\x8b truncated")
    assert tracking.load_tracks(tmp_path, 3, TrackConfig()) is None


def test_the_write_is_atomic(tmp_path):
    tracking.save_tracks(tmp_path, 5, TrackConfig(), _frames())
    assert not list(tracking.tracks_folder(tmp_path).glob("*.part"))


def test_a_cache_from_a_future_schema_is_not_read(tmp_path):
    path = tracking.tracks_path(tmp_path, 6)
    path.parent.mkdir(parents=True)
    with gzip.open(path, "wt", encoding="utf-8") as fh:
        json.dump({"schema_version": 99, "frames": []}, fh)
    assert tracking.load_tracks(tmp_path, 6, TrackConfig()) is None


def test_cached_ids_are_what_a_resumed_pass_skips(tmp_path):
    for pid in (3, 1):
        tracking.save_tracks(tmp_path, pid, TrackConfig(), _frames())
    assert tracking.cached_play_ids(tmp_path) == [1, 3]


def test_a_library_never_tracked_lists_nothing(tmp_path):
    assert tracking.cached_play_ids(tmp_path) == []


# -- record shapes ---------------------------------------------------------


def test_a_box_keeps_its_track_id():
    assert tracking.box_record(7, [1.0, 2.0, 3.0, 4.0], 0.8)["id"] == 7


def test_an_untracked_box_is_kept_with_no_id():
    """ByteTrack holds low-confidence detections back for a few frames. Features
    that count bodies can still use them; features that need identity skip them."""
    b = tracking.box_record(None, [1, 2, 3, 4], 0.3)
    assert b["id"] is None and b["conf"] == 0.3


def test_coordinates_are_rounded_so_the_cache_stays_small():
    b = tracking.box_record(1, [1.23456, 2.0, 3.0, 4.0], 0.98765)
    assert b["xyxy"][0] == 1.2 and b["conf"] == 0.988


def test_counting_tracked_people_ignores_the_unidentified():
    data = {"frames": [{"t": 0, "boxes": [
        tracking.box_record(1, [0, 0, 1, 1], 0.9),
        tracking.box_record(1, [0, 0, 1, 1], 0.9),      # same person, later frame
        tracking.box_record(None, [0, 0, 1, 1], 0.3),
    ]}]}
    assert tracking.count_tracked(data) == 1


def test_counting_an_empty_play_is_zero_not_an_error():
    assert tracking.count_tracked({"frames": []}) == 0


# -- the optional extras ---------------------------------------------------


def test_running_without_the_extras_explains_itself(tmp_path):
    """The failure a coach on the base install actually hits."""
    if not tracking.missing_dependencies():
        pytest.skip("analyze extras are installed here")
    with pytest.raises(TrackingError, match=r"pigskin-cutter\[analyze\]"):
        tracking.Tracker().ensure_loaded()


def test_importing_the_module_does_not_need_torch():
    """The base app imports this to show Analyze's status. It must not pay
    2.5 GB for the privilege."""
    import importlib
    import sys
    sys.modules.pop("cutup.analyze.tracking", None)
    importlib.import_module("cutup.analyze.tracking")
