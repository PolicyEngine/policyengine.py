"""Tests for federal/state/unattributed budgetary impact partitioning.

The unit tests patch ``sum_change`` and feed mocked reform-minus-baseline
deltas, so they exercise the partition arithmetic in isolation. The
integration tests at the bottom run ``calculate_budgetary_impact`` against
tiny US output simulations so that every variable name it references is
resolved against the installed policyengine-us model — a future rename (as
happened with ``payroll_tax`` -> ``employee_payroll_tax``) fails loudly here
instead of silently returning a wrong number. The last ones fill those
simulations with the installed model's own results for made-up households.
"""

from unittest.mock import patch

import pandas as pd
import policyengine_us
import pytest
from microdf import MicroDataFrame

from policyengine.core import Simulation
from policyengine.tax_benefit_models.us.analysis import (
    BudgetaryImpact,
    _include_health_benefits_in_net_income,
    calculate_budgetary_impact,
    configure_budgetary_impact_variables,
)
from policyengine.tax_benefit_models.us.datasets import (
    PolicyEngineUSDataset,
    USYearData,
)
from policyengine.tax_benefit_models.us.model import us_latest

YEAR = 2026

# Federal employer payroll taxes. policyengine-us leaves them out of
# ``household_tax``, so calculate_budgetary_impact reads them separately.
FEDERAL_EMPLOYER_PAYROLL_TAXES = (
    "employer_social_security_tax",
    "employer_medicare_tax",
    "employer_federal_unemployment_tax",
)

# Variables that calculate_budgetary_impact reads. Kept here so the
# integration test can assert each one still resolves against the installed
# policyengine-us model.
BUDGETARY_IMPACT_VARIABLES = (
    "household_tax",
    "household_benefits",
    "income_tax",
    "employee_payroll_tax",
    "state_income_tax",
    "federal_benefit_cost",
    "state_benefit_cost",
    *FEDERAL_EMPLOYER_PAYROLL_TAXES,
)


def _fake_sum_change_factory(variable_to_delta: dict[str, float]):
    """Return a fake sum_change that looks up deltas by variable name."""

    def fake_sum_change(baseline_sim, reform_sim, variable):
        return variable_to_delta.get(variable, 0.0)

    return fake_sum_change


def _budgetary_impact_from_deltas(
    deltas: dict[str, float], *, include_health_benefits: bool = False
) -> BudgetaryImpact:
    with (
        patch(
            "policyengine.tax_benefit_models.us.analysis.sum_change",
            side_effect=_fake_sum_change_factory(deltas),
        ),
        patch(
            "policyengine.tax_benefit_models.us.analysis."
            "_include_health_benefits_in_net_income",
            return_value=include_health_benefits,
        ),
    ):
        return calculate_budgetary_impact(None, None)


def test_federal_income_tax_cut_is_fully_attributed():
    """A pure federal income tax cut lands entirely in ``federal``.

    ``household_tax`` moves with ``income_tax``, so nothing is left over:
    the residual is zero.
    """
    result = _budgetary_impact_from_deltas(
        {
            "income_tax": -100e9,
            "household_tax": -100e9,
        }
    )

    assert isinstance(result, BudgetaryImpact)
    assert result.federal == -100e9
    assert result.state == 0
    assert result.unattributed == 0
    assert result.total == -100e9


def test_shared_benefit_rollback_splits_federal_and_state():
    """Repealing ACA expansion cuts federal benefit spending 9x the state cut
    (90% vs 10% FMAP). Reduced spending is a positive fiscal impact, and
    because Medicaid is fully captured by the shared-funding aggregates the
    residual is zero."""
    result = _budgetary_impact_from_deltas(
        {
            # Federal share of Medicaid cost drops $90B, state share $10B.
            "federal_benefit_cost": -90e9,
            "state_benefit_cost": -10e9,
            # household_benefits stays 0: Medicaid/CHIP/MSP are excluded from
            # household_benefits by default, so a health reform does not move
            # it. The cost drop is captured only by the cost aggregates, which
            # calculate_budgetary_impact adds into total.
        }
    )

    # Federal "impact" = -(-90B) = +90B (government saves money).
    assert result.federal == 90e9
    assert result.state == 10e9
    assert result.unattributed == 0
    # total = 0 - 0 - (-90B) - (-10B) = +100B, fully split into fed/state.
    assert result.total == 100e9


