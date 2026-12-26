#!/usr/bin/env python3
"""Steps of the model compatibility workflow that are more than one command.

``.github/workflows/check-model-compatibility.yaml`` runs on Tuesdays and
Fridays, and by hand for a named model or core version. It checks each
country's newest model release (the model check) and the newest
``policyengine-core`` release against both countries' pinned builds and model
versions (the core check). A scheduled run makes one core check that also moves
both countries, to the versions ``scripts/core_approval.py`` chose. The workflow
uses five commands of this script:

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
    Choose the core version the same way, as the ``core_entry`` output: the
    newest ``policyengine-core`` release, or the one named by hand, with
    both countries' pinned model versions and builds and the branch
    ``certify/core/policyengine-core-<version>/<digest of those six pins>``.
    ``--us-model-version`` and ``--uk-model-version`` name the version a
    country moves to in the same core check, in place of its pinned one, for
    a country release that needs another core version.
    A failed core lookup is named ``core`` in ``unplanned``, and the model
    checks still run. ``--check models`` or ``--check core`` plans one kind.
    ``--core-entry`` is the core check that ``core_approval.py choose`` chose
    from the versions that passed the approval tests. The workflow always
    passes it, and ``--check combined`` needs it.
    A run started by hand from a branch other than main (``--ref``) plans one
    check, of that branch's pins, and names that branch, so a pass is
    committed there and opens no pull request.
    The ``build_checks`` output lists every build those checks need, one job
    each.

``build-checks``
    Write the results those jobs passed on to files, for ``certify-build
    --check-results``. A job that failed, or lost its runner, passed on
    nothing: name its build in the ``failed`` output and fail. Fail as well
    when the checkout's pins are not the planned ones (``changed_pins``).
    When the certification already has its pull request, as after "Re-run
    failed jobs", write ``certified`` and nothing else.

``report``
    Keep one open issue per country while its model check fails, and one for
    the core check: open it on the first failure, comment on it at each
    later failure, and close it when a run passes. A cancelled run changes
    nothing, and neither does a run on a branch other than main.

``core-body``
    Write the core check's pull request body: the core versions and the six
    pins, then each country's ``certify-build`` body.

``core-title``
    Print the core check's pull request title, which names each package the
    run moves.

It reads only the bundle manifest, PyPI and GitHub (through ``gh`` and
``git ls-remote``), so it runs without installing .py.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, Sequence

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_PATH = REPO_ROOT / "src" / "policyengine" / "data" / "bundle" / "manifest.json"
COUNTRIES = ("us", "uk")
COUNTRY_LABELS = {"us": "US", "uk": "UK"}
BRANCH_PREFIX = "certify"
MAIN_BRANCH = "main"
ISSUE_TITLE = "Model compatibility check failed: {label}"
CORE_PACKAGE = "policyengine-core"
CORE_ISSUE_TITLE = "policyengine-core compatibility check failed"
CHECKS = ("combined", "all", "models", "core")
#: Each country's pins the core check names in its branch, in this order.
CORE_BRANCH_PINS = ("national_build", "local_area_build", "model_version")
OUTCOMES = ("passed", "failed", "cancelled")
#: Each country's builds, as certify-build --check-only names them.
BUILD_KINDS = ("national", "local-area")
PYPI_TIMEOUT_SECONDS = 60

_VERSION = re.compile(r"[0-9]+(\.[0-9]+)*")
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
_RELEASE_PATH = re.compile(r"/releases/([^/]+)/([^/]+)/release_manifest\.json$")


def _check_version(version: Optional[str], kind: str = "model") -> str:
    if not version or not _VERSION.fullmatch(version):
        raise ValueError(
            f"The {kind} version {version!r} is not a plain release number such as 2.150.0."
        )
    return version


def _check_name(kind: str, value: str) -> str:
    if not _NAME.fullmatch(value) or ".." in value:
        raise ValueError(f"The {kind} {value!r} is not a plain name.")
    return value


def target_branch_of(ref: str) -> Optional[str]:
    """The branch a run started from ``ref`` commits its result to.

    ``None`` for main: each result gets its own branch and pull request. Any
    other branch takes the result itself. ``ref`` is the full name GitHub
    gives a run (``GITHUB_REF``); a tag or a pull request's merge commit has
    no branch to commit to and is refused.
    """

    prefix = "refs/heads/"
    branch = ref.removeprefix(prefix)
    if not ref.startswith(prefix) or not branch:
        raise ValueError(f"Start the run from a branch, not {ref!r}.")
    return None if branch == MAIN_BRANCH else branch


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
    target_branch: Optional[str] = None,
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
    Neither holds back a run with a ``target_branch``: it commits to that
    branch and makes no other, so only a version the branch pins is left out.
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
                    target_branch=target_branch,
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


def _pinned_builds(bundle: Mapping[str, Any], country: str) -> dict[str, str]:
    """The national and local-area release and build the bundle pins."""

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
    return {
        "national_release": national_release,
        "national_build": national_build,
        "local_area_release": local_area_release,
        "local_area_build": local_area_build,
    }


def _plan_country(
    bundle: Mapping[str, Any],
    country: str,
    *,
    model_version: Optional[str],
    newest_version: Callable[[str], str],
    pull_request_exists: Callable[[str], bool],
    branch_exists: Optional[Callable[[str], bool]],
    target_branch: Optional[str],
) -> dict[str, Any]:
    model_package = _check_name(
        "model package", bundle["countries"][country]["model_package"]
    )
    pinned_version = bundle["packages"][model_package]["version"]
    version = _check_version(
        model_version if model_version is not None else newest_version(model_package)
    )
    builds = _pinned_builds(bundle, country)
    national_release = builds["national_release"]
    national_build = builds["national_build"]
    local_area_release = builds["local_area_release"]
    local_area_build = builds["local_area_build"]
    branch = target_branch or certification_branch(
        country, national_build, local_area_build, model_package, version
    )

    if version == pinned_version:
        action, reason = "skip", "already_pinned"
    elif target_branch is not None:
        action, reason = "check", None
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
        "pinned_core_version": bundle["packages"][CORE_PACKAGE]["version"],
        "model_version": version,
        "national_release": national_release,
        "national_build": national_build,
        "local_area_release": local_area_release,
        "local_area_build": local_area_build,
        "branch": branch,
        "opens_pull_request": target_branch is None,
        "action": action,
        "reason": reason,
    }


def core_certification_branch(
    core_version: str, pinned: Mapping[str, Mapping[str, str]]
) -> str:
    """The branch for one check of a core version against both countries' pins.

    It ends in the first 12 hexadecimal characters of the SHA-256 of both
    countries' pinned national build, local-area build and model version (the
    version named by hand for a country that moves), so a core version
    already checked is checked again once any of them changes.
    ``core`` is not a country, so it never names a model check's branch.
    """

    pins = {
        country: {name: pinned[country][name] for name in CORE_BRANCH_PINS}
        for country in COUNTRIES
    }
    digest = hashlib.sha256(
        json.dumps(pins, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()[:12]
    return f"{BRANCH_PREFIX}/core/{CORE_PACKAGE}-{core_version}/{digest}"


def plan_core(
    bundle: Mapping[str, Any],
    *,
    core_version: Optional[str],
    newest_version: Callable[[str], str],
    pull_request_exists: Callable[[str], bool],
    branch_exists: Optional[Callable[[str], bool]] = None,
    model_versions: Optional[Mapping[str, str]] = None,
    target_branch: Optional[str] = None,
) -> dict[str, Any]:
    """The core check's entry: what to check, or why it is left out.

    ``core_version`` names the version to check by hand; without it the
    check takes ``newest_version("policyengine-core")``. Both countries keep
    their pinned builds, and their pinned model versions unless
    ``model_versions`` names another one by country. A country whose version
    moves also has ``pinned_model_version`` in its part of the entry.

    The check is left out when the bundle pins the core version and no
    country's version moves, when its branch already has a pull request, or
    when ``branch_exists`` says the branch was pushed without one. With a
    ``target_branch``, as for a model version, only versions that branch
    already pins are left out. A failed lookup gives the action ``error``
    with the error as its reason; a named version that is not a plain
    release number is refused.
    """

    if core_version is not None:
        _check_version(core_version, "core")
    model_versions = model_versions or {}
    for model_version in model_versions.values():
        _check_version(model_version)
    try:
        return _plan_core(
            bundle,
            core_version=core_version,
            model_versions=model_versions,
            newest_version=newest_version,
            pull_request_exists=pull_request_exists,
            branch_exists=branch_exists,
            target_branch=target_branch,
        )
    except Exception as error:
        # As for a country: the model checks still run, and the plan job
        # fails after writing its outputs.
        return {
            "kind": "core",
            "action": "error",
            "reason": f"{type(error).__name__}: {error}",
        }


def _plan_core(
    bundle: Mapping[str, Any],
    *,
    core_version: Optional[str],
    model_versions: Mapping[str, str],
    newest_version: Callable[[str], str],
    pull_request_exists: Callable[[str], bool],
    branch_exists: Optional[Callable[[str], bool]],
    target_branch: Optional[str],
) -> dict[str, Any]:
    pinned_core = _check_version(bundle["packages"][CORE_PACKAGE]["version"], "core")
    version = _check_version(
        core_version if core_version is not None else newest_version(CORE_PACKAGE),
        "core",
    )
    countries = {}
    for country in COUNTRIES:
        model_package = _check_name(
            "model package", bundle["countries"][country]["model_package"]
        )
        pinned_model = _check_version(bundle["packages"][model_package]["version"])
        model_version = model_versions.get(country, pinned_model)
        countries[country] = {
            "model_package": model_package,
            "model_version": model_version,
            **_pinned_builds(bundle, country),
        }
        if model_version != pinned_model:
            countries[country]["pinned_model_version"] = pinned_model
    branch = target_branch or core_certification_branch(version, countries)

    if version == pinned_core and not _moving_countries(countries):
        action, reason = "skip", "already_pinned"
    elif target_branch is not None:
        action, reason = "check", None
    elif pull_request_exists(branch):
        action, reason = "skip", "pull_request_exists"
    elif branch_exists is not None and branch_exists(branch):
        action, reason = "skip", "branch_exists"
    else:
        action, reason = "check", None

    return {
        "kind": "core",
        "core_package": CORE_PACKAGE,
        "core_version": version,
        "pinned_core_version": pinned_core,
        "countries": countries,
        "branch": branch,
        "opens_pull_request": target_branch is None,
        "action": action,
        "reason": reason,
    }


def _moving_countries(countries: Mapping[str, Mapping[str, str]]) -> list[str]:
    """The countries whose model version a core check moves from its pin."""

    return [
        country for country in COUNTRIES if "pinned_model_version" in countries[country]
    ]


def build_label(country: str, kind: str) -> str:
    return f"{COUNTRY_LABELS[country]} {kind} build"


def _model_version_moved_from(pins: Mapping[str, str]) -> str:
    """A core check's country model version before the check: its pin."""

    return pins.get("pinned_model_version", pins["model_version"])


