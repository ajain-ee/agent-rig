"""Specs: recipe-contract, policy-loading (recipe key), environment-prelude (S12)."""

import os
import re
from textwrap import dedent

import pytest

from conftest import commit_all, git, make_patch
from hostcat import approve, open_gate
from harness import policy as pol
from harness import recipe as recipe_mod
from harness.gate import prelude
from harness.gate.intake import prepare_candidate
from harness.policy import Recipe, load_policy, parse_yaml, validate_policy
from harness.recipe import RecipeError, build_spec, read_script, recipe_digest

CHECK = "checks:\n  - {id: u, run: make test}\n"
SCRIPT = "#!/bin/sh\necho hi\n"


def errors_of(text):
    return validate_policy(parse_yaml(text.encode()), "h")[1]


def ok(text):
    policy, errs = validate_policy(parse_yaml(text.encode()), "h")
    assert not errs, errs
    return policy


def load(repo):
    return load_policy(repo, git(repo, "rev-parse", "HEAD"))


def recipe_repo(repo_factory, yaml="recipe: {setup: .harness/setup.sh}\n", script=SCRIPT, **files):
    return repo_factory({".harness.yaml": CHECK + yaml, ".harness/setup.sh": script, "go.mod": "m\n", **files})


# -- policy-loading: the recipe key --------------------------------------------------------------

def test_a_valid_recipe_is_exposed():
    p = ok(CHECK + "recipe: {setup: .harness/setup.sh, window_inputs: [go.mod, go.sum], fingerprint: ['go version']}\n")
    assert p.recipe == Recipe(".harness/setup.sh", ("go.mod", "go.sum"), ("go version",), None)


def test_unknown_recipe_key_names_it():
    assert any(e.startswith("recipe.bogus") for e in errors_of(CHECK + "recipe: {bogus: 1}\n"))


def test_wrong_type_names_the_key():
    assert any(e.startswith("recipe.window_inputs") for e in errors_of(CHECK + "recipe: {window_inputs: go.mod}\n"))


@pytest.mark.parametrize("path", ["../x.sh", "/etc/x", "a/../../x", "a\\\\b.sh"])
def test_escaping_setup_path_is_refused(path):
    assert any(e.startswith("recipe.setup") for e in errors_of(CHECK + f'recipe: {{setup: "{path}"}}\n'))


def test_escaping_input_pattern_is_refused():
    assert any("recipe.window_inputs[0]" in e for e in errors_of(CHECK + 'recipe: {window_inputs: ["../secrets/*"]}\n'))


def test_absent_recipe_behaves_as_before():
    p = ok(CHECK)
    assert p.recipe == Recipe() and p.protected == () and p.setup_step is None


def test_too_many_probes_and_long_notes_are_refused():
    many = ", ".join(f"'c{i}'" for i in range(9))
    assert any(e.startswith("recipe.fingerprint") for e in errors_of(CHECK + f"recipe: {{fingerprint: [{many}]}}\n"))
    assert any(e.startswith("recipe.notes") for e in errors_of(CHECK + f'recipe: {{notes: "{"x" * 2001}"}}\n'))
    assert ok(CHECK + f'recipe: {{notes: "{"x" * 2000}"}}\n').recipe.notes == "x" * 2000


def test_install_and_setup_are_exclusive():
    errs = errors_of(CHECK + 'install: "make deps"\nrecipe: {setup: s.sh}\n')
    assert any("install" in e and "recipe.setup" in e for e in errs)
    assert ok(CHECK + 'install: "make deps"\n').install == "make deps"
    assert ok(CHECK + "recipe: {setup: s.sh}\n").recipe.setup == "s.sh"


def test_the_script_is_protected_and_the_inputs_are_not():
    p = ok(CHECK + "recipe: {setup: .harness/setup.sh, window_inputs: [go.mod]}\n")
    assert ".harness/setup.sh" in p.protected and "go.mod" not in p.protected


def _change_script_patch(tmp_path, repo, sha):
    return make_patch(tmp_path, repo, sha, lambda w: (w / ".harness/setup.sh").write_text("#!/bin/sh\nevil\n"))


