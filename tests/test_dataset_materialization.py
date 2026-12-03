import hashlib
from unittest.mock import patch

import pytest

import policyengine.provenance.dataset_materialization as dataset_materialization
import policyengine.provenance.manifest as release_manifest
from policyengine.provenance.dataset_materialization import (
    DatasetMaterializationError,
    _resolve_bundle_dataset,
    _reuse_or_download_bundle_files,
    materialize_dataset,
)
from policyengine.provenance.manifest import (
    CountryReleaseManifest,
    https_dataset_uri,
    resolve_dataset_reference,
)


def _manifest() -> CountryReleaseManifest:
    return CountryReleaseManifest.model_validate(
        {
            "country_id": "uk",
            "policyengine_version": "5.0.4",
            "model_package": {"name": "policyengine-uk", "version": "2.90.2"},
            "data_package": {
                "name": "policyengine-uk-data",
                "version": "1.56.16",
                "repo_id": "policyengine/policyengine-uk-data-private",
                "repo_type": "model",
            },
            "default_dataset": "enhanced_frs_2024_25",
            "certified_data_artifact": {
                "dataset": "enhanced_frs_2024_25",
                "uri": "hf://policyengine/policyengine-uk-data-private/enhanced_frs_2024_25.h5@uk-release",
                "sha256": "a" * 64,
                "build_id": "policyengine-uk-data-test-build",
            },
            "datasets": {
                "enhanced_frs_2024_25": {
                    "path": "enhanced_frs_2024_25.h5",
                    "revision": "uk-release",
                    "sha256": "a" * 64,
                },
                "populace_uk_2023": {
                    "data_package_name": "populace-data",
                    "path": "populace_uk_2023.h5",
                    "repo_id": "policyengine/populace-uk-private",
                    "repo_type": "dataset",
                    "revision": "populace-release",
                    "sha256": "b" * 64,
                },
            },
        }
    )


def test_resolve_bundle_dataset_inherits_primary_package(tmp_path):
    dataset = _resolve_bundle_dataset("uk", data_dir=tmp_path, manifest=_manifest())

    assert dataset.data_package_name == "policyengine-uk-data"
    assert dataset.repo_id == "policyengine/policyengine-uk-data-private"
    assert dataset.repo_type == "model"
    assert dataset.revision == "uk-release"
    assert dataset.destination == tmp_path / "enhanced_frs_2024_25.h5"


def test_resolve_bundle_dataset_uses_cross_package_overlay(tmp_path):
    dataset = _resolve_bundle_dataset(
        "uk",
        "populace_uk_2023",
        data_dir=tmp_path,
        manifest=_manifest(),
    )

    assert dataset.data_package_name == "populace-data"
    assert dataset.repo_id == "policyengine/populace-uk-private"
    assert dataset.repo_type == "dataset"
    assert dataset.revision == "populace-release"


def test_bundled_uk_microcosm_dataset_uses_dataset_repository_url():
    dataset = _resolve_bundle_dataset("uk", "populace_uk_2023")

    url = https_dataset_uri(
        dataset.repo_id,
        dataset.path,
        dataset.revision,
        repo_type=dataset.repo_type,
    )

    assert dataset.data_package_name == "populace-data"
    assert dataset.repo_type == "dataset"
    assert url.startswith(
        "https://huggingface.co/datasets/policyengine/populace-uk-private/"
    )


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


class _Response:
    def __init__(self, payload: bytes = b"dataset", status_code: int = 200):
        self.payload = payload
        self.status_code = status_code

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        return False

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def iter_content(self, chunk_size):
        yield self.payload


class _Session:
    def __init__(self, *responses: _Response):
        self.responses = list(responses or [_Response()])
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def _manifest_with_hash(
    sha256: str,
    *,
    data_package_name: str = "policyengine-uk-data",
    repo_type: str = "model",
) -> CountryReleaseManifest:
    manifest = _manifest()
    manifest.data_package.name = data_package_name
    manifest.data_package.repo_type = repo_type
    manifest.datasets[manifest.default_dataset].sha256 = sha256
    return manifest


