"""Load a file too large for the machine a part at a time.

.py's loaders read a file whole and copy it several times while they build a
year's tables: preparing the 9.8 GB US local-area file took about 51 GB of
memory, and a standard GitHub-hosted runner has 16 GB. A compatibility check
must still show that every household in the file loads under the new model,
because a category that the model no longer accepts may be stored for only a
few of them.

So the probe (``compatibility_probe``) splits a file over ``PART_BYTES`` by
household. Each part is written to a file of its own in the source's layout,
with its metadata, and loaded through .py in a process of its own, which
returns its memory before the next one starts. The check's sample is then run
from one more such file, which holds only the sampled households.

Every row of the source must be in exactly one part, so the check refuses a
person whose household is not in the file, a unit with no people, and a unit
whose people live in more than one household, wherever the parts divide the
file. Otherwise such rows would be left out or loaded twice without any
part's load failing.

Only entity-table files (one pandas table per entity, or per entity and year)
can be split. They are read a slice of rows at a time.
"""

from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, NamedTuple, Optional

import h5py
import numpy as np
import pandas as pd

from policyengine.provenance.compatibility_probe import (
    CompatibilityProbeError,
    _load_country,
)
from policyengine.provenance.regional_input_surface import (
    UK_ENTITIES,
    US_ENTITIES,
    _us_layout,
)
from policyengine.utils.entity_utils import _resolve_id_column

#: The largest file loaded whole, and the average size of a larger one's parts,
#: which hold equal numbers of households. .py needs five to six times a
#: file's size in memory to load it.
PART_BYTES = 1_500_000_000
#: The rows read at a time. This bounds the memory numeric columns need; pandas
#: decodes the whole of a "fixed" table's text column for each slice of it.
ROWS_PER_READ = 250_000
PARTS_MODULE = "policyengine.provenance.compatibility_parts"
ENTITIES = {"uk": UK_ENTITIES, "us": US_ENTITIES}


class RowTally(NamedTuple):
    """A set of rows, as their number and a checksum of their IDs that does
    not depend on their order."""

    rows: int
    checksum: int


class TableRows(NamedTuple):
    """One table's rows in the file written and in its source."""

    written: RowTally
    stored: RowTally


def _tally(ids: pd.Series) -> RowTally:
    hashes = pd.util.hash_array(ids.to_numpy())
    # A uint64 sum wraps at 2**64, as _total does.
    return RowTally(len(ids), int(hashes.sum(dtype=np.uint64)))


def _total(tallies: Iterable[RowTally]) -> RowTally:
    tallies = list(tallies)
    return RowTally(
        sum(tally.rows for tally in tallies),
        sum(tally.checksum for tally in tallies) % 2**64,
    )


def part_count(source: Path, country: str) -> int:
    """How many parts to load ``source`` in: one when it is loaded whole.

    A US file in PolicyEngine core's variable/period layout has no entity
    tables to split, so it is always loaded whole.
    """
    parts = math.ceil(source.stat().st_size / PART_BYTES)
    if parts <= 1 or (country == "us" and _us_layout(source) == "core"):
        return 1
    return parts


# ── Reading and writing some of a file's households ───────────────────────


def _slices(store: pd.HDFStore, key: str) -> Iterable[pd.DataFrame]:
    start = 0
    while True:
        rows = store.select(key, start=start, stop=start + ROWS_PER_READ)
        yield rows
        if len(rows) < ROWS_PER_READ:
            return
        start += ROWS_PER_READ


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


def stored_household_ids(source: Path, entities: tuple[str, ...]) -> list[Any]:
    """The first period's household IDs, in the file's order."""
    with pd.HDFStore(source, mode="r") as stored:
        first_period = next(iter(_tables_by_period(stored, entities).values()))
        return [
            household_id
            for rows in _slices(stored, first_period["household"])
            for household_id in rows["household_id"].tolist()
        ]


def _matching_rows(
    store: pd.HDFStore, key: str, entity: str, id_column: str, ids: Iterable[Any]
) -> tuple[pd.DataFrame, TableRows]:
    """The rows of one table whose ``id_column`` is among ``ids``."""
    wanted = pd.unique(pd.Series(ids))
    kept, tallies = [], []
    for rows in _slices(store, key):
        kept.append(rows[rows[id_column].isin(wanted)])
        tallies.append(_tally(rows[f"{entity}_id"]))
    matching = pd.concat(kept, ignore_index=True)
    return matching, TableRows(_tally(matching[f"{entity}_id"]), _total(tallies))


def _require_one_household(
    people: pd.DataFrame, unit_column: str, household_column: str, key: str
) -> None:
    households_per_unit = people.groupby(unit_column)[household_column].nunique()
    shared = int((households_per_unit > 1).sum())
    if shared:
        raise CompatibilityProbeError(
            f"{shared:,} of the units in {key} have people in more than one "
            "household. A file loaded in parts needs each unit within one "
            "household."
        )


