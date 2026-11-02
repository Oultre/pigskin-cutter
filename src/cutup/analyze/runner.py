"""Run the Analyze pass over a library's plays and propose better boundaries.

The order matters and is the whole reason this is a separate module: tracks come
from the cache when the settings still match, detection only runs for what's
missing, and a dry run must reach the same proposals without writing anything.
That last part is what makes the thresholds in :mod:`.snap` tunable — a coach
can see what a change would do to 150 plays before it touches one of them.

Proposals are never applied here. :func:`apply_proposal` is a separate call a
coach reaches through a confirm button, because moving a clip's in-point is
exactly the kind of silent edit CLAUDE.md forbids.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from ..errors import CutupError
from ..paths import resolve_film_path
from . import ANALYZE_SOURCE, missing_dependencies, unavailable_message
from . import sidecar as sidecar_mod
from . import snap as snap_mod
from .tracking import TrackConfig, Tracker, load_tracks

#: A boundary move smaller than this is noise dressed up as a correction. At
#: 10 fps the sampler's own resolution is 0.1 s; anything under a quarter second
#: is not worth a coach's attention or a re-cut.
MIN_SHIFT_S = 0.25

#: Below this, a proposal is listed but flagged for review rather than offered
#: as a one-tap confirm. Chosen so the review queue is short enough to actually
#: get worked through.
REVIEW_BELOW = 0.55


@dataclass
class Proposal:
    """What Analyze would change about one play, and how sure it is."""

    play_id: int
    film_id: int
    play_no: int | None
    old_start: float | None
    old_end: float | None
    new_start: float | None = None
    new_end: float | None = None
    snap_s: float | None = None
    snap_confidence: float = 0.0
    end_s: float | None = None
    end_confidence: float = 0.0
    reason: str = ""
    tracked: int = 0
    from_cache: bool = False

    @property
    def start_shift(self) -> float | None:
        if self.new_start is None or self.old_start is None:
            return None
        return round(self.new_start - self.old_start, 3)

    @property
    def end_shift(self) -> float | None:
        if self.new_end is None or self.old_end is None:
            return None
        return round(self.new_end - self.old_end, 3)

    @property
    def changes(self) -> bool:
        """Whether this is worth showing as a change at all."""
        return any(s is not None and abs(s) >= MIN_SHIFT_S
                   for s in (self.start_shift, self.end_shift))

    @property
    def needs_review(self) -> bool:
        return self.changes and self.snap_confidence < REVIEW_BELOW


@dataclass
class Report:
    """What a pass did, or would have done. Printed by the CLI, returned by the
    API, and the thing a dry run exists to produce."""

    dry_run: bool = False
    proposals: list[Proposal] = field(default_factory=list)
    skipped: list[tuple[int, str]] = field(default_factory=list)
    cache_hits: int = 0

    @property
    def changed(self) -> list[Proposal]:
        return [p for p in self.proposals if p.changes]

    @property
    def review(self) -> list[Proposal]:
        """Lowest confidence first — the review queue the handoff asks for."""
        return sorted((p for p in self.changed if p.needs_review),
                      key=lambda p: p.snap_confidence)

    @property
    def confident(self) -> list[Proposal]:
        return [p for p in self.changed if not p.needs_review]

    def summary(self) -> dict:
        return {
            "dry_run": self.dry_run,
            "analyzed": len(self.proposals),
            "changed": len(self.changed),
            "confident": len(self.confident),
            "needs_review": len(self.review),
            "skipped": len(self.skipped),
            "cache_hits": self.cache_hits,
        }


def plays_to_analyze(lib, film_id: int | None = None,
                     redo: bool = False) -> list[dict]:
    """Timed plays, minus the ones already done.

    Untimed plays are excluded rather than reported as failures: a charted play
    with no cut points is a normal thing in this library (PLAN §4), and there is
    no window to sample.
    """
    sql = ("SELECT id, film_id, play_no, t_start, t_end FROM plays "
           "WHERE t_start IS NOT NULL AND t_end IS NOT NULL")
    args: list = []
    if film_id is not None:
        sql += " AND film_id = ?"
        args.append(film_id)
    rows = [dict(r) for r in lib.conn.execute(sql + " ORDER BY id", args)]
    if redo:
        return rows
    done = set(sidecar_mod.analyzed_play_ids(lib.root))
    return [r for r in rows if r["id"] not in done]


def check_can_run(lib, plays: list[dict], config: TrackConfig) -> None:
    """Refuse a pass that cannot finish, once, before it starts.

    Without this, a library with 159 plays and no extras installed produces 159
    identical skip lines — a wall of noise that buries the one thing the coach
    needs to read.

    Plays whose tracks are already cached need nothing installed, so re-scoring
    a whole game against changed thresholds works on the base install. That is
    the tuning loop, and making it need a 2.5 GB dependency would be absurd.
    """
    if not plays or not missing_dependencies():
        return
    need = [p for p in plays if load_tracks(lib.root, p["id"], config) is None]
    if not need:
        return
    raise CutupError(
        f"{len(need)} of {len(plays)} plays still need to be watched, and "
        f"{unavailable_message()[0].lower()}{unavailable_message()[1:]}")


def analyze_play(lib, play: dict, tracker: Tracker, *,
                 dry_run: bool = False) -> Proposal:
    """Analyze one play: track it, find the snap and the end, propose boundaries.

    The sidecar is written here (unless this is a dry run) because it *is* the
    analysis result. The play's own ``t_start``/``t_end`` are not touched —
    that needs a coach, and :func:`apply_proposal` is where it happens.
    """
    film = lib.conn.execute("SELECT path FROM films WHERE id = ?",
                            (play["film_id"],)).fetchone()
    if film is None:
        raise CutupError(f"Play {play['id']} points at a film that is gone.")
    video = resolve_film_path(lib.root, film["path"])

    frames, from_cache = tracker.run_cached(
        lib.root, play["id"], video, play["t_start"], play["t_end"])
    motion = snap_mod.motion_series(frames)

    # Times from the tracks are film time, the same clock as t_start/t_end,
    # because the sampler was given that window. No conversion, nothing to get
    # wrong later.
    found = snap_mod.find_snap(motion)
    end = (snap_mod.find_play_end(motion, found.time_s)
           if found.time_s is not None else snap_mod.Detection(None, 0.0, ""))

    prop = Proposal(
        play_id=play["id"], film_id=play["film_id"], play_no=play.get("play_no"),
        old_start=play["t_start"], old_end=play["t_end"],
        snap_s=found.time_s, snap_confidence=found.confidence,
        end_s=end.time_s, end_confidence=end.confidence,
        reason=found.reason, tracked=motion.coverage, from_cache=from_cache,
    )
    cfg = lib.config
    if found.time_s is not None:
        prop.new_start = round(max(0.0, found.time_s - cfg.pre_roll), 3)
    if end.time_s is not None:
        prop.new_end = round(end.time_s + cfg.post_roll, 3)

    if not dry_run:
        data = sidecar_mod.load(lib.root, play["id"]) or \
            sidecar_mod.blank(play["id"], film["path"])
        data["snap"] = {"time_s": found.time_s, "confidence": found.confidence,
                        "method": "motion"}
        data["play_end"] = {"time_s": end.time_s, "confidence": end.confidence}
        data["tracks_file"] = str(
            Path("analyze") / "tracks" / f"{play['id']}.json.gz").replace("\\", "/")
        sidecar_mod.save(lib.root, play["id"], data)
    return prop


def analyze_library(lib, *, film_id: int | None = None, dry_run: bool = False,
                    redo: bool = False, limit: int | None = None,
                    config: TrackConfig | None = None,
                    progress=None) -> Report:
    """Analyze a film or a whole library. Resumable, and safe to interrupt.

    Every play is written as it finishes, so a pass killed at play 90 of 150
    picks up at 91 rather than starting over — which for an overnight job on one
    graphics card is the difference between an inconvenience and a lost night.
    """
    cfg = config or TrackConfig.from_library_config(lib.config)
    tracker = Tracker(cfg)
    plays = plays_to_analyze(lib, film_id=film_id, redo=redo)
    if limit is not None:
        plays = plays[:limit]
    check_can_run(lib, plays, cfg)

    report = Report(dry_run=dry_run)
    for i, play in enumerate(plays):
        try:
            prop = analyze_play(lib, play, tracker, dry_run=dry_run)
        except CutupError as exc:
            # One unreadable film must not end a 150-play overnight pass.
            report.skipped.append((play["id"], str(exc)))
        else:
            report.proposals.append(prop)
            report.cache_hits += int(prop.from_cache)
        if progress is not None:
            progress(i + 1, len(plays))
    return report


def apply_proposal(lib, prop: Proposal, *, start: bool = True,
                   end: bool = True) -> None:
    """Move a play's cut points to what Analyze proposed. A coach's decision.

    Marks the matching sidecar fields confirmed, so a later pass knows not to
    overwrite a boundary somebody already looked at and accepted.
    """
    sets, args = [], []
    if start and prop.new_start is not None:
        sets.append("t_start = ?")
        args.append(prop.new_start)
    if end and prop.new_end is not None:
        sets.append("t_end = ?")
        args.append(prop.new_end)
    if not sets:
        return
    # The play's own source becomes 'analyzed' only if it had nothing better.
    # A hand-tagged play keeps its provenance; a coach confirmed these times
    # either way, and overwriting 'tagged' would lose that.
    args.append(prop.play_id)
    lib.conn.execute(f"UPDATE plays SET {', '.join(sets)} WHERE id = ?", args)
    lib.conn.execute(
        "UPDATE plays SET source = ? WHERE id = ? AND source = 'detected'",
        (ANALYZE_SOURCE, prop.play_id))
    data = sidecar_mod.load(lib.root, prop.play_id)
    if data is not None:
        sidecar_mod.save(lib.root, prop.play_id,
                         sidecar_mod.confirm(data, "boundaries"))
    lib.conn.commit()


def format_report(report: Report, limit: int = 25) -> str:
    """The dry-run report: what would change, per play, with confidence."""
    s = report.summary()
    head = ("Would analyze" if report.dry_run else "Analyzed")
    lines = [
        f"{head} {s['analyzed']} plays "
        f"({s['cache_hits']} reused cached tracking).",
        f"  {s['confident']} boundary changes look solid, "
        f"{s['needs_review']} need a look, "
        f"{s['analyzed'] - s['changed']} unchanged.",
    ]
    if s["skipped"]:
        lines.append(f"  {s['skipped']} skipped (see below).")
    if report.changed:
        lines.append("")
        lines.append(f"{'play':>6}  {'start':>16}  {'end':>16}  conf  note")
        for p in (report.review + report.confident)[:limit]:
            start = (f"{p.old_start:.2f} -> {p.new_start:.2f}"
                     if p.start_shift is not None and abs(p.start_shift) >= MIN_SHIFT_S
                     else "unchanged")
            fin = (f"{p.old_end:.2f} -> {p.new_end:.2f}"
                   if p.end_shift is not None and abs(p.end_shift) >= MIN_SHIFT_S
                   else "unchanged")
            flag = "review" if p.needs_review else ""
            lines.append(f"{p.play_no or p.play_id:>6}  {start:>16}  {fin:>16}  "
                         f"{p.snap_confidence:.2f}  {flag}")
        if len(report.changed) > limit:
            lines.append(f"  … and {len(report.changed) - limit} more.")
    unchanged = [p for p in report.proposals if not p.changes and p.snap_s is None]
    if unchanged:
        lines.append("")
        lines.append(f"{len(unchanged)} plays kept their own cut points:")
        reasons: dict[str, int] = {}
        for p in unchanged:
            reasons[p.reason] = reasons.get(p.reason, 0) + 1
        for reason, n in sorted(reasons.items(), key=lambda kv: -kv[1]):
            lines.append(f"  {n:>4}  {reason}")
    for play_id, why in report.skipped[:limit]:
        lines.append(f"  skipped play {play_id}: {why}")
    if report.dry_run:
        lines.append("")
        lines.append("Dry run — nothing was written. "
                     "Run without --dry-run to save the analysis.")
    return "\n".join(lines)
