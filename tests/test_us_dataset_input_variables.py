"""US simulations built from a dataset list the dataset's columns as inputs.

policyengine-core fills ``Simulation.input_variables`` once, at construction,
from the variables that hold values then. ``PolicyEngineUSLatest.run``
constructs the country simulation empty and stores the dataset's columns
afterwards, so it has to list them itself. Several policyengine-us formulas
(``marginal_tax_rate``, and through it ``cliff_gap`` and the labor-supply
response) calculate in a copy of the simulation, after deleting from the copy
every stored value whose variable is not listed
(PolicyEngine/policyengine.py#781).

For the same reason it has to convert the stored Social Security benefits to
reported amounts itself. policyengine-us converts the benefits a simulation is
built with, and applies a benefit reform to them. It treats a benefit stored
later as final, so a reform would not change it.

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
#: A disabled worker. policyengine-us applies a benefit-formula reform to a
#: disability benefit without needing any dates.
DISABLED_WORKER = {"age": 55, "social_security_disability": 18_000.0}
#: Halves the factor on the lowest band of a worker's average earnings, for
#: people who already receive benefits too.
HALVED_FIRST_BENEFIT_FACTOR = {
    "gov.contrib.ssa.pia.in_effect": {REFORM_PERIOD: True},
    "gov.contrib.ssa.pia.recompute_existing": {REFORM_PERIOD: True},
    "gov.contrib.ssa.pia.factors.start_year": {REFORM_PERIOD: 1983},
    "gov.contrib.ssa.pia.factors.first": {REFORM_PERIOD: 0.45},
}
SOCIAL_SECURITY_BENEFITS = {
    "social_security_retirement": 10_000.0,
    "social_security_disability": 8_000.0,
    "social_security_survivors": 6_000.0,
    "social_security_dependents": 4_000.0,
}
TEN_PERCENT_BENEFIT_REDUCTION = {
    "gov.contrib.ssa.benefit_levers.across_the_board.rate": {REFORM_PERIOD: -0.1},
    "gov.contrib.ssa.benefit_levers.across_the_board.start_year": {REFORM_PERIOD: YEAR},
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


@pytest.fixture
def built_simulations(monkeypatch):
    """The country simulations ``run`` builds: the reform's baseline, then the reform."""
    built_simulations = []
    build_simulation_from_dataset = PolicyEngineUSLatest._build_simulation_from_dataset

    def build_and_keep(self, microsim, dataset, system):
        renames = build_simulation_from_dataset(self, microsim, dataset, system)
        built_simulations.append(microsim)
        return renames

    monkeypatch.setattr(
        PolicyEngineUSLatest, "_build_simulation_from_dataset", build_and_keep
    )
    return built_simulations


def test_reform_and_baseline_list_every_stored_dataset_column_as_an_input(
    built_simulations,
):
    simulation = Simulation(
        dataset=_one_adult_dataset(RETIREE),
        tax_benefit_model_version=pe.us.model,
        policy=HIGHER_RATE,
    )
    simulation.run()

    baseline, reform = built_simulations
    assert baseline is reform.baseline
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
        # policyengine-us lists a stored Social Security benefit as a reported
        # amount, which a benefit reform can change.
        stored_inputs = {
            f"{column}_reported"
            if column in SOCIAL_SECURITY_BENEFITS
            else PRE_RESPONSE_NAMES.get(column, column)
            for column in stored_columns
        }
        missing = stored_inputs - set(country_simulation.input_variables)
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


def test_benefit_formula_reform_changes_a_stored_disability_benefit(built_simulations):
    benefit = "social_security_disability"
    from_situation = _situation_person_values(
        DISABLED_WORKER, (benefit,), reform=HALVED_FIRST_BENEFIT_FACTOR
    )
    from_dataset = _dataset_person_values(
        DISABLED_WORKER, (benefit,), policy=HALVED_FIRST_BENEFIT_FACTOR
    )

    assert 0 < from_situation[benefit] < DISABLED_WORKER[benefit]
    assert from_dataset[benefit] == pytest.approx(from_situation[benefit], abs=0.01)
    # Under current law the same person keeps the stored benefit.
    baseline, reform = built_simulations
    assert baseline is reform.baseline
    assert baseline.calculate(benefit, YEAR).tolist() == [DISABLED_WORKER[benefit]]


def test_across_the_board_reduction_changes_every_stored_social_security_benefit():
    inputs = {"age": 67, **SOCIAL_SECURITY_BENEFITS}
    outputs = (*SOCIAL_SECURITY_BENEFITS, "social_security")
    from_situation = _situation_person_values(
        inputs, outputs, reform=TEN_PERCENT_BENEFIT_REDUCTION
    )
    from_dataset = _dataset_person_values(
        inputs, outputs, policy=TEN_PERCENT_BENEFIT_REDUCTION
    )

    for benefit, stored in SOCIAL_SECURITY_BENEFITS.items():
        assert from_situation[benefit] == pytest.approx(0.9 * stored, abs=0.01)
    assert from_dataset == pytest.approx(from_situation, abs=0.01)


PRE_RESPONSE_NAMES = {
    "employment_income": "employment_income_before_lsr",
    "self_employment_income": "self_employment_income_before_lsr",
    "sstb_self_employment_income": "sstb_self_employment_income_before_lsr",
    "weekly_hours_worked": "weekly_hours_worked_before_lsr",
    "long_term_capital_gains": "long_term_capital_gains_before_response",
}


def test_pre_response_inputs_in_both_arms(built_simulations):
    amounts = dict(zip(PRE_RESPONSE_NAMES, (39_910, 5000, 2000, 40, 8000), strict=True))
    canonical = {PRE_RESPONSE_NAMES[key]: value for key, value in amounts.items()}
    outputs = tuple(amounts)
    expected = _dataset_person_values({"age": 41, **canonical}, outputs, HIGHER_RATE)
    actual = _dataset_person_values({"age": 41, **amounts}, outputs, HIGHER_RATE)
    assert actual == pytest.approx(expected, abs=0.01)
    assert len(built_simulations) == 4
    for arm in built_simulations:
        for alias, name in PRE_RESPONSE_NAMES.items():
            assert alias not in arm.input_variables
            assert name in arm.input_variables
            assert arm.get_array(name, YEAR).tolist() == [amounts[alias]]


def test_earnings_response_with_either_column_name():
    outputs = (
        "employment_income_before_lsr",
        "employment_income_behavioral_response",
        "employment_income",
    )
    for name in ("employment_income", "employment_income_before_lsr"):
        actual = _dataset_person_values(
            {"age": 41, name: 39_910, "taxable_interest_income": 8500},
            outputs,
            HIGHER_RATE_WITH_LABOR_SUPPLY_RESPONSES,
        )
        assert actual == pytest.approx(
            dict(zip(outputs, (39_910, -752.08, 39_157.92), strict=True)), abs=0.01
        )


def test_conflicting_pre_response_inputs():
    with pytest.raises(
        ValueError, match="employment_income and employment_income_before_lsr"
    ):
        _dataset_person_values(
            {**WORKER, "employment_income": 1}, ("employment_income",)
        )


def test_matching_pre_response_inputs(built_simulations):
    _dataset_person_values(
        {**WORKER, "employment_income": 40_000}, ("employment_income",)
    )
    (arm,) = built_simulations
    assert "employment_income" not in arm.input_variables
    assert arm.input_variables.count("employment_income_before_lsr") == 1
