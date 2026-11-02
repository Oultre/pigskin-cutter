"""Player detection and tracking: YOLO for people, ByteTrack for identity.

This is the expensive step — every other Analyze feature reads its output
instead of touching the video again. Snap timing wants aggregate motion, field
position wants foot positions at the snap, ODK wants jersey colours inside the
boxes, formation hints want who lined up where. Running detection once per play
and caching it is what makes the rest cheap enough to iterate on.

The heavy imports (`ultralytics`, `supervision`, `torch`) happen inside
:meth:`Tracker.run`, never at module import. The base app imports this module to
show the Analyze status and must not pay 2.5 GB for the privilege.

Caches carry the settings that produced them. Change model size or sample rate
and the old tracks are refused rather than reused — a cache silently made under
different settings is exactly the kind of untrustworthy value CLAUDE.md is
about.
"""

from __future__ import annotations

import gzip
import json
from dataclasses import asdict, dataclass
from pathlib import Path

from ..errors import CutupError
from . import missing_dependencies, unavailable_message
from .sampler import DEFAULT_FPS, frames
from .sidecar import folder_for

TRACKS_SCHEMA_VERSION = 1
TRACKS_FOLDER = "tracks"

#: COCO class 0. Football film is people; everything else YOLO knows about
#: (chairs on the sideline, cars past the fence) is noise for every feature here.
PERSON_CLASS = 0

#: Small models on purpose: the target is an RTX 2060 with 8 GB, and a whole
#: game of plays has to finish overnight. 'n' is the default, 's' the step up.
MODELS = {"n": "yolov8n.pt", "s": "yolov8s.pt", "m": "yolov8m.pt"}


class TrackingError(CutupError):
    """Detection or tracking could not run."""


@dataclass(frozen=True)
class TrackConfig:
    """Everything that changes what the tracks look like.

    Fields here are exactly the ones that invalidate a cache. Anything that
    doesn't change the output doesn't belong in this dataclass.
    """

    model: str = "n"
    fps: float = DEFAULT_FPS
    conf: float = 0.25
    imgsz: int = 960                 # sideline film is wide; players are small
    half: bool = True                # FP16 — roughly free on the 2060
    device: str = "auto"

    def __post_init__(self):
        if self.model not in MODELS:
            raise TrackingError(
                f"Unknown model size {self.model!r}. "
                f"Pick one of: {', '.join(MODELS)}.")

    @classmethod
    def from_library_config(cls, config) -> "TrackConfig":
        """Build from a library's stored Analyze settings.

        ``config.json`` is documented as hand-editable, so a typo in it reaches
        here. Refusing with the valid choices beats starting an overnight pass
        that fails on the first play, or — worse — silently running at settings
        the coach didn't pick.
        """
        model = str(getattr(config, "analyze_model", "n"))
        if model not in MODELS:
            raise TrackingError(
                f"analyze_model in config.json is {model!r}. "
                f"Pick one of: {', '.join(MODELS)}.")
        fps = float(getattr(config, "analyze_fps", DEFAULT_FPS))
        if fps <= 0:
            raise TrackingError(
                f"analyze_fps in config.json is {fps:g}; it must be above zero.")
        device = str(getattr(config, "analyze_device", "auto"))
        if device not in ("auto", "cpu", "cuda"):
            raise TrackingError(
                f"analyze_device in config.json is {device!r}. "
                "Pick one of: auto, cpu, cuda.")
        return cls(model=model, fps=fps,
                   conf=float(getattr(config, "analyze_conf", 0.25)),
                   imgsz=int(getattr(config, "analyze_imgsz", 960)),
                   device=device)

    @property
    def weights(self) -> str:
        return MODELS[self.model]

    def fingerprint(self) -> str:
        """Identifies the settings a cache was built under.

        ``device`` is left out deliberately: CPU and GPU produce the same boxes,
        only slower, so re-running a whole game because a coach unplugged an
        eGPU would be waste, not caution.
        """
        return f"{self.model}/{self.fps:g}/{self.conf:g}/{self.imgsz}"


def resolve_device(requested: str = "auto") -> str:
    """Pick the device to run on, by asking rather than assuming.

    "Probe, don't assume" (CLAUDE.md) applies past ffmpeg encoders: a torch
    build without CUDA, or a machine whose GPU is busy, both report themselves
    honestly, and falling back to CPU beats crashing an overnight pass.
    """
    if requested != "auto":
        return requested
    try:
        import torch
    except ImportError:
        return "cpu"
    return "cuda" if torch.cuda.is_available() else "cpu"


# -- the cache -------------------------------------------------------------


def tracks_folder(library_root: Path) -> Path:
    return folder_for(library_root) / TRACKS_FOLDER


def tracks_path(library_root: Path, play_id: int) -> Path:
    """Gzipped: a six-second play is a few thousand boxes, and a whole season of
    them on a coach's laptop adds up."""
    return tracks_folder(library_root) / f"{play_id}.json.gz"


def save_tracks(library_root: Path, play_id: int, config: TrackConfig,
                frames_data: list[dict]) -> Path:
    """Write a play's tracks, stamped with the settings that produced them."""
    path = tracks_path(library_root, play_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": TRACKS_SCHEMA_VERSION,
        "clip_id": str(play_id),
        "config": asdict(config),
        "fingerprint": config.fingerprint(),
        "frames": frames_data,
    }
    tmp = path.with_suffix(".gz.part")
    with gzip.open(tmp, "wt", encoding="utf-8") as fh:
        json.dump(payload, fh)
    tmp.replace(path)
    return path


