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
- One read: ``load_datasets`` loads each year file once, when it constructs
  the dataset from the file's path.
- No aliasing: a run leaves the caller's dataset tables unchanged.
- Saved outputs: a saved UK output records the data year its run anchored
  on, and an output saved without one is refused, so ``Simulation.ensure()``
  runs it again.
- ISA income contract: a year file keeps policyengine-uk's ISA income
  contract for each set of tables it holds, so the differential holds for
  savings interest that includes ISA interest, in memory, from disk and
  under row filtering. A year file without the contract is refused and
  regenerated, and a projected dataset recording only one of its two
  contracts is refused. A contract of None records nothing, in memory and
  on disk. Loading a file takes the contracts from that file, so a file
  without one clears what an earlier load set. Each set of tables keeps its
  own contract, so gross data-year tables and additive simulated-year
  tables are not swapped.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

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
    DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY,
    DATA_YEAR_ISA_INCOME_CONTRACT_KEY,
    DATA_YEAR_KEY,
    DATA_YEAR_TABLE_PREFIX,
    ISA_INCOME_CONTRACT_FILE_KEY,
    ISA_INCOME_CONTRACT_KEY,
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


def test_load_datasets_reads_each_year_file_once(source, year_files, monkeypatch):
    """Read the projected and observed tables in one load per file."""
    years = [2024, 2025, 2026, 2028]
    paths = [Path(year_files[f"tiny_uk_2024_{year}"].filepath) for year in years]
    real_load = PolicyEngineUKDataset.load
    loads = Counter()
    table_stores = set()

    def counting_load(self):
        loads[Path(self.filepath)] += 1
        real_load(self)

    class CountingStore(pd.HDFStore):
        def get(self, key):
            # Metadata checks open stores too. Count each store that reads
            # entity tables once, even when it reads both sets of tables.
            entity = key.lstrip("/").removeprefix(DATA_YEAR_TABLE_PREFIX)
            if entity in {"person", "benunit", "household"}:
                table_stores.add(self)
            return super().get(key)

    monkeypatch.setattr(PolicyEngineUKDataset, "load", counting_load)
    monkeypatch.setattr(pd, "HDFStore", CountingStore)
    loaded = load_datasets(
        datasets=[source], years=years, data_folder=str(paths[0].parent)
    )

    assert loads == Counter(paths)
    assert Counter(Path(store.filename) for store in table_stores) == Counter(paths)
    for year in years:
        dataset = loaded[f"tiny_uk_2024_{year}"]
        assert dataset.data_year == DATA_YEAR
        assert (dataset.data_year_data is None) == (year == DATA_YEAR)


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


# The ISA income contract (policyengine_uk.data.isa_income) says whether a
# table's savings interest includes ISA interest. policyengine-uk reads a file
# without one as including it, takes the ISA interest out when it loads the
# file, and records in each year's contract that it has done so.

ISA_YEARS = [DATA_YEAR, 2026]


def _isa_tables() -> dict[str, pd.DataFrame]:
    """The tiny tables, with savings interest that includes ISA interest.

    Three people hold ISAs. Person 301 works, and their savings interest
    outside ISAs stays above the personal savings allowance whether the ISA
    interest is taken out once or twice, so their income tax depends on it.
    """
    tables = _tables()
    person = tables["person"].assign(
        savings_interest_income=[5_000.0, 0.0, 1_200.0, 0.0, 6_000.0, 0.0, 400.0],
        individual_savings_account_interest_income=[
            2_000.0,
            0.0,
            300.0,
            0.0,
            1_500.0,
            0.0,
            0.0,
        ],
    )
    return {**tables, "person": person}


@pytest.fixture(scope="module")
def isa_source(tmp_path_factory) -> str:
    return _write_source(
        tmp_path_factory.mktemp("isa_source") / "isa_uk_2024.h5", _isa_tables()
    )


@pytest.fixture(scope="module")
def isa_year_files(isa_source, tmp_path_factory) -> dict[str, PolicyEngineUKDataset]:
    return _cut(isa_source, tmp_path_factory.mktemp("isa_data"), ISA_YEARS)


