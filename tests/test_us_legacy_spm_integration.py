"""Backward compatibility with legacy US SPM sources, in real model runs.

#597 keeps ACS group-quarters units out of the SPM measurement; #598 supplies
the certified SPM independence role for ASEC/PUF records. The tests use tiny
synthetic households in California:

- SPM unit 1: an ACS family (adult head, child), receiving housing assistance.
- SPM unit 2: an ACS institutional group-quarters child aged 16.
- SPM unit 3: an ACS noninstitutional group-quarters adult aged 70, receiving
  housing assistance.
- SPM unit 4: an ASEC adult head.
- SPM unit 5: an ASEC teen aged 16, alone in an SPM unit inside household 4,
  whom the certified independence list marks independent.

Without the declarations, units 2 and 5 have no classified adult and stop
every SPM calculation. Synthetic files are served under the registered legacy
source's identity by patching the materialiser, so nothing is downloaded.
"""

from __future__ import annotations

import importlib
import shutil
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import h5py
import numpy as np
import pandas as pd
import pytest
from microdf import MicroDataFrame

pytest.importorskip("policyengine_us")
pytest.importorskip("spm_calculator.policyengine_adapter")

import policyengine as pe  # noqa: E402
from policyengine.core.run_record import (  # noqa: E402
    build_simulation_run_record_payloads,
)
from policyengine.core.simulation import Simulation, _cache  # noqa: E402
from policyengine.outputs.poverty import (  # noqa: E402
    Poverty,
    calculate_us_poverty_by_age,
    calculate_us_poverty_rates,
)
from policyengine.provenance import dataset_materialization, manifest  # noqa: E402
from policyengine.provenance.dataset_materialization import (  # noqa: E402
    DatasetSource,
    MaterializedDataset,
)
from policyengine.tax_benefit_models.us import datasets as us_datasets  # noqa: E402
from policyengine.tax_benefit_models.us.datasets import (  # noqa: E402
    PolicyEngineUSDataset,
    USYearData,
    create_datasets,
    ensure_datasets,
    load_datasets,
)
from policyengine.tax_benefit_models.us.legacy_inputs import (  # noqa: E402
    read_year_file_stamp,
    write_year_file_stamp,
    year_file_stamp,
)
from policyengine.tax_benefit_models.us.legacy_spm import (  # noqa: E402
    INDEPENDENCE_ROLE,
    RECORD_H5_DATASET,
    RECORD_KEY,
    UNIVERSE_VARIABLE,
    LegacySPMRecord,
    declarations,
    expected_profile,
    record,
    registry,
    runs,
)
from policyengine.tax_benefit_models.us.legacy_spm.model_adapter import (  # noqa: E402
    FLOAT_INDICATORS,
    SPM_MEASUREMENT_VARIABLES,
)
from policyengine.tax_benefit_models.us.legacy_spm.registry import (  # noqa: E402
    MICROCOSM_US_2024_ACS_LOCAL_BUILD_O,
    MICROCOSM_US_2024_ACS_LOCAL_MICROCOSM_1263,
)
from policyengine.tax_benefit_models.us.model import PolicyEngineUSLatest  # noqa: E402
from policyengine.utils.hashing import sha256_file  # noqa: E402

# The ``us`` package's ``model`` attribute is the model version, not the module.
us_model = importlib.import_module("policyengine.tax_benefit_models.us.model")

BUILD_O = MICROCOSM_US_2024_ACS_LOCAL_BUILD_O
LIST_PIN = BUILD_O.independence_list
YEAR = 2026
ACS = "acs_2024_1yr"
OUTSIDE_UNITS = [2, 3]
MEASURED_UNITS = [1, 4, 5]
GROUP_QUARTERS_COUNTIES = {"06075", "06001"}
REFORM = {"gov.irs.credits.ctc.amount.base[0].amount": 3_000}
SPM_UNIT_OUTPUTS = [
    name for name in SPM_MEASUREMENT_VARIABLES if name != "person_in_poverty"
]
SPM_EXTRAS = {"spm_unit": SPM_UNIT_OUTPUTS, "person": ["person_in_poverty"]}
ORDINARY = {
    "household": [
        "household_net_income",
        "household_benefits",
        "household_tax",
        "household_market_income",
    ],
    "tax_unit": [
        "income_tax",
        "employee_payroll_tax",
        "state_income_tax",
        "eitc",
        "ctc",
    ],
    "spm_unit": ["snap", "tanf"],
}


def _groups(count: int, key: str) -> pd.DataFrame:
    return pd.DataFrame(
        {f"{key}_id": range(1, count + 1), f"{key}_weight": [1.0] * count}
    )


def _source_frames() -> dict[str, pd.DataFrame]:
    """Tables in the legacy source's layout, with its record-type evidence."""
    person = pd.DataFrame(
        {
            "person_id": [1, 2, 3, 4, 5, 6],
            "person_household_id": [1, 1, 2, 3, 4, 4],
            "person_spm_unit_id": [1, 1, 2, 3, 4, 5],
            "person_tax_unit_id": [1, 1, 2, 3, 4, 5],
            "person_family_id": [1, 1, 2, 3, 4, 5],
            "person_marital_unit_id": [1, 2, 3, 4, 5, 6],
            "age": [40, 8, 16, 70, 30, 16],
            "employment_income": [30_000.0, 0, 0, 0, 50_000.0, 4_000.0],
            "is_household_head": [True, False, False, False, True, False],
            "person_support_channel": [ACS, ACS, ACS, ACS, "asec", "asec"],
            "RELSHIPP": [20.0, 25.0, 37.0, 38.0, np.nan, np.nan],
        }
    )
    household = _groups(4, "household")
    household["state_code"] = ["CA"] * 4
    household["county_fips"] = ["06037", "06075", "06001", "06037"]
    household["TYPEHUGQ"] = [1.0, 2.0, 3.0, np.nan]
    spm_unit = _groups(5, "spm_unit")
    spm_unit["housing_assistance"] = [6_000.0, 0.0, 5_000.0, 0.0, 0.0]
    return {
        "person": person,
        "household": household,
        "spm_unit": spm_unit,
        "tax_unit": _groups(5, "tax_unit"),
        "family": _groups(5, "family"),
        "marital_unit": _groups(6, "marital_unit"),
    }


def _record() -> LegacySPMRecord:
    return LegacySPMRecord(
        profile=expected_profile(BUILD_O),
        outside_spm_units=2,
        included_spm_units=3,
        independence_list_people=2,
    )


def _dataset(directory, *, declared=True, drop_units=(), teen_independent=True):
    """A year-file-like dataset; ``declared`` adds the stored declarations."""
    frames = {name: frame.copy() for name, frame in _source_frames().items()}
    person = frames["person"]
    person["person_weight"] = 1.0
    for entity in ("household", "spm_unit", "tax_unit", "family", "marital_unit"):
        person[f"{entity}_id"] = person.pop(f"person_{entity}_id")
    if declared:
        frames["spm_unit"][UNIVERSE_VARIABLE] = [
            "INCLUDED",
            "OUTSIDE",
            "OUTSIDE",
            "INCLUDED",
            "INCLUDED",
        ]
        person[INDEPENDENCE_ROLE] = [True, False, False, False, True, teen_independent]
    if drop_units:
        frames["person"] = person = person[
            ~person["spm_unit_id"].isin(drop_units)
        ].reset_index(drop=True)
        for entity in ("household", "spm_unit", "tax_unit", "family", "marital_unit"):
            kept = frames[entity][f"{entity}_id"].isin(set(person[f"{entity}_id"]))
            frames[entity] = frames[entity][kept].reset_index(drop=True)
    person.drop(columns=["RELSHIPP", "person_support_channel"], inplace=True)
    frames["household"].drop(columns="TYPEHUGQ", inplace=True)
    return PolicyEngineUSDataset(
        name="legacy-spm-source",
        description="Uncertified synthetic legacy-source households",
        filepath=str(directory / "input.h5"),
        year=YEAR,
        metadata={RECORD_KEY: _record().model_dump(mode="json")} if declared else {},
        data=USYearData(
            **{
                entity: MicroDataFrame(frame, weights=f"{entity}_weight")
                for entity, frame in frames.items()
            }
        ),
    )


def _frame(simulation, entity) -> pd.DataFrame:
    return pd.DataFrame(getattr(simulation.output_dataset.data, entity)).set_index(
        f"{entity}_id"
    )


@pytest.fixture(scope="module")
def provider_calls():
    return []


@pytest.fixture(scope="module")
def declared_run(tmp_path_factory, provider_calls):
    """A reform run over the declared households, recording provider calls."""
    from policyengine_us.spm import CountyRequiringSPMProvider

    original = CountyRequiringSPMProvider._amounts

    def spy(self, year, adults, children, tenure, county):
        provider_calls.append((adults, children, county))
        return original(self, year, adults, children, tenure, county)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(CountyRequiringSPMProvider, "_amounts", spy)
        simulation = Simulation(
            dataset=_dataset(tmp_path_factory.mktemp("declared")),
            tax_benefit_model_version=pe.us.model,
            policy=REFORM,
            extra_variables=SPM_EXTRAS,
        )
        simulation.run()
    return simulation


@pytest.fixture(scope="module")
def measured_reference(tmp_path_factory):
    """The unmodified model on the households it can measure.

    Group-quarters unit 3 has an adult, so the unmodified model measures it;
    group-quarters child unit 2 cannot be measured and is dropped. A unit's SPM
    threshold depends only on its own members, tenure and county.
    """
    dataset = _dataset(
        tmp_path_factory.mktemp("reference"), declared=False, drop_units=(2,)
    )
    # The same certified role, so the independent teen's unit (5) is measured.
    dataset.data.person[INDEPENDENCE_ROLE] = [True, False, False, True, True]
    simulation = Simulation(
        dataset=dataset,
        tax_benefit_model_version=pe.us.model,
        policy=REFORM,
        extra_variables=SPM_EXTRAS,
    )
    simulation.run()
    return simulation


@pytest.fixture(scope="module")
def ordinary_reference(tmp_path_factory):
    """The unmodified model's ordinary outputs on the complete population."""
    original = PolicyEngineUSLatest.resolve_entity_variables

    def ordinary_only(self, simulation):
        return {
            entity: [name for name in names if name not in SPM_MEASUREMENT_VARIABLES]
            for entity, names in original(self, simulation).items()
        }

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(PolicyEngineUSLatest, "resolve_entity_variables", ordinary_only)
        simulation = Simulation(
            dataset=_dataset(tmp_path_factory.mktemp("ordinary"), declared=False),
            tax_benefit_model_version=pe.us.model,
            policy=REFORM,
        )
        simulation.run()
    return simulation


