"""Keep managed US data strict while supporting explicit local experiments.

The constructor tests use inert stubs and byte fixtures, not population data.
"""

import hashlib
import importlib
import os
import subprocess
import sys
import textwrap
from contextlib import nullcontext
from importlib import metadata
from types import SimpleNamespace

import h5py
import pytest

import policyengine.provenance.dataset_materialization as materialization
import policyengine.tax_benefit_models.common.model_version as common
from policyengine.provenance import loaded
from policyengine.provenance.manifest import (
    DataReleaseManifestUnavailableError,
    get_release_manifest,
)

us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
us_datasets = importlib.import_module("policyengine.tax_benefit_models.us.datasets")


def refuse_certification(*args, **kwargs):
    raise ValueError("test incompatible bundled data")


def test_package_import_is_offline_with_an_out_of_range_us_version():
    script = textwrap.dedent(
        """
        import sys
        from importlib import metadata
        from importlib.util import find_spec

        assert find_spec("policyengine_us") is not None
        installed_version = metadata.version

        def mock_version(name):
            return "2.3.0" if name == "policyengine-us" else installed_version(name)

        metadata.version = mock_version
        attempts = []

        def guard(event, args):
            if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname"}:
                attempts.append(event)
                raise OSError("network blocked")

        sys.addaudithook(guard)
        import policyengine

        assert attempts == [], attempts
        assert "policyengine_us" not in sys.modules
        assert "policyengine_uk" not in sys.modules
        assert {"us", "uk"} <= set(dir(policyengine))
        assert policyengine.__version__ == installed_version("policyengine")
        """
    )
    env = os.environ.copy()
    env.pop("POLICYENGINE_SKIP_COUNTRY_IMPORTS", None)
    env.pop("PYTHONPATH", None)
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("allow_unmanaged", [False, True])
@pytest.mark.parametrize("selection", [None, "name", "uri"])
def test_managed_selection_certifies_before_cache_or_download(
    monkeypatch, selection, allow_unmanaged
):
    manifest = get_release_manifest("us")
    selected = {"name": manifest.default_dataset, "uri": manifest.default_dataset_uri}
    monkeypatch.setattr(
        materialization, "_require_us_data_certification", refuse_certification
    )
    reuse = []
    monkeypatch.setattr(
        materialization, "_reuse_or_download_bundle_files", lambda *a: reuse.append(a)
    )

    with pytest.raises(ValueError, match="incompatible bundled data"):
        materialization.materialize_dataset(
            "us", selected.get(selection), allow_unmanaged=allow_unmanaged
        )

    assert reuse == []


def test_remote_unmanaged_source_keeps_certification(monkeypatch):
    monkeypatch.setattr(
        materialization, "_require_us_data_certification", refuse_certification
    )
    with pytest.raises(ValueError, match="incompatible bundled data"):
        materialization.materialize_dataset(
            "us", "hf://example/other/fixture.h5@revision", allow_unmanaged=True
        )


def test_unlisted_name_certifies_before_resolving_remote_data(monkeypatch):
    monkeypatch.setattr(
        materialization, "_require_us_data_certification", refuse_certification
    )
    monkeypatch.setattr(
        materialization,
        "resolve_managed_dataset_reference",
        lambda *args, **kwargs: pytest.fail("Resolved a name before certification"),
    )
    with pytest.raises(ValueError, match="incompatible bundled data"):
        materialization.materialize_dataset("us", "unlisted", allow_unmanaged=True)


def test_local_source_requires_opt_in_and_avoids_unused_bundle(monkeypatch, tmp_path):
    path = tmp_path / "inert-local-fixture.bin"
    path.write_bytes(b"test source plumbing only")
    monkeypatch.setattr(
        materialization, "_require_us_data_certification", refuse_certification
    )
    with pytest.raises(ValueError, match="allow_unmanaged"):
        materialization.materialize_dataset("us", str(path))

    source = materialization.materialize_dataset("us", str(path), allow_unmanaged=True)
    assert source.path == str(path)
    assert source.bundle_dataset is None


