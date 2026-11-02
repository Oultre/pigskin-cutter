"""Snap and play-end detection from player motion.

A football play has a shape no other footage has: twenty-two people stand
dead still, then all of them move at once, then they slow down together. That
shape is what this module looks for. It reads the cached tracks rather than the
video, so thresholds can be changed and re-run in milliseconds instead of
GPU-hours.

**Camera motion is subtracted, not ignored.** Sideline film pans and zooms
constantly, so raw box movement says "everything is moving" on every frame of
every play. The median displacement across all tracked players is a good stand-in
for the camera's own movement — most players are not moving most of the time —
and what is left after subtracting it is players moving *relative to each other*.
A pan makes every box shift the same way and cancels out; a snap makes linemen
fire in opposite directions and does not.

Everything is measured in **player heights per second** rather than pixels, so a
tight zoom and a wide shot produce the same numbers, and the thresholds below
mean the same thing on every film.

Thresholds are adaptive: they come from each play's own quiet and peak levels
rather than from constants tuned on one team's video. A constant that works on
a 1080p Friday-night broadcast will not work on somebody's iPhone from the
bleachers, and this tool gets handed to other people.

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

import math
from dataclasses import dataclass, field
from statistics import median

#: Below this many tracked players, the shot is too tight (or the model is
#: struggling) for "everyone moved at once" to mean anything. Detection still
#: runs, but confidence is capped — see :data:`LOW_COVERAGE_CAP`.
MIN_TRACKED = 6

#: Enough of a team to reason about. Both sides plus officials is ~25; half of
#: one side is where a reading starts being worth trusting.
GOOD_COVERAGE = 14
LOW_COVERAGE_CAP = 0.45

#: Quiet and busy levels for a play, as percentiles of its own motion. Robust
#: ends rather than min/max: one jittery box should not define "quiet", and one
#: blown track should not define "busy".
QUIET_PCT = 20
PEAK_PCT = 95

#: How far above quiet, as a fraction of the play's own range, counts as the
#: snap. Low enough to catch the first frame of movement, high enough to ignore
#: a receiver shifting or a lineman resetting his hand.
SNAP_RISE = 0.35

#: How close to quiet still counts as "set". The pre-snap window is never
#: perfectly frozen — hands move, the camera focuses.
STILL_BAND = 0.15

#: A snap needs a stand-still in front of it. Under half a second is a player
#: pausing mid-route, not a huddle breaking and a line setting.
MIN_STILL_S = 0.4

#: Stillness that earns full marks for confidence.
GOOD_STILL_S = 1.0

#: Two snaps cannot be closer together than this. Even a no-huddle offence
#: needs the ball spotted and the line set; this is the floor, not the norm.
#: It is deliberately generous for condensed broadcast footage, where the dead
#: time between plays has already been cut out.
MIN_SPACING_S = 9.0

#: A play cannot end before it has started. Shorter than this after the snap is
#: motion dying down from a false start or a blown track, not a whistle.
MIN_PLAY_S = 1.0

#: Play end: motion has to fall back near quiet *and stay there*. A back hitting
#: the hole, getting stood up, then breaking free would otherwise end the play
#: twice.
END_BAND = 0.25
SETTLE_S = 0.7

#: No inference from sampled frames earns a 1.0. A coach reading "1.00" next to
#: a machine's guess is being told something untrue, and CLAUDE.md is explicit
#: that nothing here is silently trusted. The ceiling keeps the number honest
#: without changing which plays sort to the top of the review queue.
CEILING = 0.95

#: A play whose busiest moment is barely above its quietest never contained a
#: snap — a still camera on an empty field, or a clip that is all sideline.
MIN_DYNAMIC_RANGE = 1.5


@dataclass(frozen=True)
class Motion:
    """Per-interval player motion across a play, camera movement removed.

    ``values`` is in player heights per second and holds ``None`` wherever an
    interval had too few tracks in common to measure — a gap, not a zero.
    Confusing "nothing moved" with "nothing was seen" is how a detector claims
    a confident snap in footage where the model saw nobody.
    """

    times: list[float] = field(default_factory=list)
    values: list[float | None] = field(default_factory=list)
    tracked: list[int] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.times)

    @property
    def measured(self) -> list[tuple[float, float]]:
        """The (time, value) pairs that were actually measurable."""
        return [(t, v) for t, v in zip(self.times, self.values) if v is not None]

    @property
    def coverage(self) -> int:
        """Typical number of players tracked. Low means a tight shot."""
        return int(median(self.tracked)) if self.tracked else 0


@dataclass(frozen=True)
class Detection:
    """A proposed boundary. ``time_s`` is None when nothing was found.

    ``reason`` always says why — a coach reviewing 150 plays needs to know
    whether a blank means "tight zoom" or "the clip starts mid-play", because
    those call for different fixes.
    """

    time_s: float | None
    confidence: float
    reason: str


def _percentile(values: list[float], pct: float) -> float:
    """Linear-interpolated percentile. Plays are 60 samples; sorting is free."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * pct / 100.0
    low = math.floor(pos)
    high = math.ceil(pos)
    if low == high:
        return ordered[low]
    return ordered[low] + (ordered[high] - ordered[low]) * (pos - low)