def test_the_unmodified_model_cannot_measure_the_population(tmp_path):
    from spm_calculator.errors import SPMInputError

    simulation = Simulation(
        dataset=_dataset(tmp_path, declared=False),
        tax_benefit_model_version=pe.us.model,
    )
    with pytest.raises(SPMInputError) as error:
        simulation.run()
    assert error.value.code == "SPM_COMPOSITION_REQUIRED"


def test_outside_units_have_no_spm_values(declared_run):
    spm_unit = _frame(declared_run, "spm_unit")
    for name in SPM_UNIT_OUTPUTS:
        assert spm_unit.loc[OUTSIDE_UNITS, name].isna().all(), name
        assert spm_unit.loc[MEASURED_UNITS, name].notna().all(), name
    person = _frame(declared_run, "person")
    assert person["person_in_poverty"].isna().tolist() == [
        False,
        False,
        True,
        True,
        False,
        False,
    ]
    for name in FLOAT_INDICATORS - {"person_in_poverty"}:
        assert spm_unit[name].dtype.kind == "f"
    recorded = LegacySPMRecord.model_validate(
        declared_run.output_dataset.metadata[RECORD_KEY]
    )
    assert recorded.model_mode == "override"
    assert recorded.profile == expected_profile(BUILD_O)


def test_outside_units_never_reach_the_spm_provider(declared_run, provider_calls):
    assert provider_calls
    assert not {county for _, _, county in provider_calls} & GROUP_QUARTERS_COUNTIES
    assert all(adults >= 1 for adults, _, _ in provider_calls)


def test_measured_units_keep_the_canonical_spm_values(declared_run, measured_reference):
    declared = _frame(declared_run, "spm_unit")
    reference = _frame(measured_reference, "spm_unit")
    for name in SPM_UNIT_OUTPUTS:
        if name == "spm_unit_income_decile":
            continue  # ranks depend on which units are ranked
        np.testing.assert_array_equal(
            declared.loc[MEASURED_UNITS, name].to_numpy(dtype=float),
            reference.loc[MEASURED_UNITS, name].to_numpy(dtype=float),
            err_msg=name,
        )
    # The measured family's subsidy is capped through the installed formula;
    # the assisted group-quarters adult is not measured.
    assert declared.loc[1, "spm_unit_capped_housing_subsidy"] > 0
    assert reference.loc[3, "spm_unit_capped_housing_subsidy"] > 0
    assert np.isnan(declared.loc[3, "spm_unit_capped_housing_subsidy"])


def test_ordinary_calculations_are_unchanged_for_everyone(
    declared_run, ordinary_reference
):
    for entity, names in ORDINARY.items():
        declared = _frame(declared_run, entity)
        reference = _frame(ordinary_reference, entity)
        assert declared.index.equals(reference.index)
        for name in names:
            np.testing.assert_array_equal(
                declared[name].to_numpy(), reference[name].to_numpy(), err_msg=name
            )
            assert np.isfinite(declared[name].to_numpy(dtype=float)).all(), name


def test_poverty_rates_cover_measured_people_only(declared_run):
    rates = calculate_us_poverty_rates(declared_run).dataframe
    # People 3 and 4 are outside; everyone has weight 1.
    assert rates["total_population"].tolist() == [4.0, 4.0]
    by_age = calculate_us_poverty_by_age(declared_run).dataframe
    child = by_age[by_age["filter_group"] == "child"].iloc[0]
    # Child 2 and teen 6 are measured; group-quarters teen 3 is not.
    assert child["total_population"] == 2.0


def test_a_group_with_nobody_measured_has_no_rate(declared_run):
    seniors = Poverty(
        simulation=declared_run,
        poverty_variable="spm_unit_is_in_spm_poverty",
        entity="person",
        filter_variable="age",
        filter_variable_geq=65,
    )
    seniors.run()
    # The only senior lives in group quarters, outside the measurement.
    assert seniors.total_population == 0.0
    assert seniors.rate is None


def test_poverty_flags_are_not_summed_onto_groups(declared_run):
    poverty = Poverty(
        simulation=declared_run,
        poverty_variable="spm_unit_is_in_spm_poverty",
        entity="household",
    )
    with pytest.raises(ValueError, match="summarise it for people"):
        poverty.run()


def test_the_declarations_reach_the_baseline_and_stay_private(tmp_path, monkeypatch):
    from policyengine_us.system import system

    systems = []
    original = PolicyEngineUSLatest._build_simulation_from_dataset

    def capture(self, country_simulation, dataset, tax_benefit_system):
        systems.append(tax_benefit_system)
        return original(self, country_simulation, dataset, tax_benefit_system)

    monkeypatch.setattr(PolicyEngineUSLatest, "_build_simulation_from_dataset", capture)
    Simulation(
        dataset=_dataset(tmp_path), tax_benefit_model_version=pe.us.model, policy=REFORM
    ).run()
    assert len(systems) == 2
    assert all(UNIVERSE_VARIABLE in policy.variables for policy in systems)

    systems.clear()
    undeclared = _dataset(tmp_path, declared=False, drop_units=(2,))
    undeclared.data.person[INDEPENDENCE_ROLE] = [True, False, False, True, True]
    unaffected = Simulation(dataset=undeclared, tax_benefit_model_version=pe.us.model)
    unaffected.run()
    assert UNIVERSE_VARIABLE not in systems[0].variables
    assert UNIVERSE_VARIABLE not in system.variables
    assert system.variables["spm_unit_is_in_spm_poverty"].value_type is bool
    assert _frame(unaffected, "spm_unit")["spm_unit_is_in_spm_poverty"].dtype == bool
    assert RECORD_KEY not in unaffected.output_dataset.metadata


@pytest.mark.parametrize("abolish_hud", [False, True])
def test_structural_resource_reforms_cannot_bypass_the_declarations(
    tmp_path, abolish_hud
):
    simulation = Simulation(
        dataset=_dataset(tmp_path),
        tax_benefit_model_version=pe.us.model,
        policy={
            "gov.contrib.congress.tlaib.end_child_poverty_act.in_effect": True,
            "gov.hud.abolition": abolish_hud,
        },
        extra_variables={"spm_unit": ["spm_unit_benefits"]},
    )
    simulation.run()
    spm_unit = _frame(simulation, "spm_unit")
    for name in (
        "spm_unit_benefits",
        "spm_unit_net_income",
        "spm_unit_is_in_spm_poverty",
    ):
        assert spm_unit.loc[OUTSIDE_UNITS, name].isna().all(), name
        assert spm_unit.loc[MEASURED_UNITS, name].notna().all(), name


def test_a_measured_unit_without_an_adult_still_raises(tmp_path):
    from spm_calculator.errors import SPMInputError

    simulation = Simulation(
        dataset=_dataset(tmp_path, teen_independent=False),
        tax_benefit_model_version=pe.us.model,
    )
    with pytest.raises(SPMInputError) as error:
        simulation.run()
    assert error.value.code == "SPM_COMPOSITION_REQUIRED"


def test_regional_filtering_keeps_the_declarations(tmp_path):
    from policyengine.core.scoping_strategy import RowFilterStrategy

    simulation = Simulation(
        dataset=_dataset(tmp_path),
        tax_benefit_model_version=pe.us.model,
        scoping_strategy=RowFilterStrategy(
            variable_name="county_fips", variable_value=["06037", "06075"]
        ),
    )
    simulation.run()
    spm_unit = _frame(simulation, "spm_unit")
    assert spm_unit.index.tolist() == [1, 2, 4, 5]
    assert spm_unit["spm_unit_net_income"].isna().tolist() == [
        False,
        True,
        False,
        False,
    ]


def test_a_declared_dataset_must_be_current_and_complete(tmp_path):
    stale = _dataset(tmp_path)
    stale.metadata[RECORD_KEY]["profile"]["adapter_revision"] = 0
    with pytest.raises(ValueError, match="out of date"):
        Simulation(dataset=stale, tax_benefit_model_version=pe.us.model).run()

    unreadable = _dataset(tmp_path)
    unreadable.metadata[RECORD_KEY] = None
    with pytest.raises(ValueError, match="unreadable"):
        Simulation(dataset=unreadable, tax_benefit_model_version=pe.us.model).run()

    missing_column = _dataset(tmp_path)
    missing_column.data.spm_unit = MicroDataFrame(
        pd.DataFrame(missing_column.data.spm_unit).drop(columns=[UNIVERSE_VARIABLE]),
        weights="spm_unit_weight",
    )
    with pytest.raises(ValueError, match="stores no"):
        Simulation(dataset=missing_column, tax_benefit_model_version=pe.us.model).run()


def test_saved_outputs_are_reused_only_under_the_same_declarations(tmp_path):
    _cache.clear()
    dataset = _dataset(tmp_path)
    # A run record binds the input file's bytes, so write it first.
    dataset.save()
    simulation = Simulation(
        id="legacy-spm", dataset=dataset, tax_benefit_model_version=pe.us.model
    )
    simulation.ensure()
    with h5py.File(simulation.output_dataset.filepath, "r") as file:
        assert RECORD_H5_DATASET in file
    recorded = simulation.release_bundle[RECORD_KEY]
    assert recorded["profile"] == _record().model_dump(mode="json")["profile"]
    payloads = build_simulation_run_record_payloads(simulation)
    assert payloads["results"][RECORD_KEY] == recorded

    _cache.clear()
    restored = Simulation(
        id=simulation.id, dataset=dataset, tax_benefit_model_version=pe.us.model
    )
    restored.load()
    assert restored.output_dataset.metadata[RECORD_KEY] == recorded

    undeclared = Simulation(
        id=simulation.id,
        dataset=_dataset(tmp_path, declared=False),
        tax_benefit_model_version=pe.us.model,
    )
    with pytest.raises(ValueError, match="does not need"):
        undeclared.load()


# --- Legacy source files: year files, raw runs, managed simulations -------


def _write_source(path, household_weight=1.0) -> str:
    frames = _source_frames()
    frames["household"]["household_weight"] = household_weight
    with pd.HDFStore(path, mode="w") as store:
        for entity, frame in frames.items():
            store.put(entity, frame, format="table", data_columns=True)
        store.put("_time_period", pd.Series([2024]), format="table")
    return str(path)


