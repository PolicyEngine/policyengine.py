"""Choosing the policyengine-core version that a recertification moves to.

``scripts/core_approval.py`` lists the core versions that the newest
policyengine-us and policyengine-uk releases both accept, runs policyengine-uk's
own core approval tests on them from the newest down, and chooses the first that
passes. No test here calls GitHub or PyPI, or installs a package.
"""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tests.test_model_compatibility_workflow import (
    make_bundle,
    step_named,
    step_running,
    workflow,
)

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
PINS = {"us_version": "2.230.2", "uk_version": "3.11.1", "core_version": "3.49.22"}
#: The releases on PyPI on 23 December 2026, newest first, shortened.
RELEASES = {
    "policyengine-core": ["3.49.47", "3.49.46", "3.49.45", "3.49.44", "3.49.28"]
    + ["3.49.27", "3.49.26", "3.49.25", "3.49.22"],
    "policyengine-us": ["2.247.2", "2.247.1", "2.238.19", "2.238.5", "2.230.2"],
    "policyengine-uk": ["3.15.0", "3.12.3", "3.11.1"],
}
REQUIREMENTS = {
    "2.247.2": ">=3.49.28",
    "2.247.1": ">=3.49.28",
    "2.238.19": "!=3.49.19,!=3.49.20,!=3.49.21,>=3.42.0",
    "2.238.5": "<3.49.19,>=3.40.0",
    "2.230.2": ">=3.40.0",
    "3.15.0": ">=3.49.22",
    "3.12.3": ">=3.49.22",
    "3.11.1": ">=3.49.22",
}


@pytest.fixture
def script(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "core_approval_for_test", SCRIPTS / "core_approval.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules.pop("compatibility_workflow", None)
    spec.loader.exec_module(module)
    yield module
    sys.modules.pop("compatibility_workflow", None)


def list_candidates(script, *, bundle=None, releases=None, **lookups):
    releases = releases or RELEASES
    return script.combined_candidates(
        bundle or make_bundle(**PINS),
        releases_since=lambda package, pinned: releases[package],
        core_requirements=lambda package, version: [
            f"policyengine-core{REQUIREMENTS[version]}"
        ],
        pull_request_exists=lookups.get("pull_request_exists", lambda branch: False),
        branch_exists=lookups.get("branch_exists", lambda branch: False),
        target_branch=lookups.get("target_branch"),
        pull_request_is_open=lookups.get("pull_request_is_open", lambda branch: True),
    )


def versions_of(entry):
    return (
        entry["core_version"],
        entry["countries"]["us"]["model_version"],
        entry["countries"]["uk"]["model_version"],
    )


def approved(tests=419):
    return {"passed": True, "tests": tests, "failed": [], "reason": ""}


def refused(*failed):
    return {
        "passed": False,
        "tests": 419,
        "failed": list(failed),
        "reason": f"{len(failed)} tests failed",
    }


# ── Which versions to try ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "requirement,version,accepted",
    [
        ("policyengine-core>=3.49.28", "3.49.28", True),
        ("policyengine-core>=3.49.28", "3.49.9", False),
        ("policyengine-core!=3.49.19,>=3.42.0", "3.49.19", False),
        ("policyengine-core>=3.49.12,<3.49.19", "3.49.18", True),
        ("policyengine-core>=3.49.12,<3.49.19", "3.49.19", False),
        ("policyengine-core==3.49.22", "3.49.22", True),
        ("policyengine-core~=3.49.22", "3.49.30", True),
        ("policyengine-core~=3.49.22", "3.50.0", False),
        ("policyengine-core (>=3.40)", "3.40.0", True),
        ("policyengine-core", "3.0.0", True),
        # Another package, and an optional dependency, say nothing.
        ("policyengine-core-extra>=9", "3.0.0", True),
        ('policyengine-core>=9; extra == "dev"', "3.0.0", True),
    ],
)
def test_a_release_accepts_the_core_versions_its_requirement_allows(
    script, requirement, version, accepted
):
    assert script.accepts_core([requirement], version) is accepted


def test_a_requirement_the_script_cannot_read_is_an_error(script):
    with pytest.raises(ValueError, match="3.49"):
        script.accepts_core(["policyengine-core==3.49.*"], "3.49.22")


