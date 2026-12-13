"""Synthetic weighted entity mappings with IDs that binary64 cannot distinguish."""

import numpy as np
import pandas as pd
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from microdf import MicroDataFrame, MicroSeries

from policyengine.core import YearData, map_to_entity

A = 2**53 + 4
B = A + 1
METHODS = ["sum", "first", "project"]


class SyntheticYear(YearData):
    frames: dict[str, MicroDataFrame]

    @property
    def entity_data(self):
        return self.frames


def _tables(units, links, destinations, households):
    def frame(entity, **columns):
        return MicroDataFrame(pd.DataFrame(columns), weights=f"{entity}_weight")

    return {
        "tax_unit": frame(
            "tax_unit", tax_unit_id=units, tax_unit_weight=[3, 4], value=[7, 99]
        ),
        "person": frame(
            "person",
            person_id=range(len(links)),
            person_tax_unit_id=links,
            person_household_id=destinations,
            person_weight=5,
        ),
        "household": frame(
            "household", household_id=households, household_weight=[2, 11]
        ),
    }


@pytest.mark.parametrize("how", METHODS)
@pytest.mark.parametrize(
    "units, links, destinations, households, expected",
    [
        # Unit 102 has no member. Its missing link must not round B to A.
        ([101, 102], [101], [B], [B, A], [7, 0]),
        # The float represents A exactly. Only the second unit matches it.
        ([B, A], [float(A)], [10], [10, 20], [99, 0]),
        ([B, A], np.array([A], dtype=np.uint64), [10], [10, 20], [99, 0]),
        ([float(A), 1.5], [B], [10], [10, 20], [0, 0]),
        # Unsigned links against floating-point IDs, matching and adjacent.
        ([float(A), 1.5], np.array([A], dtype=np.uint64), [10], [10, 20], [7, 0]),
        ([float(A), 1.5], np.array([B], dtype=np.uint64), [10], [10, 20], [0, 0]),
        # The second person has no tax unit, so nothing reaches household 20.
        (
            [float(A), 1.5],
            pd.array([A, None], dtype="Int64"),
            [10, 20],
            [10, 20],
            [7, 0],
        ),
        ([101, 102], [101], [float(A)], [B, A], [0, 7]),
        ([101, 102], [101], [B], [float(A), 1.5], [0, 0]),
        ([101, 102], [101, 101], [20, 20], [20, 10], [7, 0]),
        ([101, 102], [101.0, 102.0], [1.5, np.nan], [1.5, 2.5], [7, 0]),
        ([101, 102], [103], [10], [10, 20], [0, 0]),
        ([101, 102], [101, 102], pd.array([B, None], dtype="Int64"), [B, A], [7, 0]),
        (
            [101, 102],
            [101],
            np.array([2**64 - 1], dtype=np.uint64),
            np.array([2**64 - 1, 2**64 - 2], dtype=np.uint64),
            [7, 0],
        ),
    ],
)
def test_group_joins(how, units, links, destinations, households, expected):
    data = _tables(units, links, destinations, households)
    result = map_to_entity(data, "tax_unit", "household", columns=["value"], how=how)
    plain = pd.DataFrame(result)
    pd.testing.assert_series_equal(
        plain["household_id"], pd.Series(households, name="household_id")
    )
    assert plain["household_weight"].tolist() == [2, 11]
    assert plain["value"].tolist() == expected
    weighted_total = 2 * expected[0] + 11 * expected[1]
    assert result["value"].sum() == weighted_total

    series = SyntheticYear(frames=data).map_to_entity(
        "tax_unit", "household", values=np.array([7, 99]), how=how
    )
    assert isinstance(series, MicroSeries)
    assert pd.Series(series).tolist() == expected
    assert series.sum() == weighted_total


@pytest.mark.parametrize("how, expected", [("sum", 106), ("first", 7), ("project", 7)])
def test_first_follows_source_order_when_links_run_in_reverse(how, expected):
    data = _tables([102, 101], [101.0, 102.0], [B, B], [B, A])
    result = map_to_entity(data, "tax_unit", "household", how=how)
    assert pd.DataFrame(result)["value"].tolist() == [expected, 0]


@settings(max_examples=30, deadline=None)
@given(
    base=st.integers(2**52, 2**61 - 1).map(lambda n: 2 * n),
    how=st.sampled_from(METHODS),
)
def test_integer_links_keep_adjacent_targets_distinct(base, how):
    ids = [base + 1, base]
    data = _tables([101, 102], [101, 101], ids, ids)
    mapped = map_to_entity(data, "tax_unit", "household", how=how)
    assert pd.DataFrame(mapped)["household_id"].tolist() == ids
    assert pd.DataFrame(mapped)["value"].tolist() == [7, 7]


@pytest.mark.parametrize("how", ["first", "sum"])
def test_person_link_matches_only_the_exact_household(how):
    data = _tables([101, 102], [101], [float(A)], [B, A])
    result = map_to_entity(data, "person", "household", values=[7], how=how)
    assert pd.Series(result).tolist() == [0, 7]
    assert result.sum() == 77


def test_projection_keeps_unmatched_person_missing():
    data = _tables([float(A), 1.5], [B, A], [10, 20], [10, 20])
    result = map_to_entity(data, "tax_unit", "person", how="project")
    plain = pd.DataFrame(result)
    assert plain["person_tax_unit_id"].tolist() == [B, A]
    assert pd.isna(plain["value"].iat[0])
    assert plain["value"].iat[1] == 7


def test_divide_and_same_entity():
    data = _tables([101, 102], [101, 101], [B, A], [B, A])
    shares = map_to_entity(data, "tax_unit", "household", how="divide")
    assert pd.DataFrame(shares)["value"].tolist() == [3.5, 3.5]
    original = map_to_entity(data, "household", "household")
    pd.testing.assert_frame_equal(
        pd.DataFrame(original), pd.DataFrame(data["household"])
    )
