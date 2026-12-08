"""Public Microcosm names retain their previous import aliases."""

import runpy
from importlib import import_module
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from policyengine.provenance import dataset_materialization, manifest
from policyengine.provenance.certification import (
    MicrocosmDataProducerCertificationStrategy,
    certification_strategy,
)
from policyengine.provenance.dataset_materialization import (
    MaterializedDataset,
    materialize_dataset,
)
from policyengine.provenance.manifest import (
    get_release_manifest,
    resolve_dataset_reference,
    resolve_managed_dataset_reference,
)
from policyengine.tax_benefit_models.common.model_version import (
    build_runtime_dataset_provenance,
)
from policyengine.utils.hashing import sha256_file


@pytest.mark.parametrize(
    "module_name,current_name,legacy_name",
    [
        (
            "policyengine.tax_benefit_models.be",
            "MicrocosmBelgiumDataset",
            "PopulaceBelgiumDataset",  # compat: populace alias, remove after 6.20.2
        ),
        (
            "policyengine.tax_benefit_models.be.datasets",
            "MicrocosmBelgiumDataset",
            "PopulaceBelgiumDataset",  # compat: populace alias, remove after 6.20.2
        ),
        (
            "policyengine.tax_benefit_models.be.model",
            "MicrocosmBelgiumDataset",
            "PopulaceBelgiumDataset",  # compat: populace alias, remove after 6.20.2
        ),
        (
            "policyengine.provenance.certification",
            "MicrocosmDataProducerCertificationStrategy",
            "PopulaceDataProducerCertificationStrategy",  # compat: populace alias, remove after 6.20.2
        ),
        (
            "policyengine.provenance.certification",
            "MICROCOSM_US_SOURCE_COVERAGE_FILE",
            "POPULACE_US_SOURCE_COVERAGE_FILE",  # compat: populace alias, remove after 6.20.2
        ),
        (
            "policyengine.provenance.certification",
            "MICROCOSM_DATA_PACKAGES",
            "POPULACE_DATA_PACKAGES",  # compat: populace alias, remove after 6.20.2
        ),
        (
            "policyengine.provenance.certification",
            "MICROCOSM_RELEASE_REPOS",
            "POPULACE_RELEASE_REPOS",  # compat: populace alias, remove after 6.20.2
        ),
        (
            "policyengine.tax_benefit_models.us.legacy_spm.registry",
            "MICROCOSM_US_2024_ACS_LOCAL_BUILD_O",
            "POPULACE_US_2024_ACS_LOCAL_BUILD_O",  # compat: populace alias, remove after 6.20.2
        ),
        (
            "policyengine.tax_benefit_models.us.legacy_spm.registry",
            "MICROCOSM_US_2024_ACS_LOCAL_MICROCOSM_1263",
            "POPULACE_US_2024_ACS_LOCAL_MICROCOSM_1263",  # compat: populace alias, remove after 6.20.2
        ),
    ],
)
def test_previous_public_names_resolve_to_current_objects(
    module_name, current_name, legacy_name
):
    module = import_module(module_name)

    assert getattr(module, legacy_name) is getattr(module, current_name)


@pytest.mark.parametrize(
    "country,data_producer",
    [
        ("uk", None),
        ("uk", "populace"),
        ("us", "populace"),
        ("uk", "microcosm"),
        ("us", "microcosm"),
    ],
)
def test_current_certification_strategy_preserves_the_published_producer(
    country, data_producer
):
    strategy = certification_strategy(country, data_producer)

    assert type(strategy) is MicrocosmDataProducerCertificationStrategy
    assert strategy.data_producer == "populace"


@pytest.mark.parametrize(
    "current_name,legacy_name",
    [
        ("microcosm_us_2024", "populace_us_2024"),
        ("microcosm_us_2024_acs_local", "populace_us_2024_acs_local"),
    ],
)
def test_us_dataset_alias_preserves_bundle_provenance(
    monkeypatch, tmp_path, current_name, legacy_name
):
    def verified_file(spec):
        return MaterializedDataset(
            data_package_name=spec.data_package_name,
            repo_type=spec.repo_type,
            revision=spec.revision,
            source_uri=spec.source_uri,
            sha256=spec.sha256,
            path=spec.destination,
        )

    require_certification = Mock()
    monkeypatch.setattr(
        dataset_materialization, "_require_us_data_certification", require_certification
    )
    monkeypatch.setattr(
        dataset_materialization, "_reuse_or_download_bundle_files", verified_file
    )

    source = materialize_dataset("us", current_name, data_dir=tmp_path)
    require_certification.assert_called_once_with()
    existing = materialize_dataset("us", legacy_name, data_dir=tmp_path)

    bundled = get_release_manifest("us")
    bundle_key = bundled.bundled_dataset_key(current_name)
    reference = bundled.datasets[bundle_key]
    assert source == existing
    assert resolve_dataset_reference("us", current_name) == existing.source_uri
    assert resolve_managed_dataset_reference("us", current_name) == existing.source_uri
    assert source.path == str(tmp_path / reference.path)
    assert source.bundle_dataset is not None
    assert source.bundle_dataset.sha256 == reference.sha256
    provenance = build_runtime_dataset_provenance(
        source.source_uri, source.path, source.bundle_dataset
    )
    assert provenance["runtime_dataset"] == Path(reference.path).stem
    assert provenance["runtime_dataset_sha256"] == reference.sha256
    if bundled.default_dataset == bundle_key:
        assert materialize_dataset("us", data_dir=tmp_path) == source


