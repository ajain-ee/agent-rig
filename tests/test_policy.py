import os
from textwrap import dedent

import pytest

from conftest import commit_all, git, write_files
from harness import policy as pol
from harness.policy import Source, load_policy, parse_yaml, policy_hash, validate_policy

GOOD = dedent("""\
    checks:
      - id: unit
        run: "uv run pytest -q --junitxml=$HARNESS_OUT/unit.xml"
        reports: { junit: unit.xml }
        tier: 0
""")


def load(repo, task=()):
    return load_policy(repo, git(repo, "rev-parse", "HEAD"), tuple(task))


def errors_of(text: str) -> tuple[str, ...]:
    try:
        data = parse_yaml(text.encode())
    except pol.PolicyYAMLError as exc:
        return (str(exc),)
    return validate_policy(data, "h")[1]


# ---- base commit ----------------------------------------------------------

def test_loads_declared_policy(repo_factory):
    repo = repo_factory({".harness.yaml": GOOD})
    res = load(repo)
    assert res.kind == "declared" and res.notice is None
    (c,) = res.policy.checks
    assert c.id == "unit" and c.source is Source.DECLARED
    assert c.spec.junit == "unit.xml" and c.spec.coverage is None
    assert c.run.startswith("uv run pytest")


def test_working_tree_edit_ignored(repo_factory):
    repo = repo_factory({".harness.yaml": GOOD})
    write_files(repo, {".harness.yaml": "checks: []\n"})
    res = load(repo)
    assert [c.id for c in res.policy.checks] == ["unit"]
    assert res.notice and "differs from base" in res.notice


def test_working_tree_file_removed_notice(repo_factory):
    repo = repo_factory({".harness.yaml": GOOD})
    (repo / ".harness.yaml").unlink()
    res = load(repo)
    assert res.kind == "declared" and res.notice


def test_working_tree_only_policy_is_not_used(repo_factory):
    repo = repo_factory({"README": "x"})
    write_files(repo, {".harness.yaml": GOOD})
    res = load(repo)
    assert res.kind == "absent" and res.policy is None
    assert res.notice and "differs from base" in res.notice


def test_no_policy_at_base(repo_factory):
    res = load(repo_factory({"README": "x"}))
    assert res.kind == "absent" and res.notice is None


def test_symlinked_policy_at_base_is_invalid(repo_factory, tmp_path):
    repo = repo_factory({"real.yaml": GOOD})
    os.symlink("real.yaml", repo / ".harness.yaml")
    commit_all(repo)
    res = load(repo)
    assert res.kind == "invalid" and "regular file" in res.errors[0]


def test_bad_sha_is_invalid_not_crash(repo_factory):
    repo = repo_factory({"a": "b"})
    res = load_policy(repo, "0" * 40)
    assert res.kind == "invalid"


def test_load_from_subdirectory(repo_factory):
    repo = repo_factory({".harness.yaml": GOOD, "sub/x": "1"})
    res = load_policy(repo / "sub", git(repo, "rev-parse", "HEAD"))
    assert res.kind == "declared"


# ---- strict schema --------------------------------------------------------

def test_typo_key_rejected():
    (e,) = errors_of("protectd: [x/**]\n")
    assert "protectd" in e and "unknown key" in e


def test_unknown_key_in_check_names_path():
    errs = errors_of("checks:\n  - id: a\n    run: x\n    timeout_s: 30\n")
    assert any("checks[0].timeout_s" in e for e in errs)


def test_unknown_nested_keys():
    assert any("paths.fast" in e for e in errors_of("paths: {fast: {}}\n"))
    assert any("paths.quick.foo" in e for e in errors_of("paths: {quick: {foo: 1}}\n"))
    assert any("sensors.bar" in e for e in errors_of("sensors: {bar: 1}\n"))
    assert any("network.dns" in e for e in errors_of("network: {dns: []}\n"))
    assert any("checks[0].reports.html" in e
               for e in errors_of("checks:\n  - {id: a, run: x, reports: {html: r.html}}\n"))


