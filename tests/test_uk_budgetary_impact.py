"""Tests for the UK budgetary impact, totalled from the government's accounts.

The unit tests patch ``_sum_change`` and feed reform-minus-baseline changes,
so they check the arithmetic alone. The others run against tiny output
simulations on the installed policyengine-uk model, so a rename of
``gov_tax`` or ``gov_spending`` fails here instead of in a report.
"""

from unittest.mock import patch

import pandas as pd
from microdf import MicroDataFrame

from policyengine.core import Simulation
from policyengine.tax_benefit_models.uk.analysis import (
    BUDGETARY_IMPACT_VARIABLES,
    BudgetaryImpact,
    calculate_budgetary_impact,
    configure_budgetary_impact_variables,
)
from policyengine.tax_benefit_models.uk.datasets import (
    PolicyEngineUKDataset,
    UKYearData,
)
from policyengine.tax_benefit_models.uk.model import uk_latest


def _budgetary_impact_from_changes(changes: dict[str, float]) -> BudgetaryImpact:
    def fake_sum_change(baseline_simulation, reform_simulation, variable):
        return changes.get(variable, 0.0)

    with patch(
        "policyengine.tax_benefit_models.uk.analysis._sum_change",
        side_effect=fake_sum_change,
    ):
        return calculate_budgetary_impact(None, None)


def test_total_is_the_tax_revenue_change_less_the_spending_change():
    """An employer NI cut passed on as pay: tax revenue falls and benefit
    spending falls a little, so the total is the revenue lost less the
    spending saved."""
    result = _budgetary_impact_from_changes({"gov_tax": -6.0e9, "gov_spending": -0.1e9})

    assert isinstance(result, BudgetaryImpact)
    assert result.tax_revenue == -6.0e9
    assert result.spending == -0.1e9
    assert result.total == -5.9e9


def test_more_spending_costs_the_budget():
    result = _budgetary_impact_from_changes({"gov_spending": 2.0e9})

    assert result.tax_revenue == 0
    assert result.total == -2.0e9


def test_budgetary_impact_round_trips_through_json():
    result = BudgetaryImpact(tax_revenue=-6.0e9, spending=-0.1e9)

    dumped = result.model_dump()

    assert dumped["total"] == -5.9e9
    assert BudgetaryImpact.model_validate_json(result.model_dump_json()) == result


def test_budgetary_impact_variables_are_household_variables_of_the_model():
    """Both accounts must exist in the installed policyengine-uk model, as
    household variables, so a rename fails loudly here."""
    for variable in BUDGETARY_IMPACT_VARIABLES:
        assert variable in uk_latest.variables_by_name, (
            f"{variable} is not defined in the installed policyengine-uk model"
        )
        assert uk_latest.get_variable(variable).entity == "household"


def _microdf(data: dict, weights: str) -> MicroDataFrame:
    return MicroDataFrame(pd.DataFrame(data), weights=weights)


def _make_uk_output_simulation(
    tmp_path,
    simulation_id: str,
    *,
    gov_tax: tuple[float, float] = (0.0, 0.0),
    gov_spending: tuple[float, float] = (0.0, 0.0),
) -> Simulation:
    """Return an output simulation of two households, weighted 1 and 2."""
    ids = [1, 2]
    weights = [1.0, 2.0]
    data = UKYearData(
        person=_microdf(
            {
                "person_id": ids,
                "benunit_id": ids,
                "household_id": ids,
                "person_weight": weights,
            },
            "person_weight",
        ),
        benunit=_microdf(
            {"benunit_id": ids, "benunit_weight": weights},
            "benunit_weight",
        ),
        household=_microdf(
            {
                "household_id": ids,
                "household_weight": weights,
                "gov_tax": list(gov_tax),
                "gov_spending": list(gov_spending),
            },
            "household_weight",
        ),
    )
    dataset = PolicyEngineUKDataset(
        id=simulation_id,
        name=f"{simulation_id} output",
        description="Mocked UK output dataset for the budgetary impact",
        filepath=str(tmp_path / f"{simulation_id}.h5"),
        year=2026,
        is_output_dataset=True,
        data=data,
    )
    return Simulation(
        id=simulation_id,
        dataset=dataset,
        tax_benefit_model_version=uk_latest,
        output_dataset=dataset,
    )


def test_configure_budgetary_impact_variables_materializes_the_accounts(tmp_path):
    """Neither account is in the default UK output, so a caller adds both
    before the simulations run. Without them calculate_budgetary_impact would
    raise on real data."""
    baseline = _make_uk_output_simulation(tmp_path, "baseline")
    reform = _make_uk_output_simulation(tmp_path, "reform")

    configure_budgetary_impact_variables(baseline, reform)

    for simulation in (baseline, reform):
        household_extras = simulation.extra_variables["household"]
        for variable in BUDGETARY_IMPACT_VARIABLES:
            assert variable in household_extras


def test_calculate_budgetary_impact_runs_against_real_output_simulation(tmp_path):
    baseline = _make_uk_output_simulation(
        tmp_path,
        "baseline",
        gov_tax=(1_000.0, 400.0),
        gov_spending=(300.0, 100.0),
    )
    reform = _make_uk_output_simulation(
        tmp_path,
        "reform",
        gov_tax=(900.0, 380.0),
        gov_spending=(310.0, 90.0),
    )

    result = calculate_budgetary_impact(baseline, reform)

    # tax revenue = 1 x (900 - 1,000) + 2 x (380 - 400) = -140
    assert result.tax_revenue == -140.0
    # spending = 1 x (310 - 300) + 2 x (90 - 100) = -10
    assert result.spending == -10.0
    # total = -140 - (-10) = -130
    assert result.total == -130.0
