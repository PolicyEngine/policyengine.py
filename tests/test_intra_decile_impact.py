"""Unit tests for DecileImpact and IntraDecileImpact."""

import json
from typing import Optional
from unittest.mock import MagicMock

import numpy as np
import pandas as pd
import pytest
from microdf import MicroDataFrame

from policyengine.core import Simulation, TaxBenefitModel, TaxBenefitModelVersion
from policyengine.core.variable import Variable
from policyengine.outputs.decile_grouping import calculate_decile_groups
from policyengine.outputs.decile_impact import (
    DecileImpact,
    calculate_decile_impacts,
)
from policyengine.outputs.intra_decile_impact import (
    IntraDecileImpact,
    compute_intra_decile_impacts,
)


def _make_variable_mock(name: str, entity: str) -> MagicMock:
    """Create a mock Variable with name and entity attributes."""
    var = MagicMock()
    var.name = name
    var.entity = entity
    return var


def _make_version(variable_name: str, entity: str) -> TaxBenefitModelVersion:
    """Create a minimal TaxBenefitModelVersion with one variable."""
    model = TaxBenefitModel(id="test-model")
    version = TaxBenefitModelVersion(model=model, version="test-version")
    variable = Variable(
        id=f"test-model-{variable_name}",
        name=variable_name,
        tax_benefit_model_version=version,
        entity=entity,
    )
    version.variables = [variable]
    version.variables_by_name = {variable_name: variable}
    return version


def _make_sim(
    household_data: dict,
    variables: Optional[list] = None,
    *,
    index=None,
) -> MagicMock:
    """Create a mock Simulation with household-level data."""
    hh_df = MicroDataFrame(
        pd.DataFrame(household_data, index=index),
        weights="household_weight",
    )
    sim = MagicMock()
    sim.output_dataset.data.household = hh_df
    sim.id = "test-sim"
    if variables is not None:
        sim.tax_benefit_model_version.variables = variables
    return sim


# ---------------------------------------------------------------------------
# IntraDecileImpact tests
# ---------------------------------------------------------------------------