def test_every_core_the_newest_releases_both_accept_is_tried_newest_first(script):
    planned = list_candidates(script)

    assert [versions_of(entry) for entry in planned["candidates"]] == [
        ("3.49.47", "2.247.2", "3.15.0"),
        ("3.49.46", "2.247.2", "3.15.0"),
        ("3.49.45", "2.247.2", "3.15.0"),
        ("3.49.44", "2.247.2", "3.15.0"),
        ("3.49.28", "2.247.2", "3.15.0"),
    ]
    assert planned["otherwise"] is None
    first = planned["candidates"][0]
    assert first["action"] == "check"
    assert first["branch"].startswith("certify/core/policyengine-core-3.49.47/")
    assert first["countries"]["us"]["pinned_model_version"] == "2.230.2"


def test_no_core_that_both_newest_releases_accept_is_reported(script):
    releases = RELEASES | {"policyengine-core": ["3.49.27", "3.49.22"]}
    planned = list_candidates(script, releases=releases)
    assert planned["candidates"] == []

    chosen, unapproved = script.choose(planned, [])

    assert chosen["action"] == "unapproved"
    assert versions_of(chosen) == ("3.49.27", "2.247.2", "3.15.0")
    assert "policyengine-us 2.247.2 and policyengine-uk 3.15.0" in unapproved


def test_a_failed_lookup_ends_the_list_and_the_rest_are_named(script):
    planned = list_candidates(script)
    third = planned["candidates"][2]["branch"]

    def pull_request_exists(branch):
        if branch == third:
            raise OSError("GitHub did not answer")
        return False

    planned = list_candidates(script, pull_request_exists=pull_request_exists)
    assert [entry["core_version"] for entry in planned["candidates"]] == [
        "3.49.47",
        "3.49.46",
    ]

    chosen, unapproved = script.choose(planned, [refused("a"), refused("b")])

    assert chosen["action"] == "unapproved"
    assert "core 3.49.46: 1 tests failed: b" in unapproved
    assert "not tried: 3.49.45, 3.49.44, 3.49.28" in unapproved


def test_a_failed_first_lookup_is_an_error(script):
    def pull_request_exists(branch):
        raise OSError("GitHub did not answer")

    planned = list_candidates(script, pull_request_exists=pull_request_exists)

    assert planned["candidates"] == []
    assert planned["otherwise"]["action"] == "error"


def test_the_releases_leave_out_what_nobody_should_install(script, monkeypatch):
    published, yanked = [{"yanked": False}], [{"yanked": True}]
    releases = {
        "3.49.9": published,
        "3.49.22": published,
        "3.49.100": published,
        "3.49.30": yanked,
        "3.49.31": yanked + published,
        "3.49.32": [],
        "3.50.0rc1": published,
    }
    monkeypatch.setattr(script, "_pypi", lambda path: {"releases": releases})

    assert script.releases_since("policyengine-core", "3.49.22") == [
        "3.49.100",
        "3.49.31",
        "3.49.22",
    ]


def test_nothing_is_tried_when_every_pin_is_the_newest(script):
    releases = {
        "policyengine-core": ["3.49.22"],
        "policyengine-us": ["2.230.2"],
        "policyengine-uk": ["3.11.1"],
    }
    planned = list_candidates(script, releases=releases)

    assert planned["candidates"] == []
    assert planned["otherwise"]["reason"] == "already_pinned"


def test_only_combinations_newer_than_an_existing_pull_request_are_tried(script):
    third = list_candidates(script)["candidates"][2]["branch"]

    planned = list_candidates(
        script, pull_request_exists=lambda branch: branch == third
    )

    assert [entry["core_version"] for entry in planned["candidates"]] == [
        "3.49.47",
        "3.49.46",
    ]
    assert planned["otherwise"]["core_version"] == "3.49.45"
    assert planned["otherwise"]["reason"] == "pull_request_exists"


def test_no_more_cores_are_listed_than_one_job_can_try(script, monkeypatch):
    """The list grows with every core release until .py moves its pins, and it
    reaches the approval job in one environment variable, which Linux limits."""

    monkeypatch.setattr(script, "MOST_CANDIDATES", 2, raising=False)

    planned = list_candidates(script)

    assert [entry["core_version"] for entry in planned["candidates"]] == [
        "3.49.47",
        "3.49.46",
    ]
    assert planned["otherwise"] is None
    assert planned["unlisted"] == ["3.49.45", "3.49.44", "3.49.28"]


