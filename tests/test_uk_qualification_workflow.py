"""``scripts/check_uk_candidate.py``'s readiness and failed-check refresh (no remote writes).

The ``certify-uk-release.yaml`` workflow that ran these commands is removed;
the tests of its YAML went with it.
"""

from __future__ import annotations

import argparse
import json
from types import SimpleNamespace

import pytest

from policyengine.provenance.uk_qualification import (
    accept_review,
    candidate_branch,
)
from tests.qualification_fixtures import (
    HARNESS,
    gates,
    graphql_base_changes_output,
    load_candidate_cli,
    make_pair,
    make_receipt,
    rest_pulls_output,
)

PULLS = ["repos/PolicyEngine/policyengine.py/pulls"]


def _cli():
    return load_candidate_cli("qualification_workflow_cli")


def test_still_eligible_reports_a_pair_another_run_is_qualifying(monkeypatch, tmp_path):
    from policyengine.provenance.qualification_ledger import attempt_directory
    from policyengine.provenance.uk_qualification import stage_attempt

    cli = _cli()
    pair = make_pair(model="2.200.0")
    candidate = tmp_path / "candidate.json"
    candidate.write_text(
        json.dumps(
            {
                "pair": pair.canonical_payload(),
                "pair_id": pair.pair_id,
                "base_commit": "b" * 40,
                "force": False,
            }
        )
    )
    outputs = []
    monkeypatch.setattr(cli, "set_output", lambda **kwargs: outputs.append(kwargs))
    monkeypatch.setattr(cli, "utc_now", lambda: "2026-10-16T10:00:00Z")
    args = argparse.Namespace(candidate=str(candidate), ledger=str(tmp_path))
    assert cli.cmd_still_eligible(args) == 0
    assert outputs[-1] == {"duplicate": "false"}
    stage_attempt(
        attempt_directory(tmp_path, "uk", pair.pair_id, "a" * 12),
        {"pair": pair.canonical_payload(), "pair_id": pair.pair_id},
        HARNESS,
        owner_run_id="7",
        staged_at="2026-10-16T09:30:00Z",
    )
    assert cli.cmd_still_eligible(args) == 0
    assert outputs[-1] == {"duplicate": "true"}
    # A forced run is never turned into a duplicate (round 3 of #635: the
    # recheck dropped force and still passed every test).
    payload = json.loads(candidate.read_text())
    candidate.write_text(json.dumps({**payload, "force": True}))
    assert cli.cmd_still_eligible(args) == 0
    assert outputs[-1] == {"duplicate": "false"}


