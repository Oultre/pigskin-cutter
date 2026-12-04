"""Reading and writing .xchange (SportsMXF) files.

The shape being asserted here was taken from six real files off the author's
disk, not from a spec — there is no public one. Where a test encodes a fact
about the format rather than about this code, it says where the fact came
from, because the next person has no spec to check it against either.
"""

import xml.etree.ElementTree as ET

import pytest

from cutup import xchange as xc
from cutup.errors import CutupError

FPS = 59.94          # the real rate on every file inspected; not 60


def play(n, start, end, camera=xc.VIEW_SIDELINE):
    return xc.Play(play_no=n, views=[xc.View(start, end, camera)])


def media(fps=FPS):
    return xc.Media(filename="game.mp4", fps=fps, frame_count=177000,
                    width=1280, height=720)


def sample(n=3):
    return [play(i, i * 30.0, i * 30.0 + 20.0) for i in range(1, n + 1)]


# -- the frame rate --------------------------------------------------------


def test_cut_points_are_frames_at_the_films_real_rate():
    """MarkIn is a frame number, and the files state 59.94. Rounding that to
    60 drifts about three seconds across a 49-minute game — far enough to put
    a cut inside the wrong play."""
    assert xc.seconds_to_frames(2953.0, 59.94) == 177003
    assert xc.seconds_to_frames(2953.0, 60.0) == 177180
    assert abs(xc.frames_to_seconds(177003, 59.94) - 2953.0) < 0.01


def test_writing_without_a_frame_rate_refuses():
    """Guessing 60 here would silently misplace every cut in the file."""
    with pytest.raises(CutupError):
        xc.build(sample(), xc.Media(filename="g.mp4", fps=0))


def test_the_frame_rate_is_written_so_a_reader_can_decode_the_frames():
    root = xc.build(sample(), media()).getroot()
    fps = root.findtext("Games/Game/PrivateMetadata/Thunder/MediaInfo/Media/FramesPerSecond")
    assert float(fps) == pytest.approx(FPS)


# -- structure -------------------------------------------------------------


def test_the_root_element_is_what_readers_look_for():
    assert xc.build(sample(), media()).getroot().tag == "SportsMXFData"


def test_element_order_matches_real_files():
    """XML is order-free in principle and not in practice: a reader written
    against a fixed layout will not find an element that moved."""
    root = xc.build(sample(), media()).getroot()
    assert [c.tag for c in root] == [
        "SportsMetadataSchema", "MetadataVersion", "FileName", "TimeStamp",
        "Games", "Plays"]
    assert [c.tag for c in root.find("Plays/Play")][:5] == [
        "PlayID", "FullSequence", "InternalGameID", "PlayNumber", "VideoType"]
    assert [c.tag for c in root.find("Plays/Play/Views/View")] == [
        "MarkIn", "Duration", "CameraView", "UtcStart"]


def test_each_play_carries_a_guid_as_real_files_do():
    """Every real file closes a Play with PrivateMetadata/OpenExchange/
    PlayGUID. Nothing is known to read it back, but a reader written against
    the real layout expects the element to be there."""
    root = xc.build(sample(3), media()).getroot()
    guids = {p.findtext("PrivateMetadata/OpenExchange/PlayGUID")
             for p in root.findall("Plays/Play")}
    assert len(guids) == 3 and all(guids)


def test_every_play_is_written():
    root = xc.build(sample(12), media()).getroot()
    assert len(root.findall("Plays/Play")) == 12
    assert root.findtext("Games/Game/TotalPlayCount") == "12"


def test_all_plays_share_one_game_id():
    root = xc.build(sample(4), media()).getroot()
    gid = root.findtext("Games/Game/InternalGameID")
    assert gid
    assert {p.findtext("InternalGameID") for p in root.findall("Plays/Play")} == {gid}


