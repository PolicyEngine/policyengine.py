"""The Tuesday and Friday model compatibility workflow and its helper script.

``.github/workflows/check-model-compatibility.yaml`` checks each country's
newest model release against the Microcosm builds the bundle pins, on
Tuesdays and Fridays and by hand. A pass opens a draft certification pull
request on a branch named after the country and model version; a failure
opens or updates one issue per country. The same runs check the newest
policyengine-core release against both countries' pinned builds and model
versions: a pass of both countries opens one draft pull request that moves
the core pin, and a failure opens or updates one issue for both countries. A
run started by hand from another branch checks that branch and commits its
result there, with no pull request and no issue. Each data build is checked in
a job of its own, and one more job per certification commits the results.
``scripts/compatibility_workflow.py`` holds the steps that are more than one
command. No test here calls GitHub or PyPI.
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = REPO_ROOT / ".github" / "workflows"
WORKFLOW_PATH = WORKFLOWS / "check-model-compatibility.yaml"
SCRIPT_PATH = REPO_ROOT / "scripts" / "compatibility_workflow.py"
CERTIFY_BUILD_PATH = REPO_ROOT / "scripts" / "certify_build.py"
BUNDLE_PATH = REPO_ROOT / "src" / "policyengine" / "data" / "bundle" / "manifest.json"

US_NATIONAL_URI = (
    "https://huggingface.co/datasets/policyengine/populace-us/resolve/"
    "0ff35303e4e5c10bf1cfb2da8f65c83d7dfa9ab3/releases/microcosm-us-2024-national/"
    "populace-us-2024-spm-20260915/release_manifest.json"
)
US_LOCAL_AREA_URI = (
    "https://huggingface.co/datasets/policyengine/populace-us/resolve/"
    "28f355b8931d14fd9705ebe818554f578f1719d6/releases/microcosm-us-2024-local/"
    "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/release_manifest.json"
)
UK_NATIONAL_URI = (
    "https://huggingface.co/datasets/policyengine/populace-uk-private/resolve/"
    "a80a4bf70ab4ffeac77357fe0633d3cee4ce7401/releases/microcosm-uk-2024-25-national/"
    "uk-frs-calibration-attempt-20261122T100732Z-b891aa69/release_manifest.json"
)
UK_LOCAL_AREA_URI = (
    "https://huggingface.co/datasets/policyengine/populace-uk-private/resolve/"
    "9da099465da06f020d9125f60e49c88180a9e607/releases/microcosm-uk-2024-25-dense/"
    "uk-local-candidate-f100-s42-20261123T075147Z-7081d968/release_manifest.json"
)


def load_script():
    assert SCRIPT_PATH.exists(), SCRIPT_PATH
    spec = importlib.util.spec_from_file_location(
        "compatibility_workflow_for_test", SCRIPT_PATH
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def make_bundle(us_version="2.2.2", uk_version="2.179.2", core_version="3.34.10"):
    """The fields of a bundle manifest that the plan reads."""

    return {
        "countries": {
            "us": {"model_package": "policyengine-us"},
            "uk": {"model_package": "policyengine-uk"},
        },
        "packages": {
            "policyengine-core": {"name": "policyengine-core", "version": core_version},
            "policyengine-us": {"name": "policyengine-us", "version": us_version},
            "policyengine-uk": {"name": "policyengine-uk", "version": uk_version},
        },
        "data_releases": {
            "us": {
                "build_id": "populace-us-2024-spm-20260915",
                "release_manifest_uri": US_NATIONAL_URI,
                "regional_release_manifest_uri": US_LOCAL_AREA_URI,
            },
            "uk": {
                "build_id": "uk-frs-calibration-attempt-20261122T100732Z-b891aa69",
                "release_manifest_uri": UK_NATIONAL_URI,
                "regional_release_manifest_uri": UK_LOCAL_AREA_URI,
            },
        },
    }


def newest_versions(**versions):
    def newest(package):
        return versions[package]

    return newest


def no_pull_requests(branch):
    return False


def workflow():
    assert WORKFLOW_PATH.exists(), WORKFLOW_PATH
    return yaml.safe_load(WORKFLOW_PATH.read_text())


# main's newest commit, or the commit of another branch that the plan read.
PLANNED_REF = (
    "${{ github.ref == 'refs/heads/main' && github.ref || needs.plan.outputs.commit }}"
)


def triggers(document):
    # PyYAML reads the bare key ``on`` as the boolean True.
    return document.get("on", document.get(True))


#: Every run reports, but one that finds its pull request open, or the pins
#: changed, says nothing about the version.
REPORT_CONDITION = (
    "${{ always() && steps.build-checks.outputs.certified != 'true' "
    "&& steps.build-checks.outputs.changed_pins == '' }}"
)


def steps_of(job):
    return job["steps"]


def step_named(job, name):
    matches = [step for step in steps_of(job) if step.get("name") == name]
    assert len(matches) == 1, (name, [step.get("name") for step in steps_of(job)])
    return matches[0]


def step_running(job, command):
    matches = [step for step in steps_of(job) if command in step.get("run", "")]
    assert len(matches) == 1, (command, [step.get("name") for step in steps_of(job)])
    return matches[0]


# ── The plan: which model version each country checks ─────────────────────


def test_plan_checks_each_countrys_newest_release_against_its_pinned_builds():
    script = load_script()

    entries = script.plan_countries(
        make_bundle(),
        countries=["us", "uk"],
        model_version=None,
        newest_version=newest_versions(
            **{"policyengine-us": "2.150.0", "policyengine-uk": "2.180.0"}
        ),
        pull_request_exists=no_pull_requests,
    )

    assert [entry["country"] for entry in entries] == ["us", "uk"]
    us_entry, uk_entry = entries
    assert us_entry == {
        "country": "us",
        "model_package": "policyengine-us",
        "pinned_version": "2.2.2",
        "pinned_core_version": "3.34.10",
        "model_version": "2.150.0",
        "national_release": "microcosm-us-2024-national",
        "national_build": "populace-us-2024-spm-20260915",
        "local_area_release": "microcosm-us-2024-local",
        "local_area_build": "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z",
        "branch": "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0",
        "opens_pull_request": True,
        "action": "check",
        "reason": None,
    }
    assert uk_entry["national_build"] == (
        "uk-frs-calibration-attempt-20261122T100732Z-b891aa69"
    )
    assert uk_entry["local_area_release"] == "microcosm-uk-2024-25-dense"
    assert uk_entry["local_area_build"] == (
        "uk-local-candidate-f100-s42-20261123T075147Z-7081d968"
    )
    assert (
        uk_entry["branch"]
        == "certify/uk/uk-frs-calibration-attempt-20261122T100732Z-b891aa69/uk-local-candidate-f100-s42-20261123T075147Z-7081d968/policyengine-uk-2.180.0"
    )
    assert uk_entry["action"] == "check"


def test_plan_skips_a_country_whose_newest_release_is_already_pinned():
    script = load_script()

    entries = script.plan_countries(
        make_bundle(uk_version="2.180.0"),
        countries=["us", "uk"],
        model_version=None,
        newest_version=newest_versions(
            **{"policyengine-us": "2.150.0", "policyengine-uk": "2.180.0"}
        ),
        pull_request_exists=no_pull_requests,
    )

    by_country = {entry["country"]: entry for entry in entries}
    assert by_country["us"]["action"] == "check"
    assert by_country["uk"]["action"] == "skip"
    assert by_country["uk"]["reason"] == "already_pinned"


def test_plan_skips_a_version_that_already_has_a_pull_request():
    script = load_script()
    asked = []

    def pull_request_exists(branch):
        asked.append(branch)
        return (
            branch
            == "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0"
        )

    entries = script.plan_countries(
        make_bundle(),
        countries=["us", "uk"],
        model_version=None,
        newest_version=newest_versions(
            **{"policyengine-us": "2.150.0", "policyengine-uk": "2.180.0"}
        ),
        pull_request_exists=pull_request_exists,
    )

    by_country = {entry["country"]: entry for entry in entries}
    assert by_country["us"]["action"] == "skip"
    assert by_country["us"]["reason"] == "pull_request_exists"
    assert by_country["uk"]["action"] == "check"
    assert sorted(asked) == [
        "certify/uk/uk-frs-calibration-attempt-20261122T100732Z-b891aa69/uk-local-candidate-f100-s42-20261123T075147Z-7081d968/policyengine-uk-2.180.0",
        "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0",
    ]


def test_plan_skips_a_version_whose_branch_was_pushed_without_a_pull_request():
    """A run that pushed its branch but failed to open the pull request.

    Pushing to the same branch again would fail, so the version is left out
    until someone opens the pull request or deletes the branch.
    """

    script = load_script()

    entries = script.plan_countries(
        make_bundle(),
        countries=["us", "uk"],
        model_version=None,
        newest_version=newest_versions(
            **{"policyengine-us": "2.150.0", "policyengine-uk": "2.180.0"}
        ),
        pull_request_exists=no_pull_requests,
        branch_exists=lambda branch: branch.startswith("certify/us/"),
    )

    by_country = {entry["country"]: entry for entry in entries}
    assert by_country["us"]["action"] == "skip"
    assert by_country["us"]["reason"] == "branch_exists"
    assert by_country["uk"]["action"] == "check"


def test_plan_still_checks_one_country_when_the_other_cannot_be_planned():
    """PyPI, gh or a manifest entry failing for one country leaves the other's
    check in the matrix; the failed country is listed with its error."""

    script = load_script()

    def newest_version(package):
        if package == "policyengine-uk":
            raise OSError("HTTP Error 503: Service Unavailable")
        return "2.150.0"

    entries = script.plan_countries(
        make_bundle(),
        countries=["us", "uk"],
        model_version=None,
        newest_version=newest_version,
        pull_request_exists=no_pull_requests,
    )

    by_country = {entry["country"]: entry for entry in entries}
    assert by_country["us"]["action"] == "check"
    assert by_country["uk"]["action"] == "error"
    assert "HTTP Error 503" in by_country["uk"]["reason"]


def test_plan_lists_a_country_whose_github_lookup_failed():
    script = load_script()

    def pull_request_exists(branch):
        if branch.startswith("certify/us/"):
            raise subprocess.CalledProcessError(1, ["gh", "api"])
        return False

    entries = script.plan_countries(
        make_bundle(),
        countries=["us", "uk"],
        model_version=None,
        newest_version=newest_versions(
            **{"policyengine-us": "2.150.0", "policyengine-uk": "2.180.0"}
        ),
        pull_request_exists=pull_request_exists,
    )

    by_country = {entry["country"]: entry for entry in entries}
    assert by_country["us"]["action"] == "error"
    assert "CalledProcessError" in by_country["us"]["reason"]
    assert by_country["uk"]["action"] == "check"


def test_plan_checks_a_version_again_after_a_new_local_area_build_is_pinned():
    """Pull requests for this version and national build that were checked
    against another local-area build do not stop the check: the branch names
    both builds."""

    script = load_script()

    def pull_request_exists(branch):
        # Every earlier pull request names some other local-area build.
        return (
            "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z" not in branch
        )

    entries = script.plan_countries(
        make_bundle(),
        countries=["us"],
        model_version="2.150.0",
        newest_version=newest_versions(),
        pull_request_exists=pull_request_exists,
    )

    assert entries[0]["action"] == "check"
    assert entries[0]["branch"] == (
        "certify/us/populace-us-2024-spm-20260915/"
        "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/"
        "policyengine-us-2.150.0"
    )


def test_plan_checks_a_named_version_for_one_country_without_asking_pypi():
    script = load_script()

    def newest_version(package):
        raise AssertionError("a named version must not look up the newest")

    entries = script.plan_countries(
        make_bundle(),
        countries=["uk"],
        model_version="2.179.5",
        newest_version=newest_version,
        pull_request_exists=no_pull_requests,
    )

    assert len(entries) == 1
    assert entries[0]["country"] == "uk"
    assert entries[0]["model_version"] == "2.179.5"
    assert (
        entries[0]["branch"]
        == "certify/uk/uk-frs-calibration-attempt-20261122T100732Z-b891aa69/uk-local-candidate-f100-s42-20261123T075147Z-7081d968/policyengine-uk-2.179.5"
    )
    assert entries[0]["action"] == "check"


def test_plan_refuses_a_named_version_for_both_countries():
    script = load_script()

    with pytest.raises(ValueError, match="one country"):
        script.plan_countries(
            make_bundle(),
            countries=["us", "uk"],
            model_version="2.150.0",
            newest_version=newest_versions(),
            pull_request_exists=no_pull_requests,
        )


@pytest.mark.parametrize("version", ["2.150.0 ", "2.150.0;rm", "../2.150.0", ""])
def test_plan_refuses_a_version_that_is_not_a_plain_release_number(version):
    script = load_script()

    with pytest.raises(ValueError, match="version"):
        script.plan_countries(
            make_bundle(),
            countries=["us"],
            model_version=version,
            newest_version=newest_versions(),
            pull_request_exists=no_pull_requests,
        )


def test_plan_reads_the_committed_bundle():
    """The committed bundle has every field the plan reads, for both countries."""

    script = load_script()
    bundle = json.loads(BUNDLE_PATH.read_text())

    entries = script.plan_countries(
        bundle,
        countries=["us", "uk"],
        model_version=None,
        newest_version=lambda package: "999.0.0",
        pull_request_exists=no_pull_requests,
    )

    for entry in entries:
        assert entry["action"] == "check"
        assert (
            entry["national_build"]
            == bundle["data_releases"][entry["country"]]["build_id"]
        )
        assert entry["local_area_build"]
        assert (
            entry["pinned_version"]
            == (bundle["packages"][entry["model_package"]]["version"])
        )


def test_plan_command_writes_the_matrix_of_countries_to_check(tmp_path, monkeypatch):
    script = load_script()
    bundle_path = tmp_path / "manifest.json"
    bundle_path.write_text(json.dumps(make_bundle(uk_version="2.180.0")))
    github_output = tmp_path / "github_output"
    monkeypatch.setattr(script, "BUNDLE_PATH", bundle_path)
    monkeypatch.setattr(
        script,
        "newest_pypi_version",
        newest_versions(**{"policyengine-us": "2.150.0", "policyengine-uk": "2.180.0"}),
    )
    monkeypatch.setattr(
        script,
        "pull_request_exists",
        lambda repository, branch: False,
    )
    monkeypatch.setattr(script, "remote_branch_exists", lambda branch: False)

    exit_code = script.main(
        [
            "plan",
            "--check",
            "models",
            "--country",
            "both",
            "--repository",
            "PolicyEngine/policyengine.py",
            "--github-output",
            str(github_output),
        ]
    )

    assert exit_code == 0
    outputs = dict(
        line.split("=", 1) for line in github_output.read_text().splitlines()
    )
    matrix = json.loads(outputs["matrix"])
    assert [entry["country"] for entry in matrix] == ["us"]
    assert matrix[0]["model_version"] == "2.150.0"
    assert outputs["any"] == "true"
    assert outputs.get("unplanned") == ""


def test_plan_command_reports_nothing_to_check(tmp_path, monkeypatch):
    script = load_script()
    bundle_path = tmp_path / "manifest.json"
    bundle_path.write_text(json.dumps(make_bundle(us_version="2.150.0")))
    github_output = tmp_path / "github_output"
    monkeypatch.setattr(script, "BUNDLE_PATH", bundle_path)
    monkeypatch.setattr(script, "newest_pypi_version", lambda package: "2.150.0")
    monkeypatch.setattr(script, "pull_request_exists", lambda repository, branch: False)
    monkeypatch.setattr(script, "remote_branch_exists", lambda branch: False)

    exit_code = script.main(
        [
            "plan",
            "--check",
            "models",
            "--country",
            "us",
            "--repository",
            "PolicyEngine/policyengine.py",
            "--github-output",
            str(github_output),
        ]
    )

    assert exit_code == 0
    outputs = dict(
        line.split("=", 1) for line in github_output.read_text().splitlines()
    )
    assert json.loads(outputs["matrix"]) == []
    assert outputs["any"] == "false"


def test_plan_command_skips_a_branch_already_on_github(tmp_path, monkeypatch):
    script = load_script()
    bundle_path = tmp_path / "manifest.json"
    bundle_path.write_text(json.dumps(make_bundle()))
    github_output = tmp_path / "github_output"
    asked = []
    monkeypatch.setattr(script, "BUNDLE_PATH", bundle_path)
    monkeypatch.setattr(script, "newest_pypi_version", lambda package: "2.150.0")
    monkeypatch.setattr(script, "pull_request_exists", lambda repository, branch: False)
    monkeypatch.setattr(
        script,
        "remote_branch_exists",
        lambda branch: asked.append(branch) or True,
    )

    exit_code = script.main(
        [
            "plan",
            "--check",
            "models",
            "--country",
            "us",
            "--repository",
            "PolicyEngine/policyengine.py",
            "--github-output",
            str(github_output),
        ]
    )

    assert exit_code == 0
    assert asked == [
        "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0"
    ]
    outputs = dict(
        line.split("=", 1) for line in github_output.read_text().splitlines()
    )
    assert json.loads(outputs["matrix"]) == []
    assert outputs["any"] == "false"


def test_plan_command_names_the_countries_it_could_not_plan(
    tmp_path, monkeypatch, capsys
):
    script = load_script()
    bundle_path = tmp_path / "manifest.json"
    bundle_path.write_text(json.dumps(make_bundle()))
    github_output = tmp_path / "github_output"

    def newest_pypi_version(package):
        if package == "policyengine-uk":
            raise OSError("HTTP Error 503: Service Unavailable")
        return "2.150.0"

    monkeypatch.setattr(script, "BUNDLE_PATH", bundle_path)
    monkeypatch.setattr(script, "newest_pypi_version", newest_pypi_version)
    monkeypatch.setattr(script, "pull_request_exists", lambda repository, branch: False)
    monkeypatch.setattr(script, "remote_branch_exists", lambda branch: False)

    exit_code = script.main(
        [
            "plan",
            "--check",
            "models",
            "--country",
            "both",
            "--repository",
            "PolicyEngine/policyengine.py",
            "--github-output",
            str(github_output),
        ]
    )

    # The outputs are written, so the US check runs; a later step fails the
    # plan job for the UK.
    assert exit_code == 0
    outputs = dict(
        line.split("=", 1) for line in github_output.read_text().splitlines()
    )
    assert [entry["country"] for entry in json.loads(outputs["matrix"])] == ["us"]
    assert outputs["any"] == "true"
    assert outputs["unplanned"] == "uk"
    assert "HTTP Error 503" in capsys.readouterr().out


class FakeRun:
    """Stands in for subprocess.run and records the commands it is given."""

    def __init__(self, stdout):
        self.stdout = stdout
        self.commands = []

    def __call__(self, command, **options):
        self.commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout=self.stdout, stderr="")


def test_pull_request_exists_lists_this_repositorys_pull_requests_from_the_branch(
    monkeypatch,
):
    script = load_script()
    branch = "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0"
    one_pull_request = FakeRun("1\n")
    monkeypatch.setattr(script.subprocess, "run", one_pull_request)

    assert script.pull_request_exists("PolicyEngine/policyengine.py", branch) is True
    assert one_pull_request.commands == [
        [
            "gh",
            "api",
            "-X",
            "GET",
            "repos/PolicyEngine/policyengine.py/pulls",
            "-f",
            f"head=PolicyEngine:{branch}",
            "-f",
            "state=all",
            "--jq",
            "length",
        ]
    ]

    monkeypatch.setattr(script.subprocess, "run", FakeRun("0\n"))
    assert script.pull_request_exists("PolicyEngine/policyengine.py", branch) is False


def test_remote_branch_exists_asks_origin_for_that_branch_only(monkeypatch):
    script = load_script()
    branch = "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0"
    listed = FakeRun(f"0123abcd\trefs/heads/{branch}\n")
    monkeypatch.setattr(script.subprocess, "run", listed)

    assert script.remote_branch_exists(branch) is True
    assert listed.commands == [
        [
            "git",
            "-C",
            str(script.REPO_ROOT),
            "ls-remote",
            "--heads",
            "origin",
            f"refs/heads/{branch}",
        ]
    ]

    # git ls-remote matches the end of a ref's name, so a longer branch name
    # that ends the same way is listed too; it is not this branch.
    monkeypatch.setattr(
        script.subprocess,
        "run",
        FakeRun(f"0123abcd\trefs/heads/someone/refs/heads/{branch}\n"),
    )
    assert script.remote_branch_exists(branch) is False

    monkeypatch.setattr(script.subprocess, "run", FakeRun(""))
    assert script.remote_branch_exists(branch) is False


# ── The outcome of a run ──────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("certify", "pull_request", "job_status", "expected"),
    [
        ("success", "success", "success", ("passed", None)),
        ("failure", "skipped", "failure", ("failed", "certification")),
        # A setup step (checkout, install) failed before certification ran.
        ("skipped", "skipped", "failure", ("failed", "setup")),
        ("success", "failure", "failure", ("failed", "pull_request")),
        # The App token step failed, so the pull request step was skipped.
        ("success", "skipped", "failure", ("failed", "pull_request")),
        ("cancelled", "skipped", "cancelled", ("cancelled", None)),
        # Cancelled during setup: both steps were skipped.
        ("skipped", "skipped", "cancelled", ("cancelled", None)),
        ("success", "cancelled", "cancelled", ("cancelled", None)),
        # Cancelled after the pull request was opened.
        ("success", "success", "cancelled", ("passed", None)),
    ],
)
def test_outcome_of_a_run_from_its_steps_and_the_job(
    certify, pull_request, job_status, expected
):
    script = load_script()

    assert script.outcome_of(certify, pull_request, job_status) == expected


def test_outcome_names_the_builds_whose_checks_did_not_pass():
    script = load_script()
    failed = "US local-area build"

    assert script.outcome_of("skipped", "skipped", "failure", failed) == (
        "failed",
        "compatibility check of the US local-area build",
    )
    # A cancelled run says nothing about the version.
    assert script.outcome_of("skipped", "skipped", "cancelled", failed) == (
        "cancelled",
        None,
    )


# ── The failure issue ─────────────────────────────────────────────────────


class FakeIssues:
    """The issue calls the report makes, recorded instead of sent to GitHub."""

    def __init__(self, open_issues=()):
        self.open_issues = list(open_issues)
        self.calls = []

    def list_open(self, repository):
        self.calls.append(("list", repository))
        return list(self.open_issues)

    def create(self, repository, title, body):
        self.calls.append(("create", repository, title, body))

    def comment(self, repository, number, body):
        self.calls.append(("comment", repository, number, body))

    def close(self, repository, number, comment):
        self.calls.append(("close", repository, number, comment))


def make_entry(script, country="us", version="2.150.0", target_branch=None):
    return script.plan_countries(
        make_bundle(),
        countries=[country],
        model_version=version,
        newest_version=newest_versions(),
        pull_request_exists=no_pull_requests,
        target_branch=target_branch,
    )[0]


RUN_URL = "https://github.com/PolicyEngine/policyengine.py/actions/runs/3"
REPOSITORY = "PolicyEngine/policyengine.py"


def test_a_failure_opens_one_issue_for_the_country():
    script = load_script()
    issues = FakeIssues(
        open_issues=[{"number": 5, "title": "Model compatibility check failed: UK"}]
    )

    script.report(
        make_entry(script, "us"),
        outcome="failed",
        failed_step="certification",
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
    )

    created = [call for call in issues.calls if call[0] == "create"]
    assert len(created) == 1
    _, repository, title, body = created[0]
    assert repository == REPOSITORY
    assert title == "Model compatibility check failed: US"
    assert "policyengine-us 2.150.0" in body
    assert "populace-us-2024-spm-20260915" in body
    assert "certification" in body
    assert RUN_URL in body
    assert not [call for call in issues.calls if call[0] in ("comment", "close")]


def test_a_repeated_failure_comments_on_the_open_issue():
    script = load_script()
    issues = FakeIssues(
        open_issues=[{"number": 7, "title": "Model compatibility check failed: US"}]
    )

    script.report(
        make_entry(script, "us", "2.151.0"),
        outcome="failed",
        failed_step="certification",
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
    )

    comments = [call for call in issues.calls if call[0] == "comment"]
    assert len(comments) == 1
    assert comments[0][2] == 7
    assert "policyengine-us 2.151.0" in comments[0][3]
    assert RUN_URL in comments[0][3]
    assert not [call for call in issues.calls if call[0] in ("create", "close")]


def test_a_pass_closes_the_countrys_open_issue():
    script = load_script()
    issues = FakeIssues(
        open_issues=[
            {"number": 7, "title": "Model compatibility check failed: US"},
            {"number": 8, "title": "Model compatibility check failed: UK"},
        ]
    )

    script.report(
        make_entry(script, "us", "2.152.0"),
        outcome="passed",
        failed_step=None,
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
    )

    closed = [call for call in issues.calls if call[0] == "close"]
    assert len(closed) == 1
    assert closed[0][2] == 7
    assert "policyengine-us 2.152.0" in closed[0][3]
    assert not [call for call in issues.calls if call[0] in ("create", "comment")]


def test_a_pass_with_no_open_issue_changes_nothing():
    script = load_script()
    issues = FakeIssues()

    script.report(
        make_entry(script, "uk", "2.180.0"),
        outcome="passed",
        failed_step=None,
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
    )

    assert [call[0] for call in issues.calls] == ["list"]


def test_a_cancelled_run_leaves_the_issue_alone():
    script = load_script()
    issues = FakeIssues(
        open_issues=[{"number": 7, "title": "Model compatibility check failed: US"}]
    )

    script.report(
        make_entry(script, "us"),
        outcome="cancelled",
        failed_step=None,
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
    )

    assert issues.calls == []


def report_command_calls(script, monkeypatch, *outcome_options):
    """The issue calls the report command makes for a UK model check."""

    issues = FakeIssues()
    monkeypatch.setattr(script, "GitHubIssues", lambda: issues)
    exit_code = script.main(
        [
            "report",
            "--entry",
            json.dumps(make_entry(script, "uk", "2.180.0")),
            *outcome_options,
            "--run-url",
            RUN_URL,
            "--repository",
            REPOSITORY,
        ]
    )
    assert exit_code == 0
    return issues.calls


@pytest.mark.parametrize(
    "outcome_options",
    [
        # The issue step passes the steps' outcomes.
        [
            "--certify-outcome",
            "failure",
            "--pull-request-outcome",
            "skipped",
            "--job-status",
            "failure",
            "--pull-request",
            "",
        ],
        # The command also takes the result itself, in place of the outcomes.
        ["--outcome", "failed", "--failed-step", "certification"],
    ],
    ids=["step outcomes", "named outcome"],
)
def test_the_report_command_reads_a_model_checks_failure(monkeypatch, outcome_options):
    calls = report_command_calls(load_script(), monkeypatch, *outcome_options)

    listed, created = calls
    assert listed == ("list", REPOSITORY)
    action, repository, title, body = created
    assert (action, repository) == ("create", REPOSITORY)
    assert title == "Model compatibility check failed: UK"
    assert "policyengine-uk 2.180.0" in body
    assert "Failed step: certification" in body
    assert RUN_URL in body


def test_the_report_command_makes_no_issue_call_for_a_cancelled_run(monkeypatch):
    # Cancelled during setup, so both steps were skipped.
    calls = report_command_calls(
        load_script(),
        monkeypatch,
        "--certify-outcome",
        "skipped",
        "--pull-request-outcome",
        "skipped",
        "--job-status",
        "cancelled",
    )

    assert calls == []


# ── The workflow file ─────────────────────────────────────────────────────


def test_the_uk_only_certification_workflow_is_removed():
    assert not (WORKFLOWS / "certify-uk-release.yaml").exists()
    for path in WORKFLOWS.glob("*.y*ml"):
        text = path.read_text()
        assert "policyengine-uk-release" not in text, path.name
        assert "policyengine-uk-data-release" not in text, path.name


def test_the_workflow_runs_on_tuesdays_and_fridays_and_by_hand():
    on = triggers(workflow())

    assert set(on) == {"schedule", "workflow_dispatch"}
    assert on["schedule"] == [{"cron": "17 6 * * 2,5"}]
    inputs = on["workflow_dispatch"]["inputs"]
    assert set(inputs) == {
        "country",
        "model_version",
        "check",
        "core_version",
        "us_model_version",
        "uk_model_version",
    }
    assert inputs["country"]["type"] == "choice"
    assert inputs["country"]["options"] == ["both", "us", "uk"]
    assert inputs["country"]["default"] == "both"
    assert inputs["model_version"].get("required", False) is False
    # Scheduled runs have no inputs and move core and both models together.
    assert inputs["check"]["type"] == "choice"
    assert inputs["check"]["options"] == ["combined", "all", "models", "core"]
    assert inputs["check"]["default"] == "combined"
    assert inputs["core_version"].get("required", False) is False


def test_the_workflow_token_only_reads_by_default():
    document = workflow()

    assert document["permissions"] == {"contents": "read"}
    assert document["concurrency"]["cancel-in-progress"] is False


def test_waiting_runs_queue_instead_of_replacing_each_other():
    """By default a newly queued run cancels the one already waiting, so a
    second manual run would drop the first, or a scheduled run."""

    concurrency = workflow()["concurrency"]

    assert concurrency.get("queue") == "max"
    assert concurrency["cancel-in-progress"] is False


def test_the_plan_job_passes_the_inputs_to_the_plan_command():
    plan = workflow()["jobs"]["plan"]

    assert plan["runs-on"] == "ubuntu-latest"
    assert plan["permissions"] == {"contents": "read", "pull-requests": "read"}
    step = step_running(plan, "scripts/compatibility_workflow.py plan")
    assert step["env"]["COUNTRY"] == "${{ inputs.country || 'both' }}"
    assert step["env"]["MODEL_VERSION"] == "${{ inputs.model_version }}"
    assert step["env"]["CHECK"] == "${{ inputs.check || 'combined' }}"
    assert step["env"]["CORE_VERSION"] == "${{ inputs.core_version }}"
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert '--country "$COUNTRY"' in step["run"]
    assert '--model-version "$MODEL_VERSION"' in step["run"]
    assert '--check "$CHECK"' in step["run"]
    assert '--core-version "$CORE_VERSION"' in step["run"]
    assert '--github-output "$GITHUB_OUTPUT"' in step["run"]
    assert '--ref "$GITHUB_REF"' in step["run"]
    assert '--ref-protected "$GITHUB_REF_PROTECTED"' in step["run"]
    assert set(plan["outputs"]) == {
        "matrix",
        "any",
        "core_entry",
        "core_any",
        "core_unapproved",
        "build_checks",
        "commit",
    }
    assert plan["outputs"]["core_entry"] == "${{ steps.plan.outputs.core_entry }}"
    assert plan["outputs"]["core_any"] == "${{ steps.plan.outputs.core_any }}"


def test_the_plan_job_fails_after_its_outputs_when_a_country_was_not_planned():
    plan = workflow()["jobs"]["plan"]
    steps = steps_of(plan)
    step = step_running(plan, "scripts/compatibility_workflow.py plan")
    fail = step_named(plan, "Fail when a country could not be planned")

    assert step["id"] == "plan"
    assert steps.index(step) < steps.index(fail)
    assert fail["if"] == "steps.plan.outputs.unplanned != ''"
    assert fail["env"]["UNPLANNED"] == "${{ steps.plan.outputs.unplanned }}"
    assert "exit 1" in fail["run"]


def test_the_check_job_runs_once_per_planned_country():
    check = workflow()["jobs"]["check"]

    assert check["needs"] == ["plan", "check-build"]
    # Runs for the countries planned even when the plan job failed for
    # another country, or a build's check failed or lost its runner, so that
    # the failure issue is opened.
    assert check["if"] == "${{ !cancelled() && needs.plan.outputs.any == 'true' }}"
    assert check["strategy"]["fail-fast"] is False
    assert check["strategy"]["matrix"] == {
        "include": "${{ fromJSON(needs.plan.outputs.matrix) }}"
    }
    assert check["permissions"] == {
        "contents": "read",
        "issues": "write",
        "pull-requests": "read",
    }


def test_a_check_that_runs_too_long_fails_its_step_before_the_job_limit():
    """GitHub cancels a job that reaches its own time limit, and the issue
    step leaves the issue alone after a cancelled job. A step that reaches its
    limit fails instead, and the issue step still has time."""

    check = workflow()["jobs"]["check"]
    certify = step_running(check, "scripts/bundle.py certify-build")

    step_limit = certify.get("timeout-minutes")
    assert isinstance(step_limit, int), step_limit
    assert step_limit <= check["timeout-minutes"] - 20


def test_the_check_job_certifies_the_pinned_builds_with_the_planned_version():
    check = workflow()["jobs"]["check"]
    step = step_running(check, "scripts/bundle.py certify-build")

    assert step["id"] == "certify"
    assert step["env"]["HUGGING_FACE_TOKEN"] == "${{ secrets.HUGGING_FACE_TOKEN }}"
    for option, variable, field in (
        ("--country", "COUNTRY", "country"),
        ("--national-release", "NATIONAL_RELEASE", "national_release"),
        ("--national-build", "NATIONAL_BUILD", "national_build"),
        ("--local-area-release", "LOCAL_AREA_RELEASE", "local_area_release"),
        ("--local-area-build", "LOCAL_AREA_BUILD", "local_area_build"),
        ("--model-version", "MODEL_VERSION", "model_version"),
    ):
        assert step["env"][variable] == f"${{{{ matrix.{field} }}}}", variable
        assert f'{option} "${variable}"' in step["run"], option
    # The job commits the result itself, so certify-build only changes this
    # checkout's files and writes the pull request body and the list of the
    # files it changed to an empty directory.
    assert "--in-place" in step["run"]
    assert step["env"].get("OUTPUT_DIR") == "${{ runner.temp }}/certification"
    assert '--output-dir "$OUTPUT_DIR"' in step["run"]
    assert '--pr-body-footer "$FOOTER"' in step["run"]
    assert "actions/runs/${{ github.run_id }}" in step["env"].get("FOOTER", "")


def load_certify_build():
    """``scripts/certify_build.py``, which ``bundle.py certify-build`` runs."""

    assert CERTIFY_BUILD_PATH.exists(), CERTIFY_BUILD_PATH
    name = "certify_build_for_compatibility_test"
    spec = importlib.util.spec_from_file_location(name, CERTIFY_BUILD_PATH)
    module = importlib.util.module_from_spec(spec)
    # Registered, so the script's dataclasses resolve their module.
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(("country", "version"), [("us", "2.150.0"), ("uk", "2.180.0")])
def test_certify_build_accepts_the_options_the_workflow_passes(
    tmp_path, country, version
):
    """The certification step's command, with a planned entry's values in
    place of its environment variables, parses as certify-build's own
    arguments and reaches them unchanged."""

    script = load_script()
    certify_build = load_certify_build()
    entry = make_entry(script, country, version)
    step = step_running(workflow()["jobs"]["check"], "scripts/bundle.py certify-build")
    values = {
        "$COUNTRY": entry["country"],
        "$NATIONAL_RELEASE": entry["national_release"],
        "$NATIONAL_BUILD": entry["national_build"],
        "$LOCAL_AREA_RELEASE": entry["local_area_release"],
        "$LOCAL_AREA_BUILD": entry["local_area_build"],
        "$MODEL_VERSION": entry["model_version"],
        "$OUTPUT_DIR": str(tmp_path / "certification"),
        "$RESULTS_DIR/$COUNTRY": str(tmp_path / "results" / country),
        "$FOOTER": "Opened by the check-model-compatibility workflow.",
    }
    words = shlex.split(step["run"].replace("\\\n", " "))
    arguments = words[words.index("certify-build") + 1 :]
    unknown = [
        word for word in arguments if word.startswith("$") and word not in values
    ]
    assert not unknown, unknown

    args = certify_build.parse([values.get(word, word) for word in arguments])

    assert args.country == entry["country"]
    assert args.national_release == entry["national_release"]
    assert args.national_build == entry["national_build"]
    assert args.local_area_release == entry["local_area_release"]
    assert args.local_area_build == entry["local_area_build"]
    assert args.model_version == entry["model_version"]
    assert args.in_place is True
    assert args.output_dir == (tmp_path / "certification").resolve()
    assert args.check_results == (tmp_path / "results" / country).resolve()
    assert args.pr_body_footer == values["$FOOTER"]


@pytest.mark.parametrize(("country", "version"), [("us", "2.150.0"), ("uk", "2.180.0")])
def test_certify_build_names_its_branches_as_the_workflow_does(country, version):
    """A pull request certify-build opens by hand stops the workflow from
    opening a second one for the same check, and the other way round."""

    script = load_script()
    certify_build = load_certify_build()
    entry = make_entry(script, country, version)

    assert (
        certify_build.branch_name(
            entry["country"],
            entry["national_build"],
            entry["local_area_build"],
            f"{entry['model_package']} {entry['model_version']}",
        )
        == entry["branch"]
    )


def test_no_shell_script_interpolates_a_planned_or_typed_value():
    """Inputs and matrix values reach shell scripts only through env.

    A value written into ``run`` by ``${{ }}`` becomes part of the script, so
    a crafted version or build name could run commands.
    """

    for job_name, job in workflow()["jobs"].items():
        for step in steps_of(job):
            script = step.get("run", "")
            for source in ("inputs.", "matrix.", "needs.", "github.event."):
                assert "${{ " + source not in script, (job_name, step.get("name"))


def test_a_pass_opens_a_draft_pull_request_as_the_github_app():
    check = workflow()["jobs"]["check"]
    app_token = step_named(check, "Generate GitHub App token")
    checkout = next(
        step
        for step in steps_of(check)
        if step.get("uses", "").startswith("actions/checkout@")
    )
    pull_request = step_running(check, "gh pr create")

    assert app_token["uses"].startswith("actions/create-github-app-token@")
    assert app_token["with"]["app-id"] == "${{ secrets.APP_ID }}"
    assert app_token["with"]["private-key"] == "${{ secrets.APP_PRIVATE_KEY }}"
    assert checkout["with"]["ref"] == PLANNED_REF
    assert pull_request["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    assert pull_request["env"]["BRANCH"] == "${{ matrix.branch }}"
    assert (
        pull_request["env"]["OPENS_PULL_REQUEST"] == "${{ matrix.opens_pull_request }}"
    )
    assert pull_request["id"] == "pull-request"
    assert "--draft" in pull_request["run"]
    assert '--head "$BRANCH"' in pull_request["run"]
    assert "--base main" in pull_request["run"]
    # Each run's branch is new: nothing is force-pushed over an earlier run.
    assert "--force" not in pull_request["run"]
    assert 'git push origin "HEAD:refs/heads/$BRANCH"' in pull_request["run"]
    # Only the files certify-build says it changed are committed, and its
    # pull request body is the pull request's.
    assert pull_request["env"].get("OUTPUT_DIR") == "${{ runner.temp }}/certification"
    assert "git add -A" not in pull_request["run"]
    assert "--pathspec-from-file" in pull_request["run"]
    assert ".changed-paths.txt" in pull_request["run"]
    assert ".pr-body.md" in pull_request["run"]
    assert '--body-file "$body"' in pull_request["run"]
    # The same title certify-build gives the pull requests it opens itself.
    assert (
        '--title "Certify Microcosm $label build $NATIONAL_BUILD for '
        '$MODEL_PACKAGE $MODEL_VERSION"'
    ) in pull_request["run"]


def test_a_github_hosted_runner_frees_disk_space_before_installing():
    """A build's file can be over 13 GB and certify-build wants 5 GB more
    free; a GitHub-hosted runner starts with about 14 GB. The other jobs
    download no build."""

    check = workflow()["jobs"]["check-build"]
    steps = steps_of(check)
    free = step_named(check, "Free disk space on a GitHub-hosted runner")
    install = step_running(check, "uv sync")

    # A self-hosted runner's directories are not this job's to delete.
    assert free["if"] == "runner.environment == 'github-hosted'"
    for directory in ("/usr/share/dotnet", "/usr/local/lib/android", "/opt/ghc"):
        assert directory in free["run"], directory
    assert steps.index(free) < steps.index(install)


def test_the_app_token_is_made_after_certification_for_the_push_only():
    """App tokens last an hour, so the token is made when the certification
    has passed. Until then the checkout keeps no token."""

    check = workflow()["jobs"]["check"]
    steps = steps_of(check)
    checkout = next(
        step for step in steps if step.get("uses", "").startswith("actions/checkout@")
    )
    certify = step_running(check, "scripts/bundle.py certify-build")
    app_token = step_named(check, "Generate GitHub App token")
    pull_request = step_running(check, "gh pr create")
    script = pull_request["run"]

    # Checked out first, so the issue step always has the script.
    assert steps.index(checkout) == 0
    assert checkout["with"].get("persist-credentials") is False
    assert "token" not in checkout["with"]
    assert steps.index(certify) < steps.index(app_token) < steps.index(pull_request)
    assert "gh auth setup-git" in script
    assert script.index("gh auth setup-git") < script.index("git push")


# How GitHub runs a step that names no shell, on Linux.
GITHUB_BASH = ["bash", "-e"]
FAKE_COMMAND = """#!/bin/sh
{{
  printf '%s' '{name}'
  for argument in "$@"; do printf ' [%s]' "$argument"; done
  printf '\\n'
}} >> "$CALL_LOG"
if [ '{name}' = gh ] && [ "$1" = pr ] && [ "$2" = create ]; then
  echo https://github.com/PolicyEngine/policyengine.py/pull/901
