"""What ``scripts/release_consumers.py`` sends after each release.

``push.yaml``'s consumer-notification job runs it twice:

- ``payload``: the ``policyengine-release`` repository dispatch to API v1,
  API v2's simulation service and the UK Budget dashboard;
- ``scorecard-request``: the released-bundle replay request to
  policyengine-scorecard.

The expected documents in ``tests/fixtures/release_consumers/`` were written
by the builders the retired UK qualification pipeline held
(``uk_qualification.release_dispatch_payload`` and
``released_bundle_request``). Each command must still print exactly that
document, as one line of JSON with sorted keys, so moving the builders into
the script does not change a byte of what any consumer receives.
"""

from __future__ import annotations

import ast
import hashlib
import importlib.util
import json
import shutil
from pathlib import Path
from unittest.mock import MagicMock

import jsonschema
import pytest

from policyengine.provenance.receipt import certificate_sha256

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "release_consumers.py"
FIXTURES = Path(__file__).parent / "fixtures" / "release_consumers"
GOLDEN_REQUEST = (
    Path(__file__).parent
    / "fixtures"
    / "uk_replay"
    / "qualification_request_golden.json"
)
REQUEST_SCHEMA = (
    REPO_ROOT
    / "src"
    / "policyengine"
    / "data"
    / "schemas"
    / "vendor"
    / "policyengine-scorecard"
    / "qualification_request.v1.json"
)
#: Built with the policyengine-uk-data releases, its data in a model repository.
UK_DATA_BUNDLE = json.loads((FIXTURES / "uk_data_line_bundle.json").read_text())
#: Built with a Microcosm national build in a dataset repository whose release
#: manifest records no sizes, its regions routed to a local-area build.
MICROCOSM_BUNDLE_PATH = FIXTURES / "microcosm_routed_bundle.json"
MICROCOSM_BUNDLE = json.loads(MICROCOSM_BUNDLE_PATH.read_text())
RETIRED_MODULES = (
    "policyengine.provenance.qualification",
    "policyengine.provenance.qualification_ledger",
    "policyengine.provenance.replay_probe",
    "policyengine.provenance.uk_candidate",
    "policyengine.provenance.uk_qualification",
)
#: ``bundle.uk`` fields the UK Budget dashboard requires
#: (``uk_budget_data.bundle_adoption.REQUIRED_FIELDS``); it refuses a release
#: whose dispatch omits one.
DASHBOARD_FIELDS = (
    "model_version",
    "core_version",
    "data_release_version",
    "dataset",
    "dataset_sha256",
    "certificate_sha256",
    "compatibility_basis",
)
#: ``bundle.uk`` fields API v2's simulation service compares with the
#: installed bundle (``update_policyengine_package.DISPATCH_CHECKS``).
SIMULATION_SERVICE_FIELDS = (
    "model_version",
    "core_version",
    "data_release_version",
    "dataset_sha256",
    "certificate_sha256",
)


def sha(character: str) -> str:
    return character * 64


def _wheel(name, version, digest):
    return {
        "packagetype": "bdist_wheel",
        "filename": f"{name.replace('-', '_')}-{version}-py3-none-any.whl",
        "url": f"https://files.pythonhosted.org/packages/{name}-{version}.whl",
        "digests": {"sha256": digest},
    }


def _golden_release_bundle() -> dict:
    golden = json.loads(GOLDEN_REQUEST.read_text(encoding="utf-8"))
    return golden["candidate"]["expected_release_bundle"]


@pytest.fixture
def consumers(monkeypatch):
    monkeypatch.setenv("POLICYENGINE_SKIP_COUNTRY_IMPORTS", "1")
    spec = importlib.util.spec_from_file_location(
        "release_consumers_under_test", SCRIPT
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _builder(module, name: str):
    builder = getattr(module, name, None)
    assert callable(builder), f"scripts/release_consumers.py defines no {name}"
    return builder


def test_the_script_imports_none_of_the_retired_modules():
    tree = ast.parse(SCRIPT.read_text())
    imported = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            imported.add(node.module)
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)

    assert not imported & set(RETIRED_MODULES)


