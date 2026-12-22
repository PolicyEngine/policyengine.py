"""Tests for bundled compatibility manifests and data release manifests."""

import hashlib
import importlib
import json
import os
import re
import subprocess
import sys
from importlib.machinery import ModuleSpec
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from requests import Timeout

from policyengine.core.tax_benefit_model import TaxBenefitModel
from policyengine.core.tax_benefit_model_version import TaxBenefitModelVersion
from policyengine.provenance.dataset_materialization import (
    DatasetSource,
    MaterializedDataset,
    _resolve_bundle_dataset,
)
from policyengine.provenance.manifest import (
    ArtifactPathReference,
    CountryReleaseManifest,
    DataCertification,
    DataReleaseManifestUnavailableError,
    _apply_dataset_overlays,
    certify_data_release_compatibility,
    dataset_logical_name,
    get_data_release_manifest,
    get_release_manifest,
    https_release_manifest_uri,
    resolve_dataset_reference,
    resolve_default_datasets,
    resolve_managed_dataset_reference,
    resolve_region_dataset_path,
)

PYPROJECT = Path(__file__).resolve().parents[1] / "pyproject.toml"
POLICYENGINE_VERSION = re.search(
    r'^version\s*=\s*"([^"]+)"',
    PYPROJECT.read_text(),
    re.MULTILINE,
).group(1)
#: The one policyengine-core release every extra in pyproject.toml pins. The
#: unpacking fails if two extras pin different ones.
(PINNED_CORE_VERSION,) = set(
    re.findall(r'"policyengine-core==([^"]+)"', PYPROJECT.read_text())
)
US_MODEL_VERSION = "2.230.2"
US_BUILT_WITH_MODEL_VERSION = "2.145.3"
US_DATA_RELEASE_VERSION = "0.1.0"
US_DATA_RELEASE_ID = "populace-us-2024-3b3de63-5f8ee819d241-20261216T170247Z"
# populace-us publishes builds in their own release folders, read at the
# commit that published them.
US_DATA_RELEASE_REVISION = "2155df16b8cae2c30b30000355835a3a2d2c2a19"
US_DATA_RELEASE_FOLDER = f"releases/microcosm-us-2024-national/{US_DATA_RELEASE_ID}"
US_DATA_RELEASE_PATH = f"{US_DATA_RELEASE_FOLDER}/release_manifest.json"
US_DATA_ARTIFACT_REVISION = US_DATA_RELEASE_REVISION
US_CERTIFICATION_SOURCE = "policyengine.py bundle certification"
US_MANAGED_DATASET_URI = (
    "hf://policyengine/populace-us/"
    f"{US_DATA_RELEASE_FOLDER}/microcosm_us_2024.h5@{US_DATA_ARTIFACT_REVISION}"
)
US_CERTIFIED_DATASET_URI = (
    "hf://policyengine/populace-us/"
    f"{US_DATA_RELEASE_FOLDER}/microcosm_us_2024.h5@{US_DATA_RELEASE_REVISION}"
)
US_RELEASE_MANIFEST_DATASET_URI = (
    "hf://policyengine/populace-us/"
    f"{US_DATA_RELEASE_FOLDER}/microcosm_us_2024.h5@{US_DATA_RELEASE_REVISION}"
)
# Certified local-area dataset: a Microcosm US artifact published in its own
# immutable release. It remains non-default nationally and is selected for
# states and congressional districts.
US_LOCAL_AREA_DATASET = "microcosm_us_2024_acs_local"
US_LOCAL_AREA_RELEASE_ID = (
    "populace-us-2024-buildo-acs-local-5e8944bfa-20261205T213746Z"
)
US_LOCAL_AREA_SHA256 = (
    "c5c2f642e63c8e77ad958f60b8d6915401a396cd6d53c4d3e4f13c36ea243cc9"
)
US_LOCAL_AREA_REVISION = "931efd6c3015bc8a5b24480608fde9c47ce5d003"
US_LOCAL_AREA_PATH = (
    f"releases/microcosm-us-2024-local/{US_LOCAL_AREA_RELEASE_ID}/"
    "microcosm_us_2024_acs_local.h5"
)
US_LOCAL_AREA_DATASET_URI = (
    f"hf://policyengine/populace-us/{US_LOCAL_AREA_PATH}@{US_LOCAL_AREA_REVISION}"
)
UK_MODEL_VERSION = "3.0.1"
UK_BUILT_WITH_MODEL_VERSION = "2.180.0"
UK_DATA_RELEASE_VERSION = "0.1.0"
UK_DATA_RELEASE_ID = "uk-frs-calibration-attempt-20261219T200441Z-ec078bb0"
UK_DATA_RELEASE_REVISION = "59008639a8e8021b7f2a4cb3e3ba64c018e9b610"
UK_DATA_RELEASE_PATH = (
    f"releases/microcosm-uk-2024-25-national/{UK_DATA_RELEASE_ID}/release_manifest.json"
)
UK_LOCAL_AREA_RELEASE_ID = "uk-local-candidate-f100-s42-20261219T095552Z-512d2059"
UK_LOCAL_AREA_RELEASE_REVISION = "9b36d85687d9f2bedb9070e2daaa97c62be32b64"
# The prior certified default (policyengine-uk-data 1.58.1), kept resolvable
# via dataset_overlays.
UK_EFRS_DATASET_URI = (
    "hf://policyengine/policyengine-uk-data-private/enhanced_frs_2024_25.h5@1.58.1"
)
UK_EFRS_FRS_DATASET_URI = (
    "hf://policyengine/policyengine-uk-data-private/frs_2024_25.h5@1.58.1"
)
# The prior certified default, kept resolvable via dataset_overlays.
UK_MICROCOSM_2023_RELEASE_ID = "populace-uk-2023-dd68c73-4aa4b14-20260619T023711Z"
UK_MICROCOSM_2023_DATASET_URI = (
    f"hf://policyengine/populace-uk-private/populace_uk_2023.h5"
    f"@{UK_MICROCOSM_2023_RELEASE_ID}"
)
UK_CERTIFICATION_SOURCE = "policyengine.py bundle certification"
UK_CERTIFIED_DATASET_URI = (
    "hf://policyengine/populace-uk-private/releases/microcosm-uk-2024-25-national/"
    f"{UK_DATA_RELEASE_ID}/microcosm_uk_2024_25.h5@{UK_DATA_RELEASE_REVISION}"
)
UK_LOCAL_AREA_DATASET_URI = (
    "hf://policyengine/populace-uk-private/releases/microcosm-uk-2024-25-dense/"
    f"{UK_LOCAL_AREA_RELEASE_ID}/microcosm_uk_2024_25_dense.h5"
    f"@{UK_LOCAL_AREA_RELEASE_REVISION}"
)