# ── Which candidate is certified ──────────────────────────────────────────


def test_the_newest_combination_that_passes_is_chosen(script):
    planned = list_candidates(script)
    chosen, unapproved = script.choose(
        planned, [approved()] * len(planned["candidates"])
    )

    assert versions_of(chosen) == ("3.49.47", "2.247.2", "3.15.0")
    assert chosen["action"] == "check"
    assert chosen["approval"] == {"tests": 419, "held_back": []}
    assert unapproved == ""


def test_an_older_core_is_chosen_when_newer_ones_fail(script):
    planned = list_candidates(script)
    failure = refused("test_subsample.py::test_a", "test_uc_first_reclaim.py::test_b")
    chosen, unapproved = script.choose(planned, [failure, failure, approved()])

    assert versions_of(chosen) == ("3.49.45", "2.247.2", "3.15.0")
    held_back = chosen["approval"]["held_back"]
    assert [held["core_version"] for held in held_back] == ["3.49.47", "3.49.46"]
    assert "test_subsample.py::test_a" in held_back[0]["why"]
    assert unapproved == ""


def test_no_passing_core_is_a_failure_that_names_the_tests(script):
    planned = list_candidates(script)
    chosen, unapproved = script.choose(
        planned, [refused("test_subsample.py::test_a")] * 5
    )

    assert chosen["action"] == "unapproved"
    assert versions_of(chosen) == ("3.49.47", "2.247.2", "3.15.0")
    assert "3.49.47" in unapproved and "3.49.28" in unapproved
    assert "test_subsample.py::test_a" in unapproved
    assert "not tried" not in unapproved
    assert "\n" not in unapproved


def test_core_versions_the_job_had_no_time_for_are_named(script):
    planned = list_candidates(script)
    _, unapproved = script.choose(planned, [refused("a")] * 3)

    assert "not tried: 3.49.44, 3.49.28" in unapproved


def test_core_versions_left_off_a_long_list_are_named(script, monkeypatch):
    monkeypatch.setattr(script, "MOST_CANDIDATES", 2, raising=False)
    planned = list_candidates(script)
    chosen, unapproved = script.choose(
        planned, [refused("a")] * len(planned["candidates"])
    )

    assert chosen["action"] == "unapproved"
    assert "not tried: 3.49.45, 3.49.44, 3.49.28" in unapproved


def test_an_approval_job_that_stopped_is_a_failure(script):
    """Even when an older core already has a pull request: nothing was tried."""

    third = list_candidates(script)["candidates"][2]["branch"]
    planned = list_candidates(
        script, pull_request_exists=lambda branch: branch == third
    )
    chosen, unapproved = script.choose(planned, [])

    assert chosen["action"] == "unapproved"
    assert "core 3.49.45: it has an open pull request" in unapproved
    assert "not tried: 3.49.47, 3.49.46, 3.49.44, 3.49.28" in unapproved


def test_an_older_combination_with_a_pull_request_is_not_a_failure(script):
    third = list_candidates(script)["candidates"][2]["branch"]
    planned = list_candidates(
        script, pull_request_exists=lambda branch: branch == third
    )
    chosen, unapproved = script.choose(planned, [refused("a"), refused("b")])

    assert chosen["action"] == "skip"
    assert chosen["reason"] == "pull_request_exists"
    assert unapproved == ""


@pytest.mark.parametrize(
    "existing,why",
    [
        ("pull_request_exists", "its pull request is closed"),
        ("branch_exists", "its branch has no pull request"),
    ],
)
def test_an_older_combination_that_nobody_can_merge_is_a_failure(script, existing, why):
    third = list_candidates(script)["candidates"][2]["branch"]
    planned = list_candidates(
        script,
        **{existing: lambda branch: branch == third},
        pull_request_is_open=lambda branch: False,
    )
    chosen, unapproved = script.choose(planned, [refused("a"), refused("b")])

    assert chosen["action"] == "unapproved"
    assert f"core 3.49.45: {why}" in unapproved
    assert "not tried: 3.49.44, 3.49.28" in unapproved


