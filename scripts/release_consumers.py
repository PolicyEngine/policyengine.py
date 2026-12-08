"""Build the post-release dispatches for policyengine.py consumers.

Run by the NotifyConsumers job in ``.github/workflows/push.yaml`` after a
release is visible on PyPI::

    python scripts/release_consumers.py payload --version 6.2.7 > payload.json
    python scripts/release_consumers.py scorecard-request --version 6.2.7 > request.json

``payload`` is the ``policyengine-release`` repository dispatch: the
version and the certified UK bundle identity, which API v1, API v2's
simulation service and the UK Budget dashboard read. ``scorecard-request`` is
policyengine-scorecard's ``released_bundle`` replay request, checked against
the vendored ``qualification_request.v1.json``; it needs the release
installed (``pip install "policyengine[uk]==<version>"``) and
``HUGGING_FACE_TOKEN``.

Each command prints one line of JSON with sorted keys.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Optional

REPO_ROOT = Path(__file__).resolve().parents[1]
if __name__ == "__main__":
    sys.path.insert(0, str(REPO_ROOT / "src"))
    os.environ.setdefault("POLICYENGINE_SKIP_COUNTRY_IMPORTS", "1")

import jsonschema  # noqa: E402
import requests  # noqa: E402

from policyengine.provenance.manifest import (  # noqa: E402
    DataReleaseManifest,
    https_dataset_uri,
    hugging_face_auth_headers,
)
from policyengine.provenance.receipt import certificate_sha256  # noqa: E402

BUNDLE_PATH = REPO_ROOT / "src" / "policyengine" / "data" / "bundle" / "manifest.json"
#: policyengine-scorecard's schema of the replay request, vendored unchanged.
REQUEST_SCHEMA_PATH = (
    REPO_ROOT
    / "src"
    / "policyengine"
    / "data"
    / "schemas"
    / "vendor"
    / "policyengine-scorecard"
    / "qualification_request.v1.json"
)
CORE_PACKAGE = "policyengine-core"
TIMEOUT = 60
TOKEN_VARIABLES = ("HF_TOKEN", "HUGGING_FACE_TOKEN", "HUGGINGFACE_HUB_TOKEN")


def _bundle() -> dict:
    return json.loads(BUNDLE_PATH.read_text())


def _pypi(path: str) -> dict:
    response = requests.get(f"https://pypi.org/pypi/{path}/json", timeout=TIMEOUT)
    response.raise_for_status()
    return response.json()


def _hf_file(repo_id: str, revision: str, path: str, repo_type: str = "model") -> bytes:
    response = requests.get(
        https_dataset_uri(repo_id, path, revision, repo_type=repo_type),
        headers=hugging_face_auth_headers(),
        timeout=TIMEOUT,
    )
    response.raise_for_status()
    return response.content


def _hf_size(repo_id: str, revision: str, path: str, repo_type: str = "model") -> int:
    """A file's size from Hugging Face's response headers, without downloading it.

    A large-file pointer answers HEAD with a redirect that carries
    ``X-Linked-Size``. A small file answers with its own ``Content-Length``,
    or with a redirect that leads to it, which is then followed.
    """

    url = https_dataset_uri(repo_id, path, revision, repo_type=repo_type)
    # A compressed answer has no Content-Length, so ask for the bytes as they
    # are, as huggingface_hub does.
    headers = {**hugging_face_auth_headers(), "Accept-Encoding": "identity"}
    response = requests.head(
        url, headers=headers, timeout=TIMEOUT, allow_redirects=False
    )
    response.raise_for_status()
    size = response.headers.get("X-Linked-Size")
    if size is None and response.status_code == 200:
        size = response.headers.get("Content-Length")
    elif size is None:
        followed = requests.head(
            url, headers=headers, timeout=TIMEOUT, allow_redirects=True
        )
        followed.raise_for_status()
        size = followed.headers.get("Content-Length")
    if not size:
        raise SystemExit(
            f"Hugging Face reports no size for {repo_id}/{path}@{revision}."
        )
    return int(size)


def release_bundle_identity(
    bundle: Mapping[str, Any], country_id: str = "uk"
) -> dict[str, Any]:
    """The certified pair a release carries, as consumers verify it."""

    record = bundle["data_releases"][country_id]
    certification = record.get("certification") or {}
    model_package = bundle["countries"][country_id]["model_package"]
    return {
        "model_version": record["model_package"]["version"],
        "model_wheel_sha256": record["model_package"].get("sha256"),
        "core_version": bundle["packages"][CORE_PACKAGE]["version"],
        "data_release_version": record["data_package"]["version"],
        "dataset": record["default_dataset"],
        "dataset_sha256": record["certified_data_artifact"].get("sha256"),
        "certificate_sha256": certificate_sha256(record),
        "compatibility_basis": certification.get("compatibility_basis"),
        "model_package": model_package,
    }


def release_dispatch_payload(
    bundle: Mapping[str, Any],
    *,
    version: str,
    repository: str = "PolicyEngine/policyengine.py",
) -> dict[str, Any]:
    """The ``policyengine-release`` repository dispatch for consumers."""

    if bundle.get("policyengine_version") != version:
        raise ValueError(
            f"The bundle manifest is for {bundle.get('policyengine_version')}, not {version}."
        )
    return {
        "event_type": "policyengine-release",
        "client_payload": {
            "version": version,
            "bundle": {"uk": release_bundle_identity(bundle)},
            # Always null: it carried the receipt of the retired UK
            # qualification pipeline. It is kept purely to avoid the
            # challenges of changing other apps: API v2's simulation service
            # and the UK Budget dashboard read it.
            "qualification": None,
            "release_url": f"https://github.com/{repository}/releases/tag/{version}",
        },
    }


def _wheel_sha256(files: Sequence[Mapping[str, Any]], name: str, version: str) -> str:
    wheels = [
        item
        for item in files
        if item.get("packagetype") == "bdist_wheel" and not item.get("yanked")
    ]
    if len(wheels) != 1:
        raise ValueError(
            f"{name} {version} must publish exactly one wheel; found {len(wheels)}."
        )
    return wheels[0]["digests"]["sha256"]


def released_bundle_request(
    bundle: Mapping[str, Any],
    *,
    version: str,
    wheel_sha256: str,
    packaged_manifest_sha256: str,
    release_bundle: Mapping[str, Optional[str]],
    hf_file: Callable[[str, str, str, str], bytes],
    pypi_project: Callable[[str], Mapping[str, Any]],
    requested_by: Mapping[str, Any],
    hf_size: Optional[Callable[[str, str, str, str], int]] = None,
) -> dict[str, Any]:
    """The ``released_bundle`` replay request for a published release.

    ``hf_file`` and ``hf_size`` take a repository id, revision, path and
    repository type. The dataset's size comes from the release manifest, or
    from ``hf_size`` when the manifest records none, as Microcosm's do not.
    The request is checked against the scorecard's schema before it is
    returned.
    """

    record = bundle["data_releases"]["uk"]
    data_package = record["data_package"]
    repo_type = data_package.get("repo_type", "model")
    manifest_bytes = hf_file(
        data_package["repo_id"],
        data_package["release_manifest_revision"],
        data_package["release_manifest_path"],
        repo_type,
    )
    manifest = DataReleaseManifest.model_validate_json(manifest_bytes)
    dataset = record["default_dataset"]
    artifact = manifest.artifacts[dataset]
    reference = record["datasets"][dataset]
    if reference.get("sha256") != artifact.sha256:
        raise ValueError(
            "The release manifest's dataset hash differs from the bundle's."
        )
    data_repo_id = reference.get("repo_id") or data_package["repo_id"]
    data_repo_type = reference.get("repo_type") or repo_type
    size_bytes = artifact.size_bytes
    if size_bytes is None:
        if hf_size is None:
            raise ValueError(
                f"The release manifest records no size for {dataset!r}; pass "
                "hf_size to read it from Hugging Face."
            )
        size_bytes = hf_size(
            data_repo_id, reference["revision"], reference["path"], data_repo_type
        )
    core_version = bundle["packages"][CORE_PACKAGE]["version"]
    core_wheel_sha256 = _wheel_sha256(
        pypi_project(CORE_PACKAGE)["releases"][core_version], CORE_PACKAGE, core_version
    )
    request = {
        "schema": "policyengine.uk-replay-qualification-request/v1",
        "kind": "released_bundle",
        "attempt": 1,
        "candidate": {
            "policyengine": {
                "version": version,
                "source": {"pypi": {"wheel_sha256": wheel_sha256}},
                "packaged_bundle_manifest_sha256": packaged_manifest_sha256,
            },
            "policyengine_uk": {
                "version": record["model_package"]["version"],
                "wheel_sha256": record["model_package"]["sha256"],
            },
            "policyengine_core": {
                "version": core_version,
                "wheel_sha256": core_wheel_sha256,
            },
            "data": {
                "build_id": record["certified_data_artifact"].get("build_id")
                or record["build_id"],
                "dataset": dataset,
                "repo_id": data_repo_id,
                "repo_type": data_repo_type,
                "revision": reference["revision"],
                "path": reference["path"],
                "sha256": reference["sha256"],
                "size_bytes": size_bytes,
                "release_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            },
            "expected_release_bundle": dict(release_bundle),
        },
        "compare_to": "latest_certified",
        # As before the builder moved here, a null member is left out.
        "requested_by": {
            key: value for key, value in requested_by.items() if value is not None
        },
    }
    schema = json.loads(REQUEST_SCHEMA_PATH.read_text())
    try:
        jsonschema.Draft202012Validator(schema).validate(request)
    except jsonschema.ValidationError as error:
        raise ValueError(
            "The released-bundle request does not match the scorecard's "
            f"{REQUEST_SCHEMA_PATH.name}: {error.message}"
        ) from error
    return request


def cmd_payload(args: argparse.Namespace) -> int:
    payload = release_dispatch_payload(_bundle(), version=args.version)
    print(json.dumps(payload, sort_keys=True))
    return 0


def _installed(code: str, *, strip_tokens: bool) -> str:
    """Run ``code`` against the installed release, outside the checkout."""

    env = dict(os.environ)
    env.pop("POLICYENGINE_SKIP_COUNTRY_IMPORTS", None)
    if strip_tokens:
        for key in TOKEN_VARIABLES:
            env.pop(key, None)
    return subprocess.run(
        [sys.executable, "-c", code],
        env=env,
        cwd="/",
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def cmd_scorecard_request(args: argparse.Namespace) -> int:
    release = _pypi(f"policyengine/{args.version}")
    wheels = [item for item in release["urls"] if item["packagetype"] == "bdist_wheel"]
    if len(wheels) != 1:
        raise SystemExit(f"policyengine {args.version} must publish exactly one wheel.")
    installed_version = _installed(
        "from importlib.metadata import version; print(version('policyengine'))",
        strip_tokens=False,
    )
    if installed_version != args.version:
        raise SystemExit(
            f"policyengine {installed_version} is installed, not {args.version}."
        )
    manifest_path = _installed(
        "from importlib.resources import files; "
        "print(files('policyengine').joinpath('data', 'bundle', 'manifest.json'))",
        strip_tokens=False,
    )
    release_bundle = json.loads(
        _installed(
            "import json, policyengine as pe; "
            "print(json.dumps(dict(pe.uk.uk_latest.release_bundle), sort_keys=True))",
            strip_tokens=True,
        ).splitlines()[-1]
    )
    server = os.environ.get("GITHUB_SERVER_URL", "https://github.com")
    repository = os.environ.get("GITHUB_REPOSITORY", "PolicyEngine/policyengine.py")
    run_id = os.environ.get("GITHUB_RUN_ID", "1")
    request = released_bundle_request(
        json.loads(Path(manifest_path).read_text()),
        version=args.version,
        wheel_sha256=wheels[0]["digests"]["sha256"],
        packaged_manifest_sha256=hashlib.sha256(
            Path(manifest_path).read_bytes()
        ).hexdigest(),
        release_bundle=release_bundle,
        hf_file=_hf_file,
        hf_size=_hf_size,
        pypi_project=_pypi,
        requested_by={
            "repository": repository,
            "workflow_run_id": int(run_id),
            "run_attempt": int(os.environ.get("GITHUB_RUN_ATTEMPT", "1")),
            "commit": os.environ.get("GITHUB_SHA", "0" * 40),
            "run_url": f"{server}/{repository}/actions/runs/{run_id}",
        },
    )
    print(
        json.dumps(
            {
                "event_type": "uk-replay-qualification-request",
                "client_payload": {"request": request},
            },
            sort_keys=True,
        )
    )
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    payload = commands.add_parser("payload")
    payload.add_argument("--version", required=True)
    payload.set_defaults(func=cmd_payload)
    scorecard = commands.add_parser("scorecard-request")
    scorecard.add_argument("--version", required=True)
    scorecard.set_defaults(func=cmd_scorecard_request)
    args = parser.parse_args(argv)
    return int(args.func(args) or 0)


if __name__ == "__main__":
    raise SystemExit(main())
