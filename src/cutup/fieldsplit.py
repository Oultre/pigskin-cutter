"""Play detection for coaches film, by what is on screen rather than by edits.

:mod:`cutup.scenedetect` finds plays on All-22 by looking for hard cuts. That
works when every play is a clean shot change, and it is the obvious thing to
try. Measured against a real coaches cut-up it is not reliable enough to
stand alone, for two reasons that are properties of the film, not of the
threshold:

* **Coaches film is two-angle.** Each play is shown wide and then tight. That
  angle change is a hard cut, so scene detection splits one play into two —
  but only sometimes, because the two angles of the same field are visually
  similar and the cut often scores below the threshold. On the game measured
  below, 48 plays came through whole and 20 were split in two or three.
* **The real separator is softer than the angle change.** Between plays the
  film cuts to the stadium scoreboard. That is the boundary that matters, and
  it is often a *weaker* visual change than the angle change inside a play.
  Tuning the threshold down to catch every boundary therefore splits even more
  plays in half; tuning it up merges plays together.

So the edit is the wrong thing to measure. What actually distinguishes "a play
is on screen" from "we are between plays" is the grass: a play is a shot of a
field, and the interstitial is a shot of a crowd. :func:`field_fraction`
already measures exactly that, and it separates the two cleanly — on the film
measured, with an empty band between them:

    field green < 0.10   280 samples   (scoreboard / crowd)
    0.10 - 0.30            0 samples   (nothing lands here)
    field green > 0.30  3358 samples   (on the field)

Against the same film, grouping scene cuts gave 68 plays with eight spans over
35s (missed boundaries); this gives 76 plays, none shorter than 14.5s and two
over 35s. 76 is a plausible defensive snap count for one game.

What this does **not** do is tell the two angles apart, and it does not need
to: both angles of one play are on the field, so they fall inside the same
span, which is the play. A caller that wants the angles separately still wants
scene cuts *within* a span.

Known limitations:

* **Measured on one game.** Georgia's defense vs Tennessee, a 1280x720
  broadcast-sourced coaches cut-up. The separation was wide enough there that
  the threshold is not delicate, but one film is one film.
* **Assumes the interstitial is not a field shot.** A cut-up that goes
  straight from play to play with no scoreboard between them has no boundary
  for this to find, and it will return each unbroken stretch as one long play.
  :func:`looks_separable` reports that case rather than returning nonsense.
* **A wide establishing shot of the stadium keeps the boundary hidden.** Both
  overlong spans on the measured film were two plays separated by a zoomed-out
  stadium shot rather than by the scoreboard. Green falls from about 0.87 to
  0.34 across it — a long way, but never under the threshold, because the
  field is still in frame. :func:`long_spans` catches these by length, which
  is why they are flagged rather than silently merged. A *relative* drop
  (against the local median) would likely catch them properly, but that has
  been seen on two spans of one game, which is not enough to tune against.
* **Natural grass under stadium lights** at night reads lower than daylight
  turf. ``FIELD_ON`` sits low for that reason, but a night game has not been
  measured.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from .analyze.pixelmotion import field_fraction
from .errors import CutupError

#: Sampling rate. The boundary we are looking for lasts about two seconds, so
#: two samples a second puts at least four inside every one of them while
#: costing a fortieth of a full decode.
SAMPLE_FPS = 2.0

#: Width frames are shrunk to before measuring. Field green is a question
#: about large areas of the frame, and 160px answers it exactly as well as
#: 1280 does.
WORK_WIDTH = 160

#: Above this fraction of field green, we are looking at the field. The
#: measured populations sat below 0.10 and above 0.30 with nothing between, so
#: this sits in the empty band rather than at either edge.
FIELD_ON = 0.20

#: A run of field shorter than this is not a play. Real plays on a cut-up run
#: 14s and up because the clip includes the pre-snap look; anything far under
#: that is a stray frame or a replay sting.
MIN_PLAY_S = 5.0

#: A run of field longer than this is more likely two plays with a missed
#: boundary than one very long play. Not dropped — flagged, because a long
#: play (a kick return, a scramble, a penalty replay) is real too.
LONG_PLAY_S = 34.0

#: Fraction of samples that must fall outside the undecided middle band for
#: the film to be worth splitting this way at all.
SEPARABLE_MIN = 0.90


class FieldSplitError(CutupError):
    """Field green could not be measured from the video."""


def _dimensions(video: Path) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(video)],
        capture_output=True, text=True)
    try:
        w, h = out.stdout.strip().split("x")[:2]
        return int(w), int(h)
    except ValueError:
        raise FieldSplitError(f"Could not read the frame size of {video}.") from None


def field_series(ffmpeg: str, video: Path, *, start: float = 0.0,
                 end: float | None = None, fps: float = SAMPLE_FPS,
                 progress=None) -> tuple[list[float], list[float]]:
    """Measure field green across a film in one decode.

    Returns ``(times, fractions)``. One sequential read at low resolution:
    seeking to each sample separately would mean a process launch per sample,
    and a whole game is several thousand of them.
    """
    W, H = _dimensions(video)
    w = WORK_WIDTH
    h = max(2, int(round(w * H / W)) // 2 * 2)

    args = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if start:
        args += ["-ss", f"{start:.3f}"]
    if end is not None:
        args += ["-to", f"{end:.3f}"]
    args += ["-i", str(video), "-vf", f"fps={fps},scale={w}:{h}",
             "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]

    nbytes = w * h * 3
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    times: list[float] = []
    vals: list[float] = []
    try:
        i = 0
        while True:
            buf = proc.stdout.read(nbytes)
            if len(buf) < nbytes:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3)
            times.append(round(start + i / fps, 3))
            vals.append(round(field_fraction(frame), 4))
            i += 1
            if progress is not None and i % 200 == 0:
                progress(i / fps)
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        proc.stderr.close()
        proc.wait()
    if not vals:
        raise FieldSplitError(
            f"Read no frames from {video}. ffmpeg said: {err.strip() or '(nothing)'}")
    return times, vals


def looks_separable(fractions: list[float], *, on: float = FIELD_ON) -> tuple[bool, float]:
    """Does this film actually have on-field and off-field shots to split on?

    Returns ``(separable, confidence)``. Film that is *all* field — a single
    continuous camera, a practice recording — has no interstitial to find, and
    saying so beats returning one span per half.
    """
    if not fractions:
        return False, 0.0
    a = np.asarray(fractions, dtype=float)
    off = float((a < on).mean())
    # Samples sitting in the undecided middle are the ones that would make the
    # threshold's exact placement matter. Few of them means a wide gap.
    middle = float(((a >= on * 0.5) & (a < on * 1.5)).mean())
    decisive = 1.0 - middle
    if off < 0.01:
        return False, 0.0          # nothing off-field: nothing to split on
    return decisive >= SEPARABLE_MIN, round(decisive, 3)


def field_to_segments(times: list[float], fractions: list[float], *,
                      on: float = FIELD_ON, min_len: float = MIN_PLAY_S,
                      max_len: float | None = None) -> list[tuple[float, float]]:
    """Turn a field-green series into play spans.

    A span is an unbroken run of on-field samples. Both camera angles of one
    play are on the field, so they land in the same span — which is wanted:
    the span is the play.
    """
    if not times:
        return []
    step = (times[-1] - times[0]) / max(1, len(times) - 1)
    segs: list[tuple[float, float]] = []
    run_start: float | None = None
    for t, v in zip(times, fractions):
        if v >= on:
            if run_start is None:
                run_start = t
        elif run_start is not None:
            segs.append((run_start, t))
            run_start = None
    if run_start is not None:
        segs.append((run_start, times[-1] + step))
    kept = [(round(a, 3), round(b, 3)) for a, b in segs if (b - a) >= min_len]
    if max_len is not None:
        kept = [s for s in kept if (s[1] - s[0]) <= max_len]
    return kept


def long_spans(segments: list[tuple[float, float]], *,
               limit: float = LONG_PLAY_S) -> list[tuple[float, float]]:
    """Spans long enough to be two plays with a missed boundary between them.

    Returned rather than dropped: a kick return or a play with a penalty
    replay really is this long, so this is a review queue, not a filter.
    """
    return [(a, b) for a, b in segments if (b - a) > limit]
