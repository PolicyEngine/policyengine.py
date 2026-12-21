"""Certify a Microcosm build of either country into the bundle, on a branch.

``python scripts/bundle.py certify-build`` prepares the certification pull
request for one country's Microcosm national build, and the local-area build
its regions use, named by release and build:

1. refuse if an open pull request or a branch already certifies these builds
   for this model version (``--skip-writer-check WHY`` skips this); the
   branch is ``certify/<country>/<national>/<local area>/<package>-<version>``,
   as the scheduled workflow names its branches;
2. read each build from its own folder, ``releases/<release>/<build>/``, at
   the commit that published it, after checking that ``releases.json`` at
   ``main`` lists the build and has not withdrawn it, and check that the disk
   has room for the files the compatibility check downloads;
3. ``scripts/bundle.py check-compatibility`` for each build made with another
   model version and, with ``--core-version``, each build made on another
   core, whose record certification then takes as its compatibility basis; a
   build made with the model version (and, with ``--core-version``, on that
   core) is certified on that basis, with no check;
4. ``scripts/bundle.py certify-data`` with the national build and the chosen
   regional route;
5. ``uv lock`` and ``scripts/release_lock.py``;
6. ``scripts/bundle.py generate --include-tros``, the rewrite of the
   certified constants the tests pin (then ``ruff format`` on those files),
   the household snapshots, then
   ``scripts/bundle.py check --published-spm --include-tros --strict-tros``;
7. a commit on a new branch in a new worktree, and a pull request body that
   lists every judgment left to a person. ``--push`` pushes the branch and
   ``--open-pr`` opens a draft pull request into ``--pr-base`` (``main``
   unless named). It never merges or releases.

``--in-place`` changes the files of this checkout instead, and makes no
worktree, branch or commit, for a job that commits the result itself. It
writes the paths it changed, one per line, to
``<output dir>/<checkout name>.changed-paths.txt`` beside the pull request
body, for ``git add --pathspec-from-file``.

Step 3 can run on other machines, one build on each. ``--check-only national``
or ``--check-only local-area`` runs that build's check alone, changes nothing
in the checkout, and writes its result to ``<output dir>/national.json`` or
``<output dir>/local-area.json``: the build's manifest address, and its record
or null when the build needs no check. ``--check-results DIR`` then certifies
on both builds' results and runs no check. A result that is missing, or that
is for another build, is refused.

The model version defaults to the one the national build was made with, and
the core to the bundle's pin (``--core-version`` names another and moves the
pin). The core pin is shared: when another country's certificate names the
core pinned before this run moves it, the strict check in step 6 leaves out
only that comparison (``--pending-core-country``), the household snapshots
are left to that country's run, the output and pull request body name the
country, and ``--push`` and ``--open-pr`` are refused
until a run for that country in the same checkout certifies it for the new
core. Each build is pinned at the last commit of its ``release_manifest.json``
on ``main``, since a build folder never changes after it is published;
``--national-data-commit`` and ``--local-area-data-commit`` name another
commit on ``main`` that holds the folder.

Regional routes (pick one):

``--local-area-build BUILD``  route regions to this local-area build
``--keep-regional-release``   keep the local-area build the bundle routes to
``--drop-regional-release``   route no regions to a local-area build

It runs no tests beyond regenerating the household snapshots; the pull
request's CI runs them. Private builds (the UK) need ``HUGGING_FACE_TOKEN``
or ``HF_TOKEN``; it also needs ``uv``, PyPI and, for the one-writer check and
the pull request, ``gh``.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, NamedTuple, Optional

import requests

REPO_ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(REPO_ROOT / "src"))

# This process reads builds and runs .py's commands, and needs no country
# model, so it skips them while importing .py. The setting is read once, at
# that import, and is put back as it was for the commands this process runs.
_SKIP_COUNTRY_IMPORTS = "POLICYENGINE_SKIP_COUNTRY_IMPORTS"
_caller_skip_setting = os.environ.get(_SKIP_COUNTRY_IMPORTS)
os.environ[_SKIP_COUNTRY_IMPORTS] = "1"
try:
    from policyengine.provenance.certification import (  # noqa: E402
        COUNTRY_MODEL_PACKAGES,
        MICROCOSM_RELEASE_REPOS,
        core_claim_warning,
    )
    from policyengine.provenance.manifest import (  # noqa: E402
        HF_REQUEST_TIMEOUT_SECONDS,
        RELEASE_FOLDER_NAME,
        RELEASE_MANIFEST_NAME,
        RELEASES_FOLDER,
        RELEASES_RECORD_NAME,
        RELEASES_RECORD_REVISION,
        DataReleaseManifest,
        ReleaseBuildFolderError,
        check_build_listed,
        release_build_id,
    )
finally:
    if _caller_skip_setting is None:
        os.environ.pop(_SKIP_COUNTRY_IMPORTS, None)
    else:
        os.environ[_SKIP_COUNTRY_IMPORTS] = _caller_skip_setting

PEPY_REPO = "PolicyEngine/policyengine.py"
#: The interpreter the certified environment is made with.
PEPY_PYTHON = "3.13"
HUB = "https://huggingface.co"
#: A full commit ID. A branch moves, and a short ID can be ambiguous.
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")
BUNDLE_MANIFEST = "src/policyengine/data/bundle/manifest.json"
#: The compatibility records ``check-compatibility`` writes, one per country.
COMPATIBILITY_RECORD = "src/policyengine/data/compatibility/{country}.json"
SNAPSHOT_DIR = "tests/fixtures/household_calculator_snapshots"
#: Test files that pin the certified builds and model versions as literals.
CONSTANT_FILES = (
    "tests/test_models.py",
    "tests/test_release_manifests.py",
    "tests/test_spm_bundle_tooling.py",
    "tests/test_uk_regions.py",
    "tests/test_us_regions.py",
)
#: A quoted certified value: ``"2.125.1"``, ``"@<commit>"``, ``"/<build>/"``.
CONSTANT_PATTERN = r'(?P<pre>["@/-]){old}(?P<post>["/])'
#: Free disk kept beyond the builds' files: the certified environment, the
#: compatibility check's throwaway environment and the lock (decimal bytes).
DISK_MARGIN_BYTES = 5_000_000_000
#: What .py's commands never get from this process: the caller's environment
#: selectors, with which uv would sync, install into or run another project's
#: environment.
WITHHELD_ENVIRONMENT = frozenset({"UV_PROJECT_ENVIRONMENT", "VIRTUAL_ENV"})
#: Hugging Face tokens, withheld from steps that only install or resolve
#: packages.
HF_TOKEN_ENVIRONMENT = frozenset(
    {
        "HF_TOKEN",
        "HUGGING_FACE_TOKEN",
        "HUGGINGFACE_HUB_TOKEN",
        "HUGGING_FACE_HUB_TOKEN",
    }
)
#: The builds ``--check-only`` names, which name the result files too.
NATIONAL, LOCAL_AREA = "national", "local-area"
#: A commit trailer's co-author: one line, ``Name <email>``.
CO_AUTHOR_PATTERN = re.compile(r"^[^<>\n]+ <[^<>\s@]+@[^<>\s]+>$")


class CertifyError(RuntimeError):
    """A refusal the operator must act on."""


class BuildPin(NamedTuple):
    """A build in its own folder, and the commit it is read at."""

    release: str
    build: str
    commit: str


def build_folder(release: str, build: str) -> str:
    return f"{RELEASES_FOLDER}/{release}/{build}"


def folder_manifest_path(release: str, build: str) -> str:
    return f"{build_folder(release, build)}/{RELEASE_MANIFEST_NAME}"


def manifest_uri(repo: str, release: str, build: str, commit: str) -> str:
    """The build's folder manifest at ``commit``, as ``certify-data`` takes it."""

    return f"hf://dataset/{repo}@{commit}/{folder_manifest_path(release, build)}"


def folder_reference(uri: Optional[str], repo: str) -> Optional[BuildPin]:
    """The build a folder manifest URI in ``repo`` names, or ``None`` for any
    other URI (a tagged manifest, another repository)."""

    pattern = re.compile(
        rf"^hf://dataset/{re.escape(repo)}@(?P<commit>[^/@]+)"
        rf"/{RELEASES_FOLDER}/(?P<release>[^/]+)/(?P<build>[^/]+)"
        rf"/{re.escape(RELEASE_MANIFEST_NAME)}$"
    )
    match = pattern.match(uri or "")
    if match is None:
        return None
    return BuildPin(match["release"], match["build"], match["commit"])


