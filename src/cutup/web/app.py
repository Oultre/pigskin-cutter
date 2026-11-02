"""FastAPI application factory.

Design notes:
  * A fresh :class:`Library` (and thus SQLite connection) is opened per request
    and closed after. SQLite connections are not safe to share across the worker
    threads uvicorn uses for sync endpoints, and per-request open is trivially
    cheap for a localhost single-user tool.
  * Errors from the engine (:class:`CutupError`) become clean 400s with the same
    legible message the CLI prints — never a stack trace to the browser.
  * The built front end (if present under ``web/static``) is served at ``/``.
    Until it exists, ``/`` returns a small status page.
"""

from __future__ import annotations

import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .. import (
    db,
    ffmpeg as ffmpeg_mod,
    films as films_mod,
    filters as filters_mod,
    frames as frames_mod,
    presets as presets_mod,
    render as render_mod,
    scout as scout_mod,
    scoutlog as scoutlog_mod,
    sizes as sizes_mod,
    vocab as vocab_mod,
)
from ..analyze.tracking import TrackConfig
from ..ingest import pbp as pbp_mod
from ..errors import CutupError
from ..library import Library
from ..models import SOURCE_TYPES
from ..paths import resolve_film_path

STATIC_DIR = Path(__file__).parent / "static"


# -- request bodies --------------------------------------------------------


class PlayPatch(BaseModel):
    t_start: Optional[float] = None
    t_end: Optional[float] = None
    tags: Optional[dict[str, str]] = None


class PresetBody(BaseModel):
    name: str
    filter: dict = {}
    output: dict = {}


class FilmBody(BaseModel):
    path: str
    label: Optional[str] = None
    source_type: str = "broadcast"


class FilmImport(BaseModel):
    src: str                              # absolute path to a film anywhere on disk
    label: Optional[str] = None
    source_type: str = "broadcast"


class ConfigUpdate(BaseModel):
    clips_dir: Optional[str] = None
    reels_dir: Optional[str] = None
    pre_roll: Optional[float] = None
    post_roll: Optional[float] = None
    # Analyze pass. An allowlist, like the rest of this model: a POST must not
    # be able to reach config keys the Settings page doesn't offer.
    analyze_model: Optional[str] = None
    analyze_fps: Optional[float] = None
    analyze_conf: Optional[float] = None
    analyze_imgsz: Optional[int] = None
    analyze_device: Optional[str] = None
    analyze_snap: Optional[bool] = None
    analyze_field: Optional[bool] = None
    analyze_odk: Optional[bool] = None
    analyze_formation: Optional[bool] = None
    analyze_practice: Optional[bool] = None


#: Config values where an empty string means "back to the default", because the
#: default is a folder the app picks. Scoped deliberately: blanking a *setting*
#: like the model size is a typo, not a request to store None and fail later.
CLEARABLE_CONFIG = frozenset({"clips_dir", "reels_dir"})


class LibrarySwitch(BaseModel):
    path: str


class PresetImport(BaseModel):
    presets: list[dict] = []
    overwrite: bool = True


class AlignRequest(BaseModel):
    film_id: int
    package: str = "rmac-2024"
    start: float = 0.0
    end: Optional[float] = None


class DetectRequest(BaseModel):
    film_id: int
    threshold: float = 0.4
    start: float = 0.0
    end: Optional[float] = None
    min_len: float = 2.5
    max_len: float = 45.0


class VerifyRequest(BaseModel):
    film_id: int


class ReelRequest(BaseModel):
    out: Optional[str] = None            # output file; defaults to <library>/reels/…
    where: list[str] = []
    film: Optional[int] = None
    source: Optional[str] = None
    min_confidence: Optional[float] = None
    confirmed_only: bool = False
    play_ids: Optional[list[int]] = None  # explicit selection (from the grid) wins over the filter
    title: Optional[str] = None
    label: bool = False
    size: Optional[str] = None


class PBPImport(BaseModel):
    film_id: int
    source: str                 # box-score URL or a server-side .html path
    refetch: bool = False
    dry_run: bool = True


class NFLPBPImport(BaseModel):
    film_id: int
    game_id: str                # e.g. 2024_01_BAL_KC
    season: Optional[int] = None
    refetch: bool = False


class MatchPlaysRequest(BaseModel):
    film_id: int
    offset: int = 0
    skip_special: bool = False
    dry_run: bool = True


class ChartPlay(BaseModel):
    film_id: int
    t_start: float
    t_end: Optional[float] = None
    tags: dict[str, str] = {}         # what the coach actually entered
    snapshot: bool = True             # grab the frame too


class ChartPrefill(BaseModel):
    play_id: int
    dry_run: bool = False


class SnapshotRequest(BaseModel):
    film_id: int
    t: float                          # video seconds of the frame to grab
    play_id: Optional[int] = None     # pin it to this play, if there is one


class ScoutExport(BaseModel):
    film_id: Optional[int] = None
    format: str = "csv"               # csv | xlsx
    folder: Optional[str] = None      # default: <library>/exports
    name: Optional[str] = None


class PlayCreate(BaseModel):
    film_id: int
    t_start: float
    t_end: float
    play_no: Optional[int] = None       # auto-assigned (next for the film) if omitted
    tags: dict[str, str] = {}
    source: str = "tagged"
    confidence: float = 1.0


class ExportRequest(BaseModel):
    out: str
    where: list[str] = []
    film: Optional[int] = None
    source: Optional[str] = None
    min_confidence: Optional[float] = None
    confirmed_only: bool = False
    pre: Optional[float] = None
    post: Optional[float] = None
    accurate: bool = False
    encoder: Optional[str] = None
    logo: Optional[str] = None
    logo_position: Optional[str] = None
    logo_scale: Optional[float] = None
    no_logo: bool = False
    size: Optional[str] = None       # social/output size key (see cutup.sizes)
    dry_run: bool = True


# -- helpers ---------------------------------------------------------------


def _tags(conn, play_id: int) -> dict:
    rows = conn.execute(
        "SELECT key, value FROM tags WHERE play_id = ? ORDER BY key", (play_id,)
    ).fetchall()
    return {r["key"]: r["value"] for r in rows}


# Which fields carry "how far along" for each kind of job, as (done, total).
_PROGRESS_FIELDS = {
    "align": ("frames", "total"),
    "detect": ("processed", "total"),
    "verify": ("done", "total"),
    "reel": ("done", "total"),
    "import": ("done", "total"),
}


# Analyze is GPU-bound and runs for hours; every other job is ffmpeg-bound and
# measured in seconds or minutes. They schedule as two independent slots, so an
# overnight Analyze pass can't hold up a thirty-second verification — and a coach
# starting one isn't silently blocked by the other.
LONG_RUNNING_KINDS = frozenset({"analyze"})

_JOB_LABELS = {
    "align": "Auto-align", "detect": "Scene detect", "verify": "Verification",
    "reel": "A reel build", "import": "A film import",
    "nflpbp": "An NFL play-by-play import", "analyze": "The Analyze pass",
}


def job_slot(kind: str) -> str:
    """Which scheduling slot a job competes for."""
    return "long" if kind in LONG_RUNNING_KINDS else "short"


def running_in_slot(jobs: dict, kind: str) -> dict | None:
    """A running job that would collide with starting ``kind``, if there is one."""
    slot = job_slot(kind)
    for job in jobs.values():
        if job.get("status") == "running" and job_slot(job.get("kind", "")) == slot:
            return job
    return None


def busy_message(job: dict) -> str:
    """Say what is actually running. "A job is already running" told a coach
    nothing about what to wait for or how long."""
    label = _JOB_LABELS.get(job.get("kind", ""), "Another job")
    eta = job.get("eta")
    tail = f" ({eta})" if eta else ""
    return f"{label} is still running{tail}. Let it finish, then try again."


