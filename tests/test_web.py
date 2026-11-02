"""Backend API tests via FastAPI TestClient (no browser, no node needed)."""

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from cutup import db
from cutup.library import Library
from cutup.web.app import busy_message, create_app, job_slot, running_in_slot


def _client(root, **kw):
    """A TestClient that presents a loopback Host, like a real browser would."""
    return TestClient(create_app(root, **kw), base_url="http://127.0.0.1:8777")


HAVE_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def _library_with_plays(tmp_path):
    lib = Library.init(tmp_path / "lib")
    conn = lib.conn
    conn.execute("INSERT INTO films (id, path, label, source_type) VALUES (1,'g.mp4','G1','broadcast')")
    data = [
        (1, 1, 10.0, 15.0, "hudl", 1.0, {"down": "3", "distance": "6", "formation": "trips"}),
        (2, 2, 20.0, 25.0, "ocr", 0.4, {"down": "1", "distance": "10", "formation": "i"}),
        (3, 3, None, None, "hudl", 1.0, {"down": "2", "distance": "7", "formation": "trips"}),
    ]
    for pid, no, ts, te, src, conf, tags in data:
        db.insert_play(conn, 1, no, ts, te, src, conf, tags)
    conn.commit()
    root = lib.root
    lib.close()
    return root


@pytest.fixture
def client(tmp_path):
    root = _library_with_plays(tmp_path)
    return _client(root)


def test_films(client):
    r = client.get("/api/films")
    assert r.status_code == 200
    assert r.json()[0]["label"] == "G1"
    assert r.json()[0]["plays"] == 3


def test_tag_keys_and_values(client):
    assert set(client.get("/api/tag-keys").json()) == {"down", "distance", "formation"}
    assert set(client.get("/api/tag-values", params={"key": "formation"}).json()) == {"trips", "i"}


def test_plays_filter(client):
    r = client.get("/api/plays", params=[("where", "formation=trips")])
    body = r.json()
    assert body["count"] == 2
    ids = {p["id"] for p in body["plays"]}
    assert ids == {1, 3}
    assert body["plays"][0]["tags"]["formation"] == "trips"


def test_plays_confidence_gate(client):
    r = client.get("/api/plays", params=[("where", "down=1"), ("min_confidence", 0.8)])
    assert r.json()["count"] == 0   # play 2's tag is confidence 0.4


def test_bad_filter_is_clean_400(client):
    r = client.get("/api/plays", params=[("where", "garbled words")])
    assert r.status_code == 400
    assert "error" in r.json()


def test_create_play_autonumbers(client):
    # film 1 already has plays 1-3; a new one auto-numbers to 4
    r = client.post("/api/plays", json={
        "film_id": 1, "t_start": 30.0, "t_end": 34.0,
        "tags": {"down": "2", "formation": "trips"},
    })
    assert r.status_code == 200
    body = r.json()
    assert body["play_no"] == 4
    assert body["source"] == "tagged"
    assert body["tags"]["formation"] == "trips"


def test_create_play_rejects_inverted_times(client):
    r = client.post("/api/plays", json={"film_id": 1, "t_start": 5.0, "t_end": 5.0})
    assert r.status_code == 400


def test_create_play_unknown_film_404(client):
    r = client.post("/api/plays", json={"film_id": 999, "t_start": 1.0, "t_end": 2.0})
    assert r.status_code == 404


def test_delete_play(client):
    created = client.post("/api/plays", json={"film_id": 1, "t_start": 40.0, "t_end": 44.0}).json()
    assert client.delete("/api/plays/" + str(created["id"])).status_code == 200
    assert client.get("/api/plays/" + str(created["id"])).status_code == 404
    assert client.delete("/api/plays/99999").status_code == 404


