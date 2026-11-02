"""Who has the ball, read off the score bug's possession indicator.

Most broadcast score bars mark the team in possession with a small football
next to their name. That one glyph answers a question nothing else in the film
answers cheaply: motion detection finds *plays*, but it cannot tell you whose
offense is on the field, and published play-by-play is a scrape that may not
exist for the game in hand.

Detection is deliberately not template matching. The indicator is a bright,
desaturated blob on a flat, saturated team colour, so "how much of this box is
near-white" separates the two states by a wide margin and survives the heavy
compression of a downloaded stream — where a pixel-exact template would not.
A template would also have to be rebuilt for every broadcaster's ball shape;
this does not.

Possession is read once a second and then smoothed, because the truth changes
about 25 times in a game: a single frame disagreeing with its neighbours is a
graphic wiping over the bar, not a turnover.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass

import cv2
import numpy as np

from ..errors import CutupError

#: A pixel counts as part of the indicator when it is bright and not strongly
#: coloured. Team colours are saturated; the ball is white.
_VALUE_MIN = 165
_SAT_MAX = 90

#: Fraction of the box that has to be near-white before the ball is "there".
#: Measured on this broadcast an empty box sits near 0.02 and an occupied one
#: near 0.25, so the gap is wide; the floor sits low enough to survive a dimmer
#: broadcast and the margin below keeps a near-tie from being called at all.
PRESENT_MIN = 0.10
MARGIN_MIN = 0.05

#: Possession changes ~25 times a game, so a lone disagreeing sample is noise.
#: Nine seconds is shorter than any real possession and longer than any wipe.
SMOOTH_S = 9.0

#: A box is only believed when it actually sits on the score bar. The bar is a
#: flat, strongly coloured panel, so nearly every pixel should be either team
#: colour or indicator white. Without this check the reading drifts the moment
#: the bar is gone: on a tight shot the away box lands on the crowd, and a
#: spectator in a pale coat reads as a turnover.
_BAR_SAT_MIN = 110
ON_BAR_MIN = 0.80


def on_bar(box_bgr: np.ndarray) -> float:
    """Fraction of a box that is either team colour or indicator white."""
    if box_bgr.size == 0:
        return 0.0
    hsv = cv2.cvtColor(box_bgr, cv2.COLOR_BGR2HSV)
    v, s = hsv[:, :, 2], hsv[:, :, 1]
    white = (v >= _VALUE_MIN) & (s <= _SAT_MAX)
    colour = s >= _BAR_SAT_MIN
    return float((white | colour).mean())


class PossessionError(CutupError):
    """The possession indicator could not be read."""


@dataclass(frozen=True)
class Sample:
    """One second's reading. ``team`` is 'home', 'away', or None for neither."""

    t: float
    team: str | None
    home_score: float
    away_score: float

    @property
    def margin(self) -> float:
        return abs(self.home_score - self.away_score)


@dataclass(frozen=True)
class Drive:
    """A stretch of film with one team in possession."""

    team: str
    start_s: float
    end_s: float

    @property
    def duration_s(self) -> float:
        return round(self.end_s - self.start_s, 2)


def whiteness(box_bgr: np.ndarray) -> float:
    """Fraction of a box that is bright and unsaturated — i.e. the ball."""
    if box_bgr.size == 0:
        return 0.0
    hsv = cv2.cvtColor(box_bgr, cv2.COLOR_BGR2HSV)
    hit = (hsv[:, :, 2] >= _VALUE_MIN) & (hsv[:, :, 1] <= _SAT_MAX)
    return float(hit.mean())


def classify(home_box: np.ndarray, away_box: np.ndarray) -> tuple[str | None, float, float]:
    """Decide which side shows the ball, if either.

    Returns None rather than guessing when both boxes look alike — between
    plays, during a graphic, or on a shot with no bar at all. A wrong call here
    silently files a play under the wrong offense, which is worse than a gap
    the smoothing can bridge.
    """
    h, a = whiteness(home_box), whiteness(away_box)
    if min(on_bar(home_box), on_bar(away_box)) < ON_BAR_MIN:
        return None, h, a            # the bar isn't on screen; read nothing
    if max(h, a) < PRESENT_MIN or abs(h - a) < MARGIN_MIN:
        return None, h, a
    return ("home" if h > a else "away"), h, a


def _crop(frame: np.ndarray, box: tuple[float, float, float, float]) -> np.ndarray:
    x, y, w, h = box
    H, W = frame.shape[:2]
    return frame[int(y * H):int((y + h) * H), int(x * W):int((x + w) * W)]


