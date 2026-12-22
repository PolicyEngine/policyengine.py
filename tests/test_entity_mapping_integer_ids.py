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
        # Cast to signed integers, 2**64 - 1 would become -1.
        ([-1, 101], np.array([2**64 - 1], dtype=np.uint64), [10], [10, 20], [0, 0]),
        # Categories and Python objects keep each ID's own value.
        (pd.Categorical([B, A]), [float(A)], [10], [10, 20], [99, 0]),
        ([B, A], pd.Categorical([A, None]), [10, 20], [10, 20], [99, 0]),
        (
            [A, B],
            pd.Series([float(A), B], dtype=object),
            pd.Series([B, float(A)], dtype=object),
            [A, B],
            [99, 7],
        ),
        (["a", "b"], pd.Categorical(["b"]), ["x"], ["w", "x"], [0, 99]),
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


@pytest.mark.parametrize(
    "target, expected", [("person", [7, 99]), ("household", [7, 99])]
)
def test_divide_counts_members_by_exact_id(target, expected):
    links = pd.Series([float(A), B], dtype=object)
    data = _tables([A, B], links, [10, 20], [10, 20])
    result = map_to_entity(data, "tax_unit", target, values=[7, 99], how="divide")
    assert pd.Series(result).tolist() == expected


def test_divide_leaves_the_persons_own_columns_alone():
    data = _tables([101, 102], [101, 101], [10, 20], [10, 20])
    data["person"]["age"] = [40, 38]
    data["person"]["name"] = ["first", "second"]
    result = map_to_entity(data, "tax_unit", "person", how="divide")
    plain = pd.DataFrame(result)
    assert plain["value"].tolist() == [3.5, 3.5]
    assert plain["age"].tolist() == [40, 38]
    assert plain["name"].tolist() == ["first", "second"]


def test_projection_keeps_the_groups_other_ids_exact():
    data = _tables([5, 6], [5, 7], [10, 20], [10, 20])
    data["tax_unit"]["household_id"] = [B, A]
    result = pd.DataFrame(map_to_entity(data, "tax_unit", "person"))
    exact, missing = result["household_id"].tolist()  # not NumPy's rounded ==
    assert exact == B
    assert pd.isna(missing)


def test_projection_from_categorical_ids_gives_each_person_one_row():
    data = _tables(pd.Categorical([B, A]), [float(A)], [10], [10, 20])
    result = map_to_entity(data, "tax_unit", "person", values=[7, 99])
    assert pd.Series(result).tolist() == [99]


@pytest.mark.parametrize("how", [*METHODS, "divide"])
def test_a_missing_id_matches_nothing(how):
    data = _tables([101, np.nan], [101, np.nan], [10, 20], [10, 20])
    households = map_to_entity(data, "tax_unit", "household", values=[7, 99], how=how)
    assert pd.Series(households).tolist() == [7, 0]
    if how != "first":
        people = map_to_entity(data, "tax_unit", "person", values=[7, 99], how=how)
        assert pd.Series(people).iat[0] == 7
        assert pd.isna(pd.Series(people).iat[1])


def test_numpy_numbers_in_object_columns_match_exactly():
    low, high = 2**55, 2**55 + 4
    units = pd.Series([np.int64(high), np.int64(low)], dtype=object)
    link = pd.Series([float(low)], dtype=object)
    data = _tables(units, link, [10], [10, 20])
    people = map_to_entity(data, "tax_unit", "person", values=[7, 99], how="project")
    assert pd.Series(people).tolist() == [99]
    units = map_to_entity(data, "person", "tax_unit", values=[7])
    assert pd.Series(units).tolist() == [0, 7]


@pytest.mark.parametrize("how, expected", [("sum", [106, 0]), ("first", [7, 0])])
def test_people_who_share_a_household(how, expected):
    data = _tables([101, 102], [101, 101], [10, 10], [10, 20])
    mapped = map_to_entity(data, "person", "household", values=[7, 99], how=how)
    assert pd.Series(mapped).tolist() == expected