@pytest.mark.parametrize(
    "name",
    [
        "create_datasets",
        "load_datasets",
        "load_managed_long_term_datasets",
        "ensure_datasets",
    ],
)
def test_year_helpers_certify_before_cached_data(monkeypatch, name):
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "require_data_certification",
        refuse_certification,
    )
    with pytest.raises(ValueError, match="incompatible bundled data"):
        getattr(us_datasets, name)(years=[2017])


@pytest.mark.parametrize("entry", ["run", "load", "release_bundle"])
def test_managed_simulation_and_cached_output_keep_guard(monkeypatch, entry):
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "require_data_certification",
        refuse_certification,
    )
    with pytest.raises(ValueError, match="incompatible bundled data"):
        if entry == "release_bundle":
            us_model.us_latest.release_bundle
        else:
            getattr(us_model.us_latest, entry)(None)


def test_managed_in_memory_output_rechecks_certification(monkeypatch):
    from policyengine.core import Simulation
    from policyengine.core.simulation import _cache

    simulation = Simulation(tax_benefit_model_version=us_model.us_latest)
    monkeypatch.setattr(_cache, "get", lambda key: simulation.model_copy())
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "require_data_certification",
        refuse_certification,
    )
    with pytest.raises(ValueError, match="incompatible bundled data"):
        simulation.ensure()


def test_managed_use_refuses_unverified_offline_fallback(monkeypatch):
    from policyengine.provenance import manifest

    def offline(country):
        raise DataReleaseManifestUnavailableError("test offline manifest")

    monkeypatch.setattr(manifest, "get_data_release_manifest", offline)
    monkeypatch.setattr(metadata, "version", lambda name: "2.3.0")
    monkeypatch.setattr(loaded, "loaded_versions", lambda: {"policyengine-us": "2.3.0"})
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "_get_runtime_data_build_metadata",
        lambda self: {},
    )
    model = us_model.PolicyEngineUSLatest.model_construct(data_certification=None)

    with pytest.raises(ValueError, match="Cannot certify the bundled US data"):
        _ = model.release_bundle
    assert model.data_certification is None


def test_only_us_defers_the_initial_certification(monkeypatch):
    cls = us_model.PolicyEngineUSLatest
    monkeypatch.setattr(
        common, "certify_data_release_compatibility", refuse_certification
    )
    monkeypatch.setattr(cls, "_load_region_registry", lambda self: None)
    monkeypatch.setattr(cls, "_load_system", lambda self: None)
    for name in ("_populate_entities", "_populate_variables", "_populate_parameters"):
        monkeypatch.setattr(cls, name, lambda *args: None)

    model = cls()
    assert model.data_certification is None
    assert cls.defer_data_certification is True
    assert common.MicrosimulationModelVersion.defer_data_certification is False


def test_uk_initialization_keeps_eager_certification(monkeypatch):
    pytest.importorskip("policyengine_uk")
    uk_model = importlib.import_module("policyengine.tax_benefit_models.uk.model")
    monkeypatch.setattr(
        common, "certify_data_release_compatibility", refuse_certification
    )
    with pytest.raises(ValueError, match="incompatible bundled data"):
        uk_model.PolicyEngineUKLatest()


def local_factory_fixture(monkeypatch, tmp_path, *, mutate=False, suffix=".bin"):
    """Return an explicit local source and a constructor that never loads it."""
    import policyengine_us

    path = tmp_path / f"inert-local-fixture{suffix}"
    path.write_bytes(b"test source plumbing only")
    sim = SimpleNamespace(spm_config={})

    def constructor(**kwargs):
        assert kwargs["dataset"] == str(path)
        if mutate:
            path.write_bytes(b"different fixture bytes")
        return sim

    monkeypatch.setattr(policyengine_us, "Microsimulation", constructor)
    monkeypatch.setattr(us_model, "resolve_spm_selection", lambda spm: {})
    monkeypatch.setattr(
        us_model, "apply_legacy_input_renames_to_microsimulation", lambda sim: {}
    )
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "require_data_certification",
        refuse_certification,
    )
    return path, sim