fi
if [ '{name}' = gh ] && [ "$1" = api ]; then
  echo "${{PULL_REQUESTS_FROM_THE_BRANCH:-0}}"
fi
if [ '{name}' = git ] && [ "$1" = ls-remote ] && [ -n "$BRANCH_IS_GONE" ]; then
  exit 2
fi
"""
US_BRANCH = "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0"


def run_pull_request_step(
    tmp_path,
    *,
    bodies=1,
    changed_lists=1,
    branch=US_BRANCH,
    opens_pull_request=True,
    branch_is_gone=False,
):
    """Run the pull request step's script as GitHub runs it, with stand-in
    ``git`` and ``gh`` commands that log their arguments."""

    step = step_running(workflow()["jobs"]["check"], "gh pr create")
    output_dir = tmp_path / "certification"
    output_dir.mkdir()
    for index in range(bodies):
        (output_dir / f"py{index}.pr-body.md").write_text("Body\n")
    for index in range(changed_lists):
        (output_dir / f"py{index}.changed-paths.txt").write_text("changelog.d/x.md\n")
    commands = tmp_path / "bin"
    commands.mkdir()
    for name in ("git", "gh"):
        command = commands / name
        command.write_text(FAKE_COMMAND.format(name=name))
        command.chmod(0o755)
    call_log = tmp_path / "calls.log"
    github_output = tmp_path / "github_output"
    github_output.write_text("")
    step_script = tmp_path / "step.sh"
    step_script.write_text(step["run"])
    environment = {
        "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
        "CALL_LOG": str(call_log),
        "GITHUB_OUTPUT": str(github_output),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "step_summary.md"),
        "GH_TOKEN": "app-token-for-test",
        "BRANCH": branch,
        # GitHub writes a boolean into env as true or false.
        "OPENS_PULL_REQUEST": json.dumps(opens_pull_request),
        "BRANCH_IS_GONE": "1" if branch_is_gone else "",
        "COUNTRY": "us",
        "MODEL_PACKAGE": "policyengine-us",
        "MODEL_VERSION": "2.150.0",
        "NATIONAL_BUILD": "populace-us-2024-spm-20260915",
        "OUTPUT_DIR": str(output_dir),
    }
    assert set(step["env"]) <= set(environment), set(step["env"]) - set(environment)

    result = subprocess.run(
        [*GITHUB_BASH, str(step_script)],
        env=environment,
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    calls = call_log.read_text().splitlines() if call_log.exists() else []
    return result, calls, github_output.read_text()


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_the_pull_request_step_commits_the_listed_files_and_pushes_as_the_app(
    tmp_path,
):
    result, calls, outputs = run_pull_request_step(tmp_path)

    assert result.returncode == 0, result.stderr
    title = (
        "Certify Microcosm US build populace-us-2024-spm-20260915 "
        "for policyengine-us 2.150.0"
    )
    changed = tmp_path / "certification" / "py0.changed-paths.txt"
    body = tmp_path / "certification" / "py0.pr-body.md"
    assert calls == [
        f"git [switch] [-c] [{US_BRANCH}]",
        f"git [add] [--pathspec-from-file={changed}]",
        "git [-c] [user.name=github-actions[bot]] "
        "[-c] [user.email=41898282+github-actions[bot]@users.noreply.github.com] "
        f"[commit] [-q] [-m] [{title}]",
        "gh [auth] [setup-git]",
        f"git [push] [origin] [HEAD:refs/heads/{US_BRANCH}]",
        f"gh [pr] [create] [--draft] [--base] [main] [--head] [{US_BRANCH}] "
        f"[--title] [{title}] [--body-file] [{body}]",
    ]
    assert outputs == "url=https://github.com/PolicyEngine/policyengine.py/pull/901\n"


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(("bodies", "changed_lists"), [(0, 1), (2, 1), (1, 0), (1, 2)])
def test_the_pull_request_step_needs_one_body_and_one_list_of_changed_files(
    tmp_path, bodies, changed_lists
):
    result, calls, outputs = run_pull_request_step(
        tmp_path, bodies=bodies, changed_lists=changed_lists
    )

    assert result.returncode == 1
    assert calls == []
    assert outputs == ""


def test_every_run_reports_its_result():
    check = workflow()["jobs"]["check"]
    report = step_running(check, "scripts/compatibility_workflow.py report")

    assert report["if"] == REPORT_CONDITION
    assert report["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert report["env"]["ENTRY"] == "${{ toJSON(matrix) }}"
    assert "steps.certify.outcome" in report["env"]["CERTIFY_OUTCOME"]
    assert "steps.pull-request.outcome" in report["env"]["PULL_REQUEST_OUTCOME"]
    # A cancelled job counts as cancelled, whichever step it stopped.
    assert report["env"].get("JOB_STATUS") == "${{ job.status }}"
    assert '--job-status "$JOB_STATUS"' in report["run"]
    assert (
        report["env"].get("FAILED_BUILD_CHECKS")
        == "${{ steps.build-checks.outputs.failed }}"
    )
    assert '--failed-build-checks "$FAILED_BUILD_CHECKS"' in report["run"]
    # The runner's own Python, in case the setup-python step failed.
    assert "python3 scripts/compatibility_workflow.py" in report["run"]


def test_no_run_writes_or_uploads_a_result_file():
    """Nothing reads such a file: the issue step reads the steps' outcomes."""

    result_file_steps = [
        (job_name, step.get("name"))
        for job_name, job in workflow()["jobs"].items()
        for step in steps_of(job)
        if step.get("uses", "").startswith("actions/upload-artifact")
        or "scripts/compatibility_workflow.py record" in step.get("run", "")
    ]

    assert result_file_steps == []


