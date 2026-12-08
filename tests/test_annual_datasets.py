"""Annual producer artifacts must replace, rather than extend, base-year inputs."""

from unittest.mock import Mock

import pytest
from pydantic import ValidationError

import policyengine.provenance.dataset_materialization as materialization
from policyengine.provenance.manifest import CountryReleaseManifest


def annual_manifest(years=(2024, 2025)):
    return CountryReleaseManifest.model_validate(
        {
            "country_id": "us",
            "policyengine_version": "6.0.0",
            "model_package": {"name": "policyengine-us", "version": "2.2.1"},
            "data_package": {
                "name": "microcosm-data",
                "version": "0.1.0",
                "repo_id": "policyengine/populace-us",
                "repo_type": "dataset",
            },
            "default_dataset": "populace_us_2024",
            "datasets": {
                f"populace_us_{year}": {
                    "path": f"annual/populace_us_{year}.h5",
                    "revision": "annual-release",
                    "sha256": str(year % 10) * 64,
                }
                for year in years
            },
            "dataset_years": {
                "populace_us_2024": {str(year): f"populace_us_{year}" for year in years}
            },
        }
    )


def test_annual_mapping_round_trips_and_selects_pinned_year(monkeypatch, tmp_path):
    manifest = annual_manifest()
    assert manifest.dataset_years["populace_us_2024"][2025] == "populace_us_2025"
    assert (
        CountryReleaseManifest.model_validate_json(manifest.model_dump_json())
        == manifest
    )
    monkeypatch.setattr(
        materialization, "get_release_manifest", lambda country: manifest
    )
    use = Mock()
    monkeypatch.setattr(materialization, "_use_bundle_dataset", use)

    materialization.materialize_dataset("us", year=2025, data_dir=tmp_path)

    assert use.call_args.args[:2] == ("us", "populace_us_2025")


def test_annual_family_rejects_uncovered_year_before_download(monkeypatch):
    monkeypatch.setattr(
        materialization, "get_release_manifest", lambda country: annual_manifest()
    )
    use = Mock()
    monkeypatch.setattr(materialization, "_use_bundle_dataset", use)
    with pytest.raises(ValueError, match="2026.*coverage"):
        materialization.materialize_dataset("us", year=2026)
    use.assert_not_called()


@pytest.mark.parametrize("change", ["unknown", "no_digest", "no_revision", "not_h5"])
def test_annual_manifest_rejects_unpinned_or_unknown_artifact(change):
    payload = annual_manifest().model_dump(mode="json")
    if change == "unknown":
        payload["dataset_years"]["populace_us_2024"]["2025"] = "absent"
    else:
        reference = payload["datasets"]["populace_us_2025"]
        reference[
            {"no_digest": "sha256", "no_revision": "revision", "not_h5": "path"}[change]
        ] = "other.csv" if change == "not_h5" else None
    with pytest.raises(ValidationError):
        CountryReleaseManifest.model_validate(payload)


@pytest.mark.parametrize(
    "years, error",
    [
        (
            {2024: "populace_us_2024", 2026: "populace_us_2025"},
            "contiguous",
        ),
        ({2025: "populace_us_2025"}, "earliest year.*family"),
        (
            {2024: "populace_us_2025", 2025: "populace_us_2024"},
            "earliest year.*family",
        ),
    ],
)
def test_annual_manifest_rejects_incomplete_family_history(years, error):
    payload = annual_manifest().model_dump(mode="json")
    payload["dataset_years"]["populace_us_2024"] = years

    with pytest.raises(ValidationError, match=error):
        CountryReleaseManifest.model_validate(payload)


def test_annual_manifest_accepts_base_only_family():
    payload = annual_manifest().model_dump(mode="json")
    payload["dataset_years"]["populace_us_2024"] = {2024: "populace_us_2024"}

    manifest = CountryReleaseManifest.model_validate(payload)

    assert manifest.dataset_years == {"populace_us_2024": {2024: "populace_us_2024"}}


def _installed_series(name, *years):
    """The installed engine's baseline values of one series, as a record holds them."""
    from policyengine_core.parameters.operations.get_parameter import get_parameter
    from policyengine_us.system import system

    parameter = get_parameter(system.parameters, name)
    return {str(year): float(parameter(f"{year}-01-01")) for year in years}


def _stamp_materialization(
    path, year, base_year=2024, totals=None, indices=None, version=None, **changes
):
    """Write the record a projected year file carries of its engine and series.

    With no series given, it records the installed engine's CPI-U values, so
    the record passes the series check as a real producer's would.
    """
    import importlib.metadata
    import json

    import h5py

    if totals is None and indices is None:
        indices = {
            "gov.bls.cpi.cpi_u": _installed_series("gov.bls.cpi.cpi_u", base_year, year)
        }
    record = {
        "engine": {
            "package": "policyengine-us",
            "version": version or importlib.metadata.version("policyengine-us"),
        },
        "year": year,
        "base_year": base_year,
        "totals": totals if totals is not None else {},
        "indices": indices if indices is not None else {},
        **changes,
    }
    with h5py.File(path, "a") as stream:
        if "policyengine_annual_materialization" in stream:
            del stream["policyengine_annual_materialization"]
        stream.create_dataset(
            "policyengine_annual_materialization",
            data=json.dumps(record),
            dtype=h5py.string_dtype("utf-8"),
        )


def _annual_source(tmp_path, year):
    import pandas as pd

    from policyengine.provenance.dataset_materialization import DatasetSource
    from tests.fixtures.filtering_fixtures import create_us_test_dataset

    original = create_us_test_dataset()
    original.data.person["employment_income"] = [12345.6789012345] * 6
    original.filepath = str(tmp_path / f"annual-{year}.h5")
    original.save()
    with pd.HDFStore(original.filepath, "a") as store:
        store["_time_period"] = pd.Series([year])
    if year > 2024:
        _stamp_materialization(original.filepath, year)
    return original, DatasetSource(
        source_uri=f"hf://example/repo/annual-{year}.h5@release", path=original.filepath
    )


def test_annual_ensure_fetches_selected_year_and_preserves_exact_inputs(
    monkeypatch, tmp_path
):
    import pandas as pd

    import policyengine.tax_benefit_models.us.datasets as us_datasets

    original, source = _annual_source(tmp_path, 2025)
    monkeypatch.setattr(
        us_datasets, "get_release_manifest", lambda country: annual_manifest()
    )
    materialize = Mock(return_value=source)
    monkeypatch.setattr(us_datasets, "materialize_dataset", materialize)
    result = us_datasets.ensure_datasets(years=[2025], data_folder=str(tmp_path))
    assert list(result) == ["populace_us_2024_2025"]
    result = result["populace_us_2024_2025"]
    assert result.filepath == original.filepath
    assert result.year == 2025
    for entity, frame in original.data.entity_data.items():
        pd.testing.assert_frame_equal(
            pd.DataFrame(result.data.entity_data[entity]),
            pd.DataFrame(frame),
            check_exact=True,
        )
    assert materialize.call_count == 1
    assert materialize.call_args.kwargs["year"] == 2025


@pytest.mark.parametrize("stored_year", [2024, None])
def test_annual_ensure_rejects_wrong_or_missing_file_year(
    monkeypatch, tmp_path, stored_year
):
    import pandas as pd

    import policyengine.tax_benefit_models.us.datasets as us_datasets

    original, source = _annual_source(tmp_path, 2024)
    if stored_year is None:
        with pd.HDFStore(original.filepath, "a") as store:
            del store["_time_period"]
    monkeypatch.setattr(
        us_datasets, "get_release_manifest", lambda country: annual_manifest()
    )
    monkeypatch.setattr(us_datasets, "materialize_dataset", Mock(return_value=source))
    with pytest.raises(ValueError, match="_time_period"):
        us_datasets.ensure_datasets(years=[2025], data_folder=str(tmp_path))


def test_annual_coverage_guards_external_periods_but_permits_formula_lookbacks():
    from policyengine.tax_benefit_models.us.model import _AnnualDatasetCoverage

    class Base:
        default_calculation_period = 2025

        def calculate(self, variable, period=None, **kwargs):
            if variable == "lookback":
                return self.calculate("previous", 2023)
            return period

        def calculate_add(self, variable, period=None, **kwargs):
            return self.calculate(variable, period)

        calculate_divide = calculate_add

    class Managed(_AnnualDatasetCoverage, Base):
        _annual_years = (2024, 2025)

    sim = Managed()
    assert sim.calculate("lookback", 2024) == 2023
    assert sim.calculate("monthly", "2025-01") == "2025-01"
    for method in (sim.calculate, sim.calculate_add, sim.calculate_divide):
        with pytest.raises(ValueError, match="coverage"):
            method("outside", 2026)
        with pytest.raises(ValueError, match="coverage"):
            method("span", "year:2025:2")
    # The context must reset after returning and after a rejected call.
    with pytest.raises(ValueError, match="coverage"):
        sim.calculate("previous", 2023)
    sim.default_calculation_period = 2026
    with pytest.raises(ValueError, match="coverage"):
        sim.calculate("implicit")


def test_certification_preserves_and_validates_producer_annual_map():
    from policyengine.provenance.certification import build_country_manifest_payload
    from policyengine.provenance.manifest import DataReleaseManifest

    country = annual_manifest()
    producer = DataReleaseManifest(
        schema_version=1,
        data_package={"name": "microcosm-data", "version": "0.1.0"},
        default_datasets={"national": country.default_dataset},
        artifacts={
            name: {
                "kind": "dataset",
                "repo_id": country.data_package.repo_id,
                **reference.model_dump(exclude_none=True),
            }
            for name, reference in country.datasets.items()
        },
        metadata={"dataset_years": country.model_dump(mode="json")["dataset_years"]},
    )
    kwargs = dict(
        country="us",
        manifest=producer,
        uri_parts={
            "repo_id": country.data_package.repo_id,
            "repo_type": "dataset",
            "path": "releases/test/release_manifest.json",
            "revision": "release",
        },
        policyengine_version="6.0.0",
        model_package="policyengine-us",
        model_version="2.2.1",
        model_wheel={},
    )
    payload = build_country_manifest_payload(**kwargs)
    assert (
        CountryReleaseManifest.model_validate(payload).dataset_years
        == country.dataset_years
    )
    producer.metadata["dataset_years"][country.default_dataset]["2025"] = "missing"
    with pytest.raises(ValidationError):
        build_country_manifest_payload(**kwargs)


