"""Scouting: flatten plays into sheet rows, export them, and read tendencies.

The tag pass already records what a scout needs — down, distance, hash, formation,
personnel, play type — but as EAV tag rows, which is right for filtering and wrong
for reading. A coach studying an opponent wants a **sheet**: one row per play, one
column per field, sortable, editable, exportable to whatever the rest of the staff
uses.

So this is the reporting side of the same data, in three parts:

* :func:`rows_for` flattens plays + tags into ordered dicts.
* :func:`to_csv` / :func:`to_xlsx` write those rows out for Excel or a share drive.
* :func:`tendencies` aggregates them into run/pass splits by down, hash, distance
  and so on — the numbers a coordinator actually game-plans against.

Nothing here writes to the database; the sheet is a view over the plays the tag
pass, importers and alignment already produced. Shares the ``plays``/``tags``
schema with Fat Al and Dawgz Byte (CLAUDE.md), so a column added here is a column
those tools can read.
"""

from __future__ import annotations

import csv
from pathlib import Path

from .errors import CutupError

# The canonical scouting sheet, in the order a coach reads it. Any other tag on a
# play is appended after these, so nothing a coach recorded is silently dropped.
SCOUT_FIELDS = [
    "play_no", "film", "clock", "quarter", "possession",
    "down", "distance", "yard_side", "yard_line", "hash",
    "personnel", "off_form", "play_type", "result", "gain", "first_down",
    "t_start", "t_end", "source", "confidence",
]

# play_type values that are a scrimmage down — the ones tendencies are read from.
RUN_TYPES = ("run",)
PASS_TYPES = ("pass",)

# How the distance column buckets for tendency reporting.
DISTANCE_BUCKETS = (
    ("short", 0, 3),        # 3 or less
    ("medium", 4, 6),
    ("long", 7, 10),
    ("very long", 11, 99),
)


def distance_bucket(distance) -> str | None:
    """Group a distance into short / medium / long, the way a call sheet does."""
    try:
        d = int(float(distance))
    except (TypeError, ValueError):
        return None
    for name, lo, hi in DISTANCE_BUCKETS:
        if lo <= d <= hi:
            return name
    return None


def rows_for(conn, film_id: int | None = None, *, play_ids: list[int] | None = None) -> list[dict]:
    """Flatten plays (and their tags) into scout-sheet rows, in play order.

    Two queries, not one per play. Reading a tag row per play made the sheet
    cost 1 + N round trips — 160 for a single charted game, and growing with the
    library. The tags are fetched in one pass using the same filter, then grouped
    in memory, so a season costs the same two queries a game does.
    """
    where, params = [], []
    if film_id is not None:
        where.append("p.film_id = ?")
        params.append(film_id)
    if play_ids:
        where.append(f"p.id IN ({','.join('?' * len(play_ids))})")
        params.extend(play_ids)
    clause = (" WHERE " + " AND ".join(where)) if where else ""

    plays = conn.execute(
        "SELECT p.id, p.film_id, p.play_no, p.t_start, p.t_end, p.source, p.confidence, "
        "f.label AS film_label, f.path AS film_path "
        "FROM plays p LEFT JOIN films f ON f.id = p.film_id"
        + clause + " ORDER BY p.film_id, p.play_no", params).fetchall()

    # The same filter drives the tag pass, so this never grows a parameter list
    # with the number of plays (SQLite caps bound variables).
    tags_by_play: dict[int, dict] = {}
    for t in conn.execute(
            "SELECT t.play_id, t.key, t.value FROM tags t JOIN plays p ON p.id = t.play_id"
            + clause, params):
        tags_by_play.setdefault(t["play_id"], {})[t["key"]] = t["value"]

    rows = []
    for r in plays:
        row = {
            "id": r["id"],
            "play_no": r["play_no"],
            "film": r["film_label"] or r["film_path"] or "",
            "t_start": r["t_start"],
            "t_end": r["t_end"],
            "source": r["source"],
            "confidence": r["confidence"],
        }
        row.update(tags_by_play.get(r["id"], {}))
        rows.append(row)
    return rows


def columns_for(rows: list[dict]) -> list[str]:
    """Sheet columns: the canonical order first, then anything else recorded."""
    present = {k for row in rows for k in row if k != "id"}
    cols = [c for c in SCOUT_FIELDS if c in present]
    cols += sorted(present - set(cols))
    return cols


# Characters that make Excel, Sheets and LibreOffice treat a cell as a formula
# rather than text. See _defuse.
_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _defuse(value) -> str:
    """Stop a spreadsheet executing a cell it decided was a formula.

    Play-by-play text and formations are scraped off public web pages, and a
    value starting ``=`` (or ``+``, ``-``, ``@``) is run as a formula the moment
    the export is opened — the classic ``=cmd|'/c calc'!A1``. Exporting to Excel
    is the whole point of this module, so the untrusted text has to be neutered
    on the way out.

    A genuine negative number is left alone: ``-7`` yards must stay a number a
    coach can sort and total, and it cannot be a formula.
    """
    if value is None:
        return ""
    text = str(value)
    if text[:1] in _FORMULA_LEAD and not _is_number(text):
        return "'" + text
    return text