def test_local_factory_records_actual_runtime_without_certificate(
    monkeypatch, tmp_path
):
    path, expected = local_factory_fixture(monkeypatch, tmp_path)
    sim = us_model.managed_microsimulation(dataset=str(path), allow_unmanaged=True)
    receipt = sim.policyengine_bundle

    assert sim is expected
    assert receipt["compatibility_basis"] == "unverified_explicit_local_unmanaged"
    assert receipt["certified_by"] is None
    assert receipt["country_id"] == "us"
    assert receipt["runtime_packages"] == {
        name: metadata.version(name)
        for name in (
            "policyengine",
            "policyengine-us",
            "policyengine-core",
            "spm-calculator",
        )
    }
    assert (
        receipt["runtime_dataset_sha256"]
        == hashlib.sha256(path.read_bytes()).hexdigest()
    )
    assert not any(key.startswith("certified_data") for key in receipt)


def test_local_factory_refuses_directory_before_construction(monkeypatch, tmp_path):
    import policyengine_us

    def unexpected_constructor(**kwargs):
        pytest.fail("An explicit directory reached the country constructor")

    monkeypatch.setattr(policyengine_us, "Microsimulation", unexpected_constructor)
    with pytest.raises(ValueError, match="Explicit local US dataset must be a file"):
        us_model.managed_microsimulation(dataset=str(tmp_path), allow_unmanaged=True)


def test_local_factory_refuses_source_changes_during_construction(
    monkeypatch, tmp_path
):
    path, _ = local_factory_fixture(monkeypatch, tmp_path, mutate=True)
    with pytest.raises(ValueError, match="changed during construction"):
        us_model.managed_microsimulation(dataset=str(path), allow_unmanaged=True)


def test_local_provenance_refuses_installed_loaded_drift(monkeypatch, tmp_path):
    path = tmp_path / "inert-local-fixture.bin"
    path.write_bytes(b"fixture")
    original = loaded.loaded_versions()
    monkeypatch.setattr(
        loaded, "loaded_versions", lambda: {**original, "policyengine-us": "changed"}
    )
    source = materialization.DatasetSource(source_uri=str(path), path=str(path))
    with pytest.raises(ValueError, match="changed after import"):
        us_model._unmanaged_local_runtime_provenance(source)


@pytest.mark.parametrize("period", [True, 2017, "2017-01", "２０17", "0000", "2017:2"])
def test_native_clock_requires_one_canonical_annual_period(period):
    with pytest.raises(ValueError, match="four-digit annual period"):
        us_model.managed_microsimulation(native_input_period=period)


@pytest.mark.parametrize(
    "source", [None, "populace_us_2024", "hf://example/fixture.h5@v1"]
)
def test_native_clock_rejects_managed_and_remote_sources(source):
    with pytest.raises(ValueError, match="explicit local unmanaged file"):
        us_model.managed_microsimulation(
            dataset=source, allow_unmanaged=True, native_input_period="2017"
        )


def test_native_clock_requires_existing_local_opt_in(tmp_path):
    path = tmp_path / "fixture.bin"
    with pytest.raises(ValueError, match="explicit local unmanaged file"):
        us_model.managed_microsimulation(
            dataset=str(path), allow_unmanaged=True, native_input_period="2017"
        )
    path.write_bytes(b"fixture")
    with pytest.raises(ValueError, match="explicit local unmanaged file"):
        us_model.managed_microsimulation(dataset=str(path), native_input_period="2017")


@pytest.mark.parametrize(
    "options",
    [
        {"dataset_end_year": 2017},
        {"scoping_strategy": object()},
        {"default_input_period": "2015"},
        {"default_calculation_period": "2015"},
    ],
)
def test_native_clock_rejects_projection_scoping_and_conflicting_defaults(
    tmp_path, options
):
    path = tmp_path / "fixture.bin"
    path.write_bytes(b"fixture")
    with pytest.raises(ValueError, match="cannot project or scope|must match"):
        us_model.managed_microsimulation(
            dataset=str(path),
            allow_unmanaged=True,
            native_input_period="2017",
            **options,
        )