def test_managed_annual_uses_exact_multiyear_inputs_and_preserves_explicit_default(
    monkeypatch, tmp_path
):
    import importlib
    import importlib.metadata
    import sys
    from types import SimpleNamespace

    import pandas as pd

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    originals, sources = {}, {}
    for year in (2024, 2025):
        originals[year], sources[year] = _annual_source(tmp_path, year)
    materialize = Mock(side_effect=lambda *args, **kwargs: sources[kwargs["year"]])
    monkeypatch.setattr(
        us_model, "get_release_manifest", lambda country: annual_manifest()
    )
    monkeypatch.setattr(us_model, "materialize_dataset", materialize)

    class FakeMicrosimulation:
        def __init__(self, dataset, spm, **kwargs):
            self.dataset = dataset
            self.default_calculation_period = dataset.time_period
            # No variables, so no stored input needs mapping to a renamed one.
            self.tax_benefit_system = SimpleNamespace(variables={})
            self.spm_config = dict(spm)
            self.calc = self.calculate

        def calculate(self, variable, period=None, **kwargs):
            return period

    monkeypatch.setitem(
        sys.modules,
        "policyengine_us",
        SimpleNamespace(Microsimulation=FakeMicrosimulation),
    )
    sim = us_model.managed_microsimulation(default_calculation_period=2025)
    assert sim.default_calculation_period == 2025
    assert sim.dataset.years == [2024, 2025]
    assert materialize.call_count == 2
    for year, single in sim.dataset.datasets.items():
        pd.testing.assert_frame_equal(
            single.person, pd.DataFrame(originals[year].data.person), check_exact=True
        )
    assert set(sim.policyengine_bundle["annual_datasets"]) == {"2024", "2025"}
    assert sim.policyengine_bundle["annual_materialized_for"] == {
        "2025": importlib.metadata.version("policyengine-us")
    }
    assert sim.policyengine_bundle["annual_input_bytes"] > 0
    assert sim.calc(variable_name="age", period=2025) == 2025
    with pytest.raises(ValueError, match="coverage"):
        sim.calc("age", 2026)
    materialize.reset_mock()
    with pytest.raises(ValueError, match="coverage"):
        us_model.managed_microsimulation(default_calculation_period=2026)
    materialize.assert_not_called()


@pytest.mark.parametrize("dataset", ["populace_us_2024", "populace_us_2025"])
@pytest.mark.parametrize("regional", [False, True])
def test_real_managed_microsimulation_uses_each_annual_input_without_extension(
    monkeypatch, tmp_path, dataset, regional
):
    import hashlib
    import importlib
    from pathlib import Path

    import pandas as pd
    import policyengine_us
    from policyengine_us.data import economic_assumptions

    import policyengine.tax_benefit_models.us.datasets as us_datasets
    from policyengine.core import Simulation, StaleOutputError
    from policyengine.core.scoping_strategy import RowFilterStrategy
    from policyengine.provenance.dataset_materialization import DatasetSource

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    sources = {}
    for year, incomes, weights in (
        (2024, [10_000.0, 20_000.0], [3.0, 7.0]),
        (2025, [20_000.0, 10_000.0], [5.0, 1.0]),
    ):
        frames = {
            "person": pd.DataFrame(
                {
                    "person_id": [1, 2],
                    **{
                        f"person_{entity}_id": [1, 2]
                        for entity in (
                            "household",
                            "tax_unit",
                            "spm_unit",
                            "family",
                            "marital_unit",
                        )
                    },
                    "age": [40, 70],
                    "employment_income": incomes,
                }
            ),
            "household": pd.DataFrame(
                {
                    "household_id": [1, 2],
                    "household_weight": weights,
                    "state_fips": [39, 39],
                    "county_fips": ["39049", "39049"],
                }
            ),
            **{
                entity: pd.DataFrame({f"{entity}_id": [1, 2]})
                for entity in ("tax_unit", "spm_unit", "family", "marital_unit")
            },
        }
        path = tmp_path / f"population-{year}.h5"
        with pd.HDFStore(path, "w") as store:
            for entity, frame in frames.items():
                store[entity] = frame
            store["_time_period"] = pd.Series([year])
        if year > 2024:
            _stamp_materialization(path, year)
        sources[year] = DatasetSource(
            source_uri=f"hf://policyengine/populace-us/annual/populace_us_{year}.h5@annual-release",
            path=str(path),
        )
    manifest = annual_manifest()
    original_hashes = {
        year: hashlib.sha256(Path(source.path).read_bytes()).hexdigest()
        for year, source in sources.items()
    }
    for year, digest in original_hashes.items():
        manifest.datasets[f"populace_us_{year}"].sha256 = digest
    monkeypatch.setattr(us_model, "get_release_manifest", lambda country: manifest)
    monkeypatch.setattr(
        us_model, "materialize_dataset", lambda *args, **kwargs: sources[kwargs["year"]]
    )
    extension = Mock(
        side_effect=AssertionError("Annual inputs must not be uprated again")
    )
    monkeypatch.setattr(economic_assumptions, "extend_single_year_dataset", extension)
    sim = us_model.managed_microsimulation(
        dataset=dataset, default_calculation_period=2025
    )
    # Current income uses 2025 inputs and weights: 5*20,000 + 1*10,000.
    assert sim.calc("employment_income_before_lsr", map_to="person").sum() == 110_000
    # Ohio uses prior-year income but current weights: 5*10,000 + 1*20,000.
    # Explicit artifact selection must retain the same history as its family.
    assert (
        sim.calc("oh_homestead_exemption_total_income", map_to="tax_unit").sum()
        == 70_000
    )
    assert sim.calc("age", 2025, map_to="person").count() == 6
    extension.assert_not_called()
    with pytest.raises(ValueError, match="coverage"):
        sim.calc("employment_income_before_lsr", 2024)
    with pytest.raises(ValueError, match="coverage"):
        sim.calc("employment_income_before_lsr", 2026)

    monkeypatch.setattr(us_datasets, "get_release_manifest", lambda country: manifest)
    materialize = Mock(side_effect=lambda *args, **kwargs: sources[kwargs["year"]])
    monkeypatch.setattr(us_datasets, "materialize_dataset", materialize)
    annual = next(
        iter(us_datasets.ensure_datasets(datasets=[dataset], years=[2025]).values())
    )
    assert [call.kwargs["year"] for call in materialize.call_args_list] == [2025]
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "resolve_entity_variables",
        lambda self, simulation: {
            "tax_unit": ["oh_homestead_exemption_total_income"],
            "person": ["employment_income", "employment_income_before_lsr"],
        },
    )
    country_instances = []

    class CaptureMicrosimulation(policyengine_us.Microsimulation):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            country_instances.append(self)

    monkeypatch.setattr(policyengine_us, "Microsimulation", CaptureMicrosimulation)
    ordinary = Simulation(
        dataset=annual,
        tax_benefit_model_version=us_model.us_latest,
        policy={"gov.irs.credits.ctc.amount.base[0].amount": 3000},
        scoping_strategy=RowFilterStrategy(
            variable_name="household_weight", variable_value=5
        )
        if regional
        else None,
    )
    ordinary.run()
    prior_income = sim.calc(
        "oh_homestead_exemption_total_income", 2025, map_to="tax_unit"
    )
    if regional:
        prior_income = prior_income[
            sim.calc("household_id", 2025, map_to="tax_unit") == 1
        ]
    assert (
        ordinary.output_dataset.data.tax_unit[
            "oh_homestead_exemption_total_income"
        ].sum()
        == prior_income.sum()
    )
    assert ordinary.output_dataset.data.household["household_id"].tolist() == (
        [1] if regional else [1, 2]
    )
    assert ordinary.output_dataset.data.person[
        "employment_income_before_lsr"
    ].sum() == (100_000 if regional else 110_000)
    baseline = country_instances[-1].baseline
    assert baseline is not None
    assert (
        baseline.calc(
            "oh_homestead_exemption_total_income", 2025, map_to="tax_unit"
        ).sum()
        == prior_income.sum()
    )
    assert original_hashes == {
        year: hashlib.sha256(Path(source.path).read_bytes()).hexdigest()
        for year, source in sources.items()
    }
    if not regional and dataset == "populace_us_2024":
        ordinary.save()
        # The output identity binds the reform, so reload under the same one.
        restored = Simulation(
            id=ordinary.id,
            dataset=annual,
            tax_benefit_model_version=us_model.us_latest,
            policy=ordinary.policy,
        )
        restored.load()
        assert (
            restored.output_dataset.metadata["annual_input_sources"]
            == annual.metadata["annual_input_sources"]
        )
        import json

        import h5py

        with h5py.File(ordinary.output_dataset.filepath, "a") as stream:
            receipt = json.loads(stream["policyengine_spm"].asstr()[()])
            receipt["annual_input_sources"]["2024"]["sha256"] = "f" * 64
            del stream["policyengine_spm"]
            stream.create_dataset(
                "policyengine_spm",
                data=json.dumps(receipt),
                dtype=h5py.string_dtype("utf-8"),
            )
        with pytest.raises(StaleOutputError, match="different annual input pins"):
            restored.load()
        annual.metadata["annual_input_sources"]["2024"]["sha256"] = "b" * 64
        with pytest.raises(ValueError, match="pins changed"):
            ordinary.save()


def test_annual_region_filter_keeps_weights_and_rejects_positional_replacement(
    monkeypatch, tmp_path
):
    import importlib

    from policyengine.core import Simulation
    from policyengine.core.scoping_strategy import (
        RowFilterStrategy,
        WeightReplacementStrategy,
    )
    from policyengine.tax_benefit_models.us.datasets import _annual_dataset

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    _, source = _annual_source(tmp_path, 2025)
    dataset = _annual_dataset(source, "populace_us_2024", 2025, base_year=2024)
    scoped = RowFilterStrategy(variable_name="state_fips", variable_value=6).apply(
        entity_data=dataset.data.entity_data,
        group_entities=us_model.US_GROUP_ENTITIES,
        year=2025,
    )
    assert scoped["household"]["household_id"].tolist() == [1, 2]
    assert scoped["household"]["household_weight"].tolist() == [1000.0, 1000.0]
    simulation = Simulation(
        dataset=dataset,
        tax_benefit_model_version=us_model.us_latest,
        scoping_strategy=WeightReplacementStrategy(
            weight_matrix_bucket="test",
            weight_matrix_key="weights.h5",
            lookup_csv_bucket="test",
            lookup_csv_key="lookup.csv",
            region_code="CA",
        ),
    )
    with pytest.raises(ValueError, match="positional weight replacement"):
        us_model.us_latest.run(simulation)