@pytest.mark.parametrize("head_matches", [False, True])
@pytest.mark.parametrize("verdict", ["qualified", "rejected", "accepted_review"])
def test_refresh_checks_reruns_only_failed_pr_runs_for_the_qualified_head(
    monkeypatch, tmp_path, capsys, head_matches, verdict
):
    cli = _cli()
    receipt = make_receipt(
        gate_results={
            "qualified": gates(),
            "rejected": gates(replay="fail"),
            "accepted_review": gates(metrics_review="needs_review"),
        }[verdict]
    )
    if verdict == "accepted_review":
        receipt = accept_review(
            receipt,
            reviewer="reviewer",
            accepted_receipt_sha256=receipt.unreviewed_sha256,
            explanation="Expected change checked by the reviewer.",
            accepted_at="2026-10-16T09:00:00Z",
        )
    branch = candidate_branch(receipt.pair)
    head = receipt.harness.git_commit if head_matches else "f" * 40
    monkeypatch.setattr(cli, "latest_receipts", lambda root, **_: [receipt])
    monkeypatch.setattr(
        cli, "_candidate_pull_requests", lambda: [_candidate_pr(1, branch, head)]
    )
    monkeypatch.setattr(cli, "_now", lambda: _instant(NOW))
    code, docs, guard, old = (
        ".github/workflows/pr_code_changes.yaml",
        ".github/workflows/pr_docs.yaml",
        ".github/workflows/guard.yaml",
        ".github/workflows/old.yaml",
    )
    fork = {"head_repository": "someone/policyengine.py"}
    other = {"head_branch": "candidate/uk/other"}
    runs = [
        _listed_run(identifier, sha, branch, path, event, status, conclusion, attempt)
        | extra
        for identifier, sha, path, event, status, conclusion, attempt, extra in (
            # Replaced by run 16 of the same workflow and event: left alone,
            # so its checks cannot come back newer (round 3 of #635).
            (11, head, code, "pull_request", "completed", "failure", 1, {}),
            (12, head, docs, "pull_request", "completed", "success", 1, {}),
            (13, head, guard, "pull_request", "in_progress", None, 1, {}),
            (14, "a" * 40, code, "pull_request", "completed", "failure", 1, {}),
            (15, head, code, "push", "completed", "failure", 1, {}),
            # GitHub refuses this re-run: refresh warns and the rest still go
            # (round 4; round 5 lists it first).
            (16, head, code, "pull_request", "completed", "timed_out", 1, {}),
            # The run on the candidate's own tree that promotion requires; a
            # job timeout cancels the run (round 3 of #635).
            (17, head, code, "workflow_dispatch", "completed", "cancelled", 1, {}),
            # Already run as often as the cap allows (four attempts).
            (18, head, docs, "workflow_dispatch", "completed", "failure", 4, {}),
            (19, head, guard, "workflow_dispatch", "completed", "failure", 3, {}),
            # Round 5 of #635: a fork's newer run at the same commit, and one
            # of another branch here, are not the candidate's: neither is
            # re-run, nor replaces the candidate's own runs 16 and 12.
            (21, head, code, "pull_request", "completed", "failure", 1, fork),
            (22, head, docs, "pull_request", "completed", "failure", 1, other),
            # Round 5: GitHub re-runs only within 30 days of the first attempt,
            # and refresh re-runs only failures, timeouts and cancellations.
            (
                23,
                head,
                old,
                "workflow_dispatch",
                "completed",
                "failure",
                1,
                {"created_at": OLD},
            ),
            (24, head, old, "pull_request", "completed", "action_required", 1, {}),
        )
    ]
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[:3] == ["gh", "api", "graphql"]:
            return SimpleNamespace(
                returncode=0, stdout=graphql_base_changes_output(argv, set())
            )
        if argv[:2] == ["gh", "api"] and argv[4:5] == PULLS:
            assert f"head=PolicyEngine:{branch}" in argv
            return SimpleNamespace(
                returncode=0,
                stdout=rest_pulls_output(argv, [_candidate_pr(1, branch, head)]),
            )
        if argv[:2] == ["gh", "api"]:
            assert "--paginate" in argv
            assert f"head_sha={receipt.harness.git_commit}" in argv[2]
            return SimpleNamespace(
                returncode=0, stdout="\n".join(json.dumps(run) for run in runs)
            )
        assert argv[:3] == ["gh", "run", "rerun"] and kwargs["check"] is False
        return SimpleNamespace(returncode=1 if argv[3] == "16" else 0)

    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=fake_run))
    args = cli.parser().parse_args(["refresh-pr-checks", "--ledger", str(tmp_path)])
    assert args.func(args) == 0
    reruns = [
        (call[3], "--failed" in call)
        for call in calls
        if call[:3] == ["gh", "run", "rerun"]
    ]
    output = capsys.readouterr().out
    if receipt.promotable and head_matches:
        # Failed jobs only for failed and timed-out runs; the cancelled one in
        # full; the one at the cap, the old one and the fork's not at all.
        assert reruns == [("16", True), ("17", False), ("19", True)]
        assert "::warning::GitHub did not re-run timed_out run 16" in output
    else:
        assert calls == []


NOW = "2026-10-16T12:00:00Z"
OLD = "2026-09-15T11:00:00Z"


def _candidate_pr(number, branch, head, **fields):
    """A same-repository pull request from ``branch`` to main, open, as
    `gh pr list` reads it."""

    return {
        "number": number,
        "baseRefName": "main",
        "headRefName": branch,
        "headRefOid": head,
        "isDraft": True,
        "isCrossRepository": False,
        "state": "OPEN",
        **fields,
    }


def _instant(text):
    import datetime

    return datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))


def _listed_run(identifier, sha, branch, path, event, status, conclusion, attempt):
    """A run as `_commit_runs` reads it: the candidate's own by default."""

    return {
        "id": identifier,
        "head_sha": sha,
        "head_branch": branch,
        "head_repository": "PolicyEngine/policyengine.py",
        "path": path,
        "event": event,
        "status": status,
        "conclusion": conclusion,
        "check_suite_id": 1000 + identifier,
        "run_attempt": attempt,
        "created_at": "2026-10-16T06:00:00Z",
    }


