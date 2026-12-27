#!/usr/bin/env python3
"""Choose the policyengine-core version a recertification moves to.

``.github/workflows/check-model-compatibility.yaml`` runs these commands
before it checks any data build:

``candidates``
    List the core versions to try, newest first. A scheduled run (``--check
    combined``) takes the newest ``policyengine-us`` and ``policyengine-uk``
    releases and every core version both accept. A core check started by hand
    has one core version, with the country versions it names. A model check has
    none.

``run``
    Install each core version in turn from PyPI, with ``policyengine-uk``, and
    run the tests that ``policyengine-uk`` ships to show that a core version
    works with it. Stop at the first that passes. Write the results as JSON.
    Failing tests are a result, not an error. ``policyengine-us`` has no such
    tests.

``choose``
    Take the core version that passed, as the ``core_entry`` that
    ``compatibility_workflow.py plan --core-entry`` checks and certifies. When
    none passed, say why in the ``unapproved`` output.

``candidates`` and ``choose`` read only the bundle manifest, PyPI and GitHub, so
they run without installing .py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import compatibility_workflow
from compatibility_workflow import CORE_PACKAGE, COUNTRIES

#: How many failing tests a result names.
NAMED_FAILURES = 5
INSTALL_TIMEOUT_SECONDS = 600
TESTS_TIMEOUT_SECONDS = 1200
#: No core version is started this long after the first, so that the job ends
#: with its results before GitHub stops it after six hours.
APPROVAL_TIME_LIMIT_SECONDS = 5 * 60 * 60
#: How many core versions a scheduled run lists. One takes about six minutes, so
#: more would not fit in that time. The list also has to fit in one environment
#: variable, which Linux limits to 128 KiB; 50 entries take about 47 KB.
MOST_CANDIDATES = 50

#: policyengine-uk's list of test files, below its ``tests`` directory.
APPROVAL_LIST = "core_approval_tests.txt"

#: Why the entry that ends the list proposes no version that a person can merge.
NOT_PROPOSED = {
    "already_pinned": "already pinned",
    "pull_request_exists": "its pull request is closed",
    "branch_exists": "its branch has no pull request",
}

_REQUIREMENT = re.compile(r"([A-Za-z0-9._-]*[A-Za-z0-9])\s*\(?([^;()]*)\)?\s*(;.*)?")
_CLAUSE = re.compile(r"(~=|==|!=|<=|>=|<|>)\s*([0-9]+(?:\.[0-9]+)*)")


# ── Which versions to try ─────────────────────────────────────────────────


def version_key(version: str) -> tuple[int, ...]:
    """Sorts plain release numbers; 3.49 and 3.49.0 are the same version."""

    parts = [int(part) for part in version.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def _clause_accepts(operator: str, bound: str, version: str) -> bool:
    given, limit = version_key(version), version_key(bound)
    if operator == "~=":
        prefix = [int(part) for part in bound.split(".")][:-1]
        parts = [int(part) for part in version.split(".")]
        return given >= limit and parts[: len(prefix)] == prefix
    return {
        "==": given == limit,
        "!=": given != limit,
        "<=": given <= limit,
        ">=": given >= limit,
        "<": given < limit,
        ">": given > limit,
    }[operator]


def accepts_core(requirements: Sequence[str], version: str) -> bool:
    """Whether a release with these ``requires_dist`` entries accepts the core
    version. A form this cannot read is an error, never a guess."""

    for requirement in requirements:
        match = _REQUIREMENT.fullmatch(requirement.strip())
        if match is None:
            if requirement.startswith(CORE_PACKAGE):
                raise ValueError(f"Cannot read the requirement {requirement!r}.")
            continue
        name, clauses, marker = match.groups()
        if re.sub(r"[-_.]+", "-", name).lower() != CORE_PACKAGE:
            continue
        if marker and "extra" in marker:
            continue
        for clause in filter(None, (part.strip() for part in clauses.split(","))):
            parsed = _CLAUSE.fullmatch(clause)
            if parsed is None:
                raise ValueError(f"Cannot read the requirement {requirement!r}.")
            if not _clause_accepts(*parsed.groups(), version):
                return False
    return True


def _pypi(path: str) -> dict[str, Any]:
    with urllib.request.urlopen(
        f"https://pypi.org/pypi/{path}/json",
        timeout=compatibility_workflow.PYPI_TIMEOUT_SECONDS,
    ) as response:
        return json.load(response)


def releases_since(package: str, pinned: str) -> list[str]:
    """``package``'s releases from the pinned one up, newest first, without
    pre-releases, yanked releases and releases that have no files."""

    return sorted(
        (
            version
            for version, files in _pypi(package)["releases"].items()
            if re.fullmatch(r"[0-9]+(\.[0-9]+)*", version)
            and any(not file["yanked"] for file in files)
            and version_key(version) >= version_key(pinned)
        ),
        key=version_key,
        reverse=True,
    )


def core_requirements(package: str, version: str) -> list[str]:
    return _pypi(f"{package}/{version}")["info"]["requires_dist"] or []


def planned_run(
    candidates: Sequence[Mapping[str, Any]],
    *,
    otherwise: Optional[Mapping[str, Any]] = None,
    proposed: bool = False,
    unlisted: Sequence[str] = (),
) -> dict[str, Any]:
    """The ``candidates`` command's ``planned`` output, which ``run`` and
    ``choose`` read. ``combined_candidates`` says what each part holds."""

    return {
        "candidates": list(candidates),
        "otherwise": otherwise,
        "proposed": proposed,
        "unlisted": list(unlisted),
    }


def combined_candidates(
    bundle: Mapping[str, Any],
    *,
    releases_since: Callable[[str, str], Sequence[str]],
    core_requirements: Callable[[str, str], Sequence[str]],
    pull_request_exists: Callable[[str], bool],
    branch_exists: Callable[[str], bool],
    pull_request_is_open: Callable[[str], bool],
    target_branch: Optional[str] = None,
) -> dict[str, Any]:
    """The core versions a scheduled run tries, newest first, each a core check
    entry with the newest release of both country packages.

    ``candidates`` stops before the first entry that needs no check: the
    pinned versions, or a pull request or branch that already exists for it.
    That one is ``otherwise``, and ``proposed`` says whether it has an open pull
    request, so that nothing is wrong when no newer core passes.
    ``unlisted`` names the older core versions left off the list, which are not
    tried: those after the first ``MOST_CANDIDATES``, from a failed lookup on, or
    after ``otherwise``.
    """

    def listed(package: str) -> Sequence[str]:
        return releases_since(package, bundle["packages"][package]["version"])

    model_versions = {}
    requirements = []
    for country in COUNTRIES:
        package = bundle["countries"][country]["model_package"]
        model_versions[country] = listed(package)[0]
        requirements += core_requirements(package, model_versions[country])

    core_versions = [
        version
        for version in listed(CORE_PACKAGE)
        if accepts_core(requirements, version)
    ]

    def planned_entry(core_version: str) -> dict[str, Any]:
        return compatibility_workflow.plan_core(
            bundle,
            core_version=core_version,
            model_versions=model_versions,
            newest_version=compatibility_workflow.newest_pypi_version,
            pull_request_exists=pull_request_exists,
            branch_exists=branch_exists,
            target_branch=target_branch,
        )

    if not core_versions:
        entry = planned_entry(listed(CORE_PACKAGE)[0])
        if entry["action"] != "error":
            reason = (
                f"no {CORE_PACKAGE} release since the pinned one is accepted by "
                f"both policyengine-us {model_versions['us']} and policyengine-uk "
                f"{model_versions['uk']}"
            )
            entry |= {"action": "unapproved", "reason": reason}
        return planned_run([], otherwise=entry)

    candidates: list[dict[str, Any]] = []
    for position, core_version in enumerate(core_versions[:MOST_CANDIDATES]):
        entry = planned_entry(core_version)
        if entry["action"] == "check":
            candidates.append(entry)
            continue
        if not candidates:
            return planned_run([], otherwise=entry)
        proposed = False
        failure = entry["reason"] if entry["action"] == "error" else None
        if entry["reason"] == "pull_request_exists":
            try:
                proposed = pull_request_is_open(entry["branch"])
            except (OSError, subprocess.SubprocessError) as error:
                failure = f"{type(error).__name__}: {error}"
        if failure:
            print(f"::warning::The list ends at core {core_version}: {failure}")
            return planned_run(candidates, unlisted=core_versions[position:])
        return planned_run(
            candidates,
            otherwise=entry,
            proposed=proposed,
            unlisted=core_versions[position + 1 :],
        )
    return planned_run(candidates, unlisted=core_versions[MOST_CANDIDATES:])


# ── Which core version is certified ───────────────────────────────────────


def _model_versions(entry: Mapping[str, Any]) -> dict[str, str]:
    return {
        country: entry["countries"][country]["model_version"] for country in COUNTRIES
    }


def _why_not(result: Mapping[str, Any]) -> str:
    if not result["failed"]:
        return result["reason"]
    return f"{result['reason']}: {', '.join(result['failed'])}"


def choose(
    planned: Mapping[str, Any], results: Sequence[Mapping[str, Any]]
) -> tuple[Optional[dict[str, Any]], str]:
    """The entry to certify, and why there is none.

    ``results`` holds the results of the first candidates, in order, up to the
    one that passed. It is shorter when the job stopped or ran out of time. The
    chosen entry's ``approval`` records the newer core versions that failed.
    """

    candidates = planned["candidates"]
    held_back = []
    for entry, result in zip(candidates, results):
        if result["passed"]:
            approval = {"tests": result["tests"], "held_back": held_back}
            return {**entry, "approval": approval}, ""
        held_back.append(
            {"core_version": entry["core_version"], "why": _why_not(result)}
        )

    without_result = [entry["core_version"] for entry in candidates[len(results) :]]
    otherwise = planned["otherwise"]
    if not candidates:
        no_common_core = otherwise is not None and otherwise["action"] == "unapproved"
        return otherwise, otherwise["reason"] if no_common_core else ""
    if planned["proposed"] and not without_result:
        return otherwise, ""
    versions = _model_versions(candidates[0])
    reasons = [f"core {held['core_version']}: {held['why']}" for held in held_back]
    if otherwise is not None:
        why = NOT_PROPOSED[otherwise["reason"]]
        if planned["proposed"]:
            why = "it has an open pull request"
        reasons.append(f"core {otherwise['core_version']}: {why}")
    not_tried = without_result + planned["unlisted"]
    if not_tried:
        reasons.append(f"not tried: {', '.join(not_tried)}")
    unapproved = (
        f"core approval tests, with policyengine-us {versions['us']} and "
        f"policyengine-uk {versions['uk']}. {'; '.join(reasons)}"
    )
    entry = {**candidates[0], "action": "unapproved", "reason": None}
    return entry, " ".join(unapproved.split())


# ── Running the approval tests ────────────────────────────────────────────


def approval_tests(tests_directory: Path) -> list[Path]:
    """The test files policyengine-uk lists."""

    listing = (tests_directory / APPROVAL_LIST).read_text()
    names = [name.strip() for name in listing.splitlines() if name.strip()]
    missing = [name for name in names if not (tests_directory / name).is_file()]
    if missing or not names:
        raise ValueError(
            f"policyengine-uk does not have its core approval tests: {missing or names}."
        )
    return [tests_directory / name for name in names]


def _refusal(reason: str) -> dict[str, Any]:
    return {"passed": False, "tests": 0, "failed": [], "reason": reason}


def read_result(exit_code: int, report: Path) -> dict[str, Any]:
    """The result of a pytest run, from its exit code and JUnit report."""

    if not report.is_file():
        return _refusal(f"pytest exited with {exit_code} and wrote no report")
    try:
        cases = list(ElementTree.parse(report).iter("testcase"))
    except ElementTree.ParseError:
        return _refusal(f"pytest exited with {exit_code} and left an unfinished report")
    failed = [
        f"{case.get('classname')}::{case.get('name')}"
        for case in cases
        if case.find("failure") is not None or case.find("error") is not None
    ]
    # An expected failure is reported as skipped.
    skipped = sum(case.find("skipped") is not None for case in cases)
    passed = len(cases) - len(failed) - skipped
    if failed:
        reason = f"{len(failed)} test{'' if len(failed) == 1 else 's'} failed"
    elif exit_code != 0:
        reason = f"pytest exited with {exit_code}"
    elif not passed:
        reason = "no test passed"
    else:
        reason = ""
    return {
        "passed": not reason,
        "tests": passed,
        "failed": failed[:NAMED_FAILURES],
        "reason": reason,
    }


def _run_tests(command: Sequence[str], directory: Path) -> int:
    """Run pytest and return its exit code. At the time limit, stop its worker
    processes too: they would slow the next core version's tests."""

    process = subprocess.Popen(command, cwd=directory, start_new_session=True)
    try:
        return process.wait(timeout=TESTS_TIMEOUT_SECONDS)
    except BaseException:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait()
        raise


