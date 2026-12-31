"""Models and Claude Code version the harness is tested with (design D13).

Pinned per harness release, never taken from a repo's policy. Explicit IDs only:
aliases such as ``sonnet`` silently fall back to another model (PRD §13).
"""

from __future__ import annotations

WRITER_MODEL = "claude-sonnet-5-5"
CHEAP_MODEL = "claude-haiku-4-5"

#: Every model ID the harness calls; ``harness setup`` canary-calls each one.
PINNED_MODELS: tuple[str, ...] = (WRITER_MODEL, CHEAP_MODEL)

#: The Claude Code version shipped in the ``claude`` sandbox image the harness was tested with.
TESTED_CLAUDE_VERSION: tuple[int, int, int] = (2, 1, 358)