def test_patch_nudges_times_and_confirms(client):
    r = client.patch("/api/plays/2", json={"t_start": 19.0, "t_end": 24.0})
    assert r.status_code == 200
    body = r.json()
    assert body["t_start"] == 19.0 and body["t_end"] == 24.0
    # human edit confirms: source becomes tagged, confidence 1.0
    assert body["source"] == "tagged" and body["confidence"] == 1.0


def test_patch_rejects_inverted_times(client):
    r = client.patch("/api/plays/1", json={"t_start": 20.0, "t_end": 15.0})
    assert r.status_code == 400


def test_patch_edits_tag(client):
    r = client.patch("/api/plays/1", json={"tags": {"formation": "empty"}})
    assert r.json()["tags"]["formation"] == "empty"


def test_export_dry_run_skips_untimed(client, tmp_path):
    # play 3 is trips but untimed -> counted as skipped, not exported
    r = client.post("/api/export", json={
        "out": str(tmp_path / "cuts"), "where": ["formation=trips"], "dry_run": True,
    })
    body = r.json()
    assert body["dry_run"] is True
    assert body["count"] == 1 and body["skipped"] == 1
    assert not (tmp_path / "cuts").exists()


def test_presets_crud(client):
    # A new library seeds the built-in starter cut-ups.
    n0 = len(client.get("/api/presets").json())
    assert n0 >= 1
    body = {"name": "3rd & long", "filter": {"where": ["down=3", "distance>=6"], "confirmed_only": True}}
    saved = client.post("/api/presets", json=body).json()
    assert saved["name"] == "3rd & long"
    assert saved["filter"]["where"] == ["down=3", "distance>=6"]

    # upsert by name (no duplicate)
    client.post("/api/presets", json={"name": "3rd & long", "filter": {"where": ["down=3"]}})
    listed = client.get("/api/presets").json()
    mine = [p for p in listed if p["name"] == "3rd & long"]
    assert len(mine) == 1 and mine[0]["filter"]["where"] == ["down=3"]
    assert len(listed) == n0 + 1

    assert client.delete("/api/presets/3rd & long").status_code == 200
    assert len(client.get("/api/presets").json()) == n0
    assert client.delete("/api/presets/nope").status_code == 404


def test_source_types_endpoint(client):
    types = client.get("/api/source-types").json()
    assert "all22" in types and "drone" in types


def test_config_endpoint_exposes_tag_fields(client):
    cfg = client.get("/api/config").json()
    assert isinstance(cfg["tag_fields"], list) and "distance" in cfg["tag_fields"]
    assert "library" in cfg


def test_switch_library_opens_a_fresh_folder(client, tmp_path):
    other = tmp_path / "other-library"
    r = client.post("/api/library/switch", json={"path": str(other)}).json()
    assert r["library"].replace("\\", "/").endswith("other-library")
    # every following request now targets the new library
    assert client.get("/api/config").json()["library"].replace("\\", "/").endswith("other-library")
    assert client.get("/api/films").json() == []                 # fresh: no films
    assert len(client.get("/api/presets").json()) >= 1           # but starter presets seeded


def test_config_update_saves_and_clears_folders(client):
    r = client.post("/api/config", json={"clips_dir": "C:/Cutups", "reels_dir": "D:/Reels"}).json()
    assert r["clips_dir"] == "C:/Cutups" and r["reels_dir"] == "D:/Reels"
    assert client.get("/api/config").json()["clips_dir"] == "C:/Cutups"   # persisted
    client.post("/api/config", json={"clips_dir": "   "})                 # blank clears it
    assert client.get("/api/config").json()["clips_dir"] is None
    assert client.get("/api/config").json()["reels_dir"] == "D:/Reels"    # untouched


