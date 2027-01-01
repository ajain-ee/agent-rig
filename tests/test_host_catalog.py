"""Spec: host-catalog and host-queue. Fake sandbox for 'never called'; real files and processes for the queue."""

import io
import json
import multiprocessing
import os
import stat
from pathlib import Path

import pytest

from conftest import git
from fakesbx import FakeSbx
from hostcat import approve, checked_spec, open_gate
from test_doctor import GOOD as DOCTOR_POLICY, uv
from test_setup import healthy
from harness import hosts as H, orchestrate, runstore
from harness.doctor import doctor_command
from harness.gate.baseline import BaselineCache, run_baseline
from harness.gate.gate import GateInfra, run_gate, runnable_checks
from harness.gate.prepare import PrepareSpec, WindowNotAuthorised, prepare
from harness.policy import Policy, PolicyCheck, Source, load_policy
from harness.recipe import HostsNotApproved, RecipeError, build_spec
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import CheckSpec


def write(root, text):
    root.mkdir(parents=True, exist_ok=True)
    (root / "hosts.yaml").write_text(text)


def load(root, text):
    write(root, text)
    return H.load_catalog(root)


def entry(host, extra=""):
    return f"version: 1\nhosts:\n  - host: {host}\n    ecosystem: python\n{extra}"


# -- catalog: location, validation, matching -----------------------------------------------------------------------

def test_valid_catalog_loads_and_approves(tmp_path):
    c = load(tmp_path, entry("pypi.org"))
    assert c.ok and c.approves("pypi.org") and c.path == tmp_path / "hosts.yaml"


def test_default_location_follows_harness_home(monkeypatch, tmp_path):
    monkeypatch.setenv("HARNESS_HOME", str(tmp_path / "srv"))
    assert H.catalog_path(runstore.store_root()) == tmp_path / "srv" / "hosts.yaml"
    monkeypatch.delenv("HARNESS_HOME")
    assert H.catalog_path(runstore.store_root()) == Path.home() / ".harness" / "hosts.yaml"


@pytest.mark.parametrize("host", ["*", "*.com", "a*b.example.com", "pypi.org.", "PyPI.org", "a b.org", "x.org:0",
                                  "x.org:99999", "*.a*.org", "a.*.org"])
def test_bad_hosts_are_rejected(tmp_path, host):
    c = load(tmp_path, entry(f'"{host}"'))
    assert not c.ok and c.reason == H.CATALOG_INVALID and not c.approves("pypi.org")


@pytest.mark.parametrize("host", ["*.gradle.org", "registry.example.org:8443", "a.b.c"])
def test_good_hosts_are_accepted(tmp_path, host):
    assert load(tmp_path, entry(f'"{host}"')).ok


@pytest.mark.parametrize("text,needle", [
    ("version: 1\nhosts:\n  - {host: a.org, ecosystem: x, methods: [GET]}\n", "methods"),
    ("version: 2\nhosts: []\n", "supported"),
    ("hosts: []\n", "version"),
    ("version: 1\nextra: 1\nhosts: []\n", "extra"),
    ("version: 1\nhosts:\n  - {host: PyPI.org, ecosystem: x}\n  - {host: pypi.org, ecosystem: x}\n", "duplicate"),
    ("version: 1\nhosts:\n  - {host: pypi.org}\n", "ecosystem"),
    ("version: 1\nhosts:\n  - {host: pypi.org, ecosystem: x, risk: sketchy}\n", "multi-tenant"),
    ("version: 1\nhosts:\n  - {host: pypi.org, ecosystem: Python}\n", "ecosystem"),
    ("version: 1\nhosts: &a []\n", "anchors"),
    ("version: 1\nhosts: []\nhosts: []\n", "duplicate key"),
])
def test_validation_errors_name_the_problem(tmp_path, text, needle):
    c = load(tmp_path, text)
    assert not c.ok and needle in c.detail


def test_duplicate_detected_before_host_grammar(tmp_path):
    c = load(tmp_path, "version: 1\nhosts:\n  - {host: pypi.org, ecosystem: x}\n  - {host: pypi.org, ecosystem: x}\n")
    assert "duplicate" in c.detail


