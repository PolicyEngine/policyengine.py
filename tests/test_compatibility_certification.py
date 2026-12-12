"""Tests for certifying a data build on a compatibility check record.

A record from ``bundle.py check-compatibility`` binds one build (by its
manifest's SHA-256), one model wheel (by PyPI's SHA-256) and one core.
``certify-data`` certifies that exact combination on the basis
``compatibility_checked_exact_pair`` and stores the record beside the bundle;
loading a model accepts the certificate only for that build, model and core.
"""

import importlib.util
import json
import os
import sys
from pathlib import Path
from types import ModuleType
from unittest.mock import MagicMock, patch

import pytest

from policyengine.provenance.certification import (
    CertificationError,
    certify_data_release,
    model_compatibility_basis,
    parse_manifest_uri,
    validate_release_manifest,
)
from policyengine.provenance.compatibility_record import (
    BASIS_COMPATIBILITY_CHECKED,
    CompatibilityRecord,
    bundled_compatibility_records,
    compatibility_records_path,
    matching_compatibility_record,
    read_compatibility_records,
    write_compatibility_records,
)
from policyengine.provenance.manifest import (
    CLAIM_BASED_COMPATIBILITY,
    DataCertification,
    DataReleaseManifest,
    DataReleaseManifestUnavailableError,
    _runtime_core_is_certified,
    certify_data_release_compatibility,
    get_data_release_manifest,
    get_release_manifest,
)

UK_TAG = "microcosm-uk-2024-25-national-20261122T100732Z-b891aa69"
UK_MANIFEST_URI = (
    "hf://dataset/policyengine/populace-uk-private"
    f"@{UK_TAG}/releases/{UK_TAG}/release_manifest.json"
)
UK_DENSE_TAG = "microcosm-uk-2024-25-dense-20261123T075147Z-7081d968"
UK_DENSE_URI = (
    "hf://dataset/policyengine/populace-uk-private"
    f"@{UK_DENSE_TAG}/releases/{UK_DENSE_TAG}/release_manifest.json"
)
BUILD_MODEL = "2.179.2"
TARGET_MODEL = "2.180.0"
CORE = "3.34.10"
OTHER_CORE = "3.35.0"
MANIFEST_SHA256 = "e" * 64
DENSE_MANIFEST_SHA256 = "f" * 64
WHEEL_SHA256 = "d" * 64
WHEEL_URL = (
    "https://files.pythonhosted.org/packages/aa/bb/"
    f"policyengine_uk-{TARGET_MODEL}-py3-none-any.whl"
)


def _manifest_payload(
    *,
    tag: str = UK_TAG,
    built_with: str = BUILD_MODEL,
    model_claims: tuple[str, ...] = (f"=={BUILD_MODEL}",),
    core_claims: tuple[str, ...] = (f"=={CORE}",),
) -> dict:
    return {
        "schema_version": 1,
        "data_package": {"name": "microcosm-data", "version": "0.1.0"},
        "compatible_model_packages": [
            {"name": "policyengine-uk", "specifier": claim} for claim in model_claims
        ],
        "compatible_core_packages": [
            {"name": "policyengine-core", "specifier": claim} for claim in core_claims
        ],
        "default_datasets": {"national": "microcosm_uk_2024_25"},
        "build": {
            "build_id": tag,
            "built_at": "2026-11-22T17:14:41+00:00",
            "built_with_model_package": {
                "name": "policyengine-uk",
                "version": built_with,
            },
            "built_with_core_package": {"name": "policyengine-core", "version": CORE},
        },
        "artifacts": {
            "microcosm_uk_2024_25": {
                "kind": "microdata",
                "path": "microcosm_uk_2024_25.h5",
                "repo_id": "policyengine/populace-uk-private",
                "revision": tag,
                "sha256": "a" * 64,
            },
            "calibration_diagnostics": {
                "kind": "diagnostics",
                "path": "calibration_diagnostics.json",
                "repo_id": "policyengine/populace-uk-private",
                "revision": tag,
                "sha256": "c" * 64,
            },
        },
    }


def _manifest(**kwargs) -> DataReleaseManifest:
    return DataReleaseManifest.model_validate(_manifest_payload(**kwargs))