def test_the_script_has_no_record_command(tmp_path, capsys):
    script = load_script()
    out = tmp_path / "compatibility-us.json"

    with pytest.raises(SystemExit) as stopped:
        script.main(
            [
                "record",
                "--entry",
                json.dumps(make_entry(script)),
                "--outcome",
                "passed",
                "--run-url",
                RUN_URL,
                "--out",
                str(out),
            ]
        )

    assert stopped.value.code == 2
    assert "invalid choice: 'record'" in capsys.readouterr().err
    assert not out.exists()


# ── The core check: the newest policyengine-core against both countries ────

CORE_BRANCH = re.compile(r"certify/core/policyengine-core-3\.47\.0/[0-9a-f]{12}")
PINNED_COUNTRIES = {
    "us": {
        "model_package": "policyengine-us",
        "model_version": "2.2.2",
        "national_release": "microcosm-us-2024-national",
        "national_build": "populace-us-2024-spm-20260915",
        "local_area_release": "microcosm-us-2024-local",
        "local_area_build": "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z",
    },
    "uk": {
        "model_package": "policyengine-uk",
        "model_version": "2.179.2",
        "national_release": "microcosm-uk-2024-25-national",
        "national_build": "uk-frs-calibration-attempt-20261122T100732Z-b891aa69",
        "local_area_release": "microcosm-uk-2024-25-dense",
        "local_area_build": "uk-local-candidate-f100-s42-20261123T075147Z-7081d968",
    },
}


