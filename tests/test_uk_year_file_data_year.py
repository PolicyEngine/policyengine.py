"""UK year files reproduce a direct policyengine-uk run of their source.

policyengine-uk takes the first year of a dataset as observed data. Its State
Pension formulas split each person's reported State Pension against that
year's legislated rates and scale the share to the simulated year's rates,
which follow the triple lock. ``create_datasets`` cuts year files from the
projection policyengine-uk makes of the source, so each file keeps the
observed year and its tables, and ``run()`` rebuilds that projection. A year
file passed to policyengine-uk on its own would make the simulated year the
observed year, and the State Pension would follow the CPI uprating of its
reported amount instead (PolicyEngine/policyengine.py#556).

Each test writes a tiny 2024 dataset in policyengine-uk's own file format,
cuts year files from it with ``create_datasets``, and compares a
policyengine.py run of a year file with ``policyengine_uk.Microsimulation``
on the source file, record by record.

Invariants exercised:

- Differential: for any source dataset and any year the source projects to,
  every output of a policyengine.py run of the year file equals the direct
  policyengine-uk run of the source, record by record. This holds with or
  without a reform, applied the same way to both, and for a year file loaded
  back from disk. Under row filtering (``RowFilterStrategy``) it holds, for
  the records kept, for person and benefit-unit variables that do not depend
  on dataset-wide normalisation. Variables normalised over the whole dataset,
  such as business-rates incidence through ``shareholding``, deciles, and
  relative poverty lines (including household flags mapped to people),
  become region-relative under scoping. That is a separate issue
  (PolicyEngine/policyengine.py#567).
- Round trip: saving and loading a year file preserves its data year and
  the data year's tables.
- No aliasing: a run leaves the caller's dataset tables unchanged.
- Saved outputs: a saved UK output records the data year its run anchored
  on, and an output saved without one is refused, so ``Simulation.ensure()``
  runs it again.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from microdf import MicroDataFrame

pytest.importorskip("policyengine_uk")

import policyengine as pe  # noqa: E402
from policyengine.core import Simulation  # noqa: E402
from policyengine.core.scoping_strategy import RowFilterStrategy  # noqa: E402
from policyengine.tax_benefit_models.uk.datasets import (  # noqa: E402
    DATA_YEAR_KEY,
    PolicyEngineUKDataset,
    UKYearData,
    create_datasets,
    ensure_datasets,
    load_datasets,
)
from policyengine.tax_benefit_models.uk.model import (  # noqa: E402
    _policyengine_uk_input,
)
from policyengine.utils.parametric_reforms import (  # noqa: E402
    simulation_modifier_from_parameter_values,
)


@pytest.fixture(autouse=True)
def _index_install(monkeypatch):
    """Run as if policyengine-uk came from a package index, however it is
    installed here: a local directory install refuses every saved output."""
    from policyengine.tax_benefit_models.uk import capital_gains_responses

    monkeypatch.setattr(capital_gains_responses, "installed_model_source", lambda: None)


DATA_YEAR = 2024
STATE_PENSION = [
    "basic_state_pension",
    "new_state_pension",
    "additional_state_pension",
    "state_pension",
]
PERSON_OUTPUTS = STATE_PENSION + ["state_pension_type", "income_tax"]
BENUNIT_OUTPUTS = ["pension_credit", "universal_credit"]
HOUSEHOLD_OUTPUTS = [
    "household_net_income",
    "hbai_household_net_income",
    "in_poverty_bhc",
    "in_poverty_ahc",
]
EXTRA_VARIABLES = {
    "person": PERSON_OUTPUTS,
    "benunit": BENUNIT_OUTPUTS,
    "household": HOUSEHOLD_OUTPUTS,
}


def _tables(
    ages=(70, 85, 78, 72, 40, 8, 90),
    genders=("FEMALE", "MALE", "MALE", "FEMALE", "MALE", "FEMALE", "FEMALE"),
    reported=(10_000.0, 9_000.0, 14_000.0, 13_500.0, 0.0, 0.0, 3_000.0),
) -> dict[str, pd.DataFrame]:
    """Seven people in four households, observed in 2024.

    The pensioners cover both State Pension types, below and above the
    flat-rate maximum (the excess is additional State Pension or a Protected
    Payment), and one Pension Credit claimant.
    """
    person = pd.DataFrame(
        {
            "person_id": [101, 102, 201, 202, 301, 302, 401],
            "person_benunit_id": [11, 11, 21, 22, 31, 31, 41],
            "person_household_id": [1, 1, 2, 2, 3, 3, 4],
            "age": list(ages),
            "gender": list(genders),
            "state_pension_reported": list(reported),
            "employment_income": [0.0, 0.0, 0.0, 0.0, 30_000.0, 0.0, 0.0],
            "private_pension_income": [2_000.0, 0.0, 5_000.0, 0.0, 0.0, 0.0, 0.0],
        }
    )
    benunit = pd.DataFrame({"benunit_id": [11, 21, 22, 31, 41]})
    household = pd.DataFrame(
        {
            "household_id": [1, 2, 3, 4],
            "household_weight": [1_000.0, 2_000.0, 1_500.0, 500.0],
            "region": ["LONDON", "SCOTLAND", "WALES", "NORTH_EAST"],
            "tenure_type": [
                "OWNED_OUTRIGHT",
                "RENT_PRIVATELY",
                "RENT_FROM_COUNCIL",
                "RENT_PRIVATELY",
            ],
            "council_tax": [2_000.0, 1_500.0, 1_800.0, 1_200.0],
            "rent": [0.0, 9_000.0, 6_000.0, 7_000.0],
        }
    )
    return {"person": person, "benunit": benunit, "household": household}


def _write_source(path, tables=None) -> str:
    """Write ``tables`` as a policyengine-uk single-year (2024) dataset."""
    from policyengine_uk.data import UKSingleYearDataset

    tables = tables or _tables()
    UKSingleYearDataset(**tables, fiscal_year=DATA_YEAR).save(str(path))
    return str(path)


def _cut(source: str, directory, years) -> dict[str, PolicyEngineUKDataset]:
    return create_datasets(
        datasets=[source],
        years=list(years),
        data_folder=str(directory),
        allow_unmanaged=True,
    )


def _run(dataset: PolicyEngineUKDataset, **kwargs) -> Simulation:
    simulation = Simulation(
        dataset=dataset,
        tax_benefit_model_version=pe.uk.model,
        extra_variables=EXTRA_VARIABLES,
        **kwargs,
    )
    simulation.run()
    return simulation


def _direct(source: str):
    from policyengine_uk import Microsimulation

    return Microsimulation(dataset=source)


def _assert_matches_direct(
    simulation: Simulation,
    direct,
    year: int,
    entities=("person", "benunit", "household"),
) -> None:
    """Every requested output equals the direct run for the records kept."""
    output = simulation.output_dataset.data
    for entity in entities:
        variables = EXTRA_VARIABLES[entity]
        id_column = f"{entity}_id"
        frame = pd.DataFrame(getattr(output, entity))
        direct_ids = direct.calculate(id_column, year).values
        positions = pd.Index(direct_ids).get_indexer(frame[id_column])
        assert (positions >= 0).all()
        for variable in variables:
            expected = np.asarray(direct.calculate(variable, year).values)[positions]
            actual = frame[variable].to_numpy()
            if expected.dtype.kind in "fiub":
                np.testing.assert_allclose(
                    actual.astype(float),
                    expected.astype(float),
                    rtol=1e-6,
                    atol=1e-3,
                    err_msg=f"{entity}.{variable} in {year}",
                )
            else:
                assert list(actual.astype(str)) == list(expected.astype(str)), (
                    f"{entity}.{variable} in {year}"
                )


@pytest.fixture(scope="module")
def source(tmp_path_factory) -> str:
    return _write_source(tmp_path_factory.mktemp("source") / "tiny_uk_2024.h5")


@pytest.fixture(scope="module")
def year_files(source, tmp_path_factory) -> dict[str, PolicyEngineUKDataset]:
    return _cut(source, tmp_path_factory.mktemp("data"), [2024, 2025, 2026, 2028])


@pytest.fixture(scope="module")
def direct(source):
    return _direct(source)


@pytest.mark.parametrize("year", [2024, 2025, 2026, 2028])
def test_year_file_run_matches_direct_policyengine_uk_run(year_files, direct, year):
    simulation = _run(year_files[f"tiny_uk_2024_{year}"])

    _assert_matches_direct(simulation, direct, year)


def test_year_file_alone_would_not_match(year_files, direct):
    """The fixture exercises the fix: the 2026 tables as observed data differ.

    Passed to policyengine-uk on its own, the projected 2026 frame makes 2026
    the observed year, and the State Pension follows the CPI uprating of its
    reported amount. This is what the year file ran as before #556.
    """
    from policyengine_uk import Microsimulation
    from policyengine_uk.data import UKSingleYearDataset

    data = year_files["tiny_uk_2024_2026"].data
    alone = Microsimulation(
        dataset=UKSingleYearDataset(
            person=pd.DataFrame(data.person).copy(),
            benunit=pd.DataFrame(data.benunit).copy(),
            household=pd.DataFrame(data.household).copy(),
            fiscal_year=2026,
        )
    )
    direct_pension = direct.calculate("state_pension", 2026).values
    alone_pension = alone.calculate("state_pension", 2026).values
    receives = direct_pension > 0
    assert receives.sum() == 5
    # Every recipient's State Pension differs, and is lower: CPI grew less
    # than the State Pension rates between 2024 and 2026.
    assert (alone_pension[receives] < direct_pension[receives] - 1).all()


def test_projected_year_files_keep_their_data_year(year_files):
    projected = year_files["tiny_uk_2024_2026"]
    observed = year_files["tiny_uk_2024_2024"]

    assert projected.data_year == DATA_YEAR
    assert projected.data_year_data is not None
    assert observed.data_year == DATA_YEAR
    # The data year's own file holds its tables as `data`.
    assert observed.data_year_data is None
    # The data year's tables are the source's, untouched by the projection.
    pd.testing.assert_series_equal(
        pd.DataFrame(projected.data_year_data.person)["state_pension_reported"],
        pd.DataFrame(observed.data.person)["state_pension_reported"],
    )
    # The projected year's reported amount is uprated (by CPI).
    assert (
        pd.DataFrame(projected.data.person)["state_pension_reported"]
        > pd.DataFrame(observed.data.person)["state_pension_reported"]
    ).sum() == 5


def test_year_file_round_trips_its_data_year(year_files):
    saved = year_files["tiny_uk_2024_2026"]

    loaded = PolicyEngineUKDataset(
        name="reloaded",
        description="reloaded",
        filepath=saved.filepath,
        year=2026,
    )

    assert loaded.data_year == DATA_YEAR
    for entity in ("person", "benunit", "household"):
        pd.testing.assert_frame_equal(
            pd.DataFrame(getattr(loaded.data_year_data, entity)),
            pd.DataFrame(getattr(saved.data_year_data, entity)),
            check_categorical=False,
            check_dtype=False,
        )
        pd.testing.assert_frame_equal(
            pd.DataFrame(getattr(loaded.data, entity)),
            pd.DataFrame(getattr(saved.data, entity)),
            check_categorical=False,
            check_dtype=False,
        )


def test_scoped_run_matches_direct_run_for_the_records_kept(year_files, direct):
    simulation = _run(
        year_files["tiny_uk_2024_2026"],
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )

    kept = pd.DataFrame(simulation.output_dataset.data.person)["person_id"]
    assert sorted(kept) == [201, 202]
    # Household outputs can depend on dataset-wide normalisation, which row
    # filtering changes (PolicyEngine/policyengine.py#567).
    _assert_matches_direct(simulation, direct, 2026, entities=("person", "benunit"))


def test_run_leaves_the_callers_tables_unchanged(year_files):
    dataset = year_files["tiny_uk_2024_2026"]
    before = {
        name: pd.DataFrame(frame).copy()
        for name, frame in dataset.data.entity_data.items()
    }
    observed_before = {
        name: pd.DataFrame(frame).copy()
        for name, frame in dataset.data_year_data.entity_data.items()
    }

    _run(dataset)
    # policyengine-uk encodes enum columns in place on the tables of a
    # multi-year dataset it is given, which is what a projected run hands it.
    _run(
        dataset,
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="WALES"
        ),
    )

    for name, frame in dataset.data.entity_data.items():
        pd.testing.assert_frame_equal(pd.DataFrame(frame), before[name])
    for name, frame in dataset.data_year_data.entity_data.items():
        pd.testing.assert_frame_equal(pd.DataFrame(frame), observed_before[name])


def test_dataset_built_in_memory_runs_as_observed_data(source):
    """A dataset without a data year is observed data for its own year.

    That is how policyengine-uk treats a single-year dataset, so the run
    equals policyengine-uk on the same tables.
    """
    from policyengine_uk import Microsimulation
    from policyengine_uk.data import UKSingleYearDataset

    tables = _tables()
    weighted = _with_weights(tables)
    dataset = PolicyEngineUKDataset(
        name="observed-2026",
        description="tables taken as observed in 2026",
        year=2026,
        data=weighted,
    )
    simulation = _run(dataset)
    direct = Microsimulation(
        dataset=UKSingleYearDataset(
            **{name: frame.copy() for name, frame in tables.items()},
            fiscal_year=2026,
        )
    )

    _assert_matches_direct(simulation, direct, 2026)


def _with_weights(tables: dict[str, pd.DataFrame]) -> UKYearData:
    household = tables["household"]
    weight = dict(zip(household["household_id"], household["household_weight"]))
    person = tables["person"].assign(
        person_weight=tables["person"]["person_household_id"].map(weight)
    )
    benunit_household = person.drop_duplicates("person_benunit_id").set_index(
        "person_benunit_id"
    )["person_household_id"]
    benunit = tables["benunit"].assign(
        benunit_weight=tables["benunit"]["benunit_id"]
        .map(benunit_household)
        .map(weight)
    )
    return UKYearData(
        person=MicroDataFrame(person, weights="person_weight"),
        benunit=MicroDataFrame(benunit, weights="benunit_weight"),
        household=MicroDataFrame(household, weights="household_weight"),
    )


def test_projected_dataset_needs_its_data_year_tables(year_files):
    projected = year_files["tiny_uk_2024_2026"]

    with pytest.raises(ValueError, match="no data_year_data"):
        PolicyEngineUKDataset(
            name="x",
            description="x",
            year=2026,
            data=projected.data,
            data_year=DATA_YEAR,
        )
    with pytest.raises(ValueError, match="after its year"):
        PolicyEngineUKDataset(
            name="x",
            description="x",
            year=2023,
            data=projected.data,
            data_year=DATA_YEAR,
            data_year_data=projected.data_year_data,
        )
    with pytest.raises(ValueError, match="no data_year"):
        PolicyEngineUKDataset(
            name="x",
            description="x",
            year=2026,
            data=projected.data,
            data_year_data=projected.data_year_data,
        )


def test_records_missing_from_the_data_year_are_refused(year_files):
    projected = year_files["tiny_uk_2024_2026"]
    observed = projected.data_year_data
    dropped = UKYearData(
        person=MicroDataFrame(
            pd.DataFrame(observed.person).iloc[1:], weights="person_weight"
        ),
        benunit=observed.benunit,
        household=observed.household,
    )
    dataset = PolicyEngineUKDataset(
        name="x",
        description="x",
        year=2026,
        data=projected.data,
        data_year=DATA_YEAR,
        data_year_data=dropped,
    )

    with pytest.raises(ValueError, match="1 person record"):
        _policyengine_uk_input(dataset)


def test_an_output_dataset_cannot_be_simulated(year_files):
    output = _run(year_files["tiny_uk_2024_2026"]).output_dataset
    assert output.data_year == DATA_YEAR
    assert output.data_year_data is None

    with pytest.raises(ValueError, match="cannot be simulated"):
        _policyengine_uk_input(output)


def _write_legacy_year_file(dataset: PolicyEngineUKDataset) -> None:
    """Rewrite a year file as policyengine.py wrote it before #556."""
    legacy = PolicyEngineUKDataset(
        name="legacy",
        description="legacy",
        filepath=dataset.filepath,
        year=dataset.year,
        data=dataset.data,
    )
    legacy.save()
    with pd.HDFStore(dataset.filepath, mode="r") as store:
        assert f"/{DATA_YEAR_KEY}" not in store.keys()