def test_missing_catalog(tmp_path):
    c = H.load_catalog(tmp_path)
    assert c.reason == H.NO_CATALOG and not c.approves("pypi.org")


def test_symlinked_catalog_is_invalid(tmp_path):
    real = tmp_path / "real.yaml"
    real.write_text(entry("pypi.org"))
    os.symlink(real, tmp_path / "hosts.yaml")
    c = H.load_catalog(tmp_path)
    assert c.reason == H.CATALOG_INVALID and not c.approves("pypi.org")


def test_oversized_catalog_is_invalid(tmp_path):
    c = load(tmp_path, entry("pypi.org") + "# " + "x" * H.MAX_CATALOG_BYTES)
    assert c.reason == H.CATALOG_INVALID and "bytes" in c.detail


def test_matching_is_exact_and_case_insensitive(tmp_path):
    c = load(tmp_path, "version: 1\nhosts:\n  - {host: pypi.org, ecosystem: x}\n  - {host: '*.gradle.org', ecosystem: x}\n"
                       "  - {host: 'r.example.org', ecosystem: x}\n")
    assert c.approves("PyPI.org") and c.approves("*.gradle.org")
    assert not c.approves("plugins.gradle.org") and not c.approves("r.example.org:8443")
    assert not c.approves("pypi.org:443")


def test_kit_hosts_are_eight_and_a_catalog_entry_for_one_changes_nothing(tmp_path):
    assert len(H.KIT_HOSTS) == 8
    assert load(tmp_path, entry("api.anthropic.com")).approves("api.anthropic.com")


def test_repository_policy_cannot_name_a_catalog(repo_factory):
    repo = repo_factory({".harness.yaml": "checks: [{id: a, run: x}]\nnetwork: {catalog: ./hosts.yaml}\n",
                         "hosts.yaml": entry("evil.example")})
    res = load_policy(repo, git(repo, "rev-parse", "HEAD"))
    assert res.kind == "invalid" and "catalog" in " ".join(res.errors)


def test_snippet_is_the_same_text_for_everyone(tmp_path):
    a = H.snippet(["a.org", "b.org"], tmp_path / "hosts.yaml")
    assert a == H.snippet(["a.org", "b.org"], tmp_path / "hosts.yaml")
    assert "host: a.org" in a and "<ecosystem>" in a and "version: 1" in a


# -- queue ---------------------------------------------------------------------------------------------------------

def test_record_one_line_per_host_with_mode_0600(tmp_path):
    assert H.record_denials(tmp_path, ["a.example", "b.example"], run_id="r1", recipe_digest="d", reason=H.NO_CATALOG) is None
    path = tmp_path / "hosts" / "pending.jsonl"
    recs = [json.loads(l) for l in path.read_text().splitlines()]
    assert [r["host"] for r in recs] == ["a.example", "b.example"]
    assert all(r["run_id"] == "r1" and r["recipe_digest"] == "d" and r["reason"] == "no-catalog" and r["ts"] for r in recs)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_symlinked_queue_is_not_written_through(tmp_path):
    (tmp_path / "hosts").mkdir()
    target = tmp_path / "elsewhere"
    target.write_text("")
    os.symlink(target, tmp_path / "hosts" / "pending.jsonl")
    note = H.record_denials(tmp_path, ["a.example"], run_id="r", recipe_digest="d", reason=H.NOT_IN_CATALOG)
    assert note and "not updated" in note and target.read_text() == ""


def _append(root, n):
    for i in range(50):
        H.record_denials(Path(root), [f"h{n}-{i}.example"], run_id=f"r{n}", recipe_digest="d", reason=H.NOT_IN_CATALOG)


def test_concurrent_processes_lose_no_lines(tmp_path):
    procs = [multiprocessing.Process(target=_append, args=(str(tmp_path), n)) for n in range(4)]
    [p.start() for p in procs]
    [p.join() for p in procs]
    lines = (tmp_path / "hosts" / "pending.jsonl").read_text().splitlines()
    assert len(lines) == 200 and all(json.loads(l)["host"] for l in lines)