def _write_list(path) -> Path:
    pd.DataFrame(
        {
            "person_id": [5, 6],
            "person_spm_unit_id": [4, 5],
            "is_spm_independence_role": [True, True],
        }
    ).to_csv(path, index=False)
    return path


def _bundle_source(path, sha256) -> DatasetSource:
    uri = f"hf://policyengine/populace-us/{Path(path).name}"
    return DatasetSource(
        source_uri=uri,
        path=str(path),
        bundle_dataset=MaterializedDataset(
            data_package_name="microcosm-data",
            repo_type="dataset",
            revision="synthetic",
            source_uri=uri,
            sha256=sha256,
            path=path,
        ),
    )


@pytest.fixture
def legacy_files(tmp_path, monkeypatch):
    """Serve the synthetic source and list as the registered certified files."""
    source = _write_source(tmp_path / "populace_us_2024_acs_local.h5")
    independence_list = _write_list(tmp_path / "source_spm_person_independence.csv")
    requests = []

    def materialize(country, dataset=None, **kwargs):
        requests.append(dataset)
        if dataset == LIST_PIN.bundle_dataset:
            return _bundle_source(independence_list, LIST_PIN.sha256)
        return _bundle_source(source, BUILD_O.source_sha256)

    for module in (us_datasets, us_model, declarations):
        monkeypatch.setattr(module, "materialize_dataset", materialize)
    # The bundle now certifies the microcosm#1263 rebuild. These tests serve
    # the synthetic file as Build O, which stays registered, so the bundle's
    # ACS-local name and URI resolve to Build O's hash here.
    managed = us_datasets._managed_source_sha256
    bundle_sha256 = _bundle_acs_local_sha256()

    def build_o_identity(dataset):
        sha256 = managed(dataset)
        return BUILD_O.source_sha256 if sha256 == bundle_sha256 else sha256

    monkeypatch.setattr(us_datasets, "_managed_source_sha256", build_o_identity)
    return SimpleSources(source=source, requests=requests)


def _bundle_acs_local_sha256() -> str:
    bundled = manifest.get_release_manifest("us")
    key = bundled.bundled_dataset_key("microcosm_us_2024_acs_local")
    return bundled.datasets[key].sha256


class SimpleSources:
    def __init__(self, source, requests):
        self.source = source
        self.requests = requests


@pytest.fixture(
    params=[("us_2024", "national"), ("us_2024_acs_local", "local_area")],
    ids=["national", "local-area"],
)
def bundle_with_renamed_artifact(request, tmp_path, monkeypatch):
    """Cache a synthetic artifact whose filename differs from its bundle key."""
    suffix, stem = request.param
    key = f"populace_{suffix}"
    source = Path(_write_source(tmp_path / f"{stem}.h5"))
    bundled = manifest.get_release_manifest("us")
    reference = bundled.datasets[bundled.bundled_dataset_key(key)].model_copy(
        update={
            "path": source.name,
            "sha256": sha256_file(source),
            "metadata_sha256": None,
        }
    )
    bundle = bundled.model_copy(
        update={
            "datasets": {key: reference},
            "default_dataset": key,
            "certified_data_artifact": None,
        }
    )
    for module in (manifest, dataset_materialization, us_datasets):
        monkeypatch.setattr(module, "get_release_manifest", lambda country: bundle)

    def unexpected_download(*args, **kwargs):
        pytest.fail("The source artifact is already in the local cache")

    monkeypatch.setattr(dataset_materialization.requests, "get", unexpected_download)
    return suffix, stem


@pytest.fixture
def extend_only_through_2024(monkeypatch):
    from policyengine_us.data import economic_assumptions

    monkeypatch.setattr(
        economic_assumptions,
        "extend_single_year_dataset",
        partial(economic_assumptions.extend_single_year_dataset, end_year=2024),
    )


@pytest.fixture(params=["us_2024", "us_2024_acs_local"], ids=["national", "local-area"])
def bundle_with_same_stem_sources(
    request, tmp_path, monkeypatch, extend_only_through_2024
):
    """Cache two distinct verified files whose paths have the same stem."""
    monkeypatch.chdir(tmp_path)
    bundled = manifest.get_release_manifest("us")
    old, new = (f"{spelling}_{request.param}" for spelling in ("populace", "microcosm"))
    original = bundled.datasets[bundled.bundled_dataset_key(new)]
    references = {}
    for key, folder, weight in [(old, "old", 1.0), (new, "new", 3.0)]:
        relative = Path(folder) / "source.h5"
        path = tmp_path / "data" / relative
        path.parent.mkdir(parents=True)
        _write_source(path, household_weight=weight)
        references[key] = original.model_copy(
            update={
                "path": relative.as_posix(),
                "sha256": sha256_file(path),
                "metadata_sha256": None,
            }
        )
    bundle = bundled.model_copy(
        update={
            "datasets": references,
            "default_dataset": old,
            "certified_data_artifact": None,
        }
    )
    for module in (manifest, dataset_materialization, us_datasets):
        monkeypatch.setattr(module, "get_release_manifest", lambda country: bundle)

    def unexpected_download(*args, **kwargs):
        pytest.fail("Both verified sources are already in the local cache")

    monkeypatch.setattr(dataset_materialization.requests, "get", unexpected_download)
    return old, new, bundle.datasets


@pytest.mark.parametrize("legacy_flat_file", [False, True], ids=["bound", "legacy"])
def test_old_flat_year_file_is_refused_when_same_stem_pins_converge(
    bundle_with_same_stem_sources, legacy_flat_file
):
    old, new, references = bundle_with_same_stem_sources
    new_reference = references.pop(new)
    key = "source_2024"
    flat = create_datasets(datasets=[old], years=[2024])[key]
    flat_path = Path(flat.filepath)
    assert flat_path == Path("data/source_year_2024.h5")
    assert pd.DataFrame(flat.data.household)["household_weight"].sum() == 4

    references[new] = new_reference
    split = ensure_datasets(datasets=[new], years=[2024])[key]
    assert Path(split.filepath) != flat_path
    assert pd.DataFrame(split.data.household)["household_weight"].sum() == 12

    if legacy_flat_file:
        write_year_file_stamp(flat_path, year_file_stamp())
    old_reference = references[old]
    old_source_path = Path("data") / old_reference.path
    shutil.copyfile(Path("data") / new_reference.path, old_source_path)
    references[old] = old_reference.model_copy(update={"sha256": new_reference.sha256})
    assert flat_path.exists()

    with pytest.raises(ValueError, match="source SHA-256"):
        load_datasets(datasets=[old], years=[2024])

    rebuilt = ensure_datasets(datasets=[old], years=[2024])[key]
    assert Path(rebuilt.filepath) == flat_path
    assert pd.DataFrame(rebuilt.data.household)["household_weight"].sum() == 12
    reopened = load_datasets(datasets=[old], years=[2024])[key]
    assert pd.DataFrame(reopened.data.household)["household_weight"].sum() == 12


def test_same_stem_year_file_path_changes_when_its_source_pin_changes(
    bundle_with_same_stem_sources,
):
    _, new, references = bundle_with_same_stem_sources
    key = "source_2024"
    before = create_datasets(datasets=[new], years=[2024])[key]
    uri = manifest.resolve_dataset_reference("us", new)
    reference = references[new]
    source_path = Path("data") / reference.path
    _write_source(source_path, household_weight=4.0)
    references[new] = reference.model_copy(update={"sha256": sha256_file(source_path)})
    assert manifest.resolve_dataset_reference("us", new) == uri

    with pytest.raises(FileNotFoundError):
        load_datasets(datasets=[new], years=[2024])

    after = ensure_datasets(datasets=[new], years=[2024])[key]
    assert before.filepath != after.filepath
    assert pd.DataFrame(after.data.household)["household_weight"].sum() == 16


@pytest.mark.parametrize("allow_unmanaged", [False, True])
def test_old_flat_file_is_rebuilt_in_split_cache_by_uri(
    bundle_with_same_stem_sources, allow_unmanaged
):
    old, new, references = bundle_with_same_stem_sources
    new_reference = references.pop(new)
    (flat,) = create_datasets(datasets=[old], years=[2024]).values()
    write_year_file_stamp(flat.filepath, year_file_stamp())
    references[new] = new_reference
    uri = manifest.resolve_dataset_reference("us", new)

    with pytest.raises(FileNotFoundError):
        load_datasets(datasets=[uri], years=[2024])
    (split,) = ensure_datasets(
        datasets=[uri], years=[2024], allow_unmanaged=allow_unmanaged
    ).values()
    assert split.filepath != flat.filepath
    assert read_year_file_stamp(split.filepath) == year_file_stamp()
    assert Path(flat.filepath).exists()
    assert pd.DataFrame(split.data.household)["household_weight"].sum() == 12

    stale_stamp = year_file_stamp()
    stale_stamp["revision"] -= 1
    write_year_file_stamp(split.filepath, stale_stamp)
    with pytest.raises(ValueError, match="year-file format revision"):
        load_datasets(datasets=[new], years=[2024])
    (rebuilt,) = ensure_datasets(
        datasets=[uri], years=[2024], allow_unmanaged=allow_unmanaged
    ).values()
    assert rebuilt.filepath == split.filepath
    (reopened,) = load_datasets(datasets=[new], years=[2024]).values()
    assert pd.DataFrame(reopened.data.household)["household_weight"].sum() == 12


def test_ambiguous_uri_refuses_until_an_exact_bundle_key_is_used(
    bundle_with_same_stem_sources,
):
    old, new, references = bundle_with_same_stem_sources
    uri = manifest.resolve_dataset_reference("us", new)
    references["duplicate"] = references[new].model_copy(
        update={"sha256": references[old].sha256}
    )
    (created,) = create_datasets(datasets=[new], years=[2024]).values()
    write_year_file_stamp(created.filepath, year_file_stamp())
    for operation in (load_datasets, ensure_datasets, create_datasets):
        kwargs = {} if operation is load_datasets else {"allow_unmanaged": True}
        with pytest.raises(ValueError, match="conflicting bundle artifacts"):
            operation(datasets=[uri], years=[2024], **kwargs)

    (reopened,) = load_datasets(datasets=[new], years=[2024]).values()
    assert pd.DataFrame(reopened.data.household)["household_weight"].sum() == 12
    references["duplicate"] = references[new]
    assert load_datasets(datasets=[uri], years=[2024])["source_2024"].filepath == (
        created.filepath
    )


