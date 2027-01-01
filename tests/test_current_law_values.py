"""A current-law run saves its current-law values, and a paired reform run uses them.

A run with no policy and no dynamic, asked to with
``store_current_law_values=True``, saves the values of every variable its
country package declares with ``current_law_read = True`` in
``<storage id>.current-law-values.h5`` beside its output. A reform run whose
``current_law_source`` names that run checks the saved file and gives the
values to its country simulation, which then reads them instead of
calculating them on its current-law simulation. Every check that fails, and
every refusal by policyengine-core, leaves the reform run calculating as an
unpaired run does, with one warning.

Each test runs small in-memory US or UK datasets with the real models. The
reforms are the two of the fixed reform set: the US top income tax rate at
37.020042% and the UK basic rate at 20.020042%.

The tests that need saved values to exist need country releases that declare
their current-law reads; they fail on releases that declare none.
"""

from __future__ import annotations

import importlib
import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

import h5py
import numpy as np
import pandas as pd
import pytest
from microdf import MicroDataFrame

from policyengine.core import Policy, Simulation
from policyengine.core import simulation as core_simulation_module
from policyengine.tax_benefit_models.common.model_version import (
    output_dataset_filepath,
)

YEAR = 2026
US_REFORM = {"gov.irs.income.bracket.rates.7": 0.37020042}
UK_REFORM = {"gov.hmrc.income_tax.rates.uk[0].rate": 0.20020042}

# The current-law reads each pinned country release must declare, at least.
# policyengine-us 2.177.4 has no ``medicaid_slcsp_relative_cost_index``; later
# releases also declare it.
US_DECLARED_READS = (
    "medicaid_slcsp_state_denominator",
    "fica_pre_tax_contributions",
    "child_care_subsidies",
)
UK_DECLARED_READS = (
    "universal_credit_pre_benefit_cap",
    "pension_credit",
    "in_receipt_of_guarantee_credit",
    "in_receipt_of_savings_credit_only",
    "salary_sacrifice_returned_to_income",
    "salary_sacrifice_broad_base_haircut",
    "salary_sacrifice_pension_ni_excess",
)

VALUES_LOGGER = "policyengine.tax_benefit_models.common.current_law_values"
RECORD_ATTRIBUTE = "policyengine_current_law_values"
CHECKS = (
    "source_is_current_law",
    "values_saved",
    "same_dataset_and_year",
    "same_model_version",
    "same_country_settings",
    "population_matches",
    "supply_accepted",
    "run_compares_with_current_law",
)


# --- Datasets -------------------------------------------------------------


def _table(columns: dict[str, list], weights: str) -> MicroDataFrame:
    return MicroDataFrame(pd.DataFrame(columns), weights=weights)


def us_dataset(directory: Path, *, legacy_wic_draw: bool = False):
    """Two US households whose reform runs read current law.

    A Texas parent of two young children and a Californian parent of one
    child with a top-rate income. Both pay pre-tax health insurance premiums
    (FICA pre-tax contributions) and child care. With ``legacy_wic_draw``,
    the people store the WIC take-up draw under its legacy name
    ``would_claim_wic``, which .py maps onto ``takes_up_wic_if_eligible``.
    """
    from policyengine.tax_benefit_models.us.datasets import (
        PolicyEngineUSDataset,
        USYearData,
    )

    person = {
        "person_id": [1, 2, 3, 4, 5],
        "household_id": [1, 1, 1, 2, 2],
        "tax_unit_id": [1, 1, 1, 2, 2],
        "spm_unit_id": [1, 1, 1, 2, 2],
        "family_id": [1, 1, 1, 2, 2],
        "marital_unit_id": [1, 2, 3, 4, 5],
        "person_weight": [1_000.0] * 5,
        "age": [34, 3, 1, 45, 8],
        "employment_income": [38_000.0, 0.0, 0.0, 900_000.0, 0.0],
        "pre_tax_health_insurance_premiums": [2_400.0, 0.0, 0.0, 6_000.0, 0.0],
    }
    if legacy_wic_draw:
        person["would_claim_wic"] = [False, False, True, False, False]
    directory.mkdir(parents=True, exist_ok=True)
    return PolicyEngineUSDataset(
        name="current-law-values-us-wic"
        if legacy_wic_draw
        else "current-law-values-us",
        description="Two US households whose reform runs read current law",
        filepath=str(directory / "input.h5"),
        year=YEAR,
        data=USYearData(
            person=_table(person, "person_weight"),
            tax_unit=_table(
                {"tax_unit_id": [1, 2], "tax_unit_weight": [1_000.0] * 2},
                "tax_unit_weight",
            ),
            spm_unit=_table(
                {
                    "spm_unit_id": [1, 2],
                    "spm_unit_weight": [1_000.0] * 2,
                    "spm_unit_pre_subsidy_childcare_expenses": [9_000.0, 12_000.0],
                },
                "spm_unit_weight",
            ),
            family=_table(
                {"family_id": [1, 2], "family_weight": [1_000.0] * 2},
                "family_weight",
            ),
            marital_unit=_table(
                {
                    "marital_unit_id": [1, 2, 3, 4, 5],
                    "marital_unit_weight": [1_000.0] * 5,
                },
                "marital_unit_weight",
            ),
            household=_table(
                {
                    "household_id": [1, 2],
                    "household_weight": [1_000.0] * 2,
                    "state_code": ["TX", "CA"],
                    # The certified bundle measures SPM at county geography.
                    "county_fips": ["48201", "06037"],
                },
                "household_weight",
            ),
        ),
    )


