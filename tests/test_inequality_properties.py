"""Property-based and differential tests for the inequality estimators.

The invariants below hold for every input in the stated domain. Two
independent references back the differential tests: microdf's own
``MicroSeries`` estimators (the wrapper must pass them through unchanged
outside its degenerate-input contract) and a from-scratch implementation
here, which computes the Gini from pairwise absolute differences and the
shares by integrating the weighted quantile function.
"""

import warnings

import numpy as np
import pytest
from hypothesis import assume, given, settings
from hypothesis import strategies as st
from microdf import MicroSeries

from policyengine.outputs.inequality import _weighted_inequality

SHARES = ["top_10_share", "top_1_share", "bottom_50_share"]
MEASURES = ["gini", *SHARES]
# Absolute slack for floating-point rounding in sums of up to 40 records.
TOLERANCE = 1e-9

# Incomes in dollars or pounds, and survey weights: both finite and bounded so
# that sums stay well inside double precision.
incomes = st.floats(0, 1e7, allow_nan=False, allow_infinity=False)
signed_incomes = st.floats(-1e6, 1e7, allow_nan=False, allow_infinity=False)
weights = st.floats(1e-2, 1e5, allow_nan=False, allow_infinity=False)


@st.composite
def samples(draw, values=incomes, min_size=1, max_size=40):
    """Draw aligned income and weight arrays."""
    size = draw(st.integers(min_size, max_size))
    value_array = np.array(draw(st.lists(values, min_size=size, max_size=size)))
    weight_array = np.array(draw(st.lists(weights, min_size=size, max_size=size)))
    return value_array, weight_array


def reference_gini(values: np.ndarray, weights: np.ndarray) -> float:
    """Gini as the weighted mean absolute difference over twice the mean."""
    pairwise = np.abs(values[:, None] - values[None, :])
    total_weight = weights.sum()
    mean = np.sum(values * weights) / total_weight
    return float(
        np.sum(weights[:, None] * weights[None, :] * pairwise)
        / (2 * total_weight**2 * mean)
    )


def reference_top_share(values: np.ndarray, weights: np.ndarray, x: float) -> float:
    """Income share of the top ``x`` of weight, integrating the quantile function.

    Each record occupies the interval of cumulative population share between
    the weight below it and the weight up to it; the top ``x`` is the interval
    ``[1 - x, 1]``, and each record contributes its income per unit of weight
    times the length of its overlap with that interval.
    """
    order = np.argsort(values, kind="stable")
    sorted_values, sorted_weights = values[order], weights[order]
    shares = sorted_weights / sorted_weights.sum()
    upper = np.cumsum(shares)
    lower = upper - shares
    overlap = np.clip(upper - np.maximum(lower, 1 - x), 0, None)
    return float(np.sum(sorted_values * overlap) / np.sum(sorted_values * shares))


def reference_measures(values: np.ndarray, weights: np.ndarray) -> dict[str, float]:
    return {
        "gini": reference_gini(values, weights),
        "top_10_share": reference_top_share(values, weights, 0.10),
        "top_1_share": reference_top_share(values, weights, 0.01),
        "bottom_50_share": 1 - reference_top_share(values, weights, 0.50),
    }


def microdf_measures(values: np.ndarray, weights: np.ndarray) -> dict[str, float]:
    series = MicroSeries(values, weights=weights)
    with warnings.catch_warnings():
        # microdf warns when any income is negative; the wrapper silences it.
        warnings.simplefilter("ignore", UserWarning)
        return {
            "gini": series.gini(),
            "top_10_share": series.top_10_pct_share(),
            "top_1_share": series.top_1_pct_share(),
            "bottom_50_share": series.bottom_50_pct_share(),
        }


def assert_measures_close(actual, expected, rel=1e-9, abs=TOLERANCE):
    for measure in MEASURES:
        assert actual[measure] == pytest.approx(expected[measure], rel=rel, abs=abs), (
            measure
        )


@settings(max_examples=300, deadline=None)
@given(sample=samples())
def test_bounds_for_non_negative_incomes(sample):
    """Gini lies in [0, 1); top shares are at least their population share.

    With no negative incomes, the richest x% of people hold at least x% of
    income and the poorest half at most half, and the top 1% hold no more
    than the top 10%.
    """
    values, weights = sample
    assume(np.sum(values * weights) > 0)

    measures = _weighted_inequality(values, weights)

    assert -TOLERANCE <= measures["gini"] < 1
    assert 0.10 - TOLERANCE <= measures["top_10_share"] <= 1 + TOLERANCE
    assert 0.01 - TOLERANCE <= measures["top_1_share"] <= 1 + TOLERANCE
    assert -TOLERANCE <= measures["bottom_50_share"] <= 0.50 + TOLERANCE
    assert measures["top_1_share"] <= measures["top_10_share"] + TOLERANCE