def _expected_output(name: str) -> str:
    """The line a command printed before the builders moved."""
    expected = json.loads((FIXTURES / name).read_text())
    return json.dumps(expected, sort_keys=True) + "\n"


def _payload_output(consumers, monkeypatch, tmp_path, capsys, version) -> str:
    bundle_path = tmp_path / "manifest.json"
    shutil.copy(MICROCOSM_BUNDLE_PATH, bundle_path)
    monkeypatch.setattr(consumers, "BUNDLE_PATH", bundle_path)
    assert consumers.main(["payload", "--version", version]) == 0
    return capsys.readouterr().out


def _payload(consumers, monkeypatch, tmp_path, capsys, version):
    return json.loads(
        _payload_output(consumers, monkeypatch, tmp_path, capsys, version)
    )


def test_the_payload_is_the_document_consumers_receive(
    consumers, monkeypatch, tmp_path, capsys
):
    printed = _payload_output(
        consumers,
        monkeypatch,
        tmp_path,
        capsys,
        MICROCOSM_BUNDLE["policyengine_version"],
    )

    assert printed == _expected_output("expected_payload.json")
    body = json.loads(printed)["client_payload"]
    # A repository dispatch allows at most 10 top-level keys.
    assert len(body) <= 10


def test_the_payload_carries_what_the_consumers_compare(
    consumers, monkeypatch, tmp_path, capsys
):
    payload = _payload(
        consumers,
        monkeypatch,
        tmp_path,
        capsys,
        MICROCOSM_BUNDLE["policyengine_version"],
    )

    body = payload["client_payload"]
    uk = body["bundle"]["uk"]
    record = MICROCOSM_BUNDLE["data_releases"]["uk"]
    for field in (*DASHBOARD_FIELDS, *SIMULATION_SERVICE_FIELDS):
        assert uk.get(field), field
    assert (
        uk["model_version"]
        == MICROCOSM_BUNDLE["packages"]["policyengine-uk"]["version"]
    )
    assert (
        uk["core_version"]
        == MICROCOSM_BUNDLE["packages"]["policyengine-core"]["version"]
    )
    assert uk["dataset_sha256"] == record["certified_data_artifact"]["sha256"]
    assert uk["certificate_sha256"] == certificate_sha256(record)
    # Kept, always null, only so that API v2's simulation service and the UK
    # Budget dashboard, which read the field, need no change.
    assert "qualification" in body and body["qualification"] is None


def test_the_payload_refuses_another_version(consumers, monkeypatch, tmp_path):
    bundle_path = tmp_path / "manifest.json"
    shutil.copy(MICROCOSM_BUNDLE_PATH, bundle_path)
    monkeypatch.setattr(consumers, "BUNDLE_PATH", bundle_path)

    with pytest.raises(ValueError, match="0.0.0"):
        consumers.main(["payload", "--version", "0.0.0"])