def test_intra_decile_no_change():
    """When baseline == reform, all households fall in no_change category."""
    n = 100
    incomes = np.linspace(10000, 100000, n)
    baseline = _make_sim(
        {
            "household_net_income": incomes,
            "household_weight": np.ones(n),
            "household_count_people": np.full(n, 2.0),
        }
    )
    reform = _make_sim(
        {
            "household_net_income": incomes,
            "household_weight": np.ones(n),
            "household_count_people": np.full(n, 2.0),
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        entity="household",
    )

    # 11 rows: deciles 1-10 + overall (decile=0)
    assert len(results.outputs) == 11

    for r in results.outputs:
        assert r.no_change == 1.0 or abs(r.no_change - 1.0) < 1e-9
        assert r.lose_more_than_5pct == 0.0 or abs(r.lose_more_than_5pct) < 1e-9
        assert r.gain_more_than_5pct == 0.0 or abs(r.gain_more_than_5pct) < 1e-9


def test_intra_decile_all_large_gain():
    """When everyone gains >5%, all fall in gain_more_than_5pct category."""
    n = 100
    incomes = np.linspace(10000, 100000, n)
    reform_incomes = incomes * 1.10  # 10% gain
    baseline = _make_sim(
        {
            "household_net_income": incomes,
            "household_weight": np.ones(n),
            "household_count_people": np.ones(n),
        }
    )
    reform = _make_sim(
        {
            "household_net_income": reform_incomes,
            "household_weight": np.ones(n),
            "household_count_people": np.ones(n),
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        entity="household",
    )

    for r in results.outputs:
        assert r.gain_more_than_5pct == 1.0 or abs(r.gain_more_than_5pct - 1.0) < 1e-9
        assert r.no_change == 0.0 or abs(r.no_change) < 1e-9


def test_intra_decile_overall_uses_included_population_weights():
    """Overall proportions are calculated directly, not averaged by decile."""
    baseline = _make_sim(
        {
            "household_net_income": [100.0, 100.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 9.0],
            "household_income_decile": [1, 2],
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [110.0, 100.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 9.0],
            "household_income_decile": [1, 2],
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        quantiles=2,
    )

    overall = next(r for r in results.outputs if r.decile == 0)

    assert overall.gain_more_than_5pct == pytest.approx(0.1)
    assert overall.no_change == pytest.approx(0.9)
    assert overall.lose_more_than_5pct == pytest.approx(0.0)


@pytest.mark.parametrize(
    ("decile_variable", "excluded_income"),
    [(None, np.nan), ("household_income_decile", 0)],
)
def test_intra_decile_ignores_unrepresentable_weights_on_excluded_rows(
    decile_variable, excluded_income
):
    simulation = _make_sim(
        {
            "household_net_income": [excluded_income, 10, 20],
            "household_weight": [np.finfo(float).max, 1, 1],
            "household_count_people": [2, 1, 1],
            "household_income_decile": [-1, 5, 10],
        }
    )
    result = compute_intra_decile_impacts(
        baseline_simulation=simulation,
        reform_simulation=simulation,
        decile_variable=decile_variable,
        entity="household",
    )
    assert {row.decile for row in result.outputs if row.no_change == 1} == {0, 5, 10}


def test_single_intra_decile_ignores_unrepresentable_weights_in_other_groups():
    simulation = _make_sim(
        {
            "household_net_income": [10, 20],
            "household_weight": [1, np.finfo(float).max],
            "household_count_people": [1, 2],
            "household_income_decile": [1, 2],
        }
    )
    impact = IntraDecileImpact.model_construct(
        baseline_simulation=simulation,
        reform_simulation=simulation,
        decile_variable="household_income_decile",
        entity="household",
        decile=1,
        quantiles=2,
    )
    impact.run()

    assert impact.no_change == 1


@pytest.mark.parametrize(
    ("reform_incomes", "no_change", "large_gain"),
    [([10, 20], 1, 0), ([10, 40], 0.5, 0.5)],
)
def test_overall_intra_decile_proportions_with_large_finite_weights(
    reform_incomes, no_change, large_gain
):
    weights = {
        "household_weight": [np.finfo(float).max] * 2,
        "household_count_people": [1, 1],
    }
    baseline = _make_sim({"household_net_income": [10, 20], **weights})
    reform = _make_sim({"household_net_income": reform_incomes, **weights})
    with np.errstate(over="raise", invalid="raise"):
        result = compute_intra_decile_impacts(
            baseline_simulation=baseline,
            reform_simulation=reform,
            entity="household",
        )
    overall = next(row for row in result.outputs if row.decile == 0)
    assert overall.no_change == no_change
    assert overall.gain_more_than_5pct == large_gain


@pytest.mark.parametrize(
    ("weights", "gaining", "expected_share"),
    [
        ([np.finfo(float).max, 2.0**-51], [False, True], np.nextafter(0.0, 1.0)),
        (
            [np.finfo(float).max, 2.0**971, 2.0**-51, np.nextafter(0.0, 1.0)],
            [False, False, True, True],
            np.nextafter(0.0, 1.0),
        ),
        (
            [2.0**1000, 2.0**-75, np.nextafter(0.0, 1.0)],
            [False, True, True],
            np.nextafter(0.0, 1.0),
        ),
        (
            [np.finfo(float).max, np.finfo(float).max / 2, np.nextafter(0.0, 1.0)],
            [False, True, False],
            1 / 3,
        ),
    ],
    ids=["subnormal", "just-above-half-subnormal", "finite-sum-midpoint", "one-third"],
)
def test_intra_decile_large_weights_preserve_category_share(
    weights, gaining, expected_share
):
    household_data = {
        "household_weight": weights,
        "household_count_people": [1] * len(weights),
        "household_income_decile": [1] * len(weights),
    }
    result = compute_intra_decile_impacts(
        baseline_simulation=_make_sim(
            {"household_net_income": [10] * len(weights), **household_data}
        ),
        reform_simulation=_make_sim(
            {
                "household_net_income": [20 if gains else 10 for gains in gaining],
                **household_data,
            }
        ),
        decile_variable="household_income_decile",
        quantiles=1,
    )

    assert all(row.gain_more_than_5pct == expected_share for row in result.outputs)


@pytest.mark.parametrize("weight", [1.0, np.finfo(float).max])
def test_intra_decile_classifies_overflowing_finite_income_changes(weight):
    float_max = np.finfo(float).max
    household_data = {
        "household_weight": [weight, weight],
        "household_count_people": [1, 1],
        "household_income_decile": [1, 1],
    }
    baseline = _make_sim(
        {"household_net_income": [float_max, -float_max], **household_data}
    )
    reform = _make_sim(
        {"household_net_income": [-float_max, float_max], **household_data}
    )
    with np.errstate(over="raise", invalid="raise"):
        result = compute_intra_decile_impacts(
            baseline_simulation=baseline,
            reform_simulation=reform,
            decile_variable="household_income_decile",
            quantiles=1,
        )

    for row in result.outputs:
        assert row.lose_more_than_5pct == 0.5
        assert row.gain_more_than_5pct == 0.5


def test_intra_decile_rejects_unrepresentable_included_effective_weight():
    simulation = _make_sim(
        {
            "household_net_income": [10],
            "household_weight": [np.finfo(float).max],
            "household_count_people": [2],
        }
    )
    with pytest.raises(
        ValueError, match="Included effective weights must contain only finite values"
    ):
        compute_intra_decile_impacts(
            baseline_simulation=simulation,
            reform_simulation=simulation,
            entity="household",
        )


def test_intra_decile_category_boundaries_are_inclusive_on_the_upper_bound():
    baseline = _make_sim(
        {
            "household_net_income": [1000.0] * 5,
            "household_weight": [1.0] * 5,
            "household_count_people": [1.0] * 5,
            "household_income_decile": [1] * 5,
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [950.0, 999.0, 1001.0, 1050.0, 1060.0],
            "household_weight": [1.0] * 5,
            "household_count_people": [1.0] * 5,
            "household_income_decile": [1] * 5,
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        quantiles=1,
    )

    group = next(result for result in results.outputs if result.decile == 1)
    assert group.lose_more_than_5pct == pytest.approx(0.2)
    assert group.lose_less_than_5pct == pytest.approx(0.2)
    assert group.no_change == pytest.approx(0.2)
    assert group.gain_less_than_5pct == pytest.approx(0.2)
    assert group.gain_more_than_5pct == pytest.approx(0.2)


def test_intra_decile_uses_person_weights_within_each_group():
    baseline = _make_sim(
        {
            "household_net_income": [100.0, 100.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 9.0],
            "household_income_decile": [1, 1],
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [110.0, 100.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 9.0],
            "household_income_decile": [1, 1],
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        quantiles=1,
    )

    group = next(result for result in results.outputs if result.decile == 1)
    assert group.gain_more_than_5pct == pytest.approx(0.1)
    assert group.no_change == pytest.approx(0.9)
    assert sum(
        [
            group.lose_more_than_5pct,
            group.lose_less_than_5pct,
            group.no_change,
            group.gain_less_than_5pct,
            group.gain_more_than_5pct,
        ]
    ) == pytest.approx(1.0)


def test_intra_decile_percentage_change_floors_baseline_income_at_one():
    baseline = _make_sim(
        {
            "household_net_income": [0.0, -10.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_wealth_decile": [1, 1],
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [0.04, -9.96],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_wealth_decile": [1, 1],
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_wealth_decile",
        entity="household",
        quantiles=1,
    )

    group = next(result for result in results.outputs if result.decile == 1)
    assert group.gain_less_than_5pct == pytest.approx(1.0)


def test_intra_decile_empty_groups_are_null():
    baseline = _make_sim(
        {
            "household_net_income": [100.0],
            "household_weight": [1.0],
            "household_count_people": [1.0],
            "household_income_decile": [1],
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [100.0],
            "household_weight": [1.0],
            "household_count_people": [1.0],
            "household_income_decile": [1],
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        quantiles=2,
    )

    empty_group = next(result for result in results.outputs if result.decile == 2)
    assert empty_group.lose_more_than_5pct is None
    assert empty_group.lose_less_than_5pct is None
    assert empty_group.no_change is None
    assert empty_group.gain_less_than_5pct is None
    assert empty_group.gain_more_than_5pct is None

    records = results.dataframe.to_dict("records")
    empty_record = next(record for record in records if record["decile"] == 2)
    assert empty_record["no_change"] is None
    json.dumps(records, allow_nan=False)


def test_intra_decile_overall_excludes_invalid_precomputed_groups():
    baseline = _make_sim(
        {
            "household_net_income": [100.0, 100.0, 100.0, 100.0],
            "household_weight": [1.0, 99.0, 99.0, 99.0],
            "household_count_people": [1.0, 1.0, 1.0, 1.0],
            "household_income_decile": [1, -1, 0, 2],
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [110.0, 0.0, 0.0, 0.0],
            "household_weight": [1.0, 99.0, 99.0, 99.0],
            "household_count_people": [1.0, 1.0, 1.0, 1.0],
            "household_income_decile": [1, -1, 0, 2],
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        quantiles=1,
    )

    overall = next(result for result in results.outputs if result.decile == 0)
    assert overall.gain_more_than_5pct == pytest.approx(1.0)
    assert overall.lose_more_than_5pct == pytest.approx(0.0)


def test_intra_decile_overall_is_null_without_included_positive_weight():
    baseline = _make_sim(
        {
            "household_net_income": [100.0, 200.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [-1, 3],
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [110.0, 220.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [-1, 3],
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        quantiles=2,
    )

    overall = next(result for result in results.outputs if result.decile == 0)
    assert overall.lose_more_than_5pct is None
    assert overall.lose_less_than_5pct is None
    assert overall.no_change is None
    assert overall.gain_less_than_5pct is None
    assert overall.gain_more_than_5pct is None


def test_intra_decile_rejects_missing_reform_income_for_included_household():
    baseline = _make_sim(
        {
            "household_net_income": [100.0, 200.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [110.0, np.nan],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        }
    )

    with pytest.raises(ValueError):
        compute_intra_decile_impacts(
            baseline_simulation=baseline,
            reform_simulation=reform,
            income_variable="household_net_income",
            decile_variable="household_income_decile",
            entity="household",
            quantiles=1,
        )


def test_intra_decile_allows_missing_reform_income_for_excluded_household():
    baseline = _make_sim(
        {
            "household_net_income": [100.0, 200.0],
            "household_weight": [1.0, 100.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, -1],
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [110.0, np.nan],
            "household_weight": [1.0, 100.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, -1],
        }
    )

    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        quantiles=1,
    )

    overall = next(result for result in results.outputs if result.decile == 0)
    assert overall.gain_more_than_5pct == pytest.approx(1.0)


def test_intra_decile_rejects_misaligned_simulation_observations():
    baseline = _make_sim(
        {
            "household_net_income": [100.0, 200.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        },
        index=["a", "b"],
    )
    reform = _make_sim(
        {
            "household_net_income": [110.0, 220.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        },
        index=["a", "c"],
    )

    with pytest.raises(ValueError):
        compute_intra_decile_impacts(
            baseline_simulation=baseline,
            reform_simulation=reform,
            income_variable="household_net_income",
            decile_variable="household_income_decile",
            entity="household",
            quantiles=1,
        )


def test_intra_decile_with_decile_variable():
    """Using a pre-computed decile_variable groups by that variable."""
    baseline = _make_sim(
        {
            "household_net_income": [50000.0, 60000.0, 70000.0, 80000.0],
            "household_weight": [1.0, 1.0, 1.0, 1.0],
            "household_count_people": [2.0, 2.0, 2.0, 2.0],
            "household_wealth_decile": [1, 1, 2, 2],
        }
    )
    reform = _make_sim(
        {
            "household_net_income": [55000.0, 66000.0, 77000.0, 88000.0],
            "household_weight": [1.0, 1.0, 1.0, 1.0],
            "household_count_people": [2.0, 2.0, 2.0, 2.0],
            "household_wealth_decile": [1, 1, 2, 2],
        }
    )

    # Only 2 deciles present, so use quantiles=2
    results = compute_intra_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_wealth_decile",
        entity="household",
        quantiles=2,
    )

    # 3 rows: decile 1, decile 2, overall (decile=0)
    assert len(results.outputs) == 3

    decile_1 = next(r for r in results.outputs if r.decile == 1)
    decile_2 = next(r for r in results.outputs if r.decile == 2)

    # All gains are 10% → all in gain_more_than_5pct
    assert (
        decile_1.gain_more_than_5pct == 1.0
        or abs(decile_1.gain_more_than_5pct - 1.0) < 1e-9
    )
    assert (
        decile_2.gain_more_than_5pct == 1.0
        or abs(decile_2.gain_more_than_5pct - 1.0) < 1e-9
    )
    assert results.dataframe["decile"].tolist() == [1, 2, 0]
    assert (
        results.dataframe.loc[
            results.dataframe["decile"] == 1, "gain_more_than_5pct"
        ].iloc[0]
        == 1.0
    )


# ---------------------------------------------------------------------------
# DecileImpact with decile_variable tests
# ---------------------------------------------------------------------------


def test_decile_impact_with_decile_variable():
    """DecileImpact uses pre-computed grouping when decile_variable is set."""
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [40000.0, 60000.0, 80000.0, 100000.0],
            "household_weight": [1.0, 1.0, 1.0, 1.0],
            "household_wealth_decile": [1, 1, 2, 2],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [42000.0, 62000.0, 82000.0, 102000.0],
            "household_weight": [1.0, 1.0, 1.0, 1.0],
            "household_wealth_decile": [1, 1, 2, 2],
        },
        variables=variables,
    )

    di = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_wealth_decile",
        entity="household",
        decile=1,
    )
    di.run()

    # Decile 1: households with income 40k, 60k → baseline mean = 50k
    assert abs(di.baseline_mean - 50000.0) < 1e-6
    assert abs(di.reform_mean - 52000.0) < 1e-6
    assert abs(di.absolute_change - 2000.0) < 1e-6


def test_decile_impact_uses_household_weights_after_person_weighted_grouping():
    """Group statistics describe households, not people in those households."""
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [10.0, 30.0],
            "household_weight": [1.0, 3.0],
            "household_count_people": [100.0, 1.0],
            "household_income_decile": [1, 1],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [20.0, 50.0],
            "household_weight": [1.0, 3.0],
            "household_count_people": [100.0, 1.0],
            "household_income_decile": [1, 1],
        },
        variables=variables,
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        decile=1,
        quantiles=1,
    )
    impact.run()

    assert impact.baseline_mean == pytest.approx(25.0)
    assert impact.reform_mean == pytest.approx(42.5)
    assert impact.absolute_change == pytest.approx(17.5)
    assert impact.relative_change == pytest.approx(70.0)
    assert impact.count_better_off == pytest.approx(4.0)
    assert impact.count_worse_off == pytest.approx(0.0)
    assert impact.count_no_change == pytest.approx(0.0)


def test_decile_impact_counts_better_worse_and_no_change_separately():
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [10.0, 20.0, 30.0],
            "household_weight": [2.0, 3.0, 5.0],
            "household_count_people": [1.0, 1.0, 1.0],
            "household_income_decile": [1, 1, 1],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [11.0, 19.0, 30.0],
            "household_weight": [2.0, 3.0, 5.0],
            "household_count_people": [1.0, 1.0, 1.0],
            "household_income_decile": [1, 1, 1],
        },
        variables=variables,
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        decile=1,
        quantiles=1,
    )
    impact.run()

    assert impact.count_better_off == pytest.approx(2.0)
    assert impact.count_worse_off == pytest.approx(3.0)
    assert impact.count_no_change == pytest.approx(5.0)


def test_decile_impact_relative_change_is_null_for_zero_group_baseline():
    """Negative measured income remains included in a valid wealth group."""
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [-10.0, 10.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_wealth_decile": [1, 1],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [-5.0, 15.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_wealth_decile": [1, 1],
        },
        variables=variables,
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_wealth_decile",
        entity="household",
        decile=1,
        quantiles=1,
    )
    impact.run()

    assert impact.baseline_mean == pytest.approx(0.0)
    assert impact.reform_mean == pytest.approx(5.0)
    assert impact.absolute_change == pytest.approx(5.0)
    assert impact.relative_change is None
    assert impact.count_better_off == pytest.approx(2.0)


def test_decile_impact_empty_group_has_null_statistics_and_zero_counts():
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [100.0],
            "household_weight": [1.0],
            "household_count_people": [1.0],
            "household_income_decile": [1],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [110.0],
            "household_weight": [1.0],
            "household_count_people": [1.0],
            "household_income_decile": [1],
        },
        variables=variables,
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        decile=2,
        quantiles=2,
    )
    impact.run()

    assert impact.baseline_mean is None
    assert impact.reform_mean is None
    assert impact.absolute_change is None
    assert impact.relative_change is None
    assert impact.count_better_off == pytest.approx(0.0)
    assert impact.count_worse_off == pytest.approx(0.0)
    assert impact.count_no_change == pytest.approx(0.0)


def test_decile_impact_collection_nulls_are_json_safe(monkeypatch):
    version = _make_version("household_net_income", "household")
    baseline = Simulation.model_construct(
        tax_benefit_model_version=version,
        output_dataset=MagicMock(
            data=MagicMock(
                household=MicroDataFrame(
                    pd.DataFrame(
                        {
                            "household_net_income": [100.0],
                            "household_weight": [1.0],
                            "household_income_decile": [1],
                        }
                    ),
                    weights="household_weight",
                )
            )
        ),
    )
    reform = Simulation.model_construct(
        tax_benefit_model_version=version,
        output_dataset=MagicMock(
            data=MagicMock(
                household=MicroDataFrame(
                    pd.DataFrame(
                        {
                            "household_net_income": [110.0],
                            "household_weight": [1.0],
                            "household_income_decile": [1],
                        }
                    ),
                    weights="household_weight",
                )
            )
        ),
    )
    monkeypatch.setattr(
        "policyengine.outputs.decile_impact.Simulation.ensure",
        lambda self: None,
    )

    results = calculate_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        quantiles=2,
    )

    records = results.dataframe.to_dict("records")
    empty_record = next(record for record in records if record["decile"] == 2)
    assert empty_record["baseline_mean"] is None
    assert empty_record["reform_mean"] is None
    assert empty_record["absolute_change"] is None
    assert empty_record["relative_change"] is None
    json.dumps(records, allow_nan=False)


def test_decile_impact_zero_weight_household_does_not_affect_results():
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [10.0, 1000.0],
            "household_weight": [1.0, 0.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [20.0, 0.0],
            "household_weight": [1.0, 0.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        },
        variables=variables,
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        decile=1,
        quantiles=1,
    )
    impact.run()

    assert impact.baseline_mean == pytest.approx(10.0)
    assert impact.reform_mean == pytest.approx(20.0)
    assert impact.absolute_change == pytest.approx(10.0)
    assert impact.relative_change == pytest.approx(100.0)
    assert impact.count_better_off == pytest.approx(1.0)
    assert impact.count_worse_off == pytest.approx(0.0)


def test_decile_impact_uses_baseline_group_membership():
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [10.0, 20.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [1000.0, -1000.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
        },
        variables=variables,
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        entity="household",
        decile=1,
        quantiles=2,
    )
    impact.run()

    assert impact.baseline_mean == pytest.approx(10.0)
    assert impact.reform_mean == pytest.approx(1000.0)


def test_decile_impact_excludes_invalid_precomputed_groups():
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [10.0, 20.0, 1000.0, 1000.0, 1000.0, 1000.0],
            "household_weight": [1.0] * 6,
            "household_count_people": [1.0] * 6,
            "household_income_decile": [1, 2, -1, 0, 3, np.nan],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [11.0, 22.0, 0.0, 0.0, 0.0, 0.0],
            "household_weight": [1.0] * 6,
            "household_count_people": [1.0] * 6,
            "household_income_decile": [1, 2, -1, 0, 3, np.nan],
        },
        variables=variables,
    )

    impacts = []
    for decile in (1, 2):
        impact = DecileImpact.model_construct(
            baseline_simulation=baseline,
            reform_simulation=reform,
            income_variable="household_net_income",
            decile_variable="household_income_decile",
            entity="household",
            decile=decile,
            quantiles=2,
        )
        impact.run()
        impacts.append(impact)

    assert impacts[0].baseline_mean == pytest.approx(10.0)
    assert impacts[0].absolute_change == pytest.approx(1.0)
    assert impacts[0].count_better_off == pytest.approx(1.0)
    assert impacts[1].baseline_mean == pytest.approx(20.0)
    assert impacts[1].absolute_change == pytest.approx(2.0)
    assert impacts[1].count_better_off == pytest.approx(1.0)