def no_branches(branch):
    return False


def plan_core(
    script,
    bundle=None,
    *,
    core_version=None,
    newest="3.47.0",
    target_branch=None,
    **lookups,
):
    return script.plan_core(
        bundle or make_bundle(),
        core_version=core_version,
        newest_version=newest_versions(**{"policyengine-core": newest}),
        pull_request_exists=lookups.get("pull_request_exists", no_pull_requests),
        branch_exists=lookups.get("branch_exists", no_branches),
        target_branch=target_branch,
    )


def test_core_plan_checks_the_newest_core_against_both_countries_pinned_builds():
    script = load_script()

    entry = plan_core(script)

    assert entry["kind"] == "core"
    assert entry["action"] == "check"
    assert entry["reason"] is None
    assert entry["core_package"] == "policyengine-core"
    assert entry["core_version"] == "3.47.0"
    assert entry["pinned_core_version"] == "3.34.10"
    # Each country keeps its pinned model version and builds.
    assert entry["countries"] == PINNED_COUNTRIES
    assert CORE_BRANCH.fullmatch(entry["branch"]), entry["branch"]
    assert entry["branch"] == script.core_certification_branch(
        "3.47.0", PINNED_COUNTRIES
    )
    assert entry["opens_pull_request"] is True


def test_core_plan_skips_a_core_version_already_pinned():
    script = load_script()

    entry = plan_core(script, make_bundle(core_version="3.47.0"))

    assert entry["action"] == "skip"
    assert entry["reason"] == "already_pinned"


def test_core_plan_skips_a_core_version_that_already_has_a_pull_request():
    script = load_script()
    asked = []

    def pull_request_exists(branch):
        asked.append(branch)
        return True

    entry = plan_core(script, pull_request_exists=pull_request_exists)

    assert asked == [entry["branch"]]
    assert entry["action"] == "skip"
    assert entry["reason"] == "pull_request_exists"


def test_core_plan_skips_a_core_version_whose_branch_was_pushed_without_a_pull_request():
    script = load_script()
    asked = []

    entry = plan_core(script, branch_exists=lambda branch: asked.append(branch) or True)

    assert asked == [entry["branch"]]
    assert entry["action"] == "skip"
    assert entry["reason"] == "branch_exists"


@pytest.mark.parametrize(
    "changed",
    [
        {"us_version": "2.2.3"},
        {"uk_version": "2.180.0"},
    ],
    ids=["us model version", "uk model version"],
)
def test_core_plan_checks_a_core_version_again_after_a_pinned_build_or_model_version_changes(
    changed,
):
    script = load_script()
    first = plan_core(script)

    def pull_request_exists(branch):
        return branch == first["branch"]

    later = plan_core(
        script, make_bundle(**changed), pull_request_exists=pull_request_exists
    )

    assert later["branch"] != first["branch"]
    assert later["action"] == "check"


@pytest.mark.parametrize(
    ("country", "field"),
    [
        ("us", "national_build"),
        ("us", "local_area_build"),
        ("uk", "national_build"),
        ("uk", "local_area_build"),
    ],
)
def test_the_core_branch_names_every_pinned_build(country, field):
    script = load_script()
    pinned = json.loads(json.dumps(PINNED_COUNTRIES))
    before = script.core_certification_branch("3.47.0", pinned)
    pinned[country][field] = pinned[country][field] + "-rebuilt"

    assert script.core_certification_branch("3.47.0", pinned) != before


def test_core_plan_checks_a_named_core_version_without_asking_pypi():
    script = load_script()

    def newest_version(package):
        raise AssertionError(f"asked PyPI for {package}")

    entry = script.plan_core(
        make_bundle(),
        core_version="3.45.0",
        newest_version=newest_version,
        pull_request_exists=no_pull_requests,
        branch_exists=no_branches,
    )

    assert entry["action"] == "check"
    assert entry["core_version"] == "3.45.0"
    assert entry["branch"].startswith("certify/core/policyengine-core-3.45.0/")


@pytest.mark.parametrize("version", ["3.47.0 ", "3.47.0;rm", "../3.47.0", "latest"])
def test_core_plan_refuses_a_core_version_that_is_not_a_plain_release_number(version):
    script = load_script()

    with pytest.raises(ValueError, match="version"):
        script.plan_core(
            make_bundle(),
            core_version=version,
            newest_version=newest_versions(),
            pull_request_exists=no_pull_requests,
            branch_exists=no_branches,
        )


def test_core_plan_reports_a_lookup_that_failed():
    script = load_script()

    def newest_version(package):
        raise OSError("HTTP Error 503: Service Unavailable")

    entry = script.plan_core(
        make_bundle(),
        core_version=None,
        newest_version=newest_version,
        pull_request_exists=no_pull_requests,
        branch_exists=no_branches,
    )

    assert entry["kind"] == "core"
    assert entry["action"] == "error"
    assert "HTTP Error 503" in entry["reason"]


def test_core_plan_reads_the_committed_bundle():
    script = load_script()
    bundle = json.loads(BUNDLE_PATH.read_text())

    entry = plan_core(script, bundle, newest="999.0.0")

    assert entry["action"] == "check"
    assert (
        entry["pinned_core_version"]
        == (bundle["packages"]["policyengine-core"]["version"])
    )
    for country in ("us", "uk"):
        pinned = entry["countries"][country]
        assert pinned["national_build"] == bundle["data_releases"][country]["build_id"]
        assert (
            pinned["model_version"]
            == (bundle["packages"][pinned["model_package"]]["version"])
        )


NAMED_COUNTRY_VERSIONS = {"us": "2.150.0", "uk": "3.0.1"}


def plan_core_with_country_versions(script, model_versions, *, bundle=None, **options):
    return script.plan_core(
        bundle or make_bundle(),
        core_version=options.get("core_version", "3.47.0"),
        model_versions=model_versions,
        newest_version=newest_versions(),
        pull_request_exists=options.get("pull_request_exists", no_pull_requests),
        branch_exists=no_branches,
    )


def test_core_plan_moves_both_countries_to_the_versions_named_by_hand():
    script = load_script()

    entry = plan_core_with_country_versions(script, NAMED_COUNTRY_VERSIONS)

    assert entry["action"] == "check"
    assert entry["core_version"] == "3.47.0"
    assert entry["countries"] == {
        "us": {
            **PINNED_COUNTRIES["us"],
            "model_version": "2.150.0",
            "pinned_model_version": "2.2.2",
        },
        "uk": {
            **PINNED_COUNTRIES["uk"],
            "model_version": "3.0.1",
            "pinned_model_version": "2.179.2",
        },
    }
    # Its own branch: the same core version on the pinned country versions
    # is another check.
    assert CORE_BRANCH.fullmatch(entry["branch"]), entry["branch"]
    assert entry["branch"] != plan_core(script)["branch"]


@pytest.mark.parametrize(("named", "other"), [("us", "uk"), ("uk", "us")])
def test_core_plan_keeps_the_pinned_version_of_a_country_not_named(named, other):
    script = load_script()
    version = NAMED_COUNTRY_VERSIONS[named]

    entry = plan_core_with_country_versions(script, {named: version})

    assert entry["countries"][named]["model_version"] == version
    assert entry["countries"][other] == PINNED_COUNTRIES[other]


def test_core_plan_naming_the_pinned_country_versions_is_the_plan_without_them():
    script = load_script()

    entry = plan_core_with_country_versions(script, {"us": "2.2.2", "uk": "2.179.2"})

    assert entry == plan_core(script)


@pytest.mark.parametrize(
    ("model_versions", "action", "reason"),
    [
        ({"us": "2.150.0"}, "check", None),
        ({"uk": "3.0.1"}, "check", None),
        ({"us": "2.2.2", "uk": "2.179.2"}, "skip", "already_pinned"),
    ],
    ids=["us moves", "uk moves", "nothing moves"],
)
def test_core_plan_skips_a_pinned_core_only_when_no_country_version_moves(
    model_versions, action, reason
):
    script = load_script()

    entry = plan_core_with_country_versions(
        script, model_versions, bundle=make_bundle(core_version="3.47.0")
    )

    assert (entry["action"], entry["reason"]) == (action, reason)


def test_core_plan_skips_named_country_versions_that_already_have_a_pull_request():
    script = load_script()
    asked = []

    def pull_request_exists(branch):
        asked.append(branch)
        return True

    entry = plan_core_with_country_versions(
        script, NAMED_COUNTRY_VERSIONS, pull_request_exists=pull_request_exists
    )

    assert asked == [entry["branch"]]
    assert (entry["action"], entry["reason"]) == ("skip", "pull_request_exists")


@pytest.mark.parametrize("country", ["us", "uk"])
@pytest.mark.parametrize("version", ["2.150.0 ", "2.150.0;rm", "../2.150.0", "latest"])
def test_core_plan_refuses_a_country_version_that_is_not_a_plain_release_number(
    country, version
):
    script = load_script()

    with pytest.raises(ValueError, match="is not a plain release number"):
        plan_core_with_country_versions(script, {country: version})


def run_plan_command(
    script,
    tmp_path,
    monkeypatch,
    arguments,
    *,
    newest,
    bundle=None,
    patch_lookups=None,
):
    bundle_path = tmp_path / "manifest.json"
    bundle_path.write_text(json.dumps(bundle or make_bundle()))
    github_output = tmp_path / "github_output"
    monkeypatch.setattr(script, "BUNDLE_PATH", bundle_path)
    monkeypatch.setattr(script, "newest_pypi_version", newest)
    monkeypatch.setattr(script, "pull_request_exists", lambda repository, branch: False)
    monkeypatch.setattr(script, "remote_branch_exists", lambda branch: False)
    if patch_lookups is not None:
        patch_lookups(script, monkeypatch)

    exit_code = script.main(
        [
            "plan",
            *arguments,
            "--repository",
            "PolicyEngine/policyengine.py",
            "--github-output",
            str(github_output),
        ]
    )
    outputs = (
        dict(line.split("=", 1) for line in github_output.read_text().splitlines())
        if github_output.exists()
        else {}
    )
    return exit_code, outputs


def test_plan_command_writes_the_core_entry_beside_the_model_matrix(
    tmp_path, monkeypatch, capsys
):
    script = load_script()

    exit_code, outputs = run_plan_command(
        script,
        tmp_path,
        monkeypatch,
        ["--country", "both"],
        newest=newest_versions(
            **{
                "policyengine-us": "2.150.0",
                "policyengine-uk": "2.180.0",
                "policyengine-core": "3.47.0",
            }
        ),
    )

    assert exit_code == 0
    assert [entry["country"] for entry in json.loads(outputs["matrix"])] == [
        "us",
        "uk",
    ]
    assert outputs["any"] == "true"
    core = json.loads(outputs["core_entry"])
    assert core["kind"] == "core"
    assert core["core_version"] == "3.47.0"
    assert core["action"] == "check"
    assert outputs["core_any"] == "true"
    assert outputs["unplanned"] == ""
    assert "policyengine-core 3.47.0" in capsys.readouterr().out


def test_plan_command_still_plans_the_model_checks_when_the_core_lookup_fails(
    tmp_path, monkeypatch
):
    script = load_script()

    def newest(package):
        if package == "policyengine-core":
            raise OSError("HTTP Error 503: Service Unavailable")
        return "2.150.0"

    exit_code, outputs = run_plan_command(
        script, tmp_path, monkeypatch, ["--country", "us"], newest=newest
    )

    assert exit_code == 0
    assert [entry["country"] for entry in json.loads(outputs["matrix"])] == ["us"]
    assert outputs["any"] == "true"
    assert outputs["core_any"] == "false"
    assert outputs["unplanned"] == "core"


def test_plan_command_still_plans_the_core_check_when_a_model_lookup_fails(
    tmp_path, monkeypatch
):
    script = load_script()

    def newest(package):
        if package == "policyengine-uk":
            raise OSError("HTTP Error 503: Service Unavailable")
        return {"policyengine-us": "2.150.0", "policyengine-core": "3.47.0"}[package]

    exit_code, outputs = run_plan_command(
        script, tmp_path, monkeypatch, ["--country", "both"], newest=newest
    )

    assert exit_code == 0
    assert outputs["core_any"] == "true"
    assert outputs["unplanned"] == "uk"


def test_a_hand_run_with_a_core_version_checks_only_that_core_version(
    tmp_path, monkeypatch
):
    script = load_script()
    asked = []

    def newest(package):
        asked.append(package)
        return "999.0.0"

    exit_code, outputs = run_plan_command(
        script,
        tmp_path,
        monkeypatch,
        ["--check", "core", "--core-version", "3.45.0"],
        newest=newest,
    )

    assert exit_code == 0
    assert asked == []
    assert json.loads(outputs["matrix"]) == []
    assert outputs["any"] == "false"
    assert json.loads(outputs["core_entry"])["core_version"] == "3.45.0"
    assert outputs["core_any"] == "true"