def _materialized_dataset(
    country_id: str,
    dataset: str,
    path: str,
) -> MaterializedDataset:
    plan = _resolve_bundle_dataset(country_id, dataset)
    return MaterializedDataset(
        data_package_name=plan.data_package_name,
        repo_type=plan.repo_type,
        revision=plan.revision,
        source_uri=plan.source_uri,
        sha256=plan.sha256,
        path=Path(path),
    )


def _dataset_source(
    country_id: str,
    dataset: str,
    path: str,
) -> DatasetSource:
    bundle_dataset = _materialized_dataset(country_id, dataset, path)
    return DatasetSource(
        source_uri=bundle_dataset.source_uri,
        path=str(bundle_dataset.path),
        bundle_dataset=bundle_dataset,
    )


UK_LEGACY_DATA_RELEASE_REVISION = "655dd07e4bb9c777b00dac044949611f1feb824f"
UK_LEGACY_FRS_DATASET_URI = (
    "hf://policyengine/policyengine-uk-data-private/frs_2023_24.h5"
    f"@{UK_LEGACY_DATA_RELEASE_REVISION}"
)
UK_LEGACY_ENHANCED_FRS_DATASET_URI = (
    "hf://policyengine/policyengine-uk-data-private/enhanced_frs_2023_24.h5"
    f"@{UK_LEGACY_DATA_RELEASE_REVISION}"
)


def _response_with_json(payload: dict) -> MagicMock:
    response = MagicMock()
    response.status_code = 200
    response.text = json.dumps(payload)
    response.content = response.text.encode("utf-8")
    response.raise_for_status.return_value = None
    return response


def _legacy_us_country_manifest(
    version: str = "1.73.0", package_name: str = "policyengine-us-data"
) -> CountryReleaseManifest:
    """Pin the legacy fixture independently of the installed Microcosm bundle."""
    return CountryReleaseManifest.model_validate(
        {
            "country_id": "us",
            "policyengine_version": POLICYENGINE_VERSION,
            "model_package": {"name": "policyengine-us", "version": "1.653.3"},
            "data_package": {
                "name": package_name,
                "version": version,
                "repo_id": "policyengine/policyengine-us-data",
            },
            "default_dataset": "enhanced_cps_2024",
            "datasets": {
                "enhanced_cps_2024": {
                    "path": "enhanced_cps_2024.h5",
                    "revision": version,
                    "sha256": "abc",
                }
            },
            "certified_data_artifact": {
                "dataset": "enhanced_cps_2024",
                "uri": (
                    "hf://policyengine/policyengine-us-data/"
                    f"enhanced_cps_2024.h5@{version}"
                ),
                "sha256": "abc",
            },
        }
    )


def _legacy_us_artifacts(version: str = "1.73.0") -> dict:
    return {
        "enhanced_cps_2024": {
            "kind": "microdata",
            "path": "enhanced_cps_2024.h5",
            "repo_id": "policyengine/policyengine-us-data",
            "revision": version,
            "sha256": "abc",
        }
    }


def _country_modules_with_microsimulation(
    name: str,
    microsimulation: MagicMock,
) -> dict[str, ModuleType]:
    module = ModuleType(name)
    module.Microsimulation = microsimulation
    module.__file__ = str(Path(__file__).resolve())
    module.__path__ = []
    module.__spec__ = ModuleSpec(name, loader=None, is_package=True)
    module.__spec__.submodule_search_locations = []

    parameters = MagicMock()
    parameters.get_descendants.return_value = []
    system_module = ModuleType(f"{name}.system")
    system_module.system = SimpleNamespace(variables={}, parameters=parameters)
    system_module.__spec__ = ModuleSpec(f"{name}.system", loader=None)

    data_module = ModuleType(f"{name}.data")
    data_module.__path__ = []
    data_module.__spec__ = ModuleSpec(f"{name}.data", loader=None, is_package=True)
    data_module.__spec__.submodule_search_locations = []

    class FakeDataset:
        @staticmethod
        def validate_file_path(_path, _raise_if_invalid=True):
            return False

    schema_module = ModuleType(f"{name}.data.dataset_schema")
    schema_module.UKMultiYearDataset = FakeDataset
    schema_module.UKSingleYearDataset = FakeDataset
    schema_module.__spec__ = ModuleSpec(f"{name}.data.dataset_schema", loader=None)

    return {
        name: module,
        f"{name}.system": system_module,
        f"{name}.data": data_module,
        f"{name}.data.dataset_schema": schema_module,
    }