def load_tracks(library_root: Path, play_id: int,
                config: TrackConfig | None = None) -> dict | None:
    """Read cached tracks, or None if there are none this run can use.

    None covers all three ways a cache can be unusable — absent, corrupt, or
    built under different settings — because the caller's answer to each is the
    same: run detection for this play. A stale cache is worse than no cache,
    so a fingerprint mismatch is a miss, not a warning a coach would scroll past.
    """
    path = tracks_path(library_root, play_id)
    if not path.exists():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, EOFError, json.JSONDecodeError, UnicodeDecodeError):
        return None
    if data.get("schema_version") != TRACKS_SCHEMA_VERSION:
        return None
    if config is not None and data.get("fingerprint") != config.fingerprint():
        return None
    return data


def cached_play_ids(library_root: Path) -> list[int]:
    """Plays with tracks on disk — what a resumed pass can skip detection for."""
    folder = tracks_folder(library_root)
    if not folder.is_dir():
        return []
    ids = []
    for f in folder.glob("*.json.gz"):
        try:
            ids.append(int(f.name.split(".")[0]))
        except ValueError:
            continue
    return sorted(ids)


# -- the records -----------------------------------------------------------


def frame_record(time_s: float, boxes: list[dict]) -> dict:
    """One sampled frame's worth of tracked people."""
    return {"t": round(float(time_s), 3), "boxes": boxes}


def box_record(track_id: int | None, xyxy, conf: float) -> dict:
    """One detected person.

    ``id`` is None when the tracker hasn't committed to an identity yet —
    ByteTrack holds low-confidence detections back for a few frames. Features
    that need identity across time skip those; features that only count bodies
    in a frame can still use them, which is why they're kept rather than dropped.
    """
    x1, y1, x2, y2 = (round(float(v), 1) for v in xyxy)
    return {"id": int(track_id) if track_id is not None else None,
            "xyxy": [x1, y1, x2, y2], "conf": round(float(conf), 3)}


def count_tracked(data: dict) -> int:
    """Distinct people the tracker followed across a play.

    A sanity check with football in it: eleven a side plus officials means a
    play that tracked four people saw a tight zoom, and one that tracked eighty
    lost identity every frame. Either way the play's other values are suspect.
    """
    ids = set()
    for frame in data.get("frames", []):
        for box in frame.get("boxes", []):
            if box.get("id") is not None:
                ids.add(box["id"])
    return len(ids)


# -- running it ------------------------------------------------------------


class Tracker:
    """Runs YOLO + ByteTrack over play windows, reusing one loaded model.

    Loading weights costs seconds and VRAM, so a whole-game pass builds one of
    these and calls :meth:`run` per play rather than per-play constructing it.
    """

    def __init__(self, config: TrackConfig | None = None):
        self.config = config or TrackConfig()
        self.device = resolve_device(self.config.device)
        self._model = None
        self._tracker = None

    def ensure_loaded(self):
        """Load the model, or explain in words why Analyze can't run here."""
        if self._model is not None:
            return
        if missing_dependencies():
            raise TrackingError(unavailable_message())
        from ultralytics import YOLO
        import supervision as sv
        self._model = YOLO(self.config.weights)
        # A play is one continuous window; identities must not carry across
        # plays, so the tracker is rebuilt per run, not per Tracker.
        self._sv = sv
        self._tracker = None

    def run(self, video: Path, start_s: float, end_s: float) -> list[dict]:
        """Detect and track people across one play window.

        Returns one record per sampled frame, in time order — the shape
        :func:`save_tracks` stores and every feature reads.
        """
        self.ensure_loaded()
        sv = self._sv
        tracker = sv.ByteTrack(frame_rate=int(round(self.config.fps)) or 1)
        out = []
        for t, frame in frames(video, start_s, end_s, fps=self.config.fps):
            result = self._model.predict(
                frame, conf=self.config.conf, imgsz=self.config.imgsz,
                half=self.config.half and self.device.startswith("cuda"),
                device=self.device, classes=[PERSON_CLASS], verbose=False)[0]
            detections = tracker.update_with_detections(
                sv.Detections.from_ultralytics(result))
            boxes = [
                box_record(
                    detections.tracker_id[i] if detections.tracker_id is not None else None,
                    detections.xyxy[i],
                    detections.confidence[i] if detections.confidence is not None else 0.0)
                for i in range(len(detections))
            ]
            out.append(frame_record(t, boxes))
        return out

    def run_cached(self, library_root: Path, play_id: int, video: Path,
                   start_s: float, end_s: float) -> tuple[list[dict], bool]:
        """Tracks for a play, from cache when the settings still match.

        Returns ``(frames, from_cache)``. The flag is what a progress line and a
        dry-run report use to say how much work is actually left.
        """
        hit = load_tracks(library_root, play_id, self.config)
        if hit is not None:
            return hit["frames"], True
        data = self.run(video, start_s, end_s)
        save_tracks(library_root, play_id, self.config, data)
        return data, False
