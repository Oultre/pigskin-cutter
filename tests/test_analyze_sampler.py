"""Frame sampling. The pure planning functions decide what every Analyze
feature costs, so they're tested directly; the decode path is checked against a
generated video whose frames carry their own index, so a wrong frame is
provable rather than plausible."""

import shutil
import subprocess

import numpy as np
import pytest

from cutup.analyze import sampler
from cutup.analyze.sampler import SamplerError

HAVE_FFMPEG = shutil.which("ffmpeg") is not None


# -- planning --------------------------------------------------------------


def test_the_default_rate_is_ten_frames_a_second():
    """Enough for snap timing, a third of the GPU cost of every frame."""
    assert sampler.DEFAULT_FPS == 10.0
    assert sampler.plan(0, 6).count == 61          # 6s of play, plus the start


def test_the_first_sample_sits_on_the_start():
    assert sampler.sample_times(2.0, 2.5)[0] == 2.0


def test_samples_are_evenly_spaced():
    times = sampler.sample_times(0, 1, fps=4)
    assert times == [0.0, 0.25, 0.5, 0.75, 1.0]


def test_a_rate_above_the_films_own_is_clamped():
    """Asking 60 fps of 30 fps film returns each frame twice and calls it
    detail. Better to report the rate actually available."""
    p = sampler.plan(0, 1, fps=60, source_fps=30)
    assert p.fps == 30 and p.count == 31


def test_a_rate_below_the_films_own_is_left_alone():
    assert sampler.plan(0, 1, fps=10, source_fps=30).fps == 10


def test_a_zero_length_window_still_yields_the_one_frame():
    """A still frame is a legitimate ask; refusing it would be surprising."""
    assert sampler.plan(5, 5).count == 1


def test_a_backwards_window_is_refused_in_words_a_coach_can_act_on():
    with pytest.raises(SamplerError, match="ends before it starts"):
        sampler.plan(9, 3)


@pytest.mark.parametrize("fps", [0, -5])
def test_a_nonsense_rate_is_refused(fps):
    with pytest.raises(SamplerError, match="above zero"):
        sampler.plan(0, 1, fps=fps)


def test_the_plan_reports_what_the_pass_will_cost(tmp_path):
    """Dry runs print this so an overnight pass is a known quantity."""
    p = sampler.plan(10.0, 16.0, fps=10)
    assert p.duration_s == 6.0 and p.count == 61
    assert p.interval_s == pytest.approx(0.1)


# -- decoding --------------------------------------------------------------


@pytest.fixture(scope="module")
def counted_video(tmp_path_factory):
    """3 seconds at 30 fps where frame N has its first N columns lit.

    A bar of white columns rather than a gray level: the index survives the
    RGB→YUV round trip and any rounding in it, so a decoded frame reads straight
    back as its source index. That is the only way to prove the sampler returned
    the frames it claimed and not their neighbours.
    """
    if not HAVE_FFMPEG:
        pytest.skip("ffmpeg not installed")
    d = tmp_path_factory.mktemp("video")
    frames_dir = d / "frames"
    frames_dir.mkdir()
    import cv2
    for n in range(90):
        img = np.zeros((64, 96, 3), dtype=np.uint8)
        img[:, :n] = 255
        cv2.imwrite(str(frames_dir / f"{n:03d}.png"), img)
    out = d / "counted.mp4"
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-framerate", "30",
         "-i", str(frames_dir / "%03d.png"),
         "-c:v", "libx264", "-qp", "0", "-pix_fmt", "yuv444p", str(out)],
        check=True)
    return out


def _index_of(frame):
    """Read a frame's source index back out of its lit columns."""
    return int((frame.mean(axis=(0, 2)) > 128).sum())


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
def test_sampling_returns_the_frames_it_says_it_does(counted_video):
    got = list(sampler.frames(counted_video, 0.0, 1.0, fps=10))
    assert len(got) == 11
    # 30 fps film at 10 fps sampling: every third source frame
    assert [_index_of(f) for _, f in got] == [0, 3, 6, 9, 12, 15, 18, 21, 24, 27, 30]


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
def test_the_timestamps_match_the_frames_returned(counted_video):
    for t, frame in sampler.frames(counted_video, 0.0, 1.0, fps=10):
        assert _index_of(frame) == pytest.approx(t * 30, abs=0.5)


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
def test_a_window_inside_the_film_starts_where_it_was_asked_to(counted_video):
    got = list(sampler.frames(counted_video, 2.0, 2.5, fps=10))
    assert _index_of(got[0][1]) == 60              # 2.0s × 30 fps
    assert got[0][0] == pytest.approx(2.0, abs=0.02)


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
def test_a_window_running_past_the_end_stops_without_complaint(counted_video):
    """A play trimmed to the last seconds of a game is normal footage, not an
    error to interrupt an overnight pass with."""
    got = list(sampler.frames(counted_video, 2.5, 20.0, fps=10))
    assert 0 < len(got) < sampler.plan(2.5, 20.0, fps=10).count


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
def test_the_film_rate_is_probed_not_assumed(counted_video):
    cap = sampler.open_video(counted_video)
    try:
        assert sampler.video_fps(cap) == pytest.approx(30.0)
    finally:
        cap.release()


@pytest.mark.skipif(not HAVE_FFMPEG, reason="needs ffmpeg")
def test_asking_for_more_than_the_film_has_does_not_duplicate_frames(counted_video):
    """The clamp has to hold on the real decode path, not just in plan()."""
    got = list(sampler.frames(counted_video, 0.0, 0.5, fps=120))
    indexes = [_index_of(f) for _, f in got]
    assert indexes == sorted(set(indexes)), "a frame came back twice"


def test_a_missing_film_says_which_file(tmp_path):
    with pytest.raises(SamplerError, match="not found"):
        list(sampler.frames(tmp_path / "gone.mp4", 0, 1))


def test_an_unreadable_film_suggests_a_fix(tmp_path):
    bad = tmp_path / "broken.mp4"
    bad.write_bytes(b"not a video")
    with pytest.raises(SamplerError, match="H.264"):
        list(sampler.frames(bad, 0, 1))
