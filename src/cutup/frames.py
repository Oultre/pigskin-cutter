"""Pull a single frame out of a film.

Two callers want this and want it slightly differently: the play grid needs small
cached poster frames (a contact sheet), and the scout logger needs a full-size
snapshot of whatever frame the coach is looking at, saved somewhere permanent.
Same ffmpeg call either way, so it lives here once.

Seeking is done with ``-ss`` *before* ``-i`` — the fast path. That lands on the
nearest keyframe rather than the exact frame, which is right for a poster image
and close enough for a scout snapshot; the clip cutter does its own accurate
seeking when frame precision actually matters (see `render.py`).
"""

from __future__ import annotations

import subprocess
from pathlib import Path


def grab_frame(ffmpeg: str, film: Path, t: float, out: Path,
               *, width: int | None = None, nudge: float = 0.0) -> bool:
    """Write the frame at ``t`` seconds to ``out``. True if a file was produced.

    ``nudge`` shifts the grab slightly later — a hair into a play reads better
    than its exact first frame, which often catches the previous whistle.
    ``width`` scales the output, keeping aspect (height rounded to even).
    """
    out.parent.mkdir(parents=True, exist_ok=True)
    ts = max(float(t) + nudge, 0.0)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
           "-ss", f"{ts:.3f}", "-i", str(film), "-frames:v", "1"]
    if width:
        cmd += ["-vf", f"scale={width}:-2"]
    cmd.append(str(out))
    subprocess.run(cmd, capture_output=True, check=False)
    return out.exists()


def snapshot_name(film_id: int, t: float) -> str:
    """A stable, sortable filename for a snapshot at a given spot in a film.

    Named by timestamp rather than play id so re-logging the same moment
    overwrites instead of littering, and so the folder sorts in film order.
    """
    t = max(float(t), 0.0)
    return f"film{film_id}_{int(t // 60):04d}m{t % 60:06.3f}s.jpg"
