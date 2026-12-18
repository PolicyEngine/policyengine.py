"""Tests for the file holding only a compatibility check's sampled households."""

import h5py
import numpy as np
import pandas as pd
import pytest

from policyengine.provenance import compatibility_sample
from policyengine.provenance.compatibility_probe import sample_household_ids
from policyengine.provenance.compatibility_sample import write_household_sample
from policyengine.provenance.regional_input_surface import UK_ENTITIES, US_ENTITIES

HOUSEHOLDS = 9
SAMPLE_SIZE = 3


def _us_tables() -> dict[str, pd.DataFrame]:
    """Two people per household, who share every unit but the marital one."""
    household_ids = np.arange(1, HOUSEHOLDS + 1)
    people_household_ids = np.repeat(household_ids, 2)
    person_ids = np.arange(1, 2 * HOUSEHOLDS + 1)
    tables = {
        "person": pd.DataFrame(
            {
                "person_id": person_ids,
                "person_household_id": people_household_ids,
                "person_tax_unit_id": people_household_ids + 100,
                "person_spm_unit_id": people_household_ids + 200,
                "person_family_id": people_household_ids + 300,
                "person_marital_unit_id": person_ids + 400,
                "employment_income": person_ids * 1_000.0,
                "occupation": [f"job {person_id}" for person_id in person_ids],
            }
        ),
        "household": pd.DataFrame(
            {"household_id": household_ids, "household_weight": household_ids * 10.0}
        ),
        "marital_unit": pd.DataFrame({"marital_unit_id": person_ids + 400}),
    }
    for entity, offset in (("tax_unit", 100), ("spm_unit", 200), ("family", 300)):
        tables[entity] = pd.DataFrame({f"{entity}_id": household_ids + offset})
    return tables


def _write_us_source(path, *, table_format: str = "fixed", tables=None):
    with pd.HDFStore(path, mode="w") as store:
        for entity, table in (tables or _us_tables()).items():
            store.put(entity, table, format=table_format)
        store.put("_time_period", pd.Series([2024]), format="table")
    return path


@pytest.mark.parametrize("table_format", ["fixed", "table"])
def test__given_us_file__then_every_table_holds_only_the_sampled_households(
    tmp_path, table_format
):
    source = _write_us_source(tmp_path / "source.h5", table_format=table_format)

    sample = write_household_sample(
        source, tmp_path / "sample" / "source.h5", US_ENTITIES, SAMPLE_SIZE
    )

    expected_ids = sample_household_ids(range(1, HOUSEHOLDS + 1), SAMPLE_SIZE)
    assert sample.households == HOUSEHOLDS
    assert sample.household_ids == expected_ids
    original = _us_tables()
    people = original["person"]
    kept_people = people[people["person_household_id"].isin(expected_ids)]
    with pd.HDFStore(sample.path, mode="r") as store:
        for entity in US_ENTITIES:
            linked_ids = (
                kept_people["person_id"]
                if entity == "person"
                else kept_people[f"person_{entity}_id"]
            )
            table = original[entity]
            expected = table[table[f"{entity}_id"].isin(linked_ids)]
            pd.testing.assert_frame_equal(
                store[entity], expected.reset_index(drop=True)
            )


@pytest.mark.parametrize("table_format", ["fixed", "table"])
def test__given_small_types_and_missing_text__then_the_sample_keeps_them(
    tmp_path, table_format
):
    tables = _us_tables()
    people = tables["person"].assign(
        age=np.arange(2 * HOUSEHOLDS, dtype="int8"),
        is_disabled=np.arange(2 * HOUSEHOLDS) % 2 == 0,
        hourly_wage=np.arange(2 * HOUSEHOLDS, dtype="float32") / 3,
    )
    people.loc[::2, "occupation"] = np.nan
    tables["person"] = people
    source = _write_us_source(
        tmp_path / "source.h5", table_format=table_format, tables=tables
    )

    sample = write_household_sample(
        source, tmp_path / "sample.h5", US_ENTITIES, SAMPLE_SIZE
    )

    with (
        pd.HDFStore(source, mode="r") as stored,
        pd.HDFStore(sample.path, mode="r") as sampled,
    ):
        original = stored["person"]
        kept = original["person_household_id"].isin(sample.household_ids)
        pd.testing.assert_frame_equal(
            sampled["person"], original[kept].reset_index(drop=True)
        )


def test__given_table_format_with_queryable_columns__then_the_sample_keeps_both(
    tmp_path,
):
    source = _write_us_source(tmp_path / "source.h5", table_format="table")
    with pd.HDFStore(source, mode="a") as store:
        store.put(
            "household",
            _us_tables()["household"],
            format="table",
            data_columns=["household_weight"],
        )

    sample = write_household_sample(
        source, tmp_path / "sample.h5", US_ENTITIES, SAMPLE_SIZE
    )

    with pd.HDFStore(sample.path, mode="r") as store:
        storer = store.get_storer("household")
        assert storer.is_table
        assert storer.data_columns == ["household_weight"]