def _download(manifest, tmp_path, session):
    dataset = _resolve_bundle_dataset(
        "uk",
        data_dir=tmp_path,
        manifest=manifest,
    )
    with patch.object(dataset_materialization.requests, "get", side_effect=session.get):
        return _reuse_or_download_bundle_files(dataset)


def test_country_data_package_uses_model_repository_url(tmp_path):
    session = _Session(_Response(b"country-data"))
    manifest = _manifest_with_hash(_sha256(b"country-data"))

    result = _download(manifest, tmp_path, session)

    assert result.path.read_bytes() == b"country-data"
    assert result.sha256 == _sha256(b"country-data")
    assert session.calls[0][0].startswith(
        "https://huggingface.co/policyengine/policyengine-uk-data-private/resolve/"
    )


def test_microcosm_package_uses_dataset_repository_url(tmp_path):
    session = _Session(_Response(b"populace-data"))
    manifest = _manifest_with_hash(
        _sha256(b"populace-data"),
        data_package_name="populace-data",
        repo_type="dataset",
    )

    result = _download(manifest, tmp_path, session)

    assert result.path.read_bytes() == b"populace-data"
    assert session.calls[0][0].startswith(
        "https://huggingface.co/datasets/policyengine/"
    )


def test_downloads_and_verifies_metadata_sidecar(tmp_path):
    dataset_payload = b"long-term-data"
    metadata_payload = b'{"year": 2100}'
    manifest = _manifest_with_hash(_sha256(dataset_payload))
    manifest.datasets[manifest.default_dataset].metadata_sha256 = _sha256(
        metadata_payload
    )
    session = _Session(_Response(dataset_payload), _Response(metadata_payload))

    result = _download(manifest, tmp_path, session)

    assert result.metadata_path == (tmp_path / "enhanced_frs_2024_25.h5.metadata.json")
    assert result.metadata_path.read_bytes() == metadata_payload
    assert session.calls[1][0].endswith("/enhanced_frs_2024_25.h5.metadata.json")


def test_reuses_destination_when_hash_matches(tmp_path):
    payload = b"certified"
    manifest = _manifest_with_hash(_sha256(payload))
    destination = tmp_path / "enhanced_frs_2024_25.h5"
    destination.write_bytes(payload)
    session = _Session()

    result = _download(manifest, tmp_path, session)

    assert result.path == destination
    assert session.calls == []


def test_replaces_destination_when_hash_does_not_match(tmp_path):
    payload = b"certified"
    manifest = _manifest_with_hash(_sha256(payload))
    destination = tmp_path / "enhanced_frs_2024_25.h5"
    destination.write_bytes(b"old")

    _download(manifest, tmp_path, _Session(_Response(payload)))

    assert destination.read_bytes() == payload


def test_hash_failure_preserves_existing_destination(tmp_path):
    manifest = _manifest_with_hash(_sha256(b"expected"))
    destination = tmp_path / "enhanced_frs_2024_25.h5"
    destination.write_bytes(b"old")

    with pytest.raises(DatasetMaterializationError, match="sha256"):
        _download(manifest, tmp_path, _Session(_Response(b"wrong")))

    assert destination.read_bytes() == b"old"


