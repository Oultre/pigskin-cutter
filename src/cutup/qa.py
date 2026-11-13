"""QA / sanity checks and the exceptions report (PLAN §2C.5).

Silent failure is the main risk in the whole project — an unattended batch run
that quietly drops a play produces a gap you don't notice until February. So a
batch run yields *"2,400 clips plus 60 flagged for a look,"* not *"trust me."*
These are the checks that don't need OCR yet; clock-monotonicity and the
OCR-vs-PBP cross-check arrive with the OCR reader.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

# A college game runs ~120-190 total snaps across both teams.
EXPECTED_TOTAL = (80, 220)

#: Play types that appear in an official play-by-play but routinely do *not*
#: appear as plays on film. Special teams because coaches copies usually cut
#: scrimmage downs only; dead-ball penalties because there was no snap to cut.
#: Only the play-by-play side is classified with these — the film side's
#: ``play_type`` comes from whatever produced it (Hudl writes "Run", "KO Rec"),
#: and guessing a shared vocabulary across the two is how a cross-check starts
#: inventing agreement it hasn't got.
NON_SNAP_PBP_TYPES = frozenset(
    {"kickoff", "extra_point", "punt", "field_goal", "penalty"})


@dataclass
class Finding:
    severity: str      # "error" | "warn" | "info"
    category: str
    message: str
    play_no: int | None = None


@dataclass
class QAReport:
    film_id: int
    stats: dict = field(default_factory=dict)
    findings: list[Finding] = field(default_factory=list)

    @property
    def counts(self) -> dict:
        return dict(Counter(f.severity for f in self.findings))

    def to_dict(self) -> dict:
        return {
            "film_id": self.film_id,
            "stats": self.stats,
            "counts": self.counts,
            "findings": [vars(f) for f in self.findings],
        }


def _tags(conn, play_id):
    return {r["key"]: r["value"] for r in conn.execute(
        "SELECT key, value FROM tags WHERE play_id = ?", (play_id,)).fetchall()}


def check_film(conn, film_id: int, *, confidence_floor: float = 0.8,
               expected_total: tuple[int, int] = EXPECTED_TOTAL) -> QAReport:
    """Run the sanity checks over one film's plays."""
    rows = conn.execute(
        "SELECT id, play_no, t_start, t_end, source, confidence FROM plays "
        "WHERE film_id = ? ORDER BY play_no", (film_id,)
    ).fetchall()
    report = QAReport(film_id=film_id)

    # An imported play-by-play lands in this same table (source='pbp'), so a
    # film can hold two populations at once: the plays that exist on film, and
    # the official list of what happened. Counting them together would double
    # the play count and make every play number look duplicated, so the checks
    # that are about "how many plays are there" run over the film population.
    pbp_rows = [r for r in rows if r["source"] == "pbp"]
    film_rows = [r for r in rows if r["source"] != "pbp"]
    subject = film_rows or pbp_rows      # pbp-only film: those *are* the plays
    report.stats["plays"] = len(subject)
    if pbp_rows and film_rows:
        report.stats["pbp_plays"] = len(pbp_rows)

    # 1. play-count sanity
    lo, hi = expected_total
    if subject and not (lo <= len(subject) <= hi):
        report.findings.append(Finding(
            "warn", "play-count",
            f"{len(subject)} plays is outside the expected {lo}-{hi}; a game may be "
            "over- or under-counted."))

    # 2. untimed plays (can't be cut yet)
    untimed = [r for r in rows if r["t_start"] is None or r["t_end"] is None]
    report.stats["untimed"] = len(untimed)
    if untimed:
        report.findings.append(Finding(
            "info", "untimed",
            f"{len(untimed)} play(s) have no cut times (align them before export)."))

    # 3. low-confidence plays (machine-guessed, not confirmed)
    lowconf = [r for r in rows if r["confidence"] < confidence_floor]
    report.stats["low_confidence"] = len(lowconf)
    for r in lowconf:
        report.findings.append(Finding(
            "warn", "low-confidence",
            f"play {r['play_no']}: confidence {r['confidence']:.2f} "
            f"(source {r['source']}) below floor {confidence_floor}.",
            play_no=r["play_no"]))

    # 4. duplicate play numbers
    dupes = [n for n, c in Counter(r["play_no"] for r in subject if r["play_no"] is not None).items() if c > 1]
    for n in dupes:
        report.findings.append(Finding("warn", "duplicate", f"play number {n} appears more than once.", play_no=n))

    # 5. inverted times
    for r in rows:
        if r["t_start"] is not None and r["t_end"] is not None and r["t_end"] <= r["t_start"]:
            report.findings.append(Finding(
                "error", "bad-times",
                f"play {r['play_no']}: end <= start ({r['t_end']} <= {r['t_start']}).",
                play_no=r["play_no"]))

    # 6. down progression within a possession (a missed snap often shows here)
    report.findings.extend(_down_progression(conn, subject))

    # 7. film plays vs the official play-by-play
    report.findings.extend(_pbp_count_check(conn, film_rows, pbp_rows, report.stats))
    return report


