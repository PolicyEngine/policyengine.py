"""Tests for the UK budgetary impact, totalled from the government's accounts.

The unit tests patch ``sum_change`` and feed reform-minus-baseline changes, so
they check the arithmetic alone. The others run against tiny output simulations
on the installed policyengine-uk model, so a rename of a variable the budgetary
impact reads fails here instead of in a report. The last ones fill those
simulations with the model's own results for made-up households.
"""

from unittest.mock import patch

import pandas as pd
import policyengine_uk
import pytest
from microdf import MicroDataFrame
from policyengine_uk.variables.gov.gov_spending import GOV_SPENDING_VARIABLES
from policyengine_uk.variables.household.income.household_benefits import (
    HOUSEHOLD_BENEFIT_VARIABLES,
)

import policyengine as pe
from policyengine.core import Simulation
from policyengine.tax_benefit_models.uk import analysis as uk_analysis
from policyengine.tax_benefit_models.uk.analysis import (
    BUDGETARY_IMPACT_VARIABLES,
    SPENDING_TERMS,
    BudgetaryImpact,
    calculate_budgetary_impact,
    configure_budgetary_impact_variables,
)
from policyengine.tax_benefit_models.uk.datasets import (
    PolicyEngineUKDataset,
    UKYearData,
)
from policyengine.tax_benefit_models.uk.model import uk_latest

YEAR = 2026


def _budgetary_impact_from_changes(changes: dict[str, float]) -> BudgetaryImpact:
    def fake_sum_change(baseline_simulation, reform_simulation, variable):
        return changes.get(variable, 0.0)

    with patch(
        "policyengine.tax_benefit_models.uk.analysis.sum_change",
        side_effect=fake_sum_change,
    ):
        return calculate_budgetary_impact(None, None)


def test_total_is_the_tax_revenue_change_less_the_spending_change():
    """An employer NI cut passed on as pay: tax revenue falls and benefit
    spending falls a little, so the total is the revenue lost less the
    spending saved."""
    result = _budgetary_impact_from_changes(
        {"gov_tax": -6.0e9, "household_benefits": -0.1e9}
    )

    assert isinstance(result, BudgetaryImpact)
    assert result.tax_revenue == -6.0e9
    assert result.spending == -0.1e9
    assert result.total == -5.9e9


def test_spending_is_the_sum_of_its_terms():
    result = _budgetary_impact_from_changes(
        {
            "household_benefits": 1.0e9,
            "lifetime_isa_bonus": 2.0e9,
            "other_public_spending_budget_change": 4.0e9,
        }
    )

    assert result.spending == 7.0e9
    assert result.tax_revenue == 0
    assert result.total == -7.0e9


def test_the_models_own_gov_spending_is_not_read():
    """``gov_spending`` leaves out what the benefit uprating reforms pay."""
    result = _budgetary_impact_from_changes({"gov_spending": 2.0e9})

    assert result.spending == 0


def test_budgetary_impact_round_trips_through_json():
    result = BudgetaryImpact(tax_revenue=-6.0e9, spending=-0.1e9)

    dumped = result.model_dump()

    assert dumped["total"] == -5.9e9
    assert BudgetaryImpact.model_validate_json(result.model_dump_json()) == result


def test_the_functions_are_exported_together():
    assert pe.uk.calculate_budgetary_impact is calculate_budgetary_impact
    assert (
        pe.uk.configure_budgetary_impact_variables
        is configure_budgetary_impact_variables
    )
    assert pe.uk.BudgetaryImpact is BudgetaryImpact


def test_budgetary_impact_variables_are_household_variables_of_the_model():
    """Both accounts must exist in the installed policyengine-uk model, as
    household variables, so a rename fails loudly here."""
    for variable in BUDGETARY_IMPACT_VARIABLES:
        assert variable in uk_latest.variables_by_name, (
            f"{variable} is not defined in the installed policyengine-uk model"
        )
        assert uk_latest.get_variable(variable).entity == "household"


def test_what_is_read_is_a_default_output_or_is_configured():
    configured = uk_analysis._BUDGETARY_IMPACT_EXTRA_VARIABLES
    for entity, variables in configured.items():
        for variable in variables:
            assert uk_latest.get_variable(variable).entity == entity
    read = {BUDGETARY_IMPACT_VARIABLES[0], *SPENDING_TERMS}
    defaults = {name for names in uk_latest.entity_variables.values() for name in names}
    extras = {name for names in configured.values() for name in names}
    assert read <= defaults | extras
    # A variable in both would be asked for twice.
    assert not defaults & extras