def test_decile_impact_rejects_missing_reform_income_for_included_household():
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [10.0, 20.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [11.0, np.nan],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        },
        variables=variables,
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        decile=1,
        quantiles=1,
    )

    with pytest.raises(ValueError):
        impact.run()


def test_decile_impact_allows_missing_reform_income_for_excluded_household():
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [10.0, 20.0],
            "household_weight": [1.0, 100.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, -1],
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": [11.0, np.nan],
            "household_weight": [1.0, 100.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, -1],
        },
        variables=variables,
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        decile=1,
        quantiles=1,
    )
    impact.run()

    assert impact.baseline_mean == pytest.approx(10.0)
    assert impact.reform_mean == pytest.approx(11.0)
    assert impact.absolute_change == pytest.approx(1.0)


def test_decile_impact_rejects_misaligned_simulation_observations():
    variables = [_make_variable_mock("household_net_income", "household")]
    baseline = _make_sim(
        {
            "household_net_income": [10.0, 20.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        },
        variables=variables,
        index=["a", "b"],
    )
    reform = _make_sim(
        {
            "household_net_income": [11.0, 21.0],
            "household_weight": [1.0, 1.0],
            "household_count_people": [1.0, 1.0],
            "household_income_decile": [1, 1],
        },
        variables=variables,
        index=["a", "c"],
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_income_decile",
        entity="household",
        decile=1,
        quantiles=1,
    )

    with pytest.raises(ValueError):
        impact.run()


def test_calculate_decile_impacts_with_decile_variable(monkeypatch):
    """calculate_decile_impacts passes pre-computed grouping through."""
    version = _make_version("household_net_income", "household")
    baseline = Simulation.model_construct(
        tax_benefit_model_version=version,
        output_dataset=MagicMock(
            data=MagicMock(
                household=MicroDataFrame(
                    pd.DataFrame(
                        {
                            "household_net_income": [10.0, 20.0, 100.0, 200.0],
                            "household_weight": [1.0, 1.0, 1.0, 1.0],
                            "household_wealth_decile": [2, 2, 1, 1],
                        }
                    ),
                    weights="household_weight",
                )
            )
        ),
    )
    reform = Simulation.model_construct(
        tax_benefit_model_version=version,
        output_dataset=MagicMock(
            data=MagicMock(
                household=MicroDataFrame(
                    pd.DataFrame(
                        {
                            "household_net_income": [11.0, 21.0, 110.0, 210.0],
                            "household_weight": [1.0, 1.0, 1.0, 1.0],
                            "household_wealth_decile": [2, 2, 1, 1],
                        }
                    ),
                    weights="household_weight",
                )
            )
        ),
    )

    monkeypatch.setattr(
        "policyengine.outputs.decile_impact.Simulation.ensure",
        lambda self: None,
    )

    results = calculate_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        decile_variable="household_wealth_decile",
        entity="household",
        quantiles=2,
    )

    decile_1 = next(r for r in results.outputs if r.decile == 1)
    decile_2 = next(r for r in results.outputs if r.decile == 2)

    assert decile_1.decile_variable == "household_wealth_decile"
    assert decile_1.baseline_mean == 150.0
    assert decile_1.reform_mean == 160.0
    assert decile_1.absolute_change == 10.0
    assert decile_2.baseline_mean == 15.0
    assert decile_2.absolute_change == 1.0
    assert results.dataframe["decile"].tolist() == [1, 2]
    assert results.dataframe["decile_variable"].tolist() == [
        "household_wealth_decile",
        "household_wealth_decile",
    ]


