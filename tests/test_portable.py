"""Portable mode: the app, the film and the index travel together on a stick."""

import sys

from cutup import paths


def test_no_marker_means_not_portable(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    assert paths.portable_root() is None


def test_marker_file_turns_portable_mode_on(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    (tmp_path / "portable.txt").write_text("", encoding="utf-8")
    assert paths.portable_root() == tmp_path / "data"


def test_a_data_folder_alone_is_not_enough_from_source(tmp_path, monkeypatch):
    """A stray ./data in a dev checkout must not hijack the library."""
    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    (tmp_path / "data").mkdir()
    assert paths.portable_root() is None


def test_a_data_folder_beside_a_packaged_exe_is_portable(tmp_path, monkeypatch):
    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    (tmp_path / "data").mkdir()
    try:
        assert paths.portable_root() == tmp_path / "data"
    finally:
        monkeypatch.delattr(sys, "frozen", raising=False)


def test_writable_check_makes_the_folder(tmp_path):
    target = tmp_path / "made" / "here"
    assert paths.is_writable(target)
    assert target.is_dir()


def test_writable_check_is_false_when_the_path_cannot_be_made(tmp_path):
    """A file where the folder should go — the stick is unusable, say so."""
    blocker = tmp_path / "blocked"
    blocker.write_text("not a folder", encoding="utf-8")
    assert paths.is_writable(blocker / "library") is False


def test_encoder_cache_stays_off_the_stick(tmp_path, monkeypatch):
    """Probe results are per-host: a stick moved to another machine must re-probe."""
    monkeypatch.setattr(paths, "app_dir", lambda: tmp_path)
    (tmp_path / "portable.txt").write_text("", encoding="utf-8")
    portable = paths.portable_root()
    cache = paths.cache_dir()
    assert portable is not None
    assert portable not in cache.parents and cache != portable