def test_a_same_stem_entry_without_a_pin_does_not_split_the_cache(
    bundle_with_same_stem_sources,
):
    old, new, references = bundle_with_same_stem_sources
    references[new] = references[new].model_copy(update={"sha256": None})
    (flat,) = create_datasets(datasets=[old], years=[2024]).values()
    assert Path(flat.filepath) == Path("data/source_year_2024.h5")
    write_year_file_stamp(flat.filepath, year_file_stamp())

    uri = manifest.resolve_dataset_reference("us", new)
    for request in (new, uri):
        for operation in (load_datasets, ensure_datasets, create_datasets):
            options = {} if operation is load_datasets else {"allow_unmanaged": True}
            with pytest.raises(ValueError, match="missing a bundle SHA-256"):
                operation(datasets=[request], years=[2024], **options)

    with pytest.raises(ValueError, match="no source SHA-256"):
        load_datasets(datasets=[old], years=[2024])
    (rebuilt,) = ensure_datasets(datasets=[old], years=[2024]).values()
    assert rebuilt.filepath == flat.filepath
    assert read_year_file_stamp(rebuilt.filepath)["source_sha256"] == (
        references[old].sha256
    )


def test_same_stem_year_files_retain_their_source(bundle_with_same_stem_sources):
    old, new, _ = bundle_with_same_stem_sources
    key = "source_2024"
    old_dataset = create_datasets(datasets=[old], years=[2024])[key]
    new_dataset = ensure_datasets(datasets=[new], years=[2024])[key]

    assert pd.DataFrame(old_dataset.data.household)["household_weight"].sum() == 4
    assert pd.DataFrame(new_dataset.data.household)["household_weight"].sum() == 12
    assert old_dataset.filepath != new_dataset.filepath
    for selector, expected in [(old, 4), (new, 12)]:
        reopened = load_datasets(datasets=[selector], years=[2024])[key]
        assert (
            pd.DataFrame(reopened.data.household)["household_weight"].sum() == expected
        )


def test_load_requires_the_requested_same_stem_year_file(bundle_with_same_stem_sources):
    old, new, _ = bundle_with_same_stem_sources
    (created,) = create_datasets(datasets=[old], years=[2024]).values()
    legacy_path = Path("data/source_year_2024.h5")
    if Path(created.filepath) != legacy_path:
        shutil.copyfile(created.filepath, legacy_path)

    with pytest.raises(FileNotFoundError):
        load_datasets(datasets=[new], years=[2024])


@pytest.mark.parametrize("operation", [create_datasets, load_datasets, ensure_datasets])
def test_same_stem_batch_refuses_distinct_sources_before_writing(
    bundle_with_same_stem_sources, monkeypatch, operation
):
    old, new, _ = bundle_with_same_stem_sources

    if operation is ensure_datasets:
        unexpected_delegation = MagicMock(
            side_effect=AssertionError("Ensure must reject before delegating")
        )
        monkeypatch.setattr(us_datasets, "create_datasets", unexpected_delegation)
        monkeypatch.setattr(us_datasets, "load_datasets", unexpected_delegation)

    with pytest.raises(ValueError, match="share the year-file result stem 'source'"):
        operation(datasets=[old, new], years=[2024])

    assert not list(Path("./data").rglob("*_year_*.h5"))


@pytest.fixture
def stub_explicit_hf_download(tmp_path, monkeypatch):
    payload = Path(_write_source(tmp_path / "download.h5", household_weight=3.0))
    response = MagicMock(status_code=200)
    response.__enter__.return_value = response
    response.iter_content.return_value = [payload.read_bytes()]
    download = MagicMock(return_value=response)
    monkeypatch.setattr(dataset_materialization.requests, "get", download)
    return download


def test_create_requires_matching_bytes_before_stamping_a_managed_flat_year_file(
    bundle_with_same_stem_sources, stub_explicit_hf_download
):
    old, new, references = bundle_with_same_stem_sources
    old_reference = references[old]
    new_reference = references[new]
    cached = Path("data/source.h5")
    wrong_source = Path("data") / old_reference.path
    shutil.copyfile(wrong_source, cached)
    original = cached.read_bytes()
    references[new] = new_reference.model_copy(update={"path": cached.name})
    references[old] = old_reference.model_copy(update={"sha256": new_reference.sha256})
    # The wrong bytes already cached at the top-level path cannot seed the pin.
    uri = manifest.resolve_dataset_reference("us", new)
    response = stub_explicit_hf_download.return_value.__enter__.return_value
    response.iter_content.return_value = [wrong_source.read_bytes()]

    with pytest.raises(ValueError, match="Downloaded .* has sha256 .* expected"):
        create_datasets(datasets=[uri], years=[2024], allow_unmanaged=True)

    stub_explicit_hf_download.assert_called_once()
    assert cached.read_bytes() == original
    assert not Path("data/source_year_2024.h5").exists()


def test_pinned_year_file_requires_a_verified_model_input(
    bundle_with_same_stem_sources, monkeypatch
):
    old, _, references = bundle_with_same_stem_sources
    raw = Path("data") / references[old].path
    assert sha256_file(raw) == references[old].sha256
    monkeypatch.setattr(
        us_datasets,
        "materialize_dataset",
        lambda *args, **kwargs: DatasetSource(source_uri=str(raw), path=str(raw)),
    )

    with pytest.raises(
        ValueError, match="was not materialized with its bundle SHA-256"
    ):
        create_datasets(datasets=[old], years=[2024])


@pytest.mark.usefixtures("extend_only_through_2024")
def test_create_uses_each_source_before_materializing_the_next(
    tmp_path, stub_explicit_hf_download
):
    data_folder = tmp_path / "data"
    data_folder.mkdir()
    cached = Path(_write_source(data_folder / "two.h5"))
    local = tmp_path / "one.h5"
    local.symlink_to(cached)

    created = create_datasets(
        datasets=[str(local), "hf://policyengine/example/two.h5"],
        years=[2024],
        data_folder=str(data_folder),
        allow_unmanaged=True,
    )

    assert {
        key: pd.DataFrame(dataset.data.household)["household_weight"].sum()
        for key, dataset in created.items()
    } == {"one_2024": 4, "two_2024": 12}
    stub_explicit_hf_download.assert_called_once()


def test_create_uses_verified_raw_bytes_after_a_same_basename_download(
    bundle_with_same_stem_sources, monkeypatch
):
    old, new, references = bundle_with_same_stem_sources
    # Give both sources nondefault URIs so each uses exact-URI materialization.
    bundle = manifest.get_release_manifest("us")
    references["other"] = references[old].model_copy(update={"path": "other.h5"})
    monkeypatch.setattr(bundle, "default_dataset", "other")
    uris = {key: manifest.resolve_dataset_reference("us", key) for key in (old, new)}

    def download(url, **kwargs):
        (raw,) = (
            Path("data") / reference.path
            for key, reference in references.items()
            if key != "other" and url.endswith(f"/{reference.path}")
        )
        response = MagicMock(status_code=200)
        response.__enter__.return_value = response
        response.iter_content.return_value = [raw.read_bytes()]
        return response

    monkeypatch.setattr(dataset_materialization.requests, "get", download)
    materialize = dataset_materialization.materialize_dataset

    def materialize_and_replace_legacy_basename(country, dataset, **kwargs):
        source = materialize(country, dataset, **kwargs)
        competitor = materialize(country, uris[old], **kwargs)
        assert sha256_file(competitor.path) == references[old].sha256
        assert sha256_file(Path("data/source.h5")) == references[old].sha256
        return source

    monkeypatch.setattr(
        us_datasets, "materialize_dataset", materialize_and_replace_legacy_basename
    )
    (created,) = create_datasets(
        datasets=[uris[new]], years=[2024], allow_unmanaged=True
    ).values()

    assert pd.DataFrame(created.data.household)["household_weight"].sum() == 12


@pytest.mark.usefixtures("extend_only_through_2024")
@pytest.mark.parametrize("operation", [create_datasets, ensure_datasets])
@pytest.mark.parametrize("later_source", ["symlink", "symlink-loop", "year-file"])
def test_batch_accepts_local_input_materialized_by_earlier_request(
    tmp_path, monkeypatch, stub_explicit_hf_download, operation, later_source
):
    monkeypatch.chdir(tmp_path)
    data_folder = tmp_path / "data"
    data_folder.mkdir()
    if later_source == "year-file":
        local = data_folder / "two_year_2024.h5"
    else:
        local = tmp_path / "one.h5"
        cached = data_folder / "two.h5"
        local.symlink_to(cached)
        if later_source == "symlink-loop":
            cached.symlink_to(local)
    assert not local.exists()

    catalog = MagicMock(side_effect=AssertionError("The second input is local"))
    monkeypatch.setattr(manifest, "get_data_release_manifest", catalog)
    result = operation(
        datasets=["hf://policyengine/example/two.h5", str(local.relative_to(tmp_path))],
        years=[2024],
        data_folder=str(data_folder),
        allow_unmanaged=True,
    )

    assert {
        key: pd.DataFrame(dataset.data.household)["household_weight"].sum()
        for key, dataset in result.items()
    } == {"two_2024": 12, f"{local.stem}_2024": 12}
    stub_explicit_hf_download.assert_called_once()
    catalog.assert_not_called()


@pytest.mark.usefixtures("extend_only_through_2024")
@pytest.mark.parametrize("operation", [create_datasets, ensure_datasets])
@pytest.mark.parametrize("missing_path", ["absolute", "./missing.h5", "../missing.h5"])
def test_batch_rejects_missing_local_input_before_materializing(
    tmp_path, monkeypatch, operation, missing_path
):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    if missing_path == "absolute":
        missing_path = str(tmp_path / "missing.h5")
    source = _write_source(tmp_path / "source.h5")
    data_folder = tmp_path / "data"
    kwargs = {
        "years": [2024],
        "data_folder": str(data_folder),
        "allow_unmanaged": True,
    }
    if operation is ensure_datasets:
        create_datasets(datasets=[source], **kwargs)
    materialize = MagicMock(side_effect=AssertionError("Must reject during planning"))
    monkeypatch.setattr(us_datasets, "materialize_dataset", materialize)
    catalog = MagicMock(side_effect=AssertionError("Must not query the catalog"))
    monkeypatch.setattr(manifest, "get_data_release_manifest", catalog)

    with pytest.raises(ValueError, match=r"US dataset file not found: .*missing\.h5"):
        operation(datasets=[source, missing_path], **kwargs)

    materialize.assert_not_called()
    catalog.assert_not_called()


