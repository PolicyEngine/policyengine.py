"""US simulations built from a dataset list the dataset's columns as inputs.

policyengine-core fills ``Simulation.input_variables`` once, at construction,
from the variables that hold values then. ``PolicyEngineUSLatest.run``
constructs the country simulation empty and stores the dataset's columns
afterwards, so it has to list them itself. Several policyengine-us formulas
(``marginal_tax_rate``, and through it ``cliff_gap`` and the labor-supply
response) calculate in a copy of the simulation, after deleting from the copy
every stored value whose variable is not listed
(PolicyEngine/policyengine.py#781).

Each test builds one single adult living alone in Wake County, North
Carolina, in 2026, and runs it through ``Simulation(dataset=...)``. The first
checks the country simulations' ``input_variables`` directly. The others
compare the results with policyengine-us's own ``Simulation(situation=...)``
for the same inputs, which lists every input at construction.
"""

from __future__ import annotations

import pandas as pd
import pytest
from microdf import MicroDataFrame

pytest.importorskip("policyengine_us")
pytest.importorskip("spm_calculator.policyengine_adapter")

import policyengine as pe  # noqa: E402
from policyengine.core import Simulation  # noqa: E402
from policyengine.tax_benefit_models.us.datasets import (  # noqa: E402
    PolicyEngineUSDataset,
    USYearData,
)
from policyengine.tax_benefit_models.us.model import (  # noqa: E402
    PolicyEngineUSLatest,
)
from tests.fixtures.us_current_law_copy import loaded_current_law_copy_and_reform  # noqa: E402

YEAR = 2026
NORTH_CAROLINA_STATE_FIPS = 37
WAKE_COUNTY_FIPS = "37183"
GROUP_ENTITIES = ("household", "tax_unit", "spm_unit", "family", "marital_unit")
ENTITIES = ("person", *GROUP_ENTITIES)

#: A retiree who still works: Social Security is most of the household's
#: income, so a copy of the simulation that loses it shows a large cliff.
RETIREE = {
    "age": 67,
    "employment_income_before_lsr": 15_000.0,
    "social_security_retirement": 24_000.0,
}
#: A worker whose top dollar of earnings pays the 12 % federal rate.
WORKER = {
    "age": 40,
    "employment_income_before_lsr": 40_000.0,
    "taxable_interest_income": 10_000.0,
}

REFORM_PERIOD = f"{YEAR}-01-01.2100-12-31"
#: Raises the 12 % federal income tax rate to 17 %.
HIGHER_RATE = {"gov.irs.income.bracket.rates.2": {REFORM_PERIOD: 0.17}}
#: The same, with labor-supply responses turned on: a substitution
#: elasticity of 0.25 for everyone.
HIGHER_RATE_WITH_LABOR_SUPPLY_RESPONSES = {
    **HIGHER_RATE,
    "gov.simulation.labor_supply_responses.elasticities.substitution.all": {
        REFORM_PERIOD: 0.25
    },
}
#: Inputs policyengine-us's ``Microsimulation.__init__`` adds to a
#: simulation's ``input_variables`` whether or not anything stores them.
POLICYENGINE_US_ADDED_INPUTS = {
    "employment_income_before_lsr",
    "self_employment_income_before_lsr",
    "sstb_self_employment_income_before_lsr",
    "weekly_hours_worked_before_lsr",
    "long_term_capital_gains_before_response",
}


def _one_adult_dataset(person_inputs: dict[str, float]) -> PolicyEngineUSDataset:
    """Native entity tables for one adult who is every group's only member."""
    person = pd.DataFrame(
        {
            "person_id": [1],
            **{f"person_{entity}_id": [1] for entity in GROUP_ENTITIES},
            "person_weight": [1.0],
            **{name: [value] for name, value in person_inputs.items()},
        }
    )
    household = pd.DataFrame(
        {
            "household_id": [1],
            "household_weight": [1.0],
            "state_fips": [NORTH_CAROLINA_STATE_FIPS],
            "county_fips": [WAKE_COUNTY_FIPS],
        }
    )
    tables = {
        "person": MicroDataFrame(person, weights="person_weight"),
        "household": MicroDataFrame(household, weights="household_weight"),
    }
    for entity in GROUP_ENTITIES[1:]:
        tables[entity] = MicroDataFrame(
            pd.DataFrame({f"{entity}_id": [1], f"{entity}_weight": [1.0]}),
            weights=f"{entity}_weight",
        )
    return PolicyEngineUSDataset(
        id="one-adult-wake-county",
        name="one-adult-wake-county",
        description="One adult living alone in Wake County, North Carolina",
        filepath=None,
        year=YEAR,
        data=USYearData(**tables),
    )