def test_wrong_type_tier():
    errs = errors_of("checks:\n  - {id: a, run: x, tier: high}\n")
    assert any("checks[0].tier" in e for e in errs)


@pytest.mark.parametrize("text", [
    "checks: nope\n", "protected: x\n", "may_change: [1]\n", "sandbox: docker\n",
    "paths: {quick: {retries: 1.5}}\n", "paths: {quick: {budget_usd: yes}}\n",
    "sensors: {diff_cover_min: 150}\n", "- a\n- b\n", "checks:\n  - nope\n",
    "checks:\n  - {id: a}\n", "checks:\n  - {run: x}\n", "checks:\n  - {id: 'a b', run: x}\n",
    "checks:\n  - {id: a, run: x, reports: {junit: ../x.xml}}\n",
])
def test_invalid_values_rejected(text):
    assert errors_of(text)


def test_every_key_optional():
    policy, errs = validate_policy(parse_yaml(b"{}"), "h")
    assert not errs and policy.checks == ()
    policy, errs = validate_policy(parse_yaml(b""), "h")
    assert not errs and policy.checks == ()


def test_full_prd_example_is_valid():
    text = dedent("""\
        sandbox: sbx
        checks:
          - id: unit
            run: "uv run pytest -q"
            reports: { junit: unit.xml, coverage: cov.xml }
            run_subset: "uv run pytest -q {files}"
            tier: 0
          - id: lint
            run: "uv run ruff check ."
            tier: 0
        network: { registries: [pypi.org, files.pythonhosted.org] }
        protected: [extra/paths/**]
        generated: [src/api/openapi/**]
        may_change: []
        paths:
          quick:    { budget_usd: 1,  retries: 2, model: claude-sonnet-5-5 }
          standard: { budget_usd: 5,  retries: 3, model: claude-sonnet-5-5, verifier: once, verifier_model: claude-sonnet-5-5 }
          large:    { budget_usd: 20, retries: 3, model: opus-x,   verifier: per-item, verifier_model: claude-sonnet-5-5 }
        sensors: { diff_cover_min: 70, mutation: off, semgrep: off }
    """)
    policy, errs = validate_policy(parse_yaml(text.encode()), "h")
    assert not errs, errs
    assert [c.id for c in policy.checks] == ["unit", "lint"]


def test_other_keys_are_kept():
    policy, _ = validate_policy(parse_yaml(
        b"sandbox: k8s\nprotected: [extra/**]\ngenerated: [g/**]\n"
        b"network: {registries: [pypi.org]}\npaths: {quick: {budget_usd: 1, retries: 2}}\n"
        b"sensors: {diff_cover_min: 70, mutation: off}\n"), "h")
    assert policy.protected == ("extra/**",)
    assert policy.generated == ("g/**",)
    assert policy.network_registries == ("pypi.org",)
    assert policy.sandbox == "k8s"
    assert policy.paths["quick"].budget_usd == 1.0 and policy.paths["quick"].retries == 2
    assert policy.sensors.diff_cover_min == 70.0 and policy.sensors.mutation == "off"


# ---- S5 keys: install, root, registries --------------------------------------

def _v(text):
    return validate_policy(parse_yaml(text.encode()), "h")


def test_install_declared_multistep():
    policy, errs = _v('install: "uv sync --frozen && docker pull postgres:16"\n')
    assert not errs and policy.install == "uv sync --frozen && docker pull postgres:16"


def test_install_absent_and_bad_types():
    assert _v("checks: []\n")[0].install is None
    for bad in ("install: [a, b]\n", "install: ''\n", "install: '  '\n", "install: 3\n"):
        policy, errs = _v(bad)
        assert policy is None and any("install" in e for e in errs), bad


def test_root_default_and_nested():
    assert _v("checks: []\n")[0].root == "."
    assert _v("root: backend\n")[0].root == "backend"
    assert _v("root: ./backend/\n")[0].root == "backend"
    assert _v("root: a/b\n")[0].root == "a/b"