def test_a_failed_lookup_of_an_open_pull_request_ends_the_list(script):
    third = list_candidates(script)["candidates"][2]["branch"]

    def pull_request_is_open(branch):
        raise subprocess.CalledProcessError(1, "gh")

    planned = list_candidates(
        script,
        pull_request_exists=lambda branch: branch == third,
        pull_request_is_open=pull_request_is_open,
    )
    assert [entry["core_version"] for entry in planned["candidates"]] == [
        "3.49.47",
        "3.49.46",
    ]
    assert planned["unlisted"] == ["3.49.45", "3.49.44", "3.49.28"]


def test_the_newest_combination_with_a_pull_request_needs_no_other_lookup(script):
    def pull_request_is_open(branch):
        raise AssertionError("nothing newer can fail")

    planned = list_candidates(
        script,
        pull_request_exists=lambda branch: True,
        pull_request_is_open=pull_request_is_open,
    )

    assert script.choose(planned, [])[0]["reason"] == "pull_request_exists"


def test_only_open_pull_requests_count_as_proposed(script, monkeypatch):
    shared = script.compatibility_workflow
    commands = []

    def run(command, **options):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, stdout="0\n", stderr="")

    monkeypatch.setattr(shared.subprocess, "run", run)

    assert shared.pull_request_is_open("PolicyEngine/policyengine.py", "b") is False
    assert "state=open" in commands[0]
    assert "head=PolicyEngine:b" in commands[0]


def test_only_the_pinned_versions_passing_is_a_failure(script):
    releases = RELEASES | {
        "policyengine-us": ["2.230.2"],
        "policyengine-uk": ["3.11.1"],
    }
    planned = list_candidates(script, releases=releases)
    assert planned["otherwise"]["reason"] == "already_pinned"

    chosen, unapproved = script.choose(
        planned, [refused("a")] * len(planned["candidates"])
    )

    assert chosen["action"] == "unapproved"
    assert "3.49.47" in unapproved


# ── Running the approval tests ────────────────────────────────────────────

JUNIT = """<?xml version="1.0"?><testsuites><testsuite>
<testcase classname="policyengine_uk.tests.test_a" name="test_one"/>
<testcase classname="policyengine_uk.tests.test_a" name="test_known"><skipped type="pytest.xfail"/></testcase>
{extra}
</testsuite></testsuites>"""


@pytest.mark.parametrize(
    "exit_code,extra,passed,reason",
    [
        (0, "", True, ""),
        (
            1,
            '<testcase classname="m" name="test_two"><failure message="x"/></testcase>',
            False,
            "1 test failed",
        ),
        (
            1,
            '<testcase classname="m" name="test_two"><error message="x"/></testcase>',
            False,
            "1 test failed",
        ),
        # pytest was interrupted: no test failed, but the run says nothing.
        (2, "", False, "pytest exited with 2"),
    ],
)
def test_the_result_says_which_tests_failed(
    script, tmp_path, exit_code, extra, passed, reason
):
    report = tmp_path / "junit.xml"
    report.write_text(JUNIT.format(extra=extra))
    result = script.read_result(exit_code, report)

    assert result["passed"] is passed
    assert result["reason"] == reason
    assert result["failed"] == (["m::test_two"] if extra else [])


def test_only_the_tests_that_passed_are_counted(script, tmp_path):
    """JUNIT holds one test that passed and one expected failure."""

    report = tmp_path / "junit.xml"
    report.write_text(JUNIT.format(extra=""))

    assert script.read_result(0, report)["tests"] == 1


@pytest.mark.parametrize(
    "report_text",
    [
        '<testsuites><testsuite><testcase classname="m" name="test_two">',
        '<testsuites><testsuite><testcase classname="m" name="test_two">'
        "<skipped/></testcase></testsuite></testsuites>",
    ],
    ids=["unfinished", "only skipped tests"],
)
def test_a_report_that_shows_no_pass_approves_nothing(script, tmp_path, report_text):
    report = tmp_path / "junit.xml"
    report.write_text(report_text)

    assert script.read_result(0, report)["passed"] is False


