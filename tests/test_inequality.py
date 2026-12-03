"""Tests for inequality analysis output type."""

import os
import tempfile
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from microdf import MicroDataFrame

from policyengine.core import Simulation
from policyengine.outputs.inequality import (
    UK_INEQUALITY_INCOME_VARIABLE,
    US_INEQUALITY_INCOME_VARIABLE,
    Inequality,
    USInequalityPreset,
    _gini,
    _weighted_income_total,
    calculate_uk_inequality,
    calculate_us_inequality,
)
from policyengine.tax_benefit_models.uk import (
    PolicyEngineUKDataset,
    UKYearData,
    uk_latest,
)


class _FakeOutputData(SimpleNamespace):
    def map_to_entity(self, source_entity, target_entity, columns):
        raise AssertionError("Unexpected map_to_entity() call in household-level test")


class _FakeTaxBenefitModelVersion:
    def get_variable(self, name):
        return SimpleNamespace(entity="household", name=name)


def _make_household_simulation(household_df: pd.DataFrame) -> Simulation:
    output_dataset = SimpleNamespace(data=_FakeOutputData(household=household_df))
    return Simulation.model_construct(
        output_dataset=output_dataset,
        tax_benefit_model_version=_FakeTaxBenefitModelVersion(),
    )


def test_uk_inequality_gini_is_zero_when_weighted_incomes_cancel():
    households = pd.DataFrame(
        {
            UK_INEQUALITY_INCOME_VARIABLE: [-11, 0, 0, 0, 0, 0, 4, 7],
            "household_weight": [0.01] * 8,
        }
    )

    assert calculate_uk_inequality(_make_household_simulation(households)).gini == 0.0


def test_uk_inequality_gini_preserves_a_subnormal_weighted_income_total():
    smallest_subnormal = 2.0**-1074
    income = 2.0**-1020
    small_weight = 2.0**-56
    values = np.array(
        [
            -income,
            income,
            2 * income - 8 * smallest_subnormal,
            2 * income + 8 * smallest_subnormal,
        ]
    )
    weights = np.array([1.0, 1.0, small_weight, small_weight])
    households = pd.DataFrame(
        {UK_INEQUALITY_INCOME_VARIABLE: values, "household_weight": weights}
    )

    assert _weighted_income_total(values, weights) == smallest_subnormal
    assert calculate_uk_inequality(_make_household_simulation(households)).gini == 2**54


@pytest.mark.parametrize(
    ("unit_incomes", "weights", "expected"),
    [([-1.0, 1.0], [0.25, 0.5], 4 / 3), ([0.0, 1.0], [2.0, 2.0], 0.5)],
    ids=["income-gap", "weighted-income"],
)
def test_uk_inequality_gini_with_income_sentinels(unit_incomes, weights, expected):
    households = pd.DataFrame(
        {
            "custom_income": np.array(unit_incomes) * np.finfo(np.float64).max,
            "household_weight": weights,
        }
    )

    # Income shares still use the original weighted-income products.
    with np.errstate(over="ignore", invalid="ignore"):
        result = calculate_uk_inequality(
            _make_household_simulation(households), income_variable="custom_income"
        )

    assert result.gini == pytest.approx(expected, rel=1e-15, abs=0)


def test_gini_perfect_equality():
    """Test Gini coefficient with perfect equality (all same income)."""
    values = np.array([100.0, 100.0, 100.0, 100.0])
    weights = np.array([1.0, 1.0, 1.0, 1.0])
    gini = _gini(values, weights)
    assert abs(gini) < 0.01  # Should be ~0


def test_gini_perfect_inequality():
    """Test Gini coefficient with extreme inequality."""
    # One person has all income, others have none
    values = np.array([0.0, 0.0, 0.0, 1000.0])
    weights = np.array([1.0, 1.0, 1.0, 1.0])
    gini = _gini(values, weights)
    assert gini > 0.7  # Should be high


def test_gini_moderate_inequality():
    """Test Gini coefficient with moderate inequality."""
    values = np.array([10.0, 20.0, 30.0, 40.0])
    weights = np.array([1.0, 1.0, 1.0, 1.0])
    gini = _gini(values, weights)
    # Moderate inequality should be between 0.1 and 0.4
    assert 0.1 < gini < 0.4


def test_gini_weighted():
    """Test Gini coefficient with different weights."""
    values = np.array([100.0, 200.0])
    weights = np.array([3.0, 1.0])  # 3 people with 100, 1 with 200
    gini = _gini(values, weights)
    # Should reflect that 75% have lower income
    assert 0.05 < gini < 0.3