def test_annual_schema_and_ids_must_match_before_engine_construction(
    monkeypatch, tmp_path
):
    import importlib
    import sys
    from types import SimpleNamespace

    import pandas as pd

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    _, first = _annual_source(tmp_path, 2024)
    _, second = _annual_source(tmp_path, 2025)
    with pd.HDFStore(second.path, "a") as store:
        person = store["person"]
        person.loc[0, "person_id"] = 999
        store["person"] = person
    monkeypatch.setattr(
        us_model, "get_release_manifest", lambda country: annual_manifest()
    )
    monkeypatch.setattr(
        us_model,
        "materialize_dataset",
        lambda *args, **kwargs: {2024: first, 2025: second}[kwargs["year"]],
    )
    constructor = Mock()
    monkeypatch.setitem(
        sys.modules, "policyengine_us", SimpleNamespace(Microsimulation=constructor)
    )
    with pytest.raises(ValueError, match="schema, rows or IDs"):
        us_model.managed_microsimulation(years=[2025])
    constructor.assert_not_called()


def test_ensure_ignores_basename_only_legacy_cache(monkeypatch, tmp_path):
    import policyengine.tax_benefit_models.us.datasets as us_datasets

    (tmp_path / "populace_us_2024_year_2025.h5").write_bytes(b"stale unversioned cache")
    create = Mock(return_value={"fresh": object()})
    monkeypatch.setattr(us_datasets, "create_datasets", create)
    result = us_datasets.ensure_datasets(years=[2025], data_folder=str(tmp_path))
    assert list(result) == ["fresh"]
    create.assert_called_once()


def test_annual_family_default_uri_keeps_logical_return_key(monkeypatch, tmp_path):
    import policyengine.tax_benefit_models.us.datasets as us_datasets

    manifest = annual_manifest()
    _, source = _annual_source(tmp_path, 2025)
    monkeypatch.setattr(us_datasets, "get_release_manifest", lambda country: manifest)
    monkeypatch.setattr(us_datasets, "materialize_dataset", Mock(return_value=source))
    result = us_datasets.ensure_datasets(
        datasets=[
            "hf://policyengine/populace-us/annual/populace_us_2024.h5@annual-release"
        ],
        years=[2025],
        data_folder=str(tmp_path),
    )
    assert list(result) == ["populace_us_2024_2025"]


def test_annual_families_resolve_through_us_selector_aliases(monkeypatch, tmp_path):
    """A Microcosm alias selects the stored family, its year files and its key."""
    import importlib

    import policyengine.tax_benefit_models.us.datasets as us_datasets
    from policyengine.provenance.manifest import _dataset_for_year, _dataset_years

    manifest = annual_manifest()
    family = manifest.dataset_years["populace_us_2024"]
    for include_history in (False, True):
        assert (
            _dataset_years(
                manifest, "microcosm_us_2024", include_history=include_history
            )
            == family
        )
    assert _dataset_for_year(manifest, "microcosm_us_2024", 2025) == "populace_us_2025"

    monkeypatch.setattr(
        materialization, "get_release_manifest", lambda country: manifest
    )
    use = Mock()
    monkeypatch.setattr(materialization, "_use_bundle_dataset", use)
    materialization.materialize_dataset(
        "us", "microcosm_us_2024", year=2025, data_dir=tmp_path
    )
    assert use.call_args.args[:2] == ("us", "populace_us_2025")

    _, source = _annual_source(tmp_path, 2025)
    monkeypatch.setattr(us_datasets, "get_release_manifest", lambda country: manifest)
    materialize = Mock(return_value=source)
    monkeypatch.setattr(us_datasets, "materialize_dataset", materialize)
    for load in (
        us_datasets.create_datasets,
        us_datasets.load_datasets,
        us_datasets.ensure_datasets,
    ):
        result = load(
            datasets=["microcosm_us_2024"], years=[2025], data_folder=str(tmp_path)
        )
        assert list(result) == ["populace_us_2024_2025"]
        assert materialize.call_args.kwargs["year"] == 2025

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    monkeypatch.setattr(us_model, "get_release_manifest", lambda country: manifest)
    annual = Mock(return_value="annual route")
    monkeypatch.setattr(us_model, "_annual_managed_microsimulation", annual)
    assert (
        us_model.managed_microsimulation(dataset="microcosm_us_2024", years=[2025])
        == "annual route"
    )
    assert annual.call_args.kwargs["annual_years"] == family


def test_annual_manifest_rejects_an_artifact_in_two_families():
    payload = annual_manifest().model_dump(mode="json")
    # Its own base file, so only the shared 2025 file joins the two families.
    payload["datasets"]["microcosm_us_2024"] = {
        "path": "annual/microcosm_us_2024.h5",
        "revision": "annual-release",
        "sha256": "e" * 64,
    }
    payload["dataset_years"]["microcosm_us_2024"] = {
        "2024": "microcosm_us_2024",
        "2025": "populace_us_2025",
    }

    with pytest.raises(ValidationError, match="belongs to families"):
        CountryReleaseManifest.model_validate(payload)


def test_family_uri_selects_the_family_beside_another_key_for_its_file(
    monkeypatch, tmp_path
):
    """A URI two keys pin selects the annual key, which also keys the results."""
    import policyengine.tax_benefit_models.us.datasets as us_datasets
    from policyengine.provenance.manifest import _dataset_years

    payload = annual_manifest().model_dump(mode="json")
    base = dict(payload["datasets"]["populace_us_2024"], path="annual/national.h5")
    # The other key comes first, as in a bundle written with sorted keys.
    payload["datasets"] = {
        "microcosm_us_2024": dict(base),
        **payload["datasets"],
        "populace_us_2024": base,
    }
    manifest = CountryReleaseManifest.model_validate(payload)
    assert list(manifest.datasets)[0] == "microcosm_us_2024"
    uri = "hf://policyengine/populace-us/annual/national.h5@annual-release"
    family = manifest.dataset_years["populace_us_2024"]

    assert _dataset_years(manifest, uri, include_history=True) == family
    # The exact key still wins over its alias.
    assert _dataset_years(manifest, "microcosm_us_2024") == {}
    _, source = _annual_source(tmp_path, 2025)
    monkeypatch.setattr(us_datasets, "get_release_manifest", lambda country: manifest)
    monkeypatch.setattr(us_datasets, "materialize_dataset", Mock(return_value=source))
    result = us_datasets.ensure_datasets(
        datasets=[uri], years=[2025], data_folder=str(tmp_path)
    )
    assert list(result) == ["populace_us_2024_2025"]

    # Two annual keys for one file would give its URI two families.
    twin = annual_manifest().model_dump(mode="json")
    twin["datasets"]["microcosm_us_2024"] = dict(twin["datasets"]["populace_us_2024"])
    twin["dataset_years"]["microcosm_us_2024"] = {"2024": "microcosm_us_2024"}
    with pytest.raises(ValidationError, match="pin one file"):
        CountryReleaseManifest.model_validate(twin)


def test_annual_metadata_does_not_certify_unsupported_country_loader():
    payload = annual_manifest().model_dump(mode="json")
    payload["country_id"] = "uk"
    with pytest.raises(ValidationError, match="only the US"):
        CountryReleaseManifest.model_validate(payload)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"years": [2025]},
        {"years": [2025], "dataset": "populace_us_2025"},
        {
            "years": [2025],
            "dataset": "hf://policyengine/populace-us/annual/populace_us_2025.h5@annual-release",
        },
        {"default_calculation_period": "2025-06"},
        {},
    ],
)
def test_selected_years_load_history_but_never_future(monkeypatch, tmp_path, kwargs):
    import importlib
    import sys
    from types import SimpleNamespace

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")

    class FixedDate(us_model.datetime.date):
        @classmethod
        def today(cls):
            return cls(2025, 9, 19)

    monkeypatch.setattr(us_model.datetime, "date", FixedDate)
    manifest = annual_manifest()
    for year in (2026, 2027):
        manifest.datasets[f"populace_us_{year}"] = manifest.datasets[
            "populace_us_2025"
        ].model_copy(update={"path": f"annual/populace_us_{year}.h5"})
        manifest.dataset_years[manifest.default_dataset][year] = f"populace_us_{year}"
    sources = {year: _annual_source(tmp_path, year)[1] for year in (2024, 2025)}
    materialize = Mock(side_effect=lambda *args, **kwargs: sources[kwargs["year"]])
    monkeypatch.setattr(us_model, "get_release_manifest", lambda country: manifest)
    monkeypatch.setattr(us_model, "materialize_dataset", materialize)

    class FakeMicrosimulation:
        def __init__(self, dataset, spm, **kwargs):
            self.dataset = dataset
            self.default_calculation_period = dataset.time_period
            # No variables, so no stored input needs mapping to a renamed one.
            self.tax_benefit_system = SimpleNamespace(variables={})
            self.spm_config = dict(spm)
            self.calc = self.calculate

        def calculate(self, variable, period=None, **kwargs):
            return period

    monkeypatch.setitem(
        sys.modules,
        "policyengine_us",
        SimpleNamespace(Microsimulation=FakeMicrosimulation),
    )
    sim = us_model.managed_microsimulation(**kwargs)
    assert [call.kwargs["year"] for call in materialize.call_args_list] == [2024, 2025]
    assert sim.default_calculation_period == kwargs.get(
        "default_calculation_period", 2025
    )
    assert sim.policyengine_bundle["annual_selected_years"] == [2025]
    assert sim.policyengine_bundle["annual_loaded_years"] == [2024, 2025]
    assert set(sim.policyengine_bundle["annual_input_bytes_by_year"]) == {
        "2024",
        "2025",
    }
    with pytest.raises(ValueError, match="coverage"):
        sim.calc("age", 2024)
    with pytest.raises(ValueError, match="coverage"):
        sim.calc("age", 2026)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"years": []},
        {"years": [True]},
        {"years": [2025.0]},
        {"years": [2026]},
        {"years": [2025], "default_calculation_period": 2024},
        {"dataset": "populace_us_2025", "years": [2024]},
        {"default_calculation_period": "eternity"},
    ],
)
def test_invalid_selected_years_fail_before_download(monkeypatch, kwargs):
    import importlib

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    monkeypatch.setattr(
        us_model, "get_release_manifest", lambda country: annual_manifest()
    )
    materialize = Mock()
    monkeypatch.setattr(us_model, "materialize_dataset", materialize)
    with pytest.raises(ValueError):
        us_model.managed_microsimulation(**kwargs)
    materialize.assert_not_called()


def test_annual_history_pins_and_runtime_invalidate_reused_simulation_id(
    monkeypatch, tmp_path
):
    import policyengine.tax_benefit_models.us.datasets as us_datasets
    from policyengine.core import Simulation

    _, source = _annual_source(tmp_path, 2025)
    manifest = annual_manifest()
    monkeypatch.setattr(us_datasets, "get_release_manifest", lambda country: manifest)
    monkeypatch.setattr(us_datasets, "materialize_dataset", Mock(return_value=source))
    first = next(iter(us_datasets.ensure_datasets(years=[2025]).values()))
    first_key = Simulation(id="same-run", dataset=first).storage_id
    manifest.datasets["populace_us_2024"].sha256 = "a" * 64
    second = next(iter(us_datasets.ensure_datasets(years=[2025]).values()))
    second_key = Simulation(id="same-run", dataset=second).storage_id
    assert first.id != second.id
    assert first_key != second_key
    monkeypatch.setattr(
        us_datasets, "_derived_cache_identity", lambda: {"model": "another-source"}
    )
    assert Simulation(id="same-run", dataset=second).storage_id != second_key


