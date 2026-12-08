"""Properties of weighted quantile groups on synthetic inputs."""

from fractions import Fraction
from math import ceil

import numpy as np
import pandas as pd
import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from policyengine.outputs import decile_grouping
from policyengine.outputs.decile_grouping import (
    _get_decile_weights,
    calculate_decile_groups,
)

QUANTILES = (1, 2, 4, 5, 10, 20, 100)
RANKING = st.one_of(
    st.integers(0, 5),
    st.floats(min_value=0, allow_nan=False, allow_infinity=False),
)
# Binary fractions keep sums, rescaling and halving exact in these strategies.
WEIGHT = st.integers(0, 100).map(lambda units: units / 8)


@st.composite
def weighted_rows(draw, weights=WEIGHT):
    rows = draw(st.lists(st.tuples(RANKING, weights), max_size=15))
    positive_row = draw(st.tuples(RANKING, st.integers(1, 100)))
    rows.insert(draw(st.integers(0, len(rows))), positive_row)
    return rows


def _groups(rows, quantiles, *, index=None):
    values, weights = zip(*rows)
    return calculate_decile_groups(
        pd.DataFrame({"person_weight": weights}, index=index),
        values,
        decile_variable=None,
        entity="person",
        quantiles=quantiles,
    )


@pytest.mark.parametrize("quantiles", QUANTILES)
@given(rows=weighted_rows())
def test_groups_are_monotone_and_ties_stay_together(quantiles, rows):
    groups = _groups(rows, quantiles).tolist()
    ordered = sorted(zip((value for value, _ in rows), groups))
    for (value, group), (next_value, next_group) in zip(ordered, ordered[1:]):
        assert group <= next_group
        if value == next_value:
            assert group == next_group


@pytest.mark.parametrize("quantiles", QUANTILES)
@given(rows=weighted_rows(), data=st.data())
def test_groups_are_independent_of_row_order_and_index(quantiles, rows, data):
    order = data.draw(st.permutations(range(len(rows))), label="row order")
    expected = _groups(rows, quantiles).iloc[list(order)].tolist()
    shuffled = [rows[i] for i in order]
    for index in (
        range(len(rows)),
        [0] * len(rows),
        [i ^ 1 for i in range(len(rows))],
        [f"row-{i}" for i in order],
    ):
        actual = _groups(shuffled, quantiles, index=index)
        assert actual.index.equals(pd.Index(index))
        assert actual.tolist() == expected


@pytest.mark.parametrize("quantiles", QUANTILES)
@example(rows=[(0, 1), (1, 1)], scale=2.0**1023)
@given(rows=weighted_rows(), scale=st.integers(1, 100).map(lambda units: units / 8))
def test_groups_are_invariant_to_weight_scaling(quantiles, rows, scale):
    scaled = [(value, weight * scale) for value, weight in rows]
    assert _groups(scaled, quantiles).tolist() == _groups(rows, quantiles).tolist()


@pytest.mark.parametrize("quantiles", QUANTILES)
@given(rows=weighted_rows(), data=st.data())
def test_groups_are_invariant_to_splitting_a_row(quantiles, rows, data):
    i = data.draw(st.integers(0, len(rows) - 1), label="row to split")
    value, weight = rows[i]
    split_rows = rows[:i] + [(value, weight / 2)] * 2 + rows[i + 1 :]
    groups = _groups(rows, quantiles).tolist()
    assert _groups(split_rows, quantiles).tolist() == (
        groups[:i] + [groups[i]] * 2 + groups[i + 1 :]
    )


@pytest.mark.parametrize("quantiles", QUANTILES)
@example(rows=[(0, 0.1), (0, 0.1), (1, 0.8)])
@given(
    rows=weighted_rows(
        st.one_of(WEIGHT, st.floats(min_value=0, allow_nan=False, allow_infinity=False))
    )
)
def test_cumulative_group_weight_is_within_one_tie_block(quantiles, rows):
    groups = _groups(rows, quantiles).tolist()
    weights = [Fraction(weight) for _, weight in rows]
    total = sum(weights)
    for g in range(1, quantiles + 1):
        included = sum(
            weight for weight, group in zip(weights, groups) if 1 <= group <= g
        )
        assert included * quantiles <= total * g
        if included < total:
            first_excluded = min(
                value for (value, _), group in zip(rows, groups) if group > g
            )
            next_block = sum(
                weight
                for (value, _), weight in zip(rows, weights)
                if value == first_excluded
            )
            assert total * g < (included + next_block) * quantiles


