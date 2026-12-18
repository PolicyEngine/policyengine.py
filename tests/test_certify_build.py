"""``scripts/bundle.py certify-build``: one certification command for a
Microcosm build of either country, named by release and build."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import runpy
import subprocess
import sys
from contextlib import nullcontext
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Optional

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "certify_build.py"
BUNDLE = json.loads((ROOT / "src/policyengine/data/bundle/manifest.json").read_text())

COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
COMMIT_C = "c" * 40
RELEASES = {
    "us": ("microcosm-us-2024-national", "microcosm-us-2024-local"),
    "uk": ("microcosm-uk-2024-25-national", "microcosm-uk-2024-25-dense"),
}
REPOS = {"us": "policyengine/populace-us", "uk": "policyengine/populace-uk-private"}
MODEL_PACKAGES = {"us": "policyengine-us", "uk": "policyengine-uk"}


def load_script(module_name: str, script: Path):
    """Load a script as a module, registered so its dataclasses resolve."""
    spec = importlib.util.spec_from_file_location(module_name, script)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def certify_build():
    assert SCRIPT.exists(), "scripts/certify_build.py is missing"
    return load_script("certify_build_under_test", SCRIPT)


@pytest.fixture(scope="module")
def bundle_script():
    return load_script("bundle_script_under_test", ROOT / "scripts" / "bundle.py")


# --- A Hub that answers from memory ------------------------------------------


class HubAnswer:
    def __init__(self, status_code=200, payload=None, content=None, next_url=None):
        self.status_code = status_code
        self._payload = payload
        if content is None and payload is not None:
            content = json.dumps(payload).encode()
        self.content = content or b""
        self.links = {"next": {"url": next_url}} if next_url else {}

    def json(self):
        return self._payload


def releases_record(release, build, *, withdrawn=False, current=None):
    return {
        "schema_version": 1,
        "default": release,
        "releases": {
            release: {
                "role": "national",
                "current": current
                if current is not None
                else (None if withdrawn else build),
                "builds": {
                    build: {
                        "published_at": "2026-12-01T00:00:00Z",
                        "withdrawn": withdrawn,
                    }
                },
            }
        },
    }


#: The bundle's policyengine-core pin, which the fake builds were made with.
BUNDLE_CORE = BUNDLE["packages"]["policyengine-core"]["version"]


def folder_manifest(release, build, *, model="2.200.0", core=BUNDLE_CORE):
    return {
        "schema_version": 1,
        "data_package": {"name": "microcosm-data", "version": "0.1.0"},
        "release": release,
        "build": build,
        "built_at": "2026-12-01T00:00:00Z",
        "built_with_model_package": {"name": "policyengine-uk", "version": model},
        "built_with_core_package": {"name": "policyengine-core", "version": core},
        "artifacts": {},
    }


class FakeHubSession:
    """Answers the Hub's file, paths-info, commit and tree requests."""

    #: The session the latest test made, which the fake check reads builds from.
    latest = None

    def __init__(self, repo):
        FakeHubSession.latest = self
        self.repo = repo
        self.files = {}
        self.records = {}
        self.last_commits = {}
        self.history_pages = [[]]
        self.sizes = {}

    def add_build(
        self,
        release,
        build,
        commit,
        *,
        model="2.200.0",
        core=BUNDLE_CORE,
        size=1000,
        manifest=None,
    ):
        path = f"releases/{release}/{build}/release_manifest.json"
        self.files[(path, commit)] = manifest or folder_manifest(
            release, build, model=model, core=core
        )
        self.last_commits[path] = commit
        self.sizes[(f"releases/{release}/{build}", commit)] = size

    def get(self, url, headers=None, timeout=None):
        hub = "https://huggingface.co"
        resolve = f"{hub}/datasets/{self.repo}/resolve/"
        commits = f"{hub}/api/datasets/{self.repo}/commits/main"
        tree = f"{hub}/api/datasets/{self.repo}/tree/"
        if url.startswith(resolve):
            revision, path = url.removeprefix(resolve).split("/", 1)
            if path == "releases.json" and revision == "main":
                return HubAnswer(content=json.dumps(self.records).encode())
            payload = self.files.get((path, revision))
            return HubAnswer(404) if payload is None else HubAnswer(payload=payload)
        if url.startswith(commits):
            page = int(url.split("p=", 1)[1]) if "p=" in url else 0
            next_url = (
                f"{commits}?p={page + 1}"
                if page + 1 < len(self.history_pages)
                else None
            )
            entries = [{"id": commit} for commit in self.history_pages[page]]
            return HubAnswer(payload=entries, next_url=next_url)
        if url.startswith(tree):
            revision, folder = url.removeprefix(tree).split("/", 1)
            size = self.sizes.get((folder, revision), 0)
            return HubAnswer(
                payload=[{"type": "file", "path": f"{folder}/x.h5", "size": size}]
            )
        return HubAnswer(404)

    def post(self, url, headers=None, timeout=None, data=None):
        path = data["paths"]
        commit = self.last_commits.get(path)
        entries = (
            [] if commit is None else [{"path": path, "lastCommit": {"id": commit}}]
        )
        return HubAnswer(payload=entries)


def hub_for(certify_build, country, *, national_build="nat-b1", local_build="loc-b1"):
    national_release, local_release = RELEASES[country]
    session = FakeHubSession(REPOS[country])
    record = releases_record(national_release, national_build)
    record["releases"].update(releases_record(local_release, local_build)["releases"])
    session.records = record
    session.add_build(national_release, national_build, COMMIT_A)
    session.add_build(local_release, local_build, COMMIT_B, model="2.199.0")
    return certify_build.Hub(token=None, session=session), session


# --- bundle.py and the arguments ---------------------------------------------


@pytest.mark.parametrize("cached_foreign", [False, True], ids=["cold", "foreign"])
def test_bundle_hands_certify_build_to_its_own_parser(
    bundle_script, capsys, monkeypatch, tmp_path, cached_foreign
):
    scripts = ROOT / "scripts"
    monkeypatch.setattr(
        sys, "path", [entry for entry in sys.path if Path(entry).resolve() != scripts]
    )
    path, entries = sys.path, sys.path[:]
    environment = dict(os.environ)
    name = "certify_build"
    foreign = ModuleType(name)
    foreign.__file__ = str(tmp_path / "scripts" / "certify_build.py")

    def wrong_parser(argv):
        pytest.fail("Dispatched another checkout's certifier")

    foreign.main = wrong_parser
    monkeypatch.setitem(sys.modules, name, foreign)
    if not cached_foreign:
        del sys.modules[name]

    with pytest.raises(SystemExit) as raised:
        bundle_script.main(["certify-build", "--help"])

    assert raised.value.code == 0
    assert sys.path is path and sys.path == entries
    assert dict(os.environ) == environment
    if cached_foreign:
        assert sys.modules[name] is foreign
    else:
        assert name not in sys.modules
    help_text = capsys.readouterr().out
    for option in (
        "--national-build",
        "--national-release",
        "--local-area-build",
        "--local-area-release",
        "--keep-regional-release",
        "--drop-regional-release",
        "--model-version",
        "--core-version",
        "--in-place",
        "--skip-writer-check",
        "--co-author",
        "--pr-body-footer",
    ):
        assert option in help_text


def test_bundle_help_lists_certify_build(bundle_script, capsys):
    with pytest.raises(SystemExit):
        bundle_script.main(["--help"])

    assert "certify-build" in capsys.readouterr().out


BASE_ARGUMENTS = ["--country", "uk", "--national-build", "nat-b1"]


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        (["--drop-regional-release", "--open-pr"], "--open-pr needs --push"),
        (
            ["--drop-regional-release", "--in-place", "--push"],
            "does not go with --in-place",
        ),
        (
            ["--drop-regional-release", "--national-data-commit", "abc123"],
            "full 40-character commit",
        ),
        (["--local-area-build", "../escape"], "is not a release or build name"),
        (
            ["--drop-regional-release", "--local-area-release", "x"],
            "go with --local-area-build",
        ),
        (
            ["--drop-regional-release", "--co-author", "Someone"],
            "one line, 'Name <email>'",
        ),
        ([], "one of the arguments"),
        (["--drop-regional-release", "--keep-regional-release"], "not allowed with"),
        (
            ["--keep-regional-release", "--check-only", "national"],
            "--check-only needs --in-place",
        ),
        (
            [
                "--keep-regional-release",
                "--in-place",
                "--check-only",
                "national",
                "--check-results",
                "results",
            ],
            "not allowed with",
        ),
        (
            ["--drop-regional-release", "--in-place", "--check-only", "local-area"],
            "--check-only local-area needs a local-area build",
        ),
    ],
)
def test_arguments_refuse_incoherent_requests(certify_build, capsys, extra, message):
    with pytest.raises(SystemExit) as raised:
        certify_build.parse(BASE_ARGUMENTS + extra)

    assert raised.value.code == 2
    assert message in capsys.readouterr().err


# --- Reading a build from its folder -----------------------------------------


def test_build_is_pinned_at_the_commit_that_published_its_folder(certify_build):
    hub, _ = hub_for(certify_build, "uk")

    build = certify_build.read_published_build(
        hub, "uk", "microcosm-uk-2024-25-national", "nat-b1"
    )

    assert build.commit == COMMIT_A
    assert (build.model, build.core) == ("2.200.0", BUNDLE_CORE)
    assert build.folder_bytes == 1000
    assert build.manifest_uri == (
        f"hf://dataset/policyengine/populace-uk-private@{COMMIT_A}"
        "/releases/microcosm-uk-2024-25-national/nat-b1/release_manifest.json"
    )