def test_ordinary_annual_run_rejects_missing_or_changed_history(monkeypatch, tmp_path):
    import importlib

    import policyengine.tax_benefit_models.us.datasets as us_datasets

    model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    _, source = _annual_source(tmp_path, 2025)
    manifest = annual_manifest()
    monkeypatch.setattr(us_datasets, "get_release_manifest", lambda country: manifest)
    monkeypatch.setattr(model, "get_release_manifest", lambda country: manifest)
    monkeypatch.setattr(us_datasets, "materialize_dataset", Mock(return_value=source))
    dataset = next(iter(us_datasets.ensure_datasets(years=[2025]).values()))
    download = Mock()
    monkeypatch.setattr(model, "materialize_dataset", download)
    del dataset.metadata["annual_input_sources"]["2024"]
    with pytest.raises(ValueError, match="history differs"):
        model._ordinary_annual_inputs(dataset, dataset)
    download.assert_not_called()


def _serve_two_year_annual_family(
    monkeypatch, tmp_path, person_columns, years=(2024, 2025), data_folder=None
):
    """Write a 2024 base and its projected years and serve them as one family.

    With ``data_folder``, each file sits where materialization caches it,
    ``<data_folder>/.annual-sources/<key>/<release path>``.
    """
    import hashlib
    import importlib
    from pathlib import PurePosixPath

    import pandas as pd

    import policyengine.tax_benefit_models.us.datasets as us_datasets
    from policyengine.provenance.dataset_materialization import (
        DatasetSource,
        MaterializedDataset,
    )

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    paths = {}
    shas = {}
    for year in years:
        frames = {
            "person": pd.DataFrame(
                {
                    "person_id": [1, 2],
                    **{
                        f"person_{entity}_id": [1, 2]
                        for entity in (
                            "household",
                            "tax_unit",
                            "spm_unit",
                            "family",
                            "marital_unit",
                        )
                    },
                    "age": [30, 31],
                    **person_columns.get(year, {}),
                }
            ),
            "household": pd.DataFrame(
                {
                    "household_id": [1, 2],
                    "household_weight": [1.0, 1.0],
                    "state_fips": [39, 39],
                }
            ),
            **{
                entity: pd.DataFrame({f"{entity}_id": [1, 2]})
                for entity in ("tax_unit", "spm_unit", "family", "marital_unit")
            },
        }
        path = tmp_path / f"population-{year}.h5"
        with pd.HDFStore(path, "w") as store:
            for entity, frame in frames.items():
                store[entity] = frame
            store["_time_period"] = pd.Series([year])
        if year > 2024:
            _stamp_materialization(path, year)
        shas[year] = hashlib.sha256(path.read_bytes()).hexdigest()
        paths[year] = path
    manifest = annual_manifest(years)
    for year, sha in shas.items():
        manifest.datasets[f"populace_us_{year}"].sha256 = sha
    if data_folder is not None:
        for year in years:
            key = f"populace_us_{year}"
            destination = data_folder.joinpath(
                *materialization._annual_cache_folder(manifest, key).parts,
                *PurePosixPath(manifest.datasets[key].path).parts,
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            paths[year] = paths[year].replace(destination)
    sources = {}
    for year in years:
        uri = (
            f"hf://policyengine/populace-us/annual/populace_us_{year}.h5@annual-release"
        )
        sources[year] = DatasetSource(
            source_uri=uri,
            path=str(paths[year]),
            bundle_dataset=MaterializedDataset(
                data_package_name="microcosm-data",
                repo_type="dataset",
                revision="annual-release",
                source_uri=uri,
                sha256=shas[year],
                path=paths[year],
            ),
        )
    for module in (us_model, us_datasets):
        monkeypatch.setattr(module, "get_release_manifest", lambda country: manifest)
        monkeypatch.setattr(
            module,
            "materialize_dataset",
            lambda *args, **kwargs: sources[kwargs["year"]],
        )
    return us_model, us_datasets, shas


def test_annual_paths_map_renamed_stored_inputs(monkeypatch, tmp_path):
    """Both annual routes map a stored legacy column onto its live input."""
    import policyengine_us

    from policyengine.core import Simulation

    us_model, us_datasets, _ = _serve_two_year_annual_family(
        monkeypatch,
        tmp_path,
        {
            2024: {"would_claim_wic": [True, False]},
            2025: {"would_claim_wic": [False, True]},
        },
    )
    renames = {"would_claim_wic": "takes_up_wic_if_eligible"}

    sim = us_model.managed_microsimulation(dataset="populace_us_2024", years=[2025])
    assert sim.policyengine_bundle["legacy_input_renames"] == renames
    assert sim.calculate("takes_up_wic_if_eligible", "2025-01").tolist() == [
        False,
        True,
    ]

    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025]
            ).values()
        )
    )
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "resolve_entity_variables",
        lambda self, simulation: {"person": ["age"]},
    )
    country_instances = []

    class CaptureMicrosimulation(policyengine_us.Microsimulation):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            country_instances.append(self)

    monkeypatch.setattr(policyengine_us, "Microsimulation", CaptureMicrosimulation)
    run = Simulation(dataset=annual, tax_benefit_model_version=us_model.us_latest)
    run.run()
    assert run.output_dataset.metadata["legacy_input_renames"] == renames
    country = country_instances[-1]
    assert country.calculate("takes_up_wic_if_eligible", "2025-01").tolist() == [
        False,
        True,
    ]
    # Earlier input years keep their own stored draws for lookbacks.
    assert country.calculate("takes_up_wic_if_eligible", "2024-01").tolist() == [
        True,
        False,
    ]


def test_both_annual_routes_refuse_a_legacy_spm_history_source(monkeypatch, tmp_path):
    """A registered legacy SPM source anywhere in the history stops both routes."""
    import policyengine.tax_benefit_models.us.legacy_spm.registry as registry
    from policyengine.core import Simulation

    us_model, us_datasets, shas = _serve_two_year_annual_family(
        monkeypatch, tmp_path, {}
    )
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025]
            ).values()
        )
    )
    # Only the 2024 history file is registered; the 2025 run year is not.
    fixture = registry.LegacySPMSource(
        name="fixture-2024",
        source_sha256=shas[2024],
        spm_universe_rule="acs_household_population",
    )
    monkeypatch.setattr(
        registry, "LEGACY_SPM_SOURCES", (*registry.LEGACY_SPM_SOURCES, fixture)
    )
    assert us_model.legacy_spm_source(shas[2025]) is None

    with pytest.raises(ValueError, match="do not support legacy SPM declarations"):
        us_model.managed_microsimulation(dataset="populace_us_2024", years=[2025])
    with pytest.raises(ValueError, match="do not support legacy SPM declarations"):
        Simulation(dataset=annual, tax_benefit_model_version=us_model.us_latest).run()


def test_annual_years_at_one_repository_path_never_share_a_cache_entry(
    monkeypatch, tmp_path
):
    """A run loads several years at once, so each year keeps its own cached file."""
    import hashlib
    from pathlib import Path

    contents = {2024: b"base year bytes", 2025: b"projected year bytes"}
    payload = annual_manifest().model_dump(mode="json")
    for year, content in contents.items():
        payload["datasets"][f"populace_us_{year}"].update(
            path="annual/populace_us.h5",
            revision=f"release-{year}",
            sha256=hashlib.sha256(content).hexdigest(),
        )
    payload["datasets"]["plain"] = {
        "path": "plain.h5",
        "revision": "plain-release",
        "sha256": "c" * 64,
    }
    manifest = CountryReleaseManifest.model_validate(payload)
    specs = {
        year: materialization._resolve_bundle_dataset(
            "us", f"populace_us_{year}", data_dir=tmp_path, manifest=manifest
        )
        for year in contents
    }
    assert specs[2024].destination != specs[2025].destination
    for spec in specs.values():
        assert spec.destination.name == "populace_us.h5"
        assert spec.destination.is_relative_to(
            tmp_path / materialization.ANNUAL_SOURCE_CACHE_DIR
        )
    # An artifact outside every annual family keeps its release-path cache.
    plain = materialization._resolve_bundle_dataset(
        "us", "plain", data_dir=tmp_path, manifest=manifest
    )
    assert plain.destination == tmp_path / "plain.h5"

    class Response:
        status_code = 200

        def __init__(self, content):
            self.content = content

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size):
            yield self.content

    def get(url, **kwargs):
        return Response(contents[2024 if "release-2024" in url else 2025])

    monkeypatch.setattr(materialization.requests, "get", get)
    loaded = {
        year: materialization._reuse_or_download_bundle_files(spec)
        for year, spec in specs.items()
    }
    # Fetching 2025 leaves the 2024 file in place.
    for year, result in loaded.items():
        assert Path(result.path).read_bytes() == contents[year]


def test_annual_caches_refuse_outputs_a_fresh_run_would_refuse(monkeypatch, tmp_path):
    """Neither cache serves an output whose inputs a fresh run now refuses."""
    import policyengine.tax_benefit_models.us.legacy_spm.registry as registry
    from policyengine.core import Simulation, StaleOutputError

    us_model, us_datasets, shas = _serve_two_year_annual_family(
        monkeypatch, tmp_path, {}
    )
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025]
            ).values()
        )
    )
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "resolve_entity_variables",
        lambda self, simulation: {"person": ["age"]},
    )
    ran = Simulation(dataset=annual, tax_benefit_model_version=us_model.us_latest)
    ran.run()
    ran.save()

    def fresh():
        return Simulation(
            id=ran.id, dataset=annual, tax_benefit_model_version=us_model.us_latest
        )

    assert us_model.us_latest._matches_cached_output(fresh(), ran)
    fresh().load()

    # The 2024 history file is registered as a legacy SPM source after the run.
    fixture = registry.LegacySPMSource(
        name="fixture-2024",
        source_sha256=shas[2024],
        spm_universe_rule="acs_household_population",
    )
    monkeypatch.setattr(
        registry, "LEGACY_SPM_SOURCES", (*registry.LEGACY_SPM_SOURCES, fixture)
    )
    assert not us_model.us_latest._matches_cached_output(fresh(), ran)
    with pytest.raises(StaleOutputError, match="cannot be reused"):
        fresh().load()
    with pytest.raises(ValueError, match="do not support legacy SPM declarations"):
        fresh().run()