def test_a_hand_run_with_a_model_version_skips_the_core_check(tmp_path, monkeypatch):
    script = load_script()
    asked = []

    def newest(package):
        asked.append(package)
        return "999.0.0"

    exit_code, outputs = run_plan_command(
        script,
        tmp_path,
        monkeypatch,
        ["--check", "models", "--country", "us", "--model-version", "2.150.0"],
        newest=newest,
    )

    assert exit_code == 0
    assert asked == []
    assert [entry["model_version"] for entry in json.loads(outputs["matrix"])] == [
        "2.150.0"
    ]
    assert outputs["core_any"] == "false"
    assert json.loads(outputs["core_entry"]) is None


@pytest.mark.parametrize(
    "arguments",
    [
        ["--country", "us", "--model-version", "2.150.0"],
        ["--check", "core", "--country", "us", "--model-version", "2.150.0"],
        ["--core-version", "3.45.0"],
        ["--check", "models", "--core-version", "3.45.0"],
    ],
    ids=[
        "model version, all",
        "model version, core",
        "core version, all",
        "core version, models",
    ],
)
def test_a_named_version_needs_its_own_kind_of_check(tmp_path, monkeypatch, arguments):
    script = load_script()

    exit_code, outputs = run_plan_command(
        script, tmp_path, monkeypatch, arguments, newest=newest_versions()
    )

    assert exit_code == 2
    assert outputs == {}


def test_a_hand_run_moves_core_and_both_country_versions_together(
    tmp_path, monkeypatch, capsys
):
    script = load_script()
    asked = []

    def newest(package):
        asked.append(package)
        return "999.0.0"

    exit_code, outputs = run_plan_command(
        script,
        tmp_path,
        monkeypatch,
        [
            "--check",
            "core",
            "--core-version",
            "3.47.0",
            "--us-model-version",
            "2.150.0",
            "--uk-model-version",
            "3.0.1",
        ],
        newest=newest,
    )

    assert exit_code == 0
    assert asked == []
    assert outputs["any"] == "false"
    assert outputs["core_any"] == "true"
    assert json.loads(outputs["core_entry"]) == plan_core_with_country_versions(
        script, NAMED_COUNTRY_VERSIONS
    )
    # The run's summary names the versions that move, with the pinned ones.
    summary = capsys.readouterr().out
    assert "policyengine-us 2.150.0 (the bundle pins 2.2.2)" in summary
    assert "policyengine-uk 3.0.1 (the bundle pins 2.179.2)" in summary


def test_a_core_run_with_empty_country_versions_is_the_run_without_them(
    tmp_path, monkeypatch, capsys
):
    """The workflow passes both options in every run, empty when not given."""

    script = load_script()
    core_run = ["--check", "core", "--core-version", "3.47.0"]

    without = run_plan_command(
        script, tmp_path, monkeypatch, core_run, newest=newest_versions()
    )
    summary_without = capsys.readouterr().out
    (tmp_path / "github_output").unlink()
    with_empty = run_plan_command(
        script,
        tmp_path,
        monkeypatch,
        [*core_run, "--us-model-version", "", "--uk-model-version", ""],
        newest=newest_versions(),
    )

    assert with_empty == without
    assert with_empty[0] == 0
    assert capsys.readouterr().out == summary_without


@pytest.mark.parametrize("option", ["--us-model-version", "--uk-model-version"])
@pytest.mark.parametrize(
    "check", [[], ["--check", "models"]], ids=["check all", "check models"]
)
def test_a_country_version_for_a_core_run_needs_the_core_check(
    tmp_path, monkeypatch, capsys, option, check
):
    script = load_script()

    exit_code, outputs = run_plan_command(
        script,
        tmp_path,
        monkeypatch,
        [*check, option, "2.150.0"],
        newest=newest_versions(),
    )

    assert exit_code == 2
    assert outputs == {}
    assert "needs --check core" in capsys.readouterr().err


def make_core_entry(script, version="3.47.0", **options):
    return plan_core(script, core_version=version, **options)


@pytest.mark.parametrize(
    ("outcomes", "expected"),
    [
        ({}, ("passed", None, None)),
        ({"us_certify": "failure"}, ("failed", "certification", "us")),
        ({"us_commit": "failure"}, ("failed", "commit", "us")),
        ({"uk_certify": "failure"}, ("failed", "certification", "uk")),
        ({"uk_commit": "failure"}, ("failed", "commit", "uk")),
        ({"pull_request": "failure"}, ("failed", "pull_request", None)),
        # The App token step failed, so the pull request step was skipped.
        ({"pull_request": "skipped"}, ("failed", "pull_request", None)),
        # Setup failed, so every later step was skipped.
        (
            {
                "us_certify": "skipped",
                "us_commit": "skipped",
                "uk_certify": "skipped",
                "uk_commit": "skipped",
                "pull_request": "skipped",
            },
            ("failed", "setup", None),
        ),
        ({"uk_certify": "cancelled"}, ("cancelled", None, None)),
        (
            {"job_status": "cancelled", "pull_request": "skipped"},
            ("cancelled", None, None),
        ),
        # A cancelled run says nothing about the version, even when a build's
        # check left no result.
        (
            {
                "us_certify": "skipped",
                "job_status": "cancelled",
                "failed_build_checks": "US local-area build",
            },
            ("cancelled", None, None),
        ),
    ],
)
def test_core_outcome_of_a_run_names_the_country_and_step_that_failed(
    outcomes, expected
):
    script = load_script()
    steps = {
        "us_certify": "success",
        "us_commit": "success",
        "uk_certify": "success",
        "uk_commit": "success",
        "pull_request": "success",
        "job_status": "success",
        **outcomes,
    }
    # A step after a failed one is skipped, as GitHub skips it.
    order = ["us_certify", "us_commit", "uk_certify", "uk_commit", "pull_request"]
    for index, name in enumerate(order):
        if steps[name] == "failure":
            for later in order[index + 1 :]:
                steps[later] = "skipped"

    assert script.core_outcome_of(**steps) == expected


CORE_ISSUE = "policyengine-core compatibility check failed"


def test_a_core_failure_opens_one_issue_naming_the_country_that_failed():
    script = load_script()
    issues = FakeIssues(
        open_issues=[{"number": 5, "title": "Model compatibility check failed: UK"}]
    )

    script.report_core(
        make_core_entry(script),
        outcome="failed",
        failed_step="certification",
        failed_country="uk",
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
    )

    (create,) = [call for call in issues.calls if call[0] == "create"]
    _, repository, title, body = create
    assert repository == REPOSITORY
    assert title == CORE_ISSUE
    assert "policyengine-core 3.47.0" in body
    assert "3.34.10" in body
    assert "Failed step: certification (UK)" in body
    assert "policyengine-us 2.2.2" in body
    assert "policyengine-uk 2.179.2" in body
    assert PINNED_COUNTRIES["uk"]["national_build"] in body
    assert RUN_URL in body
    # The country issues are the model check's, and stay as they are.
    assert not [call for call in issues.calls if call[0] in ("comment", "close")]


def test_a_repeated_core_failure_comments_on_the_open_issue():
    script = load_script()
    issues = FakeIssues(open_issues=[{"number": 9, "title": CORE_ISSUE}])

    script.report_core(
        make_core_entry(script),
        outcome="failed",
        failed_step="certification",
        failed_country="us",
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
    )

    (comment,) = [call for call in issues.calls if call[0] != "list"]
    assert comment[:3] == ("comment", REPOSITORY, 9)
    assert "Failed step: certification (US)" in comment[3]


def test_a_core_pass_closes_the_open_core_issue():
    script = load_script()
    issues = FakeIssues(
        open_issues=[
            {"number": 9, "title": CORE_ISSUE},
            {"number": 5, "title": "Model compatibility check failed: UK"},
        ]
    )
    pull_request = "https://github.com/PolicyEngine/policyengine.py/pull/950"

    script.report_core(
        make_core_entry(script),
        outcome="passed",
        failed_step=None,
        failed_country=None,
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
        pull_request=pull_request,
    )

    (close,) = [call for call in issues.calls if call[0] != "list"]
    assert close[:3] == ("close", REPOSITORY, 9)
    assert pull_request in close[3]


def test_a_cancelled_core_run_leaves_the_issue_alone():
    script = load_script()
    issues = FakeIssues(open_issues=[{"number": 9, "title": CORE_ISSUE}])

    script.report_core(
        make_core_entry(script),
        outcome="cancelled",
        failed_step=None,
        failed_country=None,
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
    )

    assert issues.calls == []


def core_job():
    return workflow()["jobs"]["check-core"]


def step_with_id(job, step_id):
    matches = [step for step in steps_of(job) if step.get("id") == step_id]
    assert len(matches) == 1, (step_id, [step.get("id") for step in steps_of(job)])
    return matches[0]


CORE_ENTRY_EXPRESSION = re.compile(
    r"\$\{\{ fromJSON\(needs\.plan\.outputs\.core_entry\)\.([a-z_.]+) \}\}"
)


def planned_value(expression, entry):
    """The value a ``${{ fromJSON(needs.plan.outputs.core_entry).<path> }}``
    expression gives for a planned core entry."""

    match = CORE_ENTRY_EXPRESSION.fullmatch(expression)
    assert match, expression
    value = entry
    for key in match.group(1).split("."):
        value = value[key]
    return value


def test_the_core_job_runs_beside_the_model_checks_when_the_plan_chose_a_core_version():
    job = core_job()

    assert job["needs"] == ["plan", "check-build"]
    assert job["if"] == "${{ !cancelled() && needs.plan.outputs.core_any == 'true' }}"
    assert "strategy" not in job
    assert job["permissions"] == {
        "contents": "read",
        "issues": "write",
        "pull-requests": "read",
    }
    assert job["runs-on"] == workflow()["jobs"]["check"]["runs-on"]
    # GitHub-hosted runners stop a job after six hours.
    assert job["timeout-minutes"] < 360


@pytest.mark.parametrize(
    ("country", "step_id"), [("us", "certify-us"), ("uk", "certify-uk")]
)
def test_the_core_job_certifies_both_countries_in_one_checkout_before_any_token(
    tmp_path, country, step_id
):
    script = load_script()
    certify_build = load_certify_build()
    entry = make_core_entry(script)
    job = core_job()
    steps = steps_of(job)
    checkout = steps[0]
    certify_us, commit_us, certify_uk, commit_uk = (
        step_with_id(job, name)
        for name in ("certify-us", "commit-us", "certify-uk", "commit-uk")
    )
    app_token = step_named(job, "Generate GitHub App token")

    # The checkout keeps no token while the checks run.
    assert checkout["uses"].startswith("actions/checkout@")
    assert checkout["with"]["ref"] == PLANNED_REF
    assert checkout["with"].get("persist-credentials") is False
    assert "token" not in checkout["with"]
    # The US check, its commit, then the UK check on top of it, and only then
    # the App token.
    assert (
        steps.index(certify_us)
        < steps.index(commit_us)
        < steps.index(certify_uk)
        < steps.index(commit_uk)
        < steps.index(app_token)
    )

    step = step_with_id(job, step_id)
    assert step["env"]["HUGGING_FACE_TOKEN"] == "${{ secrets.HUGGING_FACE_TOKEN }}"
    assert "GH_TOKEN" not in step["env"]
    output_dir = tmp_path / f"certification-{country}"
    assert (
        step["env"]["OUTPUT_DIR"] == f"${{{{ runner.temp }}}}/certification-{country}"
    )
    assert "actions/runs/${{ github.run_id }}" in step["env"]["FOOTER"]
    values = {
        "$OUTPUT_DIR": str(output_dir),
        "$FOOTER": "Opened by the workflow.",
        f"$RESULTS_DIR/{country}": str(tmp_path / "results" / country),
    }
    for name, expression in step["env"].items():
        if name not in ("HUGGING_FACE_TOKEN", "OUTPUT_DIR", "FOOTER", "RESULTS_DIR"):
            values[f"${name}"] = str(planned_value(expression, entry))
    words = shlex.split(step["run"].replace("\\\n", " "))
    assert words[: words.index("certify-build")] == [
        "uv",
        "run",
        "--no-sync",
        "python",
        "scripts/bundle.py",
    ]
    arguments = words[words.index("certify-build") + 1 :]
    unknown = [
        word for word in arguments if word.startswith("$") and word not in values
    ]
    assert not unknown, unknown

    args = certify_build.parse([values.get(word, word) for word in arguments])

    pinned = entry["countries"][country]
    assert args.country == country
    assert args.core_version == "3.47.0"
    assert args.model_version == pinned["model_version"]
    assert args.national_release == pinned["national_release"]
    assert args.national_build == pinned["national_build"]
    assert args.local_area_release == pinned["local_area_release"]
    assert args.local_area_build == pinned["local_area_build"]
    assert args.in_place is True
    assert args.output_dir == output_dir.resolve()
    assert args.check_results == (tmp_path / "results" / country).resolve()
    assert args.pr_body_footer == "Opened by the workflow."
    assert isinstance(step.get("timeout-minutes"), int)


def test_a_core_check_that_runs_too_long_fails_its_step_before_the_job_limit():
    job = core_job()
    limits = [
        step_with_id(job, step_id).get("timeout-minutes")
        for step_id in ("certify-us", "certify-uk")
    ]

    assert all(isinstance(limit, int) for limit in limits), limits
    # Both checks, the setup and the issue step fit in the job's limit.
    assert sum(limits) <= job["timeout-minutes"] - 30