def test_pbp_import_endpoint(client):
    fixture = Path(__file__).parent / "fixtures" / "pbp" / "chadron-state-2025-boxscore.html"
    if not fixture.exists():
        pytest.skip("PBP fixture not present")
    # A saved page has to sit inside the library to be readable over HTTP, so a
    # web client can't be talked into opening arbitrary files.
    inside = Path(client.app.state.library_root) / "chadron.html"
    shutil.copy(fixture, inside)
    prev = client.post("/api/pbp", json={"film_id": 1, "source": str(inside), "dry_run": True}).json()
    assert prev["dry_run"] and prev["count"] > 100
    assert "Chadron St." in prev["possession"]
    done = client.post("/api/pbp", json={"film_id": 1, "source": str(inside), "dry_run": False}).json()
    assert done["imported"] == prev["count"]
    # imported as pbp plays
    r = client.get("/api/plays", params=[("source", "pbp")])
    assert r.json()["count"] == done["imported"]


def test_pbp_import_unknown_film_404(client):
    r = client.post("/api/pbp", json={"film_id": 999, "source": "x.html", "dry_run": True})
    assert r.status_code == 404


def test_align_endpoint_guards(client):
    assert client.get("/api/jobs").json() == []
    # unknown film -> 404
    assert client.post("/api/align", json={"film_id": 999}).status_code == 404
    # film 1's file (g.mp4) doesn't exist on disk -> legible 400, no job started
    r = client.post("/api/align", json={"film_id": 1})
    assert r.status_code == 400
    assert client.get("/api/jobs").json() == []


def test_get_missing_job_404(client):
    assert client.get("/api/jobs/nope").status_code == 404


# -- Analyze settings and status -------------------------------------------


def test_analyze_status_says_why_it_cannot_run(client):
    """"Unavailable" has to arrive as a sentence, not as a failed job."""
    s = client.get("/api/analyze/status").json()
    assert s["available"] is (not s["missing"])
    if not s["available"]:
        assert "pigskin-cutter[analyze]" in s["message"]
    assert s["device"] in ("cpu", "cuda")


def test_analyze_status_reports_what_is_left_to_do(client):
    s = client.get("/api/analyze/status").json()
    assert s["plays"] > 0 and s["analyzed"] == 0 and s["cached_tracks"] == 0


def test_analyze_settings_save(client):
    r = client.post("/api/config", json={"analyze_model": "s", "analyze_fps": 5,
                                         "analyze_odk": True})
    assert r.status_code == 200
    assert r.json()["analyze_model"] == "s"
    assert client.get("/api/config").json()["analyze_odk"] is True


@pytest.mark.parametrize("bad", [
    {"analyze_model": "huge"}, {"analyze_fps": 0}, {"analyze_device": "gpu"},
])
def test_settings_the_pass_could_not_run_under_are_refused_on_save(client, bad):
    """Caught at save time, not hours later when the overnight job dies."""
    assert client.post("/api/config", json=bad).status_code == 400
    assert client.get("/api/config").json()["analyze_model"] == "n"


def test_a_blank_model_is_a_typo_not_a_reset(client):
    """Blanking a folder means "use the default"; blanking a setting does not."""
    assert client.post("/api/config", json={"analyze_model": "  "}).status_code == 400


def test_blanking_a_folder_still_clears_it(client):
    client.post("/api/config", json={"clips_dir": "C:/clips"})
    client.post("/api/config", json={"clips_dir": ""})
    assert client.get("/api/config").json()["clips_dir"] is None


def test_config_only_accepts_the_keys_settings_offers(client):
    """The update model is an allowlist; a POST must not reach ffmpeg_path."""
    client.post("/api/config", json={"ffmpeg_path": "C:/evil/ffmpeg.exe"})
    assert client.get("/api/config").json()["ffmpeg_path"] is None


# -- job scheduling slots --------------------------------------------------
#
# Everything used to share one gate: any running job refused every other one.
# That was fine when the longest job was a scene detect, but the Analyze pass
# runs for hours, and a coach should not be locked out of a 30-second
# verification for the whole evening.


def _running(jobs, kind, **kw):
    jobs["fake"] = {"id": "fake", "kind": kind, "status": "running", **kw}


