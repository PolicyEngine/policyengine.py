"""Synthetic checks for row identity and weights in map_to_entity."""

from functools import partial

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from microdf import MicroDataFrame, MicroSeries

from policyengine.core import YearData, map_to_entity


class SyntheticYear(YearData):
    person: MicroDataFrame
    household: MicroDataFrame

    @property
    def entity_data(self):
        return {"person": self.person, "household": self.household}


def make_year():
    people = pd.DataFrame(
        {
            "person_id": [7, 3, 9],
            "household_id": [2, 1, 2],
            "person_weight": [1.0, 0.0, 3.0],
            "earnings": [10, 90, 30],
            "hours": [5, 8, 4],
        },
        index=[42, 11, 23],
    )
    households = pd.DataFrame({"household_id": [2, 1], "household_weight": [4.0, 2.0]})
    return SyntheticYear(
        person=MicroDataFrame(people, weights="person_weight"),
        household=MicroDataFrame(households, weights="household_weight"),
    )


@pytest.fixture(params=["function", "method"])
def mapper(request):
    year = make_year()
    original = pd.DataFrame(year.person).copy()
    if request.param == "method":
        yield year.map_to_entity
    else:
        yield partial(map_to_entity, year.entity_data)
    pd.testing.assert_frame_equal(pd.DataFrame(year.person), original)
    pd.testing.assert_series_equal(
        year.person.weights, original["person_weight"], check_names=False
    )


@pytest.mark.parametrize(
    "values", [[8, 50, 16], np.array([8, 50, 16])], ids=["list", "array"]
)
def test_same_entity_values_keep_weights(mapper, values):
    for _ in range(2):
        result = mapper("person", "person", values=values)
        assert isinstance(result, MicroSeries)
        assert result.index.tolist() == [42, 11, 23]
        assert result.tolist() == [8, 50, 16]
        assert result.weights.tolist() == [1, 0, 3]
        assert result.sum() == 8 * 1 + 50 * 0 + 16 * 3
        assert result.mean() == 14


@pytest.mark.parametrize("columns", [["earnings"], ["earnings", "person_weight"], None])
def test_same_entity_columns_keep_weights(mapper, columns):
    result = mapper("person", "person", columns=columns)
    assert isinstance(result, MicroDataFrame)
    expected = pd.DataFrame(make_year().person)
    if columns:
        expected = expected.drop(columns="hours")
    pd.testing.assert_frame_equal(pd.DataFrame(result), expected, check_like=True)
    assert result.index.tolist() == [42, 11, 23]
    assert result.weights_col == "person_weight"
    assert result.weights.tolist() == [1, 0, 3]
    assert result["earnings"].sum() == 100
    assert result["earnings"].mean() == 25


def test_same_entity_validation(mapper):
    with pytest.raises(ValueError, match="Length of values"):
        mapper("person", "person", values=[10])
    with pytest.raises(KeyError, match="missing"):
        mapper("person", "person", columns=["missing"])


def test_person_to_household_uses_household_weights(mapper):
    result = mapper("person", "household", columns=["earnings"])
    assert result["household_id"].tolist() == [2, 1]
    assert result["earnings"].tolist() == [40, 90]
    assert result.weights.tolist() == [4, 2]
    assert result["earnings"].sum() == 40 * 4 + 90 * 2


@settings(max_examples=20, deadline=None)
@given(st.lists(st.integers(-1000, 1000), min_size=3, max_size=3))
def test_same_entity_weighted_sum(values):
    year = make_year()
    result = year.map_to_entity("person", "person", values=values)
    assert result.sum() == values[0] + 3 * values[2]