def _centers(boxes: list[dict]) -> dict[int, tuple[float, float, float]]:
    """Track id -> (centre x, centre y, box height).

    Boxes the tracker hasn't given an identity to are skipped: motion is a
    comparison of the same player across two frames, and an anonymous box
    cannot be compared to anything.
    """
    out = {}
    for b in boxes:
        tid = b.get("id")
        if tid is None:
            continue
        x1, y1, x2, y2 = b["xyxy"]
        out[int(tid)] = ((x1 + x2) / 2.0, (y1 + y2) / 2.0, max(y2 - y1, 1e-6))
    return out


def motion_series(frames_data: list[dict]) -> Motion:
    """Player motion per interval, with the camera's own movement removed.

    For each pair of consecutive sampled frames: take the players tracked in
    both, subtract the median displacement (the camera), and average what's
    left, scaled by player height. The result is how much the players moved
    *relative to each other*, in player heights per second.
    """
    times: list[float] = []
    values: list[float | None] = []
    tracked: list[int] = []

    for a, b in zip(frames_data, frames_data[1:]):
        dt = float(b["t"]) - float(a["t"])
        mid = (float(a["t"]) + float(b["t"])) / 2.0
        ca, cb = _centers(a.get("boxes", [])), _centers(b.get("boxes", []))
        shared = sorted(set(ca) & set(cb))
        times.append(round(mid, 4))
        tracked.append(len(shared))

        # Two points define a line, not a median: with fewer than three shared
        # tracks the "camera" estimate is whichever player happened to move.
        if len(shared) < 3 or dt <= 0:
            values.append(None)
            continue

        dxs = [cb[i][0] - ca[i][0] for i in shared]
        dys = [cb[i][1] - ca[i][1] for i in shared]
        cam_x, cam_y = median(dxs), median(dys)
        scale = median([ca[i][2] for i in shared])
        residual = [math.hypot(dx - cam_x, dy - cam_y) for dx, dy in zip(dxs, dys)]
        values.append(round(sum(residual) / len(residual) / scale / dt, 5))

    return Motion(times=times, values=values, tracked=tracked)


@dataclass(frozen=True)
class _Levels:
    quiet: float
    peak: float
    span: float
    trigger: float
    still: float
    settle: float


def _levels(measured: list[tuple[float, float]]) -> _Levels | None:
    """This play's own quiet, busy, and the bands derived from them."""
    vals = [v for _, v in measured]
    quiet = _percentile(vals, QUIET_PCT)
    peak = _percentile(vals, PEAK_PCT)
    # A play has to be busier at its peak than at rest by a real margin. The
    # absolute floor covers a play so quiet that both ends round to nearly zero,
    # where the ratio alone would pass on noise.
    if peak < quiet * MIN_DYNAMIC_RANGE or peak - quiet < 0.05:
        return None
    span = peak - quiet
    return _Levels(quiet=quiet, peak=peak, span=span,
                   trigger=quiet + SNAP_RISE * span,
                   still=quiet + STILL_BAND * span,
                   settle=quiet + END_BAND * span)


def _crossing(t_low: float, v_low: float, t_high: float, v_high: float,
              level: float) -> float:
    """Where the motion curve crossed ``level`` between two samples.

    At 10 fps the samples are 0.1 s apart and the target is ±0.5 s, so this is
    not what makes or breaks accuracy — but the snap does not politely happen on
    a sample boundary, and the midpoint of a steep rise is a better guess than
    either end of it.
    """
    if v_high == v_low:
        return t_high
    frac = (level - v_low) / (v_high - v_low)
    return t_low + (t_high - t_low) * max(0.0, min(1.0, frac))


def _coverage_factor(motion: Motion) -> float:
    return max(0.0, min(1.0, motion.coverage / GOOD_COVERAGE))