def test_projected_year_files_must_match_the_installed_engines_series(tmp_path):
    """A year file is read only under the series it was materialized with."""
    import h5py
    from policyengine_core.parameters.operations.get_parameter import get_parameter
    from policyengine_us.system import system

    from policyengine.tax_benefit_models.us.datasets import (
        _validate_annual_materialization,
    )

    def series(name):
        parameter = get_parameter(system.parameters, name)
        return {str(year): float(parameter(f"{year}-01-01")) for year in (2024, 2025)}

    totals = {
        "calibration.gov.cbo.social_security": series(
            "calibration.gov.cbo.social_security"
        )
    }
    indices = {"gov.bls.cpi.cpi_u": series("gov.bls.cpi.cpi_u")}
    _, base = _annual_source(tmp_path, 2024)
    _, source = _annual_source(tmp_path, 2025)
    path = source.path

    # The base year is the certified base and carries no record.
    assert _validate_annual_materialization(base.path, 2024, 2024) is None
    # Another engine version with the same series loads, and is reported.
    _stamp_materialization(
        path, 2025, totals=totals, indices=indices, version="0.0.0-other"
    )
    record = _validate_annual_materialization(path, 2025, 2024)
    assert record["engine"]["version"] == "0.0.0-other"

    changed = {name: dict(values) for name, values in totals.items()}
    changed["calibration.gov.cbo.social_security"]["2025"] *= 1.001
    _stamp_materialization(path, 2025, totals=changed, indices=indices)
    with pytest.raises(
        ValueError, match="series 'calibration.gov.cbo.social_security' is"
    ):
        _validate_annual_materialization(path, 2025, 2024)

    for stamp, error in (
        (
            {
                "totals": {
                    "calibration.gov.cbo.no_such_series": series("gov.bls.cpi.cpi_u")
                }
            },
            "does not have",
        ),
        (
            {
                "indices": {
                    "gov.bls.cpi.cpi_u": {"2025": indices["gov.bls.cpi.cpi_u"]["2025"]}
                }
            },
            "without its 2024 and 2025 values",
        ),
        ({"base_year": 2023}, "no readable materialization record"),
        ({"engine": {"package": "policyengine-uk", "version": "1"}}, "no readable"),
    ):
        _stamp_materialization(path, 2025, **stamp)
        with pytest.raises(ValueError, match=error):
            _validate_annual_materialization(path, 2025, 2024)
    _stamp_materialization(path, 2026)
    with pytest.raises(ValueError, match="no readable materialization record"):
        _validate_annual_materialization(path, 2025, 2024)
    with h5py.File(path, "a") as stream:
        del stream["policyengine_annual_materialization"]
    with pytest.raises(ValueError, match="no readable materialization record"):
        _validate_annual_materialization(path, 2025, 2024)


def test_both_annual_routes_refuse_a_year_file_with_other_series(monkeypatch, tmp_path):
    """Neither route loads a projected year whose series the engine does not share."""
    import importlib

    import policyengine_us

    import policyengine.tax_benefit_models.us.datasets as us_datasets

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    _, first = _annual_source(tmp_path, 2024)
    _, second = _annual_source(tmp_path, 2025)
    _stamp_materialization(
        second.path,
        2025,
        indices={"gov.bls.cpi.cpi_u": {"2024": 1.0, "2025": 1.0}},
    )
    sources = {2024: first, 2025: second}
    for module in (us_model, us_datasets):
        monkeypatch.setattr(
            module, "get_release_manifest", lambda country: annual_manifest()
        )
        monkeypatch.setattr(
            module,
            "materialize_dataset",
            lambda *args, **kwargs: sources[kwargs["year"]],
        )
    with pytest.raises(ValueError, match="series 'gov.bls.cpi.cpi_u' is"):
        us_datasets.ensure_datasets(years=[2025], data_folder=str(tmp_path))

    class Unbuilt:
        def __init__(self, *args, **kwargs):
            raise AssertionError("The engine was built from a refused year file.")

    monkeypatch.setattr(policyengine_us, "Microsimulation", Unbuilt)
    with pytest.raises(ValueError, match="series 'gov.bls.cpi.cpi_u' is"):
        us_model.managed_microsimulation(years=[2025])


def test_manifest_without_annual_families_serializes_without_dataset_years():
    """Non-annual releases keep the payload, and so the digests, they had before."""
    payload = annual_manifest().model_dump(mode="json")
    assert "dataset_years" in payload
    del payload["dataset_years"]
    plain = CountryReleaseManifest.model_validate(payload)
    assert plain.dataset_years == {}
    assert "dataset_years" not in plain.model_dump(mode="json")
    assert "dataset_years" not in plain.model_dump()
    assert "dataset_years" not in plain.model_dump_json()
    assert CountryReleaseManifest.model_validate(plain.model_dump(mode="json")) == plain


def test_annual_manifest_refuses_a_plain_key_for_a_projected_year_file():
    """Only a family loads a projected year, so only its family may pin it."""
    from policyengine.provenance.manifest import _apply_dataset_overlays

    payload = annual_manifest().model_dump(mode="json")
    projected = payload["datasets"]["populace_us_2025"]
    for extra in (
        dict(projected),
        # The same pin under another digest still names that file.
        dict(projected, sha256="e" * 64),
        # The same bytes at another path are the same projected file.
        dict(projected, path="copies/populace_us_2025.h5"),
    ):
        changed = annual_manifest().model_dump(mode="json")
        changed["datasets"]["extra_2025"] = extra
        with pytest.raises(ValidationError, match="projected annual year file"):
            CountryReleaseManifest.model_validate(changed)
    # An overlay is merged before validation, so it is refused the same way.
    overlaid = _apply_dataset_overlays(
        "us",
        annual_manifest().model_dump(mode="json"),
        {"dataset_overlays": {"us": {"extra_2025": dict(projected)}}},
    )
    with pytest.raises(ValidationError, match="projected annual year file"):
        CountryReleaseManifest.model_validate(overlaid)
    # A key beside the certified base stays allowed: the base has no record.
    payload["datasets"]["extra_2024"] = dict(payload["datasets"]["populace_us_2024"])
    assert "extra_2024" in CountryReleaseManifest.model_validate(payload).datasets


@pytest.mark.parametrize("change", ["twin_family", "twin_in_family", "key_twice"])
def test_annual_manifest_requires_one_file_per_year_slot(change):
    payload = annual_manifest().model_dump(mode="json")
    datasets, years = payload["datasets"], payload["dataset_years"]
    if change == "twin_family":
        datasets["microcosm_us_2024"] = dict(datasets["populace_us_2024"])
        years["microcosm_us_2024"] = {"2024": "microcosm_us_2024"}
        error = "pin one file"
    elif change == "twin_in_family":
        datasets["populace_us_2025"] = dict(datasets["populace_us_2024"])
        error = "pin one file"
    else:
        years["populace_us_2024"]["2026"] = "populace_us_2025"
        error = "one dataset for two years"
    with pytest.raises(ValidationError, match=error):
        CountryReleaseManifest.model_validate(payload)


def test_region_path_shared_across_revisions_resolves_to_the_default(monkeypatch):
    """A family's years may share one path; the national region keeps the base."""
    import policyengine.provenance.manifest as manifest_module

    payload = annual_manifest().model_dump(mode="json")
    for year in (2024, 2025):
        payload["datasets"][f"populace_us_{year}"].update(
            path="annual/populace_us.h5", revision=f"release-{year}"
        )
    # The projected year comes first.
    payload["datasets"] = dict(reversed(list(payload["datasets"].items())))
    payload["region_datasets"] = {
        "national": {"path_template": "annual/populace_us.h5"},
        "ambiguous": {"path_template": "plain/shared.h5"},
    }
    for name, revision in (("plain_a", "a"), ("plain_b", "b")):
        payload["datasets"][name] = {
            "path": "plain/shared.h5",
            "revision": revision,
            "sha256": revision * 64,
        }
    manifest = CountryReleaseManifest.model_validate(payload)
    assert list(manifest.datasets)[0] == "populace_us_2025"
    monkeypatch.setattr(manifest_module, "get_release_manifest", lambda c: manifest)

    national = manifest_module.resolve_region_dataset_path("us", "national")
    assert national == (
        "hf://policyengine/populace-us/annual/populace_us.h5@release-2024"
    )
    assert national == manifest.default_dataset_uri
    with pytest.raises(ValueError, match="matches several pinned datasets"):
        manifest_module.resolve_region_dataset_path("us", "ambiguous")


@pytest.mark.parametrize(
    "path",
    [
        pytest.param(".annual-sources/key/annual/plain.h5", id="exact"),
        # Names a case-insensitive volume may treat as the same folder.
        pytest.param(".ANNUAL-SOURCES/key/annual/plain.h5", id="case"),
        pytest.param(".annual-\u017fources/key/annual/plain.h5", id="long_s"),
        pytest.param(".annual\u200d-sources/key/annual/plain.h5", id="zwj"),
        pytest.param("\ufeff.annual-sources/key/annual/plain.h5", id="bom"),
        pytest.param(".annual-sources\ufe0f/key/annual/plain.h5", id="vs16"),
        pytest.param(".annual\u034f-sources/key/annual/plain.h5", id="cgj"),
        pytest.param(".annual-sources\U000e0100/key/annual/plain.h5", id="vs17"),
        # A format character outside the default-ignorable set.
        pytest.param(".annual-sources\ufff9/key/annual/plain.h5", id="format"),
        pytest.param(".annual-sources./key/annual/plain.h5", id="trailing_dot"),
    ],
)
def test_release_paths_cannot_start_in_the_annual_source_cache(tmp_path, path):
    payload = annual_manifest().model_dump(mode="json")
    payload["datasets"]["plain"] = {
        "path": path,
        "revision": "plain-release",
        "sha256": "c" * 64,
    }
    manifest = CountryReleaseManifest.model_validate(payload)
    with pytest.raises(materialization.DatasetMaterializationError, match="reserved"):
        materialization._resolve_bundle_dataset(
            "us", "plain", data_dir=tmp_path, manifest=manifest
        )


def test_release_paths_may_hold_the_cache_name_below_their_first_folder(tmp_path):
    """Only the data folder's own .annual-sources folder is the cache."""
    payload = annual_manifest().model_dump(mode="json")
    payload["datasets"]["plain"] = {
        "path": "release/.annual-sources/plain.h5",
        "revision": "plain-release",
        "sha256": "c" * 64,
    }
    payload["datasets"]["populace_us_2025"]["path"] = (
        "annual/.annual-sources/populace_us_2025.h5"
    )
    manifest = CountryReleaseManifest.model_validate(payload)

    plain = materialization._resolve_bundle_dataset(
        "us", "plain", data_dir=tmp_path, manifest=manifest
    )
    annual = materialization._resolve_bundle_dataset(
        "us", "populace_us_2025", data_dir=tmp_path, manifest=manifest
    )

    assert plain.destination == tmp_path / "release" / ".annual-sources" / "plain.h5"
    assert annual.destination == tmp_path.joinpath(
        *materialization._annual_cache_folder(manifest, "populace_us_2025").parts,
        "annual",
        ".annual-sources",
        "populace_us_2025.h5",
    )