def test_health_inclusive_config_avoids_double_count():
    """With gov.simulation.include_health_benefits_in_net_income true,
    household_benefits already carries Medicaid/CHIP/MSP, so the cost
    aggregates must not be subtracted from total a second time."""
    result = _budgetary_impact_from_deltas(
        {
            "federal_benefit_cost": -90e9,
            "state_benefit_cost": -10e9,
            # household_benefits carries the full $100B cut because the
            # parameter folds the health programs into it.
            "household_benefits": -100e9,
        },
        include_health_benefits=True,
    )

    assert result.federal == 90e9
    assert result.state == 10e9
    assert result.unattributed == 0
    # total = 0 - (-100B), with no extra cost subtraction.
    assert result.total == 100e9


def test_unattributed_program_surfaces_in_residual_not_zero():
    """An SSI reform must not silently read as total ~= 0.

    SSI is 100% federal but is not in ``federal_benefit_cost``, so ``federal``
    and ``state`` stay zero. Because ``total`` is measured from
    ``household_benefits`` (which does include SSI), the impact appears in
    ``total`` and flows entirely into ``unattributed``.
    """
    result = _budgetary_impact_from_deltas(
        {
            # SSI benefits rise $30B; households receive more.
            "household_benefits": 30e9,
        }
    )

    assert result.federal == 0
    assert result.state == 0
    # Higher benefit spending = negative fiscal impact, carried by residual.
    assert result.unattributed == -30e9
    assert result.total == -30e9


def test_mixed_reform_partitions_with_nonzero_residual():
    """Federal + state tax cuts, a shared-benefit cut, and an unattributed
    (SSI) benefit increase partition into all three buckets."""
    result = _budgetary_impact_from_deltas(
        {
            "income_tax": -50e9,
            "employee_payroll_tax": -10e9,
            "state_income_tax": -20e9,
            "federal_benefit_cost": -5e9,
            "state_benefit_cost": -2e9,
            # household_tax falls by the three tax cuts: 50 + 10 + 20.
            "household_tax": -80e9,
            # household_benefits carries only the $8B SSI rise: the $7B
            # shared health-program cut is excluded from household_benefits
            # by default and enters total via the cost aggregates.
            "household_benefits": 8e9,
        }
    )

    # Federal = -50 + -10 - (-5) = -55.
    assert result.federal == -55e9
    # State = -20 - (-2) = -18.
    assert result.state == -18e9
    # Total = -80 - 8 - (-5 + -2) = -81.
    assert result.total == -81e9
    # Residual = -81 - (-55) - (-18) = -8, i.e. the $8B SSI spending rise.
    assert result.unattributed == -8e9


def test_federal_employer_payroll_taxes_count_in_total_and_federal():
    """A federal employer payroll tax rise passed on to workers as lower pay.

    Income tax and employee payroll tax fall with the pay, and
    ``household_tax`` falls with them, while the three federal employer taxes
    rise by more. Those are federal taxes outside ``household_tax``, so their
    change counts in ``total`` and in ``federal`` and leaves ``unattributed``
    as it was. State employer payroll tax, and ``employer_payroll_tax``, which
    adds state and local employer taxes to the federal ones, are not read.
    """
    result = _budgetary_impact_from_deltas(
        {
            "employer_social_security_tax": 10e9,
            "employer_medicare_tax": 2e9,
            "employer_federal_unemployment_tax": 1e9,
            # Not counted: reading either would count a tax twice or count
            # a state tax as federal.
            "employer_state_payroll_tax": 4e9,
            "employer_payroll_tax": 17e9,
            "income_tax": -3e9,
            "employee_payroll_tax": -1e9,
            "state_income_tax": -0.5e9,
            # household_tax falls by the three household taxes: 3 + 1 + 0.5.
            "household_tax": -4.5e9,
        }
    )

    # Federal = -3 + -1 + (10 + 2 + 1) = 9.
    assert result.federal == 9e9
    # State = -0.5, with no employer tax in it.
    assert result.state == -0.5e9
    # Total = -4.5 + (10 + 2 + 1) = 8.5.
    assert result.total == 8.5e9
    # Residual = 8.5 - 9 - (-0.5) = 0, as it is without the employer taxes.
    assert result.unattributed == 0


def test_zero_reform_gives_zero_impact():
    result = _budgetary_impact_from_deltas({})

    assert result.federal == 0
    assert result.state == 0
    assert result.unattributed == 0
    assert result.total == 0


def test_total_is_always_the_sum_of_parts():
    """The computed ``total`` field is federal + state + unattributed."""
    result = BudgetaryImpact(federal=12.0, state=3.0, unattributed=-5.0)
    assert result.total == 10.0
    # JSON round-trip keeps the invariant.
    restored = BudgetaryImpact.model_validate_json(result.model_dump_json())
    assert restored.total == result.total