def _dense_manifest(built_with: str = BUILD_MODEL) -> DataReleaseManifest:
    return DataReleaseManifest.model_validate(
        {
            "schema_version": 1,
            "data_package": {"name": "microcosm-data", "version": "0.1.0"},
            "dataset_role": "non_default_local_area",
            "is_default": False,
            "default_datasets": {},
            "compatible_model_packages": [
                {"name": "policyengine-uk", "specifier": f"=={built_with}"}
            ],
            "compatible_core_packages": [
                {"name": "policyengine-core", "specifier": f"=={CORE}"}
            ],
            "build": {
                "build_id": UK_DENSE_TAG,
                "built_at": "2026-11-23T07:51:47+00:00",
                "built_with_model_package": {
                    "name": "policyengine-uk",
                    "version": built_with,
                },
                "built_with_core_package": {
                    "name": "policyengine-core",
                    "version": CORE,
                },
            },
            "artifacts": {
                "microcosm_uk_2024_25_dense": {
                    "kind": "microdata",
                    "path": "microcosm_uk_2024_25_dense.h5",
                    "repo_id": "policyengine/populace-uk-private",
                    "revision": UK_DENSE_TAG,
                    "sha256": "b" * 64,
                }
            },
        }
    )


def _record(**overrides) -> CompatibilityRecord:
    model_package = {
        "name": "policyengine-uk",
        "version": TARGET_MODEL,
        "wheel_sha256": WHEEL_SHA256,
        "wheel_url": WHEEL_URL,
        **overrides.pop("model_package", {}),
    }
    payload = {
        "country": "uk",
        "manifest_uri": UK_MANIFEST_URI,
        "manifest_sha256": MANIFEST_SHA256,
        "release": None,
        "build": UK_TAG,
        "built_with_model_version": BUILD_MODEL,
        "built_with_core_version": CORE,
        "model_package": model_package,
        "core_version": CORE,
        "policyengine_version": "6.20.5",
        "sample": {
            "method": "sha256_rank_v1",
            "salt": "policyengine-compatibility-sample-v1",
            "size": 2000,
        },
        "headline_variables": ["household_net_income", "income_tax"],
        "artifacts": {
            "microcosm_uk_2024_25": {
                "path": "microcosm_uk_2024_25.h5",
                "revision": UK_TAG,
                "sha256": "a" * 64,
                "year": 2024,
                "households": 20_000,
                "sample_households": 2000,
                "sample_household_ids_sha256": "9" * 64,
                "totals": {"household_net_income": 1.0e9, "income_tax": 1.0e8},
            }
        },
        "never_modelled_columns": [],
        "defaulted_inputs": [],
        "checked_at": "2026-12-03T00:00:00Z",
        **overrides,
    }
    return CompatibilityRecord.model_validate(payload)


def _dense_record(**overrides) -> CompatibilityRecord:
    return _record(
        manifest_uri=UK_DENSE_URI,
        manifest_sha256=DENSE_MANIFEST_SHA256,
        build=UK_DENSE_TAG,
        artifacts={
            "microcosm_uk_2024_25_dense": {
                "path": "microcosm_uk_2024_25_dense.h5",
                "revision": UK_DENSE_TAG,
                "sha256": "b" * 64,
                "year": 2024,
                "households": 400_000,
                "sample_households": 2000,
                "sample_household_ids_sha256": "8" * 64,
                "totals": {"household_net_income": 1.0e9, "income_tax": 1.0e8},
            }
        },
        **overrides,
    )