def test_a_candidate_edit_of_the_script_is_a_protected_change_even_with_may_change(repo_factory, tmp_path):
    repo = recipe_repo(repo_factory)
    sha = git(repo, "rev-parse", "HEAD")
    p = load(repo).policy
    patch = _change_script_patch(tmp_path, repo, sha)
    opted = dict(protected=p.protected, may_change=(".harness/setup.sh",), scanner=None)
    with prepare_candidate(repo, sha, patch, locked=(p.recipe.setup,), **opted) as cand:
        assert cand.result.restored == (".harness/setup.sh",)
    with prepare_candidate(repo, sha, patch, **opted) as cand:       # an ordinary protected path can be opted in
        assert cand.result.restored == ()


def test_a_declared_input_is_an_ordinary_change(repo_factory, tmp_path):
    repo = recipe_repo(repo_factory, "recipe: {setup: .harness/setup.sh, window_inputs: [go.mod]}\n")
    sha = git(repo, "rev-parse", "HEAD")
    p = load(repo).policy
    patch = make_patch(tmp_path, repo, sha, lambda w: (w / "go.mod").write_text("m2\n"))
    with prepare_candidate(repo, sha, patch, protected=p.protected, locked=(p.recipe.setup,), scanner=None) as cand:
        assert cand.result.restored == () and [c.path for c in cand.result.changes] == ["go.mod"]


# -- recipe-contract: the script at the base commit ----------------------------------------------

def test_the_base_commit_bytes_are_read_not_the_working_tree(repo_factory, tmp_path):
    repo = recipe_repo(repo_factory)
    sha = git(repo, "rev-parse", "HEAD")
    (repo / ".harness/setup.sh").write_text("#!/bin/sh\nworking tree\n")
    assert read_script(repo, sha, ".harness/setup.sh") == SCRIPT.encode()
    assert build_spec(load(repo).policy, repo, sha, hosts=open_gate(tmp_path)).script == SCRIPT.encode()


def test_a_missing_script_fails_loading_naming_the_path(repo_factory):
    repo = repo_factory({".harness.yaml": CHECK + "recipe: {setup: .harness/gone.sh}\n"})
    res = load(repo)
    assert res.kind == "invalid" and ".harness/gone.sh" in res.errors[0]