def test_decile_impact_weighted_grouping_default():
    """Without decile_variable, DecileImpact computes weighted groups."""
    n = 100
    incomes = np.linspace(10000, 100000, n)
    reform_incomes = incomes + 1000
    variables = [_make_variable_mock("household_net_income", "household")]

    baseline = _make_sim(
        {
            "household_net_income": incomes,
            "household_weight": np.ones(n),
            "household_count_people": np.ones(n),
        },
        variables=variables,
    )
    reform = _make_sim(
        {
            "household_net_income": reform_incomes,
            "household_weight": np.ones(n),
            "household_count_people": np.ones(n),
        },
        variables=variables,
    )

    di = DecileImpact.model_construct(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable="household_net_income",
        entity="household",
        decile=1,
    )
    di.run()

    # Decile 1 should be the lowest-income group
    # With uniform spacing, each decile has ~10 households
    assert di.baseline_mean is not None
    assert di.absolute_change is not None
    assert abs(di.absolute_change - 1000.0) < 1e-6


@pytest.mark.parametrize("survey_weight", [1.0, 0.3])
def test_decile_impact_household_boundary_is_invariant_to_weight_scale(survey_weight):
    simulation = _make_sim(
        {
            "household_net_income": [10.0, 20.0],
            "household_weight": [survey_weight, survey_weight],
            "household_count_people": [2, 3],
        },
        variables=[_make_variable_mock("household_net_income", "household")],
    )

    impact = DecileImpact.model_construct(
        baseline_simulation=simulation,
        reform_simulation=simulation,
        entity="household",
        decile=4,
        quantiles=10,
    )
    impact.run()

    assert impact.baseline_mean == pytest.approx(10.0)
    assert impact.count_no_change == pytest.approx(survey_weight)