def test_native_descriptor_reaches_first_constructor_with_declared_clock(
    monkeypatch, tmp_path
):
    import policyengine_us
    from policyengine_core.data import Dataset as CoreDataset

    path, expected = local_factory_fixture(monkeypatch, tmp_path, suffix=".h5")
    arrays = {
        "annual_lookback_fixture": {"2015": SimpleNamespace(shape=(1,))},
        "monthly_fixture": {"2017-01": SimpleNamespace(shape=(1,))},
    }
    descriptor = SimpleNamespace(
        data_format=CoreDataset.TIME_PERIOD_ARRAYS,
        time_period="2015",
        load=lambda: nullcontext(arrays),
    )
    monkeypatch.setattr(CoreDataset, "from_file", lambda path: descriptor)
    calls = []

    def constructor(**kwargs):
        calls.append(kwargs)
        assert kwargs["dataset"] is descriptor
        assert descriptor.time_period == "2017"
        assert kwargs["default_input_period"] == "2017"
        assert kwargs["default_calculation_period"] == "2017"
        return expected

    monkeypatch.setattr(policyengine_us, "Microsimulation", constructor)
    sim = us_model.managed_microsimulation(
        dataset=str(path), allow_unmanaged=True, native_input_period="2017"
    )
    assert len(calls) == 1
    assert sim.policyengine_bundle["native_input_period"] == "2017"
    assert list(arrays["annual_lookback_fixture"]) == ["2015"]
    assert list(arrays["monthly_fixture"]) == ["2017-01"]


def test_native_clock_preserves_periods_in_real_us_constructor(monkeypatch, tmp_path):
    from policyengine_core.periods import period

    path = tmp_path / "native-input.h5"
    with h5py.File(path, "w") as file:
        file.create_dataset("person_id/2017", data=[1])
        for entity in us_model.US_GROUP_ENTITIES:
            file.create_dataset(f"{entity}_id/2017", data=[1])
            file.create_dataset(f"person_{entity}_id/2017", data=[1])
        file.create_dataset("age/2015", data=[20])
        file.create_dataset("monthly_age/2017-01", data=[22])

    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "require_data_certification",
        refuse_certification,
    )
    sim = us_model.managed_microsimulation(
        dataset=str(path), allow_unmanaged=True, native_input_period="2017"
    )

    assert sim.dataset.time_period == "2017"
    assert sim.default_input_period == "2017"
    assert sim.default_calculation_period == "2017"
    assert sim.get_holder("age").get_known_periods() == [period("2015")]
    assert sim.get_holder("monthly_age").get_known_periods() == [period("2017-01")]
    assert sim.get_holder("age").get_array(period("2015")).tolist() == [20]
    assert sim.get_holder("monthly_age").get_array(period("2017-01")).tolist() == [22]
    assert sim.policyengine_bundle["certified_by"] is None


@pytest.mark.parametrize(
    "data_format, arrays, message",
    [
        ("arrays", {}, "TIME_PERIOD_ARRAYS"),
        ("time_period_arrays", {}, "cannot be empty"),
        ("time_period_arrays", {"fixture": {}}, "period arrays"),
        (
            "time_period_arrays",
            {"fixture": {"2017": SimpleNamespace(shape=())}},
            "must be a vector",
        ),
        (
            "time_period_arrays",
            {"fixture": {"year:2017:2": SimpleNamespace(shape=(1,))}},
            "Unsupported native input period",
        ),
    ],
)
def test_native_descriptor_rejects_other_layouts(
    monkeypatch, data_format, arrays, message
):
    from policyengine_core.data import Dataset as CoreDataset

    descriptor = SimpleNamespace(
        data_format=data_format, time_period="2015", load=lambda: nullcontext(arrays)
    )
    monkeypatch.setattr(CoreDataset, "from_file", lambda path: descriptor)
    with pytest.raises(ValueError, match=message):
        us_model._native_local_dataset(SimpleNamespace(path="inert-fixture.h5"), "2017")
    assert descriptor.time_period == "2015"