def run_approval_tests(core_version: str, uk_model_version: str) -> dict[str, Any]:
    """Install the two packages in a new environment and run the tests there.

    The other dependencies are the newest PyPI has, as for someone installing
    the packages today. The tests run from an empty directory, so nothing in
    this checkout is imported.
    """

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        root = Path(directory)
        python = root / "venv" / "bin" / "python"
        installs = [
            ["uv", "venv", "--quiet", str(root / "venv")],
            ["uv", "pip", "install", "--quiet", "--python", str(python)]
            + [f"{CORE_PACKAGE}=={core_version}"]
            + [f"policyengine-uk=={uk_model_version}"]
            + ["pytest", "pytest-xdist", "hypothesis"],
        ]
        for command in installs:
            try:
                subprocess.run(command, check=True, timeout=INSTALL_TIMEOUT_SECONDS)
            except subprocess.SubprocessError:
                return _refusal("the packages could not be installed")
        work = root / "work"
        work.mkdir()
        located = subprocess.run(
            [str(python), "-c"]
            + ["import policyengine_uk as package; print(package.__path__[0])"],
            capture_output=True,
            text=True,
            cwd=work,
        )
        if located.returncode != 0:
            print(located.stderr, file=sys.stderr)
            return _refusal("policyengine_uk could not be imported")
        package = Path(located.stdout.split()[-1])
        if not (package / "tests" / APPROVAL_LIST).is_file():
            return _refusal(
                f"policyengine-uk {uk_model_version} has no tests/{APPROVAL_LIST}"
            )
        try:
            test_files = approval_tests(package / "tests")
        except ValueError as error:
            return _refusal(str(error))
        # An empty configuration, so pytest looks for no other.
        configuration = work / "pytest.ini"
        configuration.write_text("[pytest]\n")
        report = work / "junit.xml"
        try:
            exit_code = _run_tests(
                [str(python), "-m", "pytest"]
                + [str(path) for path in test_files]
                + ["-c", str(configuration), "--rootdir", str(package.parent)]
                + ["-p", "no:cacheprovider", "-o", "xfail_strict=true"]
                + ["-n", "4", "--dist", "worksteal", "--junitxml", str(report)],
                work,
            )
        except subprocess.TimeoutExpired:
            return _refusal("the tests did not finish in time")
        return read_result(exit_code, report)