def test_person_sum_matches_pandas_with_a_missing_household_link():
    links = pd.Series([1, 1, 1, np.nan])
    values = [0.2, 0.7, 0.1, 0.2]
    data = _tables([101, 102], [101, 101, 101, 102], links, [1, 2])
    expected = pd.Series(values).groupby(links).sum()
    mapped = map_to_entity(data, "person", "household", values=values)
    assert pd.Series(mapped).tolist() == [expected.loc[1], 0]


@pytest.mark.parametrize("index", [[0, 1], [1, 0], [9, 5], ["b", "a"]])
def test_group_results_are_sorted_by_the_targets_index(index):
    data = _tables([101, 102], [101, 102], [10, 20], [10, 20])
    data["household"] = data["household"].set_axis(index)
    ordered = index == sorted(index)
    for source in ("tax_unit", "person"):
        mapped = map_to_entity(data, source, "household", values=[7, 99])
        assert mapped.index.tolist() == [0, 1]
        assert pd.Series(mapped).tolist() == ([7, 99] if ordered else [99, 7])


def test_person_results_keep_the_order_of_the_people():
    data = _tables([101, 102], [102, 101], [10, 20], [10, 20])
    data["person"] = data["person"].set_axis([9, 5])
    mapped = map_to_entity(data, "tax_unit", "person", values=[7, 99])
    assert mapped.index.tolist() == [0, 1]
    assert pd.Series(mapped).tolist() == [99, 7]


@pytest.mark.parametrize("place", ["index", "column", "column beside an index"])
def test_source_ids_named_like_the_link(place):
    """The source can hold its IDs in an index level, or under the link's name."""
    data = _tables([101, 102], [102, 101], [20, 10], [10, 20])
    unit, person = pd.DataFrame(data["tax_unit"]), pd.DataFrame(data["person"])
    if place == "index":
        unit = unit.set_index("tax_unit_id")
        person = person.rename(columns={"person_tax_unit_id": "tax_unit_id"})
    else:
        unit = unit.rename(columns={"tax_unit_id": "person_tax_unit_id"})
    if place == "column beside an index":
        unit = unit.assign(household_id=[10, 20]).set_index("household_id", drop=False)
    data["tax_unit"] = MicroDataFrame(unit, weights="tax_unit_weight")
    data["person"] = MicroDataFrame(person, weights="person_weight")
    people = map_to_entity(data, "tax_unit", "person", columns=["value"])
    assert people["value"].tolist() == [99, 7]
    households = map_to_entity(data, "tax_unit", "household", values=[7, 99])
    assert pd.Series(households).tolist() == [7, 99]


def test_source_ids_in_an_index_stay_exact():
    data = _tables([B, None], [A, B], [10, 20], [10, 20])
    level = pd.Index([B, None], dtype=object, name="person_tax_unit_id")
    unit = pd.DataFrame(data["tax_unit"]).drop(columns="tax_unit_id").set_axis(level)
    data["tax_unit"] = MicroDataFrame(unit, weights="tax_unit_weight")
    people = map_to_entity(data, "tax_unit", "person", values=[7, 99])
    assert pd.Series(people).fillna(-1).tolist() == [-1, 7]
    households = map_to_entity(data, "tax_unit", "household", values=[7, 99])
    assert pd.Series(households).tolist() == [0, 7]


def test_source_ids_in_one_level_of_an_index_stay_exact():
    """One of them is missing, which makes pandas round the others."""
    data = _tables([0, 1], [A, B], [10, 20], [10, 20])
    unit = pd.DataFrame(
        {"tax_unit_weight": [3, 4, 5], "value": [7, 99, 1000]},
        index=pd.MultiIndex.from_tuples(
            [(A, "CA"), (B, "NY"), (None, "NY")],
            names=["person_tax_unit_id", "state"],
        ),
    )
    data["tax_unit"] = MicroDataFrame(unit, weights="tax_unit_weight")
    for target in ("person", "household"):
        mapped = map_to_entity(data, "tax_unit", target, values=[7, 99, 1000])
        assert pd.Series(mapped).tolist() == [7, 99]


