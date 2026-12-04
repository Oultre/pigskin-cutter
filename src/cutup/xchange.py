"""Read and write ``.xchange`` — the SportsMXF play-exchange format.

This is what Hudl and DVSport hand each other when two programs trade film:
one XML file saying where every play sits in one video, and which camera
angle each cut belongs to. It is the thing a coach means by "send me the
xchange file".

Everything here was derived by reading real files off this machine rather
than from a published spec (none is public). Six games from three sources
were inspected, all ``MetadataVersion`` 2.1, and they agree on the following.

**Structure.** ``SportsMXFData`` holds a short header, one ``Games/Game``,
and ``Plays/Play``. Each play carries a ``Views/View`` per camera angle, and
the angles observed are ``SB`` (the scoreboard insert between plays), ``SL``
(sideline) and ``EZ`` (end zone). Views run on one continuous timeline
through the whole file, in the order SB, SL, EZ, SB, SL, EZ…, which is
exactly how the video is concatenated.

**Time.** ``MarkIn`` and ``Duration`` are **frames, at the media's own frame
rate**, which the file states in ``Game/PrivateMetadata/Thunder/MediaInfo/
Media/FramesPerSecond``. On the files measured that rate is 59.94, not 60.
This matters: treating it as 60.000 drifts about three seconds across a
49-minute game, which is more than enough to put a cut inside the wrong
play. :func:`seconds_to_frames` takes the rate as an argument for that
reason, and :func:`write` refuses rather than guessing when it has none.

**What the format carries in practice.** The schema has ``Down``,
``Distance``, ``Yardline``, ``Quarter`` and ``Gain`` fields, and in every
real file inspected *all of them are empty or zero*. Only ``PlayNumber``,
``FullSequence``, ``PlayType`` and ``VideoType`` are populated. So an
``.xchange`` is a cut-point file, not a breakdown: the play data travels
separately, in the Hudl spreadsheet. This module writes those fields empty
to match, and :func:`write` takes an ``extras`` argument for a caller that
knowingly wants to populate them — no file has been seen that does, so a
receiving application may ignore or reject them.

.. note::
   ``SCHEMA_NOTICE`` below is the copyright notice carried in the header of
   every file of this format. It is reproduced because the format requires
   the element to be present and because a file without it is not recognised
   as valid. The notice asserts that the schema may not be reproduced without
   the Sports Video Interoperability Group's permission; that assertion is
   recorded here so nobody has to go and discover it.
"""

from __future__ import annotations

import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .errors import CutupError

#: Carried verbatim in the header of every real file. See the note above.
SCHEMA_NOTICE = (
    "Copyright 2007-2013 Sports Video Interoperability Group, Inc.  With all "
    "rights reserved, this Sports Metadata Schema is both copyrighted and "
    "licensed material and cannot be used or reproduced in any form without "
    "the permission of the Sports Video Interoperability Group, Inc.    "
    "http://www.sportsinterop.org/technology"
)

METADATA_VERSION = "2.1"

#: Camera angles seen in real files. ``SB`` is the scoreboard shot between
#: plays, not a view of a play.
VIEW_SIDELINE, VIEW_ENDZONE, VIEW_SCOREBOARD = "SL", "EZ", "SB"
KNOWN_VIEWS = (VIEW_SCOREBOARD, VIEW_SIDELINE, VIEW_ENDZONE)

#: Field order, copied from real files. XML is order-free in principle and
#: emphatically not in practice: a reader written against a fixed layout will
#: not find an element that moved.
_PLAY_FIELDS = (
    "PlayID", "FullSequence", "InternalGameID", "PlayNumber", "VideoType",
    "Down", "Distance", "Yardline", "Quarter", "Series", "SeriesPlay",
    "SeriesEnd", "Gain", "PlayType", "BallCarrierJerseyNumber", "PassResult",
    "PenaltyType", "PenaltyYards", "PenaltyJerseyNum", "TacklerJerseyNum",
    "ExternalStatsID",
)
_GAME_FIELDS = (
    "InternalGameID", "Name", "Date", "OriginatingTeam", "HomeTeam",
    "VisitingTeam", "Sport", "Location", "TotalPlayCount", "ExchangeType",
    "ExternalStatsRef", "LeagueID", "GameID", "Season",
)


class XchangeError(CutupError):
    """An .xchange file could not be read or written."""


def seconds_to_frames(seconds: float, fps: float) -> int:
    """Convert a video time to a frame index at ``fps``.

    Takes the rate explicitly because the files use the media's real rate
    (59.94, not 60), and a rounded rate accumulates error across a game.
    """
    if not fps or fps <= 0:
        raise XchangeError("Need the film's frame rate to write cut points.")
    return int(round(seconds * fps))