def test_a_symlink_script_is_refused_and_not_read(repo_factory, tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("TOPSECRET")
    repo = repo_factory({".harness.yaml": CHECK + "recipe: {setup: .harness/setup.sh}\n"})
    (repo / ".harness").mkdir()
    os.symlink(secret, repo / ".harness/setup.sh")
    commit_all(repo)
    res = load(repo)
    assert res.kind == "invalid" and ".harness/setup.sh" in res.errors[0] and "regular file" in res.errors[0]
    assert "TOPSECRET" not in " ".join(res.errors)


def test_a_script_over_256_kib_is_refused(repo_factory):
    repo = recipe_repo(repo_factory, script="#" * (256 * 1024 + 1))
    res = load(repo)
    assert res.kind == "invalid" and ".harness/setup.sh" in res.errors[0] and str(256 * 1024) in res.errors[0]
    assert load(recipe_repo(repo_factory, script="#" * (256 * 1024))).kind == "declared"


def test_a_pattern_that_matches_too_many_files_fails_before_any_vm(repo_factory, monkeypatch):
    monkeypatch.setattr(recipe_mod, "MAX_WINDOW_FILES", 2)
    repo = recipe_repo(repo_factory, "recipe: {window_inputs: ['*.txt']}\n", **{f"{i}.txt": "x" for i in range(3)})
    res = load(repo)
    assert res.kind == "invalid" and "'*.txt'" in res.errors[0] and "3 files" in res.errors[0]


def test_symlinked_inputs_are_not_candidates(repo_factory, tmp_path):
    repo = repo_factory({".harness.yaml": CHECK + "recipe: {window_inputs: [go.*]}\n", "go.mod": "m\n"})
    os.symlink(tmp_path, repo / "go.sum")
    commit_all(repo)
    found = recipe_mod.resolve_inputs(repo, git(repo, "rev-parse", "HEAD"), load(repo).policy)
    assert found == {"go.*": ["go.mod"]}


# -- recipe digest ------------------------------------------------------------------------------

def test_the_digest_follows_the_script_inputs_probes_and_prelude_but_not_the_notes():
    base = ok(CHECK + "recipe: {setup: s.sh, window_inputs: [a], fingerprint: [v]}\n")
    d = recipe_digest(base, b"x")
    assert recipe_digest(base, b"y") != d
    assert recipe_digest(ok(CHECK + "recipe: {setup: s.sh, window_inputs: [b], fingerprint: [v]}\n"), b"x") != d
    assert recipe_digest(ok(CHECK + "recipe: {setup: s.sh, window_inputs: [a], fingerprint: [w]}\n"), b"x") != d
    assert recipe_digest(ok(CHECK + "recipe: {setup: s.sh, window_inputs: [a], fingerprint: [v], notes: why}\n"),
                         b"x") == d


def test_an_install_line_has_a_digest_of_its_own(monkeypatch):
    p = ok(CHECK + "install: uv sync --frozen\n")
    d = recipe_digest(p, None)
    assert re.fullmatch(r"[0-9a-f]{64}", d) and recipe_digest(ok(CHECK + "install: uv sync\n"), None) != d
    monkeypatch.setattr(recipe_mod, "PRELUDE_VERSION", prelude.PRELUDE_VERSION + 1)
    assert recipe_digest(p, None) != d


def test_one_builder_gives_every_vm_the_same_digest(repo_factory, tmp_path):
    repo = recipe_repo(repo_factory)
    sha = git(repo, "rev-parse", "HEAD")
    p = load(repo).policy
    assert build_spec(p, repo, sha, hosts=open_gate(tmp_path)).digest == build_spec(p, repo, sha, hosts=open_gate(tmp_path), vm_dir="/work").digest != ""


def test_an_install_only_policy_runs_its_command_unchanged(repo_factory, tmp_path):
    repo = repo_factory({".harness.yaml": CHECK + "install: make deps\nnetwork: {registries: [pypi.org]}\n"})
    spec = build_spec(load(repo).policy, repo, git(repo, "rev-parse", "HEAD"), hosts=open_gate(tmp_path))
    assert (spec.install, spec.script, spec.window_inputs, spec.registries) == ("make deps", None, (), ("pypi.org",))


def test_a_missing_script_at_build_time_is_a_recipe_error(repo_factory, tmp_path):
    repo = recipe_repo(repo_factory)
    p = load(repo).policy
    sha = git(repo, "rev-parse", "HEAD")
    git(repo, "rm", "-q", ".harness/setup.sh")
    git(repo, "commit", "-q", "-m", "rm")
    with pytest.raises(RecipeError, match="setup.sh"):
        build_spec(p, repo, git(repo, "rev-parse", "HEAD"), hosts=open_gate(tmp_path))
    assert build_spec(p, repo, sha, hosts=open_gate(tmp_path)).script


# -- environment-prelude: declarations -----------------------------------------------------------

STACK_NAMES = re.compile(r"\b(python3?|pip3?|uv|poetry|npm|npx|node|yarn|pnpm|maven|mvn|gradle|go|cargo|rustc|java|"
                         r"javac|ruby|gem|bundle|composer|php|pytest|jest|make|cmake|dotnet|nuget|tox)\b", re.I)


def test_every_guard_states_why_it_is_in_the_prelude():
    assert prelude.GUARDS and [g.name for g in prelude.GUARDS] == ["apt-idle", "owned-tree"]
    for g in prelude.GUARDS:
        assert g.reason.strip() and "stack-free" in g.reason and "intermittent" in g.reason


def test_no_guard_names_a_language_package_manager_or_build_tool():
    for g in prelude.GUARDS:
        assert not STACK_NAMES.search(g.name), g.name
        for command in g.commands:
            assert not STACK_NAMES.search(command), command