def test_decile_impact_defaults_to_household_net_income():
    """DecileImpact measures household net income unless configured otherwise."""
    impact = DecileImpact.model_construct(
        baseline_simulation=MagicMock(),
        reform_simulation=MagicMock(),
        decile=1,
    )

    assert impact.income_variable == "household_net_income"


def test_calculate_decile_impacts_uses_supplied_simulations(monkeypatch):
    """The helper reuses simulations and defaults to household net income."""
    version = _make_version("household_net_income", "household")
    baseline = Simulation.model_construct(
        tax_benefit_model_version=version,
        output_dataset=MagicMock(
            data=MagicMock(
                household=MicroDataFrame(
                    pd.DataFrame(
                        {
                            "household_net_income": [
                                40000.0,
                                60000.0,
                                80000.0,
                                100000.0,
                            ],
                            "household_weight": [1.0, 1.0, 1.0, 1.0],
                            "household_count_people": [1.0, 1.0, 1.0, 1.0],
                        }
                    ),
                    weights="household_weight",
                )
            )
        ),
    )
    reform = Simulation.model_construct(
        tax_benefit_model_version=version,
        output_dataset=MagicMock(
            data=MagicMock(
                household=MicroDataFrame(
                    pd.DataFrame(
                        {
                            "household_net_income": [
                                41000.0,
                                61000.0,
                                81000.0,
                                101000.0,
                            ],
                            "household_weight": [1.0, 1.0, 1.0, 1.0],
                            "household_count_people": [1.0, 1.0, 1.0, 1.0],
                        }
                    ),
                    weights="household_weight",
                )
            )
        ),
    )
    ensure_calls = []

    def fake_ensure(self):
        ensure_calls.append(self.id)

    monkeypatch.setattr(
        "policyengine.outputs.decile_impact.Simulation.ensure",
        fake_ensure,
    )

    results = calculate_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        entity="household",
        quantiles=2,
    )

    assert len(ensure_calls) == 2
    assert len(results.outputs) == 2
    assert all(
        result.income_variable == "household_net_income" for result in results.outputs
    )
    assert all(
        abs(result.absolute_change - 1000.0) < 1e-6 for result in results.outputs
    )