@dataclass(frozen=True)
class PublishedBuild:
    """A build read from its own folder, and what it was made with."""

    repo: str
    release: str
    build: str
    commit: str
    model: str
    core: str
    folder_bytes: int
    manifest: DataReleaseManifest

    @property
    def pin(self) -> BuildPin:
        return BuildPin(self.release, self.build, self.commit)

    @property
    def manifest_uri(self) -> str:
        return manifest_uri(self.repo, self.release, self.build, self.commit)


# --- Reading builds from the Hub -------------------------------------------


def hub_token() -> Optional[str]:
    return os.environ.get("HUGGING_FACE_TOKEN") or os.environ.get("HF_TOKEN")


class Hub:
    """Reads a dataset repository on the Hugging Face Hub over HTTP."""

    def __init__(self, token: Optional[str] = None, session: Any = None) -> None:
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.session = requests if session is None else session

    def _answer(self, method: str, url: str, what: str, **kwargs: Any) -> Any:
        try:
            response = getattr(self.session, method)(
                url,
                headers=self.headers,
                timeout=HF_REQUEST_TIMEOUT_SECONDS,
                **kwargs,
            )
        except requests.RequestException as error:
            raise CertifyError(f"could not read {what}: {error}") from error
        if response.status_code != 200:
            raise CertifyError(
                f"could not read {what} ({response.status_code}) from {url}."
            )
        return response

    @staticmethod
    def _json(response: Any, what: str) -> Any:
        try:
            return response.json()
        except ValueError as error:
            raise CertifyError(f"the Hub's answer for {what} is not JSON.") from error

    def file(self, repo: str, path: str, revision: str) -> bytes:
        url = f"{HUB}/datasets/{repo}/resolve/{revision}/{path}"
        content: bytes = self._answer(
            "get", url, f"{path} at {revision} in {repo}"
        ).content
        return content

    def last_commit(self, repo: str, path: str) -> str:
        """The last commit of ``path`` on ``main``."""

        url = f"{HUB}/api/datasets/{repo}/paths-info/{RELEASES_RECORD_REVISION}"
        what = f"which commit published {path} in {repo}"
        entries = self._json(
            self._answer("post", url, what, data={"paths": path, "expand": "true"}),
            what,
        )
        for entry in entries if isinstance(entries, list) else ():
            commit = (entry.get("lastCommit") or {}).get("id")
            if entry.get("path") == path and COMMIT_PATTERN.match(str(commit or "")):
                return str(commit)
        raise CertifyError(
            f"{repo} has no {path} on {RELEASES_RECORD_REVISION}, so the build "
            "has no folder to certify from."
        )

    def commit_on_main(self, repo: str, commit: str) -> bool:
        """Whether ``commit`` is in ``main``'s history, page by page."""

        url: Optional[str] = (
            f"{HUB}/api/datasets/{repo}/commits/{RELEASES_RECORD_REVISION}"
        )
        while url:
            what = f"main's history in {repo}"
            response = self._answer("get", url, what)
            if any(entry.get("id") == commit for entry in self._json(response, what)):
                return True
            url = (getattr(response, "links", None) or {}).get("next", {}).get("url")
        return False

    def folder_bytes(self, repo: str, folder: str, revision: str) -> int:
        """The total size of the files in ``folder`` at ``revision``."""

        url: Optional[str] = f"{HUB}/api/datasets/{repo}/tree/{revision}/{folder}"
        total = 0
        while url:
            what = f"the files of {folder} in {repo}"
            response = self._answer("get", url, what)
            total += sum(
                int(entry.get("size") or 0)
                for entry in self._json(response, what)
                if entry.get("type") == "file"
            )
            url = (getattr(response, "links", None) or {}).get("next", {}).get("url")
        return total


def read_published_build(
    hub: Hub,
    country: str,
    release: str,
    build: str,
    *,
    commit: Optional[str] = None,
) -> PublishedBuild:
    """Build ``build`` of ``release``, read from its own folder.

    ``releases.json`` at ``main`` must list the build and not have withdrawn
    it. The build is pinned at ``commit``, which must be in ``main``'s
    history, or else at the commit that published its folder, and its
    manifest there must name the release and the build and record the
    packages it was made with.
    """

    repo = MICROCOSM_RELEASE_REPOS[country]
    record = hub.file(repo, RELEASES_RECORD_NAME, RELEASES_RECORD_REVISION)
    try:
        check_build_listed(record, release=release, build=build)
    except ReleaseBuildFolderError as error:
        raise CertifyError(f"{repo}: {error}") from error
    path = folder_manifest_path(release, build)
    if commit is None:
        commit = hub.last_commit(repo, path)
    elif not hub.commit_on_main(repo, commit):
        raise CertifyError(
            f"commit {commit} is not in main's history in {repo}; pin a commit "
            "on main that holds the build's folder."
        )
    try:
        manifest = DataReleaseManifest.model_validate(
            json.loads(hub.file(repo, path, commit))
        )
    except ValueError as error:
        raise CertifyError(f"{path} at {commit} is not a release manifest.") from error
    named = (manifest.release, release_build_id(manifest.build))
    if named != (release, build):
        raise CertifyError(
            f"{path} at {commit} names release {named[0]!r} and build {named[1]!r}."
        )
    details = manifest.build
    model = details.built_with_model_package if details else None
    core = details.built_with_core_package if details else None
    if model is None or not model.version:
        raise CertifyError(f"{path} at {commit} records no built_with_model_package.")
    if core is None or not core.version:
        raise CertifyError(f"{path} at {commit} records no built_with_core_package.")
    return PublishedBuild(
        repo=repo,
        release=release,
        build=build,
        commit=commit,
        model=model.version,
        core=core.version,
        folder_bytes=hub.folder_bytes(repo, build_folder(release, build), commit),
        manifest=manifest,
    )


# --- What the bundle pins now ----------------------------------------------


def pinned_national(record: Mapping[str, Any], repo: str) -> Optional[BuildPin]:
    """The national build the bundle's record certifies, when it is a build in
    its own folder in ``repo``."""

    package = record.get("data_package") or {}
    if package.get("repo_id") != repo:
        return None
    match = re.match(
        rf"^{RELEASES_FOLDER}/(?P<release>[^/]+)/(?P<build>[^/]+)"
        rf"/{re.escape(RELEASE_MANIFEST_NAME)}$",
        package.get("release_manifest_path") or "",
    )
    revision = package.get("release_manifest_revision")
    if match is None or not revision:
        return None
    return BuildPin(match["release"], match["build"], revision)


def pinned_local_area(record: Mapping[str, Any], repo: str) -> Optional[BuildPin]:
    """The local-area build the bundle's record routes regions to, when it is
    a build in its own folder in ``repo``."""

    return folder_reference(record.get("regional_source_manifest_uri"), repo)


def default_release(given: Optional[str], pinned: Optional[BuildPin], flag: str) -> str:
    if given:
        return given
    if pinned is None:
        raise CertifyError(
            f"the bundle pins no build in its own folder to take the release "
            f"name from; name it with {flag}."
        )
    return pinned.release


# --- Running .py's commands -------------------------------------------------


def policyengine_py_environment(*, credentials: bool = True) -> dict[str, str]:
    """This process's environment, less what .py's commands must not see.

    ``credentials=False`` also withholds the Hugging Face tokens, for steps
    that only install or resolve packages.
    """

    withheld = WITHHELD_ENVIRONMENT | (
        frozenset() if credentials else HF_TOKEN_ENVIRONMENT
    )
    return {key: value for key, value in os.environ.items() if key not in withheld}


def public_command(argv: Sequence[str], checkout: Path, *, home: Path) -> str:
    """A command as the pull request body shows it.

    A path in the checkout is shown relative to it, one beside it starting
    ``../``, and one under the home directory starting ``~/``, so the body
    names no one's folders.
    """

    prefixes = (
        (f"{checkout}/", ""),
        (f"{checkout.parent}/", "../"),
        (f"{home}/", "~/"),
    )
    shown = []
    for argument in argv:
        for prefix, replacement in prefixes:
            argument = argument.replace(prefix, replacement)
        shown.append(argument)
    return shlex.join(shown)