def test__given_sampled_household_with_nobody_in_it__then_keeps_the_household(
    tmp_path,
):
    empty_household = sample_household_ids(range(1, HOUSEHOLDS + 1), SAMPLE_SIZE)[0]
    tables = _us_tables()
    people = tables["person"]
    tables["person"] = people[people["person_household_id"] != empty_household]
    source = _write_us_source(tmp_path / "source.h5", tables=tables)

    sample = write_household_sample(
        source, tmp_path / "sample.h5", US_ENTITIES, SAMPLE_SIZE
    )

    with pd.HDFStore(sample.path, mode="r") as store:
        assert store["household"]["household_id"].tolist() == sample.household_ids
        assert empty_household in sample.household_ids
        assert empty_household not in set(store["person"]["person_household_id"])


# Nine rows a read ends exactly at the end of both tables, so the last is empty.
@pytest.mark.parametrize("rows_per_read", [4, HOUSEHOLDS])
def test__given_table_longer_than_one_read__then_never_reads_it_whole(
    tmp_path, monkeypatch, rows_per_read
):
    source = _write_us_source(tmp_path / "source.h5")
    rows_read = []
    select = pd.HDFStore.select

    def recording_select(store, key, *args, **kwargs):
        rows = select(store, key, *args, **kwargs)
        rows_read.append(len(rows))
        return rows

    monkeypatch.setattr(compatibility_sample, "ROWS_PER_READ", rows_per_read)
    monkeypatch.setattr(pd.HDFStore, "select", recording_select)

    sample = write_household_sample(
        source, tmp_path / "sample.h5", US_ENTITIES, SAMPLE_SIZE
    )

    assert max(rows_read) == rows_per_read
    people = _us_tables()["person"]
    expected = people[people["person_household_id"].isin(sample.household_ids)]
    with pd.HDFStore(sample.path, mode="r") as store:
        assert store["household"]["household_id"].tolist() == sample.household_ids
        pd.testing.assert_frame_equal(store["person"], expected.reset_index(drop=True))


def test__given_file_metadata__then_the_sample_keeps_it(tmp_path):
    source = _write_us_source(tmp_path / "source.h5")
    with h5py.File(source, "r+") as file:
        file.attrs["isa_income_contract"] = '{"version": 1}'
        file["_time_period"].attrs["energy_price_basis"] = "2024"
        file["renames_record"] = "{}"

    sample = write_household_sample(
        source, tmp_path / "sample.h5", US_ENTITIES, SAMPLE_SIZE
    )

    with pd.HDFStore(sample.path, mode="r") as store:
        assert store["_time_period"].tolist() == [2024]
    with h5py.File(sample.path, "r") as file:
        assert file.attrs["isa_income_contract"] == '{"version": 1}'
        assert file["_time_period"].attrs["energy_price_basis"] == "2024"
        assert file["renames_record"][()] == b"{}"


def test__given_uk_tables_by_year__then_samples_the_same_households_each_year(
    tmp_path,
):
    source = tmp_path / "source.h5"
    household_ids = [float(household_id) for household_id in range(1, HOUSEHOLDS + 1)]
    with pd.HDFStore(source, mode="w") as store:
        for year in (2024, 2025):
            store[f"household/{year}"] = pd.DataFrame({"household_id": household_ids})
            store[f"benunit/{year}"] = pd.DataFrame({"benunit_id": household_ids})
            store[f"person/{year}"] = pd.DataFrame(
                {
                    "person_id": household_ids,
                    "person_benunit_id": household_ids,
                    "person_household_id": household_ids,
                    "age": [float(year)] * HOUSEHOLDS,
                }
            )

    sample = write_household_sample(
        source, tmp_path / "sample.h5", UK_ENTITIES, SAMPLE_SIZE
    )

    assert sample.households == HOUSEHOLDS
    with pd.HDFStore(sample.path, mode="r") as store:
        for year in (2024, 2025):
            for entity in UK_ENTITIES:
                table = store[f"{entity}/{year}"]
                assert table[f"{entity}_id"].tolist() == sample.household_ids
            assert set(store[f"person/{year}"]["age"]) == {float(year)}


def test__given_years_with_different_households__then_draws_from_the_first_year(
    tmp_path,
):
    source = tmp_path / "source.h5"
    households_by_year = {2024: HOUSEHOLDS, 2025: 10 * HOUSEHOLDS}
    with pd.HDFStore(source, mode="w") as store:
        for year, households in households_by_year.items():
            ids = list(range(1, households + 1))
            store[f"household/{year}"] = pd.DataFrame({"household_id": ids})
            store[f"benunit/{year}"] = pd.DataFrame({"benunit_id": ids})
            store[f"person/{year}"] = pd.DataFrame(
                {"person_id": ids, "person_benunit_id": ids, "person_household_id": ids}
            )

    sample = write_household_sample(
        source, tmp_path / "sample.h5", UK_ENTITIES, SAMPLE_SIZE
    )

    first_year, later_year = (
        sample_household_ids(range(1, households + 1), SAMPLE_SIZE)
        for households in households_by_year.values()
    )
    assert first_year != later_year
    assert sample.households == HOUSEHOLDS
    assert sample.household_ids == first_year