# ── Command line ──────────────────────────────────────────────────────────


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _plan(args: argparse.Namespace) -> dict[str, Any]:
    target_branch, model_versions = compatibility_workflow.checked_plan_options(args)
    if args.check == "models":
        return planned_run([])
    bundle = json.loads(Path(compatibility_workflow.BUNDLE_PATH).read_text())
    lookups = {
        "pull_request_exists": lambda branch: (
            compatibility_workflow.pull_request_exists(args.repository, branch)
        ),
        "branch_exists": compatibility_workflow.remote_branch_exists,
        "target_branch": target_branch,
    }
    if args.check == "combined":
        return combined_candidates(
            bundle,
            releases_since=releases_since,
            core_requirements=core_requirements,
            pull_request_is_open=lambda branch: (
                compatibility_workflow.pull_request_is_open(args.repository, branch)
            ),
            **lookups,
        )
    entry = compatibility_workflow.plan_core(
        bundle,
        core_version=args.core_version or None,
        model_versions=model_versions,
        newest_version=compatibility_workflow.newest_pypi_version,
        **lookups,
    )
    if entry["action"] == "check":
        return planned_run([entry])
    return planned_run([], otherwise=entry)


def _cmd_candidates(args: argparse.Namespace) -> int:
    planned = _plan(args)
    candidates = planned["candidates"]
    compatibility_workflow.write_outputs(
        args.github_output,
        {"planned": _compact(planned), "any": "true" if candidates else "false"},
    )
    if candidates:
        versions = _model_versions(candidates[0])
        cores = ", ".join(entry["core_version"] for entry in candidates)
        compatibility_workflow.write_summary(
            f"Core versions to try with policyengine-us {versions['us']} and "
            f"policyengine-uk {versions['uk']}, newest first: {cores}\n\n"
        )
    otherwise = planned["otherwise"]
    if otherwise is not None and otherwise["action"] == "error":
        # Fail this job, so that "Re-run failed jobs" repeats the lookup.
        print(f"::error::Could not list the core versions: {otherwise['reason']}")
        return 1
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    results: list[dict[str, Any]] = []
    started = time.monotonic()
    for entry in json.loads(args.planned)["candidates"]:
        if results and time.monotonic() - started > APPROVAL_TIME_LIMIT_SECONDS:
            break
        core_version = entry["core_version"]
        uk_model_version = _model_versions(entry)["uk"]
        print(
            f"Testing core {core_version} with policyengine-uk {uk_model_version}",
            flush=True,
        )
        result = run_approval_tests(core_version, uk_model_version)
        results.append(result)
        if result["passed"]:
            break
        print(
            f"::warning::policyengine-core {core_version} is not approved for "
            f"policyengine-uk {uk_model_version}: {_why_not(result)}",
            flush=True,
        )
    Path(args.output).write_text(_compact(results) + "\n")
    return 0