def _human_eta(secs: float) -> str:
    """Round an estimate to something a coach can act on, never false precision."""
    if secs < 45:
        return "under a minute left"
    mins = secs / 60
    if mins < 1.5:
        return "about a minute left"
    if mins < 60:
        return f"about {round(mins)} minutes left"
    return f"about {secs / 3600:.1f} hours left"


def _with_eta(job: dict) -> dict:
    """Attach a remaining-time estimate, measured from the job's own pace.

    Only once a job has actually done some work and run long enough to have a
    steady rate: an estimate extrapolated from the first half-second is noise,
    and a confidently wrong "2 seconds left" is worse than saying nothing.
    """
    if job.get("status") != "running":
        return job
    fields = _PROGRESS_FIELDS.get(job.get("kind"))
    if not fields:
        return job
    done = float(job.get(fields[0]) or 0)
    total = float(job.get(fields[1]) or 0)
    if done <= 0 or total <= 0:
        return job
    try:
        elapsed = (datetime.now() - datetime.fromisoformat(job["started"])).total_seconds()
    except (KeyError, TypeError, ValueError):
        return job
    if elapsed < 5:
        return job
    frac = min(done / total, 1.0)
    if frac >= 1.0:
        return job
    out = dict(job)
    remaining = elapsed / frac - elapsed
    out["eta_seconds"] = round(remaining)
    out["eta"] = _human_eta(remaining)
    return out


def _serialize_play(conn, row) -> dict:
    return {
        "id": row["id"],
        "film_id": row["film_id"],
        "play_no": row["play_no"],
        "t_start": row["t_start"],
        "t_end": row["t_end"],
        "source": row["source"],
        "confidence": row["confidence"],
        "film_label": row["film_label"] if "film_label" in row.keys() else None,
        "tags": _tags(conn, row["id"]),
    }


def _align_job(root: Path, job_id: str, jobs: dict, film_id: int,
               package: str, start: float, end: float | None) -> None:
    """Scan the film's score bug, align the PBP plays, write cut times.

    Runs in its own thread with its own Library connection; posts progress into
    the shared ``jobs`` dict for the UI to poll.
    """
    from .. import align as align_mod
    from ..ocr import scan as scan_mod
    from ..ocr.scan import load_bundled_glyphs, load_bundled_template, scan_clockmap

    job = jobs[job_id]
    lib = None
    try:
        lib = Library.open(root)
        row = lib.conn.execute("SELECT path, duration FROM films WHERE id = ?", (film_id,)).fetchone()
        video = resolve_film_path(lib.root, row["path"])
        ffmpeg = ffmpeg_mod.resolve_ffmpeg(lib.config)
        ffprobe = ffmpeg_mod.resolve_ffprobe(lib.config)

        # Auto-match the broadcast's score-bug template (top bar, bottom bar, …)
        # so the coach never has to know which one to pick.
        job.update(phase="matching", message="Finding the right clock reader for this broadcast…")
        package = scan_mod.pick_package(ffmpeg, video, row["duration"])
        if package is None:
            job.update(status="failed", phase="done",
                       message="Couldn't read this broadcast's game clock with any built-in reader — "
                               "its score bug may be a style we haven't calibrated yet. You can tag "
                               "the plays by hand instead.")
            return
        template = load_bundled_template(package)
        glyphs = load_bundled_glyphs(package)
        who = template.broadcaster or package

        job.update(phase="scanning", message=f"Reading the {who} score bug…")

        def progress(frames, samples):
            job.update(frames=frames, samples=samples)

        cm, playclock, stats = scan_clockmap(
            ffmpeg, ffprobe, video, template, glyphs, start=start, end=end, progress=progress)

        if not cm.quarters:
            job.update(status="failed", phase="done",
                       message="No game clock/quarter could be read — this film may not have a "
                               "visible clock. Tag its plays by hand instead.")
            return

        job.update(phase="aligning", message="Placing plays on the timeline…")
        rows = lib.conn.execute(
            "SELECT id, play_no FROM plays WHERE film_id = ? AND source = 'pbp' ORDER BY play_no",
            (film_id,)).fetchall()
        if not rows:
            job.update(status="failed", phase="done",
                       message="No play-by-play plays on this film. Import the PBP first.")
            return
        plays, id_by_no = [], {}
        for r in rows:
            id_by_no[r["play_no"]] = r["id"]
            t = _tags(lib.conn, r["id"])
            plays.append(align_mod.AlignPlay(
                play_no=r["play_no"],
                quarter=int(t["quarter"]) if t.get("quarter") else None,
                drive=int(t["drive"]) if t.get("drive") else None,
                drive_clock=t.get("drive_clock"),
                play_clock=t.get("clock")))

        placements = align_mod.estimate_snaps(cm, plays)
        align_mod.refine_placements(placements, playclock)
        cut = align_mod.to_cut_times(placements, lib.config.pre_roll, lib.config.post_roll)
        method = {p.play_no: p.method for p in placements}
        for play_no, (ts, te) in cut.items():
            lib.conn.execute("UPDATE plays SET t_start=?, t_end=?, confidence=? WHERE id=?",
                             (ts, te, 0.6, id_by_no[play_no]))
            lib.conn.execute(
                "INSERT INTO tags (play_id, key, value, source, confidence) "
                "VALUES (?, 'align', ?, 'detected', 0.6) "
                "ON CONFLICT(play_id, key) DO UPDATE SET value=excluded.value",
                (id_by_no[play_no], method.get(play_no, "drive_map")))
        lib.conn.commit()
        refined = sum(1 for p in placements if p.method == "refined")
        job.update(status="done", phase="done", placed=len(cut), refined=refined,
                   message=f"Aligned {len(cut)} plays ({refined} snap-refined).")
    except Exception as exc:  # keep the job legible, never crash the server
        job.update(status="failed", phase="done", message=str(exc))
    finally:
        job["finished"] = datetime.now().isoformat(timespec="seconds")
        if lib is not None:
            lib.close()


def _detect_job(root: Path, job_id: str, jobs: dict, req: "DetectRequest") -> None:
    """Find plays by scene cuts (All-22 / coaches film) and insert them."""
    from .. import scenedetect as sd

    job = jobs[job_id]
    lib = None
    try:
        lib = Library.open(root)
        row = lib.conn.execute("SELECT path, duration FROM films WHERE id = ?", (req.film_id,)).fetchone()
        video = resolve_film_path(lib.root, row["path"])
        ffmpeg = ffmpeg_mod.resolve_ffmpeg(lib.config)
        job.update(phase="scanning", message="Looking for camera cuts…")

        def progress(secs):
            job.update(processed=round(secs, 1))

        cuts = sd.scene_cuts(ffmpeg, video, threshold=req.threshold,
                             start=req.start, end=req.end, progress=progress)
        segments = sd.cuts_to_segments(
            cuts, start=req.start, duration=req.end or row["duration"],
            min_len=req.min_len, max_len=req.max_len)
        if not segments:
            job.update(status="failed", phase="done",
                       message="No plays found. Try a lower sensitivity, or this film may not be "
                               "cut play-to-play (broadcast? use the game-clock option instead).")
            return

        nxt = lib.conn.execute(
            "SELECT COALESCE(MAX(play_no), 0) AS m FROM plays WHERE film_id = ?", (req.film_id,)
        ).fetchone()["m"]
        for i, (ts, te) in enumerate(segments, start=1):
            lib.conn.execute(
                "INSERT INTO plays (film_id, play_no, t_start, t_end, source, confidence) "
                "VALUES (?,?,?,?, 'detected', 0.5)", (req.film_id, nxt + i, ts, te))
        lib.conn.commit()
        job.update(status="done", phase="done", placed=len(segments),
                   message=f"Found {len(segments)} plays from scene cuts.")
    except Exception as exc:
        job.update(status="failed", phase="done", message=str(exc))
    finally:
        job["finished"] = datetime.now().isoformat(timespec="seconds")
        if lib is not None:
            lib.close()