def find_snap(motion: Motion, after_s: float = 0.0,
              min_still_s: float = MIN_STILL_S) -> Detection:
    """The first snap after ``after_s``: a stand-still, then everyone moving.

    Both halves are required. A rise with no stillness in front of it is a play
    already in progress — a clip that starts late, or a camera that cut mid-play
    — and calling that a snap would move a boundary to the wrong place with
    confidence. Returning nothing lets the coach's original in-point stand.
    """
    measured = [(t, v) for t, v in motion.measured if t >= after_s]
    if len(measured) < 4:
        return Detection(None, 0.0,
                         "too few frames with players tracked in both — "
                         "the shot may be too tight, or the clip too short")

    levels = _levels(measured)
    if levels is None:
        return Detection(None, 0.0,
                         "movement never changes in this clip — it is all "
                         "stand-around or all play, with no snap inside it")

    # The longest ordinary step between samples. Anything materially bigger is
    # a stretch we could not measure, and stillness cannot be claimed across it:
    # "nothing moved" and "we weren't looking" are different facts.
    steps = [b[0] - a[0] for a, b in zip(measured, measured[1:])]
    gap_limit = (sorted(steps)[len(steps) // 2] * 2.5) if steps else float("inf")

    still_run: list[tuple[float, float]] = []
    for i, (t, v) in enumerate(measured):
        if i and t - measured[i - 1][0] > gap_limit:
            still_run = []
        if v <= levels.still:
            still_run.append((t, v))
            continue
        if v < levels.trigger:
            continue                          # drifting up; not the snap yet
        if not still_run:
            still_run = []
            continue
        held = still_run[-1][0] - still_run[0][0]
        if held < min_still_s:
            still_run = []
            continue

        prev_t, prev_v = measured[i - 1]
        snap_t = _crossing(prev_t, prev_v, t, v, levels.trigger)
        return Detection(round(snap_t, 3),
                         _snap_confidence(motion, levels, still_run, measured, i),
                         "players set, then moved together")

    if still_run:
        return Detection(None, 0.0,
                         "the clip ends with the players still set — no snap "
                         "in it")
    return Detection(None, 0.0,
                     "no still moment before the movement — this clip may start "
                     "after the snap")


def _snap_confidence(motion: Motion, levels: _Levels,
                     still_run: list[tuple[float, float]],
                     measured: list[tuple[float, float]], i: int) -> float:
    """How much of the expected shape was actually there.

    Four things, each of which a coach could check by eye: how quiet the set
    was, how long it held, how hard the burst hit, and whether enough players
    were on screen to say any of it.
    """
    quietness = 1.0 - min(1.0, (sum(v for _, v in still_run) / len(still_run)
                                - levels.quiet) / (levels.span * STILL_BAND + 1e-9))
    held = still_run[-1][0] - still_run[0][0]
    duration = min(1.0, held / GOOD_STILL_S)
    burst = max(measured[j][1] for j in range(i, min(i + 5, len(measured))))
    sharpness = min(1.0, (burst - levels.quiet) / levels.span)

    score = 0.30 * quietness + 0.25 * duration + 0.45 * sharpness
    coverage = _coverage_factor(motion)
    score *= 0.5 + 0.5 * coverage
    if motion.coverage < MIN_TRACKED:
        score = min(score, LOW_COVERAGE_CAP)
    return round(max(0.0, min(CEILING, score)), 3)


def find_play_end(motion: Motion, snap_s: float) -> Detection:
    """When the play stopped: motion back near rest and staying there.

    "Staying there" is the whole point. A back hitting the hole, getting stood
    up, then breaking free would end the play twice if a single quiet frame
    counted, so the motion has to hold down for :data:`SETTLE_S`.
    """
    measured = motion.measured
    after = [(t, v) for t, v in measured if t >= snap_s + MIN_PLAY_S]
    if not after or len(measured) < 4:
        return Detection(None, 0.0, "the clip ends too soon after the snap to "
                                    "see the play finish")
    levels = _levels(measured)
    if levels is None:
        return Detection(None, 0.0, "no clear burst of movement to end")

    for i, (t, v) in enumerate(after):
        if v > levels.settle:
            continue
        rest = after[i:]
        held = [x for x in rest if x[0] <= t + SETTLE_S]
        if held[-1][0] - t < SETTLE_S * 0.8:
            break                              # ran out of clip; can't confirm
        if all(val <= levels.settle for _, val in held):
            quietness = 1.0 - min(1.0, (sum(val for _, val in held) / len(held)
                                        - levels.quiet) / (levels.span * END_BAND + 1e-9))
            score = (0.6 + 0.4 * quietness) * (0.5 + 0.5 * _coverage_factor(motion))
            if motion.coverage < MIN_TRACKED:
                score = min(score, LOW_COVERAGE_CAP)
            return Detection(round(t, 3), round(max(0.0, min(CEILING, score)), 3),
                             "movement settled and stayed settled")

    return Detection(None, 0.0,
                     "the play was still going when the clip ended")


def find_snaps(motion: Motion, max_snaps: int = 200,
               min_still_s: float = MIN_STILL_S,
               min_spacing_s: float = MIN_SPACING_S) -> list[Detection]:
    """Every snap in a continuous recording — practice film, a phone on a
    tripod, a single-camera livestream.

    The same stillness-then-burst shape, walked forward across the whole
    recording instead of once. Each snap resumes the search after that play has
    settled, so the scramble at the end of one rep is not read as the start of
    the next.
    """
    out: list[Detection] = []
    cursor = 0.0
    while len(out) < max_snaps:
        snap = find_snap(motion, after_s=cursor, min_still_s=min_still_s)
        if snap.time_s is None:
            break
        out.append(snap)
        end = find_play_end(motion, snap.time_s)
        # A play whose end is unclear still has to advance the cursor, or the
        # next pass finds the same snap forever.
        settled = (end.time_s if end.time_s is not None
                   else snap.time_s + MIN_PLAY_S) + SETTLE_S
        # Never advance by less than one play's worth of clock. Without this
        # the search can re-fire inside the play it just found: real footage
        # dips and surges all the way through a snap, and a dip is not a set.
        cursor = max(settled, snap.time_s + min_spacing_s)
    return out
