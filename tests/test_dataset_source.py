from pathlib import Path
from unittest.mock import patch

import pytest

import policyengine.provenance.dataset_materialization as dataset_source
from policyengine.provenance.dataset_materialization import (
    DatasetMaterializationError,
    DatasetSource,
    MaterializedDataset,
    materialize_dataset,
)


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
        self.responses = list(responses)
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def _download(uri, tmp_path, session):
    def get_after_certifying(*args, **kwargs):
        certify.assert_called_once_with()
        return session.get(*args, **kwargs)

    with (
        patch.object(
            dataset_source, "_require_us_data_certification", autospec=True
        ) as certify,
        patch.object(dataset_source.requests, "get", side_effect=get_after_certifying),
    ):
        return materialize_dataset(
            "us",
            uri,
            allow_unmanaged=True,
            data_dir=tmp_path,
        )


def test_explicit_hf_download_retries_dataset_repository_after_model_404(tmp_path):
    session = _Session(_Response(status_code=404), _Response(b"dataset"))

    result = _download(
        "hf://policyengine/example/data.h5@release",
        tmp_path,
        session,
    )

    assert Path(result.path).read_bytes() == b"dataset"
    assert result.source_uri == "hf://policyengine/example/data.h5@release"
    assert result.bundle_dataset is None
    assert "/policyengine/example/" in session.calls[0][0]
    assert "/datasets/policyengine/example/" in session.calls[1][0]
    assert DatasetSource.model_validate_json(result.model_dump_json()) == result


def test_explicit_hf_authentication_failure_does_not_retry(tmp_path):
    session = _Session(_Response(status_code=403))

    with pytest.raises(DatasetMaterializationError, match="credentials"):
        _download(
            "hf://policyengine/example/data.h5@release",
            tmp_path,
            session,
        )

    assert len(session.calls) == 1


def test_explicit_hf_download_rejects_non_hf_uri(tmp_path):
    with pytest.raises(DatasetMaterializationError, match="Unsupported explicit"):
        materialize_dataset(
            "us",
            "gs://bucket/data.h5@release",
            allow_unmanaged=True,
            data_dir=tmp_path,
        )


def test_bundle_dataset_uses_bundle_strategy(tmp_path):
    bundle_dataset = MaterializedDataset(
        data_package_name="populace-data",
        repo_type="dataset",
        revision="release",
        source_uri=("hf://policyengine/populace-us/populace_us_2024.h5@release"),
        sha256="a" * 64,
        path=tmp_path / "populace_us_2024.h5",
    )
    expected = DatasetSource(
        source_uri=bundle_dataset.source_uri,
        path=str(bundle_dataset.path),
        bundle_dataset=bundle_dataset,
    )

    with patch.object(
        dataset_source,
        "_use_bundle_dataset",
        return_value=expected,
    ) as use_bundle:
        result = materialize_dataset(
            "us",
            "populace_us_2024",
            data_dir=tmp_path,
        )

    assert result is expected
    use_bundle.assert_called_once()
    assert DatasetSource.model_validate_json(result.model_dump_json()) == result


def test_explicit_local_path_uses_local_strategy(tmp_path):
    local_path = tmp_path / "custom.h5"
    local_path.touch()

    result = materialize_dataset(
        "us",
        str(local_path),
        allow_unmanaged=True,
        data_dir=tmp_path,
    )

    assert result == DatasetSource(
        source_uri=str(local_path),
        path=str(local_path),
    )
    assert DatasetSource.model_validate_json(result.model_dump_json()) == result