def uk_dataset(directory: Path):
    """Three UK households whose reform runs read current law.

    A renting lone parent on low pay (Universal Credit), a pensioner on a
    small income (Pension Credit) and an employee who sacrifices salary into
    a pension.
    """
    from policyengine.tax_benefit_models.uk.datasets import (
        PolicyEngineUKDataset,
        UKYearData,
    )

    directory.mkdir(parents=True, exist_ok=True)
    return PolicyEngineUKDataset(
        name="current-law-values-uk",
        description="Three UK households whose reform runs read current law",
        filepath=str(directory / "input.h5"),
        year=YEAR,
        data=UKYearData(
            person=_table(
                {
                    "person_id": [101, 102, 201, 301],
                    "person_benunit_id": [11, 11, 21, 31],
                    "person_household_id": [1, 1, 2, 3],
                    "person_weight": [1.0] * 4,
                    "age": [30, 2, 72, 45],
                    "gender": ["FEMALE", "MALE", "FEMALE", "MALE"],
                    "employment_income": [12_000.0, 0.0, 0.0, 60_000.0],
                    "hours_worked": [1_000.0, 0.0, 0.0, 1_800.0],
                    "pension_contributions_via_salary_sacrifice": [
                        0.0,
                        0.0,
                        0.0,
                        3_000.0,
                    ],
                },
                "person_weight",
            ),
            benunit=_table(
                {"benunit_id": [11, 21, 31], "benunit_weight": [1.0] * 3},
                "benunit_weight",
            ),
            household=_table(
                {
                    "household_id": [1, 2, 3],
                    "household_weight": [1.0] * 3,
                    "region": ["NORTH_WEST", "WALES", "LONDON"],
                    "tenure_type": [
                        "RENT_PRIVATELY",
                        "OWNED_OUTRIGHT",
                        "RENT_PRIVATELY",
                    ],
                    "rent": [9_600.0, 0.0, 18_000.0],
                    "council_tax": [1_500.0, 1_800.0, 2_000.0],
                },
                "household_weight",
            ),
        ),
    )


# --- Helpers ----------------------------------------------------------------


def us_model():
    pytest.importorskip("policyengine_us")
    pytest.importorskip("spm_calculator.policyengine_adapter")
    import policyengine as pe

    return pe.us.model


def uk_model():
    pytest.importorskip("policyengine_uk")
    from policyengine.tax_benefit_models.uk.model import uk_latest

    return uk_latest


def new_simulation(dataset, model, *, policy=None, **fields) -> Simulation:
    return Simulation(
        dataset=dataset, tax_benefit_model_version=model, policy=policy, **fields
    )


def run_simulation(dataset, model, *, policy=None, **fields) -> Simulation:
    simulation = new_simulation(dataset, model, policy=policy, **fields)
    simulation.run()
    return simulation


def values_path(simulation: Simulation) -> Path:
    """Where a run's current-law values are saved: beside its output."""
    return output_dataset_filepath(simulation).with_name(
        f"{simulation.storage_id}.current-law-values.h5"
    )


def supply_of(simulation: Simulation):
    return getattr(simulation, "current_law_values_supply", None)


def assert_saved_declared_values(source: Simulation) -> None:
    """The source saved declared values, so a paired run has some to use.

    A release that declares no current-law reads saves only entity IDs, which
    core accepts, and a comparison with an unpaired run would prove nothing.
    """
    from policyengine_core.simulations import CurrentLawValues

    assert CurrentLawValues.load(values_path(source)).arrays, (
        "the source run saved no values: the pinned country release declares "
        "no current-law reads"
    )


def read_record(path: Path) -> dict:
    with h5py.File(path, "r") as file:
        return json.loads(file.attrs[RECORD_ATTRIBUTE])


def declared_reads(system) -> list[str]:
    return sorted(
        name
        for name, variable in system.variables.items()
        if getattr(variable, "current_law_read", False)
    )


def periods_of(variable) -> list[str]:
    """The periods a saved file holds for a declared variable."""
    from policyengine_core import periods

    if variable.definition_period == periods.MONTH:
        return [f"{YEAR}-{month:02d}" for month in range(1, 13)]
    if variable.definition_period == periods.ETERNITY:
        return ["eternity"]
    return [str(YEAR)]


def assert_same_output(first: Simulation, second: Simulation) -> None:
    """Every column of every output table is equal, bit for bit (NaN equal to NaN)."""
    first_tables = first.output_dataset.data.entity_data
    second_tables = second.output_dataset.data.entity_data
    assert list(first_tables) == list(second_tables)
    for entity, table in first_tables.items():
        frame = pd.DataFrame(table)
        other = pd.DataFrame(second_tables[entity])
        assert list(frame.columns) == list(other.columns), entity
        for column in frame.columns:
            left = frame[column].to_numpy()
            right = other[column].to_numpy()
            assert left.dtype == right.dtype, f"{entity}.{column}"
            if left.dtype.kind == "f":
                assert np.array_equal(left, right, equal_nan=True), f"{entity}.{column}"
                assert np.array_equal(np.signbit(left), np.signbit(right)), (
                    f"{entity}.{column}"
                )
            else:
                assert pd.Series(left).equals(pd.Series(right)), f"{entity}.{column}"