def _cmd_choose(args: argparse.Namespace) -> int:
    if args.planned:
        results = json.loads(args.results) if args.results else []
        entry, unapproved = choose(json.loads(args.planned), results)
    else:
        # The plan command names it, and the plan job fails.
        entry, unapproved = (
            {
                "kind": "core",
                "action": "error",
                "reason": "the job that lists the core versions to try failed",
            },
            "",
        )
    compatibility_workflow.write_outputs(
        args.github_output, {"core_entry": _compact(entry), "unapproved": unapproved}
    )
    if unapproved:
        print(f"::error::No core version was approved: {unapproved}")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    candidates = commands.add_parser("candidates", help="List the core versions to try")
    compatibility_workflow.add_plan_options(candidates)
    candidates.set_defaults(handler=_cmd_candidates)

    run = commands.add_parser("run", help="Run the approval tests until one passes")
    run.add_argument(
        "--planned", required=True, help="The candidates command's planned output"
    )
    run.add_argument("--output", required=True, help="Write the results to this file")
    run.set_defaults(handler=_cmd_run)

    chooser = commands.add_parser("choose", help="Choose the first that passed")
    chooser.add_argument(
        "--planned", required=True, help="The candidates command's planned output"
    )
    chooser.add_argument(
        "--results",
        required=True,
        help="What the run command wrote; empty when its job did not finish",
    )
    chooser.add_argument("--github-output", help="Append the outputs to this file")
    chooser.set_defaults(handler=_cmd_choose)

    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