class TestValidateWithRecord:
    def test__given_record_for_a_newer_model__then_certifies_the_exact_pair(self):
        basis, warnings = validate_release_manifest(
            _manifest(),
            "policyengine-uk",
            TARGET_MODEL,
            core_version=CORE,
            compatibility_record=_record(),
        )

        assert basis == BASIS_COMPATIBILITY_CHECKED
        assert any("compatibility check" in warning for warning in warnings)

    def test__given_publisher_claim_and_record__then_record_basis_replaces_it(self):
        basis, _ = validate_release_manifest(
            _manifest(model_claims=(">=2.179,<3",)),
            "policyengine-uk",
            TARGET_MODEL,
            core_version=CORE,
            compatibility_record=_record(),
        )

        assert basis == BASIS_COMPATIBILITY_CHECKED

    def test__given_core_outside_claims__then_record_covers_it(self):
        basis, _ = validate_release_manifest(
            _manifest(core_claims=("==3.33.0",)),
            "policyengine-uk",
            TARGET_MODEL,
            core_version=CORE,
            compatibility_record=_record(),
        )

        assert basis == BASIS_COMPATIBILITY_CHECKED

    def test__given_other_core__then_refuses(self):
        with pytest.raises(CertificationError, match=OTHER_CORE):
            validate_release_manifest(
                _manifest(),
                "policyengine-uk",
                TARGET_MODEL,
                core_version=OTHER_CORE,
                compatibility_record=_record(),
            )

    def test__given_no_core__then_refuses(self):
        with pytest.raises(CertificationError, match="core_version"):
            validate_release_manifest(
                _manifest(),
                "policyengine-uk",
                TARGET_MODEL,
                compatibility_record=_record(),
            )

    def test__given_record_for_another_model__then_refuses(self):
        with pytest.raises(CertificationError, match="2.181.0"):
            validate_release_manifest(
                _manifest(),
                "policyengine-uk",
                "2.181.0",
                core_version=CORE,
                compatibility_record=_record(),
            )

    def test__given_record_for_the_builds_own_model_and_core__then_refuses(self):
        with pytest.raises(CertificationError, match="built with"):
            validate_release_manifest(
                _manifest(built_with=TARGET_MODEL),
                "policyengine-uk",
                TARGET_MODEL,
                core_version=CORE,
                compatibility_record=_record(),
            )

    def test__given_record_for_the_builds_own_model_on_another_core__then_certifies_the_exact_pair(
        self,
    ):
        basis, warnings = validate_release_manifest(
            _manifest(built_with=TARGET_MODEL),
            "policyengine-uk",
            TARGET_MODEL,
            core_version=OTHER_CORE,
            compatibility_record=_record(
                built_with_model_version=TARGET_MODEL, core_version=OTHER_CORE
            ),
        )

        assert basis == BASIS_COMPATIBILITY_CHECKED
        assert any(
            f"policyengine-core=={OTHER_CORE}" in warning for warning in warnings
        )

    def test__given_regional_record__then_regional_basis_is_the_exact_pair(self):
        basis, warnings = model_compatibility_basis(
            _dense_manifest(),
            "policyengine-uk",
            TARGET_MODEL,
            compatibility_record=_dense_record(),
        )

        assert basis == BASIS_COMPATIBILITY_CHECKED
        assert warnings


def _bundle(tmp_path: Path) -> Path:
    bundle_path = tmp_path / "data" / "bundle" / "manifest.json"
    bundle_path.parent.mkdir(parents=True)
    bundle_path.write_text(
        json.dumps(
            {
                "schema_version": 2,
                "bundle_version": "9.9.9",
                "policyengine_version": "9.9.9",
                "packages": {
                    "policyengine": {"name": "policyengine", "version": "9.9.9"},
                    "policyengine-core": {
                        "name": "policyengine-core",
                        "version": "3.30.0",
                    },
                    "policyengine-uk": {
                        "name": "policyengine-uk",
                        "version": BUILD_MODEL,
                    },
                },
                "extras": {},
                "countries": {"uk": {"model_package": "policyengine-uk"}},
                "data_releases": {},
            }
        )
        + "\n"
    )
    return bundle_path


def _certify(bundle_path: Path, *, manifests=None, wheel_sha256=WHEEL_SHA256, **kwargs):
    manifests = manifests or {
        UK_MANIFEST_URI: (_manifest(), MANIFEST_SHA256),
        UK_DENSE_URI: (_dense_manifest(), DENSE_MANIFEST_SHA256),
    }

    def fetch(uri, token=None):
        manifest, sha256 = manifests[uri]
        return manifest.model_copy(deep=True), sha256, parse_manifest_uri(uri)

    with (
        patch("policyengine.provenance.certification.fetch_release_manifest", fetch),
        patch(
            "policyengine.provenance.certification.require_tagged_layout",
            return_value=None,
        ),
        patch("policyengine.provenance.certification.head_artifact", return_value=True),
        patch(
            "policyengine.provenance.certification.head_release_file",
            return_value=True,
        ),
        patch(
            "policyengine.provenance.certification.head_artifact_reference",
            return_value=True,
        ),
        patch(
            "policyengine.provenance.certification.fetch_pypi_wheel_metadata",
            return_value={"sha256": wheel_sha256, "url": WHEEL_URL},
        ),
        patch(
            "policyengine.provenance.certification.policyengine_version",
            return_value="9.9.9",
        ),
    ):
        return certify_data_release(
            country="uk",
            data_producer="populace",
            manifest_uri=UK_MANIFEST_URI,
            model_version=TARGET_MODEL,
            bundle_path=bundle_path,
            **kwargs,
        )