def test_the_scorecard_request_is_the_document_the_scorecard_receives(
    consumers, monkeypatch, tmp_path, capsys
):
    bundle_path = tmp_path / "manifest.json"
    shutil.copy(MICROCOSM_BUNDLE_PATH, bundle_path)
    version = MICROCOSM_BUNDLE["policyengine_version"]
    core = MICROCOSM_BUNDLE["packages"]["policyengine-core"]["version"]
    record = MICROCOSM_BUNDLE["data_releases"]["uk"]
    dataset = record["default_dataset"]
    reference = record["datasets"][dataset]
    release_manifest = json.dumps(
        {
            "schema_version": 1,
            "data_package": {"name": "microcosm-data", "version": "0.1.0"},
            "default_datasets": {"national": dataset},
            "artifacts": {
                dataset: {
                    "kind": "microdata",
                    "path": reference["path"],
                    "repo_id": reference["repo_id"],
                    "revision": reference["revision"],
                    "sha256": reference["sha256"],
                }
            },
        }
    ).encode()

    def installed(code, *, strip_tokens):
        if "version('policyengine')" in code:
            return version
        if "files('policyengine')" in code:
            return str(bundle_path)
        assert "release_bundle" in code and strip_tokens
        return json.dumps(_golden_release_bundle())

    def pypi(path):
        if path == f"policyengine/{version}":
            return {"urls": [_wheel("policyengine", version, sha("7"))]}
        assert path == "policyengine-core"
        return {"releases": {core: [_wheel("policyengine-core", core, sha("6"))]}}

    monkeypatch.setattr(consumers, "_installed", installed)
    monkeypatch.setattr(consumers, "_pypi", pypi)
    monkeypatch.setattr(consumers, "_hf_file", lambda *request: release_manifest)
    monkeypatch.setattr(consumers, "_hf_size", lambda *request: 321798995)
    for name, value in {
        "GITHUB_SERVER_URL": "https://github.com",
        "GITHUB_REPOSITORY": "PolicyEngine/policyengine.py",
        "GITHUB_RUN_ID": "5",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_SHA": "e" * 40,
    }.items():
        monkeypatch.setenv(name, value)

    assert consumers.main(["scorecard-request", "--version", version]) == 0

    printed = capsys.readouterr().out
    assert printed == _expected_output("expected_scorecard_request.json")
    dispatch = json.loads(printed)
    assert dispatch["event_type"] == "uk-replay-qualification-request"
    jsonschema.Draft202012Validator(json.loads(REQUEST_SCHEMA.read_text())).validate(
        dispatch["client_payload"]["request"]
    )


def _released_bundle_request(consumers, bundle, *, hf_file, hf_size=None, **overrides):
    core = bundle["packages"]["policyengine-core"]["version"]
    arguments = {
        "version": bundle["policyengine_version"],
        "wheel_sha256": sha("7"),
        "packaged_manifest_sha256": sha("8"),
        "release_bundle": _golden_release_bundle(),
        "hf_file": hf_file,
        "hf_size": hf_size,
        "pypi_project": lambda name: {
            "releases": {core: [_wheel("policyengine-core", core, sha("6"))]}
        },
        "requested_by": {
            "repository": "PolicyEngine/policyengine.py",
            "workflow_run_id": 5,
            "commit": "e" * 40,
        },
        **overrides,
    }
    request = _builder(consumers, "released_bundle_request")(bundle, **arguments)
    assert isinstance(request, dict), "the builder returns the request document"
    return request


@pytest.mark.parametrize(
    ("bundle", "manifest_size"),
    [(UK_DATA_BUNDLE, 128369110), (MICROCOSM_BUNDLE, None)],
    ids=["uk-data model repo", "Microcosm dataset repo without sizes"],
)
def test_the_released_bundle_request_reads_the_size_from_the_manifest_or_the_file(
    consumers, bundle, manifest_size
):
    record = bundle["data_releases"]["uk"]
    dataset = record["default_dataset"]
    reference = record["datasets"][dataset]
    artifact = {
        "kind": "microdata",
        "path": reference["path"],
        "repo_id": reference.get("repo_id") or record["data_package"]["repo_id"],
        "revision": reference["revision"],
        "sha256": reference["sha256"],
    }
    if manifest_size is not None:
        artifact["size_bytes"] = manifest_size
    manifest = {
        "schema_version": 1,
        "data_package": {
            "name": record["data_package"]["name"],
            "version": record["data_package"]["version"],
        },
        "default_datasets": {"national": dataset},
        "artifacts": {dataset: artifact},
    }
    data_package = record["data_package"]
    repo_type = data_package["repo_type"]
    fetched = []

    def hf_file(*request):
        fetched.append(("file", *request))
        return json.dumps(manifest).encode()

    def hf_size(*request):
        fetched.append(("size", *request))
        return 321798995

    request = _released_bundle_request(
        consumers, bundle, hf_file=hf_file, hf_size=hf_size
    )

    jsonschema.Draft202012Validator(json.loads(REQUEST_SCHEMA.read_text())).validate(
        request
    )
    assert request["kind"] == "released_bundle"
    assert request["candidate"]["policyengine"]["source"] == {
        "pypi": {"wheel_sha256": sha("7")}
    }
    data = request["candidate"]["data"]
    assert data["repo_type"] == repo_type
    # The manifest's size when it records one, else the file's own size.
    assert data["size_bytes"] == (manifest_size or 321798995)
    manifest_request = (
        "file",
        data_package["repo_id"],
        data_package["release_manifest_revision"],
        data_package["release_manifest_path"],
        repo_type,
    )
    size_request = (
        "size",
        reference.get("repo_id") or data_package["repo_id"],
        reference["revision"],
        reference["path"],
        reference.get("repo_type") or repo_type,
    )
    assert fetched == (
        [manifest_request]
        if manifest_size is not None
        else [manifest_request, size_request]
    )