def test_calculate_decile_impacts_accepts_explicit_equiv_hbai_income(monkeypatch):
    """Callers can explicitly select equivalised HBAI net income."""
    variable = "equiv_hbai_household_net_income"
    version = _make_version(variable, "household")
    baseline = Simulation.model_construct(
        tax_benefit_model_version=version,
        output_dataset=MagicMock(
            data=MagicMock(
                household=MicroDataFrame(
                    pd.DataFrame(
                        {
                            variable: [10000.0, 20000.0, 30000.0, 40000.0],
                            "household_weight": [1.0, 1.0, 1.0, 1.0],
                            "household_count_people": [1.0, 1.0, 1.0, 1.0],
                        }
                    ),
                    weights="household_weight",
                )
            )
        ),
    )
    reform = Simulation.model_construct(
        tax_benefit_model_version=version,
        output_dataset=MagicMock(
            data=MagicMock(
                household=MicroDataFrame(
                    pd.DataFrame(
                        {
                            variable: [10500.0, 20500.0, 30500.0, 40500.0],
                            "household_weight": [1.0, 1.0, 1.0, 1.0],
                            "household_count_people": [1.0, 1.0, 1.0, 1.0],
                        }
                    ),
                    weights="household_weight",
                )
            )
        ),
    )

    monkeypatch.setattr(
        "policyengine.outputs.decile_impact.Simulation.ensure",
        lambda self: None,
    )

    results = calculate_decile_impacts(
        baseline_simulation=baseline,
        reform_simulation=reform,
        income_variable=variable,
        entity="household",
        quantiles=2,
    )

    assert all(result.income_variable == variable for result in results.outputs)
    assert all(result.absolute_change == 500.0 for result in results.outputs)