# ---------------------------------------------------------------------------
# Integration tests: real variable-name resolution against policyengine-us.
# ---------------------------------------------------------------------------


def _microdf(data: dict, weights: str) -> MicroDataFrame:
    return MicroDataFrame(pd.DataFrame(data), weights=weights)


def _us_output_simulation(
    tmp_path, simulation_id: str, tables: dict[str, dict]
) -> Simulation:
    """Return a US output simulation holding ``tables``, which map each US
    entity to its columns, its ID and weight columns included."""
    dataset = PolicyEngineUSDataset(
        id=simulation_id,
        name=f"{simulation_id} output",
        description="Mocked US output dataset for budgetary impact",
        filepath=str(tmp_path / f"{simulation_id}.h5"),
        year=YEAR,
        is_output_dataset=True,
        data=USYearData(
            **{
                entity: _microdf(columns, f"{entity}_weight")
                for entity, columns in tables.items()
            }
        ),
    )
    return Simulation(
        id=simulation_id,
        dataset=dataset,
        tax_benefit_model_version=us_latest,
        output_dataset=dataset,
    )


def _make_us_output_simulation(
    tmp_path,
    simulation_id: str,
    *,
    income_tax: float = 0.0,
    employee_payroll_tax: float = 0.0,
    state_income_tax: float = 0.0,
    federal_benefit_cost: float = 0.0,
    state_benefit_cost: float = 0.0,
    household_tax: float = 0.0,
    household_benefits: float = 0.0,
) -> Simulation:
    """Build a two-record US output simulation with the budgetary-impact
    variables materialized at their real entities.

    Mirrors the pattern in tests/test_us_program_statistics.py: all non-zero
    values sit in the first record (weight 1.0), so each weighted total equals
    the value passed in.
    """
    return _us_output_simulation(
        tmp_path,
        simulation_id,
        {
            "person": {
                "person_id": [1, 2],
                "household_id": [1, 2],
                "marital_unit_id": [1, 2],
                "family_id": [1, 2],
                "spm_unit_id": [1, 2],
                "tax_unit_id": [1, 2],
                "person_weight": [1.0, 2.0],
                "federal_benefit_cost": [federal_benefit_cost, 0.0],
                "state_benefit_cost": [state_benefit_cost, 0.0],
                # The federal employer payroll taxes are zero in every run.
                **{tax: [0.0, 0.0] for tax in FEDERAL_EMPLOYER_PAYROLL_TAXES},
            },
            "marital_unit": {
                "marital_unit_id": [1, 2],
                "marital_unit_weight": [1.0, 2.0],
            },
            "family": {
                "family_id": [1, 2],
                "family_weight": [1.0, 2.0],
            },
            "spm_unit": {
                "spm_unit_id": [1, 2],
                "spm_unit_weight": [1.0, 2.0],
            },
            "tax_unit": {
                "tax_unit_id": [1, 2],
                "tax_unit_weight": [1.0, 2.0],
                "income_tax": [income_tax, 0.0],
                "employee_payroll_tax": [employee_payroll_tax, 0.0],
                "state_income_tax": [state_income_tax, 0.0],
            },
            "household": {
                "household_id": [1, 2],
                "household_weight": [1.0, 2.0],
                "household_tax": [household_tax, 0.0],
                "household_benefits": [household_benefits, 0.0],
            },
        },
    )


def test_budgetary_impact_variables_resolve_against_model():
    """Every variable calculate_budgetary_impact reads must exist in the
    installed policyengine-us model, so a rename fails loudly here."""
    for variable in BUDGETARY_IMPACT_VARIABLES:
        assert variable in us_latest.variables_by_name, (
            f"{variable} is not defined in the installed policyengine-us model"
        )


def test_configure_budgetary_impact_variables_materializes_aggregates(tmp_path):
    """federal_benefit_cost / state_benefit_cost and the three federal
    employer payroll taxes are not in the default US output, so
    economic_impact_analysis materializes them via
    configure_budgetary_impact_variables before running. Without this wiring
    calculate_budgetary_impact would raise on real data, so guard it here.
    """
    baseline = _make_us_output_simulation(tmp_path, "baseline")
    reform = _make_us_output_simulation(tmp_path, "reform")

    configure_budgetary_impact_variables(baseline, reform)

    for simulation in (baseline, reform):
        person_extras = simulation.extra_variables["person"]
        assert "federal_benefit_cost" in person_extras
        assert "state_benefit_cost" in person_extras
        for tax in FEDERAL_EMPLOYER_PAYROLL_TAXES:
            assert tax in person_extras