class TestCertifyWithRecord:
    def test__given_record__then_certifies_exact_pair_and_stores_record(self, tmp_path):
        bundle_path = _bundle(tmp_path)
        record = _record()

        _certify(bundle_path, compatibility_record=record)

        bundle = json.loads(bundle_path.read_text())
        certification = bundle["data_releases"]["uk"]["certification"]
        assert certification["compatibility_basis"] == BASIS_COMPATIBILITY_CHECKED
        assert certification["certified_for_model_version"] == TARGET_MODEL
        assert certification["certified_for_core_version"] == CORE
        assert certification["core_binding"] == "certified"
        assert certification["data_build_id"] == UK_TAG
        assert bundle["packages"]["policyengine-core"]["version"] == CORE
        assert bundle["packages"]["policyengine-uk"]["version"] == TARGET_MODEL
        records_path = tmp_path / "data" / "compatibility" / "uk.json"
        assert records_path == compatibility_records_path(tmp_path / "data", "uk")
        assert read_compatibility_records(records_path, "uk") == [record]

    def test__given_record_for_the_builds_own_model_on_another_core__then_certifies_that_core(
        self, tmp_path
    ):
        bundle_path = _bundle(tmp_path)
        record = _record(built_with_model_version=TARGET_MODEL, core_version=OTHER_CORE)

        _certify(
            bundle_path,
            manifests={
                UK_MANIFEST_URI: (_manifest(built_with=TARGET_MODEL), MANIFEST_SHA256)
            },
            compatibility_record=record,
            core_version=OTHER_CORE,
        )

        bundle = json.loads(bundle_path.read_text())
        certification = bundle["data_releases"]["uk"]["certification"]
        assert certification["compatibility_basis"] == BASIS_COMPATIBILITY_CHECKED
        assert certification["certified_for_model_version"] == TARGET_MODEL
        assert certification["built_with_model_version"] == TARGET_MODEL
        assert certification["certified_for_core_version"] == OTHER_CORE
        assert certification["core_binding"] == "certified"
        assert bundle["packages"]["policyengine-core"]["version"] == OTHER_CORE
        records_path = compatibility_records_path(tmp_path / "data", "uk")
        assert read_compatibility_records(records_path, "uk") == [record]

    def test__given_record_for_the_builds_own_model_and_core__then_certify_data_refuses(
        self, tmp_path
    ):
        with pytest.raises(CertificationError, match="built with"):
            _certify(
                _bundle(tmp_path),
                manifests={
                    UK_MANIFEST_URI: (
                        _manifest(built_with=TARGET_MODEL),
                        MANIFEST_SHA256,
                    )
                },
                compatibility_record=_record(built_with_model_version=TARGET_MODEL),
                core_version=CORE,
            )

    def test__given_record_for_other_manifest_bytes__then_refuses(self, tmp_path):
        with pytest.raises(CertificationError, match="manifest_sha256"):
            _certify(
                _bundle(tmp_path),
                compatibility_record=_record(manifest_sha256="1" * 64),
            )

    def test__given_record_for_other_wheel__then_refuses(self, tmp_path):
        with pytest.raises(CertificationError, match="wheel_sha256"):
            _certify(
                _bundle(tmp_path),
                compatibility_record=_record(),
                wheel_sha256="2" * 64,
            )

    def test__given_record_for_other_build__then_refuses(self, tmp_path):
        with pytest.raises(CertificationError, match="build"):
            _certify(
                _bundle(tmp_path),
                compatibility_record=_record(build="another-build"),
            )

    def test__given_record_as_json__then_reads_it(self, tmp_path):
        bundle_path = _bundle(tmp_path)

        _certify(bundle_path, compatibility_record=_record().model_dump(mode="json"))

        bundle = json.loads(bundle_path.read_text())
        assert (
            bundle["data_releases"]["uk"]["certification"]["compatibility_basis"]
            == BASIS_COMPATIBILITY_CHECKED
        )

    def test__given_certification_without_record__then_removes_stored_records(
        self, tmp_path
    ):
        bundle_path = _bundle(tmp_path)
        records_path = compatibility_records_path(tmp_path / "data", "uk")
        write_compatibility_records(records_path, "uk", [_record()])

        _certify(
            bundle_path,
            manifests={
                UK_MANIFEST_URI: (_manifest(built_with=TARGET_MODEL), MANIFEST_SHA256)
            },
        )

        assert not records_path.exists()

    def test__given_regional_record__then_routes_regions_on_the_exact_pair(
        self, tmp_path
    ):
        bundle_path = _bundle(tmp_path)
        manifests = {
            UK_MANIFEST_URI: (_manifest(built_with=TARGET_MODEL), MANIFEST_SHA256),
            UK_DENSE_URI: (_dense_manifest(), DENSE_MANIFEST_SHA256),
        }
        dense_record = _dense_record()

        _certify(
            bundle_path,
            manifests=manifests,
            regional_manifest_uri=UK_DENSE_URI,
            regional_compatibility_record=dense_record,
        )

        release = json.loads(bundle_path.read_text())["data_releases"]["uk"]
        assert release["certification"]["compatibility_basis"] == (
            "built_with_model_package"
        )
        assert release["certification"]["certified_for_core_version"] == CORE
        assert release["regional_compatibility_basis"] == BASIS_COMPATIBILITY_CHECKED
        assert "regional_certification" not in release
        assert read_compatibility_records(
            compatibility_records_path(tmp_path / "data", "uk"), "uk"
        ) == [dense_record]

    def test__given_regional_record_and_accepted_mismatch__then_refuses(self, tmp_path):
        with pytest.raises(CertificationError, match="mismatch"):
            _certify(
                _bundle(tmp_path),
                manifests={
                    UK_MANIFEST_URI: (
                        _manifest(built_with=TARGET_MODEL),
                        MANIFEST_SHA256,
                    ),
                    UK_DENSE_URI: (_dense_manifest(), DENSE_MANIFEST_SHA256),
                },
                regional_manifest_uri=UK_DENSE_URI,
                regional_compatibility_record=_dense_record(),
                regional_model_mismatch_reason="reviewed",
            )

    def test__given_regional_record_without_regional_release__then_refuses(
        self, tmp_path
    ):
        with pytest.raises(CertificationError, match="regional"):
            _certify(
                _bundle(tmp_path),
                regional_compatibility_record=_dense_record(),
            )

    def test__given_regional_record_for_other_bytes__then_refuses(self, tmp_path):
        with pytest.raises(CertificationError, match="manifest_sha256"):
            _certify(
                _bundle(tmp_path),
                manifests={
                    UK_MANIFEST_URI: (
                        _manifest(built_with=TARGET_MODEL),
                        MANIFEST_SHA256,
                    ),
                    UK_DENSE_URI: (_dense_manifest(), "3" * 64),
                },
                regional_manifest_uri=UK_DENSE_URI,
                regional_compatibility_record=_dense_record(),
            )


