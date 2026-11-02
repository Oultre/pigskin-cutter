"""Player motion measured from pixels instead of tracked players.

:mod:`cutup.analyze.snap` finds the snap from a :class:`~cutup.analyze.snap.Motion`
signal — twenty-two people still, then all of them moving. It does not care
where that signal came from. The track-based producer in that module needs
YOLO, a GPU and a 2.5 GB install. This one needs OpenCV, which is already in
the base install, and runs on any laptop.

The hard part is the same either way: **the camera moves too.** On a panning
shot every pixel changes, so a raw frame difference says "everything is
moving" on every frame of every play. :func:`cv2.phaseCorrelate` recovers the
global translation between two frames — that is the camera — and shifting one
frame back by it before differencing leaves only what moved *within* the
scene. A pan cancels; a snap does not.

What this gives up against tracked players: it cannot tell a player from a
referee, a coach, or a spectator, so the region of interest has to exclude the
crowd and the score bar, and there is no player count to judge how much of the
field is actually visible. What it gains is that it runs today, on anything,
at better than real time.

Known limitations (measured 2026-11-02, Oregon State v Colorado State, a
720p AV1 broadcast download):

* **Not validated on real film.** Precision on one Oregon State drive was
  50% raw and ~62% with the field filter, judged by eye on 8-12 detections.
  That is a sample far too small to call a rate, and *recall was never
  measured at all* - plays the detector never proposed were never counted.
* **Every threshold below was chosen against synthetic fixtures**, where
  plays are cleanly separated by true stillness. Real footage is not still
  between plays: players jog back, the camera resets, officials spot the
  ball. ``MIN_STILL_S`` in particular started at 0.4s purely because that
  suited the test fixture, and that single constant caused most of the
  over-detection found on real film.
* **The failures are structural, not tuning.** The surviving false positives
  are medium shots taken on the grass - a referee signalling, trainers round
  an injured player. They share the colour profile and the blob structure of
  a wide shot of a play. Three separate discriminators were measured and
  rejected: phase-correlation response, histogram shot-change, and largest
  non-green blob. What actually separates them is how many people are in
  frame and how they are spread, which needs player detection
  (:mod:`cutup.analyze.tracking`) rather than pixel statistics.

Before trusting this on a game, hand-mark the snaps in one drive and run
``cutup analyze accuracy``. That script exists for exactly this and was never
run against a labelled set, which is the root of everything above.
"""

from __future__ import annotations

import subprocess

import cv2
import numpy as np

from ..errors import CutupError
from .sampler import DEFAULT_FPS
from .snap import GOOD_COVERAGE, Motion

#: Frames are shrunk to this width before differencing. Snap detection is a
#: question about whole bodies moving, not about pixels, and a 320-wide frame
#: answers it for a fortieth of the arithmetic. It also suppresses compression
#: noise, which is what a downloaded stream has most of.
WORK_WIDTH = 320

#: Default region of interest, as fractions of frame height. Excludes the crowd
#: along the top and the score bar and sideline along the bottom: a stand full
#: of people moving is not a snap, and the game clock ticking over is not
#: either.
ROI_TOP = 0.05
ROI_BOTTOM = 0.82

#: Scales mean absolute pixel difference into roughly the same numeric range as
#: the track-based producer's player-heights-per-second. Only the absolute
#: floor in :func:`~cutup.analyze.snap._levels` cares about the scale at all —
#: every threshold above it is a fraction of each play's own range — but
#: keeping the two producers comparable means one set of constants serves both.
MOTION_SCALE = 20.0 / 255.0

#: A pan faster than this between two samples is a camera whip or a cut, not a
#: pan, and phase correlation's answer cannot be trusted. Measured as a
#: fraction of the working frame width.
MAX_TRUSTED_SHIFT = 0.25


#: A snap happens on a football field. Measured against hand-labelled
#: detections on broadcast film, every genuine snap had at least 40% of frame
#: as field green and the shots that were not football at all - a coach on the
#: sideline, a helmet close-up, a stats card - came in under 18%. The threshold
#: sits between, nearer the floor, because losing a real play is far worse than
#: passing a wrong one to the review queue.
#:
#: This does NOT catch a tight shot taken *on* the grass - a referee signalling,
#: trainers round an injured player - which reads as much field green as a wide
#: shot does. Separating those needs to count people, which is the YOLO path.
FIELD_MIN = 0.30

#: Hue range of turf in OpenCV's 0-180 scale, with floors on saturation and
#: value so grey stands and night sky do not register as grass.
_GREEN_LO, _GREEN_HI = 30, 90
_GREEN_SAT_MIN, _GREEN_VAL_MIN = 40, 35


def field_fraction(frame_bgr: np.ndarray) -> float:
    """How much of the frame is turf. Low means we are not looking at the game."""
    hsv = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2HSV)
    return float(((hsv[:, :, 0] >= _GREEN_LO) & (hsv[:, :, 0] <= _GREEN_HI)
                  & (hsv[:, :, 1] >= _GREEN_SAT_MIN)
                  & (hsv[:, :, 2] >= _GREEN_VAL_MIN)).mean())


