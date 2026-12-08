#!/usr/bin/env python3
"""Steps of the model compatibility workflow that are more than one command.

``.github/workflows/check-model-compatibility.yaml`` runs on Tuesdays and
Fridays, and by hand for a named model version. It uses three commands:

``plan``
    For each country, choose the model version to check: the newest
    ``policyengine-us`` or ``policyengine-uk`` release on PyPI, or the
    version named by hand. Leave out a country whose version the bundle
    already pins, or whose version already has a certification pull request
    or a pushed branch without one.
    A country whose lookup fails is named in the ``unplanned`` output, and
    the other country is still checked.
    Write the remaining countries as the check job's matrix, each with the
    national and local-area Microcosm builds the bundle pins and the branch
    ``certify/<country>/<national build>/<local-area build>/<model package>-<version>``.

``record``
    Write one run's result for one country: the file the workflow uploads as
    the ``compatibility-<country>`` artifact, which says whether the model
    version passed, failed or was cancelled against which builds.

``report``
    Keep one open issue per country while its check fails: open it on the
    first failure, comment on it at each later failure, and close it when a
    run passes. A cancelled run changes nothing.

It reads only the bundle manifest, PyPI and GitHub (through ``gh`` and
``git ls-remote``), so it runs without installing .py.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_PATH = REPO_ROOT / "src" / "policyengine" / "data" / "bundle" / "manifest.json"
COUNTRIES = ("us", "uk")
COUNTRY_LABELS = {"us": "US", "uk": "UK"}
BRANCH_PREFIX = "certify"
ISSUE_TITLE = "Model compatibility check failed: {label}"
RECORD_SCHEMA_VERSION = 1
OUTCOMES = ("passed", "failed", "cancelled")
PYPI_TIMEOUT_SECONDS = 60

_VERSION = re.compile(r"[0-9]+(\.[0-9]+)*")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_RELEASE_PATH = re.compile(r"/releases/([^/]+)/([^/]+)/release_manifest\.json$")


def _check_version(version: Optional[str]) -> str:
    if not version or not _VERSION.fullmatch(version):
        raise ValueError(
            f"The model version {version!r} is not a plain release number such as 2.150.0."
        )
    return version


def _check_name(kind: str, value: str) -> str:
    if not _NAME.fullmatch(value) or ".." in value:
        raise ValueError(f"The {kind} {value!r} is not a plain name.")
    return value


def release_and_build(manifest_uri: str) -> tuple[str, str]:
    """The release and build names in a build's ``release_manifest.json`` address."""

    match = _RELEASE_PATH.search(manifest_uri)
    if match is None:
        raise ValueError(
            f"{manifest_uri!r} is not a Microcosm build's release_manifest.json address."
        )
    release, build = match.groups()
    return _check_name("release", release), _check_name("build", build)


def certification_branch(
    country: str,
    national_build: str,
    local_area_build: str,
    model_package: str,
    model_version: str,
) -> str:
    """The branch for one check of a model version against both pinned builds.

    It names both builds, so a version already checked is checked again once a
    new national or local-area build is pinned.
    """

    return (
        f"{BRANCH_PREFIX}/{country}/{national_build}/{local_area_build}/"
        f"{model_package}-{model_version}"
    )


def plan_countries(
    bundle: Mapping[str, Any],
    *,
    countries: Sequence[str],
    model_version: Optional[str],
    newest_version: Callable[[str], str],
    pull_request_exists: Callable[[str], bool],
    branch_exists: Optional[Callable[[str], bool]] = None,
) -> list[dict[str, Any]]:
    """One entry per country: what to check, or why the country is left out.

    ``model_version`` names the version to check by hand; it needs exactly one
    country, because the US and UK models are versioned separately. Without
    it, each country checks ``newest_version(<model package>)``.

    A country whose lookup fails gets an entry with the action ``error`` and
    the error as its reason; the other country is still planned.

    A version is left out when its branch already has a pull request, or when
    ``branch_exists`` says the branch was pushed without one (a run whose
    pull request step failed after the push): the push would fail, so the
    version waits until someone opens that pull request or deletes the branch.
    """

    unknown = [country for country in countries if country not in COUNTRIES]
    if unknown or not countries:
        raise ValueError(
            f"Choose countries from {', '.join(COUNTRIES)}, not {unknown}."
        )
    if model_version is not None and len(countries) != 1:
        raise ValueError("A named model version needs one country, not both.")
    if model_version is not None:
        _check_version(model_version)

    entries = []
    for country in countries:
        try:
            entries.append(
                _plan_country(
                    bundle,
                    country,
                    model_version=model_version,
                    newest_version=newest_version,
                    pull_request_exists=pull_request_exists,
                    branch_exists=branch_exists,
                )
            )
        except Exception as error:
            # One country's lookup failing (PyPI, gh, git, its manifest entry)
            # must not stop the other's check. The plan command names it, and
            # the workflow fails the plan job after writing the matrix.
            entries.append(
                {
                    "country": country,
                    "action": "error",
                    "reason": f"{type(error).__name__}: {error}",
                }
            )
    return entries


