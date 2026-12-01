"""Properties of the survey-weighted Gini coefficient."""

import numpy as np
import pytest
from hypothesis import given
from hypothesis import strategies as st

from policyengine.outputs.inequality import _gini

INCOMES = st.floats(min_value=0, max_value=10_000, allow_subnormal=False)
WEIGHTS = st.floats(min_value=0.125, max_value=32)


@st.composite
def weighted_incomes(draw, incomes=INCOMES, weights=WEIGHTS):
    rows = draw(st.lists(st.tuples(incomes, weights), min_size=1, max_size=16))
    values, row_weights = zip(*rows)
    return np.array(values, dtype=float), np.array(row_weights)


@given(weighted_incomes(weights=st.integers(min_value=1, max_value=10)))
def test_gini_integer_weights_match_unit_weight_copies(sample):
    values, weights = sample
    replicated = np.repeat(values, weights)

    assert _gini(values, weights) == pytest.approx(
        _gini(replicated, np.ones_like(replicated)), abs=1e-12, rel=0
    )


@given(weighted_incomes(), st.floats(min_value=0.125, max_value=0.875))
def test_gini_is_invariant_to_splitting_a_weight(sample, fraction):
    values, weights = sample
    first_weight = weights[0] * fraction
    split_values = np.insert(values, 0, values[0])
    split_weights = np.insert(weights, 0, first_weight)
    split_weights[1] -= first_weight

    assert _gini(split_values, split_weights) == pytest.approx(
        _gini(values, weights), abs=1e-12, rel=0
    )


@given(
    weighted_incomes(
        incomes=st.integers(min_value=0, max_value=10_000),
        weights=st.integers(min_value=1, max_value=32),
    )
)
def test_gini_is_in_range(sample):
    # Small integers avoid estimator-dependent roundoff at exactly zero.
    assert 0 <= _gini(*sample) < 1


@pytest.mark.parametrize("scale_income", [True, False], ids=["income", "weight"])
@given(weighted_incomes(), st.floats(min_value=0.125, max_value=32))
def test_gini_is_scale_invariant(scale_income, sample, factor):
    values, weights = sample
    scaled = (values * factor, weights) if scale_income else (values, weights * factor)

    assert _gini(*scaled) == pytest.approx(_gini(values, weights), abs=1e-12, rel=0)


@given(weighted_incomes(), st.data())
def test_gini_is_row_order_invariant(sample, data):
    values, weights = sample
    order = data.draw(st.permutations(range(len(values))))
    indices = np.array(order)

    assert _gini(values[indices], weights[indices]) == pytest.approx(
        _gini(values, weights), abs=1e-12, rel=0
    )


@given(INCOMES, st.lists(WEIGHTS, min_size=1, max_size=16))
def test_gini_is_zero_for_equal_incomes(income, weights):
    assert _gini(np.full(len(weights), income), np.array(weights)) == pytest.approx(
        0, abs=1e-12, rel=0
    )


@given(WEIGHTS, WEIGHTS)
def test_gini_equals_zero_income_population_share(zero_weight, positive_weight):
    weights = np.array([zero_weight, positive_weight])
    expected = zero_weight / weights.sum()

    assert _gini(np.array([0.0, 1.0]), weights) == pytest.approx(
        expected, abs=1e-12, rel=0
    )


def test_gini_handles_income_gaps_larger_than_integer_dtype():
    values = np.array([-10_000, 25_000, 25_000], dtype=np.int16)

    assert _gini(values, np.ones(3)) == pytest.approx(7 / 12)


def test_gini_with_multiple_weighted_income_gaps():
    values = np.array([0.0, 1.0, 10.0])
    weights = np.array([5.0, 3.0, 2.0])

    assert _gini(values, weights) == pytest.approx(169 / 230)