def test_a_run_without_a_passing_test_or_a_report_approves_nothing(script, tmp_path):
    assert script.read_result(0, tmp_path / "missing.xml")["passed"] is False
    empty = tmp_path / "junit.xml"
    empty.write_text("<testsuites><testsuite></testsuite></testsuites>")
    assert script.read_result(0, empty)["passed"] is False


def test_the_package_names_its_approval_tests(script, tmp_path):
    names = ("test_one.py", "code_health/test_two.py")
    for name in names:
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).touch()
    (tmp_path / script.APPROVAL_LIST).write_text("\n".join(names) + "\n\n")

    assert script.approval_tests(tmp_path) == [tmp_path / name for name in names]


def test_a_release_without_a_list_is_not_approved_and_says_why(
    script, tmp_path, monkeypatch
):
    """policyengine-uk's list is the only one, so nothing stands in for it."""

    (tmp_path / "tests").mkdir()
    monkeypatch.setattr(
        script.subprocess,
        "run",
        lambda command, **options: subprocess.CompletedProcess(
            command, 0, stdout=f"{tmp_path}\n", stderr=""
        ),
    )
    result = script.run_approval_tests("3.49.46", "3.15.0")

    assert result["passed"] is False
    assert result["reason"] == (
        "policyengine-uk 3.15.0 has no tests/core_approval_tests.txt"
    )


def test_a_release_that_lists_a_missing_test_is_not_approved_and_says_why(
    script, tmp_path, monkeypatch
):
    """As a result, not an error: the failure issue names only results."""

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / script.APPROVAL_LIST).write_text("test_one.py\n")
    monkeypatch.setattr(
        script.subprocess,
        "run",
        lambda command, **options: subprocess.CompletedProcess(
            command, 0, stdout=f"{tmp_path}\n", stderr=""
        ),
    )
    planned = json.dumps(list_candidates(script))
    output = tmp_path / "approvals.json"

    exit_code = script.main(["run", "--planned", planned, "--output", str(output)])

    assert exit_code == 0
    first = json.loads(output.read_text())[0]
    assert first["passed"] is False
    assert "test_one.py" in first["reason"]


def test_packages_that_cannot_be_installed_are_not_approved(script, monkeypatch):
    def run(command, **options):
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(script.subprocess, "run", run)
    result = script.run_approval_tests("3.49.46", "3.15.0")

    assert result["passed"] is False
    assert result["reason"] == "the packages could not be installed"


#: Stands in for the environment's Python: it names the package's folder, or runs
#: "tests" that start another process, as pytest-xdist does, and never end.
STAND_IN_PYTHON = """#!/bin/sh
if [ "$1" = -c ]; then echo "{package}"; exit 0; fi
sleep 120 &
echo $! > "{worker}"
wait
"""


def is_running(process_id):
    try:
        os.kill(process_id, 0)
    except ProcessLookupError:
        return False
    return True


def test_the_time_limit_stops_the_tests_worker_processes_too(
    script, tmp_path, monkeypatch
):
    """A worker that went on would take the next core version's processor time."""

    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_one.py").touch()
    (tmp_path / "tests" / script.APPROVAL_LIST).write_text("test_one.py\n")
    worker = tmp_path / "worker"
    run_command_for_real = subprocess.run

    def run(command, **options):
        if command[0] != "uv":
            return run_command_for_real(command, **options)
        if command[1] == "venv":
            python = Path(command[-1]) / "bin" / "python"
            python.parent.mkdir(parents=True)
            python.write_text(STAND_IN_PYTHON.format(package=tmp_path, worker=worker))
            python.chmod(0o755)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(script.subprocess, "run", run)
    monkeypatch.setattr(script, "TESTS_TIMEOUT_SECONDS", 3)

    result = script.run_approval_tests("3.49.46", "3.15.0")

    assert result["reason"] == "the tests did not finish in time"
    process_id = int(worker.read_text())
    give_up = time.monotonic() + 5
    while is_running(process_id) and time.monotonic() < give_up:
        time.sleep(0.1)
    still_running = is_running(process_id)
    if still_running:
        os.kill(process_id, 9)
    assert not still_running


def test_a_missing_approval_test_is_an_error(script, tmp_path):
    (tmp_path / script.APPROVAL_LIST).write_text("test_one.py\n")
    with pytest.raises(ValueError, match="test_one.py"):
        script.approval_tests(tmp_path)