@pytest.mark.parametrize("target", ["person", "household"])
def test_a_column_label_can_be_a_number(target):
    data = _tables([101, 102], [102, 101], [20, 10], [10, 20])
    unit = pd.DataFrame(data["tax_unit"]).rename(columns={"value": 2025})
    data["tax_unit"] = MicroDataFrame(unit, weights="tax_unit_weight")
    mapped = map_to_entity(data, "tax_unit", target)
    assert mapped[2025].tolist() == ([99, 7] if target == "person" else [7, 99])


@pytest.mark.parametrize("name", ["index", "__group_count", "source", "row", "self"])
@pytest.mark.parametrize("how", ["sum", "divide"])
def test_any_column_name_survives(name, how):
    data = _tables([101, 102], [101, 102, 102], [10, 20, 20], [10, 20])
    unit = pd.DataFrame(data["tax_unit"])
    unit["value"] = [7, 99]
    unit[name] = [7, 99]
    data["tax_unit"] = MicroDataFrame(unit, weights="tax_unit_weight")
    households = map_to_entity(data, "tax_unit", "household", how=how)
    people = map_to_entity(data, "tax_unit", "person", how=how)
    share = 49.5 if how == "divide" else 99
    for column in ("value", name):
        assert households[column].tolist() == [7, 99]
        assert people[column].tolist() == [7, share, share]


def test_one_column_can_mix_text_and_numbers():
    data = _tables(
        pd.Series([1, "x"], dtype=object),
        pd.Series(["x"], dtype=object),
        [10],
        [10, 20],
    )
    people = map_to_entity(data, "tax_unit", "person", values=[7, 99], how="project")
    assert pd.Series(people).tolist() == [99]


@pytest.mark.parametrize(
    "units, links",
    [
        ([101, 102], ["101", None]),
        (["101", "102"], [101, None]),
        (["2020-01-01", "2020-01-02"], [pd.Timestamp("2020-01-01"), None]),
    ],
)
@pytest.mark.parametrize("dtype", [None, object])
def test_ids_of_different_kinds_are_refused(units, links, dtype):
    units, links = (pd.Series(ids, dtype=dtype) for ids in (units, links))
    data = _tables(units, links, [10, 20], [10, 20])
    for target in ("person", "household"):
        with pytest.raises(ValueError, match="IDs of different kinds can't match"):
            map_to_entity(data, "tax_unit", target, values=[7, 99])


def test_dates_match_however_they_are_stored():
    days = pd.Series(pd.to_datetime(["2020-01-01", "2020-01-02"]))
    links = pd.Series([np.datetime64(day, "ns") for day in days[::-1]], dtype=object)
    data = _tables(days, links, [20, 10], [10, 20])
    households = map_to_entity(data, "tax_unit", "household", values=[7, 99])
    assert pd.Series(households).tolist() == [7, 99]


def test_columns_that_share_a_label():
    """A projection can repeat labels. Adding up or dividing them can't."""
    data = _tables([101, 102], [101, 999], [10, 20], [10, 20])
    unit = pd.DataFrame(data["tax_unit"]).assign(a_id=[1, 2], b_id=[3, 4], other=5)
    unit.columns = unit.columns.str.replace("^[ab]_id$", "region_id", regex=True)
    data["tax_unit"] = MicroDataFrame(unit, weights="tax_unit_weight")
    people = pd.DataFrame(map_to_entity(data, "tax_unit", "person"))
    assert people["region_id"].iloc[0].tolist() == [1, 3]
    assert people["region_id"].iloc[1].isna().all()
    unit = unit.rename(columns={"other": "value"})
    data["tax_unit"] = MicroDataFrame(unit, weights="tax_unit_weight")
    people = pd.DataFrame(map_to_entity(data, "tax_unit", "person"))
    assert people["value"].iloc[0].tolist() == [7, 5]
    for target, how in (("household", "sum"), ("person", "divide")):
        with pytest.raises(ValueError, match="share a label"):
            map_to_entity(data, "tax_unit", target, how=how)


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