def _plan_country(
    bundle: Mapping[str, Any],
    country: str,
    *,
    model_version: Optional[str],
    newest_version: Callable[[str], str],
    pull_request_exists: Callable[[str], bool],
    branch_exists: Optional[Callable[[str], bool]],
) -> dict[str, Any]:
    model_package = _check_name(
        "model package", bundle["countries"][country]["model_package"]
    )
    pinned_version = bundle["packages"][model_package]["version"]
    version = _check_version(
        model_version if model_version is not None else newest_version(model_package)
    )
    release = bundle["data_releases"][country]
    national_release, national_build = release_and_build(
        release["release_manifest_uri"]
    )
    if release.get("build_id") not in (None, national_build):
        raise ValueError(
            f"The {country} bundle pins build {release['build_id']!r} but its "
            f"manifest address names {national_build!r}."
        )
    local_area_release, local_area_build = release_and_build(
        release["regional_release_manifest_uri"]
    )
    branch = certification_branch(
        country, national_build, local_area_build, model_package, version
    )

    if version == pinned_version:
        action, reason = "skip", "already_pinned"
    elif pull_request_exists(branch):
        action, reason = "skip", "pull_request_exists"
    elif branch_exists is not None and branch_exists(branch):
        action, reason = "skip", "branch_exists"
    else:
        action, reason = "check", None

    return {
        "country": country,
        "model_package": model_package,
        "pinned_version": pinned_version,
        "model_version": version,
        "national_release": national_release,
        "national_build": national_build,
        "local_area_release": local_area_release,
        "local_area_build": local_area_build,
        "branch": branch,
        "action": action,
        "reason": reason,
    }


def newest_pypi_version(package: str) -> str:
    """The newest release of ``package`` on PyPI."""

    url = f"https://pypi.org/pypi/{package}/json"
    with urllib.request.urlopen(url, timeout=PYPI_TIMEOUT_SECONDS) as response:
        return json.load(response)["info"]["version"]


def pull_request_exists(repository: str, branch: str) -> bool:
    """Whether any pull request, open or closed, comes from ``branch``.

    ``head=<owner>:<branch>`` lists only this repository's pull requests, so
    a fork's branch with the same name never counts.
    """

    owner = repository.split("/", 1)[0]
    result = subprocess.run(
        [
            "gh",
            "api",
            "-X",
            "GET",
            f"repos/{repository}/pulls",
            "-f",
            f"head={owner}:{branch}",
            "-f",
            "state=all",
            "--jq",
            "length",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return int(result.stdout.strip() or 0) > 0


def remote_branch_exists(branch: str) -> bool:
    """Whether this checkout's ``origin`` has the branch ``branch``.

    ``git ls-remote`` matches the end of each ref's name, so the listing is
    compared with the full ref name.
    """

    ref = f"refs/heads/{branch}"
    result = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "ls-remote", "--heads", "origin", ref],
        check=True,
        capture_output=True,
        text=True,
    )
    return any(line.split("\t", 1)[-1] == ref for line in result.stdout.splitlines())


# ── Results ───────────────────────────────────────────────────────────────


def outcome_of(
    certify_outcome: str, pull_request_outcome: str, job_status: str = ""
) -> tuple[str, Optional[str]]:
    """``passed``, ``failed`` or ``cancelled``, and the step that failed.

    A step's outcome is ``success``, ``failure``, ``cancelled`` or ``skipped``;
    the job's status is ``success``, ``failure`` or ``cancelled``. A skipped
    certification step means an earlier step (setup) failed, or the job was
    cancelled before certification began. A skipped pull request step after
    a passing check means the App token step failed.
    """

    if certify_outcome == "success" and pull_request_outcome == "success":
        return "passed", None
    if "cancelled" in (certify_outcome, pull_request_outcome, job_status):
        return "cancelled", None
    if certify_outcome == "failure":
        return "failed", "certification"
    if certify_outcome != "success":
        return "failed", "setup"
    return "failed", "pull_request"