# ── The commands the workflow runs ────────────────────────────────────────


def run_command(script, tmp_path, monkeypatch, arguments, bundle=None):
    bundle_path = tmp_path / "manifest.json"
    bundle_path.write_text(json.dumps(bundle or make_bundle(**PINS)))
    shared = script.compatibility_workflow
    monkeypatch.setattr(shared, "BUNDLE_PATH", bundle_path)
    monkeypatch.setattr(shared, "pull_request_exists", lambda *arguments: False)
    monkeypatch.setattr(shared, "pull_request_is_open", lambda *arguments: True)
    monkeypatch.setattr(shared, "remote_branch_exists", lambda branch: False)
    monkeypatch.setattr(shared, "newest_pypi_version", lambda name: RELEASES[name][0])
    monkeypatch.setattr(script, "releases_since", lambda name, pinned: RELEASES[name])
    monkeypatch.setattr(
        script,
        "core_requirements",
        lambda name, version: [f"policyengine-core{REQUIREMENTS[version]}"],
    )
    output = tmp_path / "github_output"
    output.unlink(missing_ok=True)
    exit_code = script.main([*arguments, "--github-output", str(output)])
    return exit_code, (
        dict(line.split("=", 1) for line in output.read_text().splitlines())
        if output.exists()
        else {}
    )


def candidates_command(*arguments):
    return ["candidates", "--repository", "PolicyEngine/policyengine.py", *arguments]


def test_a_scheduled_run_lists_the_core_versions_to_try(script, tmp_path, monkeypatch):
    exit_code, outputs = run_command(
        script, tmp_path, monkeypatch, candidates_command("--check", "combined")
    )

    assert exit_code == 0
    assert outputs["any"] == "true"
    assert len(json.loads(outputs["planned"])["candidates"]) == 5


def test_a_failed_lookup_fails_the_job_that_can_repeat_it(
    script, tmp_path, monkeypatch
):
    """ "Re-run failed jobs" repeats only failed jobs, and gives the others'
    stored outputs to them."""

    def core_requirements(name, version):
        return [f"policyengine-core{REQUIREMENTS[version]}"]

    def pull_request_exists(*arguments):
        raise OSError("GitHub did not answer")

    bundle_path = tmp_path / "manifest.json"
    bundle_path.write_text(json.dumps(make_bundle(**PINS)))
    shared = script.compatibility_workflow
    monkeypatch.setattr(shared, "BUNDLE_PATH", bundle_path)
    monkeypatch.setattr(shared, "pull_request_exists", pull_request_exists)
    monkeypatch.setattr(script, "releases_since", lambda name, pinned: RELEASES[name])
    monkeypatch.setattr(script, "core_requirements", core_requirements)
    output = tmp_path / "github_output"

    exit_code = script.main(
        candidates_command("--check", "combined", "--github-output", str(output))
    )

    assert exit_code == 1
    # Still written, for the plan job, which plans the model checks.
    outputs = dict(line.split("=", 1) for line in output.read_text().splitlines())
    assert outputs["any"] == "false"
    assert json.loads(outputs["planned"])["otherwise"]["action"] == "error"


def test_a_run_on_another_branch_certifies_on_that_branch(
    script, tmp_path, monkeypatch
):
    _, outputs = run_command(
        script,
        tmp_path,
        monkeypatch,
        candidates_command("--check", "combined", "--ref", "refs/heads/move-pins"),
    )

    for entry in json.loads(outputs["planned"])["candidates"]:
        assert entry["branch"] == "move-pins"
        assert entry["opens_pull_request"] is False


def run_approvals(script, tmp_path, monkeypatch, results, **options):
    """The core versions the run command tests, and the results it writes."""

    tried = []

    def run_approval_tests(core_version, uk_model_version):
        assert uk_model_version == "3.15.0"
        tried.append(core_version)
        return results[len(tried) - 1]

    monkeypatch.setattr(script, "run_approval_tests", run_approval_tests)
    for name, value in options.items():
        monkeypatch.setattr(script, name, value)
    output = tmp_path / "approvals.json"
    planned = json.dumps(list_candidates(script))
    assert script.main(["run", "--planned", planned, "--output", str(output)]) == 0
    return tried, json.loads(output.read_text())