@pytest.mark.parametrize("quantiles", QUANTILES)
@given(scale=st.integers(1, 1000))
def test_integer_cumulative_weights_on_boundaries(quantiles, scale):
    for g in range(1, quantiles + 1):
        rows = [(0, g * scale), (1, (quantiles - g) * scale)]
        assert _groups(rows, quantiles).tolist() == [g, quantiles]


@pytest.mark.parametrize(
    "rows",
    [[(0, 0.2), (1, 0.8)], [(0, 0.1), (0, 0.1), (1, 0.8)]],
)
def test_decimal_weights_on_exact_boundary(rows):
    assert _groups(rows, 10).tolist() == [2] * (len(rows) - 1) + [10]


def test_large_equal_weights_fill_every_decile():
    weight = np.nextafter(np.finfo(float).max / 20, 0)
    rows = [(rank, weight) for rank in range(20)]
    with np.errstate(over="raise", invalid="raise"):
        assert _groups(rows, 10).tolist() == np.repeat(range(1, 11), 2).tolist()


def test_household_grouping_can_rank_products_above_float_maximum():
    frame = pd.DataFrame(
        {
            "household_weight": [np.finfo(float).max] * 2,
            "household_count_people": [2, 2],
        }
    )
    with np.errstate(over="raise"):
        groups = calculate_decile_groups(
            frame, [0, 1], decile_variable=None, entity="household", quantiles=10
        )
    assert groups.tolist() == [5, 10]


@pytest.mark.parametrize(
    ("weights", "sizes", "quantiles", "vectorized"),
    [
        pytest.param(
            [2**11, 0, 2**11, 2**11, 2**11, 2**11, 1, -0.0],
            None,
            4,
            True,
            id="carry-past-64-bits-with-ties-and-repeated-prefixes",
        ),
        pytest.param(
            [
                np.finfo(float).tiny,
                np.nextafter(0.0, 1.0),
                0,
                np.nextafter(np.finfo(float).tiny, 0.0),
                np.finfo(float).tiny * 2,
                0,
                0,
                0,
            ],
            None,
            4,
            True,
            id="subnormal-and-normal-weights",
        ),
        pytest.param(
            [np.finfo(float).max] * 8,
            [2, 2047, 1.25, 0, 2, 2, 1, 1],
            4,
            True,
            id="household-products-overflow-float",
        ),
        pytest.param(
            [np.finfo(float).max, np.nextafter(0.0, 1.0), 1, 0, 0, 0, 0, 0],
            None,
            4,
            False,
            id="wide-exponent-span",
        ),
        pytest.param(
            [np.nextafter(1.0, 2.0)] * 8,
            [np.nextafter(1.0, 2.0)] + [1] * 7,
            4,
            False,
            id="wide-household-product",
        ),
        pytest.param([1] * 8, None, 100, False, id="more-groups-than-rows"),
    ],
)
def test_exact_grouping_across_vectorized_bounds(
    weights, sizes, quantiles, vectorized, monkeypatch
):
    values = np.array([2, 0, 2, 1, 3, 1, 0, 4], dtype=float)
    effective = list(map(Fraction, map(float, weights)))
    entity = "person"
    columns = {"person_weight": weights}
    if sizes is not None:
        entity = "household"
        columns = {"household_weight": weights, "household_count_people": sizes}
        effective = [
            weight * Fraction(float(size)) for weight, size in zip(effective, sizes)
        ]
    total = sum(effective)
    expected = [
        max(
            1,
            ceil(
                sum(weight for value, weight in zip(values, effective) if value <= rank)
                * quantiles
                / total
            ),
        )
        for rank in values
    ]
    fast_groups = decile_grouping._vectorized_weighted_quantile_groups(
        values,
        np.asarray(weights, dtype=float),
        quantiles,
        household_sizes=None if sizes is None else np.asarray(sizes, dtype=float),
    )
    if vectorized:
        np.testing.assert_array_equal(fast_groups, expected)

        def fail_if_slow(weights):
            pytest.fail("Bounded grouping used the Python integer fallback")

        monkeypatch.setattr(decile_grouping, "_integer_weight_units", fail_if_slow)
    else:
        assert fast_groups is None
    assert (
        calculate_decile_groups(
            pd.DataFrame(columns),
            values,
            decile_variable=None,
            entity=entity,
            quantiles=quantiles,
        ).tolist()
        == expected
    )


