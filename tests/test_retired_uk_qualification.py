"""The retired UK qualification pipeline stays removed.

``certify-uk-release.yaml`` qualified UK model and data pairs automatically,
kept its receipts on the ``uk-qualification-ledger`` branch and certified a
qualified pair on the basis ``qualified_exact_pair``. It read only the
retired policyengine-uk-data releases, so it never promoted a Microcosm
build. The workflow was removed first; its code, data files and basis
followed. A model that neither the build nor a publisher claim covers is now
certified on a compatibility check (``bundle.py check-compatibility``, basis
``compatibility_checked_exact_pair``).

These tests keep the pipeline from returning and keep what other code still
reads from the same folders. They also keep out the Universal Credit floor
check, with its module, script and benchmarks, that ``certify-build`` ran on
UK builds until Microcosm's UK build check ``uk_universal_credit_coverage``
replaced it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from policyengine.provenance.certification import (
    CertificationError,
    validate_release_manifest,
)
from policyengine.provenance.manifest import (
    CLAIM_BASED_COMPATIBILITY,
    EXACT_PAIR_COMPATIBILITY,
    DataCertification,
    DataReleaseManifest,
    DataReleaseManifestUnavailableError,
    certify_data_release_compatibility,
    get_data_release_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
RETIRED_BASIS = "qualified_exact_pair"
BUILD_MODEL = "2.122.2"
UNCOVERED_MODEL = "2.126.8"
BUILD_CORE = "3.32.13"
RUNTIME_CORE = "3.33.0"
BUILD_ID = "policyengine-uk-data-1.58.0"

REMOVED_MODULES = (
    "policyengine.provenance.qualification",
    "policyengine.provenance.qualification_ledger",
    "policyengine.provenance.replay_probe",
    "policyengine.provenance.uk_candidate",
    "policyengine.provenance.uk_qualification",
    "policyengine.provenance.uk_uc_floor",
)
REMOVED_FILES = (
    ".github/qualification-ledger.sh",
    "scripts/check_uk_candidate.py",
    "scripts/check_uk_uc_floor.py",
    "src/policyengine/data/qualification/replay_policy.md",
    "src/policyengine/data/qualification/uk.json",
    "src/policyengine/data/qualification/uk_budget_critical_inputs.json",
    "src/policyengine/data/qualification/uk_replay_exceptions.json",
    "src/policyengine/data/qualification/uk_review_bounds.json",
    "src/policyengine/data/qualification/uk_uc_floor.json",
    "src/policyengine/data/schemas/vendor/policyengine-scorecard/replay_receipt.v1.json",
    "src/policyengine/data/schemas/vendor/policyengine-scorecard/replay_status.v1.json",
    "src/policyengine/provenance/uk_uc_floor.py",
)
#: Files in the same folders that other code still reads: the schema of the
#: replay request each release sends policyengine-scorecard, the UK Budget
#: reform contract that API v2's simulation service imports, and the receipt
#: module the UK Budget dashboard recomputes certificate digests with.
KEPT_FILES = (
    "src/policyengine/data/schemas/vendor/policyengine-scorecard/qualification_request.v1.json",
    "src/policyengine/provenance/receipt.py",
    "src/policyengine/tax_benefit_models/uk/budget_reform_contract.py",
    "src/policyengine/tax_benefit_models/uk/budget_reform_population.py",
)


@pytest.mark.parametrize("module_name", REMOVED_MODULES)
def test_the_pipeline_modules_are_gone(module_name):
    assert importlib.util.find_spec(module_name) is None


@pytest.mark.parametrize("relative_path", REMOVED_FILES)
def test_the_pipeline_files_are_gone(relative_path):
    assert not (REPO_ROOT / relative_path).exists()


@pytest.mark.parametrize("relative_path", KEPT_FILES)
def test_files_other_code_reads_stay(relative_path):
    assert (REPO_ROOT / relative_path).is_file()


def test_the_runtime_knows_no_qualified_pair_basis():
    retired = {RETIRED_BASIS, f"{RETIRED_BASIS}_local_manifest"}
    assert not retired & CLAIM_BASED_COMPATIBILITY
    assert not retired & EXACT_PAIR_COMPATIBILITY


def _uk_manifest(model_claims=(f"=={BUILD_MODEL}",)) -> DataReleaseManifest:
    return DataReleaseManifest.model_validate(
        {
            "schema_version": 1,
            "data_package": {"name": "policyengine-uk-data", "version": "1.58.0"},
            "compatible_model_packages": [
                {"name": "policyengine-uk", "specifier": specifier}
                for specifier in model_claims
            ],
            "compatible_core_packages": [
                {"name": "policyengine-core", "specifier": f"=={BUILD_CORE}"}
            ],
            "default_datasets": {"national": "enhanced_frs_2024_25"},
            "build": {
                "build_id": BUILD_ID,
                "built_with_core_package": {
                    "name": "policyengine-core",
                    "version": BUILD_CORE,
                },
                "built_with_model_package": {
                    "name": "policyengine-uk",
                    "version": BUILD_MODEL,
                    "data_build_fingerprint": "sha256:build",
                },
            },
            "artifacts": {
                "enhanced_frs_2024_25": {
                    "kind": "microdata",
                    "path": "enhanced_frs_2024_25.h5",
                    "repo_id": "policyengine/policyengine-uk-data-private",
                    "revision": "1.58.0",
                    "sha256": "d" * 64,
                    "size_bytes": 10,
                }
            },
        }
    )


class TestCertification:
    def test_an_uncovered_model_is_refused_with_the_compatibility_check_named(self):
        with pytest.raises(CertificationError) as refusal:
            validate_release_manifest(
                _uk_manifest(),
                "policyengine-uk",
                UNCOVERED_MODEL,
                core_version=BUILD_CORE,
            )

        message = str(refusal.value)
        assert "compatibility check" in message
        assert "qualification" not in message

    def test_a_core_outside_the_build_and_its_claims_is_refused(self):
        with pytest.raises(CertificationError, match="policyengine-core 3.34.0"):
            validate_release_manifest(
                _uk_manifest(model_claims=(f"=={UNCOVERED_MODEL}",)),
                "policyengine-uk",
                UNCOVERED_MODEL,
                core_version="3.34.0",
            )

    def test_the_build_model_and_core_are_certified_on_the_build(self):
        basis, _ = validate_release_manifest(
            _uk_manifest(), "policyengine-uk", BUILD_MODEL, core_version=BUILD_CORE
        )

        assert basis == "built_with_model_package"


def _load_script(monkeypatch, name: str):
    scripts_dir = REPO_ROOT / "scripts"
    monkeypatch.syspath_prepend(str(scripts_dir))
    spec = importlib.util.spec_from_file_location(
        f"{name}_under_test", scripts_dir / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_certify_data_takes_no_qualified_pair_id(monkeypatch, capsys):
    certify_script = _load_script(monkeypatch, "certify_data_release")
    calls = []

    def certify(**kwargs):
        calls.append(kwargs)
        raise SystemExit(0)

    monkeypatch.setattr(certify_script, "certify_data_release", certify)

    with pytest.raises(SystemExit) as stopped:
        certify_script.main(
            [
                "--country",
                "uk",
                "--manifest-uri",
                "hf://policyengine/policyengine-uk-data-private@1.58.0/release_manifest.json",
                "--core-version",
                RUNTIME_CORE,
                "--qualified-pair-id",
                "a" * 64,
            ]
        )

    assert stopped.value.code == 2
    assert "--qualified-pair-id" in capsys.readouterr().err
    assert calls == []


class TestRuntimeRefusesTheRetiredBasis:
    """A bundle that still carries a qualified-pair certificate, such as an
    old candidate branch merged by mistake, fails to load instead of being
    taken as some other basis."""

    def setup_method(self):
        get_data_release_manifest.cache_clear()

    def _load(self, *, remote):
        certificate = DataCertification.model_validate(
            {
                "compatibility_basis": RETIRED_BASIS,
                "certified_for_model_version": UNCOVERED_MODEL,
                "certified_for_core_version": RUNTIME_CORE,
                "data_build_id": BUILD_ID,
                "qualification_pair_id": "a" * 64,
            }
        )
        country_manifest = MagicMock(certification=certificate)
        country_manifest.model_package.name = "policyengine-uk"
        country_manifest.regional_compatibility_basis = None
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
        ):
            return certify_data_release_compatibility(
                "uk",
                runtime_model_version=UNCOVERED_MODEL,
                runtime_core_version=RUNTIME_CORE,
            )

    def test_online(self):
        with pytest.raises(ValueError, match=RETIRED_BASIS):
            self._load(remote=_uk_manifest())

    def test_offline(self):
        with pytest.raises(ValueError, match=RETIRED_BASIS):
            self._load(remote=None)