def test_load_datasets_refuses_a_year_file_without_a_data_year(source, tmp_path):
    created = _cut(source, tmp_path, [2026])
    _write_legacy_year_file(created["tiny_uk_2024_2026"])

    with pytest.raises(ValueError, match="no recorded data year"):
        load_datasets(datasets=[source], years=[2026], data_folder=str(tmp_path))


def test_ensure_datasets_regenerates_a_year_file_without_a_data_year(
    source, tmp_path, direct
):
    created = _cut(source, tmp_path, [2026])
    _write_legacy_year_file(created["tiny_uk_2024_2026"])

    ensured = ensure_datasets(
        datasets=[source],
        years=[2026],
        data_folder=str(tmp_path),
        allow_unmanaged=True,
    )

    assert ensured["tiny_uk_2024_2026"].data_year == DATA_YEAR
    reloaded = load_datasets(datasets=[source], years=[2026], data_folder=str(tmp_path))
    assert reloaded["tiny_uk_2024_2026"].data_year == DATA_YEAR
    _assert_matches_direct(_run(reloaded["tiny_uk_2024_2026"]), direct, 2026)


def test_year_file_loaded_from_disk_matches_direct_run(source, tmp_path, direct):
    """The production path: a second ensure_datasets() loads the files.

    Both tables come back through the HDF5 round trip, which stores object
    columns as categoricals (depending on the pandas version).
    """
    _cut(source, tmp_path, [2025, 2026])

    loaded = load_datasets(
        datasets=[source], years=[2025, 2026], data_folder=str(tmp_path)
    )

    for year in (2025, 2026):
        dataset = loaded[f"tiny_uk_2024_{year}"]
        assert dataset.data_year == DATA_YEAR
        assert dataset.data_year_data is not None
        _assert_matches_direct(_run(dataset), direct, year)