@pytest.mark.parametrize("cached_certification", [None, "old_test_certificate"])
def test_trace_export_requires_current_certification_before_builder(
    monkeypatch, cached_certification
):
    """A cached or absent certificate cannot substitute for runtime validation."""
    from policyengine.core.tax_benefit_model_version import TaxBenefitModelVersion

    model = us_model.PolicyEngineUSLatest.model_construct(
        data_certification=cached_certification
    )
    calls = []

    def refuse(self):
        calls.append("certification")
        raise ValueError("test incompatible current runtime")

    def unexpected_builder(self):
        pytest.fail("An uncertified export reached the bundle TRACE builder")

    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest, "require_data_certification", refuse
    )
    monkeypatch.setattr(
        TaxBenefitModelVersion, "trace_tro", property(unexpected_builder)
    )
    with pytest.raises(ValueError, match="incompatible current runtime"):
        _ = model.trace_tro
    assert calls == ["certification"]


def test_trace_export_uses_newly_validated_certificate(monkeypatch):
    """The builder receives the fresh synthetic certificate, not manifest fallback."""
    from policyengine.core.tax_benefit_model_version import TaxBenefitModelVersion

    model = us_model.PolicyEngineUSLatest.model_construct(data_certification=None)
    fresh_test_certificate = object()
    calls = []

    def certify(self):
        calls.append("certification")
        self.data_certification = fresh_test_certificate
        return fresh_test_certificate

    def builder(self):
        calls.append("TRACE")
        assert self.data_certification is fresh_test_certificate
        return {"synthetic_fixture_only": True}

    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest, "require_data_certification", certify
    )
    monkeypatch.setattr(TaxBenefitModelVersion, "trace_tro", property(builder))
    assert model.trace_tro == {"synthetic_fixture_only": True}
    assert calls == ["certification", "TRACE"]


def test_automatic_run_record_fallback_refuses_before_output_write(
    monkeypatch, tmp_path
):
    """Automatic provenance lookup propagates refusal before recording anything."""
    from policyengine.core.run_record import write_simulation_run_record

    model = us_model.PolicyEngineUSLatest.model_construct(data_certification=None)

    def refuse(self):
        raise ValueError("test incompatible current runtime")

    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest, "require_data_certification", refuse
    )
    output = tmp_path / "must-not-be-created"
    simulation = SimpleNamespace(tax_benefit_model_version=model)
    with pytest.raises(ValueError, match="incompatible current runtime"):
        write_simulation_run_record(simulation, output)
    assert not output.exists()


def test_native_descriptor_requires_h5_suffix_before_core_file_open(monkeypatch):
    from policyengine_core.data import Dataset as CoreDataset

    def unexpected_open(path):
        pytest.fail("A non-H5 native path reached the Core file loader")

    monkeypatch.setattr(CoreDataset, "from_file", unexpected_open)
    with pytest.raises(ValueError, match=r"requires a \.h5 TIME_PERIOD_ARRAYS file"):
        us_model._native_local_dataset(
            SimpleNamespace(path="inert-fixture.bin"), "2017"
        )


def test_native_descriptor_translates_empty_h5_root_refusal(monkeypatch):
    from policyengine_core.data import Dataset as CoreDataset

    original = IndexError("list index out of range")
    calls = []

    def empty_root(path):
        calls.append(path)
        raise original

    monkeypatch.setattr(CoreDataset, "from_file", empty_root)
    with pytest.raises(ValueError, match="cannot be empty") as caught:
        us_model._native_local_dataset(SimpleNamespace(path="inert-fixture.h5"), "2017")
    assert calls == ["inert-fixture.h5"]
    assert caught.value.__cause__ is original