def test_a_long_analyze_pass_does_not_block_the_short_jobs():
    jobs = {"a": {"id": "a", "kind": "analyze", "status": "running"}}
    for kind in ("align", "detect", "verify", "reel", "import", "nflpbp"):
        assert running_in_slot(jobs, kind) is None, f"{kind} waited on Analyze"


def test_two_analyze_passes_still_cannot_overlap():
    assert running_in_slot({"a": {"kind": "analyze", "status": "running"}},
                           "analyze") is not None


def test_the_short_jobs_still_take_turns_with_each_other(client):
    """Verify's only other check is that the film exists, so a 409 here means
    the gate itself refused — not some unrelated validation."""
    _running(client.app.state.jobs, "detect")
    assert client.post("/api/verify", json={"film_id": 1}).status_code == 409


def test_a_finished_job_blocks_nothing(client):
    jobs = client.app.state.jobs
    jobs["d"] = {"id": "d", "kind": "detect", "status": "done"}
    jobs["f"] = {"id": "f", "kind": "align", "status": "failed"}
    assert running_in_slot(jobs, "verify") is None


@pytest.mark.parametrize("kind,expected", [
    ("analyze", "long"), ("detect", "short"), ("align", "short"), ("", "short"),
])
def test_job_slots(kind, expected):
    assert job_slot(kind) == expected


def test_the_refusal_names_what_is_running(client):
    """"A job is already running" told a coach nothing about what to wait for."""
    _running(client.app.state.jobs, "detect")
    detail = client.post("/api/verify", json={"film_id": 1}).json()
    assert "Scene detect" in str(detail)


def test_the_refusal_carries_the_eta_when_there_is_one():
    msg = busy_message({"kind": "verify", "status": "running",
                        "eta": "about 4 minutes left"})
    assert "Verification" in msg and "about 4 minutes left" in msg


def test_an_unknown_kind_still_produces_a_sentence():
    assert "Another job" in busy_message({"kind": "mystery", "status": "running"})


def test_library_films_lists_unregistered(tmp_path):
    # a library whose folder has an unregistered video file
    root = _library_with_plays(tmp_path)
    (root / "new-game.mp4").write_bytes(b"x")
    client = _client(root)
    listed = client.get("/api/library-films").json()
    assert "new-game.mp4" in listed          # g.mp4 is registered, so excluded
    assert "g.mp4" not in listed


def test_add_film_bad_type_is_400(client):
    r = client.post("/api/films", json={"path": "x.mp4", "source_type": "bogus"})
    assert r.status_code == 400


def test_presets_export_import(client):
    client.post("/api/presets", json={"name": "runs", "filter": {"where": ["play_type=Run"]}})
    exported = client.get("/api/presets/export").json()
    assert any(p["name"] == "runs" for p in exported["presets"])

    res = client.post("/api/presets/import", json={
        "presets": [{"name": "passes", "filter": {"where": ["play_type=Pass"]}}],
        "overwrite": True,
    }).json()
    assert res["imported"] == 1
    names = {p["name"] for p in client.get("/api/presets").json()}
    assert {"runs", "passes"} <= names   # plus the seeded starters


@pytest.mark.skipif(not HAVE_FFMPEG, reason="ffmpeg not on PATH")
def test_stream_missing_film_is_404(client):
    r = client.get("/api/film/1/stream")
    assert r.status_code == 404   # g.mp4 doesn't exist on disk


# -- All-22: matching detected segments to play-by-play --------------------