@dataclass
class SourceRun:
    """A current-law run that saved its values, with the country simulation it used."""

    simulation: Simulation
    country_simulation: Optional[Any]


def run_source(dataset, model, country: str) -> SourceRun:
    """Run a current-law simulation asked to store its values, keeping its country simulation."""
    # The package's ``model`` attribute shadows the submodule's name.
    model_module = importlib.import_module(
        f"policyengine.tax_benefit_models.{country}.model"
    )
    original = getattr(model_module, "export_current_law_run_values", None)
    seen: dict[str, Any] = {}

    def keep_country_simulation(simulation, country_simulation):
        seen["country_simulation"] = country_simulation
        return original(simulation, country_simulation)

    source = new_simulation(dataset, model, store_current_law_values=True)
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            model_module,
            "export_current_law_run_values",
            keep_country_simulation,
            raising=False,
        )
        source.ensure()
    return SourceRun(source, seen.get("country_simulation"))


@dataclass
class FormulaRuns:
    """The declared variables each simulation calculated in a run."""

    country_simulation: Optional[Any] = None
    current_law_simulation: Optional[Any] = None
    runs: list = None
    recording: bool = False


@pytest.fixture
def formula_runs(monkeypatch):
    """Record each declared variable a simulation calculates, from the supply on.

    Wraps core's ``Simulation.supply_current_law_values`` to keep the
    country simulation the values are given to, and to start recording.
    Wraps core's ``Simulation._run_formula``, which runs a variable's formula
    or adds up its ``adds`` list (``fica_pre_tax_contributions`` has no
    formula of its own), recording the simulation and its ``branch_name``.
    What a constructor calculated before the supply isn't recorded: no
    supplied value can replace it.
    """
    from policyengine_core.simulations import Simulation as CoreSimulation

    record = FormulaRuns(runs=[])
    original_supply = CoreSimulation.supply_current_law_values
    original_run_formula = CoreSimulation._run_formula

    def supply(self, values):
        original_supply(self, values)
        record.country_simulation = self
        record.recording = True

    def run_formula(self, variable, population, period):
        if record.recording and getattr(variable, "current_law_read", False):
            record.runs.append(
                (self, getattr(self, "branch_name", "default"), variable.name, period)
            )
        return original_run_formula(self, variable, population, period)

    monkeypatch.setattr(CoreSimulation, "supply_current_law_values", supply)
    monkeypatch.setattr(CoreSimulation, "_run_formula", run_formula)
    return record


def assert_own_declared_values_calculated(record: FormulaRuns) -> None:
    """The recorder works: it saw the run calculate declared variables itself."""
    assert any(
        simulation is record.country_simulation for simulation, *_ in record.runs
    ), "no declared variable was recorded in the run's own simulation"


def in_run_year(period) -> bool:
    return period.start.year == YEAR and period.stop.year == YEAR


# --- Shared runs ------------------------------------------------------------


@pytest.fixture(scope="module")
def us_data(tmp_path_factory):
    return us_dataset(tmp_path_factory.mktemp("us"))


@pytest.fixture(scope="module")
def us_source(us_data) -> SourceRun:
    return run_source(us_data, us_model(), "us")


@pytest.fixture(scope="module")
def us_unpaired(us_data) -> Simulation:
    return run_simulation(us_data, us_model(), policy=US_REFORM)


@pytest.fixture(scope="module")
def us_paired(us_data, us_source) -> Simulation:
    """A paired run made with ``ensure()``, so its result is in the cache too."""
    paired = new_simulation(
        us_data,
        us_model(),
        policy=US_REFORM,
        current_law_source=us_source.simulation,
    )
    paired.ensure()
    return paired


@pytest.fixture(scope="module")
def us_wic_data(tmp_path_factory):
    return us_dataset(tmp_path_factory.mktemp("us-wic"), legacy_wic_draw=True)


@pytest.fixture(scope="module")
def us_wic_source(us_wic_data) -> SourceRun:
    return run_source(us_wic_data, us_model(), "us")


@pytest.fixture(scope="module")
def us_wic_unpaired(us_wic_data) -> Simulation:
    return run_simulation(us_wic_data, us_model(), policy=US_REFORM)


@pytest.fixture(scope="module")
def us_wic_paired(us_wic_data, us_wic_source) -> Simulation:
    return run_simulation(
        us_wic_data,
        us_model(),
        policy=US_REFORM,
        current_law_source=us_wic_source.simulation,
    )


@pytest.fixture(scope="module")
def uk_data(tmp_path_factory):
    return uk_dataset(tmp_path_factory.mktemp("uk"))


@pytest.fixture(scope="module")
def uk_source(uk_data) -> SourceRun:
    return run_source(uk_data, uk_model(), "uk")


@pytest.fixture(scope="module")
def uk_unpaired(uk_data) -> Simulation:
    return run_simulation(uk_data, uk_model(), policy=UK_REFORM)


@pytest.fixture(scope="module")
def uk_paired(uk_data, uk_source) -> Simulation:
    return run_simulation(
        uk_data,
        uk_model(),
        policy=UK_REFORM,
        current_law_source=uk_source.simulation,
    )


# --- Saving -----------------------------------------------------------------