def test_spending_terms_are_what_gov_spending_adds_to_household_benefits():
    # The spending total rests on these being the only terms ``gov_spending``
    # adds to the household benefits. If policyengine-uk's lists change, this
    # fails, so that the total is updated with them.
    assert set(HOUSEHOLD_BENEFIT_VARIABLES) <= set(GOV_SPENDING_VARIABLES)
    beyond = set(GOV_SPENDING_VARIABLES) - set(HOUSEHOLD_BENEFIT_VARIABLES)
    assert beyond == set(SPENDING_TERMS) - {"household_benefits"}


def _microdf(data: dict, weights: str) -> MicroDataFrame:
    return MicroDataFrame(pd.DataFrame(data), weights=weights)


def _output_simulation(
    tmp_path,
    simulation_id: str,
    person: dict,
    household: dict,
) -> Simulation:
    """Return an output simulation of people and the households they are in."""
    benunit = {
        "benunit_id": household["household_id"],
        "benunit_weight": household["household_weight"],
    }
    dataset = PolicyEngineUKDataset(
        id=simulation_id,
        name=f"{simulation_id} output",
        description="Mocked UK output dataset for the budgetary impact",
        filepath=str(tmp_path / f"{simulation_id}.h5"),
        year=YEAR,
        is_output_dataset=True,
        data=UKYearData(
            person=_microdf(person, "person_weight"),
            benunit=_microdf(benunit, "benunit_weight"),
            household=_microdf(household, "household_weight"),
        ),
    )
    return Simulation(
        id=simulation_id,
        dataset=dataset,
        tax_benefit_model_version=uk_latest,
        output_dataset=dataset,
    )


def _two_households(
    tmp_path,
    simulation_id: str,
    *,
    gov_tax: tuple[float, float] = (0.0, 0.0),
    household_benefits: tuple[float, float] = (0.0, 0.0),
    other_public_spending: tuple[float, float] = (0.0, 0.0),
    lifetime_isa_bonus: tuple[float, float] = (0.0, 0.0),
) -> Simulation:
    """Return an output simulation of two one-person households, weighted 1 and 2."""
    ids, weights = [1, 2], [1.0, 2.0]
    return _output_simulation(
        tmp_path,
        simulation_id,
        person={
            "person_id": ids,
            "benunit_id": ids,
            "household_id": ids,
            "person_weight": weights,
            "lifetime_isa_bonus": list(lifetime_isa_bonus),
        },
        household={
            "household_id": ids,
            "household_weight": weights,
            "gov_tax": list(gov_tax),
            "household_benefits": list(household_benefits),
            "other_public_spending_budget_change": list(other_public_spending),
        },
    )


@pytest.mark.parametrize("count", [1, 2, 3])
def test_configure_budgetary_impact_variables_takes_any_number_of_simulations(
    tmp_path, count
):
    """A caller adds what isn't a default output before the simulations run.
    Without it calculate_budgetary_impact would raise on real data. A
    precomputed baseline has no reform to go with it."""
    simulations = [_two_households(tmp_path, f"s{index}") for index in range(count)]

    configure_budgetary_impact_variables(*simulations)
    configure_budgetary_impact_variables(*simulations)

    for simulation in simulations:
        assert simulation.extra_variables == {
            "household": ["gov_tax", "other_public_spending_budget_change"],
            "person": ["lifetime_isa_bonus"],
        }


def test_calculate_budgetary_impact_runs_against_real_output_simulation(tmp_path):
    baseline = _two_households(
        tmp_path,
        "baseline",
        gov_tax=(1_000.0, 400.0),
        household_benefits=(300.0, 100.0),
        other_public_spending=(0.0, 0.0),
        lifetime_isa_bonus=(0.0, 50.0),
    )
    reform = _two_households(
        tmp_path,
        "reform",
        gov_tax=(900.0, 380.0),
        household_benefits=(310.0, 90.0),
        other_public_spending=(5.0, 7.0),
        lifetime_isa_bonus=(20.0, 80.0),
    )

    result = calculate_budgetary_impact(baseline, reform)

    # tax revenue = 1 x (900 - 1,000) + 2 x (380 - 400) = -140
    assert result.tax_revenue == -140.0
    # household benefits = 1 x 10 + 2 x (-10) = -10; public spending = 1 x 5 +
    # 2 x 7 = 19; Lifetime ISA bonus = 1 x 20 + 2 x 30 = 80
    assert result.spending == 89.0
    # total = -140 - 89 = -229
    assert result.total == -229.0