@settings(max_examples=200, deadline=None)
@given(
    income=st.floats(1e-2, 1e7, allow_nan=False, allow_infinity=False),
    weight_list=st.lists(weights, min_size=1, max_size=40),
)
def test_constant_incomes_give_zero_gini_and_population_shares(income, weight_list):
    """Equal incomes: Gini 0, and each top or bottom x% holds exactly x%."""
    weight_array = np.array(weight_list)
    values = np.full(len(weight_array), income)

    measures = _weighted_inequality(values, weight_array)

    assert measures["gini"] == pytest.approx(0.0, abs=TOLERANCE)
    assert measures["top_10_share"] == pytest.approx(0.10, abs=TOLERANCE)
    assert measures["top_1_share"] == pytest.approx(0.01, abs=TOLERANCE)
    assert measures["bottom_50_share"] == pytest.approx(0.50, abs=TOLERANCE)


@settings(max_examples=200, deadline=None)
@given(
    sample=samples(values=signed_incomes),
    income_scale=st.floats(1e-3, 1e3),
    weight_scale=st.floats(1e-3, 1e3),
)
def test_scale_invariance(sample, income_scale, weight_scale):
    """Rescaling every income, or every weight, leaves each measure unchanged."""
    values, weights = sample
    assume(np.sum(values * weights) > 0)

    measures = _weighted_inequality(values, weights)

    assert_measures_close(
        _weighted_inequality(values * income_scale, weights), measures, rel=1e-7
    )
    assert_measures_close(
        _weighted_inequality(values, weights * weight_scale), measures, rel=1e-7
    )


@settings(max_examples=200, deadline=None)
@given(data=st.lists(st.tuples(incomes, st.integers(1, 12)), min_size=1, max_size=25))
def test_integer_weights_match_duplicated_records(data):
    """A record with integer weight k measures the same as k unit-weight copies."""
    values = np.array([value for value, _ in data])
    counts = np.array([count for _, count in data])
    assume(np.sum(values * counts) > 0)

    weighted = _weighted_inequality(values, counts.astype(float))
    duplicated = _weighted_inequality(np.repeat(values, counts), np.ones(counts.sum()))

    assert_measures_close(weighted, duplicated)


@settings(max_examples=200, deadline=None)
@given(sample=samples(values=signed_incomes), seed=st.integers(0, 2**32 - 1))
def test_record_order_does_not_matter(sample, seed):
    """Permuting the records leaves each measure unchanged."""
    values, weights = sample
    order = np.random.default_rng(seed).permutation(len(values))

    assert_measures_close(
        _weighted_inequality(values[order], weights[order]),
        _weighted_inequality(values, weights),
    )


@settings(max_examples=300, deadline=None)
@given(sample=samples(values=signed_incomes))
def test_matches_microdf_estimators(sample):
    """Differential: outside the degenerate cases, the wrapper is microdf's answer.

    Negative incomes are allowed; the wrapper includes them unclipped, as
    microdf does.
    """
    values, weights = sample
    assume(np.sum(values * weights) > 0)

    actual = _weighted_inequality(values, weights)
    expected = microdf_measures(values, weights)

    for measure in MEASURES:
        assert actual[measure] == expected[measure], measure


@settings(max_examples=300, deadline=None)
@given(sample=samples())
def test_matches_independent_reference(sample):
    """Differential: agree with pairwise-difference Gini and integrated shares."""
    values, weights = sample
    assume(np.sum(values * weights) > 0)

    assert_measures_close(
        _weighted_inequality(values, weights),
        reference_measures(values, weights),
        rel=1e-8,
    )


def test_reference_implementation_on_hand_example():
    """Check the test reference itself on a case worked by hand.

    Values 10, 20, 30 with weights 5, 3, 2: total weight 10, total income
    170, mean 17. Summed over ordered pairs, w_i * w_j * |x_i - x_j| is
    2 * (5*3*10 + 5*2*20 + 3*2*10) = 820, so the Gini is
    820 / (2 * 10**2 * 17) = 41/170. The top 10% is 1 unit of the richest
    record's 2, holding 30 of 170.
    """
    values = np.array([10.0, 20.0, 30.0])
    weights = np.array([5.0, 3.0, 2.0])

    assert reference_gini(values, weights) == pytest.approx(41 / 170)
    assert reference_top_share(values, weights, 0.10) == pytest.approx(30 / 170)