class TestReleaseManifests:
    """Tests for bundled country manifests."""

    def teardown_method(self):
        get_release_manifest.cache_clear()
        get_data_release_manifest.cache_clear()

    def test__given_us_manifest__then_has_pinned_model_and_data_packages(self):
        manifest = get_release_manifest("us")

        assert manifest.schema_version == 1
        assert manifest.bundle_id == f"us-{POLICYENGINE_VERSION}"
        assert manifest.country_id == "us"
        assert manifest.policyengine_version == POLICYENGINE_VERSION
        assert manifest.model_package.name == "policyengine-us"
        assert manifest.model_package.version == US_MODEL_VERSION
        assert manifest.data_package.name == "microcosm-data"
        assert manifest.data_package.version == US_DATA_RELEASE_VERSION
        assert manifest.data_package.repo_id == "policyengine/populace-us"
        assert manifest.data_package.release_manifest_path == US_DATA_RELEASE_PATH
        assert (
            manifest.data_package.release_manifest_revision == US_DATA_RELEASE_REVISION
        )
        assert manifest.certified_data_artifact is not None
        assert manifest.certified_data_artifact.build_id == US_DATA_RELEASE_ID
        assert manifest.certified_data_artifact.dataset == "microcosm_us_2024"
        assert manifest.certified_data_artifact.uri == US_CERTIFIED_DATASET_URI
        assert manifest.certification is not None
        assert manifest.certification.data_build_id == US_DATA_RELEASE_ID
        # A compatibility check of the exact model wheel certified this build
        # for that model version, and binds the core version it ran on.
        assert manifest.certification.compatibility_basis == (
            "compatibility_checked_exact_pair"
        )
        assert manifest.certification.certified_by == US_CERTIFICATION_SOURCE
        assert (
            manifest.certification.built_with_model_version
            == US_BUILT_WITH_MODEL_VERSION
        )
        assert manifest.certification.certified_for_model_version == US_MODEL_VERSION
        assert manifest.certification.core_binding == "certified"
        assert manifest.certification.certified_for_core_version == PINNED_CORE_VERSION

    def test__given_uk_manifest__then_has_pinned_model_and_data_packages(self):
        manifest = get_release_manifest("uk")

        assert manifest.schema_version == 1
        assert manifest.bundle_id == f"uk-{POLICYENGINE_VERSION}"
        assert manifest.country_id == "uk"
        assert manifest.policyengine_version == POLICYENGINE_VERSION
        assert manifest.model_package.name == "policyengine-uk"
        assert manifest.model_package.version == UK_MODEL_VERSION
        assert manifest.data_package.name == "microcosm-data"
        assert manifest.data_package.version == UK_DATA_RELEASE_VERSION
        assert manifest.data_package.repo_id == "policyengine/populace-uk-private"
        assert manifest.data_package.release_manifest_path == UK_DATA_RELEASE_PATH
        assert (
            manifest.data_package.release_manifest_revision == UK_DATA_RELEASE_REVISION
        )
        assert manifest.certified_data_artifact is not None
        assert manifest.certified_data_artifact.build_id == UK_DATA_RELEASE_ID
        assert manifest.certified_data_artifact.dataset == "microcosm_uk_2024_25"
        assert manifest.certified_data_artifact.uri == UK_CERTIFIED_DATASET_URI
        assert manifest.certification is not None
        assert manifest.certification.data_build_id == UK_DATA_RELEASE_ID
        assert (
            manifest.certification.compatibility_basis
            == "compatibility_checked_exact_pair"
        )
        assert manifest.certification.certified_by == UK_CERTIFICATION_SOURCE
        assert (
            manifest.certification.built_with_model_version
            == UK_BUILT_WITH_MODEL_VERSION
        )
        assert manifest.certification.certified_for_model_version == UK_MODEL_VERSION
        # A compatibility check of the exact model wheel certified this build
        # for that model version, and binds the core version it ran on.
        assert manifest.certification.core_binding == "certified"
        assert manifest.certification.certified_for_core_version == PINNED_CORE_VERSION

    def test__given_us_dataset_name__then_resolves_to_versioned_hf_url(self):
        resolved = resolve_dataset_reference("us", "populace_us_2024")

        assert resolved == US_MANAGED_DATASET_URI

    def test__given_dataset_explicit_revision__then_resolves_to_that_revision(self):
        manifest = get_release_manifest("us").model_copy(deep=True)
        manifest.datasets["long_term_cps_2100"] = ArtifactPathReference(
            path="long_term/2100.h5",
            revision="crfb-longrun-20260517",
            repo_id="policyengine/policyengine-us-data",
        )

        with patch(
            "policyengine.provenance.manifest.get_release_manifest",
            return_value=manifest,
        ):
            resolved = resolve_dataset_reference("us", "long_term_cps_2100")

        assert resolved == (
            "hf://policyengine/policyengine-us-data/"
            "long_term/2100.h5@crfb-longrun-20260517"
        )

    def test__given_uk_dataset_name__then_resolves_to_versioned_hf_url(self):
        resolved = resolve_dataset_reference("uk", "microcosm_uk_2024_25")

        assert resolved == UK_CERTIFIED_DATASET_URI

    def test__given_uk_manifest__then_area_regions_route_to_local_release(self):
        manifest = get_release_manifest("uk")

        assert manifest.regional_release_kind == "local_area"
        assert {
            region_type: template.path_template
            for region_type, template in manifest.region_datasets.items()
        } == {
            "national": (
                "releases/microcosm-uk-2024-25-national/"
                f"{UK_DATA_RELEASE_ID}/microcosm_uk_2024_25.h5"
            ),
            "constituency": (
                "releases/microcosm-uk-2024-25-dense/"
                f"{UK_LOCAL_AREA_RELEASE_ID}/microcosm_uk_2024_25_dense.h5"
            ),
            "local_authority": (
                "releases/microcosm-uk-2024-25-dense/"
                f"{UK_LOCAL_AREA_RELEASE_ID}/microcosm_uk_2024_25_dense.h5"
            ),
        }
        assert (
            resolve_dataset_reference("uk", "microcosm_uk_2024_25_dense")
            == UK_LOCAL_AREA_DATASET_URI
        )

    def test__given_uk_legacy_dataset_names__then_resolves_bundled_aliases(self):
        assert (
            resolve_dataset_reference("uk", "frs_2023_24") == UK_LEGACY_FRS_DATASET_URI
        )
        assert (
            resolve_dataset_reference("uk", "enhanced_frs_2023_24")
            == UK_LEGACY_ENHANCED_FRS_DATASET_URI
        )
        assert (
            resolve_dataset_reference("uk", "populace_uk_2023")
            == UK_MICROCOSM_2023_DATASET_URI
        )
        assert (
            resolve_dataset_reference("uk", "enhanced_frs_2024_25")
            == UK_EFRS_DATASET_URI
        )
        assert resolve_dataset_reference("uk", "frs_2024_25") == UK_EFRS_FRS_DATASET_URI

    def test__given_explicit_url__then_resolution_is_noop(self):
        url = "hf://policyengine/policyengine-us-data/cps_2023.h5@1.73.0"

        assert resolve_dataset_reference("us", url) == url

    def test__given_existing_local_path__then_resolution_is_noop(self, tmp_path):
        dataset = tmp_path / "smoke_test_microcosm_us_2024.h5"
        dataset.write_bytes(b"")

        assert resolve_dataset_reference("us", str(dataset)) == str(dataset)

    def test__given_default_dataset__then_prefers_certified_data_artifact_uri(self):
        manifest = get_release_manifest("us")

        assert manifest.certified_data_artifact is not None
        assert manifest.default_dataset_uri == manifest.certified_data_artifact.uri

    def test__given_no_dataset__then_managed_resolution_uses_certified_default(self):
        assert (
            resolve_managed_dataset_reference("us")
            == get_release_manifest("us").default_dataset_uri
        )

    def test__given_local_area_dataset__then_national_default_is_unchanged(self):
        """The certified regional dataset never changes the national default."""
        manifest = get_release_manifest("us")

        assert manifest.default_dataset == "microcosm_us_2024"
        assert manifest.default_dataset_uri == US_CERTIFIED_DATASET_URI
        assert resolve_managed_dataset_reference("us") == US_CERTIFIED_DATASET_URI
        assert resolve_managed_dataset_reference("us") != US_LOCAL_AREA_DATASET_URI
        assert manifest.region_datasets["national"].path_template == (
            f"{US_DATA_RELEASE_FOLDER}/microcosm_us_2024.h5"
        )
        assert manifest.region_datasets["state"].path_template == (US_LOCAL_AREA_PATH)
        assert (
            manifest.region_datasets["congressional_district"].path_template
            == US_LOCAL_AREA_PATH
        )

    def test__given_local_area_name__then_resolves_to_its_build_folder(self):
        """The local-area dataset resolves to its build folder at the publishing commit."""
        assert (
            resolve_dataset_reference("us", US_LOCAL_AREA_DATASET)
            == US_LOCAL_AREA_DATASET_URI
        )
        # It is a first-class managed dataset name, so managed resolution
        # accepts it without allow_unmanaged.
        assert (
            resolve_managed_dataset_reference("us", US_LOCAL_AREA_DATASET)
            == US_LOCAL_AREA_DATASET_URI
        )

    def test__given_local_area_dataset__then_registered_with_sha_but_not_default(self):
        manifest = get_release_manifest("us")

        reference = manifest.datasets[US_LOCAL_AREA_DATASET]
        assert reference.path == US_LOCAL_AREA_PATH
        assert reference.repo_id == "policyengine/populace-us"
        assert reference.revision == US_LOCAL_AREA_REVISION
        assert reference.sha256 == US_LOCAL_AREA_SHA256
        assert US_LOCAL_AREA_DATASET in resolve_default_datasets("us")
        assert US_LOCAL_AREA_DATASET != manifest.default_dataset

    def test__given_us_manifest__then_local_regions_resolve_to_acs_local(self):
        assert (
            resolve_region_dataset_path("us", "state", state_code="CA")
            == US_LOCAL_AREA_DATASET_URI
        )
        assert (
            resolve_region_dataset_path(
                "us",
                "congressional_district",
                district_code="CA-01",
            )
            == US_LOCAL_AREA_DATASET_URI
        )
        assert not any(
            key.startswith(("states/", "districts/"))
            for key in resolve_default_datasets("us")
        )

    def test__given_us_ensure_datasets_without_dataset__then_uses_certified_default(
        self,
    ):
        us_datasets = importlib.import_module(
            "policyengine.tax_benefit_models.us.datasets"
        )

        with (
            patch.object(us_datasets.Path, "exists", return_value=False),
            patch.object(
                us_datasets,
                "create_datasets",
                return_value={"microcosm_us_2024_2026": object()},
            ) as create_datasets,
        ):
            result = us_datasets.ensure_datasets(years=[2026])

        assert list(result) == ["microcosm_us_2024_2026"]
        create_datasets.assert_called_once_with(
            datasets=["microcosm_us_2024"],
            years=[2026],
            data_folder="./data",
            allow_unmanaged=False,
        )

    def test__given_explicit_uri__then_managed_resolution_requires_opt_in(self):
        dataset = "hf://policyengine/policyengine-us-data/cps_2023.h5@1.73.0"

        try:
            resolve_managed_dataset_reference("us", dataset)
        except ValueError as error:
            assert "bypass the policyengine.py release bundle" in str(error)
        else:
            raise AssertionError("Expected explicit dataset URI to be rejected")

        assert (
            resolve_managed_dataset_reference(
                "us",
                dataset,
                allow_unmanaged=True,
            )
            == dataset
        )

    def test__given_local_path__then_managed_resolution_requires_opt_in(self, tmp_path):
        dataset = tmp_path / "smoke_test_microcosm_us_2024.h5"
        dataset.write_bytes(b"")

        try:
            resolve_managed_dataset_reference("us", str(dataset))
        except ValueError as error:
            assert "bypass the policyengine.py release bundle" in str(error)
        else:
            raise AssertionError("Expected explicit local path to be rejected")

        assert resolve_managed_dataset_reference(
            "us",
            str(dataset),
            allow_unmanaged=True,
        ) == str(dataset)

    def test__given_local_file_named_like_logical_dataset__then_manifest_wins(
        self,
        tmp_path,
        monkeypatch,
    ):
        dataset = "populace_us_2024"
        (tmp_path / dataset).write_bytes(b"")
        monkeypatch.chdir(tmp_path)

        assert (
            resolve_dataset_reference("us", dataset)
            == get_release_manifest("us").default_dataset_uri
        )
        assert (
            resolve_managed_dataset_reference("us", dataset)
            == get_release_manifest("us").default_dataset_uri
        )

    def test__given_versioned_dataset_url__then_logical_name_drops_version(self):
        dataset = "hf://policyengine/policyengine-us-data/enhanced_cps_2024.h5@1.73.0"

        assert dataset_logical_name(dataset) == "enhanced_cps_2024"

    def test__given_country__then_can_fetch_data_release_manifest(self):
        get_data_release_manifest.cache_clear()
        payload = {
            "schema_version": 1,
            "data_package": {
                "name": "policyengine-us-data",
                "version": "1.78.2",
            },
            "build": {
                "build_id": "policyengine-us-data-1.78.2",
                "built_at": "2026-04-10T12:00:00Z",
                "built_with_core_package": {
                    "name": "policyengine-core",
                    "version": "3.26.0",
                },
                "built_with_model_package": {
                    "name": "policyengine-us",
                    "version": "1.687.0",
                    "git_sha": "deadbeef",
                    "data_build_fingerprint": "sha256:fingerprint",
                },
            },
            "compatible_model_packages": [
                {"name": "policyengine-us", "specifier": "==1.687.0"}
            ],
            "compatible_core_packages": [
                {"name": "policyengine-core", "specifier": "==3.26.0"},
                {"name": "policyengine-core", "specifier": "==3.26.1"},
            ],
            "default_datasets": {"national": "enhanced_cps_2024"},
            "artifacts": {
                "enhanced_cps_2024": {
                    "kind": "microdata",
                    "path": "enhanced_cps_2024.h5",
                    "repo_id": "policyengine/policyengine-us-data",
                    "revision": "1.78.2",
                    "sha256": "abc",
                    "size_bytes": 123,
                }
            },
        }

        with (
            patch(
                "policyengine.provenance.manifest.get_release_manifest",
                return_value=_legacy_us_country_manifest("1.78.2"),
            ),
            patch(
                "policyengine.provenance.manifest.requests.get",
                return_value=_response_with_json(payload),
            ) as mock_get,
        ):
            manifest = get_data_release_manifest("us")

        assert manifest.schema_version == 1
        assert manifest.data_package.name == "policyengine-us-data"
        assert manifest.default_datasets["national"] == "enhanced_cps_2024"
        assert manifest.build is not None
        assert manifest.build.build_id == "policyengine-us-data-1.78.2"
        assert manifest.build.built_at == "2026-04-10T12:00:00Z"
        assert manifest.build.built_with_core_package is not None
        assert manifest.build.built_with_core_package.version == "3.26.0"
        assert manifest.build.built_with_model_package is not None
        assert manifest.build.built_with_model_package.version == "1.687.0"
        assert [package.specifier for package in manifest.compatible_core_packages] == [
            "==3.26.0",
            "==3.26.1",
        ]
        assert (
            manifest.artifacts["enhanced_cps_2024"].uri
            == "hf://policyengine/policyengine-us-data/enhanced_cps_2024.h5@1.78.2"
        )
        mock_get.assert_called_once()
        assert mock_get.call_args.args[0] == (
            "https://huggingface.co/policyengine/policyengine-us-data/resolve/"
            "1.78.2/release_manifest.json"
        )

    def test__given_explicit_manifest_revision__then_builds_manifest_url(self):
        manifest = get_release_manifest("us")

        assert https_release_manifest_uri(manifest.data_package) == (
            "https://huggingface.co/datasets/policyengine/populace-us/resolve/"
            f"{US_DATA_RELEASE_REVISION}/{US_DATA_RELEASE_PATH}"
        )

    def test__given_release_manifest_artifact_uses_version_tag__then_rewrites_to_commit(
        self,
    ):
        get_data_release_manifest.cache_clear()
        payload = {
            "schema_version": 1,
            "data_package": {
                "name": "populace-data",
                "version": US_DATA_RELEASE_VERSION,
            },
            "artifacts": {
                "microcosm_us_2024": {
                    "kind": "microdata",
                    "path": f"{US_DATA_RELEASE_FOLDER}/microcosm_us_2024.h5",
                    "repo_id": "policyengine/populace-us",
                    "revision": US_DATA_RELEASE_VERSION,
                    "sha256": (
                        "23f749c812fca2c4674a51ec82d9e03c223816d26f72f3617f3856d602647f08"
                    ),
                    "size_bytes": 123,
                }
            },
        }

        with patch(
            "policyengine.provenance.manifest.requests.get",
            return_value=_response_with_json(payload),
        ):
            manifest = get_data_release_manifest("us")

        assert (
            manifest.artifacts["microcosm_us_2024"].uri
            == US_RELEASE_MANIFEST_DATASET_URI
        )
        assert (
            manifest.source_sha256
            == hashlib.sha256(json.dumps(payload).encode("utf-8")).hexdigest()
        )

    def test__given_missing_data_release_manifest__then_fetch_raises_unavailable(self):
        get_data_release_manifest.cache_clear()
        response = MagicMock()
        response.status_code = 404

        with patch(
            "policyengine.provenance.manifest.requests.get",
            return_value=response,
        ):
            try:
                get_data_release_manifest("us")
            except DataReleaseManifestUnavailableError as error:
                assert "No data release manifest" in str(error)
            else:
                raise AssertionError("Expected missing manifest to be reported")

    def test__given_range_specifier__then_certification_accepts_compatible_version(
        self,
    ):
        get_data_release_manifest.cache_clear()
        payload = {
            "schema_version": 1,
            "data_package": {
                "name": "policyengine-us-data",
                "version": "1.73.0",
            },
            "build": {
                "build_id": "policyengine-us-data-1.73.0",
                "built_with_model_package": {
                    "name": "policyengine-us",
                    "version": "1.637.0",
                    "data_build_fingerprint": "sha256:stable",
                },
            },
            "compatible_model_packages": [
                {
                    "name": "policyengine-us",
                    "specifier": ">=1.637.0,<2.0.0",
                }
            ],
            "default_datasets": {"national": "enhanced_cps_2024"},
            "artifacts": _legacy_us_artifacts(),
        }

        with (
            patch(
                "policyengine.provenance.manifest.get_release_manifest",
                return_value=_legacy_us_country_manifest(),
            ),
            patch(
                "policyengine.provenance.manifest.requests.get",
                return_value=_response_with_json(payload),
            ),
        ):
            certification = certify_data_release_compatibility(
                "us",
                runtime_model_version="1.653.3",
            )

        assert certification.compatibility_basis == "legacy_compatible_model_package"
        assert certification.certified_for_model_version == "1.653.3"

    def test__given_matching_fingerprint__then_certification_allows_reuse(self):
        get_data_release_manifest.cache_clear()
        payload = {
            "schema_version": 1,
            "data_package": {
                "name": "policyengine-us-data",
                "version": "1.73.0",
            },
            "build": {
                "build_id": "policyengine-us-data-1.73.0",
                "built_with_model_package": {
                    "name": "policyengine-us",
                    "version": "1.601.0",
                    "git_sha": "deadbeef",
                    "data_build_fingerprint": "sha256:match",
                },
            },
            "compatible_model_packages": [],
            "default_datasets": {"national": "enhanced_cps_2024"},
            "artifacts": _legacy_us_artifacts(),
        }

        with (
            patch(
                "policyengine.provenance.manifest.get_release_manifest",
                return_value=_legacy_us_country_manifest(),
            ),
            patch(
                "policyengine.provenance.manifest.requests.get",
                return_value=_response_with_json(payload),
            ),
        ):
            certification = certify_data_release_compatibility(
                "us",
                runtime_model_version="1.602.0",
                runtime_data_build_fingerprint="sha256:match",
            )

        assert certification.compatibility_basis == "matching_data_build_fingerprint"
        assert certification.data_build_id == "policyengine-us-data-1.73.0"
        assert certification.built_with_model_version == "1.601.0"
        assert certification.certified_for_model_version == "1.602.0"

    def test__given_release_with_cut_tag__then_cut_tag_is_the_data_build_id(self):
        # Microcosm keeps build_id equal to the line name for every cut, so
        # the runtime check must name the cut the same way certification did.
        get_data_release_manifest.cache_clear()
        payload = {
            "schema_version": 1,
            "data_package": {"name": "microcosm-data", "version": "0.1.0"},
            "build": {
                "build_id": "microcosm-uk-2024-25-national",
                "cut_tag": "microcosm-uk-2024-25-national-20261101T000000Z-aaaaaaaa",
                "built_with_model_package": {
                    "name": "policyengine-us",
                    "version": "1.601.0",
                },
            },
            "compatible_model_packages": [],
            "default_datasets": {"national": "enhanced_cps_2024"},
            "artifacts": _legacy_us_artifacts("0.1.0"),
        }

        with (
            patch(
                "policyengine.provenance.manifest.get_release_manifest",
                return_value=_legacy_us_country_manifest("0.1.0", "microcosm-data"),
            ),
            patch(
                "policyengine.provenance.manifest.requests.get",
                return_value=_response_with_json(payload),
            ),
        ):
            certification = certify_data_release_compatibility(
                "us",
                runtime_model_version="1.601.0",
            )

        assert certification.compatibility_basis == "exact_build_model_version"
        assert certification.data_build_id == (
            "microcosm-uk-2024-25-national-20261101T000000Z-aaaaaaaa"
        )
        get_data_release_manifest.cache_clear()

    def test__given_private_manifest_unavailable__then_bundled_certification_is_used(
        self,
    ):
        get_data_release_manifest.cache_clear()

        with patch(
            "policyengine.provenance.manifest.get_data_release_manifest",
            side_effect=DataReleaseManifestUnavailableError("private repo"),
        ):
            certification = certify_data_release_compatibility(
                "us",
                runtime_model_version=US_MODEL_VERSION,
            )

        assert certification == get_release_manifest("us").certification

    def test__given_manifest_request_timeout__then_bundled_certification_is_used(
        self,
    ):
        get_data_release_manifest.cache_clear()

        with patch(
            "policyengine.provenance.manifest.requests.get",
            side_effect=Timeout("network timeout"),
        ):
            certification = certify_data_release_compatibility(
                "us",
                runtime_model_version=US_MODEL_VERSION,
            )

        assert certification == get_release_manifest("us").certification

    def test__given_private_manifest_unavailable_and_fingerprint_mismatch__then_fails(
        self,
    ):
        get_data_release_manifest.cache_clear()

        with (
            patch(
                "policyengine.provenance.manifest.get_data_release_manifest",
                side_effect=DataReleaseManifestUnavailableError("private repo"),
            ),
            patch(
                "policyengine.provenance.manifest.get_release_manifest",
                return_value=MagicMock(
                    certification=DataCertification(
                        compatibility_basis="matching_data_build_fingerprint",
                        certified_for_model_version="1.602.0",
                        data_build_fingerprint="sha256:expected",
                    ),
                ),
            ),
        ):
            try:
                certify_data_release_compatibility(
                    "us",
                    runtime_model_version="1.602.0",
                    runtime_data_build_fingerprint="sha256:not-a-match",
                )
            except ValueError as error:
                assert "does not match the bundled data certification" in str(error)
            else:
                raise AssertionError("Expected fingerprint mismatch to fail")

    def test__given_legacy_compatible_certification__then_offline_fingerprint_mismatch_is_allowed(
        self,
    ):
        get_data_release_manifest.cache_clear()
        bundled_certification = DataCertification(
            compatibility_basis="legacy_compatible_model_package",
            certified_for_model_version="1.602.0",
            data_build_fingerprint="sha256:build",
        )

        with (
            patch(
                "policyengine.provenance.manifest.get_data_release_manifest",
                side_effect=DataReleaseManifestUnavailableError("private repo"),
            ),
            patch(
                "policyengine.provenance.manifest.get_release_manifest",
                return_value=MagicMock(certification=bundled_certification),
            ),
        ):
            certification = certify_data_release_compatibility(
                "us",
                runtime_model_version="1.602.0",
                runtime_data_build_fingerprint="sha256:runtime",
            )

        assert certification == bundled_certification

    def test__given_manifest_fetch_failure_and_version_mismatch__then_regional_record_refuses(
        self,
    ):
        # The bundle's US regional release rests on a compatibility check of
        # one model and one core, so another model is refused even when the
        # data release manifest can't be fetched. A national certificate alone
        # falls back to an unverified certificate there
        # (test_compatibility_certification.py,
        # test__given_manifest_unavailable_and_no_record__then_unverified).
        get_data_release_manifest.cache_clear()

        with (
            patch(
                "policyengine.provenance.manifest.requests.get",
                side_effect=Timeout("network timeout"),
            ),
            pytest.raises(
                ValueError, match="regional release on a compatibility check"
            ),
        ):
            certify_data_release_compatibility(
                "us",
                runtime_model_version="1.602.0",
            )

    def test__given_offline_hf__then_us_import_defers_until_certification(
        self,
        tmp_path,
    ):
        sitecustomize = tmp_path / "sitecustomize.py"
        sitecustomize.write_text(
            "\n".join(
                [
                    "import requests",
                    "from requests import Timeout",
                    "",
                    "def offline_get(*args, **kwargs):",
                    "    raise Timeout('offline')",
                    "",
                    "requests.get = offline_get",
                ]
            )
        )
        env = os.environ.copy()
        existing_pythonpath = env.get("PYTHONPATH")
        env["PYTHONPATH"] = (
            f"{tmp_path}{os.pathsep}{existing_pythonpath}"
            if existing_pythonpath
            else str(tmp_path)
        )

        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import policyengine.tax_benefit_models.us as us; "
                    "assert us.model.data_certification is None; "
                    "us.model.require_data_certification(); "
                    "print(us.model.data_certification.certified_by)"
                ),
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

        assert result.returncode == 0, result.stderr
        assert US_CERTIFICATION_SOURCE in result.stdout

    def test__given_mismatched_version_and_fingerprint__then_certification_fails(self):
        get_data_release_manifest.cache_clear()
        payload = {
            "schema_version": 1,
            "data_package": {
                "name": "policyengine-us-data",
                "version": "1.73.0",
            },
            "build": {
                "build_id": "policyengine-us-data-1.73.0",
                "built_with_model_package": {
                    "name": "policyengine-us",
                    "version": "1.601.0",
                    "git_sha": "deadbeef",
                    "data_build_fingerprint": "sha256:build",
                },
            },
            "compatible_model_packages": [],
            "default_datasets": {"national": "enhanced_cps_2024"},
            "artifacts": _legacy_us_artifacts(),
        }

        with (
            patch(
                "policyengine.provenance.manifest.get_release_manifest",
                return_value=_legacy_us_country_manifest(),
            ),
            patch(
                "policyengine.provenance.manifest.requests.get",
                return_value=_response_with_json(payload),
            ),
        ):
            try:
                certify_data_release_compatibility(
                    "us",
                    runtime_model_version="1.602.0",
                    runtime_data_build_fingerprint="sha256:runtime",
                )
            except ValueError as error:
                assert "not certified" in str(error)
            else:
                raise AssertionError("Expected certification to fail")

    def test__given_manifest_certification__then_release_bundle_exposes_it(self):
        manifest = get_release_manifest("uk")
        model_version = TaxBenefitModelVersion(
            model=TaxBenefitModel(id="uk"),
            version=manifest.model_package.version,
            release_manifest=manifest,
            model_package=manifest.model_package,
            data_package=manifest.data_package,
            default_dataset_uri=manifest.default_dataset_uri,
        )

        bundle = model_version.release_bundle

        assert bundle["bundle_id"] == f"uk-{POLICYENGINE_VERSION}"
        assert bundle["default_dataset"] == "microcosm_uk_2024_25"
        assert bundle["default_dataset_uri"] == manifest.default_dataset_uri
        assert bundle["certified_data_build_id"] == UK_DATA_RELEASE_ID
        assert bundle["data_build_model_version"] == UK_BUILT_WITH_MODEL_VERSION
        assert bundle["compatibility_basis"] == "compatibility_checked_exact_pair"
        assert bundle["certified_by"] == UK_CERTIFICATION_SOURCE

    def test__given_runtime_certification__then_release_bundle_prefers_runtime_value(
        self,
    ):
        manifest = get_release_manifest("us")
        model_version = TaxBenefitModelVersion(
            model=TaxBenefitModel(id="us"),
            version=manifest.model_package.version,
            release_manifest=manifest,
            model_package=manifest.model_package,
            data_package=manifest.data_package,
            default_dataset_uri=manifest.default_dataset_uri,
            data_certification={
                "compatibility_basis": "matching_data_build_fingerprint",
                "certified_for_model_version": "1.603.0",
                "data_build_id": "policyengine-us-data-1.73.0",
                "built_with_model_version": "1.602.0",
                "built_with_model_git_sha": "deadbeef",
                "data_build_fingerprint": "sha256:match",
                "certified_by": "runtime certification",
            },
        )

        bundle = model_version.release_bundle

        assert bundle["certified_data_build_id"] == "policyengine-us-data-1.73.0"
        assert bundle["data_build_model_version"] == "1.602.0"
        assert bundle["data_build_model_git_sha"] == "deadbeef"
        assert bundle["data_build_fingerprint"] == "sha256:match"
        assert bundle["compatibility_basis"] == "matching_data_build_fingerprint"
        assert bundle["certified_by"] == "runtime certification"

    def test__given_us_managed_microsimulation__then_passes_certified_dataset_and_bundle(
        self,
    ):
        mock_microsimulation = MagicMock()
        with (
            patch.dict(
                sys.modules,
                _country_modules_with_microsimulation(
                    "policyengine_us",
                    mock_microsimulation,
                ),
            ),
            patch(
                "policyengine.tax_benefit_models.common.model_version.certify_data_release_compatibility",
                return_value=get_release_manifest("us").certification,
            ),
        ):
            us_model = importlib.import_module(
                "policyengine.tax_benefit_models.us.model"
            )
            with patch.object(
                us_model,
                "materialize_dataset",
                return_value=_dataset_source(
                    "us",
                    "microcosm_us_2024",
                    "/tmp/microcosm_us_2024.h5",
                ),
            ):
                microsim = us_model.managed_microsimulation()

        dataset = mock_microsimulation.call_args.kwargs["dataset"]
        assert dataset == microsim.policyengine_bundle["runtime_dataset_source"]
        assert (
            microsim.policyengine_bundle["policyengine_version"] == POLICYENGINE_VERSION
        )
        assert microsim.policyengine_bundle["runtime_dataset"] == "microcosm_us_2024"
        assert (
            microsim.policyengine_bundle["runtime_dataset_uri"]
            == us_model.us_latest.default_dataset_uri
        )
        dataset_source = microsim.policyengine_bundle["runtime_dataset_source"]
        assert dataset_source == "/tmp/microcosm_us_2024.h5"
        assert (
            microsim.policyengine_bundle["runtime_dataset_sha256"]
            == get_release_manifest("us").datasets["microcosm_us_2024"].sha256
        )
        assert microsim.policyengine_bundle["runtime_dataset_repo_type"] == "dataset"

    def test__given_us_unmanaged_dataset_uri__then_source_is_not_rewritten(self):
        dataset = "hf://policyengine/policyengine-us-data/cps_2023.h5@1.73.0"

        mock_microsimulation = MagicMock()
        with (
            patch.dict(
                sys.modules,
                _country_modules_with_microsimulation(
                    "policyengine_us",
                    mock_microsimulation,
                ),
            ),
            patch(
                "policyengine.tax_benefit_models.common.model_version.certify_data_release_compatibility",
                return_value=get_release_manifest("us").certification,
            ),
        ):
            us_model = importlib.import_module(
                "policyengine.tax_benefit_models.us.model"
            )
            with patch.object(
                us_model,
                "materialize_dataset",
                return_value=DatasetSource(
                    source_uri=dataset,
                    path="/tmp/cps_2023.h5",
                ),
            ):
                microsim = us_model.managed_microsimulation(
                    dataset=dataset,
                    allow_unmanaged=True,
                )

        assert mock_microsimulation.call_args.kwargs["dataset"] == "/tmp/cps_2023.h5"
        assert microsim.policyengine_bundle["runtime_dataset_uri"] == dataset
        assert microsim.policyengine_bundle["runtime_dataset_source"] == (
            "/tmp/cps_2023.h5"
        )

    def test__given_us_unmanaged_local_path__then_dataset_reaches_microsimulation(
        self, tmp_path
    ):
        dataset_path = tmp_path / "local_build_2100.h5"
        dataset_path.write_bytes(b"not a real h5; source plumbing only")

        mock_microsimulation = MagicMock()
        with (
            patch.dict(
                sys.modules,
                _country_modules_with_microsimulation(
                    "policyengine_us",
                    mock_microsimulation,
                ),
            ),
            patch(
                "policyengine.tax_benefit_models.common.model_version.certify_data_release_compatibility",
                return_value=get_release_manifest("us").certification,
            ),
        ):
            us_model = importlib.import_module(
                "policyengine.tax_benefit_models.us.model"
            )
            microsim = us_model.managed_microsimulation(
                dataset=str(dataset_path),
                allow_unmanaged=True,
            )

        assert mock_microsimulation.call_args.kwargs["dataset"] == str(dataset_path)
        assert microsim.policyengine_bundle["runtime_dataset"] == "local_build_2100"
        assert microsim.policyengine_bundle["runtime_dataset_uri"] == str(dataset_path)
        assert microsim.policyengine_bundle["runtime_dataset_source"] == str(
            dataset_path
        )

    def test__given_uk_managed_dataset_name__then_resolves_within_bundle(self):
        mock_microsimulation = MagicMock()
        with (
            patch.dict(
                sys.modules,
                _country_modules_with_microsimulation(
                    "policyengine_uk",
                    mock_microsimulation,
                ),
            ),
            patch(
                "policyengine.tax_benefit_models.common.model_version.certify_data_release_compatibility",
                return_value=get_release_manifest("uk").certification,
            ),
        ):
            uk_model = importlib.import_module(
                "policyengine.tax_benefit_models.uk.model"
            )
            with patch.object(
                uk_model,
                "materialize_dataset",
                return_value=_dataset_source(
                    "uk",
                    "microcosm_uk_2024_25",
                    "/tmp/microcosm_uk_2024_25.h5",
                ),
            ):
                microsim = uk_model.managed_microsimulation(
                    dataset="microcosm_uk_2024_25"
                )

        dataset = mock_microsimulation.call_args.kwargs["dataset"]
        assert dataset == "/tmp/microcosm_uk_2024_25.h5"
        assert (
            microsim.policyengine_bundle["policyengine_version"] == POLICYENGINE_VERSION
        )
        assert microsim.policyengine_bundle["runtime_dataset"] == "microcosm_uk_2024_25"
        assert microsim.policyengine_bundle["runtime_dataset_uri"] == (
            UK_CERTIFIED_DATASET_URI
        )
        dataset_source = microsim.policyengine_bundle["runtime_dataset_source"]
        assert dataset_source == "/tmp/microcosm_uk_2024_25.h5"
        assert (
            microsim.policyengine_bundle["runtime_dataset_sha256"]
            == get_release_manifest("uk").datasets["microcosm_uk_2024_25"].sha256
        )
        assert microsim.policyengine_bundle["runtime_dataset_repo_type"] == "dataset"

    def test__given_uk_unmanaged_dataset_uri__then_source_is_not_rewritten(self):
        dataset = "hf://policyengine/policyengine-uk-data-private/frs_2022_23.h5@1.40.4"

        mock_microsimulation = MagicMock()
        with (
            patch.dict(
                sys.modules,
                _country_modules_with_microsimulation(
                    "policyengine_uk",
                    mock_microsimulation,
                ),
            ),
            patch(
                "policyengine.tax_benefit_models.common.model_version.certify_data_release_compatibility",
                return_value=get_release_manifest("uk").certification,
            ),
        ):
            uk_model = importlib.import_module(
                "policyengine.tax_benefit_models.uk.model"
            )
            with patch.object(
                uk_model,
                "materialize_dataset",
                return_value=DatasetSource(
                    source_uri=dataset,
                    path="/tmp/frs_2022_23.h5",
                ),
            ):
                microsim = uk_model.managed_microsimulation(
                    dataset=dataset,
                    allow_unmanaged=True,
                )

        assert mock_microsimulation.call_args.kwargs["dataset"] == (
            "/tmp/frs_2022_23.h5"
        )
        assert microsim.policyengine_bundle["runtime_dataset_uri"] == dataset
        assert microsim.policyengine_bundle["runtime_dataset_source"] == (
            "/tmp/frs_2022_23.h5"
        )


