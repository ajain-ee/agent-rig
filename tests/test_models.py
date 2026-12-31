"""Spec: harness-setup (pinned models), model-injector (no aliases)."""

import re

from harness import models


def test_pinned_models_are_explicit_ids_not_aliases():
    assert models.PINNED_MODELS == ("claude-sonnet-5-5", "claude-haiku-4-5")
    for model in models.PINNED_MODELS:
        assert re.fullmatch(r"claude-[a-z]+-\d+(-\d+)?", model), model
    assert not {"sonnet", "opus", "haiku"} & set(models.PINNED_MODELS)


def test_tested_claude_version_is_a_triple():
    assert len(models.TESTED_CLAUDE_VERSION) == 3 and all(isinstance(p, int) for p in models.TESTED_CLAUDE_VERSION)