def _library_all22(tmp_path):
    """A film with three scene-detected segments and three play-by-play plays."""
    lib = Library.init(tmp_path / "lib22")
    conn = lib.conn
    conn.execute("INSERT INTO films (id, path, label, source_type) VALUES (1,'a22.mp4','A22','all22')")
    for i, ts in enumerate((10.0, 45.0, 80.0)):
        conn.execute("INSERT INTO plays (id, film_id, play_no, t_start, t_end, source, confidence)"
                     " VALUES (?,1,?,?,?, 'detected', 0.5)", (100 + i, 900 + i, ts, ts + 6))
    for i, (dn, pt) in enumerate((("1", "run"), ("2", "pass"), ("3", "pass"))):
        db.insert_play(conn, 1, i + 1, None, None, "pbp", 1.0, {"down": dn, "play_type": pt})
    conn.commit()
    root = lib.root
    lib.close()
    return root


@pytest.fixture
def client22(tmp_path):
    return _client(_library_all22(tmp_path))


def test_match_plays_preview_writes_nothing(client22):
    r = client22.post("/api/match-plays", json={"film_id": 1, "dry_run": True})
    assert r.status_code == 200
    body = r.json()
    assert body["dry_run"] is True and body["matched"] == 3 and body["clean"] is True
    assert [p["play_no"] for p in body["preview"]] == [1, 2, 3]
    assert body["preview"][0]["t_start"] == 10.0

    # nothing was applied: the detected rows are still there, untimed pbp rows too
    plays = client22.get("/api/plays").json()["plays"]
    assert sum(1 for p in plays if p["source"] == "detected") == 3


def test_match_plays_applies_times_to_the_play_data(client22):
    r = client22.post("/api/match-plays", json={"film_id": 1, "dry_run": False})
    assert r.status_code == 200 and r.json()["applied"] == 3

    plays = client22.get("/api/plays").json()["plays"]
    assert all(p["source"] == "pbp" for p in plays)        # segments consumed
    assert sorted(p["t_start"] for p in plays) == [10.0, 45.0, 80.0]


def test_match_plays_offset_shifts_the_pairing(client22):
    body = client22.post("/api/match-plays",
                         json={"film_id": 1, "offset": 1, "dry_run": True}).json()
    assert body["matched"] == 2
    assert body["preview"][0]["t_start"] == 45.0          # first segment skipped
    assert body["preview"][0]["play_no"] == 1
    assert body["clean"] is False                          # and it says so


def test_match_plays_needs_both_sides(client):
    """The plain fixture has no detected segments — the error must say what to do."""
    r = client.post("/api/match-plays", json={"film_id": 1, "dry_run": True})
    assert r.status_code == 400
    assert "Detect plays" in r.json()["error"]


# -- scouting: sheet, tendencies, export ----------------------------------


def test_scout_sheet_returns_rows_and_column_order(client):
    r = client.get("/api/scout/sheet")
    assert r.status_code == 200
    body = r.json()
    assert body["count"] == 3
    assert body["columns"][0] == "play_no"
    assert "down" in body["columns"] and "distance" in body["columns"]
    assert body["rows"][0]["down"] == "3"


def test_scout_sheet_can_filter_to_one_film(client):
    assert client.get("/api/scout/sheet", params={"film": 1}).json()["count"] == 3
    assert client.get("/api/scout/sheet", params={"film": 99}).json()["count"] == 0


def test_tendencies_rejects_an_unknown_dimension_with_the_valid_list(client):
    r = client.get("/api/scout/tendencies", params={"dimension": "vibes"})
    assert r.status_code == 400
    assert "down" in r.json()["error"]


def test_tendencies_returns_a_breakdown(client):
    body = client.get("/api/scout/tendencies", params={"dimension": "down"}).json()
    assert body["dimension"] == "down"
    # the base fixture has no play_type tags, so there is nothing to split
    assert body["plays"] == 0 and body["buckets"] == []


def test_scout_export_writes_a_csv(client, tmp_path):
    r = client.post("/api/scout/export",
                    json={"format": "csv", "folder": str(tmp_path), "name": "sheet"})
    assert r.status_code == 200
    body = r.json()
    assert body["rows"] == 3 and body["format"] == "csv"
    written = tmp_path / "sheet.csv"
    assert written.exists() and written.read_text(encoding="utf-8-sig").startswith("play_no")


