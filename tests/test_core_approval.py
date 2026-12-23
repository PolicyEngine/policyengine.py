"""Choosing the policyengine-core version that a recertification moves to.

``scripts/core_approval.py`` lists the core versions to try, each with the
newest policyengine-us and policyengine-uk releases that accept it, runs
policyengine-uk's own core approval tests on each, and chooses the first that
passes. No test here calls GitHub or PyPI, or installs a package.
"""

from __future__ import annotations

import importlib.util
import json
import sys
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


def test_each_core_version_is_tried_with_the_newest_releases_that_accept_it(script):
    planned = list_candidates(script)

    assert [versions_of(entry) for entry in planned["candidates"]] == [
        ("3.49.47", "2.247.2", "3.15.0"),
        ("3.49.46", "2.247.2", "3.15.0"),
        ("3.49.45", "2.247.2", "3.15.0"),
        # The newest core below what the newest US release needs.
        ("3.49.27", "2.238.19", "3.15.0"),
        # The pinned core always comes last, with releases it can still take.
        ("3.49.22", "2.238.19", "3.15.0"),
    ]
    assert planned["otherwise"] is None
    first = planned["candidates"][0]
    assert first["action"] == "check"
    assert first["branch"].startswith("certify/core/policyengine-core-3.49.47/")
    assert first["countries"]["us"]["pinned_model_version"] == "2.230.2"


def test_there_are_never_more_candidates_than_the_workflow_has_outputs(script):
    cores = [f"3.50.{patch}" for patch in range(20, 0, -1)] + ["3.49.22"]
    us_releases = [f"2.{240 + index}.0" for index in range(20, 0, -1)] + ["2.230.2"]
    requirements = {
        release: f">={core}" for release, core in zip(us_releases, cores, strict=True)
    } | {"3.11.1": ">=3.49.22"}
    planned = script.combined_candidates(
        make_bundle(**PINS),
        releases_since=lambda package, pinned: {
            "policyengine-core": cores,
            "policyengine-us": us_releases,
            "policyengine-uk": ["3.11.1"],
        }[package],
        core_requirements=lambda package, version: [
            f"policyengine-core{requirements[version]}"
        ],
        pull_request_exists=lambda branch: False,
        branch_exists=lambda branch: False,
    )

    tried = [entry["core_version"] for entry in planned["candidates"]]
    assert len(tried) == script.MAX_CANDIDATES - 1
    assert tried == cores[: script.MAX_CANDIDATES - 1]
    # The pinned combination is what the bundle already has.
    assert planned["otherwise"]["reason"] == "already_pinned"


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


def test_an_older_combination_is_chosen_when_newer_ones_fail(script):
    planned = list_candidates(script)
    failure = refused("test_subsample.py::test_a", "test_uc_first_reclaim.py::test_b")
    # The second job never finished.
    chosen, unapproved = script.choose(
        planned, [failure, None, failure, failure, approved()]
    )

    assert versions_of(chosen) == ("3.49.22", "2.238.19", "3.15.0")
    held_back = chosen["approval"]["held_back"]
    assert [held["core_version"] for held in held_back] == [
        "3.49.47",
        "3.49.46",
        "3.49.45",
        "3.49.27",
    ]
    assert "test_subsample.py::test_a" in held_back[0]["why"]
    assert "did not finish" in held_back[1]["why"]
    assert unapproved == ""


def test_no_passing_combination_is_a_failure_that_names_the_tests(script):
    planned = list_candidates(script)
    chosen, unapproved = script.choose(
        planned, [refused("test_subsample.py::test_a")] * 5
    )

    assert chosen["action"] == "unapproved"
    assert versions_of(chosen) == ("3.49.47", "2.247.2", "3.15.0")
    assert "3.49.47" in unapproved and "3.49.22" in unapproved
    assert "test_subsample.py::test_a" in unapproved
    assert "\n" not in unapproved


def test_an_older_combination_with_a_pull_request_is_not_a_failure(script):
    third = list_candidates(script)["candidates"][2]["branch"]
    planned = list_candidates(
        script, pull_request_exists=lambda branch: branch == third
    )
    chosen, unapproved = script.choose(planned, [refused("a"), refused("b")])

    assert chosen["action"] == "skip"
    assert chosen["reason"] == "pull_request_exists"
    assert unapproved == ""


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


def test_an_earlier_release_without_a_list_runs_the_files_it_should_name(
    script, tmp_path
):
    (tmp_path / "code_health").mkdir()
    for name in script.UNLISTED_APPROVAL_TESTS:
        (tmp_path / name).touch()
    assert script.approval_tests(tmp_path) == [
        tmp_path / name for name in script.UNLISTED_APPROVAL_TESTS
    ]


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


def test_a_scheduled_run_lists_combinations_as_jobs(script, tmp_path, monkeypatch):
    exit_code, outputs = run_command(
        script, tmp_path, monkeypatch, candidates_command("--check", "combined")
    )

    assert exit_code == 0
    jobs = json.loads(outputs["jobs"])
    assert outputs["any"] == "true"
    assert [job["result"] for job in jobs] == [
        f"approval_{index}" for index in range(5)
    ]
    assert jobs[0]["core_version"] == "3.49.47"
    assert jobs[0]["uk_model_version"] == "3.15.0"
    assert len(json.loads(outputs["planned"])["candidates"]) == 5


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
    assert json.loads(outputs["jobs"]) == []


def test_the_choice_reaches_the_plan(script, tmp_path, monkeypatch):
    _, listed = run_command(
        script, tmp_path, monkeypatch, candidates_command("--check", "combined")
    )
    exit_code, chosen = run_command(
        script,
        tmp_path,
        monkeypatch,
        ["choose", "--planned", listed["planned"]]
        + ["--result", ""]
        + ["--result", json.dumps(refused("a"))] * 3
        + ["--result", json.dumps(approved())]
        + ["--result", ""] * 3,
    )
    assert exit_code == 0
    assert chosen["unapproved"] == ""

    exit_code, planned = plan(script, tmp_path, monkeypatch, chosen["core_entry"])

    assert exit_code == 0
    assert planned["core_any"] == "true"
    assert planned["any"] == "false"
    assert planned["unplanned"] == ""
    assert versions_of(json.loads(planned["core_entry"])) == (
        "3.49.22",
        "2.238.19",
        "3.15.0",
    )
    builds = json.loads(planned["build_checks"])
    assert {build["core_version"] for build in builds} == {"3.49.22"}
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
        script, tmp_path, monkeypatch, ["choose", "--planned", ""]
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
        planned, [refused("test_subsample.py::test_a")] * 4 + [approved()]
    )
    body = shared.core_pull_request_body(chosen, {"us": "US body", "uk": "UK body"})

    assert "419 core approval tests" in body
    assert "3.49.47" in body and "2.247.2" in body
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
    assert approve["strategy"]["fail-fast"] is False
    assert approve["strategy"]["matrix"]["include"] == (
        "${{ fromJSON(needs.candidates.outputs.jobs) }}"
    )
    assert planning["needs"] == ["candidates", "approve-core"]
    # Also when an approval job failed, or none was needed.
    assert planning["if"] == "${{ !cancelled() }}"
    results = {f"approval_{index}" for index in range(script.MAX_CANDIDATES)}
    assert set(approve["outputs"]) == results
    choose = step_named(planning, "Choose the core version that passed")
    for index in range(script.MAX_CANDIDATES):
        assert choose["env"][f"APPROVAL_{index}"] == (
            f"${{{{ needs.approve-core.outputs.approval_{index} }}}}"
        )
        assert f'--result "$APPROVAL_{index}"' in choose["run"]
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