@pytest.mark.parametrize(
    "first",
    [
        pytest.param(".annual-sources", id="exact"),
        pytest.param(".ANNUAL-SOURCES", id="case"),
        pytest.param(".annual\u200d-sources", id="zwj"),
    ],
)
def test_annual_release_paths_may_start_with_the_cache_folder_name(tmp_path, first):
    """An annual entry's release path sits inside its key folder, not the data folder's top."""
    payload = annual_manifest().model_dump(mode="json")
    payload["datasets"]["populace_us_2025"]["path"] = f"{first}/populace_us_2025.h5"
    manifest = CountryReleaseManifest.model_validate(payload)

    annual = materialization._resolve_bundle_dataset(
        "us", "populace_us_2025", data_dir=tmp_path, manifest=manifest
    )
    assert annual.destination == tmp_path.joinpath(
        *materialization._annual_cache_folder(manifest, "populace_us_2025").parts,
        first,
        "populace_us_2025.h5",
    )


def test_annual_routes_refuse_a_record_linked_from_another_file(monkeypatch, tmp_path):
    """The certified SHA-256 covers the file's bytes, not bytes it links to."""
    import importlib

    import h5py
    import policyengine_us

    import policyengine.tax_benefit_models.us.datasets as us_datasets

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    _, first = _annual_source(tmp_path, 2024)
    _, second = _annual_source(tmp_path, 2025)
    receipt = tmp_path / "receipt.h5"
    _stamp_materialization(receipt, 2025)
    with h5py.File(second.path, "a") as stream:
        del stream["policyengine_annual_materialization"]
        stream["policyengine_annual_materialization"] = h5py.ExternalLink(
            str(receipt), "/policyengine_annual_materialization"
        )
    with pytest.raises(ValueError, match="must be self-contained"):
        us_datasets._validate_annual_file_year(second.path, 2025)

    sources = {2024: first, 2025: second}
    for module in (us_model, us_datasets):
        monkeypatch.setattr(
            module, "get_release_manifest", lambda country: annual_manifest()
        )
        monkeypatch.setattr(
            module,
            "materialize_dataset",
            lambda *args, **kwargs: sources[kwargs["year"]],
        )
    with pytest.raises(ValueError, match="must be self-contained"):
        us_datasets.ensure_datasets(years=[2025], data_folder=str(tmp_path))

    class Unbuilt:
        def __init__(self, *args, **kwargs):
            raise AssertionError("The engine was built from a refused year file.")

    monkeypatch.setattr(policyengine_us, "Microsimulation", Unbuilt)
    with pytest.raises(ValueError, match="must be self-contained"):
        us_model.managed_microsimulation(years=[2025])


def test_projected_year_record_must_name_real_series(tmp_path):
    """A record that names no series, or not as numbers by year, checks nothing."""
    import re

    from policyengine.tax_benefit_models.us.datasets import (
        _validate_annual_materialization,
    )

    _, source = _annual_source(tmp_path, 2025)
    path = source.path
    cpi = _installed_series("gov.bls.cpi.cpi_u", 2024, 2025)
    flat = "gov.contrib.ubi_center.basic_income.amount.person.flat"
    salt = "gov.irs.deductions.itemized.salt_and_real_estate.cap.HEAD_OF_HOUSEHOLD"
    salt_values = _installed_series(salt, 2024, 2025)
    assert _installed_series(salt, 2017) == {"2017": float("inf")}
    _stamp_materialization(
        path, 2025, totals={flat: {"2024": 0, "2025": 0.0}}, indices={}
    )
    assert _validate_annual_materialization(path, 2025, 2024)["totals"] == {
        flat: {"2024": 0, "2025": 0.0}
    }
    _stamp_materialization(path, 2025, indices={"gov.bls.cpi.cpi_u": cpi})
    assert _validate_annual_materialization(path, 2025, 2024)["indices"] == {
        "gov.bls.cpi.cpi_u": cpi
    }
    for stamp, error in (
        ({"totals": {}, "indices": {}}, "no readable materialization record"),
        ({"version": " "}, "no readable materialization record"),
        (
            {"indices": {"gov.bls.cpi.cpi_u": {**cpi, "2025": str(cpi["2025"])}}},
            f"series 'gov.bls.cpi.cpi_u' is .* gives {re.escape(repr(cpi['2025']))}",
        ),
        # The flat basic income is 0, which a boolean false equals.
        (
            {"totals": {flat: {"2024": 0, "2025": False}}},
            f"series {flat!r} is",
        ),
        # The SALT cap was unlimited in 2017, which an infinity equals.
        (
            {"totals": {salt: {**salt_values, "2017": float("inf")}}},
            f"series {salt!r} is",
        ),
        (
            {"indices": {"gov.bls.cpi.cpi_u": {**cpi, "02025": cpi["2025"]}}},
            "series 'gov.bls.cpi.cpi_u' is",
        ),
    ):
        _stamp_materialization(path, 2025, **stamp)
        with pytest.raises(ValueError, match=error):
            _validate_annual_materialization(path, 2025, 2024)


def test_projected_year_record_refuses_an_integer_too_large_for_a_float(tmp_path):
    """The message for a value no float holds still gives the engine's value."""
    import re

    from policyengine.tax_benefit_models.us.datasets import (
        _validate_annual_materialization,
    )

    _, source = _annual_source(tmp_path, 2025)
    cpi = _installed_series("gov.bls.cpi.cpi_u", 2024, 2025)
    _stamp_materialization(
        source.path, 2025, indices={"gov.bls.cpi.cpi_u": {**cpi, "2025": 10**400}}
    )
    with pytest.raises(
        ValueError,
        match=f"series 'gov.bls.cpi.cpi_u' is .* gives {re.escape(repr(cpi['2025']))}",
    ):
        _validate_annual_materialization(source.path, 2025, 2024)


def test_a_declared_base_with_a_projection_record_is_refused(monkeypatch, tmp_path):
    """A projected file declared as a family's base would skip the series check."""
    import importlib

    import policyengine_us

    import policyengine.tax_benefit_models.us.datasets as us_datasets

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")
    _, base = _annual_source(tmp_path, 2024)
    _, projected = _annual_source(tmp_path, 2025)
    assert us_datasets._validate_annual_materialization(base.path, 2024, 2024) is None
    with pytest.raises(ValueError, match="not a certified base"):
        us_datasets._validate_annual_materialization(projected.path, 2025, 2025)

    payload = annual_manifest().model_dump(mode="json")
    payload["dataset_years"] = {"populace_us_2025": {"2025": "populace_us_2025"}}
    manifest = CountryReleaseManifest.model_validate(payload)
    for module in (us_model, us_datasets):
        monkeypatch.setattr(module, "get_release_manifest", lambda country: manifest)
        monkeypatch.setattr(
            module, "materialize_dataset", lambda *args, **kwargs: projected
        )
    with pytest.raises(ValueError, match="not a certified base"):
        us_datasets.ensure_datasets(
            datasets=["populace_us_2025"], years=[2025], data_folder=str(tmp_path)
        )

    class Unbuilt:
        def __init__(self, *args, **kwargs):
            raise AssertionError("The engine was built from a refused year file.")

    monkeypatch.setattr(policyengine_us, "Microsimulation", Unbuilt)
    with pytest.raises(ValueError, match="not a certified base"):
        us_model.managed_microsimulation(dataset="populace_us_2025", years=[2025])


def test_annual_output_identity_moved_with_the_series_check(monkeypatch, tmp_path):
    """Outputs saved before year files were checked against the series are not reused."""
    from policyengine.core import Simulation

    us_model, us_datasets, _ = _serve_two_year_annual_family(monkeypatch, tmp_path, {})
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025], data_folder=str(tmp_path)
            ).values()
        )
    )
    simulation = Simulation(
        dataset=annual, tax_benefit_model_version=us_model.us_latest
    )
    current = us_datasets._derived_cache_identity()
    assert current["format"] == 2
    checked = simulation.storage_id
    monkeypatch.setattr(
        us_datasets, "_derived_cache_identity", lambda: {**current, "format": 1}
    )
    assert simulation.storage_id != checked


def test_certification_omits_an_empty_producer_annual_map():
    """A producer's empty map certifies the payload a release without one gets."""
    from policyengine.provenance.certification import (
        CertificationError,
        build_country_manifest_payload,
    )
    from policyengine.provenance.manifest import DataReleaseManifest

    country = annual_manifest()

    def kwargs(dataset_years):
        producer = DataReleaseManifest(
            schema_version=1,
            data_package={"name": "microcosm-data", "version": "0.1.0"},
            default_datasets={"national": country.default_dataset},
            artifacts={
                name: {
                    "kind": "dataset",
                    "repo_id": country.data_package.repo_id,
                    **reference.model_dump(exclude_none=True),
                }
                for name, reference in country.datasets.items()
            },
            metadata={"dataset_years": dataset_years},
        )
        return dict(
            country="us",
            manifest=producer,
            uri_parts={
                "repo_id": country.data_package.repo_id,
                "repo_type": "dataset",
                "path": "releases/test/release_manifest.json",
                "revision": "release",
            },
            policyengine_version="6.0.0",
            model_package="policyengine-us",
            model_version="2.2.1",
            model_wheel={},
        )

    assert "dataset_years" not in build_country_manifest_payload(**kwargs({}))
    for invalid in (None, [], ""):
        with pytest.raises(CertificationError, match="must map families"):
            build_country_manifest_payload(**kwargs(invalid))


@pytest.mark.parametrize("year", [2024, 2025])
def test_managed_long_term_loader_refuses_annual_members(monkeypatch, year):
    """An annual member loads only through its family, which checks its record."""
    import policyengine.tax_benefit_models.us.datasets as us_datasets

    monkeypatch.setattr(
        us_datasets, "get_release_manifest", lambda country: annual_manifest()
    )
    monkeypatch.setattr(us_datasets, "_require_us_data_certification", lambda: None)
    materialize = Mock(side_effect=AssertionError("fetched an annual member"))
    monkeypatch.setattr(us_datasets, "materialize_dataset", materialize)

    with pytest.raises(ValueError, match="annual dataset family member"):
        us_datasets.load_managed_long_term_datasets(
            years=[year], dataset_name="populace_us", require_metadata=False
        )
    materialize.assert_not_called()


