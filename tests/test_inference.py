import json

from conftest import git, write_files
from harness.inference import infer_checks
from harness.policy import Source, load_policy


def infer(repo, task=()):
    return infer_checks(repo, git(repo, "rev-parse", "HEAD"), tuple(task))


def test_pytest_from_pyproject(repo_factory):
    p = infer(repo_factory({"pyproject.toml": "[project]\nname='x'\n"}))
    (c,) = p.checks
    assert c.id == "pytest" and c.run == "uv run pytest -q" and p.install is None
    assert p.source is Source.INFERRED and c.source is Source.INFERRED


def test_node_with_test_script(repo_factory):
    p = infer(repo_factory({"package.json": json.dumps({"scripts": {"test": "jest"}})}))
    assert [(c.id, c.run) for c in p.checks] == [("npm-test", "npm test")]


def test_package_json_without_test_script(repo_factory):
    assert infer(repo_factory({"package.json": json.dumps({"scripts": {"build": "x"}})})) is None
    assert infer(repo_factory({"package.json": json.dumps({"name": "x"})})) is None


def test_go_maven_make(repo_factory):
    p = infer(repo_factory({"go.mod": "module x\n", "pom.xml": "<project/>",
                            "Makefile": "build:\n\techo\n\ntest:\n\tpytest\n"}))
    assert {c.run for c in p.checks} == {"go test ./...", "make test", "mvn -q test"}


def test_makefile_without_test_target(repo_factory):
    assert infer(repo_factory({"Makefile": "build:\n\techo\n# test: nope\ntest_data:\n\techo\n"})) is None


def test_multiple_manifests_distinct_ids(repo_factory):
    p = infer(repo_factory({"pyproject.toml": "x", "go.mod": "module x\n"}))
    ids = [c.id for c in p.checks]
    assert len(ids) == 2 and len(set(ids)) == 2


def test_unreadable_manifest_ignored(repo_factory):
    assert infer(repo_factory({"package.json": "{not json"})) is None
    assert infer(repo_factory({"package.json": b"\xff\xfe"})) is None
    assert infer(repo_factory({"package.json": "[1,2]"})) is None


def test_working_tree_manifest_ignored(repo_factory):
    repo = repo_factory({"README": "x"})
    write_files(repo, {"go.mod": "module x\n"})
    assert infer(repo) is None


def test_symlinked_manifest_ignored(repo_factory):
    import os
    from conftest import commit_all
    repo = repo_factory({"real": "x"})
    os.symlink("real", repo / "go.mod")
    commit_all(repo)
    assert infer(repo) is None


def test_inferred_checks_are_exit_code_only(repo_factory):
    (c,) = infer(repo_factory({"pyproject.toml": "x"}), ["t/**"]).checks
    assert c.spec.junit is None and c.spec.coverage is None
    assert c.spec.has_run_subset is False and c.run_subset is None
    assert c.spec.may_change == ("t/**",)


def test_empty_repo(repo_factory):
    assert infer(repo_factory({"README": "x"})) is None


def test_hash_is_stable_and_depends_on_commands(repo_factory):
    a = infer(repo_factory({"pyproject.toml": "x"}))
    b = infer(repo_factory({"pyproject.toml": "y"}))
    c = infer(repo_factory({"go.mod": "module x\n"}))
    assert a.sha256 == b.sha256 != c.sha256


def test_declared_policy_present_means_loader_says_declared(repo_factory):
    repo = repo_factory({".harness.yaml": "checks: []\n", "pyproject.toml": "x"})
    assert load_policy(repo, git(repo, "rev-parse", "HEAD")).kind == "declared"


def test_uv_lock_gives_install_and_no_sync_check(repo_factory):
    p = infer(repo_factory({"pyproject.toml": "[project]\nname='x'\n", "uv.lock": "version = 1\n"}))
    (c,) = p.checks
    assert p.install == "uv sync --frozen" and c.run == "uv run --no-sync pytest -q"
    assert c.source is Source.INFERRED and p.root == "."


def test_pyproject_without_lockfile_has_no_install(repo_factory):
    p = infer(repo_factory({"pyproject.toml": "x"}))
    assert p.install is None and p.checks[0].run == "uv run pytest -q"


def test_lockfile_in_working_tree_only_is_ignored(repo_factory):
    repo = repo_factory({"pyproject.toml": "x"})
    (repo / "uv.lock").write_text("version = 1\n")
    p = infer(repo)
    assert p.install is None and p.checks[0].run == "uv run pytest -q"


def test_large_lockfile_still_counts(repo_factory):
    p = infer(repo_factory({"pyproject.toml": "x", "uv.lock": "#" * (2 * 1024 * 1024)}))
    assert p.install == "uv sync --frozen"


def test_lockfile_alone_infers_nothing(repo_factory):
    assert infer(repo_factory({"uv.lock": "version = 1\n"})) is None


# -- registries for an inferred install (change s8-doctor-and-init) --------------------------------

def test_an_inferred_install_carries_the_registries_so_the_window_opens(repo_factory):
    p = infer(repo_factory({"pyproject.toml": "[project]\nname='x'\n", "uv.lock": "version = 1\n"}))
    assert p.install == "uv sync --frozen" and p.network_registries == ("pypi.org", "files.pythonhosted.org")


def test_no_install_means_no_registries(repo_factory):
    assert infer(repo_factory({"pyproject.toml": "x"})).network_registries == ()
    assert infer(repo_factory({"go.mod": "module x\n"})).network_registries == ()


def test_a_lockfile_in_the_working_tree_only_gives_no_registries(repo_factory):
    repo = repo_factory({"pyproject.toml": "x"})
    (repo / "uv.lock").write_text("version = 1\n")
    assert infer(repo).network_registries == ()


def test_registries_are_not_part_of_the_policy_hash_or_the_baseline_key(repo_factory):
    import dataclasses
    import hashlib
    from harness.gate.baseline import baseline_key
    p = infer(repo_factory({"pyproject.toml": "x", "uv.lock": "version = 1\n"}))
    lines = b"".join(f"{c.id}\t{c.run}\n".encode() for c in p.checks)
    assert p.sha256 == hashlib.sha256(lines).hexdigest()             # the id and command lines only
    bare = dataclasses.replace(p, network_registries=())
    key = lambda q: baseline_key("a" * 40, q.sha256, q.install, "sbx v0", root=q.root).key()
    assert key(p) == key(bare)                                       # a failed baseline is never cached, so no stale entry


def test_a_declared_policy_is_not_given_registries(repo_factory):
    repo = repo_factory({".harness.yaml": "checks:\n  - {id: a, run: x}\ninstall: uv sync --frozen\n",
                         "pyproject.toml": "x", "uv.lock": "version = 1\n"})
    load = load_policy(repo, git(repo, "rev-parse", "HEAD"))
    assert load.kind == "declared" and load.policy.network_registries == ()