def test_build_not_listed_in_releases_json_is_refused(certify_build):
    hub, _ = hub_for(certify_build, "uk")

    with pytest.raises(certify_build.CertifyError, match="does not list build other"):
        certify_build.read_published_build(
            hub, "uk", "microcosm-uk-2024-25-national", "other"
        )


def test_withdrawn_build_is_refused(certify_build):
    hub, session = hub_for(certify_build, "uk")
    session.records = releases_record(
        "microcosm-uk-2024-25-national", "nat-b1", withdrawn=True
    )

    with pytest.raises(certify_build.CertifyError, match="withdrawn"):
        certify_build.read_published_build(
            hub, "uk", "microcosm-uk-2024-25-national", "nat-b1"
        )


def test_manifest_naming_another_build_is_refused(certify_build):
    hub, session = hub_for(certify_build, "uk")
    session.add_build(
        "microcosm-uk-2024-25-national",
        "nat-b1",
        COMMIT_A,
        manifest=folder_manifest("microcosm-uk-2024-25-national", "nat-b2"),
    )

    with pytest.raises(certify_build.CertifyError, match="names release"):
        certify_build.read_published_build(
            hub, "uk", "microcosm-uk-2024-25-national", "nat-b1"
        )


def test_manifest_without_its_model_version_is_refused(certify_build):
    hub, session = hub_for(certify_build, "uk")
    manifest = folder_manifest("microcosm-uk-2024-25-national", "nat-b1")
    del manifest["built_with_model_package"]
    session.add_build(
        "microcosm-uk-2024-25-national", "nat-b1", COMMIT_A, manifest=manifest
    )

    with pytest.raises(certify_build.CertifyError, match="built_with_model_package"):
        certify_build.read_published_build(
            hub, "uk", "microcosm-uk-2024-25-national", "nat-b1"
        )


def test_named_commit_must_be_in_mains_history(certify_build):
    hub, session = hub_for(certify_build, "uk")
    session.history_pages = [[COMMIT_A], [COMMIT_B]]

    with pytest.raises(certify_build.CertifyError, match="not in main's history"):
        certify_build.read_published_build(
            hub, "uk", "microcosm-uk-2024-25-national", "nat-b1", commit=COMMIT_C
        )


def test_named_commit_on_a_later_page_of_mains_history_is_read(certify_build):
    hub, session = hub_for(certify_build, "uk")
    session.history_pages = [[COMMIT_A], [COMMIT_C]]
    session.files[
        (
            "releases/microcosm-uk-2024-25-national/nat-b1/release_manifest.json",
            COMMIT_C,
        )
    ] = folder_manifest("microcosm-uk-2024-25-national", "nat-b1")

    build = certify_build.read_published_build(
        hub, "uk", "microcosm-uk-2024-25-national", "nat-b1", commit=COMMIT_C
    )

    assert build.commit == COMMIT_C


@pytest.mark.parametrize("country", ["us", "uk"])
def test_release_names_default_to_the_bundles_pinned_releases(certify_build, country):
    record = BUNDLE["data_releases"][country]

    national = certify_build.pinned_national(record, REPOS[country])
    local_area = certify_build.pinned_local_area(record, REPOS[country])

    assert national.release == RELEASES[country][0]
    assert local_area.release == RELEASES[country][1]
    assert (
        certify_build.default_release(None, national, "--national-release")
        == (RELEASES[country][0])
    )
    assert (
        certify_build.default_release("named", national, "--national-release")
        == "named"
    )


# --- Checks before anything is written ---------------------------------------


def fake_listing(monkeypatch, certify_build, pull_requests, branches=""):
    def run(argv, **kwargs):
        if argv[:3] == ["gh", "pr", "list"]:
            return SimpleNamespace(
                returncode=0, stdout=json.dumps(pull_requests), stderr=""
            )
        if argv[:2] == ["git", "ls-remote"]:
            return SimpleNamespace(returncode=0, stdout=branches, stderr="")
        raise AssertionError(argv)

    monkeypatch.setattr(certify_build.subprocess, "run", run)


def test_writer_check_finds_a_pull_request_for_the_same_build_and_model(
    certify_build, monkeypatch, tmp_path
):
    fake_listing(
        monkeypatch,
        certify_build,
        [
            {
                "number": 1,
                "title": "Certify policyengine-uk 2.200.0",
                "body": "national `nat-b1`",
                "headRefName": "a",
            },
            {
                "number": 2,
                "title": "Certify policyengine-uk 2.201.0",
                "body": "national `nat-b1`",
                "headRefName": "b",
            },
        ],
    )

    found = certify_build.writer_check(
        tmp_path,
        "certify/uk/nat-b1/policyengine-uk-2.200.0",
        "nat-b1",
        "policyengine-uk 2.200.0",
    )

    assert len(found) == 1 and found[0].startswith("#1 ")


def test_writer_check_finds_the_branch_on_origin(certify_build, monkeypatch, tmp_path):
    branch = "certify/uk/nat-b1/policyengine-uk-2.200.0"
    fake_listing(
        monkeypatch, certify_build, [], branches=f"{COMMIT_A}\trefs/heads/{branch}\n"
    )

    found = certify_build.writer_check(
        tmp_path, branch, "nat-b1", "policyengine-uk 2.200.0"
    )

    assert found == [f"branch {branch} exists on origin"]


def test_writer_check_refuses_when_pull_requests_cannot_be_listed(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        certify_build.subprocess,
        "run",
        lambda argv, **kwargs: SimpleNamespace(
            returncode=1, stdout="", stderr="no auth"
        ),
    )

    with pytest.raises(
        certify_build.CertifyError, match="could not list .py pull requests"
    ):
        certify_build.writer_check(tmp_path, "b", "nat-b1", "policyengine-uk 2.200.0")