def _nfl_pbp_job(root: Path, job_id: str, jobs: dict, req: "NFLPBPImport") -> None:
    """Import an NFL game's play-by-play, downloading the season file if needed.

    A job rather than a plain request because the first game of a season pulls an
    ~18 MB file that can take a couple of minutes; every later game in that season
    is served from the cache.
    """
    from ..ingest import pbp_nfl as pbp_nfl_mod

    job = jobs[job_id]
    lib = None
    try:
        lib = Library.open(root)
        season = req.season
        if season is None:
            head = req.game_id.split("_", 1)[0]
            if not head.isdigit():
                raise CutupError(f"Can't read a season from {req.game_id!r}.")
            season = int(head)

        cache = lib.root / "cache"
        if not pbp_nfl_mod.season_is_cached(season, cache):
            job.update(phase="downloading",
                       message=f"Downloading the {season} play-by-play (about 18 MB) — "
                               "this happens once per season.")
        else:
            job.update(phase="reading", message="Reading the play-by-play…")

        parsed = pbp_nfl_mod.parse_game(season, req.game_id, cache, refetch=req.refetch)
        job.update(phase="saving", message=f"Saving {parsed.count} plays…")
        pbp_mod.to_plays(lib.conn, req.film_id, parsed)
        lib.conn.commit()

        note = (" " + " ".join(parsed.warnings)) if parsed.warnings else ""
        job.update(status="done", phase="done", placed=parsed.count,
                   teams=parsed.teams,
                   message=f"Imported {parsed.count} plays for {req.game_id}."
                           f" Now run Auto Detect to place them on the film.{note}")
    except Exception as exc:
        job.update(status="failed", phase="done", message=str(exc))
    finally:
        job["finished"] = datetime.now().isoformat(timespec="seconds")
        if lib is not None:
            lib.close()


def _verify_job(root: Path, job_id: str, jobs: dict, film_id: int) -> None:
    """Check each placed play's down & distance against the video, in a thread."""
    from .. import verify as verify_mod
    from ..ocr import scan as scan_mod
    from ..ocr.scan import load_bundled_glyphs, load_bundled_template

    job = jobs[job_id]
    lib = None
    try:
        lib = Library.open(root)
        row = lib.conn.execute("SELECT path, duration FROM films WHERE id = ?", (film_id,)).fetchone()
        video = resolve_film_path(lib.root, row["path"])
        ffmpeg = ffmpeg_mod.resolve_ffmpeg(lib.config)
        package = scan_mod.pick_package(ffmpeg, video, row["duration"])
        if package is None:
            job.update(status="failed", phase="done",
                       message="Can't read this broadcast's score bug to verify against.")
            return
        template = load_bundled_template(package)
        glyphs = load_bundled_glyphs(package)
        if template.region("down_num") is None:
            job.update(status="failed", phase="done",
                       message="This template can't read down & distance yet, so there's nothing to verify against.")
            return

        rows = lib.conn.execute(
            "SELECT p.id, p.play_no, p.t_start, "
            "(SELECT value FROM tags WHERE play_id=p.id AND key='down') AS dn, "
            "(SELECT value FROM tags WHERE play_id=p.id AND key='distance') AS di "
            "FROM plays p WHERE p.film_id=? AND p.t_start IS NOT NULL "
            "AND p.source IN ('detected','ocr','pbp') ORDER BY p.play_no", (film_id,)
        ).fetchall()
        if not rows:
            job.update(status="failed", phase="done",
                       message="No auto-placed plays to verify. Run Auto-align first.")
            return

        job.update(phase="verifying", total=len(rows), done=0,
                   message=f"Checking {len(rows)} plays against the video…")

        def progress(done, tally):
            job.update(done=done, **tally)

        tally = verify_mod.verify_and_store(lib.conn, ffmpeg, video, template, glyphs, rows, progress)
        lib.conn.commit()
        job.update(status="done", phase="done", message=(
            f"Verified: {tally['match']} match the video, {tally['mismatch']} need review, "
            f"{tally['unread']} couldn't be read."), **tally)
    except Exception as exc:
        job.update(status="failed", phase="done", message=str(exc))
    finally:
        job["finished"] = datetime.now().isoformat(timespec="seconds")
        if lib is not None:
            lib.close()


def _reel_job(root: Path, job_id: str, jobs: dict, req: "ReelRequest", out: Path) -> None:
    """Stitch the selected plays into one reel, in a background thread."""
    from .. import reel as reel_mod
    from ..ingest import probe as probe_mod

    job = jobs[job_id]
    lib = None
    try:
        lib = Library.open(root)
        if req.play_ids:
            placeholders = ",".join("?" for _ in req.play_ids)
            rows = lib.conn.execute(
                f"SELECT p.*, f.path AS film_path, f.label AS film_label, "
                f"f.source_type AS film_source_type FROM plays p JOIN films f ON f.id = p.film_id "
                f"WHERE p.id IN ({placeholders}) ORDER BY p.film_id, p.play_no", req.play_ids
            ).fetchall()
        else:
            predicates = [filters_mod.parse_where(w) for w in req.where]
            query, params = filters_mod.build_query(
                predicates, film_id=req.film, source=req.source,
                min_confidence=req.min_confidence, confirmed_only=req.confirmed_only)
            rows = lib.conn.execute(query, params).fetchall()
        timed = [r for r in rows if r["t_start"] is not None and r["t_end"] is not None]
        if not timed:
            job.update(status="failed", phase="done",
                       message="No timed plays selected — nothing to stitch into a reel.")
            return

        ffmpeg = ffmpeg_mod.resolve_ffmpeg(lib.config)
        ffprobe = ffmpeg_mod.resolve_ffprobe(lib.config)
        size = sizes_mod.get_size(req.size)
        profile = reel_mod.HouseProfile.from_size(size)
        font = reel_mod.find_font()
        warnings = []
        if (req.title or req.label) and not font:
            warnings.append("No font found — building without slate/labels.")

        audio_by_film: dict[str, bool] = {}
        segments = []
        for r in timed:
            film_abs = resolve_film_path(lib.root, r["film_path"])
            key = str(film_abs)
            if key not in audio_by_film:
                audio_by_film[key] = probe_mod.has_audio(ffprobe, film_abs)
            lbl = None
            if req.label and font:
                t = _tags(lib.conn, r["id"])
                dd = f"{t.get('down','')}&{t.get('distance','')}".strip("&")
                lbl = f"#{r['play_no']}  {dd}".strip()
            segments.append(reel_mod.ReelSegment(
                play_no=r["play_no"], film_abs=film_abs,
                t_in=max(r["t_start"] - lib.config.pre_roll, 0.0),
                t_out=r["t_end"] + lib.config.post_roll,
                has_audio=audio_by_film[key], label=lbl))

        job.update(phase="stitching", total=len(segments), done=0,
                   message=f"Normalizing {len(segments)} plays…")

        def progress(done, total):
            job.update(done=done, total=total)

        plan = reel_mod.ReelPlan(segments=segments, profile=profile,
                                 title=req.title if font else None, font=font, warnings=warnings)
        reel_mod.build_reel(ffmpeg, plan, out, progress=progress)
        job.update(status="done", phase="done", output=str(out), count=len(segments),
                   message=f"Reel ready: {len(segments)} plays -> {out.name}",
                   warnings=warnings)
    except Exception as exc:
        job.update(status="failed", phase="done", message=str(exc))
    finally:
        job["finished"] = datetime.now().isoformat(timespec="seconds")
        if lib is not None:
            lib.close()