def test_calculate_budgetary_impact_runs_against_real_output_simulation(tmp_path):
    """End-to-end: resolve every referenced variable against a real US model
    version and confirm the partition arithmetic on tiny output data.

    If policyengine-us renames any of the referenced variables,
    ``ChangeAggregate`` raises inside ``calculate_budgetary_impact`` and this
    test fails, rather than the reform analysis silently breaking.
    """
    baseline = _make_us_output_simulation(
        tmp_path,
        "baseline",
        income_tax=1000.0,
        employee_payroll_tax=500.0,
        state_income_tax=300.0,
        federal_benefit_cost=200.0,
        state_benefit_cost=50.0,
        household_tax=1800.0,
        household_benefits=250.0,
    )
    reform = _make_us_output_simulation(
        tmp_path,
        "reform",
        income_tax=900.0,
        employee_payroll_tax=480.0,
        state_income_tax=280.0,
        federal_benefit_cost=180.0,
        state_benefit_cost=45.0,
        household_tax=1660.0,
        household_benefits=235.0,
    )

    result = calculate_budgetary_impact(baseline, reform)

    assert isinstance(result, BudgetaryImpact)
    # federal = Δincome_tax + Δemployee_payroll_tax - Δfederal_benefit_cost
    #         = -100 + -20 - (-20) = -100
    assert result.federal == -100.0
    # state = Δstate_income_tax - Δstate_benefit_cost = -20 - (-5) = -15
    assert result.state == -15.0
    # total = Δhousehold_tax - Δhousehold_benefits - Δhealth cost
    #       = -140 - (-15) - (-20 + -5) = -100
    assert result.total == -100.0
    # unattributed = total - federal - state = -100 - (-100) - (-15) = 15
    assert result.unattributed == 15.0


# ---------------------------------------------------------------------------
# The installed model's own results for made-up households.
# ---------------------------------------------------------------------------

# A working couple with a child in California, and a retiree with a little
# pay in New York.
_HOUSEHOLDS_SITUATION = {
    "people": {
        "worker": {"age": {YEAR: 40}, "employment_income": {YEAR: 60_000.0}},
        "partner": {"age": {YEAR: 38}, "employment_income": {YEAR: 25_000.0}},
        "child": {"age": {YEAR: 6}},
        "retiree": {
            "age": {YEAR: 70},
            "social_security": {YEAR: 20_000.0},
            "employment_income": {YEAR: 5_000.0},
        },
    },
    **{
        group: {
            "family": {"members": ["worker", "partner", "child"]},
            "retiree": {"members": ["retiree"]},
        }
        for group in ("tax_units", "families", "spm_units")
    },
    "marital_units": {
        "couple": {"members": ["worker", "partner"]},
        "child": {"members": ["child"]},
        "retiree": {"members": ["retiree"]},
    },
    "households": {
        "family": {
            "members": ["worker", "partner", "child"],
            "state_code": {YEAR: "CA"},
        },
        "retiree": {"members": ["retiree"], "state_code": {YEAR: "NY"}},
    },
}

# The entity tables of the situation above, in its order, with the two
# households weighted 1 and 2. Each record carries its household's weight.
_HOUSEHOLDS_TABLES = {
    "person": {
        "person_id": [1, 2, 3, 4],
        "household_id": [1, 1, 1, 2],
        "marital_unit_id": [1, 1, 2, 3],
        "family_id": [1, 1, 1, 2],
        "spm_unit_id": [1, 1, 1, 2],
        "tax_unit_id": [1, 1, 1, 2],
        "person_weight": [1.0, 1.0, 1.0, 2.0],
    },
    "marital_unit": {
        "marital_unit_id": [1, 2, 3],
        "marital_unit_weight": [1.0, 1.0, 2.0],
    },
    **{
        entity: {f"{entity}_id": [1, 2], f"{entity}_weight": [1.0, 2.0]}
        for entity in ("family", "spm_unit", "tax_unit", "household")
    },
}


def _entity_of(variable: str) -> str:
    return us_latest.variables_by_name[variable].entity


