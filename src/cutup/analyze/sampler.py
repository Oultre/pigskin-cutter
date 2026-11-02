"""Pull frames out of a play window at a fixed rate.

Every Analyze feature starts here, so this is the one place that decides how
many frames a play costs. At the default 10 fps a six-second play is 60 frames
instead of 180 — three times less GPU work for detail no football feature uses.
Snap timing is the tightest consumer and it needs about a tenth of a second.

Only OpenCV and numpy, both already in the base install: the sampler is
deliberately importable and testable without torch, so the sampling plan can be
checked on any machine and only the detection behind it needs the GPU box.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2

from ..errors import CutupError

DEFAULT_FPS = 10.0

#: Past this, a seek costs more than reading the frames we're skipping over.
#: Only used when a window starts well into a long film.
_SEEK_THRESHOLD_S = 2.0


class SamplerError(CutupError):
    """A play window could not be sampled."""


@dataclass(frozen=True)
class Plan:
    """What sampling a window will cost, without opening the video.

    Reported by dry runs so a coach sees the frame count — and therefore the
    rough GPU time — before starting an overnight pass.
    """

    start_s: float
    end_s: float
    fps: float
    count: int

    @property
    def duration_s(self) -> float:
        return self.end_s - self.start_s

    @property
    def interval_s(self) -> float:
        return 1.0 / self.fps


def plan(start_s: float, end_s: float, fps: float = DEFAULT_FPS,
         source_fps: float | None = None) -> Plan:
    """How many frames a window yields, and at what rate.

    ``source_fps`` clamps the request: asking for 60 fps from 30 fps film can
    only ever return each frame twice, so the rate is lowered to the film's
    instead of quietly promising detail that isn't in the footage.
    """
    if fps <= 0:
        raise SamplerError(f"Sample rate must be above zero (got {fps}).")
    if end_s < start_s:
        raise SamplerError(
            f"This play ends before it starts ({start_s:.2f}s to {end_s:.2f}s). "
            "Check the clip's in and out points.")
    if source_fps and fps > source_fps:
        fps = source_fps
    count = int((end_s - start_s) * fps) + 1      # the start frame always counts
    return Plan(start_s=start_s, end_s=end_s, fps=fps, count=count)


def sample_times(start_s: float, end_s: float, fps: float = DEFAULT_FPS,
                 source_fps: float | None = None) -> list[float]:
    """The timestamps a window samples at, first one on the start."""
    p = plan(start_s, end_s, fps, source_fps)
    return [round(p.start_s + i * p.interval_s, 6) for i in range(p.count)]


def open_video(path: Path) -> cv2.VideoCapture:
    """Open a film file, or say which file couldn't be read and why."""
    path = Path(path)
    if not path.exists():
        raise SamplerError(f"Film file not found: {path}. "
                           "Is the video still in the library folder?")
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        cap.release()
        raise SamplerError(
            f"Could not read {path.name}. The file may be corrupt, or in a codec "
            "this build of OpenCV doesn't decode — try re-exporting it as H.264 MP4.")
    return cap


def video_fps(cap: cv2.VideoCapture) -> float | None:
    """The film's own frame rate, or None when the container doesn't say.

    Probed rather than assumed (CLAUDE.md): a variable-frame-rate phone capture
    and a Hudl export disagree, and a wrong rate puts every sample in the wrong
    place.
    """
    fps = cap.get(cv2.CAP_PROP_FPS)
    if not fps or fps <= 0 or fps > 1000:         # 0 and nonsense both mean "unknown"
        return None
    return float(fps)


def frames(path: Path, start_s: float, end_s: float, fps: float = DEFAULT_FPS):
    """Yield ``(time_s, frame)`` across a play window at ``fps``.

    Decodes forward and keeps the frames that land on the schedule, rather than
    seeking to each timestamp: per-frame seeks on long-GOP H.264 are both slow
    and inexact, and game film is exactly that. A single seek is used to reach
    the window when it starts well into the film.

    Yields at most ``plan(...).count`` frames, and stops early — without
    complaint — when the film ends inside the window. A clip trimmed to the last
    seconds of a game is normal, not an error.
    """
    cap = open_video(path)
    try:
        src = video_fps(cap)
        p = plan(start_s, end_s, fps, src)
        if src is None:
            # No usable frame rate: fall back to timestamp seeks. Slower and less
            # exact, but it still produces frames rather than refusing the file.
            yield from _seek_sample(cap, p)
            return

        first = int(round(p.start_s * src))
        if p.start_s >= _SEEK_THRESHOLD_S:
            cap.set(cv2.CAP_PROP_POS_FRAMES, first)
            index = first
        else:
            index = 0

        step = src / p.fps                        # source frames per sample
        taken = 0
        while taken < p.count:
            ok, frame = cap.read()
            if not ok:
                return                            # ran off the end of the film
            target = first + taken * step
            if index >= target - 0.5:
                yield round(index / src, 6), frame
                taken += 1
            index += 1
    finally:
        cap.release()


def _seek_sample(cap: cv2.VideoCapture, p: Plan):
    """Sample by timestamp. Used only when the film reports no frame rate."""
    for i in range(p.count):
        t = p.start_s + i * p.interval_s
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000.0)
        ok, frame = cap.read()
        if not ok:
            return
        yield round(t, 6), frame