@pytest.fixture(scope="module")
def isa_direct(isa_source):
    return _direct(isa_source)


def test_year_files_record_policyengine_uks_isa_income_contracts(
    isa_year_files, isa_direct
):
    observed = isa_year_files[f"isa_uk_2024_{DATA_YEAR}"]
    projected = isa_year_files["isa_uk_2024_2026"]

    assert observed.metadata == {
        ISA_INCOME_CONTRACT_KEY: isa_direct.dataset[DATA_YEAR].isa_income_contract
    }
    assert projected.metadata == {
        ISA_INCOME_CONTRACT_KEY: isa_direct.dataset[2026].isa_income_contract,
        DATA_YEAR_ISA_INCOME_CONTRACT_KEY: (
            isa_direct.dataset[DATA_YEAR].isa_income_contract
        ),
    }
    # The premise of the fix: the tables a year file holds have had the ISA
    # interest taken out of their savings interest.
    for contract in projected.metadata.values():
        assert contract["representation"] == "additive"

    loaded = PolicyEngineUKDataset(
        name="reloaded",
        description="reloaded",
        filepath=projected.filepath,
        year=2026,
    )
    assert loaded.metadata == projected.metadata


@pytest.mark.parametrize("year", ISA_YEARS)
def test_isa_year_file_run_matches_direct_run(
    isa_source, isa_year_files, isa_direct, year
):
    created = isa_year_files[f"isa_uk_2024_{year}"]
    loaded = load_datasets(
        datasets=[isa_source],
        years=[year],
        data_folder=str(Path(created.filepath).parent),
    )[f"isa_uk_2024_{year}"]

    for dataset in (created, loaded):
        _assert_matches_direct(_run(dataset), isa_direct, year)


def test_isa_year_file_without_its_contracts_would_not_match(
    isa_year_files, isa_direct
):
    """The fixture exercises the fix: without the contracts, policyengine-uk
    takes the ISA interest out of the year file's savings interest again.

    This is how a year file ran before it kept the contracts.
    """
    from policyengine_uk import Microsimulation

    projected = isa_year_files["isa_uk_2024_2026"]
    without = PolicyEngineUKDataset(
        name="without contracts",
        description="without contracts",
        year=2026,
        data=projected.data,
        data_year=DATA_YEAR,
        data_year_data=projected.data_year_data,
    )
    direct_income = isa_direct.calculate("capital_income", 2026).values
    holds_isa = (
        isa_direct.calculate("individual_savings_account_interest_income", 2026).values
        > 0
    )
    assert holds_isa.sum() == 3

    kept = Microsimulation(dataset=_policyengine_uk_input(projected))
    lost = Microsimulation(dataset=_policyengine_uk_input(without))

    np.testing.assert_allclose(
        kept.calculate("capital_income", 2026).values, direct_income, atol=1e-3
    )
    lost_income = lost.calculate("capital_income", 2026).values
    assert (lost_income[holds_isa] < direct_income[holds_isa] - 1).all()


def test_scoped_isa_run_matches_direct_run_for_the_records_kept(
    isa_year_files, isa_direct
):
    simulation = _run(
        isa_year_files["isa_uk_2024_2026"],
        scoping_strategy=RowFilterStrategy(
            variable_name="region", variable_value="WALES"
        ),
    )

    kept = pd.DataFrame(simulation.output_dataset.data.person)["person_id"]
    assert sorted(kept) == [301, 302]
    # Household outputs can depend on dataset-wide normalisation, which row
    # filtering changes (PolicyEngine/policyengine.py#567).
    _assert_matches_direct(simulation, isa_direct, 2026, entities=("person", "benunit"))