def test_ordinary_run_fetches_history_into_the_selected_data_folder(
    monkeypatch, tmp_path
):
    """Earlier years come from the folder the selected year was loaded from."""
    from policyengine.core import Simulation

    data_folder = tmp_path / "cache"
    us_model, us_datasets, _ = _serve_two_year_annual_family(
        monkeypatch, tmp_path, {}, data_folder=data_folder
    )
    history = Mock(side_effect=us_model.materialize_dataset)
    monkeypatch.setattr(us_model, "materialize_dataset", history)
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "resolve_entity_variables",
        lambda self, simulation: {"person": ["age"]},
    )
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"],
                years=[2025],
                data_folder=str(data_folder),
            ).values()
        )
    )
    Simulation(dataset=annual, tax_benefit_model_version=us_model.us_latest).run()

    assert [(call.args, call.kwargs) for call in history.call_args_list] == [
        (("us", "populace_us_2024"), {"year": 2024, "data_dir": data_folder})
    ]


@pytest.mark.parametrize(
    "release",
    [
        # A release path may hold a folder of the cache's name below its first
        # part, and an annual one may start with it.
        pytest.param("annual/.annual-sources/populace_us_2025.h5", id="nested"),
        pytest.param(".annual-sources/populace_us_2025.h5", id="first"),
    ],
)
def test_annual_data_folder_is_what_precedes_the_cache_entry(tmp_path, release):
    """The data folder comes from the file's exact cache entry, never a guess."""
    import importlib
    from pathlib import Path, PurePosixPath

    us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")

    payload = annual_manifest().model_dump(mode="json")
    payload["datasets"]["populace_us_2025"]["path"] = release
    manifest = CountryReleaseManifest.model_validate(payload)
    key = "populace_us_2025"
    entry = (
        *materialization._annual_cache_folder(manifest, key).parts,
        *PurePosixPath(manifest.datasets[key].path).parts,
    )
    data = tmp_path / "data"
    assert us_model._annual_data_dir(str(data.joinpath(*entry)), manifest, key) == data
    assert us_model._annual_data_dir(str(Path(*entry)), manifest, key) == Path(".")
    # A file cached under another key (a release that added a metadata digest
    # or changed the repository type) still names its data folder.
    other_key = data.joinpath(".annual-sources", "0" * 64, *entry[2:])
    assert us_model._annual_data_dir(str(other_key), manifest, key) == data
    default = materialization.DEFAULT_DATA_DIR
    for filepath in (
        None,
        str(tmp_path / "elsewhere.h5"),
        entry[-1],
        str(data.joinpath(".annual-sources", "not-a-cache-key", *entry[2:])),
        # A key one character short, and one with a letter that is not hex.
        str(data.joinpath(".annual-sources", "0" * 63, *entry[2:])),
        str(data.joinpath(".annual-sources", "0" * 63 + "g", *entry[2:])),
        str(data.joinpath("annual-sources", *entry[1:])),
        str(data.joinpath(*entry[:-1], "populace_us_2024.h5")),
    ):
        assert us_model._annual_data_dir(filepath, manifest, key) == default
    assert us_model._annual_data_dir(str(data.joinpath(*entry)), manifest, "x") == (
        default
    )


@pytest.mark.parametrize("shape", ["another_uri", "default_uri"])
def test_a_release_with_annual_families_refuses_uri_spelled_keys(
    monkeypatch, tmp_path, shape
):
    """A key spelled as a URI could select another artifact under its own pins."""
    import policyengine.provenance.manifest as manifest_module

    manifest = annual_manifest()
    # The default URI resolves through this fixture, not the installed bundle.
    monkeypatch.setattr(manifest_module, "get_release_manifest", lambda c: manifest)
    payload = manifest.model_dump(mode="json")
    if shape == "another_uri":
        uri = "hf://policyengine/populace-us/annual/populace_us_2025.h5@annual-release"
        payload["datasets"][uri] = {
            "path": "plain/other.h5",
            "revision": "plain-release",
            "sha256": "c" * 64,
        }
    else:
        # A second family keyed by the default artifact's URI, with another base.
        uri = manifest.default_dataset_uri
        default = materialization._resolve_bundle_dataset(
            "us", manifest.default_dataset, data_dir=tmp_path, manifest=manifest
        )
        assert uri == default.source_uri
        payload["datasets"][uri] = {
            "path": "other/base_2024.h5",
            "revision": "other-release",
            "sha256": "d" * 64,
        }
        payload["dataset_years"][uri] = {"2024": uri}
    with pytest.raises(ValidationError, match="spelled as URIs"):
        CountryReleaseManifest.model_validate(payload)

    # A release without annual families keeps such a key, as before.
    payload.pop("dataset_years")
    assert uri in CountryReleaseManifest.model_validate(payload).datasets


@pytest.mark.parametrize(
    "pin",
    [
        pytest.param(None, id="missing"),
        pytest.param("hf://example/repo/annual-2025.h5@release", id="string"),
        pytest.param(["uri", "sha256"], id="list"),
    ],
)
def test_annual_pin_check_refuses_a_malformed_pin(tmp_path, pin):
    """A year whose recorded pin is absent or not a mapping names no file."""
    import hashlib

    from policyengine.provenance.dataset_materialization import (
        DatasetSource,
        MaterializedDataset,
    )
    from policyengine.tax_benefit_models.us.datasets import _require_annual_pin

    path = tmp_path / "annual-2025.h5"
    path.write_bytes(b"annual 2025")
    uri = "hf://example/repo/annual-2025.h5@release"
    sha256 = hashlib.sha256(path.read_bytes()).hexdigest()
    source = DatasetSource(
        source_uri=uri,
        path=str(path),
        bundle_dataset=MaterializedDataset(
            data_package_name="microcosm-data",
            repo_type="dataset",
            revision="release",
            source_uri=uri,
            sha256=sha256,
            path=path,
        ),
    )
    _require_annual_pin(source, {"uri": uri, "sha256": sha256}, 2025)
    with pytest.raises(ValueError, match="does not match the pin"):
        _require_annual_pin(source, pin, 2025)


@pytest.mark.parametrize("mismatch", ["uri", "sha256"])
def test_annual_routes_refuse_a_file_other_than_the_year_pin(
    monkeypatch, tmp_path, mismatch
):
    """Every route checks that each year's file is the one its family pins."""
    import hashlib
    from pathlib import Path

    import pandas as pd

    from policyengine.core import Simulation
    from policyengine.provenance.dataset_materialization import (
        DatasetSource,
        MaterializedDataset,
    )

    us_model, us_datasets, _ = _serve_two_year_annual_family(monkeypatch, tmp_path, {})
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "resolve_entity_variables",
        lambda self, simulation: {"person": ["age"]},
    )
    # Built before the substitution; Simulation.run() fetches 2024 as history.
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025], data_folder=str(tmp_path)
            ).values()
        )
    )
    served = us_datasets.materialize_dataset
    genuine = served(year=2024)
    if mismatch == "sha256":
        # Another 2024 base, under the genuine URI, with other values.
        path = tmp_path / "other-2024.h5"
        with pd.HDFStore(genuine.path, "r") as stored, pd.HDFStore(path, "w") as copy:
            for key in stored.keys():
                frame = stored[key]
                copy[key] = frame.assign(age=[60, 61]) if key == "/person" else frame
        uri = genuine.source_uri
    else:
        # The genuine base's bytes, fetched under another URI.
        path = Path(genuine.path)
        uri = "hf://policyengine/populace-us/other/base_2024.h5@other-release"
    substitute = DatasetSource(
        source_uri=uri,
        path=str(path),
        bundle_dataset=MaterializedDataset(
            data_package_name="microcosm-data",
            repo_type="dataset",
            revision="other-release",
            source_uri=uri,
            sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            path=path,
        ),
    )
    for module in (us_model, us_datasets):
        monkeypatch.setattr(
            module,
            "materialize_dataset",
            lambda *args, **kwargs: (
                substitute if kwargs["year"] == 2024 else served(*args, **kwargs)
            ),
        )

    with pytest.raises(ValueError, match="does not match the pin"):
        us_datasets.ensure_datasets(
            datasets=["populace_us_2024"], years=[2024], data_folder=str(tmp_path)
        )
    with pytest.raises(ValueError, match="does not match the pin"):
        us_model.managed_microsimulation(dataset="populace_us_2024", years=[2024])
    with pytest.raises(ValueError, match="no longer matches recorded history pins"):
        Simulation(dataset=annual, tax_benefit_model_version=us_model.us_latest).run()


def test_a_rebuilt_annual_dataset_checks_its_file_before_reading_it(
    monkeypatch, tmp_path
):
    """A dataset restored from its description gets no table its loader refuses."""
    us_model, us_datasets, _ = _serve_two_year_annual_family(monkeypatch, tmp_path, {})
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025], data_folder=str(tmp_path)
            ).values()
        )
    )
    description = annual.model_dump(exclude={"data"})
    rebuilt = us_datasets.PolicyEngineUSDataset.model_validate(description)
    assert rebuilt.data.person.equals(annual.data.person)

    for check in ("_validate_annual_file_year", "_validate_annual_materialization"):
        with monkeypatch.context() as patched:
            patched.setattr(
                us_datasets, check, Mock(side_effect=ValueError(f"{check} ran"))
            )
            with pytest.raises(ValueError, match=f"{check} ran"):
                us_datasets.PolicyEngineUSDataset.model_validate(description)

    # The file now holds a record the loader refuses, and other bytes.
    _stamp_materialization(annual.filepath, 2025, totals={}, indices={})
    with pytest.raises(ValueError, match="does not match its recorded SHA-256"):
        us_datasets.PolicyEngineUSDataset.model_validate(description)
    with pytest.raises(ValueError, match="does not match its recorded SHA-256"):
        rebuilt.load()
    # No context a caller passes skips the check.
    with pytest.raises(ValueError, match="does not match its recorded SHA-256"):
        us_datasets.PolicyEngineUSDataset.model_validate(
            description, context={"policyengine_annual_loader_checked": True}
        )