class Shell:
    """Runs commands in the checkout being certified, logging their output."""

    def __init__(self, cwd: Path, log: Path) -> None:
        self.cwd = cwd
        self.log = log
        self.argvs: list[list[str]] = []

    def public_commands(self, *, home: Optional[Path] = None) -> list[str]:
        home = Path.home() if home is None else home
        return [public_command(argv, self.cwd, home=home) for argv in self.argvs]

    def __call__(
        self,
        argv: list[str],
        *,
        step: str,
        env: Optional[dict[str, str]] = None,
        check: bool = True,
        credentials: bool = True,
        show_output: bool = False,
    ) -> subprocess.CompletedProcess:
        line = shlex.join(argv)
        self.argvs.append(list(argv))
        print(f"$ {line}", flush=True)
        started = time.monotonic()
        output: list[str] = []
        self.log.parent.mkdir(parents=True, exist_ok=True)
        with self.log.open("a") as handle:
            handle.write(f"\n# {step}: $ {line}\n")
            handle.flush()
            with subprocess.Popen(
                argv,
                cwd=self.cwd,
                env={
                    **policyengine_py_environment(credentials=credentials),
                    **(env or {}),
                },
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
            ) as process:
                for text in process.stdout or ():
                    handle.write(text)
                    handle.flush()
                    output.append(text)
                    if show_output:
                        print(text, end="", flush=True)
                returncode = process.wait()
        print(
            f"[done] {step}: {time.monotonic() - started:.1f}s (exit {returncode})",
            flush=True,
        )
        result = subprocess.CompletedProcess(argv, returncode, "".join(output), "")
        if check and returncode != 0:
            tail = "\n".join(result.stdout.splitlines()[-25:])
            raise CertifyError(f"{step} exited {returncode}:\n{tail}")
        return result


def git(checkout: Path, *arguments: str) -> str:
    return subprocess.check_output(["git", *arguments], cwd=checkout, text=True)


# --- Checks before anything is written --------------------------------------