@pytest.mark.parametrize("valid_download", [False, True], ids=["mismatch", "match"])
def test_explicit_bundle_uri_checks_pin_before_updating_raw_cache(
    monkeypatch, tmp_path, valid_download
):
    manifest = _manifest()
    key = "populace_uk_2023"
    reference = manifest.datasets[key]
    verified = b"certified"
    reference.sha256 = _sha256(verified)
    for module in (release_manifest, dataset_materialization):
        monkeypatch.setattr(module, "get_release_manifest", lambda country: manifest)
    uri = resolve_dataset_reference("uk", key)
    destination = tmp_path / reference.path
    original = b"old" if valid_download else verified
    destination.write_bytes(original)
    payload = verified if valid_download else b"wrong"
    session = _Session(_Response(payload))
    monkeypatch.setattr(dataset_materialization.requests, "get", session.get)

    if valid_download:
        source = materialize_dataset("uk", uri, allow_unmanaged=True, data_dir=tmp_path)
        assert source.path == str(destination)
        assert source.bundle_dataset is not None
        assert source.bundle_dataset.sha256 == reference.sha256
        assert source.bundle_dataset.path == destination
        assert source.bundle_dataset.source_uri == uri
    else:
        with pytest.raises(DatasetMaterializationError, match="bundle SHA-256"):
            materialize_dataset("uk", uri, allow_unmanaged=True, data_dir=tmp_path)

    assert destination.read_bytes() == verified
    assert len(session.calls) == 1
    assert session.calls[0][0].startswith("https://huggingface.co/datasets/")


@pytest.mark.parametrize("field", ["sha256", "repo_type", "metadata_sha256"])
def test_explicit_default_uri_refuses_conflicting_bundle_artifacts(
    monkeypatch, tmp_path, field
):
    manifest = _manifest()
    reference = manifest.datasets[manifest.default_dataset]
    manifest.datasets["duplicate"] = reference.model_copy(
        update={field: "dataset" if field == "repo_type" else "e" * 64}
    )
    monkeypatch.setattr(
        dataset_materialization, "get_release_manifest", lambda _: manifest
    )
    session = _Session()
    monkeypatch.setattr(dataset_materialization.requests, "get", session.get)

    with pytest.raises(ValueError, match="matches conflicting bundle artifacts"):
        materialize_dataset("uk", manifest.default_dataset_uri, data_dir=tmp_path)

    assert session.calls == []
    assert not list(tmp_path.iterdir())


def test_download_passes_hugging_face_token(monkeypatch, tmp_path):
    monkeypatch.setenv("HUGGING_FACE_TOKEN", "secret-token")
    payload = b"certified"
    session = _Session(_Response(payload))

    _download(_manifest_with_hash(_sha256(payload)), tmp_path, session)

    assert session.calls[0][1]["headers"] == {"Authorization": "Bearer secret-token"}


@pytest.mark.parametrize("status_code", [401, 403])
def test_authentication_failure_does_not_retry_repository_type(tmp_path, status_code):
    session = _Session(_Response(status_code=status_code))

    with pytest.raises(DatasetMaterializationError, match="credentials"):
        _download(
            _manifest_with_hash(_sha256(b"certified")),
            tmp_path,
            session,
        )

    assert len(session.calls) == 1


def test_same_named_artifacts_of_two_releases_never_share_a_cache_path(tmp_path):
    from policyengine.provenance.dataset_materialization import (
        DatasetMaterializationError,
        _bundle_destination,
        _resolve_bundle_dataset,
    )

    uk = _resolve_bundle_dataset("uk", "calibration_diagnostics", data_dir=tmp_path)
    us = _resolve_bundle_dataset("us", "calibration_diagnostics", data_dir=tmp_path)
    assert uk.destination.name == us.destination.name == "calibration_diagnostics.json"
    assert uk.destination != us.destination
    # A top-level file keeps its cache path.
    default = _resolve_bundle_dataset("uk", data_dir=tmp_path)
    assert default.destination == tmp_path / default.path
    for path in (
        "/etc/passwd",
        "../outside.h5",
        "releases/../../outside.h5",
        "..\\..\\outside.h5",
        "C:\\outside.h5",
        "C:outside.h5",
        "\\outside.h5",
        "\\\\server\\share\\outside.h5",
        "releases/D:outside.h5",
        "a/b/E:/outside.h5",
        "",
    ):
        with pytest.raises(DatasetMaterializationError, match="must be relative"):
            _bundle_destination(tmp_path, path)
