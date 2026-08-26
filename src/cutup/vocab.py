"""Suggested values for the charting fields.

Two kinds of field, and they want different treatment:

* **Closed sets** — down, hash, play type, personnel. There are only ever a
  handful of right answers, so these get buttons, not a text box. That is not
  only faster; it's the fix for a real trap. Tendencies count a snap as run or
  pass only when ``play_type`` reads exactly that, so a coach who typed "rush"
  silently vanished from their own percentages. A button can't be misspelled.

* **Open sets** — formation, play name, coverage. Every staff has its own words
  for these, so nothing can be prescribed. These get autocomplete instead:
  a short seed list of terminology that's common to the sport, plus **whatever
  this library has actually been charted with**, most-used first. After a game
  or two the suggestions are the coordinator's own vocabulary rather than ours,
  which is what CLAUDE.md asks for.

The seeds are ordinary football terms, deliberately generic — no playbook data
set is bundled, and none is downloaded.
"""

from __future__ import annotations

# Fields with a fixed set of answers. Rendered as buttons; order is display order.
CLOSED = {
    "down": ["1", "2", "3", "4"],
    "hash": ["L", "M", "R"],
    "play_type": ["run", "pass", "punt", "field_goal", "kickoff", "penalty", "kneel"],
    "personnel": ["10", "11", "12", "13", "20", "21", "22"],
    "result": ["complete", "incomplete", "rush", "touchdown", "interception",
               "fumble", "sack", "first_down"],
    "play_direction": ["left", "middle", "right"],
}

# Starting suggestions for the open fields. A coach's own words overtake these
# as soon as they've charted anything.
SEEDS = {
    "off_form": [
        "Trips", "Trey", "Bunch", "Twins", "Doubles", "Empty", "Ace", "Deuce",
        "I-Form", "Offset I", "Singleback", "Shotgun", "Pistol", "Wildcat",
        "Jumbo", "Wing", "Slot", "Spread",
    ],
    "def_form": [
        "4-3", "3-4", "4-2-5", "3-3-5", "Nickel", "Dime", "Bear", "Okie",
        "Cover 0", "Cover 1", "Cover 2", "Cover 3", "Cover 4", "Quarters",
        "Man", "Zone",
    ],
    "off_play": [
        "Inside Zone", "Outside Zone", "Power", "Counter", "Trap", "Draw",
        "Sweep", "Toss", "Dive", "Iso", "Slant", "Screen", "Post", "Curl",
        "Dig", "Out", "Go", "Fade", "Wheel", "Mesh", "Stick", "Smash",
        "Flood", "Play Action", "Bootleg", "Rollout", "RPO",
    ],
    "coverage": ["Cover 0", "Cover 1", "Cover 2", "Cover 3", "Cover 4",
                 "Cover 6", "Man", "Zone", "Match"],
}

# Everything worth offering suggestions for.
FIELDS = sorted(set(CLOSED) | set(SEEDS))


def learned(conn, key: str, limit: int = 60) -> list[str]:
    """Values this library has actually been charted with, most-used first."""
    rows = conn.execute(
        "SELECT value, COUNT(*) AS n FROM tags "
        "WHERE key = ? AND value IS NOT NULL AND TRIM(value) <> '' "
        "GROUP BY value ORDER BY n DESC, value LIMIT ?", (key, limit)).fetchall()
    return [r["value"] for r in rows]


def suggestions(conn, key: str, limit: int = 60) -> dict:
    """Everything worth offering for ``key``.

    A coach's own values lead — they're what this staff actually says — with the
    generic seeds following as a fallback for a fresh library. ``closed`` tells
    the UI whether to draw buttons or a text box with autocomplete.
    """
    used = learned(conn, key, limit)
    seen = {v.casefold() for v in used}
    extra = [v for v in SEEDS.get(key, []) if v.casefold() not in seen]

    if key in CLOSED:
        # A closed field shows its full set in a fixed order, plus anything
        # already recorded that falls outside it (imported data, older charting)
        # so nothing existing becomes invisible.
        known = {v.casefold() for v in CLOSED[key]}
        return {"key": key, "closed": True,
                "values": CLOSED[key] + [v for v in used if v.casefold() not in known]}
    return {"key": key, "closed": False, "values": used + extra}