def test_calculate_decile_impacts_ensures_constructed_simulations(
    uk_test_dataset, monkeypatch
):
    """calculate_decile_impacts populates outputs when constructing simulations internally."""
    household_df = pd.DataFrame(uk_test_dataset.data.household)
    household_df["household_net_income"] = [
        10000.0,
        20000.0,
        30000.0,
    ]
    household_df["household_count_people"] = [2.0, 2.0, 2.0]
    uk_test_dataset.data.household = MicroDataFrame(
        household_df,
        weights="household_weight",
    )

    ensure_calls = []

    def fake_ensure(self):
        ensure_calls.append(self.id)
        self.output_dataset = uk_test_dataset

    monkeypatch.setattr(
        "policyengine.outputs.decile_impact.Simulation.ensure",
        fake_ensure,
    )

    results = calculate_decile_impacts(
        dataset=uk_test_dataset,
        tax_benefit_model_version=_make_version(
            "household_net_income",
            "household",
        ),
        quantiles=3,
    )

    assert len(ensure_calls) == 2
    assert len(results.outputs) == 3
    assert all(
        result.income_variable == "household_net_income" for result in results.outputs
    )
    assert all(abs(result.absolute_change) < 1e-9 for result in results.outputs)


@pytest.fixture
def make_household_simulation(monkeypatch):
    version = _make_version("household_net_income", "household")
    monkeypatch.setattr(Simulation, "ensure", lambda self: None)

    def make_simulation(incomes, weights, sizes, *, groups=None):
        data = {
            "household_net_income": incomes,
            "household_weight": weights,
            "household_count_people": sizes,
        }
        if groups is not None:
            data["household_income_decile"] = groups
        return Simulation.model_construct(
            tax_benefit_model_version=version,
            output_dataset=_make_sim(data).output_dataset,
        )

    return make_simulation