@pytest.mark.parametrize("damage", ["year", "receipt", "link", "no_pin"])
def test_a_rebuilt_annual_dataset_checks_a_file_that_matches_its_pin(
    monkeypatch, tmp_path, damage
):
    """With its pin moved to a changed file, the file's own checks still refuse it."""
    import hashlib
    from pathlib import Path

    import h5py
    import pandas as pd

    _, us_datasets, _ = _serve_two_year_annual_family(monkeypatch, tmp_path, {})
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025], data_folder=str(tmp_path)
            ).values()
        )
    )
    description = annual.model_dump(exclude={"data"})
    pins = description["metadata"]["annual_input_sources"]
    path = Path(annual.filepath)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    cpi = _installed_series("gov.bls.cpi.cpi_u", 2024, 2025)
    changed = {"gov.bls.cpi.cpi_u": {**cpi, "2025": cpi["2025"] * 1.01}}
    if damage == "year":
        with pd.HDFStore(path, "a") as store:
            store["_time_period"] = pd.Series([2024])
        error = r"_time_period=\[2024\], expected 2025"
    elif damage == "receipt":
        _stamp_materialization(path, 2025, indices=changed)
        error = "series 'gov.bls.cpi.cpi_u' is"
    elif damage == "link":
        # A link and a changed record: the link is refused before the record is read.
        with h5py.File(tmp_path / "elsewhere.h5", "w") as other:
            other["values"] = [1]
        with h5py.File(path, "a") as stream:
            stream["linked"] = h5py.ExternalLink(
                str(tmp_path / "elsewhere.h5"), "/values"
            )
        _stamp_materialization(path, 2025, indices=changed)
        error = "must be self-contained"
    else:
        del pins["2025"]
        error = "has no recorded pin for 2025"
    if damage != "no_pin":
        pins["2025"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        assert pins["2025"]["sha256"] != before

    with pytest.raises(ValueError, match=error):
        us_datasets.PolicyEngineUSDataset.model_validate(description)


def test_the_annual_loader_reads_its_checked_file_without_load(monkeypatch, tmp_path):
    """load() takes no options, and the annual loader reads its checked file itself."""
    import inspect
    from pathlib import Path

    _, us_datasets, _ = _serve_two_year_annual_family(monkeypatch, tmp_path, {})
    assert list(
        inspect.signature(us_datasets.PolicyEngineUSDataset.load).parameters
    ) == ["self"]
    calls = []

    class Override(us_datasets.PolicyEngineUSDataset):
        def load(self):
            calls.append(self.filepath)

    base = str(tmp_path / "population-2024.h5")
    Override(
        id="override", name="override", description="override", filepath=base, year=2024
    )
    assert calls == [base]

    monkeypatch.setattr(
        us_datasets.PolicyEngineUSDataset,
        "load",
        Mock(side_effect=AssertionError("load() ran")),
    )
    read = Mock(wraps=us_datasets._read_us_dataset_file)
    monkeypatch.setattr(us_datasets, "_read_us_dataset_file", read)
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025], data_folder=str(tmp_path)
            ).values()
        )
    )
    assert annual.data is not None
    assert annual.metadata["annual_dataset_family"] == "populace_us_2024"
    assert [call.args[:2] for call in read.call_args_list] == [
        (Path(annual.filepath), 2025)
    ]


@pytest.mark.parametrize("damage", ["record", "link"])
def test_ordinary_run_refuses_a_damaged_history_year(monkeypatch, tmp_path, damage):
    """Simulation.run() checks each earlier year it reads, not only the selected one."""
    import h5py

    from policyengine.core import Simulation

    us_model, us_datasets, _ = _serve_two_year_annual_family(monkeypatch, tmp_path, {})
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "resolve_entity_variables",
        lambda self, simulation: {"person": ["age"]},
    )
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025], data_folder=str(tmp_path)
            ).values()
        )
    )
    # The served history source keeps its recorded digest, so only the
    # file checks can find the damage.
    base = tmp_path / "population-2024.h5"
    if damage == "record":
        _stamp_materialization(base, 2024)
        error = "not a certified base"
    else:
        with h5py.File(tmp_path / "elsewhere.h5", "w") as other:
            other["values"] = [1]
        with h5py.File(base, "a") as stream:
            stream["linked"] = h5py.ExternalLink(
                str(tmp_path / "elsewhere.h5"), "/values"
            )
        error = "must be self-contained"

    with pytest.raises(ValueError, match=error):
        Simulation(dataset=annual, tax_benefit_model_version=us_model.us_latest).run()


@pytest.mark.parametrize("damage", ["series", "unrecorded", "link"])
def test_ordinary_run_refuses_a_damaged_projected_history_year(
    monkeypatch, tmp_path, damage
):
    """A projected year between the base and the run year is checked as it is read."""
    import h5py

    from policyengine.core import Simulation

    us_model, us_datasets, _ = _serve_two_year_annual_family(
        monkeypatch, tmp_path, {}, years=(2024, 2025, 2026)
    )
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "resolve_entity_variables",
        lambda self, simulation: {"person": ["age"]},
    )
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2026], data_folder=str(tmp_path)
            ).values()
        )
    )
    assert sorted(annual.metadata["annual_input_sources"]) == ["2024", "2025", "2026"]
    Simulation(dataset=annual, tax_benefit_model_version=us_model.us_latest).run()

    # The served history source keeps its recorded digest, so only the
    # file checks can find the damage.
    middle = tmp_path / "population-2025.h5"
    if damage == "series":
        cpi = _installed_series("gov.bls.cpi.cpi_u", 2024, 2025)
        _stamp_materialization(
            middle,
            2025,
            indices={"gov.bls.cpi.cpi_u": {**cpi, "2025": cpi["2025"] * 1.01}},
        )
        error = "series 'gov.bls.cpi.cpi_u' is"
    elif damage == "unrecorded":
        with h5py.File(middle, "a") as stream:
            del stream["policyengine_annual_materialization"]
        error = "no readable materialization record"
    else:
        with h5py.File(tmp_path / "elsewhere.h5", "w") as other:
            other["values"] = [1]
        with h5py.File(middle, "a") as stream:
            stream["linked"] = h5py.ExternalLink(
                str(tmp_path / "elsewhere.h5"), "/values"
            )
        error = "must be self-contained"

    with pytest.raises(ValueError, match=error):
        Simulation(dataset=annual, tax_benefit_model_version=us_model.us_latest).run()


def test_an_output_saved_before_the_series_check_is_run_again(monkeypatch, tmp_path):
    """Simulation.ensure() restores a format-1 annual output only under format 1."""
    import policyengine.core.simulation as simulation_module
    from policyengine.core import Simulation
    from policyengine.core.cache import LRUCache
    from policyengine.tax_benefit_models.common.model_version import (
        output_dataset_filepath,
    )

    monkeypatch.setattr(simulation_module, "_cache", LRUCache(max_size=100))

    us_model, us_datasets, _ = _serve_two_year_annual_family(monkeypatch, tmp_path, {})
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "resolve_entity_variables",
        lambda self, simulation: {"person": ["age"]},
    )
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"], years=[2025], data_folder=str(tmp_path)
            ).values()
        )
    )
    identity = us_datasets._derived_cache_identity
    runs = []
    loads = []
    run = us_model.PolicyEngineUSLatest.run
    load = us_model.PolicyEngineUSLatest.load

    def counted_run(self, simulation):
        runs.append(simulation.storage_id)
        return run(self, simulation)

    def counted_load(self, simulation):
        load(self, simulation)
        loads.append(simulation.output_dataset.filepath)

    monkeypatch.setattr(us_model.PolicyEngineUSLatest, "run", counted_run)
    monkeypatch.setattr(us_model.PolicyEngineUSLatest, "load", counted_load)

    def ensure(format_number=None):
        # Each lookup starts from disk, never from the in-memory cache.
        simulation_module._cache.clear()
        with monkeypatch.context() as patched:
            if format_number is not None:
                patched.setattr(
                    us_datasets,
                    "_derived_cache_identity",
                    lambda: {**identity(), "format": format_number},
                )
            simulation = Simulation(
                id="saved-annual-output",
                dataset=annual,
                tax_benefit_model_version=us_model.us_latest,
            )
            simulation.ensure()
            # The storage ID depends on the format, so read it under the patch.
            return (
                simulation,
                simulation.storage_id,
                output_dataset_filepath(simulation),
            )

    _, first_id, saved = ensure(1)
    assert runs == [first_id] and loads == [] and saved.exists()
    # Under the old format the saved output is found on disk and restored.
    restored, restored_id, path = ensure(1)
    assert restored_id == first_id and path == saved and runs == [first_id]
    assert loads == [str(saved)]
    assert restored.output_dataset.filepath == str(saved)
    # Under the current format it is not, so the run happens again.
    _, current_id, path = ensure()
    assert current_id != first_id and path != saved and path.exists()
    assert runs == [first_id, current_id]
    assert loads == [str(saved)]


@pytest.mark.parametrize("release_folder", ["annual", "annual/.annual-sources"])
def test_ordinary_run_reuses_history_cached_in_the_selected_data_folder(
    monkeypatch, tmp_path, release_folder
):
    """With both years cached in the caller's data folder, a run downloads no file."""
    from policyengine.core import Simulation

    online = materialization.requests.get
    us_model, us_datasets, shas = _serve_two_year_annual_family(
        monkeypatch, tmp_path, {}
    )
    manifest = us_datasets.get_release_manifest("us")
    # A release folder of the cache's name must not hide the data folder.
    for year in (2024, 2025):
        manifest.datasets[
            f"populace_us_{year}"
        ].path = f"{release_folder}/populace_us_{year}.h5"
    contents = {
        year: (tmp_path / f"population-{year}.h5").read_bytes() for year in (2024, 2025)
    }

    class Response:
        status_code = 200

        def __init__(self, content):
            self.content = content

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def raise_for_status(self):
            pass

        def iter_content(self, chunk_size):
            yield self.content

    monkeypatch.setattr(
        materialization.requests,
        "get",
        lambda url, **kwargs: Response(contents[2024 if "2024" in url else 2025]),
    )
    data_folder = tmp_path / "cache"
    for year in contents:
        materialization._reuse_or_download_bundle_files(
            materialization._resolve_bundle_dataset(
                "us", f"populace_us_{year}", data_dir=data_folder, manifest=manifest
            )
        )

    def offline(url, **kwargs):
        # Dataset files must come from the cache. Other requests, such as the
        # data release manifest that run()'s certification reads (once per
        # process), go through as in every other run test, so this test does
        # not depend on an earlier one having cached it.
        if ".h5" in url:
            raise AssertionError(f"downloaded {url}")
        return online(url, **kwargs)

    monkeypatch.setattr(materialization.requests, "get", offline)
    monkeypatch.setattr(materialization, "get_release_manifest", lambda c: manifest)
    monkeypatch.setattr(materialization, "_require_us_data_certification", lambda: None)
    for module in (us_model, us_datasets):
        monkeypatch.setattr(
            module, "materialize_dataset", materialization.materialize_dataset
        )
    monkeypatch.setattr(
        us_model.PolicyEngineUSLatest,
        "resolve_entity_variables",
        lambda self, simulation: {"person": ["age"]},
    )
    monkeypatch.chdir(tmp_path)
    annual = next(
        iter(
            us_datasets.ensure_datasets(
                datasets=["populace_us_2024"],
                years=[2025],
                data_folder=str(data_folder),
            ).values()
        )
    )
    assert annual.filepath.startswith(str(data_folder))
    Simulation(dataset=annual, tax_benefit_model_version=us_model.us_latest).run()
    assert not (tmp_path / "data").exists()