@pytest.mark.usefixtures("extend_only_through_2024")
@pytest.mark.parametrize("symlink", [False, True], ids=["path", "symlink"])
@pytest.mark.parametrize("allow_unmanaged", [False, True])
def test_year_file_reopens_without_raw_local_source(
    tmp_path, monkeypatch, symlink, allow_unmanaged
):
    monkeypatch.chdir(tmp_path)
    source = Path(_write_source(tmp_path / "source.h5"))
    local = tmp_path / "link.h5" if symlink else source
    if symlink:
        local.symlink_to(source)
    key = f"{local.stem}_2024"
    kwargs = {
        "datasets": [local.name if symlink else str(local)],
        "years": [2024],
        "data_folder": str(tmp_path / "data"),
    }
    created = create_datasets(allow_unmanaged=True, **kwargs)[key]
    write_year_file_stamp(created.filepath, year_file_stamp())
    source.unlink()

    catalog = MagicMock(side_effect=AssertionError("The input is a local file"))
    monkeypatch.setattr(manifest, "get_data_release_manifest", catalog)
    reopened = load_datasets(**kwargs)[key]
    ensured = ensure_datasets(allow_unmanaged=allow_unmanaged, **kwargs)[key]
    for dataset in (reopened, ensured):
        assert pd.DataFrame(dataset.data.household)["household_weight"].sum() == 4

    with pytest.raises(ValueError, match="US dataset file not found"):
        create_datasets(allow_unmanaged=True, **kwargs)
    catalog.assert_not_called()


@pytest.mark.parametrize("operation", [create_datasets, ensure_datasets])
@pytest.mark.parametrize("cache_replacement", ["two.h5", "two_year_2024.h5"])
def test_batch_rejects_local_aliases_that_diverge_after_replacement(
    tmp_path, stub_explicit_hf_download, operation, cache_replacement
):
    data_folder = tmp_path / "data"
    data_folder.mkdir()
    source = Path(_write_source(tmp_path / "original.h5"))
    cached = data_folder / cache_replacement
    cached.symlink_to(source)
    local_a = tmp_path / "first" / "one.h5"
    local_b = tmp_path / "second" / "one.h5"
    local_a.parent.mkdir()
    local_b.parent.mkdir()
    local_a.symlink_to(cached)
    local_b.symlink_to(source)
    assert local_a.resolve() == local_b.resolve()

    with pytest.raises(ValueError, match="share the year-file result stem 'one'"):
        operation(
            datasets=["hf://policyengine/example/two.h5", str(local_a), str(local_b)],
            years=[2024],
            data_folder=str(data_folder),
            allow_unmanaged=True,
        )

    stub_explicit_hf_download.assert_not_called()
    assert list(data_folder.iterdir()) == [cached]
    assert cached.is_symlink()


@pytest.mark.parametrize("prior_download", [False, True], ids=["stale", "conditional"])
def test_batch_rejects_divergence_after_replacing_managed_raw_cache(
    tmp_path, bundle_with_same_stem_sources, stub_explicit_hf_download, prior_download
):
    old, _, references = bundle_with_same_stem_sources
    cached = tmp_path / "data" / references[old].path
    datasets = [old]
    if prior_download:
        source = tmp_path / "data" / "two.h5"
        cached.rename(source)
        assert sha256_file(source) == references[old].sha256
        datasets.insert(0, "hf://policyengine/example/two.h5")
        pinned_response = MagicMock(status_code=200)
        pinned_response.__enter__.return_value = pinned_response
        pinned_response.iter_content.return_value = [source.read_bytes()]
        stub_explicit_hf_download.side_effect = [
            stub_explicit_hf_download.return_value,
            pinned_response,
        ]
    else:
        cached.unlink()
        source = Path(_write_source(tmp_path / "original.h5", household_weight=3.0))
    cached.symlink_to(source)
    local_a = tmp_path / "first" / "one.h5"
    local_b = tmp_path / "second" / "one.h5"
    local_a.parent.mkdir()
    local_b.parent.mkdir()
    local_a.symlink_to(cached)
    local_b.symlink_to(source)

    with pytest.raises(ValueError, match="share the year-file result stem 'one'"):
        create_datasets(
            datasets=[*datasets, str(local_a), str(local_b)],
            years=[2024],
            allow_unmanaged=True,
        )

    stub_explicit_hf_download.assert_not_called()
    assert cached.is_symlink()


def test_create_refuses_colliding_downloads_before_touching_the_cache(
    tmp_path, stub_explicit_hf_download
):
    data_folder = tmp_path / "data"
    data_folder.mkdir()
    cached = Path(_write_source(data_folder / "source.h5"))
    original = cached.read_bytes()

    with pytest.raises(ValueError, match="share the year-file result stem 'source'"):
        create_datasets(
            datasets=[
                "hf://policyengine/example/a/source.h5",
                "hf://policyengine/example/b/source.h5",
            ],
            years=[2024],
            data_folder=str(data_folder),
            allow_unmanaged=True,
        )

    stub_explicit_hf_download.assert_not_called()
    assert list(data_folder.iterdir()) == [cached]
    assert cached.read_bytes() == original


@pytest.mark.usefixtures("extend_only_through_2024")
@pytest.mark.parametrize("filename", ["sample.h5", "sample@local.h5"])
@pytest.mark.parametrize("operation", [create_datasets, load_datasets, ensure_datasets])
def test_same_local_source_spellings_share_year_file(
    tmp_path, monkeypatch, operation, filename
):
    monkeypatch.chdir(tmp_path)
    source = _write_source(tmp_path / filename)
    data_folder = tmp_path / "data"
    kwargs = {"years": [2024], "data_folder": str(data_folder)}
    if operation is load_datasets:
        create_datasets(datasets=[source], allow_unmanaged=True, **kwargs)
    else:
        kwargs["allow_unmanaged"] = True

    result = operation(datasets=[filename, source], **kwargs)

    stem = Path(filename).stem
    assert list(result) == [f"{stem}_2024"]
    dataset = result[f"{stem}_2024"]
    assert Path(dataset.filepath) == data_folder / f"{stem}_year_2024.h5"
    assert pd.DataFrame(dataset.data.household)["household_weight"].sum() == 4


@pytest.mark.usefixtures("extend_only_through_2024")
def test_ensure_rebuilds_local_at_filename_from_its_full_stem(tmp_path):
    source = _write_source(tmp_path / "sample@local.h5")
    cache = tmp_path / "data"
    kwargs = {"datasets": [source], "years": [2024], "data_folder": str(cache)}
    (initial,) = create_datasets(allow_unmanaged=True, **kwargs).values()
    legacy_path = cache / "sample_year_2024.h5"
    if Path(initial.filepath) != legacy_path:
        Path(initial.filepath).rename(legacy_path)
    write_year_file_stamp(legacy_path, year_file_stamp())

    with pytest.raises(FileNotFoundError, match="sample@local_year_2024.h5"):
        load_datasets(**kwargs)
    with pytest.raises(ValueError, match="Explicit local dataset paths bypass"):
        ensure_datasets(**kwargs)

    result = ensure_datasets(allow_unmanaged=True, **kwargs)
    assert list(result) == ["sample@local_2024"]
    assert list(load_datasets(**kwargs)) == ["sample@local_2024"]
    assert read_year_file_stamp(legacy_path) == year_file_stamp()


def test_managed_microsimulation_uses_each_exact_same_stem_source(
    bundle_with_same_stem_sources,
):
    old, new, references = bundle_with_same_stem_sources
    for selector, weight in [(old, 4), (new, 12)]:
        simulation = pe.us.managed_microsimulation(dataset=selector)

        assert simulation.calculate("household_weight", 2024).values.sum() == weight
        assert simulation.policyengine_bundle["runtime_dataset"] == "source"
        assert simulation.policyengine_bundle["runtime_dataset_uri"] == (
            manifest.resolve_dataset_reference("us", selector)
        )
        assert simulation.policyengine_bundle["runtime_dataset_sha256"] == (
            references[selector].sha256
        )


@pytest.mark.parametrize("operation", [create_datasets, load_datasets])
@pytest.mark.parametrize(
    "spelling",
    ["populace", "microcosm", None],
    ids=["populace", "microcosm", "default"],
)
def test_year_files_use_artifact_stem_keys(
    tmp_path, bundle_with_renamed_artifact, operation, spelling
):
    suffix, stem = bundle_with_renamed_artifact
    kwargs = {"years": [YEAR], "data_folder": str(tmp_path)}
    if operation is load_datasets:
        create_datasets(**kwargs)
    if spelling is not None:
        kwargs["datasets"] = [f"{spelling}_{suffix}"]

    result = operation(**kwargs)

    assert list(result) == [f"{stem}_{YEAR}"]
    assert (
        Path(result[f"{stem}_{YEAR}"].filepath) == tmp_path / f"{stem}_year_{YEAR}.h5"
    )


@pytest.mark.parametrize(
    "build_as,load_as", [("populace", "microcosm"), ("microcosm", "populace")]
)
def test_year_files_are_reused_across_selectors(
    tmp_path, monkeypatch, bundle_with_renamed_artifact, build_as, load_as
):
    suffix, stem = bundle_with_renamed_artifact
    kwargs = {"years": [YEAR], "data_folder": str(tmp_path)}
    (created,) = create_datasets(datasets=[f"{build_as}_{suffix}"], **kwargs).values()

    def unexpected_rebuild(*args, **kwargs):
        pytest.fail("The other selector must reuse the existing year file")

    monkeypatch.setattr(us_datasets, "create_datasets", unexpected_rebuild)
    (loaded,) = ensure_datasets(datasets=[f"{load_as}_{suffix}"], **kwargs).values()

    assert (
        Path(loaded.filepath)
        == Path(created.filepath)
        == tmp_path / f"{stem}_year_{YEAR}.h5"
    )
    assert loaded.metadata == created.metadata
    pd.testing.assert_frame_equal(loaded.data.household, created.data.household)


