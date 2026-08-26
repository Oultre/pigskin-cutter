"""Build the next scouting entry from the one before it.

Charting a game by hand is mostly re-typing what you just typed. The quarter
hasn't changed, the drive hasn't changed, the same team still has the ball — and
the down and distance follow from the last play by arithmetic, not observation.

So one keypress can produce a nearly-complete row: carry the context forward,
work out the new down and distance, default the rest, and leave the coach to
enter only what actually varies (formation, play, result).

**Everything here is inference, and it says so.** Per CLAUDE.md, nothing derived
is silently trusted: these tags are written with ``source='derived'`` and a
confidence below 1.0, so they're visibly guesses in the grid and excludable with
`--confirmed-only`. The moment a coach touches a value it becomes ``tagged`` at
full confidence, through the ordinary edit path.

The rule this module refuses to break: **when the next state can't be known, it
returns nothing rather than a plausible guess.** A wrong 2nd & 6 that looks
confident is worse than a blank a coach fills in.
"""

from __future__ import annotations

# Context that almost always survives from one snap to the next.
CARRY_FORWARD = ("quarter", "possession", "drive")

# Values worth pre-filling because one answer dominates. Personnel is 11 on the
# large majority of modern snaps; everything else varies too much to assume.
SCOUT_DEFAULTS = {"personnel": "11"}

# Confidence for a value this module worked out rather than observed.
DERIVED_CONFIDENCE = 0.6
DERIVED_SOURCE = "derived"

# Results after which possession changes or the series restarts, so the next
# snap's down and distance do not follow from this one.
POSSESSION_ENDING = ("touchdown", "interception", "fumble", "safety")


def _int(value):
    try:
        return int(float(str(value).strip()))
    except (TypeError, ValueError):
        return None


def next_down_distance(prev: dict) -> tuple[int, int] | None:
    """Down and distance for the snap after ``prev``, or None if unknowable.

    The ordinary case is arithmetic: gain the distance and it's 1st & 10, fall
    short and it's the next down for what's left. Everything that changes
    possession — a score, a turnover, failing on fourth — is deliberately *not*
    guessed, because the next snap belongs to the other team.
    """
    down = _int(prev.get("down"))
    dist = _int(prev.get("distance"))
    gain = _int(prev.get("gain"))
    result = (prev.get("result") or "").strip().lower()
    play_type = (prev.get("play_type") or "").strip().lower()

    if result in POSSESSION_ENDING:
        return None
    if play_type in ("punt", "kickoff", "field_goal", "extra_point"):
        return None
    if down is None or dist is None:
        return None
    if gain is None:
        # A snap was charted but its yardage wasn't. The down did advance, but by
        # how much is unknown, so only report it when there's a down left to give.
        return None

    if gain >= dist:
        return (1, 10)
    if down >= 4:
        return None                      # turnover on downs; the other team is up
    remaining = dist - gain
    return (down + 1, max(remaining, 1))


def new_entry_tags(prev: dict | None) -> tuple[dict, dict]:
    """Tags for a fresh entry, split into (derived, defaulted).

    Both halves are written at less than full confidence; they are returned
    separately only so a caller can describe what came from where.
    """
    derived: dict[str, str] = {}
    if prev:
        for key in CARRY_FORWARD:
            value = prev.get(key)
            if value not in (None, ""):
                derived[key] = str(value)
        dd = next_down_distance(prev)
        if dd is not None:
            derived["down"], derived["distance"] = str(dd[0]), str(dd[1])

    defaults = {k: v for k, v in SCOUT_DEFAULTS.items() if k not in derived}
    return derived, defaults


def describe(derived: dict, defaults: dict) -> str:
    """A short line for the UI saying what was filled in and why."""
    bits = []
    if "down" in derived:
        bits.append(f"{derived['down']} & {derived.get('distance', '?')} (from the last play)")
    carried = [k for k in CARRY_FORWARD if k in derived]
    if carried:
        bits.append("carried " + ", ".join(carried))
    if defaults:
        bits.append("default " + ", ".join(f"{k} {v}" for k, v in defaults.items()))
    return " · ".join(bits) if bits else "new entry"