REFORM = {
    "gov.dwp.state_pension.new_state_pension.amount": 260.0,
    "gov.dwp.state_pension.basic_state_pension.amount": 200.0,
}


def test_reformed_year_file_run_matches_direct_run_with_the_same_reform(
    year_files, source, direct
):
    """A State Pension reform reaches the year-file run as it does the direct.

    policyengine.py applies a policy from the start of the simulated year.
    Before #556 the simulated year was also the data year, so the reform set
    the rate both numerator and denominator are taken from. With the data
    year anchored on the survey year, the reform scales the State Pension.
    """
    simulation = _run(year_files["tiny_uk_2024_2026"], policy=REFORM)
    reformed = _direct(source)
    simulation_modifier_from_parameter_values(simulation.policy.parameter_values)(
        reformed
    )

    _assert_matches_direct(simulation, reformed, 2026)
    # The reform raises every recipient's State Pension above the baseline.
    baseline = direct.calculate("state_pension", 2026).values
    raised = reformed.calculate("state_pension", 2026).values
    assert (raised[baseline > 0] > baseline[baseline > 0] + 1).all()


def test_projected_input_is_ordered_and_leaves_weights_to_the_model(year_files):
    dataset = year_files["tiny_uk_2024_2026"]

    built = _policyengine_uk_input(dataset)

    # policyengine-uk projects single-year datasets through 2032 from 2.130.0
    # (policyengine-uk#2376); years through 2030 are projected as before.
    assert built.years == list(range(2024, 2033))
    for year in built.years:
        if year == 2026:
            continue
        # A direct run calculates person and benefit-unit weights.
        assert "person_weight" not in built[year].person.columns
        assert "benunit_weight" not in built[year].benunit.columns
    assert "person_weight" in built[2026].person.columns