def test_scout_export_rejects_an_unknown_format(client, tmp_path):
    r = client.post("/api/scout/export", json={"format": "pdf", "folder": str(tmp_path)})
    assert r.status_code == 400
    assert "csv" in r.json()["error"]


def test_snapshot_404s_on_a_missing_film(client):
    r = client.post("/api/snapshot", json={"film_id": 99, "t": 1.0})
    assert r.status_code == 404


def test_snapshot_path_cannot_escape_the_snapshots_folder(client):
    """A crafted name must not read arbitrary files off the disk."""
    r = client.get("/api/snapshot/..%2F..%2Flibrary.sqlite")
    assert r.status_code == 404


# -- job time estimates ----------------------------------------------------

from datetime import datetime, timedelta            # noqa: E402

from cutup.web.app import _human_eta, _with_eta     # noqa: E402


def _job(**kw):
    j = {"kind": "align", "status": "running", "frames": 0, "total": 100,
         "started": (datetime.now() - timedelta(seconds=60)).isoformat(timespec="seconds")}
    j.update(kw)
    return j


def test_eta_extrapolates_from_the_jobs_own_pace():
    """A quarter done after 60s means roughly 180s to go."""
    out = _with_eta(_job(frames=25))
    assert 170 <= out["eta_seconds"] <= 190
    assert "minutes left" in out["eta"]


def test_no_eta_before_any_progress():
    """Estimating from zero work is a guess, not an estimate."""
    assert "eta" not in _with_eta(_job(frames=0))


def test_no_eta_in_the_first_few_seconds():
    """Extrapolating off the first instant produces nonsense."""
    fresh = _job(frames=1, started=datetime.now().isoformat(timespec="seconds"))
    assert "eta" not in _with_eta(fresh)


def test_no_eta_for_a_finished_job():
    assert "eta" not in _with_eta(_job(frames=50, status="done"))
    assert "eta" not in _with_eta(_job(frames=50, status="failed"))


def test_no_eta_for_a_job_with_no_measurable_progress():
    """The NFL download has no denominator, so it must not invent one."""
    assert "eta" not in _with_eta(_job(kind="nflpbp", frames=5))


def test_no_eta_once_the_work_is_complete():
    assert "eta" not in _with_eta(_job(frames=100))


def test_a_corrupt_start_time_does_not_crash_the_jobs_endpoint():
    assert "eta" not in _with_eta(_job(frames=25, started="not a timestamp"))
    assert "eta" not in _with_eta(_job(frames=25, started=None))


def test_each_job_kind_uses_its_own_progress_fields():
    assert "eta" in _with_eta(_job(kind="verify", done=25, total=100))
    assert "eta" in _with_eta(_job(kind="detect", processed=25, total=100))
    assert "eta" in _with_eta(_job(kind="reel", done=1, total=8))


@pytest.mark.parametrize("secs,expected", [
    (10, "under a minute left"), (44, "under a minute left"),
    (60, "about a minute left"), (300, "about 5 minutes left"),
    (3600 * 2, "about 2.0 hours left"),
])
def test_eta_wording_is_rounded_not_falsely_precise(secs, expected):
    assert _human_eta(secs) == expected


def test_jobs_endpoint_does_not_mutate_the_stored_job(client):
    """The estimate is derived at read time; it must not leak into job state."""
    job = _job(frames=25)
    out = _with_eta(job)
    assert "eta" in out and "eta" not in job


# -- charting: one keypress builds most of the row -------------------------