def test_free_disk_below_the_builds_size_is_refused(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(
        certify_build.shutil,
        "disk_usage",
        lambda directory: SimpleNamespace(free=2_000_000_000),
    )

    with pytest.raises(certify_build.CertifyError, match="needs 7.0 GB"):
        certify_build.check_free_disk(tmp_path / "not-yet", 7_000_000_000)
    assert certify_build.check_free_disk(tmp_path, 1_000_000_000) == 2_000_000_000


# --- Files certification changes ---------------------------------------------


def git_repository(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for command in (
        ["git", "init", "-q", "-b", "main"],
        ["git", "config", "user.name", "Tester"],
        ["git", "config", "user.email", "tester@example.com"],
    ):
        subprocess.run(command, cwd=path, check=True)
    return path


def commit_all(path: Path, message: str = "base") -> None:
    subprocess.run(["git", "add", "-A"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=path, check=True)


def test_only_generated_files_are_committed(certify_build, tmp_path):
    checkout = git_repository(tmp_path / "py")
    for relative in ("pyproject.toml", "README.md", "tests/test_models.py"):
        (checkout / relative).parent.mkdir(parents=True, exist_ok=True)
        (checkout / relative).write_text("old\n")
    commit_all(checkout)
    (checkout / "pyproject.toml").write_text("new\n")
    (checkout / "tests/test_models.py").write_text("new\n")
    (checkout / "changelog.d").mkdir()
    (checkout / "changelog.d/certify-uk-nat-b1.changed.md").write_text("x\n")
    (checkout / "notes.txt").write_text("operator notes\n")

    assert certify_build.certification_changes(checkout, "uk", "nat-b1") == [
        "changelog.d/certify-uk-nat-b1.changed.md",
        "pyproject.toml",
        "tests/test_models.py",
    ]

    (checkout / "README.md").write_text("changed by hand\n")
    with pytest.raises(certify_build.CertifyError, match="README.md"):
        certify_build.certification_changes(checkout, "uk", "nat-b1")


def record_for(build, revision, model, built_with):
    return {
        "certification": {
            "data_build_id": build,
            "built_with_model_version": built_with,
        },
        "data_package": {"release_manifest_revision": revision, "version": "0.1.0"},
        "model_package": {"version": model},
    }


def test_constants_move_to_the_new_builds_and_model(certify_build, tmp_path):
    old = record_for("nat-old", COMMIT_A, "2.199.0", "2.199.0")
    new = record_for("nat-new", COMMIT_C, "2.200.0", "2.200.0")
    old_local = certify_build.BuildPin("loc", "loc-old", COMMIT_B)
    new_local = certify_build.BuildPin("loc", "loc-new", "d" * 40)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_models.py").write_text(
        f'NATIONAL = "nat-old"\nREVISION = "{COMMIT_A}"\nMODEL = "2.199.0"\n'
        f'LOCAL = "releases/loc/loc-old/x"\nLOCAL_COMMIT = "@{COMMIT_B}"\n'
        "UNQUOTED = nat-old\n"
    )

    changed = certify_build.rewrite_constants(
        tmp_path, certify_build.constant_replacements(old, new, old_local, new_local)
    )

    assert changed == ["tests/test_models.py"]
    assert (tmp_path / "tests/test_models.py").read_text() == (
        f'NATIONAL = "nat-new"\nREVISION = "{COMMIT_C}"\nMODEL = "2.200.0"\n'
        f'LOCAL = "releases/loc/loc-new/x"\nLOCAL_COMMIT = "@{"d" * 40}"\n'
        "UNQUOTED = nat-old\n"
    )


def test_local_area_commit_shared_with_a_national_build_is_left_to_a_person(
    certify_build,
):
    old = record_for("nat-old", COMMIT_A, "2.199.0", "2.199.0")
    new = record_for("nat-new", COMMIT_C, "2.200.0", "2.200.0")
    old_local = certify_build.BuildPin("loc", "loc-old", COMMIT_A)
    new_local = certify_build.BuildPin("loc", "loc-new", COMMIT_B)

    pairs = certify_build.constant_replacements(old, new, old_local, new_local)

    assert (COMMIT_A, COMMIT_C) in pairs
    assert (COMMIT_A, COMMIT_B) not in pairs
    assert (
        certify_build.shared_local_area_commit(old, new, old_local, new_local)
        == COMMIT_A
    )


# --- The pull request body ---------------------------------------------------


def body_context(country, **changes):
    context = {
        "country": country,
        "national_build": "nat-b1",
        "national_commit": COMMIT_A,
        "local_area": None,
        "model_label": f"{MODEL_PACKAGES[country]} 2.200.0",
        "core": "3.36.1",
        "core_binding": "bundle_pin",
        "regional_summary": "local-area build `loc-b1`",
        "basis": "compatibility_checked_exact_pair",
        "base_commit": COMMIT_C,
        "checks": [{"build": "nat-b1", "summary": "passed: no dropped columns"}],
        "commands": ["python scripts/bundle.py certify-data --country uk"],
    }
    context.update(changes)
    return context


def test_body_lists_the_check_results_and_asks_for_no_qualification_receipts(
    certify_build,
):
    body = certify_build.pr_body(body_context("us"))

    assert "`nat-b1`: passed: no dropped columns" in body
    assert "compatibility_checked_exact_pair" in body
    assert "qualification" not in body.lower()
    assert "Universal Credit" not in body
    assert "Needs a person" not in body


def test_uk_body_says_nothing_about_universal_credit(certify_build):
    # Microcosm's UK build check `uk_universal_credit_coverage` refuses a
    # build whose Universal Credit totals miss its targets, so certification
    # neither reports nor asks a person to accept them.
    body = certify_build.pr_body(body_context("uk", footer="Made by a tool"))

    assert "Universal Credit" not in body
    assert "Needs a person" not in body
    assert body.rstrip().endswith("Made by a tool")


def test_commit_credits_only_the_named_co_authors(certify_build):
    assert certify_build.commit_message("Certify x") == "Certify x"
    assert certify_build.commit_message("Certify x", co_authors=["A B <a@b.c>"]) == (
        "Certify x\n\nCo-Authored-By: A B <a@b.c>"
    )


# --- The whole command -------------------------------------------------------


CHECK_RECORD = {
    "defaulted_inputs": ["is_disabled"],
    "never_modelled_columns": ["old_flag", "older_flag"],
    "artifacts": {
        "national": {"path": "x.h5", "households": 20000, "sample_households": 2000}
    },
}


def check_record(manifest_uri, core_version):
    return {
        **CHECK_RECORD,
        "manifest_uri": manifest_uri,
        "core_version": core_version,
    }


class FakeShell:
    """Records each command; runs git for real except `git push`, imitates the rest."""

    runs: list[list[str]] = []

    def __init__(self, cwd, log):
        self.cwd = cwd
        self.argvs = []
        FakeShell.runs = self.argvs

    def public_commands(self, home=None):
        return [" ".join(argv) for argv in self.argvs]

    def __call__(
        self,
        argv,
        *,
        step,
        env=None,
        check=True,
        credentials=True,
        show_output=False,
    ):
        self.argvs.append(list(argv))
        # A lost runner leaves only what was shown, and no other step is long.
        assert show_output == ("check-compatibility" in argv)
        if argv[:2] == ["git", "push"]:
            pass
        elif argv[0] == "git":
            subprocess.run(argv, cwd=self.cwd, check=True)
        elif "certify-data" in argv:
            bundle_path = self.cwd / "src/policyengine/data/bundle/manifest.json"
            bundle = json.loads(bundle_path.read_text())
            country = argv[argv.index("--country") + 1]
            record = bundle["data_releases"][country]
            record["certification"]["data_build_id"] = "nat-b1"
            # The national basis comes from the national build's record alone.
            record["certification"]["compatibility_basis"] = (
                "compatibility_checked_exact_pair"
                if "--compatibility-record" in argv
                else "built_with_model_package"
            )
            # Like certify-data: a named core, or a record's, binds the
            # certificate to that core.
            if "--core-version" in argv:
                bound = argv[argv.index("--core-version") + 1]
            elif {"--compatibility-record", "--regional-compatibility-record"} & set(
                argv
            ):
                bound = BUNDLE_CORE
            else:
                bound = None
            if bound is not None:
                record["certification"]["core_binding"] = "certified"
                record["certification"]["certified_for_core_version"] = bound
            bundle_path.write_text(json.dumps(bundle))
            (self.cwd / "changelog.d").mkdir(exist_ok=True)
            (self.cwd / f"changelog.d/certify-{country}-nat-b1.changed.md").write_text(
                "x\n"
            )
        elif "check-compatibility" in argv:
            # Like the real check: a build asked about the model version and
            # the core it was made with is refused (exit 1) and gets no record.
            uri = argv[argv.index("--manifest-uri") + 1]
            commit, path = uri.split("@", 1)[1].split("/", 1)
            manifest = FakeHubSession.latest.files[(path, commit)]
            built_with = (
                manifest["built_with_model_package"]["version"],
                manifest["built_with_core_package"]["version"],
            )
            asked = (
                argv[argv.index("--model-version") + 1],
                argv[argv.index("--core-version") + 1],
            )
            if built_with == asked:
                return subprocess.CompletedProcess(argv, 1, "", "")
            record = Path(argv[argv.index("--output") + 1])
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(json.dumps(check_record(uri, asked[1])))
        return subprocess.CompletedProcess(argv, 0, "", "")


def certify_outcome(certify_build, args, hub, checkout, shell_factory=None):
    """The exit code of a whole run, or the refusal that stopped it."""

    try:
        return certify_build.certify(
            args, hub=hub, shell_factory=shell_factory or FakeShell, repo=checkout
        )
    except certify_build.CertifyError as refusal:
        return refusal


def bundle_checkout(tmp_path: Path, bundle: Optional[dict] = None) -> Path:
    checkout = git_repository(tmp_path / "py")
    bundle_path = checkout / "src/policyengine/data/bundle/manifest.json"
    bundle_path.parent.mkdir(parents=True)
    bundle_path.write_text(json.dumps(BUNDLE if bundle is None else bundle))
    commit_all(checkout)
    return checkout


@pytest.mark.parametrize("skip_setting", [None, "0"])
def test_bundle_cli_passes_the_callers_country_setting_to_household_snapshots(
    certify_build, monkeypatch, tmp_path, skip_setting
):
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "uk")
    skip_key = "POLICYENGINE_SKIP_COUNTRY_IMPORTS"
    monkeypatch.setenv(skip_key, "0")
    if skip_setting is None:
        monkeypatch.delenv(skip_key)
    snapshot_environments = []

    def snapshot_process(argv, *, env, **kwargs):
        assert argv[1:] == [
            "-m",
            "pytest",
            "tests/test_household_calculator_snapshot.py",
            "-q",
        ]
        snapshot_environments.append(env)
        process = SimpleNamespace(stdout=(), wait=lambda: 0)
        return nullcontext(process)

    class SnapshotShell(FakeShell):
        def __init__(self, cwd, log):
            super().__init__(cwd, log)
            self.snapshot_shell = certify_build.Shell(cwd, log)

        def __call__(self, argv, *, step, **kwargs):
            if step == "household snapshots":
                with monkeypatch.context() as patch:
                    patch.setattr(subprocess, "Popen", snapshot_process)
                    return self.snapshot_shell(argv, step=step, **kwargs)
            return super().__call__(argv, step=step, **kwargs)

    certify = certify_build.certify
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    monkeypatch.setattr(
        certify_build,
        "certify",
        lambda args: certify(args, hub=hub, shell_factory=SnapshotShell, repo=checkout),
    )
    monkeypatch.setitem(sys.modules, "certify_build", certify_build)
    bundle = ROOT / "scripts" / "bundle.py"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            str(bundle),
            "certify-build",
            *BASE_ARGUMENTS,
            "--drop-regional-release",
            "--in-place",
            "--output-dir",
            str(tmp_path / "out"),
        ],
    )

    with pytest.raises(SystemExit) as raised:
        runpy.run_path(str(bundle), run_name="__main__")

    assert raised.value.code == 0
    (environment,) = snapshot_environments
    assert environment.get(skip_key) == skip_setting
    assert environment["PE_UPDATE_SNAPSHOTS"] == "1"
    assert os.environ.get(skip_key) == skip_setting


def step_names(runs):
    names = []
    for argv in runs:
        if argv[0] == "uv":
            names.append(f"uv {argv[1]}")
        elif argv[0] == "git":
            names.append(f"git {argv[1]}")
        elif "-m" in argv and "pytest" in argv:
            names.append("snapshots")
        else:
            names.append(
                next(
                    argument
                    for argument in argv[1:]
                    if not argument.startswith("-") and argument != "scripts/bundle.py"
                ).split("/")[-1]
            )
    return names


