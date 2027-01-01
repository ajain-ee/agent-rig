"""Specs: window-inputs, environment-prelude (order and events), dependency-install, environment-fingerprint
probes, sandbox-adapter image identity, sandbox-file-transfer merge (S12, fake `sbx`)."""

import os

import pytest

from fakesbx import Behave, FakeSbx
from harness.gate import prelude
from hostcat import checked_spec
from harness.gate.prepare import (RECIPE_DIR, NetworkNotClosed, PrepareSpec, classify_install, prepare)
from harness.sandbox.sbx import SbxAdapter
from harness.verdict.types import RunState

NAME = "harness-20261226T063000Z-ab12cd34-verifier-1"
REG = ("proxy.golang.org",)
INPUTS = ("go.mod", "go.sum")


def world(tmp_path, files=None):
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create(NAME)
    tree = tmp_path / "tree"
    for name, data in (files or {"go.mod": "m\n", "go.sum": "s\n", "main.go": "package main\n",
                                  "src/x.go": "x\n"}).items():
        (tree / name).parent.mkdir(parents=True, exist_ok=True)
        (tree / name).write_text(data)
    return fake, adapter, handle, tree


def seen_in_install(bucket, rc=0, **kw):
    return Behave(rc=rc, effect=lambda vm: bucket.update(vm.files), **kw)


def calls(fake):
    """(verb, detail) for the VM actions, without boot id probes and inspects."""
    out = []
    for c in fake.calls:
        if "/proc/sys/kernel/random/boot_id" in c or c[1] == "inspect":
            continue
        if c[1] == "exec":
            tail = c[c.index("--") + 1:]
            if "curl" in " ".join(tail):
                out.append(("probe", ""))
            elif tail[:2] == ["chown", "-R"]:
                out.append(("chown", tail[-1]))
            elif tail[:2] == ["test", "-e"]:
                out.append(("exists", tail[-1]))
            elif tail[:1] == ["timeout"]:
                inner = tail[4:]
                text = " ".join(inner)
                kind = "apt-wait" if "harness-prelude:apt-idle" in text else "check-empty" if "test ! -e" in text else "run"
                out.append((kind, text))
            else:
                out.append(("exec", " ".join(tail)))
        elif c[1] == "policy":
            out.append((c[2], ""))
        elif c[1] == "cp":
            out.append(("cp", c[3].split(":", 1)[-1]))
        else:
            out.append((c[1], ""))
    return out


def verbs(fake):
    return [v for v, _ in calls(fake)]


# -- window-inputs ---------------------------------------------------------------------------------