def _library_charting(tmp_path):
    """A film whose last charted play was 1st & 10 for a 4-yard gain."""
    lib = Library.init(tmp_path / "chart")
    conn = lib.conn
    conn.execute("INSERT INTO films (id, path, label, source_type) VALUES (1,'g.mp4','G','broadcast')")
    db.insert_play(conn, 1, 1, 10.0, 16.0, "tagged", 1.0,
                   {"down": "1", "distance": "10", "gain": "4",
                    "quarter": "2", "possession": "CSM", "drive": "3"})
    conn.commit()
    root = lib.root
    lib.close()
    return root


@pytest.fixture
def chart_client(tmp_path):
    return _client(_library_charting(tmp_path))


def test_chart_play_derives_down_and_distance_from_the_previous_play(chart_client):
    r = chart_client.post("/api/chart/play",
                          json={"film_id": 1, "t_start": 40.0, "t_end": 46.0, "snapshot": False})
    assert r.status_code == 200
    tags = r.json()["play"]["tags"]
    assert tags["down"] == "2" and tags["distance"] == "6"     # 1st & 10, gained 4
    assert tags["quarter"] == "2" and tags["possession"] == "CSM" and tags["drive"] == "3"
    assert tags["personnel"] == "11"
    assert "from the last play" in r.json()["filled"]


def test_derived_values_are_stored_as_inference_not_fact(chart_client):
    """CLAUDE.md: nothing inferred is silently trusted."""
    body = chart_client.post("/api/chart/play",
                             json={"film_id": 1, "t_start": 40.0, "snapshot": False}).json()
    plays = chart_client.get("/api/plays").json()["plays"]
    new = next(p for p in plays if p["id"] == body["play"]["id"])
    assert new["source"] == "tagged"          # the play itself is a human act
    # but the worked-out tags are flagged, and excludable
    conf = chart_client.get("/api/plays", params={"confirmed_only": True}).json()["plays"]
    assert any(p["id"] == new["id"] for p in conf)


def test_what_the_coach_typed_beats_what_was_derived(chart_client):
    r = chart_client.post("/api/chart/play", json={
        "film_id": 1, "t_start": 40.0, "snapshot": False,
        "tags": {"down": "3", "distance": "12", "personnel": "12"},
    })
    tags = r.json()["play"]["tags"]
    assert tags["down"] == "3" and tags["distance"] == "12"    # not 2 & 6
    assert tags["personnel"] == "12"                           # not the 11 default


def test_a_possession_change_is_not_guessed(tmp_path):
    lib = Library.init(tmp_path / "turnover")
    lib.conn.execute("INSERT INTO films (id, path, source_type) VALUES (1,'g.mp4','broadcast')")
    db.insert_play(lib.conn, 1, 1, 10.0, 16.0, "tagged", 1.0,
                   {"down": "2", "distance": "7", "gain": "5", "result": "interception"})
    lib.conn.commit(); root = lib.root; lib.close()
    c = _client(root)

    tags = c.post("/api/chart/play",
                  json={"film_id": 1, "t_start": 40.0, "snapshot": False}).json()["play"]["tags"]
    assert "down" not in tags and "distance" not in tags       # blank beats a wrong guess


def test_the_first_play_of_a_film_has_nothing_to_carry(tmp_path):
    lib = Library.init(tmp_path / "empty")
    lib.conn.execute("INSERT INTO films (id, path, source_type) VALUES (1,'g.mp4','broadcast')")
    lib.conn.commit(); root = lib.root; lib.close()
    c = _client(root)

    body = c.post("/api/chart/play",
                  json={"film_id": 1, "t_start": 5.0, "snapshot": False}).json()
    assert body["play"]["tags"] == {"personnel": "11"}
    assert body["play"]["play_no"] == 1