def test_previous_us_selector_resolves_when_bundle_uses_current_key(monkeypatch):
    bundled = get_release_manifest("us")
    legacy = "populace_us_2024"
    current = "microcosm_us_2024"
    reference = bundled.datasets.get(legacy) or bundled.datasets[current]
    updated = bundled.model_copy(
        update={
            "default_dataset": current,
            "datasets": {current: reference},
            "certified_data_artifact": None,
        }
    )
    monkeypatch.setattr(manifest, "get_release_manifest", lambda country: updated)

    assert (
        resolve_managed_dataset_reference("us", legacy) == updated.default_dataset_uri
    )
    assert resolve_dataset_reference("us", legacy) == updated.default_dataset_uri
    assert updated.bundled_dataset_key(legacy) == current
    assert updated.bundled_dataset_key(current) == current


@pytest.mark.parametrize("suffix", ["us_2024", "us_2024_acs_local"])
def test_exact_us_selectors_resolve_to_their_own_artifacts(
    monkeypatch, tmp_path, suffix
):
    bundled = get_release_manifest("us")
    original = bundled.datasets[bundled.bundled_dataset_key(f"microcosm_{suffix}")]
    references = {}
    for spelling in ("populace", "microcosm"):
        relative_path = f"releases/{spelling}/{spelling}.h5"
        path = tmp_path / relative_path
        path.parent.mkdir(parents=True)
        path.write_bytes(spelling.encode())
        references[f"{spelling}_{suffix}"] = original.model_copy(
            update={
                "path": relative_path,
                "sha256": sha256_file(path),
                "metadata_sha256": None,
            }
        )
    bundle = bundled.model_copy(
        update={
            "datasets": references,
            "default_dataset": f"populace_{suffix}",
            "certified_data_artifact": None,
        }
    )
    for module in (manifest, dataset_materialization):
        monkeypatch.setattr(module, "get_release_manifest", lambda country: bundle)
    monkeypatch.setattr(
        dataset_materialization, "_require_us_data_certification", Mock()
    )

    def unexpected_download(*args, **kwargs):
        pytest.fail("Each source artifact is already in the local cache")

    monkeypatch.setattr(dataset_materialization.requests, "get", unexpected_download)
    for selector, reference in references.items():
        source = materialize_dataset("us", selector, data_dir=tmp_path)
        artifact = source.bundle_dataset
        assert artifact is not None
        assert artifact.path == tmp_path / reference.path
        assert artifact.sha256 == reference.sha256
        expected_uri = f"hf://{reference.repo_id}/{reference.path}@{reference.revision}"
        assert source.source_uri == expected_uri
        assert resolve_dataset_reference("us", selector) == expected_uri
        assert resolve_managed_dataset_reference("us", selector) == expected_uri


@pytest.mark.parametrize(
    "current_path,legacy_path,expected_path",
    [
        ("current.h5", None, "current.h5"),
        (None, "legacy.h5", "legacy.h5"),
        ("current.h5", "legacy.h5", "current.h5"),
    ],
)
def test_belgium_example_accepts_both_dataset_environment_names(
    monkeypatch, current_path, legacy_path, expected_path
):
    be = import_module("policyengine.tax_benefit_models.be")
    simulation_module = import_module("policyengine.core.simulation")
    legacy_env_name = (
        "POPULACE_BE_DATASET"  # compat: populace alias, remove after 6.20.2
    )
    for name, value in (
        ("MICROCOSM_BE_DATASET", current_path),
        (legacy_env_name, legacy_path),
    ):
        if value is None:
            monkeypatch.delenv(name, raising=False)
        else:
            monkeypatch.setenv(name, value)
    monkeypatch.setenv("RULESPEC_BE_ROOT", "test-rules")
    dataset_type = Mock()
    model_type = Mock(return_value=SimpleNamespace(version="test-model"))
    output = SimpleNamespace(
        year=2026,
        policy_period=2025,
        data=SimpleNamespace(
            person={
                be.EMPLOYEE_SSC: np.asarray([0.0]),
                be.PIT_BEFORE_WITHHOLDING: np.asarray([0.0]),
            }
        ),
    )
    simulation = Mock(output_dataset=output)
    monkeypatch.setattr(be, "MicrocosmBelgiumDataset", dataset_type)
    monkeypatch.setattr(be, "AxiomBelgiumPilot", model_type)
    monkeypatch.setattr(simulation_module, "Simulation", Mock(return_value=simulation))

    runpy.run_path(
        Path(__file__).resolve().parents[1] / "examples/belgium_axiom_pilot.py"
    )

    assert dataset_type.call_args.kwargs["filepath"] == expected_path
    simulation.run.assert_called_once_with()


def test_belgium_example_names_the_new_variable_when_neither_is_set(monkeypatch):
    for name in (
        "MICROCOSM_BE_DATASET",
        "POPULACE_BE_DATASET",  # compat: populace alias, remove after 6.20.2
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit, match="MICROCOSM_BE_DATASET"):
        runpy.run_path(
            Path(__file__).resolve().parents[1] / "examples/belgium_axiom_pilot.py"
        )