def frames_to_seconds(frames: int, fps: float) -> float:
    if not fps or fps <= 0:
        raise XchangeError("Need the film's frame rate to read cut points.")
    return round(frames / fps, 4)


@dataclass
class View:
    """One camera angle's cut for a play. Times are seconds in the film."""

    start_s: float
    end_s: float
    camera: str = VIEW_SIDELINE

    @property
    def duration_s(self) -> float:
        return round(self.end_s - self.start_s, 4)


@dataclass
class Play:
    play_no: int
    views: list[View] = field(default_factory=list)
    play_type: str = "OFF"
    full_sequence: int | None = None
    #: Schema fields that real files leave empty. A caller may set them, but
    #: no observed file does, so a receiving app may ignore them.
    extras: dict[str, str] = field(default_factory=dict)


@dataclass
class Game:
    name: str = ""
    date: str = ""
    originating_team: str = ""
    home_team: str = ""
    visiting_team: str = ""
    location: str = ""
    exchange_type: str = "O"
    league_id: str = ""
    sport: str = "Football"


@dataclass
class Media:
    """The video the cut points refer to. ``fps`` is the one number that must
    be right: everything else is description."""

    filename: str
    fps: float
    frame_count: int | None = None
    width: int | None = None
    height: int | None = None
    size_bytes: int | None = None


def _sub(parent, tag, text=None):
    e = ET.SubElement(parent, tag)
    if text is not None:
        e.text = str(text)
    return e


def build(plays: list[Play], media: Media, game: Game | None = None, *,
          generated_at: datetime | None = None,
          internal_game_id: str | None = None) -> ET.ElementTree:
    """Build the XML tree. Separated from :func:`write` so it can be tested
    without touching disk, and so a caller can inspect before writing."""
    if not plays:
        raise XchangeError("No plays to write.")
    for p in plays:
        for v in p.views:
            if v.end_s <= v.start_s:
                raise XchangeError(
                    f"Play {p.play_no}: view {v.camera} ends at or before it starts "
                    f"({v.end_s} <= {v.start_s}).")
    game = game or Game()
    gid = internal_game_id or str(uuid.uuid4())
    when = generated_at or datetime.now()

    root = ET.Element("SportsMXFData")
    _sub(root, "SportsMetadataSchema", SCHEMA_NOTICE)
    _sub(root, "MetadataVersion", METADATA_VERSION)
    _sub(root, "FileName", media.filename)
    _sub(root, "TimeStamp", when.strftime("%m/%d/%Y %I:%M:%S %p"))

    games = _sub(root, "Games")
    g = _sub(games, "Game")
    values = {
        "InternalGameID": gid, "Name": game.name, "Date": game.date,
        "OriginatingTeam": game.originating_team, "HomeTeam": game.home_team,
        "VisitingTeam": game.visiting_team, "Sport": game.sport,
        "Location": game.location, "TotalPlayCount": len(plays),
        "ExchangeType": game.exchange_type, "ExternalStatsRef": "",
        "LeagueID": game.league_id, "GameID": "", "Season": "",
    }
    for tag in _GAME_FIELDS:
        _sub(g, tag, values.get(tag, ""))
    _media_block(g, media)
    _sub(g, "ScoutedTeam", "")

    ps = _sub(root, "Plays")
    for i, p in enumerate(plays, 1):
        pe = _sub(ps, "Play")
        base = {
            "PlayID": "", "FullSequence": p.full_sequence if p.full_sequence is not None else i,
            "InternalGameID": gid, "PlayNumber": p.play_no, "VideoType": "Game",
            "Down": "", "Distance": "", "Yardline": "", "Quarter": "",
            "Series": "", "SeriesPlay": "", "SeriesEnd": "", "Gain": "",
            "PlayType": p.play_type, "BallCarrierJerseyNumber": "",
            "PassResult": "", "PenaltyType": "", "PenaltyYards": "",
            "PenaltyJerseyNum": "", "TacklerJerseyNum": "", "ExternalStatsID": "",
        }
        base.update({k: v for k, v in p.extras.items() if k in base})
        for tag in _PLAY_FIELDS:
            _sub(pe, tag, base[tag])
        vs = _sub(pe, "Views")
        for v in p.views:
            ve = _sub(vs, "View")
            _sub(ve, "MarkIn", seconds_to_frames(v.start_s, media.fps))
            _sub(ve, "Duration", seconds_to_frames(v.duration_s, media.fps))
            _sub(ve, "CameraView", v.camera)
            _sub(ve, "UtcStart", when.astimezone(timezone.utc)
                 .strftime("%m/%d/%Y %I:%M:%S.%f")[:-3] + " +00:00")
        # Real files close every play with a GUID here. Nothing observed reads
        # it back, but a reader written against the real layout expects the
        # element to exist, and an absent element is the cheapest kind of
        # incompatibility to avoid.
        ppm = _sub(pe, "PrivateMetadata")
        _sub(_sub(ppm, "OpenExchange"), "PlayGUID", str(uuid.uuid4()))
    return ET.ElementTree(root)