def is_formula(value) -> bool:
    """True if a spreadsheet would treat this value as a formula, not text."""
    text = "" if value is None else str(value)
    return bool(text[:1] in _FORMULA_LEAD and not _is_number(text))


def _table(rows: list[dict], *, defuse: bool = True) -> tuple[list[str], list[list]]:
    """Rows as a grid. CSV needs values defused; xlsx marks cells as text instead."""
    cols = columns_for(rows)
    pick = _defuse if defuse else (lambda v: "" if v is None else v)
    return cols, [[pick(row.get(c, "")) for c in cols] for row in rows]


def to_csv(rows: list[dict], path: Path) -> Path:
    """Write the sheet as CSV — opens in Excel, Sheets, or anything else."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cols, body = _table(rows)
    # newline="" per the csv docs, or Excel shows a blank line between rows.
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        w.writerows(body)
    return path


def to_xlsx(rows: list[dict], path: Path) -> Path:
    """Write the sheet as a real .xlsx, with a frozen, filterable header row."""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError as exc:                                  # pragma: no cover
        raise CutupError(
            "Excel export needs openpyxl. Export to CSV instead — it opens in "
            "Excel just the same."
        ) from exc

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Values go in unchanged; a cell that would be read as a formula is forced to
    # text instead, which beats CSV's apostrophe trick because nothing shows up
    # in the cell. Same protection, no cosmetic damage.
    cols, body = _table(rows, defuse=False)
    wb = Workbook()
    ws = wb.active
    ws.title = "Scout sheet"
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True)
    for line in body:
        row_no = ws.max_row + 1
        ws.append(["" if v is None else v for v in line])
        for col_no, value in enumerate(line, start=1):
            if is_formula(value):
                ws.cell(row=row_no, column=col_no).data_type = "s"
    if cols:
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for i, name in enumerate(cols, start=1):
            width = max(len(str(name)), *(len(str(r[i - 1])) for r in body)) if body else len(str(name))
            ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = min(max(width + 2, 8), 40)
    wb.save(path)
    return path


# -- tendencies ------------------------------------------------------------


def _kind(row: dict) -> str | None:
    """Classify a play as run/pass for tendency counting, or None to ignore it."""
    pt = (row.get("play_type") or "").strip().lower()
    if pt in RUN_TYPES:
        return "run"
    if pt in PASS_TYPES:
        return "pass"
    return None


def _dimension_value(row: dict, dimension: str):
    if dimension == "distance":
        return distance_bucket(row.get("distance"))
    v = row.get(dimension)
    if v is None or str(v).strip() == "":
        return None
    return str(v).strip()


def tendencies(rows: list[dict], dimension: str = "down") -> dict:
    """Run/pass split for each value of ``dimension``.

    Only scrimmage snaps count: a punt or a kickoff tells you nothing about what
    an offense likes to call, so those rows are left out of both the numerator and
    the denominator rather than quietly diluting the percentages.
    """
    buckets: dict[str, dict] = {}
    counted = 0
    for row in rows:
        kind = _kind(row)
        if kind is None:
            continue
        value = _dimension_value(row, dimension)
        if value is None:
            continue
        b = buckets.setdefault(value, {"value": value, "run": 0, "pass": 0, "total": 0})
        b[kind] += 1
        b["total"] += 1
        counted += 1

    out = []
    for b in buckets.values():
        total = b["total"]
        b["run_pct"] = round(100 * b["run"] / total) if total else 0
        b["pass_pct"] = round(100 * b["pass"] / total) if total else 0
        out.append(b)

    # Numeric dimensions (down, distance) read best in order; the rest by volume.
    if dimension == "distance":
        order = [name for name, _, _ in DISTANCE_BUCKETS]
        out.sort(key=lambda b: order.index(b["value"]) if b["value"] in order else 99)
    elif all(b["value"].isdigit() for b in out):
        out.sort(key=lambda b: int(b["value"]))
    else:
        out.sort(key=lambda b: -b["total"])

    runs = sum(b["run"] for b in out)
    passes = sum(b["pass"] for b in out)
    return {
        "dimension": dimension,
        "buckets": out,
        "plays": counted,
        "run": runs,
        "pass": passes,
        "run_pct": round(100 * runs / counted) if counted else 0,
        "pass_pct": round(100 * passes / counted) if counted else 0,
    }


TENDENCY_DIMENSIONS = ("down", "distance", "hash", "off_form", "personnel", "quarter", "possession")