@pytest.mark.usefixtures("extend_only_through_2024")
def test_ensure_migrates_the_default_cache_across_selector_spellings(
    tmp_path, bundle_with_renamed_artifact
):
    suffix, stem = bundle_with_renamed_artifact
    key = f"populace_{suffix}"
    alias = f"microcosm_{suffix}"
    uri = manifest.resolve_dataset_reference("us", key)
    kwargs = {"years": [2024], "data_folder": str(tmp_path)}
    (initial,) = create_datasets(**kwargs).values()
    for request, allow_unmanaged in [(None, False), ([alias], True), ([uri], False)]:
        write_year_file_stamp(initial.filepath, year_file_stamp())
        with pytest.raises(ValueError, match="no source SHA-256"):
            load_datasets(datasets=request, **kwargs)
        result = ensure_datasets(
            datasets=request, allow_unmanaged=allow_unmanaged, **kwargs
        )
        assert result[f"{stem}_2024"].filepath == initial.filepath
        assert read_year_file_stamp(initial.filepath)["source_sha256"] == (
            us_datasets._managed_source_sha256(key)
        )
        assert load_datasets(datasets=[alias], **kwargs)[f"{stem}_2024"].filepath == (
            initial.filepath
        )


@pytest.mark.usefixtures("extend_only_through_2024")
@pytest.mark.parametrize("source_kind", ["local", "symlink"])
def test_unmanaged_year_file_migration_preserves_bundle_enforcement(
    tmp_path, source_kind
):
    source = Path(_write_source(tmp_path / "raw.h5"))
    if source_kind == "symlink":
        source, target = tmp_path / "link.h5", source
        source.symlink_to(target)
    kwargs = {
        "datasets": [str(source)],
        "years": [2024],
        "data_folder": str(tmp_path / "data"),
    }
    (initial,) = create_datasets(allow_unmanaged=True, **kwargs).values()
    write_year_file_stamp(initial.filepath, year_file_stamp())
    for operation in (load_datasets, ensure_datasets):
        (reopened,) = operation(**kwargs).values()
        assert reopened.filepath == initial.filepath
        assert RECORD_KEY not in reopened.metadata
    assert read_year_file_stamp(initial.filepath) == year_file_stamp()

    stale_stamp = year_file_stamp()
    stale_stamp["revision"] -= 1
    write_year_file_stamp(initial.filepath, stale_stamp)
    with pytest.raises(ValueError, match="year-file format revision"):
        load_datasets(**kwargs)
    for operation in (ensure_datasets, create_datasets):
        with pytest.raises(ValueError, match="Explicit local dataset paths bypass"):
            operation(**kwargs)
    assert read_year_file_stamp(initial.filepath) == stale_stamp

    (rebuilt,) = ensure_datasets(allow_unmanaged=True, **kwargs).values()
    assert read_year_file_stamp(rebuilt.filepath) == year_file_stamp()
    (reopened,) = load_datasets(**kwargs).values()
    assert reopened.metadata == rebuilt.metadata


@pytest.mark.parametrize(
    "selector", ["populace_us_2024_acs_local", "microcosm_us_2024_acs_local"]
)
def test_year_files_carry_the_declarations_for_every_year(
    tmp_path, legacy_files, selector
):
    data_folder = str(tmp_path / "data")
    years = [2025, 2026, 2027]
    created = create_datasets(datasets=[selector], years=years, data_folder=data_folder)
    assert legacy_files.requests == [
        selector,
        LIST_PIN.bundle_dataset,
    ]
    for year in years:
        dataset = created[f"populace_us_2024_acs_local_{year}"]
        assert (
            Path(dataset.filepath).name == f"populace_us_2024_acs_local_year_{year}.h5"
        )
        spm_unit = pd.DataFrame(dataset.data.spm_unit).set_index("spm_unit_id")
        person = pd.DataFrame(dataset.data.person).set_index("person_id")
        assert spm_unit[UNIVERSE_VARIABLE].tolist() == [
            "INCLUDED",
            "OUTSIDE",
            "OUTSIDE",
            "INCLUDED",
            "INCLUDED",
        ]
        # ACS: household head, as the model computes; ASEC: the list.
        assert person[INDEPENDENCE_ROLE].tolist() == [
            True,
            False,
            False,
            False,
            True,
            True,
        ]
        assert LegacySPMRecord.model_validate(dataset.metadata[RECORD_KEY]) == _record()

    loaded = ensure_datasets(
        datasets=[selector], years=[YEAR], data_folder=data_folder
    )[f"populace_us_2024_acs_local_{YEAR}"]
    assert legacy_files.requests == [selector, LIST_PIN.bundle_dataset]
    simulation = Simulation(dataset=loaded, tax_benefit_model_version=pe.us.model)
    simulation.run()
    spm_unit = _frame(simulation, "spm_unit")
    assert spm_unit.loc[OUTSIDE_UNITS, "spm_unit_net_income"].isna().all()
    assert spm_unit.loc[MEASURED_UNITS, "spm_unit_net_income"].notna().all()


@pytest.mark.parametrize("corruption", ["delete", "garbage", "revision"])
def test_out_of_date_year_files_are_cut_again(
    tmp_path, legacy_files, monkeypatch, corruption
):
    data_folder = tmp_path / "data"
    create_datasets(
        datasets=["populace_us_2024_acs_local"],
        years=[YEAR],
        data_folder=str(data_folder),
    )
    path = data_folder / f"populace_us_2024_acs_local_year_{YEAR}.h5"
    if corruption == "revision":
        monkeypatch.setattr(record, "ADAPTER_REVISION", record.ADAPTER_REVISION + 1)
    else:
        with h5py.File(path, "a") as file:
            del file[RECORD_H5_DATASET]
            if corruption == "garbage":
                file.create_dataset(
                    RECORD_H5_DATASET,
                    data="{not json",
                    dtype=h5py.string_dtype("utf-8"),
                )
    with pytest.raises(ValueError, match="out of date"):
        load_datasets(
            datasets=["populace_us_2024_acs_local"],
            years=[YEAR],
            data_folder=str(data_folder),
        )
    legacy_files.requests.clear()
    (regenerated,) = ensure_datasets(
        datasets=["populace_us_2024_acs_local"],
        years=[YEAR],
        data_folder=str(data_folder),
    ).values()
    assert legacy_files.requests == [
        "populace_us_2024_acs_local",
        LIST_PIN.bundle_dataset,
    ]
    regenerated_record = LegacySPMRecord.model_validate(
        regenerated.metadata[RECORD_KEY]
    )
    assert regenerated_record.profile.adapter_revision == record.ADAPTER_REVISION


def test_a_run_straight_over_a_legacy_source_derives_the_declarations(
    tmp_path, legacy_files, monkeypatch
):
    source_hash = runs.sha256_file(Path(legacy_files.source))
    monkeypatch.setattr(
        runs,
        "legacy_spm_source",
        lambda sha256: BUILD_O if sha256 == source_hash else None,
    )
    raw = PolicyEngineUSDataset(
        name="raw-legacy-source",
        description="The synthetic legacy source file itself",
        filepath=legacy_files.source,
        year=2024,
    )
    _cache.clear()
    simulation = Simulation(
        id="raw-legacy",
        dataset=raw,
        tax_benefit_model_version=pe.us.model,
        policy=REFORM,
    )
    simulation.ensure()
    spm_unit = _frame(simulation, "spm_unit")
    assert spm_unit.loc[OUTSIDE_UNITS, "spm_unit_net_income"].isna().all()
    assert spm_unit.loc[MEASURED_UNITS, "spm_unit_net_income"].notna().all()
    assert (
        LegacySPMRecord.model_validate(
            simulation.output_dataset.metadata[RECORD_KEY]
        ).independence_list_people
        == 2
    )

    _cache.clear()
    restored = Simulation(
        id=simulation.id,
        dataset=raw,
        tax_benefit_model_version=pe.us.model,
        policy=REFORM,
    )
    restored.load()
    assert restored.output_dataset.metadata[RECORD_KEY]["model_mode"] == "override"


@pytest.mark.parametrize(
    "selector", ["populace_us_2024_acs_local", "microcosm_us_2024_acs_local"]
)
def test_a_managed_simulation_of_a_legacy_source_applies_the_declarations(
    legacy_files, monkeypatch, selector
):
    materialize_list = MagicMock(wraps=declarations.materialize_dataset)
    monkeypatch.setattr(declarations, "materialize_dataset", materialize_list)
    simulation = pe.us.managed_microsimulation(dataset=selector)
    assert legacy_files.requests == [selector, LIST_PIN.bundle_dataset]
    materialize_list.assert_called_once_with(
        "us", LIST_PIN.bundle_dataset, data_dir=dataset_materialization.DEFAULT_DATA_DIR
    )
    assert simulation.policyengine_bundle["runtime_dataset"] == (
        "populace_us_2024_acs_local"
    )
    thresholds = simulation.calculate("spm_unit_spm_threshold", YEAR).values
    assert np.isnan(thresholds[[1, 2]]).all()
    assert np.isfinite(thresholds[[0, 3, 4]]).all()
    in_poverty = simulation.calculate("spm_unit_is_in_spm_poverty", YEAR).values
    assert np.isnan(in_poverty[[1, 2]]).all()
    recorded = LegacySPMRecord.model_validate(
        simulation.policyengine_bundle[RECORD_KEY]
    )
    assert recorded.model_mode == "override"
    assert recorded.outside_spm_units == 2


@pytest.fixture
def legacy_acs_uri(tmp_path, monkeypatch, extend_only_through_2024):
    key = "populace_us_2024_acs_local"
    source = Path(_write_source(tmp_path / f"{key}.h5"))
    registered = BUILD_O.model_copy(update={"source_sha256": sha256_file(source)})
    monkeypatch.setattr(registry, "LEGACY_SPM_SOURCES", (registered,))
    independence_list = _write_list(tmp_path / "source_spm_person_independence.csv")
    monkeypatch.setattr(
        declarations,
        "materialize_dataset",
        lambda *args, **kwargs: _bundle_source(independence_list, LIST_PIN.sha256),
    )
    bundle = manifest.get_release_manifest("us").model_copy(deep=True)
    installed_key = bundle.bundled_dataset_key(key)
    reference = bundle.datasets[installed_key].model_copy(
        update={
            "path": f"release/fixture/{source.name}",
            "sha256": registered.source_sha256,
            "metadata_sha256": None,
        }
    )
    bundle.datasets[installed_key] = reference
    for module in (manifest, dataset_materialization, us_datasets):
        monkeypatch.setattr(module, "get_release_manifest", lambda country: bundle)

    response = MagicMock(status_code=200)
    response.__enter__.return_value = response
    response.iter_content.return_value = [source.read_bytes()]
    download = MagicMock(return_value=response)
    monkeypatch.setattr(dataset_materialization.requests, "get", download)
    uri = manifest.resolve_dataset_reference("us", key)
    return key, uri, reference, source, registered, download