def _dataset_person_values(
    person_inputs: dict[str, float],
    person_outputs: tuple[str, ...],
    policy: dict | None = None,
) -> dict[str, float]:
    """The adult's outputs through .py's ``Simulation(dataset=...)``."""
    simulation = Simulation(
        dataset=_one_adult_dataset(person_inputs),
        tax_benefit_model_version=pe.us.model,
        policy=policy,
        extra_variables={"person": list(person_outputs)},
    )
    simulation.run()
    person = pd.DataFrame(simulation.output_dataset.data.person)
    return {name: float(person[name].iloc[0]) for name in person_outputs}


def _situation_person_values(
    person_inputs: dict[str, float],
    person_outputs: tuple[str, ...],
    reform: dict | None = None,
) -> dict[str, float]:
    """The adult's outputs through policyengine-us's ``Simulation(situation=...)``."""
    from policyengine_us import Simulation as CountrySimulation

    situation = {
        "people": {
            "adult": {name: {YEAR: value} for name, value in person_inputs.items()}
        },
        "tax_units": {"tax_unit": {"members": ["adult"]}},
        "spm_units": {"spm_unit": {"members": ["adult"]}},
        "families": {"family": {"members": ["adult"]}},
        "marital_units": {"marital_unit": {"members": ["adult"]}},
        "households": {
            "household": {
                "members": ["adult"],
                "state_fips": {YEAR: NORTH_CAROLINA_STATE_FIPS},
                "county_fips": {YEAR: WAKE_COUNTY_FIPS},
            }
        },
    }
    country_simulation = CountrySimulation(situation=situation, reform=reform)
    return {
        name: float(country_simulation.calculate(name, YEAR)[0])
        for name in person_outputs
    }


def test_reform_and_baseline_list_every_stored_dataset_column_as_an_input(
    monkeypatch,
):
    built_simulations = []
    build_simulation_from_dataset = PolicyEngineUSLatest._build_simulation_from_dataset

    def build_and_keep(self, microsim, dataset, system):
        renames = build_simulation_from_dataset(self, microsim, dataset, system)
        built_simulations.append(microsim)
        return renames

    monkeypatch.setattr(
        PolicyEngineUSLatest, "_build_simulation_from_dataset", build_and_keep
    )
    simulation = Simulation(
        dataset=_one_adult_dataset(RETIREE),
        tax_benefit_model_version=pe.us.model,
        policy=HIGHER_RATE,
    )
    simulation.run()

    baseline, reform = loaded_current_law_copy_and_reform(built_simulations)
    # Recording the dataset's columns keeps what the list already held.
    assert POLICYENGINE_US_ADDED_INPUTS <= set(reform.input_variables)
    for country_simulation in (baseline, reform):
        variables = country_simulation.tax_benefit_system.variables
        stored_columns = {
            column
            for entity in ENTITIES
            for column in pd.DataFrame(getattr(simulation.dataset.data, entity))
            if column in variables
        }
        assert {
            "person_id",
            "person_household_id",
            "household_weight",
            "age",
            "employment_income_before_lsr",
            "social_security_retirement",
            "state_fips",
            "county_fips",
        } <= stored_columns
        missing = stored_columns - set(country_simulation.input_variables)
        assert not missing, (
            f"{country_simulation.branch_name}: stored dataset columns missing "
            f"from input_variables: {sorted(missing)}"
        )


def test_retiree_cliff_gap_and_marginal_tax_rate_match_policyengine_us():
    outputs = ("marginal_tax_rate", "cliff_gap")
    from_situation = _situation_person_values(RETIREE, outputs)
    from_dataset = _dataset_person_values(RETIREE, outputs)

    assert from_situation["cliff_gap"] == 0
    assert from_dataset["cliff_gap"] == pytest.approx(0, abs=0.01)
    assert from_dataset["marginal_tax_rate"] == pytest.approx(
        from_situation["marginal_tax_rate"], abs=1e-4
    )


def test_labor_supply_response_matches_policyengine_us():
    outputs = ("employment_income_behavioral_response",)
    from_situation = _situation_person_values(
        WORKER, outputs, reform=HIGHER_RATE_WITH_LABOR_SUPPLY_RESPONSES
    )
    from_dataset = _dataset_person_values(
        WORKER, outputs, policy=HIGHER_RATE_WITH_LABOR_SUPPLY_RESPONSES
    )

    response = "employment_income_behavioral_response"
    # A higher marginal rate with a positive substitution elasticity lowers
    # earnings.
    assert from_situation[response] < 0
    assert from_dataset[response] == pytest.approx(from_situation[response], abs=0.01)
