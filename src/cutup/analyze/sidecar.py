"""Per-play Analyze results: one JSON file per play, inside the library.

The handoff put these next to each exported clip. They live in the library
instead, because clips are *output*: a coach picks any folder at export time,
deletes them to reclaim space, and re-cuts whenever the trim changes. Analysis
costs GPU-hours, so tying it to a file that is routinely thrown away would mean
re-running it for nothing — and it would not travel when the library moves
between machines, which PLAN §3.5 requires. The play row is the durable thing,
so the sidecar is keyed to the play.

Headline values are *also* written onto the play as tags with
``source='analyzed'`` (see :mod:`cutup.analyze`), which is what puts them in the
scout sheet and the Chart panel. This file holds the full detail behind them —
per-feature confidences, the tracks file, what a coach has confirmed.
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

SCHEMA_VERSION = 1
FOLDER = "analyze"

#: Fields a coach can confirm. Confirming is what promotes a suggestion to fact,
#: so the set is fixed here rather than inferred from whatever was detected.
#: ``boundaries`` covers the snap and play-end times together: a coach accepts a
#: clip's in and out points as a pair, not one end at a time.
CONFIRMABLE = ("boundaries", "hash", "yard_line", "odk", "formation")


def folder_for(library_root: Path) -> Path:
    return Path(library_root) / FOLDER


def path_for(library_root: Path, play_id: int) -> Path:
    """Where this play's sidecar lives. One file per play, named by its id."""
    return folder_for(library_root) / f"{play_id}.json"


def blank(play_id: int, source_video: str = "") -> dict:
    """A fresh sidecar with every field present and empty.

    Every key exists from the start so a reader never has to guess whether a
    missing field means "not analyzed" or "analyzed and found nothing" — the
    distinction is carried by the value being None versus set.
    """
    return {
        "schema_version": SCHEMA_VERSION,
        "clip_id": str(play_id),
        "source_video": source_video,
        "analyzed_at": "",
        "snap": {"time_s": None, "confidence": None, "method": "motion"},
        "play_end": {"time_s": None, "confidence": None},
        "field": {"hash": None, "yard_line": None, "confidence": None},
        "odk": {"value": None, "offense_color": None, "direction": None,
                "confidence": None},
        "formation_hint": {"receiver_distribution": None, "backfield": None,
                           "confidence": None},
        "practice": {"period": None, "rep_index": None},
        "tracks_file": None,
        "confirmed": {k: False for k in CONFIRMABLE},
    }


def migrate(data: dict) -> dict:
    """Bring a sidecar written by an older version up to the current schema.

    Missing sections are filled from :func:`blank` rather than left absent, so a
    feature added later can read its own keys off an older file without every
    call site defending against None. A file from a *newer* version is returned
    untouched — this build has no business rewriting what it doesn't understand.
    """
    version = data.get("schema_version", 0)
    if version > SCHEMA_VERSION:
        return data

    template = blank(int(data.get("clip_id") or 0), data.get("source_video", ""))
    merged = dict(template)
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(template.get(key), dict):
            section = dict(template[key])
            section.update(value)
            merged[key] = section
        else:
            merged[key] = value
    merged["schema_version"] = SCHEMA_VERSION
    return merged


def load(library_root: Path, play_id: int) -> dict | None:
    """Read a play's sidecar, upgraded to the current schema. None if absent.

    A corrupt file reads as absent rather than raising: a half-written JSON from
    a killed job should mean "analyze this again", not a crash a coach can't act
    on.
    """
    path = path_for(library_root, play_id)
    if not path.exists():
        return None
    try:
        return migrate(json.loads(path.read_text(encoding="utf-8")))
    except (json.JSONDecodeError, UnicodeDecodeError, OSError):
        return None


def save(library_root: Path, play_id: int, data: dict) -> Path:
    """Write a play's sidecar, stamping the time it was analyzed.

    Written to a temporary name and renamed into place, so a job killed
    mid-write leaves either the previous file or none — never a truncated one
    that :func:`load` would have to treat as corrupt.
    """
    path = path_for(library_root, play_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data)
    payload["schema_version"] = SCHEMA_VERSION
    payload["clip_id"] = str(play_id)
    payload["analyzed_at"] = datetime.now().isoformat(timespec="seconds")

    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return path


def confirm(data: dict, field: str, value: bool = True) -> dict:
    """Mark one field as confirmed by a coach. Returns the updated sidecar."""
    if field not in CONFIRMABLE:
        raise KeyError(f"{field!r} is not a confirmable field; "
                       f"expected one of {', '.join(CONFIRMABLE)}")
    out = dict(data)
    out["confirmed"] = {**out.get("confirmed", {}), field: bool(value)}
    return out


def analyzed_play_ids(library_root: Path) -> list[int]:
    """Plays that already have a sidecar — what a resumed job can skip."""
    folder = folder_for(library_root)
    if not folder.is_dir():
        return []
    ids = []
    for f in folder.glob("*.json"):
        try:
            ids.append(int(f.stem))
        except ValueError:
            continue           # not one of ours; leave it alone
    return sorted(ids)
