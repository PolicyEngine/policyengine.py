#!/usr/bin/env python3
"""Choose the policyengine-core version a recertification moves to.

``.github/workflows/check-model-compatibility.yaml`` runs these commands
before it checks any data build:

``candidates``
    List the combinations of core, ``policyengine-us`` and ``policyengine-uk``
    to try, the preferred one first. A scheduled run (``--check combined``)
    pairs core versions with the newest release of each country package that
    accepts them (``combined_candidates``). A core check started by hand has
    one combination, the versions it names. A model check has none.

``run``
    Install one combination from PyPI and run the tests that
    ``policyengine-uk`` ships to show that a core version works with it. Write
    the result as JSON. Failing tests are a result, not an error, so that the
    run can go on with an older combination. ``policyengine-us`` has no such
    tests.

``choose``
    Take the first combination whose tests passed, as the ``core_entry`` that
    ``compatibility_workflow.py plan --core-entry`` checks and certifies. When
    none passed, say why in the ``unapproved`` output.

``candidates`` and ``choose`` read only the bundle manifest, PyPI and GitHub, so
they run without installing .py.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ElementTree
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import compatibility_workflow
from compatibility_workflow import CORE_PACKAGE, COUNTRIES

#: The approve-core job has this many outputs, one per combination.
MAX_CANDIDATES = 8
#: How many core versions to try with the newest releases of both countries.
NEWEST_CORES = 3
PYPI_WORKERS = 8
#: How many failing tests a result names.
NAMED_FAILURES = 5
INSTALL_TIMEOUT_SECONDS = 600
TESTS_TIMEOUT_SECONDS = 1200

#: policyengine-uk's list of test files, below its ``tests`` directory.
APPROVAL_LIST = "core_approval_tests.txt"
#: The files to run for a policyengine-uk release from before it had the list.
UNLISTED_APPROVAL_TESTS = (
    "test_stored_draw_input_source.py",
    "test_stored_draw_consumers.py",
    "test_stored_draw_core_route.py",
    "test_supplied_input_tightening.py",
    "test_supplied_inputs.py",
    "test_subsample.py",
    "test_input_records.py",
    "code_health/test_stored_draw_reads.py",
    "test_memberless_group_flags.py",
    "test_uc_first_reclaim.py",
)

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


def _combinations(
    core_versions: Sequence[str],
    releases: Mapping[str, Sequence[tuple[str, Sequence[str]]]],
) -> list[tuple[str, dict[str, str]]]:
    """The core versions to try, newest first, each with the newest release of
    each country package that accepts it.

    Many core versions go with the same two releases. The newest few are tried
    for the newest releases, then the newest one for each older pair, so that
    one bad core release, or one country release that needs it, does not stop
    the run. The oldest version, the pinned one, is always the last.
    """

    pairs = []
    for core_version in core_versions:
        models = {
            country: next(
                (
                    version
                    for version, requirements in releases[country]
                    if accepts_core(requirements, core_version)
                ),
                None,
            )
            for country in COUNTRIES
        }
        if None not in models.values():
            pairs.append((core_version, models))
    if not pairs:
        return []

    chosen: list[tuple[str, dict[str, str]]] = []
    taken: dict[tuple[str, ...], int] = {}
    newest_pair = tuple(pairs[0][1].values())
    for core_version, models in pairs[:-1]:
        pair = tuple(models.values())
        limit = NEWEST_CORES if pair == newest_pair else 1
        if taken.get(pair, 0) < limit:
            taken[pair] = taken.get(pair, 0) + 1
            chosen.append((core_version, models))
    return [*chosen[: MAX_CANDIDATES - 1], pairs[-1]]


def combined_candidates(
    bundle: Mapping[str, Any],
    *,
    releases_since: Callable[[str, str], Sequence[str]],
    core_requirements: Callable[[str, str], Sequence[str]],
    pull_request_exists: Callable[[str], bool],
    branch_exists: Callable[[str], bool],
    target_branch: Optional[str] = None,
) -> dict[str, Any]:
    """The combinations a scheduled run tries, as core check entries.

    ``candidates`` stops before the first combination that needs no check: the
    pinned one, or one that already has a pull request or a branch. That one
    is ``otherwise``, the entry to use when no newer combination passes.
    """

    def listed(package: str) -> Sequence[str]:
        return releases_since(package, bundle["packages"][package]["version"])

    releases = {}
    for country in COUNTRIES:
        package = bundle["countries"][country]["model_package"]
        versions = listed(package)
        with ThreadPoolExecutor(PYPI_WORKERS) as workers:
            requirements = workers.map(
                lambda version, package=package: core_requirements(package, version),
                versions,
            )
            releases[country] = list(zip(versions, requirements))

    candidates = []
    for core_version, model_versions in _combinations(listed(CORE_PACKAGE), releases):
        entry = compatibility_workflow.plan_core(
            bundle,
            core_version=core_version,
            model_versions=model_versions,
            newest_version=compatibility_workflow.newest_pypi_version,
            pull_request_exists=pull_request_exists,
            branch_exists=branch_exists,
            target_branch=target_branch,
        )
        if entry["action"] != "check":
            return {"candidates": candidates, "otherwise": entry}
        candidates.append(entry)
    return {"candidates": candidates, "otherwise": None}


# ── Which combination is certified ────────────────────────────────────────


def _model_versions(entry: Mapping[str, Any]) -> dict[str, str]:
    return {
        country: entry["countries"][country]["model_version"] for country in COUNTRIES
    }


def _why_not(result: Optional[Mapping[str, Any]]) -> str:
    if result is None:
        return "its approval job did not finish"
    if not result["failed"]:
        return result["reason"]
    return f"{result['reason']}: {', '.join(result['failed'])}"


def choose(
    planned: Mapping[str, Any], results: Sequence[Optional[Mapping[str, Any]]]
) -> tuple[Optional[dict[str, Any]], str]:
    """The entry to certify, and why there is none.

    ``results`` holds each candidate's result, in order; ``None`` or a missing
    one is a job that did not finish. The chosen entry's ``approval`` records
    the newer combinations it was chosen over.
    """

    held_back: list[dict[str, str]] = []
    for index, entry in enumerate(planned["candidates"]):
        result = results[index] if index < len(results) else None
        if result is not None and result["passed"]:
            approval = {"tests": result["tests"], "held_back": held_back}
            return {**entry, "approval": approval}, ""
        held_back.append(
            {
                "core_version": entry["core_version"],
                **_model_versions(entry),
                "why": _why_not(result),
            }
        )
    otherwise = planned["otherwise"]
    if not held_back or (
        otherwise is not None and otherwise["reason"] != "already_pinned"
    ):
        return otherwise, ""
    unapproved = "core approval tests. " + "; ".join(
        f"core {held['core_version']} with policyengine-us {held['us']} and "
        f"policyengine-uk {held['uk']}: {held['why']}"
        for held in held_back
    )
    entry = {**planned["candidates"][0], "action": "unapproved", "reason": None}
    return entry, " ".join(unapproved.split())


# ── Running the approval tests ────────────────────────────────────────────


def approval_tests(tests_directory: Path) -> list[Path]:
    """The test files policyengine-uk lists, or those an earlier release has."""

    listing = tests_directory / APPROVAL_LIST
    names = (
        [line.strip() for line in listing.read_text().splitlines() if line.strip()]
        if listing.is_file()
        else list(UNLISTED_APPROVAL_TESTS)
    )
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
    cases = list(ElementTree.parse(report).iter("testcase"))
    failed = [
        f"{case.get('classname')}::{case.get('name')}"
        for case in cases
        if case.find("failure") is not None or case.find("error") is not None
    ]
    if failed:
        reason = f"{len(failed)} test{'' if len(failed) == 1 else 's'} failed"
    elif exit_code != 0:
        reason = f"pytest exited with {exit_code}"
    elif not any(case.find("skipped") is None for case in cases):
        reason = "no test passed"
    else:
        reason = ""
    return {
        "passed": not reason,
        "tests": len(cases),
        "failed": failed[:NAMED_FAILURES],
        "reason": reason,
    }


def run_approval_tests(core_version: str, uk_model_version: str) -> dict[str, Any]:
    """Install the two packages in a new environment and run the tests there.

    The other dependencies are the newest PyPI has, as for someone installing
    the packages today. The tests run from an empty directory, so nothing in
    this checkout is imported.
    """

    with tempfile.TemporaryDirectory() as directory:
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
                return _refusal("the packages could not be installed together")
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
        # An empty configuration, so pytest looks for no other.
        configuration = work / "pytest.ini"
        configuration.write_text("[pytest]\n")
        report = work / "junit.xml"
        try:
            tests = subprocess.run(
                [str(python), "-m", "pytest"]
                + [str(path) for path in approval_tests(package / "tests")]
                + ["-c", str(configuration), "--rootdir", str(package.parent)]
                + ["-p", "no:cacheprovider", "-o", "xfail_strict=true"]
                + ["-n", "4", "--dist", "worksteal", "--junitxml", str(report)],
                cwd=work,
                timeout=TESTS_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            return _refusal("the tests did not finish in time")
        return read_result(tests.returncode, report)


# ── Command line ──────────────────────────────────────────────────────────


def _compact(value: Any) -> str:
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def _plan(args: argparse.Namespace) -> dict[str, Any]:
    target_branch, model_versions = compatibility_workflow.checked_plan_options(args)
    if args.check == "models":
        return {"candidates": [], "otherwise": None}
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
        return {"candidates": [entry], "otherwise": None}
    return {"candidates": [], "otherwise": entry}


def _cmd_candidates(args: argparse.Namespace) -> int:
    planned = _plan(args)
    jobs = [
        {
            "core_version": entry["core_version"],
            "uk_model_version": _model_versions(entry)["uk"],
            "result": f"approval_{index}",
        }
        for index, entry in enumerate(planned["candidates"])
    ]
    compatibility_workflow.write_outputs(
        args.github_output,
        {
            "planned": _compact(planned),
            "jobs": _compact(jobs),
            "any": "true" if jobs else "false",
        },
    )
    rows = ["| Core to try | policyengine-us | policyengine-uk |", "|---|---|---|"]
    for entry in planned["candidates"]:
        models = _model_versions(entry)
        rows.append(f"| {entry['core_version']} | {models['us']} | {models['uk']} |")
    if jobs:
        compatibility_workflow.write_summary("\n".join(rows) + "\n\n")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    result = run_approval_tests(args.core_version, args.uk_model_version)
    Path(args.output).write_text(_compact(result) + "\n")
    if not result["passed"]:
        print(
            f"::warning::policyengine-core {args.core_version} is not approved for "
            f"policyengine-uk {args.uk_model_version}: {_why_not(result)}"
        )
    return 0


def _cmd_choose(args: argparse.Namespace) -> int:
    if args.planned:
        results = [json.loads(result) if result else None for result in args.result]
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

    candidates = commands.add_parser(
        "candidates", help="List the combinations of versions to try"
    )
    compatibility_workflow.add_plan_options(candidates)
    candidates.set_defaults(handler=_cmd_candidates)

    run = commands.add_parser("run", help="Run the approval tests on one combination")
    run.add_argument("--core-version", required=True)
    run.add_argument("--uk-model-version", required=True)
    run.add_argument("--output", required=True, help="Write the result to this file")
    run.set_defaults(handler=_cmd_run)

    chooser = commands.add_parser("choose", help="Choose the first that passed")
    chooser.add_argument(
        "--planned", required=True, help="The candidates command's planned output"
    )
    chooser.add_argument(
        "--result",
        action="append",
        default=[],
        help="One combination's result, in order; empty when its job did not finish",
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