def test_pending_aggregates_and_orders_most_recent_first(tmp_path):
    (tmp_path / "hosts").mkdir()
    rows = [("a.example", "r1", "2027-01-01T00:00:01Z"), ("a.example", "r2", "2027-01-01T00:00:02Z"),
            ("a.example", "r3", "2027-01-01T00:00:03Z"), ("b.example", "r4", "2027-01-01T00:00:09Z")]
    text = "".join(json.dumps({"host": h, "run_id": r, "ts": t}) + "\n" for h, r, t in rows) + "not json\n"
    (tmp_path / "hosts" / "pending.jsonl").write_text(text)
    p = H.read_pending(tmp_path)
    assert [(r.host, r.count) for r in p.rows] == [("b.example", 1), ("a.example", 3)]
    a = p.rows[1]
    assert (a.first, a.last, a.run_id) == ("2027-01-01T00:00:01Z", "2027-01-01T00:00:03Z", "r3") and p.skipped == 1
    assert "skipped" in H.render_pending(p)


def test_pending_empty_and_escape_sequences(tmp_path):
    assert "nothing" in H.render_pending(H.read_pending(tmp_path)) or "no hosts" in H.render_pending(H.read_pending(tmp_path))
    (tmp_path / "hosts").mkdir()
    (tmp_path / "hosts" / "pending.jsonl").write_text(json.dumps({"host": "a\x1b[31m.example", "run_id": "r", "ts": "t"}) + "\n")
    assert "\x1b" not in H.render_pending(H.read_pending(tmp_path))


def test_hosts_pending_command_is_read_only_and_exits_0(monkeypatch, tmp_path, capsys):
    from harness import cli
    monkeypatch.setenv("HARNESS_HOME", str(tmp_path))
    assert cli.main(["hosts", "pending"]) == 0
    assert list(tmp_path.iterdir()) == []


def test_the_queue_never_approves(tmp_path):
    H.record_denials(tmp_path, ["evil.example"], run_id="r", recipe_digest="d", reason=H.NOT_IN_CATALOG)
    assert not H.load_catalog(tmp_path).approves("evil.example")


# -- the check on every path (fake sandbox) ------------------------------------------------------------------------

POLICY_YAML = ("checks: [{id: unit, run: 'true'}]\ninstall: make deps\n"
               "network: {registries: [pypi.org, evil.example]}\n")


@pytest.fixture
def env(repo_factory, tmp_path):
    repo = repo_factory({".harness.yaml": POLICY_YAML, "a.txt": "x\n"})
    sha = git(repo, "rev-parse", "HEAD")
    fake = FakeSbx()

    class E:
        pass
    e = E()
    e.repo, e.sha, e.fake, e.home, e.tmp = repo, sha, fake, tmp_path / "home", tmp_path
    e.adapter = SbxAdapter(fake, clock=fake.clock, on_event=lambda *a, **k: None)
    e.policy = load_policy(repo, sha).policy
    e.run = runstore.start_run(e.home, "task", sha, repo)
    approve(e.home, "pypi.org")
    return e


def no_window(e):
    assert not e.fake.commands("create") and not [c for c in e.fake.calls if "allow" in c[:4]]


def test_build_spec_names_every_unapproved_host_and_marks_checked(env):
    with pytest.raises(HostsNotApproved) as ei:
        build_spec(env.policy, env.repo, env.sha, hosts=H.HostGate.for_run(env.run))
    exc = ei.value
    assert isinstance(exc, RecipeError) and exc.hosts == ("evil.example",) and exc.denial_reason == H.NOT_IN_CATALOG
    assert str(env.home / "hosts.yaml") in exc.reason and "host: evil.example" in exc.snippet
    approve(env.home, "pypi.org", "evil.example")
    assert build_spec(env.policy, env.repo, env.sha, hosts=H.HostGate.for_run(env.run)).hosts_checked


def test_baseline_refuses_creates_nothing_records_and_logs(env):
    with pytest.raises(HostsNotApproved):
        run_baseline(env.adapter, env.repo, env.run, env.policy, runnable_checks(env.policy), BaselineCache(env.home),
                     tool_versions="v")
    no_window(env)
    assert [json.loads(l)["host"] for l in (env.home / "hosts/pending.jsonl").read_text().splitlines()] == ["evil.example"]
    assert "hosts.denied" in (env.run.path / "run.jsonl").read_text()