def test_the_tests_run_from_the_newest_core_down_to_the_first_that_passes(
    script, tmp_path, monkeypatch
):
    results = [refused("a"), refused("a"), approved()]

    tried, written = run_approvals(script, tmp_path, monkeypatch, results)

    assert tried == ["3.49.47", "3.49.46", "3.49.45"]
    assert written == results


def test_no_core_is_started_after_the_time_limit(script, tmp_path, monkeypatch):
    tried, written = run_approvals(
        script,
        tmp_path,
        monkeypatch,
        [refused("a")] * 5,
        APPROVAL_TIME_LIMIT_SECONDS=-1,
    )

    # The newest is always tried.
    assert tried == ["3.49.47"]
    assert written == [refused("a")]


def test_a_hand_run_tests_only_the_versions_it_names(script, tmp_path, monkeypatch):
    exit_code, outputs = run_command(
        script,
        tmp_path,
        monkeypatch,
        candidates_command(
            "--check",
            "core",
            "--core-version",
            "3.49.25",
            "--uk-model-version",
            "3.12.3",
        ),
    )

    assert exit_code == 0
    (entry,) = json.loads(outputs["planned"])["candidates"]
    assert versions_of(entry) == ("3.49.25", "2.230.2", "3.12.3")


def test_a_model_check_needs_no_approval(script, tmp_path, monkeypatch):
    _, outputs = run_command(
        script, tmp_path, monkeypatch, candidates_command("--check", "models")
    )

    assert outputs["any"] == "false"


def test_the_choice_reaches_the_plan(script, tmp_path, monkeypatch):
    _, listed = run_command(
        script, tmp_path, monkeypatch, candidates_command("--check", "combined")
    )
    exit_code, chosen = run_command(
        script,
        tmp_path,
        monkeypatch,
        ["choose", "--planned", listed["planned"]]
        + ["--results", json.dumps([refused("a"), approved()])],
    )
    assert exit_code == 0
    assert chosen["unapproved"] == ""

    exit_code, planned = plan(script, tmp_path, monkeypatch, chosen["core_entry"])

    assert exit_code == 0
    assert planned["core_any"] == "true"
    assert planned["any"] == "false"
    assert planned["unplanned"] == ""
    assert versions_of(json.loads(planned["core_entry"])) == (
        "3.49.46",
        "2.247.2",
        "3.15.0",
    )
    builds = json.loads(planned["build_checks"])
    assert {build["core_version"] for build in builds} == {"3.49.46"}
    assert len(builds) == 4


def plan(script, tmp_path, monkeypatch, core_entry, *arguments):
    output = tmp_path / "plan_output"
    output.unlink(missing_ok=True)
    exit_code = script.compatibility_workflow.main(
        ["plan", "--check", "combined", "--core-entry", core_entry]
        + ["--repository", "PolicyEngine/policyengine.py"]
        + ["--github-output", str(output), *arguments]
    )
    return exit_code, (
        dict(line.split("=", 1) for line in output.read_text().splitlines())
        if output.exists()
        else {}
    )


def test_a_failed_candidates_job_fails_the_plan(script, tmp_path, monkeypatch):
    exit_code, chosen = run_command(
        script, tmp_path, monkeypatch, ["choose", "--planned", "", "--results", ""]
    )
    assert exit_code == 0

    _, planned = plan(script, tmp_path, monkeypatch, chosen["core_entry"])
    assert planned["unplanned"] == "core"
    assert planned["core_any"] == "false"


def test_an_unapproved_core_is_not_certified(script, tmp_path, monkeypatch):
    planned = list_candidates(script)
    entry, _ = script.choose(planned, [])

    _, outputs = plan(script, tmp_path, monkeypatch, json.dumps(entry))
    assert outputs["core_any"] == "false"
    assert json.loads(outputs["build_checks"]) == []


def test_a_combined_check_covers_both_countries(script, tmp_path, monkeypatch, capsys):
    exit_code, _ = plan(script, tmp_path, monkeypatch, "null", "--country", "us")
    assert exit_code == 2
    assert "both countries" in capsys.readouterr().err