def run_job_step(tmp_path, step, environment, *, cwd=None):
    """Run a step's script as GitHub runs it, with stand-in ``git`` and ``gh``
    commands that log their arguments."""

    commands = tmp_path / "bin"
    commands.mkdir(exist_ok=True)
    for name in ("git", "gh"):
        command = commands / name
        command.write_text(FAKE_COMMAND.format(name=name))
        command.chmod(0o755)
    call_log = tmp_path / "calls.log"
    github_output = tmp_path / "github_output"
    github_output.write_text("")
    step_script = tmp_path / "step.sh"
    step_script.write_text(step["run"])
    full_environment = {
        "PATH": f"{commands}{os.pathsep}{os.environ['PATH']}",
        "CALL_LOG": str(call_log),
        "GITHUB_OUTPUT": str(github_output),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "step_summary.md"),
        "RUNNER_TEMP": str(tmp_path),
        **environment,
    }
    assert set(step["env"]) <= set(full_environment), set(step["env"]) - set(
        full_environment
    )
    result = subprocess.run(
        [*GITHUB_BASH, str(step_script)],
        env=full_environment,
        cwd=cwd or tmp_path,
        capture_output=True,
        text=True,
    )
    calls = call_log.read_text().splitlines() if call_log.exists() else []
    return result, calls, github_output.read_text()


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(("country", "label"), [("us", "US"), ("uk", "UK")])
def test_each_core_commit_stays_in_the_checkout(tmp_path, country, label):
    step = step_with_id(core_job(), f"commit-{country}")
    output_dir = tmp_path / f"certification-{country}"
    output_dir.mkdir()
    changed = output_dir / "policyengine.py.changed-paths.txt"
    changed.write_text("uv.lock\n")
    (output_dir / "policyengine.py.pr-body.md").write_text("Body\n")

    result, calls, _ = run_job_step(
        tmp_path,
        step,
        {"COUNTRY": country, "CORE_VERSION": "3.47.0", "OUTPUT_DIR": str(output_dir)},
    )

    assert result.returncode == 0, result.stderr
    assert "GH_TOKEN" not in step["env"]
    assert calls == [
        f"git [add] [--pathspec-from-file={changed}]",
        "git [-c] [user.name=github-actions[bot]] "
        "[-c] [user.email=41898282+github-actions[bot]@users.noreply.github.com] "
        f"[commit] [-q] [-m] [Certify the Microcosm {label} builds for "
        "policyengine-core 3.47.0]",
    ]
    # The pull request step still needs the body.
    assert (output_dir / "policyengine.py.pr-body.md").exists()


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_core_commit_needs_one_list_of_changed_files(tmp_path):
    step = step_with_id(core_job(), "commit-us")
    output_dir = tmp_path / "certification-us"
    output_dir.mkdir()

    result, calls, _ = run_job_step(
        tmp_path,
        step,
        {"COUNTRY": "us", "CORE_VERSION": "3.47.0", "OUTPUT_DIR": str(output_dir)},
    )

    assert result.returncode == 1
    assert calls == []


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("country", ["us", "uk"])
def test_a_core_commit_step_passes_without_a_commit_when_no_file_changed(
    tmp_path, country
):
    """A core run on the pinned core that moves one country certifies the
    other again at its pins, which can leave every file as it was."""

    step = step_with_id(core_job(), f"commit-{country}")
    output_dir = tmp_path / f"certification-{country}"
    output_dir.mkdir()
    (output_dir / "policyengine.py.changed-paths.txt").write_text("")

    result, calls, _ = run_job_step(
        tmp_path,
        step,
        {"COUNTRY": country, "CORE_VERSION": "3.47.0", "OUTPUT_DIR": str(output_dir)},
    )

    assert result.returncode == 0, result.stderr
    assert calls == []


def core_pull_request_environment(
    script, tmp_path, *, bodies=(1, 1), target_branch=None
):
    entry = make_core_entry(script, target_branch=target_branch)
    for country, count in zip(("us", "uk"), bodies):
        output_dir = tmp_path / f"certification-{country}"
        output_dir.mkdir()
        for index in range(count):
            (output_dir / f"py{index}.pr-body.md").write_text(
                f"{country.upper()} certification body\n"
            )
    return entry, {
        "GH_TOKEN": "app-token-for-test",
        "ENTRY": json.dumps(entry),
        "BRANCH": entry["branch"],
        "OPENS_PULL_REQUEST": json.dumps(entry["opens_pull_request"]),
        "US_OUTPUT_DIR": str(tmp_path / "certification-us"),
        "UK_OUTPUT_DIR": str(tmp_path / "certification-uk"),
    }


def test_the_core_job_opens_one_draft_pull_request_only_after_both_countries_pass(
    tmp_path,
):
    script = load_script()
    job = core_job()
    steps = steps_of(job)
    app_token = step_named(job, "Generate GitHub App token")
    pull_request = step_with_id(job, "pull-request")
    commit_uk = step_with_id(job, "commit-uk")

    # Both run only when every step before them passed, both countries'
    # checks and commits: a condition without always(), failure() or
    # cancelled() includes success(). They are skipped when the
    # certification already has its pull request.
    for step in (app_token, pull_request):
        assert step["if"] == "steps.build-checks.outputs.certified != 'true'", step.get(
            "name"
        )
    assert steps.index(commit_uk) < steps.index(app_token) < steps.index(pull_request)
    assert app_token["uses"].startswith("actions/create-github-app-token@")
    assert app_token["with"]["app-id"] == "${{ secrets.APP_ID }}"
    assert app_token["with"]["private-key"] == "${{ secrets.APP_PRIVATE_KEY }}"
    assert pull_request["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    assert pull_request["env"]["ENTRY"] == "${{ needs.plan.outputs.core_entry }}"
    assert planned_value(pull_request["env"]["BRANCH"], {"branch": "b"}) == "b"
    opens_pull_request = pull_request["env"]["OPENS_PULL_REQUEST"]
    assert planned_value(opens_pull_request, {"opens_pull_request": True}) is True
    assert "--force" not in pull_request["run"]

    if shutil.which("bash") is None:
        return
    entry, environment = core_pull_request_environment(script, tmp_path)
    result, calls, outputs = run_job_step(
        tmp_path, pull_request, environment, cwd=REPO_ROOT
    )

    assert result.returncode == 0, result.stderr
    body = tmp_path / "core-pull-request-body.md"
    title = "Move policyengine-core to 3.47.0 for both countries' pinned builds"
    assert calls == [
        "gh [auth] [setup-git]",
        f"git [push] [origin] [HEAD:refs/heads/{entry['branch']}]",
        f"gh [pr] [create] [--draft] [--base] [main] [--head] [{entry['branch']}] "
        f"[--title] [{title}] [--body-file] [{body}]",
    ]
    assert outputs == "url=https://github.com/PolicyEngine/policyengine.py/pull/901\n"
    text = body.read_text()
    assert "policyengine-core from 3.34.10 to 3.47.0" in text
    for pinned in PINNED_COUNTRIES.values():
        assert f"{pinned['model_package']} {pinned['model_version']}" in text
        assert pinned["national_build"] in text
        assert pinned["local_area_build"] in text
    assert text.index("US certification body") < text.index("UK certification body")


def test_the_core_body_says_the_uk_section_is_the_certification_the_us_one_awaits():
    """From the second core move on, the US run lists the UK as still to
    certify for the new core; the UK section below it is that certification."""

    script = load_script()
    body = script.core_pull_request_body(
        make_core_entry(script),
        {"us": "US certification body", "uk": "UK certification body"},
    )

    assert (
        "Where the US section lists the UK as still to certify for "
        "policyengine-core 3.47.0, the UK section below is that certification."
    ) in body


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("bodies", [(0, 1), (1, 0), (2, 1), (1, 2)])
def test_the_core_pull_request_needs_one_body_from_each_country(tmp_path, bodies):
    script = load_script()
    pull_request = step_with_id(core_job(), "pull-request")
    _, environment = core_pull_request_environment(script, tmp_path, bodies=bodies)

    result, calls, outputs = run_job_step(
        tmp_path, pull_request, environment, cwd=REPO_ROOT
    )

    assert result.returncode == 1
    assert calls == []
    assert outputs == ""


def test_every_core_run_reports_its_result(monkeypatch):
    script = load_script()
    job = core_job()
    report = step_running(job, "scripts/compatibility_workflow.py report")

    assert report["if"] == REPORT_CONDITION
    assert report["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert report["env"]["ENTRY"] == "${{ needs.plan.outputs.core_entry }}"
    expected_outcomes = {
        "US_CERTIFY_OUTCOME": "${{ steps.certify-us.outcome }}",
        "US_COMMIT_OUTCOME": "${{ steps.commit-us.outcome }}",
        "UK_CERTIFY_OUTCOME": "${{ steps.certify-uk.outcome }}",
        "UK_COMMIT_OUTCOME": "${{ steps.commit-uk.outcome }}",
        "PULL_REQUEST_OUTCOME": "${{ steps.pull-request.outcome }}",
        "JOB_STATUS": "${{ job.status }}",
        "FAILED_BUILD_CHECKS": "${{ steps.build-checks.outputs.failed }}",
        "PULL_REQUEST": "${{ steps.pull-request.outputs.url }}",
    }
    for name, expression in expected_outcomes.items():
        assert report["env"][name] == expression, name
    assert "python3 scripts/compatibility_workflow.py" in report["run"]

    # The issue step's options, with a failed UK check, are ones the script
    # reads.
    values = {
        "$ENTRY": json.dumps(make_core_entry(script)),
        "$US_CERTIFY_OUTCOME": "success",
        "$US_COMMIT_OUTCOME": "success",
        "$UK_CERTIFY_OUTCOME": "failure",
        "$UK_COMMIT_OUTCOME": "skipped",
        "$PULL_REQUEST_OUTCOME": "skipped",
        "$JOB_STATUS": "failure",
        "$FAILED_BUILD_CHECKS": "",
        "$PULL_REQUEST": "",
        "${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}": RUN_URL,
        "$GITHUB_REPOSITORY": REPOSITORY,
    }
    words = shlex.split(report["run"].replace("\\\n", " "), posix=False)
    arguments = [
        values.get(word.strip('"'), word.strip('"'))
        for word in words[words.index("report") :]
    ]
    issues = FakeIssues()
    monkeypatch.setattr(script, "GitHubIssues", lambda: issues)

    assert script.main(arguments) == 0
    listed, created = issues.calls
    assert listed == ("list", REPOSITORY)
    action, repository, title, body = created
    assert (action, repository, title) == ("create", REPOSITORY, CORE_ISSUE)
    assert "Failed step: certification (UK)" in body
    assert RUN_URL in body


# ── Runs on a branch other than main ──────────────────────────────────────

PULL_REQUEST_BRANCH = "firm-entity-is-person"
LOOK_UP_BRANCH = (
    "git [ls-remote] [--exit-code] [--heads] [origin] "
    f"[refs/heads/{PULL_REQUEST_BRANCH}]"
)


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("refs/heads/main", None),
        (f"refs/heads/{PULL_REQUEST_BRANCH}", PULL_REQUEST_BRANCH),
        ("refs/heads/fix/main", "fix/main"),
    ],
)
def test_the_target_branch_is_the_runs_branch_unless_it_is_main(ref, expected):
    assert load_script().target_branch_of(ref) == expected


@pytest.mark.parametrize("ref", ["refs/tags/4.1.0", "refs/pull/765/merge", "main", ""])
def test_a_run_needs_a_branch(ref):
    with pytest.raises(ValueError, match="branch"):
        load_script().target_branch_of(ref)


def plan_on_the_branch(script, tmp_path, monkeypatch, arguments, **options):
    """Plan a run started from the pull request's branch."""

    return run_plan_command(
        script,
        tmp_path,
        monkeypatch,
        ["--ref", f"refs/heads/{PULL_REQUEST_BRANCH}", *arguments],
        **options,
    )


def lookups_that_must_not_run(script, monkeypatch):
    """A run on a branch makes no ``certify/`` branch, so one left by a
    scheduled run, or its pull request, must not hold the run back."""

    def refuse(*arguments):
        raise AssertionError(f"looked up {arguments}")

    monkeypatch.setattr(script, "pull_request_exists", refuse)
    monkeypatch.setattr(script, "remote_branch_exists", refuse)


def test_a_model_check_on_a_branch_commits_to_that_branch(tmp_path, monkeypatch):
    script = load_script()
    newest = newest_versions(**{"policyengine-us": "2.150.0"})

    exit_code, outputs = plan_on_the_branch(
        script,
        tmp_path,
        monkeypatch,
        ["--check", "models", "--country", "us"],
        newest=newest,
        patch_lookups=lookups_that_must_not_run,
    )

    assert exit_code == 0
    assert outputs["unplanned"] == ""
    (entry,) = json.loads(outputs["matrix"])
    assert entry["action"] == "check"
    assert entry["model_version"] == "2.150.0"
    assert entry["branch"] == PULL_REQUEST_BRANCH
    assert entry["opens_pull_request"] is False


def test_a_core_check_on_a_branch_commits_to_that_branch(tmp_path, monkeypatch):
    script = load_script()

    exit_code, outputs = plan_on_the_branch(
        script,
        tmp_path,
        monkeypatch,
        ["--check", "core", "--core-version", "3.50.0"],
        newest=newest_versions(),
        patch_lookups=lookups_that_must_not_run,
    )

    assert exit_code == 0
    assert outputs["unplanned"] == ""
    assert outputs["core_any"] == "true"
    entry = json.loads(outputs["core_entry"])
    assert entry["core_version"] == "3.50.0"
    assert entry["branch"] == PULL_REQUEST_BRANCH
    assert entry["opens_pull_request"] is False


@pytest.mark.parametrize(
    "arguments",
    [[], ["--country", "us"], ["--check", "models"]],
    ids=["all", "all, one country", "models, both countries"],
)
def test_a_run_on_a_branch_makes_one_certification(
    tmp_path, monkeypatch, capsys, arguments
):
    """Jobs run side by side, so two would push to the same branch at once and
    the second push would be refused after a long check."""

    exit_code, outputs = plan_on_the_branch(
        load_script(), tmp_path, monkeypatch, arguments, newest=newest_versions()
    )

    assert exit_code == 2
    assert outputs == {}
    assert PULL_REQUEST_BRANCH in capsys.readouterr().err


def test_a_run_on_a_branch_skips_a_version_the_branch_already_pins(
    tmp_path, monkeypatch
):
    _, outputs = plan_on_the_branch(
        load_script(),
        tmp_path,
        monkeypatch,
        ["--check", "core", "--core-version", "3.50.0"],
        newest=newest_versions(),
        bundle=make_bundle(core_version="3.50.0"),
    )

    assert outputs["core_any"] == "false"
    assert json.loads(outputs["core_entry"])["reason"] == "already_pinned"


@pytest.mark.parametrize("outcome", ["failed", "passed"])
@pytest.mark.parametrize("make_planned_entry", [make_entry, make_core_entry])
def test_a_run_on_a_branch_leaves_the_failure_issues_alone(
    monkeypatch, make_planned_entry, outcome
):
    """The issues say whether main's pins pass."""

    script = load_script()
    open_issues = [
        {"number": 5, "title": "Model compatibility check failed: US"},
        {"number": 6, "title": CORE_ISSUE},
    ]
    issues = FakeIssues(open_issues=open_issues)
    monkeypatch.setattr(script, "GitHubIssues", lambda: issues)
    entry = make_planned_entry(script, target_branch=PULL_REQUEST_BRANCH)

    exit_code = script.main(
        [
            "report",
            "--entry",
            json.dumps(entry),
            "--outcome",
            outcome,
            "--run-url",
            RUN_URL,
            "--repository",
            REPOSITORY,
        ]
    )

    assert exit_code == 0
    assert issues.calls == []


def test_a_run_on_a_branch_checks_the_commit_it_planned():
    """The plan reads the branch's pins and the check certifies them, so both
    use one commit: a push in between is then refused at the end, like any
    other push during the check. Runs on main take its newest commit, as a
    failed job started again after a fix needs."""

    jobs = workflow()["jobs"]
    checkouts = {
        job_name: step
        for job_name, job in jobs.items()
        for step in steps_of(job)
        if step.get("uses", "").startswith("actions/checkout@")
    }

    assert {name: step["with"]["ref"] for name, step in checkouts.items()} == {
        # The full ref name never matches a tag.
        "candidates": "${{ github.ref }}",
        "approve-core": "${{ github.ref }}",
        "plan": "${{ github.ref }}",
        "report-unapproved-core": PLANNED_REF,
        "check-build": PLANNED_REF,
        "check": PLANNED_REF,
        "check-core": PLANNED_REF,
    }
    assert checkouts["plan"]["id"] == "checkout"
    assert jobs["plan"]["outputs"]["commit"] == "${{ steps.checkout.outputs.commit }}"