@pytest.mark.parametrize("operation", [load_datasets, ensure_datasets])
@pytest.mark.parametrize("force_copy", [False, True], ids=["link", "copy-fallback"])
def test_year_file_hydrates_the_validated_snapshot(
    tmp_path, monkeypatch, legacy_acs_uri, operation, force_copy
):
    key, _, _, _, _, _ = legacy_acs_uri
    kwargs = {"datasets": [key], "years": [2024], "data_folder": str(tmp_path / "data")}
    (created,) = create_datasets(**kwargs).values()
    shared_path = Path(created.filepath)
    replacement_path = shared_path.with_name("replacement.h5")
    other_record = _record()
    different_households = pd.DataFrame(created.data.household).assign(
        household_weight=3.0
    )
    replacement = created.model_copy(
        update={
            "filepath": str(replacement_path),
            "metadata": {
                **created.metadata,
                RECORD_KEY: other_record.model_dump(mode="json"),
            },
            "data": created.data.model_copy(
                update={
                    "household": MicroDataFrame(
                        different_households, weights="household_weight"
                    )
                }
            ),
        }
    )
    replacement.save()
    replacement_stamp = year_file_stamp(
        source_sha256=other_record.profile.source.source_sha256
    )
    write_year_file_stamp(replacement_path, replacement_stamp)

    if force_copy:
        monkeypatch.setattr(
            us_datasets.os,
            "link",
            MagicMock(side_effect=OSError("test cache does not support hard links")),
        )

    load = PolicyEngineUSDataset.load
    loads = 0

    def replace_before_loading(dataset):
        nonlocal loads
        if loads == 0:
            replacement_path.replace(shared_path)
        loads += 1
        load(dataset)

    monkeypatch.setattr(PolicyEngineUSDataset, "load", replace_before_loading)
    (loaded,) = operation(**kwargs).values()

    assert read_year_file_stamp(shared_path) == replacement_stamp
    assert loaded.filepath == created.filepath
    assert loaded.metadata[RECORD_KEY] == created.metadata[RECORD_KEY]
    pd.testing.assert_frame_equal(loaded.data.household, created.data.household)
    assert loads == 1


@pytest.mark.parametrize("allow_unmanaged", [False, True])
@pytest.mark.parametrize("seed", ["key", "uri", "old-revision", "old-register"])
def test_year_files_load_by_the_sources_uri_as_well_as_its_name(
    tmp_path, legacy_acs_uri, seed, allow_unmanaged
):
    key, uri, reference, source, registered, download = legacy_acs_uri
    cache = tmp_path / "data"
    kwargs = {"years": [2024], "data_folder": str(cache)}
    explicit_raw = cache / source.name
    managed_raw = cache / reference.path
    if seed == "uri":
        # Model the old explicit URI path: flat raw bytes and no SPM record.
        cache.mkdir()
        shutil.copyfile(source, explicit_raw)
        (initial,) = create_datasets(
            datasets=[str(explicit_raw)], allow_unmanaged=True, **kwargs
        ).values()
        assert RECORD_KEY not in initial.metadata
        legacy_flat = cache / f"{source.stem}_year_2024.h5"
        Path(initial.filepath).replace(legacy_flat)
        initial.filepath = str(legacy_flat)
    else:
        (initial,) = create_datasets(datasets=[key], **kwargs).values()
        assert managed_raw.read_bytes() == source.read_bytes()
    stamp = year_file_stamp()
    if seed == "old-revision":
        stamp["revision"] -= 1
    elif seed == "old-register":
        stamp["register"] = {}
    write_year_file_stamp(initial.filepath, stamp)
    download.reset_mock()

    with pytest.raises(ValueError, match="out of date"):
        load_datasets(datasets=[uri], **kwargs)
    (rebuilt,) = ensure_datasets(
        datasets=[uri], allow_unmanaged=allow_unmanaged, **kwargs
    ).values()

    assert rebuilt.filepath == initial.filepath
    if seed == "uri":
        download.assert_called_once()
        if allow_unmanaged:
            assert not managed_raw.exists()
        else:
            assert managed_raw.read_bytes() == source.read_bytes()
        assert explicit_raw.read_bytes() == source.read_bytes()
    else:
        assert managed_raw.read_bytes() == source.read_bytes()
        download.assert_not_called()
    assert read_year_file_stamp(rebuilt.filepath)["source_sha256"] == reference.sha256

    for selector in (uri, key, "microcosm_us_2024_acs_local"):
        (loaded,) = load_datasets(datasets=[selector], **kwargs).values()
        assert loaded.filepath == rebuilt.filepath
        assert loaded.metadata == rebuilt.metadata
        assert LegacySPMRecord.model_validate(
            loaded.metadata[RECORD_KEY]
        ).profile == expected_profile(registered)
    download.reset_mock()
    (ensured,) = ensure_datasets(datasets=[uri], **kwargs).values()
    assert ensured.metadata == rebuilt.metadata
    download.assert_not_called()


def test_explicit_pinned_legacy_uri_creates_reopenable_year_file(
    tmp_path, legacy_acs_uri
):
    key, uri, _, source, registered, download = legacy_acs_uri
    cache = tmp_path / "data"
    kwargs = {"years": [2024], "data_folder": str(cache)}
    with pytest.raises(ValueError, match="Explicit dataset URIs bypass"):
        create_datasets(datasets=[uri], **kwargs)
    download.assert_not_called()

    (created,) = create_datasets(
        datasets=[uri], allow_unmanaged=True, **kwargs
    ).values()

    download.assert_called_once()
    assert (cache / source.name).read_bytes() == source.read_bytes()
    assert LegacySPMRecord.model_validate(
        created.metadata[RECORD_KEY]
    ).profile == expected_profile(registered)
    (loaded,) = load_datasets(datasets=[key], **kwargs).values()
    assert loaded.metadata == created.metadata


@pytest.mark.parametrize("operation", [create_datasets, ensure_datasets])
@pytest.mark.parametrize("stale", [False, True], ids=["dangling", "stale"])
def test_pinned_uri_updates_legacy_raw_before_later_local_input(
    tmp_path, monkeypatch, legacy_acs_uri, operation, stale
):
    _, uri, _, source, _, download = legacy_acs_uri
    monkeypatch.chdir(tmp_path)
    cache = tmp_path / "data"
    cache.mkdir()
    raw = cache / source.name
    local = Path("local.h5")
    local.symlink_to(raw)
    if stale:
        _write_source(raw, household_weight=7.0)
    else:
        assert not local.exists()

    catalog = MagicMock(side_effect=AssertionError("The second input is local"))
    monkeypatch.setattr(manifest, "get_data_release_manifest", catalog)
    datasets = operation(
        datasets=[uri, str(local)],
        years=[2024],
        data_folder=str(cache),
        allow_unmanaged=True,
    )

    assert raw.read_bytes() == source.read_bytes()
    assert {
        key: dataset.data.household["household_weight"].sum()
        for key, dataset in datasets.items()
    } == {f"{source.stem}_2024": 4, "local_2024": 4}
    download.assert_called_once()
    catalog.assert_not_called()


@pytest.mark.parametrize("selector_kind", ["local", "bare-uri", "main-uri"])
def test_unpinned_year_files_do_not_replace_managed_flat_files(
    bundle_with_same_stem_sources, stub_explicit_hf_download, monkeypatch, selector_kind
):
    managed_key, other_key, references = bundle_with_same_stem_sources
    other_reference = references.pop(other_key)
    if selector_kind == "local":
        selector = str((Path("data") / other_reference.path).resolve())
    else:
        uri = manifest.resolve_dataset_reference("us", managed_key).rsplit("@", 1)[0]
        selector = f"{uri}@main" if selector_kind == "main-uri" else uri

    result_key = "source_2024"
    managed = ensure_datasets(datasets=[managed_key], years=[2024])[result_key]
    flat_path = Path(managed.filepath)
    flat_bytes = flat_path.read_bytes()
    with pytest.raises(FileNotFoundError):
        load_datasets(datasets=[selector], years=[2024])
    with pytest.raises(ValueError, match="bypass"):
        ensure_datasets(datasets=[selector], years=[2024])
    stub_explicit_hf_download.assert_not_called()

    unpinned = ensure_datasets(datasets=[selector], years=[2024], allow_unmanaged=True)[
        result_key
    ]
    assert unpinned.filepath != managed.filepath
    assert flat_path.read_bytes() == flat_bytes
    assert read_year_file_stamp(unpinned.filepath) == year_file_stamp()

    def unexpected_rebuild(*args, **kwargs):
        pytest.fail("Both year-file caches should be reusable")

    monkeypatch.setattr(us_datasets, "create_datasets", unexpected_rebuild)
    for request, cached, weight in [
        (managed_key, managed, 4),
        (selector, unpinned, 12),
    ]:
        for operation in (load_datasets, ensure_datasets):
            loaded = operation(datasets=[request], years=[2024])[result_key]
            assert loaded.filepath == cached.filepath
            assert loaded.data.household["household_weight"].sum() == weight


@pytest.mark.parametrize("selector_kind", ["local", "uri"])
def test_unpinned_request_refuses_an_unrelated_legacy_flat_file(
    bundle_with_same_stem_sources, stub_explicit_hf_download, selector_kind
):
    managed_key, other_key, references = bundle_with_same_stem_sources
    uri = manifest.resolve_dataset_reference("us", other_key)
    other_reference = references.pop(other_key)
    raw_path = (Path("data") / other_reference.path).resolve()
    selector = str(raw_path) if selector_kind == "local" else uri

    (legacy,) = create_datasets(datasets=[managed_key], years=[2024]).values()
    write_year_file_stamp(legacy.filepath, year_file_stamp())
    assert legacy.data.household["household_weight"].sum() == 4
    legacy_flat = Path(legacy.filepath)
    legacy_bytes = legacy_flat.read_bytes()
    with pytest.raises(FileNotFoundError):
        load_datasets(datasets=[selector], years=[2024])

    (rebuilt,) = ensure_datasets(
        datasets=[selector], years=[2024], allow_unmanaged=True
    ).values()
    (reopened,) = load_datasets(datasets=[selector], years=[2024]).values()
    assert reopened.filepath == rebuilt.filepath != legacy.filepath
    assert reopened.data.household["household_weight"].sum() == 12
    assert legacy_flat.read_bytes() == legacy_bytes