def _import_film_job(root: Path, job_id: str, jobs: dict, req: "FilmImport") -> None:
    """Copy an external film into the library and register it, in a thread."""
    job = jobs[job_id]
    lib = None
    try:
        lib = Library.open(root)

        def progress(copied, total):
            job.update(done=copied, total=total,
                       message=f"Copying… {copied >> 20} / {total >> 20} MB")

        film_id = films_mod.import_external_film(
            lib, req.src, req.label, req.source_type, progress=progress)
        lib.conn.commit()
        job.update(status="done", phase="done", film_id=film_id,
                   message="Film added to your library.")
    except Exception as exc:
        job.update(status="failed", phase="done", message=str(exc))
    finally:
        job["finished"] = datetime.now().isoformat(timespec="seconds")
        if lib is not None:
            lib.close()


# Names that mean "this machine". Anything else has to be opted into explicitly.
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})


def host_only(header: str) -> str:
    """The hostname from a Host header, without its port. '' if absent."""
    value = (header or "").strip().lower()
    if value.startswith("["):                 # [::1]:8777
        return value.partition("]")[0].lstrip("[")
    # A bare IPv6 address has several colons and no port; only strip one.
    return value.rsplit(":", 1)[0] if value.count(":") == 1 else value


def host_is_allowed(header: str, allowed: frozenset[str]) -> bool:
    """Whether a request's Host header names an address we actually answer to.

    This is the defence against **DNS rebinding**, which is the one way a web
    page can reach a localhost server that has no login. The attacker serves a
    page from their own domain on a one-second DNS TTL, then re-points that
    domain at 127.0.0.1; the browser reconnects here but still considers the
    origin to be the attacker's site, so the same-origin policy lets their script
    read the responses. Every other protection holds — this one doesn't, because
    the browser is enforcing "same origin" against a name the attacker moved.

    The tell is in the request itself: it arrives as ``Host: evil.example``, not
    ``Host: 127.0.0.1``. The attacker can't forge it, because the browser fills
    it in from the URL and the whole trick depends on that URL naming their
    domain.

    A missing Host (HTTP/1.0, some scripts) is allowed: rebinding is a
    browser-only attack and browsers always send one.
    """
    host = host_only(header)
    return not host or host in allowed