def test_native_descriptor_preserves_unrelated_core_io_failure(monkeypatch):
    from policyengine_core.data import Dataset as CoreDataset

    original = OSError("inert non-HDF5 fixture")

    def io_failure(path):
        raise original

    monkeypatch.setattr(CoreDataset, "from_file", io_failure)
    with pytest.raises(OSError) as caught:
        us_model._native_local_dataset(SimpleNamespace(path="inert-fixture.h5"), "2017")
    assert caught.value is original


@pytest.fixture
def uncertified_us_runtime(monkeypatch):
    from policyengine.core import tax_benefit_model_version as core_model
    from policyengine.provenance import manifest

    version = metadata.version

    def offline(country):
        raise DataReleaseManifestUnavailableError("test offline manifest")

    monkeypatch.setattr(manifest, "get_data_release_manifest", offline)
    monkeypatch.setattr(core_model, "get_data_release_manifest", offline)
    monkeypatch.setattr(
        metadata,
        "version",
        lambda name: "2.3.0" if name == "policyengine-us" else version(name),
    )
    monkeypatch.setattr(loaded, "loaded_versions", lambda: {"policyengine-us": "2.3.0"})
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "_get_runtime_data_build_metadata",
        lambda self: {},
    )


def test_static_managed_selection_leaves_certification_to_materialization(
    uncertified_us_runtime, tmp_path
):
    from policyengine.provenance.manifest import resolve_managed_dataset_reference

    assert "Runtime compatibility is checked when managed data is materialised" in (
        resolve_managed_dataset_reference.__doc__
    )
    assert (
        resolve_managed_dataset_reference("us")
        == get_release_manifest("us").default_dataset_uri
    )
    with pytest.raises(ValueError, match="Cannot certify the bundled US data"):
        materialization.materialize_dataset("us", data_dir=tmp_path)


def test_supplied_run_record_tro_requires_current_us_certification(
    monkeypatch, tmp_path
):
    import json
    from pathlib import Path

    from tests.test_us_legacy_inputs_integration import _saved_run

    simulation = _saved_run(tmp_path, "uncertified-run-record")
    simulation.dataset.save()
    bundled_tro = json.loads(
        (
            Path(us_model.__file__).resolve().parents[2]
            / "data/bundle/us.trace.tro.jsonld"
        ).read_text()
    )
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "require_data_certification",
        refuse_certification,
    )
    output = tmp_path / "must-not-be-created"
    with pytest.raises(ValueError, match="incompatible bundled data"):
        simulation.write_run_record(output, bundle_tro=bundled_tro)
    assert not output.exists()


def test_runtime_receipt_and_trace_name_the_certified_us_version(
    monkeypatch, uncertified_us_runtime
):
    manifest = get_release_manifest("us")
    certificate = manifest.certification.model_copy(
        update={"certified_for_model_version": "2.3.0"}
    )
    monkeypatch.setattr(
        common, "certify_data_release_compatibility", lambda *a, **kw: certificate
    )
    model = us_model.PolicyEngineUSLatest.model_construct(
        release_manifest=manifest,
        model_package=manifest.model_package,
        data_certification=None,
    )

    performance = model.trace_tro["@graph"][0]["trov:hasPerformance"]
    assert performance["pe:certifiedForModelVersion"] == "2.3.0"
    assert performance["rdfs:comment"].endswith("for policyengine-us 2.3.0.")
    assert model.release_bundle["model_version"] == "2.3.0"
    assert manifest.model_package.version != certificate.certified_for_model_version


