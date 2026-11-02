"""Library configuration (``config.json`` at the library root).

Stored as JSON rather than TOML on purpose: config values include Windows file
paths, and JSON round-trips backslashes without the escaping traps a hand-rolled
TOML writer would hit. The file is small and hand-editable.

Config is *library-level* (travels with the library). Host-specific state — the
encoder probe cache — lives elsewhere (see ``paths.cache_dir``).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

CONFIG_FILENAME = "config.json"

# Text fields the tag pass offers. `personnel` matters beyond charting: the scout
# tendencies read it, so it ships on by default.
DEFAULT_TAG_FIELDS = ("distance", "personnel", "off_form", "play_type")

# Stock lists from earlier versions. A config still holding one of these was never
# customised, so it is safe to move up to the current default (see Config.load).
_SUPERSEDED_TAG_FIELDS = (
    ["distance", "off_form", "play_type"],
)


@dataclass
class Config:
    # ffmpeg/ffprobe resolution is bundled -> PATH -> configured (PLAN §5).
    # These are the *configured* fallbacks, used only if nothing else is found.
    ffmpeg_path: str | None = None
    ffprobe_path: str | None = None

    # Preferred hardware encoder for accurate-mode re-encodes, or "auto" to pick
    # the best probed-and-working one. Fast mode (stream copy) ignores this.
    encoder: str = "auto"

    # Default clip padding, in seconds (PLAN §5). 3s pre gives the pre-snap read.
    pre_roll: float = 3.0
    post_roll: float = 2.0

    # Output filename template. Available fields: play_no (int), film (label or
    # id), plus any tag key on the play. Example: "{play_no:03d}_{formation}.mp4".
    output_template: str = "{play_no:03d}.mp4"

    # Optional clip branding: a logo/watermark burned into exported clips. Set
    # here to apply by default; overridable per export. Note this forces a
    # re-encode (no stream-copy), so branded exports are slower. Path is relative
    # to the library root so it travels with the library.
    watermark_logo: str | None = None
    watermark_position: str = "bottom-right"   # bottom-right|bottom-left|top-right|top-left|center
    watermark_scale: float = 0.12              # logo width as a fraction of the video width

    # Default save locations (chosen in Settings). Absolute paths; empty means
    # "ask each time" for clips and "<library>/reels" for reels. Clips can live
    # anywhere on disk; reels default inside the library so they travel with it.
    clips_dir: str | None = None
    reels_dir: str | None = None

    # Chart fields captured as text inputs in the tag pass (down and hash always
    # have quick-keys). Set to your coordinators' vocabulary. Stored as a list.
    tag_fields: list[str] = field(default_factory=lambda: list(DEFAULT_TAG_FIELDS))

    # -- the Analyze pass --------------------------------------------------
    # Optional and strictly after the fact; the cut pipeline never reads these.
    # Flat scalars rather than a nested block so `load` keeps round-tripping
    # through `cls(**data)` and the file stays hand-editable.

    # Model size (n/s/m), sample rate, and detector thresholds. Small model and
    # 10 fps are what finish a whole game overnight on an 8 GB card.
    analyze_model: str = "n"
    analyze_fps: float = 10.0
    analyze_conf: float = 0.25
    analyze_imgsz: int = 960
    analyze_device: str = "auto"        # auto|cuda|cpu — "auto" probes for CUDA

    # Per-feature toggles. Only snap detection is on by default: it is the first
    # feature built and the one with a measurable target (±0.5s of a hand-marked
    # snap). The rest stay off until they have been measured against the labeled
    # test set, so nobody inherits an unvalidated suggestion by upgrading.
    analyze_snap: bool = True
    analyze_field: bool = False
    analyze_odk: bool = False
    analyze_formation: bool = False
    analyze_practice: bool = False

    @classmethod
    def load(cls, library_root: Path) -> "Config":
        path = Path(library_root) / CONFIG_FILENAME
        if not path.exists():
            return cls()
        data = json.loads(path.read_text(encoding="utf-8"))
        known = {f.name for f in fields(cls)}
        cfg = cls(**{k: v for k, v in data.items() if k in known})
        # A library written before `personnel` existed still lists the old stock
        # fields, so the tag pass would never offer the new one. Upgrade only an
        # untouched list -- a coach who set their own vocabulary keeps it exactly.
        if list(cfg.tag_fields) in _SUPERSEDED_TAG_FIELDS:
            cfg.tag_fields = list(DEFAULT_TAG_FIELDS)
        return cfg

    def save(self, library_root: Path) -> None:
        path = Path(library_root) / CONFIG_FILENAME
        path.write_text(json.dumps(asdict(self), indent=2) + "\n", encoding="utf-8")