@pytest.mark.parametrize("quantiles", (5, 10, 20, 100))
@given(exponent=st.integers(-20, 20))
def test_cumulative_weight_just_above_a_boundary(quantiles, exponent):
    # Both weights and their sum are exact binary floats.
    first, second = (
        (2.0000000000000004, 3.0000000000000004)
        if quantiles != 100
        else (17.0, 82.99999999999999)
    )
    weights = [np.ldexp(weight, exponent) for weight in (first, second)]
    first_weight, second_weight = map(Fraction, map(float, weights))
    share = first_weight / (first_weight + second_weight)
    expected = ceil(share * quantiles)
    assert _groups(list(zip([0, 1], weights)), quantiles).tolist() == [
        expected,
        quantiles,
    ]


@pytest.mark.parametrize("quantiles", QUANTILES)
@example(rows=[], weights=[1, 0, 0, 0])
@given(rows=weighted_rows(), weights=st.lists(WEIGHT, min_size=4, max_size=4))
def test_negative_nonfinite_and_zero_weight_rows(quantiles, rows, weights):
    finite = [(-1, weights[3]), (0, 0), *rows]
    nonfinite = list(zip([np.nan, np.inf, -np.inf], weights[:3]))
    if not any(weight for _, weight in finite):
        with pytest.raises(
            ValueError,
            match="Finite ranking values must have a positive effective weight total",
        ):
            _groups(nonfinite + finite, quantiles)
        return

    groups = _groups(nonfinite + finite, quantiles)
    assert groups.dtype == pd.Int64Dtype()
    assert groups.iloc[:3].isna().all()
    assert groups.iloc[3] == -1
    assert groups.iloc[4:].between(1, quantiles).all()
    assert groups.iloc[3:].tolist() == _groups(finite, quantiles).tolist()


@pytest.mark.parametrize("quantiles", QUANTILES)
@pytest.mark.parametrize("entity", ["household", "person", "tax_unit"])
@given(rows=weighted_rows(), data=st.data())
def test_entity_effective_weights_determine_groups(quantiles, entity, rows, data):
    values, weights = zip(*rows)
    counts = data.draw(
        st.lists(st.integers(1, 8), min_size=len(rows), max_size=len(rows)),
        label="household sizes",
    )
    baseline = pd.DataFrame(
        {f"{entity}_weight": weights, "household_count_people": counts}
    )
    expected = np.asarray(weights) * counts if entity == "household" else weights
    analysis, effective = _get_decile_weights(baseline, entity=entity)
    np.testing.assert_array_equal(analysis, weights)
    np.testing.assert_array_equal(effective, expected)

    groups = calculate_decile_groups(
        baseline, values, decile_variable=None, entity=entity, quantiles=quantiles
    )
    assert groups.tolist() == _groups(list(zip(values, expected)), quantiles).tolist()


@pytest.mark.parametrize(
    ("weights", "counts", "message"),
    [
        ([0], [1], "positive total"),
        ([1], [0], "positive total"),
        (None, [1], "household_weight"),
        ([1], None, "household_count_people"),
    ],
)
def test_invalid_grouping_weight_columns(weights, counts, message):
    columns = {"household_weight": weights, "household_count_people": counts}
    frame = pd.DataFrame(
        {key: value for key, value in columns.items() if value is not None}
    )
    with pytest.raises(ValueError, match=message):
        calculate_decile_groups(
            frame, [1], decile_variable=None, entity="household", quantiles=10
        )


@pytest.mark.parametrize(
    ("values", "quantiles", "effective", "message"),
    [
        ([], 10, None, "Ranking values must align"),
        ([1], 10, np.array([]), "Effective grouping weights must align"),
        (
            [0, 1],
            10,
            np.array([2.0, -1.0]),
            "Effective grouping weights must not contain negative values",
        ),
        ([1], 0, None, "quantiles must be at least 1"),
    ],
)
def test_invalid_grouping_arguments(values, quantiles, effective, message):
    frame = pd.DataFrame({"person_weight": [1] * max(1, len(values))})
    with pytest.raises(ValueError, match=message):
        calculate_decile_groups(
            frame,
            values,
            decile_variable=None,
            entity="person",
            quantiles=quantiles,
            validated_effective_weight=effective,
        )