def _media_block(game_el, media: Media) -> None:
    """The MediaInfo block. Its FramesPerSecond is how a reader knows what the
    frame numbers mean, so it is written even when the rest is unknown."""
    pm = _sub(game_el, "PrivateMetadata")
    th = _sub(pm, "Thunder")
    mi = _sub(th, "MediaInfo")
    _sub(mi, "MediaFileName", media.filename)
    m = _sub(mi, "Media")
    _sub(m, "MediaElementId", str(uuid.uuid4()))
    _sub(m, "DisplayName", media.filename)
    _sub(m, "FrameCount", media.frame_count if media.frame_count else "")
    _sub(m, "Size", media.size_bytes if media.size_bytes else "")
    _sub(m, "MediaType", "Video")
    _sub(m, "MimeType", "MP4")
    _sub(m, "FramesPerSecond", f"{media.fps:g}")
    _sub(m, "UTCLabels", "")
    _sub(m, "RadarAssetId", "")
    _sub(m, "Width", media.width if media.width else "")
    _sub(m, "Height", media.height if media.height else "")
    _sub(m, "Gop", "")
    _sub(m, "Skip", "0")
    _sub(m, "Interlaced", "0")


def write(path, plays: list[Play], media: Media, game: Game | None = None,
          **kw) -> Path:
    """Write an ``.xchange`` file. Returns the path written."""
    tree = build(plays, media, game, **kw)
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tree.write(out, encoding="UTF-8", xml_declaration=True)
    return out


def read(path) -> tuple[list[Play], Media, Game]:
    """Parse an ``.xchange`` file back into plays, media and game.

    The mirror of :func:`write`, which is what makes a round-trip testable,
    and what a future import path would use.
    """
    src = Path(path)
    try:
        root = ET.parse(src).getroot()
    except ET.ParseError as exc:
        raise XchangeError(f"{src.name} is not readable XML: {exc}") from None
    if root.tag != "SportsMXFData":
        raise XchangeError(
            f"{src.name} is not an .xchange file (root element is {root.tag!r}, "
            "expected 'SportsMXFData').")

    gel = root.find("Games/Game")
    if gel is None:
        raise XchangeError(f"{src.name} has no Game element.")
    fps_text = gel.findtext(
        "PrivateMetadata/Thunder/MediaInfo/Media/FramesPerSecond") or ""
    try:
        fps = float(fps_text)
    except ValueError:
        raise XchangeError(
            f"{src.name} does not state its frame rate, so its frame numbers "
            "cannot be turned into times.") from None

    def _int(text):
        try:
            return int(text)
        except (TypeError, ValueError):
            return None

    media = Media(
        filename=root.findtext("FileName") or "",
        fps=fps,
        frame_count=_int(gel.findtext("PrivateMetadata/Thunder/MediaInfo/Media/FrameCount")),
        width=_int(gel.findtext("PrivateMetadata/Thunder/MediaInfo/Media/Width")),
        height=_int(gel.findtext("PrivateMetadata/Thunder/MediaInfo/Media/Height")),
        size_bytes=_int(gel.findtext("PrivateMetadata/Thunder/MediaInfo/Media/Size")),
    )
    game = Game(
        name=gel.findtext("Name") or "", date=gel.findtext("Date") or "",
        originating_team=gel.findtext("OriginatingTeam") or "",
        home_team=gel.findtext("HomeTeam") or "",
        visiting_team=gel.findtext("VisitingTeam") or "",
        location=gel.findtext("Location") or "",
        exchange_type=gel.findtext("ExchangeType") or "",
        league_id=gel.findtext("LeagueID") or "",
    )
    plays: list[Play] = []
    for pe in root.findall("Plays/Play"):
        views = []
        for ve in pe.findall("Views/View"):
            mark, dur = _int(ve.findtext("MarkIn")), _int(ve.findtext("Duration"))
            if mark is None or dur is None:
                continue
            start = frames_to_seconds(mark, fps)
            views.append(View(start, round(start + frames_to_seconds(dur, fps), 4),
                              ve.findtext("CameraView") or VIEW_SIDELINE))
        plays.append(Play(
            play_no=_int(pe.findtext("PlayNumber")) or 0,
            views=views,
            play_type=pe.findtext("PlayType") or "",
            full_sequence=_int(pe.findtext("FullSequence")),
        ))
    return plays, media, game