def test_the_pull_request_says_what_was_held_back_and_why(script):
    shared = script.compatibility_workflow
    planned = list_candidates(script)
    chosen, _ = script.choose(
        planned, [refused("test_subsample.py::test_a")] * 2 + [approved()]
    )
    body = shared.core_pull_request_body(chosen, {"us": "US body", "uk": "UK body"})

    assert "419 core approval tests" in body
    assert "| 3.49.47 |" in body and "| 3.49.46 |" in body
    assert "test_subsample.py::test_a" in body
    without = {key: value for key, value in chosen.items() if key != "approval"}
    assert "approval" not in shared.core_pull_request_body(
        without, {"us": "US body", "uk": "UK body"}
    )


# ── The workflow ──────────────────────────────────────────────────────────


def test_the_approval_jobs_run_before_the_plan(script):
    jobs = workflow()["jobs"]
    candidates, approve, planning = (
        jobs["candidates"],
        jobs["approve-core"],
        jobs["plan"],
    )

    assert approve["needs"] == "candidates"
    assert approve["if"] == "${{ needs.candidates.outputs.any == 'true' }}"
    assert approve["outputs"] == {"results": "${{ steps.approve.outputs.results }}"}
    # Longer than the script's own limit plus one more core version, so that it
    # stops by itself and still writes its results.
    last_start = script.APPROVAL_TIME_LIMIT_SECONDS
    one_core = script.INSTALL_TIMEOUT_SECONDS + script.TESTS_TIMEOUT_SECONDS
    assert approve["timeout-minutes"] * 60 > last_start + one_core
    assert planning["needs"] == ["candidates", "approve-core"]
    # Also when an approval job failed, or none was needed.
    assert planning["if"] == "${{ !cancelled() }}"
    choose = step_named(planning, "Choose the core version that passed")
    assert choose["env"]["RESULTS"] == "${{ needs.approve-core.outputs.results }}"
    assert '--results "$RESULTS"' in choose["run"]
    assert '--planned "$PLANNED"' in choose["run"]
    plan_step = step_running(planning, "scripts/compatibility_workflow.py plan")
    assert plan_step["env"]["CORE_ENTRY"] == ("${{ steps.choose.outputs.core_entry }}")
    assert '--core-entry "$CORE_ENTRY"' in plan_step["run"]
    assert candidates["permissions"] == planning["permissions"]


def test_the_approval_jobs_hold_no_secret_and_no_token_that_can_write():
    approve = workflow()["jobs"]["approve-core"]

    assert approve["permissions"] == {"contents": "read"}
    assert "secrets." not in json.dumps(approve)
    checkout = approve["steps"][0]
    assert checkout["with"]["persist-credentials"] is False
    # Jobs that hold secrets restore the cache that a job without this saves.
    (setup_uv,) = (step for step in approve["steps"] if "setup-uv" in str(step))
    assert setup_uv["with"]["enable-cache"] is False


def test_a_core_that_nothing_approves_is_reported_and_fails_the_run(script):
    jobs = workflow()["jobs"]
    job = jobs["report-unapproved-core"]

    assert jobs["plan"]["outputs"]["core_unapproved"] == (
        "${{ steps.choose.outputs.unapproved }}"
    )
    assert job["needs"] == "plan"
    assert job["if"] == (
        "${{ !cancelled() && needs.plan.outputs.core_unapproved != '' }}"
    )
    assert job["permissions"] == {"contents": "read", "issues": "write"}
    report = step_running(job, "compatibility_workflow.py report")
    assert "--outcome failed" in report["run"]
    assert '--failed-step "$UNAPPROVED"' in report["run"]
    assert report["run"].rstrip().endswith("exit 1")


def test_both_planning_commands_get_the_same_inputs():
    jobs = workflow()["jobs"]
    listing = step_running(jobs["candidates"], "scripts/core_approval.py candidates")
    planning = step_running(jobs["plan"], "scripts/compatibility_workflow.py plan")

    for name, value in listing["env"].items():
        assert planning["env"][name] == value
    for option in (
        "--check",
        "--country",
        "--model-version",
        "--core-version",
        "--us-model-version",
        "--uk-model-version",
        "--ref",
        "--ref-protected",
    ):
        assert f"{option} " in listing["run"] and f"{option} " in planning["run"]
