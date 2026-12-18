"""Write a compatibility check's sampled households to an H5 file of their own.

.py's loaders read a file whole and copy it while they build a year's tables.
For a US local-area build (1.6 million households, 9.8 GB) that needs more
memory than a GitHub-hosted runner has, though the check runs only 2,000 of
its households. The probe (``compatibility_probe``) therefore loads the file
written here, which holds those households, the people in them and those
people's units, in the source's layout and with its metadata.

It reads entity-table files (one pandas table per entity, or per entity and
year), a slice of rows at a time.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any, NamedTuple

import h5py
import pandas as pd

from policyengine.provenance.compatibility_probe import sample_household_ids
from policyengine.utils.entity_utils import _resolve_id_column

#: The rows read at a time. This bounds the memory numeric columns need; pandas
#: decodes the whole of a "fixed" table's text column for each slice of it.
ROWS_PER_READ = 250_000


class HouseholdSample(NamedTuple):
    """The file written, and the draw it holds."""

    path: Path
    #: Households in the source file.
    households: int
    household_ids: list[int]


def _slices(store: pd.HDFStore, key: str) -> Iterable[pd.DataFrame]:
    start = 0
    while True:
        rows = store.select(key, start=start, stop=start + ROWS_PER_READ)
        yield rows
        if len(rows) < ROWS_PER_READ:
            return
        start += ROWS_PER_READ


def _matching_rows(
    store: pd.HDFStore, key: str, id_column: str, ids: Iterable[Any]
) -> pd.DataFrame:
    wanted = set(ids)
    return pd.concat(
        [rows[rows[id_column].isin(wanted)] for rows in _slices(store, key)],
        ignore_index=True,
    )


def _tables_by_period(
    store: pd.HDFStore, entities: tuple[str, ...]
) -> dict[str, dict[str, str]]:
    """Map each period to its entities' keys; a single-year file's period is ""."""
    tables: dict[str, dict[str, str]] = {}
    for key in store.keys():
        entity, _, period = key.strip("/").partition("/")
        if entity in entities:
            tables.setdefault(period, {})[entity] = key
    return dict(sorted(tables.items()))


def write_household_sample(
    source: Path, destination: Path, entities: tuple[str, ...], sample_size: int
) -> HouseholdSample:
    """Draw ``source``'s sample and write its rows of every table.

    The draw is ``sample_household_ids`` over the first period's households.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    with (
        pd.HDFStore(source, mode="r") as stored,
        pd.HDFStore(destination, mode="w") as sampled,
    ):
        tables = _tables_by_period(stored, entities)
        first_period = next(iter(tables.values()))
        household_ids = [
            household_id
            for rows in _slices(stored, first_period["household"])
            for household_id in rows["household_id"].tolist()
        ]
        sample = sample_household_ids(household_ids, sample_size)
        for keys in tables.values():
            person_columns = stored.select(keys["person"], start=0, stop=0)
            person = _matching_rows(
                stored,
                keys["person"],
                _resolve_id_column(person_columns, "household"),
                sample,
            )
            for entity, key in keys.items():
                if entity == "person":
                    rows = person
                elif entity == "household":
                    rows = _matching_rows(stored, key, "household_id", sample)
                else:
                    linked_ids = person[_resolve_id_column(person, entity)]
                    rows = _matching_rows(stored, key, f"{entity}_id", linked_ids)
                storer = stored.get_storer(key)
                if storer.is_table:
                    sampled.put(
                        key, rows, format="table", data_columns=storer.data_columns
                    )
                else:
                    sampled.put(key, rows, format="fixed")
    with h5py.File(source, "r") as stored, h5py.File(destination, "r+") as sampled:
        for name in stored:
            if name not in entities:
                stored.copy(name, sampled)
        for name, value in stored.attrs.items():
            if name not in sampled.attrs:
                sampled.attrs[name] = value
    return HouseholdSample(destination, len(household_ids), sample)