def test_year_file_without_an_isa_income_contract_is_refused_and_regenerated(
    isa_source, isa_direct, tmp_path
):
    created = _cut(isa_source, tmp_path, [2026])
    path = Path(created["isa_uk_2024_2026"].filepath)

    # A file holding the data year's tables needs the data year's contract.
    with pd.HDFStore(path, mode="a") as store:
        store.remove(DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY)
    with pytest.raises(ValueError, match="no recorded ISA income contract"):
        load_datasets(datasets=[isa_source], years=[2026], data_folder=str(tmp_path))

    with pd.HDFStore(path, mode="a") as store:
        store.remove(ISA_INCOME_CONTRACT_FILE_KEY)
    with pytest.raises(ValueError, match="no recorded ISA income contract"):
        load_datasets(datasets=[isa_source], years=[2026], data_folder=str(tmp_path))

    ensure_datasets(
        datasets=[isa_source],
        years=[2026],
        data_folder=str(tmp_path),
        allow_unmanaged=True,
    )
    reloaded = load_datasets(
        datasets=[isa_source], years=[2026], data_folder=str(tmp_path)
    )["isa_uk_2024_2026"]

    assert set(reloaded.metadata) == {
        ISA_INCOME_CONTRACT_KEY,
        DATA_YEAR_ISA_INCOME_CONTRACT_KEY,
    }
    _assert_matches_direct(_run(reloaded), isa_direct, 2026)


def _other_isa_income_contract(key: str) -> str:
    (other,) = [
        contract
        for contract in (ISA_INCOME_CONTRACT_KEY, DATA_YEAR_ISA_INCOME_CONTRACT_KEY)
        if contract != key
    ]
    return other


def _names_missing_isa_income_contract(message: str, missing: str) -> bool:
    """Whether a one-contract refusal names the missing metadata key with the
    year of the tables it covers."""
    tables_year = 2026 if missing == ISA_INCOME_CONTRACT_KEY else DATA_YEAR
    return (
        f"no ISA income contract for its {tables_year} tables "
        f"({missing} in its metadata)"
    ) in message


@pytest.mark.parametrize(
    "key", [ISA_INCOME_CONTRACT_KEY, DATA_YEAR_ISA_INCOME_CONTRACT_KEY]
)
def test_projected_dataset_recording_one_isa_income_contract_is_refused(
    isa_year_files, key
):
    projected = isa_year_files["isa_uk_2024_2026"]
    half = PolicyEngineUKDataset(
        name="one contract",
        description="one contract",
        year=2026,
        data=projected.data,
        data_year=DATA_YEAR,
        data_year_data=projected.data_year_data,
        metadata={key: projected.metadata[key]},
    )

    with pytest.raises(ValueError, match="ISA income contract") as refused:
        _policyengine_uk_input(half)

    assert _names_missing_isa_income_contract(
        str(refused.value), _other_isa_income_contract(key)
    ), "the refusal did not name the missing contract with its tables' year"


@pytest.mark.parametrize(
    "key", [ISA_INCOME_CONTRACT_KEY, DATA_YEAR_ISA_INCOME_CONTRACT_KEY]
)
def test_projected_dataset_with_the_other_isa_income_contract_none_is_refused(
    isa_year_files, key
):
    """A contract of None records nothing, as an absent key does."""
    projected = isa_year_files["isa_uk_2024_2026"]
    other = _other_isa_income_contract(key)
    half = PolicyEngineUKDataset(
        name="one contract and None",
        description="one contract and None",
        year=2026,
        data=projected.data,
        data_year=DATA_YEAR,
        data_year_data=projected.data_year_data,
        metadata={key: projected.metadata[key], other: None},
    )

    with pytest.raises(ValueError, match="ISA income contract") as refused:
        _policyengine_uk_input(half)

    assert _names_missing_isa_income_contract(str(refused.value), other), (
        "the refusal did not name the missing contract with its tables' year"
    )


def test_saving_writes_no_isa_income_contract_for_none(
    isa_source, isa_year_files, tmp_path
):
    """A contract of None is not written, so the file records no contract for
    those tables, and load_datasets refuses it as it refuses a file from an
    earlier release."""
    projected = isa_year_files["isa_uk_2024_2026"]
    path = tmp_path / Path(projected.filepath).name
    PolicyEngineUKDataset(
        name="data-year contract None",
        description="data-year contract None",
        filepath=str(path),
        year=2026,
        data=projected.data,
        data_year=DATA_YEAR,
        data_year_data=projected.data_year_data,
        metadata={
            ISA_INCOME_CONTRACT_KEY: projected.metadata[ISA_INCOME_CONTRACT_KEY],
            DATA_YEAR_ISA_INCOME_CONTRACT_KEY: None,
        },
    ).save()

    with pd.HDFStore(path, mode="r") as store:
        keys = set(store.keys())
    assert f"/{ISA_INCOME_CONTRACT_FILE_KEY}" in keys
    assert f"/{DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY}" not in keys, (
        "save() wrote a key for a None contract"
    )
    with pytest.raises(ValueError, match="no recorded ISA income contract"):
        load_datasets(datasets=[isa_source], years=[2026], data_folder=str(tmp_path))