def test_a_us_current_law_run_saves_its_values_when_asked(us_source):
    source = us_source.simulation
    path = values_path(source)
    assert path.exists(), "no current-law values file beside the output"

    from policyengine_core.simulations import CurrentLawValues

    from policyengine.tax_benefit_models.common.current_law_values import (
        current_law_values_filepath,
    )

    assert current_law_values_filepath(source) == path
    assert path.parent == output_dataset_filepath(source).parent

    values = CurrentLawValues.load(path)
    assert values.source_run_id == source.storage_id
    assert us_source.country_simulation is not None
    system = us_source.country_simulation.tax_benefit_system
    declared = declared_reads(system)
    assert set(US_DECLARED_READS) <= set(declared), (
        f"the pinned policyengine-us declares only {declared}"
    )
    for name in declared:
        for period in periods_of(system.variables[name]):
            assert values.get(name, period) is not None, (name, period)

    record = read_record(path)
    assert record["format_version"] == 1
    assert record["country"] == "us"
    assert record["year"] == YEAR
    assert record["dataset_name"] == source.dataset.name
    assert record["scoping_strategy"] is None
    assert set(record["runtime_packages"]) == {
        "policyengine",
        "policyengine-us",
        "policyengine-core",
        "spm-calculator",
    }
    assert record["country_settings"] == json.loads(
        json.dumps({"spm_config": source.spm_config})
    )


def test_a_uk_current_law_run_saves_its_values_from_its_copy_when_asked(uk_source):
    source = uk_source.simulation
    path = values_path(source)
    assert path.exists(), "no current-law values file beside the output"

    from policyengine_core.simulations import CurrentLawValues

    values = CurrentLawValues.load(path)
    assert values.source_run_id == source.storage_id
    country_simulation = uk_source.country_simulation
    assert country_simulation is not None
    system = country_simulation.tax_benefit_system
    declared = declared_reads(system)
    assert set(UK_DECLARED_READS) <= set(declared), (
        f"the pinned policyengine-uk declares only {declared}"
    )
    # The run's own values: the run compares with the copy policyengine-uk
    # made of it, and core exports from that copy, calculating them again.
    for name in declared:
        variable = system.variables[name]
        population = country_simulation.populations[variable.entity.key]
        for period in periods_of(variable):
            saved = values.get(name, period)
            assert saved is not None, (name, period)
            own = np.asarray(population(name, period))
            assert np.array_equal(saved, own), (name, period)

    record = read_record(path)
    assert record["country"] == "uk"
    assert record["year"] == YEAR
    assert record["dataset_name"] == source.dataset.name
    assert record["country_settings"] == {}
    assert set(record["runtime_packages"]) == {
        "policyengine",
        "policyengine-uk",
        "policyengine-core",
    }


@pytest.mark.parametrize("country", ["us", "uk"])
def test_a_current_law_run_saves_no_values_unless_asked(country, tmp_path):
    if country == "us":
        dataset, model = us_dataset(tmp_path), us_model()
    else:
        dataset, model = uk_dataset(tmp_path), uk_model()
    assert "store_current_law_values" in Simulation.model_fields
    simulation = new_simulation(dataset, model)
    assert simulation.store_current_law_values is False
    simulation.ensure()
    assert output_dataset_filepath(simulation).exists()
    assert not values_path(simulation).exists()
    assert not list(tmp_path.glob("*current-law-values*"))


def test_a_saved_output_without_values_is_run_again_when_values_are_asked_for(
    tmp_path, monkeypatch
):
    model = us_model()
    dataset = us_dataset(tmp_path)
    first = new_simulation(dataset, model)
    first.ensure()
    assert not values_path(first).exists()

    runs = []
    original_run = Simulation.run

    def counted_run(self):
        runs.append(self)
        return original_run(self)

    monkeypatch.setattr(Simulation, "run", counted_run)
    # The same run (same ID, so the same output file and cache key), now
    # asked to store its values.
    second = new_simulation(dataset, model, id=first.id, store_current_law_values=True)
    second.ensure()
    assert runs == [second], "the saved output was reused without its values"
    assert values_path(second).exists()

    # Once the values are saved, the output is loaded, not run again.
    core_simulation_module._cache.clear()
    third = new_simulation(dataset, model, id=first.id, store_current_law_values=True)
    third.ensure()
    assert runs == [second], "a saved output with its values was run again"
    assert values_path(third).exists()


@pytest.mark.parametrize(
    ("change", "missing"),
    [("none", False), ("another_version", True), ("damaged", True)],
)
def test_a_values_file_reform_runs_would_refuse_counts_as_missing(
    change, missing, us_source
):
    """``ensure()`` runs the source again instead of keeping such a file."""
    from policyengine.tax_benefit_models.common.current_law_values import (
        current_law_values_missing,
    )

    source = copy_of_saved_source(us_source.simulation)
    if change == "another_version":
        change_core_version(source)
    elif change == "damaged":
        damage_values_file(values_path(source), "not_hdf5")
    assert current_law_values_missing(source) is missing


def test_a_model_that_saves_no_values_ignores_the_request(tmp_path, monkeypatch):
    """Only US and UK runs save values; ``ensure()`` must not wait for others'."""
    from policyengine.tax_benefit_models.common.current_law_values import (
        current_law_values_missing,
    )

    model = us_model()
    source = new_simulation(us_dataset(tmp_path), model, store_current_law_values=True)
    assert current_law_values_missing(source) is True
    monkeypatch.setattr(type(model), "country_code", "be")
    assert current_law_values_missing(source) is False