def _model_results(raised_rate: str | None = None) -> dict[str, list[float]]:
    """Return the installed model's values of each variable the budgetary
    impact reads, for the made-up households.

    ``raised_rate`` names a rate parameter to raise by 0.01 in ``YEAR``;
    without it, current law applies.
    """
    reform = None
    if raised_rate is not None:
        current_law = policyengine_us.Simulation(situation=_HOUSEHOLDS_SITUATION)
        rate = current_law.tax_benefit_system.parameters.get_child(raised_rate)
        reform = {
            raised_rate: {f"{YEAR}-01-01.{YEAR}-12-31": rate(f"{YEAR}-01-01") + 0.01}
        }
    model = policyengine_us.Simulation(situation=_HOUSEHOLDS_SITUATION, reform=reform)
    return {
        variable: [float(value) for value in model.calculate(variable, YEAR)]
        for variable in BUDGETARY_IMPACT_VARIABLES
    }


def _model_output_simulation(
    tmp_path, simulation_id: str, results: dict[str, list[float]]
) -> Simulation:
    """Return an output simulation holding ``results`` at their entities."""
    tables = {entity: dict(columns) for entity, columns in _HOUSEHOLDS_TABLES.items()}
    for variable, values in results.items():
        tables[_entity_of(variable)][variable] = values
    return _us_output_simulation(tmp_path, simulation_id, tables)


def _weighted_change(baseline: Simulation, reform: Simulation, variable: str) -> float:
    entity = _entity_of(variable)
    before, after = (
        simulation.output_dataset.data.entity_data[entity][variable]
        for simulation in (baseline, reform)
    )
    return float((after - before).sum())


def test_employer_social_security_rate_rise_counts_in_total_and_federal(tmp_path):
    """A 1-point rise in the employer Social Security rate raises employer
    tax, which ``household_tax`` leaves out. ``total`` and ``federal`` each
    count its change; ``state`` and ``unattributed`` are what they are when
    the employer taxes don't change. The comparison holds whether or not the
    installed model passes the employer tax on to wages, which changes the
    other taxes too.
    """
    baseline_results = _model_results()
    reform_results = _model_results("gov.irs.payroll.social_security.rate.employer")
    baseline = _model_output_simulation(tmp_path, "baseline", baseline_results)
    reform = _model_output_simulation(tmp_path, "reform", reform_results)
    # The reform's results with each employer tax as it is under current law.
    reform_without_employer_taxes = _model_output_simulation(
        tmp_path,
        "reform_without_employer_taxes",
        {
            **reform_results,
            **{tax: baseline_results[tax] for tax in FEDERAL_EMPLOYER_PAYROLL_TAXES},
        },
    )
    employer_tax_change = sum(
        _weighted_change(baseline, reform, tax)
        for tax in FEDERAL_EMPLOYER_PAYROLL_TAXES
    )
    assert _weighted_change(baseline, reform, "employer_social_security_tax") > 0
    assert employer_tax_change > 0

    result = calculate_budgetary_impact(baseline, reform)
    without_employer_taxes = calculate_budgetary_impact(
        baseline, reform_without_employer_taxes
    )

    assert result.total == pytest.approx(
        without_employer_taxes.total + employer_tax_change, abs=0.01
    )
    assert result.federal == pytest.approx(
        without_employer_taxes.federal + employer_tax_change, abs=0.01
    )
    assert result.state == pytest.approx(without_employer_taxes.state, abs=0.01)
    assert result.unattributed == pytest.approx(
        without_employer_taxes.unattributed, abs=0.01
    )


def test_reform_changing_no_employer_tax_keeps_the_earlier_figure(tmp_path):
    """A 1-point rise in the employee Social Security rate changes no employer
    tax, so the figure is the one calculated before employer taxes counted:
    the changes in household taxes and benefits and in health-program cost.
    """
    baseline = _model_output_simulation(tmp_path, "baseline", _model_results())
    reform = _model_output_simulation(
        tmp_path,
        "reform",
        _model_results("gov.irs.payroll.social_security.rate.employee"),
    )

    def change(variable: str) -> float:
        return _weighted_change(baseline, reform, variable)

    for tax in FEDERAL_EMPLOYER_PAYROLL_TAXES:
        assert change(tax) == 0
    assert change("employee_payroll_tax") > 0
    health_cost_change = (
        0.0
        if _include_health_benefits_in_net_income(baseline)
        else change("federal_benefit_cost") + change("state_benefit_cost")
    )

    result = calculate_budgetary_impact(baseline, reform)

    assert result.total == pytest.approx(
        change("household_tax") - change("household_benefits") - health_cost_change,
        abs=0.01,
    )
    assert result.federal == pytest.approx(
        change("income_tax")
        + change("employee_payroll_tax")
        - change("federal_benefit_cost"),
        abs=0.01,
    )
    assert result.state == pytest.approx(
        change("state_income_tax") - change("state_benefit_cost"), abs=0.01
    )