def _certificate(**overrides) -> DataCertification:
    return DataCertification(
        **{
            "compatibility_basis": BASIS_COMPATIBILITY_CHECKED,
            "certified_for_model_version": TARGET_MODEL,
            "certified_for_core_version": CORE,
            "core_binding": "certified",
            "data_build_id": UK_TAG,
            "built_with_model_version": BUILD_MODEL,
            **overrides,
        }
    )


class TestRuntimeAcceptance:
    def setup_method(self):
        get_data_release_manifest.cache_clear()

    def _remote(self, source_sha256=MANIFEST_SHA256, **kwargs) -> DataReleaseManifest:
        remote = _manifest(**kwargs)
        remote.source_sha256 = source_sha256
        return remote

    def _load(
        self,
        certificate,
        *,
        remote=None,
        records=(),
        runtime_model=TARGET_MODEL,
        core=CORE,
        wheel_sha256=WHEEL_SHA256,
        regional_basis=None,
        regional_sha256=None,
    ):
        country_manifest = MagicMock(certification=certificate)
        country_manifest.model_package.name = "policyengine-uk"
        country_manifest.model_package.sha256 = wheel_sha256
        country_manifest.regional_compatibility_basis = regional_basis
        country_manifest.regional_source_manifest_sha256 = regional_sha256
        if remote is None:
            data_patch = patch(
                "policyengine.provenance.manifest.get_data_release_manifest",
                side_effect=DataReleaseManifestUnavailableError("private"),
            )
        else:
            data_patch = patch(
                "policyengine.provenance.manifest.get_data_release_manifest",
                return_value=remote,
            )
        with (
            patch(
                "policyengine.provenance.manifest.get_release_manifest",
                return_value=country_manifest,
            ),
            data_patch,
            patch(
                "policyengine.provenance.manifest.bundled_compatibility_records",
                return_value=list(records),
            ),
        ):
            return certify_data_release_compatibility(
                "uk",
                runtime_model_version=runtime_model,
                runtime_core_version=core,
            )

    def test__given_matching_record__then_accepts_the_certificate(self):
        certificate = self._load(
            _certificate(), remote=self._remote(), records=[_record()]
        )

        assert certificate.compatibility_basis == BASIS_COMPATIBILITY_CHECKED

    @pytest.mark.parametrize(
        ("installed", "accepted"), [(CORE, True), (OTHER_CORE, False)]
    )
    def test__given_no_runtime_core__then_checks_the_installed_core(
        self, installed, accepted
    ):
        """A model load passes no core, so the certificate must name the
        installed policyengine-core."""
        with patch("importlib.metadata.version", return_value=installed) as version:
            if accepted:
                certificate = self._load(
                    _certificate(),
                    remote=self._remote(),
                    records=[_record()],
                    core=None,
                )
                assert certificate.compatibility_basis == BASIS_COMPATIBILITY_CHECKED
            else:
                with pytest.raises(ValueError, match="not certified"):
                    self._load(
                        _certificate(),
                        remote=self._remote(),
                        records=[_record()],
                        core=None,
                    )
        version.assert_called_with("policyengine-core")

    @pytest.mark.parametrize("online", [True, False])
    def test__given_publisher_claim_certificate_and_another_core__then_loads(
        self, online
    ):
        """Only an exact pair holds for one core: a certificate on a publisher
        claim that names a core still loads while another core runs."""
        certificate = DataCertification(
            compatibility_basis="legacy_compatible_model_package",
            certified_for_model_version=TARGET_MODEL,
            certified_for_core_version=CORE,
            data_build_id=UK_TAG,
        )
        remote = self._remote(model_claims=(f"=={TARGET_MODEL}",)) if online else None

        loaded = self._load(certificate, remote=remote, core=OTHER_CORE)

        assert loaded.compatibility_basis == "legacy_compatible_model_package"

    def test__given_no_record__then_refuses(self):
        with pytest.raises(ValueError, match="not certified"):
            self._load(_certificate(), remote=self._remote(), records=[])

    def test__given_other_model__then_refuses(self):
        with pytest.raises(ValueError, match="not certified"):
            self._load(
                _certificate(),
                remote=self._remote(),
                records=[_record()],
                runtime_model="2.180.1",
            )

    def test__given_other_core__then_refuses(self):
        with pytest.raises(ValueError, match="not certified"):
            self._load(
                _certificate(),
                remote=self._remote(),
                records=[_record()],
                core=OTHER_CORE,
            )

    def test__given_other_manifest_bytes__then_refuses(self):
        with pytest.raises(ValueError, match="not certified"):
            self._load(
                _certificate(),
                remote=self._remote(source_sha256="4" * 64),
                records=[_record()],
            )

    def test__given_other_wheel__then_refuses(self):
        with pytest.raises(ValueError, match="not certified"):
            self._load(
                _certificate(),
                remote=self._remote(),
                records=[_record()],
                wheel_sha256="5" * 64,
            )

    def test__given_publisher_claim__then_does_not_replace_a_missing_record(self):
        with pytest.raises(ValueError, match="not certified"):
            self._load(
                _certificate(),
                remote=self._remote(model_claims=(">=2.179,<3",)),
                records=[],
            )

    def test__given_manifest_unavailable_and_matching_record__then_accepts(self):
        certificate = self._load(_certificate(), records=[_record()])

        assert certificate.compatibility_basis == BASIS_COMPATIBILITY_CHECKED

    def test__given_manifest_unavailable_and_no_record__then_unverified(self):
        certificate = self._load(_certificate(), records=[])

        assert certificate.compatibility_basis == (
            "unverified_data_release_manifest_unavailable"
        )

    def test__given_regional_record__then_accepts(self):
        certificate = self._load(
            _certificate(
                compatibility_basis="built_with_model_package",
                built_with_model_version=TARGET_MODEL,
            ),
            remote=self._remote(built_with=TARGET_MODEL),
            records=[_dense_record()],
            regional_basis=BASIS_COMPATIBILITY_CHECKED,
            regional_sha256=DENSE_MANIFEST_SHA256,
        )

        assert certificate.compatibility_basis == "exact_build_model_version"

    def test__given_regional_basis_without_record__then_refuses(self):
        with pytest.raises(ValueError, match="regional"):
            self._load(
                _certificate(
                    compatibility_basis="built_with_model_package",
                    built_with_model_version=TARGET_MODEL,
                ),
                remote=self._remote(built_with=TARGET_MODEL),
                records=[],
                regional_basis=BASIS_COMPATIBILITY_CHECKED,
                regional_sha256=DENSE_MANIFEST_SHA256,
            )

    @pytest.mark.parametrize("online", [True, False])
    def test__given_regional_record_under_another_installed_core__then_refuses(
        self, online
    ):
        """The national build's own basis makes no claim about the core, but
        the regional release's record holds only for the core it ran."""

        with pytest.raises(ValueError, match="regional"):
            self._load(
                _certificate(
                    compatibility_basis="built_with_model_package",
                    built_with_model_version=TARGET_MODEL,
                ),
                remote=self._remote(built_with=TARGET_MODEL) if online else None,
                records=[_dense_record()],
                core=OTHER_CORE,
                regional_basis=BASIS_COMPATIBILITY_CHECKED,
                regional_sha256=DENSE_MANIFEST_SHA256,
            )

    def test__exact_pair_names_its_core(self):
        assert BASIS_COMPATIBILITY_CHECKED in CLAIM_BASED_COMPATIBILITY
        assert f"{BASIS_COMPATIBILITY_CHECKED}_local_manifest" in (
            CLAIM_BASED_COMPATIBILITY
        )
        assert _runtime_core_is_certified(_certificate(), CORE)
        assert not _runtime_core_is_certified(_certificate(), OTHER_CORE)


