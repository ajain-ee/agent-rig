"""Specs: baseline-cache (recipe digest, fingerprint, reuse), gate-run (base recipe), dependency-install (input
trigger, blocked hosts), writer replay (S12, fake `sbx`)."""

import json

import pytest

from conftest import git, make_patch
from fakesbx import Behave, FakeSbx
from hostcat import approve, open_gate
from harness import orchestrate, runstore
from harness import recipe as recipe_mod
from harness.gate import baseline as baseline_mod
from harness.gate.baseline import BaselineCache, BaselineInfra, baseline_key, run_baseline
from harness.gate.gate import GateInfra, ImageMismatch, run_gate, runnable_checks
from harness.gate.intake import Change
from harness.gate.prelude import PRELUDE_VERSION
from harness.gate.prepare import RECIPE_DIR, Fingerprint, install_input_changed
from harness.policy import Policy, Recipe, Source, load_policy
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import GateStatus

OK = b'<testsuite><testcase classname="a" name="t1"/><testcase classname="a" name="t2"/></testsuite>'
BAD = (b'<testsuite><testcase classname="a" name="t1"/><testcase classname="a" name="t2">'
       b'<failure message="x"/></testcase></testsuite>')
PATH = "/tmp/harness-out/unit.xml"
YAML = ("checks:\n  - {id: unit, run: pytest, reports: {junit: unit.xml}}\n"
        "network: {registries: [proxy.golang.org]}\n")
BASE_SCRIPT = "#!/bin/sh\necho base\n"


def writes(data=OK, rc=0, seconds=5.0, effect=None):
    def fx(vm):
        vm.files[PATH] = ("file", data)
        if effect:
            effect(vm)
    return Behave(rc=rc, seconds=seconds, effect=fx)


def round_(*extra_install, data=OK, **kw):
    """One VM's worth of behaviours: the empty-directory check, each install-phase exec, the check."""
    return [Behave(), *extra_install, writes(data, **kw)]


@pytest.fixture
def env(repo_factory, tmp_path):
    def make(recipe_yaml, **files):
        repo = repo_factory({".harness.yaml": YAML + recipe_yaml, ".harness/setup.sh": BASE_SCRIPT, "go.mod": "m\n",
                             "go.sum": "s\n", "src/a.py": "x\n", **files})
        sha = git(repo, "rev-parse", "HEAD")
        fake = FakeSbx()

        class E:
            pass
        e = E()
        e.repo, e.sha, e.fake, e.tmp = repo, sha, fake, tmp_path
        e.adapter = SbxAdapter(fake, clock=fake.clock)
        e.policy = load_policy(repo, sha).policy
        e.cache = BaselineCache(tmp_path / "cache")
        approve(tmp_path / "home", "proxy.golang.org")
        e.new_run = lambda: runstore.start_run(tmp_path / "home", "task", sha, repo)
        e.run = e.new_run()
        return e
    return make


def baseline(e, policy=None, run=None, **kw):
    pol = policy or e.policy
    return run_baseline(e.adapter, e.repo, run or e.new_run(), pol, runnable_checks(pol), e.cache,
                        tool_versions="sbx v0.57.0", **kw)


def gate(e, patch=b"", baseline_outcomes=None, policy=None, n=1, **kw):
    pol = policy or e.policy
    return run_gate(e.adapter, e.repo, e.run, pol, baseline_outcomes or baseline(e, pol).outcomes, patch, n,
                    scanner=None, **kw)


def edit(e, name, text, tmp_name):
    return make_patch(e.tmp, e.repo, e.sha, lambda w: (w / name).write_text(text), name=tmp_name)


def events(run):
    return [json.loads(l) for l in (run.path / "run.jsonl").read_text().splitlines()]


SETUP = "recipe: {setup: .harness/setup.sh, window_inputs: [go.mod, go.sum], fingerprint: ['go version']}\n"


def probe_round(*, data=OK):
    """Baseline VM with the recipe: check-empty, script, fingerprint probe, check."""
    return [Behave(), Behave(), Behave(out=b"go version go1.24\n"), writes(data)]


# -- baseline-cache ---------------------------------------------------------------------------------

