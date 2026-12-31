A tiny uv project used by the opt-in doctor tests (`HARNESS_SBX_TESTS=1`): one dependency, pytest in the `dev`
group, a committed `uv.lock`, no `.harness.yaml`. Before the inference fix its baseline install failed with a 403
from files.pythonhosted.org (the install window never opened). `uv.lock` was made with `uv lock`.