def test_a_run_cannot_start_from_a_protected_branch(tmp_path, monkeypatch, capsys):
    """The App may push past a ruleset that asks for a reviewed pull request,
    as a release branch's does."""

    exit_code, outputs = run_plan_command(
        load_script(),
        tmp_path,
        monkeypatch,
        [
            "--ref",
            "refs/heads/release/uk-autumn-budget-2026",
            "--ref-protected",
            "true",
            "--check",
            "core",
        ],
        newest=newest_versions(**{"policyengine-core": "3.47.0"}),
    )

    assert exit_code == 2
    assert outputs == {}
    assert "protected" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("ref", "protected"),
    [("refs/heads/main", "true"), (f"refs/heads/{PULL_REQUEST_BRANCH}", "false")],
)
def test_main_and_unprotected_branches_are_planned(
    tmp_path, monkeypatch, ref, protected
):
    _, outputs = run_plan_command(
        load_script(),
        tmp_path,
        monkeypatch,
        ["--ref", ref, "--ref-protected", protected, "--check", "core"],
        newest=newest_versions(**{"policyengine-core": "3.47.0"}),
    )

    assert outputs["core_any"] == "true"


def test_a_job_planned_before_branch_runs_existed_still_reports(monkeypatch):
    """Running a failed job again reuses the old plan's entry, with the
    script now on main."""

    script = load_script()
    entry = make_entry(script)
    del entry["opens_pull_request"]
    issues = FakeIssues()
    monkeypatch.setattr(script, "GitHubIssues", lambda: issues)

    exit_code = script.main(
        [
            "report",
            "--entry",
            json.dumps(entry),
            "--outcome",
            "failed",
            "--run-url",
            RUN_URL,
            "--repository",
            REPOSITORY,
        ]
    )

    assert exit_code == 0
    assert [call[0] for call in issues.calls] == ["list", "create"]


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_model_check_on_a_branch_pushes_its_commit_without_a_pull_request(tmp_path):
    result, calls, outputs = run_pull_request_step(
        tmp_path, branch=PULL_REQUEST_BRANCH, opens_pull_request=False
    )

    assert result.returncode == 0, result.stderr
    changed = tmp_path / "certification" / "py0.changed-paths.txt"
    assert calls == [
        f"git [add] [--pathspec-from-file={changed}]",
        "git [-c] [user.name=github-actions[bot]] "
        "[-c] [user.email=41898282+github-actions[bot]@users.noreply.github.com] "
        "[commit] [-q] [-m] [Certify Microcosm US build "
        "populace-us-2024-spm-20260915 for policyengine-us 2.150.0]",
        "gh [auth] [setup-git]",
        LOOK_UP_BRANCH,
        f"git [push] [origin] [HEAD:refs/heads/{PULL_REQUEST_BRANCH}]",
    ]
    # certify-build's results and its list of what is left to a person.
    assert (tmp_path / "step_summary.md").read_text() == "Body\n"
    assert outputs == ""


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_core_check_on_a_branch_pushes_both_commits_without_a_pull_request(tmp_path):
    script = load_script()
    pull_request = step_with_id(core_job(), "pull-request")
    _, environment = core_pull_request_environment(
        script, tmp_path, target_branch=PULL_REQUEST_BRANCH
    )

    result, calls, outputs = run_job_step(
        tmp_path, pull_request, environment, cwd=REPO_ROOT
    )

    assert result.returncode == 0, result.stderr
    assert calls == [
        "gh [auth] [setup-git]",
        LOOK_UP_BRANCH,
        f"git [push] [origin] [HEAD:refs/heads/{PULL_REQUEST_BRANCH}]",
    ]
    summary = (tmp_path / "step_summary.md").read_text()
    assert "policyengine-core from 3.34.10 to 3.47.0" in summary
    assert "US certification body" in summary
    assert "UK certification body" in summary
    assert outputs == ""


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_model_check_does_not_bring_back_a_branch_deleted_during_it(tmp_path):
    result, calls, _ = run_pull_request_step(
        tmp_path,
        branch=PULL_REQUEST_BRANCH,
        opens_pull_request=False,
        branch_is_gone=True,
    )

    assert result.returncode == 1
    assert calls[-1] == LOOK_UP_BRANCH
    assert PULL_REQUEST_BRANCH in result.stdout


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_core_check_does_not_bring_back_a_branch_deleted_during_it(tmp_path):
    _, environment = core_pull_request_environment(
        load_script(), tmp_path, target_branch=PULL_REQUEST_BRANCH
    )

    result, calls, _ = run_job_step(
        tmp_path,
        step_with_id(core_job(), "pull-request"),
        {**environment, "BRANCH_IS_GONE": "1"},
        cwd=REPO_ROOT,
    )

    assert result.returncode == 1
    assert calls[-1] == LOOK_UP_BRANCH
    assert PULL_REQUEST_BRANCH in result.stdout


# ── One job per data build ────────────────────────────────────────────────

BUILD_CHECK_OUTPUTS = [
    f"{prefix}{country}_{kind}"
    for prefix in ("", "core_")
    for country in ("us", "uk")
    for kind in ("national", "local_area")
]


def planned_build_checks(tmp_path, monkeypatch, *arguments, **options):
    _, outputs = run_plan_command(
        load_script(),
        tmp_path,
        monkeypatch,
        list(arguments),
        newest=newest_versions(
            **{
                "policyengine-us": "2.150.0",
                "policyengine-uk": "2.180.0",
                "policyengine-core": "3.47.0",
            }
        ),
        **options,
    )
    return outputs, json.loads(outputs["build_checks"])


def test_every_planned_check_lists_each_build_once(tmp_path, monkeypatch):
    outputs, checks = planned_build_checks(tmp_path, monkeypatch)

    assert [check["result"] for check in checks] == BUILD_CHECK_OUTPUTS
    us_national, us_local_area = checks[:2]
    entry = json.loads(outputs["matrix"])[0]
    for check, build in ((us_national, "national"), (us_local_area, "local-area")):
        assert check["build"] == build
        assert check["core_version"] == ""
        for field in (
            "country",
            "model_version",
            "national_release",
            "national_build",
            "local_area_release",
            "local_area_build",
        ):
            assert check[field] == entry[field], field
    core = json.loads(outputs["core_entry"])
    core_uk_local_area = checks[-1]
    assert core_uk_local_area["core_version"] == "3.47.0"
    assert (
        core_uk_local_area["model_version"] == core["countries"]["uk"]["model_version"]
    )
    assert (
        core_uk_local_area["local_area_build"]
        == core["countries"]["uk"]["local_area_build"]
    )
    assert us_local_area["label"] == "US local-area build, policyengine-us 2.150.0"
    assert core_uk_local_area["label"] == (
        "UK local-area build, policyengine-core 3.47.0"
    )


@pytest.mark.parametrize(
    ("arguments", "expected"),
    [
        (["--check", "models", "--country", "uk"], ["uk_national", "uk_local_area"]),
        (["--check", "core"], BUILD_CHECK_OUTPUTS[4:]),
    ],
)
def test_a_run_checks_only_the_builds_it_certifies(
    tmp_path, monkeypatch, arguments, expected
):
    _, checks = planned_build_checks(tmp_path, monkeypatch, *arguments)

    assert [check["result"] for check in checks] == expected


def test_a_version_that_is_left_out_has_no_build_checks(tmp_path, monkeypatch):
    bundle = make_bundle(us_version="2.150.0", core_version="3.47.0")

    _, checks = planned_build_checks(tmp_path, monkeypatch, bundle=bundle)

    assert [check["result"] for check in checks] == ["uk_national", "uk_local_area"]


def build_job():
    return workflow()["jobs"]["check-build"]


def test_each_build_is_checked_in_a_job_of_its_own():
    job = build_job()

    assert job["needs"] == "plan"
    assert job["if"] == (
        "${{ !cancelled() && (needs.plan.outputs.any == 'true' || "
        "needs.plan.outputs.core_any == 'true') }}"
    )
    assert job["strategy"] == {
        # One build's failure must not stop another's check.
        "fail-fast": False,
        "matrix": {"include": "${{ fromJSON(needs.plan.outputs.build_checks) }}"},
    }
    assert workflow()["jobs"]["plan"]["outputs"]["build_checks"] == (
        "${{ steps.plan.outputs.build_checks }}"
    )


def test_the_build_jobs_hold_no_token_that_can_write():
    job = build_job()

    assert job["permissions"] == {"contents": "read"}
    assert "APP_PRIVATE_KEY" not in json.dumps(job)
    checkout = steps_of(job)[0]
    assert checkout["with"].get("persist-credentials") is False


def test_a_build_check_that_runs_too_long_fails_its_step_before_the_job_limit():
    job = build_job()
    check = step_running(job, "scripts/bundle.py certify-build")

    assert isinstance(check.get("timeout-minutes"), int)
    assert check["timeout-minutes"] <= job["timeout-minutes"] - 20


BUILD_CHECK_OPTIONS = {
    "COUNTRY": "country",
    "BUILD": "build",
    "CORE_VERSION": "core_version",
    "MODEL_VERSION": "model_version",
    "NATIONAL_RELEASE": "national_release",
    "NATIONAL_BUILD": "national_build",
    "LOCAL_AREA_RELEASE": "local_area_release",
    "LOCAL_AREA_BUILD": "local_area_build",
    "RESULT": "result",
}
FAKE_UV = """#!/bin/sh
for argument in "$@"; do printf '%s\\n' "$argument"; done > "$UV_ARGUMENTS"
mkdir -p "$OUTPUT_DIR"
printf '%s\\n' '{"manifest_uri": "hf://x", "record": {"artifacts": {}}}' \\
  > "$OUTPUT_DIR/$BUILD.json"
"""


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("result", BUILD_CHECK_OUTPUTS)
def test_a_build_check_runs_certify_build_and_passes_its_result_on(
    tmp_path, monkeypatch, result
):
    """The step as GitHub runs it, with a stand-in ``uv``."""

    _, checks = planned_build_checks(tmp_path, monkeypatch)
    (planned,) = [check for check in checks if check["result"] == result]
    step = step_with_id(build_job(), "check")
    for variable, field in BUILD_CHECK_OPTIONS.items():
        assert step["env"][variable] == f"${{{{ matrix.{field} }}}}", variable
    assert step["env"]["HUGGING_FACE_TOKEN"] == "${{ secrets.HUGGING_FACE_TOKEN }}"
    commands = tmp_path / "bin"
    commands.mkdir()
    (commands / "uv").write_text(FAKE_UV)
    (commands / "uv").chmod(0o755)
    output_dir = tmp_path / "check"

    run, _, outputs = run_job_step(
        tmp_path,
        step,
        {
            **{name: planned[field] for name, field in BUILD_CHECK_OPTIONS.items()},
            "HUGGING_FACE_TOKEN": "token-for-test",
            "OUTPUT_DIR": str(output_dir),
            "UV_ARGUMENTS": str(tmp_path / "uv_arguments"),
        },
    )

    assert run.returncode == 0, run.stderr
    assert outputs == (
        f'{result}={{"manifest_uri": "hf://x", "record": {{"artifacts": {{}}}}}}\n'
    )
    words = (tmp_path / "uv_arguments").read_text().splitlines()
    args = load_certify_build().parse(words[words.index("certify-build") + 1 :])
    assert args.country == planned["country"]
    assert args.check_only == planned["build"]
    assert args.core_version == (planned["core_version"] or None)
    assert args.model_version == planned["model_version"]
    assert args.national_build == planned["national_build"]
    assert args.local_area_build == planned["local_area_build"]
    assert args.in_place is True
    assert args.output_dir == output_dir.resolve()


def test_the_build_job_passes_on_one_result_per_build():
    """Every matrix job sets only its own output, so none replaces another's."""

    assert build_job()["outputs"] == {
        name: f"${{{{ steps.check.outputs.{name} }}}}" for name in BUILD_CHECK_OUTPUTS
    }


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_build_check_that_fails_passes_no_result_on(tmp_path):
    """Even when certify-build wrote one before it failed."""

    step = step_with_id(build_job(), "check")
    commands = tmp_path / "bin"
    commands.mkdir()
    (commands / "uv").write_text(FAKE_UV + "exit 1\n")
    (commands / "uv").chmod(0o755)

    run, _, outputs = run_job_step(
        tmp_path,
        step,
        {
            **dict.fromkeys(step["env"], "x"),
            "BUILD": "national",
            "RESULT": "us_national",
            "OUTPUT_DIR": str(tmp_path / "check"),
            "UV_ARGUMENTS": str(tmp_path / "uv_arguments"),
        },
    )

    assert run.returncode == 1
    assert outputs == ""


def planned_on_this_checkout(job_name):
    """The entry a plan makes from this repository's own bundle."""

    script = load_script()
    bundle = json.loads(Path(script.BUNDLE_PATH).read_text())
    if job_name == "check-core":
        return script.plan_core(
            bundle,
            core_version="999.0.0",
            newest_version=newest_versions(),
            pull_request_exists=no_pull_requests,
        )
    (entry,) = script.plan_countries(
        bundle,
        countries=["us"],
        model_version="999.0.0",
        newest_version=newest_versions(),
        pull_request_exists=no_pull_requests,
    )
    return entry


def read_build_checks(tmp_path, job_name, results, *, entry=None):
    step = step_with_id(workflow()["jobs"][job_name], "build-checks")
    environment = {
        "RESULTS_DIR": str(tmp_path / "results"),
        "COUNTRY": "us",
        "ENTRY": json.dumps(entry or planned_on_this_checkout(job_name)),
        "GITHUB_REPOSITORY": REPOSITORY,
    }
    environment |= {name: "" for name in step["env"] if name not in environment}
    environment |= results
    run, _, outputs = run_job_step(tmp_path, step, environment, cwd=REPO_ROOT)
    return run, outputs


PASSED_CHECK = '{"manifest_uri": "hf://x", "record": null}'


def test_the_check_job_reads_its_own_countrys_results(tmp_path):
    job = workflow()["jobs"]["check"]
    step = step_with_id(job, "build-checks")
    steps = steps_of(job)

    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "ENTRY": "${{ toJSON(matrix) }}",
        "COUNTRY": "${{ matrix.country }}",
        "RESULTS_DIR": "${{ runner.temp }}/build-checks",
        "NATIONAL": "${{ needs.check-build.outputs[format('{0}_national', matrix.country)] }}",
        "LOCAL_AREA": "${{ needs.check-build.outputs[format('{0}_local_area', matrix.country)] }}",
    }
    certify = step_with_id(job, "certify")
    assert certify["env"]["RESULTS_DIR"] == step["env"]["RESULTS_DIR"]
    # Before the installation, so a failed check is reported at once.
    assert steps.index(step) == 1
    if shutil.which("bash") is None:
        return

    run, outputs = read_build_checks(
        tmp_path, "check", {"NATIONAL": PASSED_CHECK, "LOCAL_AREA": PASSED_CHECK}
    )

    assert run.returncode == 0, run.stderr
    assert outputs == ""
    for kind in ("national", "local-area"):
        result = tmp_path / "results" / "us" / f"{kind}.json"
        assert json.loads(result.read_text()) == json.loads(PASSED_CHECK)


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_build_check_without_a_result_stops_the_certification(tmp_path):
    """A failed check, and one that lost its runner, leave no result."""

    run, outputs = read_build_checks(tmp_path, "check", {"NATIONAL": PASSED_CHECK})

    assert run.returncode == 1
    assert outputs == "failed=US local-area build\n"
    assert "::error::" in run.stdout
    assert "US local-area build" in run.stdout