class TestDatasetOverlays:
    """Unit tests for the ``dataset_overlays`` merge layer.

    ``dataset_overlays`` is the hand-maintained sibling of ``data_releases``.
    ``certify_data_release`` rewrites ``data_releases.{country}`` wholesale, so
    these tests pin the invariant that overlays are additive, survive a
    re-certification that does not certify their names, and can never hijack
    default resolution.
    """

    def teardown_method(self):
        get_release_manifest.cache_clear()

    def _recertified_us_payload(self) -> dict:
        """A freshly certified ``data_releases.us`` payload (no overlay).

        This is the shape ``certify_data_release`` writes: it carries only the
        certified release's own datasets and never the overlay.
        """
        return {
            "country_id": "us",
            "policyengine_version": "9.9.9",
            "model_package": {"name": "policyengine-us", "version": "1.999.0"},
            "data_package": {
                "name": "populace-data",
                "version": "0.1.0",
                "repo_id": "policyengine/populace-us",
                "repo_type": "dataset",
                "release_manifest_revision": "populace-us-buildm",
            },
            "default_dataset": "populace_us_2024",
            "datasets": {
                "populace_us_2024": {
                    "path": "populace_us_2024.h5",
                    "repo_id": "policyengine/populace-us",
                    "revision": "populace-us-buildm",
                },
            },
            "region_datasets": {"national": {"path_template": "populace_us_2024.h5"}},
        }

    def _local_area_overlay(self) -> dict:
        return {
            US_LOCAL_AREA_DATASET: {
                "path": "populace_us_2024_acs_local.h5",
                "repo_id": "policyengine/populace-us",
                "revision": US_LOCAL_AREA_RELEASE_ID,
                "sha256": US_LOCAL_AREA_SHA256,
            }
        }

    def test__given_recertified_release__then_overlay_survives(self):
        """The overlay lives outside ``data_releases``, so a re-certified
        payload that never mentions it still resolves it by name."""
        payload = self._recertified_us_payload()
        bundle = {
            "data_releases": {"us": payload},
            "dataset_overlays": {"us": self._local_area_overlay()},
        }

        merged = _apply_dataset_overlays("us", payload, bundle)
        manifest = CountryReleaseManifest.model_validate(merged)

        assert manifest.default_dataset == "populace_us_2024"
        assert US_LOCAL_AREA_DATASET in manifest.datasets
        reference = manifest.datasets[US_LOCAL_AREA_DATASET]
        assert reference.revision == US_LOCAL_AREA_RELEASE_ID
        assert reference.sha256 == US_LOCAL_AREA_SHA256

    def test__given_no_overlays__then_payload_is_returned_unchanged(self):
        payload = self._recertified_us_payload()

        assert _apply_dataset_overlays("us", payload, {"data_releases": {}}) is payload

    def test__given_overlay_shadowing_default__then_raises(self):
        payload = self._recertified_us_payload()
        bundle = {
            "data_releases": {"us": payload},
            "dataset_overlays": {
                "us": {"populace_us_2024": {"path": "other.h5"}},
            },
        }

        try:
            _apply_dataset_overlays("us", payload, bundle)
        except ValueError as error:
            assert "shadows certified datasets: populace_us_2024" in str(error)
        else:
            raise AssertionError("Expected overlay shadowing the default to fail")

    def test__given_overlay_colliding_with_certified_dataset__then_raises(self):
        payload = self._recertified_us_payload()
        payload["datasets"]["demographics"] = {
            "path": "releases/populace-us-buildm/demographics.json",
            "repo_id": "policyengine/populace-us",
            "revision": "populace-us-buildm",
        }
        bundle = {
            "data_releases": {"us": payload},
            "dataset_overlays": {"us": {"demographics": {"path": "other.json"}}},
        }

        try:
            _apply_dataset_overlays("us", payload, bundle)
        except ValueError as error:
            assert "shadows certified datasets: demographics" in str(error)
        else:
            raise AssertionError("Expected overlay colliding with a dataset to fail")
