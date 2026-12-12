"""Exercise Inequality.run on synthetic household tables without a country model."""

from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from microdf import MicroDataFrame

from policyengine.core import Simulation
from policyengine.outputs.inequality import Inequality


def _run(households, **options):
    simulation = Simulation.model_construct(
        output_dataset=SimpleNamespace(data=SimpleNamespace(household=households)),
        tax_benefit_model_version=SimpleNamespace(
            get_variable=lambda name: SimpleNamespace(entity="household")
        ),
    )
    result = Inequality(simulation=simulation, income_variable="income", **options)
    result.run()
    return result


@pytest.mark.parametrize("dtype", [np.int64, np.uint64])
def test_run_preserves_adjacent_integers_after_filtering(dtype):
    n = 2**53
    households = MicroDataFrame(
        pd.DataFrame(
            {
                "income": np.array([n + 1, 0, n], dtype=dtype),
                "household_weight": [1.0, 50.0, 3.0],
                "include": [1, 0, 1],
            }
        ),
        weights="household_weight",
    )
    result = _run(households, filter_variable="include", filter_variable_eq=1)

    # One unit of income separates the two rows. Shares still rank the
    # float64 tie in input order, with the lighter household first.
    assert result.gini == pytest.approx(3 / (4 * (4 * n + 1)), rel=1e-15, abs=0)
    assert result.top_10_share == result.top_1_share == 0.75
    assert result.bottom_50_share == 0.25


def test_run_keeps_nullable_unsigned_incomes_and_drops_missing_rows():
    n = 2**64 - 2
    households = pd.DataFrame(
        {
            "income": pd.array([n, None, 0, n + 1], dtype="UInt64"),
            "household_weight": pd.array([1, 1, None, 1], dtype="Int64"),
        }
    )
    assert _run(households).gini == pytest.approx(
        1 / (2 * (2 * n + 1)), rel=1e-15, abs=0
    )


def test_run_preserves_integer_weights_when_signed_incomes_nearly_cancel():
    n = 2**53
    households = pd.DataFrame({"income": [-1.0, 1.0], "household_weight": [n, n + 1]})
    assert _run(households).gini == pytest.approx(
        2 * n * (n + 1) / (2 * n + 1), rel=1e-15
    )


def test_run_uses_incomes_as_supplied_after_float_rounding():
    incomes = np.array([2**53, 2**53 + 1], dtype=np.float64)
    assert _run(pd.DataFrame({"income": incomes})).gini == 0.0


def test_run_applies_equivalization_and_weight_multiplier_before_gini():
    households = pd.DataFrame(
        {"income": [10, 60, 50], "household_weight": [2, 1, 5], "size": [1, 4, 0]}
    )
    result = _run(
        households,
        equivalization_variable="size",
        equivalization_power=0.5,
        weight_multiplier_variable="size",
    )
    # The two valid households have incomes 10 and 30 and weights 2 and 4.
    assert result.gini == pytest.approx(160 / (6 * 140))
    assert result.top_10_share == result.top_1_share == 120 / 140
    assert result.bottom_50_share == 20 / 140