def test_inequality_basic():
    """Test basic inequality calculation."""
    person_df = MicroDataFrame(
        pd.DataFrame(
            {
                "person_id": [0, 1, 2, 3],
                "benunit_id": [0, 0, 1, 1],
                "household_id": [0, 0, 1, 1],
                "person_weight": [1.0, 1.0, 1.0, 1.0],
            }
        ),
        weights="person_weight",
    )

    benunit_df = MicroDataFrame(
        pd.DataFrame(
            {
                "benunit_id": [0, 1],
                "benunit_weight": [1.0, 1.0],
            }
        ),
        weights="benunit_weight",
    )

    # Two households with different incomes
    household_df = MicroDataFrame(
        pd.DataFrame(
            {
                "household_id": [0, 1],
                "household_weight": [1.0, 1.0],
                "equiv_hbai_household_net_income": [20000.0, 80000.0],
            }
        ),
        weights="household_weight",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = os.path.join(tmpdir, "test.h5")

        dataset = PolicyEngineUKDataset(
            name="Test",
            description="Test dataset",
            filepath=filepath,
            year=2024,
            data=UKYearData(
                person=person_df, benunit=benunit_df, household=household_df
            ),
        )

        simulation = Simulation(
            dataset=dataset,
            tax_benefit_model_version=uk_latest,
            output_dataset=dataset,
        )

        inequality = Inequality(
            simulation=simulation,
            income_variable="equiv_hbai_household_net_income",
            entity="household",
        )
        inequality.run()

        # Check Gini is calculated
        assert inequality.gini is not None
        assert 0 <= inequality.gini <= 1

        # Check income shares are calculated
        assert inequality.top_10_share is not None
        assert inequality.top_1_share is not None
        assert inequality.bottom_50_share is not None

        # With 2 households of equal weight, one with 20k and one with 80k:
        # Top 50% (1 hh) has 80k, bottom 50% (1 hh) has 20k
        # Total = 100k, so bottom 50% share = 20%
        assert abs(inequality.bottom_50_share - 0.2) < 0.01


def test_inequality_income_shares():
    """Test income share calculations with more households."""
    person_df = MicroDataFrame(
        pd.DataFrame(
            {
                "person_id": list(range(10)),
                "benunit_id": list(range(10)),
                "household_id": list(range(10)),
                "person_weight": [1.0] * 10,
            }
        ),
        weights="person_weight",
    )

    benunit_df = MicroDataFrame(
        pd.DataFrame(
            {
                "benunit_id": list(range(10)),
                "benunit_weight": [1.0] * 10,
            }
        ),
        weights="benunit_weight",
    )

    # 10 households with incomes 10k, 20k, ..., 100k
    household_df = MicroDataFrame(
        pd.DataFrame(
            {
                "household_id": list(range(10)),
                "household_weight": [1.0] * 10,
                "equiv_hbai_household_net_income": [
                    10000.0,
                    20000.0,
                    30000.0,
                    40000.0,
                    50000.0,
                    60000.0,
                    70000.0,
                    80000.0,
                    90000.0,
                    100000.0,
                ],
            }
        ),
        weights="household_weight",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = os.path.join(tmpdir, "test.h5")

        dataset = PolicyEngineUKDataset(
            name="Test",
            description="Test dataset",
            filepath=filepath,
            year=2024,
            data=UKYearData(
                person=person_df, benunit=benunit_df, household=household_df
            ),
        )

        simulation = Simulation(
            dataset=dataset,
            tax_benefit_model_version=uk_latest,
            output_dataset=dataset,
        )

        inequality = Inequality(
            simulation=simulation,
            income_variable="equiv_hbai_household_net_income",
            entity="household",
        )
        inequality.run()

        # Total income = 550k
        # Top 10% (1 hh with 100k) = 100k/550k = 18.2%
        assert abs(inequality.top_10_share - 100000 / 550000) < 0.02

        # Bottom 50% (5 hh with 10k-50k) = 150k/550k = 27.3%
        assert abs(inequality.bottom_50_share - 150000 / 550000) < 0.02


def test_inequality_variable_defaults():
    """Test default income variables for UK and US."""
    assert UK_INEQUALITY_INCOME_VARIABLE == "equiv_hbai_household_net_income"
    assert US_INEQUALITY_INCOME_VARIABLE == "household_net_income"


def test_inequality_supports_weight_multiplier_and_equivalization():
    """Test custom person-weighting and square-root equivalization."""
    simulation = _make_household_simulation(
        pd.DataFrame(
            {
                "household_weight": [2.0, 1.0],
                "household_net_income": [60_000.0, 120_000.0],
                "household_count_people": [1.0, 4.0],
            }
        )
    )

    inequality = Inequality(
        simulation=simulation,
        income_variable="household_net_income",
        entity="household",
        weight_multiplier_variable="household_count_people",
        equivalization_variable="household_count_people",
        equivalization_power=0.5,
    )
    inequality.run()

    adjusted_values = np.array([60_000.0, 60_000.0])
    adjusted_weights = np.array([2.0, 4.0])

    assert inequality.gini == pytest.approx(_gini(adjusted_values, adjusted_weights))


def test_calculate_us_inequality_cbo_comparable_preset_is_optional():
    """Test the optional US preset without changing default behaviour."""
    simulation = _make_household_simulation(
        pd.DataFrame(
            {
                "household_weight": [1.0, 1.0],
                "household_market_income": [50_000.0, 100_000.0],
                "household_net_income": [40_000.0, 80_000.0],
                "household_count_people": [1.0, 4.0],
            }
        )
    )

    standard = calculate_us_inequality(
        simulation, income_variable="household_market_income"
    )
    cbo_comparable = calculate_us_inequality(
        simulation,
        income_variable="household_market_income",
        preset=USInequalityPreset.CBO_COMPARABLE,
    )

    assert standard.gini == pytest.approx(
        _gini(np.array([50_000.0, 100_000.0]), np.array([1.0, 1.0]))
    )
    assert cbo_comparable.gini == pytest.approx(0.0)
    assert cbo_comparable.gini < standard.gini


def test_calculate_us_inequality_rejects_unknown_preset():
    """Test validation of preset names."""
    simulation = _make_household_simulation(
        pd.DataFrame(
            {
                "household_weight": [1.0],
                "household_net_income": [10_000.0],
                "household_count_people": [1.0],
            }
        )
    )

    with pytest.raises(ValueError, match="not_a_preset"):
        calculate_us_inequality(simulation, preset="not_a_preset")


def test_inequality_weighted():
    """Test inequality with weighted households."""
    person_df = MicroDataFrame(
        pd.DataFrame(
            {
                "person_id": [0, 1],
                "benunit_id": [0, 1],
                "household_id": [0, 1],
                "person_weight": [1.0, 1.0],
            }
        ),
        weights="person_weight",
    )

    benunit_df = MicroDataFrame(
        pd.DataFrame(
            {
                "benunit_id": [0, 1],
                "benunit_weight": [1.0, 1.0],
            }
        ),
        weights="benunit_weight",
    )

    # Two households: one with weight 9 (30k), one with weight 1 (100k)
    household_df = MicroDataFrame(
        pd.DataFrame(
            {
                "household_id": [0, 1],
                "household_weight": [9.0, 1.0],
                "equiv_hbai_household_net_income": [30000.0, 100000.0],
            }
        ),
        weights="household_weight",
    )

    with tempfile.TemporaryDirectory() as tmpdir:
        filepath = os.path.join(tmpdir, "test.h5")

        dataset = PolicyEngineUKDataset(
            name="Test",
            description="Test dataset",
            filepath=filepath,
            year=2024,
            data=UKYearData(
                person=person_df, benunit=benunit_df, household=household_df
            ),
        )

        simulation = Simulation(
            dataset=dataset,
            tax_benefit_model_version=uk_latest,
            output_dataset=dataset,
        )

        inequality = Inequality(
            simulation=simulation,
            income_variable="equiv_hbai_household_net_income",
            entity="household",
        )
        inequality.run()

        # Total weighted income = 9*30k + 1*100k = 370k
        # 90% of weight (9 hh) has 270k = 73% of income
        # So top 10% (1 hh with weight 1) has 100k/370k = 27%
        assert abs(inequality.top_10_share - 100000 / 370000) < 0.02


def _run_household_inequality(incomes, weights) -> Inequality:
    """Run the inequality output on households with these incomes and weights."""
    simulation = _make_household_simulation(
        pd.DataFrame({"household_weight": weights, "household_net_income": incomes})
    )
    inequality = Inequality(
        simulation=simulation,
        income_variable="household_net_income",
        entity="household",
    )
    inequality.run()
    return inequality


# Households for the top-share test below. One poorer household holds 70 of
# the 110 units of weight. Twenty copies of one richer household share an
# income: ten copies have weight 1 and ten have weight 3. The top 10% cutoff
# (cumulative weight above 99) and the top 1% cutoff (above 108.9) both fall
# among the copies, so which copies count towards the top shares depends on
# the order the copies are ranked in. numpy's default sort leaves a few equal
# values in row order on some CPUs, so there are enough copies for it to
# reorder them.
POORER_HOUSEHOLD_INCOME = 10_000.0
POORER_HOUSEHOLD_WEIGHT = 70.0
COPIED_HOUSEHOLD_INCOME = 50_000.0
LIGHT_COPY_WEIGHTS = [1.0] * 10
HEAVY_COPY_WEIGHTS = [3.0] * 10
TOTAL_WEIGHTED_INCOME = 10_000.0 * 70 + 50_000.0 * (10 * 1 + 10 * 3)


@pytest.mark.parametrize(
    ("copy_weights", "copy_weight_in_top_10", "copy_weight_in_top_1"),
    [
        # Cumulative weight after each copy: 71, ..., 80, then 83, 86, ...,
        # 110. Above 99: the last four heavy copies. Above 108.9: the last one.
        pytest.param(
            LIGHT_COPY_WEIGHTS + HEAVY_COPY_WEIGHTS, 12.0, 3.0, id="light_copies_first"
        ),
        # Cumulative weight after each copy: 73, 76, ..., 100, then 101, ...,
        # 110. Above 99: the last heavy copy and all ten light copies. Above
        # 108.9: the last two light copies.
        pytest.param(
            HEAVY_COPY_WEIGHTS + LIGHT_COPY_WEIGHTS, 13.0, 2.0, id="heavy_copies_first"
        ),
    ],
)
def test_top_income_shares_rank_tied_households_in_row_order(
    copy_weights, copy_weight_in_top_10, copy_weight_in_top_1
):
    """Households with equal incomes are ranked in the order of their rows.

    numpy's default sort orders equal values differently on different CPUs, so
    with it the same rows could give different top shares on different hosts.
    """
    inequality = _run_household_inequality(
        incomes=[POORER_HOUSEHOLD_INCOME]
        + [COPIED_HOUSEHOLD_INCOME] * len(copy_weights),
        weights=[POORER_HOUSEHOLD_WEIGHT] + copy_weights,
    )

    assert inequality.top_10_share == pytest.approx(
        COPIED_HOUSEHOLD_INCOME * copy_weight_in_top_10 / TOTAL_WEIGHTED_INCOME
    )
    assert inequality.top_1_share == pytest.approx(
        COPIED_HOUSEHOLD_INCOME * copy_weight_in_top_1 / TOTAL_WEIGHTED_INCOME
    )


def test_gini_ranks_tied_incomes_in_row_order():
    """The Gini depends only on the rows listed by income, ties in row order.

    The Gini is summed in floating point, so the order of tied incomes changes
    its last bits. Ranking ties in row order gives the same Gini for these rows
    as for the same rows already listed by income, exactly.
    """
    # Twenty households at each of three incomes, listed in blocks of 20,000,
    # 30,000 and 10,000, with weights 0.1, 0.2, ..., 6.0 in row order.
    incomes = np.repeat([20_000.0, 30_000.0, 10_000.0], 20)
    weights = 0.1 * np.arange(1, len(incomes) + 1)
    # Python's sorted() is stable: it lists the rows by income and keeps
    # households with equal incomes in their original order.
    rows_by_income = sorted(range(len(incomes)), key=lambda row: incomes[row])

    assert _gini(incomes, weights) == _gini(
        incomes[rows_by_income], weights[rows_by_income]
    )


@pytest.mark.parametrize("seed", range(10))
def test_inequality_ranks_tied_households_in_row_order_for_shuffled_rows(seed):
    """Shuffled rows give the results of the same rows listed by income.

    Each case lists 200 households, with random weights, at eight possible
    incomes in a random order, so the top 10%, top 1% and bottom 50% cutoffs
    fall among households with equal incomes. Whichever unstable sort a CPU
    uses, it would have to leave the tied households of every case in row
    order to pass.
    """
    random_generator = np.random.default_rng(seed)
    incomes = random_generator.choice(10_000.0 * np.arange(1, 9), size=200)
    weights = random_generator.uniform(0.5, 5.0, size=200)
    # Python's sorted() is stable: it lists the rows by income and keeps
    # households with equal incomes in their original order.
    rows_by_income = sorted(range(len(incomes)), key=lambda row: incomes[row])

    shuffled = _run_household_inequality(incomes, weights)
    listed_by_income = _run_household_inequality(
        incomes[rows_by_income], weights[rows_by_income]
    )

    # The Gini sums only over the ranked rows, so it matches exactly. Each
    # share divides by a total summed in the rows' own order, so the shares
    # match to rounding.
    assert shuffled.gini == listed_by_income.gini
    assert shuffled.top_10_share == pytest.approx(
        listed_by_income.top_10_share, rel=1e-12
    )
    assert shuffled.top_1_share == pytest.approx(
        listed_by_income.top_1_share, rel=1e-12
    )
    assert shuffled.bottom_50_share == pytest.approx(
        listed_by_income.bottom_50_share, rel=1e-12
    )
