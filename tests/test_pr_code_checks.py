"""Exercise the PR code path check and the required job's result handling."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = (
    Path(__file__).resolve().parents[1] / ".github/workflows/pr_code_changes.yaml"
)


def test_code_checks_run_for_every_pull_request():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    triggers = workflow.get("on", workflow.get(True))
    assert set(triggers["pull_request"]) == {"types"}
    assert set(triggers["pull_request"]["types"]) == {
        "opened",
        "synchronize",
        "reopened",
        "edited",
    }
    assert "workflow_dispatch" in triggers
    jobs = workflow["jobs"]
    required = jobs["PR-Checks"]
    assert required["name"] == "PR code checks"
    assert required["if"] == "always()"
    assert required["steps"][0]["if"] == "failure() || cancelled()"
    assert required["steps"][0]["run"] == "exit 1"
    assert set(required["needs"]) == set(jobs) - {"PR-Checks"}
    for name in set(required["needs"]) - {"Changes"}:
        assert jobs[name]["needs"] == "Changes"
        assert "needs.Changes.outputs.code == 'true'" in jobs[name]["if"]


def test_classifies_docs_only_and_checks_manually_dispatched_runs(tmp_path):
    command = yaml.safe_load(WORKFLOW.read_text())["jobs"]["Changes"]["steps"][-1][
        "run"
    ]

    def git(*args):
        return subprocess.check_output(
            ["git", *args],
            cwd=tmp_path,
            text=True,
        ).strip()

    git("init", "-q")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    git("commit", "--allow-empty", "-qm", "Base")
    base = git("rev-parse", "HEAD")
    output = tmp_path / "output"

    def classify(event):
        output.write_text("")
        result = subprocess.run(
            ["bash", "-ec", command],
            cwd=tmp_path,
            env={
                **os.environ,
                "EVENT": event,
                "BASE_SHA": base,
                "HEAD_SHA": git("rev-parse", "HEAD"),
                "GITHUB_OUTPUT": str(output),
            },
            check=False,
        )
        assert result.returncode == 0
        return output.read_text().strip()

    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/overview.md").write_text("Overview")
    (tmp_path / "README.md").write_text("Read me")
    git("add", "docs", "README.md")
    git("commit", "-qm", "Update documentation")
    assert classify("pull_request") == "code=false"
    assert classify("workflow_dispatch") == "code=true"

    (tmp_path / "code.py").write_text("pass")
    git("add", "code.py")
    git("commit", "-qm", "Add code")
    assert classify("pull_request") == "code=true"


@pytest.mark.parametrize(
    "code, trusted, changes, lint, bundle, passes",
    [
        ("false", True, "success", "skipped", "skipped", True),
        ("true", True, "success", "success", "success", True),
        ("true", False, "success", "success", "skipped", True),
        ("true", True, "success", "failure", "success", False),
        ("true", True, "success", "cancelled", "success", False),
        ("true", True, "success", "skipped", "success", False),
        ("true", True, "success", "success", "skipped", False),
        ("false", True, "failure", "skipped", "skipped", False),
    ],
)
def test_required_job_reports_only_expected_results(
    code, trusted, changes, lint, bundle, passes
):
    job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["PR-Checks"]
    results = {
        name: {"result": "success" if code == "true" else "skipped"}
        for name in job["needs"]
    }
    results["Changes"] = {"result": changes, "outputs": {"code": code}}
    results["Lint"] = {"result": lint}
    results["BundleVerification"] = {"result": bundle}
    result = subprocess.run(
        ["bash", "-ec", job["steps"][-1]["run"]],
        env={
            **os.environ,
            "RESULTS": json.dumps(results),
            "VERIFY_BUNDLE": json.dumps(trusted),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode in (0, 1), result.stderr
    assert (result.returncode == 0) is passes, result.stderr


def test_retargeted_changelog_requires_a_fragment_added_by_the_pr(tmp_path):
    workflow = yaml.safe_load(WORKFLOW.read_text())
    steps = workflow["jobs"]["check-changelog"]["steps"]
    check = steps[-1]
    repository = WORKFLOW.parents[2]

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-qb", "main")
    git("config", "user.name", "Test")
    git("config", "user.email", "test@example.org")
    (tmp_path / ".github").mkdir()
    script = tmp_path / ".github/check-changelog.sh"
    script.write_bytes((repository / ".github/check-changelog.sh").read_bytes())
    script.chmod(0o755)
    (tmp_path / "pyproject.toml").write_bytes(
        (repository / "pyproject.toml").read_bytes()
    )
    git("add", ".")
    git("commit", "-qm", "Initial checkout")
    git("branch", "release")
    (tmp_path / "README.md").write_text("Main change")
    git("add", ".")
    git("commit", "-qm", "Advance main")
    git("update-ref", "refs/remotes/origin/main", "HEAD")

    git("switch", "-q", "release")
    fragments = tmp_path / "changelog.d"
    fragments.mkdir()
    (fragments / "100.fixed.md").write_text("Existing release fragment")
    git("add", ".")
    git("commit", "-qm", "Add release fragment")
    git("branch", "feature")
    (tmp_path / "release.py").write_text("pass")
    git("add", ".")
    git("commit", "-qm", "Advance release")
    release = git("rev-parse", "HEAD")

    git("switch", "-q", "feature")
    (tmp_path / "code.py").write_text("pass")
    git("add", ".")
    git("commit", "-qm", "Add feature without a fragment")
    assert git("diff", "--name-only", f"{release}...HEAD") == "code.py"

    def run_check(base):
        return subprocess.run(
            ["bash", "-ec", check["run"]],
            cwd=tmp_path,
            env={**os.environ, "BASE_SHA": base},
            capture_output=True,
            text=True,
            check=False,
        )

    refused = run_check(release)
    assert refused.returncode == 1, refused.stdout + refused.stderr
    assert "No new newsfragments found" in refused.stdout
    assert run_check("").returncode == 0

    (fragments / "101.fixed.md").write_text("Feature fragment")
    git("add", ".")
    git("commit", "-qm", "Add feature fragment")
    assert run_check(release).returncode == 0
    assert check["env"]["BASE_SHA"] == "${{ github.event.pull_request.base.sha }}"
    assert (
        steps[0]["with"]["ref"]
        == "${{ github.event.pull_request.head.sha || github.sha }}"
    )


@pytest.mark.parametrize("status", [None, "failure", "cancelled", "skipped"])
def test_required_job_rejects_missing_or_unsuccessful_needs(status):
    job = yaml.safe_load(WORKFLOW.read_text())["jobs"]["PR-Checks"]
    success = {name: {"result": "success"} for name in job["needs"]}
    success["Changes"]["outputs"] = {"code": "true"}
    for name in success:
        results = dict(success)
        if status is None:
            del results[name]
        else:
            results[name] = {**results[name], "result": status}
        result = subprocess.run(
            ["bash", "-ec", job["steps"][-1]["run"]],
            env={**os.environ, "RESULTS": json.dumps(results), "VERIFY_BUNDLE": "true"},
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode == 1, (name, status, result.stdout, result.stderr)