def write_households(
    source: Path,
    destination: Path,
    entities: tuple[str, ...],
    household_ids: Iterable[Any],
) -> dict[str, TableRows]:
    """Write these households, the people in them and those people's units.

    Returns each table's rows, written and in ``source``. Raises
    ``CompatibilityProbeError`` when a unit's people live in more than one of
    these households.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    household_ids = list(household_ids)
    table_rows = {}
    with (
        pd.HDFStore(source, mode="r") as stored,
        pd.HDFStore(destination, mode="w") as written,
    ):
        for keys in _tables_by_period(stored, entities).values():
            person_columns = stored.select(keys["person"], start=0, stop=0)
            household_column = _resolve_id_column(person_columns, "household")
            people, table_rows[keys["person"]] = _matching_rows(
                stored, keys["person"], "person", household_column, household_ids
            )
            for entity, key in keys.items():
                if entity == "person":
                    rows = people
                else:
                    if entity == "household":
                        ids = household_ids
                    else:
                        unit_column = _resolve_id_column(people, entity)
                        _require_one_household(
                            people, unit_column, household_column, key
                        )
                        ids = people[unit_column]
                    rows, table_rows[key] = _matching_rows(
                        stored, key, entity, f"{entity}_id", ids
                    )
                storer = stored.get_storer(key)
                if storer.is_table:
                    written.put(
                        key, rows, format="table", data_columns=storer.data_columns
                    )
                else:
                    written.put(key, rows, format="fixed")
    with h5py.File(source, "r") as stored, h5py.File(destination, "r+") as written:
        for name in stored:
            if name not in entities:
                stored.copy(name, written)
        for name, value in stored.attrs.items():
            if name not in written.attrs:
                written.attrs[name] = value
    return table_rows


# ── Loading the parts ─────────────────────────────────────────────────────


def _peak_memory_bytes() -> int:
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def _show_progress(label: str, folder: Path, started: float) -> None:
    """Say what this process has used so far, while it still can: a machine
    that runs out of memory or disk is lost without an error."""
    print(
        f"{label}: {_peak_memory_bytes() / 1e9:.1f} GB of memory at most, "
        f"{shutil.disk_usage(folder).free / 1e9:.1f} GB of disk free, "
        f"{time.monotonic() - started:.0f} seconds",
        flush=True,
    )


def load_part(
    request: dict[str, Any],
    *,
    load_country: Optional[Callable[[str], tuple[Callable[..., Any], Any]]] = None,
) -> dict[str, Any]:
    """Write one part of the file, load it through .py and delete it."""
    source, folder = Path(request["path"]), Path(request["folder"])
    entities = ENTITIES[request["country"]]
    started = time.monotonic()
    all_ids = stored_household_ids(source, entities)
    part, parts = request["part"], request["parts"]
    household_ids = all_ids[
        len(all_ids) * (part - 1) // parts : len(all_ids) * part // parts
    ]
    del all_ids
    label = f"{source.name}, part {part} of {parts}, {len(household_ids):,} households"
    try:
        part_path = folder / source.name
        tables = write_households(source, part_path, entities, household_ids)
        _show_progress(f"{label}, written", folder, started)
        create_datasets, _ = (load_country or _load_country)(request["country"])
        (dataset,) = create_datasets(
            datasets=[str(part_path)],
            years=[int(request["year"])],
            data_folder=str(folder),
            allow_unmanaged=True,
        ).values()
        loaded_ids = dataset.data.household["household_id"].tolist()
        # Before the part and its year file are deleted, so at the disk's fullest.
        _show_progress(f"{label}, loaded", folder, started)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if sorted(loaded_ids) != sorted(household_ids):
        raise CompatibilityProbeError(
            f".py loaded {len(loaded_ids)} households whose IDs are not those of "
            f"the {len(household_ids)} households in the file."
        )
    return {"tables": tables}


def load_every_part(
    source: Path,
    country: str,
    year: int,
    parts: int,
    folder: Path,
    *,
    run: Callable[..., Any] = subprocess.run,
) -> None:
    """Load ``source`` through .py in ``parts`` parts, one after another.

    Raises ``CompatibilityProbeError`` when a part does not load, or when a
    row of the file is not in exactly one part.
    """
    folder.mkdir(parents=True, exist_ok=True)
    written: dict[str, list[RowTally]] = {}
    stored: dict[str, RowTally] = {}
    for part in range(1, parts + 1):
        label = f"{source.name}: part {part} of {parts}"
        request_path = folder / f"part_{part}_request.json"
        result_path = folder / f"part_{part}_result.json"
        request_path.write_text(
            json.dumps(
                {
                    "country": country,
                    "path": str(source),
                    "year": year,
                    "part": part,
                    "parts": parts,
                    "folder": str(folder / f"part_{part}"),
                    "result_path": str(result_path),
                }
            )
        )
        completed = run(
            [sys.executable, "-I", "-m", PARTS_MODULE, str(request_path)],
            # Its output, the part's progress, is shown as it runs.
            stderr=subprocess.PIPE,
            text=True,
        )
        if completed.returncode < 0:
            raise CompatibilityProbeError(
                f"{label} was stopped by signal {-completed.returncode}, which "
                "usually means that memory ran out."
            )
        if completed.returncode:
            detail = " | ".join((completed.stderr or "").strip().splitlines()[-3:])
            raise CompatibilityProbeError(f"{label} does not load: {detail}")
        if not result_path.is_file():
            raise CompatibilityProbeError(f"{label} ended without a result.")
        result = json.loads(result_path.read_text())
        for key, (part_written, part_stored) in result["tables"].items():
            written.setdefault(key, []).append(RowTally(*part_written))
            stored[key] = RowTally(*part_stored)
    misplaced = sorted(key for key in stored if _total(written[key]) != stored[key])
    if misplaced:
        raise CompatibilityProbeError(
            f"{source.name}: some rows of {', '.join(misplaced)} belong to no "
            "household in the file, or to more than one household."
        )


def main(argv: Optional[list[str]] = None) -> int:
    (request_path,) = sys.argv[1:] if argv is None else argv
    request = json.loads(Path(request_path).read_text())
    result = load_part(request)
    Path(request["result_path"]).write_text(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