def test_committed_certificates_on_the_record_basis_have_records():
    """Every committed certificate resting on a check names a stored record."""

    for country in ("uk", "us"):
        records = bundled_compatibility_records(country)
        release = get_release_manifest(country)
        certificate = release.certification
        if (
            certificate is not None
            and certificate.compatibility_basis == BASIS_COMPATIBILITY_CHECKED
        ):
            assert (
                matching_compatibility_record(
                    records,
                    country=country,
                    build=certificate.data_build_id,
                    model_package=release.model_package.name,
                    model_version=certificate.certified_for_model_version,
                    wheel_sha256=release.model_package.sha256,
                    core_version=certificate.certified_for_core_version,
                )
                is not None
            ), f"{country}: no stored compatibility record for the certificate"
        if release.regional_compatibility_basis == BASIS_COMPATIBILITY_CHECKED:
            assert certificate is not None
            assert (
                matching_compatibility_record(
                    records,
                    country=country,
                    manifest_sha256=release.regional_source_manifest_sha256,
                    model_package=release.model_package.name,
                    model_version=certificate.certified_for_model_version,
                    wheel_sha256=release.model_package.sha256,
                    core_version=certificate.certified_for_core_version,
                )
                is not None
            ), f"{country}: no stored compatibility record for the regional release"