def test_local_factory_refuses_preloaded_spm_when_metadata_differs(tmp_path):
    path = tmp_path / "local.h5"
    path.touch()
    script = textwrap.dedent(
        """
        import sys
        from importlib import metadata

        import spm_calculator

        def offline(event, args):
            if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname"}:
                raise OSError("network blocked")

        sys.addaudithook(offline)
        version = metadata.version
        different_version = spm_calculator.__version__ + ".post1"
        metadata.version = lambda name: (
            different_version if name == "spm-calculator" else version(name)
        )

        import policyengine as pe
        from unittest.mock import patch

        with patch("policyengine_us.Microsimulation") as constructor:
            try:
                pe.us.managed_microsimulation(dataset=sys.argv[1], allow_unmanaged=True)
            except ValueError as error:
                assert "Installed runtime changed after import" in str(error)
            else:
                raise AssertionError("Local provenance accepted preloaded SPM drift")
            constructor.assert_not_called()
        """
    )
    env = os.environ.copy()
    env.pop("POLICYENGINE_SKIP_COUNTRY_IMPORTS", None)
    result = subprocess.run(
        [sys.executable, "-c", script, str(path)],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
        env=env,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("native_input_period", [None, "2017"])
def test_local_factory_refuses_external_hdf5_inputs(
    monkeypatch, tmp_path, native_input_period
):
    external = tmp_path / "external.h5"
    with h5py.File(external, "w") as file:
        file.create_dataset("vector", data=[20])
    path = tmp_path / "native.h5"
    with h5py.File(path, "w") as file:
        file.create_dataset("person_id/2017", data=[1])
        for entity in us_model.US_GROUP_ENTITIES:
            file.create_dataset(f"{entity}_id/2017", data=[1])
            file.create_dataset(f"person_{entity}_id/2017", data=[1])
        file["age/2017"] = h5py.ExternalLink(str(external), "/vector")

    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "require_data_certification",
        refuse_certification,
    )
    for value in (20, 21):
        with h5py.File(external, "r+") as file:
            file["vector"][0] = value
        with pytest.raises(
            ValueError, match="Native local HDF5 must be self-contained"
        ):
            us_model.managed_microsimulation(
                dataset=str(path),
                allow_unmanaged=True,
                native_input_period=native_input_period,
            )


def test_native_factory_refuses_suffix_before_hashing(monkeypatch, tmp_path):
    from policyengine.utils import hashing

    path = tmp_path / "local.bin"
    path.write_bytes(b"test source plumbing only")

    def hash_read(path):
        raise PermissionError("Attempted to hash a non-HDF5 file")

    monkeypatch.setattr(hashing, "sha256_file", hash_read)
    with pytest.raises(ValueError, match=r"requires a \.h5 TIME_PERIOD_ARRAYS file"):
        us_model.managed_microsimulation(
            dataset=str(path), allow_unmanaged=True, native_input_period="2017"
        )


@pytest.mark.parametrize(
    "operation", ["create_datasets", "ensure_datasets", "long_term"]
)
def test_explicit_local_year_operations_bypass_unused_bundle(
    uncertified_us_runtime, tmp_path, operation
):
    from tests.test_us_legacy_inputs_integration import (
        YEAR,
        _in_memory_dataset,
        _write_entity_tables,
    )

    if operation == "long_term":
        dataset = _in_memory_dataset(tmp_path)
        dataset.save()
        (loaded,) = us_datasets.load_long_term_datasets(
            years=[YEAR],
            data_folder=str(tmp_path),
            dataset_template="input.h5",
            require_metadata=False,
        ).values()
    else:
        path = _write_entity_tables(tmp_path / "native.h5")
        (loaded,) = getattr(us_datasets, operation)(
            datasets=[path],
            years=[YEAR],
            data_folder=str(tmp_path / "years"),
            allow_unmanaged=True,
        ).values()
        if operation == "ensure_datasets":
            (loaded,) = us_datasets.ensure_datasets(
                datasets=[path],
                years=[YEAR],
                data_folder=str(tmp_path / "years"),
                allow_unmanaged=True,
            ).values()
    assert loaded.data.person["age"].tolist() == [30, 0, 2]


