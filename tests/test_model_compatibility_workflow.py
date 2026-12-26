"""The Tuesday and Friday model compatibility workflow and its helper script.

``.github/workflows/check-model-compatibility.yaml`` checks each country's
newest model release against the Microcosm builds the bundle pins, on
Tuesdays and Fridays and by hand. A pass opens a draft certification pull
request on a branch named after the country and model version; a failure
opens or updates one issue per country. ``scripts/compatibility_workflow.py``
holds the steps that are more than one command. No test here calls GitHub or
PyPI.
"""

from __future__ import annotations

import importlib.util
import json
import os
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


def make_bundle(us_version="2.2.2", uk_version="2.179.2"):
    """The fields of a bundle manifest that the plan reads."""

    return {
        "countries": {
            "us": {"model_package": "policyengine-us"},
            "uk": {"model_package": "policyengine-uk"},
        },
        "packages": {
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


def triggers(document):
    # PyYAML reads the bare key ``on`` as the boolean True.
    return document.get("on", document.get(True))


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
        "model_version": "2.150.0",
        "national_release": "microcosm-us-2024-national",
        "national_build": "populace-us-2024-spm-20260915",
        "local_area_release": "microcosm-us-2024-local",
        "local_area_build": "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z",
        "branch": "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0",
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


# ── The result file each run uploads per country ──────────────────────────


def test_record_writes_the_result_a_later_drift_run_reads(tmp_path):
    script = load_script()
    entry = script.plan_countries(
        make_bundle(),
        countries=["us"],
        model_version="2.150.0",
        newest_version=newest_versions(),
        pull_request_exists=no_pull_requests,
    )[0]
    out = tmp_path / "compatibility-us.json"

    exit_code = script.main(
        [
            "record",
            "--entry",
            json.dumps(entry),
            "--outcome",
            "passed",
            "--pull-request",
            "https://github.com/PolicyEngine/policyengine.py/pull/900",
            "--run-url",
            "https://github.com/PolicyEngine/policyengine.py/actions/runs/1",
            "--out",
            str(out),
        ]
    )

    assert exit_code == 0
    record = json.loads(out.read_text())
    assert record["schema_version"] == 1
    assert record["country"] == "us"
    assert record["model_package"] == "policyengine-us"
    assert record["model_version"] == "2.150.0"
    assert record["pinned_version"] == "2.2.2"
    assert record["national_build"] == "populace-us-2024-spm-20260915"
    assert record["local_area_build"] == (
        "populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z"
    )
    assert record["result"] == "passed"
    assert record["failed_step"] is None
    assert (
        record["branch"]
        == "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0"
    )
    assert record["pull_request"] == (
        "https://github.com/PolicyEngine/policyengine.py/pull/900"
    )
    assert record["run_url"].endswith("/actions/runs/1")
    assert record["checked_at"].endswith("Z")


def test_record_names_the_step_that_failed(tmp_path):
    script = load_script()
    entry = script.plan_countries(
        make_bundle(),
        countries=["uk"],
        model_version="2.180.0",
        newest_version=newest_versions(),
        pull_request_exists=no_pull_requests,
    )[0]
    out = tmp_path / "compatibility-uk.json"

    script.main(
        [
            "record",
            "--entry",
            json.dumps(entry),
            "--outcome",
            "failed",
            "--failed-step",
            "certification",
            "--run-url",
            "https://github.com/PolicyEngine/policyengine.py/actions/runs/2",
            "--out",
            str(out),
        ]
    )

    record = json.loads(out.read_text())
    assert record["result"] == "failed"
    assert record["failed_step"] == "certification"
    assert record["pull_request"] is None


def test_record_marks_a_cancelled_run_as_cancelled(tmp_path):
    script = load_script()
    entry = script.plan_countries(
        make_bundle(),
        countries=["us"],
        model_version="2.150.0",
        newest_version=newest_versions(),
        pull_request_exists=no_pull_requests,
    )[0]
    out = tmp_path / "compatibility-us.json"

    exit_code = script.main(
        [
            "record",
            "--entry",
            json.dumps(entry),
            "--certify-outcome",
            "skipped",
            "--pull-request-outcome",
            "skipped",
            "--job-status",
            "cancelled",
            "--run-url",
            "https://github.com/PolicyEngine/policyengine.py/actions/runs/4",
            "--out",
            str(out),
        ]
    )

    assert exit_code == 0
    record = json.loads(out.read_text())
    assert record["result"] == "cancelled"
    assert record["failed_step"] is None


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


def make_entry(script, country="us", version="2.150.0"):
    return script.plan_countries(
        make_bundle(),
        countries=[country],
        model_version=version,
        newest_version=newest_versions(),
        pull_request_exists=no_pull_requests,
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
    assert set(inputs) == {"country", "model_version"}
    assert inputs["country"]["type"] == "choice"
    assert inputs["country"]["options"] == ["both", "us", "uk"]
    assert inputs["country"]["default"] == "both"
    assert inputs["model_version"].get("required", False) is False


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
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert '--country "$COUNTRY"' in step["run"]
    assert '--model-version "$MODEL_VERSION"' in step["run"]
    assert '--github-output "$GITHUB_OUTPUT"' in step["run"]
    assert set(plan["outputs"]) == {"matrix", "any"}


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

    assert check["needs"] == "plan"
    # Runs for the countries planned even when the plan job failed for
    # another country.
    assert check["if"] == "${{ !cancelled() && needs.plan.outputs.any == 'true' }}"
    assert check["strategy"]["fail-fast"] is False
    assert check["strategy"]["matrix"] == {
        "include": "${{ fromJSON(needs.plan.outputs.matrix) }}"
    }
    assert check["permissions"] == {"contents": "read", "issues": "write"}


def test_a_check_that_runs_too_long_fails_its_step_before_the_job_limit():
    """GitHub cancels a job that reaches its own time limit, which would be
    recorded as cancelled and leave the issue alone. A step that reaches its
    limit fails instead, and the result and issue steps still have time."""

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
            for source in ("inputs.", "matrix.", "github.event."):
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
    # The release branch's copy certifies the commit it is started from, and
    # so does its plan: a push in between changes neither.
    assert checkout["with"]["ref"] == "${{ github.sha }}"
    assert steps_of(workflow()["jobs"]["plan"])[0]["with"]["ref"] == "${{ github.sha }}"
    assert pull_request["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    assert pull_request["env"]["BRANCH"] == "${{ matrix.branch }}"
    assert pull_request["id"] == "pull-request"
    assert "--draft" in pull_request["run"]
    assert '--head "$BRANCH"' in pull_request["run"]
    assert "--base release/6.25.x" in pull_request["run"]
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
    """The US check downloads about 11 GB and certify-build wants 5 GB more
    free; a GitHub-hosted runner starts with about 14 GB."""

    check = workflow()["jobs"]["check"]
    steps = steps_of(check)
    free = step_named(check, "Free disk space on a GitHub-hosted runner")
    install = step_running(check, "uv sync")

    # A self-hosted runner's directories are not this job's to delete.
    assert free["if"] == "runner.environment == 'github-hosted'"
    for directory in ("/usr/share/dotnet", "/usr/local/lib/android", "/opt/ghc"):
        assert directory in free["run"], directory
    assert steps.index(free) < steps.index(install)


def test_the_app_token_is_made_after_certification_for_the_push_only():
    """App tokens last an hour and the check can take several, so the token is
    made when the check has passed. Until then the checkout keeps no token."""

    check = workflow()["jobs"]["check"]
    steps = steps_of(check)
    checkout = next(
        step for step in steps if step.get("uses", "").startswith("actions/checkout@")
    )
    certify = step_running(check, "scripts/bundle.py certify-build")
    app_token = step_named(check, "Generate GitHub App token")
    pull_request = step_running(check, "gh pr create")
    script = pull_request["run"]

    # Checked out first, so the result and issue steps always have the script.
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
"""
US_BRANCH = "certify/us/populace-us-2024-spm-20260915/populace-us-2024-buildo-acs-local-766b7c7-20261017T030317Z/policyengine-us-2.150.0"


def run_pull_request_step(tmp_path, *, bodies=1, changed_lists=1):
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
        "GH_TOKEN": "app-token-for-test",
        "BRANCH": US_BRANCH,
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
        f"gh [pr] [create] [--draft] [--base] [release/6.25.x] [--head] [{US_BRANCH}] "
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


def test_every_run_records_and_reports_its_result():
    check = workflow()["jobs"]["check"]
    record = step_running(check, "scripts/compatibility_workflow.py record")
    upload = next(
        step
        for step in steps_of(check)
        if step.get("uses", "").startswith("actions/upload-artifact@")
    )
    report = step_running(check, "scripts/compatibility_workflow.py report")

    for step in (record, upload):
        assert step["if"] == "always()", step.get("name")
    # A release branch's run leaves main's failure issues alone.
    assert report["if"] == "always() && github.ref_name == 'main'"
    assert upload["with"]["name"] == "compatibility-${{ matrix.country }}"
    assert report["env"]["GH_TOKEN"] == "${{ github.token }}"
    for step in (record, report):
        assert step["env"]["ENTRY"] == "${{ toJSON(matrix) }}"
        assert "steps.certify.outcome" in step["env"]["CERTIFY_OUTCOME"]
        assert "steps.pull-request.outcome" in step["env"]["PULL_REQUEST_OUTCOME"]
        # A cancelled job is recorded as cancelled, whichever step it stopped.
        assert step["env"].get("JOB_STATUS") == "${{ job.status }}"
        assert '--job-status "$JOB_STATUS"' in step["run"]
        # The runner's own Python, in case the setup-python step failed.
        assert "python3 scripts/compatibility_workflow.py" in step["run"]