@pytest.mark.parametrize(
    "compute_impacts", [calculate_decile_impacts, compute_intra_decile_impacts]
)
@pytest.mark.parametrize(
    ("baseline_incomes", "reform_incomes", "weights", "sizes", "error"),
    [
        pytest.param(
            [100, np.nan],
            [110, np.nan],
            [2, 3],
            [0, 1],
            "Finite ranking values must have a positive effective weight total",
            id="zero-household-size",
        ),
        pytest.param(
            [100, 200],
            [110, 220],
            [np.nextafter(0.0, 1.0)] * 2,
            [0.5, 0.5],
            "Effective grouping weights must have a positive total",
            id="all-household-products-underflow",
        ),
        pytest.param(
            [100, np.nan],
            [110, np.nan],
            [np.nextafter(0.0, 1.0), 3],
            [0.5, 1],
            "Finite ranking values must have a positive effective weight total",
            id="finite-ranking-household-product-underflows",
        ),
    ],
)
def test_public_decile_outputs_reject_zero_weight_on_finite_rankings(
    compute_impacts,
    make_household_simulation,
    baseline_incomes,
    reform_incomes,
    weights,
    sizes,
    error,
):
    baseline = make_household_simulation(baseline_incomes, weights, sizes)
    reform = make_household_simulation(reform_incomes, weights, sizes)

    with pytest.raises(ValueError, match=f"^{error}$"):
        compute_impacts(baseline_simulation=baseline, reform_simulation=reform)


@pytest.mark.parametrize(
    ("incomes", "weights", "expected_means"),
    [
        ([10, 20], [np.finfo(float).max] * 2, {5: 10, 10: 20}),
        ([np.finfo(float).max] * 2, [1, 1], {10: np.finfo(float).max}),
        ([0.5, 0.5], [np.nextafter(0.0, 1.0)] * 2, {10: 0.5}),
    ],
)
def test_decile_impact_means_are_scale_safe_and_json_serializable(
    make_household_simulation, incomes, weights, expected_means
):
    simulation = make_household_simulation(incomes, weights, [2, 2])
    result = calculate_decile_impacts(
        baseline_simulation=simulation, reform_simulation=simulation
    )

    records = result.dataframe.to_dict("records")
    populated = {
        record["decile"]: record
        for record in records
        if record["baseline_mean"] is not None
    }
    assert populated.keys() == expected_means.keys()
    for decile, expected_mean in expected_means.items():
        record = populated[decile]
        assert record["baseline_mean"] == expected_mean
        assert record["reform_mean"] == expected_mean
        assert record["absolute_change"] == 0
        assert record["relative_change"] == 0
    json.dumps(records, allow_nan=False)


@pytest.mark.parametrize("second_weight", [np.finfo(float).max, 1.0])
def test_decile_impact_rejects_counts_above_finite_float_range(
    make_household_simulation, second_weight
):
    simulation = make_household_simulation(
        [10, 10], [np.finfo(float).max, second_weight], [2, 2]
    )
    with pytest.raises(
        ValueError, match="^Decile 10 count_no_change exceeds the finite float range$"
    ):
        calculate_decile_impacts(
            baseline_simulation=simulation, reform_simulation=simulation
        )


def test_decile_impact_large_representable_relative_change(make_household_simulation):
    baseline = make_household_simulation([1e308], [1], [1])
    reform = make_household_simulation([5e307], [1], [1])
    result = calculate_decile_impacts(
        baseline_simulation=baseline, reform_simulation=reform, quantiles=1
    ).outputs[0]

    assert result.absolute_change == -5e307
    assert result.relative_change == -50


@pytest.mark.parametrize(
    ("baseline_income", "reform_income", "field"),
    [
        (np.finfo(float).max, -np.finfo(float).max, "absolute_change"),
        (np.finfo(float).max, -1.0, "absolute_change"),
        (1e-310, 1.0, "relative_change"),
    ],
)
def test_decile_impact_rejects_changes_above_finite_float_range(
    make_household_simulation, baseline_income, reform_income, field
):
    baseline = make_household_simulation([baseline_income], [1], [1])
    reform = make_household_simulation([reform_income], [1], [1])
    with pytest.raises(
        ValueError, match=f"^Decile 1 {field} exceeds the finite float range$"
    ):
        calculate_decile_impacts(
            baseline_simulation=baseline, reform_simulation=reform, quantiles=1
        )


def test_decile_impact_counts_extreme_income_changes(make_household_simulation):
    maximum = np.finfo(float).max
    baseline = make_household_simulation(
        [maximum, -maximum], [1, 1], [1, 1], groups=[1, 1]
    )
    reform = make_household_simulation(
        [-maximum, maximum], [1, 1], [1, 1], groups=[1, 1]
    )
    with np.errstate(over="raise"):
        result = calculate_decile_impacts(
            baseline_simulation=baseline,
            reform_simulation=reform,
            decile_variable="household_income_decile",
            quantiles=1,
        ).outputs[0]

    assert result.count_worse_off == 1
    assert result.count_better_off == 1
    assert result.count_no_change == 0


def test_decile_output_docstrings_describe_computed_group_conventions():
    grouping_docstring = " ".join(calculate_decile_groups.__doc__.split())
    impact_docstring = " ".join(calculate_decile_impacts.__doc__.split())

    for docstring in (grouping_docstring, impact_docstring):
        assert "consistent with the US income-decile convention" in docstring
        assert (
            "The UK HBAI series resets negative income to zero before ranking."
            in docstring
        )
    assert (
        "When finite rankings exist, their total effective weight must be positive."
        in grouping_docstring
    )