def _load_script(monkeypatch, name: str):
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    monkeypatch.syspath_prepend(str(scripts_dir))
    spec = importlib.util.spec_from_file_location(
        f"{name}_under_test", scripts_dir / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class TestScripts:
    @pytest.mark.parametrize("skip_setting", [None, "0"])
    def test__given_check_compatibility__then_runs_the_check_and_writes_record(
        self, monkeypatch, tmp_path, skip_setting
    ):
        bundle_script = _load_script(monkeypatch, "bundle")
        skip_key = "POLICYENGINE_SKIP_COUNTRY_IMPORTS"
        monkeypatch.setenv(skip_key, "0")
        if skip_setting is None:
            monkeypatch.delenv(skip_key)
        command_setting = "1" if skip_setting is None else skip_setting
        calls = []

        def check(**kwargs):
            assert os.environ[skip_key] == command_setting
            calls.append(kwargs)
            return _record()

        monkeypatch.setattr(
            "policyengine.provenance.compatibility_check.check_build_compatibility",
            check,
        )
        output = tmp_path / "record.json"

        assert (
            bundle_script.main(
                [
                    "check-compatibility",
                    "--country",
                    "uk",
                    "--manifest-uri",
                    UK_MANIFEST_URI,
                    "--model-version",
                    TARGET_MODEL,
                    "--core-version",
                    CORE,
                    "--work-dir",
                    str(tmp_path / "work"),
                    "--output",
                    str(output),
                ]
            )
            == 0
        )

        assert os.environ.get(skip_key) == skip_setting
        (call,) = calls
        assert call["country"] == "uk"
        assert call["manifest_uri"] == UK_MANIFEST_URI
        assert call["model_version"] == TARGET_MODEL
        assert call["core_version"] == CORE
        assert call["work_dir"] == tmp_path / "work"
        assert CompatibilityRecord.model_validate_json(output.read_text()) == (
            _record()
        )

    @pytest.mark.parametrize("skip_setting", [None, "0"])
    def test__given_check_compatibility_failure__then_restores_country_imports(
        self, monkeypatch, tmp_path, skip_setting
    ):
        from policyengine.provenance import compatibility_check

        skip_key = "POLICYENGINE_SKIP_COUNTRY_IMPORTS"
        monkeypatch.setenv(skip_key, "0")
        if skip_setting is None:
            monkeypatch.delenv(skip_key)
        bundle_script = _load_script(monkeypatch, "bundle")
        skip_values = []

        def check(**kwargs):
            skip_values.append(os.environ[skip_key])
            raise compatibility_check.CompatibilityCheckError("synthetic refusal")

        monkeypatch.setattr(compatibility_check, "check_build_compatibility", check)

        assert (
            bundle_script.main(
                [
                    "check-compatibility",
                    "--country",
                    "uk",
                    "--manifest-uri",
                    UK_MANIFEST_URI,
                    "--model-version",
                    TARGET_MODEL,
                    "--work-dir",
                    str(tmp_path / "work"),
                    "--output",
                    str(tmp_path / "record.json"),
                ]
            )
            == 1
        )

        assert skip_values == ["1" if skip_setting is None else skip_setting]
        assert os.environ.get(skip_key) == skip_setting
        assert not (tmp_path / "record.json").exists()

    def test__given_certify_data_records__then_forwards_them(self, monkeypatch):
        bundle_script = _load_script(monkeypatch, "bundle")
        captured: dict[str, list[str]] = {}
        fake = ModuleType("certify_data_release")

        def fake_main(argv):
            captured["argv"] = argv
            return 0

        fake.main = fake_main
        monkeypatch.setitem(sys.modules, "certify_data_release", fake)

        assert (
            bundle_script.main(
                [
                    "certify-data",
                    "--country",
                    "uk",
                    "--manifest-uri",
                    UK_MANIFEST_URI,
                    "--compatibility-record",
                    "national.json",
                    "--regional-manifest-uri",
                    UK_DENSE_URI,
                    "--regional-compatibility-record",
                    "dense.json",
                ]
            )
            == 0
        )

        argv = captured["argv"]
        assert argv[argv.index("--compatibility-record") + 1] == "national.json"
        assert argv[argv.index("--regional-compatibility-record") + 1] == "dense.json"

    def test__given_record_files__then_certifier_reads_them(
        self, monkeypatch, tmp_path
    ):
        certify_script = _load_script(monkeypatch, "certify_data_release")
        national = tmp_path / "national.json"
        national.write_text(_record().model_dump_json())
        dense = tmp_path / "dense.json"
        dense.write_text(_dense_record().model_dump_json())
        calls = []

        def certify(**kwargs):
            calls.append(kwargs)
            raise SystemExit(0)

        monkeypatch.setattr(certify_script, "certify_data_release", certify)

        with pytest.raises(SystemExit):
            certify_script.main(
                [
                    "--country",
                    "uk",
                    "--manifest-uri",
                    UK_MANIFEST_URI,
                    "--compatibility-record",
                    str(national),
                    "--regional-manifest-uri",
                    UK_DENSE_URI,
                    "--regional-compatibility-record",
                    str(dense),
                ]
            )

        (call,) = calls
        assert call["compatibility_record"] == _record()
        assert call["regional_compatibility_record"] == _dense_record()

    def test__given_strict_tro_on_record_basis__then_revalidates_with_the_record(
        self, monkeypatch
    ):
        generator = _load_script(monkeypatch, "generate_trace_tros")
        captured = {}

        class Stop(Exception):
            pass

        def validate(*args, **kwargs):
            captured.update(kwargs)
            raise Stop

        monkeypatch.setattr(generator, "validate_release_manifest", validate)
        monkeypatch.setattr(
            generator, "bundled_compatibility_records", lambda country: [_record()]
        )
        country = MagicMock()
        country.country_id = "uk"
        country.data_package.release_manifest_revision = UK_TAG
        country.model_package.name = "policyengine-uk"
        country.model_package.version = TARGET_MODEL
        country.model_package.sha256 = WHEEL_SHA256
        country.model_package.wheel_url = WHEEL_URL
        country.certification = _certificate()
        data = _manifest()
        data.source_sha256 = MANIFEST_SHA256

        with pytest.raises(Stop):
            generator._validate_reviewed_inputs(country, data, Path("unused.jsonld"))

        assert captured["core_version"] == CORE
        assert captured["compatibility_record"] == _record()