def test_saved_output_records_its_data_year_and_old_outputs_are_rerun(year_files):
    import uuid

    from policyengine.tax_benefit_models.common.model_version import (
        output_dataset_filepath,
    )

    dataset = year_files["tiny_uk_2024_2026"]
    run_id = f"uk-data-year-{uuid.uuid4().hex}"
    first = Simulation(
        id=run_id, dataset=dataset, tax_benefit_model_version=pe.uk.model
    )
    first.run()
    first.save()

    reloaded = Simulation(
        id=run_id, dataset=dataset, tax_benefit_model_version=pe.uk.model
    )
    reloaded.load()
    assert reloaded.output_dataset.data_year == DATA_YEAR

    # An output saved before #556 records no data year.
    path = output_dataset_filepath(first)
    PolicyEngineUKDataset(
        name="legacy-output",
        description="legacy-output",
        filepath=str(path),
        year=2026,
        is_output_dataset=True,
        data=first.output_dataset.data,
    ).save()
    legacy = Simulation(
        id=run_id, dataset=dataset, tax_benefit_model_version=pe.uk.model
    )
    with pytest.raises(ValueError, match="records none"):
        legacy.load()

    legacy.ensure()
    assert legacy.output_dataset.data_year == DATA_YEAR
    with pd.HDFStore(path, mode="r") as store:
        assert f"/{DATA_YEAR_KEY}" in store.keys()


@settings(
    max_examples=6,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture],
)
@given(
    ages=st.lists(st.integers(min_value=60, max_value=100), min_size=7, max_size=7),
    genders=st.lists(st.sampled_from(["MALE", "FEMALE"]), min_size=7, max_size=7),
    reported=st.lists(
        st.floats(min_value=0, max_value=25_000, allow_nan=False),
        min_size=7,
        max_size=7,
    ),
    year=st.integers(min_value=2025, max_value=2030),
)
def test_any_year_file_matches_the_direct_run(
    tmp_path_factory, ages, genders, reported, year
):
    """Differential invariant over random pensioners and projection years."""
    directory = tmp_path_factory.mktemp("random")
    source = _write_source(
        directory / "random_uk_2024.h5",
        _tables(ages=ages, genders=genders, reported=reported),
    )
    created = _cut(source, directory / "data", [year])

    simulation = _run(created[f"random_uk_2024_{year}"])

    _assert_matches_direct(simulation, _direct(source), year)


def test_round75_uk_isa_income_contract_preserved_across_create_and_load(tmp_path):
    """Round 75 P0 #4: create_datasets + _policyengine_uk_input preserve isa_income_contract
    so normalized UK savings interest is never double-subtracted by policyengine-uk.
    """
    from policyengine_uk import Microsimulation
    from policyengine_uk.data import UKSingleYearDataset

    person = pd.DataFrame(
        {
            "person_id": [1],
            "person_benunit_id": [1],
            "person_household_id": [1],
            "age": [35],
            "employment_income": [50_000.0],
            "savings_interest_income": [5_000.0],
            "individual_savings_account_interest_income": [2_000.0],
        }
    )
    benunit = pd.DataFrame({"benunit_id": [1]})
    household = pd.DataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "oa_code": ["E00000001"],
            "council_tax": [0.0],
            "rent": [0.0],
            "tenure_type": ["OWNED_OUTRIGHT"],
        }
    )
    src_path = tmp_path / "isa_legacy_2025.h5"
    UKSingleYearDataset(
        person=person,
        benunit=benunit,
        household=household,
        fiscal_year=2025,
    ).save(str(src_path))

    direct = Microsimulation(dataset=str(src_path))
    created = create_datasets(
        datasets=[str(src_path)],
        years=[2025],
        data_folder=str(tmp_path / "out"),
        allow_unmanaged=True,
    )
    ds_mem = created["isa_legacy_2025_2025"]
    ds_disk = load_datasets(
        datasets=[str(src_path)],
        years=[2025],
        data_folder=str(tmp_path / "out"),
    )["isa_legacy_2025_2025"]

    for candidate in (ds_mem, ds_disk):
        rebuilt = Microsimulation(dataset=_policyengine_uk_input(candidate))
        assert float(
            rebuilt.calculate("capital_income", 2025).iloc[0]
        ) == pytest.approx(
            float(direct.calculate("capital_income", 2025).iloc[0]), abs=1e-4
        )
        assert float(rebuilt.calculate("income_tax", 2025).iloc[0]) == pytest.approx(
            float(direct.calculate("income_tax", 2025).iloc[0]), abs=1e-4
        )