@pytest.mark.parametrize("country", ["us", "uk"])
def test_in_place_run_checks_the_build_made_with_another_model_then_certifies(
    certify_build, monkeypatch, tmp_path, country
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, country)
    args = certify_build.parse(
        ["--country", country, "--national-build", "nat-b1", "--local-area-build",
         "loc-b1", "--model-version", "2.200.0", "--in-place",
         "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    # Only the local-area build was made with another model version (2.199.0).
    expected = [
        "uv sync",
        "check-compatibility",
        "certify-data",
        "uv lock",
        "uv sync",
        "release_lock.py",
        "generate",
        "snapshots",
        "check",
    ]
    assert step_names(FakeShell.runs) == expected
    (check,) = [argv for argv in FakeShell.runs if "check-compatibility" in argv]
    local_uri = check[check.index("--manifest-uri") + 1]
    certify_data = next(argv for argv in FakeShell.runs if "certify-data" in argv)
    national_uri = certify_data[certify_data.index("--manifest-uri") + 1]
    assert national_uri.endswith(
        f"@{COMMIT_A}/releases/{RELEASES[country][0]}/nat-b1/release_manifest.json"
    )
    assert local_uri.endswith(
        f"@{COMMIT_B}/releases/{RELEASES[country][1]}/loc-b1/release_manifest.json"
    )
    assert certify_data[certify_data.index("--regional-manifest-uri") + 1] == local_uri
    assert certify_data[certify_data.index("--model-version") + 1] == "2.200.0"
    assert "--core-version" not in certify_data
    assert "--data-producer" in certify_data
    # The national build was made with 2.200.0, so it is certified without a
    # record; the local-area build was made with 2.199.0, so on its record.
    assert "--compatibility-record" not in certify_data
    assert certify_data[certify_data.index("--regional-compatibility-record") + 1] == (
        str(tmp_path / "out" / "py.compatibility" / "loc-b1.record.json")
    )
    head = subprocess.run(
        ["git", "log", "--oneline"],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert len(head.splitlines()) == 1
    # A job that commits the result itself stages exactly these paths.
    assert (tmp_path / "out" / "py.changed-paths.txt").read_text().splitlines() == [
        f"changelog.d/certify-{country}-nat-b1.changed.md",
        "src/policyengine/data/bundle/manifest.json",
    ]
    body = (tmp_path / "out" / "py.pr-body.md").read_text()
    assert f"{MODEL_PACKAGES[country]} 2.200.0" in body
    assert (
        f"`nat-b1`: made with {MODEL_PACKAGES[country]} 2.200.0, so certified on "
        "that basis with no compatibility check." in body
    )
    assert "`loc-b1`: passed; no stored column dropped" in body
    assert "1 input takes a default (`is_disabled`)" in body
    assert "2000 of 20000 households in `x.h5`" in body
    assert "ran separately" not in body


def test_each_build_made_with_another_model_is_certified_on_its_record(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "us")
    args = certify_build.parse(
        ["--country", "us", "--national-build", "nat-b1", "--local-area-build",
         "loc-b1", "--model-version", "2.201.0", "--core-version", "3.37.0",
         "--in-place", "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    code = certify_build.certify(args, hub=hub, shell_factory=FakeShell, repo=checkout)

    assert code == 0
    work_dir = tmp_path / "out" / "py.compatibility"
    checks = [argv for argv in FakeShell.runs if "check-compatibility" in argv]
    assert len(checks) == 2
    for argv, build in zip(checks, ("nat-b1", "loc-b1")):
        assert argv[argv.index("--model-version") + 1] == "2.201.0"
        assert argv[argv.index("--core-version") + 1] == "3.37.0"
        assert argv[argv.index("--work-dir") + 1] == str(work_dir)
        assert argv[argv.index("--output") + 1] == str(
            work_dir / f"{build}.record.json"
        )
    certify_data = next(argv for argv in FakeShell.runs if "certify-data" in argv)
    assert certify_data[certify_data.index("--compatibility-record") + 1] == str(
        work_dir / "nat-b1.record.json"
    )
    assert certify_data[certify_data.index("--regional-compatibility-record") + 1] == (
        str(work_dir / "loc-b1.record.json")
    )
    assert certify_data[certify_data.index("--core-version") + 1] == "3.37.0"


def test_a_named_core_checks_builds_made_with_the_certified_model(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, session = hub_for(certify_build, "uk")
    # Both builds were made with the model version certified for, on the
    # bundle's core, and claim no other core.
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--local-area-build",
         "loc-b1", "--model-version", "2.200.0", "--core-version", "3.47.0",
         "--in-place", "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    work_dir = tmp_path / "out" / "py.compatibility"
    checks = [argv for argv in FakeShell.runs if "check-compatibility" in argv]
    assert [argv[argv.index("--output") + 1] for argv in checks] == [
        str(work_dir / "nat-b1.record.json"),
        str(work_dir / "loc-b1.record.json"),
    ]
    for argv in checks:
        assert argv[argv.index("--model-version") + 1] == "2.200.0"
        assert argv[argv.index("--core-version") + 1] == "3.47.0"
    certify_data = next(argv for argv in FakeShell.runs if "certify-data" in argv)
    assert certify_data[certify_data.index("--compatibility-record") + 1] == str(
        work_dir / "nat-b1.record.json"
    )
    assert certify_data[certify_data.index("--regional-compatibility-record") + 1] == (
        str(work_dir / "loc-b1.record.json")
    )
    assert certify_data[certify_data.index("--core-version") + 1] == "3.47.0"
    body = (tmp_path / "out" / "py.pr-body.md").read_text()
    assert "no compatibility check" not in body
    assert "`nat-b1`: passed" in body
    assert "`loc-b1`: passed" in body


def test_a_named_core_equal_to_the_build_core_runs_no_check(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, session = hub_for(certify_build, "uk")
    # The national build was made with the model version and the core named;
    # the local-area build with the same model version on the bundle's core.
    session.add_build(
        RELEASES["uk"][0], "nat-b1", COMMIT_A, model="2.200.0", core="3.47.0"
    )
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--local-area-build",
         "loc-b1", "--model-version", "2.200.0", "--core-version", "3.47.0",
         "--in-place", "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    checks = [argv for argv in FakeShell.runs if "check-compatibility" in argv]
    assert [
        argv[argv.index("--manifest-uri") + 1].split("/")[-2] for argv in checks
    ] == ["loc-b1"]
    certify_data = next(argv for argv in FakeShell.runs if "certify-data" in argv)
    assert "--compatibility-record" not in certify_data
    assert "--regional-compatibility-record" in certify_data
    body = (tmp_path / "out" / "py.pr-body.md").read_text()
    assert (
        "`nat-b1`: made with policyengine-uk 2.200.0, so certified on that basis "
        "with no compatibility check." in body
    )


def test_without_a_named_core_a_build_made_with_the_model_is_not_checked(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, session = hub_for(certify_build, "uk")
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--local-area-build",
         "loc-b1", "--model-version", "2.200.0", "--in-place",
         "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    assert not [argv for argv in FakeShell.runs if "check-compatibility" in argv]


@pytest.mark.parametrize("shown", [True, False])
def test_a_commands_output_is_logged_and_shown_only_when_asked(
    certify_build, tmp_path, capsys, shown
):
    run = certify_build.Shell(tmp_path, tmp_path / "log.txt")
    options = {"show_output": True} if shown else {}

    result = run(["echo", "part 1 of 9 loads"], step="check", **options)

    assert result.stdout == "part 1 of 9 loads\n"
    assert "\npart 1 of 9 loads\n" in (tmp_path / "log.txt").read_text()
    printed = capsys.readouterr().out.splitlines()
    assert printed.count("part 1 of 9 loads") == shown


def checked_separately_arguments(tmp_path, *extra, model="2.201.0"):
    """One US certification's arguments, for a job that checks one build or
    for the job that certifies the finished checks."""

    return ["--country", "us", "--national-build", "nat-b1", "--local-area-build",
            "loc-b1", "--model-version", model, "--in-place",
            "--output-dir", str(tmp_path / "out"), *extra]  # fmt: skip


def changed_files(checkout):
    return subprocess.run(
        ["git", "status", "--porcelain"],
        cwd=checkout,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


@pytest.mark.parametrize(
    ("kind", "build", "commit", "release"),
    [
        ("national", "nat-b1", COMMIT_A, RELEASES["us"][0]),
        ("local-area", "loc-b1", COMMIT_B, RELEASES["us"][1]),
    ],
)
def test_check_only_checks_one_build_and_changes_nothing_in_the_checkout(
    certify_build, monkeypatch, tmp_path, kind, build, commit, release
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "us")
    args = certify_build.parse(
        checked_separately_arguments(
            tmp_path, "--core-version", "3.37.0", "--check-only", kind
        )
    )

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    assert step_names(FakeShell.runs) == ["uv sync", "check-compatibility"]
    check = FakeShell.runs[-1]
    uri = check[check.index("--manifest-uri") + 1]
    assert uri.endswith(f"@{commit}/releases/{release}/{build}/release_manifest.json")
    assert check[check.index("--model-version") + 1] == "2.201.0"
    assert check[check.index("--core-version") + 1] == "3.37.0"
    result = (tmp_path / "out" / f"{kind}.json").read_text()
    assert json.loads(result) == {
        "manifest_uri": uri,
        "record": check_record(uri, "3.37.0"),
    }
    # One text line, so a workflow job can pass it on as an output.
    assert len(result.splitlines()) == 1
    assert changed_files(checkout) == ""


def test_check_only_says_when_a_build_needs_no_check(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "us")
    # The national build was made with this model version.
    args = certify_build.parse(
        checked_separately_arguments(
            tmp_path, "--check-only", "national", model="2.200.0"
        )
    )
    FakeShell.runs = []

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    assert FakeShell.runs == []
    result = json.loads((tmp_path / "out" / "national.json").read_text())
    assert result["record"] is None
    assert result["manifest_uri"].endswith("/nat-b1/release_manifest.json")


def test_check_only_checks_a_build_on_another_core_than_its_own(
    certify_build, monkeypatch, tmp_path
):
    """As in a core check, which keeps the model version the build was made with."""

    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "us")
    args = certify_build.parse(
        checked_separately_arguments(
            tmp_path,
            "--core-version",
            "3.37.0",
            "--check-only",
            "national",
            model="2.200.0",
        )
    )

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    assert step_names(FakeShell.runs) == ["uv sync", "check-compatibility"]
    result = json.loads((tmp_path / "out" / "national.json").read_text())
    assert result["record"]["core_version"] == "3.37.0"


@pytest.mark.parametrize(
    ("model", "core"),
    [("2.201.0", None), ("2.200.0", None), ("2.200.0", "3.37.0")],
    ids=["both", "local-area", "named core"],
)
def test_finished_checks_are_certified_without_running_them_again(
    certify_build, monkeypatch, tmp_path, model, core
):
    """The results of ``--check-only`` runs, as the workflow's jobs pass them on.

    With 2.200.0, the model the national build was made with, only the
    local-area build has a record, unless another core is named."""

    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    named_core = [] if core is None else ["--core-version", core]
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "us")
    for kind in ("national", "local-area"):
        check_args = certify_build.parse(
            checked_separately_arguments(
                tmp_path, "--check-only", kind, *named_core, model=model
            )
        )
        assert certify_outcome(certify_build, check_args, hub, checkout) == 0
    args = certify_build.parse(
        checked_separately_arguments(
            tmp_path,
            "--check-results",
            str(tmp_path / "out"),
            *named_core,
            model=model,
        )
    )

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    assert step_names(FakeShell.runs) == [
        "uv sync",
        "certify-data",
        "uv lock",
        "uv sync",
        "release_lock.py",
        "generate",
        # With a named core, the other country's run regenerates them.
        *(["snapshots"] if core is None else []),
        "check",
    ]
    certify_data = next(argv for argv in FakeShell.runs if "certify-data" in argv)
    builds = {
        "--compatibility-record": "--manifest-uri",
        "--regional-compatibility-record": "--regional-manifest-uri",
    }
    if model == "2.200.0" and core is None:
        assert "--compatibility-record" not in certify_data
        del builds["--compatibility-record"]
    for record_flag, uri_flag in builds.items():
        # Each build's own record.
        record = Path(certify_data[certify_data.index(record_flag) + 1])
        uri = certify_data[certify_data.index(uri_flag) + 1]
        assert json.loads(record.read_text()) == check_record(uri, core or BUNDLE_CORE)
    if core is None:
        assert "--core-version" not in certify_data
    else:
        assert certify_data[certify_data.index("--core-version") + 1] == core
    body = (tmp_path / "out" / "py.pr-body.md").read_text()
    assert "`loc-b1`: passed; no stored column dropped" in body
    assert "The compatibility checks ran separately" in body


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda results: results.pop("local-area"), "no readable result"),
        (
            lambda results: results["local-area"].update(record=None),
            "needs a compatibility check",
        ),
        (
            lambda results: results["local-area"].update(
                manifest_uri=results["national"]["manifest_uri"]
            ),
            "was checked at",
        ),
        (
            lambda results: results["national"].update(record=CHECK_RECORD),
            "needs no compatibility check",
        ),
        (
            # main's core pin moved after the check.
            lambda results: results["local-area"]["record"].update(
                core_version="3.30.0"
            ),
            "was checked with policyengine-core 3.30.0",
        ),
    ],
    ids=["missing", "not checked", "another build", "unneeded record", "another core"],
)
def test_finished_checks_that_do_not_fit_the_certification_are_refused(
    certify_build, monkeypatch, tmp_path, change, message
):
    """Never replaced by a check here: the machine may be too small for it."""

    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "us")
    results = {}
    for kind in ("national", "local-area"):
        check_args = certify_build.parse(
            checked_separately_arguments(
                tmp_path, "--check-only", kind, model="2.200.0"
            )
        )
        assert certify_outcome(certify_build, check_args, hub, checkout) == 0
        results[kind] = json.loads((tmp_path / "out" / f"{kind}.json").read_text())
    change(results)
    given = tmp_path / "given"
    given.mkdir()
    for kind, result in results.items():
        (given / f"{kind}.json").write_text(json.dumps(result))
    args = certify_build.parse(
        checked_separately_arguments(
            tmp_path, "--check-results", str(given), model="2.200.0"
        )
    )
    FakeShell.runs = []

    refusal = certify_outcome(certify_build, args, hub, checkout)

    assert isinstance(refusal, certify_build.CertifyError)
    assert message in str(refusal)
    assert FakeShell.runs == []
    assert changed_files(checkout) == ""


@pytest.mark.parametrize(
    ("extra", "needed"),
    [
        (["--check-only", "national"], 5000),
        (["--check-only", "local-area"], 3000),
        (["--check-results", "results"], 0),
    ],
)
def test_disk_check_counts_only_what_this_run_downloads(
    certify_build, monkeypatch, tmp_path, capsys, extra, needed
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, session = hub_for(certify_build, "us")
    session.add_build(RELEASES["us"][0], "nat-b1", COMMIT_A, size=5000)
    session.add_build(RELEASES["us"][1], "loc-b1", COMMIT_B, model="2.199.0", size=3000)
    args = certify_build.parse(
        checked_separately_arguments(tmp_path, "--dry-run", *extra)
    )

    certify_build.certify(args, hub=hub, shell_factory=FakeShell, repo=checkout)

    assert json.loads(capsys.readouterr().out)["needed_bytes"] == needed


def bundle_with_us_certificate_on(core: str) -> dict:
    """The bundle, with the US certificate naming ``core``, as a certification
    on a compatibility record leaves it."""

    bundle = copy.deepcopy(BUNDLE)
    certification = bundle["data_releases"]["us"]["certification"]
    certification["core_binding"] = "certified"
    certification["certified_for_core_version"] = core
    return bundle


def bundle_with_us_certificate_following_the_pin() -> dict:
    """The bundle, with the US certificate following the core pin instead of
    naming a core, as a certification on the build's own model leaves it."""

    bundle = copy.deepcopy(BUNDLE)
    certification = bundle["data_releases"]["us"]["certification"]
    certification["core_binding"] = "bundle_pin"
    certification.pop("certified_for_core_version", None)
    return bundle


def strict_check(runs):
    return next(argv for argv in runs if "--strict-tros" in argv)


def snapshot_step(runs):
    return next(argv for argv in runs if "pytest" in argv)


def other_country_command(certify_build, country, core, output_dir):
    """The full certify-build command for ``country``'s pinned builds and model
    version, as a run that leaves it on the previous core prints it."""

    record = BUNDLE["data_releases"][country]
    national = certify_build.pinned_national(record, REPOS[country])
    local_area = certify_build.pinned_local_area(record, REPOS[country])
    return " ".join(
        [
            "python scripts/bundle.py certify-build --country", country,
            "--national-release", national.release,
            "--national-build", national.build,
            "--national-data-commit", national.commit,
            "--keep-regional-release" if local_area else "--drop-regional-release",
            "--model-version", BUNDLE["packages"][MODEL_PACKAGES[country]]["version"],
            "--core-version", core, "--in-place", "--output-dir", str(output_dir),
        ]
    )  # fmt: skip


UK_CORE_MOVE = [
    "--country", "uk", "--national-build", "nat-b1", "--local-area-build",
    "loc-b1", "--model-version", "2.200.0",
]  # fmt: skip


def test_a_core_move_leaves_the_other_countrys_core_to_its_own_run(
    certify_build, monkeypatch, tmp_path
):
    """Moving the shared core pin for the UK leaves the US certificate on the
    previous core until the US is certified for the new one in the same
    checkout; the strict check leaves out only that comparison, and the
    output and pull request body say so."""

    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path, bundle_with_us_certificate_on(BUNDLE_CORE))
    hub, session = hub_for(certify_build, "uk")
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    args = certify_build.parse(
        [*UK_CORE_MOVE, "--core-version", "3.47.0", "--in-place",
         "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    assert strict_check(FakeShell.runs)[-2:] == ["--pending-core-country", "us"]
    # Any pytest session of the snapshot tests loads both countries' models
    # (through the tests' conftest), and loading the US model would refuse its
    # certificate on the new core. The US run in this checkout, which must
    # come before any push, regenerates every country's snapshots.
    assert not any("pytest" in argv for argv in FakeShell.runs)
    body = (tmp_path / "out" / "py.pr-body.md").read_text()
    assert (
        "- Household snapshots: not regenerated by this run; loading the US "
        "model would refuse its certificate on policyengine-core 3.47.0, so "
        "the US run in this checkout regenerates every country's snapshots."
    ) in body
    assert (
        "- **Still to certify for policyengine-core 3.47.0 in this checkout:** "
        f"US, whose certificate names policyengine-core {BUNDLE_CORE}."
    ) in body


@pytest.mark.parametrize(
    ("bundle", "core_arguments"),
    [
        (bundle_with_us_certificate_following_the_pin(), ["--core-version", "3.47.0"]),
        (bundle_with_us_certificate_on(BUNDLE_CORE), []),
        (bundle_with_us_certificate_on("3.47.0"), ["--core-version", "3.47.0"]),
    ],
    ids=["follows-the-pin", "core-not-moved", "already-on-the-new-core"],
)
def test_the_strict_check_covers_every_country_unless_one_is_left_on_the_old_core(
    certify_build, monkeypatch, tmp_path, bundle, core_arguments
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path, bundle)
    hub, session = hub_for(certify_build, "uk")
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    args = certify_build.parse(
        [*UK_CORE_MOVE, *core_arguments, "--in-place",
         "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    assert "--pending-core-country" not in strict_check(FakeShell.runs)
    assert snapshot_step(FakeShell.runs)[-2:] == [
        "tests/test_household_calculator_snapshot.py",
        "-q",
    ]
    body = (tmp_path / "out" / "py.pr-body.md").read_text()
    assert "Still to certify" not in body


@pytest.mark.parametrize("publish", [["--push"], ["--push", "--open-pr"]])
def test_a_core_move_with_another_country_still_to_certify_is_not_pushed(
    certify_build, monkeypatch, tmp_path, publish
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path, bundle_with_us_certificate_on(BUNDLE_CORE))
    hub, session = hub_for(certify_build, "uk")
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    worktree = tmp_path / "certify-worktree"
    args = certify_build.parse(
        [*UK_CORE_MOVE, "--core-version", "3.47.0", "--base-ref", "HEAD",
         "--worktree", str(worktree), "--skip-writer-check", "testing", *publish]
    )  # fmt: skip
    FakeShell.runs = []

    outcome = certify_outcome(certify_build, args, hub, checkout)

    assert isinstance(outcome, certify_build.CertifyError)
    assert "US" in str(outcome)
    assert "--in-place" in str(outcome)
    assert FakeShell.runs == []
    assert not worktree.exists()


def test_a_core_move_without_push_says_to_certify_the_other_country_next(
    certify_build, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path, bundle_with_us_certificate_on(BUNDLE_CORE))
    hub, session = hub_for(certify_build, "uk")
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    worktree = tmp_path / "certify-worktree"
    args = certify_build.parse(
        [*UK_CORE_MOVE, "--core-version", "3.47.0", "--base-ref", "HEAD",
         "--worktree", str(worktree), "--skip-writer-check", "testing"]
    )  # fmt: skip

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    next_step = capsys.readouterr().out.split("Next: ", 1)[1]
    # Its own output folder, so the first run's pull request body stays.
    us_output = tmp_path / "certify-worktree-us"
    command = other_country_command(certify_build, "us", "3.47.0", us_output)
    assert next_step.startswith(
        f"in {args.worktree}, run `{command}`, then commit the paths it lists in "
        f"{us_output / 'certify-worktree.changed-paths.txt'}; then push it with "
    )
    assert "adding the pull request body each run wrote" in next_step


def test_an_in_place_core_move_says_to_commit_before_the_other_countrys_run(
    certify_build, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path, bundle_with_us_certificate_on(BUNDLE_CORE))
    hub, session = hub_for(certify_build, "uk")
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    args = certify_build.parse(
        [*UK_CORE_MOVE, "--core-version", "3.47.0", "--in-place",
         "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    assert certify_outcome(certify_build, args, hub, checkout) == 0

    next_step = capsys.readouterr().out.split("Next: ", 1)[1]
    output = args.output_dir
    command = other_country_command(certify_build, "us", "3.47.0", output / "py-us")
    assert next_step.startswith(
        f"commit the paths listed in {output / 'py.changed-paths.txt'}; then "
        f"in {checkout}, run `{command}`, then commit the paths it lists in "
        f"{output / 'py-us' / 'py.changed-paths.txt'}"
    )


def test_the_run_that_moves_the_core_pin_says_so_in_its_changelog_fragment(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, session = hub_for(certify_build, "uk")
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    args = certify_build.parse(
        [*UK_CORE_MOVE, "--core-version", "3.47.0", "--in-place",
         "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    assert certify_outcome(certify_build, args, hub, checkout) == 0

    fragment = checkout / "changelog.d/certify-uk-nat-b1.changed.md"
    assert fragment.read_text() == (
        f"x It moves policyengine-core from {BUNDLE_CORE} to 3.47.0.\n"
    )


def test_a_run_that_keeps_the_core_pin_leaves_its_changelog_fragment(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, session = hub_for(certify_build, "uk")
    session.add_build(RELEASES["uk"][1], "loc-b1", COMMIT_B, model="2.200.0")
    args = certify_build.parse(
        [*UK_CORE_MOVE, "--core-version", BUNDLE_CORE, "--in-place",
         "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    assert certify_outcome(certify_build, args, hub, checkout) == 0

    fragment = checkout / "changelog.d/certify-uk-nat-b1.changed.md"
    assert fragment.read_text() == "x\n"


def test_check_summary_names_what_the_check_found(certify_build):
    record = {
        "defaulted_inputs": [f"input_{number}" for number in range(12)],
        "never_modelled_columns": [],
        "artifacts": {},
    }

    summary = certify_build.check_summary(record)

    assert summary.startswith(
        "passed; no stored column dropped; 12 inputs take defaults"
    )
    assert "`input_9` and 2 more" in summary
    assert "the model reads every stored column" in summary


def test_worktree_run_commits_on_a_new_branch_with_the_named_co_author(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "uk")
    worktree = tmp_path / "certify-worktree"
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--drop-regional-release",
         "--base-ref", "HEAD", "--worktree", str(worktree), "--skip-writer-check",
         "testing", "--co-author", "A B <a@b.c>"]
    )  # fmt: skip

    code = certify_outcome(certify_build, args, hub, checkout)

    assert code == 0
    branch = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert branch == "certify/uk/nat-b1/policyengine-uk-2.200.0"
    message = subprocess.run(
        ["git", "log", "-1", "--format=%B"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert message.startswith(
        "Certify Microcosm UK build nat-b1 for policyengine-uk 2.200.0"
    )
    assert "Co-Authored-By: A B <a@b.c>" in message
    committed = subprocess.run(
        ["git", "show", "--name-only", "--format=", "HEAD"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert committed == [
        "changelog.d/certify-uk-nat-b1.changed.md",
        "src/policyengine/data/bundle/manifest.json",
    ]
    certify_data = next(argv for argv in FakeShell.runs if "certify-data" in argv)
    assert "--drop-regional-release" in certify_data
    assert not any(argv[:2] == ["git", "push"] for argv in FakeShell.runs)
    assert sum("check-compatibility" in argv for argv in FakeShell.runs) == 0


def test_keep_regional_release_reads_the_bundles_local_area_build_at_its_commit(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    pinned = certify_build.pinned_local_area(BUNDLE["data_releases"]["uk"], REPOS["uk"])
    hub, session = hub_for(certify_build, "uk", local_build=pinned.build)
    session.history_pages = [[pinned.commit]]
    session.files[
        (
            f"releases/{pinned.release}/{pinned.build}/release_manifest.json",
            pinned.commit,
        )
    ] = folder_manifest(pinned.release, pinned.build)
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--keep-regional-release",
         "--in-place", "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    assert certify_outcome(certify_build, args, hub, checkout) == 0

    certify_data = next(argv for argv in FakeShell.runs if "certify-data" in argv)
    assert (
        certify_data[certify_data.index("--regional-manifest-uri") + 1]
        == (BUNDLE["data_releases"]["uk"]["regional_source_manifest_uri"])
    )


def test_in_place_run_refuses_a_checkout_with_changed_files(certify_build, tmp_path):
    checkout = bundle_checkout(tmp_path)
    (checkout / "src/policyengine/data/bundle/manifest.json").write_text("{}")
    hub, _ = hub_for(certify_build, "uk")
    args = certify_build.parse(
        [
            "--country",
            "uk",
            "--national-build",
            "nat-b1",
            "--drop-regional-release",
            "--in-place",
        ]
    )

    with pytest.raises(certify_build.CertifyError, match="no changes to tracked files"):
        certify_build.certify(args, hub=hub, shell_factory=FakeShell, repo=checkout)


# --- Cores, constants and failures -------------------------------------------


def test_us_certification_rewrites_the_us_region_and_model_pins(
    certify_build, tmp_path
):
    old = record_for("nat-old", COMMIT_A, "2.2.2", "2.2.1")
    new = record_for("nat-new", COMMIT_C, "2.3.0", "2.3.0")
    old_local = certify_build.BuildPin("loc", "loc-old", COMMIT_B)
    new_local = certify_build.BuildPin("loc", "loc-new", "d" * 40)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_us_regions.py").write_text(
        f'LOCAL = ("releases/loc/" "loc-old/" "x.h5@{COMMIT_B}")\n'
        f'NATIONAL = ("releases/nat/" "nat-old/x.h5" "@{COMMIT_A}")\n'
    )
    (tmp_path / "tests/test_spm_bundle_tooling.py").write_text(
        'assert version == "2.2.2"\n'
    )

    changed = certify_build.rewrite_constants(
        tmp_path, certify_build.constant_replacements(old, new, old_local, new_local)
    )

    assert changed == ["tests/test_spm_bundle_tooling.py", "tests/test_us_regions.py"]
    assert (tmp_path / "tests/test_us_regions.py").read_text() == (
        f'LOCAL = ("releases/loc/" "loc-new/" "x.h5@{"d" * 40}")\n'
        f'NATIONAL = ("releases/nat/" "nat-new/x.h5" "@{COMMIT_C}")\n'
    )
    assert (tmp_path / "tests/test_spm_bundle_tooling.py").read_text() == (
        'assert version == "2.3.0"\n'
    )
    for relative in changed:
        assert certify_build.certification_path(relative, "us", "nat-new")


def test_kept_local_area_build_on_the_old_national_commit_is_left_to_a_person(
    certify_build,
):
    old = record_for("nat-old", COMMIT_A, "2.199.0", "2.199.0")
    new = record_for("nat-new", COMMIT_C, "2.200.0", "2.200.0")
    kept = certify_build.BuildPin("loc", "loc-b1", COMMIT_A)

    assert certify_build.shared_local_area_commit(old, new, kept, kept) == COMMIT_A


def test_values_shared_with_the_other_country_are_left_to_a_person(certify_build):
    split = getattr(certify_build, "split_shared_values", None)
    shared_values = getattr(certify_build, "other_country_values", None)
    assert split is not None and shared_values is not None, (
        "no way to hold back values another country also certifies"
    )
    uk_values = shared_values(BUNDLE, "us")

    kept, held = split([("0.1.0", "0.2.0"), ("nat-old", "nat-new")], uk_values)

    assert BUNDLE["data_releases"]["uk"]["data_package"]["version"] in uk_values
    assert BUNDLE["data_releases"]["uk"]["model_package"]["version"] in uk_values
    assert kept == [("nat-old", "nat-new")]
    assert held == [("0.1.0", "0.2.0")]
    body = certify_build.pr_body(body_context("us", held_constants=held))
    assert "- [ ] **Constants another country shares.**" in body
    assert "`0.1.0` (now `0.2.0`)" in body


def test_certificate_bound_to_the_checked_core_is_reported_as_certified(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "us")
    args = certify_build.parse(
        ["--country", "us", "--national-build", "nat-b1", "--local-area-build",
         "loc-b1", "--model-version", "2.201.0", "--in-place",
         "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    certify_build.certify(args, hub=hub, shell_factory=FakeShell, repo=checkout)

    body = (tmp_path / "out" / "py.pr-body.md").read_text()
    assert f"policyengine-core {BUNDLE_CORE} (`core_binding: certified`)" in body


def test_build_without_a_record_outside_the_bound_core_is_refused_first(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, session = hub_for(certify_build, "us")
    session.add_build(RELEASES["us"][0], "nat-b1", COMMIT_A, core="3.32.5")
    args = certify_build.parse(
        ["--country", "us", "--national-build", "nat-b1", "--local-area-build",
         "loc-b1", "--in-place", "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip
    FakeShell.runs = []

    with pytest.raises(Exception) as raised:
        certify_build.certify(args, hub=hub, shell_factory=FakeShell, repo=checkout)

    assert raised.type is certify_build.CertifyError
    assert "--core-version 3.32.5" in str(raised.value)
    assert FakeShell.runs == []


@pytest.mark.parametrize("with_worktree", [False, True], ids=["branch", "worktree"])
def test_existing_local_branch_is_refused_before_the_worktree(
    certify_build, monkeypatch, tmp_path, with_worktree
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    branch = "certify/uk/nat-b1/policyengine-uk-2.200.0"
    earlier = tmp_path / "earlier-run"
    if with_worktree:
        subprocess.run(
            ["git", "worktree", "add", "-q", "-b", branch, str(earlier)],
            cwd=checkout,
            check=True,
        )
    else:
        subprocess.run(["git", "branch", branch], cwd=checkout, check=True)
    hub, _ = hub_for(certify_build, "uk")
    worktree = tmp_path / "second-try"
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--drop-regional-release",
         "--base-ref", "HEAD", "--worktree", str(worktree), "--skip-writer-check",
         "testing"]
    )  # fmt: skip

    with pytest.raises(Exception) as raised:
        certify_build.certify(args, hub=hub, shell_factory=FakeShell, repo=checkout)

    assert raised.type is certify_build.CertifyError
    message = str(raised.value)
    # A finished earlier run is pushed, not thrown away.
    assert f"git -C {checkout} push -u origin {branch}" in message
    assert f"git -C {checkout} branch -D {branch}" in message
    if with_worktree:
        # A branch checked out in a worktree cannot be deleted, so that goes first.
        removal = f"git -C {checkout} worktree remove --force {earlier.resolve()}"
        assert message.index(removal) < message.index("branch -D")
    else:
        assert "worktree remove" not in message
    assert not worktree.exists()


def test_failed_step_names_the_commands_that_clean_up(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "uk")
    worktree = tmp_path / "certify-worktree"
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--drop-regional-release",
         "--base-ref", "HEAD", "--worktree", str(worktree), "--skip-writer-check",
         "testing"]
    )  # fmt: skip

    class StepFails(FakeShell):
        """Fails at certify-data, as a real step can."""

        def __call__(self, argv, **kwargs):
            if "certify-data" in argv:
                raise certify_build.CertifyError("certify-data exited 1")
            return super().__call__(argv, **kwargs)

    with pytest.raises(certify_build.CertifyError) as raised:
        certify_build.certify(args, hub=hub, shell_factory=StepFails, repo=checkout)

    message = str(raised.value)
    assert message.startswith("certify-data exited 1")
    # The commands work from any folder.
    assert f"git -C {checkout} worktree remove --force {worktree}" in message
    assert (
        f"git -C {checkout} branch -D certify/uk/nat-b1/policyengine-uk-2.200.0"
        in message
    )


@pytest.mark.parametrize(
    "failure",
    [
        subprocess.CalledProcessError(128, ["git", "fetch"]),
        subprocess.TimeoutExpired(["gh", "pr", "list"], 60),
        FileNotFoundError(2, "No such file or directory", "uv"),
    ],
    ids=["exit", "timeout", "missing-program"],
)
def test_command_failures_are_refusals(certify_build, monkeypatch, capsys, failure):
    def fails(args, **kwargs):
        raise failure

    monkeypatch.setattr(certify_build, "certify", fails)
    args = certify_build.parse(BASE_ARGUMENTS + ["--drop-regional-release"])

    try:
        code = certify_build.run_command(args)
    except Exception as error:  # the failure escaped
        code = error

    assert code == 2
    assert capsys.readouterr().err.startswith("REFUSED: ")


class NotJsonAnswer:
    status_code = 200
    content = b"<html>busy</html>"
    links: dict = {}

    def json(self):
        raise ValueError("Expecting value: line 1 column 1 (char 0)")


class NotJsonSession:
    def get(self, url, headers=None, timeout=None):
        return NotJsonAnswer()

    def post(self, url, headers=None, timeout=None, data=None):
        return NotJsonAnswer()


@pytest.mark.parametrize(
    "read",
    [
        lambda hub: hub.commit_on_main(REPOS["us"], COMMIT_A),
        lambda hub: hub.folder_bytes(REPOS["us"], "releases/r/b", COMMIT_A),
        lambda hub: hub.last_commit(REPOS["us"], "releases/r/b/release_manifest.json"),
    ],
    ids=["history", "folder", "publishing-commit"],
)
def test_hub_answer_that_is_not_json_is_refused(certify_build, read):
    hub = certify_build.Hub(token=None, session=NotJsonSession())

    with pytest.raises(Exception) as raised:
        read(hub)

    assert raised.type is certify_build.CertifyError
    assert "not JSON" in str(raised.value)


def test_relative_paths_are_read_from_where_the_command_runs(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)

    args = certify_build.parse(
        BASE_ARGUMENTS
        + ["--drop-regional-release", "--worktree", "wt", "--output-dir", "out"]
    )

    assert args.worktree == (tmp_path / "wt").resolve()
    assert args.output_dir == (tmp_path / "out").resolve()


def test_pull_request_opens_against_the_named_base(
    certify_build, monkeypatch, tmp_path
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "uk")
    try:
        args = certify_build.parse(
            ["--country", "uk", "--national-build", "nat-b1",
             "--drop-regional-release", "--base-ref", "HEAD", "--worktree",
             str(tmp_path / "certify-worktree"), "--skip-writer-check", "testing",
             "--push", "--open-pr", "--pr-base", "claude/earlier-change"]
        )  # fmt: skip
    except SystemExit:
        args = None
    assert args is not None, "certify-build has no --pr-base"

    assert certify_outcome(certify_build, args, hub, checkout) == 0

    opened = next(argv for argv in FakeShell.runs if argv[:3] == ["gh", "pr", "create"])
    assert opened[opened.index("--base") + 1] == "claude/earlier-change"


def test_importing_the_script_skips_the_country_models_only_while_importing():
    environment = {
        key: value
        for key, value in os.environ.items()
        if key != "POLICYENGINE_SKIP_COUNTRY_IMPORTS"
    }
    probe = (
        "import importlib.util, os, sys\n"
        "path, entries = sys.path, list(sys.path)\n"
        f"spec = importlib.util.spec_from_file_location('probe', {str(SCRIPT)!r})\n"
        "module = importlib.util.module_from_spec(spec)\n"
        "sys.modules['probe'] = module\n"
        "spec.loader.exec_module(module)\n"
        "assert sys.path is path and sys.path == entries\n"
        "import policyengine\n"
        "print(policyengine._SKIP_COUNTRY_IMPORTS,"
        " 'POLICYENGINE_SKIP_COUNTRY_IMPORTS' in os.environ)\n"
    )

    answer = subprocess.run(
        [sys.executable, "-c", probe],
        env=environment,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout.split()

    assert answer == ["True", "False"]


def test_disk_check_counts_only_the_builds_the_check_downloads(
    certify_build, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, session = hub_for(certify_build, "us")
    session.add_build(RELEASES["us"][0], "nat-b1", COMMIT_A, size=5000)
    session.add_build(RELEASES["us"][1], "loc-b1", COMMIT_B, model="2.199.0", size=3000)
    args = certify_build.parse(
        ["--country", "us", "--national-build", "nat-b1", "--local-area-build",
         "loc-b1", "--in-place", "--dry-run", "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    certify_build.certify(args, hub=hub, shell_factory=FakeShell, repo=checkout)

    plan = json.loads(capsys.readouterr().out)
    assert plan["needed_bytes"] == 3000


def test_old_value_that_stands_for_two_new_values_is_left_to_a_person(certify_build):
    # The UK today: built with and certified for 2.179.2; now certified for
    # 2.180.0 on the same build.
    old = record_for("nat-b1", COMMIT_A, "2.179.2", "2.179.2")
    new = record_for("nat-b1", COMMIT_A, "2.180.0", "2.179.2")

    replacements = certify_build.constant_replacements(old, new, None, None)

    assert ("2.179.2", "2.180.0") not in replacements
    ambiguous = getattr(certify_build, "ambiguous_constants", None)
    assert ambiguous is not None, "no way to find values a rewrite cannot place"
    assert ambiguous(old, new) == {"2.179.2": ["2.179.2", "2.180.0"]}
    body = certify_build.pr_body(
        body_context("uk", ambiguous_constants=ambiguous(old, new))
    )
    assert "- [ ] **Constants that hold more than one certified value.**" in body
    assert "`2.179.2` (now `2.179.2` and `2.180.0`)" in body


BASIS_TESTS = """class TestBundle:
    def test__given_us_manifest__then_has_pinned_model_and_data_packages(self):
        fixture = {"built_with_model_package": {"version": "2.2.1"}}
        assert manifest.certification.compatibility_basis == (
            "legacy_compatible_model_package"
        )

    @pytest.mark.slow
    def test__given_legacy_manifest__then_keeps_its_basis(self):
        assert basis == "legacy_compatible_model_package"
"""


def test_basis_moves_only_in_the_test_that_pins_the_countrys_certificate(
    certify_build, tmp_path
):
    rewrite = getattr(certify_build, "rewrite_basis_constant", None)
    assert rewrite is not None, "the basis constant is never rewritten"
    (tmp_path / "tests").mkdir()
    tests = tmp_path / "tests/test_release_manifests.py"
    tests.write_text(BASIS_TESTS)

    moved = rewrite(
        tmp_path, "us", "legacy_compatible_model_package", "built_with_model_package"
    )

    assert moved is True
    assert tests.read_text() == BASIS_TESTS.replace(
        '            "legacy_compatible_model_package"\n',
        '            "built_with_model_package"\n',
    )
    assert rewrite(tmp_path, "uk", "built_with_model_package", "x") is False
    assert rewrite(tmp_path, "us", "same", "same") is None
    body = certify_build.pr_body(
        body_context("uk", basis_left=("built_with_model_package", "x"))
    )
    assert "- [ ] **Compatibility basis constant.**" in body


@pytest.mark.parametrize(
    ("failing_step", "expected", "advice"),
    [
        (["git", "push"], "is committed on branch", "push -u origin"),
        (["gh", "pr"], "is pushed", "gh pr create --draft"),
    ],
    ids=["push", "pull-request"],
)
def test_failure_after_the_commit_keeps_the_certification(
    certify_build, monkeypatch, tmp_path, failing_step, expected, advice
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "uk")
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--drop-regional-release",
         "--base-ref", "HEAD", "--worktree", str(tmp_path / "certify-worktree"),
         "--skip-writer-check", "testing", "--push", "--open-pr"]
    )  # fmt: skip

    class StepFails(FakeShell):
        def __call__(self, argv, **kwargs):
            if list(argv[:2]) == failing_step:
                raise certify_build.CertifyError(f"{' '.join(failing_step)} failed")
            return super().__call__(argv, **kwargs)

    refusal = certify_outcome(certify_build, args, hub, checkout, StepFails)

    message = str(refusal)
    assert expected in message
    assert advice in message
    assert "git branch -D" not in message
    assert "git worktree remove" not in message


def test_rewritten_constant_files_are_formatted(certify_build, monkeypatch, tmp_path):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    # BASIS_TESTS pins the US basis as `legacy_compatible_model_package`, so
    # the checkout's bundle names that basis too, whichever basis the
    # installed bundle names.
    bundle_path = checkout / "src/policyengine/data/bundle/manifest.json"
    bundle = json.loads(bundle_path.read_text())
    bundle["data_releases"]["us"]["certification"]["compatibility_basis"] = (
        "legacy_compatible_model_package"
    )
    bundle_path.write_text(json.dumps(bundle))
    (checkout / "tests").mkdir()
    (checkout / "tests/test_release_manifests.py").write_text(BASIS_TESTS)
    commit_all(checkout)
    hub, _ = hub_for(certify_build, "us")
    args = certify_build.parse(
        ["--country", "us", "--national-build", "nat-b1", "--drop-regional-release",
         "--in-place", "--output-dir", str(tmp_path / "out")]
    )  # fmt: skip

    assert certify_outcome(certify_build, args, hub, checkout) == 0

    # The US basis moved, and a rewritten literal changes the line's length.
    assert (checkout / "tests/test_release_manifests.py").read_text() == (
        BASIS_TESTS.replace(
            '            "legacy_compatible_model_package"\n',
            '            "built_with_model_package"\n',
        )
    )
    formats = [argv for argv in FakeShell.runs if argv[1:4] == ["-m", "ruff", "format"]]
    assert formats == [
        [str(checkout / ".venv/bin/python"), "-m", "ruff", "format",
         "tests/test_release_manifests.py"]
    ]  # fmt: skip
    steps = step_names(FakeShell.runs)
    assert steps.index("ruff") < steps.index("snapshots")


def test_branch_names_both_builds_like_the_scheduled_workflow(
    certify_build, monkeypatch, tmp_path
):
    # The scheduled workflow (scripts/compatibility_workflow.py) names its
    # branches certify/<country>/<national>/<local area>/<package>-<version>,
    # and skips a model version once a pull request from that branch exists.
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "uk")
    worktree = tmp_path / "certify-worktree"
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--local-area-build",
         "loc-b1", "--base-ref", "HEAD", "--worktree", str(worktree),
         "--skip-writer-check", "testing"]
    )  # fmt: skip

    assert certify_outcome(certify_build, args, hub, checkout) == 0

    branch = subprocess.run(
        ["git", "branch", "--show-current"],
        cwd=worktree,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert branch == "certify/uk/nat-b1/loc-b1/policyengine-uk-2.200.0"


def test_writer_check_lets_another_local_area_build_be_certified(
    certify_build, monkeypatch, tmp_path
):
    fake_listing(
        monkeypatch,
        certify_build,
        [
            {
                "number": 1,
                "title": "Certify Microcosm UK build nat-b1 for policyengine-uk 2.200.0",
                "body": "local-area build `loc-b1`",
                "headRefName": "certify/uk/nat-b1/loc-b1/policyengine-uk-2.200.0",
            }
        ],
    )
    branch = "certify/uk/nat-b1/loc-b2/policyengine-uk-2.200.0"

    try:
        found = certify_build.writer_check(
            tmp_path, branch, "nat-b1", "policyengine-uk 2.200.0", "loc-b2"
        )
    except TypeError:
        found = None
    same = certify_build.writer_check(
        tmp_path,
        "certify/uk/nat-b1/loc-b1/policyengine-uk-2.200.0",
        "nat-b1",
        "policyengine-uk 2.200.0",
        *(["loc-b1"] if found is not None else []),
    )

    assert found == []
    assert len(same) == 1 and same[0].startswith("#1 ")


UK_BASIS_TESTS = """class TestBundle:
    def test__given_uk_manifest__then_has_pinned_model_and_data_packages(self):
        assert manifest.certification.compatibility_basis == "built_with_model_package"

    def test__given_fixture__then_keeps_its_basis(self):
        fixture = {"built_with_model_package": {"version": "2.179.2"}}
        assert basis == "built_with_model_package"

    def test__given_manifest_certification__then_release_bundle_exposes_it(self):
        manifest = get_release_manifest("uk")
        assert bundle["compatibility_basis"] == "built_with_model_package"
"""


def test_basis_moves_in_every_test_that_reads_the_countrys_bundle(
    certify_build, tmp_path
):
    (tmp_path / "tests").mkdir()
    tests = tmp_path / "tests/test_release_manifests.py"
    tests.write_text(UK_BASIS_TESTS)

    moved = certify_build.rewrite_basis_constant(
        tmp_path, "uk", "built_with_model_package", "compatibility_checked_exact_pair"
    )

    assert moved is True
    lines = tests.read_text().splitlines()
    assert lines[2].endswith('== "compatibility_checked_exact_pair"')
    # The fixture's key and its own basis stay as they are.
    assert lines[3:8] == UK_BASIS_TESTS.splitlines()[3:8]
    assert lines[-1].endswith('== "compatibility_checked_exact_pair"')


def test_finished_run_without_push_says_how_to_push_it(
    certify_build, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(certify_build, "DISK_MARGIN_BYTES", 0)
    checkout = bundle_checkout(tmp_path)
    hub, _ = hub_for(certify_build, "uk")
    worktree = tmp_path / "certify-worktree"
    args = certify_build.parse(
        ["--country", "uk", "--national-build", "nat-b1", "--drop-regional-release",
         "--base-ref", "HEAD", "--worktree", str(worktree), "--skip-writer-check",
         "testing"]
    )  # fmt: skip

    assert certify_outcome(certify_build, args, hub, checkout) == 0

    printed = capsys.readouterr().out
    branch = "certify/uk/nat-b1/policyengine-uk-2.200.0"
    assert f"git -C {worktree} push -u origin {branch}" in printed
    assert "gh pr create --draft" in printed