def test_down_and_distance_are_left_empty_as_real_files_leave_them():
    """In all six files inspected, Down/Distance/Yardline/Quarter/Gain are
    empty or zero: .xchange is a cut-point file and the breakdown travels
    separately. Writing them populated would be more than any real file
    carries, and a receiving app may reject it."""
    p = xc.build(sample(), media()).getroot().find("Plays/Play")
    for tag in ("Down", "Distance", "Yardline", "Quarter", "Gain"):
        assert (p.findtext(tag) or "") == ""


def test_a_caller_may_populate_the_empty_fields_knowingly():
    plays = sample(1)
    plays[0].extras = {"Down": "3", "Distance": "7"}
    p = xc.build(plays, media()).getroot().find("Plays/Play")
    assert p.findtext("Down") == "3" and p.findtext("Distance") == "7"


def test_unknown_extras_are_not_smuggled_in():
    plays = sample(1)
    plays[0].extras = {"NotAField": "x"}
    p = xc.build(plays, media()).getroot().find("Plays/Play")
    assert p.find("NotAField") is None


# -- refusals --------------------------------------------------------------


def test_no_plays_refuses_rather_than_writing_an_empty_file():
    with pytest.raises(CutupError):
        xc.build([], media())


def test_a_backwards_cut_refuses():
    with pytest.raises(CutupError):
        xc.build([play(1, 50.0, 20.0)], media())


# -- round trip ------------------------------------------------------------


def test_a_written_file_reads_back_with_the_same_cut_points(tmp_path):
    out = xc.write(tmp_path / "g.xchange", sample(5), media())
    plays, m, _ = xc.read(out)
    assert len(plays) == 5
    assert m.fps == pytest.approx(FPS)
    for i, p in enumerate(plays, 1):
        # One frame of tolerance: the file stores frames, not seconds.
        assert p.views[0].start_s == pytest.approx(i * 30.0, abs=1 / FPS)
        assert p.views[0].end_s == pytest.approx(i * 30.0 + 20.0, abs=1 / FPS)


def test_multiple_camera_angles_survive_the_round_trip(tmp_path):
    """Coaches film is two-angle, and the format carries SB/SL/EZ per play."""
    p = xc.Play(play_no=1, views=[
        xc.View(10.0, 12.0, xc.VIEW_SCOREBOARD),
        xc.View(12.0, 28.0, xc.VIEW_SIDELINE),
        xc.View(28.0, 43.0, xc.VIEW_ENDZONE)])
    out = xc.write(tmp_path / "g.xchange", [p], media())
    back, _, _ = xc.read(out)
    assert [v.camera for v in back[0].views] == ["SB", "SL", "EZ"]


def test_game_details_survive_the_round_trip(tmp_path):
    g = xc.Game(name="Us vs Them", originating_team="ALTR", home_team="ALSO",
                exchange_type="D")
    out = xc.write(tmp_path / "g.xchange", sample(2), media(), g)
    _, _, back = xc.read(out)
    assert back.name == "Us vs Them" and back.originating_team == "ALTR"
    assert back.exchange_type == "D"


def test_reading_something_that_is_not_an_xchange_says_so(tmp_path):
    f = tmp_path / "nope.xchange"
    f.write_text("<Playlist><Clip/></Playlist>")
    with pytest.raises(CutupError, match="SportsMXFData"):
        xc.read(f)


def test_reading_a_file_with_no_frame_rate_refuses(tmp_path):
    """Without the rate, the frame numbers in the file mean nothing — and
    guessing would place every cut wrong by a little."""
    root = xc.build(sample(2), media()).getroot()
    el = root.find("Games/Game/PrivateMetadata/Thunder/MediaInfo/Media/FramesPerSecond")
    el.text = ""
    f = tmp_path / "nofps.xchange"
    ET.ElementTree(root).write(f, encoding="UTF-8", xml_declaration=True)
    with pytest.raises(CutupError, match="frame rate"):
        xc.read(f)


def test_reading_malformed_xml_says_so(tmp_path):
    f = tmp_path / "bad.xchange"
    f.write_text("<SportsMXFData><Games>")
    with pytest.raises(CutupError):
        xc.read(f)