def test_the_core_job_reads_both_countries_results(tmp_path):
    job = core_job()
    step = step_with_id(job, "build-checks")

    assert step["env"] == {
        "GH_TOKEN": "${{ github.token }}",
        "ENTRY": "${{ needs.plan.outputs.core_entry }}",
        "RESULTS_DIR": "${{ runner.temp }}/build-checks",
        **{
            name.removeprefix("core_").upper(): (
                f"${{{{ needs.check-build.outputs.{name} }}}}"
            )
            for name in BUILD_CHECK_OUTPUTS[4:]
        },
    }
    assert steps_of(job).index(step) == 1
    for country in ("us", "uk"):
        certify = step_with_id(job, f"certify-{country}")
        assert certify["env"]["RESULTS_DIR"] == step["env"]["RESULTS_DIR"]
    if shutil.which("bash") is None:
        return

    run, outputs = read_build_checks(
        tmp_path,
        "check-core",
        {"US_NATIONAL": PASSED_CHECK, "UK_NATIONAL": PASSED_CHECK},
    )

    assert run.returncode == 1
    assert outputs == "failed=US local-area build, UK local-area build\n"


PASSED_CHECKS = {
    "check": {"NATIONAL": PASSED_CHECK, "LOCAL_AREA": PASSED_CHECK},
    "check-core": {
        name: PASSED_CHECK
        for name in ("US_NATIONAL", "US_LOCAL_AREA", "UK_NATIONAL", "UK_LOCAL_AREA")
    },
}


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("results", ["passed", "missing"])
@pytest.mark.parametrize("job_name", ["check", "check-core"])
def test_a_certification_that_has_its_pull_request_is_left_alone(
    tmp_path, job_name, results
):
    """Running a run's failed jobs again also runs the jobs that depend on
    them, so a country that passed comes back here with its pull request."""

    given = PASSED_CHECKS[job_name] if results == "passed" else {}

    run, outputs = read_build_checks(
        tmp_path, job_name, {**given, "PULL_REQUESTS_FROM_THE_BRANCH": "1"}
    )

    assert run.returncode == 0, run.stderr
    assert outputs == "certified=true\n"
    branch = planned_on_this_checkout(job_name)["branch"]
    assert f"[head=PolicyEngine:{branch}]" in (tmp_path / "calls.log").read_text()
    job = workflow()["jobs"][job_name]
    reads_results = steps_of(job).index(step_with_id(job, "build-checks"))
    later = steps_of(job)[reads_results + 1 :]
    assert len(later) > 5
    for step in later:
        # So nothing is pushed twice, and the failure issue stays as it is.
        assert "steps.build-checks.outputs.certified != 'true'" in step["if"], step


def test_a_run_on_a_branch_looks_for_no_pull_request(tmp_path, monkeypatch):
    """The branch's own pull request is open before its certification."""

    script = load_script()
    monkeypatch.setattr(
        script, "pull_request_exists", lambda *_: pytest.fail("looked for one")
    )
    entry = planned_on_this_checkout("check")
    entry |= {"branch": "a-pull-request", "opens_pull_request": False}

    exit_code = script.main(
        [
            "build-checks",
            "--entry",
            json.dumps(entry),
            "--repository",
            REPOSITORY,
            "--results-dir",
            str(tmp_path),
            "--result",
            f"us/national={PASSED_CHECK}",
        ]
    )

    assert exit_code == 0


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize(
    ("job_name", "pin", "named"),
    [
        ("check", "pinned_core_version", "policyengine-core was 0.0.1"),
        ("check", "pinned_version", "US model_version was 0.0.1"),
        ("check", "national_build", "US national_build was 0.0.1"),
        ("check", "local_area_build", "US local_area_build was 0.0.1"),
        ("check-core", "pinned_core_version", "policyengine-core was 0.0.1"),
        ("check-core", "model_version", "UK model_version was 0.0.1"),
        ("check-core", "national_build", "UK national_build was 0.0.1"),
        ("check-core", "local_area_build", "UK local_area_build was 0.0.1"),
    ],
)
def test_nothing_is_certified_once_main_pins_something_else(
    tmp_path, job_name, pin, named
):
    """Each job checks out the newest main, so a pull request merged during
    the checks would otherwise be undone by certifying the older pins on it."""

    entry = planned_on_this_checkout(job_name)
    in_country = job_name == "check-core" and pin != "pinned_core_version"
    (entry["countries"]["uk"] if in_country else entry)[pin] = "0.0.1"

    run, outputs = read_build_checks(
        tmp_path, job_name, PASSED_CHECKS[job_name], entry=entry
    )

    assert run.returncode == 1
    assert outputs.startswith(f"changed_pins={named}, now ")
    assert outputs.count("\n") == 1
    assert "::error::" in run.stdout and named in run.stdout
    # It says nothing about the version, so the failure issue stays as it is.
    report = step_named(
        workflow()["jobs"][job_name], "Open, update or close the failure issue"
    )
    assert report["if"] == REPORT_CONDITION


@pytest.mark.parametrize("make_planned_entry", [make_entry, make_core_entry])
def test_a_failed_build_check_is_named_in_the_failure_issue(
    monkeypatch, make_planned_entry
):
    script = load_script()
    issues = FakeIssues()
    monkeypatch.setattr(script, "GitHubIssues", lambda: issues)

    exit_code = script.main(
        [
            "report",
            "--entry",
            json.dumps(make_planned_entry(script)),
            "--certify-outcome",
            "skipped",
            "--us-certify-outcome",
            "skipped",
            "--pull-request-outcome",
            "skipped",
            "--job-status",
            "failure",
            "--failed-build-checks",
            "US local-area build",
            "--run-url",
            RUN_URL,
            "--repository",
            REPOSITORY,
        ]
    )

    assert exit_code == 0
    body = issues.calls[-1][-1]
    assert "Failed step: compatibility check of the US local-area build" in body


# ── A core run that also moves the country packages ─────────────────────────


def core_texts(script, entry):
    """A core entry's failure issue and pull request body."""

    issues = FakeIssues()
    script.report_core(
        entry,
        outcome="failed",
        failed_step="certification",
        failed_country="us",
        run_url=RUN_URL,
        repository=REPOSITORY,
        issues=issues,
    )
    body = script.core_pull_request_body(entry, {"us": "US body", "uk": "UK body"})
    return issues.calls[-1][-1], body


def test_a_hand_run_can_name_a_version_of_each_country_for_the_core_check():
    document = workflow()
    inputs = triggers(document)["workflow_dispatch"]["inputs"]
    step = step_running(
        document["jobs"]["plan"], "scripts/compatibility_workflow.py plan"
    )

    for country in ("us", "uk"):
        option = inputs[f"{country}_model_version"]
        assert option["required"] is False
        assert "default" not in option
        assert "check core" in option["description"]
        variable = f"{country.upper()}_MODEL_VERSION"
        assert step["env"][variable] == f"${{{{ inputs.{country}_model_version }}}}"
        assert f'--{country}-model-version "${variable}"' in step["run"]


@pytest.mark.parametrize("country", ["us", "uk"])
def test_the_core_job_certifies_each_country_for_its_named_version(country):
    script = load_script()
    entry = plan_core_with_country_versions(script, NAMED_COUNTRY_VERSIONS)
    step = step_with_id(core_job(), f"certify-{country}")

    assert '--model-version "$MODEL_VERSION"' in step["run"]
    assert (
        planned_value(step["env"]["MODEL_VERSION"], entry)
        == NAMED_COUNTRY_VERSIONS[country]
    )
    assert planned_value(step["env"]["CORE_VERSION"], entry) == "3.47.0"


@pytest.mark.parametrize(
    ("pinned_core", "model_versions", "title"),
    [
        (
            "3.34.10",
            {},
            "Move policyengine-core to 3.47.0 for both countries' pinned builds",
        ),
        (
            "3.34.10",
            {"us": "2.150.0"},
            "Move policyengine-core to 3.47.0 and policyengine-us to 2.150.0 "
            "for both countries' pinned builds",
        ),
        (
            "3.34.10",
            {"us": "2.150.0", "uk": "3.0.1"},
            "Move policyengine-core to 3.47.0, policyengine-us to 2.150.0 and "
            "policyengine-uk to 3.0.1 for both countries' pinned builds",
        ),
        (
            "3.47.0",
            {"us": "2.150.0", "uk": "3.0.1"},
            "Move policyengine-us to 2.150.0 and policyengine-uk to 3.0.1 "
            "for both countries' pinned builds",
        ),
    ],
    ids=["core only", "core and us", "core, us and uk", "us and uk"],
)
def test_the_core_pull_request_title_names_each_package_that_moves(
    capsys, pinned_core, model_versions, title
):
    script = load_script()
    entry = plan_core_with_country_versions(
        script, model_versions, bundle=make_bundle(core_version=pinned_core)
    )

    assert script.main(["core-title", "--entry", json.dumps(entry)]) == 0
    assert capsys.readouterr().out == f"{title}\n"


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_the_core_pull_request_is_titled_with_the_country_versions_it_moves(tmp_path):
    script = load_script()
    pull_request = step_with_id(core_job(), "pull-request")
    _, environment = core_pull_request_environment(script, tmp_path)
    entry = plan_core_with_country_versions(script, NAMED_COUNTRY_VERSIONS)
    environment |= {"ENTRY": json.dumps(entry), "BRANCH": entry["branch"]}

    result, calls, _ = run_job_step(tmp_path, pull_request, environment, cwd=REPO_ROOT)

    assert result.returncode == 0, result.stderr
    assert (
        "[--title] [Move policyengine-core to 3.47.0, policyengine-us to 2.150.0 "
        "and policyengine-uk to 3.0.1 for both countries' pinned builds]"
    ) in calls[-1]
    body = (tmp_path / "core-pull-request-body.md").read_text()
    assert "policyengine-us from 2.2.2 to 2.150.0" in body


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_core_run_pushes_nothing_when_its_title_cannot_be_written(tmp_path):
    """A pushed branch without a pull request holds its versions back."""

    script = load_script()
    pull_request = step_with_id(core_job(), "pull-request")
    _, environment = core_pull_request_environment(script, tmp_path)
    commands = tmp_path / "bin"
    commands.mkdir()
    python = commands / "python3"
    python.write_text(
        '#!/bin/sh\n[ "$2" = core-title ] && exit 1\n'
        f'exec {shlex.quote(sys.executable)} "$@"\n'
    )
    python.chmod(0o755)

    result, calls, _ = run_job_step(tmp_path, pull_request, environment, cwd=REPO_ROOT)

    assert result.returncode == 1
    assert (tmp_path / "core-pull-request-body.md").exists()
    assert calls == []


def test_the_core_texts_name_the_country_versions_that_move_with_the_pinned_ones():
    script = load_script()

    issue, body = core_texts(
        script, plan_core_with_country_versions(script, NAMED_COUNTRY_VERSIONS)
    )

    assert "policyengine-core 3.47.0 (the bundle pins 3.34.10)" in issue
    assert "US: policyengine-us 2.150.0 (the bundle pins 2.2.2); " in issue
    assert "UK: policyengine-uk 3.0.1 (the bundle pins 2.179.2); " in issue
    assert body.startswith(
        "Moves policyengine-core from 3.34.10 to 3.47.0, policyengine-us from "
        "2.2.2 to 2.150.0 and policyengine-uk from 2.179.2 to 3.0.1 for both "
        "countries' pinned Microcosm builds. The check-model-compatibility "
    )


def test_the_core_texts_say_which_packages_keep_their_pinned_version():
    script = load_script()

    issue, body = core_texts(
        script,
        plan_core_with_country_versions(
            script, {"us": "2.150.0"}, bundle=make_bundle(core_version="3.47.0")
        ),
    )

    assert "US: policyengine-us 2.150.0 (the bundle pins 2.2.2); " in issue
    assert "UK: policyengine-uk 2.179.2; national build " in issue
    assert body.startswith(
        "Moves policyengine-us from 2.2.2 to 2.150.0 for both countries' pinned "
        "Microcosm builds; policyengine-core stays at 3.47.0 and policyengine-uk "
        "stays at 2.179.2. The check-model-compatibility "
    )


@pytest.mark.parametrize(
    ("named_versions", "started_from"),
    [
        (NAMED_COUNTRY_VERSIONS, []),
        ({"uk": "3.0.1"}, ["--ref", f"refs/heads/{PULL_REQUEST_BRANCH}"]),
    ],
    ids=["both countries, from main", "the UK, from a pull request's branch"],
)
def test_the_build_checks_run_the_country_versions_the_core_job_certifies(
    tmp_path, monkeypatch, named_versions, started_from
):
    """certify-build refuses the result of a check on any other version."""

    outputs, checks = planned_build_checks(
        tmp_path,
        monkeypatch,
        *["--check", "core", "--core-version", "3.47.0"],
        *[
            argument
            for country, version in named_versions.items()
            for argument in (f"--{country}-model-version", version)
        ],
        *started_from,
    )

    expected = {"us": "2.2.2", "uk": "2.179.2", **named_versions}
    certified = json.loads(outputs["core_entry"])["countries"]
    assert {
        country: pins["model_version"] for country, pins in certified.items()
    } == expected
    assert [
        (check["result"], check["model_version"], check["core_version"])
        for check in checks
    ] == [
        (f"core_{country}_{kind}", expected[country], "3.47.0")
        for country in ("us", "uk")
        for kind in ("national", "local_area")
    ]


def test_the_build_check_jobs_name_the_country_version_a_core_run_moves(
    tmp_path, monkeypatch
):
    """The run's page says which model version each core check job runs."""

    _, checks = planned_build_checks(
        tmp_path,
        monkeypatch,
        *["--check", "core", "--core-version", "3.47.0"],
        *["--uk-model-version", "3.0.1"],
    )

    assert [check["label"] for check in checks] == [
        "US national build, policyengine-core 3.47.0",
        "US local-area build, policyengine-core 3.47.0",
        "UK national build, policyengine-core 3.47.0 and policyengine-uk 3.0.1",
        "UK local-area build, policyengine-core 3.47.0 and policyengine-uk 3.0.1",
    ]


def core_entry_naming_country_versions():
    """A core entry from this repository's bundle that moves both countries."""

    script = load_script()
    return script.plan_core(
        json.loads(Path(script.BUNDLE_PATH).read_text()),
        core_version="999.0.0",
        model_versions={"us": "999.1.0", "uk": "999.2.0"},
        newest_version=newest_versions(),
        pull_request_exists=no_pull_requests,
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_core_run_naming_country_versions_is_based_on_the_pinned_ones(tmp_path):
    """The named versions are what the run moves to, not pins that changed."""

    run, outputs = read_build_checks(
        tmp_path,
        "check-core",
        PASSED_CHECKS["check-core"],
        entry=core_entry_naming_country_versions(),
    )

    assert run.returncode == 0, run.stdout
    assert outputs == ""


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_a_core_run_naming_country_versions_stops_once_main_pins_another(tmp_path):
    entry = core_entry_naming_country_versions()
    entry["countries"]["uk"]["pinned_model_version"] = "0.0.1"

    run, outputs = read_build_checks(
        tmp_path, "check-core", PASSED_CHECKS["check-core"], entry=entry
    )

    assert run.returncode == 1
    assert outputs.startswith("changed_pins=UK model_version was 0.0.1, now ")
    assert outputs.count("\n") == 1