class PixelMotionError(CutupError):
    """Motion could not be measured from the video."""


def _dimensions(video) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(video)],
        capture_output=True, text=True)
    try:
        w, h = out.stdout.strip().split("x")[:2]
        return int(w), int(h)
    except ValueError:
        raise PixelMotionError(f"Could not read the frame size of {video}.") from None


def _frames(video, start: float, end: float | None, fps: float,
            roi_top: float, roi_bottom: float):
    """Yield (time, small grayscale frame) through one ffmpeg decode.

    Seeking to each sample separately would mean one process launch and one
    seek per frame; a whole game at 10 fps is sixty thousand of them. This is a
    single sequential read, and ffmpeg does the downscale and the crop in C
    before anything reaches Python.
    """
    W, H = _dimensions(video)
    y0 = int(roi_top * H)
    ch = max(2, int((roi_bottom - roi_top) * H))
    scale_h = max(2, int(round(WORK_WIDTH * ch / W)) // 2 * 2)

    args = ["ffmpeg", "-hide_banner", "-loglevel", "error"]
    if start:
        args += ["-ss", f"{start:.3f}"]
    if end is not None:
        args += ["-to", f"{end:.3f}"]
    args += ["-i", str(video),
             "-vf", (f"fps={fps},crop={W}:{ch}:0:{y0},"
                     f"scale={WORK_WIDTH}:{scale_h}"),
             "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]

    nbytes = WORK_WIDTH * scale_h * 3
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        i = 0
        while True:
            buf = proc.stdout.read(nbytes)
            if len(buf) < nbytes:
                break
            yield (start + i / fps,
                   np.frombuffer(buf, np.uint8).reshape(scale_h, WORK_WIDTH, 3))
            i += 1
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        proc.stderr.close()
        proc.wait()
        if i == 0:
            raise PixelMotionError(
                f"Read no frames from {video}. ffmpeg said: "
                f"{err.strip() or '(nothing)'}")


def motion_from_video(video, start_s: float = 0.0, end_s: float | None = None, *,
                      fps: float = DEFAULT_FPS, roi_top: float = ROI_TOP,
                      roi_bottom: float = ROI_BOTTOM,
                      field_min: float = FIELD_MIN, progress=None) -> Motion:
    """Measure scene motion across a stretch of film, camera movement removed.

    Returns the same :class:`~cutup.analyze.snap.Motion` the track-based
    producer returns, so :func:`~cutup.analyze.snap.find_snap` and
    :func:`~cutup.analyze.snap.find_snaps` consume it unchanged.
    """
    times: list[float] = []
    values: list[float | None] = []
    tracked: list[int] = []

    prev_t = prev = None
    limit = WORK_WIDTH * MAX_TRUSTED_SHIFT
    for t, colour in _frames(video, start_s, end_s, fps, roi_top, roi_bottom):
        on_field = field_fraction(colour) >= field_min
        cur = cv2.cvtColor(colour, cv2.COLOR_BGR2GRAY).astype(np.float32)
        if prev is not None:
            dt = t - prev_t
            times.append(round((t + prev_t) / 2.0, 4))
            if dt <= 0 or not on_field:
                # Not the field, so not a snap. Left unmeasured rather than
                # scored zero: a zero would read as the stillness before a snap.
                values.append(None)
                tracked.append(0)
            else:
                (dx, dy), _ = cv2.phaseCorrelate(prev, cur)
                if abs(dx) > limit or abs(dy) > limit:
                    # A whip pan or a shot change. Nothing measured here is
                    # about players, and guessing would invent a snap.
                    values.append(None)
                    tracked.append(0)
                else:
                    M = np.float32([[1, 0, dx], [0, 1, dy]])
                    warped = cv2.warpAffine(prev, M, (cur.shape[1], cur.shape[0]),
                                            flags=cv2.INTER_LINEAR,
                                            borderMode=cv2.BORDER_REPLICATE)
                    resid = cv2.absdiff(warped, cur)
                    # Trim the border: warping pulls edge pixels in from
                    # outside the frame, and that is camera movement showing up
                    # as residual at the margins.
                    m = max(2, int(0.04 * cur.shape[1]))
                    core = resid[m:-m, m:-m]
                    values.append(round(float(core.mean()) * MOTION_SCALE, 5))
                    # Pixel motion has no player count. Reporting full coverage
                    # keeps snap confidence from being penalised for a measure
                    # this producer cannot make; it is not a claim that 22
                    # players were seen.
                    tracked.append(GOOD_COVERAGE)
            if progress is not None and len(times) % 600 == 0:
                progress(len(times))
        prev_t, prev = t, cur

    if not times:
        raise PixelMotionError(
            f"Not enough frames between {start_s:.1f}s and {end_s} to measure motion.")
    return Motion(times=times, values=values, tracked=tracked)