def _pbp_count_check(conn, film_rows, pbp_rows, stats) -> list[Finding]:
    """Compare how many plays are on film against how many the PBP lists.

    This is the one check with a genuinely independent second opinion. Every
    other check here reasons about the film's own rows and so cannot notice a
    play that was never detected at all — the failure that leaves a gap you
    find in February. The official list can.

    It is a *count* check, and only that. It cannot tell whether the plays were
    matched to the right rows, and it cannot notice an error that preserves the
    count — a whole film filed under the wrong team still has exactly the right
    number of plays in it.
    """
    if not film_rows or not pbp_rows:
        return []        # nothing to compare against

    ids = [r["id"] for r in pbp_rows]
    types = Counter()
    for chunk in (ids[i:i + 500] for i in range(0, len(ids), 500)):
        q = ",".join("?" * len(chunk))
        for row in conn.execute(
                f"SELECT value FROM tags WHERE key = 'play_type' AND play_id IN ({q})",
                chunk):
            types[row["value"]] += 1
    non_snap = sum(c for t, c in types.items() if t in NON_SNAP_PBP_TYPES)

    expected = len(pbp_rows) - non_snap
    actual = len(film_rows)
    stats["pbp_snap_plays"] = expected
    delta = actual - expected
    if delta == 0:
        return [Finding(
            "info", "pbp-count",
            f"film and play-by-play agree: {actual} scrimmage plays "
            f"({non_snap} special-teams/dead-ball plays in the PBP were not expected "
            "on film).")]

    missing = "more on film than" if delta > 0 else "fewer on film than"
    return [Finding(
        "warn", "pbp-count",
        f"{actual} plays on film but {expected} expected from the play-by-play "
        f"({abs(delta)} {missing} the official list). The PBP has {len(pbp_rows)} rows, "
        f"{non_snap} of them special-teams or dead-ball plays that coaches film "
        "usually omits. Check the ends of the film and any long gap before "
        "trusting the cut.")]


def _down_progression(conn, rows) -> list[Finding]:
    findings: list[Finding] = []
    prev = None   # (possession, down)
    for r in rows:
        t = _tags(conn, r["id"])
        poss, down = t.get("possession"), t.get("down")
        if down is None or not str(down).isdigit():
            prev = None
            continue
        down = int(down)
        if prev and prev[0] == poss:
            pd = prev[1]
            # normal: n -> n+1, or reset to 1 (first down / new series)
            if down != 1 and down != pd + 1 and down != pd:
                findings.append(Finding(
                    "info", "down-gap",
                    f"play {r['play_no']}: down {pd} -> {down} in one possession "
                    "(a first down, or a missed snap).",
                    play_no=r["play_no"]))
        prev = (poss, down)
    return findings