def test_root_must_stay_inside_repo():
    for bad in ("../x", "/etc", "a/../../x", "..", "a\\\\b", "''", "3"):
        policy, errs = _v(f"root: {bad}\n")
        assert policy is None and any("root" in e for e in errs), bad


def test_several_registry_hosts_accepted_and_odd_ones_refused():
    hosts = ["registry-1.docker.io", "auth.docker.io", "production.cloudflare.docker.com",
             "production.cloudfront.docker.com", "pypi.org", "localhost:8080"]
    policy, errs = _v("network: {registries: [%s]}\n" % ", ".join(hosts))
    assert not errs and policy.network_registries == tuple(hosts)
    for bad in ("-x", "a b", "a;b", "https://pypi.org", "a/b", "$(id)"):
        policy, errs = _v(f"network: {{registries: ['{bad}']}}\n")
        assert policy is None and any("registries[0]" in e for e in errs), bad


def test_registry_list_is_part_of_the_policy_hash():
    from harness.policy import policy_hash
    assert policy_hash(b"network: {registries: [pypi.org]}\n") != policy_hash(b"network: {registries: [pypi.org, auth.docker.io]}\n")


# ---- safe YAML ------------------------------------------------------------

def test_duplicate_top_level_key():
    (e,) = errors_of("checks: []\nchecks: []\n")
    assert "duplicate key 'checks'" in e


def test_duplicate_key_inside_check():
    (e,) = errors_of("checks:\n  - id: a\n    run: x\n    run: y\n")
    assert "duplicate key 'run'" in e


def test_alias_and_anchor_rejected():
    assert errors_of("a: &x [1]\nb: *x\n")
    assert errors_of("protected: &x [a]\n")


def test_explicit_and_python_tags_rejected():
    assert errors_of("sandbox: !!str sbx\n")
    assert errors_of("sandbox: !!python/object/apply:os.system [id]\n")


def test_non_string_keys_rejected():
    assert errors_of("1: a\n")


def test_multiple_documents_and_garbage_rejected():
    assert errors_of("a: 1\n---\nb: 2\n")
    assert errors_of("checks: [unclosed\n")
    assert errors_of("\t\tbad: [\n")


def test_invalid_utf8_and_oversized_rejected():
    with pytest.raises(pol.PolicyYAMLError):
        parse_yaml(b"\xff\xfe\x00bad")
    with pytest.raises(pol.PolicyYAMLError):
        parse_yaml(b"a: " + b"x" * pol.MAX_POLICY_BYTES)


def test_deeply_nested_is_an_error_not_a_crash():
    assert errors_of("[" * 5000 + "]" * 5000)


# ---- CheckSpec production -------------------------------------------------

def test_reports_and_subset_map_to_checkspec():
    text = "checks:\n  - id: unit\n    run: r\n    reports: {junit: unit.xml}\n    run_subset: 'r {files}'\n"
    policy, _ = validate_policy(parse_yaml(text.encode()), "h")
    (c,) = policy.checks
    assert c.spec.junit == "unit.xml" and c.spec.has_run_subset is True
    assert c.run_subset == "r {files}"
    other, _ = validate_policy(parse_yaml(b"checks:\n  - {id: l, run: r}\n"), "h")
    assert other.checks[0].spec.has_run_subset is False and other.checks[0].run_subset is None


def test_may_change_merged_from_repo_task_and_check():
    text = "may_change: [a/**]\nchecks:\n  - {id: unit, run: r, may_change: [c/**, a/**]}\n"
    policy, _ = validate_policy(parse_yaml(text.encode()), "h", ("b/**",))
    assert policy.checks[0].spec.may_change == ("a/**", "b/**", "c/**")
    assert policy.may_change == ("a/**",)


def test_duplicate_check_ids():
    (e,) = errors_of("checks:\n  - {id: unit, run: a}\n  - {id: unit, run: b}\n")
    assert "duplicate check id 'unit'" in e


def test_loader_passes_task_may_change(repo_factory):
    repo = repo_factory({".harness.yaml": GOOD})
    res = load(repo, ["x/**"])
    assert res.policy.checks[0].spec.may_change == ("x/**",)