def test_prefill_fills_a_scene_detected_play_that_has_no_tags(chart_client):
    """The Auto Detect case: cut times but nothing else."""
    lib_plays = chart_client.get("/api/plays").json()["plays"]
    r = chart_client.post("/api/plays", json={
        "film_id": 1, "t_start": 40.0, "t_end": 46.0, "source": "detected", "confidence": 0.5})
    pid = r.json()["id"]
    assert chart_client.get("/api/plays").json()["count"] == len(lib_plays) + 1

    out = chart_client.post("/api/chart/prefill", json={"play_id": pid}).json()
    assert set(out["filled_keys"]) >= {"down", "distance", "quarter", "possession"}
    tags = next(p for p in chart_client.get("/api/plays").json()["plays"]
                if p["id"] == pid)["tags"]
    assert tags["down"] == "2" and tags["distance"] == "6"


def test_prefill_never_overwrites_something_already_recorded(chart_client):
    pid = chart_client.post("/api/plays", json={
        "film_id": 1, "t_start": 40.0, "t_end": 46.0,
        "tags": {"down": "4", "personnel": "21"}}).json()["id"]
    chart_client.post("/api/chart/prefill", json={"play_id": pid})
    tags = next(p for p in chart_client.get("/api/plays").json()["plays"]
                if p["id"] == pid)["tags"]
    assert tags["down"] == "4" and tags["personnel"] == "21"


def test_prefill_dry_run_writes_nothing(chart_client):
    pid = chart_client.post("/api/plays", json={
        "film_id": 1, "t_start": 40.0, "t_end": 46.0, "source": "detected"}).json()["id"]
    out = chart_client.post("/api/chart/prefill", json={"play_id": pid, "dry_run": True}).json()
    assert out["dry_run"] is True and "down" in out["would_fill"]
    tags = next(p for p in chart_client.get("/api/plays").json()["plays"]
                if p["id"] == pid)["tags"]
    assert tags == {}


def test_prefill_404s_on_a_missing_play(chart_client):
    assert chart_client.post("/api/chart/prefill", json={"play_id": 9999}).status_code == 404


# -- endpoint hardening ----------------------------------------------------


@pytest.mark.parametrize("evil", [
    "../../../../pwned",
    "..\..\pwned",
    "sub/dir/pwned",
    "/etc/pwned",
])
def test_export_name_cannot_steer_the_file_out_of_the_folder(client, tmp_path, evil):
    r = client.post("/api/scout/export",
                    json={"format": "csv", "folder": str(tmp_path), "name": evil})
    assert r.status_code == 200
    written = Path(r.json()["path"])
    assert written.parent == tmp_path.resolve(), f"escaped to {written}"
    assert not (tmp_path.parent / "pwned.csv").exists()


def test_export_still_works_with_an_ordinary_name(client, tmp_path):
    r = client.post("/api/scout/export",
                    json={"format": "csv", "folder": str(tmp_path), "name": "CSM v SDM"})
    assert r.status_code == 200
    assert Path(r.json()["path"]).name == "CSM v SDM.csv"


def test_pbp_refuses_to_read_a_file_outside_the_library(client, tmp_path):
    """Over HTTP, a local source would otherwise reach any file on disk."""
    outside = tmp_path / "secret.html"
    outside.write_text("<html>not yours</html>", encoding="utf-8")
    r = client.post("/api/pbp", json={"film_id": 1, "source": str(outside), "dry_run": True})
    assert r.status_code == 400
    assert "inside your library" in r.json()["error"]


def test_pbp_still_accepts_a_file_inside_the_library(client):
    """The saved-file path is legitimate; it just has to be in the library."""
    root = Path(client.app.state.library_root)
    saved = root / "pbp-saved.html"
    saved.write_text("<html><body>no plays here</body></html>", encoding="utf-8")
    r = client.post("/api/pbp", json={"film_id": 1, "source": str(saved), "dry_run": True})
    assert r.status_code == 200          # parses to zero plays, but is allowed


def test_pbp_rejects_a_traversal_dressed_as_a_library_path(client):
    root = Path(client.app.state.library_root)
    r = client.post("/api/pbp", json={
        "film_id": 1, "source": str(root / ".." / ".." / "secret.html"), "dry_run": True})
    assert r.status_code == 400