def create_app(library_root: Path, *, allowed_hosts: set[str] | None = None) -> FastAPI:
    app = FastAPI(title="Pigskin Cutter", docs_url="/api/docs")
    app.state.library_root = Path(library_root)
    app.state.jobs = {}          # in-process align jobs, by id
    # Serving on a chosen address (`serve --host`) means that address is a
    # legitimate way to reach the app, so it joins the loopback names.
    allowed = LOOPBACK_HOSTS | {h.strip().lower() for h in (allowed_hosts or set())}
    app.state.allowed_hosts = allowed

    @app.middleware("http")
    async def _guard_host(request: Request, call_next):
        if not host_is_allowed(request.headers.get("host", ""), allowed):
            return JSONResponse(
                status_code=403,
                content={"error":
                         "This app only answers to its own address on this computer. "
                         "Open it at http://127.0.0.1 rather than through another name."})
        return await call_next(request)

    def get_library():
        lib = Library.open(app.state.library_root)
        try:
            yield lib
        finally:
            lib.close()

    @app.exception_handler(CutupError)
    async def _cutup_error(request: Request, exc: CutupError):
        return JSONResponse(status_code=400, content={"error": str(exc)})

    # -- meta --------------------------------------------------------------

    @app.get("/api/diagnostics")
    def diagnostics(lib: Library = Depends(get_library)):
        out: dict = {"library": str(lib.root)}
        try:
            ff = ffmpeg_mod.resolve_ffmpeg(lib.config)
            out["ffmpeg"] = ff
            report = ffmpeg_mod.probe_encoders(ff)
            out["encoders"] = {"working": report.working, "available": report.available}
        except CutupError as exc:
            out["ffmpeg_error"] = str(exc)
        return out

    @app.get("/api/films")
    def films(lib: Library = Depends(get_library)):
        rows = lib.conn.execute(
            "SELECT f.*, (SELECT COUNT(*) FROM plays p WHERE p.film_id = f.id) AS plays "
            "FROM films f ORDER BY f.id"
        ).fetchall()
        return [dict(r) for r in rows]

    @app.get("/api/source-types")
    def source_types():
        return list(SOURCE_TYPES)

    @app.get("/api/config")
    def config(lib: Library = Depends(get_library)):
        return {"library": str(lib.root), **vars(lib.config)}

    @app.post("/api/library/switch")
    def switch_library(body: LibrarySwitch):
        """Open a different library folder (or create one there), moving the lock.

        Points every following request at the new library. An empty folder becomes
        a fresh library; an existing one is opened. The UI reloads afterward.
        """
        from ..library import acquire_lock, release_lock

        new_root = Path(body.path).resolve()
        if not (new_root / db.DB_FILENAME).exists():
            Library.init(new_root)                 # fresh library in an empty folder
        else:
            Library.open(new_root).close()         # validate it opens
        old_root = app.state.library_root
        if new_root == Path(old_root).resolve():
            return {"library": str(new_root)}
        acquire_lock(new_root)                      # refuses if another writer holds it
        try:
            release_lock(old_root)
        except Exception:
            pass
        app.state.library_root = new_root
        return {"library": str(new_root)}

    @app.post("/api/config")
    def update_config(body: ConfigUpdate, lib: Library = Depends(get_library)):
        """Save chosen settings (default save folders, clip padding) to the library."""
        cfg = lib.config
        for key, val in body.model_dump(exclude_unset=True).items():
            # blank string clears a folder back to the default
            if key in CLEARABLE_CONFIG and isinstance(val, str) and not val.strip():
                val = None
            setattr(cfg, key, val)
        # Reject settings the Analyze pass could not actually run under, before
        # they are written: a bad value saved now surfaces hours later as a
        # failed overnight job with nothing to show for it.
        try:
            TrackConfig.from_library_config(cfg)
        except CutupError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        cfg.save(lib.root)
        return {"library": str(lib.root), **vars(cfg)}

    @app.get("/api/analyze/status")
    def analyze_status(lib: Library = Depends(get_library)):
        """Whether the Analyze pass can run here, and how far along it is.

        Asked before the button is offered, so "no GPU" or "extras not
        installed" reads as a sentence in the UI instead of a failed job.
        """
        from .. import analyze as analyze_mod
        from ..analyze import sidecar as sidecar_mod
        from ..analyze import tracking as tracking_mod

        missing = analyze_mod.missing_dependencies()
        total = lib.conn.execute("SELECT COUNT(*) c FROM plays").fetchone()["c"]
        analyzed = sidecar_mod.analyzed_play_ids(lib.root)
        return {
            "available": not missing,
            "missing": missing,
            "message": analyze_mod.unavailable_message(),
            # Reported honestly even when the extras are missing: "cpu" here is
            # why an overnight pass would take all week, and a coach should see
            # that before starting one rather than after.
            "device": tracking_mod.resolve_device(lib.config.analyze_device),
            "plays": total,
            "analyzed": len(analyzed),
            "cached_tracks": len(tracking_mod.cached_play_ids(lib.root)),
        }

    @app.get("/api/library-films")
    def library_films(lib: Library = Depends(get_library)):
        """Video files in the library folder that are not registered yet."""
        return films_mod.list_library_films(lib)

    @app.post("/api/films")
    def add_film(body: FilmBody, lib: Library = Depends(get_library)):
        film_id = films_mod.register_film(lib, body.path, body.label, body.source_type)
        lib.conn.commit()
        row = lib.conn.execute("SELECT * FROM films WHERE id = ?", (film_id,)).fetchone()
        return dict(row)

    @app.post("/api/films/import")
    def import_film(body: FilmImport, lib: Library = Depends(get_library)):
        """Copy a film from anywhere on disk into the library (background job)."""
        jobs = app.state.jobs
        busy = running_in_slot(jobs, "import")
        if busy is not None:
            raise HTTPException(status_code=409, detail=busy_message(busy))
        job_id = uuid.uuid4().hex[:8]
        jobs[job_id] = {"id": job_id, "kind": "import", "status": "running",
                        "phase": "copying", "done": 0, "total": 0,
                        "message": "Starting…", "started": datetime.now().isoformat(timespec="seconds")}
        threading.Thread(target=_import_film_job,
                         args=(app.state.library_root, job_id, jobs, body), daemon=True).start()
        return jobs[job_id]

    @app.get("/api/pbp/schedule")
    def pbp_schedule(site: str, season: int, lib: Library = Depends(get_library)):
        """Find a team's games (opponent + box-score link) from their site."""
        games = pbp_mod.find_schedule(site, season, lib.root / "cache")
        if not games:
            raise CutupError(
                "No games found there. Check the school's website address (e.g. "
                "minesathletics.com) and the season — or paste a box-score link directly below.")
        return games

    @app.post("/api/pbp")
    def import_pbp(body: PBPImport, lib: Library = Depends(get_library)):
        if not lib.conn.execute("SELECT 1 FROM films WHERE id = ?", (body.film_id,)).fetchone():
            raise HTTPException(status_code=404, detail="No such film.")
        # The engine accepts a saved .html file as well as a URL, which is right
        # for the CLI. Over HTTP it would let any page reach any file on disk, so
        # a local source has to be inside the library the coach opened.
        source = body.source.strip()
        if not source.lower().startswith(("http://", "https://")):
            local = Path(source).expanduser().resolve()
            if lib.root.resolve() not in local.parents:
                raise CutupError(
                    "A saved play-by-play file has to live inside your library folder. "
                    "Move it there, or paste the box-score link instead.")
            source = str(local)
        html = pbp_mod.fetch(source, lib.root / "cache", refetch=body.refetch)
        parsed = pbp_mod.parse(html)
        from collections import Counter
        split = dict(Counter(p["tags"].get("possession") for p in parsed.plays))
        if body.dry_run:
            return {"dry_run": True, "count": parsed.count, "teams": parsed.teams,
                    "possession": split, "warnings": parsed.warnings}
        pbp_mod.to_plays(lib.conn, body.film_id, parsed)
        lib.conn.commit()
        return {"dry_run": False, "imported": parsed.count, "teams": parsed.teams,
                "possession": split, "warnings": parsed.warnings}

    @app.get("/api/pbp/nfl/games")
    def pbp_nfl_games(season: int, team: Optional[str] = None,
                      lib: Library = Depends(get_library)):
        """List a season's NFL games. The schedule file is small and cached once."""
        from ..ingest import pbp_nfl as pbp_nfl_mod
        games = pbp_nfl_mod.find_games(season, lib.root / "cache", team=team)
        if not games:
            raise CutupError(
                f"No {season} games found"
                f"{' for ' + team.upper() if team else ''}. Check the season, and use the "
                "team's abbreviation (KC, PHI, SF).")
        return games

    @app.post("/api/pbp/nfl")
    def import_pbp_nfl(body: NFLPBPImport, lib: Library = Depends(get_library)):
        if not lib.conn.execute("SELECT 1 FROM films WHERE id = ?", (body.film_id,)).fetchone():
            raise HTTPException(status_code=404, detail="No such film.")
        jobs = app.state.jobs
        busy = running_in_slot(jobs, "nflpbp")
        if busy is not None:
            raise HTTPException(status_code=409, detail=busy_message(busy))
        job_id = uuid.uuid4().hex[:8]
        jobs[job_id] = {"id": job_id, "kind": "nflpbp", "film_id": body.film_id,
                        "status": "running", "phase": "starting", "placed": 0,
                        "message": "Starting…",
                        "started": datetime.now().isoformat(timespec="seconds")}
        threading.Thread(target=_nfl_pbp_job,
                         args=(app.state.library_root, job_id, jobs, body), daemon=True).start()
        return jobs[job_id]

    @app.post("/api/match-plays")
    def match_plays(body: MatchPlaysRequest, lib: Library = Depends(get_library)):
        """Give scene-detected segments their play data, in game order."""
        from .. import segmatch as segmatch_mod
        if not lib.conn.execute("SELECT 1 FROM films WHERE id = ?", (body.film_id,)).fetchone():
            raise HTTPException(status_code=404, detail="No such film.")
        segs, plays = segmatch_mod.load_sides(lib.conn, body.film_id)
        if not segs:
            raise CutupError(
                "No detected plays on this film yet — run “Detect plays” above first.")
        if not plays:
            raise CutupError(
                "No play-by-play on this film yet — import it in Data Grab first.")

        m = segmatch_mod.match_in_order(segs, plays, offset=body.offset,
                                        skip_special=body.skip_special)
        info = {"segments": len(segs), "plays": len(plays), "matched": len(m.matched),
                "unmatched_segments": len(m.unmatched_segments),
                "unmatched_plays": len(m.unmatched_plays),
                "skipped_special": m.skipped_special,
                "clean": m.clean, "summary": m.summary}
        if body.dry_run:
            info["dry_run"] = True
            info["preview"] = [
                {"t_start": s["t_start"], "t_end": s["t_end"], "play_no": p["play_no"],
                 "down": p["tags"].get("down"), "distance": p["tags"].get("distance"),
                 "play_type": p["tags"].get("play_type"), "result": p["tags"].get("result")}
                for s, p in m.matched[:12]
            ]
            return info
        info["dry_run"] = False
        info["applied"] = segmatch_mod.apply_match(lib.conn, m)
        lib.conn.commit()
        return info

    @app.post("/api/align")
    def start_align(body: AlignRequest, lib: Library = Depends(get_library)):
        row = lib.conn.execute("SELECT path, duration FROM films WHERE id = ?", (body.film_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No such film.")
        if not resolve_film_path(lib.root, row["path"]).exists():
            raise CutupError("Film file not found — is the video in the library folder?")
        # Fail fast: the game-clock method lines the play-by-play up with the video,
        # so there's no point scanning a whole game if no PBP has been imported.
        pbp = lib.conn.execute(
            "SELECT COUNT(*) c FROM plays WHERE film_id = ? AND source = 'pbp'", (body.film_id,)
        ).fetchone()["c"]
        if not pbp:
            raise CutupError(
                "Import play-by-play for this film first (use Data Grab), then Auto-align. "
                "The game-clock method places those plays onto the video — with no play-by-play "
                "there's nothing to place. For All-22/coaches film without a clock, use scene detect below.")
        jobs = app.state.jobs
        busy = running_in_slot(jobs, "align")
        if busy is not None:
            raise HTTPException(status_code=409, detail=busy_message(busy))
        job_id = uuid.uuid4().hex[:8]
        jobs[job_id] = {"id": job_id, "kind": "align", "film_id": body.film_id, "status": "running",
                        "phase": "starting", "frames": 0, "samples": 0, "placed": 0,
                        "total": row["duration"] or 0,
                        "message": "Starting…", "started": datetime.now().isoformat(timespec="seconds")}
        threading.Thread(
            target=_align_job,
            args=(app.state.library_root, job_id, jobs, body.film_id, body.package, body.start, body.end),
            daemon=True,
        ).start()
        return jobs[job_id]

    @app.post("/api/detect")
    def start_detect(body: DetectRequest, lib: Library = Depends(get_library)):
        row = lib.conn.execute("SELECT path, duration FROM films WHERE id = ?",
                               (body.film_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No such film.")
        if not resolve_film_path(lib.root, row["path"]).exists():
            raise CutupError("Film file not found — is the video in the library folder?")
        jobs = app.state.jobs
        busy = running_in_slot(jobs, "detect")
        if busy is not None:
            raise HTTPException(status_code=409, detail=busy_message(busy))
        job_id = uuid.uuid4().hex[:8]
        jobs[job_id] = {"id": job_id, "kind": "detect", "status": "running", "phase": "starting",
                        "processed": 0, "placed": 0, "message": "Starting…",
                        # scanning runs to the end of the film (or the requested
                        # window), which is what makes the ETA computable
                        "total": (body.end or row["duration"] or 0) - body.start,
                        "started": datetime.now().isoformat(timespec="seconds")}
        threading.Thread(target=_detect_job, args=(app.state.library_root, job_id, jobs, body),
                         daemon=True).start()
        return jobs[job_id]

    @app.post("/api/verify")
    def start_verify(body: VerifyRequest, lib: Library = Depends(get_library)):
        if not lib.conn.execute("SELECT 1 FROM films WHERE id = ?", (body.film_id,)).fetchone():
            raise HTTPException(status_code=404, detail="No such film.")
        jobs = app.state.jobs
        busy = running_in_slot(jobs, "verify")
        if busy is not None:
            raise HTTPException(status_code=409, detail=busy_message(busy))
        job_id = uuid.uuid4().hex[:8]
        jobs[job_id] = {"id": job_id, "kind": "verify", "status": "running", "phase": "starting",
                        "done": 0, "total": 0, "match": 0, "mismatch": 0, "unread": 0,
                        "message": "Starting…", "started": datetime.now().isoformat(timespec="seconds")}
        threading.Thread(target=_verify_job, args=(app.state.library_root, job_id, jobs, body.film_id),
                         daemon=True).start()
        return jobs[job_id]

    @app.post("/api/reel")
    def start_reel(body: ReelRequest, lib: Library = Depends(get_library)):
        jobs = app.state.jobs
        busy = running_in_slot(jobs, "reel")
        if busy is not None:
            raise HTTPException(status_code=409, detail=busy_message(busy))
        if body.out:
            out = Path(body.out)
            if not out.is_absolute():
                out = lib.root / out
        else:
            reels = Path(lib.config.reels_dir) if lib.config.reels_dir else lib.root / "reels"
            reels.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            out = reels / f"reel-{stamp}.mp4"
        job_id = uuid.uuid4().hex[:8]
        jobs[job_id] = {"id": job_id, "kind": "reel", "status": "running",
                        "phase": "starting", "done": 0, "total": 0,
                        "message": "Starting…", "started": datetime.now().isoformat(timespec="seconds")}
        threading.Thread(
            target=_reel_job, args=(app.state.library_root, job_id, jobs, body, out),
            daemon=True,
        ).start()
        return jobs[job_id]

    @app.get("/api/jobs")
    def list_jobs():
        return [_with_eta(j) for j in
                sorted(app.state.jobs.values(), key=lambda j: j.get("started", ""), reverse=True)]

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        job = app.state.jobs.get(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="No such job.")
        return _with_eta(job)

    @app.delete("/api/films/{film_id}")
    def remove_film(film_id: int, lib: Library = Depends(get_library)):
        removed = films_mod.remove_film(lib, film_id)
        lib.conn.commit()
        if not removed:
            raise HTTPException(status_code=404, detail="No such film.")
        return {"deleted": film_id}

    # -- filter-builder support -------------------------------------------

    @app.get("/api/tag-keys")
    def tag_keys(lib: Library = Depends(get_library)):
        rows = lib.conn.execute("SELECT DISTINCT key FROM tags ORDER BY key").fetchall()
        return [r["key"] for r in rows]

    @app.get("/api/tag-values")
    def tag_values(key: str = Query(...), lib: Library = Depends(get_library)):
        rows = lib.conn.execute(
            "SELECT DISTINCT value FROM tags WHERE key = ? AND value IS NOT NULL "
            "ORDER BY value", (key,)
        ).fetchall()
        return [r["value"] for r in rows]

    # -- plays -------------------------------------------------------------

    @app.get("/api/plays")
    def plays(
        where: list[str] = Query(default=[]),
        film: Optional[int] = None,
        source: Optional[str] = None,
        min_confidence: Optional[float] = None,
        confirmed_only: bool = False,
        lib: Library = Depends(get_library),
    ):
        predicates = [filters_mod.parse_where(w) for w in where]
        query, params = filters_mod.build_query(
            predicates, film_id=film, source=source,
            min_confidence=min_confidence, confirmed_only=confirmed_only,
        )
        rows = lib.conn.execute(query, params).fetchall()
        return {"count": len(rows), "plays": [_serialize_play(lib.conn, r) for r in rows]}

    @app.post("/api/plays")
    def create_play(body: PlayCreate, lib: Library = Depends(get_library)):
        if not lib.conn.execute("SELECT 1 FROM films WHERE id = ?", (body.film_id,)).fetchone():
            raise HTTPException(status_code=404, detail="No such film.")
        if body.t_end <= body.t_start:
            raise CutupError(f"end ({body.t_end}) must be after start ({body.t_start}).")
        play_no = body.play_no
        if play_no is None:
            row = lib.conn.execute(
                "SELECT MAX(play_no) AS m FROM plays WHERE film_id = ?", (body.film_id,)
            ).fetchone()
            play_no = (row["m"] or 0) + 1
        pid = db.insert_play(lib.conn, body.film_id, play_no, body.t_start, body.t_end,
                             body.source, body.confidence, body.tags)
        lib.conn.commit()
        created = lib.conn.execute(
            "SELECT plays.*, films.label AS film_label FROM plays "
            "JOIN films ON films.id = plays.film_id WHERE plays.id = ?", (pid,)
        ).fetchone()
        return _serialize_play(lib.conn, created)

    @app.delete("/api/plays/{play_id}")
    def delete_play(play_id: int, lib: Library = Depends(get_library)):
        cur = lib.conn.execute("DELETE FROM plays WHERE id = ?", (play_id,))
        lib.conn.commit()
        if cur.rowcount == 0:
            raise HTTPException(status_code=404, detail="No such play.")
        return {"deleted": play_id}

    @app.get("/api/plays/{play_id}")
    def play(play_id: int, lib: Library = Depends(get_library)):
        row = lib.conn.execute(
            "SELECT plays.*, films.label AS film_label FROM plays "
            "JOIN films ON films.id = plays.film_id WHERE plays.id = ?", (play_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No such play.")
        return _serialize_play(lib.conn, row)

    @app.patch("/api/plays/{play_id}")
    def patch_play(play_id: int, patch: PlayPatch, lib: Library = Depends(get_library)):
        row = lib.conn.execute("SELECT * FROM plays WHERE id = ?", (play_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No such play.")

        # A human edit confirms the play: mark it tagged / full confidence so the
        # values are no longer treated as machine guesses (PLAN §2C.5).
        if patch.t_start is not None or patch.t_end is not None:
            t_start = patch.t_start if patch.t_start is not None else row["t_start"]
            t_end = patch.t_end if patch.t_end is not None else row["t_end"]
            if t_start is not None and t_end is not None and t_end <= t_start:
                raise CutupError(f"end ({t_end}) must be after start ({t_start}).")
            lib.conn.execute(
                "UPDATE plays SET t_start = ?, t_end = ?, source = 'tagged', "
                "confidence = 1.0 WHERE id = ?", (t_start, t_end, play_id),
            )
        if patch.tags:
            for key, value in patch.tags.items():
                lib.conn.execute(
                    "INSERT INTO tags (play_id, key, value, source, confidence) "
                    "VALUES (?,?,?, 'tagged', 1.0) "
                    "ON CONFLICT(play_id, key) DO UPDATE SET "
                    "value = excluded.value, source = 'tagged', confidence = 1.0",
                    (play_id, key, value),
                )
        lib.conn.commit()
        updated = lib.conn.execute(
            "SELECT plays.*, films.label AS film_label FROM plays "
            "JOIN films ON films.id = plays.film_id WHERE plays.id = ?", (play_id,)
        ).fetchone()
        return _serialize_play(lib.conn, updated)

    # -- presets -----------------------------------------------------------

    @app.get("/api/presets")
    def presets(lib: Library = Depends(get_library)):
        return presets_mod.list_presets(lib.conn)

    @app.post("/api/presets")
    def save_preset(body: PresetBody, lib: Library = Depends(get_library)):
        presets_mod.save_preset(lib.conn, body.name, body.filter, body.output)
        lib.conn.commit()
        return presets_mod.get_preset(lib.conn, body.name)

    @app.delete("/api/presets/{name}")
    def delete_preset(name: str, lib: Library = Depends(get_library)):
        removed = presets_mod.delete_preset(lib.conn, name)
        lib.conn.commit()
        if not removed:
            raise HTTPException(status_code=404, detail="No such preset.")
        return {"deleted": name}

    @app.get("/api/presets/export")
    def export_presets(lib: Library = Depends(get_library)):
        return {"presets": presets_mod.export_presets(lib.conn)}

    @app.post("/api/presets/import")
    def import_presets(body: PresetImport, lib: Library = Depends(get_library)):
        imported, skipped = presets_mod.import_presets(
            lib.conn, body.presets, overwrite=body.overwrite
        )
        lib.conn.commit()
        return {"imported": imported, "skipped": skipped,
                "presets": presets_mod.list_presets(lib.conn)}

    # -- video stream (Range-capable, for the scrubber) --------------------

    @app.get("/api/film/{film_id}/stream")
    def stream(film_id: int, lib: Library = Depends(get_library)):
        row = lib.conn.execute(
            "SELECT path, source_type FROM films WHERE id = ?", (film_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No such film.")
        path = resolve_film_path(lib.root, row["path"])
        if not path.exists():
            raise HTTPException(status_code=404, detail=f"Film file missing: {path}")
        # FileResponse honors the Range header, so the browser can seek.
        return FileResponse(path)

    @app.get("/api/play/{play_id}/thumb")
    def play_thumb(play_id: int, lib: Library = Depends(get_library)):
        """A poster frame for a play (extracted at its start), cached on disk.

        This is what makes the visual play grid a contact sheet. Untimed plays
        (no start time yet) have no frame to grab, so they 404 and the UI shows a
        placeholder card instead.
        """
        row = lib.conn.execute(
            "SELECT p.t_start, f.path FROM plays p JOIN films f ON f.id = p.film_id "
            "WHERE p.id = ?", (play_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No such play.")
        if row["t_start"] is None:
            raise HTTPException(status_code=404, detail="Play has no start time yet.")
        film = resolve_film_path(lib.root, row["path"])
        if not film.exists():
            raise HTTPException(status_code=404, detail="Film file missing.")

        thumbs = lib.root / "cache" / "thumbs"
        thumbs.mkdir(parents=True, exist_ok=True)
        out = thumbs / f"{play_id}.jpg"
        if not out.exists():
            ffmpeg = ffmpeg_mod.resolve_ffmpeg(lib.config)
            # A hair into the play reads better than the exact first frame.
            if not frames_mod.grab_frame(ffmpeg, film, row["t_start"], out,
                                         width=320, nudge=0.3):
                raise HTTPException(status_code=404, detail="Could not read a frame.")
        return FileResponse(out, media_type="image/jpeg")

    @app.post("/api/snapshot")
    def take_snapshot(body: SnapshotRequest, lib: Library = Depends(get_library)):
        """Capture the frame a coach is looking at, and pin it to a play.

        This is the scout logger's shutter: full-size (not the grid thumbnail),
        written into the library's ``snapshots`` folder so it travels with the
        film, and recorded on the play as a ``snapshot`` tag.
        """
        row = lib.conn.execute("SELECT path FROM films WHERE id = ?", (body.film_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No such film.")
        film = resolve_film_path(lib.root, row["path"])
        if not film.exists():
            raise CutupError("Film file not found — is the video in the library folder?")

        name = frames_mod.snapshot_name(body.film_id, body.t)
        out = lib.root / "snapshots" / name
        ffmpeg = ffmpeg_mod.resolve_ffmpeg(lib.config)
        if not out.exists() and not frames_mod.grab_frame(ffmpeg, film, body.t, out):
            raise CutupError("Could not read a frame at that spot in the film.")

        if body.play_id is not None:
            lib.conn.execute("DELETE FROM tags WHERE play_id = ? AND key = 'snapshot'",
                             (body.play_id,))
            lib.conn.execute(
                "INSERT INTO tags (play_id, key, value, source, confidence) "
                "VALUES (?, 'snapshot', ?, 'tagged', 1.0)", (body.play_id, name))
            lib.conn.commit()
        return {"name": name, "url": "/api/snapshot/" + name, "play_id": body.play_id}

    @app.get("/api/snapshot/{name}")
    def get_snapshot(name: str, lib: Library = Depends(get_library)):
        """Serve a saved snapshot. The name is confined to the snapshots folder."""
        folder = (lib.root / "snapshots").resolve()
        target = (folder / name).resolve()
        if folder not in target.parents or not target.is_file():
            raise HTTPException(status_code=404, detail="No such snapshot.")
        return FileResponse(target, media_type="image/jpeg")

    @app.get("/api/vocab")
    def vocab(key: Optional[str] = None, lib: Library = Depends(get_library)):
        """Suggested values for a charting field — this library's own words first.

        Without a key, returns every field at once so a screen can load them in
        a single request instead of one per box.
        """
        if key:
            return vocab_mod.suggestions(lib.conn, key)
        return {k: vocab_mod.suggestions(lib.conn, k) for k in vocab_mod.FIELDS}

    # -- charting ----------------------------------------------------------

    def _previous_chart_row(conn, film_id: int, before_play_no=None, before_t=None):
        """Tags of the charted play just before this point in the film."""
        sql = ("SELECT id FROM plays WHERE film_id = ? AND t_start IS NOT NULL")
        params: list = [film_id]
        if before_play_no is not None:
            sql += " AND play_no < ?"
            params.append(before_play_no)
        elif before_t is not None:
            sql += " AND t_start < ?"
            params.append(before_t)
        sql += " ORDER BY t_start DESC LIMIT 1"
        row = conn.execute(sql, params).fetchone()
        return _tags(conn, row["id"]) if row else {}

    def _write_inferred(conn, play_id: int, tags: dict) -> None:
        """Store worked-out values as inference, never as observed fact.

        They land as `derived` at reduced confidence so the grid shows them as
        guesses and `--confirmed-only` can exclude them; the ordinary edit path
        promotes them to `tagged` the moment a coach touches one. Existing tags
        are never overwritten — a real value always beats a guess.
        """
        for key, value in tags.items():
            conn.execute(
                "INSERT INTO tags (play_id, key, value, source, confidence) "
                "VALUES (?,?,?,?,?) ON CONFLICT(play_id, key) DO NOTHING",
                (play_id, key, str(value), scoutlog_mod.DERIVED_SOURCE,
                 scoutlog_mod.DERIVED_CONFIDENCE))

    @app.post("/api/chart/play")
    def chart_play(body: ChartPlay, lib: Library = Depends(get_library)):
        """Chart a play: create it, carry the context forward, grab the frame.

        The one-keypress path. Down and distance follow from the previous play
        where the arithmetic is knowable, so a coach confirms rather than types.
        """
        row = lib.conn.execute("SELECT path FROM films WHERE id = ?", (body.film_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No such film.")
        if body.t_end is not None and body.t_end <= body.t_start:
            raise CutupError(f"end ({body.t_end}) must be after start ({body.t_start}).")

        prev = _previous_chart_row(lib.conn, body.film_id, before_t=body.t_start)
        derived, defaults = scoutlog_mod.new_entry_tags(prev)

        play_no = lib.conn.execute(
            "SELECT COALESCE(MAX(play_no), 0) + 1 AS n FROM plays WHERE film_id = ?",
            (body.film_id,)).fetchone()["n"]
        # What the coach actually entered is theirs; everything else is inference.
        typed = {k: v for k, v in (body.tags or {}).items() if v not in (None, "")}
        pid = db.insert_play(lib.conn, body.film_id, play_no, body.t_start, body.t_end,
                             "tagged", 1.0, typed)
        _write_inferred(lib.conn, pid, {**derived, **defaults})
        lib.conn.commit()

        shot = None
        if body.snapshot:
            film = resolve_film_path(lib.root, row["path"])
            name = frames_mod.snapshot_name(body.film_id, body.t_start)
            out = lib.root / "snapshots" / name
            ffmpeg = ffmpeg_mod.resolve_ffmpeg(lib.config)
            if out.exists() or frames_mod.grab_frame(ffmpeg, film, body.t_start, out):
                lib.conn.execute(
                    "INSERT INTO tags (play_id, key, value, source, confidence) "
                    "VALUES (?, 'snapshot', ?, 'tagged', 1.0) "
                    "ON CONFLICT(play_id, key) DO UPDATE SET value = excluded.value",
                    (pid, name))
                lib.conn.commit()
                shot = {"name": name, "url": "/api/snapshot/" + name}

        created = lib.conn.execute(
            "SELECT plays.*, films.label AS film_label FROM plays "
            "JOIN films ON films.id = plays.film_id WHERE plays.id = ?", (pid,)).fetchone()
        return {"play": _serialize_play(lib.conn, created), "snapshot": shot,
                "filled": scoutlog_mod.describe(derived, defaults)}

    @app.post("/api/chart/prefill")
    def chart_prefill(body: ChartPrefill, lib: Library = Depends(get_library)):
        """Fill a play that already exists — a scene-detected cut, say — from the
        play before it. Only blanks are filled; nothing recorded is overwritten."""
        row = lib.conn.execute("SELECT film_id, play_no FROM plays WHERE id = ?",
                               (body.play_id,)).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="No such play.")
        prev = _previous_chart_row(lib.conn, row["film_id"], before_play_no=row["play_no"])
        derived, defaults = scoutlog_mod.new_entry_tags(prev)
        proposed = {**derived, **defaults}
        have = _tags(lib.conn, body.play_id)
        new = {k: v for k, v in proposed.items() if k not in have}

        if body.dry_run:
            return {"dry_run": True, "would_fill": new,
                    "filled": scoutlog_mod.describe(derived, defaults)}
        _write_inferred(lib.conn, body.play_id, new)
        lib.conn.commit()
        # Hand the values back, not just their names, so a caller can update in
        # place instead of re-reading the whole play list.
        return {"dry_run": False, "filled_keys": sorted(new), "values": new,
                "filled": scoutlog_mod.describe(derived, defaults)}

    # -- scouting ----------------------------------------------------------

    @app.get("/api/scout/sheet")
    def scout_sheet(film: Optional[int] = None, lib: Library = Depends(get_library)):
        """Every play as a flat sheet row, plus the column order to show them in."""
        rows = scout_mod.rows_for(lib.conn, film)
        return {"columns": scout_mod.columns_for(rows), "rows": rows,
                "count": len(rows)}

    @app.get("/api/scout/tendencies")
    def scout_tendencies(dimension: str = "down", film: Optional[int] = None,
                         lib: Library = Depends(get_library)):
        """Run/pass split by down, distance, hash, formation, personnel…"""
        if dimension not in scout_mod.TENDENCY_DIMENSIONS:
            raise CutupError(
                f"Can't break down by {dimension!r}. "
                f"Try one of: {', '.join(scout_mod.TENDENCY_DIMENSIONS)}.")
        rows = scout_mod.rows_for(lib.conn, film)
        return scout_mod.tendencies(rows, dimension)

    @app.post("/api/scout/export")
    def scout_export(body: ScoutExport, lib: Library = Depends(get_library)):
        """Write the scout sheet to CSV or Excel and report where it landed."""
        rows = scout_mod.rows_for(lib.conn, body.film_id)
        if not rows:
            raise CutupError("No plays to export yet.")
        fmt = (body.format or "csv").lower()
        if fmt not in ("csv", "xlsx"):
            raise CutupError(f"Unknown format {body.format!r}. Use csv or xlsx.")

        folder = (Path(body.folder).expanduser() if body.folder
                  else (lib.root / "exports")).resolve()
        # The name is a filename, never a path: strip separators so an export
        # can't be steered out of the folder the coach chose.
        stem = render_mod.safe_filename(body.name or "scout-sheet")
        out = (folder / f"{stem}.{fmt}").resolve()
        if out.parent != folder:
            raise CutupError("That export name isn't usable. Use a plain file name.")
        written = (scout_mod.to_xlsx if fmt == "xlsx" else scout_mod.to_csv)(rows, out)
        return {"path": str(written), "rows": len(rows), "format": fmt}

    @app.get("/api/export-sizes")
    def export_sizes():
        """Catalog of output sizes (16:9, square, 9:16 …) for clips and reels."""
        return sizes_mod.list_sizes()

    @app.post("/api/presets/seed")
    def seed_presets(lib: Library = Depends(get_library)):
        """Add the built-in starter cut-ups to this library (skips ones you have)."""
        created = presets_mod.seed_starter_presets(lib.conn)
        lib.conn.commit()
        return {"created": created, "presets": presets_mod.list_presets(lib.conn)}

    # -- export ------------------------------------------------------------

    @app.post("/api/export")
    def export(req: ExportRequest, lib: Library = Depends(get_library)):
        predicates = [filters_mod.parse_where(w) for w in req.where]
        query, params = filters_mod.build_query(
            predicates, film_id=req.film, source=req.source,
            min_confidence=req.min_confidence, confirmed_only=req.confirmed_only,
        )
        matched = lib.conn.execute(query, params).fetchall()
        rows = [r for r in matched if r["t_start"] is not None and r["t_end"] is not None]
        skipped = len(matched) - len(rows)
        if not rows:
            return {"count": 0, "skipped": skipped, "clips": []}

        ffmpeg = ffmpeg_mod.resolve_ffmpeg(lib.config)
        watermark = render_mod.resolve_watermark(
            lib.config, lib.root, logo=req.logo, position=req.logo_position,
            scale=req.logo_scale, no_logo=req.no_logo,
        )
        size = sizes_mod.get_size(req.size)
        size_vf = sizes_mod.video_filter(size)
        encoder = req.encoder or lib.config.encoder
        if (req.accurate or watermark is not None or size_vf is not None) and encoder == "auto":
            encoder = ffmpeg_mod.probe_encoders(ffmpeg).best("auto")
        tags_by_play = {r["id"]: _tags(lib.conn, r["id"]) for r in rows}
        clips = render_mod.plan_clips(
            rows, tags_by_play, ffmpeg=ffmpeg, library_root=lib.root,
            out_dir=Path(req.out),
            pre_roll=req.pre if req.pre is not None else lib.config.pre_roll,
            post_roll=req.post if req.post is not None else lib.config.post_roll,
            accurate=req.accurate, encoder=encoder, watermark=watermark, size_vf=size_vf,
            output_template=lib.config.output_template, resolve_film=resolve_film_path,
        )
        manifest = render_mod.manifest_rows(clips)
        if req.dry_run:
            return {"count": len(clips), "skipped": skipped, "dry_run": True,
                    "clips": manifest}
        results = render_mod.execute(clips)
        failures = [r for r in results if not r.ok]
        return {
            "count": len(clips), "skipped": skipped, "dry_run": False,
            "ok": len(results) - len(failures), "failed": len(failures),
            "clips": manifest,
            "errors": [{"output": r.clip.out_path.name, "error": r.stderr}
                       for r in failures],
        }

    # -- front end ---------------------------------------------------------

    if STATIC_DIR.is_dir() and (STATIC_DIR / "index.html").exists():
        app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
    else:
        @app.get("/", response_class=HTMLResponse)
        def index():
            return (
                "<h1>Pigskin Cutter</h1>"
                "<p>API is running. See <a href='/api/docs'>/api/docs</a>. "
                "The front end has not been built into <code>web/static/</code> yet.</p>"
            )

    return app