def test_a_run_with_the_longest_output_name_is_saved(uk_data):
    """Its values file's name would be too long, so there is none to remove."""
    model = uk_model()
    short = new_simulation(uk_data, model, id="")
    longest_id = 255 - len(output_dataset_filepath(short).name)
    simulation = run_simulation(uk_data, model, id="i" * longest_id)
    assert len(output_dataset_filepath(simulation).name) == 255
    simulation.save()
    assert output_dataset_filepath(simulation).exists()


def test_a_run_with_a_long_id_saves_its_values(us_source):
    """A values file's name may be as long as the file system allows."""
    from policyengine_core.simulations import CurrentLawValues

    from policyengine.tax_benefit_models.common.current_law_values import (
        save_current_law_values,
    )

    source = us_source.simulation
    values = CurrentLawValues.load(values_path(source))
    short = new_simulation(source.dataset, source.tax_benefit_model_version, id="")
    longest_name = 255 - len(values_path(short).name)
    simulation = new_simulation(
        source.dataset,
        source.tax_benefit_model_version,
        id="i" * longest_name,
        store_current_law_values=True,
    )
    assert len(values_path(simulation).name) == 255
    simulation._current_law_values = values
    save_current_law_values(simulation)
    assert values_path(simulation).exists()
    values_path(simulation).unlink()
    assert not list(values_path(simulation).parent.glob("*.partial"))


# --- Supplying --------------------------------------------------------------


@pytest.mark.parametrize("data", ["plain", "legacy_input_renames"])
def test_a_paired_us_reform_run_gives_the_same_output_as_an_unpaired_one(data, request):
    prefix = "us" if data == "plain" else "us_wic"
    source = request.getfixturevalue(f"{prefix}_source").simulation
    unpaired = request.getfixturevalue(f"{prefix}_unpaired")
    paired = request.getfixturevalue(f"{prefix}_paired")
    supply = supply_of(paired)
    assert supply is not None, "the paired run recorded no supply"
    assert supply.supplied is True, supply
    assert supply.failed_check is None
    assert supply.source_run_id == source.storage_id
    if data == "legacy_input_renames":
        # The dataset needs the legacy input renames.
        assert paired.output_dataset.metadata["legacy_input_renames"] == {
            "would_claim_wic": "takes_up_wic_if_eligible"
        }
    assert_same_output(paired, unpaired)
    assert_saved_declared_values(source)


def test_a_paired_uk_reform_run_gives_the_same_output_as_an_unpaired_one(
    uk_source, uk_unpaired, uk_paired
):
    supply = supply_of(uk_paired)
    assert supply is not None, "the paired run recorded no supply"
    assert supply.supplied is True, supply
    assert supply.failed_check is None
    assert supply.source_run_id == uk_source.simulation.storage_id
    assert_same_output(uk_paired, uk_unpaired)
    assert_saved_declared_values(uk_source.simulation)


@pytest.fixture
def us_release_without_constructor_copy(monkeypatch):
    """A policyengine-us release whose constructor builds no current-law copy.

    Replaces the two constructor steps that build or read the copy with
    functions that do nothing, which leaves the state core's constructor
    leaves. Releases that have neither step are unchanged.

    It also assumes project 17's 4.1 · 3: ``migrate_social_security_inputs``
    reads ``simulation.baseline`` only when ``include_baseline`` is true.
    Releases today read it either way, and reading it builds the copy that
    .py's call with ``include_baseline=False``, after loading a dataset, must
    leave unbuilt.
    """
    import inspect

    import policyengine_us.system as us_system

    def do_nothing(simulation):
        return None

    monkeypatch.setattr(
        us_system, "_rebuild_baseline_branch", do_nothing, raising=False
    )
    monkeypatch.setattr(
        us_system, "migrate_social_security_inputs", do_nothing, raising=False
    )

    try:
        from policyengine_us.tools import social_security_inputs
    except ImportError:
        return
    migrate = social_security_inputs.migrate_social_security_inputs

    def migrate_reading_baseline_only_when_asked(
        simulation, *, include_baseline=True, **options
    ):
        if include_baseline:
            return migrate(simulation, include_baseline=True, **options)
        simulation_class = type(simulation)
        inherited = inspect.getattr_static(simulation, "baseline")

        def baseline_unless_migrating(this):
            if this is simulation:
                return None
            return inherited.__get__(this, type(this))

        with monkeypatch.context() as during_call:
            during_call.setattr(
                simulation_class,
                "baseline",
                property(baseline_unless_migrating, inherited.fset),
            )
            return migrate(simulation, include_baseline=False, **options)

    monkeypatch.setattr(
        social_security_inputs,
        "migrate_social_security_inputs",
        migrate_reading_baseline_only_when_asked,
    )