def test_legacy_release_catalog_name_rebuilds_through_its_pinned_uri(
    tmp_path, monkeypatch, legacy_acs_uri
):
    key, uri, _, _, registered, download = legacy_acs_uri
    alias = "fixture_catalog_dataset"
    catalog = SimpleNamespace(artifacts={alias: SimpleNamespace(uri=uri)})
    monkeypatch.setattr(manifest, "get_data_release_manifest", lambda country: catalog)
    kwargs = {"years": [2024], "data_folder": str(tmp_path / "data")}
    (initial,) = create_datasets(datasets=[key], **kwargs).values()
    write_year_file_stamp(initial.filepath, year_file_stamp())
    download.reset_mock()

    (rebuilt,) = ensure_datasets(datasets=[alias], **kwargs).values()
    (reopened,) = load_datasets(datasets=[alias], **kwargs).values()

    assert reopened.filepath == rebuilt.filepath == initial.filepath
    assert LegacySPMRecord.model_validate(
        reopened.metadata[RECORD_KEY]
    ).profile == expected_profile(registered)
    download.assert_not_called()


def test_a_year_without_a_declaration_is_refused_not_guessed(legacy_files):
    """The source stores 2024 onwards; an earlier year has no declaration."""
    from spm_calculator.errors import SPMInputError

    simulation = pe.us.managed_microsimulation(dataset="populace_us_2024_acs_local")
    with pytest.raises(SPMInputError) as error:
        simulation.calculate("spm_unit_spm_threshold", 2023)
    assert error.value.code == "SPM_UNIVERSE_REQUIRED"


def test_other_sources_get_no_declarations(tmp_path):
    source = _write_source(tmp_path / "other.h5")
    created = create_datasets(
        datasets=[source],
        years=[YEAR],
        data_folder=str(tmp_path / "data"),
        allow_unmanaged=True,
    )
    (dataset,) = created.values()
    assert RECORD_KEY not in dataset.metadata
    assert UNIVERSE_VARIABLE not in pd.DataFrame(dataset.data.spm_unit).columns
    assert INDEPENDENCE_ROLE not in pd.DataFrame(dataset.data.person).columns


# --- The microcosm#1263 rebuild: scope rule, roles stored -------------------

REBUILD = MICROCOSM_US_2024_ACS_LOCAL_MICROCOSM_1263
#: The roles the rebuilt source stores: ACS head, ASEC head and the ASEC teen
#: who heads their own SPM unit.
REBUILD_ROLES = [True, False, False, False, True, True]


@pytest.fixture
def rebuild_source(tmp_path):
    """Store the rebuilt source's SPM roles and raw measurement evidence."""
    frames = _source_frames()
    frames["person"][INDEPENDENCE_ROLE] = REBUILD_ROLES
    frames["household"]["state_fips"] = [53, 6, 6, 6]
    frames["household"]["congressional_district_geoid"] = [5301, 601, 602, 601]
    path = tmp_path / "populace_us_2024_acs_local.h5"
    with pd.HDFStore(path, mode="w") as store:
        for entity, frame in frames.items():
            store.put(entity, frame, format="table", data_columns=True)
        store.put("_time_period", pd.Series([2024]), format="table")
    return path


@pytest.fixture
def rebuild_files(rebuild_source, monkeypatch):
    """Serve a synthetic source as the bundle's certified ACS-local file."""
    requests = []

    def materialize(country, dataset=None, **kwargs):
        requests.append(dataset)
        return _bundle_source(rebuild_source, REBUILD.source_sha256)

    for module in (us_datasets, us_model, declarations):
        monkeypatch.setattr(module, "materialize_dataset", materialize)
    return SimpleSources(source=str(rebuild_source), requests=requests)


def test_the_bundle_certifies_the_rebuild():
    assert _bundle_acs_local_sha256() == REBUILD.source_sha256


def test_the_rebuilds_year_files_carry_its_scope_and_keep_its_roles(
    tmp_path, rebuild_files
):
    from policyengine.provenance.manifest import resolve_dataset_reference

    data_folder = str(tmp_path / "data")
    created = create_datasets(
        datasets=["populace_us_2024_acs_local"], years=[YEAR], data_folder=data_folder
    )
    # No independence list is fetched: the source stores the roles.
    assert rebuild_files.requests == ["populace_us_2024_acs_local"]
    (dataset,) = created.values()
    spm_unit = pd.DataFrame(dataset.data.spm_unit).set_index("spm_unit_id")
    person = pd.DataFrame(dataset.data.person).set_index("person_id")
    assert spm_unit[UNIVERSE_VARIABLE].tolist() == [
        "INCLUDED",
        "OUTSIDE",
        "OUTSIDE",
        "INCLUDED",
        "INCLUDED",
    ]
    assert person[INDEPENDENCE_ROLE].tolist() == REBUILD_ROLES
    assert LegacySPMRecord.model_validate(
        dataset.metadata[RECORD_KEY]
    ) == LegacySPMRecord(
        profile=expected_profile(REBUILD),
        outside_spm_units=2,
        included_spm_units=3,
    )

    # The region registry names the file by URI.
    uri = resolve_dataset_reference("us", "populace_us_2024_acs_local")
    (loaded,) = load_datasets(
        datasets=[uri], years=[YEAR], data_folder=data_folder
    ).values()
    simulation = Simulation(
        dataset=loaded,
        tax_benefit_model_version=pe.us.model,
        extra_variables=SPM_EXTRAS,
    )
    simulation.run()
    spm_unit = _frame(simulation, "spm_unit")
    assert spm_unit.loc[OUTSIDE_UNITS, "spm_unit_spm_threshold"].isna().all()
    assert spm_unit.loc[OUTSIDE_UNITS, "spm_unit_is_in_spm_poverty"].isna().all()
    assert spm_unit.loc[MEASURED_UNITS, "spm_unit_spm_threshold"].notna().all()
    assert spm_unit.loc[MEASURED_UNITS, "spm_unit_net_income"].notna().all()
    assert simulation.output_dataset.metadata[RECORD_KEY]["model_mode"] == "override"


def test_a_managed_simulation_of_the_rebuild_masks_group_quarters(rebuild_files):
    simulation = pe.us.managed_microsimulation(dataset="populace_us_2024_acs_local")
    thresholds = simulation.calculate("spm_unit_spm_threshold", YEAR).values
    assert np.isnan(thresholds[[1, 2]]).all()
    assert np.isfinite(thresholds[[0, 3, 4]]).all()
    in_poverty = simulation.calculate("spm_unit_is_in_spm_poverty", YEAR).values
    assert np.isnan(in_poverty[[1, 2]]).all()
    recorded = LegacySPMRecord.model_validate(
        simulation.policyengine_bundle[RECORD_KEY]
    )
    assert recorded.model_mode == "override"
    assert recorded.outside_spm_units == 2
    assert recorded.independence_list_people is None


@pytest.mark.usefixtures("extend_only_through_2024")
@pytest.mark.parametrize(
    ("region_code", "expected_spm_units"),
    [
        (None, [1, 2, 3, 4, 5]),
        ("state/ca", [2, 3, 4, 5]),
        ("congressional_district/CA-01", [2, 4, 5]),
    ],
    ids=["unscoped", "state", "district"],
)
def test_managed_microsimulation_of_pinned_acs_local_uri_applies_declarations(
    tmp_path, monkeypatch, rebuild_source, region_code, expected_spm_units
):
    from policyengine_core.reforms import Reform

    from policyengine.countries.us import us_region_registry

    monkeypatch.chdir(tmp_path)
    bundle = manifest.get_release_manifest("us").model_copy(deep=True)
    key = bundle.bundled_dataset_key("populace_us_2024_acs_local")
    assert key is not None
    reference = bundle.datasets[key]
    assert reference.sha256 == REBUILD.source_sha256
    reference.sha256 = sha256_file(rebuild_source)
    source = REBUILD.model_copy(update={"source_sha256": reference.sha256})
    monkeypatch.setattr(registry, "LEGACY_SPM_SOURCES", (source,))
    for module in (manifest, dataset_materialization):
        monkeypatch.setattr(module, "get_release_manifest", lambda country: bundle)
    uri = manifest.resolve_dataset_reference("us", key)
    scoping_strategy = None
    if region_code is not None:
        region = us_region_registry.get(region_code)
        assert region is not None
        assert region.dataset_path == uri
        assert region.scoping_strategy is not None
        uri = region.dataset_path
        scoping_strategy = region.scoping_strategy
    response = MagicMock(status_code=200)
    response.__enter__.return_value = response
    response.iter_content.return_value = [rebuild_source.read_bytes()]
    download = MagicMock(return_value=response)
    monkeypatch.setattr(dataset_materialization.requests, "get", download)

    reform = Reform.from_dict(
        {
            "gov.irs.deductions.standard.amount.SINGLE": {
                "2024-01-01.2100-12-31": 100_000
            }
        },
        country_id="us",
    )
    simulation = pe.us.managed_microsimulation(
        dataset=uri,
        allow_unmanaged=True,
        scoping_strategy=scoping_strategy,
        reform=reform,
    )

    download.assert_called_once()
    assert RECORD_KEY in simulation.policyengine_bundle
    recorded = LegacySPMRecord.model_validate(
        simulation.policyengine_bundle[RECORD_KEY]
    )
    assert recorded.profile == expected_profile(source)
    assert recorded.model_mode == "override"
    assert recorded.outside_spm_units == 2
    assert simulation.policyengine_bundle["runtime_dataset_sha256"] == reference.sha256
    if scoping_strategy is not None:
        assert (
            simulation.policyengine_bundle["scoping"]["cache_key"]
            == scoping_strategy.cache_key
        )
    outside = np.isin(expected_spm_units, OUTSIDE_UNITS)
    for branch in (simulation, simulation.baseline):
        assert branch.calculate("spm_unit_id", 2024).tolist() == expected_spm_units
        assert np.isfinite(branch.calculate("income_tax", 2024).values).all()
        thresholds = branch.calculate("spm_unit_spm_threshold", 2024).values
        np.testing.assert_array_equal(np.isnan(thresholds), outside)
        assert np.isfinite(thresholds[~outside]).all()
        in_poverty = branch.calculate("spm_unit_is_in_spm_poverty", 2024).values
        np.testing.assert_array_equal(np.isnan(in_poverty), outside)