def test_the_released_bundle_request_uses_the_datasets_own_location(consumers):
    bundle = json.loads(json.dumps(MICROCOSM_BUNDLE))
    record = bundle["data_releases"]["uk"]
    reference = record["datasets"]["microcosm_uk_2024_25"]
    reference.update(
        repo_id="policyengine/other-repo", revision="other-revision", repo_type="model"
    )
    manifest = {
        "schema_version": 1,
        "data_package": {"name": "microcosm-data", "version": "0.1.0"},
        "default_datasets": {"national": "microcosm_uk_2024_25"},
        "artifacts": {
            "microcosm_uk_2024_25": {
                "kind": "microdata",
                "path": "microcosm_uk_2024_25.h5",
                "repo_id": "policyengine/other-repo",
                "revision": "other-revision",
                "sha256": reference["sha256"],
            }
        },
    }
    manifest_bytes = json.dumps(manifest).encode()
    fetched = []

    def hf_file(*request):
        fetched.append(("file", *request))
        return manifest_bytes

    def hf_size(*request):
        fetched.append(("size", *request))
        return 1234

    request = _released_bundle_request(
        consumers, bundle, hf_file=hf_file, hf_size=hf_size
    )

    build = "microcosm-uk-2024-25-national-20261019T083323Z-6cba5d71"
    assert fetched == [
        (
            "file",
            "policyengine/populace-uk-private",
            build,
            "releases/microcosm-uk-2024-25-national/release_manifest.json",
            "dataset",
        ),
        (
            "size",
            "policyengine/other-repo",
            "other-revision",
            "microcosm_uk_2024_25.h5",
            "model",
        ),
    ]
    assert request["candidate"]["data"] == {
        "build_id": build,
        "dataset": "microcosm_uk_2024_25",
        "repo_id": "policyengine/other-repo",
        "repo_type": "model",
        "revision": "other-revision",
        "path": "microcosm_uk_2024_25.h5",
        "sha256": reference["sha256"],
        "size_bytes": 1234,
        "release_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }


def _microcosm_manifest_without_sizes() -> bytes:
    record = MICROCOSM_BUNDLE["data_releases"]["uk"]
    dataset = record["default_dataset"]
    reference = record["datasets"][dataset]
    return json.dumps(
        {
            "schema_version": 1,
            "data_package": {"name": "microcosm-data", "version": "0.1.0"},
            "default_datasets": {"national": dataset},
            "artifacts": {
                dataset: {
                    "kind": "microdata",
                    "path": reference["path"],
                    "repo_id": reference["repo_id"],
                    "revision": reference["revision"],
                    "sha256": reference["sha256"],
                }
            },
        }
    ).encode()


def test_the_released_bundle_request_needs_a_size_source(consumers):
    with pytest.raises(ValueError, match="records no size"):
        _released_bundle_request(
            consumers,
            MICROCOSM_BUNDLE,
            hf_file=lambda *request: _microcosm_manifest_without_sizes(),
            hf_size=None,
        )


def test_the_released_bundle_request_keeps_the_null_rules_of_the_removed_model(
    consumers,
):
    """As the removed request model did, a null member of ``requested_by`` is
    left out and a null in ``expected_release_bundle`` is kept."""
    release_bundle = {**_golden_release_bundle(), "data_build_fingerprint": None}

    request = _released_bundle_request(
        consumers,
        MICROCOSM_BUNDLE,
        hf_file=lambda *request: _microcosm_manifest_without_sizes(),
        hf_size=lambda *request: 5,
        release_bundle=release_bundle,
        requested_by={
            "repository": "PolicyEngine/policyengine.py",
            "workflow_run_id": None,
            "run_attempt": None,
            "commit": "e" * 40,
            "run_url": None,
        },
    )

    assert request["requested_by"] == {
        "repository": "PolicyEngine/policyengine.py",
        "commit": "e" * 40,
    }
    expected = request["candidate"]["expected_release_bundle"]
    assert "data_build_fingerprint" in expected
    assert expected["data_build_fingerprint"] is None


def test_the_released_bundle_request_is_checked_against_the_scorecard_schema(
    consumers,
):
    with pytest.raises(ValueError, match="qualification_request.v1.json"):
        _released_bundle_request(
            consumers,
            MICROCOSM_BUNDLE,
            hf_file=lambda *request: _microcosm_manifest_without_sizes(),
            hf_size=lambda *request: 0,
        )


def test_release_consumers_address_dataset_repositories(consumers, monkeypatch):
    for name in ("HUGGING_FACE_TOKEN", "HF_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    # The shared helper reads every token variable the script lists.
    monkeypatch.setenv("HUGGINGFACE_HUB_TOKEN", "hub-token")
    url = "https://huggingface.co/datasets/org/data/resolve/v1/releases/a%20b.h5"
    authorized = {"Authorization": "Bearer hub-token"}
    # A compressed answer carries no Content-Length.
    sized = {**authorized, "Accept-Encoding": "identity"}
    calls = []

    def response(status, headers, content=b""):
        answer = MagicMock(status_code=status, headers=headers, content=content)
        answer.raise_for_status = lambda: None
        return answer

    def get(target, **kwargs):
        calls.append(("get", target, kwargs["headers"]))
        return response(200, {}, b"manifest")

    answers = []

    def head(target, **kwargs):
        calls.append(("head", target, kwargs["headers"], kwargs["allow_redirects"]))
        return answers.pop(0)

    monkeypatch.setattr(consumers.requests, "get", get)
    monkeypatch.setattr(consumers.requests, "head", head)

    assert consumers._hf_file("org/data", "v1", "releases/a b.h5", "dataset") == (
        b"manifest"
    )
    assert calls.pop() == ("get", url, authorized)

    # A large file's redirect carries its size.
    answers.append(response(302, {"X-Linked-Size": "321", "Content-Length": "1152"}))
    assert consumers._hf_size("org/data", "v1", "releases/a b.h5", "dataset") == 321
    assert calls == [("head", url, sized, False)]
    calls.clear()

    # A small file answers with its own length, or with a redirect to it.
    answers.append(response(200, {"Content-Length": "4288"}))
    assert consumers._hf_size("org/data", "v1", "releases/a b.h5", "dataset") == 4288
    answers.extend(
        [
            response(307, {"Content-Length": "0"}),
            response(200, {"Content-Length": "77"}),
        ]
    )
    assert consumers._hf_size("org/data", "v1", "releases/a b.h5", "dataset") == 77
    assert calls[-2:] == [
        ("head", url, sized, False),
        ("head", url, sized, True),
    ]

    model_url = "https://huggingface.co/org/model/resolve/v1/a.h5"
    consumers._hf_file("org/model", "v1", "a.h5", "model")
    assert calls.pop() == ("get", model_url, authorized)
