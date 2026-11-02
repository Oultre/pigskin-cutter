# Pigskin Cutter: Analyze Pass Handoff

Repo: `Oultre/gridiron-cutup` (Python / FastAPI / React)
Goal: add an optional post-cut "Analyze" pass that turns cut plays into structured data, inspired by Statsyuk's video-to-player-data pipeline.

## Ground rules

1. **Read the codebase first.** Map the existing cut pipeline, job queue, storage layout, and React clip viewer before writing code. Summarize what you found and propose where each feature plugs in. Wait for approval before implementing.
2. **Don't break the existing splitter.** Analyze is opt-in, runs after a cut completes, and can be skipped entirely. The normal cut workflow must stay exactly as fast as it is now.
3. **Every feature gets a dry-run mode.** It computes results and writes a report, but does not modify clips, tags, or exports until confirmed.
4. **Everything runs locally.** The target is a desktop with an RTX 2060 (8 GB VRAM). Use small YOLO models (n/s), FP16, and batch or overnight processing. Nothing gets uploaded to cloud services, since the footage is of high school players.
5. **All auto-tags are suggestions.** The UI shows them as pre-filled values a coach confirms or overrides, never as silent final tags.
6. **Put new dependencies in a separate optional install group**, e.g. `pip install .[analyze]`: `ultralytics`, `supervision`, `opencv-python`, and `torch` with CUDA. The base app must still install and run without them.

## Shared foundation (build first)

- **Analyze job type** in the existing queue with statuses (queued, running, done, failed), progress, and per-play resume if interrupted.
- **Frame sampler.** Configurable FPS (default 10) so analysis doesn't process every frame.
- **Detection + tracking module.** YOLO person detection plus ByteTrack via `supervision`. Cache the per-play results to disk so later features reuse them instead of re-running.
- **Per-play JSON sidecar** stored next to each clip (schema below). Every feature writes into it.
- **Settings page toggles** for each feature, model size, sample FPS, and GPU/CPU selection.

### Sidecar schema (v1)

```json
{
  "schema_version": 1,
  "clip_id": "",
  "source_video": "",
  "analyzed_at": "",
  "snap": { "time_s": null, "confidence": null, "method": "motion" },
  "play_end": { "time_s": null, "confidence": null },
  "field": { "hash": null, "yard_line": null, "confidence": null },
  "odk": { "value": null, "offense_color": null, "direction": null, "confidence": null },
  "formation_hint": { "receiver_distribution": null, "backfield": null, "confidence": null },
  "practice": { "period": null, "rep_index": null },
  "tracks_file": null,
  "confirmed": { "hash": false, "yard_line": false, "odk": false, "formation": false }
}
```

## Features, in build order

### 1. Snap and whistle detection
- Detect the pre-snap stillness window (low aggregate player motion near the line), then the snap as a sharp simultaneous motion spike.
- Detect play end as sustained deceleration across tracked players.
- Use it to (a) refine existing clip in/out points and (b) auto-split continuous footage like iPhone or practice film with no camera cuts.
- **Done when:** the dry-run report lists proposed boundary changes per clip with confidence, and on a test game the refined boundaries land within about 0.5 s of a hand-marked snap on most plays.

### 2. Hash and field position
- Detect yard lines and hash marks, then compute a per-frame homography to a standard field template. Handle panning and zooming sideline film.
- At the snap frame, estimate the ball spot and output hash (L/M/R) and yard line.
- Flag low confidence when too few field landmarks are visible (tight zoom).
- **Done when:** hash is correct on the large majority of plays from wide sideline film, and yard line is within about 2 yards.

### 3. ODK and direction
- Cluster jersey colors per play into two teams (plus refs).
- Determine direction of play from motion after the snap.
- Let the user set "our team color" once per game; suggest O/D/K for each play.
- Also flag likely kicking plays from the player spread and motion pattern.
- **Done when:** the ODK suggestion matches hand tags on most plays of a test game.

### 4. Practice rep counting
- In practice mode, count snaps per uploaded video and group them by period, either from gaps between reps or from a user-supplied period schedule.
- Export a rep report (CSV/JSON) per period and total.
- Keep the output format simple so the practice planner app can consume it later.

### 5. Formation hints (lowest confidence, build last)
- From calibrated positions at the snap, suggest receiver distribution (2x2, 3x1, empty, etc.) and backfield set.
- Show these clearly as hints. Don't auto-tag.

### 6. Exports
- Add sidecar data to the existing export flow: CSV with one row per play, using column names that match what Dawgz Byte and Fat Al import (check those apps' import formats and ask if unclear).
- Optional top-down "dots" replay for a play, rendered from tracks plus homography.

## UI changes

- "Analyze" button per game, plus a batch option for multiple games.
- Per-clip panel showing suggested values with confidence and one-tap confirm or override.
- A review queue that sorts low-confidence plays to the top.
- Clear status when analysis is running, done, or unavailable (e.g., no GPU or optional deps not installed).

## Testing

- Build a small labeled test set: one game of sideline film and one practice video, with snap times, hash, yard line, and ODK marked by hand.
- Add a script that runs each feature against the test set and prints accuracy, so regressions show up when models or thresholds change.
- Add unit tests for sidecar read/write, schema versioning, and settings toggles.

## Deliverables from the agent

1. The codebase map and integration plan (before any code).
2. Features implemented in the order above, each behind its own toggle, each with a dry-run mode.
3. A README section covering install of the analyze extras, GPU requirements, and how to run it.
4. The accuracy script and results on the test set.
5. A short list of known limitations per feature.
