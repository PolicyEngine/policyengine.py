"""Make bundle-certified datasets available as verified local files."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Iterator, Literal, Optional

import requests
from pydantic import BaseModel, ConfigDict

from policyengine.utils.hashing import sha256_file

from .manifest import (
    CountryReleaseManifest,
    _artifact_revision,
    build_hf_uri,
    dataset_logical_name,
    get_release_manifest,
    https_dataset_uri,
    hugging_face_auth_headers,
    resolve_managed_dataset_reference,
)

DEFAULT_DATA_DIR = Path("./data")
DOWNLOAD_TIMEOUT_SECONDS = 60
_VERIFIED_CACHE_DIRECTORY = ".policyengine-bundle-files"


class DatasetMaterializationError(ValueError):
    """Raised when a requested dataset cannot be made available safely."""


class MaterializedDataset(BaseModel):
    """Local file and provenance values for a verified bundle dataset."""

    model_config = ConfigDict(frozen=True)

    data_package_name: str
    repo_type: Literal["model", "dataset"]
    revision: str
    source_uri: str
    sha256: str
    path: Path
    metadata_path: Optional[Path] = None


class DatasetSource(BaseModel):
    """Dataset source selected for a country-package calculation."""

    model_config = ConfigDict(frozen=True)

    source_uri: str
    path: str
    bundle_dataset: Optional[MaterializedDataset] = None

    @property
    def name(self) -> str:
        return dataset_logical_name(self.source_uri)


@dataclass(frozen=True)
class _BundleDatasetSpec:
    """Manifest values required to inspect or download one bundle dataset."""

    country_id: str
    dataset: str
    data_package_name: str
    repo_id: str
    repo_type: Literal["model", "dataset"]
    path: str
    revision: str
    sha256: str
    destination: Path
    metadata_sha256: Optional[str] = None
    cache_seed: Optional[Path] = None
    publish_raw_to: Optional[Path] = None
    publish_metadata_to: Optional[Path] = None

    @property
    def source_uri(self) -> str:
        return build_hf_uri(self.repo_id, self.path, self.revision)

    @property
    def metadata_destination(self) -> Path:
        return Path(f"{self.destination}.metadata.json")


def _bundle_destination(data_dir: Path, path: str) -> Path:
    """Where a bundle artifact is cached.

    A top-level file is cached by its name. A nested one keeps its release
    path, so two releases' files of one name (each country's
    ``calibration_diagnostics.json``) never share a cache entry.
    """

    relative = PurePosixPath(path)
    # Repository paths use forward slashes. A backslash, or a drive or root in
    # any segment, would make the platform path leave data_dir on Windows.
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or "\\" in path
        or any(
            PureWindowsPath(part).drive or PureWindowsPath(part).root
            for part in relative.parts
        )
    ):
        raise DatasetMaterializationError(
            f"Bundle artifact path {path!r} must be relative to its repository."
        )
    destination = data_dir.joinpath(*relative.parts)
    if destination == data_dir or not destination.is_relative_to(data_dir):
        raise DatasetMaterializationError(
            f"Bundle artifact path {path!r} must be relative to its repository."
        )
    verified_root = data_dir / _VERIFIED_CACHE_DIRECTORY
    if (
        relative.parts[0].casefold() == _VERIFIED_CACHE_DIRECTORY
        or destination.parent.resolve().is_relative_to(verified_root.resolve())
    ):
        raise DatasetMaterializationError(
            f"Bundle artifact path {path!r} uses a reserved cache directory."
        )
    return destination


def _resolve_bundle_dataset(
    country_id: str,
    dataset: Optional[str] = None,
    *,
    data_dir: Path = DEFAULT_DATA_DIR,
    manifest: Optional[CountryReleaseManifest] = None,
) -> _BundleDatasetSpec:
    country_manifest = manifest or get_release_manifest(country_id)
    dataset_name = country_manifest.bundled_dataset_key(
        dataset or country_manifest.default_dataset
    )
    reference = country_manifest.datasets.get(dataset_name)
    if reference is None:
        raise DatasetMaterializationError(
            f"Unknown managed dataset {dataset_name!r} for country "
            f"{country_id!r}. Known datasets: {sorted(country_manifest.datasets)}"
        )
    if not reference.sha256:
        raise DatasetMaterializationError(
            f"Managed dataset {dataset_name!r} is missing a certified sha256."
        )

    return _BundleDatasetSpec(
        country_id=country_id,
        dataset=dataset_name,
        data_package_name=(
            reference.data_package_name or country_manifest.data_package.name
        ),
        repo_id=reference.repo_id or country_manifest.data_package.repo_id,
        repo_type=reference.repo_type or country_manifest.data_package.repo_type,
        path=reference.path,
        revision=reference.revision
        or _artifact_revision(country_manifest.data_package),
        sha256=reference.sha256,
        destination=_bundle_destination(data_dir, reference.path),
        metadata_sha256=reference.metadata_sha256,
    )


def _explicit_bundle_raw_destination(
    data_dir: Path, manifest: CountryReleaseManifest, key: str
) -> Optional[Path]:
    """Return the old explicit URI destination if compatible with the bundle."""
    reference = manifest.datasets[key]
    destination = _bundle_destination(data_dir, reference.path)
    basename_path = data_dir / destination.name
    for other in manifest.datasets.values():
        other_path = PurePosixPath(other.path)
        if len(other_path.parts) != 1:
            continue
        if other_path.name == basename_path.name and other.sha256 != reference.sha256:
            return None
        if (
            other.metadata_sha256 is not None
            and f"{other_path.name}.metadata.json" == basename_path.name
            and other.metadata_sha256 != reference.sha256
        ):
            return None
    return basename_path


def materialize_dataset(
    country_id: str,
    dataset: Optional[str] = None,
    *,
    allow_unmanaged: bool = False,
    data_dir: Path = DEFAULT_DATA_DIR,
    publish_legacy_basename: bool = False,
) -> DatasetSource:
    """Select a local dataset, verifying the bytes of pinned bundle artifacts.

    Year-file batches can also publish an explicit URI's compatibility copy
    so later local inputs can read it in request order.
    """

    manifest = get_release_manifest(country_id)
    if dataset is None or dataset == manifest.default_dataset_uri:
        if dataset is not None:
            manifest.bundled_dataset_key_for_uri(dataset)
        return _use_bundle_dataset(
            country_id,
            manifest.default_dataset,
            data_dir=data_dir,
            manifest=manifest,
        )
    if manifest.bundled_dataset_key(dataset) in manifest.datasets:
        return _use_bundle_dataset(
            country_id,
            dataset,
            data_dir=data_dir,
            manifest=manifest,
        )

    source_uri = resolve_managed_dataset_reference(
        country_id,
        dataset,
        allow_unmanaged=allow_unmanaged,
    )
    if source_uri.startswith("hf://"):
        key = manifest.bundled_dataset_key_for_uri(source_uri)
        if key is not None:
            return _use_bundle_dataset(
                country_id,
                key,
                data_dir=data_dir,
                manifest=manifest,
                explicit_uri=True,
                publish_legacy_basename=publish_legacy_basename,
            )
        return _download_hugging_face_dataset(source_uri, data_dir=data_dir)
    if "://" in source_uri:
        raise DatasetMaterializationError(
            f"Unsupported explicit dataset URI: {source_uri!r}."
        )
    return _use_local_dataset(source_uri)


def _runtime_bundle_spec(
    country_id: str,
    dataset: str,
    *,
    data_dir: Path,
    manifest: CountryReleaseManifest,
    explicit_uri: bool = False,
    publish_legacy_basename: bool = False,
) -> _BundleDatasetSpec:
    spec = _resolve_bundle_dataset(
        country_id, dataset, data_dir=data_dir, manifest=manifest
    )
    # Distinct artifacts, including pins in different installed bundle versions,
    # must never write to a path another verified source handed to a model.
    pin = hashlib.sha256(
        json.dumps(
            (spec.source_uri, spec.repo_type, spec.sha256, spec.metadata_sha256)
        ).encode()
    ).hexdigest()
    legacy_raw_path: Optional[Path] = spec.destination
    if explicit_uri:
        legacy_raw_path = (
            _explicit_bundle_raw_destination(data_dir, manifest, spec.dataset)
            if publish_legacy_basename
            else None
        )
    return replace(
        spec,
        destination=data_dir / _VERIFIED_CACHE_DIRECTORY / pin / spec.destination.name,
        cache_seed=spec.destination,
        publish_raw_to=legacy_raw_path,
        publish_metadata_to=spec.metadata_destination if not explicit_uri else None,
    )


def _use_bundle_dataset(
    country_id: str,
    dataset: str,
    *,
    data_dir: Path,
    manifest: CountryReleaseManifest,
    explicit_uri: bool = False,
    publish_legacy_basename: bool = False,
) -> DatasetSource:
    bundle_dataset = _reuse_or_download_bundle_files(
        _runtime_bundle_spec(
            country_id,
            dataset,
            data_dir=data_dir,
            manifest=manifest,
            explicit_uri=explicit_uri,
            publish_legacy_basename=publish_legacy_basename,
        )
    )
    return DatasetSource(
        source_uri=bundle_dataset.source_uri,
        path=str(bundle_dataset.path),
        bundle_dataset=bundle_dataset,
    )


def _download_hugging_face_dataset(
    dataset_uri: str,
    *,
    data_dir: Path,
) -> DatasetSource:
    path_with_repo, revision = (
        dataset_uri[5:].rsplit("@", maxsplit=1)
        if "@" in dataset_uri[5:]
        else (dataset_uri[5:], "main")
    )
    parts = path_with_repo.split("/", maxsplit=2)
    if len(parts) != 3 or not all(parts):
        raise DatasetMaterializationError(
            "Invalid Hugging Face dataset URI. Expected format "
            f"'hf://owner/repo/path/to/file[@revision]', got {dataset_uri!r}."
        )

    repo_id = f"{parts[0]}/{parts[1]}"
    repository_path = parts[2]
    destination = data_dir / Path(repository_path).name
    if destination.name.casefold() == _VERIFIED_CACHE_DIRECTORY:
        raise DatasetMaterializationError(
            f"Explicit dataset URI {dataset_uri!r} uses a reserved cache directory."
        )

    for repo_type in ("model", "dataset"):
        url = https_dataset_uri(
            repo_id,
            repository_path,
            revision,
            repo_type=repo_type,
        )
        with _temporary_cache_file(destination) as temporary_path:
            with requests.get(
                url,
                headers=hugging_face_auth_headers(),
                stream=True,
                timeout=DOWNLOAD_TIMEOUT_SECONDS,
            ) as response:
                if response.status_code in {401, 403}:
                    raise DatasetMaterializationError(
                        "Could not download explicit dataset "
                        f"{dataset_uri!r}: Hugging Face rejected the configured "
                        "credentials. Set HUGGING_FACE_TOKEN to a token with "
                        "access to the repository."
                    )
                if response.status_code == 404:
                    if repo_type == "model":
                        continue
                    raise DatasetMaterializationError(
                        f"Could not find explicit dataset {dataset_uri!r}."
                    )
                response.raise_for_status()
                with temporary_path.open("wb") as output:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            output.write(chunk)
            os.replace(temporary_path, destination)
            return DatasetSource(source_uri=dataset_uri, path=str(destination))

    raise DatasetMaterializationError(
        f"Could not download explicit dataset {dataset_uri!r}."
    )


def _use_local_dataset(dataset_path: str) -> DatasetSource:
    return DatasetSource(source_uri=dataset_path, path=dataset_path)


@contextmanager
def _temporary_cache_file(destination: Path) -> Iterator[Path]:
    destination.parent.mkdir(parents=True, exist_ok=True)
    file_descriptor, temp_name = tempfile.mkstemp(
        prefix=".policyengine-download-",
        suffix=destination.suffix or ".download",
        dir=destination.parent,
    )
    os.close(file_descriptor)
    temporary_path = Path(temp_name)
    try:
        yield temporary_path
    finally:
        temporary_path.unlink(missing_ok=True)


def _has_expected_bytes(path: Path, expected_sha256: str) -> bool:
    try:
        return path.is_file() and sha256_file(path) == expected_sha256
    except FileNotFoundError:
        return False


def _copy_seed(seed: Optional[Path], staged: Path, expected_sha256: str) -> bool:
    if seed is None:
        return False
    try:
        if not seed.is_file():
            return False
        shutil.copyfile(seed, staged)
    except FileNotFoundError:
        return False
    # Hash the copy so an intervening legacy cache replacement cannot supply
    # different bytes after validation.
    return _has_expected_bytes(staged, expected_sha256)


def _publish_legacy_copy(
    verified: Path, destination: Optional[Path], expected_sha256: str
) -> None:
    if destination is None or _has_expected_bytes(destination, expected_sha256):
        return
    with _temporary_cache_file(destination) as temporary_path:
        shutil.copyfile(verified, temporary_path)
        os.replace(temporary_path, destination)


def _reuse_or_download_bundle_files(
    dataset: _BundleDatasetSpec,
) -> MaterializedDataset:
    files = [
        (
            dataset.path,
            dataset.destination,
            dataset.sha256,
            f"{dataset.country_id.upper()} dataset {dataset.dataset!r}",
            dataset.cache_seed,
            dataset.publish_raw_to,
        )
    ]
    if dataset.metadata_sha256 is not None:
        files.append(
            (
                f"{dataset.path}.metadata.json",
                dataset.metadata_destination,
                dataset.metadata_sha256,
                f"metadata for {dataset.dataset!r}",
                (
                    Path(f"{dataset.cache_seed}.metadata.json")
                    if dataset.cache_seed is not None
                    else None
                ),
                dataset.publish_metadata_to,
            )
        )

    for repository_path, destination, expected_sha256, description, seed, _ in files:
        if (
            dataset.cache_seed is None or not destination.is_symlink()
        ) and _has_expected_bytes(destination, expected_sha256):
            continue

        url = https_dataset_uri(
            dataset.repo_id,
            repository_path,
            dataset.revision,
            repo_type=dataset.repo_type,
        )
        with _temporary_cache_file(destination) as temporary_path:
            if _copy_seed(seed, temporary_path, expected_sha256):
                os.replace(temporary_path, destination)
                continue
            with requests.get(
                url,
                headers=hugging_face_auth_headers(),
                stream=True,
                timeout=DOWNLOAD_TIMEOUT_SECONDS,
            ) as response:
                if response.status_code in {401, 403}:
                    raise DatasetMaterializationError(
                        f"Could not download {description}: Hugging Face rejected "
                        "the configured credentials. Set HUGGING_FACE_TOKEN to a "
                        "token with access to the repository."
                    )
                if response.status_code == 404:
                    raise DatasetMaterializationError(
                        f"Could not find {description} at {url}."
                    )
                response.raise_for_status()
                with temporary_path.open("wb") as output:
                    for chunk in response.iter_content(chunk_size=1024 * 1024):
                        if chunk:
                            output.write(chunk)

            actual_sha256 = sha256_file(temporary_path)
            if actual_sha256 != expected_sha256:
                raise DatasetMaterializationError(
                    f"Downloaded {description} has sha256 {actual_sha256}, "
                    f"expected {expected_sha256}."
                )
            os.replace(temporary_path, destination)

    for _, verified, expected_sha256, _, _, legacy_path in files:
        _publish_legacy_copy(verified, legacy_path, expected_sha256)

    return MaterializedDataset(
        data_package_name=dataset.data_package_name,
        repo_type=dataset.repo_type,
        revision=dataset.revision,
        source_uri=dataset.source_uri,
        sha256=dataset.sha256,
        path=dataset.destination,
        metadata_path=(
            dataset.metadata_destination
            if dataset.metadata_sha256 is not None
            else None
        ),
    )
