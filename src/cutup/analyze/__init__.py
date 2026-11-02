"""The Analyze pass: turn cut plays into structured data.

Opt-in and strictly after the fact. The cut pipeline never waits on it, never
imports it, and works unchanged when none of the optional dependencies are
installed — `available()` is the one thing the rest of the app asks.

Everything here produces *suggestions*. Values land as tags with
``source='analyzed'`` and a confidence below 1.0, so they show as guesses in the
grid, `--confirmed-only` excludes them, and the existing Chart panel already
renders them as confirm-or-override. Nothing is ever silently tagged
(CLAUDE.md).
"""

from __future__ import annotations

#: Tag source for anything this package produces. Distinct from 'derived'
#: (football arithmetic) and 'ocr' (read off the score bug) so a coach can tell
#: where a value came from, and so a re-run can replace only its own work.
ANALYZE_SOURCE = "analyzed"


def missing_dependencies() -> list[str]:
    """Which Analyze extras aren't installed. Empty means it can run."""
    missing = []
    for module, package in (("ultralytics", "ultralytics"),
                            ("supervision", "supervision"),
                            ("torch", "torch")):
        try:
            __import__(module)
        except ImportError:
            missing.append(package)
    return missing


def available() -> bool:
    """True when the Analyze pass can actually run on this machine."""
    return not missing_dependencies()


def unavailable_message() -> str:
    """A legible reason, for a coach who has never heard of torch."""
    missing = missing_dependencies()
    if not missing:
        return ""
    return ("The Analyze pass isn't installed on this computer. "
            "It needs " + ", ".join(missing) + " — install them with "
            "`pip install pigskin-cutter[analyze]`. "
            "Everything else in the app works without it.")