def result_record(
    entry: Mapping[str, Any],
    *,
    outcome: str,
    failed_step: Optional[str],
    pull_request: Optional[str],
    run_url: str,
    checked_at: Optional[datetime] = None,
) -> dict[str, Any]:
    if outcome not in OUTCOMES:
        raise ValueError(
            f"The outcome must be one of {', '.join(OUTCOMES)}, not {outcome!r}."
        )
    moment = checked_at or datetime.now(UTC)
    return {
        "schema_version": RECORD_SCHEMA_VERSION,
        "country": entry["country"],
        "model_package": entry["model_package"],
        "model_version": entry["model_version"],
        "pinned_version": entry["pinned_version"],
        "national_release": entry["national_release"],
        "national_build": entry["national_build"],
        "local_area_release": entry["local_area_release"],
        "local_area_build": entry["local_area_build"],
        "result": outcome,
        "failed_step": failed_step if outcome == "failed" else None,
        "branch": entry["branch"],
        "pull_request": pull_request or None,
        "run_url": run_url,
        "checked_at": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


# ── The failure issue ─────────────────────────────────────────────────────


class Issues(Protocol):
    def list_open(self, repository: str) -> list[dict[str, Any]]: ...

    def create(self, repository: str, title: str, body: str) -> None: ...

    def comment(self, repository: str, number: int, body: str) -> None: ...

    def close(self, repository: str, number: int, comment: str) -> None: ...


class GitHubIssues:
    """Issue calls through the ``gh`` command, authenticated by ``GH_TOKEN``."""

    def _gh(self, *arguments: str) -> str:
        return subprocess.run(
            ["gh", *arguments], check=True, capture_output=True, text=True
        ).stdout

    def list_open(self, repository: str) -> list[dict[str, Any]]:
        return json.loads(
            self._gh(
                "issue",
                "list",
                "--repo",
                repository,
                "--state",
                "open",
                "--limit",
                "500",
                "--json",
                "number,title",
            )
        )

    def create(self, repository: str, title: str, body: str) -> None:
        self._gh(
            "issue", "create", "--repo", repository, "--title", title, "--body", body
        )

    def comment(self, repository: str, number: int, body: str) -> None:
        self._gh("issue", "comment", str(number), "--repo", repository, "--body", body)

    def close(self, repository: str, number: int, comment: str) -> None:
        self._gh(
            "issue", "close", str(number), "--repo", repository, "--comment", comment
        )


def issue_title(country: str) -> str:
    return ISSUE_TITLE.format(label=COUNTRY_LABELS[country])


def _describe(entry: Mapping[str, Any]) -> list[str]:
    return [
        f"- Model: {entry['model_package']} {entry['model_version']} "
        f"(the bundle pins {entry['pinned_version']})",
        f"- National build: {entry['national_release']} / {entry['national_build']}",
        f"- Local-area build: {entry['local_area_release']} / {entry['local_area_build']}",
    ]


def report(
    entry: Mapping[str, Any],
    *,
    outcome: str,
    failed_step: Optional[str],
    run_url: str,
    repository: str,
    issues: Issues,
    pull_request: Optional[str] = None,
) -> None:
    """Open, update or close the country's failure issue for one run's result.

    A cancelled run says nothing about the model version, so it changes nothing.
    """

    if outcome == "cancelled":
        return
    title = issue_title(entry["country"])
    matching = [
        issue for issue in issues.list_open(repository) if issue["title"] == title
    ]
    label = COUNTRY_LABELS[entry["country"]]

    if outcome == "passed":
        lines = [
            f"The {label} model compatibility check passed, so this issue is closed.",
            "",
            *_describe(entry),
        ]
        if pull_request:
            lines.append(f"- Certification pull request: {pull_request}")
        lines.append(f"- Run: {run_url}")
        for issue in matching:
            issues.close(repository, issue["number"], "\n".join(lines))
        return

    lines = [
        f"The {label} model compatibility check failed.",
        "",
        *_describe(entry),
        f"- Failed step: {failed_step or 'unknown'}",
        f"- Run: {run_url}",
    ]
    if matching:
        issues.comment(repository, matching[0]["number"], "\n".join(lines))
        return
    lines += [
        "",
        "The check-model-compatibility workflow comments here at each later "
        "failure and closes this issue when a run passes.",
    ]
    issues.create(repository, title, "\n".join(lines))


# ── Command line ──────────────────────────────────────────────────────────


def _write_outputs(path: Optional[str], outputs: Mapping[str, str]) -> None:
    lines = [f"{name}={value}" for name, value in outputs.items()]
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    else:
        print("\n".join(lines))


def _summary(entries: Iterable[Mapping[str, Any]]) -> str:
    rows = [
        "| Country | Model | Pinned | National build | Local-area build | Action |",
        "|---|---|---|---|---|---|",
    ]
    for entry in entries:
        if entry["action"] == "error":
            reason = " ".join(entry["reason"].split()).replace("|", "\\|")
            rows.append(
                f"| {COUNTRY_LABELS[entry['country']]} | | | | | "
                f"could not plan: {reason} |"
            )
            continue
        action = (
            entry["action"]
            if entry["reason"] is None
            else (f"{entry['action']} ({entry['reason']})")
        )
        rows.append(
            f"| {COUNTRY_LABELS[entry['country']]} | {entry['model_package']} "
            f"{entry['model_version']} | {entry['pinned_version']} | "
            f"{entry['national_build']} | {entry['local_area_build']} | {action} |"
        )
    return "\n".join(rows) + "\n"


def _cmd_plan(args: argparse.Namespace) -> int:
    bundle = json.loads(Path(BUNDLE_PATH).read_text())
    countries = list(COUNTRIES) if args.country == "both" else [args.country]
    entries = plan_countries(
        bundle,
        countries=countries,
        model_version=args.model_version or None,
        newest_version=newest_pypi_version,
        pull_request_exists=lambda branch: pull_request_exists(args.repository, branch),
        branch_exists=remote_branch_exists,
    )
    to_check = [entry for entry in entries if entry["action"] == "check"]
    unplanned = [entry["country"] for entry in entries if entry["action"] == "error"]
    _write_outputs(
        args.github_output,
        {
            "matrix": json.dumps(to_check, separators=(",", ":"), sort_keys=True),
            "any": "true" if to_check else "false",
            "unplanned": ",".join(unplanned),
        },
    )
    summary = _summary(entries)
    print(summary, end="")
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(summary)
    return 0


def _outcome(args: argparse.Namespace) -> tuple[str, Optional[str]]:
    if args.outcome is not None:
        return args.outcome, args.failed_step
    return outcome_of(
        args.certify_outcome or "",
        args.pull_request_outcome or "",
        args.job_status or "",
    )


def _cmd_record(args: argparse.Namespace) -> int:
    outcome, failed_step = _outcome(args)
    record = result_record(
        json.loads(args.entry),
        outcome=outcome,
        failed_step=failed_step,
        pull_request=args.pull_request,
        run_url=args.run_url,
    )
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    return 0


def _cmd_report(args: argparse.Namespace) -> int:
    outcome, failed_step = _outcome(args)
    report(
        json.loads(args.entry),
        outcome=outcome,
        failed_step=failed_step,
        run_url=args.run_url,
        repository=args.repository,
        issues=GitHubIssues(),
        pull_request=args.pull_request,
    )
    return 0


def _add_outcome_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--entry", required=True, help="The plan's entry, as JSON")
    parser.add_argument("--outcome", choices=OUTCOMES)
    parser.add_argument("--failed-step")
    parser.add_argument(
        "--certify-outcome",
        help="The certification step's outcome, instead of --outcome",
    )
    parser.add_argument(
        "--pull-request-outcome",
        help="The pull request step's outcome, instead of --outcome",
    )
    parser.add_argument(
        "--job-status",
        help="The job's status (success, failure or cancelled), with the steps' outcomes",
    )
    parser.add_argument("--pull-request", help="The certification pull request's URL")
    parser.add_argument("--run-url", required=True)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    plan = commands.add_parser("plan", help="Choose the model version per country")
    plan.add_argument("--country", choices=("both", *COUNTRIES), default="both")
    plan.add_argument("--model-version", help="Check this version (one country only)")
    plan.add_argument("--repository", required=True, help="owner/name")
    plan.add_argument("--github-output", help="Append the outputs to this file")
    plan.set_defaults(handler=_cmd_plan)

    record = commands.add_parser("record", help="Write one country's result file")
    _add_outcome_options(record)
    record.add_argument("--out", required=True)
    record.set_defaults(handler=_cmd_record)

    report_command = commands.add_parser(
        "report", help="Open, update or close the country's failure issue"
    )
    _add_outcome_options(report_command)
    report_command.add_argument("--repository", required=True, help="owner/name")
    report_command.set_defaults(handler=_cmd_report)

    args = parser.parse_args(argv)
    if (
        args.command in ("record", "report")
        and args.outcome is None
        and (args.certify_outcome is None and args.pull_request_outcome is None)
    ):
        parser.error("give --outcome, or the steps' outcomes")
    try:
        return args.handler(args)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