def test_reloading_takes_the_isa_income_contract_from_the_file_loaded(
    isa_year_files, isa_direct, tmp_path
):
    """The contract belongs to the tables read, not to the dataset object.

    Loading a file without a contract into a dataset that holds one from an
    earlier load clears it, so policyengine-uk reads the new tables' savings
    interest as it reads any table without a contract: as including ISA
    interest. Kept, the earlier additive contract would leave the ISA
    interest in the savings interest outside ISAs.
    """
    dataset = PolicyEngineUKDataset(
        name="reused",
        description="reused",
        filepath=isa_year_files[f"isa_uk_2024_{DATA_YEAR}"].filepath,
        year=DATA_YEAR,
    )
    assert set(dataset.metadata) == {ISA_INCOME_CONTRACT_KEY}

    # The source's own tables, whose savings interest includes ISA interest,
    # in a file without a contract.
    gross = PolicyEngineUKDataset(
        name="gross",
        description="gross",
        filepath=str(tmp_path / "gross_uk_2024.h5"),
        year=DATA_YEAR,
        data=_with_weights(_isa_tables()),
    )
    gross.save()
    dataset.filepath = gross.filepath
    dataset.load()

    assert ISA_INCOME_CONTRACT_KEY not in dataset.metadata, (
        "the reload kept the earlier file's ISA income contract"
    )
    assert DATA_YEAR_ISA_INCOME_CONTRACT_KEY not in dataset.metadata
    _assert_matches_direct(_run(dataset), isa_direct, DATA_YEAR)


def test_reloading_takes_the_data_year_isa_income_contract_from_the_file_loaded(
    isa_year_files, tmp_path
):
    """A projected file without contracts clears both, the data year's too.

    The dataset first loads a projected year file, which records a contract
    for each set of tables. It then loads the same tables from a file that
    records none, as year files written before the contracts were kept do.
    Kept, the earlier data-year contract would go with data-year tables
    that no longer record one.
    """
    projected = isa_year_files["isa_uk_2024_2026"]
    dataset = PolicyEngineUKDataset(
        name="reused projected",
        description="reused projected",
        filepath=projected.filepath,
        year=2026,
    )
    assert set(dataset.metadata) == {
        ISA_INCOME_CONTRACT_KEY,
        DATA_YEAR_ISA_INCOME_CONTRACT_KEY,
    }

    without = PolicyEngineUKDataset(
        name="without contracts",
        description="without contracts",
        filepath=str(tmp_path / "without_contracts_uk_2024_2026.h5"),
        year=2026,
        data=projected.data,
        data_year=DATA_YEAR,
        data_year_data=projected.data_year_data,
    )
    without.save()
    dataset.filepath = without.filepath
    dataset.load()

    assert dataset.data_year == DATA_YEAR
    assert DATA_YEAR_ISA_INCOME_CONTRACT_KEY not in dataset.metadata, (
        "the reload kept the earlier file's data-year ISA income contract"
    )
    assert ISA_INCOME_CONTRACT_KEY not in dataset.metadata