def test_a_paired_us_reform_run_without_a_constructor_copy_gives_the_same_output_as_an_unpaired_one(
    us_data, us_source, us_release_without_constructor_copy, monkeypatch
):
    from policyengine_core.simulations import Simulation as CoreSimulation

    from policyengine.tax_benefit_models.us.model import PolicyEngineUSLatest

    model = us_model()
    loads = []
    original_build = PolicyEngineUSLatest._build_simulation_from_dataset

    def counted_build(self, microsim, dataset, system):
        loads.append((microsim, "baseline" in microsim.branches))
        return original_build(self, microsim, dataset, system)

    supplies = []
    original_supply = CoreSimulation.supply_current_law_values

    def checked_supply(self, values):
        current_law = self._current_law_source()
        supplies.append((current_law.simulation is None, "baseline" in self.branches))
        return original_supply(self, values)

    monkeypatch.setattr(
        PolicyEngineUSLatest, "_build_simulation_from_dataset", counted_build
    )
    monkeypatch.setattr(CoreSimulation, "supply_current_law_values", checked_supply)

    unpaired = run_simulation(us_data, model, policy=US_REFORM)
    loads.clear()
    paired = run_simulation(
        us_data, model, policy=US_REFORM, current_law_source=us_source.simulation
    )

    assert len(loads) == 1, "the dataset was loaded into a current-law copy too"
    assert loads[0][1] is False, "a current-law copy existed before the dataset loaded"
    assert supplies == [(True, False)], "a current-law copy existed at the supply"
    supply = supply_of(paired)
    assert supply is not None and supply.supplied is True, supply
    assert_same_output(paired, unpaired)
    assert_saved_declared_values(us_source.simulation)


def test_a_paired_us_reform_run_does_not_calculate_supplied_values_on_its_copy(
    us_data, us_source, formula_runs
):
    assert us_source.country_simulation is not None
    declared = declared_reads(us_source.country_simulation.tax_benefit_system)
    assert set(US_DECLARED_READS) <= set(declared), (
        f"the pinned policyengine-us declares only {declared}"
    )
    paired = run_simulation(
        us_data,
        us_model(),
        policy=US_REFORM,
        current_law_source=us_source.simulation,
    )
    assert supply_of(paired) is not None and supply_of(paired).supplied is True
    country_simulation = formula_runs.country_simulation
    assert country_simulation is not None, "no values were supplied"
    assert_own_declared_values_calculated(formula_runs)
    copy = country_simulation._current_law_source().simulation
    on_copy = [
        (branch_name, name, str(period))
        for simulation, branch_name, name, period in formula_runs.runs
        if in_run_year(period)
        and ((copy is not None and simulation is copy) or branch_name == "baseline")
    ]
    assert on_copy == [], "the current-law copy calculated supplied values"


def test_a_paired_uk_reform_run_does_not_calculate_supplied_values_on_its_current_law_simulation(
    uk_data, uk_source, formula_runs
):
    assert uk_source.country_simulation is not None
    declared = declared_reads(uk_source.country_simulation.tax_benefit_system)
    assert set(UK_DECLARED_READS) <= set(declared), (
        f"the pinned policyengine-uk declares only {declared}"
    )
    paired = run_simulation(
        uk_data,
        uk_model(),
        policy=UK_REFORM,
        current_law_source=uk_source.simulation,
    )
    assert supply_of(paired) is not None and supply_of(paired).supplied is True
    country_simulation = formula_runs.country_simulation
    assert country_simulation is not None, "no values were supplied"
    # policyengine-uk builds a reform simulation's current-law simulation in
    # its constructor and assigns it to ``baseline``.
    current_law_simulation = country_simulation._current_law_source().simulation
    assert current_law_simulation is not None
    assert_own_declared_values_calculated(formula_runs)
    on_current_law = [
        (branch_name, name, str(period))
        for simulation, branch_name, name, period in formula_runs.runs
        if in_run_year(period) and simulation is current_law_simulation
    ]
    assert on_current_law == [], "the current-law simulation calculated supplied values"


# --- Failed checks ----------------------------------------------------------


def copy_of_saved_source(source: Simulation) -> Simulation:
    """A current-law run never run, given a copy of ``source``'s saved values."""
    copy = new_simulation(
        source.dataset, source.tax_benefit_model_version, store_current_law_values=True
    )
    shutil.copyfile(values_path(source), values_path(copy))
    return copy


def change_record(source: Simulation, **changes) -> None:
    with h5py.File(values_path(source), "a") as file:
        record = json.loads(file.attrs[RECORD_ATTRIBUTE])
        record.update(changes)
        file.attrs[RECORD_ATTRIBUTE] = json.dumps(record, sort_keys=True)


def change_core_version(source: Simulation) -> None:
    runtime_packages = dict(read_record(values_path(source))["runtime_packages"])
    runtime_packages["policyengine-core"] = "0.0.0"
    change_record(source, runtime_packages=runtime_packages)