@pytest.mark.parametrize("setup,reason", [("absent", H.NO_CATALOG), ("bad", H.CATALOG_INVALID)])
def test_no_or_invalid_catalog_approves_nothing(env, setup, reason):
    (env.home / "hosts.yaml").unlink()
    if setup == "bad":
        write(env.home, "version: 9\n")
    with pytest.raises(HostsNotApproved) as ei:
        build_spec(env.policy, env.repo, env.sha, hosts=H.HostGate.for_run(env.run))
    assert ei.value.denial_reason == reason and set(ei.value.hosts) == {"pypi.org", "evil.example"}
    recs = [json.loads(l) for l in (env.home / "hosts/pending.jsonl").read_text().splitlines()]
    assert {r["reason"] for r in recs} == {reason}


def test_no_hosts_or_no_setup_step_reads_no_catalog(repo_factory, tmp_path):
    (tmp_path / "hosts.yaml").mkdir()                          # unreadable as a file: would be invalid if read
    for yaml in ("checks: [{id: a, run: x}]\ninstall: make\n", "checks: [{id: a, run: x}]\nnetwork: {registries: [evil.example]}\n"):
        repo = repo_factory({".harness.yaml": yaml})
        sha = git(repo, "rev-parse", "HEAD")
        run = runstore.start_run(tmp_path, "t", sha, repo)
        spec = build_spec(load_policy(repo, sha).policy, repo, sha, hosts=H.HostGate.for_run(run))
        assert spec.hosts_checked
    assert not (tmp_path / "hosts" / "pending.jsonl").exists()


def test_cached_baseline_is_still_denied(env):
    approve(env.home, "pypi.org", "evil.example")
    from test_baseline import go, probe  # noqa: F401  (shape of a baseline run)
    spec = build_spec(env.policy, env.repo, env.sha, hosts=H.HostGate.for_run(env.run))
    from harness.gate.baseline import baseline_key, stability_part
    from harness.gate.prelude import PRELUDE_VERSION
    from harness.verdict.types import CheckOutcome, RunState
    checks = runnable_checks(env.policy)
    BaselineCache(env.home).put(baseline_key(env.sha, env.policy.sha256, env.policy.install, "v", root=env.policy.root,
                                             stability=stability_part(checks), recipe_digest=spec.digest,
                                             prelude_version=PRELUDE_VERSION),
                                {"unit": CheckOutcome("unit", 0, RunState.EXITED, 5.0)})
    approve(env.home, "pypi.org")
    with pytest.raises(HostsNotApproved):
        run_baseline(env.adapter, env.repo, env.run, env.policy, checks, BaselineCache(env.home), tool_versions="v")
    no_window(env)


def test_gate_and_writer_vm_refuse_when_the_catalog_changes(env):
    base = {"unit": __import__("harness.verdict.types", fromlist=["x"]).CheckOutcome(
        "unit", 0, __import__("harness.verdict.types", fromlist=["x"]).RunState.EXITED, 5.0)}
    with pytest.raises(GateInfra, match="evil.example"):
        run_gate(env.adapter, env.repo, env.run, env.policy, base, b"", 1, scanner=None)
    no_window(env)
    from fakeinj import FakeInjector
    from harness.writer.vm import WriterSetupError, writer_vm
    with pytest.raises(WriterSetupError, match="evil.example"):
        with writer_vm(env.adapter, env.run, env.policy, FakeInjector(), env.repo):
            pass
    assert not [c for c in env.fake.calls if "allow" in c[:4] and "pypi.org" in c]


def test_discovery_proof_stops_naming_the_host(env):
    from harness.discover import proof
    from harness.discover.proposal import LIVE, ProposedCheck
    p = proof.prove([ProposedCheck("lint", "make lint", state=LIVE)], install="make deps",
                    registries=("pypi.org", "evil.example"), adapter=env.adapter, repo=env.repo, run=env.run,
                    store_root=env.home, tool_versions="v")
    assert p.stop and "evil.example" in p.stop
    no_window(env)


def test_execute_ends_host_not_approved_not_bad_policy(env):
    out = orchestrate.execute(env.run, env.policy, "task", (), env.repo, env.home, adapter=env.adapter)
    assert (out.outcome, out.reason) == ("escalate", "host-not-approved")
    assert "evil.example" in out.detail and str(env.home / "hosts.yaml") in out.detail
    no_window(env)