def test_only_the_declared_inputs_are_in_the_vm_while_the_window_is_open(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    bucket = {}
    fake.then(Behave(), seen_in_install(bucket))
    res = prepare(adapter, handle, tree, checked_spec(install="go mod download", registries=REG, window_inputs=INPUTS))
    assert {p for p, (kind, _) in bucket.items() if kind == "file" and p.startswith("/work/")} == {
        "/work/go.mod", "/work/go.sum"}
    files = fake.vms[NAME].files
    assert res.install_ok and "/work/main.go" in files and "/work/src/x.go" in files      # the rest, after the window


def test_the_rest_of_the_tree_comes_after_revoke_restart_and_the_closed_probe(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    prepare(adapter, handle, tree, checked_spec(install="x", registries=REG, window_inputs=INPUTS))
    v = verbs(fake)
    window_cps = [i for i, x in enumerate(v) if x == "cp"]
    assert v.index("allow") < v.index("rm") < v.index("stop") < v.index("probe") < window_cps[-1]
    assert [i for i in window_cps if i < v.index("allow")] == [window_cps[0]]          # one copy before the window
    assert v[-1] == "chown"


def test_a_window_that_will_not_close_keeps_the_rest_of_the_tree_out(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.rm_noop = True
    with pytest.raises(NetworkNotClosed):
        prepare(adapter, handle, tree, checked_spec(install="x", registries=REG, window_inputs=INPUTS))
    assert "/work/main.go" not in fake.vms[NAME].files


def test_hidden_files_still_wait_for_the_closed_window(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    hidden = tmp_path / "h"
    hidden.write_text("secret")
    bucket = {}
    fake.then(Behave(), seen_in_install(bucket))
    prepare(adapter, handle, tree, checked_spec(install="x", registries=REG, window_inputs=INPUTS),
            hidden=[(hidden, "/work/hidden/h")])
    assert "/work/hidden/h" not in bucket and "/work/hidden/h" in fake.vms[NAME].files


@pytest.mark.parametrize("spec", [
    checked_spec(install="x", registries=REG),                                   # no window_inputs
    checked_spec(install="x", registries=(), window_inputs=INPUTS),              # no window opens
])
def test_without_declared_inputs_or_a_window_the_whole_tree_goes_first(tmp_path, spec):
    fake, adapter, handle, tree = world(tmp_path)
    bucket = {}
    fake.then(Behave(), seen_in_install(bucket))
    prepare(adapter, handle, tree, spec)
    assert "/work/main.go" in bucket and verbs(fake).count("cp") == 1


def test_a_symlinked_input_is_not_staged(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    (tree / "go.sum").unlink()
    os.symlink(tmp_path, tree / "go.sum")
    bucket = {}
    fake.then(Behave(), seen_in_install(bucket))
    prepare(adapter, handle, tree, checked_spec(install="x", registries=REG, window_inputs=INPUTS))
    assert "/work/go.sum" not in bucket and "/work/go.sum" not in fake.vms[NAME].files


def test_the_tree_wins_over_a_recipe_rewrite_and_recipe_files_survive(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)

    def rewrite(vm):
        vm.files["/work/go.mod"] = ("file", b"rewritten by the recipe")
        vm.files["/work/vendor/dep.go"] = ("file", b"installed")
    fake.then(Behave(), Behave(effect=rewrite))
    prepare(adapter, handle, tree, checked_spec(install="x", registries=REG, window_inputs=INPUTS))
    files = fake.vms[NAME].files
    assert files["/work/go.mod"] == ("file", b"m\n") and files["/work/vendor/dep.go"] == ("file", b"installed")


def test_too_few_inputs_fail_the_install_loudly_and_copy_nothing_more(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.then(Behave(), Behave(rc=1, err=b"go: missing go.work"))
    res = prepare(adapter, handle, tree, checked_spec(install="x", registries=REG, window_inputs=INPUTS))
    out = classify_install("baseline", False, res.install)
    assert not res.install_ok and out.kind == "infra" and "missing go.work" in out.reason
    assert "/work/main.go" not in fake.vms[NAME].files


# -- recipe script -----------------------------------------------------------------------------------

def script_spec(script, **kw):
    return checked_spec(script=script, script_path=".harness/setup.sh", registries=REG, **kw)


def test_the_script_is_staged_outside_the_tree_and_the_candidates_copy_is_not_run(tmp_path):
    fake, adapter, handle, tree = world(tmp_path, {"main.go": "x\n", ".harness/setup.sh": "CANDIDATE\n"})
    prepare(adapter, handle, tree, script_spec(b"BASE\n"))
    files = fake.vms[NAME].files
    staged = f"{RECIPE_DIR}/setup.sh"
    assert files[staged] == ("file", b"BASE\n") and not staged.startswith("/work")
    assert files["/work/.harness/setup.sh"] == ("file", b"CANDIDATE\n")
    (run,) = [d for v, d in calls(fake) if v == "run"]
    assert staged in run and "/work/.harness" not in run


def test_a_shebang_script_runs_directly_and_a_plain_one_with_sh(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    prepare(adapter, handle, tree, script_spec(b"#!/bin/bash\necho\n"))
    run = [d for v, d in calls(fake) if v == "run"][0]
    assert run == f'sh -c chmod u+x "$1" && exec "$1" sh {RECIPE_DIR}/setup.sh'
    fake2, adapter2, handle2, tree2 = world(tmp_path / "b")
    prepare(adapter2, handle2, tree2, script_spec(b"echo plain\n"))
    assert [d for v, d in calls(fake2) if v == "run"][0] == f"sh {RECIPE_DIR}/setup.sh"        # no options, no wrapper


def test_a_failing_script_is_a_failed_install_and_a_zero_exit_is_not_proof(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.then(Behave(), Behave(rc=1, err=b"boom"))
    res = prepare(adapter, handle, tree, script_spec(b"false\n"))
    assert not res.install_ok and classify_install("gate", True, res.install).kind == "retryable"
    assert classify_install("gate", False, res.install).kind == "infra"
    fake2, adapter2, handle2, tree2 = world(tmp_path / "b")
    assert prepare(adapter2, handle2, tree2, script_spec(b"true\n")).install_ok      # nothing here says it is enough


def test_the_script_runs_from_the_project_root_directory(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    prepare(adapter, handle, tree, script_spec(b"x\n", root="backend"))
    run = [c for c in fake.commands("exec") if f"{RECIPE_DIR}/setup.sh" in c and "timeout" in c][0]
    assert run[run.index("-w") + 1] == "/work/backend"


# -- prelude -------------------------------------------------------------------------------------------

def test_the_prelude_finishes_before_the_window_and_the_setup_step(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.apt = Behave(seconds=7)                       # an index update that is still running
    events = []
    t0 = fake.clock.now
    res = prepare(adapter, handle, tree, checked_spec(install="x", registries=REG),
                  emit=lambda event, **f: events.append((event, f)))
    v = verbs(fake)
    assert v.index("apt-wait") < v.index("chown") < v.index("allow") < v.index("run")
    assert res.install_ok and fake.clock.now - t0 >= 7
    guards = [f for e, f in events if e == "prelude.guard"]
    assert [g["name"] for g in guards] == ["apt-idle", "owned-tree"]
    assert all(g["outcome"] == "ok" and "seconds" in g for g in guards)


def test_nothing_running_returns_at_once(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    events = []
    t0 = fake.clock.now
    prepare(adapter, handle, tree, checked_spec(install="x"), emit=lambda e, **f: events.append((e, f)))
    assert fake.clock.now == t0 and [e for e, _ in events if e == "prelude.apt-timeout"] == []


def test_a_lock_that_never_clears_is_an_event_not_a_failure(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.apt = Behave(rc=prelude.APT_TIMEOUT_EXIT, seconds=60)
    events = []
    res = prepare(adapter, handle, tree, checked_spec(install="x", registries=REG),
                  emit=lambda e, **f: events.append((e, f)))
    assert res.install_ok and "run" in verbs(fake)
    assert [e for e, _ in events].count("prelude.apt-timeout") == 1
    assert {f["outcome"] for e, f in events if e == "prelude.guard" and f["name"] == "apt-idle"} == {"timeout"}


def test_no_setup_step_means_no_guard_and_no_window(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    events = []
    prepare(adapter, handle, tree, checked_spec(registries=REG, window_inputs=INPUTS),
            emit=lambda e, **f: events.append(e))
    assert "apt-wait" not in verbs(fake) and "allow" not in verbs(fake) and events == []
    assert verbs(fake).count("cp") == 1 and fake.vms[NAME].owner == "agent"


# -- fingerprint ---------------------------------------------------------------------------------------

def test_probe_output_is_recorded_after_the_window_is_closed(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.then(Behave(), Behave(), Behave(out=b"go version go1.24\n"))
    res = prepare(adapter, handle, tree, checked_spec(install="x", registries=REG, fingerprint=("go version",)))
    (probe,) = res.fingerprint.probes
    assert (probe.command, probe.exit_code, probe.output, probe.truncated) == ("go version", 0, "go version go1.24", False)
    v = verbs(fake)
    assert max(i for i, x in enumerate(v) if x in ("stop", "probe")) < len(v) - 1 and v[-1] == "run"


def test_a_failing_probe_is_recorded_and_the_run_continues(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.then(Behave(), Behave(), Behave(rc=127, err=b"nope: not found"), Behave(out=b"ok"))
    res = prepare(adapter, handle, tree, checked_spec(install="x", fingerprint=("nope", "echo ok")))
    assert res.install_ok and [(p.exit_code, p.output) for p in res.fingerprint.probes] == [
        (127, "nope: not found"), (0, "ok")]


def test_a_probe_that_hangs_is_recorded_as_timed_out(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.then(Behave(), Behave(), Behave(hang=True))
    res = prepare(adapter, handle, tree, checked_spec(install="x", fingerprint=("sleep 99",)))
    assert res.install_ok and res.fingerprint.probes[0].state == "timed-out"


def test_probe_output_is_capped_at_2_kib(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.then(Behave(), Behave(), Behave(out=b"x" * 10240))
    (probe,) = prepare(adapter, handle, tree, checked_spec(install="x", fingerprint=("big",))).fingerprint.probes
    assert len(probe.output) == 2048 and probe.truncated


def test_a_failed_install_runs_no_probe(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.then(Behave(), Behave(rc=1))
    res = prepare(adapter, handle, tree, checked_spec(install="x", fingerprint=("v",)))
    assert not res.install_ok and res.fingerprint.probes == ()


def test_the_fingerprint_round_trips_through_json(tmp_path):
    fake, adapter, handle, tree = world(tmp_path)
    fake.then(Behave(), Behave(), Behave(out=b"v1"))
    fp = prepare(adapter, handle, tree, checked_spec(install="x", fingerprint=("v",))).fingerprint
    assert type(fp).from_json(fp.to_json()) == fp and fp.prelude_version == prelude.PRELUDE_VERSION


# -- adapter: image identity and the merging copy ----------------------------------------------------

def test_the_identity_is_the_image_digest_the_sandbox_reports():
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    h1, h2 = adapter.create("harness-a"), adapter.create("harness-b")
    assert adapter.image_identity(h1) == "sha256:shell-image" == adapter.image_identity(h2)        # same image, same value


def test_an_unreported_identity_is_unknown_and_never_raises():
    fake = FakeSbx()
    fake.image_digests["shell"] = None
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create("harness-a")
    assert adapter.image_identity(handle) is None
    fake.vms.clear()                                      # the VM is gone: still None, no exception
    assert adapter.image_identity(handle) is None
    assert prepare(adapter, adapter.create("harness-b"), world_tree(), checked_spec()).image_identity is None


def world_tree():
    import tempfile
    from pathlib import Path
    d = Path(tempfile.mkdtemp()) / "t"
    d.mkdir()
    (d / "a").write_text("x")
    return d


def test_a_second_directory_copy_adds_overwrites_and_keeps(tmp_path):
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create("harness-a")
    one, two = tmp_path / "one", tmp_path / "two"
    one.mkdir(); two.mkdir()
    (one / "a").write_text("A1"); (one / "only").write_text("keep")
    (two / "a").write_text("A2"); (two / "b").write_text("B")
    adapter.copy_in(handle, one, "/work")
    adapter.copy_in(handle, two, "/work")
    files = fake.vms["harness-a"].files
    assert files["/work/a"] == ("file", b"A2") and files["/work/b"] == ("file", b"B")      # added and overwritten
    assert files["/work/only"] == ("file", b"keep")                                         # destination-only survives
    assert not [p for p in files if "harness-merge" in p or p.startswith("/work/two")]      # no nesting, no leftovers


def test_the_first_copy_goes_straight_in(tmp_path):
    fake = FakeSbx()
    adapter = SbxAdapter(fake, clock=fake.clock)
    handle = adapter.create("harness-a")
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "a").write_text("x")
    adapter.copy_in(handle, tmp_path / "d", "/work")
    assert len(fake.commands("cp")) == 1 and "/work/a" in fake.vms["harness-a"].files