def writer_check(
    checkout: Path,
    branch: str,
    national_build: str,
    model_label: str,
    local_area_build: Optional[str] = None,
) -> list[str]:
    """Open pull requests or branches already certifying these builds for this
    model version.

    A writer is an open pull request whose title or body names the national
    build, the local-area build (when there is one) and ``model_label``
    (``"<model package> <version>"``), an open pull request from ``branch``,
    or ``branch`` on ``origin``. A listing that cannot be read refuses rather
    than passing.
    """

    found = []
    listing = subprocess.run(
        [
            "gh", "pr", "list", "--repo", PEPY_REPO, "--state", "open",
            "--limit", "1000", "--json", "number,title,body,headRefName",
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )  # fmt: skip
    if listing.returncode != 0:
        raise CertifyError(
            "could not list .py pull requests to check for another writer "
            f"({listing.stderr.strip()[:200]}); retry, or pass "
            "--skip-writer-check with a reason."
        )
    for pull_request in json.loads(listing.stdout or "[]"):
        text = f"{pull_request.get('title') or ''}\n{pull_request.get('body') or ''}"
        names_same = (
            national_build in text
            and model_label in text
            and (local_area_build is None or local_area_build in text)
        )
        if names_same or pull_request.get("headRefName") == branch:
            found.append(
                f"#{pull_request['number']} {pull_request['title']} "
                f"({pull_request['headRefName']})"
            )
    remote = subprocess.run(
        ["git", "ls-remote", "--heads", "origin", f"refs/heads/{branch}"],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    if remote.returncode != 0:
        raise CertifyError(
            "could not list .py branches to check for another writer "
            f"({remote.stderr.strip()[:200]}); retry, or pass "
            "--skip-writer-check with a reason."
        )
    if remote.stdout.strip():
        found.append(f"branch {branch} exists on origin")
    return found


def check_free_disk(directory: Path, needed: int) -> int:
    """Refuse before any download when ``directory``'s disk has less free
    space than ``needed`` bytes; returns the free bytes."""

    while not directory.exists():
        directory = directory.parent
    free = shutil.disk_usage(directory).free
    if free < needed:
        raise CertifyError(
            f"{directory} has {free / 1e9:.1f} GB free; certifying these builds "
            f"needs {needed / 1e9:.1f} GB (their files and "
            f"{DISK_MARGIN_BYTES / 1e9:g} GB for the environments)."
        )
    return free


def tracked_changes(checkout: Path) -> list[str]:
    output = git(checkout, "status", "--porcelain", "--untracked-files=no", "-z")
    return [entry[3:] for entry in output.split("\0") if entry]


# --- Files certification changes ---------------------------------------------


def changelog_fragment(country: str, national_build: str) -> str:
    """The fragment ``certify-data`` writes."""

    return f"changelog.d/certify-{country}-{national_build}.changed.md"


def certification_path(relative: str, country: str, national_build: str) -> bool:
    """A file this command may change: generated files only."""

    if relative.startswith(f"{SNAPSHOT_DIR}/") and relative.endswith(".json"):
        return "/" not in relative.removeprefix(f"{SNAPSHOT_DIR}/")
    return relative in {
        "pyproject.toml",
        "uv.lock",
        *CONSTANT_FILES,
        changelog_fragment(country, national_build),
        BUNDLE_MANIFEST,
        COMPATIBILITY_RECORD.format(country=country),
        "src/policyengine/data/bundle/uk.trace.tro.jsonld",
        "src/policyengine/data/bundle/us.trace.tro.jsonld",
    }


def certification_changes(
    checkout: Path, country: str, national_build: str
) -> list[str]:
    """The files to commit: every tracked change, and the new files
    certification writes. Refuses any tracked change it did not make."""

    tracked = [
        path
        for path in git(checkout, "diff", "--name-only", "-z", "HEAD").split("\0")
        if path
    ]
    unexpected = [
        path
        for path in tracked
        if not certification_path(path, country, national_build)
    ]
    if unexpected:
        raise CertifyError(
            "files certification does not write have changed; refusing to "
            "commit: " + ", ".join(unexpected)
        )
    untracked = git(checkout, "ls-files", "--others", "--exclude-standard", "-z")
    new = {
        changelog_fragment(country, national_build),
        COMPATIBILITY_RECORD.format(country=country),
    }
    return sorted(
        set(tracked) | {path for path in untracked.split("\0") if path in new}
    )


def certified_values(record: Mapping[str, Any]) -> dict[str, Optional[str]]:
    certification = record.get("certification") or {}
    data = record.get("data_package") or {}
    return {
        "build_id": certification.get("data_build_id"),
        "revision": data.get("release_manifest_revision"),
        "model": (record.get("model_package") or {}).get("version"),
        "built_with": certification.get("built_with_model_version"),
        "data": data.get("version"),
    }


#: The certified values whose quoted literals the tests pin, national first.
CERTIFIED_KEYS = ("build_id", "revision", "model", "built_with", "data")


def ambiguous_constants(
    old_record: Mapping[str, Any], new_record: Mapping[str, Any]
) -> dict[str, list[str]]:
    """Old certified values that now stand for more than one value, such as a
    model version the build was also made with, certified for a new model on
    the same build. A literal rewrite cannot tell their constants apart."""

    old, new = certified_values(old_record), certified_values(new_record)
    targets: dict[str, set[str]] = {}
    for key in CERTIFIED_KEYS:
        before, after = old[key], new[key]
        if before and after:
            targets.setdefault(before, set()).add(after)
    return {
        before: sorted(afters) for before, afters in targets.items() if len(afters) > 1
    }


def constant_replacements(
    old_record: Mapping[str, Any],
    new_record: Mapping[str, Any],
    old_local_area: Optional[BuildPin],
    new_local_area: Optional[BuildPin],
) -> list[tuple[str, str]]:
    """Old certified values and their new ones, national first.

    The local-area build's name and commit move only when the bundle routed
    regions to one before and routes them to one now. A local-area commit
    shared with the old or new national build is left alone, since a literal
    rewrite cannot tell the two builds' constants apart.
    """

    old, new = certified_values(old_record), certified_values(new_record)
    ambiguous = ambiguous_constants(old_record, new_record)
    pairs: list[tuple[str, str]] = []
    for key in CERTIFIED_KEYS:
        before, after = old[key], new[key]
        if before and after and before != after and before not in ambiguous:
            pairs.append((before, after))
    if old_local_area is not None and new_local_area is not None:
        national_commits = {
            commit for commit in (old["revision"], new["revision"]) if commit
        }
        if old_local_area.build != new_local_area.build:
            pairs.append((old_local_area.build, new_local_area.build))
        if (
            old_local_area.commit != new_local_area.commit
            and old_local_area.commit not in national_commits
        ):
            pairs.append((old_local_area.commit, new_local_area.commit))
    seen: set[str] = set()
    unique: list[tuple[str, str]] = []
    for before, after in pairs:
        if before not in seen:
            seen.add(before)
            unique.append((before, after))
    return unique


#: The tests in ``BASIS_TEST_FILE`` that read a country's packaged
#: certificate and assert its basis.
BASIS_TEST_FILE = "tests/test_release_manifests.py"
BASIS_TESTS = {
    "us": ("test__given_us_manifest__then_has_pinned_model_and_data_packages",),
    "uk": (
        "test__given_uk_manifest__then_has_pinned_model_and_data_packages",
        "test__given_manifest_certification__then_release_bundle_exposes_it",
    ),
}


def rewrite_basis_constant(
    checkout: Path, country: str, old_basis: Optional[str], new_basis: Optional[str]
) -> Optional[bool]:
    """Move the basis literal in each test that asserts ``country``'s
    packaged basis (``BASIS_TESTS``).

    The same literals name other bases, and fixture keys, elsewhere in the
    file, so only those tests change. Returns ``None`` when the basis does
    not move or the file is absent, ``True`` once every one is rewritten, and
    ``False`` when a test or its literal is not there, which is left to a
    person.
    """

    if not old_basis or not new_basis or old_basis == new_basis:
        return None
    path = checkout / BASIS_TEST_FILE
    if not path.exists():
        return None
    lines = path.read_text().splitlines(keepends=True)
    literal = f'"{old_basis}"'
    every_one = True
    for name in BASIS_TESTS.get(country, ()):
        definition = f"def {name}("
        start = next(
            (
                index
                for index, line in enumerate(lines)
                if line.lstrip().startswith(definition)
            ),
            None,
        )
        if start is None:
            every_one = False
            continue
        indent = len(lines[start]) - len(lines[start].lstrip())
        end = start + 1
        while end < len(lines) and (
            not lines[end].strip()
            or len(lines[end]) - len(lines[end].lstrip()) > indent
        ):
            end += 1
        test = "".join(lines[start:end])
        if literal not in test:
            every_one = False
            continue
        rewritten = test.replace(literal, f'"{new_basis}"').splitlines(keepends=True)
        lines[start:end] = rewritten
    path.write_text("".join(lines))
    return every_one


def other_country_values(bundle: Mapping[str, Any], country: str) -> set[str]:
    """Every value the bundle certifies for the other countries: their
    builds, commits, model and data versions and local-area builds."""

    values: set[str] = set()
    for other_country, other_record in (bundle.get("data_releases") or {}).items():
        if other_country == country:
            continue
        values.update(
            value for value in certified_values(other_record).values() if value
        )
        other_repo = MICROCOSM_RELEASE_REPOS.get(other_country)
        other_local_area = (
            pinned_local_area(other_record, other_repo) if other_repo else None
        )
        if other_local_area is not None:
            values.update((other_local_area.build, other_local_area.commit))
    return values


def countries_still_on_core(
    bundle: Mapping[str, Any], country: str, previous_core: str
) -> list[str]:
    """The other countries whose certificates name ``previous_core``, the core
    pinned before this run moves the pin, and which must be certified for the
    new core in the same checkout before anything is pushed."""

    return sorted(
        other
        for other, record in (bundle.get("data_releases") or {}).items()
        if other != country
        and (record.get("certification") or {}).get("certified_for_core_version")
        == previous_core
    )


def country_labels(countries: Sequence[str]) -> str:
    return " and ".join(country.upper() for country in countries)


def other_country_command(
    bundle: Mapping[str, Any], country: str, core: str, output_dir: Path
) -> str:
    """The certify-build command that certifies ``country``'s pinned builds and
    model version for ``core`` in the same checkout."""

    record = bundle["data_releases"][country]
    repo = MICROCOSM_RELEASE_REPOS[country]
    national = pinned_national(record, repo)
    argv = ["python", "scripts/bundle.py", "certify-build", "--country", country]
    if national is not None:
        argv += [
            "--national-release", national.release,
            "--national-build", national.build,
            "--national-data-commit", national.commit,
        ]  # fmt: skip
    argv.append(
        "--keep-regional-release"
        if pinned_local_area(record, repo) is not None
        else "--drop-regional-release"
    )
    argv += [
        "--model-version", bundle["packages"][COUNTRY_MODEL_PACKAGES[country]]["version"],
        "--core-version", core, "--in-place", "--output-dir", str(output_dir),
    ]  # fmt: skip
    return shlex.join(argv)


def other_country_steps(
    bundle: Mapping[str, Any],
    countries: Sequence[str],
    core: str,
    checkout: Path,
    output_dir: Path,
) -> str:
    """What to run next when other countries are still on the previous core:
    each country's run in the same checkout, in its own output folder so this
    run's pull request body stays, and a commit of the paths it lists."""

    steps = []
    for country in countries:
        country_output = output_dir / f"{checkout.name}-{country}"
        command = other_country_command(bundle, country, core, country_output)
        changed = country_output / f"{checkout.name}.changed-paths.txt"
        steps.append(
            f"in {checkout}, run `{command}`, then commit the paths it lists in "
            f"{changed}"
        )
    return "; then ".join(steps)


def split_shared_values(
    replacements: Sequence[tuple[str, str]], shared_values: set[str]
) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """The replacements to make, and those left to a person because another
    country's constants hold the same old value."""

    kept = [pair for pair in replacements if pair[0] not in shared_values]
    held = [pair for pair in replacements if pair[0] in shared_values]
    return kept, held


def _keep_quotes_around(after: str) -> Callable[[re.Match[str]], str]:
    """A substitution that puts ``after`` between the matched delimiters."""

    def substitute(match: re.Match[str]) -> str:
        return match["pre"] + after + match["post"]

    return substitute


def rewrite_constants(
    checkout: Path, replacements: Sequence[tuple[str, str]]
) -> list[str]:
    """Rewrite quoted occurrences of old certified values in the constant
    files; returns the files changed."""

    changed = []
    for relative in CONSTANT_FILES if replacements else ():
        path = checkout / relative
        if not path.exists():
            continue
        text = updated = path.read_text()
        for before, after in replacements:
            pattern = re.compile(CONSTANT_PATTERN.format(old=re.escape(before)))
            updated = pattern.sub(_keep_quotes_around(after), updated)
        if updated != text:
            path.write_text(updated)
            changed.append(relative)
    return changed


def shared_local_area_commit(
    old_record: Mapping[str, Any],
    new_record: Mapping[str, Any],
    old_local_area: Optional[BuildPin],
    new_local_area: Optional[BuildPin],
) -> Optional[str]:
    """The old local-area commit when a rewrite cannot tell its constants
    from the national build's: it is also the old or new national commit, and
    the new builds' commits differ. That holds for a kept local-area build
    too, since moving the national commit would move its constants."""

    if old_local_area is None or new_local_area is None:
        return None
    old, new = certified_values(old_record), certified_values(new_record)
    if (
        old_local_area.commit in {old["revision"], new["revision"]}
        and new_local_area.commit != new["revision"]
    ):
        return old_local_area.commit
    return None


def dropped_overlays(
    country: str, old_bundle: Mapping[str, Any], new_bundle: Mapping[str, Any]
) -> list[str]:
    old = set(((old_bundle.get("dataset_overlays") or {}).get(country)) or {})
    new = set(((new_bundle.get("dataset_overlays") or {}).get(country)) or {})
    return sorted(old - new)


# --- Results -----------------------------------------------------------------


def core_summary(core: str, core_binding: str) -> str:
    if core_binding == "certified":
        return f"policyengine-core {core} (`core_binding: certified`)"
    return f"policyengine-core {core}, the bundle's pin (`core_binding: bundle_pin`)"


def pull_request_title(country: str, national_build: str, model_label: str) -> str:
    return (
        f"Certify Microcosm {country.upper()} build {national_build} for {model_label}"
    )


def pr_body(context: Mapping[str, Any]) -> str:
    """The pull request body: what was certified, how, and what a person must
    still judge."""

    local_area = context.get("local_area")
    lines = [
        f"Certifies Microcosm {context['country'].upper()} national build "
        f"`{context['national_build']}` from its folder at commit "
        f"`{context['national_commit']}`, for {context['model_label']} with "
        f"{core_summary(context['core'], context['core_binding'])}.",
        "",
        f"- **Regional route:** {context['regional_summary']}",
        f"- **Compatibility basis:** `{context.get('basis')}`",
        f"- **Made by** `scripts/bundle.py certify-build` at "
        f"`{context['base_commit'][:9]}`.",
    ]
    still_on_core = context.get("still_on_core") or ()
    if still_on_core:
        names = "certificate names" if len(still_on_core) == 1 else "certificates name"
        lines.append(
            f"- **Still to certify for policyengine-core {context['core']} in this "
            f"checkout:** {country_labels(still_on_core)}, whose {names} "
            f"policyengine-core {context['previous_core']}."
        )
    lines += [
        "",
        "## Compatibility check",
        "",
    ]
    for check in context.get("checks") or ():
        lines.append(f"- `{check['build']}`: {check['summary']}")
    lines += [
        "",
        "## How it was made",
        "",
        *(
            [
                "The compatibility checks ran separately, with `certify-build "
                "--check-only` for each build. This run certified on their results:",
                "",
            ]
            if context.get("checked_separately")
            else []
        ),
        "```bash",
        *context["commands"],
        "```",
        "",
        "## Results",
        "",
    ]
    if still_on_core:
        labels = country_labels(still_on_core)
        lines.append(
            f"- Household snapshots: not regenerated by this run; loading the "
            f"{labels} model would refuse its certificate on policyengine-core "
            f"{context['core']}, so the {labels} run in this checkout "
            "regenerates every country's snapshots."
        )
    lines += [
        "- Tests: not run by this command, apart from regenerating the household "
        "snapshots; the pull request's CI runs them.",
        f"- Certified-constant files rewritten: {context.get('constants') or 'none'}",
    ]
    needs = []
    if context.get("shared_old_commit"):
        regional = local_area.commit if local_area is not None else None
        needs.append(
            "- [ ] **Local-area commit constants.** The previous local-area build "
            f"shared commit `{context['shared_old_commit']}` with a national "
            "build, so rewriting quoted literals cannot tell the two builds' "
            "constants apart, and this command could not move the local-area "
            "commit constants on their own. Check that each national revision "
            "constant names "
            f"`{context['national_commit']}` and each local-area one names "
            + (f"`{regional}`." if regional else "the local-area build's commit.")
        )
    if context.get("ambiguous_constants"):
        needs.append(
            "- [ ] **Constants that hold more than one certified value.** Each of "
            "these old values now stands for more than one value, so this command "
            "left constants holding it unchanged; set each to its own value: "
            + ", ".join(
                f"`{before}` (now {' and '.join(f'`{after}`' for after in afters)})"
                for before, afters in context["ambiguous_constants"].items()
            )
        )
    if context.get("basis_left"):
        old_basis, new_basis = context["basis_left"]
        needs.append(
            "- [ ] **Compatibility basis constant.** The certificate's basis moved "
            f"from `{old_basis}` to `{new_basis}`, but this command did not find "
            f'`"{old_basis}"` in each of '
            + ", ".join(f"`{name}`" for name in BASIS_TESTS.get(context["country"], ()))
            + f" in `{BASIS_TEST_FILE}`; set the basis those tests expect by hand."
        )
    if context.get("held_constants"):
        needs.append(
            "- [ ] **Constants another country shares.** The test constants "
            "also hold these values for another country, so this command left "
            "them unchanged; move only this country's: "
            + ", ".join(
                f"`{before}` (now `{after}`)"
                for before, after in context["held_constants"]
            )
        )
    if context.get("dropped_overlays"):
        needs.append(
            "- [ ] **Dataset overlays dropped by certification:** "
            f"{', '.join(context['dropped_overlays'])}. Re-add any that must stay "
            "loadable from the previous bundle."
        )
    if context.get("warnings"):
        needs.append(
            "- [ ] **Certification warnings** (from `certify-data`):\n  "
            + "\n  ".join(f"- {warning}" for warning in context["warnings"])
        )
    if needs:
        lines += ["", "## Needs a person before this leaves draft", "", *needs]
    if context.get("footer"):
        lines += ["", context["footer"]]
    return "\n".join(lines) + "\n"


def commit_message(title: str, *, co_authors: Sequence[str] = ()) -> str:
    """The certification commit's message, crediting only the named co-authors."""

    if not co_authors:
        return title
    trailers = "\n".join(f"Co-Authored-By: {author}" for author in co_authors)
    return f"{title}\n\n{trailers}"


# --- Arguments ---------------------------------------------------------------


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--country", required=True, choices=sorted(MICROCOSM_RELEASE_REPOS)
    )
    parser.add_argument(
        "--national-build",
        required=True,
        metavar="BUILD",
        help="the national build's name in releases.json",
    )
    parser.add_argument(
        "--national-release",
        metavar="RELEASE",
        help="the national build's release (default: the bundle's national release)",
    )
    parser.add_argument(
        "--national-data-commit",
        metavar="COMMIT",
        help="read the national build at this commit on main instead of the one "
        "that published its folder",
    )
    route = parser.add_mutually_exclusive_group(required=True)
    route.add_argument(
        "--local-area-build",
        metavar="BUILD",
        help="route the local region types to this local-area build",
    )
    route.add_argument(
        "--keep-regional-release",
        action="store_true",
        help="keep the local-area build the bundle routes regions to",
    )
    route.add_argument(
        "--drop-regional-release",
        action="store_true",
        help="route no regions to a local-area build",
    )
    parser.add_argument(
        "--local-area-release",
        metavar="RELEASE",
        help="the local-area build's release (default: the bundle's local-area "
        "release)",
    )
    parser.add_argument(
        "--local-area-data-commit",
        metavar="COMMIT",
        help="with --local-area-build: read it at this commit on main instead of "
        "the one that published its folder",
    )
    parser.add_argument(
        "--model-version",
        help="the model version to certify for (default: the national build's own)",
    )
    parser.add_argument(
        "--core-version",
        help="bind the certificate to this policyengine-core and move the "
        "bundle's core pin to it (default: the bundle's core pin)",
    )
    parser.add_argument(
        "--in-place",
        action="store_true",
        help="change this checkout's files instead of making a worktree, branch "
        "and commit, and list the changed paths in the output directory",
    )
    parser.add_argument(
        "--worktree",
        type=Path,
        help="the new worktree (default: beside this checkout)",
    )
    parser.add_argument(
        "--base-ref",
        default="origin/main",
        help="the commit the branch starts from (default: origin/main)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="where the log, the pull request body and, with --in-place, the "
        "list of changed paths go (default: beside the checkout being certified)",
    )
    separate_checks = parser.add_mutually_exclusive_group()
    separate_checks.add_argument(
        "--check-only",
        choices=(NATIONAL, LOCAL_AREA),
        help="with --in-place: run this build's compatibility check, write its "
        "result to the output directory and stop, for a later --check-results",
    )
    separate_checks.add_argument(
        "--check-results",
        type=Path,
        metavar="DIR",
        help="certify on the results --check-only wrote for each build, and run "
        "no compatibility check",
    )
    parser.add_argument("--skip-writer-check", metavar="WHY")
    parser.add_argument("--push", action="store_true", help="push the branch")
    parser.add_argument(
        "--open-pr", action="store_true", help="open a draft pull request; needs --push"
    )
    parser.add_argument(
        "--pr-base",
        default="main",
        help="the branch the draft pull request merges into (default: main)",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the plan only")
    parser.add_argument(
        "--co-author",
        action="append",
        default=[],
        metavar="NAME <EMAIL>",
        help="add a Co-Authored-By trailer to the commit (repeatable)",
    )
    parser.add_argument(
        "--pr-body-footer",
        metavar="TEXT",
        help="a closing line for the pull request body",
    )


def validate(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    if args.open_pr and not args.push:
        parser.error("--open-pr needs --push.")
    if args.in_place:
        for flag, given in (
            ("--worktree", args.worktree is not None),
            ("--push", args.push),
            ("--co-author", bool(args.co_author)),
            ("--base-ref", args.base_ref != "origin/main"),
            ("--pr-base", args.pr_base != "main"),
        ):
            if given:
                parser.error(
                    f"{flag} does not go with --in-place, which commits nothing."
                )
    if args.check_only and not args.in_place:
        parser.error("--check-only needs --in-place: it makes no branch.")
    if args.check_only == LOCAL_AREA and args.drop_regional_release:
        parser.error("--check-only local-area needs a local-area build.")
    for author in args.co_author:
        if not CO_AUTHOR_PATTERN.match(author):
            parser.error(f"--co-author must be one line, 'Name <email>': {author!r}")
    for flag, name in (
        ("--national-build", args.national_build),
        ("--national-release", args.national_release),
        ("--local-area-build", args.local_area_build),
        ("--local-area-release", args.local_area_release),
    ):
        if name is not None and not RELEASE_FOLDER_NAME.fullmatch(name):
            parser.error(f"{flag} {name!r} is not a release or build name.")
    for flag, commit in (
        ("--national-data-commit", args.national_data_commit),
        ("--local-area-data-commit", args.local_area_data_commit),
    ):
        if commit is not None and not COMMIT_PATTERN.match(commit):
            parser.error(f"{flag} must be a full 40-character commit, not {commit!r}.")
    if args.local_area_build is None and (
        args.local_area_data_commit is not None or args.local_area_release is not None
    ):
        parser.error(
            "--local-area-release and --local-area-data-commit go with "
            "--local-area-build."
        )


def parse(argv: Optional[Sequence[str]]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="bundle.py certify-build", description=__doc__.split("\n\n")[0]
    )
    add_arguments(parser)
    args = parser.parse_args(argv)
    validate(args, parser)
    # Commands run in the checkout, so a relative path is read here, once.
    if args.worktree is not None:
        args.worktree = args.worktree.resolve()
    if args.output_dir is not None:
        args.output_dir = args.output_dir.resolve()
    if args.check_results is not None:
        args.check_results = args.check_results.resolve()
    return args


# --- The certification -------------------------------------------------------


def branch_name(
    country: str,
    national_build: str,
    local_area_build: Optional[str],
    model_label: str,
) -> str:
    """``certify/<country>/<national>/<local area>/<package>-<version>``, as
    the scheduled workflow (``scripts/compatibility_workflow.py``) names its
    branches, so either one finds the other's; without a local-area build,
    that part is left out."""

    builds = [national_build, *([local_area_build] if local_area_build else [])]
    return "/".join(["certify", country, *builds, model_label.replace(" ", "-")])


def compatibility_check_argv(
    python: str,
    country: str,
    build: PublishedBuild,
    model_version: str,
    core_version: str,
    work_dir: Path,
    record: Path,
) -> list[str]:
    """``check-compatibility`` for one build and the model and core versions,
    downloading into ``work_dir`` and writing the record of a pass to
    ``record``."""

    return [
        python, "scripts/bundle.py", "check-compatibility",
        "--country", country,
        "--manifest-uri", build.manifest_uri,
        "--model-version", model_version,
        "--core-version", core_version,
        "--work-dir", str(work_dir),
        "--output", str(record),
    ]  # fmt: skip


def run_check(
    run: Any,
    python: str,
    country: str,
    build: PublishedBuild,
    model_version: str,
    core_version: str,
    work_dir: Path,
) -> dict[str, Any]:
    """Run one build's compatibility check and return the record of its pass."""

    record_path = check_record_path(work_dir, build)
    # An earlier run's record must not stand in for this check.
    record_path.unlink(missing_ok=True)
    run(
        compatibility_check_argv(
            python, country, build, model_version, core_version, work_dir, record_path
        ),
        step=f"compatibility check of {build.build}",
        # Its progress is all that a runner lost during the check leaves.
        show_output=True,
    )
    try:
        return json.loads(record_path.read_text())
    except (OSError, ValueError) as error:
        raise CertifyError(
            f"the compatibility check of {build.build} wrote no readable "
            f"record at {record_path}."
        ) from error


def check_record_path(work_dir: Path, build: PublishedBuild) -> Path:
    return work_dir / f"{build.build}.record.json"


def write_check_result(
    directory: Path,
    kind: str,
    build: PublishedBuild,
    record: Optional[Mapping[str, Any]],
) -> Path:
    """Write what ``--check-results`` reads for one build, as one text line.

    ``record`` is null for a build that needs no check."""

    path = directory / f"{kind}.json"
    directory.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps({"manifest_uri": build.manifest_uri, "record": record}) + "\n"
    )
    return path


def read_check_result(
    directory: Path,
    kind: str,
    build: PublishedBuild,
    *,
    core: str,
    needs_check: bool,
) -> Optional[dict[str, Any]]:
    """The record a ``--check-only`` run wrote for ``build``, or null when the
    build needs no check.

    A result that does not fit is refused, never replaced by a check here:
    this machine may be too small for it. The core is compared here because
    certify-data takes it from the record when no --core-version names one.
    certify-data compares the record's build and model itself."""

    path = directory / f"{kind}.json"
    try:
        result = json.loads(path.read_text())
        checked_uri, record = result["manifest_uri"], result["record"]
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise CertifyError(
            f"no readable result of the {kind} build's check at {path}. Run "
            f"certify-build --check-only {kind} with the same builds and versions."
        ) from error
    if checked_uri != build.manifest_uri:
        raise CertifyError(
            f"the {kind} build was checked at {checked_uri}, and this run "
            f"certifies {build.manifest_uri}."
        )
    if needs_check and record is None:
        raise CertifyError(
            f"build {build.build} needs a compatibility check for these versions, "
            f"and {path} holds no record of one."
        )
    if record is not None and not needs_check:
        raise CertifyError(
            f"build {build.build} needs no compatibility check for these versions, "
            f"and {path} holds the record of one."
        )
    if record is not None and record.get("core_version") != core:
        raise CertifyError(
            f"build {build.build} was checked with policyengine-core "
            f"{record.get('core_version')}, and this run certifies it for {core}. "
            f"Run certify-build --check-only {kind} again."
        )
    return record


#: The most names of each kind a check summary lists.
SUMMARY_NAMES = 10


def check_summary(record: Mapping[str, Any]) -> str:
    """What a passed check found, from its record: the inputs that take
    defaults, the stored columns no model reads, and the sample it ran."""

    def names(values: Sequence[str]) -> str:
        shown = ", ".join(f"`{value}`" for value in values[:SUMMARY_NAMES])
        more = len(values) - SUMMARY_NAMES
        return shown + (f" and {more} more" if more > 0 else "")

    defaulted = list(record.get("defaulted_inputs") or [])
    never_modelled = list(record.get("never_modelled_columns") or [])
    samples = [
        f"{artifact.get('sample_households')} of {artifact.get('households')} "
        f"households in `{artifact.get('path')}`"
        for artifact in (record.get("artifacts") or {}).values()
    ]
    if len(defaulted) == 1:
        defaults = f"1 input takes a default ({names(defaulted)})"
    elif defaulted:
        defaults = f"{len(defaulted)} inputs take defaults ({names(defaulted)})"
    else:
        defaults = "no input takes a default"
    if len(never_modelled) == 1:
        unread = f"1 stored column no model reads ({names(never_modelled)})"
    elif never_modelled:
        unread = (
            f"{len(never_modelled)} stored columns no model reads "
            f"({names(never_modelled)})"
        )
    else:
        unread = "the model reads every stored column"
    return (
        f"passed; no stored column dropped; {defaults}; {unread}"
        + (f"; ran {'; '.join(samples)}" if samples else "")
        + "."
    )


#: Failures of the programs this command runs, which it reports as refusals.
COMMAND_FAILURES = (subprocess.CalledProcessError, subprocess.TimeoutExpired, OSError)


def describe_failure(error: BaseException) -> str:
    """A program's failure in one sentence."""

    if isinstance(error, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
        command = error.cmd
        shown = (
            shlex.join(str(part) for part in command)
            if isinstance(command, (list, tuple))
            else str(command)
        )
        if isinstance(error, subprocess.TimeoutExpired):
            return f"`{shown}` did not finish within {error.timeout} seconds."
        return f"`{shown}` exited {error.returncode}."
    if isinstance(error, CertifyError):
        return str(error)
    return f"a program or file could not be used: {error}."


def branch_worktree(repo: Path, branch: str) -> Optional[str]:
    """The worktree ``branch`` is checked out in, if any."""

    listing = subprocess.run(
        ["git", "worktree", "list", "--porcelain"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    for block in listing.split("\n\n"):
        fields = dict(line.split(" ", 1) for line in block.splitlines() if " " in line)
        if fields.get("branch") == f"refs/heads/{branch}":
            return fields.get("worktree")
    return None


def local_branch_exists(repo: Path, branch: str) -> bool:
    return (
        subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"],
            cwd=repo,
            capture_output=True,
        ).returncode
        == 0
    )


def certify(
    args: argparse.Namespace,
    *,
    hub: Optional[Hub] = None,
    shell_factory: Any = Shell,
    repo: Path = REPO_ROOT,
) -> int:
    """Certify the named build; see the module docstring.

    A run that fails after making its worktree and branch, but before its
    commit, says how to remove them, since a second run needs neither to
    exist. Once the certification is committed, a failure, or a run without
    ``--push``, says how to push it and open the pull request instead.
    """

    # What a failure from here on leaves, and what to do about it.
    after_failure: list[str] = []
    try:
        return _certify(
            args,
            hub=hub,
            shell_factory=shell_factory,
            repo=repo,
            after_failure=after_failure,
        )
    except (CertifyError, *COMMAND_FAILURES) as error:
        if not after_failure:
            raise
        raise CertifyError(f"{describe_failure(error)} {after_failure[-1]}") from error
    except Exception:
        if after_failure:
            print(after_failure[-1], file=sys.stderr)
        raise


def _certify(
    args: argparse.Namespace,
    *,
    hub: Optional[Hub],
    shell_factory: Any,
    repo: Path,
    after_failure: list[str],
) -> int:
    hub = Hub(hub_token()) if hub is None else hub
    country = args.country
    build_repo = MICROCOSM_RELEASE_REPOS[country]
    model_package = COUNTRY_MODEL_PACKAGES[country]

    if args.in_place:
        checkout = repo
        changed = tracked_changes(checkout)
        if changed:
            raise CertifyError(
                "--in-place needs a checkout with no changes to tracked files: "
                + ", ".join(changed)
            )
        base_commit = git(checkout, "rev-parse", "HEAD").strip()
    else:
        base_ref = args.base_ref
        if base_ref.startswith("origin/"):
            remote_branch = base_ref.removeprefix("origin/")
            subprocess.run(
                ["git", "fetch", "--quiet", "origin",
                 f"+refs/heads/{remote_branch}:refs/remotes/origin/{remote_branch}"],
                cwd=repo,
                check=True,
                timeout=300,
            )  # fmt: skip
        base_commit = git(
            repo, "rev-parse", "--verify", f"{base_ref}^{{commit}}"
        ).strip()
        checkout = Path()  # set once the branch is named
    old_bundle = json.loads(git(repo, "show", f"{base_commit}:{BUNDLE_MANIFEST}"))
    record = old_bundle["data_releases"][country]
    old_national = pinned_national(record, build_repo)
    old_local_area = pinned_local_area(record, build_repo)

    national = read_published_build(
        hub,
        country,
        default_release(args.national_release, old_national, "--national-release"),
        args.national_build,
        commit=args.national_data_commit,
    )
    model = args.model_version or national.model
    model_label = f"{model_package} {model}"
    pinned_core = (
        (old_bundle.get("packages") or {}).get("policyengine-core") or {}
    ).get("version")
    core = args.core_version or pinned_core or national.core

    local_area: Optional[PublishedBuild] = None
    if args.local_area_build:
        local_area = read_published_build(
            hub,
            country,
            default_release(
                args.local_area_release, old_local_area, "--local-area-release"
            ),
            args.local_area_build,
            commit=args.local_area_data_commit,
        )
    elif args.keep_regional_release:
        if old_local_area is None:
            raise CertifyError(
                "the bundle routes regions to no local-area build in its own "
                f"folder in {build_repo}; name one with --local-area-build, or "
                "pass --drop-regional-release."
            )
        local_area = read_published_build(
            hub,
            country,
            old_local_area.release,
            old_local_area.build,
            commit=old_local_area.commit,
        )
    # A build made with another model version is certified on its compatibility
    # record, and so, with a named --core-version, is a build made on another
    # core: the check runs the build's own model on that core. certify-data
    # then binds the certificate to the core the check ran, as it does to a
    # named --core-version, and refuses a build without a record that was not
    # made with that core and does not claim it.
    recorded = [
        build
        for build in (national, local_area)
        if build
        and (build.model != model or (args.core_version and build.core != core))
    ]
    bound_core = core if (args.core_version or recorded) else None
    if bound_core is not None:
        reason = (
            "named by --core-version"
            if args.core_version
            else "the core the compatibility check runs, which its record binds "
            "the certificate to"
        )
        for build in (national, local_area):
            if build is None or build in recorded:
                continue
            if core_claim_warning(build.manifest, bound_core) is not None:
                raise CertifyError(
                    f"build {build.build} was made with policyengine-core "
                    f"{build.core} and does not claim {bound_core}, {reason}; "
                    f"certify-data would refuse it. Pass --core-version "
                    f"{build.core} to check and certify on the core it was made "
                    "with, which also moves the bundle's core pin."
                )
    core_binding = "certified" if bound_core is not None else "bundle_pin"
    # The core pin is shared. Another country whose certificate names the core
    # pinned before this run moves it stays on that core until its own run in
    # the same checkout certifies it for the new one: this run's strict check
    # leaves out only that comparison, and nothing is pushed until then.
    still_on_core = (
        countries_still_on_core(old_bundle, country, pinned_core)
        if pinned_core is not None and core != pinned_core
        else []
    )
    if still_on_core and args.push:
        raise CertifyError(
            f"moving policyengine-core from {pinned_core} to {core} leaves the "
            f"{country_labels(still_on_core)} certificate on {pinned_core}, so "
            "the bundle cannot be pushed yet. Run without --push and --open-pr: "
            "the run prints the commands that certify "
            f"{country_labels(still_on_core)} for policyengine-core {core} in "
            "the same checkout with --in-place and commit each result. Push "
            "after that."
        )

    if local_area is None:
        regional_flags = ["--drop-regional-release"]
        regional_summary = "no local-area build (`--drop-regional-release`)"
    else:
        regional_flags = ["--regional-manifest-uri", local_area.manifest_uri]
        regional_summary = (
            f"local-area build `{local_area.build}` at commit `{local_area.commit}`"
        )

    branch = branch_name(
        country, national.build, local_area.build if local_area else None, model_label
    )
    if not args.in_place:
        checkout = args.worktree or (
            repo.parent / "_worktrees" / f"pepy-{branch.replace('/', '-')}"
        )
        if checkout.exists():
            raise CertifyError(f"{checkout} exists; choose another --worktree.")
        if local_branch_exists(repo, branch):
            in_repo = f"git -C {shlex.quote(str(repo))}"
            earlier = branch_worktree(repo, branch)
            removal = (
                f"its worktree with `{in_repo} worktree remove --force "
                f"{shlex.quote(earlier)}`, then the branch with "
                if earlier
                else "the branch with "
            )
            raise CertifyError(
                f"branch {branch} exists in this clone, left by an earlier run"
                + (f" in {earlier}" if earlier else "")
                + ". If that run finished, its certification is committed on it: "
                f"push it with `{in_repo} push -u origin {shlex.quote(branch)}` and "
                "open the pull request. Otherwise remove "
                + removal
                + f"`{in_repo} branch -D {shlex.quote(branch)}`, before running again."
            )
    output_dir = args.output_dir or checkout.parent
    log = output_dir / f"{checkout.name}.certify.log"
    # The check downloads the builds' files here, so the disk check is here.
    work_dir = output_dir / f"{checkout.name}.compatibility"

    if args.skip_writer_check:
        print(f"writer check skipped: {args.skip_writer_check}")
    elif not args.in_place:
        others = writer_check(
            repo,
            branch,
            national.build,
            model_label,
            local_area.build if local_area else None,
        )
        if others:
            raise CertifyError(
                "this build is already being certified for this model version: "
                + "; ".join(others)
                + ". Work on that pull request instead of opening a second one."
            )

    builds = {NATIONAL: national}
    if local_area is not None:
        builds[LOCAL_AREA] = local_area
    # Only the builds this run checks are downloaded.
    if args.check_results is not None:
        checked_here = []
    elif args.check_only:
        checked_here = [
            build for build in (builds[args.check_only],) if build in recorded
        ]
    else:
        checked_here = recorded
    needed = sum(build.folder_bytes for build in checked_here) + DISK_MARGIN_BYTES
    free = check_free_disk(work_dir, needed)

    plan = {
        "country": country,
        "base_commit": base_commit,
        "national": national.manifest_uri,
        "local_area": None if local_area is None else local_area.manifest_uri,
        "model": model_label,
        "core": core,
        "core_binding": core_binding,
        "still_on_previous_core": still_on_core,
        "checkout": str(checkout),
        "branch": None if args.in_place else branch,
        "free_bytes": free,
        "needed_bytes": needed,
    }
    print(json.dumps(plan, indent=2))
    if args.dry_run:
        return 0
    finished_records = (
        {}
        if args.check_results is None
        else {
            kind: read_check_result(
                args.check_results,
                kind,
                build,
                core=core,
                needs_check=build in recorded,
            )
            for kind, build in builds.items()
        }
    )
    output_dir.mkdir(parents=True, exist_ok=True)

    if not args.in_place:
        subprocess.run(
            ["git", "worktree", "add", "--quiet", "-b", branch, str(checkout),
             base_commit],
            cwd=repo,
            check=True,
        )  # fmt: skip
        in_repo = f"git -C {shlex.quote(str(repo))}"
        after_failure.append(
            "This run left a worktree and a branch; remove them with "
            f"`{in_repo} worktree remove --force {shlex.quote(str(checkout))}` and "
            f"`{in_repo} branch -D {shlex.quote(branch)}` before running again."
        )
    run = shell_factory(checkout, log)
    python = str(checkout / ".venv/bin/python")
    sync = ["uv", "sync", "--frozen", "--extra", country, "--extra", "dev",
            "--python", PEPY_PYTHON]  # fmt: skip
    if args.check_only:
        build = builds[args.check_only]
        checked_record = None
        if build in checked_here:
            run(sync, step="sync", credentials=False)
            checked_record = run_check(
                run, python, country, build, model, core, work_dir
            )
            outcome = check_summary(checked_record)
        else:
            outcome = f"made with {model_label}, so it needs no compatibility check."
        result_path = write_check_result(
            output_dir, args.check_only, build, checked_record
        )
        print(f"{build.build}: {outcome}\nresult: {result_path}")
        return 0
    run(sync, step="sync", credentials=False)

    # The check runs on each build in `recorded`, which is certified on its
    # record. The check refuses a build made with this model and core, and
    # certify-data refuses a record for it: it is certified on that basis.
    checks = []
    record_flags: list[str] = []
    for kind, flag in (
        (NATIONAL, "--compatibility-record"),
        (LOCAL_AREA, "--regional-compatibility-record"),
    ):
        build = builds.get(kind)
        if build is None:
            continue
        if build not in recorded:
            checks.append(
                {
                    "build": build.build,
                    "summary": f"made with {model_label}, so certified on that "
                    "basis with no compatibility check.",
                }
            )
            continue
        record_path = check_record_path(work_dir, build)
        finished_record = finished_records.get(kind)
        if finished_record is None:
            record_document = run_check(
                run, python, country, build, model, core, work_dir
            )
        else:
            record_document = finished_record
            record_path.parent.mkdir(parents=True, exist_ok=True)
            record_path.write_text(json.dumps(record_document))
        checks.append({"build": build.build, "summary": check_summary(record_document)})
        record_flags += [flag, str(record_path)]

    certify_result = run(
        [
            python, "scripts/bundle.py", "certify-data", "--country", country,
            "--data-producer", "populace",
            "--manifest-uri", national.manifest_uri,
            *regional_flags,
            "--model-version", model,
            *record_flags,
            *(["--core-version", core] if args.core_version else []),
        ],
        step="certify-data",
    )  # fmt: skip
    warnings = [
        line.strip()
        for line in certify_result.stdout.splitlines()
        if "warning" in line.lower()
    ]
    if pinned_core is not None and core != pinned_core:
        # Only the run that moves the shared pin says so; certify-data's
        # fragment names the build and model only.
        fragment = checkout / changelog_fragment(country, national.build)
        if fragment.exists():
            fragment.write_text(
                fragment.read_text().rstrip("\n")
                + f" It moves policyengine-core from {pinned_core} to {core}.\n"
            )
    run(
        ["uv", "lock", "--no-config", "--no-sources", "--default-index",
         "https://pypi.org/simple", "--python", python],
        step="lock",
        credentials=False,
    )  # fmt: skip
    run(sync, step="certified sync", credentials=False)
    run([python, "scripts/release_lock.py"], step="release lock")
    run([python, "scripts/bundle.py", "generate", "--include-tros"], step="generate")

    new_bundle = json.loads((checkout / BUNDLE_MANIFEST).read_text())
    new_record = new_bundle["data_releases"][country]
    # What the certificate says, which certify-data decides.
    new_certification = new_record.get("certification") or {}
    core_binding = new_certification.get("core_binding") or core_binding
    core = new_certification.get("certified_for_core_version") or core
    new_local_area = None if local_area is None else local_area.pin
    shared_old_commit = shared_local_area_commit(
        record, new_record, old_local_area, new_local_area
    )
    replacements, held_constants = split_shared_values(
        constant_replacements(record, new_record, old_local_area, new_local_area),
        other_country_values(old_bundle, country),
    )
    constants = rewrite_constants(checkout, replacements)
    old_basis = (record.get("certification") or {}).get("compatibility_basis")
    new_basis = new_certification.get("compatibility_basis")
    basis_moved = rewrite_basis_constant(checkout, country, old_basis, new_basis)
    if basis_moved and BASIS_TEST_FILE not in constants:
        constants = sorted([*constants, BASIS_TEST_FILE])
    if constants:
        # A rewritten literal can change a line's length, and CI checks format.
        run([python, "-m", "ruff", "format", *constants], step="format constants")
    # Every pytest session of the snapshot tests loads both countries' models
    # (the tests' conftest imports them), and loading the model of a country
    # still on the previous core refuses its certificate on the new one. So
    # such a run leaves the snapshots to that country's run in this checkout,
    # which must come before any push and regenerates every country's.
    if not still_on_core:
        run(
            [python, "-m", "pytest", "tests/test_household_calculator_snapshot.py",
             "-q"],
            env={"PE_UPDATE_SNAPSHOTS": "1"},
            step="household snapshots",
        )  # fmt: skip
    run(
        [python, "scripts/bundle.py", "check", "--published-spm", "--include-tros",
         "--strict-tros",
         *(argument for other in still_on_core
           for argument in ("--pending-core-country", other))],
        step="strict check",
    )  # fmt: skip

    context = {
        "country": country,
        "national_build": national.build,
        "national_commit": national.commit,
        "local_area": local_area,
        "model_label": model_label,
        "core": core,
        "core_binding": core_binding,
        "previous_core": pinned_core,
        "still_on_core": still_on_core,
        "regional_summary": regional_summary,
        "basis": (new_record.get("certification") or {}).get("compatibility_basis"),
        "base_commit": base_commit,
        "checks": checks,
        "checked_separately": args.check_results is not None,
        "commands": run.public_commands(),
        "constants": ", ".join(constants),
        "shared_old_commit": shared_old_commit,
        "held_constants": held_constants,
        "ambiguous_constants": ambiguous_constants(record, new_record),
        "basis_left": (old_basis, new_basis) if basis_moved is False else None,
        "dropped_overlays": dropped_overlays(country, old_bundle, new_bundle),
        "warnings": warnings,
        "footer": args.pr_body_footer,
    }
    body = output_dir / f"{checkout.name}.pr-body.md"
    body.write_text(pr_body(context))
    paths = certification_changes(checkout, country, national.build)
    if args.in_place:
        changed_paths = output_dir / f"{checkout.name}.changed-paths.txt"
        changed_paths.write_text("".join(f"{changed}\n" for changed in paths))
        print(
            f"\nchanged in {checkout}: {', '.join(paths)}; listed in {changed_paths}; "
            f"pull request body: {body}"
        )
        if still_on_core:
            steps = other_country_steps(
                old_bundle, still_on_core, core, checkout, output_dir
            )
            print(f"Next: commit the paths listed in {changed_paths}; then {steps}.")
        return 0
    title = pull_request_title(country, national.build, model_label)
    if paths:
        run(["git", "add", "--", *paths], step="stage")
    run(
        ["git", "commit", "-q", "-m", commit_message(title, co_authors=args.co_author)],
        step="commit",
    )
    print(f"\ncommitted on {branch} in {checkout}; pull request body: {body}")
    open_pr = ["gh", "pr", "create", "--draft", "--repo", PEPY_REPO, "--base",
               args.pr_base, "--head", branch, "--title", title, "--body-file",
               str(body)]  # fmt: skip
    open_instruction = f"open the pull request with `{shlex.join(open_pr)}`"
    push_instruction = (
        f"push it with `git -C {shlex.quote(str(checkout))} push -u origin "
        f"{shlex.quote(branch)}`"
    )
    after_failure.append(
        f"The certification is committed on branch {branch} in {checkout}; "
        + push_instruction
        + (f" and {open_instruction}" if args.open_pr else "")
        + ". Running this command again is refused once the branch is on origin."
    )
    if not args.push:
        if still_on_core:
            steps = other_country_steps(
                old_bundle, still_on_core, core, checkout, output_dir
            )
            print(
                f"Next: {steps}; then {push_instruction} and {open_instruction}, "
                "adding the pull request body each run wrote."
            )
        else:
            print(f"Next: {push_instruction} and {open_instruction}.")
        return 0
    run(["git", "push", "-u", "origin", branch], step="push")
    after_failure.append(
        f"Branch {branch} is pushed"
        + (f"; {open_instruction}" if args.open_pr else "")
        + "."
    )
    if args.open_pr:
        run(open_pr, step="pull request")
    else:
        print(f"Next: {open_instruction}.")
    return 0


def run_command(args: argparse.Namespace) -> int:
    try:
        return certify(args)
    except (CertifyError, *COMMAND_FAILURES) as error:
        print(f"REFUSED: {describe_failure(error)}", file=sys.stderr)
        return 2


def main(argv: Optional[Sequence[str]] = None) -> int:
    return run_command(parse(argv))


if __name__ == "__main__":
    raise SystemExit(main())