def test_round76_uk_cache_invalidation_group_id_dtypes_and_intervening_isa(tmp_path):
    """Round 76 regressions:
    - P0 #3: ensure_datasets regenerates pre-contract cache files that lack
      policyengine_uk_isa_income_contract (and load_datasets refuses them).
    - P1 #2: _match_records aligns int vs str group/person IDs across years.
    - P1 #4: create_datasets materializes an intervening-year ISA observation
      onto the target year file so 2026 replay matches direct Microsimulation.
    """
    from pathlib import Path

    from policyengine_uk import Microsimulation
    from policyengine_uk.data import UKMultiYearDataset, UKSingleYearDataset

    from policyengine.tax_benefit_models.uk.datasets import (
        ISA_INCOME_CONTRACT_FILE_KEY,
    )

    # P0 #3: Legacy cache missing ISA contract is refused by load_datasets and regenerated by ensure_datasets.
    src_25 = tmp_path / "isa_cache_2025.h5"
    UKSingleYearDataset(
        person=pd.DataFrame(
            {
                "person_id": [1],
                "person_benunit_id": [1],
                "person_household_id": [1],
                "age": [35],
                "employment_income": [50_000.0],
                "savings_interest_income": [5_000.0],
                "individual_savings_account_interest_income": [2_000.0],
            }
        ),
        benunit=pd.DataFrame({"benunit_id": [1]}),
        household=pd.DataFrame(
            {
                "household_id": [1],
                "household_weight": [1.0],
                "oa_code": ["E00000001"],
                "council_tax": [0.0],
                "rent": [0.0],
                "tenure_type": ["OWNED_OUTRIGHT"],
            }
        ),
        fiscal_year=2025,
    ).save(str(src_25))
    out_dir = tmp_path / "cache_out"
    created = create_datasets(
        datasets=[str(src_25)],
        years=[2025],
        data_folder=str(out_dir),
        allow_unmanaged=True,
    )
    yf_path = Path(created["isa_cache_2025_2025"].filepath)
    with pd.HDFStore(yf_path, mode="a") as store:
        store.remove(ISA_INCOME_CONTRACT_FILE_KEY)
    with pytest.raises(ValueError, match="ISA"):
        load_datasets(datasets=[str(src_25)], years=[2025], data_folder=str(out_dir))
    ensured = ensure_datasets(
        datasets=[str(src_25)],
        years=[2025],
        data_folder=str(out_dir),
        allow_unmanaged=True,
    )["isa_cache_2025_2025"]
    rebuilt = Microsimulation(dataset=_policyengine_uk_input(ensured))
    assert float(rebuilt.calculate("capital_income", 2025).iloc[0]) == pytest.approx(
        5_000.0, abs=1e-4
    )
    assert float(rebuilt.calculate("income_tax", 2025).iloc[0]) == pytest.approx(
        8_432.0, abs=1.0
    )

    # P1 #4: Intervening 2025 ISA=2000 preserved in 2026 year file.
    def _yr(y, isa=None):
        p = pd.DataFrame(
            {
                "person_id": [1],
                "person_benunit_id": [1],
                "person_household_id": [1],
                "age": [35],
                "employment_income": [50_000.0],
                "savings_interest_income": [5_000.0],
            }
        )
        if isa is not None:
            p["individual_savings_account_interest_income"] = [isa]
        return UKSingleYearDataset(
            fiscal_year=y,
            person=p,
            benunit=pd.DataFrame({"benunit_id": [1]}),
            household=pd.DataFrame(
                {
                    "household_id": [1],
                    "household_weight": [1.0],
                    "oa_code": ["E00000001"],
                    "council_tax": [0.0],
                    "rent": [0.0],
                    "tenure_type": ["OWNED_OUTRIGHT"],
                }
            ),
        )

    src_3yr = tmp_path / "isa_intervening.h5"
    UKMultiYearDataset(datasets=[_yr(2024), _yr(2025, isa=2_000.0), _yr(2026)]).save(
        str(src_3yr)
    )
    direct_3yr = Microsimulation(dataset=str(src_3yr))
    out_3yr = tmp_path / "out_3yr"
    create_datasets(
        datasets=[str(src_3yr)],
        years=[2026],
        data_folder=str(out_3yr),
        allow_unmanaged=True,
    )
    loaded_26 = load_datasets(
        datasets=[str(src_3yr)], years=[2026], data_folder=str(out_3yr)
    )["isa_intervening_2026"]
    rebuilt_26 = Microsimulation(dataset=_policyengine_uk_input(loaded_26))
    assert float(rebuilt_26.calculate("capital_income", 2026).iloc[0]) == pytest.approx(
        float(direct_3yr.calculate("capital_income", 2026).iloc[0]), abs=1e-4
    )
    assert float(
        rebuilt_26.calculate("household_net_income", 2026).iloc[0]
    ) == pytest.approx(
        float(direct_3yr.calculate("household_net_income", 2026).iloc[0]), abs=1e-2
    )

    # Round 77 P1 #2: Intervening 2026 non_cash_isa_cash_interest=2000 preserved in 2027
    # so isa_cash_interest_flat_rate_charge (£502.46) and net income match direct Microsimulation.
    def _yr_det(y, detail=None):
        p = pd.DataFrame(
            {
                "person_id": [1],
                "person_benunit_id": [1],
                "person_household_id": [1],
                "age": [35],
                "employment_income": [50_000.0],
                "savings_interest_income": [5_000.0],
            }
        )
        if detail is not None:
            p["non_cash_isa_cash_interest"] = [detail]
        return UKSingleYearDataset(
            fiscal_year=y,
            person=p,
            benunit=pd.DataFrame({"benunit_id": [1]}),
            household=pd.DataFrame(
                {
                    "household_id": [1],
                    "household_weight": [1.0],
                    "oa_code": ["E00000001"],
                    "council_tax": [0.0],
                    "rent": [0.0],
                    "tenure_type": ["OWNED_OUTRIGHT"],
                }
            ),
        )

    src_det = tmp_path / "isa_detail_2027.h5"
    UKMultiYearDataset(
        datasets=[_yr_det(2025), _yr_det(2026, detail=2_000.0), _yr_det(2027)]
    ).save(str(src_det))
    direct_det = Microsimulation(dataset=str(src_det))
    out_det = tmp_path / "out_det"
    create_datasets(
        datasets=[str(src_det)],
        years=[2027],
        data_folder=str(out_det),
        allow_unmanaged=True,
    )
    loaded_27 = load_datasets(
        datasets=[str(src_det)], years=[2027], data_folder=str(out_det)
    )["isa_detail_2027_2027"]
    rebuilt_27 = Microsimulation(dataset=_policyengine_uk_input(loaded_27))
    assert float(
        rebuilt_27.calculate("isa_cash_interest_flat_rate_charge", 2027).iloc[0]
    ) == pytest.approx(
        float(direct_det.calculate("isa_cash_interest_flat_rate_charge", 2027).iloc[0]),
        abs=1e-2,
    )
    assert float(
        rebuilt_27.calculate("household_net_income", 2027).iloc[0]
    ) == pytest.approx(
        float(direct_det.calculate("household_net_income", 2027).iloc[0]), abs=1e-2
    )

    # Round 78 P1 #3: Stale pre-v2 year files (which have ISA_INCOME_CONTRACT_FILE_KEY
    # but lack UK_YEAR_FILE_CACHE_VERSION_FILE_KEY and omit materialized intervening
    # non_cash_isa_cash_interest) are refused by load_datasets and regenerated by
    # ensure_datasets so the ISA flat-rate charge matches fresh generation.
    from policyengine.tax_benefit_models.uk.datasets import (
        UK_YEAR_FILE_CACHE_VERSION_FILE_KEY,
    )

    year_27_file = out_det / "isa_detail_2027_year_2027.h5"
    with pd.HDFStore(year_27_file, mode="a") as store:
        store.remove(UK_YEAR_FILE_CACHE_VERSION_FILE_KEY)
        p_stale = store["person"].drop(
            columns=["non_cash_isa_cash_interest"], errors="ignore"
        )
        store.put("person", p_stale, format="table")
    with pytest.raises(ValueError, match="cache format"):
        load_datasets(datasets=[str(src_det)], years=[2027], data_folder=str(out_det))
    ensured_27 = ensure_datasets(
        datasets=[str(src_det)],
        years=[2027],
        data_folder=str(out_det),
        allow_unmanaged=True,
    )["isa_detail_2027_2027"]
    rebuilt_ensured_27 = Microsimulation(dataset=_policyengine_uk_input(ensured_27))
    assert float(
        rebuilt_ensured_27.calculate("isa_cash_interest_flat_rate_charge", 2027).iloc[0]
    ) == pytest.approx(
        float(direct_det.calculate("isa_cash_interest_flat_rate_charge", 2027).iloc[0]),
        abs=1e-2,
    )
    assert float(
        rebuilt_ensured_27.calculate("household_net_income", 2027).iloc[0]
    ) == pytest.approx(
        float(direct_det.calculate("household_net_income", 2027).iloc[0]), abs=1e-2
    )

    # Round 79 P1 #4: Year-file OA alignment handles household_id switching from int (1)
    # in 2024-2025 to str ("1") in 2026 so a 2025 Scottish move carries into 2026.
    def _yr_scot(y, hh_id, oa):
        return UKSingleYearDataset(
            fiscal_year=y,
            person=pd.DataFrame(
                {
                    "person_id": [1],
                    "person_benunit_id": [1],
                    "person_household_id": [hh_id],
                    "age": [35],
                    "employment_income": [50_000.0],
                }
            ),
            benunit=pd.DataFrame({"benunit_id": [1]}),
            household=pd.DataFrame(
                {
                    "household_id": [hh_id],
                    "household_weight": [1.0],
                    "oa_code": [oa],
                    "council_tax": [0.0],
                    "rent": [0.0],
                    "tenure_type": ["OWNED_OUTRIGHT"],
                }
            ),
        )

    src_scot = tmp_path / "scot_mixed_id.h5"
    UKMultiYearDataset(
        datasets=[
            _yr_scot(2024, 1, "E00000001"),
            _yr_scot(2025, 1, "S00135307"),
            _yr_scot(2026, "1", ""),
        ]
    ).save(str(src_scot))
    direct_scot = Microsimulation(dataset=str(src_scot))
    out_scot = tmp_path / "out_scot"
    create_datasets(
        datasets=[str(src_scot)],
        years=[2026],
        data_folder=str(out_scot),
        allow_unmanaged=True,
    )
    loaded_scot = load_datasets(
        datasets=[str(src_scot)], years=[2026], data_folder=str(out_scot)
    )["scot_mixed_id_2026"]
    rebuilt_scot = Microsimulation(dataset=_policyengine_uk_input(loaded_scot))
    assert float(rebuilt_scot.calculate("income_tax", 2026).iloc[0]) == pytest.approx(
        float(direct_scot.calculate("income_tax", 2026).iloc[0]), abs=1e-2
    )

    # Round 80 P1 #3: Zero-padded household IDs ("001") preserve Scottish OA move across year file.
    src_scot_pad = tmp_path / "scot_zero_padded_id.h5"
    UKMultiYearDataset(
        datasets=[
            _yr_scot(2024, "001", "E00000001"),
            _yr_scot(2025, "001", "S00135307"),
            _yr_scot(2026, "001", ""),
        ]
    ).save(str(src_scot_pad))
    direct_scot_pad = Microsimulation(dataset=str(src_scot_pad))
    out_scot_pad = tmp_path / "out_scot_pad"
    create_datasets(
        datasets=[str(src_scot_pad)],
        years=[2026],
        data_folder=str(out_scot_pad),
        allow_unmanaged=True,
    )
    loaded_scot_pad = load_datasets(
        datasets=[str(src_scot_pad)], years=[2026], data_folder=str(out_scot_pad)
    )["scot_zero_padded_id_2026"]
    rebuilt_scot_pad = Microsimulation(dataset=_policyengine_uk_input(loaded_scot_pad))
    assert str(rebuilt_scot_pad.calculate("oa_code", 2026).iloc[0]) == "S00135307"
    assert float(
        rebuilt_scot_pad.calculate("income_tax", 2026).iloc[0]
    ) == pytest.approx(
        float(direct_scot_pad.calculate("income_tax", 2026).iloc[0]), abs=1e-2
    )

    # Round 81 P1 #4 & #5: Wrapper Simulation.run() handles both int->str ("1") Scotland
    # scoping and int->zero-padded ("001") household_id/person_id transitions cleanly.
    from policyengine.core import Simulation as WrapperSimulation
    from policyengine.core.scoping_strategy import RowFilterStrategy
    from policyengine.tax_benefit_models.uk.model import PolicyEngineUKLatest

    # P1 #4: int 1 (2024 Scottish OA) -> str "1" (2026 blank OA) scoped to SCOTLAND.
    src_scope_r81 = tmp_path / "scot_scope_mixed.h5"
    UKMultiYearDataset(
        datasets=[
            _yr_scot(2024, 1, "S00135307"),
            _yr_scot(2026, "1", ""),
        ]
    ).save(str(src_scope_r81))
    out_scope_r81 = tmp_path / "out_scope_r81"
    create_datasets(
        datasets=[str(src_scope_r81)],
        years=[2026],
        data_folder=str(out_scope_r81),
        allow_unmanaged=True,
    )
    ds_scope_r81 = load_datasets(
        datasets=[str(src_scope_r81)], years=[2026], data_folder=str(out_scope_r81)
    )["scot_scope_mixed_2026"]
    wrapper_sim_scope = WrapperSimulation(
        dataset=ds_scope_r81,
        tax_benefit_model_version=PolicyEngineUKLatest(),
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="SCOTLAND"
        ),
    )
    wrapper_sim_scope.run()
    assert len(wrapper_sim_scope.output_dataset.data.household) == 1
    assert float(
        wrapper_sim_scope.output_dataset.data.person["income_tax"].iloc[0]
    ) == pytest.approx(8_982.05, abs=1.0)

    # P1 #5: int 1 (2024 London, 2025 Scotland) -> zero-padded "001" (2026 blank OA) runs cleanly.
    src_pad_run = tmp_path / "scot_pad_run.h5"
    UKMultiYearDataset(
        datasets=[
            _yr_scot(2024, 1, "E00000001"),
            _yr_scot(2025, 1, "S00135307"),
            _yr_scot(2026, "001", ""),
        ]
    ).save(str(src_pad_run))
    out_pad_run = tmp_path / "out_pad_run"
    create_datasets(
        datasets=[str(src_pad_run)],
        years=[2026],
        data_folder=str(out_pad_run),
        allow_unmanaged=True,
    )
    ds_pad_run = load_datasets(
        datasets=[str(src_pad_run)], years=[2026], data_folder=str(out_pad_run)
    )["scot_pad_run_2026"]
    wrapper_sim_pad = WrapperSimulation(
        dataset=ds_pad_run,
        tax_benefit_model_version=PolicyEngineUKLatest(),
    )
    wrapper_sim_pad.run()
    assert float(
        wrapper_sim_pad.output_dataset.data.person["income_tax"].iloc[0]
    ) == pytest.approx(8_982.05, abs=1.0)

    # Round 84 P1 #5: distinct households ["1", "001"] swapping person_household_id
    # between data_year=2024 and year=2026 must raise ValueError instead of collapsing
    # both IDs via _normalize_id_key and applying the wrong tax jurisdiction.
    from microdf import MicroDataFrame

    from policyengine.tax_benefit_models.uk.datasets import (
        PolicyEngineUKDataset,
        UKYearData,
    )

    def _mk_r84_swap_year(hh_links: list[str]) -> UKYearData:
        return UKYearData(
            person=MicroDataFrame(
                pd.DataFrame(
                    {
                        "person_id": [10, 20],
                        "person_benunit_id": [1, 2],
                        "person_household_id": pd.Series(hh_links, dtype=object),
                        "person_weight": [1.0, 1.0],
                        "age": [36, 36],
                        "employment_income": [50_000.0, 50_000.0],
                    }
                ),
                weights="person_weight",
            ),
            benunit=MicroDataFrame(
                pd.DataFrame({"benunit_id": [1, 2], "benunit_weight": [1.0, 1.0]}),
                weights="benunit_weight",
            ),
            household=MicroDataFrame(
                pd.DataFrame(
                    {
                        "household_id": pd.Series(["1", "001"], dtype=object),
                        "oa_code": ["E00000001", "S00135307"],
                        "council_tax": [0.0, 0.0],
                        "household_weight": [1.0, 1.0],
                    }
                ),
                weights="household_weight",
            ),
        )

    ds_swap = PolicyEngineUKDataset(
        name="r84_swap_2026",
        description="Round 84 swapped household links regression",
        year=2026,
        data=_mk_r84_swap_year(["001", "1"]),
        data_year=2024,
        data_year_data=_mk_r84_swap_year(["1", "001"]),
    )
    with pytest.raises(ValueError, match="person_household_id"):
        WrapperSimulation(
            dataset=ds_swap,
            tax_benefit_model_version=PolicyEngineUKLatest(),
        ).run()

    # Round 85 P1 #7: observed ["1", "001", "2"] vs simulated ["1", "001", "0002"]
    # matches "1" and "001" exactly and unambiguously matches "2" -> "0002".
    from policyengine.tax_benefit_models.uk.model import _match_records

    def _mk_r85_tbl(hh_ids: list[str]) -> dict[str, pd.DataFrame]:
        return {
            "person": pd.DataFrame(
                {
                    "person_id": [11, 22, 33],
                    "person_benunit_id": [11, 22, 33],
                    "person_household_id": pd.Series(hh_ids, dtype=object),
                }
            ),
            "benunit": pd.DataFrame({"benunit_id": [11, 22, 33]}),
            "household": pd.DataFrame(
                {"household_id": pd.Series(hh_ids, dtype=object)}
            ),
        }

    matched_r85 = _match_records(
        _mk_r85_tbl(["1", "001", "2"]),
        _mk_r85_tbl(["1", "001", "0002"]),
        data_year=2024,
        year=2026,
    )
    assert matched_r85["household"]["household_id"].tolist() == ["1", "001", "2"]

    # Round 86 #7: scoped simulated table ["0002"] matches observed ["1", "001", "2"]
    # unambiguously because "2" is the sole observed record with normalized key 2.
    scoped_sim = {
        "person": pd.DataFrame(
            {
                "person_id": [33],
                "person_benunit_id": [33],
                "person_household_id": pd.Series(["0002"], dtype=object),
            }
        ),
        "benunit": pd.DataFrame({"benunit_id": [33]}),
        "household": pd.DataFrame({"household_id": pd.Series(["0002"], dtype=object)}),
    }
    matched_r86_scoped = _match_records(
        _mk_r85_tbl(["1", "001", "2"]),
        scoped_sim,
        data_year=2024,
        year=2026,
    )
    assert matched_r86_scoped["household"]["household_id"].tolist() == ["2"]

    # Round 87 #7: create_datasets on ["1", "001"] with 2025 Scotland move and 2026 blank OA
    # aligns effective OAs via populations["household"].ids (not int-coerced household_id)
    # so English and Scottish tax jurisdictions are never swapped.
    def _mk_r87_yr(y: int, oas: list[str]) -> UKSingleYearDataset:
        return UKSingleYearDataset(
            fiscal_year=y,
            person=pd.DataFrame(
                {
                    "person_id": [11, 22],
                    "person_benunit_id": [11, 22],
                    "person_household_id": pd.Series(["1", "001"], dtype=object),
                    "age": [35, 35],
                    "employment_income": [50_000.0, 50_000.0],
                }
            ),
            benunit=pd.DataFrame({"benunit_id": [11, 22]}),
            household=pd.DataFrame(
                {
                    "household_id": pd.Series(["1", "001"], dtype=object),
                    "oa_code": oas,
                    "tenure_type": ["OWNED_OUTRIGHT", "OWNED_OUTRIGHT"],
                    "council_tax": [0.0, 0.0],
                    "rent": [0.0, 0.0],
                    "household_weight": [1.0, 1.0],
                }
            ),
        )

    src_r87 = tmp_path / "r87_swap_oa.h5"
    UKMultiYearDataset(
        datasets=[
            _mk_r87_yr(2024, ["E00000001", "E00000001"]),
            _mk_r87_yr(2025, ["E00000001", "S00135307"]),
            _mk_r87_yr(2026, ["", ""]),
        ]
    ).save(str(src_r87))
    out_r87 = tmp_path / "out_r87"
    create_datasets(
        datasets=[str(src_r87)],
        years=[2026],
        data_folder=str(out_r87),
        allow_unmanaged=True,
    )
    ds_r87 = load_datasets(
        datasets=[str(src_r87)], years=[2026], data_folder=str(out_r87)
    )["r87_swap_oa_2026"]
    sim_r87 = WrapperSimulation(
        dataset=ds_r87,
        tax_benefit_model_version=PolicyEngineUKLatest(),
    )
    sim_r87.run()
    tax_r87 = dict(
        zip(
            sim_r87.output_dataset.data.person["person_id"].tolist(),
            sim_r87.output_dataset.data.person["income_tax"].tolist(),
        )
    )
    assert float(tax_r87[11]) == pytest.approx(7_486.0, abs=1.0)
    assert float(tax_r87[22]) == pytest.approx(8_982.05, abs=1.0)

    # Round 88 #3: create_datasets on additive ["1", "001"] with 2025 ISA [1000, 4000]
    # and reversed person rows in 2026 preserves each person's ISA income without swapping.
    from policyengine_uk.data.isa_income import ADDITIVE_CONTRACT

    def _mk_r88_isa_yr(y: int, pids: list[str], isa_vals=None) -> UKSingleYearDataset:
        p_cols = {
            "person_id": pd.Series(pids, dtype=object),
            "person_benunit_id": [1, 2] if pids == ["1", "001"] else [2, 1],
            "person_household_id": [1, 2] if pids == ["1", "001"] else [2, 1],
            "age": [35, 35],
            "employment_income": [50_000.0, 50_000.0],
            "savings_interest_income": [10_000.0, 10_000.0],
        }
        if isa_vals is not None:
            p_cols["individual_savings_account_interest_income"] = isa_vals
        return UKSingleYearDataset(
            fiscal_year=y,
            person=pd.DataFrame(p_cols),
            benunit=pd.DataFrame({"benunit_id": [1, 2]}),
            household=pd.DataFrame(
                {
                    "household_id": [1, 2],
                    "oa_code": ["E00000001", "E00000001"],
                    "tenure_type": ["OWNED_OUTRIGHT", "OWNED_OUTRIGHT"],
                    "council_tax": [0.0, 0.0],
                    "rent": [0.0, 0.0],
                    "household_weight": [1.0, 1.0],
                }
            ),
            isa_income_contract=ADDITIVE_CONTRACT,
        )

    src_r88 = tmp_path / "r88_isa_swap.h5"
    UKMultiYearDataset(
        datasets=[
            _mk_r88_isa_yr(2024, ["1", "001"]),
            _mk_r88_isa_yr(2025, ["1", "001"], [1_000.0, 4_000.0]),
            _mk_r88_isa_yr(2026, ["001", "1"]),
        ]
    ).save(str(src_r88))
    out_r88 = tmp_path / "out_r88"
    create_datasets(
        datasets=[str(src_r88)],
        years=[2026],
        data_folder=str(out_r88),
        allow_unmanaged=True,
    )
    ds_r88 = load_datasets(
        datasets=[str(src_r88)], years=[2026], data_folder=str(out_r88)
    )["r88_isa_swap_2026"]
    isa_by_pid = dict(
        zip(
            ds_r88.data.person["person_id"].tolist(),
            ds_r88.data.person["individual_savings_account_interest_income"].tolist(),
        )
    )
    assert float(isa_by_pid["1"]) == pytest.approx(1_030.20, abs=5.0)
    assert float(isa_by_pid["001"]) == pytest.approx(4_120.80, abs=10.0)