def test_refresh_reruns_each_candidate_only_its_own_runs(monkeypatch, tmp_path, capsys):
    """Round 5 of #635: two candidates qualified at the same commit share its
    runs listing; each re-runs only its own branch's runs, and one whose runs
    cannot be read is reported while the other is still refreshed."""

    cli = _cli()
    first = make_receipt(pair=make_pair(model="2.200.0"))
    second = make_receipt(pair=make_pair(model="2.201.0"))
    head = first.harness.git_commit
    assert second.harness.git_commit == head
    branches = {candidate_branch(r.pair): head for r in (first, second)}
    pull_requests = [
        _candidate_pr(number, name, head)
        for number, name in enumerate(branches, start=1)
    ]
    monkeypatch.setattr(cli, "latest_receipts", lambda root, **_: [first, second])
    monkeypatch.setattr(cli, "_candidate_pull_requests", lambda: pull_requests)
    monkeypatch.setattr(cli, "_now", lambda: _instant(NOW))
    code = ".github/workflows/pr_code_changes.yaml"
    first_branch, second_branch = branches
    runs = [
        _listed_run(
            31, head, first_branch, code, "pull_request", "completed", "failure", 1
        ),
        _listed_run(
            32, head, second_branch, code, "pull_request", "completed", "failure", 1
        ),
    ]
    calls = []
    unreadable = {"once": True}

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[:3] == ["gh", "api", "graphql"]:
            return SimpleNamespace(
                returncode=0, stdout=graphql_base_changes_output(argv, set())
            )
        if argv[:2] == ["gh", "api"] and argv[4:5] == PULLS:
            return SimpleNamespace(
                returncode=0, stdout=rest_pulls_output(argv, pull_requests)
            )
        if argv[:2] == ["gh", "api"]:
            if unreadable.pop("once", False):
                return SimpleNamespace(returncode=1, stdout="")
            return SimpleNamespace(
                returncode=0, stdout="\n".join(json.dumps(run) for run in runs)
            )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=fake_run))
    args = cli.parser().parse_args(["refresh-pr-checks", "--ledger", str(tmp_path)])
    assert args.func(args) == 0
    output = capsys.readouterr().out
    assert f"::warning::could not read the runs of {first_branch}" in output
    assert [call[3] for call in calls if call[:3] == ["gh", "run", "rerun"]] == ["32"]


@pytest.mark.parametrize(
    "shared", ["another base", "a base change", "unreadable", "unreadable history"]
)
def test_refresh_leaves_a_candidate_whose_branch_runs_are_shared(
    monkeypatch, tmp_path, capsys, shared
):
    """Round 6 of #635: a pull request from the candidate branch to another
    base runs on the same commit and branch, so the candidate's runs cannot
    be told from its runs; refresh re-runs none of them (promotion refuses
    the candidate anyway), and the next candidate is still refreshed. Round
    7: so does the candidate's own pull request once its base was changed.
    The same holds while that branch's pull requests, or their base history,
    cannot be read."""

    cli = _cli()
    first = make_receipt(pair=make_pair(model="2.200.0"))
    second = make_receipt(pair=make_pair(model="2.201.0"))
    head = first.harness.git_commit
    first_branch, second_branch = (candidate_branch(r.pair) for r in (first, second))
    pull_requests = [
        _candidate_pr(1, first_branch, head),
        _candidate_pr(2, second_branch, head),
    ]
    other = _candidate_pr(7, first_branch, head, baseRefName="release")
    monkeypatch.setattr(cli, "latest_receipts", lambda root, **_: [first, second])
    monkeypatch.setattr(cli, "_candidate_pull_requests", lambda: pull_requests)
    monkeypatch.setattr(cli, "_now", lambda: _instant(NOW))
    code = ".github/workflows/pr_code_changes.yaml"
    runs = [
        _listed_run(
            31, head, first_branch, code, "pull_request", "completed", "failure", 1
        ),
        _listed_run(
            32, head, second_branch, code, "pull_request", "completed", "failure", 1
        ),
    ]
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        if argv[:3] == ["gh", "api", "graphql"]:
            number = int(next(v for v in argv if v.startswith("number="))[7:])
            if number == 1 and shared == "unreadable history":
                return SimpleNamespace(returncode=1, stdout="")
            changed = {1} if shared == "a base change" else set()
            return SimpleNamespace(
                returncode=0, stdout=graphql_base_changes_output(argv, changed)
            )
        if argv[:2] == ["gh", "api"] and argv[4:5] == PULLS:
            if f"head=PolicyEngine:{first_branch}" in argv and shared == "unreadable":
                return SimpleNamespace(returncode=1, stdout="")
            listing = [*pull_requests, other] if shared == "another base" else []
            return SimpleNamespace(
                returncode=0,
                stdout=rest_pulls_output(argv, listing or pull_requests),
            )
        if argv[:2] == ["gh", "api"]:
            return SimpleNamespace(
                returncode=0, stdout="\n".join(json.dumps(run) for run in runs)
            )
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(cli, "subprocess", SimpleNamespace(run=fake_run))
    args = cli.parser().parse_args(["refresh-pr-checks", "--ledger", str(tmp_path)])
    assert args.func(args) == 0
    output = capsys.readouterr().out
    if shared.startswith("unreadable"):
        assert f"::warning::could not read the pull requests from {first_branch}" in (
            output
        )
    else:
        assert f"::warning::not re-running {first_branch}'s runs" in output
        assert (
            "#7 (to release, open)"
            if shared == "another base"
            else "#1 (the candidate's own, after a base change)"
        ) in output
    assert [call[3] for call in calls if call[:3] == ["gh", "run", "rerun"]] == ["32"]
