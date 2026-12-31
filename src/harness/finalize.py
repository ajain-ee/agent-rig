"""After the loop: verdict, branch, report data (design D12; specs final-verdict and branch-builder).

``harness run`` calls this once the VMs and the injector are gone, so a failure here can never leave a VM behind.
A pass needs its branch: if the branch cannot be built the run ends ``ESCALATE(infra)`` and keeps the patch.
"""

from __future__ import annotations

from dataclasses import replace
from typing import Sequence

from .branch import Branch, BranchError, build_branch
from .final_verdict import final_verdict
from .runstore import OUTCOME_ESCALATE, ReportData


def finalize(run, policy, loop_outcome, repo, *, may_change: Sequence[str] = (), budget_usd: float | None = None,
             **report_fields) -> ReportData:
    verdict = final_verdict(run, loop_outcome)
    branch: Branch | None = None
    branch_error: str | None = None
    if verdict.is_pass:
        n = verdict.last_verified
        merged = tuple(dict.fromkeys((*policy.may_change, *may_change)))
        try:
            branch = build_branch(repo, run, patch_n=n, expected_tree=verdict.tree_sha, verdict_label=verdict.label,
                                  protected=policy.protected, generated=policy.generated, may_change=merged)
        except BranchError as exc:
            branch_error = str(exc)
            run.log("branch.failed", reason=branch_error, patch=f"patch-{n}.diff")
            verdict = replace(verdict, outcome=OUTCOME_ESCALATE, reason="infra",
                              detail=f"the gate was green on iteration {n} but the branch could not be built; "
                                     f"the patch is patch-{n}.diff in the run folder")
        else:
            run.log("branch.built", name=branch.name, commit=branch.commit, tree=branch.tree_sha, patch=f"patch-{n}.diff")
    return ReportData(outcome=verdict.outcome, reason=verdict.reason, last_verified=verdict.last_verified,
                      verdict=verdict, branch=branch, branch_error=branch_error, budget_usd=budget_usd,
                      **report_fields)