def scan(ffmpeg: str, video, home_box, away_box, *, fps: float = 1.0,
         start: float = 0.0, end: float | None = None, progress=None) -> list[Sample]:
    """Read possession across a film in one decode pass.

    One ``ffmpeg`` process decodes the video once, drops to ``fps``, and pipes
    out only the strip of frame the score bar occupies. Seeking to six thousand
    separate timestamps would mean six thousand process launches and six
    thousand seeks; this is a single sequential read of a few hundred kilobytes
    a second.
    """
    x0 = min(home_box[0], away_box[0])
    x1 = max(home_box[0] + home_box[2], away_box[0] + away_box[2])
    y0 = min(home_box[1], away_box[1])
    y1 = max(home_box[1] + home_box[3], away_box[1] + away_box[3])

    probe = _dimensions(video)
    W, H = probe
    cx, cy = int(x0 * W), int(y0 * H)
    cw, ch = max(2, int((x1 - x0) * W)), max(2, int((y1 - y0) * H))

    args = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if start:
        args += ["-ss", f"{start:.3f}"]
    if end is not None:
        args += ["-to", f"{end:.3f}"]
    args += ["-i", str(video),
             "-vf", f"fps={fps},crop={cw}:{ch}:{cx}:{cy}",
             "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]

    # The two boxes, in coordinates relative to the strip we actually piped.
    def rel(box):
        return ((box[0] - x0) * W / cw, (box[1] - y0) * H / ch,
                box[2] * W / cw, box[3] * H / ch)

    rel_home, rel_away = rel(home_box), rel(away_box)
    frame_bytes = cw * ch * 3
    out: list[Sample] = []
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        i = 0
        while True:
            buf = proc.stdout.read(frame_bytes)
            if len(buf) < frame_bytes:
                break
            strip = np.frombuffer(buf, np.uint8).reshape(ch, cw, 3)
            team, hs, as_ = classify(_crop(strip, rel_home), _crop(strip, rel_away))
            out.append(Sample(round(start + i / fps, 3), team, round(hs, 4), round(as_, 4)))
            i += 1
            if progress is not None and i % 300 == 0:
                progress(i)
    finally:
        proc.stdout.close()
        err = proc.stderr.read().decode("utf-8", "replace")
        proc.stderr.close()
        proc.wait()
    if not out:
        raise PossessionError(
            f"Read no frames from {video}. ffmpeg said: {err.strip() or '(nothing)'}")
    return out


def _dimensions(video) -> tuple[int, int]:
    """Frame size, probed. Region boxes are fractions, so this is needed to
    turn them into the pixel crop ffmpeg wants."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0",
         "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", str(video)],
        capture_output=True, text=True)
    try:
        w, h = out.stdout.strip().split("x")[:2]
        return int(w), int(h)
    except ValueError:
        raise PossessionError(f"Could not read the frame size of {video}.") from None


def smooth(samples: list[Sample], window_s: float = SMOOTH_S) -> list[Sample]:
    """Replace each reading with the majority of its neighbours.

    Gaps where the bar is hidden get filled from whichever team surrounds them,
    which is right: a tight shot of the quarterback does not change possession.
    A gap longer than the window stays a gap.
    """
    if not samples:
        return []
    times = [s.t for s in samples]
    half = window_s / 2.0
    out = []
    lo = hi = 0
    for i, s in enumerate(samples):
        while times[lo] < s.t - half:
            lo += 1
        while hi + 1 < len(times) and times[hi + 1] <= s.t + half:
            hi += 1
        votes: dict[str, int] = {}
        for j in range(lo, hi + 1):
            if samples[j].team:
                votes[samples[j].team] = votes.get(samples[j].team, 0) + 1
        best = max(votes, key=votes.get) if votes else None
        out.append(Sample(s.t, best, s.home_score, s.away_score))
    return out


#: Rejoin two stretches of the same team's ball across a gap no longer than
#: this. The bar vanishes constantly mid-drive — a tight shot of the
#: quarterback, a replay, a sponsor card — and treating each blind spell as the
#: end of a possession turns one drive into four. The cap matters: merge across
#: an arbitrarily long gap and a whole unseen opposing possession gets swallowed
#: into the drive either side of it. Forty seconds covers a replay or a
#: timeout and is shorter than any real series.
MERGE_GAP_S = 40.0

#: Shorter than this is not a possession under any circumstances — it is the
#: bar being misread for a moment during a change. Kept well below ``min_s`` so
#: a genuine three-and-out still counts as a drive.
BLIP_S = 8.0


def drives(samples: list[Sample], *, min_s: float = 20.0,
           merge_gap_s: float = MERGE_GAP_S, blip_s: float = BLIP_S) -> list[Drive]:
    """Collapse per-second readings into possessions.

    Anything shorter than ``min_s`` after merging is dropped: a real drive is
    at least a snap, a whistle and a huddle, so a six-second "possession" is
    the bar being misread during a change, not a series.
    """
    runs: list[Drive] = []
    cur_team, cur_start, last_t = None, None, None
    for s in samples:
        if s.team != cur_team:
            if cur_team is not None and cur_start is not None:
                runs.append(Drive(cur_team, cur_start, last_t))
            cur_team, cur_start = s.team, s.t
        last_t = s.t
    if cur_team is not None and cur_start is not None:
        runs.append(Drive(cur_team, cur_start, last_t))

    # Drop blips *before* merging, not after. A two-second misread of the other
    # team sitting between two halves of one drive used to block the merge and
    # then get discarded itself, leaving the drive permanently split in two.
    named = [d for d in runs if d.team and d.duration_s >= blip_s]
    merged: list[Drive] = []
    for d in named:
        prev = merged[-1] if merged else None
        if (prev is not None and prev.team == d.team
                and d.start_s - prev.end_s <= merge_gap_s):
            merged[-1] = Drive(prev.team, prev.start_s, d.end_s)
        else:
            merged.append(d)
    return [d for d in merged if d.duration_s >= min_s]