def test_each_set_of_tables_keeps_its_own_isa_income_contract(
    isa_year_files, isa_direct
):
    """Gross data-year tables and additive simulated-year tables each reach
    policyengine-uk with their own contract.

    A year file's two contracts are equal, so the year-file tests cannot see
    them swapped. Here the data year holds the source's own tables, whose
    savings interest includes ISA interest, with policyengine-uk's contract
    for such tables. Swapped, policyengine-uk would take the ISA interest out
    of the 2026 tables a second time and add it to the 2024 ones again.
    """
    from policyengine_uk.data.isa_income import LEGACY_CONTRACT

    projected = isa_year_files["isa_uk_2024_2026"]
    source_person = _isa_tables()["person"]
    gross_by_id = {
        int(person_id): float(value)
        for person_id, value in zip(
            source_person["person_id"], source_person["savings_interest_income"]
        )
    }
    observed = pd.DataFrame(projected.data_year_data.person)
    gross_interest = [
        gross_by_id[int(person_id)] for person_id in observed["person_id"]
    ]
    # The year file's data-year tables exclude ISA interest; the source's
    # include it for the three ISA holders.
    assert (
        np.asarray(gross_interest) != observed["savings_interest_income"].to_numpy()
    ).sum() == 3
    gross = UKYearData(
        person=MicroDataFrame(
            observed.assign(savings_interest_income=gross_interest),
            weights="person_weight",
        ),
        benunit=projected.data_year_data.benunit,
        household=projected.data_year_data.household,
    )
    additive = projected.metadata[ISA_INCOME_CONTRACT_KEY]
    assert additive["representation"] == "additive"
    assert LEGACY_CONTRACT["representation"] == "legacy_gross"
    mixed = PolicyEngineUKDataset(
        name="gross data year",
        description="gross data year",
        year=2026,
        data=projected.data,
        data_year=DATA_YEAR,
        data_year_data=gross,
        metadata={
            ISA_INCOME_CONTRACT_KEY: additive,
            DATA_YEAR_ISA_INCOME_CONTRACT_KEY: LEGACY_CONTRACT,
        },
    )

    built = _policyengine_uk_input(mixed)

    assert built[2026].isa_income_contract == additive, (
        "the 2026 tables did not get their own ISA income contract"
    )
    assert built[DATA_YEAR].isa_income_contract == LEGACY_CONTRACT
    # The data year's savings interest reaches policyengine-uk as given.
    data_year_person = built[DATA_YEAR].person
    np.testing.assert_array_equal(
        data_year_person["savings_interest_income"].to_numpy(dtype=float),
        [gross_by_id[int(person_id)] for person_id in data_year_person["person_id"]],
    )
    _assert_matches_direct(_run(mixed), isa_direct, 2026)


@pytest.mark.parametrize(
    "unrecorded",
    [
        (DATA_YEAR_ISA_INCOME_CONTRACT_KEY,),
        (ISA_INCOME_CONTRACT_KEY,),
        (ISA_INCOME_CONTRACT_KEY, DATA_YEAR_ISA_INCOME_CONTRACT_KEY),
    ],
)
def test_refusal_names_each_missing_isa_income_contract_and_its_tables_year(
    isa_source, isa_year_files, tmp_path, unrecorded
):
    """load_datasets names each ISA income contract a year file lacks, with the
    year of the tables it covers, and no contract the file records. save()
    writes each file from a dataset holding None for the contracts left out."""
    projected = isa_year_files["isa_uk_2024_2026"]
    path = tmp_path / Path(projected.filepath).name
    PolicyEngineUKDataset(
        name="contracts left out",
        description="contracts left out",
        filepath=str(path),
        year=2026,
        data=projected.data,
        data_year=DATA_YEAR,
        data_year_data=projected.data_year_data,
        metadata={
            key: None if key in unrecorded else contract
            for key, contract in projected.metadata.items()
        },
    ).save()

    with pytest.raises(ValueError, match="no recorded ISA income contract") as refused:
        load_datasets(datasets=[isa_source], years=[2026], data_folder=str(tmp_path))

    message = str(refused.value)
    for key, file_key, tables_year in (
        (ISA_INCOME_CONTRACT_KEY, ISA_INCOME_CONTRACT_FILE_KEY, 2026),
        (
            DATA_YEAR_ISA_INCOME_CONTRACT_KEY,
            DATA_YEAR_ISA_INCOME_CONTRACT_FILE_KEY,
            DATA_YEAR,
        ),
    ):
        assert (f"its {tables_year} tables ({file_key})" in message) == (
            key in unrecorded
        ), "the refusal did not name each missing contract with its tables' year"
    assert "so it was written before" not in message, (
        "the refusal said this file predates the contracts"
    )