def test_managed_year_replaces_a_same_stem_explicit_local_year(monkeypatch, tmp_path):
    from pathlib import Path

    import pandas as pd

    from policyengine.provenance.dataset_materialization import (
        DatasetSource,
        MaterializedDataset,
    )
    from policyengine.utils.hashing import sha256_file
    from tests.test_us_legacy_inputs_integration import YEAR, _write_entity_tables

    manifest = get_release_manifest("us")
    name = manifest.default_dataset
    local = _write_entity_tables(tmp_path / f"{name}.h5")
    managed = Path(_write_entity_tables(tmp_path / "managed.h5"))
    with pd.HDFStore(managed, "a") as store:
        person = store["person"]
        person["age"] += 1
        store.put("person", person, format="table", data_columns=True)

    year_dir = str(tmp_path / "years")
    (local_year,) = us_datasets.create_datasets(
        datasets=[local], years=[YEAR], data_folder=year_dir, allow_unmanaged=True
    ).values()
    assert local_year.data.person["age"].tolist() == [30, 0, 2]

    uri = manifest.default_dataset_uri
    digest = sha256_file(managed)
    source = MaterializedDataset(
        data_package_name=manifest.data_package.name,
        repo_type=manifest.data_package.repo_type,
        revision="synthetic",
        source_uri=uri,
        sha256=digest,
        path=managed,
    )
    calls = []

    def materialize(country, selection, **kwargs):
        calls.append(selection)
        return DatasetSource(source_uri=uri, path=str(managed), bundle_dataset=source)

    monkeypatch.setattr(us_datasets, "materialize_dataset", materialize)
    monkeypatch.setattr(us_datasets, "_managed_source_sha256", lambda selection: digest)
    for _ in range(2):
        (year,) = us_datasets.ensure_datasets(
            years=[YEAR], data_folder=year_dir
        ).values()
        assert year.filepath == local_year.filepath
        assert year.data.person["age"].tolist() == [31, 1, 3]
    assert len(calls) == 1


def test_saved_us_output_refuses_a_different_runtime(monkeypatch, tmp_path):
    from policyengine.core import Simulation
    from policyengine.core.tax_benefit_model_version import StaleOutputError
    from tests.test_us_legacy_inputs_integration import _saved_run

    original = _saved_run(tmp_path, "different-runtime")
    certificate = get_release_manifest("us").certification.model_copy(
        update={"certified_for_model_version": "2.3.0"}
    )
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "require_data_certification",
        lambda self: certificate,
    )
    version = metadata.version
    monkeypatch.setattr(
        metadata,
        "version",
        lambda name: "2.3.0" if name == "policyengine-us" else version(name),
    )
    monkeypatch.setattr(loaded, "loaded_versions", lambda: {"policyengine-us": "2.3.0"})
    retry = Simulation(
        id=original.id,
        dataset=original.dataset,
        tax_benefit_model_version=us_model.us_latest,
    )
    assert original.storage_id == retry.storage_id
    with pytest.raises(StaleOutputError, match="input or runtime identity"):
        retry.load()
    assert retry.output_dataset is None


def test_memory_cache_misses_same_id_and_spm_with_different_input(tmp_path):
    from policyengine.core import Simulation
    from policyengine.core.simulation import _cache
    from tests.test_us_legacy_inputs_integration import _frames, _in_memory_dataset

    def new_request(dataset):
        return Simulation(
            id="same-id-and-spm",
            dataset=dataset,
            tax_benefit_model_version=us_model.us_latest,
            extra_variables={"person": ["age"]},
        )

    _cache.clear()
    try:
        initial = new_request(_in_memory_dataset(tmp_path))
        initial.ensure()
        equivalent = new_request(_in_memory_dataset(tmp_path))
        equivalent.ensure()
        assert equivalent.output_dataset is initial.output_dataset

        frames = _frames()
        frames["person"]["age"] += 1
        data = _in_memory_dataset(tmp_path, frames)
        data.id = initial.dataset.id
        changed = new_request(data)
        assert changed.storage_id == initial.storage_id
        changed.ensure()
        assert changed.output_dataset is not initial.output_dataset
        assert changed.output_dataset.data.person["age"].tolist() == [31, 1, 3]
    finally:
        _cache.clear()
