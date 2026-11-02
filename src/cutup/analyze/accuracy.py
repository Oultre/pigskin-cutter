"""Score the Analyze pass against snaps marked by hand.

This exists so "within about half a second on most plays" is a number somebody
measured, not a claim in a commit message. Thresholds in :mod:`.snap` are
adjustable and the temptation to adjust them until a few plays look right is
real; a score over a whole labeled game is the only thing that catches a change
that helps ten plays and quietly ruins forty.

The labels are a CSV a coach makes by scrubbing to each snap and writing the
time down:

    play_id,snap_s
    41,12.40
    42,7.95

``play_id`` matches the library. Extra columns (hash, yard_line, odk) are read
and ignored for now — the later features score against the same file rather
than a new one, so a coach marks up a game once.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import CutupError
from . import sidecar as sidecar_mod

#: The handoff's target for feature 1. A snap this close is close enough that
#: the pre-roll still shows the pre-snap read, which is what the boundary is for.
TARGET_S = 0.5

#: Reported alongside the target so a regression shows up as a shape, not one
#: number that happens to sit either side of a line.
BANDS = (0.25, 0.5, 1.0, 2.0)


@dataclass
class Scored:
    play_id: int
    truth_s: float
    found_s: float | None
    confidence: float
    reason: str = ""

    @property
    def error_s(self) -> float | None:
        return None if self.found_s is None else round(self.found_s - self.truth_s, 3)


@dataclass
class Accuracy:
    scored: list[Scored] = field(default_factory=list)
    missing: list[int] = field(default_factory=list)

    @property
    def found(self) -> list[Scored]:
        return [s for s in self.scored if s.found_s is not None]

    @property
    def declined(self) -> list[Scored]:
        """Plays the detector refused to guess on.

        Kept separate from wrong answers on purpose. A refusal leaves the
        coach's own cut point alone; a confident miss moves it somewhere wrong.
        Averaging them together would hide the difference that matters most.
        """
        return [s for s in self.scored if s.found_s is None]

    def within(self, seconds: float) -> int:
        return sum(1 for s in self.found if abs(s.error_s) <= seconds)

    @property
    def median_error_s(self) -> float | None:
        errs = sorted(abs(s.error_s) for s in self.found)
        if not errs:
            return None
        mid = len(errs) // 2
        return round(errs[mid] if len(errs) % 2 else (errs[mid - 1] + errs[mid]) / 2, 3)

    @property
    def bias_s(self) -> float | None:
        """Mean signed error. A systematic offset is a fixable bug; scatter is not."""
        if not self.found:
            return None
        return round(sum(s.error_s for s in self.found) / len(self.found), 3)

    def summary(self) -> dict:
        n = len(self.scored)
        return {
            "labeled": n,
            "attempted": len(self.found),
            "declined": len(self.declined),
            "missing_sidecar": len(self.missing),
            "within_target": self.within(TARGET_S),
            "hit_rate": round(self.within(TARGET_S) / n, 3) if n else 0.0,
            "median_error_s": self.median_error_s,
            "bias_s": self.bias_s,
        }


def read_labels(path: Path) -> dict[int, float]:
    """Read hand-marked snap times. Complains about the file, not in a traceback."""
    path = Path(path)
    if not path.exists():
        raise CutupError(f"No label file at {path}.")
    out: dict[int, float] = {}
    with path.open(encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = {c.strip().lower() for c in (reader.fieldnames or [])}
        if not {"play_id", "snap_s"} <= cols:
            raise CutupError(
                f"{path.name} needs a 'play_id' and a 'snap_s' column; "
                f"it has: {', '.join(reader.fieldnames or ['nothing'])}.")
        for line, row in enumerate(reader, start=2):
            key = {k.strip().lower(): v for k, v in row.items() if k}
            raw = (key.get("snap_s") or "").strip()
            if not raw:
                continue                   # a play the coach hasn't marked yet
            try:
                out[int(key["play_id"])] = float(raw)
            except (TypeError, ValueError):
                raise CutupError(
                    f"{path.name} line {line}: play_id and snap_s must be "
                    f"numbers, got {key.get('play_id')!r} and {raw!r}.") from None
    if not out:
        raise CutupError(f"{path.name} has no marked snaps in it.")
    return out


def score_snaps(library_root: Path, labels: dict[int, float]) -> Accuracy:
    """Compare what Analyze found against what a coach marked."""
    acc = Accuracy()
    for play_id, truth in sorted(labels.items()):
        data = sidecar_mod.load(library_root, play_id)
        if data is None:
            acc.missing.append(play_id)
            continue
        found = data.get("snap") or {}
        acc.scored.append(Scored(
            play_id=play_id, truth_s=truth, found_s=found.get("time_s"),
            confidence=found.get("confidence") or 0.0))
    return acc


def format_accuracy(acc: Accuracy) -> str:
    s = acc.summary()
    lines = [
        f"Snap detection vs {s['labeled']} hand-marked plays",
        f"  within {TARGET_S:g}s:  {s['within_target']}/{s['labeled']} "
        f"({s['hit_rate'] * 100:.0f}%)   <- the target",
    ]
    for band in BANDS:
        lines.append(f"  within {band:g}s:  {acc.within(band)}")
    if s["median_error_s"] is not None:
        lines.append(f"  median error: {s['median_error_s']:.3f}s   "
                     f"bias: {s['bias_s']:+.3f}s")
        if abs(s["bias_s"]) > 0.15:
            lines.append("  ^ a consistent offset like this is usually a bug "
                         "worth fixing, not a threshold to retune.")
    lines.append(f"  declined to guess: {s['declined']}   "
                 f"(these leave the coach's own cut points alone)")
    if s["missing_sidecar"]:
        lines.append(f"  not analyzed yet: {s['missing_sidecar']} "
                     f"(run the pass over these plays first)")

    worst = sorted(acc.found, key=lambda x: -abs(x.error_s))[:10]
    if worst:
        lines.append("")
        lines.append(f"{'play':>6}  {'marked':>8}  {'found':>8}  {'error':>8}  conf")
        for w in worst:
            lines.append(f"{w.play_id:>6}  {w.truth_s:>8.2f}  {w.found_s:>8.2f}  "
                         f"{w.error_s:>+8.2f}  {w.confidence:.2f}")
    return "\n".join(lines)