def prepare_failed_check(check: str, us_source: SourceRun, monkeypatch):
    """Return the source and policy of a paired US run that fails ``check`` alone."""
    source = us_source.simulation
    model = source.tax_benefit_model_version
    policy = US_REFORM
    if check == "source_is_current_law":
        source = new_simulation(source.dataset, model, policy=US_REFORM)
    elif check == "values_saved":
        source = new_simulation(source.dataset, model, store_current_law_values=True)
    elif check == "same_dataset_and_year":
        source = copy_of_saved_source(source)
        change_record(source, dataset_name="another-dataset")
    elif check == "same_model_version":
        source = copy_of_saved_source(source)
        change_core_version(source)
    elif check == "same_country_settings":
        source = copy_of_saved_source(source)
        change_record(source, country_settings={"spm_config": {"another": "setting"}})
    elif check == "population_matches":
        source = copy_of_saved_source(source)
        with h5py.File(values_path(source), "a") as file:
            file["entity_ids/person"][...] = file["entity_ids/person"][()] + 1_000
    elif check == "supply_accepted":
        from policyengine_core.simulations import Simulation as CoreSimulation

        def refuse(self, values):
            raise ValueError("refused by the test")

        monkeypatch.setattr(CoreSimulation, "supply_current_law_values", refuse)
    elif check == "run_compares_with_current_law":
        # .py builds a US simulation with no reform for a policy with no
        # parameter values, so it does not compare with current law.
        policy = Policy(name="No parameter values")
    else:
        raise AssertionError(check)
    return source, policy


@pytest.mark.parametrize("check", CHECKS)
def test_each_failed_check_logs_its_name_and_both_run_ids(
    check, us_data, us_source, us_unpaired, monkeypatch, caplog
):
    source, policy = prepare_failed_check(check, us_source, monkeypatch)
    unpaired = us_unpaired
    if policy is not US_REFORM:
        unpaired = run_simulation(us_data, us_model(), policy=policy)
    caplog.set_level(logging.WARNING, logger=VALUES_LOGGER)

    paired = run_simulation(
        us_data, us_model(), policy=policy, current_law_source=source
    )

    warnings = [record for record in caplog.records if record.name == VALUES_LOGGER]
    assert len(warnings) == 1, [record.getMessage() for record in warnings]
    message = warnings[0].getMessage()
    assert f"check {check} failed" in message
    assert paired.storage_id in message
    assert source.storage_id in message
    supply = supply_of(paired)
    assert supply is not None
    assert supply.supplied is False
    assert supply.failed_check == check
    assert supply.source_run_id == source.storage_id
    assert supply.detail
    assert_same_output(paired, unpaired)


def damage_values_file(path: Path, damage: str) -> None:
    """Write a values file that cannot be read, in the way ``damage`` names."""
    if damage == "not_hdf5":
        path.write_bytes(b"not an HDF5 file")
        return
    manifest: Any = {
        "format": "policyengine-core current-law values",
        "format_version": 1,
        "source_run_id": "damaged",
        "entities": [{"key": "person", "dataset": "entity_ids/person", "dtype": 8}],
        "arrays": [],
    }
    if damage == "manifest_not_an_object":
        manifest = ["not", "an", "object"]
    with h5py.File(path, "w") as file:
        file["entity_ids/person"] = np.array([1, 2, 3, 4, 5])
        file.attrs["manifest"] = json.dumps(manifest)
        file.attrs[RECORD_ATTRIBUTE] = json.dumps({"format_version": 1})


@pytest.mark.parametrize(
    "damage", ["not_hdf5", "manifest_not_an_object", "dtype_not_a_string"]
)
def test_a_values_file_that_cannot_be_read_fails_values_saved(damage, tmp_path, caplog):
    """No error from reading the file stops the reform run."""
    from policyengine.tax_benefit_models.common.current_law_values import (
        values_for_reform_run,
    )

    model = us_model()
    dataset = us_dataset(tmp_path)
    source = new_simulation(dataset, model, store_current_law_values=True)
    damage_values_file(values_path(source), damage)
    reform_run = new_simulation(
        dataset, model, policy=US_REFORM, current_law_source=source
    )
    caplog.set_level(logging.WARNING, logger=VALUES_LOGGER)

    assert values_for_reform_run(reform_run) is None

    supply = supply_of(reform_run)
    assert supply.supplied is False
    assert supply.failed_check == "values_saved"
    assert "could not be read" in supply.detail
    warnings = [record for record in caplog.records if record.name == VALUES_LOGGER]
    assert len(warnings) == 1


def test_a_values_file_that_cannot_be_looked_up_fails_values_saved(
    tmp_path, monkeypatch
):
    """Python before 3.14 raises from ``Path.exists`` for a folder it may not search."""
    from policyengine.tax_benefit_models.common.current_law_values import (
        values_for_reform_run,
    )

    model = us_model()
    dataset = us_dataset(tmp_path)
    source = new_simulation(dataset, model, store_current_law_values=True)
    reform_run = new_simulation(
        dataset, model, policy=US_REFORM, current_law_source=source
    )
    refused = values_path(source)
    for method in ("exists", "stat"):
        original = getattr(Path, method)

        def look_up(self, *args, _original=original, **kwargs):
            if self == refused:
                raise PermissionError(13, "Permission denied", str(self))
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(Path, method, look_up)

    assert values_for_reform_run(reform_run) is None
    assert supply_of(reform_run).failed_check == "values_saved"


def test_a_values_file_replaced_while_it_is_read_is_not_used(
    us_source, monkeypatch, caplog
):
    """The values and the record that is checked must come from one file."""
    from policyengine_core.simulations import CurrentLawValues

    from policyengine.tax_benefit_models.common.current_law_values import (
        values_for_reform_run,
    )

    # Another package version saved this file, and this version replaces it
    # just after core has read the values.
    source = copy_of_saved_source(us_source.simulation)
    change_core_version(source)
    replacement = copy_of_saved_source(us_source.simulation)
    original_load = CurrentLawValues.load

    def load_then_replace(path):
        values = original_load(path)
        values_path(replacement).replace(values_path(source))
        return values

    monkeypatch.setattr(CurrentLawValues, "load", load_then_replace)
    reform_run = new_simulation(
        source.dataset,
        source.tax_benefit_model_version,
        policy=US_REFORM,
        current_law_source=source,
    )
    caplog.set_level(logging.WARNING, logger=VALUES_LOGGER)

    assert values_for_reform_run(reform_run) is None

    assert supply_of(reform_run).failed_check == "values_saved"
    assert "changed while it was read" in supply_of(reform_run).detail


