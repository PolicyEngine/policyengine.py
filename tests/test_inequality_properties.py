"""Properties of the survey-weighted Gini coefficient."""

from fractions import Fraction
from itertools import combinations

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from policyengine.outputs.inequality import _gini, _weighted_income_total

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


@pytest.mark.parametrize("scale", [0.5, 1, 2, 3, 10])
def test_gini_is_zero_at_each_scale_when_weighted_incomes_cancel(scale):
    assert _gini(scale * np.array([-3, 1, 2]), np.full(3, 0.01)) == 0.0


def test_gini_is_zero_after_splitting_a_weight_when_weighted_incomes_cancel():
    assert _gini(np.array([-2, 1, 1]), np.full(3, 0.01)) == 0.0
    assert _gini(np.array([-2, 1, 1, 1]), np.array([0.01, 0.005, 0.005, 0.01])) == 0.0


def test_gini_is_zero_when_distinct_incomes_and_unequal_weights_cancel():
    assert _gini(np.array([-3.0, 1.0, 4.0]), np.array([0.01, 0.01, 0.005])) == 0.0


def test_gini_retains_weighted_income_sign_when_products_underflow():
    smallest_subnormal = 2.0**-1074
    values = np.array([-smallest_subnormal] * 4 + [smallest_subnormal])
    weights = np.array([0.5] * 4 + [0.75])

    assert _weighted_income_total(values, weights) == -smallest_subnormal
    assert _gini(values, weights) == pytest.approx(-48 / 55, rel=1e-15, abs=0)


def test_weighted_income_total_sums_exactly_when_reductions_overflow():
    largest = np.finfo(np.float64).max

    assert _weighted_income_total(np.array([-largest, 4.0, largest]), np.ones(3)) == 4.0
    assert _weighted_income_total(np.array([largest, largest]), np.ones(2)) == np.inf
    assert _weighted_income_total(np.array([-largest, -largest]), np.ones(2)) == -np.inf


def _exact_gini(values, weights):
    rows = list(zip(map(Fraction, values.tolist()), map(Fraction, weights.tolist())))
    total_weight = sum(weight for _, weight in rows)
    total_income = sum(value * weight for value, weight in rows)
    if total_weight == 0 or total_income == 0:
        return Fraction(0)

    pairwise_differences = sum(
        left_weight * right_weight * abs(left - right)
        for (left, left_weight), (right, right_weight) in combinations(rows, 2)
    )
    return pairwise_differences / (total_weight * total_income)


@pytest.mark.parametrize(
    ("values", "weights"),
    [
        ([-9.9792015476736e291, np.finfo(np.float64).max], [1.0, 1.0]),
        ([0.0, 1.0], [2.0**1023] * 2),
        ([0.0, 4.0], [2.0**1022] * 2),
        ([-np.finfo(np.float64).max, 4.0, np.finfo(np.float64).max], [1.0] * 3),
    ],
    ids=["income-gap", "weight-sum", "weighted-income", "absolute-income-sum"],
)
def test_gini_matches_pairwise_oracle_for_extreme_finite_values(values, weights):
    values = np.array(values)
    weights = np.array(weights)
    expected = float(_exact_gini(values, weights))

    with np.errstate(over="raise", invalid="raise"):
        assert _gini(values, weights) == pytest.approx(expected, rel=1e-15, abs=0)


@pytest.mark.parametrize("direction", [-np.inf, np.inf], ids=["negative", "positive"])
def test_gini_preserves_a_small_nonzero_weighted_income(direction):
    values = np.array([-3, 1, np.nextafter(2.0, direction)])
    weights = np.full(3, 0.01)
    expected = float(_exact_gini(values, weights))

    assert _gini(values, weights) == pytest.approx(expected, rel=1e-12)


@settings(deadline=None)
@given(st.lists(st.tuples(st.integers(-10, 10), st.integers(0, 5)), max_size=10))
def test_gini_matches_exact_pairwise_oracle(rows):
    values, weights = np.array(rows, dtype=int).reshape(-1, 2).T
    expected = float(_exact_gini(values, weights))
    replicated_values = np.repeat(values, weights)
    samples = [(values, weights), (replicated_values, np.ones_like(replicated_values))]
    if rows:
        middle = len(rows) // 2
        half_weight = weights[middle] / 2
        split_values = np.insert(values, middle, values[middle])
        split_weights = np.insert(weights.astype(float), middle, half_weight)
        split_weights[middle + 1] = half_weight
        samples.append((split_values, split_weights))

    for sample in samples:
        if expected == 0:
            assert _gini(*sample) == 0.0
        else:
            assert _gini(*sample) == pytest.approx(expected, rel=1e-12, abs=0)


@pytest.mark.parametrize(
    ("values", "weights"),
    [
        ([0.0, 1.0], np.array([2**63 - 1, 1], dtype=np.int64)),
        ([0.0, 1.0], np.array([2**64 - 1, 1], dtype=np.uint64)),
        ([0.0, 1.0], np.array([0.125, 0.25], dtype=np.float32)),
        (np.array([2**53, 2**53 + 1], dtype=np.int64), [1.0, 1.0]),
        (np.array([2**53, 2**53 + 1], dtype=np.uint64), [1.0, 1.0]),
        ([-(2**63), 2**63 - 1], [1.0, 1.0]),
        ([-1.0, 1.0], [2**53, 2**53 + 1]),
        ([-(2**53 + 1), 2**53, 1], [1.0] * 3),
        ([1, 2], [2**53 + 1, -(2**53 + 1)]),
        ([0.0, 1.0, 2.0], [2**62, 1, 2**62 - 2]),
    ],
    ids=[
        "int64-sum",
        "uint64-sum",
        "float32-fractions",
        "int64-gap",
        "uint64-gap",
        "signed-span",
        "one-unit-weight-difference",
        "zero-income",
        "zero-weight",
        "large-representable-sum",
    ],
)
def test_gini_preserves_input_precision(values, weights):
    values, weights = np.asarray(values), np.asarray(weights)
    expected = float(_exact_gini(values, weights))
    for order in (slice(None), slice(None, None, -1)):
        assert _gini(values[order], weights[order]) == pytest.approx(
            expected, rel=1e-15, abs=0
        )


@given(
    st.lists(st.tuples(st.integers(0, 32), st.integers(1, 20)), min_size=1, max_size=8),
    st.sampled_from([np.int64, np.uint64]),
)
def test_gini_preserves_large_integer_gaps_when_splitting_weights(rows, dtype):
    values = np.array([2**53 + offset for offset, _ in rows], dtype=dtype)
    weights = np.array([weight for _, weight in rows], dtype=np.float32)
    expected = float(_exact_gini(values, weights))

    assert _gini(values, weights) == pytest.approx(expected, rel=1e-15, abs=0)
    assert _gini(np.repeat(values, 2), np.repeat(weights / 2, 2)) == pytest.approx(
        expected, rel=1e-15, abs=0
    )


@pytest.mark.parametrize("invalid", [np.nan, np.inf, -np.inf])
def test_gini_keeps_nonfinite_inputs_out_of_exact_arithmetic(invalid):
    with np.errstate(invalid="ignore"):
        assert np.isnan(_gini(np.array([2**53 + 1, 0]), np.array([invalid, 1.0])))