def test_the_entry_holds_the_fingerprint_and_the_run_keeps_a_copy(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    run = e.new_run()
    res = baseline(e, run=run)
    fp = res.fingerprint
    assert fp.image_identity == "sha256:shell-image" and fp.prelude_version == PRELUDE_VERSION
    assert [(p.command, p.exit_code, p.output) for p in fp.probes] == [("go version", 0, "go version go1.24")]
    doc = json.loads(next((e.cache.root / "baselines").glob("*.json")).read_text())
    assert doc["fingerprint"] == fp.to_json() and doc["format"] == baseline_mod.FORMAT == 3
    assert json.loads((run.path / "baseline.json").read_text())["fingerprint"] == fp.to_json()
    cached = baseline(e)
    assert cached.from_cache and cached.fingerprint == fp


def test_an_unknown_identity_is_recorded_as_unknown_and_does_not_fail(env):
    e = env(SETUP)
    e.fake.image_digests["shell"] = None
    e.fake.then(*probe_round(), *probe_round())
    assert baseline(e).fingerprint.image_identity is None


def test_the_cache_key_names_the_recipe_digest_and_the_prelude_version():
    a = baseline_key("a" * 40, "p", None, "v1", recipe_digest="d1", prelude_version=1)
    assert baseline_key("a" * 40, "p", None, "v1", recipe_digest="d2", prelude_version=1).key() != a.key()
    assert baseline_key("a" * 40, "p", None, "v1", recipe_digest="d1", prelude_version=2).key() != a.key()
    assert baseline_key("a" * 40, "p", None, "v1", recipe_digest="d1", prelude_version=1).key() == a.key()


def test_a_script_only_change_is_a_new_baseline(env, repo_factory):
    e = env(SETUP)
    other = env(SETUP, **{".harness/setup.sh": "#!/bin/sh\necho changed\n"})
    d1, d2 = (recipe_mod.build_spec(x.policy, x.repo, x.sha, hosts=open_gate(x.tmp / "home", "proxy.golang.org")).digest for x in (e, other))
    assert e.policy.sha256 == other.policy.sha256 and d1 != d2
    assert baseline_key("a" * 40, "p", None, "v", recipe_digest=d1).key() != baseline_key(
        "a" * 40, "p", None, "v", recipe_digest=d2).key()


def test_a_changed_recipe_or_prelude_reruns_the_baseline(env, monkeypatch):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    baseline(e)
    narrower = Policy(**{**e.policy.__dict__, "recipe": Recipe(e.policy.recipe.setup, ("go.mod",), ("go version",))})
    e.fake.calls.clear()
    e.fake.then(*probe_round(), *probe_round())
    assert not baseline(e, narrower).from_cache and [c for c in e.fake.calls if c[1] == "create"]
    monkeypatch.setattr(baseline_mod, "PRELUDE_VERSION", PRELUDE_VERSION + 1)
    monkeypatch.setattr(recipe_mod, "PRELUDE_VERSION", PRELUDE_VERSION + 1)
    e.fake.calls.clear()
    e.fake.then(*probe_round(), *probe_round())
    assert not baseline(e).from_cache


def test_an_entry_from_an_older_format_is_ignored_and_rebuilt(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    first = baseline(e)
    path = e.cache.root / "baselines" / f"{first.key}.json"
    doc = json.loads(path.read_text())
    doc["format"] = 2
    path.write_text(json.dumps(doc))
    e.fake.then(*probe_round(), *probe_round())
    assert not baseline(e).from_cache


# -- reuse in the environment that produced it ------------------------------------------------------

def test_the_same_image_uses_the_cached_baseline(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    e.fake.then(*probe_round(data=OK)[:2], Behave(out=b"v"), writes())
    assert gate(e, baseline_outcomes=base.outcomes, expected_image=base.fingerprint.image_identity
                ).result.status is GateStatus.GREEN


def test_a_known_difference_is_refused_and_an_unknown_one_is_not(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    outcomes = baseline(e).outcomes
    e.fake.then(Behave(), Behave(), Behave(out=b"v"))
    with pytest.raises(ImageMismatch, match="sha256:old.*sha256:shell-image|sha256:shell-image.*sha256:old"):
        gate(e, baseline_outcomes=outcomes, expected_image="sha256:old")
    e.fake.image_digests["shell"] = None                  # the gate VM cannot say: no rebuild
    e.fake.then(*probe_round()[:3], writes())
    assert gate(e, baseline_outcomes=outcomes, expected_image="sha256:old", n=2).result.status is GateStatus.GREEN
    e.fake.image_digests["shell"] = "sha256:shell-image"  # the recorded one is unknown: no rebuild
    e.fake.then(*probe_round()[:3], writes())
    assert gate(e, baseline_outcomes=outcomes, expected_image=None, n=3).result.status is GateStatus.GREEN


def _guard(e, base):
    return orchestrate._ImageGuard(e.adapter, e.repo, e.run, e.policy, e.cache, base, "sbx v0.57.0")


def test_an_image_change_rebuilds_the_baseline_once_and_retries_the_gate(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    e.fake.image_digests["shell"] = "sha256:new"
    e.fake.then(Behave(),                                   # the gate VM is refused after it is prepared
                *probe_round(), *probe_round(),             # the rebuilt baseline, in two fresh VMs
                *probe_round()[:3], writes())               # the gate, retried
    guard = _guard(e, base)
    g = guard.gate(e.adapter, e.repo, e.run, e.policy, None, b"", 1)
    assert g.result.status is GateStatus.GREEN and guard.rebuilt
    assert guard.base.fingerprint.image_identity == "sha256:new" and g.image_identity == "sha256:new"
    assert any(x["event"] == "baseline.image-changed" for x in events(e.run))


def test_a_second_mismatch_ends_infra_naming_both_images(env, monkeypatch):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    e.fake.image_digests["shell"] = "sha256:new"
    monkeypatch.setattr(orchestrate, "run_baseline", lambda *a, **k: base)      # still the old one
    e.fake.then(Behave(), Behave())
    with pytest.raises(GateInfra, match="sha256:shell-image.*sha256:new"):
        _guard(e, base).gate(e.adapter, e.repo, e.run, e.policy, None, b"", 1)


# -- gate-run: the base recipe --------------------------------------------------------------------

def test_the_gate_runs_the_base_script_even_when_the_candidate_edits_it(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    patch = edit(e, ".harness/setup.sh", "#!/bin/sh\nevil\n", "evil")
    e.fake.then(*probe_round()[:3], writes())
    g = gate(e, patch=patch, baseline_outcomes=base.outcomes)
    assert ".harness/setup.sh" in g.intake.restored                      # protected: the edit never reaches the tree
    staged = [c for c in e.fake.calls if c[1] == "cp" and c[3].endswith(RECIPE_DIR)]
    assert staged and g.result.status is GateStatus.GREEN


def test_the_gate_records_the_digest_and_the_image(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    e.fake.then(*probe_round()[:3], writes())
    g = gate(e, baseline_outcomes=base.outcomes)
    digest = recipe_mod.build_spec(e.policy, e.repo, e.sha, hosts=open_gate(e.tmp / "home", "proxy.golang.org")).digest
    assert g.recipe_digest == digest and g.image_identity == "sha256:shell-image"
    vm = [x for x in events(e.run) if x["event"] == "gate.vm"]
    assert vm and vm[0]["recipe_digest"] == digest


def test_baseline_gate_and_writer_record_the_same_digest(env, tmp_path):
    from fakeinj import FakeInjector
    from harness.writer.vm import writer_vm
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    run = e.new_run()
    baseline(e, run=run)
    e.run = run
    e.fake.then(*probe_round()[:3], writes())
    gate(e, baseline_outcomes=baseline(e, run=run).outcomes)
    e.fake.then(Behave(), Behave(), Behave(out=b"v"))
    with writer_vm(e.adapter, run, e.policy, FakeInjector(), e.repo):
        pass
    digests = {x["event"]: x["recipe_digest"] for x in events(run)
               if x["event"] in ("baseline.ended", "gate.vm", "writer.vm")}
    assert set(digests) == {"baseline.ended", "gate.vm", "writer.vm"} and len(set(digests.values())) == 1


# -- the install-input trigger ----------------------------------------------------------------------

def change(path):
    return Change(path, "M", "100644", "100644", "a" * 40, "b" * 40)


def test_declared_inputs_replace_the_lockfile_table():
    assert install_input_changed([change("core/pom.xml")], ".", ("**/pom.xml",)) == "core/pom.xml"
    assert install_input_changed([change("pom.xml")], ".", ("**/pom.xml",)) == "pom.xml"
    assert install_input_changed([change("go.sum")], ".", ("go.mod",)) is None              # not declared: not flagged
    assert install_input_changed([change("go.mod")], ".", ("go.mod", "go.sum")) == "go.mod"
    assert install_input_changed([change("backend/go.mod")], "backend", ("go.mod",)) == "backend/go.mod"
    assert install_input_changed([change("go.mod")], "backend", ("go.mod",)) is None


def test_with_nothing_declared_the_fallback_is_unchanged():
    assert install_input_changed([change("uv.lock")]) == "uv.lock"
    assert install_input_changed([change("backend/uv.lock")], "backend", ()) == "backend/uv.lock"
    assert install_input_changed([change("go.mod")], ".", ()) is None


def test_a_changed_declared_input_is_reported_and_a_failed_install_after_it_is_red(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    patch = edit(e, "go.mod", "m2\n", "gomod")
    e.fake.then(Behave(), Behave(rc=1, err=b"go: cannot find module"))
    g = gate(e, patch=patch, baseline_outcomes=base.outcomes)
    assert g.lockfile_changed == "go.mod" and g.result.status is GateStatus.RED
    assert "cannot find module" in g.result.feedback[0].excerpt


def test_a_change_to_an_undeclared_lockfile_is_not_flagged(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    narrow = Policy(**{**e.policy.__dict__, "recipe": Recipe(e.policy.recipe.setup, ("go.mod",), ())})
    patch = edit(e, "go.sum", "s2\n", "gosum")
    e.fake.then(Behave(), Behave(), writes())
    assert gate(e, patch=patch, baseline_outcomes=base.outcomes, policy=narrow).lockfile_changed is None


# -- blocked hosts are named, never judged -----------------------------------------------------------

def tried(*hosts):
    def effect(vm):
        vm.log["blocked"].extend({"host": f"{h}:443", "count": 2} for h in hosts)
    return effect


def test_a_failed_check_names_the_hosts_it_tried(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    e.fake.then(*probe_round()[:3], writes(BAD, rc=1, effect=tried("proxy.example.org")),
                *probe_round()[:3], writes(BAD, rc=1, effect=tried("proxy.example.org")))
    g = gate(e, baseline_outcomes=base.outcomes)
    assert any("proxy.example.org" in n and "unit" in n for n in g.notes)
    assert g.result.status is GateStatus.RED                       # the note changed nothing


def test_sandbox_aliases_and_loopback_are_not_named(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    e.fake.then(*probe_round()[:3], writes(BAD, rc=1, effect=tried("a.b.docker.internal", "localhost", "127.0.0.1")),
                *probe_round()[:3], writes(BAD, rc=1, effect=tried("a.b.docker.internal", "localhost")))
    assert not [n for n in gate(e, baseline_outcomes=base.outcomes).notes if "tried to reach" in n]


def test_a_passing_check_keeps_its_verdict_and_gets_no_note(env):
    e = env(SETUP)
    e.fake.then(*probe_round(), *probe_round())
    base = baseline(e)
    e.fake.then(*probe_round()[:3], writes(OK, effect=tried("proxy.example.org")))
    g = gate(e, baseline_outcomes=base.outcomes)
    assert g.result.status is GateStatus.GREEN and not [n for n in g.notes if "tried to reach" in n]


def test_a_baseline_failure_names_the_hosts_the_check_tried(env):
    e = env(SETUP)
    e.fake.then(Behave(), Behave(), Behave(out=b"v"), Behave(rc=1, effect=tried("proxy.example.org")))   # no report
    with pytest.raises(BaselineInfra, match="proxy.example.org"):
        baseline(e)