def _build_check_label(
    country: str, kind: str, pins: Mapping[str, str], core_version: str
) -> str:
    """A check job's name: the build, and each version it is checked on that
    a run moves to."""

    model = f"{pins['model_package']} {pins['model_version']}"
    if not core_version:
        return f"{build_label(country, kind)}, {model}"
    label = f"{build_label(country, kind)}, {CORE_PACKAGE} {core_version}"
    if "pinned_model_version" in pins:
        label += f" and {model}"
    return label


def plan_build_checks(
    entries: Iterable[Mapping[str, Any]], core: Optional[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """The builds to check, one per job: both of each planned country's for its
    model version, and both countries' for a planned core version.

    ``result`` names the job output that passes the check's result on.
    """

    planned = [(entry["country"], entry, "") for entry in entries]
    if core is not None and core["action"] == "check":
        planned += [
            (country, core["countries"][country], core["core_version"])
            for country in COUNTRIES
        ]
    return [
        {
            "country": country,
            "build": kind,
            **{
                name: pins[name]
                for name in (
                    "model_version",
                    "national_release",
                    "national_build",
                    "local_area_release",
                    "local_area_build",
                )
            },
            "core_version": core_version,
            "label": _build_check_label(country, kind, pins, core_version),
            "result": ("core_" if core_version else "")
            + f"{country}_{kind.replace('-', '_')}",
        }
        for country, pins, core_version in planned
        for kind in BUILD_KINDS
    ]


def changed_pins(entry: Mapping[str, Any], bundle: Mapping[str, Any]) -> list[str]:
    """The pins a planned entry was based on that ``bundle`` no longer has.

    A model check is based on its own country's pins and the core's, a core
    check on both countries' and the core's. A country version that a core
    check moves is based on the one it moves from.
    """

    core = bundle["packages"][CORE_PACKAGE]["version"]
    compared = [(CORE_PACKAGE, entry["pinned_core_version"], core)]
    planned = (
        {
            country: {
                **pins,
                "model_version": _model_version_moved_from(pins),
            }
            for country, pins in entry["countries"].items()
        }
        if _is_core(entry)
        else {entry["country"]: {**entry, "model_version": entry["pinned_version"]}}
    )
    for country, pins in planned.items():
        model_package = bundle["countries"][country]["model_package"]
        current = {
            "model_version": bundle["packages"][model_package]["version"],
            **_pinned_builds(bundle, country),
        }
        compared += [
            (f"{COUNTRY_LABELS[country]} {name}", pins[name], current[name])
            for name in CORE_BRANCH_PINS
        ]
    return [
        f"{name} was {before}, now {after}"
        for name, before, after in compared
        if before != after
    ]


def newest_pypi_version(package: str) -> str:
    """The newest release of ``package`` on PyPI."""

    url = f"https://pypi.org/pypi/{package}/json"
    with urllib.request.urlopen(url, timeout=PYPI_TIMEOUT_SECONDS) as response:
        return json.load(response)["info"]["version"]


def pull_request_exists(repository: str, branch: str) -> bool:
    """Whether any pull request, open or closed, comes from ``branch``."""

    return _has_pull_request(repository, branch, state="all")


def pull_request_is_open(repository: str, branch: str) -> bool:
    """Whether an open pull request comes from ``branch``."""

    return _has_pull_request(repository, branch, state="open")


def _has_pull_request(repository: str, branch: str, *, state: str) -> bool:
    """``head=<owner>:<branch>`` lists only this repository's pull requests, so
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
            f"state={state}",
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
    certify_outcome: str,
    pull_request_outcome: str,
    job_status: str = "",
    failed_build_checks: str = "",
) -> tuple[str, Optional[str]]:
    """``passed``, ``failed`` or ``cancelled``, and the step that failed.

    A step's outcome is ``success``, ``failure``, ``cancelled`` or ``skipped``;
    the job's status is ``success``, ``failure`` or ``cancelled``. A skipped
    certification step means an earlier step (setup) failed, or the job was
    cancelled before certification began. A skipped pull request step after
    a passing check means the App token step failed. ``failed_build_checks``
    names the builds whose own jobs passed on no result.
    """

    if certify_outcome == "success" and pull_request_outcome == "success":
        return "passed", None
    if "cancelled" in (certify_outcome, pull_request_outcome, job_status):
        return "cancelled", None
    if failed_build_checks:
        return "failed", f"compatibility check of the {failed_build_checks}"
    if certify_outcome == "failure":
        return "failed", "certification"
    if certify_outcome != "success":
        return "failed", "setup"
    return "failed", "pull_request"


def core_outcome_of(
    *,
    us_certify: str,
    us_commit: str,
    uk_certify: str,
    uk_commit: str,
    pull_request: str,
    job_status: str = "",
    failed_build_checks: str = "",
) -> tuple[str, Optional[str], Optional[str]]:
    """``passed``, ``failed`` or ``cancelled`` for a core check, and the step
    and country that failed.

    The core job certifies and commits the US, then the UK on top of it, then
    opens the pull request. The first step that did not succeed failed; a
    skipped first certification means setup failed, and a skipped pull request
    step after both commits means the App token step failed.
    ``failed_build_checks`` names the builds whose own jobs passed on no
    result, which can be both countries'.
    """

    stages: list[tuple[Optional[str], str, str]] = [
        ("us", "certification", us_certify),
        ("us", "commit", us_commit),
        ("uk", "certification", uk_certify),
        ("uk", "commit", uk_commit),
        (None, "pull_request", pull_request),
    ]
    if all(outcome == "success" for _, _, outcome in stages):
        return "passed", None, None
    if "cancelled" in (*(outcome for _, _, outcome in stages), job_status):
        return "cancelled", None, None
    if failed_build_checks:
        step = f"compatibility check of the {failed_build_checks}"
        return "failed", step, None
    for index, (country, step, outcome) in enumerate(stages):
        if outcome == "success":
            continue
        if outcome != "failure" and index == 0:
            return "failed", "setup", None
        return "failed", step, country
    raise AssertionError("unreachable: a stage did not succeed")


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


def _model_label(planned: Mapping[str, str]) -> str:
    """A country's model in a core check, with the pin it moves from, if any."""

    label = f"{planned['model_package']} {planned['model_version']}"
    if "pinned_model_version" in planned:
        label += f" (the bundle pins {planned['pinned_model_version']})"
    return label


def _describe_core(entry: Mapping[str, Any]) -> list[str]:
    lines = [
        f"- Core: {entry['core_package']} {entry['core_version']} "
        f"(the bundle pins {entry['pinned_core_version']})",
    ]
    for country in COUNTRIES:
        pinned = entry["countries"][country]
        lines.append(
            f"- {COUNTRY_LABELS[country]}: {_model_label(pinned)}; national build "
            f"{pinned['national_release']} / {pinned['national_build']}; "
            f"local-area build {pinned['local_area_release']} / "
            f"{pinned['local_area_build']}"
        )
    return lines


def report_core(
    entry: Mapping[str, Any],
    *,
    outcome: str,
    failed_step: Optional[str],
    failed_country: Optional[str],
    run_url: str,
    repository: str,
    issues: Issues,
    pull_request: Optional[str] = None,
) -> None:
    """Open, update or close the core check's failure issue for one run.

    One issue serves both countries and names the one whose step failed. A
    cancelled run says nothing about the core version, so it changes nothing.
    The countries' model check issues are left as they are.
    """

    if outcome == "cancelled":
        return
    matching = [
        issue
        for issue in issues.list_open(repository)
        if issue["title"] == CORE_ISSUE_TITLE
    ]

    if outcome == "passed":
        lines = [
            "The policyengine-core compatibility check passed for both "
            "countries, so this issue is closed.",
            "",
            *_describe_core(entry),
        ]
        if pull_request:
            lines.append(f"- Pin pull request: {pull_request}")
        lines.append(f"- Run: {run_url}")
        for issue in matching:
            issues.close(repository, issue["number"], "\n".join(lines))
        return

    where = f" ({COUNTRY_LABELS[failed_country]})" if failed_country else ""
    lines = [
        "The policyengine-core compatibility check failed"
        + (f" for the {COUNTRY_LABELS[failed_country]}." if failed_country else "."),
        "",
        *_describe_core(entry),
        f"- Failed step: {failed_step or 'unknown'}{where}",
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
    issues.create(repository, CORE_ISSUE_TITLE, "\n".join(lines))


# ── The core pull request ─────────────────────────────────────────────────


def _joined(parts: Sequence[str]) -> str:
    """``a``, ``a and b``, or ``a, b and c``."""

    *first, last = parts
    return f"{', '.join(first)} and {last}" if first else last


def _core_check_packages(entry: Mapping[str, Any]) -> list[tuple[str, str, str]]:
    """The core and both models: each one's name, pinned and checked version."""

    return [
        (entry["core_package"], entry["pinned_core_version"], entry["core_version"]),
        *(
            (
                planned["model_package"],
                _model_version_moved_from(planned),
                planned["model_version"],
            )
            for planned in (entry["countries"][country] for country in COUNTRIES)
        ),
    ]


def core_pull_request_title(entry: Mapping[str, Any]) -> str:
    """The core check's pull request title, naming each package it moves."""

    moves = _joined(
        [
            f"{package} to {version}"
            for package, pinned, version in _core_check_packages(entry)
            if version != pinned
        ]
    )
    return f"Move {moves} for both countries' pinned builds"


def _core_moves(entry: Mapping[str, Any]) -> str:
    """The sentence that says which packages a core check moves and, when a
    country's version is one of them, which stay at their pins."""

    packages = _core_check_packages(entry)
    moves = _joined(
        [
            f"{package} from {pinned} to {version}"
            for package, pinned, version in packages
            if version != pinned
        ]
    )
    sentence = f"Moves {moves} for both countries' pinned Microcosm builds"
    if not _moving_countries(entry["countries"]):
        return f"{sentence} and model versions."
    kept = [
        f"{package} stays at {version}"
        for package, pinned, version in packages
        if version == pinned
    ]
    return f"{sentence}; {_joined(kept)}." if kept else f"{sentence}."


def _approval_lines(approval: Mapping[str, Any]) -> list[str]:
    """What the core approval tests said, for the pull request body."""

    lines = [
        "",
        "# Core approval tests",
        "",
        f"policyengine-uk's {approval['tests']} core approval tests passed on "
        "these versions. policyengine-us has none.",
    ]
    if approval["held_back"]:
        lines += [
            "",
            "Newer core versions did not pass:",
            "",
            "| Core | Why not |",
            "|---|---|",
        ]
        for held in approval["held_back"]:
            why = " ".join(held["why"].split()).replace("|", "\\|")
            lines.append(f"| {held['core_version']} | {why} |")
    return lines


def core_pull_request_body(entry: Mapping[str, Any], bodies: Mapping[str, str]) -> str:
    """The core check's pull request body: a header naming the versions that
    move and the six pins, then each country's ``certify-build`` body."""

    lines = [
        f"{_core_moves(entry)} The check-model-compatibility workflow ran "
        f"`certify-build --core-version {entry['core_version']}` for the US, "
        "committed it, then ran it for the UK on top of that commit in the "
        "same checkout. Where the US section lists the UK as still to certify "
        f"for {entry['core_package']} {entry['core_version']}, the UK section "
        "below is that certification.",
        "",
        "| Country | Model | National build | Local-area build |",
        "|---|---|---|---|",
    ]
    for country in COUNTRIES:
        pinned = entry["countries"][country]
        lines.append(
            f"| {COUNTRY_LABELS[country]} | {pinned['model_package']} "
            f"{pinned['model_version']} | `{pinned['national_release']}/"
            f"{pinned['national_build']}` | `{pinned['local_area_release']}/"
            f"{pinned['local_area_build']}` |"
        )
    if "approval" in entry:
        lines += _approval_lines(entry["approval"])
    for country in COUNTRIES:
        lines += [
            "",
            f"# {COUNTRY_LABELS[country]} certification",
            "",
            bodies[country].strip(),
        ]
    return "\n".join(lines) + "\n"


# ── Command line ──────────────────────────────────────────────────────────


def write_outputs(path: Optional[str], outputs: Mapping[str, str]) -> None:
    lines = [f"{name}={value}" for name, value in outputs.items()]
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write("\n".join(lines) + "\n")
    else:
        print("\n".join(lines))


def write_summary(summary: str) -> None:
    """Print ``summary`` and add it to the run's summary page."""

    print(summary, end="")
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(summary)


def _core_summary(entry: Mapping[str, Any]) -> str:
    rows = ["| Core | Pinned | Branch | Action |", "|---|---|---|---|"]
    if entry["action"] == "error":
        reason = " ".join(entry["reason"].split()).replace("|", "\\|")
        rows.append(f"| {CORE_PACKAGE} | | | could not plan: {reason} |")
    else:
        action = (
            entry["action"]
            if entry["reason"] is None
            else f"{entry['action']} ({entry['reason']})"
        )
        rows.append(
            f"| {entry['core_package']} {entry['core_version']} | "
            f"{entry['pinned_core_version']} | {entry['branch']} | {action} |"
        )
        moving = _moving_countries(entry["countries"])
        if moving:
            rows += ["", "Country versions this core check moves:", ""]
            rows += [
                f"- {COUNTRY_LABELS[country]}: {_model_label(entry['countries'][country])}"
                for country in moving
            ]
    return "\n".join(rows) + "\n"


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


def checked_plan_options(
    args: argparse.Namespace,
) -> tuple[Optional[str], dict[str, str]]:
    """The branch a run commits to (``None`` on main) and the country versions
    named for the core check. Options that don't go together are refused."""

    if args.check == "combined" and args.country != "both":
        raise ValueError(
            "The combined check covers both countries: leave --country at both."
        )
    if args.model_version and args.check != "models":
        raise ValueError("A named model version needs --check models.")
    if args.core_version and args.check != "core":
        raise ValueError("A named core version needs --check core.")
    named_model_versions = {
        "us": args.us_model_version,
        "uk": args.uk_model_version,
    }
    core_model_versions = {
        country: version for country, version in named_model_versions.items() if version
    }
    if core_model_versions and args.check != "core":
        raise ValueError(
            "--us-model-version and --uk-model-version name a country's version "
            "for the core check: each needs --check core."
        )
    target_branch = target_branch_of(args.ref)
    if target_branch is not None and args.ref_protected == "true":
        # The App that pushes may skip the review the branch's rules ask for.
        raise ValueError(
            f"{target_branch!r} is protected. Start the run from a pull "
            "request's branch instead."
        )
    one_check = args.check in ("combined", "core") or (
        args.check == "models" and args.country != "both"
    )
    if target_branch is not None and not one_check:
        # The checks run side by side, and each would push to the branch: the
        # second push would be refused after a long check.
        raise ValueError(
            f"A run on {target_branch!r} makes one certification: choose check "
            "combined, check core, or check models with one country."
        )
    return target_branch, core_model_versions


def _cmd_plan(args: argparse.Namespace) -> int:
    target_branch, core_model_versions = checked_plan_options(args)
    bundle = json.loads(Path(BUNDLE_PATH).read_text())
    countries = list(COUNTRIES) if args.country == "both" else [args.country]

    def pull_request_from(branch: str) -> bool:
        return pull_request_exists(args.repository, branch)

    entries = []
    if args.check in ("all", "models"):
        entries = plan_countries(
            bundle,
            countries=countries,
            model_version=args.model_version or None,
            newest_version=newest_pypi_version,
            pull_request_exists=pull_request_from,
            branch_exists=remote_branch_exists,
            target_branch=target_branch,
        )
    core = None
    if args.core_entry is not None:
        # core_approval.py chose it, or found nothing to check (null).
        core = json.loads(args.core_entry)
    elif args.check == "combined":
        raise ValueError("The combined check needs --core-entry.")
    elif args.check in ("all", "core"):
        # Both countries, whichever --country names: one core serves both.
        core = plan_core(
            bundle,
            core_version=args.core_version or None,
            model_versions=core_model_versions,
            newest_version=newest_pypi_version,
            pull_request_exists=pull_request_from,
            branch_exists=remote_branch_exists,
            target_branch=target_branch,
        )
    to_check = [entry for entry in entries if entry["action"] == "check"]
    unplanned = [entry["country"] for entry in entries if entry["action"] == "error"]
    if core is not None and core["action"] == "error":
        unplanned.append("core")
    write_outputs(
        args.github_output,
        {
            "matrix": json.dumps(to_check, separators=(",", ":"), sort_keys=True),
            "any": "true" if to_check else "false",
            "core_entry": json.dumps(core, separators=(",", ":"), sort_keys=True),
            "core_any": (
                "true" if core is not None and core["action"] == "check" else "false"
            ),
            "build_checks": json.dumps(
                plan_build_checks(to_check, core), separators=(",", ":"), sort_keys=True
            ),
            "unplanned": ",".join(unplanned),
        },
    )
    write_summary(
        (_summary(entries) if entries else "")
        + (("\n" if entries else "") + _core_summary(core) if core is not None else "")
    )
    return 0


def _cmd_build_checks(args: argparse.Namespace) -> int:
    entry = json.loads(args.entry)
    # The plan chose a branch with no pull request, so this run made it.
    if entry["opens_pull_request"] and pull_request_exists(
        args.repository, entry["branch"]
    ):
        write_outputs(args.github_output, {"certified": "true"})
        print(
            f"{entry['branch']} already has a pull request, so nothing is left to do."
        )
        return 0
    failed = []
    for given in args.result:
        name, _, result = given.partition("=")
        country, _, kind = name.partition("/")
        if country not in COUNTRIES or kind not in BUILD_KINDS:
            raise ValueError(f"{name!r} is not a country's build, such as us/national.")
        try:
            json.loads(result)
        except ValueError:
            failed.append(build_label(country, kind))
            continue
        path = Path(args.results_dir) / country / f"{kind}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(result + "\n")
    if failed:
        names = ", ".join(failed)
        write_outputs(args.github_output, {"failed": names})
        print(
            f"::error::No passing compatibility check of the {names}. "
            "Its own job in this run says why."
        )
        return 1
    changed = ", ".join(changed_pins(entry, json.loads(Path(BUNDLE_PATH).read_text())))
    if changed:
        write_outputs(args.github_output, {"changed_pins": changed})
        print(
            f"::error::The bundle's pins changed after this run was planned: {changed}. "
            "Nothing was certified. Start the workflow again."
        )
        return 1
    return 0


def _outcome(args: argparse.Namespace) -> tuple[str, Optional[str]]:
    if args.outcome is not None:
        return args.outcome, args.failed_step
    return outcome_of(
        args.certify_outcome or "",
        args.pull_request_outcome or "",
        args.job_status or "",
        args.failed_build_checks or "",
    )


def _core_outcome(args: argparse.Namespace) -> tuple[str, Optional[str], Optional[str]]:
    if args.outcome is not None:
        return args.outcome, args.failed_step, args.failed_country
    return core_outcome_of(
        us_certify=args.us_certify_outcome or "",
        us_commit=args.us_commit_outcome or "",
        uk_certify=args.uk_certify_outcome or "",
        uk_commit=args.uk_commit_outcome or "",
        pull_request=args.pull_request_outcome or "",
        job_status=args.job_status or "",
        failed_build_checks=args.failed_build_checks or "",
    )


def _is_core(entry: Mapping[str, Any]) -> bool:
    return entry.get("kind") == "core"


def _cmd_report(args: argparse.Namespace) -> int:
    entry = json.loads(args.entry)
    # A job planned before branch runs existed has no such key, and ran on main.
    if not entry.get("opens_pull_request", True):
        # The issues say whether main's pins pass. Whoever started the run
        # sees a branch's result in the run itself.
        print(f"This run is on {entry['branch']}, so it changes no failure issue.")
        return 0
    if _is_core(entry):
        outcome, failed_step, failed_country = _core_outcome(args)
        report_core(
            entry,
            outcome=outcome,
            failed_step=failed_step,
            failed_country=failed_country,
            run_url=args.run_url,
            repository=args.repository,
            issues=GitHubIssues(),
            pull_request=args.pull_request,
        )
        return 0
    outcome, failed_step = _outcome(args)
    report(
        entry,
        outcome=outcome,
        failed_step=failed_step,
        run_url=args.run_url,
        repository=args.repository,
        issues=GitHubIssues(),
        pull_request=args.pull_request,
    )
    return 0


def _cmd_core_body(args: argparse.Namespace) -> int:
    entry = json.loads(args.entry)
    if not _is_core(entry):
        raise ValueError("core-body needs the core check's entry.")
    if len(args.body) != len(COUNTRIES):
        raise ValueError(
            f"Give one --body per country, in the order {', '.join(COUNTRIES)}."
        )
    bodies = {
        country: Path(body).read_text() for country, body in zip(COUNTRIES, args.body)
    }
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(core_pull_request_body(entry, bodies))
    return 0


def _cmd_core_title(args: argparse.Namespace) -> int:
    entry = json.loads(args.entry)
    if not _is_core(entry):
        raise ValueError("core-title needs the core check's entry.")
    print(core_pull_request_title(entry))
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
    parser.add_argument(
        "--failed-build-checks",
        help="The builds whose own check jobs did not pass, with the steps' outcomes",
    )
    parser.add_argument("--pull-request", help="The certification pull request's URL")
    parser.add_argument("--run-url", required=True)
    # The core check's steps, in the order the core job runs them.
    for country in COUNTRIES:
        label = COUNTRY_LABELS[country]
        parser.add_argument(
            f"--{country}-certify-outcome",
            help=f"Core check: the {label} certification step's outcome",
        )
        parser.add_argument(
            f"--{country}-commit-outcome",
            help=f"Core check: the {label} commit step's outcome",
        )
    parser.add_argument(
        "--failed-country",
        choices=COUNTRIES,
        help="Core check, with --outcome failed: the country whose step failed",
    )


def add_plan_options(parser: argparse.ArgumentParser) -> None:
    """The options that say what a run checks."""

    parser.add_argument(
        "--check",
        choices=CHECKS,
        default="all",
        help="combined: core and both models together, as scheduled runs do. "
        "The model checks, the core check, or both of those (all, the default)",
    )
    parser.add_argument("--country", choices=("both", *COUNTRIES), default="both")
    parser.add_argument(
        "--model-version",
        help="Check this model version (one country, --check models)",
    )
    parser.add_argument("--core-version", help="Check this core version (--check core)")
    for country in COUNTRIES:
        parser.add_argument(
            f"--{country}-model-version",
            help=f"Move the {COUNTRY_LABELS[country]} model to this version in the "
            "core check, instead of keeping its pinned one (--check core)",
        )
    parser.add_argument(
        "--ref",
        default=f"refs/heads/{MAIN_BRANCH}",
        help="The full name of the branch the run started from (GITHUB_REF). "
        "Any branch but main takes the result itself, and the run makes one "
        "check: combined, core, or models with one country",
    )
    parser.add_argument(
        "--ref-protected",
        choices=("true", "false"),
        default="false",
        help="Whether rules protect that branch (GITHUB_REF_PROTECTED). A "
        "protected branch other than main is refused",
    )
    parser.add_argument("--repository", required=True, help="owner/name")
    parser.add_argument("--github-output", help="Append the outputs to this file")


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    plan = commands.add_parser(
        "plan", help="Choose the model version per country and the core version"
    )
    add_plan_options(plan)
    plan.add_argument(
        "--core-entry",
        help="The core check that core_approval.py chose, as JSON, or null for "
        "none. Without it, the plan chooses the core version itself",
    )
    plan.set_defaults(handler=_cmd_plan)

    build_checks = commands.add_parser(
        "build-checks", help="Write the build checks' results for certify-build"
    )
    build_checks.add_argument(
        "--entry", required=True, help="The planned check's entry, as JSON"
    )
    build_checks.add_argument("--repository", required=True, help="owner/name")
    build_checks.add_argument(
        "--result",
        action="append",
        required=True,
        metavar="COUNTRY/BUILD=RESULT",
        help="What one build's job passed on, empty when it did not pass: "
        "us/national=<JSON>",
    )
    build_checks.add_argument("--results-dir", required=True)
    build_checks.add_argument("--github-output", help="Append the outputs to this file")
    build_checks.set_defaults(handler=_cmd_build_checks)

    report_command = commands.add_parser(
        "report", help="Open, update or close the country's failure issue"
    )
    _add_outcome_options(report_command)
    report_command.add_argument("--repository", required=True, help="owner/name")
    report_command.set_defaults(handler=_cmd_report)

    core_body = commands.add_parser(
        "core-body", help="Write the core check's pull request body"
    )
    core_body.add_argument("--entry", required=True, help="The core entry, as JSON")
    core_body.add_argument(
        "--body",
        action="append",
        default=[],
        help="A country's certify-build body: the US's, then the UK's",
    )
    core_body.add_argument("--out", required=True)
    core_body.set_defaults(handler=_cmd_core_body)

    core_title = commands.add_parser(
        "core-title", help="Print the core check's pull request title"
    )
    core_title.add_argument("--entry", required=True, help="The core entry, as JSON")
    core_title.set_defaults(handler=_cmd_core_title)

    args = parser.parse_args(argv)
    if (
        args.command == "report"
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