def test_calculate_budgetary_impact_says_which_column_is_missing(tmp_path):
    """Stored outputs without the columns fail with the variable's name."""
    simulation = _two_households(tmp_path, "baseline")
    simulation.output_dataset.data.household.drop(columns=["gov_tax"], inplace=True)

    with pytest.raises(ValueError, match="gov_tax"):
        calculate_budgetary_impact(simulation, simulation)


def _model_simulation(
    tmp_path, simulation_id: str, reform: dict[str, float] | None
) -> Simulation:
    """Return the installed model's outputs for two made-up households.

    A worker with a child, who gets Child Benefit and has a Lifetime ISA, and a
    pensioner, weighted 1 and 2. People are weighted as their household is.
    """
    model = policyengine_uk.Simulation(
        situation={
            "people": {
                "worker": {
                    "age": {YEAR: 40},
                    "employment_income": {YEAR: 30_000.0},
                    "lifetime_isa_payments": {YEAR: 4_000.0},
                },
                "child": {"age": {YEAR: 6}},
                "pensioner": {
                    "age": {YEAR: 75},
                    "state_pension_reported": {YEAR: 11_500.0},
                },
            },
            "benunits": {
                "family": {"members": ["worker", "child"]},
                "older": {"members": ["pensioner"]},
            },
            "households": {
                "family": {"members": ["worker", "child"]},
                "older": {"members": ["pensioner"]},
            },
        },
        reform=reform,
    )

    def values(variable: str) -> list[float]:
        return [float(value) for value in model.calculate(variable, YEAR)]

    return _output_simulation(
        tmp_path,
        simulation_id,
        person={
            "person_id": [1, 2, 3],
            "benunit_id": [1, 1, 2],
            "household_id": [1, 1, 2],
            "person_weight": [1.0, 1.0, 2.0],
            "lifetime_isa_bonus": values("lifetime_isa_bonus"),
        },
        household={
            "household_id": [1, 2],
            "household_weight": [1.0, 2.0],
            **{
                variable: values(variable)
                for variable in (
                    "gov_tax",
                    "household_benefits",
                    "other_public_spending_budget_change",
                    # Not read: the tests compare the total with it.
                    "gov_spending",
                )
            },
        },
    )


def _weighted_change(baseline: Simulation, reform: Simulation, variable: str) -> float:
    before, after = (
        simulation.output_dataset.data.household[variable]
        for simulation in (baseline, reform)
    )
    return float((after - before).sum())


@pytest.mark.parametrize("rate", ["all", "non_sp"])
def test_spending_counts_what_a_benefit_uprating_reform_pays(tmp_path, rate):
    baseline = _model_simulation(tmp_path, "baseline", None)
    reform = _model_simulation(
        tmp_path, "reform", {f"gov.contrib.benefit_uprating.{rate}": 0.05}
    )
    paid = _weighted_change(baseline, reform, "household_benefits")
    assert paid > 0

    result = calculate_budgetary_impact(baseline, reform)

    assert result.spending == pytest.approx(paid, abs=0.01)


@pytest.mark.parametrize(
    "reform",
    [
        {"gov.hmrc.child_benefit.amount.eldest": 40.0},
        {"gov.hmrc.isa.lifetime.bonus_rate": 0.5},
    ],
    ids=["child_benefit", "lifetime_isa_bonus"],
)
def test_spending_is_the_models_gov_spending_without_an_uprating_reform(
    tmp_path, reform
):
    # The lists can agree while a formula adds something beyond them, as
    # ``household_benefits`` does, so compare the totals themselves.
    before = _model_simulation(tmp_path, "baseline", None)
    after = _model_simulation(tmp_path, "reform", reform)
    spent = _weighted_change(before, after, "gov_spending")
    assert spent > 0

    result = calculate_budgetary_impact(before, after)

    assert result.spending == pytest.approx(spent, abs=0.01)