# ---- hash -----------------------------------------------------------------

def test_hash_changes_with_whitespace_and_is_stable(repo_factory):
    a = repo_factory({".harness.yaml": GOOD})
    b = repo_factory({".harness.yaml": GOOD + "\n"})
    ha, hb = load(a).policy.sha256, load(b).policy.sha256
    assert ha != hb
    assert ha == load(a).policy.sha256 == policy_hash(GOOD.encode())


# ---- invalid outcomes -----------------------------------------------------

def test_invalid_file_reports_errors(repo_factory):
    repo = repo_factory({".harness.yaml": "checks: [unclosed\n"})
    res = load(repo)
    assert res.kind == "invalid" and res.policy is None and res.errors


def test_empty_checks_list_is_declared_with_no_checks(repo_factory):
    res = load(repo_factory({".harness.yaml": "checks: []\n"}))
    assert res.kind == "declared" and res.policy.checks == ()


# ---- S11: report patterns and stability ------------------------------------------------------

def spec_of(text):
    policy, errs = validate_policy(parse_yaml(text.encode()), "h")
    assert not errs, errs
    return policy.checks[0].spec


def test_junit_accepts_a_list_of_root_relative_patterns():
    s = spec_of("checks:\n  - id: unit\n    run: mvn test\n    reports: {junit: ['target/surefire-reports/TEST-*.xml']}\n")
    assert s.junit == ("target/surefire-reports/TEST-*.xml",)


def test_stability_defaults():
    st = spec_of("checks:\n  - {id: a, run: x}\n").stability
    assert (st.min_runs, st.max_runs, st.unstable_threshold) == (2, 3, 0.20)


def test_stability_keys_are_read():
    st = spec_of("checks:\n  - id: a\n    run: x\n    stability: {max_runs: 4, unstable_threshold: 0.3}\n").stability
    assert (st.min_runs, st.max_runs, st.unstable_threshold) == (2, 4, 0.3)


@pytest.mark.parametrize("pattern", ["/abs/TEST-*.xml", "../x/*.xml", "a/../b/*.xml", "target/", "pom.xml", "*.xml",
                                     ".github/workflows/*.xml", "vendor/*.xml", "a//b.xml"])
def test_unsafe_report_patterns_are_rejected(pattern):
    errs = errors_of(f"checks:\n  - id: unit\n    run: x\n    reports: {{junit: ['{pattern}']}}\n")
    assert any("checks[0].reports.junit[0]" in e and "unit" in e for e in errs), (pattern, errs)


def test_a_pattern_matching_a_repo_protected_path_is_rejected():
    errs = errors_of("protected: ['gen/']\nchecks:\n  - {id: u, run: x, reports: {junit: ['gen/out/*.xml']}}\n")
    assert any("protected" in e for e in errs)


@pytest.mark.parametrize("stab,key", [
    ("{max_runs: 9}", "max_runs"), ("{min_runs: 4, max_runs: 3}", "min_runs"),
    ("{unstable_threshold: 1.5}", "unstable_threshold"), ("{unstable_threshold: -0.1}", "unstable_threshold"),
    ("{min_runs: 1}", "min_runs"), ("{colour: red}", "colour"), ("nope", "stability"),
])
def test_invalid_stability_values_name_the_key(stab, key):
    errs = errors_of(f"checks:\n  - {{id: a, run: x, stability: {stab}}}\n")
    assert any(f"checks[0].stability" in e and key in e for e in errs), errs


def test_the_cap_error_names_the_cap():
    assert any("cap of 5" in e for e in errors_of("checks:\n  - {id: a, run: x, stability: {max_runs: 9}}\n"))


def test_stability_is_part_of_the_policy_hash(repo_factory):
    a = repo_factory({".harness.yaml": GOOD})
    b = repo_factory({".harness.yaml": GOOD + "    stability: {max_runs: 4}\n"})
    assert load(a).policy.sha256 != load(b).policy.sha256
    assert load(b).policy.checks[0].spec.stability.max_runs == 4