def test_a_reform_run_never_runs_its_source(us_data, us_unpaired, monkeypatch):
    model = us_model()
    source = new_simulation(us_data, model, store_current_law_values=True)
    calls = []
    for method in ("run", "ensure", "load", "save"):
        original = getattr(Simulation, method)

        def recorded(self, *args, _method=method, _original=original, **kwargs):
            if self is source:
                calls.append(_method)
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(Simulation, method, recorded)

    paired = run_simulation(us_data, model, policy=US_REFORM, current_law_source=source)

    supply = supply_of(paired)
    assert supply is not None and supply.failed_check == "values_saved", supply
    assert calls == []
    assert source.output_dataset is None
    assert_same_output(paired, us_unpaired)


# --- Unpaired runs and the cache --------------------------------------------


def test_an_unpaired_reform_run_writes_no_values_and_records_no_supply(us_data):
    assert "current_law_values_supply" in Simulation.model_fields
    simulation = new_simulation(
        us_data, us_model(), policy=US_REFORM, store_current_law_values=True
    )
    simulation.ensure()
    assert output_dataset_filepath(simulation).exists()
    assert supply_of(simulation) is None
    assert not values_path(simulation).exists()


def test_a_simulation_run_again_with_a_policy_saves_no_values(us_data):
    """The values file beside an output is always that output's own, or absent."""
    from policyengine.tax_benefit_models.common.reform import (
        compile_reform_to_policy,
    )

    model = us_model()
    simulation = new_simulation(us_data, model, store_current_law_values=True)
    simulation.run()
    # The current-law run exported its values, ready for save().
    assert getattr(simulation, "_current_law_values", None) is not None
    simulation.save()
    assert values_path(simulation).exists()
    # Saving the same output again keeps its values.
    simulation.save()
    assert values_path(simulation).exists()
    # The policy is not part of the run's storage ID, so the reform output
    # goes where the current-law output would have gone.
    simulation.policy = compile_reform_to_policy(
        US_REFORM, year=YEAR, model_version=model
    )
    simulation.run()
    simulation.save()
    assert output_dataset_filepath(simulation).exists()
    assert not values_path(simulation).exists(), (
        "an earlier run's values are beside the new output"
    )


def test_a_cache_hit_drops_what_an_unsaved_run_left(uk_data):
    """Saving after a cache hit keeps the values saved with the cached output."""
    from policyengine.tax_benefit_models.common.reform import (
        compile_reform_to_policy,
    )

    model = uk_model()
    simulation = new_simulation(uk_data, model, store_current_law_values=True)
    simulation.ensure()
    saved_output = simulation.output_dataset
    saved_values = values_path(simulation).read_bytes()
    simulation.policy = compile_reform_to_policy(
        UK_REFORM, year=YEAR, model_version=model
    )
    simulation.run()
    simulation.policy = None
    simulation.ensure()
    assert simulation.output_dataset is saved_output, "not answered from the cache"
    simulation.save()
    assert values_path(simulation).exists(), "a valid values file was removed"
    assert values_path(simulation).read_bytes() == saved_values


@pytest.fixture
def only_the_cache_answers(monkeypatch):
    """Fail a US ``ensure()`` that is not answered from the cache."""
    from policyengine.tax_benefit_models.us.model import PolicyEngineUSLatest

    def not_called(self, simulation):
        raise AssertionError("ensure() was not answered from the cache")

    monkeypatch.setattr(PolicyEngineUSLatest, "run", not_called)
    monkeypatch.setattr(PolicyEngineUSLatest, "load", not_called)


def test_a_cache_hit_keeps_the_supply_record_and_drops_the_source(
    us_data, us_source, us_paired, only_the_cache_answers
):
    assert supply_of(us_paired) is not None and supply_of(us_paired).supplied is True
    second = new_simulation(
        us_data,
        us_model(),
        id=us_paired.id,
        policy=US_REFORM,
        current_law_source=us_source.simulation,
    )
    second.ensure()

    assert supply_of(second) == supply_of(us_paired)
    cached = core_simulation_module._cache.get(us_paired.storage_id)
    assert supply_of(second) is not supply_of(cached)
    assert cached.current_law_source is None


@pytest.mark.parametrize("source", ["none", "another"])
def test_a_cache_hit_gives_no_supply_record_of_a_source_the_run_does_not_name(
    source, us_data, us_paired, only_the_cache_answers
):
    """The source is not part of the cache key, so the record names its own."""
    model = us_model()
    fields = {}
    if source == "another":
        fields["current_law_source"] = new_simulation(
            us_data, model, store_current_law_values=True
        )
    second = new_simulation(us_data, model, id=us_paired.id, policy=US_REFORM, **fields)
    second.ensure()

    assert second.output_dataset is us_paired.output_dataset
    assert supply_of(second) is None