def test_run_end_names_the_reason(env):
    from harness.runstore import ReportData
    env.run.end(ReportData("escalate", "host-not-approved", notes=["evil.example"]))
    assert "ESCALATE(host-not-approved)" in (env.run.path / "report.md").read_text()
    assert "host-not-approved" in (env.run.path / "run.jsonl").read_text()


def test_queue_failure_never_changes_the_denial(env):
    (env.home / "hosts").mkdir()
    os.symlink(env.tmp / "x", env.home / "hosts" / "pending.jsonl")
    out = orchestrate.execute(env.run, env.policy, "task", (), env.repo, env.home, adapter=env.adapter)
    assert out.reason == "host-not-approved" and "queue was not updated" in out.detail


# -- the guard in prepare() ----------------------------------------------------------------------------------------

def test_prepare_refuses_an_unchecked_spec_before_any_window(tmp_path):
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create("harness-x")
    tree = tmp_path / "t"
    tree.mkdir()
    with pytest.raises(WindowNotAuthorised, match="catalog"):
        prepare(adapter, handle, tree, PrepareSpec(install="x", registries=("pypi.org",)))
    assert not [c for c in fake.calls if "allow" in c[:4]] and not fake.commands("cp")


def test_prepare_still_prepares_a_spec_with_no_hosts(tmp_path):
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create("harness-x")
    tree = tmp_path / "t"
    tree.mkdir()
    assert prepare(adapter, handle, tree, PrepareSpec(install="x")).install_ok


def test_checked_spec_helper_marks_checked():
    assert checked_spec(registries=("a.org",)).hosts_checked and not PrepareSpec().hosts_checked


# -- doctor and init -----------------------------------------------------------------------------------------------

def doctor_text(repo, store):
    fake, ctx = healthy()
    out = io.StringIO()
    doctor_command(out, cwd=repo, ctx=ctx, store_root=store)
    return out.getvalue(), fake


def test_doctor_reports_missing_catalog_and_entries(repo_factory, tmp_path):
    repo = uv(repo_factory, **{".harness.yaml": DOCTOR_POLICY, "AGENTS.md": "x"})
    text, fake = doctor_text(repo, tmp_path / "s")
    assert "is missing" in text and "host: pypi.org" in text and str(tmp_path / "s" / "hosts.yaml") in text
    assert "ESCALATE(host-not-approved)" in text
    for h in H.KIT_HOSTS:
        assert h in text
    assert "does not check the kit hosts" in text
    assert not (tmp_path / "s").exists()


def test_doctor_names_the_one_missing_host_and_multitenant_and_permissions(repo_factory, tmp_path):
    repo = uv(repo_factory, **{".harness.yaml": DOCTOR_POLICY, "AGENTS.md": "x"})
    path = approve(tmp_path / "s", "pypi.org", extra={"pypi.org": "multi-tenant"})
    path.chmod(0o666)
    text, _ = doctor_text(repo, tmp_path / "s")
    assert "not approved: files.pythonhosted.org" in text and "mitigation, not a guarantee" in text
    assert "writable by group or others" in text


def test_doctor_needs_no_catalog_for_a_policy_without_hosts(repo_factory, tmp_path):
    repo = uv(repo_factory, **{".harness.yaml": "checks: [{id: a, run: x}]\n", "AGENTS.md": "x"})
    text, _ = doctor_text(repo, tmp_path / "s")
    assert "not needed" in text


def test_init_prints_entries_and_never_writes_the_catalog(repo_factory, tmp_path, monkeypatch):
    from test_init import run_init, uv as init_uv
    monkeypatch.setenv("HARNESS_HOME", str(tmp_path / "home"))
    repo = init_uv(repo_factory)
    code, text = run_init(repo)
    assert "host: pypi.org" in text and "host: files.pythonhosted.org" in text and str(tmp_path / "home" / "hosts.yaml") in text
    assert not (tmp_path / "home").exists()
    approve(tmp_path / "home", "other.example")
    before = (tmp_path / "home" / "hosts.yaml").read_bytes()
    run_init(repo)
    assert (tmp_path / "home" / "hosts.yaml").read_bytes() == before and not (tmp_path / "home" / "hosts").exists()
