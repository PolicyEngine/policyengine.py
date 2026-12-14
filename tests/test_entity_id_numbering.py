"""Check the numeric shortcuts against exact Python ID comparisons."""

from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest
from microdf import MicroDataFrame

from policyengine.core import dataset

LIMIT = 2**53


@pytest.mark.parametrize(
    "links, ids",
    [
        ([2.0, 1.0, 2.0], [1, 2]),
        (np.array([2, -1, 1], dtype=np.int32), [1, -1]),
        ([np.nan, 1.0, np.nan], [1, -1]),
        ([-0.0, 0.0], [0, 1]),
        ([float(LIMIT), -float(LIMIT)], [LIMIT + 1, LIMIT, -LIMIT]),
        (np.array([3, 2], dtype=np.float32), np.array([2, 3], dtype=np.uint16)),
        (np.array([LIMIT + 1], dtype=np.uint64), [LIMIT, LIMIT + 1]),
    ],
)
def test_integer_ids_match_exact_numbering_without_boxing(links, ids):
    links, ids = pd.Series(links), pd.Series(ids)
    expected = dataset._number_ids(links.astype(object), ids.astype(object))
    with patch.object(dataset, "_plain", wraps=dataset._plain) as box:
        actual = dataset._number_ids(links, ids)
    box.assert_not_called()
    for codes, exact in zip(actual, expected):
        np.testing.assert_array_equal(codes, exact)


@pytest.mark.parametrize(
    "links, ids, expected",
    [
        ([float(LIMIT + 2)], [LIMIT + 2, LIMIT + 1], [[1], [1, 0]]),
        ([1.5], [1, 2], [[1], [0, 2]]),
        ([np.inf, -np.inf, np.nan], [1, 0], [[3, 0, -1], [2, 1]]),
        (np.array([2**64 - 1], dtype=np.uint64), [-1, 1], [[2], [0, 1]]),
    ],
)
def test_ids_outside_the_conversion_range_use_exact_comparisons(links, ids, expected):
    with patch.object(dataset, "_plain", wraps=dataset._plain) as box:
        codes = dataset._number_ids(pd.Series(links), pd.Series(ids))
    box.assert_called()
    assert [column.tolist() for column in codes] == expected


def test_person_sum_groups_matching_int64_ids_only_once():
    people = pd.DataFrame(
        {"household_id": [LIMIT + 1, -1, LIMIT, -1], "person_weight": 1.0}
    )
    households = pd.DataFrame(
        {"household_id": [-1, LIMIT, LIMIT + 1, -2], "household_weight": 1.0}
    )
    data = {
        "person": MicroDataFrame(people, weights="person_weight"),
        "household": MicroDataFrame(households, weights="household_weight"),
    }
    with patch.object(dataset, "_number_ids", wraps=dataset._number_ids) as number:
        result = dataset.map_to_entity(data, "person", "household", values=[1, 2, 3, 4])
    assert result.tolist() == [6, 3, 1, 0]
    number.assert_not_called()
